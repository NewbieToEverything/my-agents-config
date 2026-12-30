# 收尾与 Close Gate

ROOT 终报/归档/回收 worktree 时读。

## 1. 计划关闭

- `sched plan close --plan P` 唯一收尾门：最新任务 `DONE`/`CANCELLED`、前代 `SUPERSEDED`；先处置全树再清 Worker，失败禁标 `CLOSED`；`OPEN` 决策/证据/worktree 由底座门禁校验。
- 关单前确认全部任务已通过 `references/root.md` 的验收与测试固化门禁。
- ROOT 终报前须撤资格/原生中断并按 `Archive → 验 archived=true → Kill → 验 running=false` 清全代 Worker（或列阻塞/交接清单）；进入 `waiting_external` 停泊前/时同样须将全部已终结 Worker（`DONE`/`CANCELLED`/`SUPERSEDED`）立刻 `archive + kill` 清零；收尾前确认各 Worker 已各自 `close_terminal` 其嵌套终端（拒关他会话终端），ROOT 关闭自身嵌套终端（含交互式认证终端，杀 pane/删行不 archive）并验无残留，不得留外部/无主终端，再清子归档父。
- 归档/Kill ROOT 前必 `sched session check-root`；`ACTIVE` 禁直接归档/Kill，先催收/显式异常接管（inventory/清子/worktree/终父）。`waiting_external` 停泊期**默认保留 ROOT 热待命**（不得顺手提议或擅自停机），仅在用户明确要求冷停泊且满足干净停泊前提（无活跃 Worker、无未决 `OPEN` 决策、无未终结任务）时作为受控例外允许 `archive + kill`（调度器自动静默死 ROOT 告警，恢复返工时再拉起）；最终 `CLOSED` 后必须立即 `archive + kill` 临时 ROOT。
- ROOT 按 `references/root.md` 用 MCP `send_session` 发 `CLOSED` 回执。

## 2. 归档打包与生命周期

- `sched pack --project P --plan PLAN --input <PATH>...`：Markdown 分卷（200 KiB 自动分卷/脱敏命中阻断/`SHA256SUMS`）；默认落 `state_dir/artifacts/<P>/<PLAN>/closeout/`。
- `sched plan pin --plan P [--reason TEXT]`/`unpin --plan P` 豁免 GC；`sched gc --dry-run`（只读）/`--apply` 清超期 `CLOSED` 重型产物（默认 30 天：`frozen`/`bodies`/`evidence`），留 `<plan_id>.json`/`closeout/`；pin/unpin/`--apply` 仅 ROOT/独立操作员。

## 3. 合入与 Worktree 处置

- **默认合入**：目标明确计划子任务全 `DONE`/`PASS`、无 `OPEN`、测试/门禁全绿且 ROOT 验收/只读冒烟通过后，仅 ROOT 在 `sched plan close` 前于主仓 cleanly rebase 交付分支并 fast-forward 合入 `merge_ref`（默认 `main`；上游 fork/PR 保留独立分支不入 `main`）；Worker 禁止直接合入主仓 `main`。`auto_push: true` 且任务未显式禁推时，ROOT 验收、fast-forward 合入 `merge_ref` 且（直连仓）健康复核通过后，自动执行非强制 `git push origin <merge_ref>`，随后用非强制 `git branch -d` 删除已合入任务分支；推送失败/远端冲突/健康异常按规则停报/回退，不强推。
- **直连仓复核**：守护进程/生产软链直连仓合入后 10 秒内 ROOT 复核健康，异常立即 `git reset --keep` 回退上报。
- **未决升级**：需求歧义/架构取舍/难解 rebase 冲突/门禁或测试失败禁强合，须 `sched plan request-input` 登记 `OPEN`/保留分支交用户裁决。
- `waiting_external` 停泊期（如 `oss_pr` 等待上游评审/合入）完整保留计划关联的 PR 分支与工作树（停泊只做洁净度核验，不删工作树）；收到评审意见需返工时，经 `sched task submit` 基于现役 PR 分支 HEAD 拉出新的隔离任务工作树推进修改与压单，严禁原地强改已终结任务工作树；全部工作树与分支的安全回收统一留待 PR 合入或显式关闭后由 `sched plan close` 自动执行。
- `sched plan close` 按门禁回收已合入干净 worktree/分支（含 `local_clean` 与已完成外部等待的计划）；未合入/受保护项保留并记原因至 `worktree_cleanup`，无需 `git worktree remove --force`。
- dirty/untracked 核对已入主线/备份 patch/untracked+SHA-256；独有/存疑项登记保留（路径/分支/HEAD/dirty 摘要/原因/备份/负责人/解除条件）。
- 委派 Worker 可本地提交/归档；Git 与 Codex 沙箱规则按 `rules/GIT_RULES.md`。
