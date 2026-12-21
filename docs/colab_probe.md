# Colab CLI 読み取り検証

[Issue #2](https://github.com/fischerimapig/gpusched/issues/2) の結果。判定の前提は[外部操作の契約](design/03_abstractions.md)と[公開情報の扱い](design/12_security.md)を参照。

## 再現手順

リポジトリ直下で実行する。通常の CI は架空のデータだけを使い、Colab CLI も認証も不要。

```sh
uv sync --locked --all-packages
uv run --locked pytest -q tests/test_colab_probe.py
```

実機では認証済みの Google Colab CLI を PATH に置く。グローバルと各コマンドのヘルプで形式を確認し、次の順で実行する。失敗したらそこで止める。

```sh
colab --help
colab version --help
colab usage --help
colab sessions --help
uv run --locked python tools/colab_probe.py version &&
uv run --locked python tools/colab_probe.py usage &&
uv run --locked python tools/colab_probe.py sessions
```

ツールは毎回版を照合し、対応版だけで指定の読み取りを実行する。標準入力は閉じ、タイムアウトは各プロセス20秒。CLI 自身が既存認証を更新したり認証コードを要求したりする場合がある。ツールはコードを渡さず、ログインや再試行を行わない。

`sessions` はローカル記録を同期し、古い項目を削除することがある。検証ツールではこのコマンドだけ `colab --config <一時ディレクトリ>/sessions.json sessions` で実行する。既定の記録はコピーせず、終了時に一時ディレクトリを破棄する。ローカル名が `?` でも正規の行なら非空と扱う。認証診断の検索からは正規のセッション行だけを除き、標準エラーの認証診断を優先する。

### 版の照合後に unknown_format になる場合

CLI 0.8.1 では `version` は更新通知の対象外だが、`usage` と `sessions` の標準出力には更新案内が混ざることがある。両方とも通知付きの模擬入力で `unknown_format` となることを確認した。取得失敗を見落とさないため、未知の行を読み飛ばさず、CU や一覧の判断を保留する。

## 実機確認（2026-12-21 UTC）

公式 CLI 0.8.1 では3コマンドともヘルプに JSON・CSV 等の出力指定がなく、人向けテキストを確認した。検証ツールが出す JSON にはコマンド、版、観測時刻、判定、CU 各値の有無だけを含める。

| コマンド | 確認結果 | 解釈の限界 |
| --- | --- | --- |
| version | Version 行から 0.8.1 を取得 | 他の版は未検証のため停止 |
| usage | Current balance（CU）、Usage rate（CU/時）、Active assignments（件数）を取得 | 残量・速度はアカウント単位で小数第2位までの表示。ジョブ別の確定額や GPU 在庫は不明 |
| sessions | 空を示すメッセージを確認（reported_empty） | 列挙漏れ、資源の消失、空き枠を判定できない |

OS キーリングの読み書き警告があった。これは既知の警告として扱う。認証の永続性は未確認。0.8.1 の colab_cli/common.py の sync_sessions はローカル記録がない場合、一覧照会の SystemExit を空配列に変換する。終了コードが成功でも認証エラーや未知の標準エラーを優先する。診断が残らない場合は真の空一覧と区別できない。終了コード0は表示の解釈成功だけを意味する。

## 模擬確認と未確認事項

- 架空の残量 0.00 CU は表示上のゼロとして保持する。既知の行が欠ける場合は partial として欠損値を None にし、終了コード1を返す。異なる単位、重複、未知の行は解釈しない。実際の欠損形式は未確認。
- 非空は 0.8.1 の commands/session.py の表示処理を元に模擬した。ローカル名、endpoint、Hardware、Shape、Variant が並ぶ。名前は endpoint で照合し、対応がなければ ? になる。名前の有無や一致だけで手動作成と管理対象を区別できない。実機での非空や識別子の安定性は未確認。
- 未認証、タイムアウト、非ゼロ終了、空出力、未知の形式を模擬した。いずれも失敗として終了し、残量不足・在庫・所有の判断には使わない。実環境で意図的な障害は起こしていない。

## 次の調達 PoC に進む条件

課金の許可、CU 上限、実行時間上限、監視と停止の担当を決める。作成前に操作 ID と対象スコープを記録し、返された資源固有 ID と照合する手順を用意する。応答消失時は再作成せず、所有を確認できない場合は自動解放せず手動確認に移す。実機での作成・停止、GPU 確保、リモート実行、デーモン統合は今回の対象外。
