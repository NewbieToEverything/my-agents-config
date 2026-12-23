# 收尾与 Close Gate

ROOT 终报/归档/回收 worktree 时读。

## 1. 计划关闭

- `sched plan close --plan P` 唯一收尾门：最新任务 `DONE`/`CANCELLED`、前代 `SUPERSEDED`；先处置全树再清 Worker，失败禁标 `CLOSED`；`OPEN` 决策/证据/worktree 由底座门禁校验。
- **测试固化门禁**：关单前核对——执行记录/验收证据出现临时验证/实机脚本（如 `/tmp` 脚本）未入库登记、新增行为未登记 `test_files`，或借 `existing`/`exempt` 绕过固化，直接判验收不通过；`existing` 核对既有回归跑通与 `test_reason` 覆盖依据。
- 已 CLOSED 计划回报结项的非受保护临时 ROOT：收到回报后直接确认其已归档停止（仍存活则按规归档停止），不得以“不打扰”为由搁置。
- ROOT 终报前须 `Archive → 验 archived=true → Kill → 验 running=false` 清全代 Worker 或列阻塞/交接清单；嵌套终端先 `close`（杀 pane/删行不 archive，验无残留）再清子归档父。
- 归档/Kill ROOT 前必 `sched session check-root`；`ACTIVE` 禁直接归档/Kill，先催收/显式异常接管（inventory/清子/worktree/终父）。
- ROOT 汇报/发 `CLOSED` 回执用 MCP `send_session`，禁 shell `agent-manager send`（不可逆审批弹窗）；关单兜底见 `root.md`。

## 2. 归档打包与生命周期

- `sched pack --project P --plan PLAN --input <PATH>...`：Markdown 分卷（200 KiB 自动分卷/脱敏命中阻断/`SHA256SUMS`）；默认落 `state_dir/artifacts/<P>/<PLAN>/closeout/`。
- `task accept` 自动归档至 `state_dir/artifacts/<P>/<PLAN>/evidence/` 记 SHA-256，正文同根 `bodies/`；原始产物不进项目 Git。
- `sched plan pin --plan P [--reason TEXT]`/`unpin --plan P` 豁免 GC；`sched gc --dry-run`（只读）/`--apply` 清超期 `CLOSED` 重型产物（默认 30 天：`frozen`/`bodies`/`evidence`），留 `plan.json`/`closeout/`；pin/unpin/`--apply` 仅 ROOT/独立操作员。
- `config.json` 的 `gates.{pre_accept,pre_close}` 可挂只读脚本（非 0/超时阻断）。

## 3. 保护范围与安全红线

- 保护当前会话/ROOT/`main`/`main-*`/Hermes/无关会话；仅控本计划 Worker 精确 ID；禁改 AM DB/schema、读/暴露凭据隐私隐藏配置；撤资格后原生中断。

## 4. 合入与 Worktree 处置

- **默认合入**：目标明确计划子任务全 `DONE`/`PASS`、无 `OPEN`、测试/门禁全绿且 ROOT 验收/只读冒烟通过后，仅 ROOT 在 `sched plan close` 前于主仓 cleanly rebase 交付分支并 fast-forward 合入 `merge_ref`（默认 `main`；上游 fork/PR 保留独立分支不入 `main`）；Worker 禁止直接合入主仓 `main`。`auto_push: true` 且任务未显式禁推时，ROOT 验收、fast-forward 合入 `merge_ref` 且（直连仓）健康复核通过后，自动执行非强制 `git push origin <merge_ref>`，随后用非强制 `git branch -d` 删除已合入任务分支；推送失败/远端冲突/健康异常按规则停报/回退，不强推。
- **直连仓复核**：守护进程/生产软链直连仓合入后 10 秒内 ROOT 复核健康，异常立即 `git reset --keep` 回退上报。
- **未决升级**：需求歧义/架构取舍/难解 rebase 冲突/门禁或测试失败禁强合，须 `sched plan request-input` 登记 `OPEN`/保留分支交用户裁决。
- `sched plan close` 按门禁回收已合入干净 worktree/分支；未合入/受保护项保留并记原因至 `worktree_cleanup`，无需 `git worktree remove --force`。
- dirty/untracked 核对已入主线/备份 patch/untracked+SHA-256；独有/存疑项登记保留（路径/分支/HEAD/dirty 摘要/原因/备份/负责人/解除条件）。
- 委派 Worker 可本地提交/归档；Codex Git 元数据只读错误沙箱外执行。Git 按 `rules/GIT_RULES.md`。
