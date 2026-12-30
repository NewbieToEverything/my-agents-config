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
- **严禁主控下场 / 双向委派边界**：受管计划内的执行与验证一律由 ROOT 派发受管 Worker 完成，ROOT 不得经 `request-input` 或跨会话消息反向甩活主控；主控只做计划生命周期、只读状态查询与用户**显式指定**的纯只读核查或直接运维（不建计划），严禁亲自下场。
- 禁改 AM DB/schema（凭据、隐私及隐藏配置底线见全局 `AGENTS.md`）。
- 上下文压缩后最小回读：主控/ROOT 读 `sched plan show`（Context > 2 KiB 再读 `STATUS.md`），Worker 读本代合同与 `sched plan show`；禁重读全套规则/历史，新事实用 `sched plan update-context` 写回。
- 禁轮询/等待：禁 `sleep`/延时/`wait_for_session`/`wait_session`/`agent-manager wait`/循环 `sched task list`/`sched status`/`read_session`；派单后无验收/审批/可派事项即回 `idle` 等 `sched` 5s tick（working 会阻塞推送）。
- **弹窗与审批边界**：AM 状态/输出/弹窗用 `read_session`（MCP 或 `agent-manager read <session-id>`）；停在 `question`/权限/Trust 时 `send_session` 只 `held` 不送达，禁当答复或干等。**谁启动谁负责**：权限与 Trust 审批归直接启动者（ROOT 归主控、Worker 归本计划 ROOT），上级不越级代点，启动者禁甩给上级或用户。`TRUST_REQUIRED`/`WAIT_QUOTA` 期间暂停冷启动计时；Trust 受独立 `trust_wait_timeout_s`（默认 900s）约束，冷启动预算按工具配 `startup_timeout_by_tool`（全局兜底 `startup_timeout_s`）；等待期告警可见、严禁自动确认，超时回收后由启动者按规重开（ROOT 用 `sched task reopen --reason ...`）。核对精确会话、目录、选项与待执行动作后按边界处理并回读：
  - **可直接放行**：已批准/确认可信目录及其子目录、同属可信上级目录或已批准/已登记项目下新建的派生隔离 worktree 普通目录 Trust（不视为陌生新目录），以及既有授权（用户指示、合同、读写/构建/测试/Git 状态/差异/提交推送等）的命令/沙箱审批；仅限该目录/会话、非全局，优先单次/会话级，`always allow`/写设置仅限当前已批准目录且不扩权，禁改全局/安全设置。
  - **必须交用户本人**：可信根与已批准项目外的陌生新目录、Hooks/安全 Trust、越权/扩权/新授权、凭据/敏感信息、生产/破坏性操作、存疑/无法确认提示；禁自动确认、模拟审批或冒充无会话 caller。
  - **纯信息更新弹窗**：对 CLI 纯信息 What's new/版本更新提示（仅 `esc`/`ok`/`enter` 关闭提示；严格核对文本并排除 Trust/权限/安全/认证/凭据/授权/破坏性/未知提示词），由直接启动者（ROOT 对 Worker、主控对 ROOT）核对后可按 `Escape` 关闭（禁按 `Enter`/`ok` 确认）并回读确认弹窗消失回到工作界面；涉及上述排除项或无法确认仍交用户本人，严禁自动确认或绕过，不误报为 Trust/长期阻塞。
  - **交互式认证嵌套终端**：需用户本人输入密码/2FA/交互式认证（如 `sudo`）时，由执行会话自建**默认嵌套**可见终端（MCP `create_terminal` 或 `agent-manager terminal create`，禁 `--nest=false`），用 `send_terminal` 跑最小必要命令至交互提示，带精确终端名、`terminal_id` 与命令请用户本人输入（ROOT 经 `request-input` 通知，不得推给 launcher/用户开终端或清理）；禁读、记、转述密码/凭据或自动代输，仅在完成后 `read_terminal` 核对脱敏结果继续。**谁创建谁关闭**：`close_terminal` 仅可关闭本会话名下嵌套终端（拒关他会话与非嵌套终端），创建者须在认证完成/任务结束或计划收尾前 `close_terminal` 并确认无残留；仅无终端能力、需越权或无法在 AM 终端完成等真红线才报阻塞。
- 底座硬门禁兜底：`task accept` 证据/worktree/`write_scope`、`plan close` 拦截 `OPEN` 决策、`reopen`/`cancel`/`supersede`/`block` 必填 `--reason` 与不可变事件审计、`pi`/`agy` 冷启动待命、已关单 ROOT 存活，以及 `config.json` 的 `gates.{pre_accept,pre_close}` 只读脚本（串行，非 0/超时阻断）。
- 子命令参数见 `sched <subcmd> --help`。

## 按角色/阶段路由（按需读取）

| 场景 | 读取 |
| --- | --- |
| 主控预建账、项目预检与启动期 Trust | `references/launcher.md` |
| ROOT 推进、派单、验收、测试固化与收件 | `references/root.md` |
| ROOT 收尾、合入 `merge_ref`、`sched pack`、pin/gc 与自动回收 | `references/closeout.md` |
| 选模型、`handover`、额度链与配额 | `references/models-quota.md` |
| Worker 合同（内联） | `references/worker-contract.md` |
