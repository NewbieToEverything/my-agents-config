# 主控（`main-*`）发起计划

主控负责创建 ROOT、预建调度计划、处理启动期 Trust，并把首条合同交给 ROOT。

## 1. 即时预建账

主控（`main-*`）拉起 ROOT 并取得精确 `ROOT_SID` 后，**不等 ROOT 启动完成或通过 Trust**，立即执行：

```text
sched plan init --project <P> --plan <PLAN> --root-session <ROOT_SID> --launcher <MAIN_SID> --goal <G> --json
```

- `--root-session` 与 `--launcher` 必须使用精确会话 ID，禁猜测；主控发起/委托时必填自身精确 ID，或立即执行 `sched plan set-launcher --project <P> --plan <PLAN> --launcher <MAIN_SID>`。
- 绑定自身为启动者，使启动期 `waiting`/死亡立即纳入 `ACTIVE` 计划 ROOT 巡检与单跳告警。没有调度计划的 ROOT 不受调度器巡检。
- 命令统一 `sched`（支持 `--json`）；注册项目重名时加 `--project`；具体参数见 `sched <subcmd> --help`。

## 2. 启动期 Trust 核查

建账后主控立即对 `ROOT_SID` 执行一次 `read_session` 检查：

- 若为已授权且有使用记录目录的普通项目 Trust 弹窗：核对目录、合同与精确 pane 后直接放行；
- 新目录、Hooks/安全设置 Trust 或扩权：仍必须交用户确认。

## 3. 首条合同

主控发给 ROOT 的首条合同须写明 `project` 与已预建的 `plan` ID，并点名指示 ROOT：

- 直接读取并沿用该计划派单，**不再重复执行 `sched plan init`**；
- 推进、派单、弹窗与收件读 `references/root.md`；
- 收尾读 `references/closeout.md`；
- 选/换模型及额度排查读 `references/models-quota.md`。
