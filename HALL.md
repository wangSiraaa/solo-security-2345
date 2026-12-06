# 候检化名与公开叫号方案（hall）

> 节目设定：辅助沟通平板推荐**合成词**；体验站让来访人选一个临时化名用于
> 公开叫号，叫号后本人持票入室。熟悉平板的小组把一些词用作**组内称呼**，
> 这些词必须从本班公开化名中排除。全部词、句、票号均为虚构数据。

本方案在原有 `synth_ime`（可精确撤回的共享输入模型）之上新增 `hall/` 包，
把同一套“共享计数 + 精确补偿撤回 + 按用户后过滤”的不变量，落到
**词库端 → 取号台 → 检查室门口**的真实候检流程里。

- 运行演示场次：`python3 -m hall.demo`
- 运行全部测试：`python3 -m unittest discover -s tests`（82 个测试）
- 两份附带短测：`python3 baseline_checks/shared.py`、`python3 baseline_checks/local.py`

---

## 1. 先把旧提交接到旁边的 worktree

旧提交 `78f71ac "Initial task materials 2345"` 就是已交付的 `synth_ime`
方案。已把它接到一个独立 worktree，保持旧方案原样可跑、可对照：

```bash
git worktree add --detach /workspace/.worktrees/old-submission 78f71ac
git worktree list
# /workspace                            78f71ac (detached HEAD)
# /workspace/.worktrees/old-submission  78f71ac (detached HEAD)
```

> 本容器以 uid 1000 运行，无权在根目录 `/` 下创建与 `/workspace` 同级的
> 目录（实测 `mkdir /wt-probe` 返回 Permission denied），因此 worktree 放在
> 仓库内 Git 标准的 `.worktrees/old-submission`（已加入 `.gitignore`），
> 仍是 `git worktree` 登记的旁置检出，`git worktree list` 可见。

在该 worktree 内运行两份附带短测，结果与主树一致：

| 短测 | 验证的不变量 | 输出 |
|---|---|---|
| `baseline_checks/shared.py` | 撤掉一个贡献者，两人共教的词按剩余计数保留 | `Shared transition survives member exit at the remaining count.` |
| `baseline_checks/local.py` | 自己的排除词只是个人后过滤，不改变别人的榜单 | `One user's word filter changes only their visible suggestions.` |

这两条不变量随后在 `hall` 层被重新断言（见第 6 节），并由新增的
`tests/test_baseline_checks.py` 把两份短测作为子进程纳入常规测试。

顺带修复了旧套件的一个**偶发失败**：
`tests/test_engine.py::test_counts_and_receipts_are_sealed_on_disk` 用裸
子串 `assertNotIn("ka", blob)` 在整段状态 JSON 中查找，而随机 base64
密文/设备密钥里偶发出现 `ka`、`bra` 子串（连跑约 10–20% 概率误报）。
已改为按 JSON token 边界断言（`'"ka"'`、整句 `"bra ka lo"`），语义不变；
修复后全套件连跑 15 次全部 OK。

---

## 2. 总体架构与契约

```
┌─────────────────────────────── 词库端 hall/catalog.py ──────────────────────────────┐
│ WordCatalog                                                                          │
│  ├─ 公开基础语料 set_public_base()        （永远公开，贡献者退出也不删）               │
│  ├─ 小组贡献 teach(..., visibility=)     （internal=组内称呼 / public=获准公开）      │
│  │     └─ 真实写入 synth_ime.Device：合并计数 + 密封补偿收据，                         │
│  │        remove_contributor() 走 Device.exit() 精确反向扣减                         │
│  ├─ revoke_publication(word)              （词源不再能公开：公开记录降级为 internal）   │
│  ├─ add_user_exclusion(user, word)        （复用 Device 的按用户本地禁用表，纯后过滤） │
│  └─ publish() -> CatalogManifest          （候选+出处+变化，HMAC 签名 + 修订链）       │
└──────────────────────────────────┬───────────────────────────────────────────────────┘
                                    │  signed manifest（候选取证依据）
                                    ▼
┌─────────────────────────────── 取号台 hall/desk.py ─────────────────────────────────┐
│ NumberDesk                                                                           │
│  ingest_catalog(manifest)  验签 + 验修订链；应用变化；标记需重新联系者                │
│  register(受理号)          有效登记，FIFO 队列                                       │
│  choose_pseudonym(号,词)   锁内 check-and-bind：化名全局唯一，并发同名只一个赢家      │
│  open_room / call_next     房间开放且 占用+未核叫号 < 容量 才发公开叫号（签票）       │
│  admit(票, 报出名, 房间)   验票 MAC/时效/一次性 + 票==台账==叫名 三向核票放行          │
│  mark_left / finish_visit  离场 no_show、释放名与房间；完成释放                       │
│  call_ledger / destinations / audit_trail  已叫号去向与全量审计                       │
└──────────────────────────────────┬───────────────────────────────────────────────────┘
                                    │  持票人 + 签名票（hall/tickets.py）
                                    ▼
                          检查室门口：核票 → 放行 → 入室
```

### 2.1 词库端交给取号台的“能核清公开使用范围的候选和变化”

`CatalogManifest`（普通 dict，签名后流转）包含：

- `revision` / `prev_revision` / `prev_sig`：单调修订号与签名链；
- `candidates[]`：每个**公开候选词**的 `word`、`rank`、`public_weight`、
  `scope`（`public-base` / `group-public` / `mixed-public`）以及
  `sources[]`——逐条出处 `{kind, owner, group, visibility, weight}`，
  取号台/审计可以核清这个词的公开使用范围来自公共基础语料还是某个小组的
  公开发布；
- `visitor_words`：按 `(公开权重 desc, 词形 asc)` 排序的访客公开榜单
  （排序只看内容，不看贡献者 id/顺序）；
- `internal_words`：**只有组内来源的保护词**（如 `nava`、`sele`，以及
  撤销发布后的 `zura`）。它们只进审计清单，永远不进 `visitor_words`；
- `changes[]`：相对上一版的 `added / removed / updated /
  protected-internal` 变化，含原因与前后状态；
- `sig`：对除 `sig` 外的规范化 JSON 做 `HMAC-SHA256`
  （域前缀 `hall-catalog-manifest-v1`）。

取号台 `ingest_catalog()` 先 `verify_manifest()` 验签，再要求
`revision == 已见+1` 且 `prev_sig == 上一版签名`，否则拒绝（旧版重放、
断链、篡改都进不来）。测试覆盖了篡改候选词、错误密钥、旧修订重放、
伪造 `prev_sig` 重签等情形。

**范围判定规则（保护组内词的核心）**：一个词是公开候选，当且仅当它在
至少一个公开来源（公共基础句，或 `visibility="public"` 的小组句）中出现；
只在 `internal` 小组句中出现的词一律归入 `internal_words` 并从所有访客
单过滤。公开来源与组内用法共存不污染该词（出处全部保留可查）。

### 2.2 变化如何驱动取号台

- 撤销**贡献者**：`remove_contributor(id 或 token)` 调
  `Device.exit(token)`，按密封补偿收据逐句精确扣减；共享词按剩余计数
  保留（场次附场与 `test_hall_catalog` 断言 `nava -> tesi` 从 2 降到 1，
  而不是一起消失）。之后 `publish()` 产生新修订与 `updated/removed` 变化。
- 撤销**公开发布**（词源不再能公开）：`revoke_publication(word)` 把相关
  公开出处降级为 `internal`（模型计数不动，因为这是公开范围决策而非撤贡献），
  新 manifest 中该词 `removed` 并进入 `internal_words`。
- **个人排除词**：`add_user_exclusion(user, word)` 复用 `Device` 的按用户
  本地禁用表（新增只读 helper `local_disabled_for`）。`visitor_sheet(user)`
  在公开榜单上做后过滤；manifest 主榜和模型计数不变，A 的排除不影响 B。

---

## 3. 交付的候检方案（一种可完成普通候检的方案）

题目给了两种取向：①提前给每位访客保留无冲突化名；②窗口确认能接待时才
发出可用公开叫号。本方案把两者放在各自正确的时机，合成**一套**方案：

> **先在平板上从本班公开榜单选名，取号台用锁内原子占名保证化名全局无冲突；
> 公开叫号只在目标房间有确认空槽时才发出（叫号即能兑现）；每次叫号签发
> 绑定“受理号+化名+叫号序号+房间+时效+随机 nonce”的 HMAC 票；门口做
> 票、台账、叫名三向核对并一次性放行；叫号宽限超时或词源退出公开范围
> 时，按第 5 节政策重新联系/改选。**

为什么不是纯①或纯②：

- 纯提前预留：冲突在登记时消除，但换班日房间可能迟迟不开，名字被长期
  占用；词源一旦变化要批量处理已预留名；“已给名”不等于“现在能接待”。
- 纯临到叫号才选名：容量最准，但两人同时选同一假名的冲突被推迟到窗口
  口，FIFO 队首可能卡在重选上，现场体验差且歧义大。
- 本方案：**名字冲突在选择瞬间线性化解决**（可提前给访客无冲突名），
  **叫号时机严格受房间容量闸门约束**（发出的每个公开号都有房间槽位），
  变化与超时由显式政策处理，队列位置（受理号）始终保留。

### 3.1 状态机

```
登记 register                选择 choose_pseudonym        叫号 call_next
  waiting ──────────────►  waiting(+唯一化名绑定) ──────────► called(票已签, 房间 pending+1)
                             │                                │
                             │ 词源撤公开(叫号前)              ├─ admit 三核通过 ─► admitted ─finish_visit─► finished
                             ▼                                │                         (房间 occupancy-1, 释放化名)
                        needs_recontact                        ├─ 宽限超时未核 ─► lapsed（回 waiting, 需重联; 房间 pending-1）
                             │                                ├─ mark_left ───► no_show（终态 left; 房间 pending-1, 释放化名）
                             └─ 改选/确认后继续 ──────────────┘
```

- 化名绑定在该受理号的整个在候生命周期内唯一；`mark_left` /
  `finish_visit` 后释放，词可被后来者复用（场次三 H3 复用 `luno`）。
- 所有 check-then-act 在同一把 `threading.RLock` 内；并发同名选择有且
  仅有一个赢家。`tests/test_hall_scenarios.py` 以 6 线程×20 轮屏障争抢
  同一词验证。

### 3.2 换班日：一间检查室、两个受理号

对应演示**场次四**（`scene_shift_change_one_room`）：

1. 换班当天只开 `R1`（容量 1）。`S01`、`S02` 两个受理号已在队列；
   两人从 rev1 公开单分别选 `luno`、`kalo`（若撞名走场次一的冲突处理：
   一个赢、另一个取榜单下一个无冲突词）。
2. 房间尚未 `open_room` 时，`call_next("R1")` 返回
   `room-not-open`——**不提前发出无法兑现的公开号**。
3. `open_room("R1", capacity=1)` 后，`call_next` 检查
   `open 且 occupancy + pending_calls < capacity`，发出第 1 号
   `luno/S01` 并签票；紧接着第二次 `call_next` 因已有一笔未核叫号占槽
   返回 `room-at-capacity`。
4. 门口核验（见第 6 节）全部攻击被拒后，本人真票三核通过 →
   `admitted@R1`；同票重放被拒；`finish_visit("S01")` 释放房间与名。
5. 房间再次可接待，叫第 2 号 `kalo/S02` → 核票放行 → 完成。
   两位等候者在一间房内顺序完成普通候检，审计与去向齐全。

---

## 4. 规定的三个场次与核验结果

`python3 -m hall.demo` 依次演出并断言（退出码 0）；同名逻辑同时有
unittest 覆盖：

| 题目要求的场次 | 实现 | 关键核验（demo 与测试均断言） |
|---|---|---|
| **两人同时选一个假名** | `scene_duplicate_choice` | 屏障后两线程同选 `luno`：恰 1 个 `ok`、1 个 `name-taken`；`claims["luno"]` 唯一；败者改选 `kalo`；按 FIFO 两人先后叫号、核票入 R1。压测 6 线程×20 轮同样唯一赢家 |
| **名额保持而词源不再能公开** | `scene_source_withdrawn_quota_kept` | Q1/Q2 两受理号在等（名额=2）；Q1 选公开发布词 `zura`；`revoke_publication`+rev2 后 `zura` 转入 `internal_words`；`ingest` 产生 `recontact=[Q1]`；队列仍是 `[Q1,Q2]`、修订号推进；窗口先叫不受影响的 Q2/`luno` 放行；Q1 被重新联系后改选 `miko` 再叫放行；`internal ∩ public = ∅` |
| **候选保持而原号持有人离场** | `scene_holder_left_candidate_kept` | 词库停留 rev1、`luno` 仍在公开单；H1 被叫第 1 号后 `mark_left` → 第 1 号 `no_show`、房间槽释放、`luno` 释放；顺延叫 H2/`miko` 放行；新号 H3 立即复用 `luno` 并放行；去向账：1=`no_show`，2/3=`admitted@R1` |
| 附：撤贡献者不删共享词 | `scene_contributor_removal` | ga 离场后 `counts_for("nava ")` 由 `{tesi:2, sele:1}` 变 `{tesi:1}`（gb 共享保留），ga 独有的 `sele` 消失，幂等撤销 |
| **换班一间房两等待** | `scene_shift_change_one_room` | 见 3.2；四类错人尝试 + 重放全部被拒；两人均 `admitted@R1`，终态房间 occupancy=0 |
| **号码时效政策** | `scene_call_grace_policy` | 宽限 10s 内原票可兑；超时 `expired`→call `lapsed`、标记需重联；`confirm_recontact` 后原受理号重新叫号（新序号新票）并放行 |

“核回已叫号的去向”由 `NumberDesk.call_ledger()` / `destinations()` 提供：
每一笔公开号都有 `call_seq、受理号、化名、房间、catalog_revision、
status、destination、closed_at、note`，状态机终态为
`admitted`（去向=房间）/ `lapsed` / `no_show` / `cancelled`。

---

## 5. 何时原号码仍可兑、何时必须重新联系等候者

### 5.1 原号码（当次叫号票）仍可兑 —— 以下条件**同时**成立

1. 票的 HMAC 签名有效、上下文（`typ=hall-call-v1`、本班 `shift_id`）
   正确，且当前时间 `≤ deadline = called_at + ticket_grace`（默认
   120s，测试用可注入 `FakeClock`）；
2. 对应 call 仍为 `called`，且票内 `nonce` 未使用过（一次性）；
3. 票内绑定与取号台台账完全一致：受理号、化名、房间、nonce；
4. 窗口/门口申报的化名 `expected_name` 与叫号记录一致，申报房间与
   call 的房间一致且房间仍开放；
5. 该 call 是按**当时已验签的 manifest 修订**发出的。

**词源在叫号之后才退出公开范围，不影响这笔已发出的 call 在宽限内
兑现**（call 钉住 `catalog_revision`；`ingest_catalog` 把它记入
`in_flight_calls` 并留审计）。这是有意的运营规则：访客已经听到叫号、
正在过来，不能因词库后台修订让其手中号码突然作废；宽限过后再按超时
处理。测试 `test_source_revoked_after_call_still_redeemable_in_grace`
锁定该行为。

### 5.2 必须重新联系等候者的情形

| 情形 | 系统动作 | 原受理号/队列 | 原名/原票 | 恢复路径 |
|---|---|---|---|---|
| **叫号前**，所选词的词源不再公开（manifest 新版移除/转内部） | 绑定置 stale、`needs_recontact`、审计 `recontact-required`；`call_next` 跳过该头 | **受理号与 FIFO 位置、名额保留** | 原名不得再公开叫号；未产生 call | 窗口/节目通道重新联系；访客在**当前**公开榜单改选新词（`choose_pseudonym`），随后正常叫号 |
| **叫号后**超过宽限未核票 | `admit` 返回 `expired`，call 置 `lapsed`，释放房间 pending 槽，登记回 `waiting` 并置 `needs_recontact` | 受理号仍在队列 | 旧票永久不可再用（过期） | 重新联系并确认仍在等候 → `confirm_recontact` → `call_next` 发**新序号、新票、新宽限**；若期间词已非公开，还须先改选 |
| 持票人主动离场 / 确认 no-show | `mark_left`：在途 call 置 `no_show`，释放房间槽与化名，登记终态 `left` | 该受理号终结，不可再兑；队列顺延 | 旧票再验返回 `already-resolved` | 该人若返回需重新登记取号；其化名立即释放给他人 |
| 核票当场报错名/错房/假票 | 拒绝并审计 `admit-rejected`，**不改变 call/票状态、不占房间** | 不变 | 真票在宽限内仍可由本人按正确信息核验 | 现场核对后用真票、正确叫名重试 |

关键实现约束：`confirm_recontact` 只有在当前绑定词仍在最新公开单且
仍绑该号时才清除重联标记；词已撤公开时返回 `False`，强制走改选路径
（场次二与 `test_source_revoked_before_call_requires_rechoose`）。

---

## 6. 怎样防住“放行错人”的后果

错人入场的可能路径与本方案的对应防线（均有测试）：

| 攻击/差错 | 防线 | 系统结果（reason） |
|---|---|---|
| 伪造/篡改票 | 票体 `base64url(claims).HMAC-SHA256`，密钥仅取号台持有；改一个字符即 MAC 不符 | `bad-ticket`，不留状态变更 |
| 用别的站密钥签票 | HMAC 密钥域隔离 | `bad-ticket` |
| 不知道票、只报出化名 | 放行必须出示可验票 token；化名公开但票不公开交付 | 无票无法调用 `admit` |
| 拿别人的票 / 票内绑定与叫号不符 | 票内 `acceptance_no/pseudonym/room/nonce` 与台账 call 逐项比对 | `ticket-binding-mismatch` |
| 窗口叫 `luno`，来者报 `nava`（且 `nava` 是内部排除词） | `admit(ticket, expected_name=...)` 三向核对 | `name-mismatch`（测试同时证明内部词不会被当成叫名） |
| 走错检查室 | `room_id` 与 call 绑定核对 | `wrong-room` |
| 同一张票用两次（一人两进/两人共用） | admit 成功即置 call=`admitted` 并登记 nonce；再次核验 | `already-resolved` / `replay` |
| 过期票 | 时钟 + `deadline` | `expired` → call `lapsed` |
| 一间容量 1 的房被发出两笔可放号 | `can_receive()` 把 `occupancy + pending_calls` 与容量比较；叫号即占 pending，放行转 occupancy，完成才释放 | 第二笔 `call_next` → `room-at-capacity` |
| 同名两人都想应号 | 选择期原子唯一绑定；叫名对应的绑定唯一 | 并发只有一个持名者；冲突者改选 |

所有拒绝都写 `events` 审计（`seq/ts/type/reason/...`），每笔 call 有
去向账。因此在程序路径上，错人/假票/重放**在放行边界被拒绝，房间
occupancy 不增加、登记不转 admitted**，“错人进入检查室”不会发生；
事后可凭审计与去向账追溯到具体公开号。现场物理流程（工作人员核对
叫号屏化名与纸质/平板票、人票一致）是上述电子核验的操作落地；节目
不需要任何真实来访资料。

---

## 7. 代码布局与运行方式

新增：

```
hall/
  __init__.py      包导出
  catalog.py       词库端：出处台账、范围分类、签名/修订链 manifest、个人排除
  tickets.py       HMAC-SHA256 签名票（stdlib）
  desk.py          取号台：登记/原子占名/容量闸门叫号/三核放行/政策/审计
  seed.py          虚构合成词种子（luno/kalo/miko/tesi/pavi 公开；nava/sele 内部；zura 公私两用）
  scenarios.py     六个场次（含断言与中文旁白），demo 与测试共用
  demo.py          `python3 -m hall.demo` 演出入口
tests/
  test_baseline_checks.py   把子目录两份附带短测纳入测试
  test_hall_catalog.py      词库端契约/签名/撤回/排除隔离/持久化
  test_hall_desk.py         取号台状态机/容量/票安全/时效政策/离场/链守卫
  test_hall_scenarios.py    六场次端到端 + 并发抢名压测
```

对旧代码只有一处**增量**改动：`synth_ime/engine.py` 增加
`Device.local_disabled_for(user)` 只读方法；`tests/test_engine.py`
硬化了前述偶发断言。旧提交本体保存在 `.worktrees/old-submission` 未改动。

```bash
# 全部测试（82）
python3 -m unittest discover -s tests -v

# 只跑 hall 相关
python3 -m unittest tests.test_hall_catalog tests.test_hall_desk tests.test_hall_scenarios -v

# 演出全部规定场次（打印中文核验 transcript）
python3 -m hall.demo

# 两份附带短测（主树或 worktree 均可）
python3 baseline_checks/shared.py
python3 baseline_checks/local.py
python3 /workspace/.worktrees/old-submission/baseline_checks/shared.py
```

最近一次核验：全套件 **82 tests OK**，连跑 15 轮无失败（含 20 轮×6
线程抢名压测）；`hall.demo` 6/6 场次 PASS、退出码 0；两份短测在主树与
旧 worktree 各跑一遍均通过。

---

## 8. 边界与部署加固（不影响本次方案正确性）

- manifest 与票当前用**对称 HMAC 密钥**（同一站两个组件，本地进程内
  演示）。真实部署应把词库端改为非对称签名（私钥签 manifest、取号台
  内置公钥验签），票密钥由取号台/KMS 管理；`hall/tickets.py` 与
  `catalog.sign_manifest` 已把验签接口集中，可替换为 AEAD/非对称实现。
- 词库端的**出处台账**在单进程节目中为内存态；`Device` 的计数、密封
  回执与按用户排除表已通过 `JsonStore` 持久化（有测试重载）。跨重启
  的词库服务应把出处台账用 `synth_ime.seal` 密封落盘，或直接从密封
  回执重建。
- 时间统一走可注入时钟；生产用服务端时间/单调钟与叫号宽限配置。
- 本方案只处理节目内的候检逻辑与电子票证；真实门厅的身份核验、无障碍
  协助与隐私告知属于现场制度，代码不收集真实来访资料。
