# 08　状態遷移

希望状態は `jobs.desired`、Job 全体の進行は `jobs.state`、調達と個別実行の進行はそれぞれの行に保存する。表示用の `status` は [Store.show](../../packages/core/src/gpusched_core/store.py) が読み取り時に計算する。

## Job

| 現在 | 事象・条件 | 次の状態 |
| --- | --- | --- |
| 未登録 | 新規登録 | QUEUED |
| QUEUED | 確保済みで RUN 希望、期限内 | ACTIVE、Attempt を作成 |
| QUEUED | HOLD、保留解除、候補待ち、未解決の調達 | QUEUED を維持 |
| QUEUED | 評価できる候補も次回時刻もない | FAILED。NO_MATCH または BUDGET_LIMIT |
| QUEUED | RUN 希望で待機期限に到達し、未完了調達なし | FAILED。QUEUE_TIMEOUT |
| QUEUED | CANCEL 希望かつ未完了調達なし、または遅延成功分の解放済み | CANCELLED |
| ACTIVE | 取消を受理 | 希望を CANCEL にし、実行結果を待つ |
| ACTIVE | Runner の結果を取得 | FINALIZING |
| FINALIZING | 回収と解放を確認し、取消が先に受理済み | CANCELLED |
| FINALIZING | 解放済みで取消なし | 実行成功かつ必須成果物が揃えば SUCCEEDED、それ以外は FAILED |

終端は SUCCEEDED、FAILED、CANCELLED。終端処理より後の取消は結果を変更しない。初版には終了後の自動再キューがなく、Attempt がない待機中の失敗・取消は直接終端へ進む。

## 調達

```mermaid
stateDiagram-v2
    [*] --> DISPATCHED
    DISPATCHED --> UNKNOWN : TimeoutError
    DISPATCHED --> CLOSED : unavailable
    DISPATCHED --> ALLOCATED : accepted
    DISPATCHED --> RELEASING : no longer eligible
    UNKNOWN --> UNKNOWN : inconclusive
    UNKNOWN --> CLOSED : absence confirmed
    UNKNOWN --> ALLOCATED : recovered and eligible
    UNKNOWN --> RELEASING : recovered but ineligible
    ALLOCATED --> RELEASING : collection resolved
    RELEASING --> RELEASING : release uncertain
    RELEASING --> CLOSED : release confirmed
    CLOSED --> [*]
```

`CLOSED` はその調達の終了を表す。空きなしの後は同じ Job が新しい調達を作れる。作成・解放が不明な間は予約を保持し、約1秒後に同じ操作を照合または冪等に解放する。要求の取消や保留が届けば次回処理時刻を現在時刻へ更新する。

## Attempt

| 現在 | 観測 | 次の状態 |
| --- | --- | --- |
| 未作成 | 割り当て成立 | PREPARING |
| PREPARING | ロック中で running あり | RUNNING |
| PREPARING / RUNNING | ロック取得可、started あり、結果なし | UNKNOWN。実行枠を保持 |
| PREPARING / RUNNING / UNKNOWN | ロック取得可、確定結果が読める | FINALIZING。短い処理は RUNNING の観測を省略し得る |
| FINALIZING | 回収処理が終わり解放を確認 | FINISHED |

`UNKNOWN` からは証拠なしに新規起動へ進めない。回収エラーもユーザープロセスの再起動条件にはならない。

## 表示の優先順位

終端状態を優先する。非終端のときは次の上から最初に一致する判定を使う。

| 条件 | 表示 |
| --- | --- |
| intervention が真 | ACTION_REQUIRED |
| desired が CANCEL | CANCELLING |
| desired が HOLD | HELD |
| Job が ACTIVE | 直近の Attempt の状態 |
| Job が QUEUED | 調達が未完了なら ACQUIRING、それ以外は PENDING |
| Job が FINALIZING | FINALIZING |

例として、取消後に解放確認がタイムアウトすると ACTION_REQUIRED が表示される。CANCEL 希望は保存されており、解放を確認すれば CANCELLED へ進む。

## 拡張案　中断後の再試行

Spot 中断の通知や Heartbeat 欠落だけでは停止を確定しない。停止と旧資源の後処理を確認し、再試行許可、残り時間、累計予算、試行数、確定済みチェックポイントの互換性を検査する。条件を満たす場合は同一トランザクションで旧 Attempt を FINISHED、Job を QUEUED にし、次の評価を登録する。この経路では完了通知を送らない。
