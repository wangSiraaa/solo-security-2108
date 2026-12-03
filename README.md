# 旧字幕席保密联播本地模拟

这里没有真实网络或音视频；所有“消息”都是本地 `SIMSG/1` 自定义文本文件，
能力声明、同意记录、回单和证明都是小 JSON 文件。所有签名使用 Python 标准库
实现的 Ed25519，无需安装依赖。

## 场记能向谁证明？

在 `direct-common-text/v1` 约定下，场记可以把

- `access/proofs/MSG-....same-text.proof.json`，以及
- `trusted/keyring.json` 中的公钥副本

交给导播、联播审计或任何持有可信公钥的核对者。第三方甚至不需要运行根中的私钥，
可用 `--keyring /path/to/keyring.json` 单独验证证明。`verify-proof` 会核对：

1. 新席确实显示并签名回报了指定版本；
2. 旧席确实显示并签名“已收”了同一正文摘要；
3. 两份回单属于同一场次、同一会话、同一套会话约定；
4. 会话固定的能力声明、两端接受书和场记同意记录没有被偷换；
5. 旧席回单明确是 `note_endorsed=false`，不能被解释成背书它看不到的备注。

因此证明的不是“旧席同意备注”，而是“两席核过同一句观众可见正文”。

## 组件

- `bin/simulcast-access`：联播接入程序，负责登录记录、会话约定协商、送稿、
  同文确认、证明签发/验证。
- `bin/new-viewer`：新席收看器；显示观众稿和当班场记备注，回报实际看过的版本。
- `bin/old-viewer`：旧席收看器；只显示正文并产生“已收”回单，不显示/背书备注。
  换机时可传 `--seat old-2`。
- `bin/relay-turntable`（或 `bin/转台`）：受托转台；只有它读取
  `private/turntable/dialect-A-17.tsv`，把 `{DY-01}` 等受托代码转成可显示汉字，
  并签发只能由转台作出的逐段转换证明。
- `bin/supplement-desk`（或 `bin/补听席`，也可 `python3 -m subtitle_sim supplement ...`）：
  馆外补听席。独立管理观众当日逐段补听资格、当晚有限的单段人工校位、来源核验、
  按场段拼接公开文字导览、实际送达记录与观众签名回执，以及旧拼接记录重验。
  实现见 `subtitle_sim/supplement.py` 与 `subtitle_sim/supplement_cli.py`。
- `bin/联播接入程序`、`bin/新席收看器`、`bin/旧席收看器` 是对应英文脚本的中文别名。
- `subtitle_sim/`：上述程序的 Python 实现。
- `director_inputs/revision-SUB-002-v2.txt`：导播亲自写的改词。
- `director_inputs/revision-SUB-102-v2.txt`：补听演练中末段临开窗更换的导播亲改稿。
- `demo.sh`：一条命令跑完正向、反向、换机和转台场景。
- `supplement_demo.sh`：馆外补听席端到端验收演练（见下文“馆外补听席”一节）。

## 一键演示

```bash
./demo.sh
```

演示会生成两个互相独立的运行根：

- `runtime/direct/`：两端直接协商共同文字；
- `runtime/relay/`：转台分别终结两段通道并转换旧式播稿。

## 手动关键流程

以下用直接约定为例：

```bash
ROOT=runtime/direct

# 初始化小文件、钥匙、能力声明、场记同意和方言读音表
bin/simulcast-access init --root "$ROOT" --force

# 登录成功只写登录回单；此时 send/confirm 仍会被拒绝
bin/simulcast-access login --root "$ROOT" --seat new-1

# 核对并建立本期会话约定
bin/simulcast-access negotiate --root "$ROOT" \
  --consent "$ROOT/trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"

# 普通字幕：两席分别查看
bin/simulcast-access send --root "$ROOT" \
  --sequence SUB-001 --version 1 --text '今晚联播准时开始。'
bin/new-viewer  view MSG-SUB-001-v1 --root "$ROOT"
bin/old-viewer  view MSG-SUB-001-v1 --root "$ROOT"

# 同文确认和第三方验证
bin/simulcast-access confirm-same-text --root "$ROOT" \
  --sequence SUB-001 --version 1
bin/simulcast-access verify-proof --root "$ROOT" \
  "$ROOT/access/proofs/MSG-SUB-001-v1.same-text.proof.json"
```

导播亲写改词：

```bash
bin/simulcast-access send --root "$ROOT" \
  --sequence SUB-002 --version 2 \
  --body-file director_inputs/revision-SUB-002-v2.txt \
  --kind director-revision \
  --note '场记备注：仅新席可见。'

bin/new-viewer view MSG-SUB-002-v2 --root "$ROOT"
bin/old-viewer view MSG-SUB-002-v2 --root "$ROOT"
```

也可用 `watch --once` 轮询本地信箱并自动显示/回单；不带 `--once` 时持续轮询。

显示稿在：

```text
$ROOT/seats/new-1/screens/MSG-SUB-002-v2.screen.txt
$ROOT/seats/old-1/screens/MSG-SUB-002-v2.screen.txt
```

两端联播/收看回单在：

```text
$ROOT/seats/new-1/receipts/MSG-SUB-002-v2.receipt.json
$ROOT/seats/old-1/receipts/MSG-SUB-002-v2.receipt.json
```

## 必须重建会话的情况

### 一端能力声明改成另一场次

```bash
bin/simulcast-access set-scene --root "$ROOT" --seat new-1 --scene B-209

# 旧会话固定的是原能力声明摘要，下面两条都会被拒绝：
bin/simulcast-access send --root "$ROOT" --sequence X --text x
bin/simulcast-access negotiate --root "$ROOT" \
  --consent "$ROOT/trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"
```

要恢复 A-17，需要把可信能力声明改回/重新交付，由场记就当前能力摘要重新出具
同意记录，再 `negotiate` 生成新的 `SES-A-17-...` 会话。旧证明仍可独立验证，
但旧约定不能继续处理新稿。

### 一席还停留在改词前版本

若 `SUB-003` 已有 v1，旧席只看了 v1，而新席看了 v2：

```bash
bin/simulcast-access confirm-same-text --root "$ROOT" \
  --sequence SUB-003 --version 2
# 拒绝：VERSION_SKEW ... old-1 ... MSG-SUB-003-v1 ...
```

没有旧席对 v2 正文摘要的签名回单，就不能确认两端见过新词。

### 联播中途更换旧席

```bash
bin/simulcast-access suspend-session --root "$ROOT" \
  --reason 'old-1 故障，换 old-2' --replacement-seat old-2

bin/simulcast-access issue-consent --root "$ROOT" \
  --profile direct-common-text/v1 --seats new-1,old-2 \
  --consent-id CONS-A17-DIRECT-OLD2

bin/simulcast-access negotiate --root "$ROOT" \
  --consent "$ROOT/trusted/consents/CONS-A17-DIRECT-OLD2.consent.json"
```

新会话有新的 session id/generation 和新名册。`old-2` 即使持有自己的合法回单，
也不属于原 `SES-A-17-001` 名册；程序会以 `RECEIPT_FROM_UNKNOWN_SEAT` 拒绝把它
并入旧约定。

## 转台模式

场记选择 `relay-turntable-terminated/v1` 后：

```bash
R=runtime/relay
bin/simulcast-access negotiate --root "$R" \
  --consent "$R/trusted/consents/CONS-A-17-RELAY-OLD1.consent.json"

NOTE=$'@relay 方音：{DY-01}；{DY-02}。\n@duty 仅当班看见。'
bin/simulcast-access send --root "$R" \
  --sequence SUB-002 --version 2 \
  --body-file director_inputs/revision-SUB-002-v2.txt \
  --note "$NOTE"

bin/relay-turntable process-job JOB-MSG-SUB-002-v2 --root "$R"
bin/relay-turntable show-cert MSG-SUB-002-v2 --root "$R"

bin/new-viewer view MSG-SUB-002-v2 --root "$R"
bin/old-viewer view MSG-SUB-002-v2 --root "$R"
bin/simulcast-access confirm-relay --root "$R" \
  --sequence SUB-002 --version 2
```

转台证明：

```text
$R/access/conversion-certs/CERT-MSG-SUB-002-v2.cert.json
```

其中 `segments` 逐段记录转台本次打开的正文/`@relay` 文本、使用的读音表行摘要、
转换出的汉字和输出摘要。`@duty` 段在接入程序构造任务时就不交给转台，证明中
标明 `duty_only_section_seen=false`。审计 JSONL 在：

```text
$R/audit/audit.jsonl
```

转台模式不谎称两席显示同文：新席看原稿和值班备注，旧席看转台生成的旧式播稿；
两者关系由转台签名的转换证明绑定。

## 馆外补听席：公开文字导览、欠发状态与送达回执

联播程序证明的是“两席真实显示并核对了哪个版次”；馆外补听席在同一运行根内
新增独立的 `supplement/` 状态区，把这些**真实回单与本场约定证明**转成发给已登记
观众的公开文字导览。它不接触私钥之外的任何“旁证文本”。

### 采用的流程：按场段独立校读（任务两选一中的方案二）

- 场记只用 `designate` 指定哪些**场段**（sequence）作为补听素材；场段采用哪个
  版次由来源岗决定。
- 来源岗 `source-check` 只接受联播程序已验证的
  `MSG-<场段>-v<版>.same-text.proof.json`（直接约定）或
  `.relay-handover.proof.json`（转台约定），并要求证明属于当前有效会话；
  每份核验单绑定两席签名回单、证明摘要与观众可见正文摘要。
  **便签、`duty/` 当班备注、新席屏幕的 `--NOTE--` 渲染、旧席未实际显示因而没有
  该版回单的修订稿，一律不被读取为来源。**
- 校读席对每个 `(场段, 版次)` 独立 `proofread`，每版占用当晚一个有限的
  **单段校位**（`slots --capacity N` 登记，用尽即 `PROOFREAD_SLOTS_EXHAUSTED`）；
  同版重复校读幂等，不重复占座。
- `assemble` 现场只拼“当前正式版（联播送稿元数据中的最高版次）已有来源核验 +
  同版校读 + 观众当日仍有资格”的场段。换词后当前版未齐备时，**不会回退拼已被
  正式更换的旧版**，而是把该段以 `SOURCE_EVIDENCE_INSUFFICIENT` /
  `NOT_PROOFREAD` 等原因列入排除与欠发回执；未换的段不重校。
- 预约内场段未到齐也可以先出件：已就绪段组成可打开的导览，同时生成签名的
  **欠发状态回执**（`SF-<拼接号>`），明确欠哪段、什么原因；观众不会收到凑数文本。
- `deliver` 把导览复制到该观众专属 `supplement/outbox/<观众>/`（补听窗口或远端
  投递箱），出具补听席签名送达记录与人读送达回执；`ack` 用登记时生成的观众
  专属钥匙出具签名收回执。`status` 回答“谁有哪段资格、哪版已核/已校、哪版导览
  已实际送达并签收、整单何时兑现”。
- 每份拼接都是签名、不可变记录 `ASM-*.assembly.json`；`reverify` 会重验拼接签名、
  导览文件摘要、逐段来源/校读签名、整条联播证明链，并按历史时间戳重渲染导览、
  要求逐字一致。后续换词不覆盖旧拼接，旧记录永远可重验。

资格按“观众 × 日期 × 场段”独立管理：`register` 时按已售预约初始化逐段 `granted`
台账；`revoke --audience A --segment S` 只撤那一段，其余段不变。拼接与送达前都会
复核资格；拼接后某段被撤权，`deliver` 会以 `ENTITLEMENT_REVOKED` 拒绝按旧合稿
邮出，必须重新拼接。

### 一键验收演练

```bash
bash supplement_demo.sh
```

脚本在 `runtime/supplement/` 下完整演出题面场景并带断言（任何策略不符都会非零
退出）：

1. 初始化联播根、建立 direct 约定；`SUB-101/SUB-102/SUB-103` 三段两席真实显示、
   出回单并同文确认；
2. 场记指定三段素材；登记两份各含 `SUB-101,SUB-102` 的已售预约（远端观众
   `AUD-REMOTE-01`、窗口观众 `AUD-WINDOW-01`），登记 3 个校位；
3. 两段预约段 v1 各自来源核验 + 校读（用掉 2 位，余 1 位）；窗口观众先收到
   v1 完整合稿并签收；
4. 临开窗 `SUB-102` 正式换 v2 导播亲改稿，只有新席看 v2，旧席停在 v1；
   `source-check v2` 与 `confirm-same-text v2` 分别被
   `SOURCE_EVIDENCE_INSUFFICIENT` / `VERSION_SKEW` 拒绝；便签与旧席未显示修订
   作为旁证文件存在但不被采用；
5. 远端观众此刻先收到只含 `SUB-101-v1` 的导览与 `SF-...` 真实欠发回执；
6. 旧席补看 v2 → 同文确认 → 来源核验 → 用掉最后校位校读 `SUB-102-v2`；
   再申请 `SUB-103` 校位被 `PROOFREAD_SLOTS_EXHAUSTED` 拒绝；
7. 远端完整合稿 `SUB-101-v1 + SUB-102-v2` 送达并取得观众签名回执，
   `status` 显示 `整单兑现: 是` 与签收时间；送达链签名由内置 Python 断言核验；
8. 只撤窗口观众 `SUB-102` 一段资格：新合稿 `ASM-AUD-WINDOW-01-02` 仅含
   `SUB-101`，`SUB-102` 以 `ENTITLEMENT_REVOKED` 排除且不出现在邮出文件中；
9. 四个拼接记录全部 `reverify` 通过；`MSG-SUB-102-v1` 旧同文证明与旧席 v1
   回单仍可 `verify-proof` / 验签。

### 手动关键命令

```bash
R=runtime/supplement

# 联播侧：正常会话两席显示 + 回单 + 同文证明（与前文相同）
bin/simulcast-access init --root "$R" --force
bin/simulcast-access negotiate --root "$R" \
  --consent "$R/trusted/consents/CONS-A-17-DIRECT-OLD1.consent.json"
bin/simulcast-access send --root "$R" --sequence SUB-101 --version 1 --text '第一段正文。'
bin/new-viewer  view MSG-SUB-101-v1 --root "$R"
bin/old-viewer  view MSG-SUB-101-v1 --root "$R"
bin/simulcast-access confirm-same-text --root "$R" --sequence SUB-101 --version 1

# 补听席侧
bin/supplement-desk designate --root "$R" --date 2026-12-03 --segments SUB-101,SUB-102
bin/supplement-desk register --root "$R" --audience AUD-01 --name 远端观众 \
  --date 2026-12-03 --segments SUB-101,SUB-102 --reservation-id RES-01 --channel remote
bin/supplement-desk slots --root "$R" --capacity 3
bin/supplement-desk source-check --root "$R" --segment SUB-101 --version 1 --date 2026-12-03
bin/supplement-desk proofread   --root "$R" --segment SUB-101 --version 1
bin/supplement-desk assemble    --root "$R" --audience AUD-01 --date 2026-12-03 --format json
bin/supplement-desk deliver     --root "$R" --assembly ASM-AUD-01-01
bin/supplement-desk ack         --root "$R" --delivery DEL-ASM-AUD-01-01
bin/supplement-desk status      --root "$R" --reservation RES-01
bin/supplement-desk reverify    --root "$R" --assembly ASM-AUD-01-01
```

所有查询/变更命令都支持 `--format json`；策略拒绝时 stderr 以 `拒绝:` 开头并以
退出码 2 结束（与联播程序一致）。

### 补听席文件归宿（`<root>/supplement/`）

```text
supplement/plan/designations/      场记指定单（supervisor 签名）
supplement/registry/audiences/     已登记观众（supplement 签名）
supplement/registry/reservations/  已售补听预约（一份可含多场段）
supplement/registry/audience-keyring.json  观众签收公钥
supplement/private/audience-keys/ 观众模拟私钥（仅本地演练）
supplement/entitlements/<观众>.ledger.json  逐段当日资格台账（supplement 签名）
supplement/entitlements/events.jsonl        授予/撤权事件流
supplement/source/SRC-<场段>-v<版>.source-check.json  来源岗可播核验单（source 签名）
supplement/proofread/slots.json            当晚校位容量/占用台账（supplement 签名）
supplement/proofread/records/PR-<场段>-v<版>.proofread.json  逐段校读记录（proofreader 签名）
supplement/assemblies/ASM-*.assembly.json   签名拼接记录（旧记录不可变、可重验）
supplement/guides/GUIDE-*.txt               公开文字导览件正本（含场段/版本编号）
supplement/shortfalls/SF-*.shortfall.json  欠发状态回执（签名）
supplement/deliveries/<观众>/DEL-*.delivery.json  送达记录（补听席签名，即发送回执）
supplement/deliveries/<观众>/DEL-*.ack.json       观众签名收回执
supplement/deliveries/<观众>/DEL-*.送达回执.txt     人读回执
supplement/outbox/<观众>/GUIDE-*.guide.txt         窗口/远端实际收到的可打开文件
supplement/outbox/<观众>/SF-*.欠发状态回执.txt      随件欠发状态
```

补听席/来源岗/校读席的签名钥匙在首次使用时自动生成并加入
`trusted/keyring.json`（角色名 `supplement`/`source`/`proofreader`）；观众钥匙在
登记时生成于 `supplement/private/audience-keys/`。这仍是单机协议演练：私钥以小
文件保存在运行根中，模拟的是角色签名责任与审计路径，不是生产级密钥隔离。

## 文件归宿

```text
audience/                 观众可见稿主文件
duty/                     当班场记备注
seats/<seat>/inbox/       该终端收到的 SIMSG/1 文本消息
seats/<seat>/screens/     终端实际显示稿
seats/<seat>/receipts/    终端签名回单
trusted/capabilities/     经可信文件通道交来的能力声明
trusted/consents/         场记同意记录
trusted/keyring.json      可信公钥副本
access/sessions/          本期会话约定
access/proofs/            同文证明或转台交接证明
access/conversion-certs/  只能由转台签名的逐段转换证明
private/turntable/        受托方言读音表和转台私钥模拟位置
supplement/               馆外补听席状态区（资格/来源核验/校读/拼接/导览/送达/回执）
```

补听席子目录的细目见上文“馆外补听席”一节。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

`tests/test_e2e.py` 覆盖登录不足为凭、同文确认、导播改词、版本停留导致 `VERSION_SKEW`、
能力声明换场次、旧席中途替换、转台逐段转换和证明验证。

`tests/test_supplement.py` 覆盖补听席全部关键不变量：来源核验只认真实证明且不采用
备注/便签/未显示修订、校位容量与耗尽拒绝、两场段预约的换词/部分先发/欠发回执/
整单兑现时间、撤权只排一段且送达前复核拦截、旧拼接与旧证明重验、CLI JSON 往返，
以及 `supplement_demo.sh` 干净重跑（该子进程测试约需一分钟，纯标准库 Ed25519
验签较慢；只跑补听 API 测试可用
`python3 -m unittest tests.test_supplement.SourceAndProofGateTest tests.test_supplement.TwoSegmentReservationScenarioTest tests.test_supplement.SupplementCliTest`）。

## 信任模型说明

这是单机协议与文件归宿模拟。私钥也以小文件保存在运行根中，用来模拟各角色
持有密钥；它不提供真实操作系统用户隔离，也不构成真实网络保密通道。它精确
演示的是协议约束、签名责任、版本/场次绑定和审计路径，而不是生产级密钥存储。
