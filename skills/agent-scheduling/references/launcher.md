# 主控（`main-*`）发起计划

主控发起计划：建 ROOT、预建账、处理启动期 Trust、交首条合同。

## 1. 即时预建账

- 预检：`sched project check --project <P>` 只读核对配置/路径/Hook；`config.json` 的 `gates.{pre_accept,pre_close}` 可挂只读脚本（串行，非 0/超时阻断）。
- 新建计划/替换 ROOT 一律优先 `sched plan init --spawn-root` / `sched plan spawn-root`，禁手工 `create_session` 建未绑定计划的孤儿 ROOT；纳管既有会话取精确 `ROOT_SID` 后，**不等启动或 Trust** 立即执行：

```text
sched plan init --project <P> --plan <PLAN> --root-session <ROOT_SID> --launcher <MAIN_SID> --goal <G> --json
```

- 临时经 `create_session`/`spawn` 拉起 OpenCode 会话禁在启动命令行传初始 `prompt`（防启动竞态锁定默认模型）；须空启动，确认目标模型/footer 就绪后再 `send_session`。
- `plan init` 硬门禁：非空 `--facts`、拒 JSON 数组；六字段 `--scope`/`--non-goals`/`--constraints`/`--decisions`/`--facts`/`--blockers` 可重复。`--facts` 须写可执行事实：目标/非秘密入口、基线/候选产物、3–5 必读文件/章节、禁搜目录/网段；禁 `--allow-empty-facts`/宽泛目录清单。
- `--root-session`/`--launcher` 必用精确会话 ID；主控必填自身 ID（或即时 `sched plan set-launcher --project <P> --plan <PLAN> --launcher <MAIN_SID>`）。
- 绑定自身为启动者；启动期 `waiting`/死亡才入 `ACTIVE` 计划 ROOT 巡检与单跳告警，无计划 ROOT 不巡检。
- **禁只建 AM 会话不建计划**：未成功 `sched plan init` 会话调度不可见，AM `spawned_by` 不自动唤醒上级；建账失败即停，不作 ROOT。
- **调度器只告警、主控管 `waiting`**：`ROOT_INPUT_REQUIRED` 仅单跳通知（`alert_only_not_stopped`），禁代点/自动扩权；启动期普通项目 Trust/运行期已授权弹窗核对后单次放行（不选 `always allow`），新授权/安全边界/凭据/破坏性交用户。
- **孤儿 ROOT 补救**：未纳管 ROOT 继续调度，即用真实 `ROOT_SID`/`--launcher` 补 `sched plan init`；否则去 ROOT 定位，按普通会话明确看守人。
- 命令统一 `sched`（支持 `--json`）；重名项目加 `--project`；参数见 `sched <subcmd> --help`。
- 受支持工具（含 `pi`）须走 `sched task submit` 原生派单，禁 `agent-manager spawn` 绕过，未接入按阻塞上报。`plan init` 前主控须用 `sched task submit --help` 核实参数，完整命令写入 `--facts` 与项目入口卡；禁 ROOT 翻 sched 源码或历史 `closeout/`。
- ROOT 准备期严重偏航/上下文膨胀，或主控重构入口卡，须归档清旧计划与旧 ROOT 后新建干净 ROOT；禁旧会话打补丁续跑。
- **重开 `CLOSED`**：依次 `sched plan reopen --project <P> --plan <PLAN>` → `archive_session(..., archived=false)` + `revive_session(...)` → `send_session(...)`；禁 ROOT 复活后自行 reopen，防 `CLOSED+alive` 过渡态。
- ROOT working 循环偏航且排队消息未消费，主控即 mid-turn steer；不可用先中断当前回合再投递。
- **`PLAN_ROOT_PREP_TIMEOUT` 止损**：`read_session` 核对；若 ROOT 仍读文档未写 `BODY.md`，即 mid-turn `steer` 叫停，本回合写出最小 `BODY.md` 并 `sched task submit`，或 `sched plan request-input`；`steer` 不可用先中断再投递。

## 2. 启动期 Trust 核查

建账后主控即 `read_session` 检查 `ROOT_SID`：

- 已授权/已确认可信目录及其子目录、派生隔离 worktree 的普通目录 Trust：核对目录归属/合同/精确 pane 后直接放行；
- 可信根与已批准项目外的陌生新目录、Hooks/安全设置 Trust 或扩权：交用户确认。

## 3. 首条合同

首条合同须写明 `project`/预建 `plan` ID；禁罗列多份必读文档，只给 2 个入口：`sched plan show` 与当前任务唯一 runbook（ROOT 为 `references/root.md`），点名让 ROOT：

- 执行 `sched plan show` 读取该计划派单，**不再重复 `sched plan init`**；只按该 runbook 推进、派单、弹窗、收件；
- `references/closeout.md` 仅验收后收尾按需读取（含 `sched pack`、plan pin/gc 与 worktree 回收）；
- 已锁定 `allowed_models` 时首条消息声明“已锁定模型，跳过 models-quota.md / rules/MODELS.md 与 sched quota status”；未锁定选/换模型/额度排查读 `references/models-quota.md`；
- 收尾指示 ROOT 用 MCP `send_session` 回复启动者；启动者核验 `sched plan show` 为 `CLOSED` 且 Worker 已清后，可 archive + kill ROOT，不因缺回信久等。
