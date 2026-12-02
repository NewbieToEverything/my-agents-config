# CLI 会话查找

供 `agent-manager-import` 定位 OpenCode、pi、Hermes、Antigravity 会话时按需读取。Codex 不在此文件，按 `SKILL.md` 第 2 步处理。

## 通用规则

- 先取精确 ID；只有标题时只在该 CLI 内搜索，不跨 CLI 猜测。
- 必须拿到：会话 ID、原始工作目录、可读标题。目录必须存在。
- 会话存储是 CLI 的私有格式，只读打开；不写入、不删除、不移动会话文件，不重启服务。
- 只输出 ID、标题、目录、时间等必要字段；不读 `auth.json`、`antigravity-oauth-token` 等凭据或无关消息。
- 有多个合理匹配时，列出标题、目录、最后活动时间让用户选，不替用户决定。
- CLI 升级后先核对 `--help` 和实际表结构；下面的路径与字段按本机实测版本记录。

## OpenCode

实测 v2.4.3。

在会话的原始目录执行（`session list` 只列该目录所属项目）：

```bash
cd <原始目录>
opencode session list --format json --standalone --max-count 100
```

字段：`id`（`ses_...`）、`title`、`directory`、`created`、`updated`（Unix 毫秒）。

目录未知、只有标题时，可只读查询本地库补充：

```bash
python3 - <<'PY'
import os, sqlite3
root = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
p = os.path.join(root, "opencode", "opencode.db")
con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
for table in ("session_v2", "session"):
    try:
        rows = con.execute(
            f"select id, title, directory, time_updated from {table} "
            "order by time_updated desc limit 20"
        )
    except sqlite3.OperationalError:
        continue
    print(f"--- {table}")
    for row in rows:
        print(row)
PY
```

当前版本新会话在 `session_v2`，旧会话在 `session`，两表都查。这是私有布局，只用于定位；拿到 ID 和目录后用 CLI 复核。

恢复：`opencode --standalone --session <id>`。Manager 的 `tool` 用 `opencode`。

## pi

实测 v1.7.0。没有列表命令，直接读会话文件。

根目录优先级：`PI_CODING_AGENT_SESSION_DIR` → `$PI_CODING_AGENT_DIR/sessions` → `~/.pi/agent/sessions`。

每个工作目录一个子目录：去掉路径开头的 `/`，把 `/`、`\`、`:` 换成 `-`，两侧各加 `--`。文件名是 `<ISO 时间戳>_<id>.jsonl`。

首行是会话头：

```json
{"type":"session","version":3,"id":"<uuid>","timestamp":"...","cwd":"/path"}
```

标题取文件中的 `session_info` 条目：

```json
{"type":"session_info","id":"...","parentId":"...","timestamp":"...","name":"..."}
```

`/name` 或 `--name` 设置的名字在这里；没有该条目时，用首条 `role=user` 消息的文本作标题。大文件要流式读：先读首行，再找 `session_info` 或首条用户消息，不整文件载入。

恢复：`pi --session <id>`（支持完整或部分 ID）。Manager 的 `tool` 用 `pi`。恢复会切到会话记录的 `cwd`，该目录必须存在。

## Hermes

快速查看：

```bash
hermes sessions list --limit 20
```

表格列为 Title / Workspace / Last Active / ID，标题会截断。精确匹配读只读库：

- 默认 `~/.hermes/state.db`；`HERMES_HOME` 可改根目录。
- 使用 profile 时，库通常在 `profiles/<name>/state.db`；先看 `~/.hermes/active_profile`。
- 表 `sessions`，取 `id, title, display_name, cwd, source, started_at, last_activity_at`；一般 CLI 会话过滤 `source='cli'`。

ID 形如 `local-<hex>`。恢复：`hermes --cli --resume <id>`。Manager 的 `tool` 用 `hermes`。

## Antigravity

CLI 为 `agy`，实测 v1.5.21。

可先运行 `agy conversations list --limit 20` 人工查看；精确字段读只读库：

`~/.gemini/antigravity-cli/conversation_summaries.db`，表 `conversation_summaries`：

- 只取顶层会话：`parent_conversation_id = '' AND nesting_depth = 0`。
- 字段：`conversation_id`（UUID）、`title`、`workspace_uris`、`last_modified_time`、`status`。
- `workspace_uris` 是 JSON 数组，元素为 `file://` URI，通常只有一个，即启动目录。
- 该字段为空表示会话在信任提示后启动、没有记录工作区；用 `~/.gemini/antigravity-cli/cache/last_conversations.json` 的“目录 → 会话 ID”映射判断归属。
- `last_modified_time` 为零表示第一轮尚未结束；不要与正在运行的进程并发打开，先向用户确认。

恢复：`agy --conversation <id>`。Manager 的 `tool` 用 `antigravity`。

## 交给导入步骤

确认后把 `tool`、`resume`（精确 ID）、`directory`（原始目录）、`name`（简短 kebab-case，保留原标题含义）交给 `create_session`，先按 Manager 的 `agent_session_id` 去重。

打不开库、表或字段与上面不符时，报告实际错误，改用 CLI 或询问用户，不猜。
