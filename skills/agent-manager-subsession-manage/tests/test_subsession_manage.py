#!/usr/bin/env python3
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if HERE.name == "tests" else HERE
SCRIPT = ROOT / "subsession_manage.py"
FAKE = HERE / "fake_manager.py"


class ReaperTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="reaper-test-")
        self.dir = Path(self.temp.name)
        self.db = self.dir / "requests.db"
        self.state_path = self.dir / "state.json"
        self.calls_path = self.dir / "calls.jsonl"
        self.scheduler_calls = self.dir / "scheduler.jsonl"
        os.chmod(FAKE, 0o755)
        os.chmod(HERE / "fake_scheduler.py", 0o755)
        self.env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1",
            "SUBSESSION_MANAGE_MANAGER": str(FAKE),
            "FAKE_MANAGER_STATE": str(self.state_path),
            "FAKE_MANAGER_CALLS": str(self.calls_path),
            "SUBSESSION_MANAGE_SCHEDULER": str(HERE / "fake_scheduler.py"),
            "FAKE_SCHEDULER_CALLS": str(self.scheduler_calls),
        }
        main_session = self.session("main-xxxx", "idle", running=True)
        main_session["name"] = "main-xxxx"
        main_group = self.session("gggggggg", "idle", running=True)
        main_group["group"] = "main"
        hermes = self.session("hhhhhhhh", "idle", running=True)
        hermes["tool"] = "hermes"
        remote = self.session("remote::1111", "idle", running=True)
        self.write_sessions([
            self.session("aaaaaaaa", "idle", running=True),
            self.session("bbbbbbbb", "dead", running=False),
            self.session("dead0001", "dead", running=False),
            self.session("cccccccc", "working", running=True),
            main_session,
            main_group,
            hermes,
            remote,
            self.session("dddddddd", "finished", running=True),
        ])

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def session(session_id, status, running=True, tool="opencode"):
        return {"id": session_id, "name": "test-" + session_id, "status": status,
                "running": running, "archived": False, "self": False,
                "tool": tool, "agent_session_id": "agent-" + session_id}

    def write_sessions(self, rows):
        self.state_path.write_text(json.dumps({"sessions": rows}))

    def run_reaper(self, *args, check=True):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--db", str(self.db), *args],
            capture_output=True, text=True, env=self.env, timeout=30,
        )
        if check and result.returncode:
            self.fail(f"reaper {args} failed: {result.returncode}\n{result.stdout}\n{result.stderr}")
        return result

    def calls(self):
        if not self.calls_path.exists():
            return []
        return [json.loads(line) for line in self.calls_path.read_text().splitlines()]

    def add(self, session_id, *extra, check=True):
        return self.run_reaper("add", "--session", session_id, "--reason", "test",
                               "--requested-by", "unittest", *extra, check=check)

    def test_add_and_kill_exact_session(self):
        self.add("aaaaaaaa")
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [{"command": "kill", "session": "aaaaaaaa"}])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["session"], "aaaaaaaa")
        self.assertEqual(out[0]["state"], "done")

    def test_dead_session_is_already_stopped(self):
        self.add("bbbbbbbb")
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["result"], "already-stopped")

    def test_working_is_refused_at_add(self):
        result = self.add("cccccccc", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("working", result.stdout)

    def test_main_is_refused_at_add(self):
        result = self.add("main-xxxx", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("protected", result.stdout)

    def test_main_group_is_refused_at_add(self):
        result = self.add("gggggggg", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("protected", result.stdout)

    def test_hermes_is_refused(self):
        result = self.add("hhhhhhhh", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("hermes-excluded", result.stdout)

    def test_non_hermes_local_tools_allowed(self):
        self.write_sessions([
            self.session("iiiiiiii", "idle", tool="antigravity"),
            self.session("jjjjjjjj", "idle", tool="copilot"),
        ])
        self.add("iiiiiiii")
        self.add("jjjjjjjj")
        self.run_reaper("run", "--once", "--max", "2")
        self.assertEqual([call["session"] for call in self.calls()], ["iiiiiiii", "jjjjjjjj"])

    def test_remote_session_is_refused(self):
        result = self.add("remote::1111", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("remote-session", result.stdout)

    def test_main_id_stays_protected_after_rename(self):
        result = self.add("main-xxxx", check=False)
        self.assertEqual(result.returncode, 2)
        renamed = self.session("main-xxxx", "idle", running=True)
        renamed["name"] = "renamed-session"
        self.write_sessions([renamed])
        result = self.add("main-xxxx", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("main-session", result.stdout)

    def test_explicit_protect_blocks_worker(self):
        self.add("aaaaaaaa")
        self.run_reaper("protect", "--session", "aaaaaaaa", "--reason", "user-main")
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["state"], "refused")
        self.assertIn("user-main", out[0]["last_error"])

    def test_unknown_is_refused(self):
        result = self.add("ffffffff", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown-session", result.stdout)

    def test_starting_requires_flag(self):
        self.write_sessions([self.session("eeeeeeee", "starting", running=True)])
        result = self.add("eeeeeeee", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("starting-needs-allow-starting", result.stdout)
        self.add("eeeeeeee", "--allow-starting")
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [{"command": "kill", "session": "eeeeeeee"}])

    def test_working_becomes_idle_before_run(self):
        self.add("aaaaaaaa")
        self.write_sessions([self.session("aaaaaaaa", "working", running=True)])
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["state"], "pending")
        self.assertEqual(out[0]["last_error"], "working")

    def test_dry_run_does_not_kill(self):
        self.add("aaaaaaaa")
        self.run_reaper("run", "--once", "--dry-run")
        self.assertEqual(self.calls(), [])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["state"], "pending")

    def test_expired_request(self):
        self.add("aaaaaaaa", "--ttl", "60")
        con = sqlite3.connect(self.db)
        con.execute("UPDATE requests SET expires_at=0")
        con.commit()
        con.close()
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["state"], "expired")

    def test_duplicate_pending_refused(self):
        self.add("aaaaaaaa")
        result = self.add("aaaaaaaa", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("already-pending", result.stdout)

    def test_cancel(self):
        self.add("aaaaaaaa")
        self.run_reaper("cancel", "--session", "aaaaaaaa")
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["state"], "cancelled")

    def test_schedule_only_while_pending(self):
        self.add("aaaaaaaa")
        self.run_reaper("run", "--once", "--schedule-next")
        # kill succeeded and the queue is empty, so no next run is armed.
        self.assertFalse(self.scheduler_calls.exists())
        self.add("dddddddd")
        # Make the session not eligible so the request remains pending and a
        # next one-shot run is armed.
        self.write_sessions([self.session("dddddddd", "working", running=True)])
        self.run_reaper("run", "--once", "--schedule-next")
        self.assertTrue(self.scheduler_calls.exists())
        armed = [json.loads(line) for line in self.scheduler_calls.read_text().splitlines()]
        self.assertTrue(armed and any("run" in line.get("args", []) for line in armed))

    def test_max_per_run_and_resume(self):
        for index in range(4):
            sid = f"{index + 1:08x}"
            self.write_sessions([self.session(sid, "idle", running=True)])
            self.add(sid)
        # add() rewrites the fake state each time; restore all four rows.
        rows = [self.session(f"{index + 1:08x}", "idle", running=True) for index in range(4)]
        self.write_sessions(rows)
        self.run_reaper("run", "--once", "--max", "2")
        self.assertEqual(len(self.calls()), 2)
        pending = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(sum(1 for row in pending if row["state"] == "pending"), 2)
        self.run_reaper("run", "--once", "--max", "2")
        self.assertEqual(len(self.calls()), 4)
        self.assertEqual(sum(1 for row in json.loads(self.run_reaper("list", "--json").stdout)
                             if row["state"] == "pending"), 0)

    def test_worker_lock_is_nonblocking(self):
        import fcntl
        self.add("aaaaaaaa")
        lock_path = self.db.with_suffix(".lock")
        with lock_path.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_reaper("run", "--once")
        payload = json.loads(result.stdout)
        self.assertTrue(payload.get("busy"))
        self.assertEqual(self.calls(), [])

    def test_identity_change_is_refused(self):
        self.add("aaaaaaaa")
        self.write_sessions([self.session("aaaaaaaa", "idle", running=True) | {
            "agent_session_id": "different-agent"}])
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [])
        out = json.loads(self.run_reaper("list", "--json").stdout)
        self.assertEqual(out[0]["state"], "refused")

    def test_archive_after_kill(self):
        self.add("aaaaaaaa", "--archive")
        self.run_reaper("run", "--once")
        self.assertEqual(self.calls(), [
            {"command": "kill", "session": "aaaaaaaa"},
            {"command": "archive", "session": "aaaaaaaa"},
        ])

    def test_not_due_request_keeps_scheduling(self):
        self.add("aaaaaaaa")
        con = sqlite3.connect(self.db)
        con.execute("UPDATE requests SET next_attempt_at=?", (__import__("time").time() + 3600,))
        con.commit()
        con.close()
        result = self.run_reaper("run", "--once", "--schedule-next")
        payload = json.loads(result.stdout)
        self.assertEqual(payload["pending"], 1)
        self.assertTrue(payload["scheduled"])
        self.assertTrue(self.scheduler_calls.exists())

    def test_archive_finished_without_kill(self):
        self.run_reaper("archive", "--session", "bbbbbbbb")
        self.assertEqual(self.calls(), [{"command": "archive", "session": "bbbbbbbb"}])
        state = json.loads(self.state_path.read_text())
        self.assertTrue(next(x for x in state["sessions"] if x["id"] == "bbbbbbbb")["archived"])

    def test_archive_idle_requires_kill_if_running(self):
        result = self.run_reaper("archive", "--session", "aaaaaaaa", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])
        result = self.run_reaper("archive", "--session", "aaaaaaaa", "--kill-if-running")
        self.assertEqual(result.returncode, 0)
        self.assertEqual([c["command"] for c in self.calls()], ["kill", "archive"])

    def test_archive_running_finished_requires_kill_if_running(self):
        result = self.run_reaper("archive", "--session", "dddddddd", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])
        result = self.run_reaper("archive", "--session", "dddddddd", "--kill-if-running")
        self.assertEqual(result.returncode, 0)
        self.assertEqual([c["command"] for c in self.calls()], ["kill", "archive"])

    def test_archive_working_refused_even_with_kill_flag(self):
        result = self.run_reaper("archive", "--session", "cccccccc", "--kill-if-running", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_archive_multiple_finished(self):
        self.run_reaper("archive", "--session", "bbbbbbbb", "--session", "dead0001")
        self.assertEqual([c["command"] for c in self.calls()], ["archive", "archive"])
        self.assertEqual([c["session"] for c in self.calls()], ["bbbbbbbb", "dead0001"])

    def test_archive_refuses_main_and_working(self):
        result = self.run_reaper("archive", "--session", "main-xxxx", check=False)
        self.assertEqual(result.returncode, 2)
        result = self.run_reaper("archive", "--session", "cccccccc", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_archive_already_archived_is_skipped(self):
        state = json.loads(self.state_path.read_text())
        next(x for x in state["sessions"] if x["id"] == "bbbbbbbb")["archived"] = True
        self.state_path.write_text(json.dumps(state))
        result = self.run_reaper("archive", "--session", "bbbbbbbb")
        self.assertEqual(result.returncode, 0)
        self.assertIn("already-archived", result.stdout)
        self.assertEqual(self.calls(), [])

    def test_arm_empty_queue_does_not_schedule(self):
        result = self.run_reaper("arm")
        payload = json.loads(result.stdout)
        self.assertFalse(payload["armed"])
        self.assertFalse(self.scheduler_calls.exists())

    def test_arm_pending_schedules_one_shot(self):
        self.add("aaaaaaaa")
        result = self.run_reaper("arm")
        payload = json.loads(result.stdout)
        self.assertTrue(payload["armed"])
        self.assertTrue(self.scheduler_calls.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
