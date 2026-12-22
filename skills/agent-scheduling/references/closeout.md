# 收尾与 Close Gate

ROOT 终报、归档或回收 worktree 时读本文件。

## 1. 计划关闭

- `sched plan close --plan P` 是唯一收尾门：最新任务 `DONE`/`CANCELLED`、前代 `SUPERSEDED`；先交付处置全计划树再清 Worker，失败禁标 `CLOSED`；`OPEN` 决策与证据/worktree 校验由底座硬门禁兜底。
- ROOT 终报前须 `Archive → 验 archived=true → Kill → 验 running=false` 清全代 Worker，或列阻塞/交接清单；先关嵌套终端（`close` 杀 pane/删行但不 archive，验无残留），清子后再归档父。
- 归档/Kill ROOT 前必须 `sched session check-root`；`ACTIVE` 禁直接归档/Kill，先催收或走显式异常接管（inventory、清子及 worktree、终父）。
- ROOT 汇报/发 `CLOSED` 回执用 MCP `send_session`，禁 shell `agent-manager send`（不可逆审批弹窗）；关单后兜底见 `root.md`。

## 2. 归档打包与生命周期

- `sched pack --project P --plan PLAN --input <PATH>...`：收尾归档 Markdown 分卷（200 KiB 自动分卷、脱敏扫描命中阻断、`SHA256SUMS`）；默认落 `state_dir/artifacts/<P>/<PLAN>/closeout/`。
- `task accept` 自动归档证据至 `state_dir/artifacts/<P>/<PLAN>/evidence/` 并记 SHA-256，正文同根 `bodies/`；原始产物不进项目 Git。
- `sched plan pin --plan P [--reason TEXT]`/`unpin --plan P` 豁免 GC；`sched gc --dry-run`（只读）/`--apply` 清超期 `CLOSED` 重型产物（默认 30 天 TTL，清 `frozen`/`bodies`/`evidence`），保留 `plan.json` 与 `closeout/`；pin/unpin/`--apply` 仅 ROOT/独立操作员。
- 项目可在 `config.json` 的 `gates.{pre_accept,pre_close}` 挂只读脚本（非 0/超时阻断）。

## 3. 保护范围与安全红线

- 保护当前会话/ROOT/`main`/`main-*`/Hermes/无关会话；仅控本计划 Worker 精确 ID；禁改 AM DB/schema、读取/暴露凭据隐私隐藏配置；撤资格后原生中断会话。

## 4. 合入与 Worktree 处置

- **默认收尾合入**：目标明确计划（功能开发、bug 修复、架构重构等）全部子任务 `DONE`/`PASS`、无 `OPEN` 且测试/门禁全绿时，ROOT 在 `sched plan close` 前于主仓 cleanly rebase 交付分支并 fast-forward 合入项目 `merge_ref`（默认 `main`；`auto_push=true` 同步推送；上游 fork/PR 项目按约定保留独立分支不入 `main`）。
- **未决升级**：需求歧义、架构取舍、无法自动化解的 rebase 冲突或门禁/测试失败严禁强合，须 `sched plan request-input` 登记 `OPEN` 决策，或保留分支交用户裁决。
- `sched plan close` 按安全门禁自动回收已合入且干净的 worktree/本地分支；未合入或受保护项保留并记录原因至 `worktree_cleanup`，ROOT 无需手工 `git worktree remove --force`。
- dirty/untracked 先核对内容已入主线或备份 patch/untracked+SHA-256 清单；独有/存疑项结构化保留（路径、分支、HEAD、dirty 摘要、原因、备份、负责人/解除条件）。
- 经 ROOT/合同委派 Worker 可本地提交/归档，依本代合同；Codex Git 元数据只读错误在沙箱外执行。Git 按 `rules/GIT_RULES.md`。
