# Agent Manager调度规则v2

## 1.适用范围与角色

仅AM流程;独立CLI禁调度/冒充/接触队列。归属按绑定/快照;授权维护可独立。

ROOT仅拆分/派单/决策/验收/集成/收尾，读计划/证据及sched/交互;具体工作(含只读/单步)派Worker;Worker本代、不另派;专项规则不扩权。

## 2.统一入口

`sched`，--json;注册重名项目加--project。

- 主控(`main-*`)拉起ROOT取得精确`ROOT_SID`后,不等启动完成或过Trust,立即`sched plan init --project <P> --plan <PLAN> --root-session <ROOT_SID> --launcher <MAIN_SID> --goal <G> --json`建账绑定自身为启动者,使启动期`waiting`/死亡即入ACTIVE计划ROOT巡检与单跳告警;禁猜ID。
- 建账后主控立即`read_session`查`ROOT_SID`:普通项目Trust(已授权且已有使用记录目录)核对目录/合同/精确pane即放行;新目录、Hooks/安全设置Trust或扩权交用户。
- 首条合同写明`project`与预建`plan`ID;ROOT读取沿用计划派单,不重复`sched plan init`。
- `sched plan show/update-context --plan P`;Context传入替换/未传留，仅ROOT。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --body-file TASK.md`;只读`--mode read-only`;依赖先登记，其余见`--help`。
- `sched task list --plan P`;`sched task cancel --plan P --task T`:先撤资格/安全中断;需求变更旧代取消/新代派发。
- `sched task accept --plan P --task T --summary '结论' --evidence PATH`;`sched task reopen --plan P --task T [--body-file TASK.md]`:验收或重入队。
- `sched task handover --plan P --task T --model ID [--note TEXT]`或`--profile opencode-deepseek`:核额度/撤旧代/停回读复用worktree，留ID增代次。
- `sched quota status|refresh|mark-exhausted|clear`见--help。
- `sched plan close --plan P`:唯一默认收尾门;最新DONE/CANCELLED、前代SUPERSEDED;先交付/处置全计划树再清Worker;失败禁CLOSED。
- `sched status --json`只读;`sched tick`每5s调用，禁Agent轮询/并行observer/重复投递。

## 3. Context与合同

账本`~/.local/state/agent-scheduler/plans/PROJECT/PLAN.json`;STATUS.md/rules/CURRENT_PHASE.md只读，禁手改/平行账本。ROOT记范围/非目标/约束/决定/事实/阻塞/证据;Context>2KiB裁至STATUS.md;正文+Context≤8000B内联，≤64KiB冻结指针(Worker先读)，超限拒收。合同/证据/Git禁含凭据/隐私/隐藏配置。

Worker仅改合同范围/留用户修改;报变更/测试/退出码/产物/阻塞/证据，未测禁报PASS。ROOT核TASK_FINISHED代码/实测/证据才释依赖。

## 4.任务与交互红线

### 自主推进/Yield

- 已批准范围内阶段推进、ABBA/隔离实测回归(含授权锁内)、脚本选型直接派单;禁阶段停下请示。生产替换/启停、未授权提交推送/删分支、扩围等红线须请示。
- 仅新授权或不可自主裁决范围/阻塞取舍才暂停;先`sched plan request-input`登记问题/选项,禁纯文本提问后idle;答复即`sched plan resolve-input`。

- 禁`sleep`/延时/`wait_for_session`/`wait_session`/循环`sched task list`/`sched status`/`read_session`等待。
- 派单后无验收/审批/可派事项即回`idle`等`sched` 5s tick(working阻塞推送)。

- Tier-1:开发/只读/单测;Git linked worktree须属目标仓库，跨仓库分计划或指定目标树;可写须base/写范围;并行无冲突/越界重授权。Worker完工报worktree(含dirty/untracked原因)，禁留中间产物;ROOT核全计划含前代，禁以close代核。
- Tier-2:生产/真机ADB/Windows/凭据/服务变更;声明资源ID、独占锁;`sched task run-resource --plan P --task T --generation G --resource R -- <命令>`，锁内复验授权/代次/身份/状态/资源;无锁即停，禁替代锁域/跳验/probe冒充持锁。
- 会话读取强制入口:AM会话状态/输出/弹窗必用`read_session`(MCP `agent-manager/read_session`;无MCP用`agent-manager read <session-id>`)。仅不可用或原生交互前可用tmux list-panes/capture-pane核对`am_<session_id>`精确pane;交互后read_session回读。
- 弹窗(question/Trust/权限/沙箱):`question`时`send_session`/队列只`held`不送达,禁作答复/等消失;用`read_session`读选项，ROOT/主控核对归属/目录/`am_<session_id>`精确pane(`tmux list-panes -a`)后`tmux send-keys`作答并验working;禁冒充无会话caller调`agent-manager type`、投凭据/敏感值/批量模糊键;held关闭后查`message_status`。已批准且已用目录内既有授权的普通Trust/命令审批由ROOT/主控直接放行;优先单次/会话级，always allow/写设置限该目录、不扩权，禁改全局/安全设置。
- 越界/扩权/新授权、Hooks/安全Trust、新目录、凭据/敏感信息、生产/破坏性操作或存疑提示归用户:预置可见终端/命令报阻塞，禁自动确认/模拟审批;主控转达，ROOT核验。
- 启前核pane/footer，额度见§5。
- `sched tick`监测`working` worker:300s未变报`WORKER_STALLED`，1800s报`TASK_RUNTIME_EXCEEDED`，仅告警;ROOT先读再定继续/`sched task cancel`，长任务用`--stall-timeout/--max-runtime`调(0关)。
- AM休眠禁投递;SENDING已预留,不确定先查再定取消/重开,禁重发。tick聚合报异常/完工，不催收/代消费。
- OpenCode只读`opencode-am-inbox`:见`[AM Inbox]`/`[AM Inbox 暂缓]`即跑`agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json`排空至`EMPTY`，`BLOCKED`先`--recover`;先处理控制令，无停/变续跑;无视提醒execute.before暂缓1次，Fail-Open防死锁;非AM/无插件原生idle推送。

## 5.模型/额度

共用`~/.local/state/agent-scheduler/model-quota.json`/`quota-overrides.json`;探针只读脱敏/单写者;`sched quota status|refresh`查/重探。耗尽阻断;`reset_at`仅提示,须标记重探或授权`clear`。未知/Copilot缓存可用不可派。

- DeepSeek链`ds-auto-zen`(免费/TUI limit)→`ds-auto-go`(Go)→`ds-auto-official`(不限额;余额异常阻断)。跨项目按请求起点跳过耗尽档，遵守allowed_models/禁退让;free耗尽可用OpenCode，保留原链;Muse/SubQ仅显式;Go周/月耗尽不影响rolling。
- Vercel Hy4 High:profile `vercel-hy4-high`，模型`vercel/tencent/hy4-flash#high`，footer `Build · Tencent Hy4 Flash Vercel AI Gateway · high`。与DeepSeek并列后备(显式/allowed_models)。按credits(`/v1/credits`、vercel/gateway)余额/Token Pass判;未知/耗尽阻断。
- Hy4全局worker最多1会话;占用时其余等待报`MODEL_SESSION_BUSY`或改选OpenCode DeepSeek，释放自动续派。
- 订阅锁模:Copilot `claude-haiku-5.5` low(补丁/单测/文档);Codex `gpt-6-luna` low(攻坚/安全/夹具，状态栏`GPT-6-Luna low`);AGY `gemini-helium` low(实施/构建)。按额度/能力选;耗尽停派，禁自动退让/未批准模型/跨订阅顶替。
- 受阻WAIT_QUOTA复查;TUI/全局耗尽QUOTA_STOPPED，聚合报ROOT，非完工;禁因快照耗尽强杀。仅DeepSeek链自动接手(≤2次);其他由Root经`sched task handover`换模型，耗尽硬拒。撤资格/核停再启，留树/进度。

## 6.安全与收尾Close Gate

保护当前/ROOT/main/main-*/Hermes/无关会话;仅控本计划Worker精确ID。禁改AM DB/schema、读/曝凭据/隐藏配置;撤资格后原生中断。
- 仅处置本计划树，默认留分支;按merge_ref/origin/main判合入。干净已合入无force回收;dirty/untracked核对入主线或备份patch/untracked及SHA-256清单确认无独有工作后精确回收;独有/存疑结构化保留(路径/分支/HEAD/dirty摘要/原因/备份/负责人/解除条件)。
- ROOT终报前plan close清全代Worker:Archive→验archived=true→Kill→验running=false，或阻塞/交接清单。先清子再归档父;先清嵌套终端(close杀pane删行不archive，验无残留)。
- 归档/Kill ROOT前sched session check-root;ACTIVE禁直接归档/Kill，先催收或显式异常接管(inventory/清子及worktree/终父)。Git按GIT_RULES.md。
