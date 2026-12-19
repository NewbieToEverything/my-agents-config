#!/usr/bin/env python3
"""Self-tests for strict_e2e.py using fake data and a fake runner (no real
Agent Manager sessions/profiles/credentials are touched)."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shutil
import tempfile
import unittest

import strict_e2e as e2e

BASE = 1_700_000_000_000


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
        _task_call(0, 1, 2000, 2100),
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
        _task_call(0, 1, 1500, 1600),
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
        self.assertIn("idle 后原生投递兜底一律 FAIL", helptext)


if __name__ == "__main__":
    unittest.main(verbosity=2)
