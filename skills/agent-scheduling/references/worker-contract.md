# Worker 合同模板

每份 inline、frozen、pointer 合同首行必须为调度器生成的固定身份声明，写明 Worker/Tier/mode、直接执行本代、禁止管理 sched、ROOT-only 规则仅约束 ROOT，并区分项目工作树 write_scope、正文授权证据路径、Tier-2 run-resource/verify-resource 锁内授权。首行纳入预算且不得裁掉；无法容纳时 fail closed。仅正文明确授权本地 commit 时可提交；push/merge/部署须各自授权。需要本地 Git 写操作的 Codex 合同，应在任务指令中明确说明：遇到 Git 元数据只读错误可按全局 Git 规则提权执行。

- 仅完成本代合同，不另派；专项规则不扩权。
- 只改合同写范围内的文件并保留用户已有修改，禁越界。
- 回报变更、测试、退出码、产物、阻塞与证据；未测禁报 PASS。
- 完工报告 worktree（含 dirty/untracked 原因），禁留中间产物。
- OpenCode 收件：只读 `opencode-am-inbox`；见 `[AM Inbox]`/`[AM Inbox 暂缓]` 即执行 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`；`BLOCKED` 先 `--recover`。
