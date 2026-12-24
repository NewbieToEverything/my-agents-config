# ROOT 接管与推进计划

仅约束 ROOT：负责拆分、派单、决策、验收、集成与收尾；已委派 Worker 按角色声明与本代合同直接执行，不再拆单；专项规则不扩权。

## 1. 计划与 Context

- 沿用主控预建计划（不重复 `plan init`）；账本唯一权威 `~/.local/state/agent-scheduler/plans/PROJECT/PLAN.json`，`STATUS.md`、`rules/CURRENT_PHASE.md` 只读，禁手改/另建账本。
- ROOT 记录范围/非目标/约束/决定/事实/阻塞/证据。`Context > 2 KiB` 裁至 `STATUS.md`；正文+Context ≤ 8,000 B，冻结指针 ≤ 64 KiB（Worker 先读），超限拒收。
- 合同/证据/Git 禁含凭据、隐私或隐藏配置。
- CLI：`sched plan show` 显示 `Context 字节占用：<bytes>`（软上限 2 KiB）；`sched plan update-context --plan <P> --facts "f1" ...`（仅 ROOT；六字段可重复禁 JSON 数组，未传保留、传入替换）。
- `sched status --json` 只读；`sched tick` 由 timer 每 5s 调用，禁 Agent 轮询、并行 observer 或重复投递。
- **ROOT 接管**：配额耗尽/失联时，当前 launcher/ROOT、快照验证活跃 `main`/`main-*` 或独立操作员执行 `sched plan set-root --plan P --root-session <存活未归档非本计划 Worker> --reason '<原因>'`；旧 ROOT 失权、`root_history` 留痕，Worker 通知及决策/告警转新 ROOT 须 `set-launcher` 指向接替者。

## 2. 自主推进与结构化决策等待

- 已批准范围内阶段推进、ABBA/隔离实测回归（含授权锁内）、脚本选型直接派单；**禁在阶段边界停下请示**。生产替换/启停、未授权提交推送/删分支、扩围等红线须请示。
- 仅需新授权/不可自主裁决范围/阻塞取舍，或缺关键前置事实（入口不可达/缺失、候选产物不明、非 v2 执行者合同缺失）才暂停：立即 `sched plan request-input` 登记问题/选项，**禁硬搜或纯文本提问后 `idle`**；答复后 `sched plan resolve-input`。
- **暂停计划**：用户要求暂停时禁翻 `--help` 或改任务状态，直接 `sched plan request-input --reason user_requested_pause`；调度器自动通知 launcher，ROOT 执行后直接停下，严禁再额外调用 `send_session` 重复汇报。
- 准备阶段约 2 分钟无执行事实即停机 `request-input`；禁无目标 grep `docs/evidence`/`/tmp` 或自发子网扫描；大输出先 `head`/`rg -l` 截断；不脱敏非秘密文件名（如 `~/.ssh` 配置文件名）。
- 禁翻 `agent-scheduler` 源码或历史 `closeout/` 查工具能力；缺执行器/参数事实即 `sched plan request-input`。
- **禁止轮询/等待**：按 `SKILL.md` 禁令；派单后无验收/审批/可派事项即回 `idle` 等 `sched` 5s tick（working 阻塞推送）。

## 3. 派单、验收与取消

具体参数以 `sched <cmd> --help` 为准，核心入口与不变式：

- **执行 Worker 必须入账派发**：派发执行 Worker 必须经 `sched task submit` 入账，严禁 `agent-manager spawn` 创建账本外旁路；工具未被 `sched` 支持时立即 `request-input`。
- **执行/编码分工红线**：派给轻量执行型 Worker（如 `pi`）的部署任务须调用仓库固定脚本，禁在 `/tmp` 手写；缺执行器时先派编码 Worker 在隔离 worktree 沉淀并单测后再部署。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --body-file TASK.md`：只读用 `--mode read-only`；依赖先登记；其余参数见 `--help`。
- **测试固化规划**：拆解任务时须为每个新任务声明 `test_policy`：`unit`/`e2e`/`both` 覆盖新增功能、修复未覆盖回归 Bug、需编写/执行新的实机/跨端/E2E 自动化验证，须建单阶段规划测试固化任务并指定策略；`existing` 仅限纯重构、日志/文案/小配置微调且既有测试完整覆盖、未编写新验证脚本；`exempt` 仅限纯只读探针（`*-PROBE`）或纯文档/规则修订；`existing`/`exempt` 必填 `test_reason`。CLI：`--test-policy`、可重复 `--test-file`、`--test-reason`。
- `sched task accept --plan P --task T --summary '结论' --evidence PATH`；`sched task reopen --plan P --task T [--body-file TASK.md]`：验收或重入队。底座硬门禁校验证据/worktree/`write_scope`；`accept` 按方式 2 原样归档证据至 `state_dir/artifacts/<P>/<PLAN>/evidence/` 并记 SHA-256，原始产物不进项目 Git。
- **验收测试固化门禁**：ROOT 验收与关单前须核对——执行记录/验收证据出现临时验证/实机脚本（如 `/tmp` 脚本）或新增行为却未入库登记、未登记 `test_files`，或借 `existing`/`exempt` 绕过固化，直接判定验收不通过；`existing` 须跑通既有回归并核对 `test_reason` 覆盖依据。
- `sched task list --plan P`；`sched task cancel --plan P --task T`：先撤资格/安全中断；需求变更时旧代取消、新代派发。
- ROOT 必须核验 `TASK_FINISHED` 的代码/实测/证据才释放依赖；禁止仅以 `plan close` 代替逐项核验；核验覆盖全计划含前代。
- **默认收尾合入**：目标明确计划全部任务 `DONE`/`PASS`、无 `OPEN` 且测试/门禁全绿时，按 `references/closeout.md` 收尾前 cleanly rebase 并 fast-forward 合入 `merge_ref`；歧义/取舍/冲突/门禁失败禁硬合，登记 `OPEN` 或保留分支交用户裁决。

## 4. Tier-1 与 Tier-2

- **Tier-1**：开发/只读/单测。linked worktree 须属目标仓库；跨仓库须分计划或指定目标树；可写任务须有 `base`/写范围；并行无冲突，越界须重新授权（越界校验由底座硬门禁兜底）。Worker 完工报告 worktree（含 dirty/untracked 原因），禁留中间产物。Codex 本地 Git 写（add/commit 等）遇沙箱只读错误在沙箱外执行。
- **Tier-2**：生产/真机 ADB/Windows/凭据/服务变更。read-only 仅项目工作树/Git 不可写；正文列出的证据路径可按合同写入，已批准操作须声明资源 ID 与独占锁，仅经以下入口持锁执行。空 `write_scope` 不取消正文授权的证据/锁内操作；无明文授权禁执行。需改仓库时另开 Tier-1 writable 合同。
  `sched task run-resource --plan P --task T --generation G --resource R -- <命令>`
  锁内复验授权/代次/身份/状态/资源；无锁即停，禁替代锁域、跳验或用 probe 冒充持锁。
- 具体资源锁参数见 `sched task run-resource --help` 与项目本地规则。

## 5. 会话读取、弹窗与审批

- **会话读取强制入口**：AM 状态/输出/弹窗用 `read_session`（MCP `agent-manager/read_session`；无 MCP 用 `agent-manager read <session-id>`）。仅 `read_session` 不可用或原生交互前核对 `am_<session_id>` 精确 pane 时用 `tmux list-panes`/`capture-pane` 辅助；交互后须用 `read_session` 回读。
- 弹窗（`question`/Trust/权限/沙箱）：
  - `question` 时 `send_session`/队列只保持 `held` 并堆积，不送达，禁把它当答复或等其自动消失；
  - 用 `read_session` 读选项，ROOT/主控核对归属、目录、选项、`am_<session_id>` 精确 pane（`tmux list-panes -a`）与待执行动作后，经 `tmux send-keys` 作答并验证回到 `working`；
  - 禁冒充无会话 caller 调 `agent-manager type`，禁投凭据/敏感值或批量模糊键；`held` 关闭后查 `message_status`。
- **普通审批直接放行边界**：已批准/已确认可信目录及其子目录、以及同属可信上级目录或已批准/已登记项目下新建的派生隔离 worktree 内，普通目录 Trust（不因新建 worktree 路径本身视为陌生新目录）与属既有授权（用户指示、合同、读写/构建/测试/Git 状态/差异/提交推送等）的命令/沙箱审批，ROOT/主控核对目录归属与精确 pane 后直接放行，不请示不杀会话；仅该目录/会话、非全局；优先单次/会话级，`always allow`/写设置仅限当前已批准目录且不扩权，禁改全局/安全设置。
- **必须交用户本人处理**：越界/扩权/新授权、Hooks/安全 Trust、可信根与已批准项目外的陌生新目录、凭据/敏感信息、生产/破坏性操作、存疑/无法确认提示；预置可见终端/命令报阻塞，禁自动确认、模拟审批；主控转达、ROOT 核验。
- 启动前核对 pane/footer；额度见 `references/models-quota.md`。

## 6. 监控、休眠与收件

- `sched tick` 监测 `working` Worker：300s 未变报 `WORKER_STALLED`，1800s 报 `TASK_RUNTIME_EXCEEDED`，仅告警；ROOT 先读再定继续或 `sched task cancel`。长任务用 `--stall-timeout/--max-runtime` 调整（0 关闭）。
- ROOT 向启动者汇报进度或发 `CLOSED` 回执用 MCP `send_session`，严禁 shell `agent-manager send`（不可逆命令审批弹窗）；已关单 ROOT 存活兜底由底座代码硬门禁负责。
- AM 休眠禁投递；`SENDING` 已预留，不确定先查再决定取消/重开，禁重复发送。tick 聚合上报异常/完工，不催收、不代消费。
- **收件**：启用收件插件/Hook 的会话（含 OpenCode、Codex CLI、Antigravity CLI 与 pi）收到 `[AM Inbox]`/`[AM Inbox 暂缓]`，安全步边界及时 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`（`BLOCKED` 先 `--recover`）；先控制令，无停止/变更续跑；`execute.before` 暂缓 1 次（Fail-Open 防死锁）；非 AM/无插件用原生 idle 推送；收件自然呈现；前台主动消费后严禁以无关吞件，须当轮响应呈现内容；已 CLOSED 计划回报结项的非受保护临时 ROOT 收到回报后直接确认其已归档停止（仍存活则按规归档停止），不得以“不打扰”为由搁置。
- 派发给 Worker 的极简合同模板内联 `references/worker-contract.md`。
