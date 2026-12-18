# Agent Manager 调度规则 v2

## 1. 适用范围与角色

适用于 Agent Manager（AM）会话与工作流；独立 tmux/CLI 不启用，不冒充 AM 身份或接触队列。以真实 AM 绑定/快照确认归属；单个继承环境变量非身份凭据。用户授权的调度维护可在独立会话实施。

ROOT 负责拆分/派单/决策/验收/集成/收尾，不直接实施子任务。Worker 只执行本代有界任务，不另派子任务。专属业务/安全/部署规则仍有效；任务不自动扩大授权。

## 2. 统一入口

使用 `sched`，命令可加 `--json`；项目在用户配置注册，计划 ID 跨项目重复须指定 `--project`。

- `sched plan init --project PROJECT --plan PLAN --root-session ROOT_ID --goal '目标'`：可重复传 `--scope`、`--non-goals`、`--constraints`、`--decisions`、`--facts`、`--blockers`。
- `sched plan show --plan PLAN`；`sched plan update-context --plan PLAN --decisions '已确认决定' --facts '证据支持的事实'`：传入字段整体替换，未传字段保留。仅 ROOT 更新共同 Context。
- `sched task submit --plan PLAN --task TASK --tier 1 --mode writable --base SHA --write-scope src/ --body-file TASK.md`：只读改 `--mode read-only`；可重复 `--deps`/`--resource`/`--write-scope`；模型用 `--profile MODEL_ID`/`opencode-deepseek` 或 `--tool codex`；计划可设 `--default-model`/`--allowed-model`/`--disable-deepseek-backoff`。依赖须先登记，QUEUED 即受理，后台自动拉起、核验、冻结投递。
- `sched task list --plan PLAN`；`sched task cancel --plan PLAN --task TASK`：先撤销资格，再安全中断；需求变化取消旧代并新代派发。
- `sched task accept --plan PLAN --task TASK --summary '实测结论' --evidence PATH`；`sched task reopen --plan PLAN --task TASK [--body-file TASK.md]`：验收通过或以新 generation 重新入队。
- `sched task handover --plan PLAN --task TASK --model MODEL_ID [--note TEXT]` 或 `--profile opencode-deepseek`：核对额度，撤销旧代资格，停止回读后复用原 worktree，保留任务 ID 并递增代次。
- `sched quota status|refresh|mark-exhausted|clear`：全局额度入口。`refresh --only codex,copilot` 局部刷新；`mark-exhausted --model ID --reason TEXT [--reset-at ISO]`；`clear --model ID` 显式解除。
- `sched plan close --plan PLAN`：最新任务须 DONE/CANCELLED，SUPERSEDED 前代可一起回收；会话 Archive→回读→Kill→回读后判断唯一 worktree 是否已合入。
- `sched status --json` 只读健康状态；`sched tick` 由用户级 timer 每 15 秒调用，禁止 Agent 自建轮询、并行 observer 或重复投递。

## 3. 共同 Context 与任务合同

唯一状态源 `~/.local/state/agent-scheduler/plans/PROJECT/PLAN.json`；`STATUS.md`、`rules/CURRENT_PHASE.md` 为只读视图，禁手改或平行账本。ROOT 先记目标/范围/非目标/约束，再记决定/事实/阻塞/证据。共同 Context 超 2 KiB 自动按优先级裁剪并指向 `STATUS.md`；正文+Context ≤8000 字节直接内联投递，超 8000（≤64 KiB）自动冻结落盘投递文件指针，Worker 先只读冻结文件再执行；超 64 KiB 拒收。禁把凭据、隐私原文、隐藏配置或敏感数据放合同/证据/Git。

Worker 仅修改申明路径，保留用户已有修改，按合同执行并提供可复查证据。报告含实际变更、测试命令、退出码、产物路径与阻塞，不把未测当 PASS。ROOT 收到 TASK_FINISHED 后核对代码/真实测试/证据，未验收不释放依赖。任务结束退出生成，等待 ROOT 验收。

## 4. 任务与交互红线

### 禁止等待、必须让出（Yield）

- 严禁任何形式 `sleep`（bash/python 延时）、`wait_for_session`、`wait_session`、循环 `sched task list`/`sched status`/`read_session` 等 worker 等待。
- 所有可并行任务 `sched task submit` 后，若无待验收/待审批/其他可拆可派事项，必须立即简短说明现状并结束本轮回复，回到 `idle` 等 `sched` 15 秒定时器推送唤醒（保持 `working` 会阻塞 AM 推送）。

- Tier-1：常规开发、只读、独立本地单测。Git 仓库使用独立 linked worktree；可写任务明确 base 与写入范围。并行写入不冲突；读写越界需重新授权。
- Tier-2：生产部署、真机 ADB、Windows 桌面、凭据或服务变更。须声明共享资源 ID，经现有资源工具独占锁并锁内复验授权；实际操作使用 `sched task run-resource --plan PLAN --task TASK --generation GEN --resource RESOURCE -- <命令及参数>`，锁内复验代次、Worker 身份、状态和资源。锁不成立即暂停；禁替代锁域、跳过验证或仅凭 probe 声称持锁。专项部署授权与产品规则仍须遵守。
- **Agent 提问/对话框（question）处理**：目标会话停在 `question` 对话框时，`send_session`/消息队列只会 `held` 堆积且不会送达，不得作为回答渠道或等待其自动消失。用 `read_session` 或 `tmux capture-pane` 读当前问题与选项；若该问题可由既有用户授权、计划 Context、已确认决定或当前任务事实直接回答（非 Trust、权限审批或新授权），由 ROOT/主控通过目标会话的精确 tmux pane（`tmux list-panes -a -F '#{pane_id} #{session_name}'` 核对 `am_<session_id>`）以 `tmux send-keys` 选择/输入答案并提交，随后 `capture-pane`/`read_session` 回读确认对话框关闭且会话恢复 `working`；不要冒充无会话 caller 调用 `agent-manager type`。操作前核对 plan/会话归属，只投当前协作范围内的精确 pane；不投凭据或敏感值，不批量和模糊投键。已 held 的消息在对话框关闭后再按 `message_status` 核实投递，避免重复发送。
- 需要用户本人完成 Trust、权限审批、新授权、凭据/敏感信息或无法由既有决定回答的提问时，预置可见终端、准确环境和必要命令让用户亲自操作，并说明阻塞；禁自动选择/确认或模拟用户审批。用户明确答复后可由主控记录并精确转达。Root 负责核验结果。
- 模型目录与额度见第 5 节。启动门核对真实 pane/footer，Trust 可见暂停。
- `sched tick` 监测 `working` worker：画面实质无变化默认 300s 报 `WORKER_STALLED`（哈希/秒），总运行超默认 1800s 报 `TASK_RUNTIME_EXCEEDED`，只告警不强杀；ROOT 先 `read_session` 核实，再决定继续等或 `sched task cancel`。
- 长任务提交/交接用 `--stall-timeout`、`--max-runtime` 调（`0` 关闭）。
- AM 休眠时不得投递。SENDING 表示已预留一次投递，不确定时禁止自动重发；先查明真实执行状态，再决定取消或新代重开。异常和完工由 tick 聚合通知 ROOT；积压仅观察，不催收、不手工消费，勿强求 hook 自收。

## 5. 模型与全局额度

所有项目共用 `~/.local/state/agent-scheduler/model-quota.json` 和 `quota-overrides.json`。探针只读脱敏、单写者原子落盘；Root 用 `sched quota status` 查可用性，`refresh` 重查。运行时耗尽全局阻断；`reset_at` 仅提示，须在标记后新鲜探针确认恢复，或用户授权 Root 显式 `clear`。额度未知、Copilot 缓存可用不得视为可派。

- OpenCode DeepSeek 退让链 `ds-auto-zen`（免费，TUI limit 弹窗）→ `ds-auto-go`（Go）→ `ds-auto-official`（官方 API，无额度限制；余额异常仍阻断）。跨项目跳过已耗尽档。从请求起点顺延，遵守计划 `allowed_models` 及禁退让设置。`muse-ember-free`、`subq-savant-free` 仅显式指定，Go 周/月耗尽不影响这两档 rolling。
- 订阅锁模：Copilot `claude-haiku-5.5` low（premium_interactions，补丁、单测、文档/盘点）；Codex `gpt-6-luna` low（攻坚、安全协议、复杂夹具，状态栏 `GPT-6-Luna low`）；AGY `gemini-4-hydrogen` low（Gemini Models，实施、构建、静态检查）。Root 仅在额度可用时按能力选择，耗尽停派决策；禁自动退让、替换未批准模型或跨订阅顶替。
- 新任务额度受阻进入 `WAIT_QUOTA`，节流复查；已执行任务命中 TUI 限额或全局耗尽后停下并进入 `QUOTA_STOPPED`，聚合通知 Root，不得当正常完工；运行会话不因快照耗尽被强杀。仅 DeepSeek 链自动接手（最多两次）；其他由 Root 用 `sched task handover` 选可用模型，耗尽模型硬拒绝。先撤销旧代资格并核验停止再启动接手代；保留 worktree 和未提交进度。

## 6. 安全与收尾

保护当前会话、所有 ROOT、main/main-*、Hermes、无关在途会话。仅控制本计划登记 worker，使用精确会话 ID；禁模糊杀进程。禁直接改 AM SQLite/schema，禁读取/暴露凭据及隐藏配置。终止必须先撤销任务资格、再用安全原生中断；收尾 Archive 回读 archived=true 后 Kill，再回读 running=false。Git worktree 仅在验证已合入且可安全移除时无 force 回收，保留未合入/dirty 目录并报告。提交/推送遵循 `GIT_RULES.md`；敏感与无关变更不入提交。
