# Colab セッションの作成・照合・個別停止（模擬検証）

[Issue #5](https://github.com/fischerimapig/gpusched/issues/5) の検証用。実機未検証。実行先はプロセス内の模擬 CLI に固定している。実 CLI の起動、認証、ネットワーク接続、GPU 確保、リモート実行は行わない。実アカウントの設定やログを入力しない。

## 再現

リポジトリ直下で実行する。準備後のテストはオフラインで動く。

```sh
uv sync --locked --all-packages
uv run --locked pytest -q tests/test_colab_lifecycle.py
```

1つの空ディレクトリが独立した架空のサーバーと操作台帳を表す。架空の手動セッション1件が存在する。以下の関数は新しいプロセスで同じ台帳を開く。金額と秒数は例示用であり、実機の利用許可ではない。

```sh
lab=$(mktemp -d)
simulate_colab() {
  uv run --locked python -m tools.colab_lifecycle --lab "$lab" --scope sandbox-a "$@"
}
simulate_colab create --allow-mock --cu 1 --deadline "$(($(date +%s)+120))" --reserve 20
simulate_colab reconcile
simulate_colab stop
simulate_colab reconcile
```

順に `acknowledged`、`matched`、`manual_review`、`manual_review`。最後の2回は意図して終了コード1を返す。停止要求に正常応答があっても実際の停止と課金終了は確認できない。実行後の `$lab/operation.json` で `stop=acknowledged`、`termination=unconfirmed`、`billing=unknown` を確認する。`mock-server.json` には手動セッションだけが残る。これは模擬テスト用の正解データで、所有や停止の判定にツールは参照しない。

### 作成成功直後の応答消失

上の関数を使い、別の架空サーバーで試す。各行は終了コード1を想定する。

```sh
lab=$(mktemp -d)
simulate_colab create --allow-mock --cu 1 --deadline "$(($(date +%s)+120))" --reserve 20 --fault lost-after-save
simulate_colab reconcile --fault empty
simulate_colab reconcile
simulate_colab create --allow-mock --cu 1 --deadline "$(($(date +%s)+120))" --reserve 20
simulate_colab stop
```

作成は `unknown`、再作成は `blocked`。空表示の後で候補が見えても所有の証拠が足りない。`mock-calls.jsonl` の new は1回、stop は0回になる。`lost-before-save` は設定保存前の応答消失、`lost-stop` は停止処理後の応答消失を模擬する。照合時には `--fault auth`、`empty`、`unknown` で認証失敗・空表示・未知形式を再現できる。

## 操作の境界と復旧

- ローカルの信頼できる専用ディレクトリを使う。ファイルロックで同じ台帳を使うプロセスを直列化する。1環境1操作で、操作 ID の指定や台帳のリセットは提供しない。未解決のままスコープを変えても作成できない。別のディレクトリは別の模擬サーバーである。実機への転用にはアカウント単位で共有する台帳と排他が必要。
- 許可、正の有限 CU、絶対期限（Unix 秒）、停止用の正の余裕時間を作成前に確認する。保存後にも期限を確認する。予算や期限は開始条件のみで、自動停止や課金上限を保証しない。期限切れでも既存操作の照合と回収は可能。
- [読み取り検証](colab_probe.md) の空表示は認証失敗と区別できないことがある。この PoC では作成前の一覧が空表示の場合も作成を見送る。非空でも空き枠の証明にはならない。
- 作成前に識別情報、専用名、構成、時刻、上限、事前一覧、送信状態を一時ファイルに書き、fsync、置換、ディレクトリの fsync を行う。作成用の設定は操作 ID 配下に保存する。CLI の READY 応答、正常終了、専用設定内の単一の対応が揃い、事前に同じ endpoint がない場合だけ操作に endpoint を結び付ける。設定は判定後も保持する。
- 再起動時は同じ環境でまず `reconcile` を実行する。送信済みで応答の記録がない場合は未解決のままにする。候補の一致数と照合履歴を記録し、名前や一覧差分だけで所有とみなさない。設定の不一致や重複などの衝突があれば以後の停止を保留する。
- 初回の一覧反映が遅れている間は照合を保留する。一度一致した endpoint が停止要求前に非空一覧から消えた場合は、台帳に `identity_conflict=true` を保存する。同じ endpoint が再出現しても、再起動しても自動停止しない。空表示や取得失敗は消失の証拠にしない。Colab での endpoint 再利用は未確認で、観測の間に起きた入れ替わりは検出できない。
- `lost-before-save` で専用設定が残らなくても、操作に endpoint が結び付いていない間は、非空一覧と作成前の一覧との差分を `observations[].unverified_endpoints` に観測時刻 `at` とともに残す。差分なしは `[]`、差分を算出していない場合は `null`。他者のセッションも含み得るため、手動調査にだけ使う。再照会で候補が消えても過去の履歴は保持する。台帳はローカルで保護し、公開しない。
- `stop` は改めて専用設定と一覧を照合する。一覧と停止にはそれぞれ新しい空の設定を使う。既定の記録も作成時の記録も CLI の同期対象にしない。[0.8.1 の stop](https://github.com/googlecolab/google-colab-cli/blob/v0.8.1/src/colab_cli/commands/session.py#L394-L441) はローカル名を先に解決するため、空設定で endpoint だけを明示する。対象省略と一括停止は提供しない。停止送信前に状態を保存し、応答消失後も自動再送しない。
- [0.8.1 の assign](https://github.com/googlecolab/google-colab-cli/blob/v0.8.1/src/colab_cli/client.py#L436-L470) は一部の失敗で POST を既定で最大3回再試行する。模擬 CLI では `COLAB_CLI_ASSIGN_RETRIES=0` を渡す契約を検査する。ツールの作成呼び出し1回は実機の通信回数や割り当て件数を保証しない。

## 実機検証案（未承認・未実施）

1. 事前に対象アカウントとスコープ、構成、許容 CU、作成開始からの制限時間と停止用の余裕、監視者・回収者を合意し、明示的な許可を得る。有人で1件だけとする。この模擬コマンドに実機モードはない。[有人検証用の別エントリーポイント](colab_supervised.md) はレビューと試行ごとの許可が必要。
2. 作成前に独立した管理画面から対象アカウントの既存資源を記録し、回収担当者がアクセスできることを確認する。操作記録と秘密を含み得る専用設定は保護し、リポジトリや PR に載せない。CLI の版、認証先、内部再試行の抑制、識別子の一意性と再利用条件を確認できなければ開始しない。
3. 開始と同時に外部タイマーで監視し、停止余裕に入る前に回収に移る。CLI からの応答消失、監視断、課金反映遅延で上限を超える可能性がある。許容できない場合は実施しない。アカウント残高の差から個別消費を断定しない。
4. 監視が途切れたら担当者が別経路で管理画面を開く。再作成を禁止し、操作記録、アカウント、時刻、専用設定、資源固有 ID を照合する。所有が確定した1件だけを個別に回収する。名前だけ、一致候補が複数、識別子の再利用が疑われる場合は操作を止め、管理者・提供元へ調査を依頼する。
5. 停止要求への応答、提供元による対象の終了確認、課金終了の根拠と時刻を別々に記録する。空表示や一覧からの消失だけで解決扱いにしない。確認不能な項目は未解決として担当者に引き継ぎ、新規作成を再開しない。
