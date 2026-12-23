#!/usr/bin/env python3
"""ROOT-side read-only supervisor for strict_e2e runs.

Polls Agent Manager snapshot + inbox-count, records session state transitions
as JSONL, and captures pane tails when a self-created test session enters
waiting with pending messages. It is an optional observation aid:
strict_e2e.py remains the sole verdict authority.

Read-only guarantees: only ``agent-manager snapshot --json``,
``agent-manager-cli inbox-count <sid> --head --json`` and
``agent-manager read <sid>`` are invoked. It never sends keys/text, approves
or confirms popups, receives/consumes inbox messages, touches unrelated
sessions, or modifies production configuration/plugins/state.db. It only
writes the local events JSONL file.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from typing import Any, Callable, Optional

DEFAULT_PREFIX = "msg-e2e-"
DEFAULT_INTERVAL = 0.5
DEFAULT_MAX_SECONDS = 1800.0
DEFAULT_PANE_THROTTLE_SECONDS = 5.0
PANE_TAIL_CHARS = 2000
COMMAND_TIMEOUT_SECONDS = 5.0


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def run_json(argv: list[str], timeout: float = COMMAND_TIMEOUT_SECONDS) -> Optional[Any]:
    """Run a read-only command and decode JSON stdout; failures return None."""
    try:
        cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    if cp.returncode != 0:
        return None
    try:
        return json.loads(cp.stdout)
    except Exception:
        return None


def run_text(argv: list[str], timeout: float = COMMAND_TIMEOUT_SECONDS) -> str:
    """Run a read-only command and return stdout text; failures return ''."""
    try:
        cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except Exception:
        return ""
    return cp.stdout if cp.returncode == 0 else ""


class RootWatch:
    """Read-only polling supervisor with injectable readers for offline tests."""

    def __init__(
        self,
        events_path: str,
        *,
        log_path: str = "",
        prefix: str = DEFAULT_PREFIX,
        interval: float = DEFAULT_INTERVAL,
        exitcode_file: str = "",
        max_seconds: float = DEFAULT_MAX_SECONDS,
        pane_throttle_seconds: float = DEFAULT_PANE_THROTTLE_SECONDS,
        agent_manager_bin: str = "agent-manager",
        agent_manager_cli_bin: str = "agent-manager-cli",
        snapshot_fn: Optional[Callable[[], Any]] = None,
        inbox_count_fn: Optional[Callable[[str], Any]] = None,
        pane_reader_fn: Optional[Callable[[str], Any]] = None,
        clock: Optional[Callable[[], float]] = None,
        sleep: Optional[Callable[[float], Any]] = None,
        timestamp: Optional[Callable[[], str]] = None,
    ) -> None:
        if not isinstance(prefix, str) or not prefix:
            raise ValueError("prefix must be a non-empty string")
        self.events_path = events_path
        self.log_path = log_path or ""
        self.prefix = prefix
        self.interval = interval
        self.exitcode_file = exitcode_file or ""
        self.max_seconds = max_seconds
        self.pane_throttle_seconds = pane_throttle_seconds
        self.agent_manager_bin = agent_manager_bin
        self.agent_manager_cli_bin = agent_manager_cli_bin
        self.snapshot_fn = snapshot_fn or self._default_snapshot
        self.inbox_count_fn = inbox_count_fn or self._default_inbox_count
        self.pane_reader_fn = pane_reader_fn or self._default_read_pane
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.timestamp = timestamp or now_iso
        self._state: dict[str, tuple[Any, Any, Any]] = {}
        self._last_pane_emit: dict[str, float] = {}

    def _default_snapshot(self) -> Optional[Any]:
        return run_json([self.agent_manager_bin, "snapshot", "--json"])

    def _default_inbox_count(self, sid: str) -> Optional[Any]:
        return run_json([self.agent_manager_cli_bin, "inbox-count", sid, "--head", "--json"])

    def _default_read_pane(self, sid: str) -> str:
        return run_text([self.agent_manager_bin, "read", sid])

    def _safe_snapshot(self) -> Optional[Any]:
        try:
            return self.snapshot_fn()
        except Exception:
            return None

    def _safe_inbox_count(self, sid: str) -> Optional[Any]:
        try:
            return self.inbox_count_fn(sid)
        except Exception:
            return None

    def _safe_read_pane(self, sid: str) -> str:
        try:
            pane = self.pane_reader_fn(sid)
        except Exception:
            return ""
        if pane is None:
            return ""
        return pane if isinstance(pane, str) else str(pane)

    def emit(self, event: dict[str, Any]) -> dict[str, Any]:
        payload = {"ts": self.timestamp(), **event}
        parent = os.path.dirname(self.events_path) or "."
        os.makedirs(parent, exist_ok=True)
        with open(self.events_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return payload

    def poll_once(self) -> list[dict[str, Any]]:
        """Poll snapshot + inbox-count once and emit transitions/pane captures."""
        emitted: list[dict[str, Any]] = []
        snapshot = self._safe_snapshot()
        if not isinstance(snapshot, dict):
            return emitted
        sessions = snapshot.get("sessions")
        if not isinstance(sessions, list):
            return emitted

        for sess in sessions:
            if not isinstance(sess, dict):
                continue
            sid = str(sess.get("id") or "")
            name = str(sess.get("name") or "")
            if not sid or not name.startswith(self.prefix):
                continue
            if sess.get("archived"):
                continue

            status = sess.get("status")
            running = sess.get("running")
            inbox = self._safe_inbox_count(sid)
            pending = inbox.get("pending") if isinstance(inbox, dict) else None

            key = (status, running, pending)
            if self._state.get(sid) != key:
                self._state[sid] = key
                emitted.append(
                    self.emit(
                        {
                            "kind": "session_state",
                            "session_id": sid,
                            "session_name": name,
                            "status": status,
                            "running": running,
                            "pending": pending,
                        }
                    )
                )

            if (
                status == "waiting"
                and isinstance(pending, int)
                and not isinstance(pending, bool)
                and pending > 0
            ):
                now = self.clock()
                last = self._last_pane_emit.get(sid)
                if last is None or now - last >= self.pane_throttle_seconds:
                    self._last_pane_emit[sid] = now
                    pane = self._safe_read_pane(sid)
                    emitted.append(
                        self.emit(
                            {
                                "kind": "waiting_with_pending_pane",
                                "session_id": sid,
                                "session_name": name,
                                "pending": pending,
                                "pane_tail": pane[-PANE_TAIL_CHARS:],
                            }
                        )
                    )
        return emitted

    def run(self) -> int:
        self.emit(
            {
                "kind": "supervisor_start",
                "log": self.log_path,
                "prefix": self.prefix,
            }
        )
        started = self.clock()
        while True:
            if self.exitcode_file and os.path.exists(self.exitcode_file):
                self.emit({"kind": "supervisor_stop", "reason": "exitcode_file"})
                return 0
            if self.max_seconds >= 0 and self.clock() - started >= self.max_seconds:
                self.emit({"kind": "supervisor_stop", "reason": "max_seconds"})
                return 0
            self.poll_once()
            self.sleep(max(0.1, self.interval))


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description=(
            "只读轮询 Agent Manager 自建测试会话（snapshot/inbox-count/read）并写 JSONL 事件；"
            "不发送按键/不审批弹窗/不消费 inbox。"
        )
    )
    ap.add_argument("--log", default="", help="strict_e2e 标准输出日志路径（仅记录到 supervisor_start 事件）")
    ap.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help=f"仅观察名称以此前缀开头的未归档自建测试会话（默认 {DEFAULT_PREFIX}）",
    )
    ap.add_argument("--events", required=True, help="JSONL 事件输出路径（父目录自动创建）")
    ap.add_argument("--interval", type=float, default=DEFAULT_INTERVAL, help="轮询间隔秒（默认 0.5，最小睡 0.1）")
    ap.add_argument("--exitcode-file", default="", help="该文件出现后正常退出")
    ap.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_SECONDS, help="最长运行秒数，超时正常退出")
    ap.add_argument(
        "--pane-throttle-seconds",
        type=float,
        default=DEFAULT_PANE_THROTTLE_SECONDS,
        help="同一会话 waiting pane 抓取最小间隔秒（默认 5）",
    )
    ap.add_argument("--agent-manager-bin", default="agent-manager", help="agent-manager 可执行文件")
    ap.add_argument("--agent-manager-cli-bin", default="agent-manager-cli", help="agent-manager-cli 可执行文件")
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not args.prefix:
        parser.error("--prefix 不能为空（避免匹配无关会话）")
    watch = RootWatch(
        args.events,
        log_path=args.log,
        prefix=args.prefix,
        interval=args.interval,
        exitcode_file=args.exitcode_file,
        max_seconds=args.max_seconds,
        pane_throttle_seconds=args.pane_throttle_seconds,
        agent_manager_bin=args.agent_manager_bin,
        agent_manager_cli_bin=args.agent_manager_cli_bin,
    )
    try:
        return watch.run()
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        print(f"root_watch: 写入事件失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
