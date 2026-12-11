"""Unit tests for tools/amcli_spawn_poll.py (stdlib only, no real spawn/kill).

A fake ``spawn-worker.sh`` records its argv (one argument per line), counts
invocations, replays a preset JSON line and exits with a preset code.
The real clipbridge script and the real ``agent-manager`` binary are never
invoked here: ``poll-status`` goes through a fake sessions file or a fake
am-bin, and every spawn-handler call passes an explicit fake script (or a
missing path) via ``--spawn-worker``.
"""

import argparse
import contextlib
import io
import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_amcli():
    # W04 single-file integration: the spawn/poll code now lives in
    # tools/agent-manager-cli.py (hyphenated, so load it by path).
    import importlib.util

    _candidates = (
        ROOT / "agent-manager-cli.py",
        ROOT / "tools" / "agent-manager-cli.py",
        ROOT.parent / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
        ROOT.parent.parent / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
        Path.home() / "projects" / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
    )
    spec = importlib.util.spec_from_file_location(
        "agent_manager_cli", next((p for p in _candidates if p.is_file()), _candidates[0])
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


amcli = _load_amcli()


def run_cli(argv):
    """Build a parser the way W04's single-file CLI will, then dispatch."""
    parser = argparse.ArgumentParser(prog="agent-manager-cli")
    subparsers = parser.add_subparsers(dest="command", required=True)
    amcli.register_spawn_subparsers(subparsers)
    args = parser.parse_args(argv)
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = args.func(args)
    return code, stdout.getvalue(), stderr.getvalue()


def _write_executable(path, body):
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def make_fake_spawn_worker(directory, exit_code=0, stdout_text='{"state":"SENT"}'):
    """Create a fake spawn-worker.sh; return (script, argv_record, count_file)."""
    directory = Path(directory)
    argv_record = directory / "argv.txt"
    count_file = directory / "count.txt"
    script = directory / "fake-spawn-worker.sh"
    body = (
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > {shlex.quote(str(argv_record))}\n"
        f"printf 'x\\n' >> {shlex.quote(str(count_file))}\n"
        f"printf '%s\\n' {shlex.quote(stdout_text)}\n"
        f"exit {exit_code}\n"
    )
    return _write_executable(script, body), argv_record, count_file


def read_recorded_argv(argv_record):
    return argv_record.read_text(encoding="utf-8").splitlines()


def read_invocation_count(count_file):
    if not count_file.exists():
        return 0
    return len(count_file.read_text(encoding="utf-8").splitlines())


FIXTURE_SESSIONS = [
    {"id": "aa110001", "name": "R8-AMCLI-W01-kill-audit", "status": "working",
     "running": True, "archived": False},
    {"id": "bb220002", "name": "R8-AMCLI-W02-spawn-poll", "status": "working",
     "running": False, "archived": False},
    {"id": "cc330003", "name": "R8-AMCLI-W03-tests", "status": "finished",
     "running": True, "archived": True},
    {"id": "dd440004", "name": "OTHER-running", "status": "working",
     "running": True, "archived": False},
    {"id": "ee550005", "name": "R8-AMCLI-W04-integrate", "status": "idle",
     "running": False, "archived": False},
]


class SpawnPassthroughTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_spawn_passes_all_arguments_and_defaults_environment(self):
        script, record, count = make_fake_spawn_worker(
            self.dir, stdout_text='{"state":"SENT","id":"abc123"}'
        )
        code, out, _err = run_cli([
            "spawn",
            "--task-file", "task.txt",
            "--name", "R8-AMCLI-W02-spawn-poll",
            "--directory", "/some/repo",
            "--group", "clipbridge",
            "--spawn-worker", str(script),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(out, '{"state":"SENT","id":"abc123"}\n')
        self.assertEqual(
            read_recorded_argv(record),
            [
                "--task-file", "task.txt",
                "--name", "R8-AMCLI-W02-spawn-poll",
                "--directory", "/some/repo",
                "--group", "clipbridge",
                "--environment", "muse-ember-free",
            ],
        )
        self.assertEqual(read_invocation_count(count), 1)

    def test_spawn_explicit_environment_overrides_default(self):
        script, record, _count = make_fake_spawn_worker(self.dir)
        code, _out, _err = run_cli([
            "spawn", "--task-file", "task.txt",
            "--environment", "ds-auto-zen",
            "--spawn-worker", str(script),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(
            read_recorded_argv(record),
            ["--task-file", "task.txt", "--environment", "ds-auto-zen"],
        )

    def test_spawn_check_passes_check_only(self):
        script, record, count = make_fake_spawn_worker(
            self.dir, stdout_text='{"state":"READY","ok":true}'
        )
        code, out, _err = run_cli([
            "spawn-check", "abc123",
            "--spawn-worker", str(script),
        ])
        self.assertEqual(code, 0)
        self.assertEqual(out, '{"state":"READY","ok":true}\n')
        self.assertEqual(read_recorded_argv(record), ["--check-only", "abc123"])
        self.assertEqual(read_invocation_count(count), 1)

    def test_spawn_resume_passes_pending_through_once(self):
        script, record, count = make_fake_spawn_worker(
            self.dir, exit_code=10,
            stdout_text='{"state":"PENDING","reason":"FOOTER_NOT_READY"}',
        )
        code, out, _err = run_cli([
            "spawn-resume", "abc123",
            "--task-file", "task.txt",
            "--spawn-worker", str(script),
        ])
        self.assertEqual(code, 10)
        self.assertEqual(out, '{"state":"PENDING","reason":"FOOTER_NOT_READY"}\n')
        self.assertEqual(
            read_recorded_argv(record),
            ["--resume", "abc123", "--task-file", "task.txt"],
        )
        self.assertEqual(read_invocation_count(count), 1)

    def test_missing_explicit_script_is_exit_2(self):
        missing = self.dir / "no-such-spawn-worker.sh"
        code, out, err = run_cli([
            "spawn-check", "abc123",
            "--spawn-worker", str(missing),
        ])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("spawn-worker.sh not found", err)
        self.assertIn("--spawn-worker", err)

    def test_env_var_script_location(self):
        script, record, _count = make_fake_spawn_worker(self.dir)
        old = os.environ.get(amcli.SPAWN_WORKER_ENV_VAR)
        # AGENT_MANAGER_CLI_SPAWN_WORKER outranks SPAWN_WORKER_SH in the
        # integrated locator; clear it so this test isolates the latter.
        old_cli = os.environ.pop("AGENT_MANAGER_CLI_SPAWN_WORKER", None)
        os.environ[amcli.SPAWN_WORKER_ENV_VAR] = str(script)

        def _restore_both(o=old, o_cli=old_cli):
            self._restore_env(o)
            if o_cli is None:
                os.environ.pop("AGENT_MANAGER_CLI_SPAWN_WORKER", None)
            else:
                os.environ["AGENT_MANAGER_CLI_SPAWN_WORKER"] = o_cli

        self.addCleanup(_restore_both)
        code, _out, _err = run_cli(["spawn-check", "abc123"])
        self.assertEqual(code, 0)
        self.assertEqual(read_recorded_argv(record), ["--check-only", "abc123"])

    @staticmethod
    def _restore_env(old):
        if old is None:
            os.environ.pop(amcli.SPAWN_WORKER_ENV_VAR, None)
        else:
            os.environ[amcli.SPAWN_WORKER_ENV_VAR] = old


class ResolveSpawnWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.home = self.dir / "home"
        self.cwd = self.dir / "cwd"
        (self.home / "projects/clipbridge/tools").mkdir(parents=True)
        (self.cwd / "tools").mkdir(parents=True)

    def _touch(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n", encoding="utf-8")
        return path

    def test_explicit_wins_over_env_and_defaults(self):
        explicit = self._touch(self.dir / "explicit.sh")
        env_script = self._touch(self.dir / "env.sh")
        home_script = self._touch(
            self.home / "projects/clipbridge/tools/spawn-worker.sh"
        )
        self._touch(self.cwd / "tools/spawn-worker.sh")
        found = amcli.resolve_spawn_worker(
            explicit=str(explicit),
            environ={amcli.SPAWN_WORKER_ENV_VAR: str(env_script)},
            home=self.home, cwd=self.cwd,
        )
        self.assertEqual(found, explicit)
        self.assertNotEqual(found, home_script)

    def test_env_wins_over_home_and_cwd_defaults(self):
        env_script = self._touch(self.dir / "env.sh")
        self._touch(self.home / "projects/clipbridge/tools/spawn-worker.sh")
        self._touch(self.cwd / "tools/spawn-worker.sh")
        found = amcli.resolve_spawn_worker(
            environ={amcli.SPAWN_WORKER_ENV_VAR: str(env_script)},
            home=self.home, cwd=self.cwd,
        )
        self.assertEqual(found, env_script)

    def test_home_default_wins_over_cwd_default(self):
        home_script = self._touch(
            self.home / "projects/clipbridge/tools/spawn-worker.sh"
        )
        self._touch(self.cwd / "tools/spawn-worker.sh")
        found = amcli.resolve_spawn_worker(environ={}, home=self.home, cwd=self.cwd)
        self.assertEqual(found, home_script)

    def test_cwd_default_is_not_trusted(self):
        cwd_script = self._touch(self.cwd / "tools/spawn-worker.sh")
        with self.assertRaises(amcli.SpawnWorkerNotFoundError):
            amcli.resolve_spawn_worker(environ={}, home=self.home, cwd=self.cwd)

    def test_not_found_raises(self):
        with self.assertRaises(amcli.SpawnWorkerNotFoundError):
            amcli.resolve_spawn_worker(environ={}, home=self.home, cwd=self.cwd)

    def test_explicit_missing_raises_without_fallback(self):
        self._touch(self.home / "projects/clipbridge/tools/spawn-worker.sh")
        with self.assertRaises(amcli.SpawnWorkerNotFoundError):
            amcli.resolve_spawn_worker(
                explicit=str(self.dir / "missing.sh"),
                environ={}, home=self.home, cwd=self.cwd,
            )


class PollStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.sessions_file = self.dir / "sessions.json"
        self.sessions_file.write_text(json.dumps(FIXTURE_SESSIONS), encoding="utf-8")

    def test_classification_and_unknown_automation_text(self):
        code, out, _err = run_cli([
            "poll-status",
            "--prefix", "R8-AMCLI-W",
            "--sessions-file", str(self.sessions_file),
            "--am-bin", "/nonexistent/agent-manager-must-not-run",
        ])
        self.assertEqual(code, 0)
        # Prefix-filtered status counts (OTHER-running excluded).
        self.assertIn("total=4", out)
        self.assertIn("finished=1", out)
        self.assertIn("idle=1", out)
        self.assertIn("working=2", out)
        # archived&&running lists only cc330003.
        self.assertIn("archived_and_running=1", out)
        self.assertIn("cc330003", out)
        # working-stale suspect: only bb220002 (working claims, not running).
        self.assertIn("working_stale_suspects=1 (UNKNOWN)", out)
        self.assertIn("bb220002", out)
        self.assertNotIn("aa110001", out)
        self.assertNotIn("dd440004", out)
        # Stale-status caveat and automation unknown + check steps.
        self.assertIn("以 screen/readback 为准", out)
        self.assertIn("automation=UNKNOWN", out)
        self.assertIn("R8-AMCLI-fleet-poll", out)
        self.assertIn("status/runCount/lastRunAt/nextDueAt", out)
        self.assertIn("不得凭 status 字符串断言定时器故障", out)

    def test_classify_pure_function_archived_working_is_stale(self):
        sessions = [
            {"id": "a1", "name": "P-1", "status": "working",
             "running": True, "archived": True},
            {"id": "a2", "name": "P-2", "status": "working",
             "running": True, "archived": False},
        ]
        result = amcli.classify_sessions(sessions, prefix="P-")
        self.assertEqual(
            [s["id"] for s in result["working_stale_suspects"]], ["a1"]
        )
        self.assertEqual(
            [s["id"] for s in result["archived_and_running"]], ["a1"]
        )
        self.assertEqual(result["status_counts"], {"working": 2})

    def test_poll_status_via_fake_am_bin(self):
        fake_bin = self.dir / "fake-agent-manager"
        body = (
            "#!/bin/sh\n"
            f"cat {shlex.quote(str(self.sessions_file))}\n"
        )
        _write_executable(fake_bin, body)
        code, out, _err = run_cli([
            "poll-status", "--prefix", "R8-AMCLI-W",
            "--am-bin", str(fake_bin),
        ])
        self.assertEqual(code, 0)
        self.assertIn("total=4", out)
        self.assertIn("automation=UNKNOWN", out)

    def test_missing_sessions_file_is_exit_1(self):
        code, out, err = run_cli([
            "poll-status",
            "--sessions-file", str(self.dir / "missing.json"),
        ])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("cannot read sessions file", err)

    def test_invalid_sessions_json_is_exit_1(self):
        bad = self.dir / "bad.json"
        bad.write_text("not json", encoding="utf-8")
        code, _out, err = run_cli(["poll-status", "--sessions-file", str(bad)])
        self.assertEqual(code, 1)
        self.assertIn("invalid JSON", err)


class HelpTextTests(unittest.TestCase):
    def test_each_subcommand_help_exits_zero(self):
        parser = argparse.ArgumentParser(prog="agent-manager-cli")
        subparsers = parser.add_subparsers(dest="command", required=True)
        amcli.register_spawn_subparsers(subparsers)
        expectations = {
            "spawn": "--task-file",
            "spawn-check": "--spawn-worker",
            "spawn-resume": "--resume",
            "poll-status": "automation=UNKNOWN",
        }
        for command, needle in expectations.items():
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                with self.assertRaises(SystemExit) as caught:
                    parser.parse_args([command, "--help"])
            self.assertEqual(caught.exception.code, 0, command)
            self.assertIn(needle, stdout.getvalue(), command)


if __name__ == "__main__":
    unittest.main()
