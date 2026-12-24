# my-agents-config：Agent 全局配置统一管理

my-agents-config 集中管理 OpenCode、Codex 和 pi 共用的全局指令、skills 与专项规则，通过符号链接同步到各 Agent 的默认路径。OpenCode 的 `opencode.json` 留在本机，不纳入版本控制。

三者的全局指令与 skill 扫描位置（均支持软链接）：

| Agent | 全局指令文件（默认扫描） | 全局 skill 目录 |
|---|---|---|
| OpenCode | `~/.config/opencode/AGENTS.md` | `~/.agents/skills/`（兼容）、`~/.config/opencode/skills/` |
| Codex | `~/.codex/AGENTS.md`；若存在 `~/.codex/AGENTS.override.md` 则优先且只用它 | `~/.agents/skills/` |
| pi | `~/.pi/agent/AGENTS.md`（同目录也认 `AGENTS.override.md`、`CLAUDE.md`） | `~/.pi/agent/skills/`、`~/.agents/skills/`（共享） |

`~/.agents/skills/` 是三者共用的 skill 入口，因此通用 skill 只需链接一次；pi 还会扫描 `~/.pi/agent/skills/`（可用 `scripts/mount_pi.py` 幂等挂载 `~/.pi/agent/AGENTS.md` 与 `~/.pi/agent/skills/agent-scheduling`）。全局指令没有共用目录，必须分别为每个 Agent 建一条软链接。

## 管理内容

| 文件/目录 | 说明 |
|---------|------|
| `skills/` | 自定义全局 Skill 源文件目录。存放在此的自定义 skill 通过软链接注入 `~/.agents/skills/<name>/`（OpenCode、Codex、pi 均扫描） |
| `AGENTS.md` | 全局指令文件，通过软链接分别供 OpenCode（`~/.config/opencode/AGENTS.md`）、Codex（`~/.codex/AGENTS.md`）与 pi（`~/.pi/agent/AGENTS.md`）加载 |
| `opencode.json` | OpenCode 的本地全局配置，保存在 `~/.config/opencode/opencode.json`。可能含 API key，不纳入版本控制 |
| `rules/` | 专项规则文件。OpenCode 通过 `opencode.json` 的 `instructions` 字段引入；Codex 和 pi 通过 `AGENTS.md`「按任务读取专项规则」一节按需读取 |
| `~/projects/settings-services/agent-manager-cli/agent-manager-cli.py` | Agent Manager 会话运维单文件 CLI（`audit`/`kill`/`spawn` 系/`poll-status`/`inbox-count`/`receive`），权威源在 settings-services 仓，本仓不再留副本。用法见下方「agent-manager-cli」一节 |

软链接总览：
| 目标路径 | 源路径 |
|---------|--------|
| `~/.agents/skills/<name>/` | `my-agents-config/skills/<name>/` |
| `~/.config/opencode/AGENTS.md` | `my-agents-config/AGENTS.md` |
| `~/.codex/AGENTS.md` | `my-agents-config/AGENTS.md` |
| `~/.pi/agent/AGENTS.md` | `my-agents-config/AGENTS.md` |
| `~/.pi/agent/skills/<name>/` | `my-agents-config/skills/<name>/`（目前仅挂载 `agent-scheduling`） |
| `~/.config/opencode/rules` | `my-agents-config/rules` |


## 管理方式

### 场景 A：从 GitHub 恢复

```bash
# 1. 创建项目目录
cd ~/projects
mkdir my-agents-config

# 2. 克隆仓库
git clone git@github.com:<username>/my-agents-config.git ~/projects/my-agents-config
cd ~/projects/my-agents-config

# 3. 创建符号链接（配置文件）
rm -f ~/.config/opencode/AGENTS.md
rm -rf ~/.config/opencode/rules
rm -f ~/.codex/AGENTS.md
rm -f ~/.pi/agent/AGENTS.md

ln -sf ~/projects/my-agents-config/AGENTS.md ~/.config/opencode/AGENTS.md
ln -sf ~/projects/my-agents-config/rules ~/.config/opencode/rules
ln -sf ~/projects/my-agents-config/AGENTS.md ~/.codex/AGENTS.md
python3 scripts/mount_pi.py

# 4. 将自定义 skill 链接到 .agents/skills/
ln -sf ~/projects/my-agents-config/skills/* ~/.agents/skills/

# 5. 验证
ls -la ~/.config/opencode/ | grep -E "^l"
ls -la ~/.codex/ | grep -E "^l"
ls -la ~/.pi/agent/ | grep -E "^l"
ls -la ~/.pi/agent/skills/ | grep -E "^l"
ls -la ~/.agents/skills/ | grep -E "^l"
```

### 场景 B：现有配置迁移（首次执行）

```bash
# 1. 备份现有配置
cp ~/.config/opencode/AGENTS.md ~/.config/opencode/AGENTS.md.backup
cp ~/.config/opencode/opencode.json ~/.config/opencode/opencode.json.backup
cp ~/.codex/AGENTS.md ~/.codex/AGENTS.md.backup

# 2. 创建项目目录并复制配置
mkdir -p ~/projects/my-agents-config
cd ~/projects/my-agents-config
cp ~/.config/opencode/AGENTS.md ./
[ -d ~/.config/opencode/rules ] && cp -r ~/.config/opencode/rules/ ./
[ -d ~/projects/my-agents-config/skills ] || mkdir -p skills

# 3. 创建符号链接（配置文件）
rm -f ~/.config/opencode/AGENTS.md
rm -rf ~/.config/opencode/rules
rm -f ~/.codex/AGENTS.md
rm -f ~/.pi/agent/AGENTS.md

ln -sf ~/projects/my-agents-config/AGENTS.md ~/.config/opencode/AGENTS.md
ln -sf ~/projects/my-agents-config/rules ~/.config/opencode/rules
ln -sf ~/projects/my-agents-config/AGENTS.md ~/.codex/AGENTS.md
python3 scripts/mount_pi.py

# 4. 将自定义 skill 链接到 .agents/skills/
ln -sf ~/projects/my-agents-config/skills/* ~/.agents/skills/
```

### 场景 C：新增自定义全局 Skill

```bash
# 1. 创建 skill 目录
mkdir -p ~/projects/my-agents-config/skills/<skill-name>
# 2. 编辑 SKILL.md ...

# 3. 同步到 .agents/skills/（OpenCode、Codex、pi 都会扫描，无需分别为每个 Agent 链接）
ln -sf ~/projects/my-agents-config/skills/* ~/.agents/skills/
# 如需同步 pi 用户技能目录（如 agent-scheduling）：
python3 scripts/mount_pi.py
```

`scripts/mount_pi.py` 使用 Python3 标准库，幂等检查并创建 `~/.pi/agent/AGENTS.md` 与 `~/.pi/agent/skills/agent-scheduling` 软链接；发现源缺失或目标冲突（普通文件/目录/指向其他路径的软链）时拒绝覆盖并退出非零，不触碰其他配置。支持 `--repo <DIR>` 与 `--home <DIR>` 供隔离测试：

```bash
python3 scripts/mount_pi.py
python3 tests/test_mount_pi.py
```

### 场景 D：只给某个 Agent 单独加规则

全局指令没有共用目录，只能指向同一个源文件。需要 Agent 专属规则时：

- Codex：新建 `~/.codex/AGENTS.override.md`（Codex 全局层只加载一个文件，写了它就不再读 `~/.codex/AGENTS.md`，因此内容需包含共享规则 + Codex 专属段）。
- pi：新建 `~/.pi/agent/APPEND_SYSTEM.md` 追加到系统提示，或启动时用 `--append-system-prompt <path>`。
- OpenCode：在 `opencode.json` 的 `instructions` 数组里追加文件、glob 或 URL。

注意：Codex 的系统提示词已内置官方 GPT-6.2 prompting 建议（任务推进、最终回复自包含等），无需在 `AGENTS.md` 重复。

## agent-manager-cli：Agent Manager 会话运维命令行

agent-manager-cli 是 Agent Manager 会话的运维命令行工具。你用它审计已归档仍占用的会话，按精确 ID 释放已终结会话的进程，经统一启动门派发新 worker，再只读查看或单条领取会话收件队列里的消息。

### 快速开始

在 `~/.local/bin/agent-manager-cli` 建软链指向权威源（settings-services 仓）：

```bash
ln -sf ~/projects/settings-services/agent-manager-cli/agent-manager-cli.py ~/.local/bin/agent-manager-cli
agent-manager-cli --version
agent-manager-cli audit   # 先跑一次只读审计，看积压和异常分类
```

### 配置

没有必填配置。CLI 默认调用 PATH 中的 `agent-manager` 查会话列表。全局选项可以写在子命令前，也可以写在子命令后。前后都写时，以子命令后的值为准。

| 名称 | 类型 | 默认值 | 含义 |
| --- | --- | --- | --- |
| `--sessions-file <path>` | 路径 | 无 | 从该 JSON 文件读会话列表，不调用 am-bin。主要供测试和离线审计 |
| `--am-bin <path>` | 路径 | `agent-manager`（或 `$AGENT_MANAGER_BIN`） | 实际调用的 Agent Manager 可执行文件 |
| `--json` | 开关 | 关 | 以 JSON 输出结果 |
| `--version` | 开关 | 无 | 输出版本号后退出 |
| `--state-db <path>` | 路径 | 按下方环境变量顺序解析 | `inbox-count`/`receive` 读的状态库路径，见同名环境变量 |
| `AGENT_MANAGER_STATE_DB`（环境变量） | 路径 | 无 | 状态库路径。优先级：`--state-db` > 本变量 > `~/.config/agent-manager/state.db`（canonical 默认）。缺库时报错退出 1，绝不新建库。`receive` 仅在本变量已设置时拒绝与它不一致的显式 `--state-db`；未设置时可用显式/默认路径，但调用者会话行须存在于所选库 |
| `AGENT_MANAGER_CLI_CALLER_ID`（环境变量） | 字符串 | 无 | `receive`/`kill --execute` 的调用者 ID。优先于下方 `AGENT_MANAGER_SESSION_ID` 派生 |
| `AGENT_MANAGER_SESSION_ID`（环境变量） | 字符串 | 无（运行时注入） | 当前会话自身 ID。未设 `AGENT_MANAGER_CLI_CALLER_ID` 时由此派生 caller，子会话解析自身值，不继承父 caller |
| `AGENT_MANAGER_CLI_ROOT_ID`（环境变量） | 字符串 | 无 | `kill --execute` 要求的 ROOT 会话 ID，必须显式绑定，不可猜测或派生 |
| `AGENT_MANAGER_CLI_SPAWN_WORKER`（环境变量） | 路径 | 无 | `spawn` 系委托的 spawn-worker 脚本路径。主要供测试注入假脚本 |
| `SPAWN_WORKER_SH`（环境变量） | 路径 | 无 | 同上。定位 spawn-worker.sh 的完整顺序：`--spawn-worker` 参数 > `AGENT_MANAGER_CLI_SPAWN_WORKER` > `SPAWN_WORKER_SH` > `~/projects/clipbridge/tools/spawn-worker.sh` > 当前目录下 `./tools/spawn-worker.sh` |

### 用法

各子命令的完整参数以 `agent-manager-cli <子命令> --help` 为准。

| 子命令 | 用途 |
| --- | --- |
| `audit` | 只读审计。按已归档仍运行、已终结未归档、状态未知三类计数，并逐项列出会话。状态可疑项只标 UNKNOWN，不下结论 |
| `kill` | 释放会话进程。默认只预览不执行，见下方安全不变式 |
| `spawn` | 经统一启动门创建空会话并派单。未就绪时返回退出码 10（PENDING），不发送任务 |
| `spawn-check` | 只读检查指定会话是否就绪，不发送任务 |
| `spawn-resume` | 对已创建的空会话再检查一次，就绪才发送一次任务。会话 ID 可写成位置参数，也可用 `--session-id`，二选一必填 |
| `poll-status` | 查一次直属在途会话快照。定时器状态由原生 automation MCP 掌握，CLI 读不到，输出标注 `automation=UNKNOWN` 并给出核查步骤，不猜测 |
| `inbox-count` | 只读计数：数某会话收件队列里 pending（已投递标记未置位）的消息条数 |
| `receive` | 取回某会话最旧一条 pending 并清掉它：单事务原子消耗最旧一条未领取 pending（同置 claimed+delivered），取一条清一条，语义见下方安全不变式 |

派单与收件示例：

```bash
agent-manager-cli spawn --task-file <任务文件> --name <PLAN-WID-slug> \
    --directory <仓库根目录> --environment <配置档名>
agent-manager-cli spawn-check <session-id>
agent-manager-cli spawn-resume <session-id> --task-file <任务文件>
agent-manager-cli inbox-count <session-id>
agent-manager-cli receive <session-id>          # 取回最旧一条 pending 并清掉它（消耗一条）
```

### 安全不变式

- **精确 ID。** 所有释放操作只认会话列表里的精确 session ID。不按名称、进程名或共享 tmux/server 模糊匹配，不直接改 Manager 状态库（收件取回清掉一条的 CAS 除外，见收件一条）。
- **保护清单。** 以下会话永不自动释放：当前会话（self）、当前 ROOT、`main` / `main-*`、用户指定保留者（`--keep`）、Hermes、远程会话，以及状态为 `working` / `starting` / `waiting` 的会话。已归档仍运行但状态为 `working` 的会话默认跳过。加 `--allow-working-archived` 才纳入，调用方须先核实屏幕确实无活动。
- **默认 dry-run。** `kill` 不加 `--execute` 时只是预览候选与跳过理由。它只查询会话列表，不调用任何 archive / kill。
- **先 archive 后 kill，失败续跑。** `--execute` 时逐项先归档，回读确认 `archived=true` 后再终止进程，单项失败后继续处理剩余项。只归档不终止不算释放：归档只移出活动列表，进程要靠 kill 才释放，事后回读 `running=false` 才算完成。`--execute` 还要求 ROOT 显式绑定（`AGENT_MANAGER_CLI_ROOT_ID`，不可猜测）；caller 同样按运行时派生（`AGENT_MANAGER_CLI_CALLER_ID` 优先，其次 `AGENT_MANAGER_SESSION_ID`）。
- **spawn 只透传一次。** `spawn`/`spawn-check`/`spawn-resume` 各调用一次统一启动门脚本 `spawn-worker.sh`，原样转发输出和退出码。不重试、不等待、不换渠道发任务。`spawn-resume` 仍未就绪时退出码 10 原样返回，下个巡检周期再由调用方续发。
- **poll-status 只一发。** 本命令只读一次会话列表并打印分类，不建任何循环或定时。巡检定时器仍归原生 automation MCP。
- **收件取回即清掉一条。** `receive` 只有一个版本：取回某会话最旧一条 pending 并清掉它，取一条清一条。`inbox-count` 只读计数，不消耗。
- **取回原子消耗一条。** `receive` 在单个事务（BEGIN IMMEDIATE，busy_timeout=5000）里选最旧一条未领取 pending（`delivered_at=0` 且 `claimed_at=0`），再执行单条原子 CAS：把 `claimed_at` 和 `delivered_at` 置为同一 `time.time_ns()`，谓词为 `id=? AND claimed_at=0 AND delivered_at=0`。成功即 `consumed=true`、`mode=consume`，该行退出 pending，等待管理器 Prune 删除。CAS 未命中就回滚并以退出码 3 报 CLAIM_LOST，不重试、不碰下一条。取回一条不可逆。无可领取 pending 时输出 `empty=true`，退出码 0；队首已被他人领取时输出 `blocked=true`、`consumed=false`、`empty=false`，退出码 0，当轮停止不循环。写库要求调用者由运行时派生且与目标一致：caller 按 `AGENT_MANAGER_CLI_CALLER_ID`（优先）或 `AGENT_MANAGER_SESSION_ID` 解析，两者皆无或与目标会话不一致即拒绝；子会话从自身运行时 `AGENT_MANAGER_SESSION_ID` 解析，不继承父 caller，不得用任务参数猜测。数据库按 `--state-db` > `AGENT_MANAGER_STATE_DB` > 默认 canonical 路径解析；仅已设置 `AGENT_MANAGER_STATE_DB` 时，显式路径与绑定不一致才拒绝，未设置时可用显式/默认路径，但下游仍要求版本严格为 v0.50.0、schema 精确匹配、调用者行存在于所选 DB 且未归档（串库 fail-closed），否则拒绝写（退出码 1）。身份规范：AM 行 ID 是 MCP/CLI 的规范 ID，MCP 工具不认 `ses_` 形式；仅 `inbox-count`/`receive` 可收 `ses_` 参数，先在目标 DB 按 `agent_session_id` 唯一解析到行 ID（0/多匹配拒绝），再走上述 caller 比对，输出 `session_id` 回填行 ID；`kill` 只认 AM 行 ID。建议 `--json` 调用。输出丢失时先 `receive SELF --recover` 列凭据，再按 receipt ID 精确恢复并按 message ID 去重，禁止重置 DB 投递状态或自动重放；收件凭据保存在状态库同级 `state.db.amcli-receipts/`（目录 0700、文件 0600，不入 Git），本版不自动删，留存口径见 `settings-services/agent-manager-cli/HARDENING.md`。实测结论（2026-12-10 本机 agent-manager 0.50.0）：在一次性会话里入队一条唯一标记消息，`receive` 取回后 pending 归零；目标会话结束长任务并终结后，两次读屏标记出现次数均为 0（未被原生投递进 pane），该行逐字段未被管理器改动，状态由 `delivered_at` 派生为 delivered。Prune 保留门槛 24h（源码 owner.go）；清扫每 300 个 poller tick 执行一次（poller.go inboxPruneEvery=300），默认 PollInterval=2s 时名义周期 600s（约10分钟），启动首遍 tick=0 即执行；poke 触发的额外 pass 也计 tick，墙钟周期可短于 10 分钟；基于本机 upstream 源码 + 容器/真实库实测相互印证（24h+5s 档被删、24h-5s 存活；真实库探针 120-150s 窗口被删）。其他管理器版本未测。CLI 禁止写 `dropped_at`/`read_at`，禁止删行，禁止代投递打字，禁止改消息正文和指纹，禁止动 `delivered_at!=0` 的已投递行。

### 退出码

| 代码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 运行失败，或部分成功（`kill` 有单项失败时仍处理完其余项；收件系含状态库缺失或 schema 不符） |
| 2 | 参数错误（含 spawn-worker.sh 定位失败） |
| 3 | CLAIM_LOST，`receive`：最旧一条已被他人取走，已回滚，未重试 |
| 10 | PENDING，仅 `spawn` 系。会话已建但未就绪，任务未发送。用 `spawn-check` 复查，下个巡检周期用 `spawn-resume` 续发 |

### 与旧技能的关系

本 CLI 取代旧全局技能 `agent-manager` 的操作入口，包括 kill / poll / spawn 三份 `references` 子命令文档和只读巡查脚本 `scripts/audit_sessions.py`。对应关系：`audit` 取代巡查脚本，`kill` 取代 kill 子命令流程，`poll-status` 取代 poll 的定时器核查，`spawn` / `spawn-check` / `spawn-resume` 取代 spawn 子命令的两步派单与定时续发。`inbox-count` / `receive` 是新增能力：旧技能没有收件队列的读/收入口。

