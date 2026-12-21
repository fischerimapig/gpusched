# 09　処理シーケンス

## 調達の応答を保存する前にデーモンが停止した場合

以下は模擬プロバイダ側では作成が成功し、再起動後にも Job が実行可能な場合。DB は scheduler.db を表す。Provider が持つ simulator.db とは個別に確定する。

```mermaid
sequenceDiagram
    participant C as Client
    participant D as gpuschedd
    participant S as DB
    participant P as Provider
    participant R as Runner
    C->>D: submit(key, spec)
    D->>S: Job と SUBMITTED を保存
    D-->>C: job_id
    D->>S: 候補選定、予約、DISPATCHED を確定
    D->>P: acquire(operation, offering)
    P->>P: 操作 ID とハンドルを保存
    Note over D,P: 応答の保存前にデーモン停止
    D->>S: 再起動、未完了の操作 ID を取得
    D->>P: reconcile(operation)
    P-->>D: 既存のハンドル
    D->>S: 希望と期限を再確認、割り当てと Attempt を確定
    D->>R: 実行定義を公開して起動
    R->>R: 排他、開始記録、実行、結果の公開
    D->>S: 結果と FINALIZING を保存
    D->>D: 成果物の回収と検証
    D->>S: 回収結果と RELEASING を保存
    D->>P: release(operation, handle)
    P-->>D: 解放確認
    D->>S: CLOSED、精算、Attempt と Job の終了を確定
    C->>D: wait(job_id)
    D-->>C: 終端状態と費用
```

### 時刻を固定した再現例

[復旧テスト](../../tests/test_recovery.py) の `test_four_hours_fallback_and_crash` は、時計を差し替えて次の順に進める。

1. 登録時に `economy`、最低20 GiB、ジョブ上限5 USD を指定する。Colab はすべて空きなし。Attempt は作られない。
2. 3時間59分59秒後に再評価する。Colab の再試行を待つ間に Spot が解禁されるため、次回評価は登録のちょうど4時間後になる。
3. 4時間後に模擬 Spot A100 の0.9 USD を予約し、プロバイダの記録確定後に例外を発生させる。両 DB を開き直す。
4. 操作 ID で照合し、同じ資源で実行する。成果物の追記回数が1、精算行が1、未解放の資源が0、予約残高が0であることを検証する。Job は成功し、異常履歴は残る。

### 照合の途中で条件が変わった場合

- 取消済みなら確保した資源を解放し、CANCELLED にする。保留中なら解放後も QUEUED のまま待つ。照合前に保留が解除されれば、期限内の既存資源を使える。
- 待機期限に到達していれば、確保を確認しても Attempt を作らない。解放確認後、期限処理が QUEUE_TIMEOUT を確定する。
- 作成が不成立なら予約を閉じる。空きなしの候補はジョブ間で共有する30秒、60秒、以後120秒の待機対象となる。他候補は次の tick から評価できる。

## Runner の引き継ぎ

[LocalExecution](../../packages/core/src/gpusched_core/execution.py) と [Runner](../../packages/runner/src/gpusched_runner/__main__.py) は `attempts/<Attempt ID>/` を共有する。[publish](../../packages/protocol/src/gpusched_protocol/files.py) は同じディレクトリに一時ファイルを作り、書き込みと同期の後に置換し、親ディレクトリも同期する。ログは追跡用の通常ファイルで、この公開処理の対象外。

| 観測したもの | 解釈と処理 |
| --- | --- |
| `lock` を取得できない | Runner が排他中。`running` があれば RUNNING、なければ PREPARING |
| 取得でき、`result.json` がある | 確定結果を取り込む。`running` に PID が残っていても結果を優先 |
| 取得でき、`started` のみで結果なし | 起動の可能性がある。EXECUTION_UNKNOWN として待機 |
| 取得でき、開始記録も結果もない | 監視中の Runner がいなければ `work/job.py` と `execution.json` を公開し Runner を起動 |

Runner はロックを取って開始記録を再確認する。`started` を公開してから子を起動し、`running` に PID を保存する。`started` の公開直後に停止すると、子が起動されていなくても自動再実行は抑止される。

取消希望を観測した Core は `cancel` を公開する。Runner は起動直前と実行中にこれを確認し、実行時間は自身の単調増加時計で監視する。停止時は子のプロセスグループに SIGTERM を送り、約200 ms の猶予の後、残るプロセスへ SIGKILL を試みる。デーモン停止中は新しい取消を届けられない。

## 実行後に停止した場合

結果が SUCCESS のときだけ必須ファイルを `work/` から `artifacts/` へ回収する。各ファイルの SHA-256 を保存先の再読込結果と照合する。途中で停止すれば同じ結果から回収をやり直せる。ファイルが一部見えていても、登録済み一覧が確定するまでは回収完了と判断しない。

解放応答を失った場合は、同じ操作 ID とハンドルで解放を再試行する。解放が確認できるまで予約は維持する。回収後、終端確定前に取り込まれた取消は Job の終了状態に優先し、記録済みの実行結果や成果物は残る。
