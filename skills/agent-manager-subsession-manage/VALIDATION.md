# agent-manager-subsession-manage 验证记录

日期：2026-12-06。环境：Linux、Agent Manager 0.50.0、systemd user、当前 Manager 未触碰。

## 单元测试

```sh
cd ~/projects/my-agents-config/skills/agent-manager-subsession-manage
python3 tests/test_subsession_manage.py
```

结果：**32 tests OK**。

覆盖：精确 session ID、`main`/`main-`/`self` 保护、主会话改名后仍按持久化 ID 保护、显式 `protect`/`unprotect`、Hermes 拒绝、远程 `host::id` 拒绝、antigravity/copilot 等非 Hermes 本机工具允许、`working` 拒绝、`starting` 需显式允许、dry-run、过期、重复请求、取消、每次最多 3 个、单实例锁、`agent_session_id` 变化拒绝、kill 后 archive、独立 archive（finished/dead、idle/running 需 --kill-if-running、批量、main/working 拒绝、已归档跳过）、空队列不调度、有 pending 时调度。

## 隔离集成测试

在 `/tmp` 下使用独立 `HOME`、`XDG_CONFIG_HOME`、`TMUX_TMPDIR`、私有 tmux socket 启动 Agent Manager，创建两个测试会话（不触碰当前 Manager）。

- worker 只收到其中一个 session 的请求。
- `run --once` 调用官方 `agent-manager kill <id> --json`。
- 结果：目标 session `dead`，另一个 session 仍 running，Manager tmux server 存活。
- 请求状态 `done` / `result=killed`。

## 一次性调度测试

使用真实 `systemd-run --user` 和临时 fake manager：

- 空队列：`arm` 返回 `armed=false`，没有 timer/service。
- 有 pending 且目标暂为 `working`：worker 延后，并自动排下一次 one-shot。
- 目标变成 `idle`：worker kill，队列清空，未再排下一次。
- 等待后 `systemctl --user list-units --all 'agent-manager-subsession-manage-*'` 为空，残留 timer/service 为 0。
- 另测真实 transient unit：`--on-active=2s` 完成后自动 collect，不留下常驻 timer。

## 未验证/边界

- 未在当前生产 Manager 上执行真实 kill；首次使用需 dry-run 和用户批准。
- “主 Agent 判断”不是硬保证；worker 只做状态、身份、主会话/self、Hermes 排除、远程拒绝和 `protected` 表保护。
- 不是内存监控或全量自动清理；不会自动添加 idle 会话。
- `starting` 的 `--allow-starting` 只用于确认卡死的启动，不能用于 `working`。
- 远程 Manager、Windows Agent Manager 不在本技能范围。
