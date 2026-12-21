# 06　スキーマとトランザクション

DDL の正本は [001.sql](../../packages/core/src/gpusched_core/001.sql)。[Store](../../packages/core/src/gpusched_core/store.py) は `PRAGMA user_version` が0のときに初期化し、1で開く。それ以外の版は起動を拒否する。WAL、synchronous FULL、外部キー検査を有効にする。

## 関係と制約

```mermaid
erDiagram
    jobs ||--o{ acquisitions : requests
    jobs ||--o{ attempts : executes
    acquisitions ||--o| attempts : allocates
    acquisitions ||--o| usage : settles
    jobs ||--o{ events : emits
    events ||--o| journal : details
```

| データ | 正本となる情報 | 整合性の根拠 |
| --- | --- | --- |
| jobs | 登録キー、定義、希望・内部状態、次回時刻、待機期限、異常と介入のフラグ | dedup_key は一意。spec は JSON。ended_ms が NULL の間は未終了 |
| acquisitions | 操作 ID、Job、候補、状態、ハンドル、予約額と確保時の単価 | `one_open_acquisition` で Job ごとの未完了行を最大1件に制限。取得済みハンドルは一意 |
| attempts | 実行 ID、調達への参照、実行結果、回収失敗回数、成果物一覧 | `one_active_attempt` と調達参照の一意性。複合外部キーで調達と Job の対応を強制 |
| usage | 精算した USD・CU | 調達 ID が主キー。1操作につき最大1件。Attempt を作らなかった調達には行を作らない |
| cooldown | 候補単位の次回可能時刻、連続失敗回数 | 候補名が主キー。ジョブ間で共有し確保成功時に削除 |
| events / journal | Job ごとの履歴と詳細情報 | events の連番は DB 全体で単調増加。journal は同じ番号を主キー・外部キーに使用 |
| daemon | 前回プロセスの正常停止の有無 | 初期化時に1行を作る。書き込みプロセスの排他はファイルロック |

`simulator.db` には [leases](../../packages/core/src/gpusched_core/provider.py) があり、operation が主キー、handle が一意。別 DB のため scheduler.db との対応は操作 ID によるアプリケーション上の照合で保証する。

## コミット境界

[Scheduler](../../packages/core/src/gpusched_core/scheduler.py) と Store が同じ書き込み接続を使う。以下の表の各行は別々に確定する。イベントを発行する場合は、その詳細記録も同じトランザクションに含める。

| 処理 | 一緒に保存する情報 | 確定後に行うこと |
| --- | --- | --- |
| 登録 | Job、実行定義、登録キー、初回時刻、SUBMITTED | 応答を返す |
| 調達決定 | `BEGIN IMMEDIATE` 内で残高を評価。予約・単価を含む DISPATCHED 行と選定理由 | 作成を1回呼ぶ。再起動時は照合に進む |
| 確保結果 | ハンドル、割り当て可否。許可時は Attempt と ACTIVE、不可時は RELEASING | Runner 起動準備または解放 |
| 不成立 | CLOSED、候補のバックオフ、次回評価時刻、必要なら取消確定 | 他の候補も含めて再評価 |
| 実行終了 | Attempt の result、Attempt と Job の FINALIZING | 取得可能な成果物を検証して保存 |
| 回収結果 | 成果物一覧と調達の RELEASING | 個別に解放。失敗時は同じ操作を追跡 |
| 解放確認 | CLOSED、実行があれば usage と FINISHED、該当する Job 終端とイベント | 待機中の Client が最新状態を取得 |

一時的な回収エラーでは失敗回数と再試行時刻を保存する。試行を打ち切る場合、最後の失敗記録と RELEASING は別のコミットになる。境界で停止した場合は回収を再度試みる余地があるが、ユーザープロセスの再起動には戻らない。

## 拡張案　スキーマ変更が必要になる時点

- **共有調達**　ResourceRequest と参加 Job の関係を分ける。有効な参加は Job ごとに最大1件。費用負担者の未解決操作は参加解除後も参照を保持する。送信後の費用を他の Job へ自動で移さない。
- **資源再利用**　Resource の実体 ID と Allocation の履歴を分ける。未解除の割り当ては資源ごとに一意にする。世代番号は同じトランザクションで増やす。一意制約だけでは 7 の次に未使用の 6 を発行できる。
- **外部操作台帳**　操作種別・要求・スコープ・送信状態と、複数回の観測を分ける。異なる冪等性キーでも同じ要求に対する未解決の作成操作は最大1件。重複生成が判明した実体は全件記録する。
- **階層予算**　元の費用イベントと口座別の反映を分け、両方に重複防止キーを持たせる。全口座の条件付き更新件数を確認し、1件でも更新できなければ全体をロールバックする。

既存 DB を移行する場合は、未完了調達、予約、待機期限、異常記録を含む旧版からの移行テストを追加する。
