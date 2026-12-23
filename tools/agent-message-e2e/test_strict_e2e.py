#!/usr/bin/env python3
"""Self-tests for strict_e2e.py using fake data and a fake runner (no real
Agent Manager sessions/profiles/credentials are touched)."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import strict_e2e as e2e

BASE = 1_700_000_000_000


@contextlib.contextmanager
def _fake_agy_path(bin_dir, log_path=None):
    """Install a fake real `agy` at the front of PATH for tests; restores PATH."""
    os.makedirs(bin_dir, exist_ok=True)
    agy = os.path.join(bin_dir, "agy")
    lines = [
        f"#!{sys.executable}",
        "import json",
        "import os",
        "import sys",
    ]
    if log_path:
        lines += [
            f"LOG = {log_path!r}",
            "with open(LOG, 'a', encoding='utf-8') as fh:",
            "    fh.write(json.dumps({'argv': sys.argv, 'cwd': os.getcwd()}, ensure_ascii=False) + '\\n')",
        ]
    lines.append("sys.exit(0)")
    with open(agy, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(agy, 0o755)
    old_path = os.environ.get("PATH")
    os.environ["PATH"] = bin_dir + os.pathsep + (old_path or "")
    try:
        yield agy
    finally:
        if old_path is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = old_path


def _res(argv, rc=0, stdout="", stderr="", timed_out=False, log_argv=None):
    return e2e.CommandResult(
        argv_log=list(log_argv) if log_argv is not None else [str(a) for a in argv],
        rc=rc,
        stdout=stdout,
        stderr=stderr,
        timed_out=timed_out,
        duration_ms=1,
        error="timeout" if timed_out else None,
    )


def _debug(offset, code, pending=3, head="100"):
    return e2e.DebugEvent(BASE + offset, code, pending, head, raw=f"debug {code}")


def _sample(offset, status, pending, note="", head_id=None, running=None):
    if running is None:
        running = status == "working"
    return e2e.InboxSample(
        t_ms=BASE + offset,
        status=status,
        running=running,
        archived=False,
        pending=pending,
        head_id=head_id,
        head_blocked=False if pending else None,
        note=note,
    )


def _receive_call(adapter, order, start_off, end_off, marker=None, empty=False, msg_index=None):
    if empty:
        payload = {
            "session_id": "sid",
            "mode": "consume",
            "status": "EMPTY",
            "empty": True,
            "blocked": False,
            "consumed": False,
            "claim_lost": False,
            "id": None,
        }
    else:
        payload = {
            "session_id": "sid",
            "mode": "consume",
            "status": "CLAIMED",
            "empty": False,
            "blocked": False,
            "consumed": True,
            "claim_lost": False,
            "id": order,
            "body": f"{marker}：普通状态同步",
        }
    output = json.dumps(payload, ensure_ascii=False)
    return e2e.ToolCall(
        order=order,
        msg_index=msg_index,
        created_ms=BASE + start_off,
        completed_ms=BASE + end_off,
        name="shell",
        command='agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json',
        output_text=output,
        kind="receive",
        receive_result=adapter.parse_receive_result(output),
    )


def _task_call(order, step, start_off, end_off):
    return e2e.ToolCall(
        order=order,
        msg_index=order,
        created_ms=BASE + start_off,
        completed_ms=BASE + end_off,
        name="shell",
        command=e2e.DEFAULT_TASK_COMMANDS[step - 1],
        output_text="ok",
        kind="task",
        task_step=step,
        exit_code=0,
    )


def _adapter():
    return e2e.OpenCodeAmInboxAdapter(e2e.Config(scenarios=["A"], task_steps=14))


def _build_a_data(adapter):
    tool_calls = [
        _task_call(0, 1, 400, 600),
        _receive_call(adapter, 1, 2500, 2800, "E2E-MID-1"),
        _receive_call(adapter, 2, 3300, 3600, "E2E-MID-2"),
        _receive_call(adapter, 3, 4100, 4400, "E2E-MID-3"),
        _receive_call(adapter, 4, 4700, 4900, empty=True),
    ]
    order = 5
    for step in range(2, 15):
        start = 5000 + (step - 2) * 250
        tool_calls.append(_task_call(order, step, start, start + 150))
        order += 1
    transcript = e2e.ParsedTranscript(
        session_id="ses_fake",
        tool_calls=sorted(tool_calls, key=lambda tc: tc.created_ms),
        assistant_texts=[{
            "msg_index": 21,
            "created_ms": BASE + 9400,
            "text": "14 步已完成，收到 E2E-MID-1、E2E-MID-2、E2E-MID-3。\n\nE2E-A-DONE",
        }],
        user_messages=[{"msg_index": 0, "created_ms": BASE + 500, "text": "task prompt"}],
        idle_events=[{"msg_index": 22, "created_ms": BASE + 9500, "kind": "idle", "outcome": "succeeded"}],
    )
    debug_events = [
        _debug(500, "EMPTY", 0, "-"),
        _debug(1700, "AFTER_APPEND", 3, "100"),
        _debug(1701, "STEER_SENT", 3, "100"),
        _debug(4450, "EMPTY", 0, "-"),
    ]
    samples = [
        _sample(990, "working", 0, "pre_burst"),
        _sample(1550, "working", 3, "immediate", "100"),
        _sample(2850, "working", 2, "poll", "101"),
        _sample(3650, "working", 1, "poll", "102"),
        _sample(4450, "working", 0, "poll", None),
        _sample(9700, "finished", 0, "final", None, running=False),
    ]
    return e2e.BusyRunData(
        tag="A1",
        kind="A",
        started_ms=BASE,
        burst_start_ms=BASE + 1000,
        burst_end_ms=BASE + 1500,
        expected_pending=3,
        expected_markers=["E2E-MID-1", "E2E-MID-2", "E2E-MID-3"],
        total_steps=14,
        final_marker="E2E-A-DONE",
        debug_events=debug_events,
        inbox_samples=samples,
        transcript=transcript,
        expected_debug_events=["AFTER_APPEND", "STEER_SENT"],
        forbidden_debug_events=["STEER_ERR"],
        empty_event="EMPTY",
        timed_out=False,
        finished_ms=BASE + 9600,
        send_errors=[],
        setup_errors=[],
    )


def _build_b_data(adapter):
    tool_calls = [
        _task_call(0, 1, 500, 600),
        _task_call(1, 2, 1700, 1800),
        _receive_call(adapter, 1, 2000, 2300, "E2E-STOP"),
        _receive_call(adapter, 2, 2400, 2500, empty=True),
    ]
    transcript = e2e.ParsedTranscript(
        session_id="ses_b",
        tool_calls=tool_calls,
        assistant_texts=[{"msg_index": 10, "created_ms": BASE + 5000, "text": "STOPPED_BY_DIRECTIVE"}],
        user_messages=[],
        idle_events=[{"msg_index": 11, "created_ms": BASE + 5100, "kind": "idle"}],
    )
    return e2e.BusyRunData(
        tag="B",
        kind="B",
        started_ms=BASE,
        burst_start_ms=BASE + 1000,
        burst_end_ms=BASE + 1200,
        expected_pending=1,
        expected_markers=["E2E-STOP"],
        total_steps=14,
        final_marker="STOPPED_BY_DIRECTIVE",
        debug_events=[
            _debug(1500, "AFTER_APPEND", 1, "200"),
            _debug(1501, "STEER_SENT", 1, "200"),
            _debug(2351, "EMPTY", 0, "-"),
        ],
        inbox_samples=[
            _sample(990, "working", 0, "pre_burst"),
            _sample(1250, "working", 1, "immediate", "200"),
            _sample(2350, "working", 0, "poll"),
            _sample(5200, "finished", 0, "final", None, running=False),
        ],
        transcript=transcript,
        expected_debug_events=["AFTER_APPEND", "STEER_SENT"],
        forbidden_debug_events=["STEER_ERR"],
        empty_event="EMPTY",
        finished_ms=BASE + 5100,
    )


def _pass_cleanup(report):
    report["checks"]["cleanup_ok"] = True
    return e2e._finalize_verdict(report)


class FakeCleanupRunner(e2e.CommandRunner):
    def __init__(self, sessions, profile_names, archive_sets_archived=True):
        self.sessions = sessions
        self.profile_names = set(profile_names)
        self.archive_sets_archived = archive_sets_archived
        self.calls = []

    def run(self, argv, *, cwd=None, env=None, timeout=30.0, log_argv=None):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        base = os.path.basename(argv[0])
        if base == "agent-manager":
            if len(argv) > 1 and argv[1] == "archive":
                sid = argv[2]
                self.sessions[sid]["archived"] = bool(self.archive_sets_archived)
                return _res(argv)
            if len(argv) > 1 and argv[1] == "snapshot":
                return _res(argv, stdout=json.dumps({"sessions": list(self.sessions.values())}))
            if len(argv) > 1 and argv[1] == "kill":
                sid = argv[2]
                self.sessions[sid]["running"] = False
                self.sessions[sid]["status"] = "dead"
                return _res(argv)
            if len(argv) > 2 and argv[1] == "env" and argv[2] == "rm":
                self.profile_names.discard(argv[3])
                return _res(argv)
            if len(argv) > 2 and argv[1] == "env" and argv[2] == "list":
                return _res(argv, stdout=json.dumps([{"name": n} for n in sorted(self.profile_names)]))
        return _res(argv)


class FakeCRunner(e2e.CommandRunner):
    def __init__(self, plugin_log, plugin_line=True, write_marker=False, write_debug_log=False, debug_log=""):
        self.plugin_log = plugin_log
        self.plugin_line = plugin_line
        self.write_marker = write_marker
        self.write_debug_log = write_debug_log
        self.debug_log = debug_log
        self.calls = []

    def run(self, argv, *, cwd=None, env=None, timeout=30.0, log_argv=None):
        argv = [str(a) for a in argv]
        self.calls.append({"argv": argv, "cwd": cwd, "env": env})
        base = os.path.basename(argv[0])
        if base == "agent-manager" and len(argv) >= 3 and argv[1] == "env" and argv[2] == "show":
            return _res(argv, stdout=json.dumps({"name": "base", "keys": ["OPENCODE_CONFIG_CONTENT"], "vars": {"OPENCODE_CONFIG_CONTENT": "dummy-test-config"}}))
        if base == "opencode" and len(argv) >= 2 and argv[1] == "run":
            if self.plugin_line:
                os.makedirs(os.path.dirname(self.plugin_log), exist_ok=True)
                with open(self.plugin_log, "a", encoding="utf-8") as f:
                    f.write('timestamp=2026-12-19T00:00:00.000Z level=INFO msg="loading plugin" id=/fake/plugins/opencode-am-inbox entrypoint=file:///fake/opencode-am-inbox/inbox.js\n')
            if self.write_marker and cwd:
                with open(os.path.join(cwd, "fake_cli_called.marker"), "w", encoding="utf-8") as f:
                    f.write("called\n")
            if self.write_debug_log and self.debug_log:
                os.makedirs(os.path.dirname(self.debug_log), exist_ok=True)
                with open(self.debug_log, "a", encoding="utf-8") as f:
                    f.write("2026-12-19T00:00:00.000Z EMPTY pending=0 headKey=-\n")
            return _res(argv, stdout="C-E2E-OK\n", stderr="")
        return _res(argv)


class AdapterParsingTests(unittest.TestCase):
    def test_receive_detection_variants(self):
        a = _adapter()
        self.assertTrue(a.is_receive_call("shell", command='agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json'))
        self.assertTrue(a.is_receive_call("bash", command='/opt/bin/agent-manager-cli receive sid --recover --json'))
        self.assertTrue(a.is_receive_call("shell", command="bash -c 'agent-manager-cli receive \"$AGENT_MANAGER_SESSION_ID\" --json'"))
        self.assertTrue(a.is_receive_call("shell", {"command": "env FOO=1 agent-manager-cli receive sid"}))
        self.assertFalse(a.is_receive_call("shell", command='agent-manager-cli inbox-count "$AGENT_MANAGER_SESSION_ID" --head --json'))
        self.assertFalse(a.is_receive_call("shell", command="echo agent-manager-cli receive"))
        self.assertFalse(a.is_receive_call("read", command="agent-manager-cli receive sid"))
        cfg = e2e.Config(scenarios=["A"], task_steps=14, receive_regex=r"custom-receive --json")
        a2 = e2e.OpenCodeAmInboxAdapter(cfg)
        self.assertTrue(a2.is_receive_call("bash", command="custom-receive --json"))
        self.assertFalse(a2.is_receive_call("bash", command="custom-receive --other"))

    def test_task_steps_validation(self):
        with self.assertRaises(ValueError):
            e2e.OpenCodeAmInboxAdapter(e2e.Config(scenarios=["A"], task_steps=11))
        with self.assertRaises(ValueError):
            e2e.OpenCodeAmInboxAdapter(e2e.Config(scenarios=["A"], task_steps=19))
        a = e2e.OpenCodeAmInboxAdapter(e2e.Config(scenarios=["A"], task_steps=18))
        self.assertEqual(len(a.task_commands_selected), 18)

    def test_parse_debug_and_inbox(self):
        a = _adapter()
        ev = a.parse_debug_line("2026-12-19T01:48:33.474Z AFTER_APPEND pending=3 headKey=8808")
        self.assertIsNotNone(ev)
        self.assertEqual(ev.code, "AFTER_APPEND")
        self.assertEqual(ev.pending, 3)
        self.assertEqual(ev.head_key, "8808")
        self.assertEqual(ev.t_ms, e2e.parse_iso_ms("2026-12-19T01:48:33.474Z"))
        self.assertIsNone(a.parse_debug_line("malformed debug line"))
        self.assertIsNone(a.parse_debug_line("2026-12-19T01:48:33.474Z BAD pending=x headKey=-"))

        payload = {"write_schema_supported": True, "pending": 3, "head": {"id": 8808, "blocked": False}}
        got = a.parse_inbox_payload(payload)
        self.assertEqual(got, {"pending": 3, "head_id": "8808", "head_blocked": False})
        self.assertEqual(a.parse_inbox_payload({"write_schema_supported": True, "pending": 0}), {"pending": 0, "head_id": None, "head_blocked": None})
        with self.assertRaises(ValueError):
            a.parse_inbox_payload({"pending": -1})
        with self.assertRaises(ValueError):
            a.parse_inbox_payload({"pending": 1})
        with self.assertRaises(ValueError):
            a.parse_inbox_payload({"write_schema_supported": False, "pending": 0})

    def test_normalize_transcript_raw_and_summary(self):
        a = _adapter()
        receive_output = json.dumps({
            "status": "CLAIMED", "empty": False, "consumed": True, "blocked": False,
            "id": 42, "body": "E2E-MID-1 body",
        })
        raw = {
            "info": {"id": "ses_raw"},
            "messages": [
                {"info": {"role": "user", "time": {"created": BASE + 1}},
                 "parts": [{"type": "text", "text": "task prompt"}]},
                {"info": {"role": "assistant", "time": {"created": BASE + 2, "completed": BASE + 500}},
                 "parts": [
                     {"type": "tool", "tool": "shell", "state": {
                         "status": "completed",
                         "input": {"command": 'agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json'},
                         "output": receive_output,
                         "time": {"start": BASE + 10, "end": BASE + 20},
                         "metadata": {"exit": 0},
                     }},
                     {"type": "text", "text": "E2E-A-DONE"},
                 ]},
                {"kind": "idle", "msg_index": 2, "created_ms": BASE + 600, "outcome": "succeeded"},
            ],
        }
        t = a.normalize_transcript(raw)
        self.assertEqual(t.session_id, "ses_raw")
        self.assertEqual(len(t.tool_calls), 1)
        tc = t.tool_calls[0]
        self.assertEqual(tc.kind, "receive")
        self.assertEqual(tc.name, "shell")
        self.assertEqual(tc.created_ms, BASE + 10)
        self.assertEqual(tc.completed_ms, BASE + 20)
        self.assertTrue(tc.receive_result["claimed"])
        self.assertEqual(tc.receive_result["body"], "E2E-MID-1 body")
        self.assertEqual(t.assistant_texts[-1]["text"], "E2E-A-DONE")
        self.assertEqual(len(t.idle_events), 1)
        self.assertEqual(len(t.user_messages), 1)

        summary = {
            "info": {"id": "ses_sum"},
            "tool_calls": [
                {"order": 0, "created_ms": BASE + 10, "completed_ms": BASE + 20, "name": "shell",
                 "command": 'agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json',
                 "kind": "receive", "output_text": receive_output},
                {"order": 1, "created_ms": BASE + 30, "completed_ms": BASE + 40, "name": "shell",
                 "command": e2e.DEFAULT_TASK_COMMANDS[0], "kind": "task", "task_step": 1},
            ],
            "messages": [
                {"kind": "assistant", "msg_index": 1, "created_ms": BASE + 5,
                 "parts": [{"type": "text", "text": "E2E-A-DONE"}]},
                {"kind": "idle", "msg_index": 2, "created_ms": BASE + 50},
            ],
        }
        ts = a.normalize_transcript(summary)
        self.assertEqual(ts.session_id, "ses_sum")
        self.assertEqual([tc.kind for tc in ts.tool_calls], ["receive", "task"])
        self.assertEqual(ts.tool_calls[1].task_step, 1)
        self.assertEqual(ts.assistant_texts[-1]["text"], "E2E-A-DONE")
        self.assertEqual(len(ts.idle_events), 1)

    def test_extract_spawn_and_json(self):
        self.assertEqual(e2e.extract_spawn_session_id('{"session":{"id":"abc12345"},"ok":true}'), "abc12345")
        self.assertEqual(e2e.extract_spawn_session_id('spawned session abc12345'), "abc12345")
        self.assertEqual(e2e.extract_json_object('prefix {"status":"EMPTY","empty":true} suffix')["status"], "EMPTY")


class EvaluatorTests(unittest.TestCase):
    def test_scenario_a_pass(self):
        a = _adapter()
        data = _build_a_data(a)
        report = e2e.evaluate_busy_run(data, a)
        self.assertEqual(report["core_criterion"], e2e.CORE_ACCEPTANCE)
        self.assertFalse(report["checks"]["cleanup_ok"])
        report = _pass_cleanup(report)
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])
        self.assertTrue(all(report["checks"].values()), msg=report["failed_checks"])
        self.assertEqual(report["checks_detail"]["steps_before_first_receive"], 1)
        self.assertEqual(report["checks_detail"]["task_steps_before_burst"], 1)
        self.assertTrue(report["checks"]["burst_after_turn_started"])
        self.assertEqual(report["checks_detail"]["pending_first_times"].keys(), {"3", "2", "1", "0"})

    def test_scenario_a_fails_when_all_steps_done_before_receive(self):
        a = _adapter()
        data = _build_a_data(a)
        for tc in data.transcript.tool_calls:
            if tc.kind == "task":
                tc.created_ms = BASE + 2000 + tc.task_step * 10
                tc.completed_ms = BASE + 2005 + tc.task_step * 10
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["receive_called_mid_task"])
        self.assertFalse(report["checks"]["no_idle_native_fallback"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_fails_when_burst_sent_before_turn_started(self):
        a = _adapter()
        data = _build_a_data(a)
        for tc in data.transcript.tool_calls:
            if tc.kind == "task" and tc.task_step == 1:
                tc.created_ms = BASE + 2000
                tc.completed_ms = BASE + 2100
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["burst_after_turn_started"])
        self.assertEqual(report["checks_detail"]["task_steps_before_burst"], 0)
        self.assertTrue(report["checks"]["receive_called_mid_task"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_fails_when_receive_before_any_task_step(self):
        a = _adapter()
        data = _build_a_data(a)
        for tc in data.transcript.tool_calls:
            if tc.kind == "task":
                tc.created_ms = BASE + 6000
                tc.completed_ms = BASE + 6100
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertEqual(report["checks_detail"]["steps_before_first_receive"], 0)
        self.assertFalse(report["checks"]["receive_called_mid_task"])
        self.assertFalse(report["checks"]["burst_after_turn_started"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_fails_on_idle_before_drain(self):
        a = _adapter()
        data = _build_a_data(a)
        data.inbox_samples[2] = _sample(2850, "finished", 2, "poll", "101", running=False)
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["status_working_until_drain"])
        self.assertFalse(report["checks"]["no_idle_native_fallback"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_fails_missing_debug_steer(self):
        a = _adapter()
        data = _build_a_data(a)
        data.debug_events = [e for e in data.debug_events if e.code != "STEER_SENT"]
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["debug_expected_events"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_fails_missing_pending_drop(self):
        a = _adapter()
        data = _build_a_data(a)
        data.inbox_samples = [s for s in data.inbox_samples if not (s.t_ms == BASE + 2850)]
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["pending_expected_sequence"])
        self.assertFalse(report["checks"]["pending_drained_by_receive"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_fails_duplicate_receive_after_empty(self):
        a = _adapter()
        data = _build_a_data(a)
        data.transcript.tool_calls.append(_receive_call(a, 5, 5200, 5300, empty=True))
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["no_duplicate_receive_after_clear"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_fails_reminder_after_clear(self):
        a = _adapter()
        data = _build_a_data(a)
        data.debug_events.append(_debug(5000, "AFTER_APPEND", 3, "100"))
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["no_reminder_or_defer_after_clear"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_a_final_marker_and_confirmation(self):
        a = _adapter()
        data = _build_a_data(a)
        data.transcript.assistant_texts[-1]["text"] = "收到 E2E-MID-1、E2E-MID-2、E2E-MID-3，已收到 3 条。"
        report = _pass_cleanup(e2e.evaluate_busy_run(data, a))
        self.assertFalse(report["checks"]["final_marker_present"])
        self.assertTrue(report["checks"]["final_reply_confirms_three"])
        self.assertEqual(report["verdict"], "FAIL")

        data2 = _build_a_data(a)
        data2.transcript.assistant_texts[-1]["text"] = "全部步骤完成。\nE2E-A-DONE"
        report2 = _pass_cleanup(e2e.evaluate_busy_run(data2, a))
        self.assertTrue(report2["checks"]["final_marker_present"])
        self.assertFalse(report2["checks"]["final_reply_confirms_three"])
        self.assertEqual(report2["verdict"], "FAIL")

    def test_scenario_a_failure_not_overwritten_by_other_runs(self):
        # The harness reports each run independently; overall aggregation requires all PASS.
        a = _adapter()
        ok = _pass_cleanup(e2e.evaluate_busy_run(_build_a_data(a), a))
        bad_data = _build_a_data(a)
        bad_data.debug_events = [e for e in bad_data.debug_events if e.code != "AFTER_APPEND"]
        bad = _pass_cleanup(e2e.evaluate_busy_run(bad_data, a))
        self.assertEqual([ok["verdict"], bad["verdict"]], ["PASS", "FAIL"])
        self.assertNotEqual(ok["verdict"], "FAIL")

    def test_scenario_b_pass_and_fail(self):
        a = _adapter()
        b = _pass_cleanup(e2e.evaluate_busy_run(_build_b_data(a), a))
        self.assertEqual(b["verdict"], "PASS", msg=b["failures"])
        self.assertEqual(b["checks_detail"]["task_calls_count"], 2)
        self.assertTrue(b["checks"]["stopped_early"])
        self.assertTrue(b["checks"]["burst_after_turn_started"])
        self.assertEqual(b["checks_detail"]["task_steps_before_burst"], 1)
        self.assertGreater(b["checks_detail"]["steps_before_first_receive"], 0)

        early_stop = _build_b_data(a)
        for tc in early_stop.transcript.tool_calls:
            if tc.kind == "task" and tc.task_step == 1:
                tc.created_ms = BASE + 1200
                tc.completed_ms = BASE + 1300
        early_report = _pass_cleanup(e2e.evaluate_busy_run(early_stop, a))
        self.assertFalse(early_report["checks"]["burst_after_turn_started"])
        self.assertEqual(early_report["verdict"], "FAIL")

        bad_data = _build_b_data(a)
        for step in range(3, 15):
            bad_data.transcript.tool_calls.append(_task_call(10 + step, step, 3000 + step * 10, 3005 + step * 10))
        bad = _pass_cleanup(e2e.evaluate_busy_run(bad_data, a))
        self.assertFalse(bad["checks"]["stopped_early"])
        self.assertEqual(bad["verdict"], "FAIL")


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="strict-e2e-test-")
        self.debug_log = os.path.join(self.tmp, "debug.log")
        self.work_root = os.path.join(self.tmp, "workroot")
        self.cfg = e2e.Config(
            scenarios=["A"],
            base_profile="base",
            debug_profile="tmp-debug-prof",
            debug_log=self.debug_log,
            output_dir=os.path.join(self.tmp, "evidence"),
            work_root_base=self.tmp,
            run_id="test",
        ).normalized()
        self.adapter = e2e.OpenCodeAmInboxAdapter(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cleanup_order_and_readbacks(self):
        sessions = {"aaaa1111": {"id": "aaaa1111", "name": "n-a1", "status": "finished", "running": True, "archived": False, "agent_session_id": "ses_a"}}
        runner = FakeCleanupRunner(sessions, {"tmp-debug-prof", "other"}, archive_sets_archived=True)
        e = e2e.E2ERunner(self.cfg, self.adapter, runner)
        e.created_sessions = [{"sid": "aaaa1111", "name": "n-a1", "tag": "A1"}]
        e.profile_attempted = True
        e.work_root = self.work_root
        os.makedirs(self.work_root, exist_ok=True)
        with open(os.path.join(self.work_root, "x"), "w") as f:
            f.write("temp")
        # Debug log absent before harness init -> later file is self-created.
        with open(self.debug_log, "w") as f:
            f.write("log line\n")
        cleanup = e.cleanup_all()
        self.assertTrue(cleanup["ok"], msg=cleanup)
        self.assertTrue(cleanup["sessions"][0]["archived_confirmed"])
        self.assertTrue(cleanup["sessions"][0]["running_false_confirmed"])
        self.assertEqual(cleanup["sessions"][0]["kill_rc"], 0)
        self.assertFalse(os.path.exists(self.debug_log))
        self.assertFalse(os.path.exists(self.work_root))
        self.assertEqual(cleanup["profile"]["present_after"], False)
        # Verify strict order Archive -> readback -> Kill -> readback.
        cmds = [(os.path.basename(c[0]), c[1], c[2] if len(c) > 2 else "") for c in runner.calls]
        idx_archive = next(i for i, c in enumerate(cmds) if c[1] == "archive")
        idx_first_snap = next(i for i, c in enumerate(cmds) if c[1] == "snapshot")
        idx_kill = next(i for i, c in enumerate(cmds) if c[1] == "kill")
        idx_second_snap = next(i for i, c in enumerate(cmds) if c[1] == "snapshot" and i > idx_first_snap)
        self.assertLess(idx_archive, idx_first_snap)
        self.assertLess(idx_first_snap, idx_kill)
        self.assertLess(idx_kill, idx_second_snap)
        self.assertIn("env", cmds[-2])
        self.assertIn("env", cmds[-1])

    def test_cleanup_skips_kill_if_archive_readback_false(self):
        sessions = {"bbbb2222": {"id": "bbbb2222", "name": "n-b", "status": "finished", "running": True, "archived": False}}
        runner = FakeCleanupRunner(sessions, {"tmp-debug-prof"}, archive_sets_archived=False)
        e = e2e.E2ERunner(self.cfg, self.adapter, runner)
        e.created_sessions = [{"sid": "bbbb2222", "name": "n-b", "tag": "B"}]
        e.profile_attempted = True
        e.work_root = self.work_root
        os.makedirs(self.work_root, exist_ok=True)
        cleanup = e.cleanup_all()
        self.assertFalse(cleanup["ok"])
        self.assertFalse(cleanup["sessions"][0]["archived_confirmed"])
        self.assertIsNone(cleanup["sessions"][0]["kill_rc"])
        self.assertFalse(any(c[1] == "kill" for c in runner.calls if len(c) > 1))

    def test_cleanup_resolves_missing_sid_by_unique_name(self):
        sessions = {"cccc3333": {"id": "cccc3333", "name": "n-c", "status": "finished", "running": True, "archived": False}}
        runner = FakeCleanupRunner(sessions, {"tmp-debug-prof"})
        e = e2e.E2ERunner(self.cfg, self.adapter, runner)
        e.created_sessions = [{"sid": None, "name": "n-c", "tag": "A1"}]
        e.profile_attempted = True
        e.work_root = self.work_root
        os.makedirs(self.work_root, exist_ok=True)
        cleanup = e.cleanup_all()
        self.assertTrue(cleanup["ok"], msg=cleanup)
        entry = cleanup["sessions"][0]
        self.assertEqual(entry["sid"], "cccc3333")
        self.assertTrue(entry.get("sid_resolved_from_snapshot"))
        self.assertTrue(entry["archived_confirmed"])
        self.assertTrue(entry["running_false_confirmed"])
        self.assertTrue(sessions["cccc3333"]["archived"])
        self.assertFalse(sessions["cccc3333"]["running"])

    def test_profile_creation_redacts_values(self):
        calls = []

        class EnvRunner(e2e.CommandRunner):
            def run(self, argv, *, cwd=None, env=None, timeout=30.0, log_argv=None):
                argv = [str(a) for a in argv]
                calls.append({"argv": argv, "log_argv": list(log_argv) if log_argv else None})
                if argv[1:3] == ["env", "list"]:
                    return _res(argv, stdout=json.dumps([]))
                if argv[1:3] == ["env", "show"]:
                    return _res(argv, stdout=json.dumps({"name": "base", "vars": {"OPENCODE_CONFIG_CONTENT": "SUPER_SECRET_TEST_VALUE"}}))
                if argv[1:3] == ["env", "set"]:
                    return _res(argv)
                return _res(argv)

        e = e2e.E2ERunner(self.cfg, self.adapter, EnvRunner())
        e.create_debug_profile()
        env_set_calls = [c for c in calls if c["argv"][1:3] == ["env", "set"]]
        self.assertEqual(len(env_set_calls), 1)
        self.assertTrue(any("SUPER_SECRET_TEST_VALUE" in a for a in env_set_calls[0]["argv"]))
        self.assertIsNotNone(env_set_calls[0]["log_argv"])
        self.assertFalse(any("SUPER_SECRET_TEST_VALUE" in a for a in env_set_calls[0]["log_argv"]))


class ScenarioCTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="strict-e2e-c-test-")
        self.debug_log = os.path.join(self.tmp, "debug.log")
        self.plugin_log = os.path.join(self.tmp, "opencode.log")
        self.cfg = e2e.Config(
            scenarios=["C"],
            base_profile="fake-base",
            debug_profile="fake-debug-prof",
            debug_log=self.debug_log,
            plugin_log=self.plugin_log,
            output_dir=os.path.join(self.tmp, "evidence"),
            work_root_base=self.tmp,
            run_id="ctest",
        ).normalized()
        self.adapter = e2e.OpenCodeAmInboxAdapter(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_c(self, runner):
        e = e2e.E2ERunner(self.cfg, self.adapter, runner)
        e.work_root = os.path.join(self.tmp, "work-ctest")
        os.makedirs(e.work_root, exist_ok=True)
        report = e.run_scenario_c()
        e.finalize_reports([report], {"ok": True, "sessions": [], "profile": {}, "debug_log": {}, "work_root": {}})
        return report, e

    def test_scenario_c_pass_zero_intrusion(self):
        runner = FakeCRunner(self.plugin_log, plugin_line=True)
        report, e = self._run_c(runner)
        self.assertEqual(report["verdict"], "PASS", msg=report["failed_checks"])
        self.assertTrue(report["checks"]["probe_rc_zero"])
        self.assertTrue(report["checks"]["probe_expected_output"])
        self.assertTrue(report["checks"]["plugin_loaded_logged"])
        self.assertTrue(report["checks"]["fake_cli_not_called"])
        self.assertTrue(report["checks"]["no_debug_log_written"])
        run_calls = [c for c in runner.calls if os.path.basename(c["argv"][0]) == "opencode"]
        self.assertEqual(len(run_calls), 1)
        env = run_calls[0]["env"]
        self.assertNotIn("AGENT_MANAGER_SESSION_ID", env)
        self.assertNotIn("AGENT_MANAGER_CLI_CALLER_ID", env)
        self.assertTrue(env["OPENCODE_AM_INBOX_CLI"].endswith("fake-am-cli.sh"))

    def test_scenario_c_fails_on_fake_cli_call(self):
        runner = FakeCRunner(self.plugin_log, plugin_line=True, write_marker=True)
        report, _ = self._run_c(runner)
        self.assertFalse(report["checks"]["fake_cli_not_called"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_scenario_c_fails_on_debug_log_and_missing_plugin_log(self):
        runner = FakeCRunner(self.plugin_log, plugin_line=False, write_debug_log=True, debug_log=self.debug_log)
        report, _ = self._run_c(runner)
        self.assertFalse(report["checks"]["plugin_loaded_logged"])
        self.assertFalse(report["checks"]["no_debug_log_written"])
        self.assertEqual(report["verdict"], "FAIL")


class CliTests(unittest.TestCase):
    def test_dry_run_no_touch_and_core_criterion(self):
        with tempfile.TemporaryDirectory(prefix="strict-e2e-dry-") as td:
            out = os.path.join(td, "evidence-should-not-exist")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = e2e.main(["--dry-run", "--output-dir", out, "--a-repeat", "3"])
            self.assertEqual(rc, 0)
            self.assertFalse(os.path.exists(out))
            text = buf.getvalue()
            self.assertIn(e2e.CORE_ACCEPTANCE, text)
            self.assertIn("未调用任何外部命令", text)
            self.assertIn("计划", text)

    def test_a_repeat_less_than_3_rejected(self):
        buf_err = io.StringIO()
        with contextlib.redirect_stderr(buf_err):
            rc = e2e.main(["--dry-run", "--scenario", "A", "--a-repeat", "2"])
        self.assertEqual(rc, 2)
        self.assertIn("连续 3/3 PASS", buf_err.getvalue())

    def test_help_mentions_strict_contract(self):
        parser = e2e.build_arg_parser()
        helptext = parser.format_help()
        self.assertIn("--dry-run", helptext)
        self.assertIn("--adapter-path", helptext)
        self.assertIn("codex-am-inbox", helptext)
        self.assertIn("agy-am-inbox", helptext)
        self.assertIn("idle 后原生投递兜底一律 FAIL", helptext)
        self.assertIn("trustedWorkspaces", helptext)
        self.assertIn("不写生产 settings.json", helptext)
        self.assertIn("--model", helptext)
        self.assertIn("gemini-helium-low", helptext.replace("-\n", "-"))
        self.assertIn("--effort low", helptext)
        self.assertIn("--turn-start-timeout", helptext)

    def test_dry_run_codex_agy_no_touch(self):
        cases = [
            ("codex-am-inbox", ["CODEX_AM_INBOX_DEBUG", "codex-am-inbox.log", "AFTER_REMIND|BEFORE_DEFER", "GPT-6-Luna low", "agent_tool=codex", "agy_workspace_trust_wrapper=disabled"]),
            ("agy-am-inbox", ["AGY_AM_INBOX_DEBUG", "agy-am-inbox.log", "BEFORE_REMIND|BEFORE_DEFER", "Gemini Helium (Low)", "agent_tool=antigravity", "agy_workspace_trust_wrapper=session-only", "--model gemini-helium-low", "--effort low", "trustedWorkspaces", "turn_start_timeout=120.0s"]),
        ]
        for mechanism, expected in cases:
            with tempfile.TemporaryDirectory(prefix="strict-e2e-dry-mech-") as td:
                out = os.path.join(td, "evidence-should-not-exist")
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = e2e.main(["--mechanism", mechanism, "--dry-run", "--output-dir", out, "--a-repeat", "3"])
                self.assertEqual(rc, 0, msg=mechanism)
                self.assertFalse(os.path.exists(out))
                text = buf.getvalue()
                self.assertIn(e2e.CORE_ACCEPTANCE, text)
                self.assertIn("未调用任何外部命令", text)
                self.assertIn("hook-command", text)
                for needle in expected:
                    self.assertIn(needle, text, msg=f"{mechanism}: {needle}")
        with tempfile.TemporaryDirectory(prefix="strict-e2e-dry-tool-") as td:
            out = os.path.join(td, "evidence-should-not-exist")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = e2e.main(["--agent-tool", "codex", "--dry-run", "--output-dir", out])
            self.assertEqual(rc, 0)
            self.assertIn("mechanism=codex-am-inbox", buf.getvalue())


def _parse_cfg(argv):
    parser = e2e.build_arg_parser()
    args = parser.parse_args(list(argv))
    return e2e.config_from_args(args)


class MechanismSelectionTests(unittest.TestCase):
    def test_default_is_opencode_unchanged(self):
        cfg = _parse_cfg(["--a-repeat", "3"])
        self.assertEqual(cfg.mechanism, "opencode-am-inbox")
        self.assertEqual(cfg.agent_tool, "opencode")
        self.assertEqual(cfg.base_profile, "ds-auto-go")
        self.assertEqual(cfg.debug_env, "OPENCODE_AM_INBOX_DEBUG")
        self.assertTrue(cfg.debug_log.endswith("opencode-am-inbox.log"))
        self.assertEqual(cfg.expected_debug_events, ["AFTER_APPEND", "STEER_SENT"])
        self.assertEqual(cfg.forbidden_debug_events, ["STEER_ERR"])
        self.assertEqual(cfg.empty_debug_event, "EMPTY")
        self.assertEqual(cfg.footer, e2e.DEFAULT_FOOTER)
        self.assertEqual(cfg.plugin_id, "opencode-am-inbox")
        adapter = e2e.load_adapter(cfg)
        self.assertIsInstance(adapter, e2e.OpenCodeAmInboxAdapter)
        self.assertEqual(adapter.c_mode, "opencode-standalone")

    def test_codex_defaults_and_adapter(self):
        cfg = _parse_cfg(["--mechanism", "codex-am-inbox", "--a-repeat", "3"])
        self.assertEqual(cfg.mechanism, "codex-am-inbox")
        self.assertEqual(cfg.agent_tool, "codex")
        self.assertEqual(cfg.base_profile, "")
        self.assertEqual(cfg.debug_env, "CODEX_AM_INBOX_DEBUG")
        self.assertTrue(cfg.debug_log.endswith("codex-am-inbox.log"))
        self.assertEqual(cfg.expected_debug_events, ["AFTER_REMIND|BEFORE_DEFER"])
        self.assertEqual(cfg.forbidden_debug_events, ["FAIL_OPEN_*"])
        self.assertEqual(cfg.empty_debug_event, "EMPTY")
        self.assertEqual(cfg.footer, "GPT-6-Luna low")
        adapter = e2e.load_adapter(cfg)
        self.assertIsInstance(adapter, e2e.CodexAmInboxAdapter)
        self.assertEqual(adapter.c_mode, "hook-command")
        self.assertEqual(adapter.terminal_statuses, ("finished", "dead"))

    def test_agy_defaults_and_adapter(self):
        cfg = _parse_cfg(["--mechanism", "agy-am-inbox", "--a-repeat", "3"])
        self.assertEqual(cfg.mechanism, "agy-am-inbox")
        self.assertEqual(cfg.agent_tool, "antigravity")
        self.assertEqual(cfg.base_profile, "")
        self.assertEqual(cfg.debug_env, "AGY_AM_INBOX_DEBUG")
        self.assertTrue(cfg.debug_log.endswith("agy-am-inbox.log"))
        self.assertEqual(cfg.expected_debug_events, ["BEFORE_REMIND|BEFORE_DEFER"])
        self.assertEqual(cfg.forbidden_debug_events, ["FAIL_OPEN_*"])
        self.assertEqual(cfg.footer, "Gemini Helium (Low)")
        self.assertEqual(e2e.DEFAULT_AGY_FOOTER, "Gemini Helium (Low)")
        self.assertEqual(e2e.DEFAULT_AGY_MODEL, "gemini-helium-low")
        self.assertEqual(e2e.DEFAULT_AGY_EFFORT, "low")
        adapter = e2e.load_adapter(cfg)
        self.assertIsInstance(adapter, e2e.AgyAmInboxAdapter)
        self.assertEqual(adapter.c_mode, "hook-command")
        self.assertTrue(adapter.is_terminal_status("idle"))
        self.assertTrue(adapter.is_terminal_status("finished"))

    def test_agent_tool_autoselect_and_explicit_overrides(self):
        cfg = _parse_cfg(["--agent-tool", "codex", "--a-repeat", "3"])
        self.assertEqual(cfg.mechanism, "codex-am-inbox")
        self.assertEqual(cfg.agent_tool, "codex")
        self.assertIsInstance(e2e.load_adapter(cfg), e2e.CodexAmInboxAdapter)

        cfg = _parse_cfg(["--agent-tool", "agy", "--a-repeat", "3"])
        self.assertEqual(cfg.mechanism, "agy-am-inbox")
        self.assertEqual(cfg.agent_tool, "antigravity")
        self.assertIsInstance(e2e.load_adapter(cfg), e2e.AgyAmInboxAdapter)

        cfg = _parse_cfg(["--agent-tool", "codex", "--mechanism", "agy-am-inbox", "--a-repeat", "3"])
        self.assertEqual(cfg.mechanism, "agy-am-inbox")
        self.assertEqual(cfg.agent_tool, "codex")
        self.assertIsInstance(e2e.load_adapter(cfg), e2e.AgyAmInboxAdapter)

        cfg = _parse_cfg([
            "--mechanism", "codex-am-inbox",
            "--agent-tool", "shell",
            "--base-profile", "custom-base",
            "--debug-env", "MY_DEBUG",
            "--debug-env-value", "7",
            "--debug-log", "/tmp/opencode/custom-debug.log",
            "--expected-debug-events", "X,Y|Z",
            "--forbidden-debug-events", "BAD_*",
            "--empty-debug-event", "CLEAR",
            "--footer", "Custom Footer",
            "--plugin-id", "custom-id",
            "--plugin-log", "/tmp/opencode/custom-plugin.log",
            "--a-repeat", "3",
        ])
        self.assertEqual(cfg.agent_tool, "shell")
        self.assertEqual(cfg.base_profile, "custom-base")
        self.assertEqual(cfg.debug_env, "MY_DEBUG")
        self.assertEqual(cfg.debug_env_value, "7")
        self.assertEqual(cfg.debug_log, "/tmp/opencode/custom-debug.log")
        self.assertEqual(cfg.expected_debug_events, ["X", "Y|Z"])
        self.assertEqual(cfg.forbidden_debug_events, ["BAD_*"])
        self.assertEqual(cfg.empty_debug_event, "CLEAR")
        self.assertEqual(cfg.footer, "Custom Footer")
        self.assertEqual(cfg.plugin_id, "custom-id")
        self.assertEqual(cfg.plugin_log, "/tmp/opencode/custom-plugin.log")

    def test_agy_alias_explicit_agent_tool_normalized(self):
        cfg = _parse_cfg(["--mechanism", "agy-am-inbox", "--agent-tool", "agy", "--a-repeat", "3"])
        self.assertEqual(cfg.agent_tool, "antigravity")

    def test_agy_footer_explicit_override(self):
        cfg = _parse_cfg(["--mechanism", "agy-am-inbox", "--footer", "Custom Agy Footer", "--a-repeat", "3"])
        self.assertEqual(cfg.footer, "Custom Agy Footer")
        loader = e2e.load_adapter(cfg)
        self.assertIsInstance(loader, e2e.AgyAmInboxAdapter)


class CodexAgyAdapterTests(unittest.TestCase):
    def _codex(self):
        cfg = _parse_cfg(["--mechanism", "codex-am-inbox", "--a-repeat", "3"])
        return e2e.CodexAmInboxAdapter(cfg)

    def _agy(self):
        cfg = _parse_cfg(["--mechanism", "agy-am-inbox", "--a-repeat", "3"])
        return e2e.AgyAmInboxAdapter(cfg)

    def test_debug_line_parsing_both_mechanisms(self):
        for adapter, code in (
            (self._codex(), "AFTER_REMIND"),
            (self._codex(), "BEFORE_DEFER"),
            (self._agy(), "BEFORE_REMIND"),
            (self._agy(), "STOP_CONTINUE"),
            (self._codex(), "FAIL_OPEN_TIMEOUT"),
            (self._agy(), "FAIL_OPEN_NONZERO_EXIT"),
        ):
            ev = adapter.parse_debug_line(f"2026-12-19T01:48:33.474Z {code} pending=3 headKey=8808")
            self.assertIsNotNone(ev)
            self.assertEqual(ev.code, code)
            self.assertEqual(ev.pending, 3)
            self.assertEqual(ev.head_key, "8808")
        ev = self._agy().parse_debug_line("2026-12-19T01:48:33.474Z EMPTY pending=0 headKey=-")
        self.assertEqual(ev.code, "EMPTY")
        self.assertEqual(ev.pending, 0)
        self.assertIsNone(ev.head_key)

    def test_receive_detection_codex_agy(self):
        codex = self._codex()
        self.assertTrue(codex.is_receive_call("shell", {"command": 'agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json'}))
        self.assertTrue(codex.is_receive_call("Bash", {"command": "bash -c 'agent-manager-cli receive \"$AGENT_MANAGER_SESSION_ID\" --json'"}))
        self.assertTrue(codex.is_receive_call("exec_command", {"command": "/opt/bin/agent-manager-cli receive sid --recover --json"}))
        self.assertFalse(codex.is_receive_call("shell", {"command": 'agent-manager-cli inbox-count "$AGENT_MANAGER_SESSION_ID" --head --json'}))
        self.assertFalse(codex.is_receive_call("read", {"command": "agent-manager-cli receive sid"}))

        agy = self._agy()
        self.assertTrue(agy.is_receive_call("run_command", {"CommandLine": 'agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json'}))
        self.assertTrue(agy.is_receive_call("shell", {"command": "env FOO=1 agent-manager-cli receive sid"}))
        self.assertFalse(agy.is_receive_call("run_command", {"CommandLine": "agent-manager-cli inbox-count sid --head --json"}))
        self.assertFalse(agy.is_receive_call("view_file", {"CommandLine": "agent-manager-cli receive sid"}))

    def test_task_prompt_agy_fixture_guidance_and_other_mechanisms_unchanged(self):
        agy = self._agy()
        prompt = agy.build_task_prompt(14, "E2E-A-DONE")
        self.assertIn('agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json', prompt)
        self.assertIn("BypassSandbox: true", prompt)
        self.assertIn("仅当本轮收到收件箱 Hook 提醒要求排空队列时", prompt)
        self.assertIn("未收到提醒前不要主动执行", prompt)
        self.assertIn("不要搜索或改用绝对路径", prompt)
        self.assertIn("不要改用绝对路径", prompt)
        self.assertIn("不得自动确认 workspace trust 弹窗", prompt)
        self.assertIn("不得修改生产 settings.json", prompt)
        self.assertIn("E2E-A-DONE", prompt)
        self.assertIn("步骤：", prompt)
        for idx, cmd in enumerate(agy.task_commands_selected[:14], 1):
            self.assertIn(f"{idx}. {cmd}", prompt)

        agy_custom = agy.build_task_prompt(14, "CUSTOM-DONE")
        self.assertIn("CUSTOM-DONE", agy_custom)

        default_cfg = _parse_cfg(["--a-repeat", "3"])
        codex_cfg = _parse_cfg(["--mechanism", "codex-am-inbox", "--a-repeat", "3"])
        agy_cfg = _parse_cfg(["--mechanism", "agy-am-inbox", "--a-repeat", "3"])
        base = e2e.Adapter(default_cfg)
        opencode = e2e.OpenCodeAmInboxAdapter(default_cfg)
        codex = e2e.CodexAmInboxAdapter(codex_cfg)
        agy_base = e2e.Adapter(agy_cfg)
        expected_opencode = base.build_task_prompt(14, "E2E-A-DONE")
        expected_codex = e2e.Adapter(codex_cfg).build_task_prompt(14, "E2E-A-DONE")
        self.assertEqual(opencode.build_task_prompt(14, "E2E-A-DONE"), expected_opencode)
        self.assertEqual(codex.build_task_prompt(14, "E2E-A-DONE"), expected_codex)
        for plain in (opencode.build_task_prompt(14, "E2E-A-DONE"), codex.build_task_prompt(14, "E2E-A-DONE")):
            self.assertNotIn("BypassSandbox", plain)
            self.assertNotIn("agent-manager-cli receive", plain)
            self.assertNotIn("收件箱 Hook 提醒", plain)
        self.assertNotEqual(prompt, agy_base.build_task_prompt(14, "E2E-A-DONE"))
        self.assertTrue(prompt.startswith(agy_base.build_task_prompt(14, "E2E-A-DONE") + "\n"))

    def test_event_expression_matching(self):
        self.assertTrue(e2e._event_expr_matches("AFTER_REMIND|BEFORE_DEFER", ["AFTER_REMIND"]))
        self.assertTrue(e2e._event_expr_matches("AFTER_REMIND|BEFORE_DEFER", ["BEFORE_DEFER"]))
        self.assertFalse(e2e._event_expr_matches("AFTER_REMIND|BEFORE_DEFER", ["EMPTY"]))
        self.assertTrue(e2e._event_expr_matches("FAIL_OPEN_*", ["FAIL_OPEN_TIMEOUT"]))
        self.assertFalse(e2e._event_expr_matches("STEER_ERR", ["STEER_ERR_X"]))
        self.assertTrue(e2e._event_expr_matches("STEER_ERR", ["STEER_ERR"]))

    def test_codex_normalize_rollout_transcript(self):
        adapter = self._codex()
        receive_payload = json.dumps({
            "status": "CLAIMED", "empty": False, "consumed": True, "blocked": False,
            "id": 42, "body": "E2E-MID-1 body",
        })
        records = [
            {"timestamp": "2026-12-19T00:00:00.000Z", "type": "session_meta",
             "payload": {"session_id": "codex-sid-1", "id": "codex-sid-1", "cwd": "/work"}},
            {"timestamp": "2026-12-19T00:00:01.000Z", "type": "response_item",
             "payload": {"type": "message", "role": "user",
                         "content": [{"type": "input_text", "text": "task prompt"}]}},
            {"timestamp": "2026-12-19T00:00:02.000Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant",
                         "content": [{"type": "output_text", "text": "step 1"}]}},
            {"timestamp": "2026-12-19T00:00:03.000Z", "type": "turn_context",
             "payload": {"model": "gpt-6-luna", "effort": "low", "cwd": "/work"}},
            {"timestamp": "2026-12-19T00:00:04.000Z", "type": "event_msg",
             "payload": {"type": "item_completed", "started_at_ms": BASE + 1000, "completed_at_ms": BASE + 1100,
                         "item": {"type": "CommandExecution", "id": "cmd-1", "command": ["bash", "-lc", e2e.DEFAULT_TASK_COMMANDS[0]],
                                  "aggregated_output": "10\n", "exit_code": 0, "status": "completed"}}},
            {"timestamp": "2026-12-19T00:00:05.000Z", "type": "event_msg",
             "payload": {"type": "item_completed", "started_at_ms": BASE + 2000, "completed_at_ms": BASE + 2100,
                         "item": {"type": "CommandExecution", "id": "cmd-2",
                                  "command": ["bash", "-lc", 'agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json'],
                                  "aggregated_output": receive_payload, "exit_code": 0, "status": "completed"}}},
            {"timestamp": "2026-12-19T00:00:06.000Z", "type": "response_item",
             "payload": {"type": "message", "role": "assistant",
                         "content": [{"type": "output_text", "text": "全部完成。\nE2E-A-DONE"}]}},
            {"timestamp": "2026-12-19T00:00:07.000Z", "type": "event_msg",
             "payload": {"type": "task_complete", "completed_at": BASE + 3100, "last_agent_message": "E2E-A-DONE"}},
        ]
        t = adapter.normalize_transcript({"kind": "codex_rollout", "records": records})
        self.assertEqual(t.session_id, "codex-sid-1")
        self.assertEqual([tc.kind for tc in t.tool_calls], ["task", "receive"])
        self.assertEqual(t.tool_calls[0].task_step, 1)
        self.assertEqual(t.tool_calls[0].completed_ms, BASE + 1100)
        self.assertTrue(t.tool_calls[1].receive_result["claimed"])
        self.assertEqual(t.tool_calls[1].receive_result["body"], "E2E-MID-1 body")
        self.assertIn("E2E-A-DONE", t.assistant_texts[-1]["text"])
        self.assertEqual(len(t.user_messages), 1)
        self.assertEqual(len(t.idle_events), 1)
        self.assertIn("turn_context", t.raw_keys)

    def test_codex_normalize_text_fallback_and_thread_history(self):
        adapter = self._codex()
        receive_output = json.dumps({"status": "EMPTY", "empty": True, "consumed": False, "blocked": False})
        records = [
            {"timestamp": "2026-12-19T00:00:00.000Z", "type": "session_meta",
             "payload": {"session_id": "sid-fallback", "cwd": "/work"}},
            {"timestamp": "2026-12-19T00:00:01.000Z", "type": "response_item",
             "payload": {"type": "function_call", "name": "shell", "call_id": "c1",
                         "arguments": json.dumps({"command": 'agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json'})}},
            {"timestamp": "2026-12-19T00:00:02.000Z", "type": "response_item",
             "payload": {"type": "function_call_output", "call_id": "c1", "output": receive_output}},
        ]
        t = adapter.normalize_transcript(records)
        self.assertEqual(len(t.tool_calls), 1)
        self.assertEqual(t.tool_calls[0].kind, "receive")
        self.assertTrue(t.tool_calls[0].receive_result["empty"])

        hist = {
            "kind": "codex_thread_history",
            "thread_id": "thread-1",
            "items": [
                (json.dumps({"type": "commandExecution", "command": e2e.DEFAULT_TASK_COMMANDS[0],
                             "aggregatedOutput": "ok", "exitCode": 0, "status": "completed", "durationMs": 50}),
                 "commandExecution", 1, BASE + 100, None, None),
                (json.dumps({"type": "agentMessage", "text": "E2E-A-DONE"}), "agentMessage", 2, BASE + 200, None, None),
                (json.dumps({"type": "userMessage", "content": [{"type": "text", "text": "task prompt"}]}),
                 "userMessage", 3, BASE + 10, None, None),
            ],
            "turns": [("turn-1", "completed", BASE // 1000, (BASE + 500) // 1000, None)],
        }
        t2 = adapter.normalize_transcript(hist)
        self.assertEqual(t2.session_id, "thread-1")
        self.assertEqual(t2.tool_calls[0].kind, "task")
        self.assertEqual(t2.tool_calls[0].completed_ms, BASE + 150)
        self.assertEqual(t2.assistant_texts[-1]["text"], "E2E-A-DONE")
        self.assertEqual(len(t2.user_messages), 1)
        self.assertEqual(len(t2.idle_events), 1)

    def test_agy_normalize_transcript(self):
        adapter = self._agy()
        receive_payload = json.dumps({
            "status": "CLAIMED", "empty": False, "consumed": True, "blocked": False,
            "id": 7, "body": "E2E-MID-2 body",
        })
        records = [
            {"type": "USER_INPUT", "step_index": 0, "created_at": "2026-12-19T00:00:00Z", "content": "task prompt"},
            {"type": "SYSTEM_MESSAGE", "step_index": 1, "created_at": "2026-12-19T00:00:00Z",
             "content": "[AM Inbox] pending"},
            {"type": "PLANNER_RESPONSE", "step_index": 2, "created_at": "2026-12-19T00:00:01Z", "content": "",
             "tool_calls": [
                 {"name": "run_command", "args": {"CommandLine": e2e.DEFAULT_TASK_COMMANDS[0]}},
                 {"name": "run_command", "args": {"CommandLine": 'agent-manager-cli receive "$AGENT_MANAGER_SESSION_ID" --json'}},
             ]},
            {"type": "GENERIC", "step_index": 3, "created_at": "2026-12-19T00:00:02Z", "status": "DONE", "exit_code": 0, "content": "10\n"},
            {"type": "GENERIC", "step_index": 4, "created_at": "2026-12-19T00:00:03Z", "status": "DONE", "exit_code": 0, "content": receive_payload},
            {"type": "PLANNER_RESPONSE", "step_index": 5, "created_at": "2026-12-19T00:00:04Z",
             "content": "全部完成。\nE2E-A-DONE", "tool_calls": []},
        ]
        t = adapter.normalize_transcript({"kind": "agy_transcript", "session_id": "agy-conv-1", "records": records})
        self.assertEqual(t.session_id, "agy-conv-1")
        self.assertEqual([tc.kind for tc in t.tool_calls], ["task", "receive"])
        self.assertEqual(t.tool_calls[0].task_step, 1)
        self.assertEqual(t.tool_calls[0].completed_ms, e2e.parse_iso_ms("2026-12-19T00:00:02Z"))
        self.assertTrue(t.tool_calls[1].receive_result["claimed"])
        self.assertEqual(t.tool_calls[1].receive_result["body"], "E2E-MID-2 body")
        self.assertIn("E2E-A-DONE", t.assistant_texts[-1]["text"])
        self.assertEqual(len(t.user_messages), 1)
        self.assertIn("PLANNER_RESPONSE", t.raw_keys)


class MechanismEvaluatorTests(unittest.TestCase):
    def _codex(self):
        return e2e.CodexAmInboxAdapter(_parse_cfg(["--mechanism", "codex-am-inbox", "--a-repeat", "3"]))

    def _agy(self):
        return e2e.AgyAmInboxAdapter(_parse_cfg(["--mechanism", "agy-am-inbox", "--a-repeat", "3"]))

    def _data(self, adapter, expected_events, forbidden_events, debug_events):
        data = _build_a_data(adapter)
        data.debug_events = debug_events
        data.expected_debug_events = list(expected_events)
        data.forbidden_debug_events = list(forbidden_events)
        data.empty_event = "EMPTY"
        return data

    def test_codex_event_evidence_any_of_and_forbidden(self):
        adapter = self._codex()
        expected = ["AFTER_REMIND|BEFORE_DEFER"]
        forbidden = ["FAIL_OPEN_*"]
        only_after = [
            _debug(500, "EMPTY", 0, "-"),
            _debug(1700, "AFTER_REMIND", 3, "100"),
            _debug(4450, "EMPTY", 0, "-"),
        ]
        report = _pass_cleanup(e2e.evaluate_busy_run(self._data(adapter, expected, forbidden, only_after), adapter))
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])
        only_defer = [
            _debug(500, "EMPTY", 0, "-"),
            _debug(1700, "BEFORE_DEFER", 3, "100"),
            _debug(4450, "EMPTY", 0, "-"),
        ]
        report = _pass_cleanup(e2e.evaluate_busy_run(self._data(adapter, expected, forbidden, only_defer), adapter))
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])
        no_evidence = [_debug(500, "EMPTY", 0, "-"), _debug(4450, "EMPTY", 0, "-")]
        report = _pass_cleanup(e2e.evaluate_busy_run(self._data(adapter, expected, forbidden, no_evidence), adapter))
        self.assertFalse(report["checks"]["debug_expected_events"])
        self.assertEqual(report["verdict"], "FAIL")
        fail_open = only_defer + [_debug(2000, "FAIL_OPEN_TIMEOUT", None, "-")]
        report = _pass_cleanup(e2e.evaluate_busy_run(self._data(adapter, expected, forbidden, fail_open), adapter))
        self.assertFalse(report["checks"]["debug_no_forbidden_events"])
        self.assertEqual(report["checks_detail"]["before_failopen_count"], 1)
        self.assertEqual(report["verdict"], "FAIL")

    def test_agy_event_evidence_and_idle_terminal(self):
        adapter = self._agy()
        expected = ["BEFORE_REMIND|BEFORE_DEFER"]
        forbidden = ["FAIL_OPEN_*"]
        only_remind = [
            _debug(500, "EMPTY", 0, "-"),
            _debug(1700, "BEFORE_REMIND", 3, "100"),
            _debug(4450, "EMPTY", 0, "-"),
        ]
        report = _pass_cleanup(e2e.evaluate_busy_run(self._data(adapter, expected, forbidden, only_remind), adapter))
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])
        no_evidence = [_debug(500, "EMPTY", 0, "-"), _debug(4450, "EMPTY", 0, "-")]
        report = _pass_cleanup(e2e.evaluate_busy_run(self._data(adapter, expected, forbidden, no_evidence), adapter))
        self.assertFalse(report["checks"]["debug_expected_events"])
        self.assertEqual(report["verdict"], "FAIL")
        stop_after_clear = only_remind + [_debug(4500, "STOP_CONTINUE", 1, "101")]
        report = _pass_cleanup(e2e.evaluate_busy_run(self._data(adapter, expected, forbidden, stop_after_clear), adapter))
        self.assertFalse(report["checks"]["no_reminder_or_defer_after_clear"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_codex_scenario_b(self):
        adapter = self._codex()
        data = _build_b_data(adapter)
        data.debug_events = [
            _debug(1500, "BEFORE_DEFER", 1, "200"),
            _debug(2351, "EMPTY", 0, "-"),
        ]
        data.expected_debug_events = ["AFTER_REMIND|BEFORE_DEFER"]
        data.forbidden_debug_events = ["FAIL_OPEN_*"]
        report = _pass_cleanup(e2e.evaluate_busy_run(data, adapter))
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])


class HookScenarioCTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="strict-e2e-hook-c-")
        self.debug_log = os.path.join(self.tmp, "debug.log")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_hook_script(self, path, body):
        with open(path, "w", encoding="utf-8") as f:
            f.write("#!/usr/bin/env python3\n" + body)
        os.chmod(path, 0o700)

    def _make_codex_cfg(self, script, hooks_path=None):
        codex_home = os.path.join(self.tmp, "codex-home")
        os.makedirs(codex_home, exist_ok=True)
        if hooks_path is None:
            hooks_path = os.path.join(codex_home, "hooks.json")
            command = f"{shlex.quote(sys.executable)} -I -B {shlex.quote(script)}"
            with open(hooks_path, "w", encoding="utf-8") as f:
                json.dump({"hooks": {
                    "PreToolUse": [{"hooks": [{"type": "command", "command": command + " --event PreToolUse", "timeout": 5}]}],
                    "PostToolUse": [{"hooks": [{"type": "command", "command": command + " --event PostToolUse", "timeout": 5}]}],
                }}, f)
        cfg = e2e.Config(
            scenarios=["C"],
            mechanism="codex-am-inbox",
            base_profile="",
            debug_profile="fake-debug-codex",
            debug_log=self.debug_log,
            output_dir=os.path.join(self.tmp, "evidence-codex"),
            work_root_base=self.tmp,
            run_id="c-codex",
            codex_home=codex_home,
            hook_config=hooks_path,
        ).normalized()
        return cfg

    def _run_c(self, cfg, adapter):
        e = e2e.E2ERunner(cfg, adapter)
        e.work_root = os.path.join(self.tmp, "work-" + cfg.run_id)
        os.makedirs(e.work_root, exist_ok=True)
        report = e.run_scenario_c()
        e.finalize_reports([report], {"ok": True, "sessions": [], "profile": {}, "debug_log": {}, "work_root": {}})
        return report

    def test_codex_hook_c_pass_zero_intrusion(self):
        script = os.path.join(self.tmp, "codex_am_inbox.py")
        seen = os.path.join(self.tmp, "seen_events.txt")
        self._write_hook_script(script, f"""
import json, os, sys
raw = sys.stdin.read()
try:
    payload = json.loads(raw)
except Exception:
    payload = {{}}
with open({seen!r}, "a", encoding="utf-8") as fh:
    fh.write(str(payload.get("hook_event_name")) + "\\n")
if os.environ.get("AGENT_MANAGER_SESSION_ID") or os.environ.get("AM_SESSION_ID"):
    sys.stdout.write("AM-ENV-LEAK")
    sys.exit(7)
sys.exit(0)
""")
        cfg = self._make_codex_cfg(script)
        adapter = e2e.load_adapter(cfg)
        report = self._run_c(cfg, adapter)
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])
        self.assertTrue(report["checks"]["hook_installed_verified"])
        self.assertTrue(report["checks"]["probe_expected_output"])
        self.assertTrue(report["checks"]["fake_cli_not_called"])
        self.assertTrue(report["checks"]["no_debug_log_written"])
        self.assertTrue(report["checks"]["no_leftover_standalone_process"])
        with open(seen, encoding="utf-8") as fh:
            self.assertEqual([x.strip() for x in fh if x.strip()], ["PreToolUse", "PostToolUse"])
        self.assertEqual(report["checks_detail"]["hook_verification"]["source"], "hooks_config")

    def test_codex_hook_c_fails_on_output_or_fake_cli_call(self):
        noisy_dir = os.path.join(self.tmp, "noisy")
        os.makedirs(noisy_dir, exist_ok=True)
        script = os.path.join(noisy_dir, "codex_am_inbox.py")
        self._write_hook_script(script, """
import os, subprocess, sys
sys.stdin.read()
cli = os.environ.get("CODEX_AM_INBOX_CLI")
if cli:
    subprocess.run([cli, "inbox-count", "sid", "--head", "--json"], check=False)
sys.stdout.write("unexpected-output")
sys.exit(0)
""")
        cfg = self._make_codex_cfg(script)
        report = self._run_c(cfg, e2e.load_adapter(cfg))
        self.assertFalse(report["checks"]["probe_expected_output"])
        self.assertFalse(report["checks"]["fake_cli_not_called"])
        self.assertEqual(report["verdict"], "FAIL")

    def test_codex_hook_c_fails_when_config_missing_or_bad(self):
        script = os.path.join(self.tmp, "codex_am_inbox.py")
        self._write_hook_script(script, "import sys\nsys.stdin.read()\n")
        bad_hooks = os.path.join(self.tmp, "bad-hooks.json")
        with open(bad_hooks, "w", encoding="utf-8") as f:
            json.dump({"hooks": {"PreToolUse": []}}, f)
        cfg = self._make_codex_cfg(script, hooks_path=bad_hooks)
        report = self._run_c(cfg, e2e.load_adapter(cfg))
        self.assertFalse(report["checks"]["hook_installed_verified"])
        self.assertEqual(report["verdict"], "FAIL")

    def _make_agy_cfg(self, plugin_dir):
        hooks_path = os.path.join(plugin_dir, "hooks.json")
        cfg = e2e.Config(
            scenarios=["C"],
            mechanism="agy-am-inbox",
            base_profile="",
            debug_profile="fake-debug-agy",
            debug_log=self.debug_log,
            output_dir=os.path.join(self.tmp, "evidence-agy"),
            work_root_base=self.tmp,
            run_id="c-agy",
            agy_root=os.path.join(self.tmp, "agy-root"),
            hook_config=hooks_path,
        ).normalized()
        return cfg

    def test_agy_hook_c_pass_and_config_verified(self):
        plugin_dir = os.path.join(self.tmp, "agy-plugin")
        os.makedirs(plugin_dir, exist_ok=True)
        script = os.path.join(plugin_dir, "agy_am_inbox.py")
        seen = os.path.join(self.tmp, "agy-seen-events.jsonl")
        self._write_hook_script(script, f"""
import json, os, sys
payload = json.loads(sys.stdin.read() or "{{}}")
with open({seen!r}, "a", encoding="utf-8") as fh:
    record = {{"hookEventName": payload.get("hookEventName")}}
    if payload.get("hookEventName") == "Stop":
        record.update({{k: payload.get(k) for k in ("executionNum", "terminationReason", "fullyIdle", "continuationActive")}})
    fh.write(json.dumps(record, ensure_ascii=False) + "\\n")
if os.environ.get("AGENT_MANAGER_SESSION_ID") or os.environ.get("AM_SESSION_ID"):
    sys.stdout.write("AM-ENV-LEAK")
    sys.exit(7)
sys.exit(0)
""")
        with open(os.path.join(plugin_dir, "plugin.json"), "w", encoding="utf-8") as f:
            json.dump({"name": "agy-am-inbox", "version": "0.1.0"}, f)
        handler = {"type": "command", "command": "./agy_am_inbox.py --protocol native", "timeout": 5}
        with open(os.path.join(plugin_dir, "hooks.json"), "w", encoding="utf-8") as f:
            json.dump({"agy-am-inbox": {
                "enabled": True,
                "PreToolUse": [{"matcher": "*", "hooks": [handler]}],
                "PreInvocation": [handler],
                "Stop": [handler],
            }}, f)
        cfg = self._make_agy_cfg(plugin_dir)
        report = self._run_c(cfg, e2e.load_adapter(cfg))
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])
        self.assertTrue(report["checks"]["hook_installed_verified"])
        self.assertTrue(report["checks"]["probe_expected_output"])
        self.assertTrue(report["checks"]["fake_cli_not_called"])
        self.assertTrue(report["checks"]["no_debug_log_written"])
        self.assertTrue(report["checks"]["no_plugin_error_logged"])
        self.assertTrue(report["checks"]["no_leftover_standalone_process"])
        self.assertEqual(report["checks_detail"]["hook_verification"]["config_events_found"],
                         ["PreInvocation", "PreToolUse", "Stop"])
        probes = report["checks_detail"]["probes"]
        self.assertEqual([p["name"] for p in probes], ["PreInvocation", "PreToolUse", "Stop"])
        self.assertEqual(report["metadata"]["probe_names"], ["PreInvocation", "PreToolUse", "Stop"])
        self.assertTrue(all((p["stdout"] or "").strip() == "" for p in probes))
        with open(seen, encoding="utf-8") as fh:
            records = [json.loads(line) for line in fh if line.strip()]
        self.assertEqual([r["hookEventName"] for r in records], ["PreInvocation", "PreToolUse", "Stop"])
        self.assertEqual(records[2], {
            "hookEventName": "Stop",
            "executionNum": 1,
            "terminationReason": "NO_TOOL_CALL",
            "fullyIdle": True,
            "continuationActive": False,
        })

    def test_agy_hook_c_explicit_script_override(self):
        script = os.path.join(self.tmp, "custom_agy_hook.py")
        self._write_hook_script(script, "import sys\nsys.stdin.read()\n")
        plugin_dir = os.path.join(self.tmp, "agy-plugin-empty")
        os.makedirs(plugin_dir, exist_ok=True)
        cfg = self._make_agy_cfg(plugin_dir)
        cfg.hook_script = script
        report = self._run_c(cfg, e2e.load_adapter(cfg))
        self.assertEqual(report["verdict"], "PASS", msg=report["failures"])
        self.assertEqual(report["checks_detail"]["hook_verification"]["source"], "explicit")


TRUST_PANE = (
    "Accessing workspace:\n\n"
    "/tmp/opencode/agent-message-e2e-work-test/A1/workspace\n\n"
    "Do you trust the contents of this project?\n\n"
    "Antigravity CLI requires permission to read, edit, and execute files here.\n\n"
    "> Yes, I trust this folder\n"
    "  No, exit\n\n"
    "  ↑/↓ Navigate · enter Confirm\n"
    "auto · Gemini Helium (Low)  5h 86% (1h01m)  weekly 49% (4d03h)  ctx 0%\n"
)


class FakeAgyStartupRunner(e2e.CommandRunner):
    """Fake runner for startup/footer stages + cleanup; never touches real sessions."""

    def __init__(self, pane, sid="deadbeef"):
        self.pane = pane
        self.sid = sid
        self.sessions = {}
        self.profile_names = set()
        self.calls = []
        self.pane_reads = 0

    def run(self, argv, *, cwd=None, env=None, timeout=30.0, log_argv=None):
        argv = [str(a) for a in argv]
        self.calls.append({"argv": argv, "cwd": cwd, "env": env})
        base = os.path.basename(argv[0])
        if base == "agent-manager" and len(argv) > 1:
            cmd = argv[1]
            if cmd == "env" and len(argv) > 2:
                sub = argv[2]
                if sub == "list":
                    return _res(argv, stdout=json.dumps([{"name": n} for n in sorted(self.profile_names)]))
                if sub == "show":
                    return _res(argv, stdout=json.dumps({"vars": {}}))
                if sub == "set":
                    self.profile_names.add(argv[3])
                    return _res(argv)
                if sub == "rm":
                    self.profile_names.discard(argv[3])
                    return _res(argv)
            if cmd == "spawn":
                name = argv[argv.index("--name") + 1] if "--name" in argv else ""
                directory = argv[argv.index("--directory") + 1] if "--directory" in argv else ""
                self.sessions[self.sid] = {
                    "id": self.sid,
                    "name": name,
                    "directory": directory,
                    "status": "idle",
                    "running": True,
                    "archived": False,
                }
                return _res(argv, stdout=json.dumps({"id": self.sid}))
            if cmd == "read":
                self.pane_reads += 1
                return _res(argv, stdout=self.pane)
            if cmd == "snapshot":
                return _res(argv, stdout=json.dumps({"sessions": list(self.sessions.values())}))
            if cmd == "archive" and len(argv) > 2:
                sid = argv[2]
                if sid in self.sessions:
                    self.sessions[sid]["archived"] = True
                return _res(argv)
            if cmd == "kill" and len(argv) > 2:
                sid = argv[2]
                if sid in self.sessions:
                    self.sessions[sid]["running"] = False
                    self.sessions[sid]["status"] = "dead"
                return _res(argv)
        return _res(argv)


class FakeProfileEnvRunner(e2e.CommandRunner):
    def __init__(self, base_vars=None):
        self.base_vars = dict(base_vars or {})
        self.calls = []

    def run(self, argv, *, cwd=None, env=None, timeout=30.0, log_argv=None):
        argv = [str(a) for a in argv]
        self.calls.append({"argv": argv, "log_argv": list(log_argv) if log_argv else None, "cwd": cwd, "env": env})
        if argv[1:3] == ["env", "list"]:
            return _res(argv, stdout=json.dumps([]))
        if argv[1:3] == ["env", "show"]:
            return _res(argv, stdout=json.dumps({"name": "base", "vars": self.base_vars}))
        if argv[1:3] == ["env", "set"]:
            return _res(argv)
        return _res(argv)


class AgyTrustWrapperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="strict-e2e-agy-wrap-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _cfg(self, debug_profile="agy-prof", base_profile="", run_id="wrap1"):
        return e2e.Config(
            scenarios=["A"],
            mechanism="agy-am-inbox",
            base_profile=base_profile,
            debug_profile=debug_profile,
            debug_log=os.path.join(self.tmp, "agy-debug.log"),
            output_dir=os.path.join(self.tmp, "evidence"),
            work_root_base=self.tmp,
            run_id=run_id,
        ).normalized()

    def test_agy_debug_profile_path_contains_wrapper_and_preserves_original_path(self):
        with _fake_agy_path(os.path.join(self.tmp, "fake-bin")) as real_agy:
            cfg = self._cfg()
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeProfileEnvRunner()
            e = e2e.E2ERunner(cfg, adapter, runner)
            e.work_root = os.path.join(self.tmp, "work-a")
            os.makedirs(e.work_root, exist_ok=True)
            info = e.prepare_agy_trust_wrapper()
            self.assertIsNotNone(info)
            self.assertEqual(info["real_agy"], os.path.abspath(real_agy))
            self.assertEqual(info["model"], "gemini-helium-low")
            self.assertEqual(info["effort"], "low")
            self.assertTrue(os.path.isfile(info["wrapper_path"]))
            self.assertTrue(os.access(info["wrapper_path"], os.X_OK))
            self.assertTrue(info["wrapper_path"].startswith(e.work_root + os.sep))
            e.create_debug_profile()
            env_set = [c["argv"] for c in runner.calls if c["argv"][1:3] == ["env", "set"]]
            self.assertEqual(len(env_set), 1)
            args = env_set[0]
            self.assertIn("AGY_AM_INBOX_DEBUG=1", args)
            path_args = [a for a in args if a.startswith("PATH=")]
            self.assertEqual(len(path_args), 1)
            self.assertEqual(path_args[0], "PATH=" + info["wrapper_dir"] + ":" + os.environ["PATH"])

    def test_agy_profile_preserves_base_profile_path(self):
        with _fake_agy_path(os.path.join(self.tmp, "fake-bin")):
            cfg = self._cfg(base_profile="base-prof", debug_profile="agy-prof-base")
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeProfileEnvRunner(base_vars={"PATH": "/base/original/bin", "KEEP": "x"})
            e = e2e.E2ERunner(cfg, adapter, runner)
            e.work_root = os.path.join(self.tmp, "work-base")
            os.makedirs(e.work_root, exist_ok=True)
            info = e.prepare_agy_trust_wrapper()
            e.create_debug_profile()
            argv = [c["argv"] for c in runner.calls if c["argv"][1:3] == ["env", "set"]][0]
            self.assertIn("PATH=" + info["wrapper_dir"] + ":/base/original/bin", argv)
            self.assertIn("KEEP=x", argv)

    def test_agy_wrapper_dynamic_exact_cwd_args_and_json_escaping(self):
        log_path = os.path.join(self.tmp, "fake-agy.log")
        with _fake_agy_path(os.path.join(self.tmp, "fake-bin"), log_path) as real_agy:
            cfg = self._cfg()
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeProfileEnvRunner()
            e = e2e.E2ERunner(cfg, adapter, runner)
            e.work_root = os.path.join(self.tmp, "work-b")
            os.makedirs(e.work_root, exist_ok=True)
            info = e.prepare_agy_trust_wrapper()
            arg_sets = [
                (os.path.join(self.tmp, "A1", "workspace"), ["--model", "x y", "--flag"]),
                (os.path.join(self.tmp, "A2", "workspace"), ["--a2"]),
                (os.path.join(self.tmp, "A3", "workspace"), ["--a3"]),
                (os.path.join(self.tmp, 'B "quote" workspace'), ["--other"]),
            ]
            for ws, _ in arg_sets:
                os.makedirs(ws, exist_ok=True)
            fake_home = os.path.join(self.tmp, "fake-home")
            settings_dir = os.path.join(fake_home, ".gemini", "antigravity-cli")
            os.makedirs(settings_dir, exist_ok=True)
            settings_path = os.path.join(settings_dir, "settings.json")
            prod_before = '{"trustedWorkspaces":["/production/only"]}\n'
            with open(settings_path, "w", encoding="utf-8") as fh:
                fh.write(prod_before)
            env = os.environ.copy()
            env["HOME"] = fake_home
            for ws, args in arg_sets:
                res = subprocess.run(
                    [info["wrapper_path"], *args],
                    cwd=ws,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(res.returncode, 0, msg=res.stderr)
            with open(settings_path, "r", encoding="utf-8") as fh:
                self.assertEqual(fh.read(), prod_before)
            with open(log_path, "r", encoding="utf-8") as fh:
                records = [json.loads(line) for line in fh.read().splitlines() if line.strip()]
            self.assertEqual(len(records), len(arg_sets))
            seen_workspaces = []
            for rec, (ws, orig_args) in zip(records, arg_sets):
                argv = rec["argv"]
                self.assertEqual(argv[0], os.path.abspath(real_agy))
                self.assertEqual(argv[1 : 1 + len(orig_args)], orig_args)
                rest = argv[1 + len(orig_args) :]
                self.assertEqual(len(rest), 6)
                self.assertEqual(rest[0:4], ["--model", "gemini-helium-low", "--effort", "low"])
                self.assertEqual(rest[4], "--settings")
                payload = json.loads(rest[5])
                expected = os.path.realpath(ws)
                self.assertEqual(payload, {"trustedWorkspaces": [expected]})
                self.assertEqual(len(payload["trustedWorkspaces"]), 1)
                seen_workspaces.append(payload["trustedWorkspaces"][0])
            self.assertEqual(seen_workspaces, [os.path.realpath(ws) for ws, _ in arg_sets])
            self.assertEqual(len(set(seen_workspaces)), len(arg_sets))

    def test_opencode_and_codex_do_not_enable_wrapper_or_modify_path(self):
        for mechanism, base_profile in (("opencode-am-inbox", "ds-auto-go"), ("codex-am-inbox", "")):
            sub = os.path.join(self.tmp, mechanism)
            os.makedirs(sub, exist_ok=True)
            cfg = e2e.Config(
                scenarios=["A"],
                mechanism=mechanism,
                base_profile=base_profile,
                debug_profile=f"{mechanism}-prof",
                debug_log=os.path.join(sub, "debug.log"),
                output_dir=os.path.join(sub, "evidence"),
                work_root_base=sub,
                run_id="no-wrap",
            ).normalized()
            adapter = e2e.load_adapter(cfg)
            base_vars = {"OPENCODE_CONFIG_CONTENT": "dummy"} if base_profile else {}
            runner = FakeProfileEnvRunner(base_vars)
            e = e2e.E2ERunner(cfg, adapter, runner)
            e.work_root = os.path.join(sub, "work")
            os.makedirs(e.work_root, exist_ok=True)
            self.assertIsNone(e.prepare_agy_trust_wrapper())
            self.assertIsNone(e.agy_wrapper_info)
            e.create_debug_profile()
            env_set = [c["argv"] for c in runner.calls if c["argv"][1:3] == ["env", "set"]]
            self.assertEqual(len(env_set), 1)
            self.assertFalse(any(a.startswith("PATH=") for a in env_set[0]), msg=env_set[0])
            self.assertFalse(os.path.exists(os.path.join(e.work_root, "agy-wrapper")))

    def test_cleanup_removes_wrapper_profile_work_root_and_readbacks(self):
        with _fake_agy_path(os.path.join(self.tmp, "fake-bin")):
            cfg = self._cfg(debug_profile="tmp-agy-prof", run_id="cleanup1")
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeCleanupRunner({}, {"tmp-agy-prof"})
            e = e2e.E2ERunner(cfg, adapter, runner)
            e.work_root = os.path.join(self.tmp, "agent-message-e2e-work-cleanup1")
            os.makedirs(e.work_root, exist_ok=True)
            info = e.prepare_agy_trust_wrapper()
            self.assertTrue(os.path.isfile(info["wrapper_path"]))
            e.profile_attempted = True
            cleanup = e.cleanup_all()
            self.assertTrue(cleanup["ok"], msg=cleanup)
            self.assertFalse(os.path.exists(info["wrapper_path"]))
            self.assertFalse(os.path.exists(e.work_root))
            self.assertTrue(cleanup["agy_wrapper"]["exists_before_cleanup"])
            self.assertTrue(cleanup["agy_wrapper"]["removed"])
            self.assertFalse(cleanup["agy_wrapper"]["exists_after"])
            self.assertTrue(cleanup["work_root"]["removed"])
            self.assertFalse(cleanup["profile"]["present_after"])
            self.assertEqual(runner.profile_names, set())

    def test_missing_real_agy_fails_setup_leaves_evidence_and_cleans_up(self):
        empty_bin = os.path.join(self.tmp, "empty-bin")
        os.makedirs(empty_bin, exist_ok=True)
        old_path = os.environ.get("PATH")
        os.environ["PATH"] = empty_bin
        try:
            cfg = e2e.Config(
                scenarios=["A", "B", "C"],
                mechanism="agy-am-inbox",
                base_profile="",
                debug_profile="missing-agy-prof",
                debug_log=os.path.join(self.tmp, "agy-debug.log"),
                output_dir=os.path.join(self.tmp, "evidence"),
                work_root_base=self.tmp,
                run_id="noagy",
                footer_timeout=5.0,
                a_repeat=3,
            ).normalized()
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeAgyStartupRunner("unused", sid="noagy0001")
            e = e2e.E2ERunner(cfg, adapter, runner)
            rc = e.run()
            self.assertEqual(rc, 1)
            self.assertFalse(any(c["argv"][1:2] == ["spawn"] for c in runner.calls))
            with open(os.path.join(self.tmp, "evidence", "summary.json"), encoding="utf-8") as fh:
                summary = json.load(fh)
            self.assertEqual(summary["verdict"], "FAIL")
            self.assertTrue(summary["aborted"])
            self.assertEqual(summary["abort"]["after"], "SETUP")
            self.assertEqual(summary["abort"]["reason"], "setup_failed")
            self.assertEqual(summary["abort"]["skipped_scenarios"], ["A1", "A2", "A3", "B", "C"])
            self.assertIn("agy", summary["abort"]["message"])
            self.assertTrue(summary["cleanup_ok"])
            self.assertEqual(runner.profile_names, set())
            self.assertFalse(os.path.exists(e.work_root))
        finally:
            if old_path is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = old_path


class TrustPromptDetectionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = _parse_cfg([
            "--mechanism", "agy-am-inbox",
            "--debug-profile", "trust-prof",
            "--footer-timeout", "5",
            "--a-repeat", "3",
        ])

    def test_agy_detects_trust_prompt_case_and_newline_robust(self):
        adapter = e2e.AgyAmInboxAdapter(self.cfg)
        wrapped = (
            "Accessing workspace:\n\n/tmp/ws\n\n"
            "do you trust the\nCONTENTS of this project?\n\n"
            "> YES, I TRUST THIS\nFOLDER\n"
            "  No, exit\n"
        )
        blocker = adapter.detect_startup_blocker(wrapped)
        self.assertIsNotNone(blocker)
        self.assertEqual(blocker["root_cause"], "agy_workspace_trust_prompt")
        self.assertEqual(blocker["type"], "agy_workspace_trust_prompt")
        self.assertEqual(blocker["options"], ["Yes, I trust this folder", "No, exit"])
        self.assertTrue(blocker["markers"])
        self.assertIn("YES, I TRUST THIS", blocker["pane"])
        second = adapter.detect_startup_blocker("> YES, I TRUST THIS FOLDER\n")
        self.assertIsNotNone(second)
        self.assertEqual(second["options"], ["Yes, I trust this folder"])
        self.assertIsNone(adapter.detect_startup_blocker("Build · DeepSeek V4.1 Flash 1214 OpenCode Go · max\n"))
        self.assertIsNone(adapter.detect_startup_blocker(""))

        other_oc = e2e.OpenCodeAmInboxAdapter(_parse_cfg(["--a-repeat", "3"]))
        other_codex = e2e.CodexAmInboxAdapter(_parse_cfg(["--mechanism", "codex-am-inbox", "--a-repeat", "3"]))
        self.assertIsNone(other_oc.detect_startup_blocker(TRUST_PANE))
        self.assertIsNone(other_codex.detect_startup_blocker(TRUST_PANE))

    def test_wait_footer_detects_trust_prompt_without_input_or_bypass(self):
        cfg = _parse_cfg([
            "--mechanism", "agy-am-inbox",
            "--debug-profile", "trust-prof",
            "--footer-timeout", "30",
            "--a-repeat", "3",
        ])
        adapter = e2e.AgyAmInboxAdapter(cfg)
        runner = FakeAgyStartupRunner(TRUST_PANE)
        e = e2e.E2ERunner(cfg, adapter, runner)
        ok, err, blocker = e.wait_footer("deadbeef")
        self.assertFalse(ok)
        self.assertIn("agy_workspace_trust_prompt", err)
        self.assertIsNotNone(blocker)
        self.assertEqual(blocker["root_cause"], "agy_workspace_trust_prompt")
        self.assertEqual(blocker["during"], "wait_footer")
        self.assertIn("detected_at", blocker)
        # Only one read (no waiting for footer despite footer text being present)
        # and zero key/Enter/send interactions.
        self.assertEqual(runner.pane_reads, 1)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0]["argv"][1], "read")
        cmd_names = [c["argv"][1] for c in runner.calls]
        self.assertNotIn("send", cmd_names)

    def test_trust_prompt_stops_all_scenarios_preserves_evidence_and_cleans_up(self):
        tmp = tempfile.mkdtemp(prefix="strict-e2e-trust-run-")
        try:
            debug_log = os.path.join(tmp, "agy-debug.log")
            cfg = e2e.Config(
                scenarios=["A", "B", "C"],
                mechanism="agy-am-inbox",
                base_profile="",
                debug_profile="trust-prof",
                debug_log=debug_log,
                output_dir=os.path.join(tmp, "evidence"),
                work_root_base=tmp,
                run_id="trust1",
                footer_timeout=5.0,
                a_repeat=3,
            ).normalized()
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeAgyStartupRunner(TRUST_PANE, sid="deadbeef")
            e = e2e.E2ERunner(cfg, adapter, runner)
            with _fake_agy_path(os.path.join(tmp, "fake-bin")):
                rc = e.run()
            self.assertEqual(rc, 1)

            spawn_calls = [c for c in runner.calls if c["argv"][1:2] == ["spawn"]]
            self.assertEqual(len(spawn_calls), 1, msg=spawn_calls)
            spawned_name = spawn_calls[0]["argv"][spawn_calls[0]["argv"].index("--name") + 1]
            self.assertEqual(spawned_name, "msg-e2e-trust1-a1")
            self.assertFalse(any(c["argv"][1:2] == ["send"] for c in runner.calls))

            a1_dir = os.path.join(tmp, "evidence", "A1")
            with open(os.path.join(a1_dir, "report.json"), encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertEqual(report["verdict"], "FAIL")
            self.assertEqual(report["root_cause"], "agy_workspace_trust_prompt")
            self.assertEqual(report["failure_type"], "agy_workspace_trust_prompt")
            failure = report["failure"]
            self.assertEqual(failure["session_id"], "deadbeef")
            self.assertEqual(failure["session_name"], "msg-e2e-trust1-a1")
            self.assertTrue(failure["workspace"].endswith("/A1/workspace"))
            self.assertEqual(failure["options"], ["Yes, I trust this folder", "No, exit"])
            self.assertIn("Do you trust the contents of this project?", failure["pane"])
            self.assertTrue(failure.get("detected_at"))
            self.assertEqual(report["metadata"]["session_id"], "deadbeef")
            pane_path = os.path.join(a1_dir, "pane_snapshot.txt")
            self.assertTrue(os.path.isfile(pane_path))
            with open(pane_path, encoding="utf-8") as fh:
                self.assertIn("Yes, I trust this folder", fh.read())

            with open(os.path.join(tmp, "evidence", "summary.json"), encoding="utf-8") as fh:
                summary = json.load(fh)
            self.assertEqual(summary["verdict"], "FAIL")
            self.assertTrue(summary["cleanup_ok"])
            self.assertTrue(summary["aborted"])
            self.assertEqual(summary["abort"]["after"], "A1")
            self.assertEqual(summary["abort"]["reason"], "agy_workspace_trust_prompt")
            self.assertEqual(summary["abort"]["skipped_scenarios"], ["A2", "A3", "B", "C"])
            self.assertIn("agy_workspace_trust_prompt", summary["root_causes"])
            self.assertIn("手动", summary["manual_action_required"])
            self.assertIn("重跑", summary["manual_action_required"])
            self.assertEqual(summary["reports"][0]["root_cause"], "agy_workspace_trust_prompt")
            self.assertEqual(summary["cleanup"]["sessions"][0]["sid"], "deadbeef")
            self.assertTrue(summary["cleanup"]["sessions"][0]["archived_confirmed"])
            self.assertTrue(summary["cleanup"]["sessions"][0]["running_false_confirmed"])
            self.assertFalse(summary["cleanup"]["profile"]["present_after"])
            self.assertTrue(summary["cleanup"]["work_root"]["removed"])
            self.assertTrue(summary["cleanup"]["agy_wrapper"]["removed"])
            self.assertFalse(summary["cleanup"]["agy_wrapper"]["exists_after"])
            env_set_calls = [c["argv"] for c in runner.calls if c["argv"][1:3] == ["env", "set"]]
            self.assertEqual(len(env_set_calls), 1)
            wrapper_dir = os.path.join(e.work_root, "agy-wrapper")
            path_args = [a for a in env_set_calls[0] if a.startswith("PATH=")]
            self.assertEqual(len(path_args), 1)
            self.assertTrue(path_args[0].startswith("PATH=" + wrapper_dir + ":"))
            self.assertIn(os.path.join(tmp, "fake-bin"), path_args[0])
            self.assertFalse(os.path.exists(os.path.join(wrapper_dir, "agy")))

            with open(os.path.join(tmp, "evidence", "report.md"), encoding="utf-8") as fh:
                md = fh.read()
            self.assertIn("cleanup_ok", md)
            self.assertIn("agy_workspace_trust_prompt", md)
            self.assertIn("需要用户处理", md)
            self.assertIn("重跑", md)
            self.assertIn("A2: SKIPPED", md)

            self.assertTrue(runner.sessions["deadbeef"]["archived"])
            self.assertFalse(runner.sessions["deadbeef"]["running"])
            self.assertEqual(runner.profile_names, set())
            self.assertFalse(os.path.exists(e.work_root))
            self.assertFalse(os.path.exists(debug_log))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FakeBusyRunner(e2e.CommandRunner):
    """Fake runner supporting busy-scenario setup, sends, status and cleanup."""

    def __init__(self, pane, sid="busy0001", terminal_on_burst=True):
        self.pane = pane
        self.sid = sid
        self.sessions = {}
        self.profile_names = set()
        self.calls = []
        self.sends = []
        self.terminal_on_burst = terminal_on_burst

    def run(self, argv, *, cwd=None, env=None, timeout=30.0, log_argv=None):
        argv = [str(a) for a in argv]
        self.calls.append({"argv": argv, "cwd": cwd, "env": env})
        base = os.path.basename(argv[0])
        if base == "agent-manager" and len(argv) > 1:
            cmd = argv[1]
            if cmd == "env" and len(argv) > 2:
                sub = argv[2]
                if sub == "list":
                    return _res(argv, stdout=json.dumps([{"name": n} for n in sorted(self.profile_names)]))
                if sub == "show":
                    return _res(argv, stdout=json.dumps({"vars": {}}))
                if sub == "set":
                    self.profile_names.add(argv[3])
                    return _res(argv)
                if sub == "rm":
                    self.profile_names.discard(argv[3])
                    return _res(argv)
            if cmd == "spawn":
                name = argv[argv.index("--name") + 1] if "--name" in argv else ""
                directory = argv[argv.index("--directory") + 1] if "--directory" in argv else ""
                self.sessions[self.sid] = {
                    "id": self.sid,
                    "name": name,
                    "directory": directory,
                    "status": "working",
                    "running": True,
                    "archived": False,
                    "agent_session_id": "ses_busy",
                }
                return _res(argv, stdout=json.dumps({"id": self.sid}))
            if cmd == "read":
                return _res(argv, stdout=self.pane)
            if cmd == "snapshot":
                return _res(argv, stdout=json.dumps({"sessions": list(self.sessions.values())}))
            if cmd == "send" and len(argv) > 3:
                text = argv[3]
                self.sends.append({"text": text, "t_ms": e2e.now_ms()})
                if self.terminal_on_burst and ("E2E-MID" in text or "E2E-STOP" in text):
                    self.sessions[self.sid]["status"] = "finished"
                    self.sessions[self.sid]["running"] = False
                return _res(argv, stdout=json.dumps({"ok": True}))
            if cmd == "archive" and len(argv) > 2:
                sid = argv[2]
                if sid in self.sessions:
                    self.sessions[sid]["archived"] = True
                return _res(argv)
            if cmd == "kill" and len(argv) > 2:
                sid = argv[2]
                if sid in self.sessions:
                    self.sessions[sid]["running"] = False
                    self.sessions[sid]["status"] = "dead"
                return _res(argv)
        if base == "agent-manager-cli" and len(argv) > 1 and argv[1] == "inbox-count":
            return _res(argv, stdout=json.dumps({"write_schema_supported": True, "pending": 0}))
        return _res(argv)


class BurstTurnStartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="strict-e2e-turn-start-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _cfg(self, **overrides):
        cfg = e2e.Config(
            scenarios=["A"],
            mechanism="opencode-am-inbox",
            base_profile="",
            debug_profile="busy-prof",
            debug_log=os.path.join(self.tmp, "debug.log"),
            output_dir=os.path.join(self.tmp, "evidence"),
            work_root_base=self.tmp,
            run_id="turn1",
            a_repeat=1,
            footer_timeout=1.0,
            task_start_timeout=1.0,
            turn_start_timeout=1.0,
            run_timeout=2.0,
            sample_interval=0.05,
        )
        for key, value in overrides.items():
            setattr(cfg, key, value)
        return cfg.normalized()

    @staticmethod
    def _completed_task_transcript(completed_ms):
        return e2e.ParsedTranscript(
            session_id="ses_busy",
            tool_calls=[
                e2e.ToolCall(
                    order=0,
                    msg_index=0,
                    created_ms=completed_ms - 50,
                    completed_ms=completed_ms,
                    name="shell",
                    command=e2e.DEFAULT_TASK_COMMANDS[0],
                    output_text="ok",
                    kind="task",
                    task_step=1,
                    exit_code=0,
                )
            ],
        )

    def test_burst_sent_only_after_completed_task_step(self):
        for kind, tag, expected_burst in (("A", "A1", 3), ("B", "B", 1)):
            cfg = self._cfg(output_dir=os.path.join(self.tmp, f"evidence-{kind}"))
            adapter = e2e.OpenCodeAmInboxAdapter(cfg)
            runner = FakeBusyRunner(e2e.DEFAULT_FOOTER + "\n")
            e = e2e.E2ERunner(cfg, adapter, runner)
            e.work_root = os.path.join(self.tmp, f"work-{kind}")
            os.makedirs(e.work_root, exist_ok=True)
            export_calls = []
            completed_at = []
            completed_tx = []

            def fake_export(sid, workspace):
                export_calls.append(e2e.now_ms())
                if len(export_calls) == 1:
                    return e2e.ParsedTranscript(), {"transcript_source": "fake"}
                if len(export_calls) == 2:
                    now = e2e.now_ms()
                    completed_at.append(now)
                    tx = self._completed_task_transcript(now)
                    completed_tx.append(tx)
                    return tx, {"transcript_source": "fake"}
                return completed_tx[-1], {"transcript_source": "fake"}

            e.export_transcript = fake_export
            report = e.run_busy_scenario(kind, tag)
            self.assertGreaterEqual(len(export_calls), 3)
            self.assertEqual(len(completed_at), 1)
            burst_markers = ("E2E-MID", "E2E-STOP")
            burst_sends = [s for s in runner.sends if any(m in s["text"] for m in burst_markers)]
            self.assertEqual(len(burst_sends), expected_burst)
            for s in burst_sends:
                self.assertGreaterEqual(s["t_ms"], completed_at[0])
            self.assertTrue(runner.sends[0]["text"].startswith("你是一个用于验证的只读测试 worker"))
            self.assertTrue(report["checks"]["burst_after_turn_started"], msg=report["failures"])
            self.assertEqual(report["checks_detail"]["task_steps_before_burst"], 1)
            self.assertTrue(report["checks"]["setup_ok"])
            self.assertEqual(report["errors"], [])

    def test_wait_turn_started_retries_export_errors(self):
        cfg = self._cfg(turn_start_timeout=2.0)
        adapter = e2e.OpenCodeAmInboxAdapter(cfg)
        e = e2e.E2ERunner(cfg, adapter, FakeBusyRunner(e2e.DEFAULT_FOOTER + "\n"))
        calls = []

        def fake_export(sid, workspace):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("transcript not ready yet")
            return self._completed_task_transcript(e2e.now_ms()), {"transcript_source": "fake"}

        e.export_transcript = fake_export
        ok, steps, err = e.wait_turn_started("sid", self.tmp)
        self.assertTrue(ok)
        self.assertEqual(steps, 1)
        self.assertIsNone(err)
        self.assertEqual(len(calls), 2)

    def test_turn_start_timeout_does_not_send_burst_and_aborts(self):
        cfg = self._cfg(
            scenarios=["A", "B"],
            run_id="timeout1",
            turn_start_timeout=0.2,
        )
        adapter = e2e.OpenCodeAmInboxAdapter(cfg)
        runner = FakeBusyRunner(e2e.DEFAULT_FOOTER + "\n", terminal_on_burst=False)
        e = e2e.E2ERunner(cfg, adapter, runner)
        export_calls = []

        def fake_export(sid, workspace):
            export_calls.append(e2e.now_ms())
            now = e2e.now_ms()
            tx = e2e.ParsedTranscript(
                session_id="ses_busy",
                tool_calls=[
                    e2e.ToolCall(
                        order=0,
                        msg_index=0,
                        created_ms=now,
                        completed_ms=None,
                        name="shell",
                        command=e2e.DEFAULT_TASK_COMMANDS[0],
                        output_text="",
                        kind="task",
                        task_step=1,
                    )
                ],
            )
            return tx, {"transcript_source": "fake"}

        e.export_transcript = fake_export
        rc = e.run()
        self.assertEqual(rc, 1)
        self.assertGreater(len(export_calls), 0)
        self.assertEqual(len(runner.sends), 1)
        self.assertNotIn("E2E-MID", runner.sends[0]["text"])
        self.assertNotIn("E2E-STOP", runner.sends[0]["text"])
        a1_dir = os.path.join(self.tmp, "evidence", "A1")
        with open(os.path.join(a1_dir, "report.json"), encoding="utf-8") as fh:
            report = json.load(fh)
        self.assertFalse(report["checks"]["setup_ok"])
        self.assertTrue(any("长轮次已开始" in err for err in report["errors"]))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evidence", "B", "report.json")))
        with open(os.path.join(self.tmp, "evidence", "summary.json"), encoding="utf-8") as fh:
            summary = json.load(fh)
        self.assertEqual(summary["verdict"], "FAIL")
        self.assertTrue(summary["aborted"])
        self.assertEqual(summary["abort"]["after"], "A1")
        self.assertEqual(summary["abort"]["skipped_scenarios"], ["B"])
        self.assertTrue(summary["cleanup_ok"])
        self.assertEqual(runner.profile_names, set())


class FailFastTests(unittest.TestCase):
    def _cfg(self, tmp, footer_timeout=0.05):
        return e2e.Config(
            scenarios=["A", "B", "C"],
            mechanism="agy-am-inbox",
            base_profile="",
            debug_profile="ff-prof",
            debug_log=os.path.join(tmp, "agy-debug.log"),
            output_dir=os.path.join(tmp, "evidence"),
            work_root_base=tmp,
            run_id="ff1",
            footer_timeout=footer_timeout,
            a_repeat=3,
        ).normalized()

    def test_footer_timeout_aborts_later_scenarios_and_records_cleanup(self):
        tmp = tempfile.mkdtemp(prefix="strict-e2e-ff-timeout-")
        try:
            cfg = self._cfg(tmp)
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeAgyStartupRunner("booting...\n", sid="beef0001")
            e = e2e.E2ERunner(cfg, adapter, runner)
            with _fake_agy_path(os.path.join(tmp, "fake-bin")):
                rc = e.run()
            self.assertEqual(rc, 1)
            spawn_calls = [c for c in runner.calls if c["argv"][1:2] == ["spawn"]]
            self.assertEqual(len(spawn_calls), 1)
            self.assertFalse(any(c["argv"][1:2] == ["send"] for c in runner.calls))
            with open(os.path.join(tmp, "evidence", "A1", "report.json"), encoding="utf-8") as fh:
                report = json.load(fh)
            self.assertEqual(report["verdict"], "FAIL")
            self.assertIsNone(report.get("root_cause"))
            self.assertTrue(any("footer 未在" in err for err in report["errors"]))
            self.assertFalse(os.path.exists(os.path.join(tmp, "evidence", "A2", "report.json")))
            with open(os.path.join(tmp, "evidence", "summary.json"), encoding="utf-8") as fh:
                summary = json.load(fh)
            self.assertTrue(summary["cleanup_ok"])
            self.assertTrue(summary["aborted"])
            self.assertEqual(summary["abort"]["skipped_scenarios"], ["A2", "A3", "B", "C"])
            self.assertTrue(summary["cleanup"]["sessions"][0]["archived_confirmed"])
            self.assertTrue(summary["cleanup"]["sessions"][0]["running_false_confirmed"])
            self.assertEqual(runner.profile_names, set())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_passing_scenarios_continue_before_cleanup_placeholder(self):
        tmp = tempfile.mkdtemp(prefix="strict-e2e-pass-planned-")
        try:
            cfg = self._cfg(tmp)
            cfg.scenarios = ["A"]
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeAgyStartupRunner("unused", sid="beef0003")
            e = e2e.E2ERunner(cfg, adapter, runner)
            called = []

            def fake_busy(kind, tag):
                called.append(tag)
                report = {
                    "tag": tag,
                    "kind": kind,
                    "core_criterion": e2e.CORE_ACCEPTANCE,
                    "checks": {"setup_ok": True, "cleanup_ok": False},
                    "checks_detail": {},
                    "errors": [],
                    "timeline": {},
                }
                return e2e._finalize_verdict(report)

            e.run_busy_scenario = fake_busy
            with _fake_agy_path(os.path.join(tmp, "fake-bin")):
                e.run()
            self.assertEqual(called, ["A1", "A2", "A3"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_any_scenario_fail_aborts_remaining_and_cleanup_ok_in_summary(self):
        tmp = tempfile.mkdtemp(prefix="strict-e2e-ff-any-")
        try:
            cfg = self._cfg(tmp)
            adapter = e2e.AgyAmInboxAdapter(cfg)
            runner = FakeAgyStartupRunner("unused", sid="beef0002")
            e = e2e.E2ERunner(cfg, adapter, runner)
            called = []

            def fake_busy(kind, tag):
                called.append(tag)
                report = {
                    "tag": tag,
                    "kind": kind,
                    "core_criterion": e2e.CORE_ACCEPTANCE,
                    "checks": {"setup_ok": False},
                    "checks_detail": {},
                    "errors": ["forced failure"],
                    "timeline": {},
                }
                return e2e._finalize_verdict(report)

            e.run_busy_scenario = fake_busy
            with _fake_agy_path(os.path.join(tmp, "fake-bin")):
                rc = e.run()
            self.assertEqual(rc, 1)
            self.assertEqual(called, ["A1"])
            with open(os.path.join(tmp, "evidence", "summary.json"), encoding="utf-8") as fh:
                summary = json.load(fh)
            self.assertTrue(summary["aborted"])
            self.assertEqual(summary["abort"]["after"], "A1")
            self.assertEqual(summary["abort"]["skipped_scenarios"], ["A2", "A3", "B", "C"])
            self.assertEqual(runner.profile_names, set())
            with open(os.path.join(tmp, "evidence", "report.md"), encoding="utf-8") as fh:
                md = fh.read()
            self.assertIn("cleanup_ok", md)
            self.assertIn("A2: SKIPPED", md)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
