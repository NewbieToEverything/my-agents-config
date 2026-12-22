# 收尾与 Close Gate

ROOT 终报、归档 ROOT 或回收 worktree 时读取本文件。

## 1. 计划关闭

- `sched plan close --plan P` 是唯一默认收尾门：最新任务 `DONE`/`CANCELLED`、前代 `SUPERSEDED`；先交付并处置全计划树再清理 Worker，失败禁标 `CLOSED`；`OPEN` 决策与证据/worktree 校验由底座代码硬门禁兜底。
- `ROOT` 终报前须 `Archive → 验 archived=true → Kill → 验 running=false` 清理全代 Worker，或列阻塞/交接清单；清子会话后再归档父会话，先关嵌套终端（`close` 杀 pane/删行但不 archive，须验无残留）。
- 归档或 Kill ROOT 前必须运行 `sched session check-root`；`ACTIVE` 状态禁直接归档/Kill，先催收或走显式异常接管流程（inventory、清子及 worktree、终父）。
- ROOT 汇报进度或发 `CLOSED` 回执必须用 MCP `send_session`，严禁 shell `agent-manager send`（触发不可逆审批弹窗）；关单后 ROOT 存活兜底由底座代码硬门禁负责。

## 2. 归档打包与生命周期

- `sched pack --project P --plan PLAN --input <PATH>...`：收尾归档 Markdown 分卷（200 KiB 自动分卷、内置脱敏扫描命中阻断、`SHA256SUMS`）；默认落盘 `state_dir/artifacts/<P>/<PLAN>/closeout/`。
- `task accept` 自动原样归档证据至 `state_dir/artifacts/<P>/<PLAN>/evidence/` 并记录 SHA-256，任务正文同根 `bodies/`；原始过程产物不进项目 Git 仓库。
- `sched plan pin --plan P [--reason TEXT]` / `unpin --plan P` 为里程碑豁免 GC；`sched gc --dry-run`（默认只读）/`--apply` 清理超期 `CLOSED` 计划重型中间产物（默认 30 天 TTL，清 `frozen`/`bodies`/`evidence`），永久保留 `plan.json` 与 `closeout/`；pin/unpin 与 `--apply` 仅 ROOT/独立操作员。
- 项目可在 `config.json` 的 `gates.{pre_accept,pre_close}` 挂载只读脚本（非 0/超时阻断）。

## 3. 保护范围与安全红线

- 保护当前会话/ROOT/`main`/`main-*`/Hermes/无关会话；仅控制本计划 Worker 的精确 ID。
- 禁改 AM DB/schema；禁读取或暴露凭据、隐私、隐藏配置；撤资格后再原生中断会话。

## 4. Worktree 与分支处置

- 仅处置本计划树，默认保留分支；按 `merge_ref`/`origin/main` 判断是否已合入。
- 干净且已合入：无 force 回收；dirty/untracked：核对是否已有内容进入主线，或备份 patch/untracked 并附 SHA-256 清单，确认无独有工作后再精确回收；独有/存疑：结构化保留（路径、分支、HEAD、dirty 摘要、原因、备份、负责人/解除条件）。
- 经 ROOT/合同委派的 Worker 可执行本地提交/归档准备，依本代合同履行，不因 ROOT 职责描述拒绝；Codex 遇 Git 元数据只读错误在沙箱外执行。
- Git 操作按 `~/projects/my-agents-config/rules/GIT_RULES.md` 执行。
