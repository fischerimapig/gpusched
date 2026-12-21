# 03　外部操作の契約と Colab 読み取り検証

## 現行の境界

[Provider](../../packages/core/src/gpusched_core/provider.py) は同期の3操作を定義する。`Scheduler` が予算、タイミング、再試行の判断を持つ。`LocalExecution` はプロセスの起動・監視とファイル回収を担当する。

| 呼び出し | 成立 | 不成立が確定 | 成否不明 |
| --- | --- | --- | --- |
| `acquire(key, offering)` | ハンドルを返す | `None` で空きなし | `TimeoutError` で予約維持 |
| `reconcile(key)` | 未解放のハンドルを返す | `None` で未解放の資源なし | `TimeoutError` で再照合 |
| `release(key, handle)` | 所有が一致する行を解放済みに更新 | 所有不一致なら操作しない | 所有を確認できない場合も `TimeoutError` として保留 |

`SimulatedProvider.acquire` は同じキーの再挿入を成功扱いしない。再起動後には `reconcile` を使う。模擬 DB は同期書き込みで後から作成が成立しないため、不在を確定できる。外部 API の一覧は遅れて更新される可能性がある。

## 次の検証　読み取り専用 PoC

[Issue #2](https://github.com/fischerimapig/gpusched/issues/2) は、認証済みのローカル環境で公式 [Colab CLI](https://github.com/googlecolab/google-colab-cli) の観測範囲を確認する作業。以下は検証計画であり、実アカウントでの測定結果は含まない。

| コマンド | 確認する事実 | 判断に使えない情報 |
| --- | --- | --- |
| `colab version` | 検証した版、各コマンドの出力形式と利用可能なオプション | 別バージョンでの互換性 |
| `colab usage` | CU 残量と消費速度の取得可否、単位、欠損時の形式 | 個別ジョブの確定消費量、GPU の空き |
| `colab sessions` | 空・非空の表現、ローカル名とリモート識別子の対応、取得失敗との区別 | 管理対象の所有権、旧プロセスの停止、作成失敗の確証 |

成果物は再現手順、架空のデータによるテスト、判定できた範囲と未確認項目の記録。既存セッションがない場合は、非空の出力を模擬テストで補う。実機未確認と明記する。認証の開始、セッション作成・停止、リモート実行、デーモン統合は別の作業とする。

### 観測値の表現案

1回のコマンド実行ごとに、取得元、CLI 版、観測時刻、コマンドの成否を持つ。フィールド単位の欠損も表せるようにする。単位・形式が確定しない値を計算へ渡さない。

| 入力の例（架空） | 判断 | テストで区別するもの |
| --- | --- | --- |
| 残量が明示的に 0 CU、速度が欠損 | 残量は既知のゼロ、速度は不明 | 残量まで不明にしない |
| 取得成功、一覧が空 | 観測時点で列挙された件数は0 | 所有中資源の消失確定には使わない |
| 未認証、タイムアウト | 観測失敗、理由を分類 | 自動認証・追加の資源操作を行わない |
| 成功終了だが未対応の出力 | 解釈不能と版を記録 | 空一覧や残量ゼロへ変換しない |

公開用の例は合成する。ログやテストデータへ個別の残高・セッション名・認証情報を残さない。[安全対策](12_security.md)も参照。

## 拡張案　外部操作を非同期にする

操作種別ごとに、同一キー再送の保証範囲、ハンドルがない場合の照合手段、取消、個別解放、再接続、強制終了期限の対応可否を定義する。能力が不明な操作に依存するポリシーは選択しない。

| 判定 | 次の処理 |
| --- | --- |
| Acquired | 実体を記録し、所有・実測スペック・実行許可を確認 |
| Pending | 既存の要求を監視。取消が必要なら別の操作として追跡 |
| Unavailable | 不成立確定後に予約を整理し、新しい候補を評価 |
| RateLimited | 副作用の有無を確認し、該当アカウントまたは候補に再試行時刻を設定 |
| Rejected | 原因が認証や設定なら対象の新規調達を停止 |
| UnknownOutcome | 予約と旧操作を保持。新しい作成を禁止して照合 |

### 操作キーしか残らない場合

送信前に、内部操作 ID、対象アカウント、スコープ、予定名、要求の指紋、所有根拠、予約への参照を保存する。外部ハンドルを受領できなければ、この記録から照合する。所有が曖昧な資源は操作しない。作用を否定できず継続調査にも限界がある場合は介入を求める。

Worker のリース切れは再送許可を意味しない。古い世代の応答も観測として保存し、現在の状態を直接更新させない。実行中のタスクに新たな起床要求が来たときは要求世代と最短予定時刻を残す。完了時に取得時より世代が進んでいれば再評価する。

### 実機検証で分ける事項

- **Colab**　[確保時の CLI 内部再試行](https://github.com/googlecolab/google-colab-cli/blob/main/docs/01_session_management.md) と Core の再試行を二重にしない。[実行時の無出力タイムアウト](https://github.com/googlecolab/google-colab-cli/blob/main/docs/02_execution_and_interactive.md) と Runner の最大実行時間を別々に検証する。
- **GCP**　[instances.insert](https://docs.cloud.google.com/compute/docs/reference/rest/v1/instances/insert) の requestId と VM 固有 ID の対応を記録する。[単独 Flex-start](https://docs.cloud.google.com/compute/docs/instances/about-flex-start-vms) の待機要求と [Spot](https://docs.cloud.google.com/compute/docs/instances/spot) の中断時の停止・削除を分けて扱う。残存ディスクと課金の有無も確認する。
