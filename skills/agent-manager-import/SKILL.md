---
name: agent-manager-import
description: 按用户指定的 agent、主机和会话名称或 ID，将本机或已接通远程主机的 CLI 会话导入 Agent Manager；用于查找原始会话、去重和恢复已有条目。
---

# 导入已有会话

只处理用户指定的 agent 和会话。导入表示在 Manager 中打开既有会话，不发送任务、不直接编辑 CLI 会话存储，也不创建 worktree；CLI 恢复会话时可能自行更新活动元数据。

1. 用 Agent Manager 的 `list_sessions` 查找现有条目；无 MCP 工具时用 `agent-manager sessions --json`。按 CLI 的 `agent_session_id` 去重，区分本机和远程会话，排除当前会话。已存在的条目不重复创建；用户希望打开停止的条目时，用 `revive_session` 或 `agent-manager revive <manager-id>` 恢复，保留原名和分组。报告已有条目和恢复结果。
2. 以用户指定的 agent 的原生会话接口或存储为准，查找精确 ID、原始标题和启动目录。用户给标题时只搜索该 agent；有多个合理匹配则列出必要的非敏感区分信息并询问，不猜测。找不到、目录不存在或后端不支持恢复时报告原因，不用别的会话或目录替代。
   - OpenCode、pi、Hermes、Antigravity：先读 [references/session-lookup.md](references/session-lookup.md)，按对应小节查找；只读取目标会话所需信息。
   - Codex：可查询 `~/.codex/session_index.jsonl` 的 `id`、`thread_name` 和 `updated_at`；在 `~/.codex/sessions` 及需要时 `~/.codex/archived_sessions` 定位匹配 ID 的会话文件，从 `session_meta` 获取 ID 和 `cwd`。只输出必需字段，不读取或暴露凭据、隐藏配置或无关消息。
   - 其他 CLI：先核对其本机帮助和原生存储格式，不推测字段或续接能力。
3. 尚未收录时，优先调用 `create_session`，传 `tool`、精确 `resume`、原始 `directory` 和简短 kebab-case `name`。名称优先保留原会话标题的含义；用户指定名称时按其要求。`prompt`、`worktree`、`saved` 均留空，不传任务。无 MCP 工具时执行 `agent-manager spawn --tool <cli> --directory <dir> --resume <id> --name <name>`，用参数数组或正确 shell 引号处理路径。
4. 核对 Manager 返回的会话 ID、目录和状态。报告创建、已存在、恢复或拒绝及其原因；不把启动成功等同于已完成任务。不得自动发送消息、重启服务、删除会话或修改原始存储。

## Windows 远程 OpenCode 和 Codex

只在用户指定远程 Windows 主机或会话时使用。当前 MateBook 桥接的统一入口是 `matebook`：无参数时打开 Windows 原生 PowerShell；在其中输入 `opencode` 或 `codex` 使用原生 CLI。若需恢复指定会话，先核对对应 CLI 的当前 `--help`，使用其原生恢复命令和精确 ID；避免同时在两个进程中打开同一会话。

- Windows Agent Manager 的状态可通过 `matebook --manager snapshot --json` 核对。使用参数数组调用 `matebook --manager spawn --tool <cli> --directory <Windows 原目录> --resume <ID> --name <名称>`；不要设置 prompt 或 worktree。先按远端 `agent_session_id` 去重，验证原目录和会话 ID，不把远程 ID 当作本机 ID。捕获命令输出并只展示必要信息；快照和错误可能含用户路径或其他隐私。
- OpenCode：使用 Windows 原生接口按用户指定标题或 ID 查找；当前 `session.list` 项位于 `data`，原目录位于 `location.directory`。检查分页和精确匹配，以实际接口版本为准。桥接给 Manager 的隔离 PATH 使用同源可执行文件副本，因为其默认 `.cmd` 入口不被 Manager 接受。
- Codex：只查询用户指定会话所需的原生 ID、标题、目录和来源。`vscode` 等来源标签不能据此认定为 ChatGPT 桌面端。固定桥接内的 Codex 包装用于 Manager；交互终端直接发现已安装桌面包内的 CLI。
- Windows Manager 的条目与本机终端是两种入口。用户偏好本机列表顶层，或其明确指定的本机分组；复用已有终端，必要时创建 `nest: false` 的终端。若 Manager 因所有权限制拒绝向新终端发送命令，请用户自行输入 `matebook`，不得绕过权限。不要恢复只读 `windows-opencode` 远程连接分组。
- `matebook` 使用独立 psmux 会话，并按需启动远端 Manager 与普通权限终端。当前实现需要 Windows 已登录的同一账户桌面、SSH 和 frpc；Windows 重启或无人登录后的全流程尚未验证。断线后再次运行 `matebook` 重新附着，不承诺自动重拨。旧的 `matebook-codex` 和 `attach-windows-session` 保留为独立会话附着入口。
- 检查导入结果时核对 ID、目录和状态；不得自动发送任务、删除会话或直接改 CLI 存储。安装软件、修改系统设置、删除数据或重启机器仍须遵守用户授权。详细实现和验证见 `~/projects/agent-manager-repro/WINDOWS-BRIDGE.md`。
