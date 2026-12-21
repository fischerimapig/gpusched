# gpusched

Colab、GCP、将来の RunPod を対象にした、エージェント向けの GPU ジョブスケジューラです。

**現在の版はローカルシミュレータです。** GPU の調達、速度、USD・CU の消費は模擬値です。スケジューラはクラウドに接続しません。投入した Python は実際にデーモンと同じユーザー権限で動き、ローカルファイルやネットワークにアクセスできます。信頼できるスクリプトだけを実行してください。

[設計の要約](docs/design.md) · [詳細設計と設計判断の一覧](docs/design/00_overview.md) · [検証済みの範囲](docs/design/11_testing_strategy.md)

## 最初のジョブ

Linux または macOS、Python 3.12、SQLite 3.37 以上、[uv](https://docs.astral.sh/uv/) を使います。リポジトリ直下で次のコマンドを実行します。

```sh
uv sync --locked
uv run gpuschedd
```

別のターミナルから同じリポジトリでジョブを登録します。

```sh
uv run gpusched submit examples/hello.py --min-vram 20GiB --artifact result.txt --json -- Alice
```

返された `job_id` が 1 の場合は次のように確認できます。

```sh
uv run gpusched queue
uv run gpusched wait 1 --json
uv run gpusched logs 1
uv run gpusched artifacts 1
uv run gpusched journal 1
```

`logs` に `Hello, Alice`、`artifacts` に回収先の絶対パスと SHA-256 が表示されます。`queue` は未終了のジョブを最大500件表示します。すぐに終わったジョブは `show 1` で確認できます。

- `hold ID` は待機中のジョブを保留、`release ID` は保留を解除します。`cancel ID` は停止を要求します。後処理の完了は `wait ID` で確認できます。
- 各コマンドは `--json` に対応します。`wait` の終了コードは成功 0、失敗・取消 1、通信・入力エラー 2、介入が必要な状態 3 です。デーモン再起動で通信が切れた場合は同じ ID で再度 `wait` できます。
- 既定のデータ保存先は `~/.gpusched` です。変更する場合は両方のターミナルで同じ短いパスを `GPUSCHED_HOME` に指定します。本人専用のディレクトリ（0700）を使ってください。
- Ctrl+C でデーモンを停止しても、起動済みの Runner は独立して動き続けます。停止したいジョブは先にキャンセルしてください。次回起動時に結果を照合します。

## フォールバックを試す

デーモンを一度止め、レベル0を空きなしに設定します。既定の USD 枠はデーモン・ジョブともに 0 です。次の例では両方に模擬予算を与えます。

```sh
uv run gpuschedd --unavailable 0 --budget-usd 5
```

別のターミナルから次のように投入すると、30秒後に模擬 Spot が候補に加わります。

```sh
uv run gpusched submit examples/hello.py --profile urgent --max-level 1 \
  --max-cost-usd 1 --min-vram 20GiB --artifact result.txt --max-queue-time 90
```

| プロファイル | Colab | Spot | Flex-start | Standard |
| --- | --- | --- | --- | --- |
| colab_only（既定） | 登録時 | 無効 | 無効 | 無効 |
| economy | 登録時 | 4時間後 | 6時間後 | 無効 |
| urgent | 登録時 | 30秒後 | 無効 | 60秒後 |

登録時からの経過時間で候補を解禁し、`--max-level` で上限を設定します。保留中も解禁時計は進みますが、`--max-queue-time` の秒数には保留時間を含めません。待機時間は既定で無制限です。

[模擬カタログ](packages/core/src/gpusched_core/catalog.yaml) の利用可能 VRAM を条件に使います。相対速度と `--estimated-seconds`（T4 基準）で候補の総費用を比較し、予約は `--max-runtime`（秒、既定3600）で計算します。CU はジョブの `--max-cu`（既定10）とデーモンの `--budget-cu`（既定100）で制限できます。全体枠は保存先ごとの累計消費に適用します。再起動時にも必要な上限を指定してください。

## Python SDK

```python
from gpusched_client import Client

client = Client()
job = client.submit(
    "examples/hello.py",
    args=["Alice"],
    artifacts=["result.txt"],
    min_vram="20GiB",
    idempotency_key="experiment-001",
)
print(client.wait(job["job_id"]))
```

同じキーで同一内容を再送すると同じジョブを返します。内容が変わると `IDEMPOTENCY_CONFLICT` になります。キーを省略すると毎回新規ジョブになります。

## 初版の範囲

- 同時実行は1件、模擬 GPU は1枚です。実行環境はデーモンと同じ Python 環境です。GPU の性能や CUDA API はエミュレートしません。
- 入力は UTF-8 の Python ファイル1個（512 KiB まで）です。内容を登録時に保存して専用作業ディレクトリで `job.py` として実行します。追加の引数は `--` の後に指定します。
- `--artifact` は複数指定できます。作業ディレクトリ直下の通常ファイルのみ、各16 MiBまでです。`logs` は標準出力と標準エラーを合わせた末尾64 KiBを返します。
- 詳細 Journal は最新100件を表示し、異常を記録したジョブは保持します。ソース、引数、ログ、成果物、DB はローカルに残ります。秘密情報を渡さないでください。
- 実クラウド、複数ジョブによる GPU の共有・再利用、チェックポイント再開、依存環境の自動構築は今後の対象です。

## 開発

```sh
uv run ruff check
uv run ruff format --check
uv run pytest -q
uv build --all-packages --wheel
```

実装を変更する際は、[安全条件](docs/design/01_requirements.md) と [状態遷移](docs/design/08_state_machines.md) を参照してください。実プロバイダの検証計画は [外部操作の契約](docs/design/03_abstractions.md) にまとめています。
