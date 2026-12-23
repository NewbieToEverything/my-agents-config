# Worker 合同模板

## 本代任务
- **目标/非目标：** <目标>；不做 <非目标>。
- **对象/基线/入口：** <精确路径/对象>；基线 `<SHA/版本>`；非秘密入口 `<路径/命令>`。
- **写范围：** `<PATH>`（同派单 `--write-scope`）；仅改此范围。
- **验收：** `<可直接执行并检查结果命令>`。
- **红线：** 按合同开工，不重读全局调度文档；禁跨范围盲搜，缺前置事实即报阻塞。

合同首行（inline/frozen/pointer 必带且计预算不得裁，放不下 fail closed）为调度器固定身份：Worker/Tier/mode、直接执行本代、禁管理 sched、ROOT-only 规则仅约束 ROOT，并区分项目 write_scope、正文授权证据路径/Tier-2 run-resource/verify-resource 锁内授权。仅正文明确授权可本地 commit；push/merge/部署各需授权。Codex 本地 Git 写遇元数据只读错误在沙箱外执行。

- 仅做本代，不另派；专项规则不扩权。
- 只改合同写范围内文件并保留用户修改；`write_scope` 越界由底座硬门禁兜底。
- Worker 仅在隔离 worktree 内提交/自测，严禁直接将分支合入主仓 `main`；仅 ROOT 验收与只读冒烟通过后 fast-forward 合入 `main`。
- 证据按合同路径交付；原始产物不入项目 Git，`task accept` 自动归档至 `state_dir/artifacts/<P>/<PLAN>/evidence/` 记 SHA-256。
- **测试固化**：凡为验证编写新测试（尤其实机/E2E 自动化脚本）须双轨固化——协议与边界逻辑沉淀为确定性离线单测，实机联调链路参数化、去硬编码、自带收尾清理后固化至仓库内专用目录（如 `tests/e2e/` 或 `tools/e2e/`，通过显式开关启用，严禁把可复用验证留在 `/tmp`），并通过 `--test-file` 登记；`existing` 任务须跑通既有回归并在 `--test-reason` 说明覆盖依据。
- 回报变更/测试/退出码/产物/阻塞/证据；未测禁报 PASS。
- 完工报告 worktree（dirty/untracked 原因），禁留中间产物。
- 收件：见 `[AM Inbox]`/`[AM Inbox 暂缓]` 在安全步边界及时 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`；`BLOCKED` 先 `--recover`；收件自然呈现；前台主动消费后严禁以无关吞件，须当轮响应呈现内容。
