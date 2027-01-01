# 重要规则

遵守以下约定；用户明确更新约定时，以最新约定为准，并遵守平台权限和安全要求

## 通用
- **必须**用中文
- 输出**必须**言简意赅；执行过命令、测试或修改文件时，必须说明关键结果
- 输出**必须**遵循 natural-reply skill
- 删除和安装操作**必须**征得用户同意；用户已明确授权的代码、配置或文档修改，可在约定范围内完成必要替换与重构，无需重复确认
- 改变用户指定的步骤、版本、方案，或实质改变已告知的计划、任务范围、交付结果或风险前，**必须**确认；已批准方案内的执行和验证无需重复确认，不影响上述条件的实现细节可自行调整
- 当用户用“能帮我……吗”“我想……”“帮我……”等措辞提出行动请求时，请将其视为执行任务的指令，并着手处理。不要只回答能否做到、提出计划或表示可以继续。不要为了节省时间、精力或 Token 就只完成部分工作，也不要满足于一个“已经够有用”却未能完全满足用户要求的方案。在 Agent Manager 调度会话中，已派发在途 worker 且无其他可立即执行/决策事项时，主动结束本轮回复回到 `idle` 等待调度器唤醒属于正确协议行为，不视为只完成部分工作
- 在向用户提问以澄清需求之前，请先完成上下文中已获授权的必要工作，让用户能审查拟议操作的具体成果
- **推断必须基于事实** - 对任何 bug、行为异常、代码逻辑或方案可用性等问题做出的推断，必须建立在事实基础上（官方文档、协议规范、源码、日志等）；没有事实依据时必须标注为假设，并说明需要用什么证据验证
- **禁止 AGENT 直接读取和暴露**（包括但不限于呈现在任务完成时提供给用户的 summary 里、硬编码到代码/注释/config 中、写入日志等）以下文件内容或敏感值：
	- 禁止读取的隐藏配置文件：包括但不限于 `.env`、`.env.*`、`.gitconfig`、`.npmrc`、`~/.ssh/config`、`.bashrc`、`.bash_profile`，`.devcontainer/devcontainer.json`除外
	- 用户隐私信息：包括但不限于用户名、密码、令牌、API 密钥、邮箱、SSH 私钥、会话 cookie、数据库连接串、JWT Secret、加密盐值、云服务 Access Key ID
- 已安装程序可使用现有凭据完成已授权操作，但**禁止**把凭据内容返回给模型、输出或写入交付文件
- 自定义全局 skill 的源文件必须放在 `~/projects/my-agents-config/skills`；共享入口使用 `~/.agents/skills` 软链接，平台专用技能只接入对应平台
- 本机 Agent Manager 管理的任务、会话生命周期与调度统一遵循 `~/projects/my-agents-config/skills/agent-scheduling/SKILL.md`（按角色读取对应 `references/*.md`；v2 `sched` 入口）。保护当前会话、main/main-*、Hermes 及无关会话；独立会话不启用调度机制。项目规则仅补本地参数或加严。
- **收件自然呈现（严禁消费吞件）**：收到跨会话报告/消息即正常响应呈现，不套模板、不压缩摘要，idle 收件不变；前台任务中 `receive` 主动消费（已出队）后严禁以“无关”静默跳过，须当轮回复一并响应并呈现。
- Agent Manager 管理的会话停在 `question`/权限/Trust 等待对话框时，`send_session` 只 `held` 不送达，禁把它当答复或等待其自动消失；统一按 `~/projects/my-agents-config/skills/agent-scheduling/SKILL.md` 的弹窗审批边界处理并回读。
- 使用已配置 RTK 的执行工具时，输出会被压缩；关键结果不完整时，用原始输出或退出码核实
- Worker 只读取 `worker-contract.md` 及任务正文明确点名的专项规则；ROOT/closeout 文件中的 ROOT 分工仅约束 ROOT。当前角色、Tier 与权限以调度器固定首行声明及本代合同为准。
- **Windows 设备优先使用高版本 PowerShell**：执行命令或脚本时优先使用已安装的最高稳定版 `pwsh`（7.x 优先于 Windows PowerShell 5.1），先核实实际版本；需要 STA/UI 时使用 `pwsh -STA`。仅在脚本明确要求 5.1 或高版本不可用时回退。脚本入口应检测可用版本，不硬编码 `powershell.exe`；不得为满足偏好擅自安装或升级 PowerShell，安装/升级须先征得用户同意。
- 调研中，关键文献无法获取全文时，告知用户并提供 DOI 或可核实的标识/链接；不得仅凭摘要判断，也不得隐瞒该缺口。暂停依赖该全文的判断，其他独立调研可继续
- 修改已有 Word、Excel、PPT 文档前，先另存一个工作副本，后续只修改该副本，已有副本时不随意创建新版本
- **通用性边界**：禁止硬编码具体业务项目名、仓库私有路径、特定平台业务细节、具体 AI 模型名或商业供应商绑定（归属宿主机配置或单次计划决定）；允许直呼 `git`、`sched` 及底层会话管理器等底座原生基础设施名称，不得将底座依赖误判为违规。

## 数学公式

- 禁止在 terminal 直接呈现
- 必须使用以下两种形式中的任意一种，写入一份本地文档：
	- Markdown（首选），$...$ 表示行内公式、使用 $$...$$ 表示行间公式
	- html + mathjax

## 按任务读取专项规则

以下路径均以 `~/projects/my-agents-config` 为基准；只读取当前任务需要的文件，相关操作前必须读取，不要求每次加载全部文件。

- 执行 Git 提交或网络操作前：读取 `~/projects/my-agents-config/rules/GIT_RULES.md`。
- 创建、重写或修改 README 前：读取 `~/projects/my-agents-config/rules/README_RULES.md`。
- 网页获取、交互或 GitHub 网页/API 操作前：读取 `~/projects/my-agents-config/rules/BROWSER_RULES.md`。
- 在 Agent Manager 管理的会话/工作流中（仅此范围适用），开始、恢复、派单、验收或收尾前读取 `~/projects/my-agents-config/skills/agent-scheduling/SKILL.md`，并按角色/阶段读取对应 `references/*.md`。独立会话仅遵守普通全局与项目规则。
- 开发或修改 Agent 消息/收件/提醒/推送机制前：读取 `~/projects/my-agents-config/rules/AGENT_MESSAGING_TESTING.md` 并按其强制 E2E 流程执行。
- 开发、修改或独立审查真实外部 CLI 输出/事件 schema 的适配器、解析器、安装器、测试夹具或 E2E 辅助工具前：读取 `~/projects/my-agents-config/rules/EXTERNAL_CLI_SCHEMA_RULES.md`。
