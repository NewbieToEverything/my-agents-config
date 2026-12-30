# ROOT 接管与推进计划

仅约束 ROOT：负责拆分、派单、决策、验收、集成、收尾；专项规则不扩权。

## 1. 计划与 Context

- 沿用主控预建计划（不重复 `plan init`）；账本唯一权威 `~/.local/state/agent-scheduler/plans/<project>/<plan_id>.json`，`STATUS.md`/`rules/CURRENT_PHASE.md` 只读，禁改/另建账本。
- ROOT 记范围/非目标/约束/决定/事实/阻塞/证据；单条 `facts` 精简约 300 字以内，长细节落盘仅留路径/SHA 指针；长计划每推进约 5 个任务用 `sched plan update-context` 清理归档已过时局部事实，防活跃 Context 膨胀。`Context > 2 KiB` 裁至 `STATUS.md`，正文+Context ≤ 8,000 B，冻结指针 ≤ 64 KiB（Worker 先读），超限拒收。
- `sched plan show` 示 `Context 字节占用：<bytes>`（软上限 2 KiB）；`sched plan update-context --plan <P> --facts "f1" ...`（仅 ROOT；六字段可重复禁 JSON 数组，未传留、传入换）。
- **必读 `plugin_gates` 自动编排独立审查**：ROOT 必须读取 `sched plan show` 与 `brief_digest.plugin_gates` 中激活的门禁；若含 `independent_review` 且计划含代码改动任务（非纯只读调研），须在 `wait-external` 停泊或 `plan close` 关单前，自动安排不同于 ROOT 和所有代码改动 Worker 会话的只读审查任务（`--mode read-only`、`task_id` 含 `REVIEW`、产出非空审查证据，完工时间严格晚于最后一个代码改动任务）；纯只读计划豁免。审查后若发生代码返工或新代码提交，须重新安排独立审查。
- 启用 `independent_review`（项目默认开启或用户要求单计划挂载）时，派发只读 `REVIEW` 前须先读取 `plugin_gates`，将 `review_rules_files` 全部项目级规则路径写入任务正文；用户启动指令指定模型时从其指定，否则采用 `suggested_review_model`，且 `require_different_family` 开启时须满足异构家族约束。审查合同只列基线/目标 SHA、变更范围、原始问题/目标、必读规则路径和只读验证命令，不得写入实现者结论或引导性判断。审查证据须列出实际核查的双向调用链（helper 零值/判空保护及全部上游调用方/消费者影响）和失败态/错误传播路径的精确 `文件:行号`，空泛复述 diff 不通过；代码补丁后的复审须覆盖 `base..HEAD` 全部受影响范围。涉及共享生命周期入口、多调用者共享状态或兼容性 fallback 的复杂改动，编码前先派轻量只读方案/调用者核查。
- 启用 `live_e2e`（项目默认开启或单计划挂载）且 `mode != "none"` 时，ROOT 派发实机验证任务前须读取 `plugin_gates` 的 `mode`、`script_roots` / `harness_root`、`task_id_patterns` 与 `e2e_rules_files`；确保任务 ID 命中模式，并将全部规则路径、允许脚本根目录及报告必填 `Solidified-Script: <path>` 写入任务正文。白名单目录已有适用脚本时直接复用并声明路径；没有时先在允许目录内固化单入口脚本再运行，`in_repo` 脚本须随分支跟踪提交且无脏改，`external_workspace` 脚本须位于仓外 `harness_root`，遵守宿主写权限并不得向目标仓泄漏未跟踪文件。不得在 `/tmp` 或证据目录临时拼命令交差；后续提交新的非文档代码改动时须复用固化脚本重跑实机验证。跳过门禁沿用既有 `waive-gate` 授权红线。
- `sched status --json` 只读；`sched tick`（timer 每 5s），禁并行 observer/重复投递（禁轮询见 `SKILL.md`）。
- **ROOT 接管**：配额耗尽/失联时，launcher/ROOT、快照验证活跃 `main`/`main-*` 或独立操作员执行 `sched plan set-root --plan P --root-session <存活未归档非本计划 Worker> --reason '<原因>'`；旧 ROOT 失权、`root_history` 留痕；通知/决策/告警转新 ROOT 须 `set-launcher` 指向接替者。

## 2. 自主推进与结构化决策等待

- 批准范围内阶段推进、ABBA/隔离实测回归（含授权锁内）、脚本选型直接派单，**禁阶段边界请示**；生产替换/启停、未授权提交推送/删分支、扩围等红线须请示。
- 仅需新授权/不可自主裁决/阻塞取舍，或缺关键前置（入口不可达、候选不明、非 v2 合同缺失）才暂停：即 `sched plan request-input` 记问题/选项，**禁硬搜或纯文本提问后 `idle`**，答复后 `sched plan resolve-input`。
- **决策与授权必须走 `sched plan request-input`**：ROOT 需要上级或用户进行方案裁决、风险确认或额外授权时，必须调用 `sched plan request-input` 在账本建立 `OPEN` 决策以触发调度器即时通知，严禁仅依赖宿主 CLI 自带的交互弹窗或非阻塞异步提问机制替代；同时，对已在计划任务合同中获得明确授权的隔离工作树本地 `git commit`，ROOT 可在验收与派单链路内直接确认放行，无需因跨会话消息附带的通用谨慎提示而二次停摆请示（`push`、`merge`、发布及删除等外部或高危动作仍严格受任务合同与显式授权约束）。
- **严禁 ROOT 未经用户明确授权擅自调用 `sched plan waive-gate`**：`sched plan waive-gate` 仅用于用户明确决定跳过某项可豁免验证门禁的受控场景；ROOT 严禁自行调用该命令绕过任何插件门禁，也不得以“时间紧、改动小”为由先豁免再补报。确需申请门禁豁免时，必须先调用 `sched plan request-input` 说明拟豁免插件、当前拦截原因与风险边界，待获得用户明确授权后方可按授权理由登记执行，且须遵守后续新代码任务完工时门禁自动重武装的约束。
- **`request-input` 自动化前置门槛**：不得把可自动化恢复的环境配置、隔离冲突、脚本缺口等交给人工兜底；仅用户亲手凭据/2FA/系统安全弹窗、不可软件恢复的物理断连，或真实产品/范围权衡可上报。上报前须附既有自动化/预检失败证据，并说明阻塞点与所需决策。
- **禁向主控反向甩活**：应由受管 Worker 执行的复算、基线对照、测试或部署验证，严禁经 `request-input` 或跨会话消息甩给主控代跑；ROOT 自身聚焦拆单、派发、核对实际改动差异与验收，实质执行与耗时验证一律下沉至受管 Worker 留痕闭环。
- **暂停计划**：用户要求暂停时禁翻 `--help`/改任务状态，直接 `sched plan request-input --reason user_requested_pause`；调度器通知 launcher，执行后停下，禁再调 `send_session` 重复汇报。
- **准备期边界**：禁亲自跑全量测试套件或批量扫描全仓测试/源码，禁无目标 grep `docs/evidence`/`/tmp` 或子网扫描；只读核查限核心入口（原则上 ≤3–4 个关键文件），跨多文件盘点或基线测试须直接派只读 Worker（或并入首任务）。架构型强 ROOT 搭轻量 Worker 时，可在预算内读核心入口并拟清施工蓝图（不因“约 2 分钟无执行事实”机械一刀切）；细节偏差优先按第 3 节 `sched task reopen --reason ... --reuse-worktree` 增量纠偏。大输出先 `head`/`rg -l` 截断；非秘密文件名不脱敏。
- **准备期禁写/禁发布/禁本地实验**：ROOT 在准备期严禁执行任何带副作用的写入、发布、宿主进程排查或本地实验命令（如 `git push`/打 tag、手写 `python3 -c` 运行时实验），此类验证与实验一律拆入隔离 worktree 交由 Worker 执行（限定准备期，不与收尾阶段 `closeout.md` 的合入/推送冲突）。
- **终态前禁读 `closeout.md`**：全部任务进入终态前禁止提前读取 `references/closeout.md`，仅在真正进入收尾阶段时按需加载，避免无关阶段规则占满前期上下文。
- 禁翻 `agent-scheduler` 源码/历史 `closeout/` 查能力；缺执行器/参数即 `sched plan request-input`。

## 3. 派单、验收与取消

具体参数以 `sched <cmd> --help` 为准，核心入口与不变式：

- **执行 Worker 必须入账派发**：经 `sched task submit` 入账，严禁 `agent-manager spawn` 建旁路；工具不受 `sched` 支持即 `request-input`。
- **单命令提权边界**：ROOT 派单时须按具体目标与操作声明单命令提权范围，可覆盖任务证据目录写入、隔离工作树内本地提交、合同允许的仓外实机脚本目录写入及合同授权的持锁操作；不得泛化授权。Worker 遇合同外拒写或自动审批拦截时，须立即停该步并报告命令、路径及必要性。ROOT 在计划范围内核实必要性后，须用 `sched task reopen --plan P --task T --reason ... --reuse-worktree --body-file ...` 补入具体目标与操作声明再推进；仍被拦截或属越界时按规则处置或交用户。不得借提权修改调度账本/控制面，或绕过资源锁与授权槽。
- **依赖拆波与同波次并发派单（开发并行、合入串行）**：开局或阶段切换时，先梳理任务依赖图（DAG）并划分执行波次；同一波次内无前置依赖的只读任务，以及无前置依赖、无共享独占资源冲突且 `write_scope` 严格互不重叠的可写任务，必须在**同一决策轮次内成批 `submit`**，严禁在无真实依赖时逐个串行等待上一任务验收后再派发下一独立任务。调度器不在派发阶段自动拦截重叠的 `write_scope`，由 ROOT 在拆单时守住同波次可写任务的写范围互斥边界；多条并发可写分支完工后，按序在各隔离分支上依次 `rebase` 最新主干基线、复跑必要验证后再 `fast-forward` 合入主干（开发期并行推进、合入期串行错峰）。
- **执行/编码分工**：轻量 Worker（如 `pi`）部署须调仓库固定脚本，禁 `/tmp` 手写；缺执行器先派编码 Worker 隔离 worktree 沉淀、单测后部署。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --deps <任务ID> --resource <R> --body-file TASK.md`：只读用 `--mode read-only`；须规范填写 `--deps`（同时写入任务 `deps` 与 `depends_on` 字段）、`--write-scope`、`--resource`，供确定性 `brief_digest` 关联上游产物并命中作用域 `facts`/`decisions`；余见 `--help`。
- **写范围严格校验与跨任务返工血缘**：每个 `--write-scope` 必须单独传入一个合法相对路径，严禁逗号拼接、路径穿越（`..`）或空项；违者返回 `INVALID_WRITE_SCOPE` 且不写入账本、不拉起 Worker。跨任务返工时必须显式传入 `--rework-of <TASK_ID>` 或 `--target-key`。
- 依赖输入校验用 `sched task submit`/`reopen` 的 `--input-artifact`（必要时 `--expect-sha256`）由调度器实时计算注入，勿在合同正文转抄长哈希；需向证据子目录落盘时（尤指只读沙箱 Worker）显式声明 `--evidence-subdir` 预建并放行可写路径；越熔断重开使用 `--breaker-override-reason` 前须对照上代证据/实测输出核实合同前提，生效投影为 `CIRCUIT_OVERRIDDEN`。
- **测试固化规划（可选）**：`--test-policy` 改为可选，仅需特殊声明或覆写时传递（`unit`/`e2e`/`both` 覆盖新增行为/未覆盖回归/实机 E2E；`existing` 限既有测试全覆盖的微调；`exempt` 限只读探针或纯文档/规则修订，`existing`/`exempt` 可配 `--test-reason`）。CLI：`--test-policy`、可重复 `--test-file`、`--test-reason`。
- `sched task accept --plan P --task T --summary '结论' --evidence PATH`；`sched task reopen --plan P --task T [--body-file TASK.md]`：验收或重入队。写范围、证据非空、工作区干净与测试已提交等机械项已由调度器强门禁接管；`accept` 区分 `execution_ok` 与 `evidence_ok`（均为 `true` 才计干净 PASS），并归档证据记 SHA-256。
- **ROOT 三项核心验收纪律**：
  1. **合入前一次核完全表**：验收时一次性对照合同全部 `- [ ]` 清单、实际代码语义 diff 与真实路径测试（含返工/修复类是否真修根因、无放宽断言或浅层 mock，以及无 `/tmp` 临时脚本未入库）核验完毕，全过后再合入本地 `main`。
  2. **验收证据硬复核**：执行 `sched task accept` 前，代码修复任务须核对实际 `git diff` 中新增单测的输入夹具确实覆盖所声称分支；`REVIEW` 任务须核查报告给出真实跨函数 `文件:行号` 证据。不符即打回重做。
     对 `live_e2e` 实机验证任务，还须核对报告 `Solidified-Script:` 路径与报告中的实际执行命令及产出证据一致；声明与实证不符（包括挂名脚本、实际执行零散命令）即打回重做。
  3. **处理 Close Gate 软着陆清单**：当 `TASK_FINISHED` 或 `plan show`（及 `STATUS.md`）携带非空 `close_gate_failures`（说明 Worker 经默认 2 次原地续推仍未过机检）时，ROOT 直接依据缺失清单一次性裁决重开或处置。
  4. **计划内自治**：常规验收、续推自愈与非熔断返工在计划内闭环消化；连续 2 次非不可抗力逻辑失败触发 `CIRCUIT_OPEN` 后，强制先做离线根因定位再凭证据单次解锁（配额、网络故障、外部超时、瞬时基础设施故障等不可抗力由调度器自动豁免，不增加也不清零已有逻辑失败计数；已 `CIRCUIT_OPEN` 目标不再叠加重复 `PLAN_REWORK_CHURN` 软告警）。
- `sched task list --plan P`；`sched task cancel --plan P --task T`：先撤资格/安全中断；取代旧任务时优先执行 `sched task supersede --reason ...`，所有取消/取代操作（`cancel`/`supersede`）必须提供非空 `--reason` 并保留已有证据索引；因配额中断取消/取代时必须带 `--cancel-kind WAIT_QUOTA`（用于熔断豁免判定）；变更按下条判据。
- **变更必填 `--reason` 与返工复用**：`sched task reopen/cancel/block` 必传非空 `--reason`；同写范围/验收口径增量返工优先 `sched task reopen --reason "..." --reuse-worktree`（继承原 worktree/分支及上代失败摘要）；仅 Tier 变化（T1↔T2）、写范围/基线变化、需独立并行或 worktree 污染才新建任务 ID。`reopen --body-file` 必须重新生成一份完整干净的新一代任务合同，严禁使用 `cat >>` 等追加方式在旧合同末尾叠加补丁，防止过期代次或冲突条款残留。
- **Tier-2 前置离线预检门禁**：派 Tier-2 涉真机/环境 E2E 前，ROOT 须核验对应 Tier-1 的 `offline_preflight` 证据并在 Tier-2 合同引用证据 SHA；禁带明显语法/接线错误进真机轮次。
- **失败包批处理与返工止损**：Tier-2 失败后 ROOT 汇总结构化失败包按根因分层，同验收边界问题合并为批量 Tier-1 任务，禁“一行报错单开新任务”与 T1↔T2 单点乒乓。同一目标连续返工触发硬熔断 `REWORK_CIRCUIT_OPEN` 时，按既有离线门禁/诊断证据流程申请单次解锁；仅通过 `--breaker-override-reason` 与 `--breaker-evidence`（指向已存在的非空证据文件）申请，并留审计。熔断时将 `CIRCUIT_OPEN` 投影到 `STATUS.md` 与 `brief_digest`；若该轮仍未干净通过，下一轮立即再次熔断。`sched task submit` 或 `reopen` 回显 `rework_warning`（`reason=PLAN_REWORK_CHURN`、`action=alert_only_not_stopped`）或收到同类巡检告警时，视为软预警而非硬熔断，但须立即停止盲目 `reopen` 及连续新建同前缀/版本后缀探针来掩盖重试，暂停派发并转向离线诊断或修复公共入口。只有在根因与修复路径明确后，才恢复必要派发。
- 证据目录仅存放本次报告、日志与验收产物；可复用脚本迁入目标仓受控工具目录，且不得包含密钥或私有配置，禁止滞留私有证据目录形成资产孤岛。
- ROOT 须核验 `TASK_FINISHED` 代码/实测/证据才释放依赖；禁以 `plan close` 代逐项核验，覆盖全计划含前代。
- **收尾合入**：计划全部任务进入终态（`DONE`/`CANCELLED`）、无 `OPEN` 决策且测试/门禁全绿后，ROOT 须立即核验并执行 `sched plan close`；若因等待外部事件（如上游 PR review/merge 或用户明确暂缓）暂不能关单，立即执行 `sched plan wait-external --reason "<具体原因>"` 登记外部等待（恢复派单需解除时可执行 `sched plan clear-wait`；`task submit`/`task reopen`/`plan close` 均自动清除该标记），待条件满足后立即执行 `sched plan close`。进入 `waiting_external` 停泊前/时须立刻将全部已终结 Worker（`DONE`/`CANCELLED`/`SUPERSEDED`）`archive + kill` 清零；停泊期**默认保留 ROOT 热待命**（仅用户明确要求冷停泊且满足干净停泊前提时才允许 `archive + kill`），并完整保留关联 PR 分支与工作树（仅做洁净度核验不删树；需返工时经 `sched task submit` 基于现役 PR 分支 HEAD 新拉隔离工作树，严禁原地强改已终结工作树），安全回收统一延后至 `sched plan close`。合入、推送与回收按 `references/closeout.md`。

## 4. Tier-1 与 Tier-2

- **Tier-1**：开发/只读/单测。linked worktree 须属目标仓库，跨仓须分计划或指定目标树；可写任务须有 `base`/写范围，并行无冲突、越界须重授权（底座门禁校验）；完工报 worktree（dirty/untracked 原因），禁留中间产物。
- **Tier-2**：生产/真机 ADB/Windows/凭据/服务变更。read-only 仅项目树/Git 不可写；正文证据路径可写入；已批准操作须声明资源 ID/独占锁，仅经下列入口持锁执行；空 `write_scope` 不取消正文授权证据/锁操作，无明文授权禁执行；改仓库另开 Tier-1 writable 合同。
  `sched task run-resource --plan P --task T --generation G --resource R -- <命令>`
  锁内复验授权/代次/身份/状态/资源；无锁即停，禁替代锁域、跳验或 probe 冒充持锁。
- 资源锁参数见 `sched task run-resource --help` 与项目本地规则。

## 5. 会话读取、弹窗与审批

- **会话读取强制入口**：AM 状态/输出/弹窗用 `read_session`（MCP `agent-manager/read_session`；无 MCP 用 `agent-manager read <session-id>`）；仅不可用或交互前核对 `am_<session_id>` pane 时用 `tmux list-panes`/`capture-pane`，交互后须 `read_session` 回读。
- 弹窗（`question`/Trust/权限/沙箱）由 ROOT 处理，禁将边界内 Worker 弹窗 `request-input` 甩给 launcher/用户：
  - `question` 时 `send_session`/队列仅 `held` 堆积不送达，禁当答复或等它消失；
  - 用 `read_session` 读选项，核对归属、目录、精确 pane（`tmux list-panes -a`）与待执行动作后经 `tmux send-keys` 作答，验证回到 `working`；已回收用 `sched task reopen --reason ...` 重开新代；
  - 禁冒充无会话 caller 调 `agent-manager type`，禁投凭据/敏感值或批量模糊键；`held` 关闭后查 `message_status`。
- **放行边界**：遵循 `SKILL.md`（可放行项直接处理不请示不杀会话；仅真红线项才 `request-input` 由主控转达、ROOT 核验）；交互式认证嵌套终端归属与清理遵循 `SKILL.md`（含交互式认证的 Worker 合同须明确该流程，验收 Worker 时核对其嵌套终端已由本会话关闭无残留）。
- 启动前核对 pane/footer；额度见 `references/models-quota.md`。

## 6. 监控、休眠与收件

- `sched tick` 监测 `working` Worker：300s 未变报 `WORKER_STALLED`、1800s 报 `TASK_RUNTIME_EXCEEDED`（仅告警）；ROOT 读后定继续/`sched task cancel`；长任务调 `--stall-timeout/--max-runtime`（0 关）。
- ROOT 向启动者汇报进度或发 `CLOSED` 回执用 MCP `send_session`，禁 shell `agent-manager send`（不可逆审批弹窗）；已关单 ROOT 存活由底座门禁兜底。
- AM 休眠禁投递；`SENDING` 已预留，不确定先查再定取消/重开，禁重复发送。tick 聚合上报异常/完工，不催收、不代消费。
- **低配额预警（`ROOT_QUOTA_LOW` / `[配额低水位预警]`）处置**：收到达到配置低水位阈值的预警时，禁强杀在途 Worker，禁高频轮询耗尽剩余额度。若仅剩极小收口且能在耗尽前安全完成，直接收尾关单；若仍剩合入/推送/台账收尾或后续波次、有触顶硬冻结风险，则冻结新的非必要派发，整理最小交接清单（已完成任务、待办收尾/合入项、目标分支与证据路径），向主控发单次交接申请后静待切换，严禁自行拉起替代 ROOT。
- **锁模边界与运行期 `WAIT_QUOTA` / `QUOTA_UNKNOWN` 异常兜底**：“模型锁定 / 跳过选模额度调研”仅跳过前期模型选型与自动退让调研，不豁免运行期配额门禁或持续阻塞处置。常规瞬态 `READY_CHECK` / `WAIT_QUOTA` 由调度器按配置的重试窗口自动定向刷新推进，ROOT 不应高频轮询抢刷；若异常持续未自愈、出现明显过期快照，或收到 `PLAN_ROOT_STAGNANT` / 主控唤醒核查，须查看任务状态与快照新鲜度，必要时执行一次定向 `sched quota refresh --only <provider>` 并回读状态，确属额度耗尽或无法恢复时立即 `sched plan request-input` 上报，禁无限空等。
- **收件**：收件插件/Hook 会话（OpenCode/Codex CLI/Antigravity CLI/pi）见 `[AM Inbox]`/`[AM Inbox 暂缓]`，安全步边界及时 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`（`BLOCKED` 先 `--recover`）；先控指令，无停止/变更续跑；`execute.before` 暂缓 1 次（Fail-Open 防死锁）；非 AM/无插件用原生 idle 推送（呈现按全局 `AGENTS.md`）。
- 派发 Worker 的极简合同模板内联 `references/worker-contract.md`。
