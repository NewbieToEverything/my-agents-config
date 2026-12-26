#!/usr/bin/env python3
"""Human-readable ClipBridge runtime cleanup & session-based MCP rotation tool.

Translates outdated/orphan `clipbridge-pty-wrap` and `mcp_stdio.py` processes
into readable Agent Manager / tmux session names and performs safe, bounded
remediation:
  1. Auto-reap unowned `ppid=1` orphan `clipbridge-pty-wrap` trees and dead /
     archived / `ppid=1` stale `mcp_stdio.py` processes.
  2. Rotate idle, non-protected AM sessions running outdated MCP via native
     `agent-manager` CLI (`snapshot -> kill -> readback -> revive -> readback`).
  3. Never silently kill an `ssh_bound=true` outdated `clipbridge-pty-wrap`
     (which would drop an active SSH connection); instead report its outer
     tmux session/window name and support explicit `--drop-tmux-session <name>`.

Python 3 standard library only. Never reads terminal contents, credentials,
or full environment variables; never touches AM SQLite directly.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from typing import Any

sys.dont_write_bytecode = True

TMUX_BIN = "/usr/bin/tmux"
MAX_PROC_DEPTH = 64
MAX_CMDLINE_BYTES = 8192
MAX_FDS = 256
SAFE_IDLE_STATUSES = frozenset({"idle", "finished"})
DEAD_STATUSES = frozenset({"dead", "stopped", "exited"})
SSHD_COMMS = frozenset({"sshd", "sshd-session", "sshd-auth"})


@dataclass
class ProcRecord:
    pid: int
    ppid: int
    pgrp: int
    session: int
    tty_nr: int
    state: str
    comm: str
    starttime_ticks: int
    argv: tuple[str, ...] = ()
    cwd: str | None = None


@dataclass
class RuntimeItem:
    kind: str  # "mcp_stdio" | "pty_wrap"
    pid: int
    ppid: int
    starttime_ticks: int
    age_s: int
    version_status: str  # "current" | "outdated" | "unknown"
    script_label: str
    category: str  # "orphan_pty_wrap" | "orphan_or_dead_mcp" | "outdated_idle_mcp" | "outdated_busy_or_protected_mcp" | "outdated_ssh_pty_wrap" | "current_healthy"
    action: str  # "auto_reap" | "auto_revive" | "skip_report" | "manual_session_action" | "keep"
    session_name: str
    session_source: str  # "agent_manager" | "tmux" | "none"
    session_id: str | None = None
    group: str | None = None
    status: str | None = None
    window_name: str | None = None
    pane_id: str | None = None
    tmux_socket: str | None = None
    ssh_bound: bool = False
    protected: bool = False
    skip_reason: str | None = None
    child_pids: list[tuple[int, int]] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "session_name": self.session_name,
            "session_source": self.session_source,
            "session_id": self.session_id[:8] if self.session_id else None,
            "group": self.group,
            "status": self.status,
            "window_name": self.window_name,
            "pane_id": self.pane_id,
            "version_status": self.version_status,
            "category": self.category,
            "action": self.action,
            "ssh_bound": self.ssh_bound,
            "protected": self.protected,
            "skip_reason": self.skip_reason,
            "age_s": self.age_s,
            "age_human": format_age(self.age_s),
            "pid": self.pid,
            "ppid": self.ppid,
            "child_count": len(self.child_pids),
            "script_label": self.script_label,
            "note": self.note,
        }


def format_age(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h{(seconds % 3600) // 60}m"
    return f"{seconds // 86400}d{(seconds % 86400) // 3600}h"


def redact_home(path_str: str) -> str:
    home = str(Path.home())
    if home and path_str.startswith(home):
        return "~" + path_str[len(home):]
    return path_str


def _read_uptime_s() -> float:
    try:
        return float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def _clk_tck() -> int:
    try:
        val = int(os.sysconf("SC_CLK_TCK"))
        return val if val > 0 else 100
    except (OSError, ValueError):
        return 100


def _read_proc_stat(pid: int) -> ProcRecord | None:
    base = Path("/proc") / str(pid)
    try:
        st = base.stat()
        if st.st_uid != os.getuid():
            return None
        raw = (base / "stat").read_bytes().decode("utf-8", "surrogateescape")
    except OSError:
        return None
    left = raw.find("(")
    right = raw.rfind(")")
    if left < 0 or right <= left:
        return None
    comm = raw[left + 1 : right]
    fields = raw[right + 2 :].split()
    if len(fields) < 20:
        return None
    try:
        rec = ProcRecord(
            pid=pid,
            ppid=int(fields[1]),
            pgrp=int(fields[2]),
            session=int(fields[3]),
            tty_nr=int(fields[4]),
            state=fields[0],
            comm=comm,
            starttime_ticks=int(fields[19]),
        )
    except ValueError:
        return None
    try:
        raw_cmd = (base / "cmdline").read_bytes()[:MAX_CMDLINE_BYTES]
        if raw_cmd:
            rec.argv = tuple(
                part.decode("utf-8", "surrogateescape")
                for part in raw_cmd.split(b"\0")
                if part
            )
    except OSError:
        rec.argv = ()
    try:
        rec.cwd = os.readlink(base / "cwd")
    except OSError:
        rec.cwd = None
    return rec


def scan_user_procs() -> dict[int, ProcRecord]:
    procs: dict[int, ProcRecord] = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return procs
    for name in names:
        if not name.isdigit():
            continue
        rec = _read_proc_stat(int(name))
        if rec is not None:
            procs[rec.pid] = rec
    return procs


def _proc_age_s(rec: ProcRecord, uptime_s: float, clk_tck: int) -> int:
    if uptime_s <= 0:
        return 0
    return max(0, int(uptime_s - rec.starttime_ticks / clk_tck))


def resolve_current_root(explicit: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_dir = os.environ.get("CLIPBRIDGE_CURRENT_DIR")
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    for exe_name in ("clipbridge-pty-wrap", "clipbridge"):
        found = shutil.which(exe_name)
        if found:
            resolved = Path(found).resolve()
            for ancestor in (resolved.parent, resolved.parent.parent, resolved.parent.parent.parent):
                if (ancestor / "linux" / "clipbridge_server").is_dir() or (ancestor / "clipbridge_server").is_dir():
                    candidates.append(ancestor)
                    break
    home = Path.home()
    for rel in (
        ".local/share/clipbridge/current",
        ".local/lib/clipbridge/current",
        ".local/opt/clipbridge/current",
        ".local/state/clipbridge/current",
    ):
        candidates.append(home / rel)
    for cand in candidates:
        try:
            real = cand.resolve(strict=True)
        except OSError:
            continue
        if real.is_dir():
            return real
    return None


def classify_target_proc(rec: ProcRecord) -> tuple[str | None, str | None]:
    """Return (kind, script_path) for ClipBridge runtime processes, else (None, None)."""
    if rec.pid == os.getpid():
        return None, None
    argv = rec.argv
    if not argv:
        return None, None
    joined = " ".join(argv)
    if "clipbridge_runtime_gc.py" in joined or "test_clipbridge_runtime_gc" in joined:
        return None, None
    # Check mcp_stdio.py
    for idx, arg in enumerate(argv):
        if arg.endswith("/clipbridge_server/mcp_stdio.py") or arg == "clipbridge_server/mcp_stdio.py":
            return "mcp_stdio", arg
        if arg == "-m" and idx + 1 < len(argv) and argv[idx + 1] == "clipbridge_server.mcp_stdio":
            return "mcp_stdio", rec.cwd or "module:clipbridge_server.mcp_stdio"
    # Check clipbridge-pty-wrap / pty_wrapper.py
    for arg in argv:
        base = os.path.basename(arg)
        if base in ("clipbridge-pty-wrap", "pty_wrapper.py") or arg.endswith("/clipbridge_server/pty_wrapper.py"):
            # Ignore shells running a command string that merely mentions the binary name
            if os.path.basename(argv[0]) in ("sh", "bash", "zsh", "dash") and "-c" in argv:
                return None, None
            return "pty_wrap", arg
    return None, None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _dir_deploy_epoch(path: Path) -> float | None:
    try:
        st = path.stat()
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return None
    return float(st.st_mtime) if st.st_mtime > 0 else None


def _version_timeline(current_root: Path) -> list[tuple[float, Path]] | None:
    """Return [(deploy_epoch, version_dir)] sorted ascending, or None if unreliable.

    ClipBridge installs each release under versions/<id> and switches the
    mutable `current` symlink afterwards. Directory mtime marks deployment
    completion; it is used to resolve which release was active when a
    symlink-launched process started.
    """
    current_deploy = _dir_deploy_epoch(current_root)
    if current_deploy is None:
        return None
    timeline: list[tuple[float, Path]] = []
    try:
        siblings = list(current_root.parent.iterdir())
    except OSError:
        siblings = []
    for entry in siblings:
        if entry == current_root:
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode) or st.st_mtime <= 0:
            continue
        if not (
            (entry / "clipbridge_server").is_dir()
            or (entry / "linux" / "clipbridge_server").is_dir()
        ):
            continue
        timeline.append((float(st.st_mtime), entry))
    timeline.append((current_deploy, current_root))
    timeline.sort(key=lambda item: (item[0], str(item[1])))
    return timeline


def evaluate_version(
    script_path: str | None,
    current_root: Path | None,
    *,
    proc_start_epoch: float | None = None,
) -> tuple[str, str]:
    if not script_path:
        return "unknown", "unknown"
    if script_path.startswith("module:"):
        return "unknown", script_path
    arg_path = Path(os.path.expanduser(script_path))
    raw = Path(os.path.abspath(str(arg_path)))
    try:
        resolved = arg_path.resolve(strict=True)
        exists = True
    except OSError:
        resolved = raw
        exists = False
    label = redact_home(str(raw if raw != resolved else resolved))
    if not exists:
        label += " (deleted)"
    if current_root is None:
        return "unknown", label
    cur = Path(os.path.abspath(str(current_root)))
    if not exists:
        return "outdated", label
    # Direct invocation via a version directory does not involve a mutable symlink.
    if _is_within(raw, cur):
        return "current", label
    versions_dir = cur.parent
    if _is_within(raw, versions_dir):
        rel = raw.relative_to(versions_dir)
        if rel.parts and rel.parts[0] != cur.name:
            return "outdated", label
        return "current", label
    if not _is_within(resolved, cur):
        return "outdated", label
    # Launch path traversed a mutable symlink (`current` / `~/.local/bin/...`).
    # resolve() at scan time always points at the newest release, so use the
    # process start time and release deployment timestamps instead.
    if proc_start_epoch is None:
        return "unknown", label
    timeline = _version_timeline(cur)
    if not timeline:
        return "unknown", label
    active: tuple[float, Path] | None = None
    for deploy_epoch, version_dir in timeline:
        if deploy_epoch <= proc_start_epoch:
            active = (deploy_epoch, version_dir)
        else:
            break
    if active is None:
        return "unknown", label
    if active[1] == cur:
        return "current", label
    return "outdated", label


def _proc_start_epoch(rec: ProcRecord, uptime_s: float, clk_tck: int, now_epoch: float) -> float | None:
    if uptime_s <= 0 or clk_tck <= 0:
        return None
    age = uptime_s - rec.starttime_ticks / clk_tck
    if age < 0:
        return None
    return now_epoch - age


def _net_unix_listening() -> dict[int, Path]:
    mapping: dict[int, Path] = {}
    try:
        lines = Path("/proc/net/unix").read_text(errors="surrogateescape").splitlines()
    except OSError:
        return mapping
    for line in lines[1:]:
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        try:
            flags = int(parts[3], 16)
            inode = int(parts[6])
        except ValueError:
            continue
        path_str = parts[7].strip()
        if path_str.startswith("/") and (flags & 0x10000):
            mapping[inode] = Path(path_str)
    return mapping


def _discover_tmux_socket(server_pid: int, listening: dict[int, Path]) -> Path | None:
    fd_dir = Path("/proc") / str(server_pid) / "fd"
    sockets: set[Path] = set()
    try:
        with os.scandir(fd_dir) as scan:
            for idx, entry in enumerate(scan):
                if idx >= MAX_FDS:
                    break
                try:
                    target = os.readlink(entry.path)
                except OSError:
                    continue
                m = re.fullmatch(r"socket:\[(\d+)\]", target)
                if not m:
                    continue
                path = listening.get(int(m.group(1)))
                if path is None:
                    continue
                try:
                    st = path.lstat()
                    if stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid():
                        sockets.add(path)
                except OSError:
                    continue
    except OSError:
        return None
    return next(iter(sockets)) if len(sockets) == 1 else None


def _am_cli_env() -> dict[str, str]:
    """Build the minimal environment for Agent Manager CLI invocations.

    Short-lived CLI commands such as ``archive``/``kill``/``revive`` dispatch
    Agent Manager lifecycle hooks in their own process.  Keep the user-systemd
    bus coordinates so hook commands can reach ``systemctl --user`` even when
    the caller's environment was otherwise stripped; do not forward unrelated
    caller variables.
    """
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(Path.home()),
        "LC_ALL": "C",
    }
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime_dir:
        candidate = Path("/run/user") / str(os.getuid())
        if candidate.is_dir():
            runtime_dir = str(candidate)
    if runtime_dir:
        env["XDG_RUNTIME_DIR"] = runtime_dir
    bus_address = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if not bus_address and runtime_dir:
        bus_socket = Path(runtime_dir) / "bus"
        if bus_socket.exists():
            bus_address = "unix:path=" + str(bus_socket)
    if bus_address:
        env["DBUS_SESSION_BUS_ADDRESS"] = bus_address
    return env


def _run_cmd(argv: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
    env = _am_cli_env()
    return subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="surrogateescape",
        timeout=timeout,
        check=False,
        env=env,
    )


class Backend:
    """Thin adapter around tmux and agent-manager CLI for testability."""

    def __init__(self, am_exec: str = "agent-manager", instance_id: str | None = None,
                 tmux_bin: str = TMUX_BIN):
        self.am_exec = am_exec
        self.instance_id = instance_id
        self.tmux_bin = tmux_bin
        self._panes_cache: dict[str, dict[int, dict[str, str]]] = {}
        self._clients_cache: dict[str, dict[int, dict[str, str]]] = {}

    def _am_argv(self, *args: str) -> list[str]:
        base = [self.am_exec]
        if self.instance_id:
            base.extend(["--instance", self.instance_id])
        base.extend(args)
        return base

    def am_snapshot(self) -> dict[str, Any]:
        try:
            proc = _run_cmd(self._am_argv("snapshot", "--json"), timeout=5.0)
        except (OSError, subprocess.SubprocessError):
            return {"manager_awake": False, "sessions": {}}
        if proc.returncode != 0:
            return {"manager_awake": False, "sessions": {}}
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            return {"manager_awake": False, "sessions": {}}
        raw_sessions = data.get("sessions")
        if isinstance(raw_sessions, list):
            sessions = {str(row["id"]): row for row in raw_sessions if isinstance(row, dict) and row.get("id")}
        elif isinstance(raw_sessions, dict):
            sessions = {str(k): v for k, v in raw_sessions.items() if isinstance(v, dict)}
        else:
            sessions = {}
        return {
            "manager_awake": data.get("manager_awake") is True,
            "sessions": sessions,
        }

    def am_kill(self, session_id: str) -> tuple[bool, str]:
        try:
            proc = _run_cmd(self._am_argv("kill", session_id, "--json"), timeout=10.0)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"kill_exec_error:{type(exc).__name__}"
        if proc.returncode != 0:
            return False, f"kill_exit_{proc.returncode}"
        return True, "ok"

    def am_revive(self, session_id: str, revive_subcommand: str = "revive") -> tuple[bool, str]:
        try:
            proc = _run_cmd(self._am_argv(revive_subcommand, session_id, "--json"), timeout=15.0)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"revive_exec_error:{type(exc).__name__}"
        if proc.returncode != 0:
            return False, f"revive_exit_{proc.returncode}"
        return True, "ok"

    def tmux_panes(self, socket_path: Path) -> dict[int, dict[str, str]]:
        key = str(socket_path)
        if key in self._panes_cache:
            return self._panes_cache[key]
        result: dict[int, dict[str, str]] = {}
        try:
            proc = _run_cmd(
                [
                    self.tmux_bin, "-S", key, "-f", "/dev/null",
                    "list-panes", "-a", "-F",
                    "#{pane_pid}|#{session_name}|#{window_name}|#{pane_id}",
                ],
                timeout=3.0,
            )
        except (OSError, subprocess.SubprocessError):
            self._panes_cache[key] = result
            return result
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split("|")
                if len(parts) == 4 and parts[0].isdigit():
                    result[int(parts[0])] = {
                        "session_name": parts[1],
                        "window_name": parts[2],
                        "pane_id": parts[3],
                    }
        self._panes_cache[key] = result
        return result

    def tmux_clients(self, socket_path: Path) -> dict[int, dict[str, str]]:
        key = str(socket_path)
        if key in self._clients_cache:
            return self._clients_cache[key]
        result: dict[int, dict[str, str]] = {}
        try:
            proc = _run_cmd(
                [
                    self.tmux_bin, "-S", key, "-f", "/dev/null",
                    "list-clients", "-F",
                    "#{client_pid}|#{session_name}|#{window_name}|#{pane_id}|#{client_flags}",
                ],
                timeout=3.0,
            )
        except (OSError, subprocess.SubprocessError):
            self._clients_cache[key] = result
            return result
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split("|")
                if len(parts) == 5 and parts[0].isdigit():
                    result[int(parts[0])] = {
                        "session_name": parts[1],
                        "window_name": parts[2],
                        "pane_id": parts[3],
                        "flags": parts[4],
                    }
        self._clients_cache[key] = result
        return result

    def tmux_kill_session(self, socket_path: Path, session_name: str) -> tuple[bool, str]:
        try:
            proc = _run_cmd(
                [
                    self.tmux_bin, "-S", str(socket_path), "-f", "/dev/null",
                    "kill-session", "-t", "=" + session_name,
                ],
                timeout=5.0,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"tmux_error:{type(exc).__name__}"
        if proc.returncode != 0:
            return False, f"tmux_exit_{proc.returncode}"
        return True, "ok"


def _ancestry(pid: int, procs: dict[int, ProcRecord]) -> list[ProcRecord]:
    chain: list[ProcRecord] = []
    seen: set[int] = set()
    cur = pid
    for _ in range(MAX_PROC_DEPTH):
        if cur <= 1 or cur in seen:
            break
        seen.add(cur)
        rec = procs.get(cur)
        if rec is None:
            break
        chain.append(rec)
        cur = rec.ppid
    return chain


def _has_sshd_ancestor(pid: int, procs: dict[int, ProcRecord]) -> bool:
    """True if ancestry reaches an sshd/sshd-session process (including root monitor)."""
    seen: set[int] = set()
    cur = pid
    for _ in range(MAX_PROC_DEPTH):
        if cur <= 1 or cur in seen:
            break
        seen.add(cur)
        rec = procs.get(cur)
        if rec is not None:
            if rec.comm in SSHD_COMMS:
                return True
            cur = rec.ppid
            continue
        # Process owned by root (e.g. root sshd-session monitor) is not in user procs
        try:
            raw = (Path("/proc") / str(cur) / "stat").read_bytes().decode("utf-8", "surrogateescape")
            left = raw.find("(")
            right = raw.rfind(")")
            if left >= 0 and right > left:
                comm = raw[left + 1 : right]
                if comm in SSHD_COMMS:
                    return True
                fields = raw[right + 2 :].split()
                if len(fields) >= 2:
                    cur = int(fields[1])
                    continue
        except (OSError, ValueError):
            pass
        break
    return False


def _children_map(procs: dict[int, ProcRecord]) -> dict[int, list[ProcRecord]]:
    children: dict[int, list[ProcRecord]] = {}
    for rec in procs.values():
        children.setdefault(rec.ppid, []).append(rec)
    return children


def _descendants(root_pid: int, children: dict[int, list[ProcRecord]]) -> list[ProcRecord]:
    out: list[ProcRecord] = []
    stack = list(children.get(root_pid, ()))
    seen = {root_pid}
    while stack:
        node = stack.pop()
        if node.pid in seen:
            continue
        seen.add(node.pid)
        out.append(node)
        stack.extend(children.get(node.pid, ()))
    return out


def _caller_identities(procs: dict[int, ProcRecord], server_sockets: dict[int, Path],
                       backend: Backend) -> tuple[set[str], set[tuple[str, str]]]:
    """Return (caller_am_ids, caller_tmux_sessions) so GC never kills itself."""
    am_ids = {
        os.environ.get("AGENT_MANAGER_SESSION_ID"),
        os.environ.get("AGENT_MANAGER_CLI_CALLER_ID"),
    } - {None, ""}
    tmux_sessions: set[tuple[str, str]] = set()
    chain = _ancestry(os.getpid(), procs)
    for idx in range(len(chain) - 1):
        if chain[idx + 1].comm.startswith("tmux: server"):
            sock = server_sockets.get(chain[idx + 1].pid)
            if sock is not None:
                pane_info = backend.tmux_panes(sock).get(chain[idx].pid)
                if pane_info:
                    sname = pane_info["session_name"]
                    tmux_sessions.add((str(sock), sname))
                    if sname.startswith("am_"):
                        am_ids.add(sname[3:])
    return am_ids, tmux_sessions


def _is_protected_am_session(row: dict[str, Any], sid: str, caller_ids: set[str]) -> tuple[bool, str | None]:
    name = str(row.get("name") or "")
    low = name.lower()
    if row.get("self") is True:
        return True, "self_session"
    if sid in caller_ids or str(row.get("agent_session_id") or "") in caller_ids:
        return True, "caller_session"
    if (row.get("tool") or "").lower() == "hermes" or low.startswith("hermes"):
        return True, "protected_hermes"
    if low == "main" or low.startswith("main-"):
        return True, "protected_main"
    if "root" in low.split("-") or low.endswith("-root"):
        return True, "protected_root"
    return False, None


def inspect_runtime(
    backend: Backend,
    *,
    current_root: Path | None = None,
    procs: dict[int, ProcRecord] | None = None,
    server_sockets: dict[int, Path] | None = None,
    uptime_s: float | None = None,
    clk_tck: int | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    procs = scan_user_procs() if procs is None else procs
    uptime_s = _read_uptime_s() if uptime_s is None else uptime_s
    clk_tck = _clk_tck() if clk_tck is None else clk_tck
    now_epoch = time.time() if now_epoch is None else now_epoch
    children = _children_map(procs)

    if server_sockets is None:
        listening = _net_unix_listening()
        server_sockets = {}
        for rec in procs.values():
            if rec.comm.startswith("tmux: server"):
                sock = _discover_tmux_socket(rec.pid, listening)
                if sock is not None:
                    server_sockets[rec.pid] = sock

    am_snap = backend.am_snapshot()
    am_sessions = am_snap.get("sessions", {})
    caller_am_ids, caller_tmux_sessions = _caller_identities(procs, server_sockets, backend)

    # Pre-index all tmux client attachments across discovered sockets
    client_to_tmux: dict[int, tuple[Path, dict[str, str]]] = {}
    for sock in set(server_sockets.values()):
        for cpid, info in backend.tmux_clients(sock).items():
            client_to_tmux[cpid] = (sock, info)

    items: list[RuntimeItem] = []
    for rec in sorted(procs.values(), key=lambda r: r.pid):
        kind, script_path = classify_target_proc(rec)
        if kind is None:
            continue
        proc_start_epoch = _proc_start_epoch(rec, uptime_s, clk_tck, now_epoch)
        ver_status, script_label = evaluate_version(
            script_path, current_root, proc_start_epoch=proc_start_epoch,
        )
        age_s = _proc_age_s(rec, uptime_s, clk_tck)

        if kind == "mcp_stdio":
            chain = _ancestry(rec.pid, procs)
            am_sid: str | None = None
            tmux_info: dict[str, str] | None = None
            tmux_sock: Path | None = None
            for idx in range(len(chain) - 1):
                if chain[idx + 1].comm.startswith("tmux: server"):
                    tmux_sock = server_sockets.get(chain[idx + 1].pid)
                    if tmux_sock is not None:
                        tmux_info = backend.tmux_panes(tmux_sock).get(chain[idx].pid)
                        if tmux_info and tmux_info["session_name"].startswith("am_"):
                            am_sid = tmux_info["session_name"][3:]
                    break

            row = am_sessions.get(am_sid) if am_sid else None
            if rec.ppid == 1:
                if ver_status == "unknown":
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="unknown_version_mcp", action="skip_report",
                        session_name=f"(无主孤儿 MCP · pid {rec.pid})",
                        session_source="none",
                        skip_reason="version_unknown",
                        note="无法可靠判定运行版本（版本历史/时间缺失），保守不自动回收，请人工核实",
                    ))
                else:
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="orphan_or_dead_mcp", action="auto_reap",
                        session_name=f"(无主孤儿 MCP · pid {rec.pid})",
                        session_source="none",
                        note="ppid=1，父 Agent Host 已退出，可安全自动回收",
                    ))
                continue

            if row is not None and am_sid is not None:
                sname = str(row.get("name") or am_sid[:8])
                group = row.get("group")
                status = str(row.get("status") or "unknown")
                running = row.get("running")
                archived = row.get("archived") is True
                protected, prot_reason = _is_protected_am_session(row, am_sid, caller_am_ids)

                if ver_status == "unknown":
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="unknown_version_mcp", action="skip_report",
                        session_name=sname, session_source="agent_manager",
                        session_id=am_sid, group=group, status=status,
                        protected=protected, skip_reason="version_unknown",
                        pane_id=tmux_info["pane_id"] if tmux_info else None,
                        note="无法可靠判定运行版本（版本历史/时间缺失），保守跳过自动轮换，请人工核实",
                    ))
                elif archived or running is False or status in DEAD_STATUSES:
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="orphan_or_dead_mcp", action="auto_reap",
                        session_name=sname, session_source="agent_manager",
                        session_id=am_sid, group=group, status=status,
                        pane_id=tmux_info["pane_id"] if tmux_info else None,
                        note="所属 AM 会话已归档或停止，残留 MCP 可安全自动回收",
                    ))
                elif ver_status == "outdated":
                    if protected:
                        items.append(RuntimeItem(
                            kind="mcp_stdio",
                            pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                            age_s=age_s, version_status=ver_status, script_label=script_label,
                            category="outdated_busy_or_protected_mcp", action="skip_report",
                            session_name=sname, session_source="agent_manager",
                            session_id=am_sid, group=group, status=status,
                            protected=True, skip_reason=prot_reason,
                            pane_id=tmux_info["pane_id"] if tmux_info else None,
                            note="受保护会话不自动重启，请由用户或外部会话在空闲时处理",
                        ))
                    elif status in SAFE_IDLE_STATUSES:
                        items.append(RuntimeItem(
                            kind="mcp_stdio",
                            pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                            age_s=age_s, version_status=ver_status, script_label=script_label,
                            category="outdated_idle_mcp", action="auto_revive",
                            session_name=sname, session_source="agent_manager",
                            session_id=am_sid, group=group, status=status,
                            pane_id=tmux_info["pane_id"] if tmux_info else None,
                            note="空闲旧版 MCP 会话，可自动 kill + revive 升级至当前版本",
                        ))
                    else:
                        items.append(RuntimeItem(
                            kind="mcp_stdio",
                            pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                            age_s=age_s, version_status=ver_status, script_label=script_label,
                            category="outdated_busy_or_protected_mcp", action="skip_report",
                            session_name=sname, session_source="agent_manager",
                            session_id=am_sid, group=group, status=status,
                            skip_reason=f"status_{status}",
                            pane_id=tmux_info["pane_id"] if tmux_info else None,
                            note="会话正在运行/等待交互，跳过自动重启，空闲后再执行",
                        ))
                else:
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="current_healthy", action="keep",
                        session_name=sname, session_source="agent_manager",
                        session_id=am_sid, group=group, status=status,
                        protected=protected,
                        pane_id=tmux_info["pane_id"] if tmux_info else None,
                        note="已运行当前版本",
                    ))
            else:
                # Non-AM tmux or direct CLI MCP process
                sname = tmux_info["session_name"] if tmux_info else f"(独立 CLI 会话 · ppid {rec.ppid})"
                src = "tmux" if tmux_info else "none"
                if ver_status == "outdated":
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="outdated_busy_or_protected_mcp", action="skip_report",
                        session_name=sname, session_source=src,
                        window_name=tmux_info["window_name"] if tmux_info else None,
                        pane_id=tmux_info["pane_id"] if tmux_info else None,
                        skip_reason="not_managed_by_am",
                        note="非 AM 托管的旧版 MCP 会话，需手动重启该 CLI",
                    ))
                elif ver_status == "unknown":
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="unknown_version_mcp", action="skip_report",
                        session_name=sname, session_source=src,
                        window_name=tmux_info["window_name"] if tmux_info else None,
                        pane_id=tmux_info["pane_id"] if tmux_info else None,
                        skip_reason="version_unknown",
                        note="无法可靠判定运行版本（版本历史/时间缺失），保守不自动处理，请人工核实",
                    ))
                else:
                    items.append(RuntimeItem(
                        kind="mcp_stdio",
                        pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                        age_s=age_s, version_status=ver_status, script_label=script_label,
                        category="current_healthy", action="keep",
                        session_name=sname, session_source=src,
                        window_name=tmux_info["window_name"] if tmux_info else None,
                        pane_id=tmux_info["pane_id"] if tmux_info else None,
                        note="正常",
                    ))

        elif kind == "pty_wrap":
            ssh_bound = _has_sshd_ancestor(rec.pid, procs)
            desc = _descendants(rec.pid, children)
            attached_sock: Path | None = None
            attached_info: dict[str, str] | None = None
            for child in desc:
                if child.pid in client_to_tmux:
                    attached_sock, attached_info = client_to_tmux[child.pid]
                    break
            is_caller_tmux = (
                attached_info is not None
                and attached_sock is not None
                and (str(attached_sock), attached_info["session_name"]) in caller_tmux_sessions
            )
            # pty-wrap can also be the pane process of an Agent Manager tmux session.
            am_pty_sid: str | None = None
            am_pty_info: dict[str, str] | None = None
            am_pty_sock: Path | None = None
            chain = _ancestry(rec.pid, procs)
            for idx in range(len(chain) - 1):
                if chain[idx + 1].comm.startswith("tmux: server"):
                    am_pty_sock = server_sockets.get(chain[idx + 1].pid)
                    if am_pty_sock is not None:
                        pane = backend.tmux_panes(am_pty_sock).get(chain[idx].pid)
                        if pane and pane["session_name"].startswith("am_"):
                            am_pty_sid = pane["session_name"][3:]
                            am_pty_info = pane
                    break
            am_pty_row = am_sessions.get(am_pty_sid) if am_pty_sid else None
            pty_session_id: str | None = None
            pty_group: str | None = None
            pty_status: str | None = None
            if attached_info is not None:
                tmux_sname = attached_info["session_name"]
                tmux_wname = attached_info["window_name"]
                tmux_pane = attached_info["pane_id"]
                sock_str = str(attached_sock) if attached_sock else None
                session_source = "tmux"
                pty_protected = is_caller_tmux
                pty_prot_reason = "caller_session" if is_caller_tmux else None
            elif am_pty_row is not None and am_pty_sid is not None and am_pty_info is not None:
                tmux_sname = str(am_pty_row.get("name") or am_pty_sid[:8])
                tmux_wname = am_pty_info["window_name"]
                tmux_pane = am_pty_info["pane_id"]
                sock_str = str(am_pty_sock) if am_pty_sock else None
                session_source = "agent_manager"
                pty_session_id = am_pty_sid
                pty_group = am_pty_row.get("group")
                pty_status = str(am_pty_row.get("status") or "unknown")
                am_protected, am_prot_reason = _is_protected_am_session(am_pty_row, am_pty_sid, caller_am_ids)
                pty_protected = am_protected or is_caller_tmux
                pty_prot_reason = am_prot_reason if am_protected else ("caller_session" if is_caller_tmux else None)
            else:
                tmux_sname = "(未挂接 tmux 会话)"
                tmux_wname = None
                tmux_pane = None
                sock_str = None
                session_source = "none"
                pty_protected = is_caller_tmux
                pty_prot_reason = "caller_session" if is_caller_tmux else None

            if ver_status == "unknown":
                items.append(RuntimeItem(
                    kind="pty_wrap",
                    pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                    age_s=age_s, version_status=ver_status, script_label=script_label,
                    category="unknown_version_pty_wrap",
                    action="manual_session_action" if ssh_bound else "skip_report",
                    session_name=tmux_sname, session_source=session_source,
                    session_id=pty_session_id, group=pty_group, status=pty_status,
                    window_name=tmux_wname, pane_id=tmux_pane, tmux_socket=sock_str,
                    ssh_bound=ssh_bound, protected=pty_protected,
                    skip_reason="version_unknown",
                    note="无法可靠判定运行版本（版本历史/时间缺失），保守不自动处理，请人工核实",
                ))
            elif rec.ppid == 1 and not ssh_bound:
                child_pairs = [(c.pid, c.starttime_ticks) for c in desc]
                items.append(RuntimeItem(
                    kind="pty_wrap",
                    pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                    age_s=age_s, version_status=ver_status, script_label=script_label,
                    category="orphan_pty_wrap", action="auto_reap",
                    session_name=tmux_sname, session_source=session_source,
                    session_id=pty_session_id, group=pty_group, status=pty_status,
                    window_name=tmux_wname, pane_id=tmux_pane, tmux_socket=sock_str,
                    ssh_bound=False, child_pids=child_pairs,
                    note="SSH 已断开的 ppid=1 孤儿包装器，可安全自动回收整棵子进程树",
                ))
            elif ver_status == "outdated":
                skip_reason = (
                    pty_prot_reason if pty_protected and pty_prot_reason
                    else ("active_ssh_session" if ssh_bound else "outdated_pty_wrap")
                )
                if ssh_bound:
                    note = (
                        "绑定活跃 SSH 连接（直接杀会断开 SSH）。"
                        + (
                            f"若该外层会话不再使用，可用 --drop-tmux-session {tmux_sname} 关闭，或重连该 SSH 终端自动切新版。"
                            if attached_info and not is_caller_tmux
                            else "属于当前活跃终端链路，重连该 SSH 窗口即可切到新版。"
                        )
                    )
                else:
                    note = "绑定活跃本机终端（直接杀会关闭终端），不自动杀死；请先 detach tmux 再关闭旧窗口/重开终端以切到新版。"
                items.append(RuntimeItem(
                    kind="pty_wrap",
                    pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                    age_s=age_s, version_status=ver_status, script_label=script_label,
                    category="outdated_ssh_pty_wrap", action="manual_session_action",
                    session_name=tmux_sname, session_source=session_source,
                    session_id=pty_session_id, group=pty_group, status=pty_status,
                    window_name=tmux_wname, pane_id=tmux_pane, tmux_socket=sock_str,
                    ssh_bound=ssh_bound, protected=pty_protected,
                    skip_reason=skip_reason, note=note,
                ))
            else:
                items.append(RuntimeItem(
                    kind="pty_wrap",
                    pid=rec.pid, ppid=rec.ppid, starttime_ticks=rec.starttime_ticks,
                    age_s=age_s, version_status=ver_status, script_label=script_label,
                    category="current_healthy", action="keep",
                    session_name=tmux_sname, session_source=session_source,
                    session_id=pty_session_id, group=pty_group, status=pty_status,
                    window_name=tmux_wname, pane_id=tmux_pane, tmux_socket=sock_str,
                    ssh_bound=ssh_bound, protected=pty_protected,
                    note="已运行当前版本",
                ))

    counts: dict[str, int] = {}
    for item in items:
        counts[item.category] = counts.get(item.category, 0) + 1

    return {
        "current_root": redact_home(str(current_root)) if current_root else None,
        "manager_awake": am_snap.get("manager_awake", False),
        "counts": counts,
        "items": items,
    }


def _verify_pid_identity(pid: int, expected_start: int, *, require_ppid_one: bool = False) -> bool:
    rec = _read_proc_stat(pid)
    if rec is None:
        return False
    if rec.starttime_ticks != expected_start:
        return False
    if require_ppid_one and rec.ppid != 1:
        return False
    return True


def _terminate_verified(targets: list[tuple[int, int, bool]], *, force_after_s: float = 3.0) -> dict[str, Any]:
    """Send SIGTERM (and optional SIGKILL after timeout) only to identity-verified PIDs."""
    sent: list[int] = []
    skipped: list[int] = []
    for pid, start_ticks, req_ppid1 in targets:
        if not _verify_pid_identity(pid, start_ticks, require_ppid_one=req_ppid1):
            skipped.append(pid)
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            sent.append(pid)
        except ProcessLookupError:
            continue
        except OSError:
            skipped.append(pid)

    deadline = time.monotonic() + force_after_s
    still_alive = [(pid, start, req1) for pid, start, req1 in targets if pid in sent]
    while still_alive and time.monotonic() < deadline:
        still_alive = [
            (pid, start, req1)
            for pid, start, req1 in still_alive
            if _verify_pid_identity(pid, start, require_ppid_one=req1)
        ]
        if still_alive:
            time.sleep(0.1)

    killed: list[int] = []
    remaining: list[int] = []
    for pid, start, req1 in still_alive:
        if not _verify_pid_identity(pid, start, require_ppid_one=req1):
            continue
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except ProcessLookupError:
            continue
        except OSError:
            remaining.append(pid)

    if killed:
        time.sleep(0.2)
        for pid, start, req1 in still_alive:
            if pid in killed and _verify_pid_identity(pid, start, require_ppid_one=req1):
                remaining.append(pid)

    return {
        "signaled": sent,
        "escalated_sigkill": killed,
        "skipped_identity_changed": skipped,
        "remaining": sorted(set(remaining)),
        "ok": len(remaining) == 0,
    }


def _revive_am_session(
    backend: Backend,
    session_id: str,
    session_name: str,
    *,
    allow_working: bool = False,
    revive_subcommand: str = "revive",
    wait_stop_s: float = 6.0,
    wait_start_s: float = 10.0,
) -> dict[str, Any]:
    snap = backend.am_snapshot()
    if not snap.get("manager_awake"):
        return {"session_name": session_name, "ok": False, "error": "manager_asleep"}
    row = snap["sessions"].get(session_id)
    if not row:
        return {"session_name": session_name, "ok": False, "error": "session_not_found"}
    if row.get("archived") is True:
        return {"session_name": session_name, "ok": False, "error": "session_archived"}
    status = str(row.get("status") or "unknown")
    if not allow_working and status not in SAFE_IDLE_STATUSES:
        return {"session_name": session_name, "ok": False, "error": f"session_not_idle:{status}"}

    ok_kill, err_kill = backend.am_kill(session_id)
    if not ok_kill:
        return {"session_name": session_name, "ok": False, "error": err_kill}

    stop_deadline = time.monotonic() + wait_stop_s
    stopped = False
    while time.monotonic() < stop_deadline:
        s = backend.am_snapshot()["sessions"].get(session_id)
        if s and s.get("running") is False:
            stopped = True
            break
        time.sleep(0.25)
    if not stopped:
        return {"session_name": session_name, "ok": False, "error": "kill_readback_timeout"}

    ok_rev, err_rev = backend.am_revive(session_id, revive_subcommand=revive_subcommand)
    if not ok_rev:
        return {"session_name": session_name, "ok": False, "error": err_rev}

    start_deadline = time.monotonic() + wait_start_s
    started = False
    while time.monotonic() < start_deadline:
        s = backend.am_snapshot()["sessions"].get(session_id)
        if s and s.get("running") is True:
            started = True
            break
        time.sleep(0.3)
    if not started:
        return {"session_name": session_name, "ok": False, "error": "revive_readback_timeout"}

    return {"session_name": session_name, "ok": True, "action": "kill_and_revive"}


def execute_clean(
    backend: Backend,
    report: dict[str, Any],
    *,
    dry_run: bool = False,
    revive_idle_mcp: bool = False,
    revive_session: str | None = None,
    allow_working: bool = False,
    drop_tmux_session: str | None = None,
    revive_subcommand: str = "revive",
) -> dict[str, Any]:
    items: list[RuntimeItem] = report["items"]
    results: dict[str, Any] = {
        "dry_run": dry_run,
        "reaped": [],
        "revived": [],
        "dropped_tmux": [],
        "skipped_attention": [],
    }

    # 1. Auto-reap orphans and dead/archived MCPs
    for item in items:
        if item.action != "auto_reap":
            continue
        targets: list[tuple[int, int, bool]] = []
        # Reap children first (for orphan pty_wrap), then the root orphan
        for cpid, cstart in item.child_pids:
            targets.append((cpid, cstart, False))
        targets.append((item.pid, item.starttime_ticks, item.kind == "pty_wrap"))
        if dry_run:
            results["reaped"].append({
                "kind": item.kind,
                "session_name": item.session_name,
                "planned_pids": [t[0] for t in targets],
                "dry_run": True,
            })
        else:
            outcome = _terminate_verified(targets)
            results["reaped"].append({
                "kind": item.kind,
                "session_name": item.session_name,
                **outcome,
            })

    # 2. Revive idle outdated MCP sessions (deduplicated by AM session_id)
    seen_sids: set[str] = set()
    if revive_idle_mcp:
        for item in items:
            if item.category != "outdated_idle_mcp" or not item.session_id:
                continue
            if item.session_id in seen_sids:
                continue
            seen_sids.add(item.session_id)
            if dry_run:
                results["revived"].append({
                    "session_name": item.session_name,
                    "group": item.group,
                    "status": item.status,
                    "dry_run": True,
                    "planned_action": "kill_and_revive",
                })
            else:
                results["revived"].append(_revive_am_session(
                    backend, item.session_id, item.session_name,
                    allow_working=False, revive_subcommand=revive_subcommand,
                ))

    # 3. Explicit single AM session rotation by human-readable session name
    if revive_session:
        matches = [
            item for item in items
            if item.kind == "mcp_stdio"
            and item.session_source == "agent_manager"
            and item.session_name == revive_session
            and item.session_id
        ]
        if not matches:
            results["revived"].append({
                "session_name": revive_session,
                "ok": False,
                "error": "named_session_not_found_in_mcp_scan",
            })
        else:
            target = matches[0]
            if target.skip_reason in ("self_session", "caller_session"):
                results["revived"].append({
                    "session_name": target.session_name,
                    "ok": False,
                    "error": f"refused_self_or_caller:{target.skip_reason}",
                })
            elif dry_run:
                results["revived"].append({
                    "session_name": target.session_name,
                    "dry_run": True,
                    "planned_action": "explicit_kill_and_revive",
                })
            else:
                results["revived"].append(_revive_am_session(
                    backend, target.session_id, target.session_name,
                    allow_working=allow_working, revive_subcommand=revive_subcommand,
                ))

    # 4. Explicit outer tmux session drop by human-readable session name
    if drop_tmux_session:
        matches = [
            item for item in items
            if item.kind == "pty_wrap"
            and item.session_source == "tmux"
            and item.session_name == drop_tmux_session
            and item.tmux_socket
        ]
        if not matches:
            results["dropped_tmux"].append({
                "session_name": drop_tmux_session,
                "ok": False,
                "error": "tmux_session_not_found",
            })
        else:
            target = matches[0]
            if target.protected:
                results["dropped_tmux"].append({
                    "session_name": target.session_name,
                    "ok": False,
                    "error": "refused_caller_own_tmux_session",
                })
            elif dry_run:
                results["dropped_tmux"].append({
                    "session_name": target.session_name,
                    "window_name": target.window_name,
                    "dry_run": True,
                    "planned_action": "tmux_kill_session",
                })
            else:
                ok_drop, err_drop = backend.tmux_kill_session(
                    Path(target.tmux_socket), target.session_name
                )
                results["dropped_tmux"].append({
                    "session_name": target.session_name,
                    "window_name": target.window_name,
                    "ok": ok_drop,
                    "error": None if ok_drop else err_drop,
                })

    # 5. Collect remaining items that need user awareness (human-readable names)
    for item in items:
        if item.action in ("skip_report", "manual_session_action"):
            results["skipped_attention"].append({
                "kind": item.kind,
                "session_name": item.session_name,
                "group": item.group,
                "window_name": item.window_name,
                "status": item.status,
                "ssh_bound": item.ssh_bound,
                "skip_reason": item.skip_reason,
                "note": item.note,
            })

    return results


def render_table(report: dict[str, Any], *, show_healthy: bool = False) -> str:
    items: list[RuntimeItem] = report["items"]
    visible = [i for i in items if show_healthy or i.category != "current_healthy"]
    lines = [
        f"ClipBridge Current Release: {report['current_root'] or '(unresolved)'}",
        f"Agent Manager Awake: {report['manager_awake']}",
        f"Summary Counts: {json.dumps(report['counts'], ensure_ascii=False)}",
        "",
    ]
    if not visible:
        lines.append("无孤儿或旧版残留进程。")
        return "\n".join(lines)

    lines.append("| 会话名 | 类型 | 状态/窗口 | 版本 | 分类 | 建议动作 | 说明 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for item in visible:
        state_col = item.status or (f"win:{item.window_name}" if item.window_name else "-")
        if item.group:
            state_col = f"{item.group}/{state_col}"
        lines.append(
            f"| {item.session_name} | {item.kind} | {state_col} | "
            f"{item.version_status} | {item.category} | {item.action} | {item.note} |"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clipbridge-runtime-gc",
        description="Inspect and safely clean/rotate ClipBridge orphan & outdated runtime processes by session name.",
    )
    p.add_argument("--current-dir", help="Override ClipBridge current release directory")
    p.add_argument("--am-exec", default="agent-manager", help="agent-manager executable path")
    p.add_argument("--instance", help="Optional agent-manager --instance ID")
    p.add_argument("--revive-subcommand", default="revive", help="agent-manager revive subcommand (default: revive)")
    p.add_argument("--json", action="store_true", help="Emit JSON output")
    sub = p.add_subparsers(dest="command", required=True)

    st = sub.add_parser("status", help="Read-only human-readable session status scan")
    st.add_argument("--all", action="store_true", help="Include healthy current-version sessions")
    st.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                    help="Emit JSON output (accepted before or after subcommand)")

    cl = sub.add_parser("clean", help="Safely reap orphans and optionally rotate outdated sessions")
    cl.add_argument("--dry-run", action="store_true", help="Show planned actions without sending signals or calling AM")
    cl.add_argument("--revive-idle-mcp", action="store_true", help="Auto kill+revive idle non-protected AM sessions running outdated MCP")
    cl.add_argument("--revive-session", help="Explicitly kill+revive one named AM session")
    cl.add_argument("--allow-working", action="store_true", help="Allow --revive-session even if status is working")
    cl.add_argument("--drop-tmux-session", help="Explicitly close one named outer tmux session (for unwanted SSH-bound old pty-wrap)")
    cl.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                    help="Emit JSON output (accepted before or after subcommand)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    current_root = resolve_current_root(args.current_dir)
    backend = Backend(am_exec=args.am_exec, instance_id=args.instance)
    report = inspect_runtime(backend, current_root=current_root)

    if args.command == "status":
        if args.json:
            payload = {
                "current_root": report["current_root"],
                "manager_awake": report["manager_awake"],
                "counts": report["counts"],
                "items": [
                    i.to_dict() for i in report["items"]
                    if args.all or i.category != "current_healthy"
                ],
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(render_table(report, show_healthy=args.all))
        return 0

    outcome = execute_clean(
        backend,
        report,
        dry_run=args.dry_run,
        revive_idle_mcp=args.revive_idle_mcp,
        revive_session=args.revive_session,
        allow_working=args.allow_working,
        drop_tmux_session=args.drop_tmux_session,
        revive_subcommand=args.revive_subcommand,
    )
    if args.json:
        print(json.dumps({
            "current_root": report["current_root"],
            "counts_before": report["counts"],
            "outcome": outcome,
        }, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(outcome, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
