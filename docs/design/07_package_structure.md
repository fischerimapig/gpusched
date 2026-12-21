# 07　パッケージと通信

## 依存方向

[uv workspace](../../pyproject.toml) のルートは開発環境。4つの wheel を個別にビルドする。下記の「依存」はプロジェクト内のパッケージ依存を表す。

| パッケージ | 依存 | エントリーポイント |
| --- | --- | --- |
| [protocol](../../packages/protocol/pyproject.toml) | なし | ライブラリのみ |
| [client](../../packages/client/pyproject.toml) | protocol | `gpusched` |
| [core](../../packages/core/pyproject.toml) | protocol | `gpuschedd` |
| [runner](../../packages/runner/pyproject.toml) | protocol | `gpusched-runner` |

Core は YAML の読み取りに PyYAML を使う。ローカル版のデーモンは起動時に Runner を見つけられるか検査し、同じ Python 環境から `-I -m gpusched_runner` を実行する。Core の wheel 単体ではローカル実行に必要な Runner はインストールされない。Client には Core、Runner、クラウド SDK は不要。

## Client とデーモンの通信版 1

[Client._call](../../packages/client/src/gpusched_client/__init__.py) と [Service.request](../../packages/core/src/gpusched_core/__main__.py) の間は `GPUSCHED_HOME/daemon.sock` 上の1接続1要求。UTF-8 の JSON を1行で送り、1行で受け取る。フレーム上限は4 MiB。要求の読み取りと通常の Client 通信には10秒のタイムアウトがある。`wait` の応答待ちは無期限。

```json
{"version":1,"op":"submit","key":"demo-01","spec":{"name":"demo.py","source":"print(42)"}}
```

```json
{"version":1,"op":"wait","job_id":1}
```

成功応答の最上位キーは `result`。エラー応答は例えば `{"error":"JOB_NOT_FOUND"}`。CLI の `--json` は応答を SDK 側で展開した値を返す。

| op | パラメータ | 返却内容 |
| --- | --- | --- |
| submit | key、spec | 登録済み Job の状態 |
| queue | なし | 未終了の Job を ID 昇順で最大500件 |
| show / hold / release / cancel | job_id | 現在の状態。release は待機保留の解除 |
| wait | job_id | 終端または介入が必要な Job の状態 |
| logs | job_id | 通信では job_id と logs。SDK は文字列、CLI の JSON は両フィールド |
| artifacts | job_id | name、path、bytes、sha256 の配列 |
| journal | job_id | 最新100件までの詳細を古い順に返す |

`job_id` は正の整数。`event_sequence` は Job の直近イベント番号で、購読カーソルを指定する API はまだない。購読前に終了していても `wait` は最初の状態読み取りで返る。デーモン切断後は同じ ID で呼び直す。

### 結果を解釈する順序

1. 通信エラーなら送信済みの可能性を考える。登録の再送には前と同じキーと同じソースを使う。登録キーを自動生成した呼び出しを再度実行すると別のキーになる。
2. `requires_agent_action` が真なら [調査手順](10_journal.md) へ進む。`incident` は過去に異常があった印で、現在の介入要求とは独立している。
3. `status` で終端を確認する。`execution` の終了コード0だけでは成功を確定できない。`cleanup_complete` は未完了の調達行がないことを示し、登録直後でも真になり得る。
4. [CLI](../../packages/client/src/gpusched_client/__main__.py) の wait 終了コードは 0 が成功、1 が失敗または取消、2 が入力または通信エラー、3 が介入要求。

## Core と Runner

`attempts/<Attempt ID>/execution.json` に version、attempt_id、args、max_runtime を保存する。Runner は通信版とディレクトリ名の一致を確認する。結果は `result.json` の reason、exit_code、elapsed_ms。結果を読み取れる前に制御側が停止しても、同じディレクトリから照合する。各ファイルの意味は [処理シーケンス](09_execution_sequences.md) に示す。
