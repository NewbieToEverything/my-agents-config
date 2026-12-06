---
name: agent-manager-subsession-manage
description: 管理本机 Agent Manager 子会话（Hermes 除外）：按精确 session 终止或归档已完成的子会话，保护主会话/working/self，计划收尾可直接归档；一次性 worker 队列清空后自动停止调度。
---

# 会话清理

用于用户明确要求清理、终止或回收**本机** Agent Manager 子会话时。Hermes 会话不在本技能范围；远程 Manager、Windows Manager 和 `host::id` 也不处理。目标是杀掉单个会话进程，释放内存和可用实例，不杀 tmux server、不按进程名匹配、不影响正在工作的会话。

## 不可违反

- 只处理本机 session；`tool=hermes` 直接拒绝，`host::id` 或带 `host` 字段的远程会话直接拒绝。
- 只用精确的 `session_id`；worker 还会核对请求里保存的 `agent_session_id`，变化就拒绝。
- 永不处理 `group=main`、名称以 `main`/`main-` 开头的会话，或 `self=true` 的当前会话。
- 自动发现的主会话 ID 会写入 `protected` 表；即使之后改名，仍按 ID 保护。主会话改名前应显式执行 `protect`。
- `status=working` 永不自动终止；`status=starting` 只有请求显式带 `--allow-starting`（用于确认卡死的启动）才允许。
- 只调用官方 `agent-manager kill <id>`。禁止 `ps | awk | kill`、`pkill`、`killall`、`tmux kill-server`，也不要直接杀 tmux server 或 wrapper。
- 默认先 `run --once --dry-run`，确认目标和状态后再实际执行。
- 一次最多处理 3 个；请求默认 15 分钟过期；失败按退避重试，6 次后标 failed。worker 有单实例锁。
- `kill` 保留会话行供 revive；从活动列表移除应使用独立的 `archive` 动作（官方 `agent-manager archive <id>`），不要默认把 kill 和 archive 绑定，也不要用 kill 代替归档。
- `archive` 只接受 `finished`/`dead` 且非主会话/非 self/非 Hermes/非远程的精确 session；不 kill、不处理 working/starting、不归档无关会话。

## 状态与命令（唯一维护入口）

所有 Agent Manager 子会话操作先读状态：

```sh
agent-manager sessions --json
```

| 状态 | kill | archive | 说明 |
|---|---|---|---|
| `finished` / `dead` | 可省略 | 允许；running 时需 `--kill-if-running` | 计划收尾默认走 kill+archive；不先 kill 只适用于已停止进程 |
| `idle` | 允许（需用户明确同意） | 需 `--kill-if-running` | 进程可能仍存活；先官方 kill 再 archive |
| `working` / `starting` / `waiting` | 拒绝 | 拒绝 | 不打断活动任务；`starting` 只有卡死时可用 kill 的 `--allow-starting` |
| `main` / `main-*` / `self` | 拒绝 | 拒绝 | 主会话永远保留 |
| Hermes / 远程 `host::id` | 拒绝 | 拒绝 | 不在本 skill 范围 |
| `protected` 表中 | 拒绝 | 拒绝 | 显式保护优先 |

计划收尾归档（除主会话外的本轮子会话）：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" archive \
  --session <child-id-1> --session <child-id-2> --kill-if-running
```

- `finished`/`dead` 且进程已停止：直接 `agent-manager archive <id>`。
- `finished`/`dead` 但进程仍 running，或 `idle`：先官方 `agent-manager kill <id>`，复核已停止后再 `agent-manager archive <id>`。
- `working`/`starting`/`waiting` 即使带 flag 也拒绝；不会把活动任务强制结束。
- 归档后恢复由用户显式执行 `agent-manager archive <id> --restore`。

需要释放内存但仍保留会话时，才走终止队列：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" add --session <id> --reason "..."
python3 "$SKILL/subsession_manage.py" --db "$DB" run --once --dry-run
python3 "$SKILL/subsession_manage.py" --db "$DB" arm --delay 10 --interval 30 --retry-delay 60
```

具体保护/一次性调度细节见下文；项目/AGENTS 只规定“何时终止或归档”，命令以本节为准。

## 流程

技能目录：

```sh
SKILL="$HOME/projects/my-agents-config/skills/agent-manager-subsession-manage"
DB="$HOME/.local/state/agent-manager/agent-manager-subsession-manage/requests.db"
```

1. 查看当前会话：`agent-manager sessions --json`。只挑用户明确同意的对象，记录 `id`、`name`、`status`、`running`、`agent_session_id`、`group`。
2. 添加请求：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" add \
  --session <session-id> --reason "用户同意清理" --requested-by main-opencode
```

卡在 `starting` 且已确认无用时，才加 `--allow-starting`。不要在 `working` 时添加。

3. 查看并演练：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" list --json
python3 "$SKILL/subsession_manage.py" --db "$DB" run --once --dry-run
```

4. 启动一次性后台调度：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" arm \
  --delay 10 --interval 30 --retry-delay 60
```

`arm` 通过 `systemd-run --user` 创建一个一次性的 transient timer。worker 只在还有待处理请求时再排下一次；队列清空后不再排任何 timer 或 service。没有常驻 cron，也没有 `while true`。

5. 查看结果：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" list --json
systemctl --user list-units --all 'agent-manager-subsession-manage-*'
```

队列为空时上面应没有单元残留。日志在数据库同目录的 `subsession.log`，只记录请求、动作和结果，不记录 prompt 或屏幕内容。

取消请求：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" cancel --session <session-id>
```

主会话改名前，先显式保护它的 ID（自动发现的主会话 ID 也会持久化）：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" protect \
  --session <main-session-id> --reason main
```

取消保护：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" unprotect --session <session-id>
```

## 计划收尾归档

每个完整计划/追加轮次验收后，除主会话外处理本轮所有子会话。先用 `agent-manager sessions --json` 确认状态和 ID，再显式列出：

```sh
python3 "$SKILL/subsession_manage.py" --db "$DB" archive \
  --session <child-id-1> --session <child-id-2> --kill-if-running
```

- `finished`/`dead` 且已停止：直接 archive；`finished`/`dead` 仍 running 或 `idle`：先官方 kill，复核停止后再 archive。
- `working`/`starting`/`waiting` 即使带 flag 也拒绝，保持原状。
- 永不归档 main/main-*/self、Hermes、远程 `host::id`、显式 `protected` 会话，也不归档不属于本计划的会话。
- 归档后会话仍可由 Agent Manager `archive --restore` 恢复；返回值逐项列出 ok/error。不要用 `pkill`、按名称匹配或直接操作 Manager 状态库。

## 调度语义

- `arm` 只排一次；worker 处理完一批后，如果 `pending>0`，再排下一次；`pending=0` 立即退出。
- 请求过期或状态变成 `working` 时不会被强杀；`working` 会延后重试，直到过期或达到失败上限。
- `systemd-run` 不可用时只允许手动 `run --once`。不要用 `while true`、用户 crontab 或永久 timer 替代。
- 这是单机 Agent Manager 工具；不要把它扩展到远程 Manager 或 ClipBridge 设备，除非另做隔离和授权。

## 测试

```sh
cd "$SKILL"
python3 tests/test_subsession_manage.py
```

测试覆盖：精确 ID、main/working/starting 保护、dry-run、过期、重复请求、取消、每次上限、单实例锁、identity 变化、kill 后 archive、只在有 pending 时调度。

隔离集成验证（可选，需已有 `agent-manager` 二进制）：

- 在 `/tmp` 启动独立 `HOME`/`XDG_CONFIG_HOME`/`TMUX_TMPDIR` 的 Manager，创建两个测试会话。
- 只标记其中一个，worker 只终止该会话；另一个会话和 Manager tmux server 存活。
- 已实测：官方 `kill` 只终止目标进程，不杀 server。

## 边界

- 这是“主 Agent 判断 + 精确执行”的工具，不自动扫描所有 idle 会话，也不替用户决定。不要因为“看起来空闲”就批量添加。
- 生产 Manager 的首次使用应先 dry-run；需要用户明确同意后才能真正 kill。
- 它不是内存监控器；如果会话数量持续增长，还要从 Agent Manager 实例上限、会话创建策略和硬隔离层解决。
