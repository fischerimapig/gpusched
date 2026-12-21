# 04　クラスと責務

不具合を調査するときは、入力の検証、判断、状態の確定、外部への作用の順に境界を追う。現行の状態変更は `Store` と `Scheduler` に分かれており、両者が同じ SQLite 接続を使う。

| 実装 | 入力と返却値 | 主な責務 |
| --- | --- | --- |
| [Client](../../packages/client/src/gpusched_client/__init__.py) | スクリプトのパス、条件、ID → JSON を復号した値 | ソースの読み取り、登録キーの発行、要求の送受信。クラウド認証を持たない |
| [Submission](../../packages/protocol/src/gpusched_protocol/__init__.py) | 登録パラメータ → 検証済み実行定義 | 単位、値域、成果物名の検査。登録の比較に使う JSON を生成 |
| [Service](../../packages/core/src/gpusched_core/__main__.py) | 1接続1要求 → 結果またはエラー | 通信版の確認、操作の振り分け、待機中の呼び出しの起床 |
| [Store](../../packages/core/src/gpusched_core/store.py) | 実行定義・操作要求・時刻 → ID、状態、残高 | 登録、希望状態、待機期限、履歴、Journal、表示用の状態導出 |
| [Offering / Decision / plan](../../packages/core/src/gpusched_core/policy.py) | 定義・時刻・候補・制限・残高 → 選択、次回時刻、除外理由 | 候補を評価する純粋関数。DB 変更と調達は呼び出し元が行う |
| [Scheduler](../../packages/core/src/gpusched_core/scheduler.py) | Store、Provider、LocalExecution、上限、時計 | tick ごとに未完了処理を進め、DB と外部操作の順序を制御 |
| [SimulatedProvider](../../packages/core/src/gpusched_core/provider.py) | 操作 ID・候補またはハンドル → 資源情報 | 独立 DB での作成、照合、解放。ジョブの優先順位に関与しない |
| [LocalExecution](../../packages/core/src/gpusched_core/execution.py) | Attempt ID と実行定義 → 状態・結果・成果物 | Runner の起動、停止要求の伝達、記録の観測、成果物回収 |
| [Runner の run / supervise](../../packages/runner/src/gpusched_runner/__main__.py) | 実行ディレクトリ → 結果ファイル | ロック、開始記録、プロセス群の監督、時間制限、結果確定 |

## 変更をどこに置くか

- 候補の追加はカタログ、比較方法の変更は `plan`、選定後の予約と状態確定は `Scheduler._schedule`。新しい選定ロジックを CLI に重複させない。
- 表示状態を増やす場合は `Store.show`、待機を解除する条件は `Service.request`、終了コードは CLI の `main` を確認する。介入要求と終端の両方をテストする。
- 成果物の転送方式は `LocalExecution.collect`、転送結果を Job の終了理由に反映する処理は `Scheduler._collect` と `_release`。転送の再試行から実行開始へ戻る経路を作らない。
- 障害を再現する場合は、時計または Provider を差し替える。実 DB と模擬プロバイダの DB の間で失われた応答を再現できる。

## 拡張案　責務を分割する条件

| 追加する機能 | 切り出す責務 | 境界に残す判断 |
| --- | --- | --- |
| 複数プロバイダ | 調達、料金・クォータ観測、資源探索、実行・ファイル転送 | 利用許可、選定、再試行は Core |
| 遅延応答・複数 Worker | OperationExecutor、永続タスク配送、Reconciler | 状態更新は対象を所有する Controller 経由 |
| 資源再利用 | ResourceController、AllocationManager、ExecutionController | 解放中の再割当禁止、旧プロセス停止、世代確認 |
| 複数階層の予算 | BudgetManager と利用元帳 | 全口座の予約を同時確定 |
| 診断記録の外部保存 | DiagnosticJournal と IncidentManager | 異常検出時に関連記録を保護してからアーカイブ |

これらの名称は分割案。現行リポジトリには未使用のクラスや空のプラグインを追加しない。
