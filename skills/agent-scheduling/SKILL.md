---
name: agent-scheduling
description: Agent Manager 多会话调度：发起/接管/验收/收尾 sched 计划、处理 AM question/Trust/权限弹窗、派发 Tier-1/Tier-2 Worker、模型额度与 Close Gate。用于主控（main-*）预建计划、ROOT 推进/收尾、Worker 合同及调度问题。
---

# Agent 调度（AM）

## 适用范围

- 仅 AM 管理的会话/工作流适用；独立 CLI/tmux 等无 AM 进程的会话不启用调度，禁调度/冒充/接触队列。
- 归属按绑定/快照；授权维护可独立；项目规则只可补本地参数或加严，不得放宽本 Skill；专项规则不扩权。

## 全员通用安全红线

- 保护当前会话、ROOT、`main`、`main-*`、Hermes 及无关会话；仅控本计划 Worker 精确 ID。
- **严禁无计划孤儿 ROOT**：命名含 `root`、主控委派或 revive/接管的 ROOT 须有绑定精确 `--root-session`/`--launcher` 的 `ACTIVE` 计划；建账失败不得当 ROOT，普通子会话禁名 `*-root`。
- 禁改 AM DB/schema，禁读取或暴露凭据、隐私及隐藏配置。
- 上下文压缩后最小回读：主控/ROOT 读 `sched plan show`（Context > 2 KiB 再读 `STATUS.md`），Worker 读本代合同与 `sched plan show`；禁重读全套规则/历史，新事实用 `sched plan update-context` 写回。
- 禁轮询/等待：禁 `sleep`/延时/`wait_for_session`/`wait_session`/`agent-manager wait`/循环 `sched task list`/`sched status`/`read_session`；派单后无验收/审批/可派事项即回 `idle` 等 `sched` 5s tick。
- AM 状态/输出/弹窗用 `read_session`（MCP 或 `agent-manager read <session-id>`）；弹窗核对精确会话/目录/选项后按授权处理（已可信上级目录或已批准项目下的子目录/派生 worktree 普通目录 Trust 由上级 Agent 直接放行）；安全/Hooks/可信根外陌生新目录/扩权/凭据/生产破坏/存疑交用户，禁自动确认、模拟审批或冒充 caller。
- 底座硬门禁兜底：`task accept` 证据/worktree/`write_scope`、`plan close` 拦截 `OPEN` 决策、`pi`/`agy` 冷启动待命、已关单 ROOT 存活，规则不重复。
- 子命令参数见 `sched <subcmd> --help`。

## 测试固化

- 新增功能、修复未覆盖回归 Bug 或需新实机/跨端/E2E 自动化验证须规划测试固化任务并声明 `test_policy`（`unit`/`e2e`/`both`）；`existing` 仅限纯重构、日志/文案/小配置微调且既有测试完整覆盖、未编写新验证脚本；`exempt` 仅限纯只读探针（`*-PROBE`）或纯文档/规则修订；`existing`/`exempt` 必填 `test_reason`；Worker 双轨固化并以 `--test-file` 登记，ROOT 验收/关单核对门禁，未入库或绕过固化判验收不通过。

## 按角色/阶段路由（按需读取）

| 场景 | 读取 |
| --- | --- |
| 主控预建账、项目预检/Hook 与启动期 Trust | `references/launcher.md` |
| ROOT 推进、派单、验收、证据归档与收件 | `references/root.md` |
| ROOT 收尾、合入 `merge_ref`、`sched pack`、pin/gc 与自动回收 | `references/closeout.md` |
| 选模型、`handover`、额度链与配额 | `references/models-quota.md` |
| Worker 合同（内联） | `references/worker-contract.md` |
| 角色优先级 | 调度器首行声明与本代合同决定角色/Tier/范围；ROOT-only 分工不套用 Worker。read-only 仅限制项目工作树/Git；正文授权证据路径及 Tier-2 run-resource/verify-resource 锁内操作按合同。Worker 不管理 sched 账本；Codex 本地 Git 写遇沙箱只读错误在沙箱外执行。 |
