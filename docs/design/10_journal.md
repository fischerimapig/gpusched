# 10　Journal と調査手順

## 残る情報

[Store.event](../../packages/core/src/gpusched_core/store.py) は `events` に Job ID、Unix ミリ秒、イベント名を書き、同じ連番で `journal` に詳細 JSON を保存する。連番は全 Job 共通なので、ある Job で番号が飛ぶことがある。時刻が同じ場合も連番で順序を追える。

`gpusched journal 1 --json` の応答例を示す。既定の `colab_only` で登録した場合の先頭2件で、時刻と識別子は架空。

```json
[
  {"sequence":1,"at_ms":1000,"event":"SUBMITTED","detail":{}},
  {
    "sequence": 2,
    "at_ms": 1100,
    "event": "DISPATCHED",
    "detail": {
      "operation": "00000000000000000000000000000001",
      "offering": "colab-t4",
      "excluded": {
        "gcp-spot-l4": "POLICY",
        "gcp-spot-a100": "POLICY",
        "gcp-flex-a100": "POLICY",
        "gcp-standard-a100": "POLICY"
      }
    }
  }
]
```

| 調べたいこと | 見るイベントと記録 |
| --- | --- |
| 何を待っているか | WAITING の until と excluded、UNAVAILABLE の offering と until |
| 除外理由は何か | REJECTED または DISPATCHED の excluded。理由は [選定の順序](05_data_models.md) に対応 |
| 調達と実行が対応するか | DISPATCHED の operation、ACQUIRED の handle と recovered、ALLOCATED の attempt |
| 終了処理のどこまで進んだか | FINALIZING の result、COLLECTION_FAILED、RELEASING の outcome、RELEASED の operation、終端の reason |
| いつ希望が変わったか | HOLD、RUN、CANCEL。終端の CANCELLED とは別のイベント |

## 保存期間

通常の詳細は、終了時刻から24時間以上経過し、`incident=0` の場合に削除対象になる。デーモンが起動後の最初のループと以後約10分ごとに処理する。イベント、状態、利用額、作業ファイルはこの処理で消えない。CLI で取得できるのは詳細が残っている最新100件まで。

前回の異常停止時に未終了だった Job、照合で確保を確認した Job、調達・実行・解放の成否不明、回収中の I/O エラーには `incident` が立つ。その後成功しても自動削除の対象外となる。ユーザーコードの非ゼロ終了や入力条件による拒否だけでは保持されない。

## 介入を求められたら

Job ID が1の場合は、同じ `GPUSCHED_HOME` を使う端末で次の順に確認する。

```sh
uv run gpusched show 1 --json
uv run gpusched journal 1 --json
uv run gpusched logs 1 --json
uv run gpusched artifacts 1 --json
```

`show` の `reason`、`requires_agent_action`、`cleanup_complete`、`usage` を照合する。`logs` は `run.log` の末尾64 KiB。Runner 自体の標準エラーは `attempts/<Attempt ID>/runner.log` に残る。ログには私的情報が含まれ得るため、調査はローカルで行う。

| reason | 確認するもの | 復旧時の注意 |
| --- | --- | --- |
| ACQUISITION_UNKNOWN | 操作 ID、確保の照合結果、予約額 | デーモンは照合を続ける。新しいキーで同じ Job を投入しない |
| EXECUTION_UNKNOWN | Attempt ID と [開始・結果の記録](09_execution_sequences.md)、実プロセスの状態 | PID 単独では同一性を確認できない。開始記録を消さない。初版には手動で結果を確定するコマンドがない |
| RELEASE_UNKNOWN | 操作 ID、ハンドル、RELEASED の有無 | 同一操作で再試行する。予約を手で減らさない |

`wait` は介入要求で終了コード3を返す。再照合で解消したかは `show` を再取得して確認する。証拠が得られなければ実行枠が止まり続ける。DB やマーカーの直接編集による復旧はサポートしていない。

## 拡張案　異常記録の保護

共有資源を導入すると Job 単位のフラグだけでは関連記録を保護できない。異常検出時に操作・資源・参加 Job と該当期間の記録への参照を確定し、保護中は削除しない。外部保存先へ移す場合は件数とハッシュを照合し、移行完了前の障害から再開できるようにする。
