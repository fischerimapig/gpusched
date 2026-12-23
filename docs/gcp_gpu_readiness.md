# Compute Engine の初回 GPU 試験に向けた読み取り調査

[Issue #8 の調査条件](https://github.com/fischerimapig/gpusched/issues/8#issuecomment-7997116285) に基づく 2026-12-23 UTC の観測。**判定は「情報不足で保留」**。VM・ディスクの作成と削除を含むプロジェクト権限15項目を確認した。クレジットの適用範囲と自己負担の許容額が未確定。初回は読み取りのみで、追加調査では利用者の明示許可を受けて Cloud Resource Manager API だけを有効化した。IAM・請求設定の変更、割り当て申請、VM・ディスク・予約の作成は行っていない。

## 判断表

| 判定項目 | 調査結果 | 有人試験を計画する前に確認すること |
| --- | --- | --- |
| 請求と期限 | 請求先は紐付け済みで有効。有料移行済みであること、クレジット残額と有効期限を非公開で確認した。 | 利用者が対象サービス・SKU を確認する。試行日と期限、最新残額を照合し、対象外・超過・失効分の自己負担の可否を決める。 |
| API と権限 | Compute Engine API と Cloud Resource Manager API は有効。現在の認証主体で、下記のプロジェクト権限15項目と両地域の候補サブネットの利用権限を確認した。 | 採用イメージの利用権限、外部 IP の組織制約、サービスアカウントを付ける場合の権限を確認する。 |
| GPU とゾーン | **東京 asia-northeast1-b、g2-standard-4、標準 L4 × 1 の Spot 1台**が第一候補。必要な枠は照会時点で充足。実在庫は未確認。 | 実行直前に再照会。リージョン変更と中断リスクを許容できること。 |
| 費用と回収 | 東京15分の参考総額は Spot 約 0.131 USD、Standard 約 0.230 USD。クレジット適用前。 | 作業10分と起動・回収5分、削除遅延、通信を含む上限と監視・手動回収担当を決める。 |

## 請求条件の見分け方

[Free Trial と有料移行](https://docs.cloud.google.com/free/docs/free-cloud-features) を区別する。無料トライアル中は GPU を追加できない。有料移行後はこの制限が外れ、Welcome クレジットなら残額を当初の登録から90日以内に対象サービスへ適用できる。移行で期限が延びるわけではない。GPU は恒常的な Free Tier の対象外。残っているクレジットを Welcome と決めつけない。

[Cloud Billing のクレジット画面](https://docs.cloud.google.com/billing/docs/how-to/resolve-issues) で紐付く請求先を選び、種類・状態・利用範囲・残高・終了日を確認する。G2 の Spot と通常料金、ゾーン PD、外部 IPv4、データ転送を個別に照合する。導入済みの gcloud billing では個別クレジットの範囲を取得できなかった。対象費目は利用者の確認待ちで、見積もりからクレジットを差し引かない。請求先の [open](https://docs.cloud.google.com/billing/docs/reference/rest/v1/billingAccounts) と billingEnabled だけでは判別できない。対象外・失効後・残額を超える分は支払い手段への請求を見込む。

## 枠と確保見込み

[割り当て表](https://docs.cloud.google.com/compute/resource-usage) に基づき、上限から使用量を引いて必要数と比較した。実プロジェクトの数値は公開せず、充足可否を示す。欠落値はゼロ扱いしない。

| 枠 | 例の必要量 | Iowa と東京の結果 |
| --- | --- | --- |
| GPUS_ALL_REGIONS | 全世界で1枚 | 共有枠に余裕あり。両地域で同時に使えるという意味ではない |
| 通常 L4 | 各候補で1枚 | 両地域で NVIDIA_L4_GPUS の残枠あり。通常枠 `GPU_FAMILY:NVIDIA_L4` のディメンションは Console での再確認が必要 |
| Spot 専用 L4 | 1枚 | 両地域で PREEMPTIBLE_NVIDIA_L4_GPUS が明示され、残枠あり |
| CPU・VM | 4 vCPU、16 GiB、1台 | 両地域の INSTANCES は充足。G2 は CPU 枠の別途確保不要。PREEMPTIBLE_CPUS だけで不可と判定しない |
| PD と IP | pd-balanced 30 GiB、外部 IPv4 1個 | 両地域の SSD_TOTAL_GB と IN_USE_ADDRESSES は充足。両地域で照会したサブネットの利用・外部 IP 使用権限あり。組織制約は未確認 |

[Spot の割り当て規則](https://docs.cloud.google.com/compute/docs/instances/spot) では、専用枠が未申請・未付与の地域では通常枠を使う場合がある。専用枠の適用後は枯渇しても通常枠に切り替わらない。コミット用・仮想ワークステーション用を合算しない。Cloud Quotas API の有効化は行わず、Console の「IAM と管理 → 割り当てとシステム上限」で Compute Engine API、対象リージョン、GPU ファミリー NVIDIA_L4 を照合する。

[GPU 対応表](https://docs.cloud.google.com/compute/docs/regions-zones/gpu-regions-zones) と machine-types describe で6ゾーンの構成を確認。[Capacity Advisor](https://docs.cloud.google.com/compute/docs/instances/view-vm-availability) の照会時刻は UTC。公開用にスコアを高・中・低、推定時間を15分の要件への適否で示す。

| 地域 | ゾーン | 照会時刻 | obtainability | estimatedUptime と15分の比較 |
| --- | --- | --- | --- | --- |
| us-central1 | a | 14:56:06 | 中 | 不足 |
| us-central1 | b | 14:56:10 | 低 | 不足 |
| us-central1 | c | 14:56:12 | 低 | 不足 |
| asia-northeast1 | a | 14:56:45 | 低 | 不足 |
| asia-northeast1 | b | 14:56:46 | 高 | 充足 |
| asia-northeast1 | c | 14:56:48 | 高 | 不足 |

アイオワから始め、起動・回収を含む時間が足りないため同一構成を東京で比較した。東京 b だけが両条件に合うため N1 + T4 への変更は見送る。スコアは確保しやすさ、時間は大半の VM が中断まで動くと推定される下限。どちらも割り当て上限と独立で、確保や連続稼働の保証はない。東京への変更が不可ならアイオワを別時刻に再照会し、自動で Standard に切り替えない。

## 費用例

2026-12-23 確認、USD、税・割引・クレジット適用前の架空例。無料の Linux イメージ、起動2分、作業10分、回収3分、ゾーン pd-balanced 30 GiB、エフェメラル外部 IPv4 1個、有料転送0 GiB、追加サービスなし。VM は[原則最短1分、以降秒単位](https://cloud.google.com/products/compute/pricing)。[G2 の Standard](https://cloud.google.com/products/compute/pricing/accelerator-optimized) はリージョンを切り替えたオンデマンド価格。[Spot](https://cloud.google.com/spot-vms/pricing) は[リージョン別価格履歴](https://docs.cloud.google.com/compute/docs/instances/view-spot-preemption-price)の最新区間の公開定価を採用した。両地域とも区間末尾は同日 08:00 UTC。照会時刻そのものの確定単価ではなく、直前に更新が必要。どちらも GPU 込みで L4 を重ねて加算しない。

[PD 単価](https://cloud.google.com/compute/disks-image-pricing) は Iowa 0.000136986、東京 0.000178082 USD/GiB 時。[IPv4 単価](https://cloud.google.com/vpc/network-pricing) は Spot 0.0025、Standard 0.005 USD/時。費目ごとの時間を同じと仮定し、総額を (VM 時間単価 + 30 × PD 単価 + IPv4 時間単価) × 分数 / 60 + 通信費 で計算した。

| 地域・モデル | VM USD/時 | VM 15分 | PD 15分 | IPv4 15分 | 総額15分 | 追加5分 | 総額20分 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Iowa Spot | 0.423016 | 0.105754 | 0.001027 | 0.000625 | 0.107406 | 0.035802 | 0.143209 |
| Iowa Standard | 0.706832276 | 0.176708 | 0.001027 | 0.001250 | 0.178985 | 0.059662 | 0.238647 |
| 東京 Spot | 0.516068 | 0.129017 | 0.001336 | 0.000625 | 0.130978 | 0.043659 | 0.174637 |
| 東京 Standard | 0.907714004 | 0.226929 | 0.001336 | 0.001250 | 0.229514 | 0.076505 | 0.306019 |

端数は合計後に丸めた。実際に有料通信がある場合は宛先・階層別の転送単価 × GiB を加える。残存したディスクだけでも24時間で Iowa 約 0.099 USD、東京 約 0.128 USD が追加される。固定 IP、スナップショット、NAT は例に含めない。

## 読み取り調査の再現

既存の認証済み Bash 環境で非公開の端末を使う。各ブロックを順に実行し、エラーや設定変更の要求が出た経路は中止する。実行者・プロジェクト・請求先の識別情報、残高、期限、画面、ログを共有しない。既存 SDK の beta がない場合は導入せず、上記の Capacity Advisor と価格履歴の Console 手順を参照する。

```bash
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
export CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK=1
gcloud auth list --filter=status:ACTIVE --format='value(account)'
PROJECT_ID=$(gcloud config get-value project)
printf '%s\n' "$PROJECT_ID"
gcloud version
```

認証先と対象が一致している場合だけ続行する。

```bash
(
  set -eu
  : "${PROJECT_ID:?}"
  test "$PROJECT_ID" != '(unset)'
  gcloud billing projects describe "$PROJECT_ID" --format='value(billingEnabled)'
  billing=$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingAccountName)')
  test -n "$billing"
  gcloud billing accounts describe "${billing##*/}" --format='value(open)'
)
```

```bash
(
  set -eu
  : "${PROJECT_ID:?}"
  test "$PROJECT_ID" != '(unset)'
  enabled=$(gcloud services list --enabled --project="$PROJECT_ID" \
    --filter='config.name=compute.googleapis.com' --format='value(config.name)')
  test "$enabled" = compute.googleapis.com
  gcloud compute project-info describe --project="$PROJECT_ID" \
    --flatten='quotas[]' --filter='quotas.metric=GPUS_ALL_REGIONS' \
    --format='table(quotas.metric,quotas.limit,quotas.usage)'
  for region in us-central1 asia-northeast1; do
    gcloud compute regions describe "$region" --project="$PROJECT_ID" \
      --flatten='quotas[]' --format='table(quotas.metric,quotas.limit,quotas.usage)'
    for zone in "$region"-{a,b,c}; do
      gcloud compute machine-types describe g2-standard-4 --zone="$zone" \
        --project="$PROJECT_ID" --format='yaml(guestCpus,memoryMb,accelerators)'
      printf '%s %s\n' "$(date -u +%FT%TZ)" "$zone"
      gcloud beta compute advice capacity --project="$PROJECT_ID" \
        --region="$region" --zones="$zone" --provisioning-model=SPOT \
        --instance-selection-machine-types=g2-standard-4 --size=1 \
        --target-distribution-shape=any-single-zone \
        --flatten='recommendations[]' --format='yaml(recommendations.scores)'
    done
    gcloud beta compute advice capacity-history --project="$PROJECT_ID" \
      --region="$region" --machine-type=g2-standard-4 --provisioning-model=SPOT \
      --types=PRICE --format='yaml(priceHistory)'
  done
)
```

価格履歴の interval と listPrice を確認し、USD の units + nanos / 10⁹ を使う。表示がない価格・見込み・枠は未確認とする。

## 追加調査で確認した権限

初回のプロジェクト権限照会は SERVICE_DISABLED で中止した。追加調査では対象を照合して Cloud Resource Manager API を有効化し、反映後に SDK から [projects.testIamPermissions](https://docs.cloud.google.com/resource-manager/reference/rest/v1/projects/testIamPermissions) を実行した。現在の認証主体に対して照会した15項目すべてが応答に含まれた。

| 対象 | 確認済みの権限（接頭辞に各操作名を連結） |
| --- | --- |
| `compute.instances.` | `create`、`get`、`list`、`delete`、`stop`、`setMetadata`、`setLabels` |
| `compute.disks.` | `create`、`get`、`list`、`delete`、`use` |
| `compute.subnetworks.` | `use`、`useExternalIp` |
| `compute.zoneOperations.` | `get` |

再確認する場合は、既に API が有効な環境で上記リンクの API Explorer を開く。対象プロジェクトを resource に指定し、表の完全な権限名を permissions 配列に入れ、返った集合と照合する。実行主体が CLI と同じか確認する。照会失敗と、成功応答に含まれない権限を区別する。

[個別リソースの権限照会](https://docs.cloud.google.com/compute/docs/access/managing-access-to-resources) では、東京とアイオワで既存サブネットを各1件調べ、`compute.subnetworks.get`、`use`、`useExternalIp` を確認した。別のサブネットを使う場合は再照会する。

```bash
(
  set -eu
  : "${PROJECT_ID:?}" "${REGION:?}" "${SUBNET:?}"
  gcloud compute networks subnets test-iam-permissions "$SUBNET" \
    --project="$PROJECT_ID" --region="$REGION" \
    --permissions=compute.subnetworks.get,compute.subnetworks.use,compute.subnetworks.useExternalIp
)
```

公開 Debian 12 イメージは READY と確認できたが、個別照会では `compute.images.get` と `compute.images.useReadOnly` が応答に含まれなかった。採用イメージの利用可否は未確定。サービスアカウントを付ける場合はそのアカウントに対する `iam.serviceAccounts.actAs` も別途確認する。プロジェクト権限の確認だけでは、組織ポリシーや対象固有の条件を含めた実際の作成・回収の成功は保証できない。

## 次回の回収計画（未承認・未実施）

1. 請求、権限、対象地域、最新価格、停止遅延を見込んだ自己負担許容額に合意してから、別途作成・課金の許可を得る。[通知専用の予算](https://docs.cloud.google.com/billing/docs/how-to/budgets) では支出を強制停止できない。
2. 作成前に操作 ID、予定名、既存資源、回収担当を記録し独立タイマーを起動する。次回設定案は [最大実行時間](https://docs.cloud.google.com/compute/docs/instances/limit-vm-runtime) 900秒、終了動作 DELETE、ブートディスク自動削除、再起動なし。Spot 既定の STOP に任せない。VM 側の時間と作成要求からの経過時間は別に監視する。
3. 取得した VM とディスクの固有 ID を記録し、作成要求から12分以内に作業を終えて残り3分を回収に充てる。応答消失・中断時は自動再作成せず、担当者が操作履歴と対象を照合する。
4. 終了操作の完了と VM の消失を確認し、Compute Engine のディスク一覧、VPC の IP アドレス一覧で対象ディスクと外部 IP の残存を調べる。所有不明なら削除せず管理者へ引き継ぐ。後日、請求レポートで期間・プロジェクト・SKU ごとに利用料とクレジットを確認する。反映前はゼロと判定しない。
