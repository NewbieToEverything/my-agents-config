#!/usr/bin/env python3
"""Deterministic offline tests for root_watch.py using fake readers (no real
Agent Manager sessions/files/network/production state are touched)."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

import root_watch as rw


def _session(sid="sid-1", name="msg-e2e-1", status="working", running=True, archived=False):
    return {
        "id": sid,
        "name": name,
        "status": status,
        "running": running,
        "archived": archived,
    }


def _snapshot(*sessions):
    return {"sessions": list(sessions)}


def _read_events(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class RootWatchTests(unittest.TestCase):
    def _make_watch(self, tmp, *, snapshot, inbox=None, panes=None, clock=None, sleep=None, **kwargs):
        events = os.path.join(tmp, "events.jsonl")
        calls = {"snapshot": 0, "inbox": [], "pane": []}

        def snapshot_fn():
            calls["snapshot"] += 1
            return snapshot() if callable(snapshot) else snapshot

        def inbox_fn(sid):
            calls["inbox"].append(sid)
            if callable(inbox):
                return inbox(sid)
            if isinstance(inbox, dict):
                return inbox.get(sid)
            return None

        def pane_fn(sid):
            calls["pane"].append(sid)
            if callable(panes):
                return panes(sid)
            if isinstance(panes, dict):
                return panes.get(sid, "")
            return ""

        watch = rw.RootWatch(
            events,
            snapshot_fn=snapshot_fn,
            inbox_count_fn=inbox_fn,
            pane_reader_fn=pane_fn,
            clock=clock,
            sleep=sleep,
            **kwargs,
        )
        return watch, events, calls

    def test_filters_only_prefix_and_unarchived_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = _snapshot(
                _session("keep", "msg-e2e-keep", "working", True),
                _session("other", "other-1", "waiting", True),
                _session("arch", "msg-e2e-arch", "working", True, archived=True),
                "not-a-dict",
                {"name": "msg-e2e-missing-id"},
            )
            inbox = {
                "keep": {"pending": 0},
                "other": {"pending": 5},
                "arch": {"pending": 2},
            }
            panes = {"other": "unrelated pane must not be read"}
            watch, events_path, calls = self._make_watch(tmp, snapshot=snap, inbox=inbox, panes=panes)

            emitted = watch.poll_once()

            self.assertEqual(calls["inbox"], ["keep"])
            self.assertEqual(calls["pane"], [])
            self.assertEqual([e["kind"] for e in emitted], ["session_state"])
            self.assertEqual(emitted[0]["session_id"], "keep")
            self.assertEqual(emitted[0]["session_name"], "msg-e2e-keep")
            on_disk = _read_events(events_path)
            self.assertEqual(len(on_disk), 1)
            self.assertIn("ts", on_disk[0])

    def test_state_transitions_emit_only_on_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            current = {"sess": _session("s1", "msg-e2e-1", "working", True)}
            pending = {"value": 0}
            watch, _, _ = self._make_watch(
                tmp,
                snapshot=lambda: _snapshot(current["sess"]),
                inbox=lambda sid: {"pending": pending["value"]},
            )

            first = watch.poll_once()
            self.assertEqual(len(first), 1)
            self.assertEqual(
                (first[0]["status"], first[0]["running"], first[0]["pending"]),
                ("working", True, 0),
            )

            self.assertEqual(watch.poll_once(), [])

            current["sess"] = _session("s1", "msg-e2e-1", "working", False)
            by_running = watch.poll_once()
            self.assertEqual(len(by_running), 1)
            self.assertEqual(by_running[0]["kind"], "session_state")
            self.assertEqual(
                (by_running[0]["status"], by_running[0]["running"], by_running[0]["pending"]),
                ("working", False, 0),
            )

            pending["value"] = 2
            by_pending = watch.poll_once()
            self.assertEqual(len(by_pending), 1)
            self.assertEqual(by_pending[0]["kind"], "session_state")
            self.assertEqual(by_pending[0]["pending"], 2)

            current["sess"] = _session("s1", "msg-e2e-1", "idle", False)
            by_status = watch.poll_once()
            self.assertEqual(len(by_status), 1)
            self.assertEqual(by_status[0]["kind"], "session_state")
            self.assertEqual(by_status[0]["status"], "idle")
            self.assertEqual(by_status[0]["pending"], 2)

            self.assertEqual(watch.poll_once(), [])

    def test_waiting_with_pending_reads_pane_tail_and_throttles(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = FakeClock()
            pane_text = "HEAD-" + ("x" * 2500) + "-TAIL"
            watch, _, calls = self._make_watch(
                tmp,
                snapshot=lambda: _snapshot(_session("s1", "msg-e2e-1", "waiting", True)),
                inbox=lambda sid: {"pending": 2},
                panes=lambda sid: pane_text,
                clock=clock,
            )

            first = watch.poll_once()
            self.assertEqual([e["kind"] for e in first], ["session_state", "waiting_with_pending_pane"])
            pane_event = first[1]
            self.assertEqual(pane_event["session_id"], "s1")
            self.assertEqual(pane_event["pending"], 2)
            self.assertEqual(pane_event["pane_tail"], pane_text[-2000:])
            self.assertEqual(len(pane_event["pane_tail"]), 2000)
            self.assertEqual(calls["pane"], ["s1"])

            clock.advance(4.9)
            self.assertEqual(watch.poll_once(), [])
            self.assertEqual(calls["pane"], ["s1"])

            clock.advance(0.2)
            throttled = watch.poll_once()
            self.assertEqual([e["kind"] for e in throttled], ["waiting_with_pending_pane"])
            self.assertEqual(calls["pane"], ["s1", "s1"])

    def test_waiting_without_pending_or_non_waiting_does_not_read_pane(self):
        with tempfile.TemporaryDirectory() as tmp:
            snap = _snapshot(
                _session("wait-zero", "msg-e2e-wz", "waiting", True),
                _session("work-pending", "msg-e2e-wp", "working", True),
                _session("idle-pending", "msg-e2e-ip", "idle", False),
                _session("wait-missing", "msg-e2e-wm", "waiting", True),
                _session("wait-bool", "msg-e2e-wb", "waiting", True),
            )
            inbox = {
                "wait-zero": {"pending": 0},
                "work-pending": {"pending": 4},
                "idle-pending": {"pending": 2},
                "wait-bool": {"pending": True},
            }
            watch, _, calls = self._make_watch(
                tmp,
                snapshot=snap,
                inbox=inbox,
                panes=lambda sid: "should not be read",
            )

            emitted = watch.poll_once()

            self.assertEqual(calls["pane"], [])
            self.assertEqual([e["kind"] for e in emitted], ["session_state"] * 5)
            self.assertFalse(any(e["kind"] == "waiting_with_pending_pane" for e in emitted))

    def test_events_parent_directory_auto_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "nested", "run", "events.jsonl")
            watch = rw.RootWatch(
                events,
                snapshot_fn=lambda: _snapshot(_session()),
                inbox_count_fn=lambda sid: {"pending": 0},
                pane_reader_fn=lambda sid: "",
            )
            watch.poll_once()
            self.assertTrue(os.path.isdir(os.path.dirname(events)))
            rows = _read_events(events)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["kind"], "session_state")
            self.assertIn("ts", rows[0])

    def test_exitcode_file_already_present_exits_without_polling(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.jsonl")
            exitfile = os.path.join(tmp, "strict_e2e.exitcode")
            with open(exitfile, "w", encoding="utf-8") as fh:
                fh.write("0\n")

            def fail(*_args, **_kwargs):
                raise AssertionError("must not poll or act once exitcode file exists")

            watch = rw.RootWatch(
                events,
                exitcode_file=exitfile,
                snapshot_fn=fail,
                inbox_count_fn=fail,
                pane_reader_fn=fail,
            )
            self.assertEqual(watch.run(), 0)
            rows = _read_events(events)
            self.assertEqual([r["kind"] for r in rows], ["supervisor_start", "supervisor_stop"])
            self.assertEqual(rows[1]["reason"], "exitcode_file")

    def test_exitcode_file_created_during_run_stops_after_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.jsonl")
            exitfile = os.path.join(tmp, "strict_e2e.exitcode")
            snap_calls = []

            def snap():
                snap_calls.append(1)
                return {"sessions": []}

            def sleep(seconds):
                self.assertGreaterEqual(seconds, 0.1)
                with open(exitfile, "w", encoding="utf-8") as fh:
                    fh.write("0\n")

            watch = rw.RootWatch(
                events,
                interval=0.5,
                exitcode_file=exitfile,
                snapshot_fn=snap,
                inbox_count_fn=lambda sid: None,
                pane_reader_fn=lambda sid: "",
                sleep=sleep,
            )
            self.assertEqual(watch.run(), 0)
            self.assertEqual(len(snap_calls), 1)
            rows = _read_events(events)
            self.assertEqual(rows[-1]["kind"], "supervisor_stop")
            self.assertEqual(rows[-1]["reason"], "exitcode_file")

    def test_max_seconds_exits_normally(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.jsonl")
            clock = FakeClock(0.0)
            snap_calls = []

            def snap():
                snap_calls.append(1)
                return {"sessions": []}

            def sleep(seconds):
                clock.advance(seconds)

            watch = rw.RootWatch(
                events,
                interval=0.2,
                max_seconds=0.3,
                snapshot_fn=snap,
                inbox_count_fn=lambda sid: None,
                pane_reader_fn=lambda sid: "",
                clock=clock,
                sleep=sleep,
            )
            self.assertEqual(watch.run(), 0)
            self.assertEqual(len(snap_calls), 2)
            rows = _read_events(events)
            self.assertEqual(rows[-1]["kind"], "supervisor_stop")
            self.assertEqual(rows[-1]["reason"], "max_seconds")

    def test_malformed_external_payloads_and_failures_do_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.jsonl")

            def broken_snapshot():
                raise RuntimeError("snapshot failed")

            watch = rw.RootWatch(
                events,
                snapshot_fn=broken_snapshot,
                inbox_count_fn=lambda sid: None,
                pane_reader_fn=lambda sid: None,
            )
            self.assertEqual(watch.poll_once(), [])

            watch_bad_shape = rw.RootWatch(
                events,
                snapshot_fn=lambda: {"sessions": "not-a-list"},
                inbox_count_fn=lambda sid: None,
                pane_reader_fn=lambda sid: None,
            )
            self.assertEqual(watch_bad_shape.poll_once(), [])

            def broken_inbox(sid):
                raise RuntimeError("inbox failed")

            def broken_pane(sid):
                raise RuntimeError("read failed")

            watch_partial = rw.RootWatch(
                events,
                snapshot_fn=lambda: _snapshot(
                    _session("s1", "msg-e2e-1", "waiting", True),
                    _session("s2", "msg-e2e-2", "working", True),
                ),
                inbox_count_fn=lambda sid: {"pending": 3} if sid == "s1" else broken_inbox(sid),
                pane_reader_fn=broken_pane,
            )
            emitted = watch_partial.poll_once()
            kinds = [e["kind"] for e in emitted]
            self.assertEqual(kinds.count("session_state"), 2)
            self.assertEqual(kinds.count("waiting_with_pending_pane"), 1)
            pane_event = next(e for e in emitted if e["kind"] == "waiting_with_pending_pane")
            self.assertEqual(pane_event["pane_tail"], "")
            self.assertEqual(pane_event["session_id"], "s1")

            watch_shape_items = rw.RootWatch(
                events,
                snapshot_fn=lambda: _snapshot("bad-item", None),
                inbox_count_fn=lambda sid: None,
                pane_reader_fn=lambda sid: None,
            )
            self.assertEqual(watch_shape_items.poll_once(), [])

            # Non-string pane result is coerced, missing pending is tolerated.
            watch_none = rw.RootWatch(
                events,
                snapshot_fn=lambda: _snapshot(_session("s3", "msg-e2e-3", "idle", False)),
                inbox_count_fn=lambda sid: None,
                pane_reader_fn=lambda sid: None,
            )
            rows = watch_none.poll_once()
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["pending"])

    def test_default_command_helpers_fail_soft(self):
        with mock.patch.object(rw.subprocess, "run", side_effect=OSError("missing")):
            self.assertIsNone(rw.run_json(["agent-manager", "snapshot", "--json"]))
            self.assertEqual(rw.run_text(["agent-manager", "read", "sid-1"]), "")

        cp_nonzero = subprocess.CompletedProcess(
            args=["agent-manager", "snapshot", "--json"],
            returncode=1,
            stdout='{"sessions": []}',
            stderr="failed",
        )
        with mock.patch.object(rw.subprocess, "run", return_value=cp_nonzero):
            self.assertIsNone(rw.run_json(["agent-manager", "snapshot", "--json"]))
            self.assertEqual(rw.run_text(["agent-manager", "read", "sid-1"]), "")

        cp_bad_json = subprocess.CompletedProcess(
            args=["agent-manager", "snapshot", "--json"],
            returncode=0,
            stdout="not-json",
            stderr="",
        )
        with mock.patch.object(rw.subprocess, "run", return_value=cp_bad_json):
            self.assertIsNone(rw.run_json(["agent-manager", "snapshot", "--json"]))
            self.assertEqual(rw.run_text(["agent-manager", "read", "sid-1"]), "not-json")

        with mock.patch.object(
            rw.subprocess, "run", side_effect=subprocess.TimeoutExpired(["agent-manager"], 5)
        ):
            self.assertIsNone(rw.run_json(["agent-manager", "snapshot", "--json"]))
            self.assertEqual(rw.run_text(["agent-manager", "read", "sid-1"]), "")

    def test_default_readers_only_issue_read_only_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.jsonl")
            calls = []
            outputs = {
                ("agent-manager", "snapshot", "--json"): json.dumps(
                    _snapshot(_session("sid-1", "msg-e2e-1", "waiting", True))
                ),
                ("agent-manager-cli", "inbox-count", "sid-1", "--head", "--json"): json.dumps(
                    {"pending": 1}
                ),
                ("agent-manager", "read", "sid-1"): "pane output",
            }

            def fake_run(argv, capture_output=True, text=True, timeout=5.0, **_kwargs):
                calls.append(list(argv))
                key = tuple(argv)
                if key not in outputs:
                    raise AssertionError(f"unexpected command: {argv}")
                return subprocess.CompletedProcess(argv, 0, outputs[key], "")

            with mock.patch.object(rw.subprocess, "run", side_effect=fake_run):
                watch = rw.RootWatch(events)
                emitted = watch.poll_once()

            self.assertEqual(
                calls,
                [
                    ["agent-manager", "snapshot", "--json"],
                    ["agent-manager-cli", "inbox-count", "sid-1", "--head", "--json"],
                    ["agent-manager", "read", "sid-1"],
                ],
            )
            self.assertEqual(
                [e["kind"] for e in emitted],
                ["session_state", "waiting_with_pending_pane"],
            )
            self.assertEqual(emitted[1]["pane_tail"], "pane output")
            forbidden = {
                "send",
                "approve",
                "confirm",
                "receive",
                "archive",
                "kill",
                "spawn",
                "keys",
                "key",
                "type",
            }
            for argv in calls:
                self.assertFalse(set(argv[1:]) & forbidden, argv)

    def test_cli_defaults_and_non_empty_prefix_guard(self):
        parser = rw.build_arg_parser()
        args = parser.parse_args(["--events", "events.jsonl"])
        self.assertEqual(args.prefix, "msg-e2e-")
        self.assertEqual(args.interval, 0.5)
        self.assertEqual(args.max_seconds, 1800.0)
        with self.assertRaises(ValueError):
            rw.RootWatch("events.jsonl", prefix="")


if __name__ == "__main__":
    unittest.main(verbosity=2)
