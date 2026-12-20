# Agent Manager 调度规则 v2

## 1. 适用范围与角色

仅 AM 流程；独立 CLI 禁启用/冒充/接触队列。归属按绑定/快照；授权维护可独立。

ROOT 仅拆分/派单/决策/验收/集成/收尾、只读计划/证据及 sched/交互；任何具体工作（含只读/单步）均派 Worker；Worker 本代、不另派。专项规则有效，不扩权。

## 2. 统一入口

`sched`，支持 --json；注册项目，重名加 --project。

- `sched plan init --project P --plan P --root-session ROOT --goal '目标'`：可重复 scope/non-goals/constraints/decisions/facts/blockers。
- `sched plan show --plan P`；`sched plan update-context --plan P --decisions '决定' --facts '事实'`：传入替换/未传留；仅 ROOT。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --body-file TASK.md`：只读 `--mode read-only`；重复`--deps/--resource/--write-scope`；`--profile`/`--tool codex`；`--default-model/--allowed-model/--disable-deepseek-backoff`。依赖先登记。
- `sched task list --plan P`；`sched task cancel --plan P --task T`：先撤资格/安全中断；需求变更旧代取消/新代派发。
- `sched task accept --plan P --task T --summary '结论' --evidence PATH`；`sched task reopen --plan P --task T [--body-file TASK.md]`：验收或重入队。
- `sched task handover --plan P --task T --model ID [--note TEXT]`或`--profile opencode-deepseek`：核额度/撤旧代/停回读复用 worktree，留 ID 增代次。
- `sched quota status|refresh|mark-exhausted|clear`：`refresh --only codex,copilot`，`mark-exhausted --model ID --reason TEXT [--reset-at ISO]`，`clear --model ID`。
- `sched plan close --plan P`：唯一默认收尾门；最新 DONE/CANCELLED、前代 SUPERSEDED，先交付、全计划 worktree 处置，再清 Worker；任一门禁失败禁 CLOSED。
- `sched status --json`只读；`sched tick` timer 每 15s 调用，禁 Agent 轮询/并行 observer/重复投递。

## 3. Context 与合同

状态源`~/.local/state/agent-scheduler/plans/PROJECT/PLAN.json`；`STATUS.md`/`rules/CURRENT_PHASE.md`只读，禁手改/平行账本。ROOT 记范围/非目标/约束/决定/事实/阻塞/证据。Context >2 KiB 裁至`STATUS.md`；正文+Context ≤8000 B 内联，>8000（≤64 KiB）冻结文件指针，Worker 先读；>64 KiB 拒收。合同/证据/Git 禁含凭据/隐私/隐藏配置。

Worker 仅改合同范围/留用户修改；报变更/测试/退出码/产物/阻塞/证据，未测禁报 PASS。ROOT 核 TASK_FINISHED 代码/实测/证据才释依赖。

## 4. 任务与交互红线

### 必须让出（Yield）

- 禁`sleep`/延时/`wait_for_session`/`wait_session`/循环`sched task list`/`sched status`/`read_session`等待。
- 派单后无验收/审批/可派事项即回`idle`等`sched` 15s tick（working 阻塞推送）。

- Tier-1：开发/只读/单测；Git 独立 linked worktree 须属目标仓库，跨仓库分计划或指定目标树；可写须 base/写范围；并行无冲突/越界重授权。Worker 完工如实报 worktree（含dirty/untracked原因），禁留中间产物；ROOT 核对全计划含前代，不得以 plan close 代核对。
- Tier-2：生产/真机ADB/Windows/凭据/服务变更；声明资源ID、独占锁；`sched task run-resource --plan P --task T --generation G --resource R -- <命令>`，锁内复验授权/代次/身份/状态/资源；无锁即停，禁替代锁域/跳验/仅凭probe称持锁。
- 会话读取强制入口：ROOT、主控及 Worker 查询 AM 管理的 Worker/ROOT 等会话状态、当前输出或 question/Trust/权限选项时，必须使用 Agent Manager 的 `read_session`（MCP `agent-manager/read_session`；无 MCP 时用 `agent-manager read <session-id>`），不得以 `tmux capture-pane` 作为常规状态/提示读取手段（含 AGY ROOT 查询 Worker）。仅当 `read_session` 不可用，或执行 `tmux send-keys` 原生交互前必须核对 `am_<session_id>` 精确 pane 归属时，才可用 `tmux list-panes -a`/`capture-pane` 辅助，并在交互后用 `read_session` 回读确认。
- 弹窗（question/Trust/权限/沙箱）：`question`时`send_session`/队列只`held`不送达，禁作答复/等消失；用`read_session`读选项，ROOT/主控核对归属/目录/`am_<session_id>`精确 pane（`tmux list-panes -a`）后`tmux send-keys`作答并验 working；禁冒充无会话 caller 调`agent-manager type`、投凭据/敏感值/批量模糊键；held 关闭后查`message_status`。已批准且已用目录内既有授权动作（合同/读写/构建/测试/Git），普通目录 Trust/命令审批 ROOT/主控直接放行，不请示/杀会话；优先单次/会话级；always allow/写设置仅已批准目录、不扩权，禁全局/安全设置。
- 越界/扩权/新授权、Hooks/安全 Trust、新目录、凭据/敏感信息、生产/破坏性操作或存疑提示归用户：预置可见终端/命令报阻塞，禁自动确认/模拟审批；主控记录转达用户答复，ROOT 核验。
- 模型/额度见§5；启动核pane/footer。
- `sched tick`监测`working` worker：300s未变报`WORKER_STALLED`，1800s 报`TASK_RUNTIME_EXCEEDED`，仅告警；ROOT 先读会话再定继续/`sched task cancel`，长任务用`--stall-timeout/--max-runtime`调（0关）。
- AM 休眠禁投递；SENDING 已预留，不确定先查再定取消/重开，禁重发。tick 聚合报异常/完工，不催收/代消费。
- OpenCode 只读`opencode-am-inbox`：见`[AM Inbox]`/`[AM Inbox 暂缓]`即跑`agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json`排空至`EMPTY`，`BLOCKED`先`--recover`；先处理控制令，无停/变续跑；无视提醒`execute.before`暂缓1次，Fail-Open防死锁；非AM/无插件原生idle推送。

## 5. 模型/额度

共用`~/.local/state/agent-scheduler/model-quota.json`/`quota-overrides.json`；探针只读脱敏/单写者；`sched quota status|refresh`查/重探。耗尽阻断；`reset_at`仅提示，须标记后重探或授权`clear`。未知/Copilot 缓存可用不可派。

- DeepSeek 链`ds-auto-zen`（免费/TUI limit）→`ds-auto-go`（Go）→`ds-auto-official`（不限额；余额异常阻断）。跨项目从请求起点跳过耗尽档，遵守`allowed_models`/禁退让；free 用完后可用 OpenCode，保留原链；Muse/SubQ 仅显式；Go 周/月耗尽不影响两档 rolling。
- Vercel Hy4 High：profile `vercel-hy4-high`，模型`vercel/tencent/hy4-flash#high`，footer `Build · Tencent Hy4 Flash Vercel AI Gateway · high`。与 OpenCode DeepSeek 并列后备（显式/allowed_models）。探测 credits（`/v1/credits`、`sched quota`的`vercel`/`gateway`窗口），按余额/Token Pass判；`reset_at`仅提示非恢复，须重探或获授权`clear`；未知/耗尽阻断等待。
- Hy4 全局 worker 最多1会话；占用时其余等待报`MODEL_SESSION_BUSY`或改选 OpenCode DeepSeek，释放自动续派。
- 订阅锁模：Copilot `claude-haiku-5.5` low（补丁/单测/文档）；Codex `gpt-6-luna` low（攻坚/安全/夹具，状态栏`GPT-6-Luna low`）；AGY `gemini-helium` low（实施/构建）。按额度/能力选，耗尽停派；禁自动退让/替未批准模型/跨订阅顶替。
- 受阻进`WAIT_QUOTA`复查；执行中命中 TUI/全局耗尽停入`QUOTA_STOPPED`，聚合通知 Root，不当完工；禁因快照耗尽强杀。仅 DeepSeek 链自动接手（≤2次）；其他由 Root 经`sched task handover`换模型，耗尽硬拒。撤旧资格/核停再启，留 worktree/进度。

## 6. 安全与收尾 Close Gate

保护当前/ROOT/main/main-*/Hermes/无关会话；仅控本计划 Worker 精确ID。禁改AM SQLite/schema、读/曝凭据/隐藏配置；撤资格后原生中断。
- 仅处置本计划自有树，默认留分支。按集成 ref（merge_ref、origin/main 等）判合入。干净已合入无force回收；dirty/untracked 核对入主线或留 patch/untracked 备份及 SHA-256 清单确认无独有工作，ROOT/清理 Worker 精确回收；独有工作或存疑则结构化保留（路径、分支、HEAD、dirty 摘要、原因、备份、负责人/解除条件）。
- ROOT 终报前 plan close 清全代 Worker：Archive→验 archived=true→Kill→验 running=false，或阻塞/交接清单。未清子禁归档父；先清嵌套终端（close 杀pane删行不archive，验无残留）。
- main/上游归档/Kill ROOT 前 sched session check-root；ACTIVE 禁直接归档/Kill，先催收或显式异常接管（先 inventory、清子及worktree，再终结父）。提交推送按 GIT_RULES.md。
