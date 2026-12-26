"""Offline unit tests for clipbridge_runtime_gc.py using fake /proc, tmux & AM."""
import importlib.util
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "clipbridge_runtime_gc.py"
spec = importlib.util.spec_from_file_location("clipbridge_runtime_gc", SCRIPT)
gc = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules["clipbridge_runtime_gc"] = gc
spec.loader.exec_module(gc)


class FakeBackend:
    def __init__(self, sessions=None, panes=None, clients=None):
        self.sessions = {k: dict(v) for k, v in (sessions or {}).items()}
        self.panes = panes or {}
        self.clients = clients or {}
        self.calls = []
        self.fail_kill = set()
        self.fail_revive = set()

    def am_snapshot(self):
        return {"manager_awake": True, "sessions": {k: dict(v) for k, v in self.sessions.items()}}

    def am_kill(self, sid):
        self.calls.append(("kill", sid))
        if sid in self.fail_kill:
            return False, "kill_failed"
        self.sessions[sid]["running"] = False
        self.sessions[sid]["status"] = "dead"
        return True, "ok"

    def am_revive(self, sid, revive_subcommand="revive"):
        self.calls.append((revive_subcommand, sid))
        if sid in self.fail_revive:
            return False, "revive_failed"
        self.sessions[sid]["running"] = True
        self.sessions[sid]["status"] = "idle"
        return True, "ok"

    def tmux_panes(self, sock):
        return self.panes.get(str(sock), {})

    def tmux_clients(self, sock):
        return self.clients.get(str(sock), {})

    def tmux_kill_session(self, sock, name):
        self.calls.append(("tmux_kill_session", str(sock), name))
        return True, "ok"


class RuntimeGcTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cur = self.root / "releases" / "new_ver"
        self.old = self.root / "releases" / "old_ver"
        for base in (self.cur, self.old):
            (base / "linux" / "clipbridge_server").mkdir(parents=True)
            (base / "linux" / "clipbridge_server" / "mcp_stdio.py").write_text("# mcp\n")
            (base / "linux" / "clipbridge_server" / "pty_wrapper.py").write_text("# pty\n")
        self.cur_mcp = str(self.cur / "linux/clipbridge_server/mcp_stdio.py")
        self.old_mcp = str(self.old / "linux/clipbridge_server/mcp_stdio.py")
        self.cur_pty = str(self.cur / "linux/clipbridge_server/pty_wrapper.py")
        self.old_pty = str(self.old / "linux/clipbridge_server/pty_wrapper.py")

    def proc(self, pid, ppid, comm, start=1000, argv=()):
        return gc.ProcRecord(
            pid=pid, ppid=ppid, pgrp=pid, session=pid, tty_nr=0,
            state="S", comm=comm, starttime_ticks=start, argv=tuple(argv),
        )

    def test_classify_and_translate_sessions(self):
        # Tmux servers
        procs = {
            # AM tmux server (pid 10)
            10: self.proc(10, 1, "tmux: server"),
            # Outer tmux server (pid 20)
            20: self.proc(20, 1, "tmux: server"),
            # 1. Idle outdated AM session "worker-docs" (sid_idle)
            100: self.proc(100, 10, "opencode"),
            101: self.proc(101, 100, "python3", argv=("python3", self.old_mcp)),
            # 2. Working outdated AM session "worker-build" (sid_busy)
            200: self.proc(200, 10, "opencode"),
            201: self.proc(201, 200, "python3", argv=("python3", self.old_mcp)),
            # 3. Protected main session "main-initiator" (sid_main)
            300: self.proc(300, 10, "opencode"),
            301: self.proc(301, 300, "python3", argv=("python3", self.old_mcp)),
            # 4. Archived AM session stale MCP "old-task" (sid_arch)
            400: self.proc(400, 10, "opencode"),
            401: self.proc(401, 400, "python3", argv=("python3", self.old_mcp)),
            # 5. Healthy current AM session "worker-new" (sid_cur)
            500: self.proc(500, 10, "opencode"),
            501: self.proc(501, 500, "python3", argv=("python3", self.cur_mcp)),
            # 6. Orphan ppid=1 pty_wrap + child tmux client attached to outer tmux "stale-win"
            600: self.proc(600, 1, "python3", argv=("python3", self.old_pty)),
            601: self.proc(601, 600, "tmux: client"),
            # 7. Active SSH-bound outdated pty_wrap attached to outer tmux "work-ssh"
            700: self.proc(700, 1, "sshd-session"),
            701: self.proc(701, 700, "bash"),
            702: self.proc(702, 701, "python3", argv=("python3", self.old_pty)),
            703: self.proc(703, 702, "tmux: client"),
        }
        am_sock = Path("/tmp/tmux-1000/agentmgr")
        outer_sock = Path("/tmp/tmux-1000/default")
        backend = FakeBackend(
            sessions={
                "sid_idle": {"id": "sid_idle", "name": "worker-docs", "group": "clipbridge", "status": "idle", "running": True, "archived": False},
                "sid_busy": {"id": "sid_busy", "name": "worker-build", "group": "clipbridge", "status": "working", "running": True, "archived": False},
                "sid_main": {"id": "sid_main", "name": "main-initiator", "group": "clipbridge", "status": "idle", "running": True, "archived": False},
                "sid_arch": {"id": "sid_arch", "name": "old-task", "group": "clipbridge", "status": "dead", "running": False, "archived": True},
                "sid_cur": {"id": "sid_cur", "name": "worker-new", "group": "clipbridge", "status": "idle", "running": True, "archived": False},
            },
            panes={
                str(am_sock): {
                    100: {"session_name": "am_sid_idle", "window_name": "main", "pane_id": "%1"},
                    200: {"session_name": "am_sid_busy", "window_name": "main", "pane_id": "%2"},
                    300: {"session_name": "am_sid_main", "window_name": "main", "pane_id": "%3"},
                    400: {"session_name": "am_sid_arch", "window_name": "main", "pane_id": "%4"},
                    500: {"session_name": "am_sid_cur", "window_name": "main", "pane_id": "%5"},
                },
            },
            clients={
                str(outer_sock): {
                    601: {"session_name": "stale-win", "window_name": "bash", "pane_id": "%184", "flags": "attached"},
                    703: {"session_name": "work-ssh", "window_name": "am", "pane_id": "%184", "flags": "attached"},
                },
            },
        )
        with patch.dict(os.environ, {}, clear=True):
            report = gc.inspect_runtime(
                backend,
                current_root=self.cur,
                procs=procs,
                server_sockets={10: am_sock, 20: outer_sock},
                uptime_s=2000.0,
                clk_tck=100,
            )

        by_pid = {item.pid: item for item in report["items"]}
        self.assertEqual(by_pid[101].category, "outdated_idle_mcp")
        self.assertEqual(by_pid[101].session_name, "worker-docs")
        self.assertEqual(by_pid[201].category, "outdated_busy_or_protected_mcp")
        self.assertEqual(by_pid[201].skip_reason, "status_working")
        self.assertEqual(by_pid[301].category, "outdated_busy_or_protected_mcp")
        self.assertTrue(by_pid[301].protected)
        self.assertEqual(by_pid[301].skip_reason, "protected_main")
        self.assertEqual(by_pid[401].category, "orphan_or_dead_mcp")
        self.assertEqual(by_pid[401].action, "auto_reap")
        self.assertEqual(by_pid[501].category, "current_healthy")
        self.assertEqual(by_pid[600].category, "orphan_pty_wrap")
        self.assertEqual(by_pid[600].session_name, "stale-win")
        self.assertEqual(by_pid[600].child_pids, [(601, 1000)])
        self.assertEqual(by_pid[702].category, "outdated_ssh_pty_wrap")
        self.assertTrue(by_pid[702].ssh_bound)
        self.assertEqual(by_pid[702].session_name, "work-ssh")
        self.assertEqual(by_pid[702].action, "manual_session_action")

        # Dry-run sends zero signals and makes zero AM/tmux mutations
        with patch.object(gc, "_terminate_verified") as term:
            dry = gc.execute_clean(backend, report, dry_run=True, revive_idle_mcp=True)
        term.assert_not_called()
        self.assertEqual(backend.calls, [])
        self.assertEqual(len(dry["reaped"]), 2)
        self.assertEqual(len(dry["revived"]), 1)
        self.assertEqual(dry["revived"][0]["session_name"], "worker-docs")

        # Real run reaps only 401 and (601, 600), revives only sid_idle, never touches 702/201/301
        reaped_batches = []
        def fake_term(targets):
            reaped_batches.append(targets)
            return {"signaled": [t[0] for t in targets], "escalated_sigkill": [], "skipped_identity_changed": [], "remaining": [], "ok": True}

        with patch.object(gc, "_terminate_verified", side_effect=fake_term):
            out = gc.execute_clean(backend, report, dry_run=False, revive_idle_mcp=True)

        self.assertEqual(reaped_batches, [[(401, 1000, False)], [(601, 1000, False), (600, 1000, True)]])
        self.assertEqual(backend.calls, [("kill", "sid_idle"), ("revive", "sid_idle")])
        self.assertEqual(out["revived"], [{"session_name": "worker-docs", "ok": True, "action": "kill_and_revive"}])
        skipped_names = {row["session_name"] for row in out["skipped_attention"]}
        self.assertEqual(skipped_names, {"worker-build", "main-initiator", "work-ssh"})

        # Explicit drop_tmux_session targets only named outer tmux session
        out_drop = gc.execute_clean(backend, report, dry_run=False, drop_tmux_session="work-ssh")
        self.assertIn(("tmux_kill_session", str(outer_sock), "work-ssh"), backend.calls)
        self.assertTrue(out_drop["dropped_tmux"][0]["ok"])

    def test_identity_guard_skips_reused_pid(self):
        fake_rec = self.proc(999, 1, "python3", start=2000)
        with patch.object(gc, "_read_proc_stat", return_value=fake_rec), \
                patch.object(gc.os, "kill") as os_kill:
            res = gc._terminate_verified([(999, 1000, True)])
        os_kill.assert_not_called()
        self.assertEqual(res["skipped_identity_changed"], [999])

    def test_caller_session_refuses_explicit_revive(self):
        procs = {
            10: self.proc(10, 1, "tmux: server"),
            100: self.proc(100, 10, "opencode"),
            101: self.proc(101, 100, "python3", argv=("python3", self.old_mcp)),
        }
        am_sock = Path("/tmp/tmux-1000/agentmgr")
        backend = FakeBackend(
            sessions={"sid_self": {"id": "sid_self", "name": "my-worker", "group": "clipbridge", "status": "idle", "running": True, "archived": False}},
            panes={str(am_sock): {100: {"session_name": "am_sid_self", "window_name": "main", "pane_id": "%1"}}},
        )
        with patch.dict(os.environ, {"AGENT_MANAGER_SESSION_ID": "sid_self"}, clear=True):
            report = gc.inspect_runtime(backend, current_root=self.cur, procs=procs, server_sockets={10: am_sock}, uptime_s=500.0, clk_tck=100)
        out = gc.execute_clean(backend, report, dry_run=False, revive_session="my-worker")
        self.assertFalse(out["revived"][0]["ok"])
        self.assertIn("refused_self_or_caller", out["revived"][0]["error"])
        self.assertEqual(backend.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
