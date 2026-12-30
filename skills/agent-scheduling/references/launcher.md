# 主控（`main-*`）发起计划

## 主控新建与恢复计划速查分流卡

- **新建计划**：先运行 `sched project check --project <p> --json`，核对默认插件、门禁与模型摘要并核额度；禁止为确认模型或插件配置而翻查调度器源码、主配置文件或配置备份；再直接 `plan init`，将后续工作移交 ROOT。详见下文即时预建账。
- **恢复在途或停泊计划**：主控仅 `plan show/list`、按需 `set-launcher` 并通知 ROOT；`clear-wait`、派发和重开任务均由 ROOT 执行。`CLOSED` 计划按下文既有重开流程办理。
- **角色拒绝**：立即转交 ROOT；不得翻查源码确认角色。

主控发起计划：建 ROOT、预建账、处理启动期 Trust、交首条合同。

## 1. 即时预建账

- **项目默认插件 Opt-Out**：`plan init` 自动继承项目配置中的默认插件；除用户指令明确要求不要或关闭某插件外，Launcher 严禁传递 `--no-plugin` 关闭项目默认插件。
- 预检：`sched project check --project <P>` 只读核对配置/路径/Hook。
- **锁模前核实额度**：主控先按任务难度和用户指定的模型选候选，再查 `sched quota status --json`。Codex 主控遇到 `QUOTA_UNKNOWN`、探测超时或进程错误，须先按 `references/models-quota.md` §1 在宿主环境复核。禁止仅凭沙箱探测失败或其他模型的 `UNPROBED` 就改选并锁定唯一 Worker 模型。复核仍未知时，保留用户指定的模型约束，按额度阻塞处理。
- **严格只读与零任务闭环**：用户明确要求严格只读并禁止建计划/写状态时，不得强行 `sched plan init`。确需独立计划且建账已获允许时，优先让 ROOT 提交一个只读任务纳入标准验收与关单闭环，避免长期悬空；若 `tasks=[]` 且 ROOT 无法自行关单，launcher 必须在交付结果的同一轮同步执行 `sched plan close`，并归档、停机临时 ROOT，不得遗留孤儿 `ACTIVE` 计划。
- 新建/替换计划 ROOT 优先 `sched plan init --spawn-root` / `sched plan spawn-root`，禁手工 `create_session` 建计划外孤儿 ROOT；纳管既有会话取精确 `ROOT_SID` 即**不等启动/Trust** 执行：

```text
sched plan init --project <P> --plan <PLAN> --root-session <ROOT_SID> --launcher <MAIN_SID> --goal <G> --json
```

- 临时经 `create_session`/`spawn` 拉起 OpenCode 会话禁传初始 `prompt`（防启动竞态锁默认模型）；须空启动，确认模型/footer 就绪再 `send_session`。
- `plan init` 硬门禁：非空 `--facts`、拒 JSON 数组；六字段 `--scope`/`--non-goals`/`--constraints`/`--decisions`/`--facts`/`--blockers` 可重复。`--facts` 须写可执行事实：目标/非秘密入口、基线/候选产物、3–5 必读文件/章节、禁搜目录/网段；禁 `--allow-empty-facts`/宽泛目录清单。
- **前置冻结验收规范与防诱导**：边界/判据明确的任务，`plan init` 前直接冻结验收规范写入 `--facts`；若含“阶段 1 全仓盘点 / 测试基线审查”或重度探索调研，Brief 与 `facts` 须显式指明由只读 Worker 执行，禁写“以 ROOT 只读核查为准”等诱导 ROOT 全仓扫描的措辞。
- **超长计划分波**：预计超过 30 个任务的跨阶段工程，按独立可验收里程碑拆为 2–3 个波次计划（如开发波、集成波、真机 E2E 波），避免单份账本与状态索引过度膨胀。
- **同仓多 writable 计划错峰合入**：同一仓库同时有多个会推进 `main` 的可写计划时，主控统筹放行合入顺序（独立 worktree 开发可并行，合入主干串行错峰），避免并发推进 `origin/main` 触发中间集成返工。
- `--root-session`/`--launcher` 必用精确会话 ID；主控必填自身 ID（或即时 `sched plan set-launcher --project <P> --plan <PLAN> --launcher <MAIN_SID>`）。
- 绑定自身为启动者；仅 `sched plan init` 成功后进入 `ACTIVE` 计划巡检与单跳告警（AM `spawned_by` 不自动唤醒上级；建账失败即停，不作 ROOT）。
- **调度器只告警、主控管 ROOT `waiting`**：`ROOT_INPUT_REQUIRED` 单跳通知（`alert_only_not_stopped`），禁代点/自动扩权；主控只处理 ROOT 自身弹窗，不越级代点 Worker（归各自 ROOT），放行按 `SKILL.md`。
- **孤儿 ROOT 补救**：未纳管 ROOT 继续调度时，用真实 `ROOT_SID`/`--launcher` 补 `sched plan init`；否则定位 ROOT 并按普通会话明确看守人。
- 命令统一 `sched`（支持 `--json`）；重名项目加 `--project`；参数见 `sched <subcmd> --help`。
- 受支持工具（含 `pi`）走 `sched task submit` 原生派单，禁 `agent-manager spawn` 绕过，未接入按阻塞上报；`plan init` 前主控须以 `sched task submit --help` 核实参数，完整命令写入 `--facts` 与项目入口卡；禁 ROOT 翻 sched 源码/`closeout/`。
- ROOT 准备期严重偏航/上下文膨胀，或主控重构入口卡，须归档清旧计划与旧 ROOT 后新建干净 ROOT；禁旧会话打补丁续跑。
- **重开 `CLOSED`**：依次 `sched plan reopen --project <P> --plan <PLAN>` → `archive_session(..., archived=false)` + `revive_session(...)` → `send_session(...)`；禁 ROOT 复活后自行 reopen，防 `CLOSED+alive` 过渡态。
- ROOT working 循环偏航且排队消息未消费，主控即 mid-turn steer；不可用先中断当前回合再投递。
- **`PLAN_ROOT_PREP_TIMEOUT` 止损**：`read_session` 核对；若 ROOT 仍读文档未写 `BODY.md`，即 mid-turn `steer` 叫停，本回合写出最小 `BODY.md` 并 `sched task submit`，或 `sched plan request-input`；`steer` 不可用先中断再投递。
- **`PLAN_CLOSEOUT_PENDING` 处置**：收到该告警先核查是否属合法外部等待，属实则通知对应 ROOT 执行 `sched plan wait-external --reason "<具体原因>"` 登记并默认保留 ROOT 热待命（不得顺手提议或擅自停机）；否则督促 ROOT 立即收尾关单，不越权代关单。
- **`PLAN_ROOT_STAGNANT` 核查口径**：该告警只告警不停机，且底座已豁免调度器托管在途/等待态（`SPAWNING`、`READY_CHECK`、`SENDING`、`WAIT_QUOTA` 等；全终态待关单另归 `PLAN_CLOSEOUT_PENDING`）。按载荷定向核查：若 `stagnant_reason="zero_task_root_idle"`，核对 ROOT 最终输出并决定派单或立即关单；若有 `intervention_tasks`、`intervention_task_count` 或 `intervention_task_summary`，排查载荷指向的任务并唤醒或介入。准确区分 `AWAITING_ACCEPTANCE`、`BLOCKED`、`TRUST_REQUIRED`、`QUOTA_STOPPED`，禁被动空等。
- **`PLAN_REWORK_CHURN` 软预警纠偏**：该告警为 `alert_only_not_stopped`，不等于 `REWORK_CIRCUIT_OPEN` 硬熔断。核查任务代次及同词干子任务列表，确认是否有重复重开或探针堆叠；仅做一次定向纠偏，要求 ROOT 暂停相关派发、离线诊断或修复公共入口，不强杀正常会话，也不连续新建同前缀/版本后缀任务掩盖重试。
- **`request-input` 驳回口径**：驳回可自动化恢复的人工兜底请求，例如手工配置测试环境、处理隔离冲突或脚本缺口、断开日常终端；要求 ROOT 先执行既有自动化/预检并附失败证据。仅用户亲手凭据/2FA/系统安全弹窗、不可软件恢复的物理断连，或真实产品/范围权衡可转交用户。
- **低配额预警与额度池分流接力**：收到 `ROOT_QUOTA_LOW` 通知或活跃 ROOT 交接申请时，优先核查是否存在其他健康可用的配额池/profile；确认需接力时，经 `sched plan spawn-root` 或 `sched plan set-root --reason ...` 切至健康额度池 profile 接管既有计划（复用原账本与证据目录，严禁重置已验收任务状态），待新 ROOT 确认接手后再归档停机旧 ROOT；若旧 ROOT 仅剩瞬时收口或无替代池，禁频繁插话催促以免耗尽其最后额度。

## 2. 启动期 Trust 核查

建账后主控 `read_session` 检查 `ROOT_SID`；若停 Trust/权限弹窗，按 `SKILL.md` 审批边界核对目录归属、合同与精确 pane 后放行或交用户确认。

## 3. 首条合同

发给 ROOT 的首条启动消息**严格控制在 400 字以内**，仅写 `project`/预建 `plan` ID、2 个入口指针（`sched plan show` 与 `references/root.md`）及必要模型锁定声明，严禁复述 Brief 正文或 `<plan_id>.json` 已有内容：

- **Brief 版本绑定**：主控起草任务书（Brief）头部显式标注 `rule_base=<全局规则仓当前 HEAD 短SHA>`；禁硬拷贝/复述旧版审批/Trust 禁令，统一写“弹窗与审批边界按现役 `SKILL.md` 执行”，遇 `sudo`/交互式密码场景禁只写“立即 `request-input`”，须写按现役 `SKILL.md` 由执行者自建默认嵌套可见终端并负责收尾关闭，防规则冲突；
- 执行 `sched plan show` 读取该计划派单，**不再重复 `sched plan init`**；只按该 runbook 推进、派单、弹窗、收件；
- `references/closeout.md` 仅验收后收尾按需读取（含 `sched pack`、plan pin/gc 与 worktree 回收）；
- 已锁定 `allowed_models` 时首条消息声明“已锁定模型，仅跳过前期选模与退让调研（models-quota.md / rules/MODELS.md 与 sched quota status），不豁免运行期 `WAIT_QUOTA` / `QUOTA_UNKNOWN` 异常阻塞处置”；未锁定选/换模型/额度排查读 `references/models-quota.md`；
- **收尾与归档 ROOT（“不打扰”边界）**：指示 ROOT 用 MCP `send_session` 回复启动者；“不打扰”仅指不向正常执行的活跃会话发无关催促；已 `CLOSED` 计划回报结项的非受保护临时 ROOT，收到回报即确认归档停止（核验 `sched plan show` 为 `CLOSED` 且 Worker 已清，若仍存活立即 `archive + kill`，不因缺回信久等，禁以“不打扰”搁置）；处于 `waiting_external` 的计划**默认保留 ROOT 热待命**，主控不得顺手提议或擅自停机，仅当用户明确要求冷停泊且满足干净停泊前提（无活跃 Worker、无未决 `OPEN` 决策、无未终结任务）时才允许 `archive + kill`（调度器此时自动静默死 ROOT 告警，恢复返工时再拉起）。
- **执行白名单与严禁下场红线**：
  - **允许操作白名单**：主控仅负责用户意图对接、`sched` 计划生命周期与只读状态查询（`plan init/show/list/status/decide/close`、`project check`、`session check-root` 等）、向 ROOT 传达指令与收集汇报，以及用户**显式指定**的纯只读前置核查或“直接运维（不建计划）”操作。
  - **严禁越权下场**：任务归属受管计划（尤其是 `ACTIVE` / `waiting_external` 计划）后，严禁主控亲自下场执行任何开发、调试、构建、单测、基线对照测试、实机 E2E、宿主复算、部署验证或拉起后台测试进程；严禁在计划台账与证据目录之外产出“野生”执行结果或中途接管执行。
  - **ROOT 请求纯路由**：收到 ROOT 经 `request-input` 或跨会话消息发来的请求后，绝不得代 ROOT 下场执行技术操作——属于人工决策、风险授权（如 `waive-gate`）、范围变更或人工物理环境操作的，仅简洁转达用户，待用户拍板后经 `sched plan decide` 或消息写回；属于计划内复算、对照测试、脚本验证、排障或部署核查等可执行工作的，直接退回 ROOT，指示其按计划治理派发受管 Worker 完成。
  - **误触发即时止损**：执行前自检一旦发现即将对受管计划跑测试、改文件或做重型复算，须立即中止，将上下文交还 ROOT 经受管任务推进，不以“顺手验证一下”为由越权操作。
