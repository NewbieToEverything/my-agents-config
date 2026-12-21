# 主控（`main-*`）发起计划

主控负责创建 ROOT、预建调度计划、处理启动期 Trust，并把首条合同交给 ROOT。

## 1. 即时预建账

主控（`main-*`）拉起 ROOT 并取得精确 `ROOT_SID` 后，**不等 ROOT 启动完成或通过 Trust**，立即执行：

```text
sched plan init --project <P> --plan <PLAN> --root-session <ROOT_SID> --launcher <MAIN_SID> --goal <G> --json
```

- `plan init` 代码硬门禁要求非空 `--facts`，并拦截 JSON 数组字符串；六个可重复 Context 参数为 `--scope`、`--non-goals`、`--constraints`、`--decisions`、`--facts`、`--blockers`。主控预建账须在 `--facts` 写入可执行事实：目标对象与非秘密入口、基线/候选产物、限定 3–5 份必读文件/章节、禁搜目录/网段；若指定 Pi 等非 v2 自动派单执行者，还须预置已验证启动命令、模型/effort 与锁/授权对接方式。禁 `--allow-empty-facts`，禁只给宽泛目录清单让 ROOT 自搜。

- `--root-session` 与 `--launcher` 必须使用精确会话 ID，禁猜测；主控发起/委托时必填自身精确 ID，或立即执行 `sched plan set-launcher --project <P> --plan <PLAN> --launcher <MAIN_SID>`。
- 绑定自身为启动者，使启动期 `waiting`/死亡立即纳入 `ACTIVE` 计划 ROOT 巡检与单跳告警。没有调度计划的 ROOT 不受调度器巡检。
- **禁止只建 AM 会话不建计划**：未成功执行 `sched plan init` 的会话对调度器不可见，AM 的 `spawned_by` 不会自动唤醒上级；建账失败即停止将其作为 ROOT 推进。
- **调度器只告警、主控管两类 `waiting`**：`ROOT_INPUT_REQUIRED` 仅做单跳通知（`alert_only_not_stopped`），绝不代点弹窗或自动扩权；启动期普通项目 Trust 与运行期已授权命令权限弹窗均由主控核对后单次放行（不选持久化 `always allow`），涉及新授权、安全边界、凭据或破坏性操作一律交用户。
- **既有孤儿 ROOT 补救**：若发现未纳管的存量 ROOT，继续按调度推进的立即用其真实 `ROOT_SID` 与 `--launcher` 补执行 `sched plan init` 纳管；不打算纳入调度的去掉 ROOT 定位，按普通会话明确看守人。
- 命令统一 `sched`（支持 `--json`）；注册项目重名时加 `--project`；具体参数见 `sched <subcmd> --help`。
- 所有受支持工具（含 `pi`）均须走 `sched task submit` 原生派单，禁止改用 `agent-manager spawn` 绕过；仅确属尚未接入的工具才按阻塞上报。主控须在 `plan init` 前运行 `sched task submit --help` 核实参数，将完整可执行命令写入 `--facts` 并同步项目入口卡；不得让 ROOT 翻 sched 源码或历史 `closeout/` 查参数。
- ROOT 准备阶段已严重偏航、上下文膨胀，或主控刚重构完项目入口卡时，须归档清理旧计划与旧 ROOT 会话，再新建干净 ROOT 重开；禁止在旧会话上打补丁续跑。
- ROOT 在 working 循环中偏航且排队消息未消费时，主控须立即 mid-turn steer；若不可用，先中断当前回合再投递指令。
- **收到 `PLAN_ROOT_PREP_TIMEOUT` 后主动止损**：立即 `read_session` 核对；若 ROOT 仍在反复读文档/工具输出、尚未写出 `BODY.md` 提交任务，禁止只观望回复“无需操作”，须立即发起 mid-turn `steer` 叫停考古，要求 ROOT 在当前回合内写出最小 `BODY.md` 并执行 `sched task submit`，或立刻 `sched plan request-input`；若 `steer` 不可用，先中断当前回合再投递指令。

## 2. 启动期 Trust 核查

建账后主控立即对 `ROOT_SID` 执行一次 `read_session` 检查：

- 若为已授权且有使用记录目录的普通项目 Trust 弹窗：核对目录、合同与精确 pane 后直接放行；
- 新目录、Hooks/安全设置 Trust 或扩权：仍必须交用户确认。

## 3. 首条合同

主控发给 ROOT 的首条合同须写明 `project` 与已预建的 `plan` ID；禁止开场罗列全生命周期十余份必读文档，只给 2 个入口：`sched plan show` 与当前任务的唯一操作 runbook（ROOT 为 `references/root.md`），并点名指示 ROOT：

- 执行 `sched plan show` 读取并沿用该计划派单，**不再重复执行 `sched plan init`**；只按该 runbook 推进、派单、弹窗与收件；
- `references/closeout.md` 仅在验收完成后收尾阶段按需读取；
- 计划已锁定 `allowed_models` 时，首条消息显式声明“已锁定模型，跳过 models-quota.md / rules/MODELS.md 与 sched quota status”；未锁定时选/换模型及额度排查再按需读 `references/models-quota.md`。
- 收尾时须指示 ROOT 用 MCP `send_session` 回复启动者；启动者核验 `sched plan show` 为 `CLOSED` 且 Worker 清理完毕后，可直接 archive + kill ROOT，不因单条回信缺失无限期干等。
