# Worker 合同模板

## 本代任务
- **目标/非目标：** <目标>；不做 <非目标>。
- **对象/基线/入口：** <路径/对象>；基线 `<SHA/版本>`；非秘密入口 `<路径/命令>`。
- **写范围：** `<PATH>`（同派单 `--write-scope`）；仅改此范围。
- **可执行验收：** <验证命令> → <期望结果>；必覆测试集及边界/负例 `<...>`。
- **验收清单：** 普通 Markdown `- [ ]` 复选清单（不用 JSON 验收矩阵）。
- **红线：** 按合同开工，不重读调度文档；禁盲搜，缺前置即报阻塞。

合同首行（inline/frozen/pointer 必带且计预算不得裁，超限 fail closed）即调度器身份：Worker/Tier/mode、直接执行本代、禁管理 sched、ROOT-only 规则仅约束 ROOT，区分写范围与正文授权证据路径/Tier-2 run-resource/verify-resource 锁内授权。仅正文明确授权可本地 commit；push/merge/部署各需授权。在受控终端沙箱下执行 Git 命令（如 `git status`/`git diff --check`/`git commit`）或写入合同授权证据目录时，若因 linked worktree 指向主仓 `.git/worktrees` 或外部证据目录触发沙箱拦截（如报非 git 仓库、`ENOENT` 或只读文件系统），应对该受限命令在沙箱外重试（如 `BypassSandbox: true`；仅限此类路径拦截，不得泛化到任意命令），严禁因此放弃提交、跳过落证或提前停机。

- 仅做本代，不另派；专项规则不扩权。
- 只改写范围内文件并保留用户修改；越界由 `write_scope` 门禁兜底。
- Worker 仅隔离 worktree 提交/自测，禁合入主仓 `main`；仅 ROOT 验收/只读冒烟通过后 fast-forward 合入 `main`。
- 证据按合同交付；原始产物不入 Git，`task accept` 归档至 `state_dir/artifacts/<P>/<PLAN>/evidence/` 记 SHA-256。
- **隔离工作树内本地提交属预授权交付步骤**：可写任务在专属隔离工作树且严格位于 `write_scope` 内执行本地 `git commit`，属于任务合同预先授权的必做交付收口动作，不得因跨会话消息附带的通用谨慎提示而停在未提交状态等待二次授权；严禁越权执行 `push`、合并主分支、发布或删除历史标签等合同外操作。
- **Task Close Gate 交付标准**：证据目录下有非空报告文件（排除 `frozen*`）；可写 Git 任务须工作区干净（无未提交/未跟踪改动，纯 `.gitignore` 忽略产物不拦）、相对基线至少有 1 个新提交、声明或新增/修改的测试文件已纳入提交；若收到调度器同会话原地续推纠偏消息，直接就地补齐所列缺失项后再收尾。
- **测试固化**：新写验证（尤其实机/E2E）双轨固化：协议/边界逻辑成离线单测，实机链路参数化、去硬编码、自带清理固化至仓库专用目录（如 `tests/e2e/`/`tools/e2e/`，显式开关启用，禁留 `/tmp`），并 `--test-file` 登记；`existing` 须跑通既有回归并 `--test-reason` 说明依据。
- 涉真机/环境 E2E 的 Tier-1 交付须含可复现 `offline_preflight` 证据：语法/AST 检查、离线单测、harness dry-run、≥1 失败路径样例。
- 回报变更/测试/退出码/产物/阻塞/证据，未测禁报 PASS；失败/阻塞按统一字段报：`failed_gate`、`command`、`rc`、`stderr_tail`、根因归层（`harness`/`product`/`env`）、最小复现与证据路径。
- **交互式认证嵌套终端**：需用户本人输入密码/2FA/交互式认证时，由本会话自建默认嵌套 AM 可见终端（MCP `create_terminal` 或 `agent-manager terminal create`，禁 `--nest=false`）跑最小必要命令至提示，停报并给出终端名、`terminal_id` 与命令待用户本人输入（暂不退场）；禁读/记/传密码或代输，仅 `read_terminal` 核对脱敏结果继续；完成或完工退场前必由本会话 `close_terminal` 验无残留（拒关他会话/非嵌套终端），无终端能力即报阻塞。
- 完工报 worktree（dirty/untracked 原因），禁留中间产物。
- 收件：`[AM Inbox]`/`[AM Inbox 暂缓]`，安全步边界 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`；`BLOCKED` 先 `--recover`（呈现按全局 `AGENTS.md`）。
- **Codex 沙箱收件边界**：Codex Worker 的 shell 运行在沙箱 PID namespace 内，直调 `agent-manager-cli receive`（含 `--recover`）会因读不到宿主 `/proc/$AGENT_MANAGER_AGENT_PID/environ` 返回 `IDENTITY_ENV_MISMATCH (proc_unreadable)`；这是已知执行环境限制，不是 `EMPTY`/空队列。此时按当前工具 schema 对该会话自身、完全相同参数的 `receive` 命令使用 Codex 原生沙箱外执行一次（`sandbox_permissions: "require_escalated"`，附 `justification`，必要时 `prefix_rule: ["agent-manager-cli","receive"]`）；提权只改变执行环境，宿主仍执行原身份/绑定校验。仅一次，失败或审批被拒即停报，禁反复试错、禁改 env/DB/binding/Codex 配置或伪造身份/自报 ID。当前 Codex Hook 为 wake-only 提醒（不自动领取）；收到 `[AM Inbox]`/`[AM Inbox 暂缓]` 且队列有 pending 时，先按上述方式排空至 `EMPTY` 再续跑；无 pending 的 `EMPTY` 无需再查。
