# Agent Manager 调度规则 v2

## 1. 适用范围与角色

仅用于 AM 工作流；独立 tmux/CLI 不启用/冒充/接触队列。归属按 AM 绑定/快照，继承变量非凭据；授权维护可独立会话做。

ROOT 只拆分/派单/决策/验收/集成/收尾，可只读计划/证据及 sched/交互；禁亲做具体工作（调研/改文件/测试/部署等），即使只读/单步/顺手也派 Worker；Worker 仅做本代任务、不另派。业务/安全/部署规则有效，不扩权。

## 2. 统一入口

`sched`，可加`--json`；项目须注册，重名加`--project`。

- `sched plan init --project P --plan P --root-session ROOT --goal '目标'`：可重复`--scope/--non-goals/--constraints/--decisions/--facts/--blockers`。
- `sched plan show --plan P`；`sched plan update-context --plan P --decisions '决定' --facts '事实'`：传入替换/未传留；仅 ROOT。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --body-file TASK.md`：只读`--mode read-only`；可重复`--deps/--resource/--write-scope`；`--profile`/`--tool codex`；`--default-model/--allowed-model/--disable-deepseek-backoff`。依赖先登记。
- `sched task list --plan P`；`sched task cancel --plan P --task T`：先撤资格/安全中断；需求变更旧代取消/新代派发。
- `sched task accept --plan P --task T --summary '结论' --evidence PATH`；`sched task reopen --plan P --task T [--body-file TASK.md]`：验收或重入队。
- `sched task handover --plan P --task T --model ID [--note TEXT]`或`--profile opencode-deepseek`：核额度/撤旧代/停回读复用 worktree，留 ID 增代次。
- `sched quota status|refresh|mark-exhausted|clear`：`refresh --only codex,copilot`，`mark-exhausted --model ID --reason TEXT [--reset-at ISO]`，`clear --model ID`。
- `sched plan close --plan P`：最新须 DONE/CANCELLED，前代 SUPERSEDED；按§6收尾并判唯一 worktree 合入。
- `sched status --json`只读；`sched tick` timer 每 15s 调用，禁 Agent 轮询/并行 observer/重复投递。

## 3. 共同 Context 与任务合同

唯一状态源`~/.local/state/agent-scheduler/plans/PROJECT/PLAN.json`；`STATUS.md`/`rules/CURRENT_PHASE.md`只读，禁手改/平行账本。ROOT 记范围/非目标/约束/决定/事实/阻塞/证据。Context >2 KiB 裁至`STATUS.md`；正文+Context ≤8000 B 内联，>8000（≤64 KiB）冻结文件指针，Worker 先读；>64 KiB 拒收。合同/证据/Git 禁含凭据/隐私/隐藏配置。

Worker 仅改申明路径/留用户修改，按合同附证据；报告含变更/测试/退出码/产物/阻塞，未测不报 PASS。ROOT 核对 TASK_FINISHED 代码/实测/证据，未验收不释依赖；结束待验收。

## 4. 任务与交互红线

### 禁止等待/必须让出（Yield）

- 严禁`sleep`/延时/`wait_for_session`/`wait_session`/循环`sched task list`/`sched status`/`read_session`等待。
- 并行任务提交后若无待验收/审批/可派事项，立即简述回`idle`等`sched` 15s tick（`working`阻塞 AM 推送）。

- Tier-1：开发/只读/单测；Git 用独立 linked worktree；worktree 须属目标仓库，跨仓库分别建计划/派单或直接给目标仓库 worktree；可写任务明确 base/写入范围；并行不冲突，越界重授权。
- Tier-2：生产/真机ADB/Windows/凭据/服务变更；须声明资源ID，独占锁并锁内复验授权；实操`sched task run-resource --plan P --task T --generation G --resource R -- <命令参数>`，锁内复验代次/身份/状态/资源。锁不成立即停；禁替代锁域/跳验/仅凭probe称持锁；专项规则有效。
- 交互弹窗（question/Trust/权限/沙箱）：`question`时`send_session`/队列只`held`不送达，禁作答复/等消失；用`read_session`/`tmux capture-pane`读选项，ROOT/主控核对归属/目录/`am_<session_id>`精确 pane（`tmux list-panes -a`）后`tmux send-keys`作答并回读`working`；禁冒充无会话 caller 调`agent-manager type`、投凭据/敏感值/批量模糊键；held 关闭后按`message_status`核实。已批准且已用项目/worktree 内既有授权动作（用户指示/任务合同/读写/构建/测试/Git 状态/差异/提交推送等），普通目录 Trust 与命令/沙箱审批由 ROOT/主控直接放行，不报用户/不杀会话；仅该目录/会话、非全局；优先单次/会话级；“always allow”/写设置限当前已批准目录且不扩权，禁全局/安全设置。
- 越界/扩权/新授权、Hooks/安全 Trust、新目录、凭据/敏感信息、生产/破坏性操作或存疑提示归用户：预置可见终端/环境/命令并报阻塞，禁自动确认/模拟审批；用户答复后主控记录转达，Root 核验。
- 模型/额度见 §5。启动门核对真实 pane/footer；Trust 按上条。
- `sched tick`监测`working` worker：画面不变 300s 报`WORKER_STALLED`，超 1800s 报`TASK_RUNTIME_EXCEEDED`，只告警不杀；ROOT 先`read_session`核实再定继续/`sched task cancel`，长任务用`--stall-timeout/--max-runtime`调（`0`关）。
- AM 休眠禁投递；SENDING 已预留，不确定先查再定取消/重开，禁重发。异常/完工由 tick 聚合通知 ROOT，调度器不催收/代消费。
- OpenCode 只读`opencode-am-inbox`：见`[AM Inbox]`/`[AM Inbox 暂缓]`即跑`agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json`排空至`EMPTY`，`BLOCKED`先`--recover`；先处理控制令，无停/变续跑；无视提醒`execute.before`暂缓1次，Fail-Open防死锁；非AM/无插件原生idle推送。

## 5. 模型与全局额度

共用`~/.local/state/agent-scheduler/model-quota.json`/`quota-overrides.json`；探针只读脱敏/单写者落盘，Root 用`sched quota status|refresh`查/重探。耗尽全局阻断；`reset_at`仅提示，须标记后重探确认或获授权`clear`。未知/Copilot 缓存可用不可派。

- DeepSeek 链`ds-auto-zen`（免费/TUI limit）→`ds-auto-go`（Go）→`ds-auto-official`（无额度限制；余额异常仍阻断）。跨项目跳过耗尽档/从请求起点顺延，遵守`allowed_models`/禁退让；free 用完后可用 OpenCode，保留原链；Muse/SubQ 仅显式；Go 周/月耗尽不影响两档 rolling。
- Vercel Hy4 High：profile `vercel-hy4-high`，模型`vercel/tencent/hy4-flash#high`，footer `Build · Tencent Hy4 Flash Vercel AI Gateway · high`。退避与 OpenCode DeepSeek 并列作可选后备（显式/`allowed_models`，不破原链）。动态探测 Vercel credits（`/v1/credits`、`sched quota`的`vercel`/`gateway`窗口），按可支付余额/Token Pass判；`reset_at`仅提示非恢复，须重探或获授权`clear`；未知/耗尽阻断等待。
- Hy4 全计划/项目/route worker 最多 1 会话；占用时其余等待告警`MODEL_SESSION_BUSY`或改选 OpenCode DeepSeek，释放自动续派。
- 订阅锁模：Copilot `claude-haiku-5.5` low（补丁/单测/文档）；Codex `gpt-6-luna` low（攻坚/安全/夹具，状态栏`GPT-6-Luna low`）；AGY `gemini-4-hydrogen` low（实施/构建）。Root 按额度/能力选，耗尽停派；禁自动退让/替未批准模型/跨订阅顶替。
- 受阻进`WAIT_QUOTA`复查；执行中命中 TUI/全局耗尽停入`QUOTA_STOPPED`，聚合通知 Root，不当完工；运行会话不因快照耗尽强杀。仅 DeepSeek 链自动接手（≤2次）；其他由 Root 经`sched task handover`换可用模型，耗尽硬拒。接手撤旧资格/核验停止再启，留 worktree/未提交进度。

## 6. 安全与收尾

保护当前/ROOT/main/main-*/Hermes/无关会话；仅控计划worker精确ID禁模糊杀。禁改AM SQLite/schema；凭据/隐藏配置禁读/暴露。终止撤资格后原生中断；收尾Archive回读archived=true后Kill回读running=false。终端close杀pane删行不archive、回读无残留，归档父前清嵌套终端。worktree已合入可移除时无force回收，未合入/dirty留报。提交推送按`GIT_RULES.md`。
