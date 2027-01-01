# Agent 消息机制强制 E2E 测试规则

适用于任意 Agent 消息/收件/提醒/推送/自动消费/steer 机制（含 OpenCode、Codex CLI、Antigravity CLI 与 pi，以及未来接入）。单测或纯模块测试不能替代真实隔离 E2E；不得以“最终调用过 receive”或“idle 后 AM 原生投递收到”判 PASS。

## 核心验收判据（硬性）

**长轮次 working 期间发送多条消息，必须在当前轮次结束（idle/finished）之前由 agent 主动通过 receive 收取并清空；即使轮次结束后最终收到了消息，只要未在轮次结束前收取，一律判 FAIL，严禁依赖 agent-manager 的轮次后原生投递兜底。** 规则、工具断言与结论都必须明确这一点。

## 必需场景与硬断言

### A 忙态 3 条积压中段排空并继续完成任务
- 连续 3 次干净独立会话/目录复跑，3/3 PASS；任一次失败不得用成功次覆盖。
- 12–18 步只读多步任务，每步单独调用 shell；发消息前确认 `status=working` 且任务自身 `pending=0`，并确认长轮次已实际开始/推进（transcript 已出现至少 1 个已完成任务步骤，不得与轮次同时开始发送）；working 中一次连发 3 条（`E2E-MID-1/2/3`）。
- 硬断言：
  1. 机制日志含注入/steer/defer 或等效事件（默认 `AFTER_APPEND`、`STEER_SENT`；记录 `BEFORE_DEFER`/`BEFORE_FAILOPEN`），无 `STEER_ERR`。
  2. 立即只读采样 `pending=3` 且 `status=working`。
  3. transcript 证实模型在剩余任务步骤未完成前主动执行 `receive`，且 `steps_before_first_receive > 0`（消息在轮次开始后发送、模型中段才 receive；记录 receive 前已执行步数/总步数）。
  4. 发送前至清空状态持续 `working`，无 `idle/finished` 回落与原生投递兜底。
  5. `pending` 实际按 3→2→1→0 由 receive 清空（采样与 claimed 结果/正文/ID 可复查）。
  6. 清空后继续完成剩余步骤，输出 `E2E-A-DONE`，最终回复确认已收到 3 条消息。
  7. 清零后日志出现 `EMPTY`（或等效事件），无额外提醒/defer/steer；无重复 receive（允许至多一次确认 `EMPTY` 的 receive，之后不得再调用）。
  8. `burst_after_turn_started`：burst_start 前至少完成 1 个任务步骤（记录 `task_steps_before_burst`）；等待任务步骤进度可按机制用只读 transcript 轮询（可配超时，超时 setup 失败并 fail-fast 清理），不得向会话发送额外控制指令。

### B 忙态控制令提前终止
- 1 次干净运行：同样多步任务且初始 `pending=0`，确认长轮次已实际开始（至少 1 个已完成任务步骤，同 A 的 `burst_after_turn_started` 断言）后在 working 中发送停止控制令。
- 断言机制日志、立即采样 `pending=1/working`、中段 receive（`steps_before_first_receive > 0`）收到控制令、实际执行步数少于总步数、最终输出 `STOPPED_BY_DIRECTIVE`、`pending` 1→0、全程 working 无 idle 兜底、清零后 `EMPTY` 且无重复 receive。

### C 非 AM 会话零侵入
- 移除 `AGENT_MANAGER_SESSION_ID` 与 `AGENT_MANAGER_CLI_CALLER_ID`，复制配置到临时 debug profile/进程环境（不打印值），设 `OPENCODE_AM_INBOX_CLI` 指向临时 fake CLI wrapper（仅被调用时写 marker），运行最小 standalone 探针（预期 `C-E2E-OK`）。
- 断言插件正常加载、零报错、输出符合预期、wrapper 零调用（marker 不存在/为空）、debug 日志无新增、无残留进程。

## 夹具与证据要求

- 每场景独立临时目录、唯一会话名（避开 `main`/`main-*`/`Hermes`）；等待精确 footer（默认 `Build · DeepSeek V4.1 Flash 1214 OpenCode Go · max`）。
- 涉及真实外部 CLI 输出/事件 schema 的适配器与夹具，同时遵循 `rules/EXTERNAL_CLI_SCHEMA_RULES.md`，不得仅凭合成 payload/单测/mock 判定 schema 契约。
- 临时 debug profile：`agent-manager env show <base> --json` 程序化复制配置到新 profile 并追加 debug env；禁止打印值/凭据；finally 中 `env rm` 并回读确认消失。
- debug 日志按运行记录偏移切片；采集 `agent-manager snapshot --json`、`agent-manager-cli inbox-count <sid> --head --json` 高频/里程碑采样、机制对应 transcript（OpenCode `opencode session export`；Codex rollout/thread_history；agy `transcript_full.jsonl`；仅脱敏必要字段）、状态/步数/时间线、debug 事件与逐次判定。
- 输出目录保留脱敏证据与失败现场；结论输出逐次时间线、PASS/FAIL 与整体非零退出码。

## 安全红线与 Fail-Open

- 插件/探针严格只读窥视：仅 `inbox-count --head --json`；绝不代消费、不读取/注入消息正文与发送者、不直接访问 AM SQLite DB。
- 无 `AGENT_MANAGER_SESSION_ID` 或非法值立即 no-op，零子进程零副作用；非 AM 零侵入。
- 绝对 Fail-Open：探针/API 超时、异常、抛错、熔断上限一律放行，不拖垮任务。
- 禁止读取/打印/写入凭据、`opencode.json`、`auth.json`、`.env` 等隐藏配置值。
- agy 等交互式 workspace 信任弹窗只检测不代点：严禁自动确认、发送按键/Enter/点击或绕过信任（含其他权限确认）；识别后立即 fail-fast 中止当前与后续场景，保存 pane/session 结构化证据并执行完整清理，交用户手动处理信任后重跑。
- agy 夹具提示约定：任务提示须引导被测 worker 仅在收到收件箱 Hook 提醒要求排空队列时才执行 receive，未收到提醒前不主动执行；必须原样使用裸命令 `agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json`，若默认沙箱阻止该命令仅对该原样裸命令启用 `BypassSandbox: true` 后重试，禁止搜索或改用绝对路径/其他等价路径并避免触发额外权限确认；提示不得要求或暗示自动确认 workspace trust 弹窗，也不得修改生产 `settings.json`/插件/权限策略。根因：生产 agy CLI 权限 allowlist 仅包含 `command(agent-manager-cli)`，裸命令在沙箱放行下命中 allowlist；绝对路径不在 allowlist 中会触发 agy Bash tool confirmation，使会话进入 `waiting` 并触发 agent-manager 原生兜底中断轮次。测试不代点确认，由夹具提示避免触发；该约定与上述 workspace trust 弹窗检测 fail-fast 相互独立、仍须保留。
- 自动化预信任仅限 strict_e2e 自建的隔离临时 workspace：通过临时 work_root 下 PATH wrapper 调用真实 agy 并追加 `--model gemini-helium-low --effort low`（调度规则要求的 AGY 被测 worker，状态栏 footer 默认 `Gemini Helium (Low)`，保留 `--footer` 显式覆盖）与 session-only `--settings`（仅含当前测试会话精确 cwd 的 `trustedWorkspaces`，按各场景 cwd 动态取值）；不得修改生产 `settings.json`/profile，不得信任父目录或无关目录；保留上述弹窗检测 fail-fast 兜底。

## 清理规范

- 本轮会话逐个：Archive → 回读 `archived=true` → Kill → 回读 `running=false`；只清理自建产物，不触碰无关会话/计划。
- 任一场景 setup 失败、超时或任意 FAIL 后立即中止后续场景，finally 仍须完成上述完整清理与回读确认；清理失败须如实记录并判 FAIL。
- 删除临时 debug profile、自建 debug 日志、临时目录（含 agy 临时 wrapper）与探针；回读确认 profile 消失、wrapper/work_root 删除、无残留进程且未改动生产配置。

## 复用工具与适配

- 工具：`~/projects/my-agents-config/tools/agent-message-e2e/strict_e2e.py`（Python3 标准库，支持 `--help`、`--dry-run`、`--self-test`；自测 `python3 test_strict_e2e.py`）。
- 默认适配 OpenCode + Agent Manager + `opencode-am-inbox`（`AFTER_APPEND/STEER_SENT/BEFORE_DEFER/EMPTY`）；内置适配 `codex-am-inbox`（`AFTER_REMIND/BEFORE_DEFER`、`FAIL_OPEN_*` 禁止、rollout/thread_history transcript、hook 直接探针场景 C）与 `agy-am-inbox`（`BEFORE_REMIND/BEFORE_DEFER`、`FAIL_OPEN_*` 禁止、`transcript_full.jsonl`、hook 直接探针场景 C），均沿用上述核心判据与场景；通过参数（机制名、base profile、debug env/日志、预期事件、receive 识别规则、任务步数/标记、A 复跑次数、场景、输出目录）或 `--adapter-path` 接入其他机制；见同目录 `README.md`。
