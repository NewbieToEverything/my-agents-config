---
name: clipbridge-runtime-gc
description: 在 ClipBridge 部署新版本后或发现旧版/孤儿进程时，按人类可读的会话名（Agent Manager 会话名、外层 tmux 会话名）自动识别并安全清理孤儿 `clipbridge-pty-wrap` 与旧版 `mcp_stdio.py`，自动对空闲旧 MCP 会话执行 `kill + revive` 升级，并对绑定活跃 SSH 或活跃本机终端的旧版 `clipbridge-pty-wrap` 及受保护会话给出清晰名称与操作建议。
---

# ClipBridge 运行态清理与旧会话轮换（`clipbridge-runtime-gc`）

本 Skill 用于在 ClipBridge 更新部署后或需要清理残留进程时，**把底层 PID 全部翻译成清晰的会话名称与状态**，安全执行清理与 `kill + revive` 轮换，不盲杀、不误断 SSH、不误关本机终端、不打断正在工作的会话。

## 适用时机

- Debian Core 完成新版本部署后，收尾旧版 `mcp_stdio.py` 会话与历史 `clipbridge-pty-wrap`；
- 排查 `ACTIVE_PROVENANCE_HOLD` 或发现旧进程、孤儿进程残留；
- 用户要求“清一下 ClipBridge 旧进程 / 孤儿进程 / 刷新旧 MCP 会话”。

## 核心安全红线

1. **绝不向用户只报裸 PID**：汇报与询问必须给出 **AM 会话名 / 分组 / 状态** 或 **外层 tmux 会话名 / 窗口名**。
2. **绝不静默杀死绑定活跃 SSH（`ssh_bound=true`）或活跃本机终端（`ssh_bound=false` 且 `ppid>1`）的 `clipbridge-pty-wrap`**，避免断开用户 SSH 连接或关闭终端。
3. **绝不自动中断**正在工作的会话（`working`）或受保护会话（当前调用会话、`main` / `main-*`、`hermes`、ROOT）。
4. **绝不使用 `pkill`/模糊杀进程**，绝不直接读写 Agent Manager SQLite；所有 AM 操作必须经 `agent-manager` 原生 CLI 执行。
5. 所有 Python 调用必须使用 `PYTHONDONTWRITEBYTECODE=1 python3 -B`。

## 标准执行步骤

设 `$SCRIPT` 为本 Skill 目录下的 `scripts/clipbridge_runtime_gc.py`（若已同步至仓库则为 `~/projects/clipbridge/tools/clipbridge_runtime_gc.py`）。

### 第 1 步：只读全机扫描（翻译为会话名）

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B "$SCRIPT" status
```

需要机器解析时加 `--json`。查看结果中的分类：
- `orphan_pty_wrap` / `orphan_or_dead_mcp`：已断连孤儿（`ppid=1`）或已归档/死亡会话的残留 MCP → 可直接自动清理；
- `outdated_idle_mcp`：空闲且非受保护的旧版 MCP 会话 → 可自动 `kill + revive` 刷新到当前生产版本；
- `outdated_busy_or_protected_mcp`：正在运行或受保护的旧版 MCP 会话 → 跳过，按会话名汇报；
- `outdated_ssh_pty_wrap`：仍绑定活跃 SSH（`ssh_bound=true`）或活跃本机终端（`ssh_bound=false` 且 `ppid>1`，直接杀会关闭终端，先 detach tmux 再关闭旧窗口/重开终端切新版）的旧版 `pty-wrap` → 跳过，按外层 tmux 会话名与窗口名汇报。

### 第 2 步：预演核对（Dry-Run）

执行实际动作前，先运行一次 `--dry-run` 核对将要操作的会话名清单：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B "$SCRIPT" clean --dry-run --revive-idle-mcp
```

确认清单中不含受保护会话、不含 `working` 会话、不含绑定活跃 SSH（`ssh_bound=true`）或活跃本机终端（`ssh_bound=false` 且 `ppid>1`）的旧版 `pty-wrap`。

### 第 3 步：执行安全清理与空闲旧 MCP 自动轮换

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B "$SCRIPT" clean --revive-idle-mcp --json
```

脚本会严格按以下顺序执行：
1. 核对 `(pid, starttime_ticks, ppid==1)` 后温和回收孤儿与死会话残留；
2. 对每个空闲旧版 MCP 会话执行 `snapshot 复核 → agent-manager kill → 回读 running=false → agent-manager revive → 回读 running=true`；单会话失败即停止该会话并记录原因，不影响其余会话。

### 第 4 步：收尾回读与人读汇报

再次运行只读扫描确认终态：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B "$SCRIPT" status
```

向用户汇报简洁结果表（必须用**会话名**，不堆砌裸 PID）：
1. **已自动清理**：孤儿包装器与已死/已归档 MCP 清理计数；
2. **已自动升级（kill + revive）**：已成功切到当前版本的 AM 会话名列表；
3. **保留未动（需你决定）**：
   - 正在运行或受保护的旧版 MCP 会话名（若用户确认某会话空闲后可轮换，运行 `clean --revive-session "<会话名>"`）；
   - 绑定活跃 SSH 或活跃本机终端的旧版 `pty-wrap` 所属 **外层 tmux 会话名 / 窗口名**（对应切换建议：重连 SSH 终端；或先 detach tmux 再关闭旧窗口/重开终端。如果确认该外层会话不再使用，告诉我会话名，我可以执行 `clean --drop-tmux-session "<tmux会话名>"` 安全关掉它）。
