# Git 操作规则
- **禁止**将敏感信息 commit，范围见 `~/projects/my-agents-config/AGENTS.md`「通用」的「禁止 AGENT 直接读取和暴露」条目
- **禁止**将目的不同的变化合成一个 commit
- 提交前查看最近 5–10 条 commit message，并沿用其语言、时态和格式；不足 5 条时查看已有记录，无历史时使用简洁明确的标题。
- （codex only）Git 网络操作若在沙箱内报 SSH 配置权限错误，应改用沙箱外执行，不修改 SSH 配置或权限
- **（codex only）linked worktree Git 元数据写权限（新项目先预检）**：Codex `workspace-write` 沙箱默认只允许写当前工作树、临时目录及显式 `writable_roots`；但 `git worktree` 的 `git add`/`commit`/`cherry-pick`/`merge`/`rebase`/`worktree add|remove` 需写主仓库共享 Git 元数据（`<git-common-dir>/worktrees/<name>`、`objects`、`refs`、`logs`），常报 `index.lock: Read-only file system`/errno 30。排查先只读核对实际路径：`git rev-parse --git-dir --git-common-dir`、`findmnt -T <路径>`（区分只读挂载与沙箱边界），只读查询用 `GIT_OPTIONAL_LOCKS=0`。
  - **禁止**：反复原样重试、改挂载/目录权限、关闭沙箱、提权绕过、篡改全局配置或在未获授权时改 `~/.codex/config.toml`；保留原始错误与命令证据。
  - **已授权的最小方案（按仓库单独授权）**：仅对该仓库的共享 Git 元数据子目录（`<git-common-dir>/worktrees`、`objects`、`refs`、`logs`）加入 Codex `sandbox_workspace_write.writable_roots`；不得开放整个 `.git`、`hooks`、`config`、主工作树、其他仓库或整个 `$HOME`。授权后必须用新的 Codex linked worktree 实测 `git add`、`git commit`、`git cherry-pick`，记录授权范围与结果；不能据此推定其他仓库已获授权。
  - **未授权或只读挂载时的安全替代**：任务交付改为“上代提交作 base + 受控 patch/diff 传递 + 工作树 `git apply`”，最终 commit/push 交由明确授权的非沙箱执行者；或对该部署/任务改用经批准的非沙箱 Worker（如 OpenCode）。不得要求 Worker 绕过权限或手改主树。
  - **新项目/新计划预检**：派发需要 Codex Worker 本地 commit/cherry-pick 的任务前，先检查该仓库上述四个子目录是否在沙箱可写范围；未配置时在任务前向用户申请上述最小授权，或直接采用安全替代流程，并把结论记录到任务/计划 Context，避免每个新项目重复踩坑。
- 仓库 fetch、pull、push 使用 Git CLI；GitHub 网页/API 操作遵循 `~/projects/my-agents-config/rules/BROWSER_RULES.md`。

- **提交与推送默认规则（用户长期要求，2026-12-18）：** 计划/任务涉及的代码改动（包括测试文档、测试代码、主运行程序及随同规则/说明文档）在收尾前：经验证通过且确认的改动必须提交（commit）；未验证、失败、不确定或范围不明的改动不提交。仓库存在已配置远程（remote）时，将已验证提交按本规则推送（push）；无远程、远端冲突、推送失败或确需保留未提交/未推送项时，必须记录具体对象、原因与解除条件。
- **收尾汇报要求：** 最终总结/归档汇报不得笼统写“未 commit、未 push”；任何未提交或未推送项都必须给出具体对象、原因（如未验证、不确定、无远程、远端冲突、认证失败、混合无关 dirty 无法拆分、缺授权等）和后续处理条件，不得以无说明的“未 commit/未 push”作为默认落款。
- **提交/推送安全边界：** 敏感信息与无关改动不混入提交；不 force、不改写远端；推送前核实远端未被推进、范围仅本任务且无敏感信息；被拒、分歧或认证失败即停报并记录证据。
