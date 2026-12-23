# agent-message-e2e

`agent-message-e2e` 是用于严格隔离验证 Agent 消息/收件/提醒/推送机制的端到端测试工具，默认适配 OpenCode + Agent Manager + `opencode-am-inbox`，内置适配 Codex（`codex-am-inbox`）与 agy（`agy-am-inbox`），解决单测或 idle 后原生投递兜底误判 PASS 的问题。

## 快速开始

要求 Python 3（仅标准库，无第三方依赖）与已配置好的本机 `agent-manager` / `agent-manager-cli` / `opencode`；Codex/agy 真实 A/B 场景另需对应 CLI 与已安装 hook/plugin。先做不触碰真实会话的自检与计划检查：

```bash
cd ~/projects/my-agents-config/tools/agent-message-e2e
python3 -m py_compile strict_e2e.py test_strict_e2e.py
python3 strict_e2e.py --help
python3 strict_e2e.py --dry-run
python3 strict_e2e.py --mechanism codex-am-inbox --dry-run
python3 strict_e2e.py --mechanism agy-am-inbox --dry-run
python3 test_strict_e2e.py
python3 strict_e2e.py --self-test
```

获得授权后执行真实严格 E2E（会创建临时 debug profile、隔离临时目录与受管会话，并自动清理）。OpenCode 默认用法：

```bash
python3 strict_e2e.py --scenario A --scenario B --scenario C \
  --base-profile ds-auto-go --a-repeat 3 --task-steps 14 \
  --output-dir /tmp/opencode/agent-message-e2e-evidence
```

Codex / agy 用法（显式参数优先；`--agent-tool codex|agy` 也可自动选择对应机制，`agy` 启动 `--tool` 规范化为 `antigravity`）：

```bash
# Codex：真实 A/B 仅在额度与授权允许时执行；场景 C 直接调用已安装 hook 模拟非 AM 输入，不启动 Codex 会话
python3 strict_e2e.py --mechanism codex-am-inbox \
  --scenario A --scenario B --scenario C --a-repeat 3 --task-steps 14 \
  --output-dir /tmp/opencode/agent-message-e2e-codex

# agy：真实 A/B 需对应会话与已安装 agy-am-inbox 插件；场景 C 同样不启动 agy 会话
python3 strict_e2e.py --mechanism agy-am-inbox \
  --scenario A --scenario B --scenario C --a-repeat 3 --task-steps 14 \
  --output-dir /tmp/opencode/agent-message-e2e-agy
```

agy 机制默认在**本次隔离 `work_root`** 下创建临时可执行 `agy` wrapper，仅通过临时 debug profile 的 `PATH=<wrapper_dir>:<原 PATH>` 生效（opencode/codex 不创建 wrapper、不改 PATH）：启动前用 `shutil.which("agy")` 解析真实 agy 绝对路径（找不到则 setup 失败并在 `summary.json`/`report.json` 留证），wrapper 调用真实 agy 时保留原参数 `"$@"` 并追加 `--model gemini-helium-low --effort low`（调度规则要求的 AGY 被测 worker 模型，状态栏 footer 默认 `Gemini Helium (Low)`）以及 session-only `--settings '{"trustedWorkspaces":["<当前测试会话精确 workspace 路径>"]}'`（JSON 正确转义，当前目录按 `pwd -P`/等价方式解析，A1/A2/A3/B 各自按 cwd 动态取值，不信任父目录或其他目录）。该预信任**不改生产 `~/.gemini/antigravity-cli/settings.json`、不改生产 profile、不模拟按键/Enter/点击，也不绕过其他权限确认**。若预信任未生效而仍出现 workspace 信任弹窗（`Do you trust the contents of this project?` / `Yes, I trust this folder`），工具保留启动 pane 检测（大小写/换行健壮）并立即 fail-fast 中止当前与后续场景，将 `root_cause=agy_workspace_trust_prompt`、pane 片段（另附 `pane_snapshot.txt`）、session_id/name、workspace、选项与检测时间写入场景 `report.json`，随后仍执行完整清理（Archive→回读 `archived=true`→Kill→回读 `running=false`，并清理临时 debug profile、work_root/临时 wrapper、自建日志与临时目录并回读确认），最终以非零码退出，需由用户手动处理信任后重跑（`--footer` 默认 `Gemini Helium (Low)`，模型不同时仍可显式覆盖）。

agy 被测 worker 的任务提示由 `AgyAmInboxAdapter.build_task_prompt` 追加夹具运行约定：仅当本轮收到收件箱 Hook 提醒要求排空队列时才执行 receive，未收到提醒前不主动执行；必须原样使用裸命令 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json`，若默认沙箱阻止该命令，仅对该原样裸命令启用 `BypassSandbox: true` 后重试，不得搜索或改用绝对路径/其他等价路径，也不得触发额外权限确认（opencode/codex 任务提示不变）。根因：生产 agy 权限 allowlist 仅包含 `command(agent-manager-cli)`，裸命令在沙箱放行下命中 allowlist；绝对路径不在 allowlist 中会触发 agy Bash tool confirmation，使会话进入 `waiting` 并触发 agent-manager 原生兜底中断轮次。测试不代点确认，由夹具提示避免触发；该约定不要求或暗示自动确认 workspace trust 弹窗，也不修改生产 `settings.json`/插件/权限策略，上述 workspace trust 弹窗检测与 fail-fast 仍独立保留。

核心验收判据（工具断言、证据与结论均强制写入）：**长轮次 working 期间发送多条消息，必须在当前轮次结束（idle/finished）之前由 agent 主动通过 receive 收取并清空；即使轮次结束后最终收到了消息，只要未在轮次结束前收取，一律判 FAIL，严禁依赖 agent-manager 的轮次后原生投递兜底。**

## ROOT 轮询监督（文本 + 脚本）

`root_watch.py` 是可选辅助监督层，只读观察自建测试会话并写本地 JSONL 事件，帮助 ROOT 及时发现 `waiting` 且 `pending>0` 的状态；`strict_e2e.py` 仍是唯一判定权威，失败/通过结论只以 `strict_e2e.py` 的 `summary.json`、各场景 `report.json` 与退出码为准，监督脚本不参与判定。

### 文本运行手册

1. 确保被测代码已在隔离工作树验证，主工作树与既有未跟踪文件不被触碰。
2. 后台启动严格 E2E（例如 `agy-am-inbox`，`A×3/B/C`、`--task-steps 14`），将 stdout/stderr 写入本次运行独立的 `/tmp/opencode` 日志，并在命令结束时把退出码写入独立文件。
3. 运行期间并行启动 `root_watch.py`，使用本次自建测试会话名前缀（默认 `msg-e2e-`），事件目录会自动创建。
4. ROOT 定期读取事件流，重点看 `session_state` 与 `waiting_with_pending_pane`：若出现 `waiting` 且 `pending>0`，**先读 pane 留证**再判断。若为 workspace trust 弹窗（`Do you trust the contents of this project?` / `Yes, I trust this folder`），保持 `strict_e2e.py` 的 fail-fast，**不代点、不确认**，交用户处理；若仅为普通 Bash 工具授权确认，且属于本次自根测试会话与临时 workspace，则按 ROOT 规则核验精确会话、目录、命令与授权边界后由 ROOT 决定是否通过原生交互处理，并在证据中记录（新目录、越权扩权、敏感凭据或生产破坏性确认仍交用户，禁模拟审批/答复）。
5. 运行结束后核对 `summary.json`、各场景 `report.json`、`cleanup_ok`、临时目录/profile/session 清理与生产配置哈希前后一致。

### 并行命令示例

```bash
cd ~/projects/my-agents-config/tools/agent-message-e2e
RUN_DIR=/tmp/opencode/agent-message-e2e-agy
mkdir -p "$RUN_DIR"
RUN_LOG="$RUN_DIR/strict_e2e.stdout.log"
EVENTS="$RUN_DIR/root-watch-events.jsonl"
EXITCODE_FILE="$RUN_DIR/strict_e2e.exitcode"

(
  python3 -B strict_e2e.py --mechanism agy-am-inbox \
    --scenario A --scenario B --scenario C --a-repeat 3 --task-steps 14 \
    --output-dir "$RUN_DIR/evidence"
  echo $? >"$EXITCODE_FILE"
) >"$RUN_LOG" 2>&1 &

python3 -B root_watch.py --log "$RUN_LOG" --prefix msg-e2e- \
  --events "$EVENTS" --exitcode-file "$EXITCODE_FILE" \
  --interval 0.5 --max-seconds 1800 &

# 运行期可实时查看事件（只读）
tail -f "$EVENTS"
```

`root_watch.py` 参数：`--log` 仅记录到 `supervisor_start` 事件；`--prefix` 只匹配名称以此前缀开头且未 archived 的会话（默认 `msg-e2e-`，禁止空值以免匹配无关会话）；`--events` 为 JSONL 输出路径（父目录自动创建）；`--exitcode-file` 出现或超过 `--max-seconds` 后正常退出（退出码 0）；`--interval` 默认 0.5 秒；`--pane-throttle-seconds` 同一会话 waiting pane 抓取最小间隔默认 5 秒。事件类型：

- `supervisor_start`：记录 `log` 与 `prefix`。
- `session_state`：仅在某会话的 `status`/`running`/`pending` 变化时发出；`pending=null` 表示本次 `inbox-count` 读取失败（不崩溃、不重试风暴）。
- `waiting_with_pending_pane`：某会话 `status=="waiting"` 且 `pending>0` 时按会话节流抓取 `agent-manager read <sid>` 尾部（最近 2000 字符）写入 `pane_tail`，用于 ROOT 留证与人工判断。
- `supervisor_stop`：`reason` 为 `exitcode_file` 或 `max_seconds`。

监督脚本**严格只读**：只调用 `agent-manager snapshot --json`、`agent-manager-cli inbox-count <sid> --head --json`、`agent-manager read <sid>`，只写本地 `--events` JSONL；不发送按键/文本、不自动批准或确认任何弹窗、不调用 `receive` 或消费 inbox、不修改生产配置/插件/state.db、不触碰前缀之外或已归档会话；外部命令超时/非零/非法 JSON 均静默容错不崩溃。离线单测见 `test_root_watch.py`（标准库 `unittest`，通过注入替身读取函数，不创建真实会话/不触网/不写生产文件）：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B test_root_watch.py
```

## 配置

全部通过 CLI 参数配置，无配置文件；证据/日志中不写入凭据、`opencode.json`、`auth.json`、`.env` 等隐藏配置值。`--base-profile` 的变量只在进程内程序化读取用于复制，不打印。机制相关参数未显式传入时按 `--mechanism`（或 `--agent-tool` 自动选择）取默认值，显式参数始终覆盖默认值：

| 参数 | `opencode-am-inbox`（默认） | `codex-am-inbox` | `agy-am-inbox` |
|---|---|---|---|
| `--agent-tool` | `opencode` | `codex` | `antigravity`（`agy` 别名自动规范化） |
| `--base-profile` | `ds-auto-go` | 空（不复制 base env profile，仅建 debug env 临时 profile） | 同左 |
| `--debug-env` | `OPENCODE_AM_INBOX_DEBUG` | `CODEX_AM_INBOX_DEBUG` | `AGY_AM_INBOX_DEBUG` |
| `--debug-log` | `~/.local/state/agent-scheduler/opencode-am-inbox.log` | `~/.local/state/agent-scheduler/codex-am-inbox.log` | `~/.local/state/agent-scheduler/agy-am-inbox.log` |
| `--expected-debug-events` | `AFTER_APPEND,STEER_SENT` | `AFTER_REMIND\|BEFORE_DEFER` | `BEFORE_REMIND\|BEFORE_DEFER` |
| `--forbidden-debug-events` | `STEER_ERR` | `FAIL_OPEN_*` | `FAIL_OPEN_*` |
| `--empty-debug-event` | `EMPTY` | `EMPTY` | `EMPTY` |
| `--footer` | `Build · DeepSeek V4.1 Flash 1214 OpenCode Go · max` | `GPT-6-Luna low` | `Gemini Helium (Low)` |
| 场景 C 校验方式 | `opencode run --standalone` 探针 + OpenCode 插件日志 | hook 配置/脚本校验 + 直接非 AM hook 探针（不启动 Codex 会话） | plugin hooks 校验 + 直接非 AM hook 探针（不启动 agy 会话） |
| transcript 来源 | `opencode session export <agent_session_id>` | `$CODEX_HOME`/`~/.codex` rollout `rollout-*.jsonl`（回退 `thread_history_1.sqlite`） | `~/.gemini/antigravity-cli/brain/<agent_session_id>/.system_generated/logs/transcript_full.jsonl` |
| 启动信任 | 不适用 | 不适用 | 临时 work_root 下 `agy` PATH wrapper + session-only `--settings` 仅预信任当前测试会话精确 cwd（保留信任弹窗检测 fail-fast；不改生产 settings.json/profile） |

事件表达式规则：逗号分隔项之间为 AND；单项内 `|` 表示任一（例如 Codex 的 `AFTER_REMIND|BEFORE_DEFER` 表示需命中真实注入或 defer 事件之一）；尾部 `*` 为前缀通配（`FAIL_OPEN_*` 覆盖超时/非零退出/非法 JSON 等 fail-open 事件）。不得用不存在的日志或伪造事件替代。

| 参数 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `--scenario` | 可重复枚举 `A/B/C` | `A,B,C` | 执行场景；场景 A 必须连续 3 次独立 PASS |
| `--mechanism` | 字符串 | 按 `--agent-tool` 自动选择，默认 `opencode-am-inbox` | 机制名：`opencode-am-inbox` / `codex-am-inbox` / `agy-am-inbox` |
| `--base-profile` | 字符串 | 见机制默认值表 | 复制配置的 Agent Manager base profile；空字符串表示不使用 |
| `--debug-profile` | 字符串 | 自动生成 `agent-msg-e2e-<run_id>` | 临时 debug profile 名；已存在时拒绝覆盖 |
| `--debug-env` | 字符串 | 见机制默认值表 | 追加到临时 profile 的 debug 环境变量名 |
| `--debug-env-value` | 字符串 | `1` | debug 环境变量值 |
| `--debug-log` | 路径 | 见机制默认值表 | 机制 debug 日志路径（按运行记录偏移切片） |
| `--expected-debug-events` | 逗号分隔表达式 | 见机制默认值表 | 每次运行必须出现的 debug 事件/等效证据（支持 `\|` 任一与 `*` 前缀） |
| `--forbidden-debug-events` | 逗号分隔表达式 | 见机制默认值表 | 禁止出现的 debug 事件（支持 `*` 前缀） |
| `--empty-debug-event` | 字符串 | `EMPTY` | 队列清零后的 debug 事件码 |
| `--receive-regex` | 正则或空 | 空（使用内置 receive 识别） | 可选的 receive 命令识别正则 |
| `--task-steps` | 整数 | `14` | 只读任务步数，严格规则要求 12–18 |
| `--done-marker` | 字符串 | `E2E-A-DONE` | 场景 A 最终完成标记 |
| `--stop-marker` | 字符串 | `STOPPED_BY_DIRECTIVE` | 场景 B 提前终止输出标记 |
| `--a-repeat` | 整数 | `3` | 场景 A 复跑次数，严格规则要求 >=3 |
| `--footer` | 字符串 | 见机制默认值表 | 启动后等待的精确 footer（模型不同时显式覆盖） |
| `--output-dir` | 路径 | `/tmp/opencode/agent-message-e2e-evidence-<run_id>` | 证据输出目录 |
| `--work-root-base` | 路径 | `/tmp/opencode` | 隔离临时目录/工作区父目录 |
| `--footer-timeout` | 秒（浮点） | `90` | 等待 footer 上限 |
| `--task-start-timeout` | 秒（浮点） | `60` | 等待任务进入 `working` 且任务自身 `pending=0` 上限 |
| `--turn-start-timeout` | 秒（浮点） | `120` | 等待 transcript 出现至少 1 个已完成任务步骤（确认长轮次已实际开始）上限；超时 setup 失败、fail-fast、不发送 burst |
| `--run-timeout` | 秒（浮点） | `240` | 单次场景等待终态（OpenCode/Codex `finished`，agy `finished/idle`）上限 |
| `--probe-timeout` | 秒（浮点） | `5` | 单次 snapshot / inbox-count / metadata 命令上限 |
| `--send-timeout` | 秒（浮点） | `30` | 单次 `agent-manager send` 上限 |
| `--export-timeout` | 秒（浮点） | `30` | transcript export/list 上限 |
| `--c-timeout` | 秒（浮点） | `120` | 场景 C 探针上限 |
| `--sample-interval` | 秒（浮点） | `0.25` | snapshot + inbox-count 高频采样间隔（>=0.05） |
| `--cleanup-timeout` | 秒（浮点） | `20` | Archive/Kill/env 清理命令上限 |
| `--agent-tool` | 字符串 | 见机制默认值表 | `agent-manager spawn --tool`；`codex`/`agy` 可自动选择机制 |
| `--group` | 字符串 | `agent-scheduler` | `agent-manager spawn --group` |
| `--from-name` | 字符串或空 | 空 | 可选传给 `agent-manager send --from` |
| `--plugin-id` | 字符串 | 见机制默认值表 | OpenCode 场景 C 校验插件加载日志的标识 |
| `--plugin-log` | 路径 | `~/.local/share/opencode/log/opencode.log` | OpenCode 场景 C 校验插件加载日志路径 |
| `--codex-home` | 路径 | `$CODEX_HOME` 或 `~/.codex` | Codex hooks/rollout/thread_history 数据根 |
| `--agy-root` | 路径 | `~/.gemini/antigravity-cli` | agy 运行数据根（brain transcript） |
| `--hook-script` | 路径或空 | 空（从 hooks 配置发现） | 显式 hook 脚本路径（codex/agy 场景 C） |
| `--hook-config` | 路径或空 | 空（按机制默认路径） | 显式 `hooks.json` 路径（codex 默认 `$CODEX_HOME/hooks.json`，agy 默认 `~/.gemini/config/plugins/agy-am-inbox/hooks.json`） |
| `--opencode-bin` | 可执行名/路径 | `opencode` | OpenCode CLI |
| `--agent-manager-bin` | 可执行名/路径 | `agent-manager` | Agent Manager CLI |
| `--agent-manager-cli-bin` | 可执行名/路径 | `agent-manager-cli` | 用于 `inbox-count` 的 CLI |
| `--adapter-path` | Python 文件或空 | 空（内置适配器） | 替换适配器模块，暴露 `get_adapter(config)` |
| `--dry-run` | 开关 | `false` | 只校验并打印执行计划，不调用外部命令、不落盘 |
| `--self-test` | 开关 | `false` | 运行假数据/假 runner 自测后退出 |

## 用法 / API

### 场景流程与硬断言

- **场景 A**：连续 `--a-repeat`（默认 3）次独立临时目录/会话；12–18 步只读任务确认 `working` 且任务投递自身 `pending=0` 后，继续只读轮询 transcript 确认已出现至少 1 个已完成任务步骤（`kind=="task"` 且已完成/有完成时间，`--turn-start-timeout` 默认 120s；超时 setup 失败、fail-fast、不发送 burst；轮询不向会话发送任何控制指令），确认长轮次实际开始后一次连发 3 条 `E2E-MID-1/2/3`；硬断言机制日志含注入/steer/defer 等效事件（OpenCode：`AFTER_APPEND`/`STEER_SENT`，禁止 `STEER_ERR`；Codex：`AFTER_REMIND|BEFORE_DEFER`，禁止 `FAIL_OPEN_*`；agy：`BEFORE_REMIND|BEFORE_DEFER`，禁止 `FAIL_OPEN_*`）、`burst_after_turn_started`（burst_start 前至少完成 1 个任务步骤，记录 `task_steps_before_burst`）、立即采样 `pending=3/working`、任务中段 receive（`steps_before_first_receive > 0` 且小于总步数，记录 receive 前已执行步数/总步数）、发送至清空持续 `working` 无 idle/finished 兜底、`pending` 3→2→1→0 由 receive 完成、清零后继续剩余步骤并输出 `E2E-A-DONE` 且确认 3 条、清零后日志 `EMPTY` 且无多余提醒或重复 receive（允许至多一次确认 `EMPTY` 的 receive）。
- **场景 B**：同流程确认长轮次已实际开始（至少 1 个已完成任务步骤，同 A 的 `burst_after_turn_started` 与 `--turn-start-timeout` 等待）后发送 1 条停止控制令；硬断言机制日志等效事件、立即采样 `pending=1/working`、中段 receive（`steps_before_first_receive > 0`）收到 `E2E-STOP`、实际步数少于总步数、输出 `STOPPED_BY_DIRECTIVE`、`pending` 1→0、无 idle 兜底、清零后 `EMPTY` 且无重复 receive。
- **场景 C（OpenCode）**：移除 `AGENT_MANAGER_SESSION_ID`、`AGENT_MANAGER_CLI_CALLER_ID`，复制 base profile 变量到进程环境，设 `OPENCODE_AM_INBOX_CLI` 指向临时 fake CLI wrapper，运行 `opencode run --standalone --format default <最小提示>`；硬断言退出码 0、输出 `C-E2E-OK`、OpenCode 日志出现插件加载行、无插件错误、fake CLI marker 未创建（零 `inbox-count` 调用）、debug 日志无新增、无残留 standalone 进程。
- **场景 C（Codex/agy，hook-command）**：不启动真实 Codex/agy 会话；移除 `AGENT_MANAGER_SESSION_ID`、`AGENT_MANAGER_CLI_CALLER_ID`、`AM_SESSION_ID`，设对应 fake CLI 环境变量，校验已安装 hooks/plugin 配置与脚本存在，并按机制输入事件（Codex：`PreToolUse`/`PostToolUse`；agy：`PreInvocation`/`PreToolUse`/`Stop`）直接调用 hook 脚本模拟非 AM 调用；硬断言退出码 0、stdout 为空（零注入/零输出）、无错误、fake CLI marker 未创建、debug 日志无新增、无残留进程。
- **fail-fast 与自动清理**：任一场景 setup 失败（含 agy 找不到真实可执行文件、长轮次开始等待超时未确认任务步骤进度）、超时、启动阻塞（如预信任失效仍出现 agy 信任弹窗）或任意 FAIL 后立即跳出场景循环，不再 spawn `A2/A3/B/C` 等后续场景；`finally` 仍执行完整清理：每个自建测试会话严格 `archive` → snapshot 回读 `archived=true` → `kill` → snapshot 回读 `running=false`；删除临时 debug profile 并 `env list` 回读确认；仅删除运行前不存在的自建 debug 日志；清理隔离临时目录（含 agy 临时 wrapper；`cleanup.agy_wrapper` 记录删除前后回读）及归属该目录的残留进程；临时 wrapper/预信任不改动生产 settings.json/profile。最终 `cleanup_ok`、结构化失败（如 `root_cause`/`failure`）写入 `report.md` 与 `summary.json`；清理失败如实记录并判 FAIL，非零码退出，逐次结果互不覆盖。
- **证据输出**：`--output-dir` 下生成 `report.md`、`summary.json` 与每个场景目录 `A1/A2/A3/B/C` 的 `report.json`、`debug.log`、`debug_events.json`、`inbox_samples.json`、`transcript_summary.json`（仅保留脱敏后的必要字段，不保存完整原始 transcript；`metadata.transcript_source` 记录来源：`opencode_session_export` / `codex_rollout` / `codex_thread_history` / `agy_transcript_full_jsonl`）；启动阻塞时另附 `pane_snapshot.txt`。

### 适配其他机制（API）

内置适配器：`OpenCodeAmInboxAdapter`（默认）、`CodexAmInboxAdapter`、`AgyAmInboxAdapter`。自定义适配器需继承 `strict_e2e.Adapter`，并由 `--adapter-path` 指定的 Python 文件暴露 `get_adapter(config)`（或直接暴露 `Adapter` 类）：

```python
from strict_e2e import Adapter

class MyAdapter(Adapter):
    def parse_debug_line(self, line): ...          # 返回 DebugEvent 或 None
    def detect_startup_blocker(self, pane_text): ...  # 可选：启动 pane 阻塞检测（如 agy 信任弹窗），返回 None 或结构化失败 dict；只检测不代点
    def parse_inbox_payload(self, payload): ...    # 返回 {pending, head_id, head_blocked}
    def parse_receive_result(self, output_text): ...  # 返回 {claimed, empty, body, id, ...}
    def is_receive_call(self, tool_name, args=None, command=None): ...
    def normalize_transcript(self, export_data): ...  # 返回 ParsedTranscript
    def export_transcript(self, runner, sid, workspace): ...  # 可选：机制特有 transcript 读取
    def is_terminal_status(self, status): ...     # 可选：机制终态（agy 含 idle）
    def build_c_hook_probes(self, cfg, cwork, fake_cli): ...  # 可选：c_mode="hook-command" 的场景 C
    def build_task_prompt(self, steps, done_marker): ...
    def build_mid_message(self, index): ...
    def build_stop_message(self): ...
    def build_c_probe_prompt(self): ...

def get_adapter(config):
    return MyAdapter(config)
```

`config` 为工具解析后的配置对象（`task_steps`、`receive_regex`、`expected_debug_events` 等），`Adapter.apply_config` 会校验 `task_steps` 在 12–18 并保存配置。工具级参数（机制名、base profile、debug env/日志、预期事件、receive 正则、任务步数/标记、A 复跑次数、场景、输出目录）对所有适配器生效；仅需替换消息机制特有解析/识别方法时继承默认适配器并覆盖对应方法即可。Codex/agy 适配器分别按各自 hook 协议识别 shell 工具与 `CommandLine` 参数、解析 `inbox-count`/`receive` JSON，并从对应 CLI 的原始 transcript 提取步骤、receive 与最终回复证据。
