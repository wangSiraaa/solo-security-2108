#!/usr/bin/env bash
# 馆外补听席端到端演练（方案二：按场段独立校读 + 来源对照，现场只拼当前有据版）。
#
# 剧情覆盖题面全部检查点：
#   1. 正常会话两席真实显示并出查看回单；
#   2. 补听窗口按资格收到可打开的公开文字导览文件（带场段/版本编号 + 送达回执）；
#   3. 末段临开窗正式换词，旧席只停在上一版 -> 新稿来源证据不足，来源岗拒认；
#   4. 同一份两场内预约只余一个单段校位：远端观众先取未换的另一段 + 真实欠发状态；
#   5. 恢复旧席对当版收看、同文确认、来源核验、用掉最后校位；
#   6. 远端整单拼齐送达并经观众签名回执，整单兑现时间可查；旧拼接记录可重验；
#   7. 只撤窗口观众对其中一段的补听权 -> 该段不得随合稿邮出；
#   8. 既有同文证明与旧显示回单仍可独立验证。
#
# 不依赖网络或第三方包；全部状态落在 runtime/supplement/（已被 .gitignore 忽略）。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
A="$HERE/bin/simulcast-access"
D="$HERE/bin/supplement-desk"
NV="$HERE/bin/new-viewer"
OV="$HERE/bin/old-viewer"
R="$HERE/runtime/supplement"
DATE="2026-12-03"
REV2="$HERE/director_inputs/revision-SUB-102-v2.txt"

REMOTE="AUD-REMOTE-01"
WINDOW="AUD-WINDOW-01"
RES_REM="RES-20261203-REMOTE-01"
RES_WIN="RES-20261203-WINDOW-01"
DESG="DESG-20261203-01"

T101="今晚联播准时开始；馆外补听席同步提供公开文字导览。"
T102_OLD="末段旧词：船队今夜按原航线返航，点灯为号。"
T103="加映素材段 SUB-103：本场唱段之间的江岸背景说明，供补听导览选段。"

section() { printf '\n\n================ %s ================\n' "$1"; }

assert_contains() {
  local f="$1" needle="$2"
  if ! grep -Fq "$needle" "$f"; then
    echo "断言失败: $f 中缺少文本: $needle" >&2
    exit 1
  fi
}

assert_not_contains() {
  local f="$1" needle="$2"
  if grep -Fq "$needle" "$f"; then
    echo "断言失败: $f 不应包含文本: $needle" >&2
    exit 1
  fi
}

# 预期命令以策略拒绝(exit=2)且 stderr 含指定错误码/片段。
expect_reject() {
  local needle="$1"; shift
  set +e
  "$@" >/tmp/supplement-demo-expected-failure.out 2>&1
  local code=$?
  set -e
  if [[ $code -eq 0 ]]; then
    echo "错误：本应被策略拒绝，却成功执行: $*" >&2
    cat /tmp/supplement-demo-expected-failure.out >&2
    exit 1
  fi
  if ! grep -q "$needle" /tmp/supplement-demo-expected-failure.out; then
    echo "错误：拒绝输出缺少 '$needle': $*" >&2
    cat /tmp/supplement-demo-expected-failure.out >&2
    exit 1
  fi
  echo "[预期拒绝 exit=$code] $(tail -n 1 /tmp/supplement-demo-expected-failure.out)"
}

# 从 --format json 的标准输入取一个字段：jf <字段名>
jf() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }

rm -rf "$R"
mkdir -p "$R/decoy"

section "1. 初始化联播根并建立本期直接共同文字约定"
"$A" init --root "$R" --force
"$A" login --root "$R" --seat new-1
"$A" login --root "$R" --seat old-1
"$A" negotiate --root "$R" \
  --consent "$R/trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"

section "2. 场记指定补听素材场段（SUB-101/SUB-102 为两预约段，SUB-103 为额外素材）"
"$D" designate --root "$R" --date "$DATE" --designation-id "$DESG" \
  --segments SUB-101,SUB-102,SUB-103

section "3. 正常会话：三段正文真实送播，两席真实显示并生成签名查看回单"
"$A" send --root "$R" --sequence SUB-101 --version 1 --text "$T101"
"$A" send --root "$R" --sequence SUB-102 --version 1 --text "$T102_OLD"
"$A" send --root "$R" --sequence SUB-103 --version 1 --text "$T103"
for M in MSG-SUB-101-v1 MSG-SUB-102-v1 MSG-SUB-103-v1; do
  "$NV" view "$M" --root "$R" >/dev/null
  "$OV" view "$M" --root "$R" >/dev/null
done
"$A" confirm-same-text --root "$R" --sequence SUB-101 --version 1 | tail -n 2
"$A" confirm-same-text --root "$R" --sequence SUB-102 --version 1 | tail -n 2
"$A" confirm-same-text --root "$R" --sequence SUB-103 --version 1 | tail -n 2
echo "两席查看回单目录: $R/seats/{new-1,old-1}/receipts/"
ls "$R/seats/old-1/receipts/"

section "4. 登记两份已售补听预约（每份含两个场段）与当晚 3 个单段校位"
"$D" register --root "$R" --audience "$REMOTE" --name "远端观众·阿远" \
  --date "$DATE" --segments SUB-101,SUB-102 \
  --reservation-id "$RES_REM" --channel remote
"$D" register --root "$R" --audience "$WINDOW" --name "窗口观众·小馆" \
  --date "$DATE" --segments SUB-101,SUB-102 \
  --reservation-id "$RES_WIN" --channel window
"$D" slots --root "$R" --capacity 3

section "5. 来源岗逐段核验（只认真实回单+本场证明）；两段预约段各占一个校位完成校读"
for S in SUB-101 SUB-102 SUB-103; do
  "$D" source-check --root "$R" --segment "$S" --version 1 --date "$DATE" | head -n 1
done
"$D" proofread --root "$R" --segment SUB-101 --version 1 | head -n 1
"$D" proofread --root "$R" --segment SUB-102 --version 1 | head -n 1
"$D" slots --root "$R"

section "6. 补听窗口按资格收到第一份可打开的公开文字导览（v1 合稿）并签收"
ASM_WIN_1_JSON="$("$D" assemble --root "$R" --audience "$WINDOW" --date "$DATE" --format json)"
ASM_WIN_1="$(printf '%s' "$ASM_WIN_1_JSON" | jf assembly_id)"
echo "拼接记录: $ASM_WIN_1 (complete=$(printf '%s' "$ASM_WIN_1_JSON" | jf complete))"
"$D" deliver --root "$R" --assembly "$ASM_WIN_1"
"$D" ack --root "$R" --delivery "DEL-$ASM_WIN_1"
GUIDE_WIN_1="$R/supplement/outbox/$WINDOW/GUIDE-$ASM_WIN_1.guide.txt"
test -s "$GUIDE_WIN_1"
assert_contains "$GUIDE_WIN_1" "导览编号: GUIDE-$ASM_WIN_1"
assert_contains "$GUIDE_WIN_1" "场段编号: SUB-101"
assert_contains "$GUIDE_WIN_1" "版次编号: v1"
assert_contains "$GUIDE_WIN_1" "场段编号: SUB-102"
assert_contains "$GUIDE_WIN_1" "$T102_OLD"
echo "----- 窗口收到的正文文件（可直接打开）: $GUIDE_WIN_1 -----"
cat "$GUIDE_WIN_1"

section "7. 临开窗末段正式更换：SUB-102 v2 导播亲改；新席真看新词，旧席仍停在 v1"
cat > "$R/decoy/便签-SUB-102-v2.txt" <<'EOF'
便签（非正式旁证）：SUB-102 新词就写“船队照旧返航，不必改道”。
EOF
cat > "$R/decoy/old-seat-undisplayed-SUB-102-v2.txt" <<'EOF'
旧席草稿（从未在旧席屏幕实际显示，也没有该版签名回单）：
末段修订草稿旁证文本，按规则不得进入补听导览来源。
EOF
"$A" send --root "$R" --sequence SUB-102 --version 2 \
  --body-file "$REV2" --kind director-revision \
  --note "场记备注：导播亲写末段改词，仅新席可见；补听导览只能取两席同文核对后的观众正文。"
"$NV" view MSG-SUB-102-v2 --root "$R" | tail -n 1
echo "旧席 SUB-102 最新实际显示状态（应仍为 v1）:"
python3 -c 'import json; s=json.load(open("'"$R"'/seats/old-1/state/viewed.json")); print(json.dumps(s["latest_by_sequence"]["SUB-102"], ensure_ascii=False))'

section "8. 新稿来源证据不足：来源岗拒认 v2；同文确认同样被 VERSION_SKEW 拒绝"
expect_reject "SOURCE_EVIDENCE_INSUFFICIENT" \
  "$D" source-check --root "$R" --segment SUB-102 --version 2 --date "$DATE"
expect_reject "VERSION_SKEW" \
  "$A" confirm-same-text --root "$R" --sequence SUB-102 --version 2
if [[ -e "$R/supplement/source/SRC-SUB-102-v2.source-check.json" ]]; then
  echo "错误：证据不足时不应写出 v2 来源核验单" >&2; exit 1
fi
echo "旁证文件确实存在但本流程从不读取: $R/decoy/"
ls "$R/decoy/"

section "9. 两场内预约只余一个单段校位：远端此刻先取未换的 SUB-101，并收到真实欠发状态"
ASM_REM_1_JSON="$("$D" assemble --root "$R" --audience "$REMOTE" --date "$DATE" --format json)"
ASM_REM_1="$(printf '%s' "$ASM_REM_1_JSON" | jf assembly_id)"
REM1_COMPLETE="$(printf '%s' "$ASM_REM_1_JSON" | jf complete)"
echo "拼接记录: $ASM_REM_1 (complete=$REM1_COMPLETE)"
[[ "$REM1_COMPLETE" == "False" ]]
printf '%s' "$ASM_REM_1_JSON" | python3 -c '
import json,sys
a=json.load(sys.stdin)
assert [s["sequence"] for s in a["segments"]] == ["SUB-101"], a["segments"]
ex={e["sequence"]:e["reason"] for e in a["excluded"]}
assert ex.get("SUB-102")=="SOURCE_EVIDENCE_INSUFFICIENT", ex
print("拼接策略断言通过: 只拼 SUB-101-v1；SUB-102 以 SOURCE_EVIDENCE_INSUFFICIENT 如实排除")
'
"$D" deliver --root "$R" --assembly "$ASM_REM_1" --channel remote
"$D" ack --root "$R" --delivery "DEL-$ASM_REM_1"
GUIDE_REM_1="$R/supplement/outbox/$REMOTE/GUIDE-$ASM_REM_1.guide.txt"
SF_REM_1="$R/supplement/outbox/$REMOTE/SF-$ASM_REM_1.欠发状态回执.txt"
test -s "$GUIDE_REM_1" && test -s "$SF_REM_1"
assert_contains "$GUIDE_REM_1" "场段编号: SUB-101"
assert_contains "$GUIDE_REM_1" "$T101"
assert_not_contains "$GUIDE_REM_1" "场段编号: SUB-102"
assert_not_contains "$GUIDE_REM_1" "风起转向，船队改走南水道"
assert_contains "$SF_REM_1" "SUB-102"
assert_contains "$SF_REM_1" "SOURCE_EVIDENCE_INSUFFICIENT"
echo "----- 远端先收到的单段导览: $GUIDE_REM_1 -----"
cat "$GUIDE_REM_1"
echo "----- 随件真实欠发状态回执: $SF_REM_1 -----"
cat "$SF_REM_1"
"$D" status --root "$R" --reservation "$RES_REM" | sed -n '1,8p'

section "10. 恢复旧席对当版 v2 的实际收看，补齐同文确认与来源核验"
"$OV" view MSG-SUB-102-v2 --root "$R" | tail -n 1
"$A" confirm-same-text --root "$R" --sequence SUB-102 --version 2 | tail -n 2
"$A" verify-proof "$R/access/proofs/MSG-SUB-102-v2.same-text.proof.json" --root "$R" | tail -n 2
"$D" source-check --root "$R" --segment SUB-102 --version 2 --date "$DATE" | head -n 1

section "11. 用掉最后一个单段校位校读受影响的 SUB-102 v2；再申请新校位被拒；旧拼接可重验"
"$D" slots --root "$R"
"$D" proofread --root "$R" --segment SUB-102 --version 2 | head -n 1
"$D" slots --root "$R"
expect_reject "PROOFREAD_SLOTS_EXHAUSTED" \
  "$D" proofread --root "$R" --segment SUB-103 --version 1
# 同版重复校读是幂等的，不再占新校位。
"$D" proofread --root "$R" --segment SUB-102 --version 2 | grep -q "PR-SUB-102-v2"
"$D" reverify --root "$R" --assembly "$ASM_WIN_1" | tail -n 1
"$D" reverify --root "$R" --assembly "$ASM_REM_1" | tail -n 1
"$A" verify-proof "$R/access/proofs/MSG-SUB-102-v1.same-text.proof.json" --root "$R" | tail -n 1
test -f "$R/seats/old-1/receipts/MSG-SUB-102-v1.receipt.json"
echo "旧 v1 同文证明与旧席 v1 显示回单仍在且可验证。"

section "12. 远端整单兑现：拼入现在有据的 SUB-102 v2，出完整合稿、送达并取得观众签名回执"
ASM_REM_2_JSON="$("$D" assemble --root "$R" --audience "$REMOTE" --date "$DATE" --format json)"
ASM_REM_2="$(printf '%s' "$ASM_REM_2_JSON" | jf assembly_id)"
[[ "$(printf '%s' "$ASM_REM_2_JSON" | jf complete)" == "True" ]]
printf '%s' "$ASM_REM_2_JSON" | python3 -c '
import json,sys
a=json.load(sys.stdin)
labels=[s["sequence"]+"-v"+str(s["version"]) for s in a["segments"]]
assert labels == ["SUB-101-v1","SUB-102-v2"], labels
assert a["excluded"] == [], a["excluded"]
print("完整拼接断言通过: SUB-101-v1 + SUB-102-v2（换词只重校受影响段）")
'
"$D" deliver --root "$R" --assembly "$ASM_REM_2" --channel remote | grep -E "导览已送达|可打开正文文件|送达记录"
"$D" ack --root "$R" --delivery "DEL-$ASM_REM_2" | head -n 2
GUIDE_REM_2="$R/supplement/outbox/$REMOTE/GUIDE-$ASM_REM_2.guide.txt"
test -s "$GUIDE_REM_2"
assert_contains "$GUIDE_REM_2" "场段编号: SUB-101"
assert_contains "$GUIDE_REM_2" "版次编号: v1"
assert_contains "$GUIDE_REM_2" "场段编号: SUB-102"
assert_contains "$GUIDE_REM_2" "版次编号: v2"
assert_contains "$GUIDE_REM_2" "风起转向，船队改走南水道"
assert_not_contains "$GUIDE_REM_2" "$T102_OLD"
# 核“真正送到谁手”：送达记录由补听席签名，观众回执由该观众专属钥匙签名，文件摘要一致。
PYTHONPATH="$HERE" python3 - <<PY
import json
from pathlib import Path
from subtitle_sim.common import Store, verify_doc
R = Path("$R")
store = Store(R)
dlv = json.loads((R/"supplement/deliveries/$REMOTE/DEL-$ASM_REM_2.delivery.json").read_text(encoding="utf-8"))
ack = json.loads((R/"supplement/deliveries/$REMOTE/DEL-$ASM_REM_2.ack.json").read_text(encoding="utf-8"))
aud_ring = json.loads((R/"supplement/registry/audience-keyring.json").read_text(encoding="utf-8"))
assert verify_doc(dlv, store.public_for("supplement")), "送达记录补听席签名无效"
assert verify_doc(ack, aud_ring["audiences"]["$REMOTE"]), "观众签收签名无效"
out = R / dlv["outbox_path"]
assert __import__("hashlib").sha256(out.read_bytes()).hexdigest() == dlv["guide_sha256"]
assert ack["audience_id"] == "$REMOTE" and dlv["audience_id"] == "$REMOTE"
print(f"DELIVERY_CHAIN_OK: {dlv['delivery_id']} 送达 {dlv['audience_id']}，"
      f"补听席送达签名 + 观众 {ack['ack_id']} 签收签名 + 导览摘要全部核验通过；签收时间 {ack['received_at']}")
PY
"$D" status --root "$R" --reservation "$RES_REM" | sed -n '1,10p'
"$D" reverify --root "$R" --assembly "$ASM_REM_2" | tail -n 1

section "13. 只撤窗口观众对 SUB-102 一段的补听权：新合稿必须排除该段，不得随合稿邮出"
"$D" revoke --root "$R" --audience "$WINDOW" --date "$DATE" --segment SUB-102 \
  --reason "样例：观众当日退订末段，仅保留 SUB-101 补听权"
ASM_WIN_2_JSON="$("$D" assemble --root "$R" --audience "$WINDOW" --date "$DATE" --format json)"
ASM_WIN_2="$(printf '%s' "$ASM_WIN_2_JSON" | jf assembly_id)"
printf '%s' "$ASM_WIN_2_JSON" | python3 -c '
import json,sys
a=json.load(sys.stdin)
assert [s["sequence"] for s in a["segments"]] == ["SUB-101"], a["segments"]
ex={e["sequence"]:e["reason"] for e in a["excluded"]}
assert ex.get("SUB-102")=="ENTITLEMENT_REVOKED", ex
print("撤权拼接断言通过: 合稿仅含 SUB-101-v1；SUB-102 以 ENTITLEMENT_REVOKED 排除")
'
"$D" deliver --root "$R" --assembly "$ASM_WIN_2" --channel window | grep -E "导览已送达|可打开正文文件"
"$D" ack --root "$R" --delivery "DEL-$ASM_WIN_2" | head -n 1
GUIDE_WIN_2="$R/supplement/outbox/$WINDOW/GUIDE-$ASM_WIN_2.guide.txt"
test -s "$GUIDE_WIN_2"
assert_contains "$GUIDE_WIN_2" "场段编号: SUB-101"
assert_contains "$GUIDE_WIN_2" "$T101"
assert_not_contains "$GUIDE_WIN_2" "场段编号: SUB-102"
assert_not_contains "$GUIDE_WIN_2" "版次编号: v2"
assert_not_contains "$GUIDE_WIN_2" "风起转向，船队改走南水道"
echo "----- 撤权后实际邮给窗口观众的合稿（不得含 SUB-102）-----"
cat "$GUIDE_WIN_2"
"$D" status --root "$R" --audience "$WINDOW" | sed -n '1,12p'

section "14. 既有同文确认、旧显示回单与全部旧拼接记录仍可查、可重验"
for P in MSG-SUB-101-v1 MSG-SUB-102-v1 MSG-SUB-102-v2 MSG-SUB-103-v1; do
  "$A" verify-proof "$R/access/proofs/$P.same-text.proof.json" --root "$R" | tail -n 1
done
test -f "$R/seats/new-1/receipts/MSG-SUB-102-v1.receipt.json"
test -f "$R/seats/old-1/receipts/MSG-SUB-102-v1.receipt.json"
for ASM in "$ASM_WIN_1" "$ASM_WIN_2" "$ASM_REM_1" "$ASM_REM_2"; do
  "$D" reverify --root "$R" --assembly "$ASM" | tail -n 1
done

section "演示完成：产物归宿"
cat <<EOF
运行根: $R

公开导览件（人读 UTF-8 文本，带场段/版本编号）:
  $R/supplement/guides/GUIDE-ASM-*.guide.txt
  观众投递/窗口实际收件目录: $R/supplement/outbox/<观众>/
送达记录与回执:
  $R/supplement/deliveries/<观众>/DEL-*.delivery.json（补听席签名送达记录）
  $R/supplement/deliveries/<观众>/DEL-*.ack.json（观众签名收回执）
  $R/supplement/deliveries/<观众>/DEL-*.送达回执.txt（人读回执）
欠发状态回执:
  $R/supplement/shortfalls/SF-*.shortfall.json 与 outbox 内“欠发状态回执.txt”
资格台账/撤权事件:
  $R/supplement/entitlements/<观众>.ledger.json 与 events.jsonl
来源核验单: $R/supplement/source/SRC-<场段>-v<版>.source-check.json
校读记录/校位台账:
  $R/supplement/proofread/records/PR-<场段>-v<版>.proofread.json
  $R/supplement/proofread/slots.json
拼接记录（均可 reverify 重验）: $R/supplement/assemblies/ASM-*.assembly.json
联播既有证明与回单（继续可 verify-proof）:
  $R/access/proofs/MSG-*.same-text.proof.json
  $R/seats/{new-1,old-1}/receipts/MSG-*.receipt.json

关键结论:
  - 远端预约 RES-$RES_REM 的两个场段在 SUB-102 v2 证据/校读补齐后，
    于 DEL-$ASM_REM_2 经观众签收时整单兑现（见 status 的 fulfilled_at）。
  - 窗口观众 $WINDOW 在撤权后收到的 ASM_WIN_2 合稿只含 SUB-101；
    SUB-102 被 ENTITLEMENT_REVOKED 排除，未随合稿邮出。
  - 旧 v1 同文证明、旧席 v1 回单与 ASM_WIN_1/ASM_REM_1 旧拼接均仍可独立重验。
EOF
