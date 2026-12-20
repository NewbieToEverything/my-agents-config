# 收尾与 Close Gate

ROOT 终报、归档 ROOT 或回收 worktree 时读取本文件。

## 1. 计划关闭

- `sched plan close --plan P` 是唯一默认收尾门：最新任务为 `DONE`/`CANCELLED`，前代为 `SUPERSEDED`；先完成交付与全计划树处置，再清理 Worker；失败禁标 `CLOSED`。
- `ROOT` 终报前必须通过 `plan close` 清理全代 Worker：按 `Archive → 验 archived=true → Kill → 验 running=false` 执行，或形成阻塞/交接清单。
- 清子会话后再归档父会话；先清嵌套终端（`close` 杀 pane、删行但不会 archive，必须验证无残留）。
- 归档或 Kill ROOT 前必须运行 `sched session check-root`；`ACTIVE` 状态禁直接归档/Kill，先催收或走显式异常接管流程（inventory、清子及 worktree、终父）。
- ROOT 向启动者汇报进度或发送 `CLOSED` 回执必须使用 MCP `send_session` 工具，严禁通过 shell 执行 `agent-manager send`（会触发不可逆命令审批弹窗）；`sched plan close` 后计划不再触发 `PLAN_ROOT_STAGNANT`，仅在 ROOT 仍存活未归档且进入 `waiting` 时保留一次 `ROOT_INPUT_REQUIRED` 兜底。

## 2. 保护范围与安全红线

- 保护当前会话/ROOT/`main`/`main-*`/Hermes/无关会话；仅控制本计划 Worker 的精确 ID。
- 禁改 AM DB/schema；禁读取或暴露凭据、隐私、隐藏配置；撤资格后再原生中断会话。

## 3. Worktree 与分支处置

- 仅处置本计划树，默认保留分支；按 `merge_ref`/`origin/main` 判断是否已合入。
- 干净且已合入：无 force 回收。
- dirty/untracked：核对是否已有内容进入主线，或备份 patch/untracked 并附 SHA-256 清单，确认无独有工作后再精确回收。
- 独有/存疑：结构化保留（路径、分支、HEAD、dirty 摘要、原因、备份、负责人/解除条件）。
- 获 ROOT/合同明确委派的 Worker 可执行本地提交/归档准备，依本代合同直接履行，不因 ROOT 职责描述而拒绝；若 Codex 遇 Git 元数据只读错误，在沙箱外执行。
- Git 操作按 `~/projects/my-agents-config/rules/GIT_RULES.md` 执行。
