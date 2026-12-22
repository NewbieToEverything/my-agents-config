# ROOT 接管与推进计划

以下职责只约束 ROOT：ROOT 负责拆分、派单、决策、验收、集成与收尾；具体工作由 ROOT 委派。已委派 Worker 依固定角色声明与本代合同直接完成工作，不再拆单。专项规则不扩权。

## 1. 计划与 Context

- 沿用主控预建计划（不重复 `plan init`）；账本唯一权威 `~/.local/state/agent-scheduler/plans/PROJECT/PLAN.json`，`STATUS.md`、`rules/CURRENT_PHASE.md` 只读，禁手改或另建账本。
- ROOT 记录范围/非目标/约束/决定/事实/阻塞/证据。`Context > 2 KiB` 时裁至 `STATUS.md`；正文 + Context 内联 ≤ 8,000 B，冻结指针 ≤ 64 KiB（Worker 先读），超限拒收。
- 合同/证据/Git 禁含凭据、隐私或隐藏配置。
- CLI 速查：`sched plan show` 显示 `Context 字节占用：<bytes>`（软上限 2 KiB）；`sched plan update-context --plan <P> --facts "f1" ...`（仅 ROOT 可写，六字段可重复、禁 JSON 数组；未传字段保留，传入整体替换）。
- `sched status --json` 只读；`sched tick` 由 timer 每 5s 调用，禁 Agent 轮询、并行 observer 或重复投递。
- **ROOT 接管**：配额耗尽/失联时由当前 launcher/ROOT、快照验证活跃 `main`/`main-*` 或独立操作员执行 `sched plan set-root --plan P --root-session <存活未归档非本计划 Worker> --reason '<原因>'`；旧 ROOT 失权、`root_history` 留痕，Worker 通知转新 ROOT，决策/告警改发新 ROOT 须 `set-launcher` 指向接替者。

## 2. 自主推进与结构化决策等待

- 已批准范围内阶段推进、ABBA/隔离实测回归（含授权锁内）、脚本选型须直接派单；**禁在阶段边界停下请示**。生产替换/启停、未授权提交推送/删分支、扩围等红线须请示。
- 仅需新授权、不可自主裁决的范围/阻塞取舍，或缺少关键前置执行事实（目标入口不可达/缺失、候选产物不明、非 v2 执行者合同缺失）才暂停：立即执行 `sched plan request-input` 登记问题/选项，**禁硬搜或纯文本提问后 `idle`**；答复到达后执行 `sched plan resolve-input`。
- **暂停计划**：用户要求暂停时禁翻 `--help` 或改任务状态，直接 `sched plan request-input --reason user_requested_pause` 并通知 launcher 后停下。
- 准备阶段约 2 分钟内未取得可执行事实即停机 `request-input`；禁无目标递归 grep `docs/evidence`/`/tmp` 或自发子网扫描；大输出先 `head`/`rg -l` 截断；不脱敏非秘密文件名（如 `~/.ssh` 配置文件名）。
- 禁翻 `agent-scheduler` 源码或历史 `closeout/` 查工具能力；缺执行器/参数事实即 `sched plan request-input`。
- **禁止轮询/等待**：禁 `sleep`/延时/`wait_for_session`/`wait_session`/`agent-manager wait`/循环 `sched task list`/`sched status`/`read_session` 等待；派单后无验收/审批/可派事项即回 `idle` 等 `sched` 5s tick（working 阻塞推送）。

## 3. 派单、验收与取消

具体参数以 `sched <cmd> --help` 为准，核心入口与不变式：

- **执行 Worker 必须入账派发**：ROOT 派发任何执行 Worker 必须经 `sched task submit` 入账，严禁 `agent-manager spawn` 创建账本外旁路；工具未被 `sched` 支持时立即 `request-input` 上报阻塞。
- **执行/编码分工红线**：派给轻量执行型 Worker（如 `pi`）的部署任务必须调用仓库现成固定脚本，禁止在 `/tmp` 从零手写；缺固定执行器时先派编码型 Worker 在隔离 worktree 沉淀并单测后再派部署。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --body-file TASK.md`：只读用 `--mode read-only`；依赖先登记；其余参数见 `--help`。
- `sched task accept --plan P --task T --summary '结论' --evidence PATH`；`sched task reopen --plan P --task T [--body-file TASK.md]`：验收或重入队。证据/worktree/`write_scope` 校验由底座代码硬门禁兜底；`accept` 自动按方式 2 将任意格式证据原样归档至 `state_dir/artifacts/<P>/<PLAN>/evidence/` 并记录 SHA-256，原始过程产物不进项目 Git 仓库。
- `sched task list --plan P`；`sched task cancel --plan P --task T`：先撤资格/安全中断；需求变更时旧代取消、新代派发。
- ROOT 必须核验 `TASK_FINISHED` 的代码/实测/证据才释放依赖；禁止仅以 `plan close` 代替逐项核验；核验覆盖全计划含前代。

## 4. Tier-1 与 Tier-2

- **Tier-1**：开发/只读/单测。Git linked worktree 必须属于目标仓库；跨仓库必须分计划或指定目标树；可写任务须有 `base`/写范围；并行无冲突，越界须重新授权（越界校验由底座代码硬门禁兜底）。Worker 完工须报告 worktree（含 dirty/untracked 原因），禁留中间产物。Codex 本地 Git 写操作（add/commit/cherry-pick 等）遇沙箱只读错误在沙箱外执行。
- **Tier-2**：生产/真机 ADB/Windows/凭据/服务变更。read-only 仅表示项目工作树/Git 不可写；正文明确列出的证据路径可按合同写入，已批准操作须声明资源 ID、独占锁并仅通过以下入口持锁执行。空 `write_scope` 不取消正文授权的证据/锁内操作；无明文授权仍禁止执行。需要改仓库时另开 Tier-1 writable 合同。
  `sched task run-resource --plan P --task T --generation G --resource R -- <命令>`
  锁内复验授权/代次/身份/状态/资源；无锁即停，禁替代锁域、跳验或用 probe 冒充持锁。
- 具体资源锁参数见 `sched task run-resource --help` 与项目本地规则。

## 5. 会话读取、弹窗与审批

- **会话读取强制入口**：AM 状态/输出/弹窗必须用 `read_session`（MCP `agent-manager/read_session`；无 MCP 用 `agent-manager read <session-id>`）。仅 `read_session` 不可用或原生交互前核对 `am_<session_id>` 精确 pane 时可用 `tmux list-panes`/`capture-pane` 辅助；交互后必须用 `read_session` 回读。
- 弹窗（`question`/Trust/权限/沙箱）：
  - `question` 时 `send_session`/队列只保持 `held` 并堆积，不送达，禁把它当答复或等其自动消失；
  - 用 `read_session` 读选项，ROOT/主控核对归属、目录、选项、`am_<session_id>` 精确 pane（`tmux list-panes -a`）与待执行动作后，经 `tmux send-keys` 作答并验证回到 `working`；
  - 禁冒充无会话 caller 调 `agent-manager type`，禁投凭据、敏感值或批量模糊键；`held` 关闭后查 `message_status`。
- **普通审批直接放行边界**：已批准且有使用记录项目/worktree 内、属既有授权（用户指示、合同、读写/构建/测试/Git 状态/差异/提交推送等）的普通目录 Trust 与命令/沙箱审批，ROOT/主控直接放行，不请示用户、不杀会话；仅该目录/会话、非全局；优先单次/会话级，`always allow`/写设置仅限当前已批准目录且不扩权，禁改全局/安全设置。
- **必须交用户本人处理**：越界/扩权/新授权、Hooks/安全 Trust、新目录、凭据/敏感信息、生产/破坏性操作、存疑或无法确认的提示；预置可见终端/命令报阻塞，禁自动确认、模拟审批；主控转达、ROOT 核验。
- 启动前核对 pane/footer；额度检查见 `references/models-quota.md`。

## 6. 监控、休眠与收件

- `sched tick` 监测 `working` Worker：300s 未变报 `WORKER_STALLED`，1800s 报 `TASK_RUNTIME_EXCEEDED`，仅告警；ROOT 先读再决定继续或 `sched task cancel`。长任务用 `--stall-timeout/--max-runtime` 调整（0 关闭）。
- ROOT 向启动者汇报进度或发送 `CLOSED` 回执必须用 MCP `send_session`，严禁 shell `agent-manager send`（触发不可逆命令审批弹窗）；已关单 ROOT 存活兜底由底座代码硬门禁负责。
- AM 休眠禁投递；`SENDING` 已预留，不确定先查再决定取消/重开，禁重复发送。tick 聚合上报异常/完工，不催收、不代消费。
- **OpenCode 收件**：只读 `opencode-am-inbox`；见 `[AM Inbox]` 或 `[AM Inbox 暂缓]` 即 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`（`BLOCKED` 先 `--recover`）；先处理控制令，无停止/变更指令则续跑；无视 `execute.before` 提醒暂缓 1 次（Fail-Open 防死锁）；非 AM/无插件用原生 idle 推送。
- 派发给 Worker 的极简合同模板内联 `references/worker-contract.md`。
