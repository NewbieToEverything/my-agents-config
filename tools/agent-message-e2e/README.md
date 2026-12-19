# agent-message-e2e

`agent-message-e2e` 是用于严格隔离验证 Agent 消息/收件/提醒/推送机制的端到端测试工具，默认适配 OpenCode + Agent Manager + `opencode-am-inbox`，解决单测或 idle 后原生投递兜底误判 PASS 的问题。

## 快速开始

要求 Python 3（仅标准库，无第三方依赖）与已配置好的本机 `agent-manager` / `agent-manager-cli` / `opencode`。先做不触碰真实会话的自检与计划检查：

```bash
cd ~/projects/my-agents-config/tools/agent-message-e2e
python3 -m py_compile strict_e2e.py test_strict_e2e.py
python3 strict_e2e.py --help
python3 strict_e2e.py --dry-run
python3 test_strict_e2e.py
python3 strict_e2e.py --self-test
```

获得授权后执行真实严格 E2E（会创建临时 debug profile、隔离临时目录与受管 OpenCode 会话，并自动清理）：

```bash
python3 strict_e2e.py --scenario A --scenario B --scenario C \
  --base-profile ds-auto-go --a-repeat 3 --task-steps 14 \
  --output-dir /tmp/opencode/agent-message-e2e-evidence
```

核心验收判据（工具断言、证据与结论均强制写入）：**长轮次 working 期间发送多条消息，必须在当前轮次结束（idle/finished）之前由 agent 主动通过 receive 收取并清空；即使轮次结束后最终收到了消息，只要未在轮次结束前收取，一律判 FAIL，严禁依赖 agent-manager 的轮次后原生投递兜底。**

## 配置

全部通过 CLI 参数配置，无配置文件；证据/日志中不写入凭据、`opencode.json`、`auth.json`、`.env` 等隐藏配置值。`--base-profile` 的变量只在进程内程序化读取用于复制，不打印。

| 参数 | 类型 | 默认值 | 含义 |
|---|---|---|---|
| `--scenario` | 可重复枚举 `A/B/C` | `A,B,C` | 执行场景；场景 A 必须连续 3 次独立 PASS |
| `--mechanism` | 字符串 | `opencode-am-inbox` | 机制名（记录/适配器标识） |
| `--base-profile` | 字符串 | `ds-auto-go` | 复制配置的 Agent Manager base profile |
| `--debug-profile` | 字符串 | 自动生成 `agent-msg-e2e-<run_id>` | 临时 debug profile 名；已存在时拒绝覆盖 |
| `--debug-env` | 字符串 | `OPENCODE_AM_INBOX_DEBUG` | 追加到临时 profile 的 debug 环境变量名 |
| `--debug-env-value` | 字符串 | `1` | debug 环境变量值 |
| `--debug-log` | 路径 | `~/.local/state/agent-scheduler/opencode-am-inbox.log` | 机制 debug 日志路径（按运行记录偏移切片） |
| `--expected-debug-events` | 逗号分隔字符串 | `AFTER_APPEND,STEER_SENT` | 每次运行必须出现的 debug 事件码 |
| `--forbidden-debug-events` | 逗号分隔字符串 | `STEER_ERR` | 禁止出现的 debug 事件码 |
| `--empty-debug-event` | 字符串 | `EMPTY` | 队列清零后的 debug 事件码 |
| `--receive-regex` | 正则或空 | 空（使用内置 receive 识别） | 可选的 receive 命令识别正则 |
| `--task-steps` | 整数 | `14` | 只读任务步数，严格规则要求 12–18 |
| `--done-marker` | 字符串 | `E2E-A-DONE` | 场景 A 最终完成标记 |
| `--stop-marker` | 字符串 | `STOPPED_BY_DIRECTIVE` | 场景 B 提前终止输出标记 |
| `--a-repeat` | 整数 | `3` | 场景 A 复跑次数，严格规则要求 >=3 |
| `--footer` | 字符串 | `Build · DeepSeek V4.1 Flash 1214 OpenCode Go · max` | 启动后等待的精确 footer |
| `--output-dir` | 路径 | `/tmp/opencode/agent-message-e2e-evidence-<run_id>` | 证据输出目录 |
| `--work-root-base` | 路径 | `/tmp/opencode` | 隔离临时目录/工作区父目录 |
| `--footer-timeout` | 秒（浮点） | `90` | 等待 footer 上限 |
| `--task-start-timeout` | 秒（浮点） | `60` | 等待任务进入 `working` 且任务自身 `pending=0` 上限 |
| `--run-timeout` | 秒（浮点） | `240` | 单次场景等待 `finished` 上限 |
| `--probe-timeout` | 秒（浮点） | `5` | 单次 snapshot / inbox-count / metadata 命令上限 |
| `--send-timeout` | 秒（浮点） | `30` | 单次 `agent-manager send` 上限 |
| `--export-timeout` | 秒（浮点） | `30` | transcript export/list 上限 |
| `--c-timeout` | 秒（浮点） | `120` | 场景 C standalone 探针上限 |
| `--sample-interval` | 秒（浮点） | `0.25` | snapshot + inbox-count 高频采样间隔（>=0.05） |
| `--cleanup-timeout` | 秒（浮点） | `20` | Archive/Kill/env 清理命令上限 |
| `--agent-tool` | 字符串 | `opencode` | `agent-manager spawn --tool` |
| `--group` | 字符串 | `agent-scheduler` | `agent-manager spawn --group` |
| `--from-name` | 字符串或空 | 空 | 可选传给 `agent-manager send --from` |
| `--plugin-id` | 字符串 | `opencode-am-inbox` | 场景 C 校验 OpenCode 日志插件加载的标识 |
| `--plugin-log` | 路径 | `~/.local/share/opencode/log/opencode.log` | 场景 C 校验插件加载日志路径 |
| `--opencode-bin` | 可执行名/路径 | `opencode` | OpenCode CLI |
| `--agent-manager-bin` | 可执行名/路径 | `agent-manager` | Agent Manager CLI |
| `--agent-manager-cli-bin` | 可执行名/路径 | `agent-manager-cli` | 用于 `inbox-count` 的 CLI |
| `--adapter-path` | Python 文件或空 | 空（内置适配器） | 替换适配器模块，暴露 `get_adapter(config)` |
| `--dry-run` | 开关 | `false` | 只校验并打印执行计划，不调用外部命令、不落盘 |
| `--self-test` | 开关 | `false` | 运行假数据/假 runner 自测后退出 |

## 用法 / API

### 场景流程与硬断言

- **场景 A**：连续 `--a-repeat`（默认 3）次独立临时目录/会话；12–18 步只读任务确认 `working` 且任务投递自身 `pending=0` 后一次连发 3 条 `E2E-MID-1/2/3`；硬断言 `AFTER_APPEND`/`STEER_SENT`（记录 `BEFORE_DEFER`、禁止 `STEER_ERR`）、立即采样 `pending=3/working`、任务中段 receive（记录已执行步数/总步数）、发送至清空持续 `working` 无 idle/finished 兜底、`pending` 3→2→1→0 由 receive 完成、清零后继续剩余步骤并输出 `E2E-A-DONE` 且确认 3 条、清零后日志 `EMPTY` 且无多余提醒或重复 receive（允许至多一次确认 `EMPTY` 的 receive）。
- **场景 B**：同流程发送 1 条停止控制令；硬断言日志、立即采样 `pending=1/working`、中段 receive 收到 `E2E-STOP`、实际步数少于总步数、输出 `STOPPED_BY_DIRECTIVE`、`pending` 1→0、无 idle 兜底、清零后 `EMPTY` 且无重复 receive。
- **场景 C**：移除 `AGENT_MANAGER_SESSION_ID`、`AGENT_MANAGER_CLI_CALLER_ID`，复制 base profile 变量到进程环境，设 `OPENCODE_AM_INBOX_CLI` 指向临时 fake CLI wrapper，运行 `opencode run --standalone --format default <最小提示>`；硬断言退出码 0、输出 `C-E2E-OK`、OpenCode 日志出现插件加载行、无插件错误、fake CLI marker 未创建（零 `inbox-count` 调用）、debug 日志无新增、无残留 standalone 进程。
- **自动清理**：每个测试会话严格 `archive` → snapshot 回读 `archived=true` → `kill` → snapshot 回读 `running=false`；删除临时 debug profile 并 `env list` 回读确认；仅删除运行前不存在的自建 debug 日志；清理隔离临时目录及归属该目录的残留进程。任何失败都会记录证据并以非零码退出，逐次结果互不覆盖。
- **证据输出**：`--output-dir` 下生成 `report.md`、`summary.json` 与每个场景目录 `A1/A2/A3/B/C` 的 `report.json`、`debug.log`、`debug_events.json`、`inbox_samples.json`、`transcript_summary.json`（仅保留脱敏后的必要字段，不保存完整原始 transcript）。

### 适配其他机制（API）

自定义适配器需继承 `strict_e2e.Adapter`，并由 `--adapter-path` 指定的 Python 文件暴露 `get_adapter(config)`（或直接暴露 `Adapter` 类）：

```python
from strict_e2e import Adapter

class MyAdapter(Adapter):
    def parse_debug_line(self, line): ...          # 返回 DebugEvent 或 None
    def parse_inbox_payload(self, payload): ...    # 返回 {pending, head_id, head_blocked}
    def parse_receive_result(self, output_text): ...  # 返回 {claimed, empty, body, id, ...}
    def is_receive_call(self, tool_name, args=None, command=None): ...
    def normalize_transcript(self, export_data): ...  # 返回 ParsedTranscript
    def build_task_prompt(self, steps, done_marker): ...
    def build_mid_message(self, index): ...
    def build_stop_message(self): ...
    def build_c_probe_prompt(self): ...

def get_adapter(config):
    return MyAdapter(config)
```

`config` 为工具解析后的配置对象（`task_steps`、`receive_regex`、`expected_debug_events` 等），`Adapter.apply_config` 会校验 `task_steps` 在 12–18 并保存配置。工具级参数（机制名、base profile、debug env/日志、预期事件、receive 正则、任务步数/标记、A 复跑次数、场景、输出目录）对所有适配器生效；仅需替换消息机制特有解析/识别方法时继承默认适配器并覆盖对应方法即可。
