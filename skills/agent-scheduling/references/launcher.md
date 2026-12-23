# 主控（`main-*`）发起计划

主控创建 ROOT、预建调度计划、处理启动期 Trust，并把首条合同交给 ROOT。

## 1. 即时预建账

- 预检：`sched project check --project <P>`（只读）核对配置、路径与 Hook；`config.json` 的 `gates.{pre_accept,pre_close}` 可挂只读脚本（串行，非 0/超时阻断）。
- 主控拉起 ROOT 并取得精确 `ROOT_SID` 后，**不等 ROOT 启动完成或通过 Trust**，立即执行：

```text
sched plan init --project <P> --plan <PLAN> --root-session <ROOT_SID> --launcher <MAIN_SID> --goal <G> --json
```

- `plan init` 硬门禁要求非空 `--facts` 并拦截 JSON 数组；六字段 `--scope`/`--non-goals`/`--constraints`/`--decisions`/`--facts`/`--blockers` 可重复。`--facts` 须写可执行事实：目标对象与非秘密入口、基线/候选产物、3–5 份必读文件/章节、禁搜目录/网段；禁 `--allow-empty-facts`，禁宽泛目录清单让 ROOT 自搜。
- `--root-session` 与 `--launcher` 必用精确会话 ID，禁猜测；主控必填自身精确 ID（或立即 `sched plan set-launcher --project <P> --plan <PLAN> --launcher <MAIN_SID>`）。
- 绑定自身为启动者；启动期 `waiting`/死亡才纳入 `ACTIVE` 计划 ROOT 巡检与单跳告警，无调度计划 ROOT 不受巡检。
- **禁止只建 AM 会话不建计划**：未成功 `sched plan init` 的会话调度器不可见，AM `spawned_by` 不自动唤醒上级；建账失败即停，不作为 ROOT 推进。
- **调度器只告警、主控管两类 `waiting`**：`ROOT_INPUT_REQUIRED` 仅单跳通知（`alert_only_not_stopped`），绝不代点弹窗或自动扩权；启动期普通项目 Trust 与运行期已授权命令弹窗主控核对后单次放行（不选 `always allow`），新授权/安全边界/凭据/破坏性操作交用户。
- **既有孤儿 ROOT 补救**：存量未纳管 ROOT 若继续调度，立即用真实 `ROOT_SID` 与 `--launcher` 补 `sched plan init` 纳管；不纳入调度的去掉 ROOT 定位，按普通会话明确看守人。
- 命令统一 `sched`（支持 `--json`）；重名项目加 `--project`；参数见 `sched <subcmd> --help`。
- 所有受支持工具（含 `pi`）须走 `sched task submit` 原生派单，禁 `agent-manager spawn` 绕过；未接入按阻塞上报。主控须在 `plan init` 前用 `sched task submit --help` 核实参数，把完整命令写入 `--facts` 与项目入口卡；禁 ROOT 翻 sched 源码或历史 `closeout/`。
- ROOT 准备阶段严重偏航、上下文膨胀，或主控刚重构入口卡时，须归档清理旧计划与旧 ROOT 会话，再新建干净 ROOT 重开；禁旧会话打补丁续跑。
- **重开 `CLOSED` 计划**：主控依次 `sched plan reopen --project <P> --plan <PLAN>` → `archive_session(..., archived=false)` + `revive_session(...)` → `send_session(...)`；不让 ROOT 复活后自行 reopen，避免 `CLOSED+alive` 过渡态。
- ROOT working 循环偏航且排队消息未消费时，主控须立即 mid-turn steer；不可用先中断当前回合再投递。
- **收到 `PLAN_ROOT_PREP_TIMEOUT` 后主动止损**：`read_session` 核对；若 ROOT 仍读文档未写 `BODY.md` 派单，须立即 mid-turn `steer` 叫停考古，本回合写出最小 `BODY.md` 并 `sched task submit`，或 `sched plan request-input`；`steer` 不可用先中断再投递。

## 2. 启动期 Trust 核查

建账后主控立即对 `ROOT_SID` 执行 `read_session` 检查：

- 已授权有使用记录目录的普通项目 Trust 弹窗：核对目录、合同与精确 pane 后直接放行；
- 新目录、Hooks/安全设置 Trust 或扩权：交用户确认。

## 3. 首条合同

主控发给 ROOT 的首条合同须写明 `project` 与预建 `plan` ID；禁开场罗列十余份必读文档，只给 2 个入口：`sched plan show` 与当前任务唯一操作 runbook（ROOT 为 `references/root.md`），并点名指示 ROOT：

- 执行 `sched plan show` 读取沿用该计划派单，**不再重复 `sched plan init`**；只按该 runbook 推进、派单、弹窗、收件；
- `references/closeout.md` 仅验收后收尾按需读取（含 `sched pack`、plan pin/gc 与 worktree 回收）；
- 已锁定 `allowed_models` 时，首条消息声明“已锁定模型，跳过 models-quota.md / rules/MODELS.md 与 sched quota status”；未锁定选/换模型及额度排查读 `references/models-quota.md`；
- 收尾须指示 ROOT 用 MCP `send_session` 回复启动者；启动者核验 `sched plan show` 为 `CLOSED` 且 Worker 清理后，可直接 archive + kill ROOT，不因缺单条回信久等。
