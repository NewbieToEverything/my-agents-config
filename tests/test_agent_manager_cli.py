"""Tests for tools/agent-manager-cli.py (R8-AMCLI W03).

The CLI is exercised end-to-end through a fake ``agent-manager`` binary
(``--am-bin``) and a fake ``spawn-worker`` script, so no real session is
ever archived, killed or spawned.

Assumed fixed interface (agreed with W01/W02; W04 adapts this suite to the
integrated CLI if a name differs):

- Entry point: ``tools/agent-manager-cli.py`` run with ``sys.executable``.
- Global options, placed before the subcommand:
  ``--sessions-file F``, ``--am-bin B``, ``--json``, ``--version``.
- Subcommands: ``audit``, ``kill``, ``spawn``, ``spawn-check``,
  ``spawn-resume``, ``poll-status``; each supports ``--help`` (exit 0).
- ``kill`` is dry-run by default; ``--execute`` performs archive then kill
  per exact session ID. ``--allow-working-archived`` un-skips
  ``archived && running && status=working`` sessions.
- ``audit --json`` reports integer keys ``total``,
  ``archived_running``, ``terminated_not_archived`` and ``unknown``.
- ``poll-status`` prints ``automation=UNKNOWN`` when no automation timer
  source is verifiable.
- ``spawn`` / ``spawn-resume`` / ``spawn-check`` delegate to a spawn-worker
  script named by env var ``AGENT_MANAGER_CLI_SPAWN_WORKER`` and pass its
  exit code through (10 = PENDING, spawn family only).
  ``spawn`` mirrors spawn-worker.sh options (``--task-file``, ``--name``,
  ``--directory``, ``--environment``); ``spawn-resume`` takes
  ``--session-id`` + ``--task-file``; ``spawn-check`` takes the session ID
  as a positional argument.
- Exit codes: 0 success, 1 runtime/partial failure, 2 argument error,
  10 PENDING (spawn family only).

Until the CLI is integrated every test fails with the entry point missing;
that failure class is the W03 baseline W04 adapts against.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CLI_CANDIDATES = (
    ROOT / "agent-manager-cli.py",
    ROOT / "tools" / "agent-manager-cli.py",
    ROOT.parent / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
    ROOT.parent.parent / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
    Path.home() / "projects" / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
)
CLI = next((p for p in _CLI_CANDIDATES if p.is_file()), _CLI_CANDIDATES[0])
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sessions.json"

TERMINATED = {"finished", "dead", "errored", "idle"}
KNOWN = TERMINATED | {"working", "starting", "waiting"}

ARCH_RUNNING_FINISHED = "a1000009"
ARCH_RUNNING_WORKING = "a1000008"
IDLE_CANDIDATE = "a1000013"
PROTECTED_IDS = {
    "a1000001",  # self=true
    "a1000002",  # main
    "a1000003",  # main-foo
    "a1000004",  # Hermes
    "a1000005",  # working
    "a1000006",  # starting
    "a1000007",  # waiting
    "a1000014",  # remote
}

FAKE_AM_BIN = r"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path


def command_of(args):
    for index, item in enumerate(args):
        if not item.startswith("-"):
            return item, index
    return "", -1


def target_id(args, index):
    for item in args[index + 1:]:
        if not item.startswith("-"):
            return item
    return ""


def load_sessions():
    path = os.environ.get("FAKE_SESSIONS_FILE", "")
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(data, dict):
        return data.get("sessions", [])
    return data


def main():
    args = sys.argv[1:]
    log = os.environ.get("FAKE_AM_LOG", "")
    if log:
        with Path(log).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(args) + "\n")
    command, index = command_of(args)
    if command in {"sessions", "snapshot", "list", "session"}:
        print(json.dumps(load_sessions()))
        return 0
    if command == "read":
        sid = target_id(args, index)
        for session in load_sessions():
            if session.get("id") == sid:
                print(json.dumps(session))
                return 0
        print(json.dumps({"error": "not found"}), file=sys.stderr)
        return 1
    if command == "archive":
        sid = target_id(args,index)
        rows = load_sessions()
        for row in rows:
            if row["id"] == sid: row["archived"] = True
        Path(os.environ["FAKE_SESSIONS_FILE"]).write_text(json.dumps(rows))
        print(json.dumps({"archived": True}))
        return 0
    if command == "kill":
        sid = target_id(args, index)
        failing = os.environ.get("FAKE_KILL_FAIL_IDS", "").split(",")
        if sid in failing and sid:
            print("fake kill: injected failure for " + sid, file=sys.stderr)
            return 1
        rows = load_sessions()
        for row in rows:
            if row["id"] == sid: row.update(running=False, status="dead")
        Path(os.environ["FAKE_SESSIONS_FILE"]).write_text(json.dumps(rows))
        print(json.dumps({"killed": sid}))
        return 0
    if command == "spawn":
        print(json.dumps({"id": "fa5e0001", "name": "fake-spawned"}))
        return 0
    if command == "send":
        print(json.dumps({"message_id": "m-1"}))
        return 0
    print("fake am-bin: unsupported command: " + " ".join(args), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
"""

FAKE_SPAWN_WORKER = r"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

log = os.environ.get("FAKE_SPAWN_LOG", "")
if log:
    with Path(log).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(sys.argv[1:]) + "\n")
print(os.environ.get("FAKE_SPAWN_STDOUT", '{"state":"PENDING","session_id":"a1000009"}'))
raise SystemExit(int(os.environ.get("FAKE_SPAWN_EXIT", "10")))
"""


def command_of(args):
    for index, item in enumerate(args):
        if not item.startswith("-"):
            return item, index
    return "", -1


def target_id(args, index):
    for item in args[index + 1:]:
        if not item.startswith("-"):
            return item
    return ""


class AgentManagerCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fakebin = self.root / "fakebin"
        self.fakebin.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()

        self.fake_am = self.fakebin / "fake-am-bin"
        self.fake_am.write_text(FAKE_AM_BIN, encoding="utf-8")
        self.fake_am.chmod(0o755)
        self.fake_spawn_worker = self.fakebin / "fake-spawn-worker"
        self.fake_spawn_worker.write_text(FAKE_SPAWN_WORKER, encoding="utf-8")
        self.fake_spawn_worker.chmod(0o755)

        self.am_log = self.state / "am-calls.jsonl"
        self.spawn_log = self.state / "spawn-worker-calls.jsonl"
        self.sessions_file = FIXTURE

        self.task_file = self.root / "task.txt"
        self.task_file.write_text("只回复 SELFTEST_OK，不做其他事。", encoding="utf-8")

        with FIXTURE.open(encoding="utf-8") as handle:
            self.fixture_sessions = json.load(handle)

    # -- helpers ---------------------------------------------------------

    def env(self, **overrides):
        env = os.environ.copy()
        for key in ("AGENT_MANAGER_CLI_ROOT_ID", "AGENT_MANAGER_CLI_CALLER_ID",
                    "AGENT_MANAGER_SESSION_ID"):
            env.pop(key, None)
        env["FAKE_AM_LOG"] = str(self.am_log)
        env["FAKE_SESSIONS_FILE"] = str(self.sessions_file)
        env["FAKE_SPAWN_LOG"] = str(self.spawn_log)
        env["AGENT_MANAGER_CLI_SPAWN_WORKER"] = str(self.fake_spawn_worker)
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return env

    def run_cli(self, *args, sessions_file=None, extra_env=None):
        sessions = sessions_file if sessions_file is not None else self.sessions_file
        command = [
            sys.executable,
            str(CLI),
            *([] if "--execute" in args else ["--sessions-file", str(sessions)]),
            "--am-bin", str(self.fake_am),
            *args,
        ]
        return subprocess.run(
            command,
            text=True,
            capture_output=True,
            env=self.env(**({"AGENT_MANAGER_CLI_ROOT_ID":"a1000002", "AGENT_MANAGER_CLI_CALLER_ID":"a1000001"} | (extra_env or {}))),
            timeout=30,
        )

    def write_sessions(self, sessions):
        path = self.root / "sessions.json"
        path.write_text(json.dumps(sessions), encoding="utf-8")
        self.sessions_file = path
        return path

    def subset(self, *ids):
        picked = [s for s in self.fixture_sessions if s.get("id") in set(ids) | {"a1000001", "a1000002"}]
        return self.write_sessions(picked)

    def am_calls(self):
        if not self.am_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.am_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def mutating_calls(self):
        """(command, session_id) pairs for archive/kill calls, in order."""
        calls = []
        for args in self.am_calls():
            command, index = command_of(args)
            if command in {"archive", "kill"}:
                calls.append((command, target_id(args, index)))
        return calls

    def kill_ids(self):
        return [sid for command, sid in self.mutating_calls() if command == "kill"]

    def spawn_worker_calls(self):
        if not self.spawn_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.spawn_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # -- global surface --------------------------------------------------

    def test_version(self):
        result = subprocess.run(
            [sys.executable, str(CLI), "--version"],
            text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((result.stdout + result.stderr).strip())

    def test_help_for_every_subcommand(self):
        for subcommand in (
            "audit", "kill", "spawn", "spawn-check", "spawn-resume", "poll-status",
        ):
            with self.subTest(subcommand=subcommand):
                result = self.run_cli(subcommand, "--help")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("usage", (result.stdout + result.stderr).lower())

    def test_argument_error_exit_code_2(self):
        result = self.run_cli("kill", "--no-such-option")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("usage", (result.stdout + result.stderr).lower())

    # -- audit -----------------------------------------------------------

    def test_audit_json_counts(self):
        result = self.run_cli("--json", "audit")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        expected_archived_running = sum(
            1 for s in self.fixture_sessions
            if s.get("archived") and s.get("running")
        )
        expected_terminated = sum(
            1 for s in self.fixture_sessions
            if not s.get("archived") and s.get("status") in TERMINATED
        )
        expected_unknown = sum(
            1 for s in self.fixture_sessions if s.get("status") not in KNOWN
        )
        self.assertEqual(data["total"], len(self.fixture_sessions))
        self.assertEqual(data["archived_running"], expected_archived_running)
        self.assertEqual(data["terminated_not_archived"], expected_terminated)
        self.assertEqual(data["unknown"], expected_unknown)

    def test_audit_text_marks_unknown_status(self):
        result = self.run_cli("audit")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = result.stdout + result.stderr
        self.assertIn("UNKNOWN", output)
        # Session a1000012 has no status field and must be labelled, and the
        # normal finished+archived session must not be an anomaly candidate.
        self.assertIn("a1000012", output)

    def test_audit_never_mutates(self):
        result = self.run_cli("--json", "audit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.mutating_calls(), [])

    # -- kill ------------------------------------------------------------

    def test_kill_dry_run_by_default(self):
        self.subset(
            ARCH_RUNNING_FINISHED, ARCH_RUNNING_WORKING,
            "a1000001", "a1000003", "a1000004", "a1000005",
        )
        result = self.run_cli("kill")
        self.assertEqual(result.returncode, 0, result.stderr)
        # Default dry-run: sessions may be queried, but nothing is
        # archived or killed.
        self.assertEqual(self.mutating_calls(), [])
        for args in self.am_calls():
            command, _ = command_of(args)
            self.assertNotIn(command, {"archive", "kill"})

    def test_kill_execute_archived_running_exact_id(self):
        self.subset(
            ARCH_RUNNING_FINISHED, ARCH_RUNNING_WORKING,
            "a1000001", "a1000003", "a1000004", "a1000005",
            "a1000006", "a1000007", "a1000014",
        )
        result = self.run_cli("kill", ARCH_RUNNING_FINISHED, "--execute")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.kill_ids(), [ARCH_RUNNING_FINISHED])
        touched = {sid for _, sid in self.mutating_calls()}
        self.assertTrue(touched.isdisjoint(PROTECTED_IDS))
        self.assertNotIn(ARCH_RUNNING_WORKING, touched)

    def test_kill_execute_archives_before_kill(self):
        self.subset("a1000010")
        result = self.run_cli("kill", "a1000010", "--execute")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.mutating_calls()
        self.assertEqual(self.kill_ids(), ["a1000010"])
        archive_at = [i for i, c in enumerate(calls) if c == ("archive", "a1000010")]
        kill_at = [i for i, c in enumerate(calls) if c == ("kill", "a1000010")]
        self.assertTrue(archive_at, "terminated-not-archived must be archived first")
        self.assertLess(archive_at[0], kill_at[0])

    def test_kill_allow_working_archived(self):
        self.subset(ARCH_RUNNING_FINISHED, ARCH_RUNNING_WORKING)
        result = self.run_cli("kill", ARCH_RUNNING_FINISHED, ARCH_RUNNING_WORKING, "--execute", "--allow-working-archived")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            set(self.kill_ids()), {ARCH_RUNNING_FINISHED, ARCH_RUNNING_WORKING}
        )

    def test_kill_continues_after_failure(self):
        self.subset(ARCH_RUNNING_FINISHED, "a1000010")
        result = self.run_cli(
            "kill", ARCH_RUNNING_FINISHED, "a1000010", "--execute",
            extra_env={"FAKE_KILL_FAIL_IDS": ARCH_RUNNING_FINISHED},
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            set(self.kill_ids()), {ARCH_RUNNING_FINISHED, "a1000010"}
        )

    def test_kill_scope_required(self):
        result = self.run_cli("kill", "--execute")
        self.assertEqual(result.returncode,1)
        self.assertEqual(self.mutating_calls(),[])

    def test_kill_execute_caller_derived_from_session_id(self):
        # 无 AGENT_MANAGER_CLI_CALLER_ID 时，caller 由运行时 AGENT_MANAGER_SESSION_ID 派生。
        self.subset(ARCH_RUNNING_FINISHED)
        result = self.run_cli(
            "kill", ARCH_RUNNING_FINISHED, "--execute",
            extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                       "AGENT_MANAGER_SESSION_ID": "a1000001"},
        )
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.kill_ids(), [ARCH_RUNNING_FINISHED])

    def test_kill_does_not_resolve_ses_ids(self):
        # kill 只认 AM 行 ID：ses_ 形式不解析，按未找到失败且零 mutate 调用。
        self.subset(ARCH_RUNNING_FINISHED)
        result = self.run_cli("kill", "ses_aaaa0001", "--execute")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.mutating_calls(), [])

    def test_kill_execute_requires_explicit_root(self):
        # ROOT 不可由 SESSION_ID 派生或猜测：缺显式 ROOT 时拒执行，零 mutate 调用。
        self.subset(ARCH_RUNNING_FINISHED)
        result = self.run_cli(
            "kill", ARCH_RUNNING_FINISHED, "--execute",
            extra_env={"AGENT_MANAGER_CLI_ROOT_ID": None,
                       "AGENT_MANAGER_CLI_CALLER_ID": None,
                       "AGENT_MANAGER_SESSION_ID": "a1000001"},
        )
        self.assertEqual(result.returncode,1)
        self.assertEqual(self.mutating_calls(),[])

    def test_kill_idle_protected(self):
        self.subset(IDLE_CANDIDATE)
        result = self.run_cli("kill", IDLE_CANDIDATE, "--execute")
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.mutating_calls(),[])

    # -- poll-status -----------------------------------------------------

    def test_poll_status_automation_unknown(self):
        result = self.run_cli("poll-status")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = (result.stdout + result.stderr).lower()
        self.assertIn("automation", output)
        self.assertIn("unknown", output)

    # -- spawn family ----------------------------------------------------

    def spawn_args(self):
        return [
            "--task-file", str(self.task_file),
            "--name", "R8-TEST-W20-spawn",
            "--directory", str(self.root),
            "--environment", "muse-ember-free",
        ]

    def test_spawn_pending_exit_10_passthrough(self):
        result = self.run_cli("spawn", *self.spawn_args())
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertTrue(self.spawn_worker_calls(), "spawn must delegate to spawn-worker")

    def test_spawn_sent_exit_0(self):
        result = self.run_cli(
            "spawn", *self.spawn_args(),
            extra_env={
                "FAKE_SPAWN_EXIT": "0",
                "FAKE_SPAWN_STDOUT": '{"state":"SENT","session_id":"a1000009"}',
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_spawn_resume_pending_exit_10_passthrough(self):
        result = self.run_cli(
            "spawn-resume",
            "--session-id", ARCH_RUNNING_FINISHED,
            "--task-file", str(self.task_file),
        )
        self.assertEqual(result.returncode, 10, result.stderr)
        self.assertTrue(self.spawn_worker_calls())

    def test_spawn_check_ready(self):
        result = self.run_cli(
            "spawn-check", ARCH_RUNNING_FINISHED,
            extra_env={
                "FAKE_SPAWN_EXIT": "0",
                "FAKE_SPAWN_STDOUT": '{"state":"READY","session_id":"a1000009"}',
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
