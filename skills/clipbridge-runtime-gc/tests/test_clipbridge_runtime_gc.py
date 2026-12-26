"""Offline unit tests for clipbridge_runtime_gc.py using fake /proc, tmux & AM."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

_THIS_DIR = Path(__file__).resolve().parent
_SCRIPT_CANDIDATES = (
    _THIS_DIR.parent / "tools" / "clipbridge_runtime_gc.py",
    _THIS_DIR.parent / "scripts" / "clipbridge_runtime_gc.py",
)
SCRIPT = next((p for p in _SCRIPT_CANDIDATES if p.is_file()), _SCRIPT_CANDIDATES[0])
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

    def make_release_layout(self, old_deploy=8000.0, cur_deploy=9000.0):
        base = self.root / "lib" / "clipbridge"
        versions = base / "versions"
        old = versions / "old_release"
        cur = versions / "cur_release"
        for rel in (old, cur):
            (rel / "clipbridge_server").mkdir(parents=True)
            (rel / "clipbridge_server" / "mcp_stdio.py").write_text("# mcp\n")
            (rel / "clipbridge_server" / "pty_wrapper.py").write_text("# pty\n")
            (rel / "clipbridge-pty-wrap").write_text("#!/usr/bin/python3\n")
        current = base / "current"
        current.symlink_to(cur)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        pty_link = bin_dir / "clipbridge-pty-wrap"
        pty_link.symlink_to(current / "clipbridge-pty-wrap")
        os.utime(old, (old_deploy, old_deploy))
        os.utime(cur, (cur_deploy, cur_deploy))
        return {
            "base": base, "versions": versions, "old": old, "cur": cur,
            "current": current, "pty_link": pty_link,
            "mcp_current": str(current / "clipbridge_server" / "mcp_stdio.py"),
            "old_direct_mcp": str(old / "clipbridge_server" / "mcp_stdio.py"),
            "cur_direct_mcp": str(cur / "clipbridge_server" / "mcp_stdio.py"),
            "old_deploy": old_deploy, "cur_deploy": cur_deploy,
        }

    def test_symlink_launch_version_uses_process_start_time(self):
        layout = self.make_release_layout(old_deploy=8000.0, cur_deploy=9000.0)
        cur = layout["cur"]
        link_mcp = layout["mcp_current"]
        pty_link = str(layout["pty_link"])

        # Old process launched through mutable `current` / `~/.local/bin` symlinks
        for path in (link_mcp, pty_link):
            status, label = gc.evaluate_version(path, cur, proc_start_epoch=8500.0)
            self.assertEqual(status, "outdated", label)
            self.assertEqual(label, gc.redact_home(path))
        # Process launched after the current release was deployed stays current
        for path in (link_mcp, pty_link):
            status, _ = gc.evaluate_version(path, cur, proc_start_epoch=9100.0)
            self.assertEqual(status, "current")
        # Direct version directory paths do not depend on symlinks/timestamps
        self.assertEqual(
            gc.evaluate_version(layout["old_direct_mcp"], cur, proc_start_epoch=9100.0)[0],
            "outdated",
        )
        self.assertEqual(
            gc.evaluate_version(layout["cur_direct_mcp"], cur, proc_start_epoch=7000.0)[0],
            "current",
        )
        # Missing process start time -> fail-closed unknown
        self.assertEqual(gc.evaluate_version(link_mcp, cur, proc_start_epoch=None)[0], "unknown")
        # History boundary: old release dir pruned before process start -> unknown, not current
        shutil.rmtree(layout["old"])
        self.assertEqual(
            gc.evaluate_version(link_mcp, cur, proc_start_epoch=8500.0)[0],
            "unknown",
        )
        # Missing current release timestamp -> fail-closed unknown
        os.utime(cur, (0, 0))
        self.assertEqual(
            gc.evaluate_version(link_mcp, cur, proc_start_epoch=9100.0)[0],
            "unknown",
        )

    def test_symlink_classification_and_unknown_fail_closed(self):
        # now=100000, uptime=1000s, clk_tck=100 => start_epoch = 99000 + ticks/100
        layout = self.make_release_layout(old_deploy=99300.0, cur_deploy=99700.0)
        link_mcp = layout["mcp_current"]
        pty_link = str(layout["pty_link"])
        cur = layout["cur"]

        procs = {
            10: self.proc(10, 1, "tmux: server"),
            20: self.proc(20, 1, "tmux: server"),
            # Old idle MCP started between old and current release deployment
            100: self.proc(100, 10, "opencode"),
            101: self.proc(101, 100, "python3", start=40000, argv=("python3", link_mcp)),
            # Current MCP started after current release deployment
            200: self.proc(200, 10, "opencode"),
            201: self.proc(201, 200, "python3", start=80000, argv=("python3", link_mcp)),
            # Unknown-version idle MCP started before any remaining release dir
            300: self.proc(300, 10, "opencode"),
            301: self.proc(301, 300, "python3", start=10000, argv=("python3", link_mcp)),
            # Unknown-version ppid=1 pty_wrap must not be auto-reaped
            600: self.proc(600, 1, "python3", start=10000, argv=("python3", pty_link)),
            # Old ssh-bound pty_wrap via ~/.local/bin symlink
            700: self.proc(700, 1, "sshd-session"),
            701: self.proc(701, 700, "bash"),
            702: self.proc(702, 701, "python3", start=40000, argv=("python3", pty_link)),
            703: self.proc(703, 702, "tmux: client"),
            # Old pty_wrap serving a protected AM session pane
            450: self.proc(450, 10, "python3", start=40000, argv=("python3", pty_link)),
        }
        am_sock = Path("/tmp/tmux-1000/agentmgr")
        outer_sock = Path("/tmp/tmux-1000/default")
        backend = FakeBackend(
            sessions={
                "sid_old": {"id": "sid_old", "name": "worker-old", "group": "clipbridge", "status": "idle", "running": True, "archived": False},
                "sid_cur": {"id": "sid_cur", "name": "worker-cur", "group": "clipbridge", "status": "idle", "running": True, "archived": False},
                "sid_unk": {"id": "sid_unk", "name": "worker-unknown", "group": "clipbridge", "status": "idle", "running": True, "archived": False},
                "sid_main": {"id": "sid_main", "name": "main-initiator", "group": "clipbridge", "status": "idle", "running": True, "archived": False},
            },
            panes={
                str(am_sock): {
                    100: {"session_name": "am_sid_old", "window_name": "main", "pane_id": "%1"},
                    200: {"session_name": "am_sid_cur", "window_name": "main", "pane_id": "%2"},
                    300: {"session_name": "am_sid_unk", "window_name": "main", "pane_id": "%3"},
                    450: {"session_name": "am_sid_main", "window_name": "main", "pane_id": "%4"},
                },
            },
            clients={
                str(outer_sock): {
                    703: {"session_name": "yujun", "window_name": "agent-manager", "pane_id": "%9", "flags": "attached"},
                },
            },
        )
        with patch.dict(os.environ, {}, clear=True):
            report = gc.inspect_runtime(
                backend,
                current_root=cur,
                procs=procs,
                server_sockets={10: am_sock, 20: outer_sock},
                uptime_s=1000.0,
                clk_tck=100,
                now_epoch=100000.0,
            )
        by_pid = {item.pid: item for item in report["items"]}
        self.assertEqual(by_pid[101].version_status, "outdated")
        self.assertEqual(by_pid[101].category, "outdated_idle_mcp")
        self.assertEqual(by_pid[201].version_status, "current")
        self.assertEqual(by_pid[201].category, "current_healthy")
        self.assertEqual(by_pid[301].version_status, "unknown")
        self.assertEqual(by_pid[301].category, "unknown_version_mcp")
        self.assertEqual(by_pid[301].action, "skip_report")
        self.assertEqual(by_pid[301].skip_reason, "version_unknown")
        self.assertEqual(by_pid[702].version_status, "outdated")
        self.assertEqual(by_pid[702].category, "outdated_ssh_pty_wrap")
        self.assertTrue(by_pid[702].ssh_bound)
        self.assertEqual(by_pid[702].session_name, "yujun")
        self.assertEqual(by_pid[702].window_name, "agent-manager")
        self.assertEqual(by_pid[702].action, "manual_session_action")
        self.assertEqual(by_pid[600].version_status, "unknown")
        self.assertEqual(by_pid[600].category, "unknown_version_pty_wrap")
        self.assertEqual(by_pid[600].action, "skip_report")
        self.assertEqual(by_pid[600].skip_reason, "version_unknown")
        self.assertEqual(by_pid[450].version_status, "outdated")
        self.assertEqual(by_pid[450].category, "outdated_ssh_pty_wrap")
        self.assertEqual(by_pid[450].session_name, "main-initiator")
        self.assertEqual(by_pid[450].session_source, "agent_manager")
        self.assertEqual(by_pid[450].group, "clipbridge")
        self.assertEqual(by_pid[450].status, "idle")
        self.assertTrue(by_pid[450].protected)
        self.assertEqual(by_pid[450].skip_reason, "protected_main")
        self.assertEqual(by_pid[450].action, "manual_session_action")

        # Dry-run: zero signals/AM/tmux, unknown items never scheduled
        with patch.object(gc, "_terminate_verified") as term:
            dry = gc.execute_clean(backend, report, dry_run=True, revive_idle_mcp=True)
        term.assert_not_called()
        self.assertEqual(backend.calls, [])
        self.assertEqual(dry["reaped"], [])
        self.assertEqual([row["session_name"] for row in dry["revived"]], ["worker-old"])

        # Real run touches only the outdated idle session; unknown items stay untouched
        with patch.object(gc, "_terminate_verified") as term:
            out = gc.execute_clean(backend, report, dry_run=False, revive_idle_mcp=True)
        term.assert_not_called()
        self.assertEqual(backend.calls, [("kill", "sid_old"), ("revive", "sid_old")])
        self.assertEqual(out["reaped"], [])
        skipped = {row["session_name"] for row in out["skipped_attention"]}
        self.assertIn("worker-unknown", skipped)
        self.assertIn("main-initiator", skipped)

    def test_cli_json_flag_position_equivalent(self):
        item = gc.RuntimeItem(
            kind="mcp_stdio", pid=4321, ppid=1, starttime_ticks=1, age_s=10,
            version_status="current", script_label="~/clipbridge/mcp_stdio.py",
            category="current_healthy", action="keep",
            session_name="worker-sample", session_source="agent_manager",
        )
        report = {
            "current_root": "~/.local/lib/clipbridge/versions/cur",
            "manager_awake": True,
            "counts": {"current_healthy": 1},
            "items": [item],
        }

        def run_main(argv):
            stdout = io.StringIO()
            with patch.object(gc, "resolve_current_root", return_value=Path("/tmp/current")), \
                    patch.object(gc, "inspect_runtime", return_value=report), \
                    contextlib.redirect_stdout(stdout):
                rc = gc.main(argv)
            return rc, stdout.getvalue()

        rc1, out1 = run_main(["status", "--json"])
        rc2, out2 = run_main(["--json", "status"])
        self.assertEqual((rc1, rc2), (0, 0))
        self.assertEqual(json.loads(out1), json.loads(out2))
        self.assertIsInstance(json.loads(out1)["items"], list)

        rc3, out3 = run_main(["status", "--json", "--all"])
        rc4, out4 = run_main(["--json", "status", "--all"])
        self.assertEqual((rc3, rc4), (0, 0))
        self.assertEqual(json.loads(out3), json.loads(out4))
        self.assertEqual(json.loads(out3)["items"][0]["session_name"], "worker-sample")

        rc5, out5 = run_main(["clean", "--dry-run", "--revive-idle-mcp", "--json"])
        rc6, out6 = run_main(["--json", "clean", "--dry-run", "--revive-idle-mcp"])
        rc7, out7 = run_main(["clean", "--json", "--dry-run", "--revive-idle-mcp"])
        self.assertEqual((rc5, rc6, rc7), (0, 0, 0))
        self.assertEqual(json.loads(out5), json.loads(out6))
        self.assertEqual(json.loads(out5), json.loads(out7))
        self.assertTrue(json.loads(out5)["outcome"]["dry_run"])

        parser = gc.build_parser()
        for argv in (
            ["status", "--json"],
            ["--json", "status"],
            ["status", "--all", "--json"],
            ["--json", "status", "--all"],
            ["clean", "--dry-run", "--revive-idle-mcp", "--json"],
            ["--json", "clean", "--dry-run", "--revive-idle-mcp"],
            ["clean", "--revive-idle-mcp", "--json"],
            ["--json", "clean", "--revive-idle-mcp"],
        ):
            with self.subTest(argv=argv):
                self.assertTrue(parser.parse_args(argv).json)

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

    def test_outdated_pty_wrap_notes_distinguish_ssh_and_local_terminal(self):
        # ssh_bound=True: ppid>1 under sshd chain still reports active SSH binding.
        # ssh_bound=False: ppid>1 (local desktop terminal) reports active local terminal.
        procs = {
            700: self.proc(700, 1, "sshd-session"),
            701: self.proc(701, 700, "bash"),
            702: self.proc(702, 701, "python3", argv=("python3", self.old_pty)),
            800: self.proc(800, 1, "bash"),
            801: self.proc(801, 800, "python3", argv=("python3", self.old_pty)),
        }
        report = gc.inspect_runtime(
            FakeBackend(),
            current_root=self.cur,
            procs=procs,
            server_sockets={},
            uptime_s=1000.0,
            clk_tck=100,
        )
        by_pid = {item.pid: item for item in report["items"]}
        ssh_item = by_pid[702]
        self.assertEqual(ssh_item.version_status, "outdated")
        self.assertEqual(ssh_item.category, "outdated_ssh_pty_wrap")
        self.assertTrue(ssh_item.ssh_bound)
        self.assertEqual(ssh_item.action, "manual_session_action")
        self.assertIn("绑定活跃 SSH", ssh_item.note)

        local_item = by_pid[801]
        self.assertEqual(local_item.version_status, "outdated")
        self.assertEqual(local_item.category, "outdated_ssh_pty_wrap")
        self.assertGreater(local_item.ppid, 1)
        self.assertFalse(local_item.ssh_bound)
        self.assertEqual(local_item.action, "manual_session_action")
        self.assertEqual(local_item.skip_reason, "outdated_pty_wrap")
        self.assertIn("活跃本机终端", local_item.note)
        self.assertIn("直接杀会关闭终端", local_item.note)
        self.assertIn("不自动杀死", local_item.note)
        self.assertIn("detach tmux", local_item.note)
        self.assertIn("关闭旧窗口", local_item.note)
        self.assertIn("重开终端", local_item.note)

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

    def test_am_cli_contract_and_failure_paths(self):
        # Real CLI contract: snapshot --json returns sessions as a list with
        # manager_awake/version/groups/terminals; kill/revive take <session-id>
        # before --json, and the optional --instance precedes the subcommand.
        calls = []

        def fake_run(argv, timeout=5.0):
            calls.append(list(argv))
            if argv[1:] == ["snapshot", "--json"]:
                return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({
                    "manager_awake": True,
                    "version": 1,
                    "groups": [],
                    "terminals": [],
                    "sessions": [{
                        "id": "sid_real_shape", "name": "worker-real", "tool": "opencode",
                        "group": "clipbridge", "status": "idle", "running": True,
                        "archived": False,
                    }],
                }), stderr="")
            if argv[1:3] in (["kill", "sid_real_shape"], ["revive", "sid_real_shape"]):
                return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="fail")

        backend = gc.Backend()
        with patch.object(gc, "_run_cmd", side_effect=fake_run):
            snap = backend.am_snapshot()
            self.assertTrue(snap["manager_awake"])
            self.assertEqual(snap["sessions"]["sid_real_shape"]["name"], "worker-real")
            self.assertEqual(backend.am_kill("sid_real_shape"), (True, "ok"))
            self.assertEqual(backend.am_revive("sid_real_shape"), (True, "ok"))
        self.assertEqual(calls, [
            ["agent-manager", "snapshot", "--json"],
            ["agent-manager", "kill", "sid_real_shape", "--json"],
            ["agent-manager", "revive", "sid_real_shape", "--json"],
        ])

        # Failure paths fail closed: non-zero exit, malformed JSON, exec error.
        failing = subprocess.CompletedProcess(["agent-manager"], 3, stdout="{}", stderr="boom")
        with patch.object(gc, "_run_cmd", return_value=failing):
            self.assertEqual(backend.am_kill("sid_x"), (False, "kill_exit_3"))
            self.assertEqual(backend.am_revive("sid_x"), (False, "revive_exit_3"))
        bad_json = subprocess.CompletedProcess(["agent-manager"], 0, stdout="{not-json", stderr="")
        with patch.object(gc, "_run_cmd", return_value=bad_json):
            self.assertEqual(backend.am_snapshot(), {"manager_awake": False, "sessions": {}})
        with patch.object(gc, "_run_cmd", side_effect=OSError("missing")):
            self.assertEqual(backend.am_snapshot(), {"manager_awake": False, "sessions": {}})
            self.assertEqual(backend.am_kill("sid_x"), (False, "kill_exec_error:OSError"))
            self.assertEqual(backend.am_revive("sid_x"), (False, "revive_exec_error:OSError"))

        inst_calls = []
        with patch.object(gc, "_run_cmd", side_effect=lambda argv, timeout=5.0: (
                inst_calls.append(list(argv)) or failing)):
            gc.Backend(instance_id="inst-a").am_revive("sid_x")
        self.assertEqual(
            inst_calls,
            [["agent-manager", "--instance", "inst-a", "revive", "sid_x", "--json"]],
        )

    def test_run_cmd_forwards_user_bus_env_without_leaking_other_vars(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = list(argv)
            captured.update(kwargs)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with patch.dict(os.environ, {
            "PATH": "/custom/bin:/usr/bin",
            "XDG_RUNTIME_DIR": "/run/user/4242",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/4242/bus",
            "SECRET_TOKEN": "must-not-leak",
            "AGENT_MANAGER_SESSION_ID": "sid_should_not_leak",
        }, clear=True), patch.object(gc.subprocess, "run", side_effect=fake_run):
            proc = gc._run_cmd(["agent-manager", "snapshot", "--json"])
        self.assertEqual(proc.returncode, 0)
        env = captured["env"]
        self.assertEqual(env["PATH"], "/custom/bin:/usr/bin")
        self.assertEqual(env["LC_ALL"], "C")
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/4242")
        self.assertEqual(
            env["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/4242/bus")
        self.assertNotIn("SECRET_TOKEN", env)
        self.assertNotIn("AGENT_MANAGER_SESSION_ID", env)

    def test_run_cmd_omits_bus_env_when_unavailable(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured.update(kwargs)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with patch.dict(os.environ, {
            "PATH": "/usr/bin:/bin", "HOME": "/tmp/home",
        }, clear=True), \
                patch.object(gc.os, "getuid", return_value=999999), \
                patch.object(gc.subprocess, "run", side_effect=fake_run):
            gc._run_cmd(["agent-manager", "snapshot", "--json"])
        env = captured["env"]
        self.assertNotIn("XDG_RUNTIME_DIR", env)
        self.assertNotIn("DBUS_SESSION_BUS_ADDRESS", env)


if __name__ == "__main__":
    unittest.main(verbosity=2)
