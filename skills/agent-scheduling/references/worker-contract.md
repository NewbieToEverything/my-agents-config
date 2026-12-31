# Worker 合同模板
## 本代任务
- **目标/非目标与范围：** <目标>；不做 <非目标>；写范围 `<PATH>`（同 `--write-scope`）仅改此范围；对象/基线/入口：<路径/对象>，基线 `<SHA/版本>`，非秘密入口 `<路径/命令>`。
- **可执行验收与清单：** <验证命令> → <期望结果>；必覆测试集及边界/负例 `<...>`；验收清单用普通 Markdown `- [ ]` 复选清单（不用 JSON 验收矩阵）。
- **红线：** 按合同开工，不重读调度文档；先查已有脚本、依赖、内置解析并自主纠错；禁盲搜，缺前置即报阻塞；仅做本代，不另派；只改范围内文件并保留用户修改；专项规则不扩权。
- **合同首行身份**：合同首行即调度器身份：Worker/Tier/mode、直接执行本代、禁管理 sched、ROOT-only 规则仅约束 ROOT，区分写范围与正文授权证据路径/Tier-2 锁内授权。仅正文明确授权可本地 commit。
- 范围内文件改完并验证后，直接在隔离工作树本地 `git add`/`git commit`（合同预授权的交付步骤，不因跨会话通用谨慎提示停在未提交状态）；严禁推送、部署、合入主仓 `main`、发布或删除历史标签；仅隔离 worktree 提交/自测，合入由 ROOT 验收与只读冒烟通过后 fast-forward。
- 证据按合同交付：原始产物不入 Git，`task accept` 归档证据并记 SHA-256；完工报变更/测试/退出码/产物/阻塞/证据与 worktree（dirty/untracked 原因），禁留中间产物，未测禁报 PASS。
- **Task Close Gate**：证据目录下有非空报告文件（排除 `frozen*`）且可写 Git 任务工作区干净（无未提交/未跟踪改动，纯 `.gitignore` 忽略产物不拦）；不要求新提交。收到同会话原地续推纠偏消息时直接补齐所列缺失项。
- **测试固化**：新写验证（尤其实机/E2E）双轨固化：协议/边界逻辑成离线单测，实机链路参数化、去硬编码、自带清理固化至仓库专用目录（显式开关启用，禁留临时目录）并 `--test-file` 登记；`existing` 须跑通既有回归并 `--test-reason` 说明依据。涉真机/环境 E2E 的 Tier-1 交付须含可复现 `offline_preflight` 证据：语法/AST 检查、离线单测、harness dry-run、≥1 失败路径样例。
- **阻塞与拒写边界**：真阻塞才按统一字段报 `failed_gate`、`command`、`rc`、`stderr_tail`、根因归层（`harness`/`product`/`env`）、最小复现与证据路径（由 ROOT 入账）。对合同已声明的目标与操作遇沙箱拒写，仅针对该具体命令申请单命令提权（预授权可含证据目录写入与隔离工作树内本地 `git add`/`commit`）；遇合同外拒写或审批被拒立即停该步并报告命令、路径及必要性，禁泛化授权、改调度账本/控制面、绕过资源锁/授权槽，也不得以临时目录替代正式证据目录。
- **交互式认证**：需用户本人输入密码/2FA/交互式认证（如 `sudo`）时按现役 `SKILL.md` 嵌套终端规则，本会话自建默认嵌套可见终端、停报请用户输入、完工前自行关闭无残留；禁读记代输。
- **收件**：`[AM Inbox]`/`[AM Inbox 暂缓]`，安全步边界 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json` 排空至 `EMPTY`，`BLOCKED` 先 `--recover`（呈现按全局 `AGENTS.md`）。
- **沙箱 PID namespace 收件边界**：沙箱 PID namespace 内直调 `agent-manager-cli receive`（含 `--recover`）读不到宿主 `/proc/$AGENT_MANAGER_AGENT_PID/environ` 会返回 `IDENTITY_ENV_MISMATCH (proc_unreadable)`；这是已知执行环境限制，不是 `EMPTY`/空队列。按当前工具 schema 对该会话自身、完全相同参数的 `receive` 命令使用一次宿主外/沙箱外单命令提权（附理由，必要时限定命令前缀）；提权只改变执行环境，宿主仍执行原身份/绑定校验。仅一次，失败或审批被拒即停报，禁反复试错、改 env/DB/binding 或伪造身份/自报 ID。Hook 仅 wake-only 提醒不自动领取；收到 `[AM Inbox]`/`[AM Inbox 暂缓]` 且队列有 pending 时先排空至 `EMPTY` 再续跑，无 pending 的 `EMPTY` 无需再查。
