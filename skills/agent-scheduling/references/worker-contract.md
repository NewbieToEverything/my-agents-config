# Worker 合同模板

- 仅完成本代合同，不另派；专项规则不扩权。
- 只改合同写范围内的文件并保留用户已有修改，禁越界。
- 回报变更、测试、退出码、产物、阻塞与证据；未测禁报 PASS。
- 完工报告 worktree（含 dirty/untracked 原因），禁留中间产物。
- OpenCode 收件：只读 `opencode-am-inbox`；见 `[AM Inbox]`/`[AM Inbox 暂缓]` 即执行 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`；`BLOCKED` 先 `--recover`。
