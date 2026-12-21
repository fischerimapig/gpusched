# 02　アーキテクチャ

## プロセスと保存先

```mermaid
flowchart LR
    User["CLI / Python SDK"] -->|Unix socket| Service["Service"]
    subgraph Daemon["gpuschedd"]
      Service --> Store
      Scheduler --> Store
      Scheduler --> Policy["plan"]
      Scheduler --> Provider["SimulatedProvider"]
      Scheduler --> Transport["LocalExecution"]
    end
    Store --> State[("scheduler.db")]
    Scheduler --> State
    Provider --> External[("simulator.db")]
    Transport -->|起動| Runner["gpusched_runner"]
    Transport <--> Files["attempts 配下のファイル"]
    Runner <--> Files
    Runner -->|別プロセスグループ| Script["job.py"]
```

1つのデーモンが Unix ソケットとスケジューリングループを所有する。書き込みは同じイベントループ上で直列に実行する。スクリプトは独立した Runner が監督するので、クライアントの終了はジョブを停止しない。

## 何を信頼して判断するか

| 問い | 正本 | 留意点 |
| --- | --- | --- |
| 利用者が実行を希望しているか | `jobs.desired` | 取消を受理しても実行中の場合がある |
| 次回いつ評価できるか | `jobs.due_ms`、`cooldown`、プロファイル | 予定時刻に別ジョブが実行枠を使っていれば待つ |
| 作成しようとしたか | `scheduler.db` の `acquisitions` | DISPATCHED は未送信の可能性を含む |
| 実際に模擬資源が存在するか | `simulator.db` の `leases` | 操作 ID で照合する。両 DB をまたぐトランザクションはない |
| 実行結果が確定したか | Runner の `result.json`、取り込み後は `attempts.result` | PID やログの有無だけでは確定しない |
| 成果物が取得可能か | `attempts.artifacts` の記録と保存先 | 作業ディレクトリへの書き込みだけで回収完了にしない |
| 終了したか | `jobs.state` | Client 向け status は複数の情報から導出する |

## デーモンのライフサイクル

1. 所有者とディレクトリ権限を確認し、`daemon.lock` を排他的に取得する。同じ保存先に対する二重起動を拒否する。
2. DB 版を確認する。前回の dirty フラグが残っていれば未終了ジョブに異常を記録する。起動中は dirty を立てる。
3. ソケットで要求を受け付ける。各 tick で終了した Runner を回収し、待機期限を処理した後、未完了の調達行があればその照合・実行・解放を優先する。
4. 未完了の調達行がない場合だけ、評価可能なジョブを `due_ms, id` の昇順で1件選ぶ。tick 間に約100 ms 待機する。外部の確保要求には別途バックオフがある。
5. SIGINT / SIGTERM でループから抜け、正常停止を記録してソケットと DB を閉じる。Runner は次の起動時に再照合される。

## 拡張案

実際のネットワーク I/O を同期処理に置くと、状態照会とキャンセルまで遅れる。プロバイダ接続時には送信意図を DB へ確定し、通信を別タスクで行い、結果を照合してから適用する。1つの Job の切替を保留しても、別アカウントの安全な処理を継続できるようにする。必要な世代管理は [外部操作の契約](03_abstractions.md) に示す。
