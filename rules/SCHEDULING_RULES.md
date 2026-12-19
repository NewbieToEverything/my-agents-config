# Agent Manager 调度规则 v2

## 1. 适用范围与角色

用于 AM 会话/工作流；独立 tmux/CLI 不启用，不冒充 AM 或接触队列。归属以 AM 绑定/快照确认，继承变量非身份凭据；用户授权维护可独立会话做。

ROOT 只做拆分/派单/决策/验收/集成/收尾，仅可只读看计划/证据并做 sched/交互；禁亲自做具体工作（调研/复现/改文件/测试构建/部署真机生产/数据处理/提交推送合并清理等），即使只读/单步/顺手/已开始也须派 Worker；Worker 仅做本代有界任务，不另派。业务/安全/部署规则有效，不扩权。

## 2. 统一入口

`sched`，可加`--json`；项目在用户配置注册，跨项目重名加`--project`。

- `sched plan init --project PROJECT --plan PLAN --root-session ROOT_ID --goal '目标'`：可重复`--scope/--non-goals/--constraints/--decisions/--facts/--blockers`。
- `sched plan show --plan PLAN`；`sched plan update-context --plan PLAN --decisions '决定' --facts '事实'`：传入替换/未传留；仅 ROOT。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --body-file TASK.md`：只读`--mode read-only`；可重复`--deps/--resource/--write-scope`；`--profile`/`--tool codex`；`--default-model/--allowed-model/--disable-deepseek-backoff`。依赖先登记后受理。
- `sched task list --plan PLAN`；`sched task cancel --plan PLAN --task TASK`：先撤资格/安全中断；需求变更旧代取消/新代派发。
- `sched task accept --plan PLAN --task TASK --summary '结论' --evidence PATH`；`sched task reopen --plan PLAN --task TASK [--body-file TASK.md]`：验收通过或新代重入队。
- `sched task handover --plan PLAN --task TASK --model MODEL_ID [--note TEXT]`或`--profile opencode-deepseek`：核额度/撤旧代/停止回读后复用 worktree，保留任务 ID/递增代次。
- `sched quota status|refresh|mark-exhausted|clear`：`refresh --only codex,copilot`，`mark-exhausted --model ID --reason TEXT [--reset-at ISO]`，`clear --model ID`。
- `sched plan close --plan PLAN`：最新任务须 DONE/CANCELLED，SUPERSEDED 前代并收；收尾按 §6，判唯一 worktree 合入。
- `sched status --json`只读；`sched tick` timer 每 15s 调用，禁 Agent 轮询/并行 observer/重复投递。

## 3. 共同 Context 与任务合同

唯一状态源`~/.local/state/agent-scheduler/plans/PROJECT/PLAN.json`；`STATUS.md`/`rules/CURRENT_PHASE.md`只读，禁手改/平行账本。ROOT 记范围/非目标/约束/决定/事实/阻塞/证据。Context >2 KiB 裁剪至`STATUS.md`；正文+Context ≤8000 B 内联，>8000（≤64 KiB）冻结为文件指针，Worker 先读后执行；>64 KiB 拒收。合同/证据/Git 禁含凭据/隐私/隐藏配置/敏感。

Worker 仅改申明路径/保留用户修改，按合同执行附可复查证据。报告含变更/测试/退出码/产物/阻塞，不把未测当 PASS。ROOT 收 TASK_FINISHED 后核对代码/实测/证据，未验收不释放依赖。待 ROOT 验收。

## 4. 任务与交互红线

### 禁止等待/必须让出（Yield）

- 严禁`sleep`（延时）/`wait_for_session`/`wait_session`/循环`sched task list`/`sched status`/`read_session`等待。
- 可并行任务提交后，若无待验收/待审批/可拆可派事项，立即简述并结束回复，回`idle`等`sched` 15s tick 唤醒（保持`working`阻塞 AM 推送）。

- Tier-1：常规开发/只读/本地单测。Git 用独立 linked worktree；worktree 须属目标仓库，跨仓库分别建计划/派单或直接给目标仓库 worktree；可写任务明确 base/写入范围；并行不冲突，越界重授权。
- Tier-2：生产部署/真机ADB/Windows/凭据/服务变更。须声明资源 ID，用现有资源工具独占锁并锁内复验授权；实操`sched task run-resource --plan PLAN --task TASK --generation GEN --resource RESOURCE -- <命令及参数>`，锁内复验代次/身份/状态/资源。锁不成立即停；禁替代锁域/跳过验证/仅凭 probe 称持锁；专项规则有效。
- question：`question`时`send_session`/队列只`held`不送达，禁作答复/等消失。用`read_session`/`tmux capture-pane`读问题与选项；若可由既有授权/Context/决定/任务事实回答（含已批准项目/worktree 普通目录 Trust；不含 Hooks/安全 Trust、权限审批/新授权/新目录），ROOT/主控核对归属/目录/`am_<session_id>`精确 pane（`tmux list-panes -a`），用`tmux send-keys`选择/输入提交，回读关闭并恢复`working`；禁冒充无会话 caller 调`agent-manager type`。只投协作精确 pane；禁凭据/敏感值/批量/模糊键。held 关闭后按`message_status`核实。
- 普通目录 Trust：限已批准且有使用记录的项目/worktree；ROOT 核对精确会话/目录/提示后原生选 Trust 并回读，仅该目录、非全局。Hooks/安全 Trust、新目录、权限审批/新授权、凭据/敏感信息或既有决定无法回答的提问归用户本人：预置可见终端/环境/命令并报阻塞，禁自动确认或模拟审批。用户答复后主控记录/转达，Root 核验。
- 模型/额度见 §5。启动门核对真实 pane/footer；Trust 按上条。
- `sched tick`监测`working` worker：画面实质不变 300s 报`WORKER_STALLED`，总运行超 1800s 报`TASK_RUNTIME_EXCEEDED`，只告警不强杀；ROOT 先`read_session`核实再定继续/`sched task cancel`。
- 长任务提交/交接用`--stall-timeout/--max-runtime`调（`0`关闭）。
- AM 休眠禁投递；SENDING 为已预留投递，不确定禁自动重发，查明状态再定取消/重开。异常/完工由 tick 聚合通知 ROOT；调度器不因积压催收/不代消费。
- OpenCode 只读`opencode-am-inbox`：见`[AM Inbox]`/`[AM Inbox 暂缓]`即执行`agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json`排空至`EMPTY`，`BLOCKED`先`--recover`；先处理控制令，无停止/变更续跑；无视提醒`execute.before`暂缓1次，Fail-Open 防死锁；非 AM/无插件原生 idle 推送。

## 5. 模型与全局额度

共用`~/.local/state/agent-scheduler/model-quota.json`/`quota-overrides.json`。探针只读脱敏/单写者原子落盘；Root 用`sched quota status`/`refresh`查/重查。运行耗尽全局阻断；`reset_at`仅提示，须标记后新探针确认恢复，或用户授权 Root 显式`clear`。额度未知/Copilot 缓存可用不得视为可派。

- DeepSeek 退让链`ds-auto-zen`（免费/TUI limit 弹窗）→`ds-auto-go`→`ds-auto-official`（无额度限制；余额异常仍阻断）。跨项目跳过耗尽档/从请求起点顺延，遵守计划`allowed_models`/禁退让；Muse/SubQ 仅显式；Go 周/月耗尽不影响两档 rolling。
- 订阅锁模：Copilot `claude-haiku-5.5` low（premium_interactions/补丁/单测/文档）；Codex `gpt-6-luna` low（攻坚/安全协议/复杂夹具，状态栏`GPT-6-Luna low`）；AGY `gemini-4-hydrogen` low（Gemini Models/实施/构建）。Root 按额度/能力选，耗尽停派；禁自动退让/替换未批准模型/跨订阅顶替。
- 新任务受阻进`WAIT_QUOTA`复查；执行中命中 TUI/全局耗尽停入`QUOTA_STOPPED`，聚合通知 Root，不当正常完工；运行会话不因快照耗尽强杀。仅 DeepSeek 链自动接手（≤2 次）；其他由 Root 经`sched task handover`选可用模型，耗尽硬拒绝。接手须撤旧资格/核验停止再启，保留 worktree/未提交进度。

## 6. 安全与收尾

保护当前/ROOT/main/main-*/Hermes/无关会话。仅控计划worker精确ID禁模糊杀进程。禁改AM SQLite/schema；凭据/隐藏配置禁读/暴露。终止撤资格后原生中断；收尾Archive回读archived=true后Kill回读running=false。终端：close杀pane删行释内存不archive、回读无残留，归档父会话前清嵌套终端。worktree仅已合入可移除时无force回收，未合入/dirty留报。提交推送按`GIT_RULES.md`，敏感/无关不入。
