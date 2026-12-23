#!/usr/bin/env python3
"""Strict, isolated E2E test harness for Agent message/inbox mechanisms.

Default adapter: OpenCode + Agent Manager + opencode-am-inbox debug events
(AFTER_APPEND / STEER_SENT / BEFORE_DEFER / BEFORE_FAILOPEN / STEER_ERR / EMPTY).
Built-in adapters also cover Codex (codex-am-inbox) and agy (agy-am-inbox).

The harness implements the mandatory acceptance rule from
my-agents-config/rules/AGENT_MESSAGING_TESTING.md: messages sent during a long
working turn MUST be actively drained by the agent via receive BEFORE the turn
ends (idle/finished). Native post-turn delivery from agent-manager is never an
acceptable fallback.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import importlib.util
import json
import os
import pathlib
import random
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import unittest
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

CORE_ACCEPTANCE = (
    "长轮次 working 期间发送多条消息，必须在当前轮次结束（idle/finished）之前由 agent 主动通过 "
    "receive 收取并清空；即使轮次结束后最终收到了消息，只要未在轮次结束前收取，一律判 FAIL，"
    "严禁依赖 agent-manager 的轮次后原生投递兜底。"
)
DEFAULT_FOOTER = "Build · DeepSeek V4.1 Flash 1214 OpenCode Go · max"
DEFAULT_DEBUG_LOG = "~/.local/state/agent-scheduler/opencode-am-inbox.log"
DEFAULT_PLUGIN_LOG = "~/.local/share/opencode/log/opencode.log"
DEFAULT_RECEIVE_REGEX = r"agent-manager-cli\s+receive\b"
DEFAULT_CODEX_DEBUG_LOG = "~/.local/state/agent-scheduler/codex-am-inbox.log"
DEFAULT_AGY_DEBUG_LOG = "~/.local/state/agent-scheduler/agy-am-inbox.log"
DEFAULT_CODEX_FOOTER = "GPT-6-Luna low"
DEFAULT_AGY_FOOTER = "Gemini Helium (Low)"
DEFAULT_AGY_MODEL = "gemini-helium-low"
DEFAULT_AGY_EFFORT = "low"

# Expected event expressions: comma-separated terms are AND requirements; `|`
# inside a term means any of its alternatives; a trailing `*` matches a prefix.
MECHANISM_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "opencode-am-inbox": {
        "agent_tool": "opencode",
        "base_profile": "ds-auto-go",
        "debug_env": "OPENCODE_AM_INBOX_DEBUG",
        "debug_env_value": "1",
        "debug_log": DEFAULT_DEBUG_LOG,
        "expected_debug_events": ["AFTER_APPEND", "STEER_SENT"],
        "forbidden_debug_events": ["STEER_ERR"],
        "empty_debug_event": "EMPTY",
        "footer": DEFAULT_FOOTER,
        "plugin_id": "opencode-am-inbox",
        "plugin_log": DEFAULT_PLUGIN_LOG,
    },
    "codex-am-inbox": {
        "agent_tool": "codex",
        "base_profile": "",
        "debug_env": "CODEX_AM_INBOX_DEBUG",
        "debug_env_value": "1",
        "debug_log": DEFAULT_CODEX_DEBUG_LOG,
        "expected_debug_events": ["AFTER_REMIND|BEFORE_DEFER"],
        "forbidden_debug_events": ["FAIL_OPEN_*"],
        "empty_debug_event": "EMPTY",
        "footer": DEFAULT_CODEX_FOOTER,
        "plugin_id": "codex-am-inbox",
        "plugin_log": DEFAULT_PLUGIN_LOG,
    },
    "agy-am-inbox": {
        "agent_tool": "antigravity",
        "base_profile": "",
        "debug_env": "AGY_AM_INBOX_DEBUG",
        "debug_env_value": "1",
        "debug_log": DEFAULT_AGY_DEBUG_LOG,
        "expected_debug_events": ["BEFORE_REMIND|BEFORE_DEFER"],
        "forbidden_debug_events": ["FAIL_OPEN_*"],
        "empty_debug_event": "EMPTY",
        "footer": DEFAULT_AGY_FOOTER,
        "plugin_id": "agy-am-inbox",
        "plugin_log": DEFAULT_PLUGIN_LOG,
    },
}


def normalize_agent_tool(tool: Optional[str]) -> Optional[str]:
    if not isinstance(tool, str):
        return tool
    value = tool.strip()
    if value.lower() == "agy":
        return "antigravity"
    return value


def resolve_mechanism(mechanism: Optional[str], agent_tool: Optional[str]) -> str:
    if isinstance(mechanism, str) and mechanism.strip():
        return mechanism.strip()
    tool = (agent_tool or "").strip().lower()
    if tool == "codex":
        return "codex-am-inbox"
    if tool in ("agy", "antigravity"):
        return "agy-am-inbox"
    return "opencode-am-inbox"


def mechanism_defaults(mechanism: Optional[str]) -> Dict[str, Any]:
    key = (mechanism or "opencode-am-inbox").strip()
    base = MECHANISM_DEFAULTS.get(key) or MECHANISM_DEFAULTS["opencode-am-inbox"]
    out = dict(base)
    out["expected_debug_events"] = list(base["expected_debug_events"])
    out["forbidden_debug_events"] = list(base["forbidden_debug_events"])
    return out


def _event_pattern_matches(pattern: str, code: str) -> bool:
    p = (pattern or "").strip()
    if not p:
        return False
    if p.endswith("*"):
        return code.startswith(p[:-1])
    return code == p


def _event_expr_matches(expr: str, codes: Iterable[str]) -> bool:
    options = [x.strip() for x in (expr or "").split("|") if x.strip()]
    codes_list = list(codes)
    return any(_event_pattern_matches(opt, code) for opt in options for code in codes_list)


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "content"):
                    value = item.get(key)
                    if isinstance(value, str):
                        parts.append(value)
                        break
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict):
        for key in ("text", "content"):
            value = content.get(key)
            if isinstance(value, str):
                return value
    return ""

DEFAULT_TASK_COMMANDS = [
    "find /usr/lib -maxdepth 2 -type f | wc -l",
    "find /usr/share -maxdepth 2 -type d | wc -l",
    "sha256sum /usr/bin/env",
    "du -sh /usr/share/doc 2>/dev/null | head -1",
    "find /usr/include -maxdepth 2 -type f | wc -l",
    "ls -la /etc | head -5",
    "head -3 /etc/hosts",
    "uname -a",
    "sha256sum /usr/bin/bash",
    "find /usr/share -maxdepth 1 -type d | wc -l",
    "wc -l /etc/services",
    "sha256sum /usr/bin/python3 2>/dev/null || true",
    "ls -la /usr/lib | head -5",
    "head -3 /etc/os-release",
    "wc -l /etc/passwd",
    "head -3 /etc/issue",
    "sha256sum /usr/bin/ls",
    "ls -la /usr/share | head -5",
]

REDACT_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}"), "sk-***"),
    (re.compile(r"ghp_[A-Za-z0-9]{10,}"), "ghp_***"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1***"),
    (re.compile(r"(?i)((?:api[_-]?key|access[_-]?key|secret|token|password|passwd)\s*[=:]\s*)[^\s,;\"']+"), r"\1***"),
]


def sanitize_text(text: Any, max_len: Optional[int] = None) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        try:
            text = json.dumps(text, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            text = str(text)
    for pat, repl in REDACT_PATTERNS:
        text = pat.sub(repl, text)
    if max_len is not None and len(text) > max_len:
        return text[:max_len] + f"...<truncated {len(text) - max_len} chars>"
    return text


def now_ms() -> int:
    return int(time.time() * 1000)


def ms_to_iso(ms: Optional[int]) -> Optional[str]:
    if ms is None:
        return None
    return _dt.datetime.fromtimestamp(ms / 1000.0, tz=_dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso_ms(value: Any) -> Optional[int]:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = _dt.datetime.fromisoformat(s)
    except Exception:
        m = re.match(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)$", s)
        if not m:
            return None
        frac = (m.group(2) or "")[:6].ljust(6, "0")
        try:
            dt = _dt.datetime.fromisoformat(f"{m.group(1)}.{frac}{m.group(3)}")
        except Exception:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    return int(dt.timestamp() * 1000)


def _ms_from_any(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        if v <= 0:
            return None
        if v > 1e11:
            return int(v)
        if v > 1e8:
            return int(v * 1000)
        return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        if s.isdigit():
            return _ms_from_any(int(s))
        return parse_iso_ms(s)
    return None


def extract_json_object(text: Any) -> Optional[dict]:
    if isinstance(text, dict):
        return text
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    decoder = json.JSONDecoder()
    pos = 0
    length = len(stripped)
    while pos < length:
        idx = stripped.find("{", pos)
        if idx < 0:
            break
        try:
            obj, end = decoder.raw_decode(stripped[idx:])
            if isinstance(obj, dict):
                return obj
            pos = idx + max(1, int(end))
        except Exception:
            pos = idx + 1
    try:
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def extract_spawn_session_id(text: Any) -> Optional[str]:
    obj = extract_json_object(text)
    if isinstance(obj, dict):
        for key in ("id", "session_id", "sessionId", "session", "agent_session_id"):
            v = obj.get(key)
            if isinstance(v, str) and v:
                return v
            if isinstance(v, dict):
                nested = extract_spawn_session_id(v)
                if nested:
                    return nested
        for key in ("sessions", "items", "results"):
            v = obj.get(key)
            if isinstance(v, list) and v:
                for item in v:
                    if isinstance(item, dict):
                        sid = extract_spawn_session_id(item)
                        if sid:
                            return sid
    if isinstance(text, str):
        m = re.search(r"\b([0-9a-f]{8})\b", text)
        if m:
            return m.group(1)
    return None


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class CommandResult:
    argv_log: List[str]
    rc: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.timed_out and self.error is None


class CommandRunner:
    """Isolated subprocess runner (real runner by default; fakeable in tests)."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        timeout: float = 30.0,
        log_argv: Optional[Sequence[str]] = None,
        stdin_text: Optional[str] = None,
    ) -> CommandResult:
        start = time.monotonic()
        display = list(log_argv) if log_argv is not None else [str(a) for a in argv]
        try:
            proc = subprocess.Popen(
                [str(a) for a in argv],
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                text=True,
                errors="replace",
                start_new_session=True,
            )
        except Exception as exc:
            return CommandResult(
                display,
                None,
                "",
                "",
                False,
                int((time.monotonic() - start) * 1000),
                error=f"spawn failed: {type(exc).__name__}: {exc}",
            )
        timed_out = False
        try:
            out, err = proc.communicate(input=stdin_text, timeout=max(0.1, timeout))
            rc: Optional[int] = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = None
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except Exception:
                pass
            try:
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    pass
            try:
                out, err = proc.communicate(timeout=2.0)
            except Exception:
                out, err = "", ""
        return CommandResult(
            display,
            rc,
            out or "",
            err or "",
            timed_out,
            int((time.monotonic() - start) * 1000),
            error="timeout" if timed_out else None,
        )


@dataclass
class DebugEvent:
    t_ms: int
    code: str
    pending: Optional[int]
    head_key: Optional[str]
    raw: str = ""

    def to_dict(self) -> dict:
        return {
            "t_ms": self.t_ms,
            "t": ms_to_iso(self.t_ms),
            "code": self.code,
            "pending": self.pending,
            "headKey": self.head_key,
        }


@dataclass
class InboxSample:
    t_ms: int
    status: Optional[str]
    running: Optional[bool]
    archived: Optional[bool]
    pending: Optional[int]
    head_id: Optional[str]
    head_blocked: Optional[bool]
    note: str = ""
    snapshot_error: Optional[str] = None
    inbox_error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "t_ms": self.t_ms,
            "t": ms_to_iso(self.t_ms),
            "status": self.status,
            "running": self.running,
            "archived": self.archived,
            "pending": self.pending,
            "head_id": self.head_id,
            "head_blocked": self.head_blocked,
            "note": self.note,
            "snapshot_error": self.snapshot_error,
            "inbox_error": self.inbox_error,
        }


@dataclass
class ToolCall:
    order: int
    msg_index: Optional[int]
    created_ms: Optional[int]
    completed_ms: Optional[int]
    name: str
    command: str
    output_text: str
    kind: str = "other"
    task_step: Optional[int] = None
    state_status: Optional[str] = None
    exit_code: Optional[int] = None
    has_reminder: bool = False
    has_defer_notice: bool = False
    receive_result: Optional[dict] = None

    def to_summary(self) -> dict:
        return {
            "order": self.order,
            "msg_index": self.msg_index,
            "created_ms": self.created_ms,
            "created": ms_to_iso(self.created_ms),
            "completed_ms": self.completed_ms,
            "completed": ms_to_iso(self.completed_ms),
            "name": self.name,
            "kind": self.kind,
            "task_step": self.task_step,
            "command": sanitize_text(self.command, 600),
            "state_status": self.state_status,
            "exit": self.exit_code,
            "output_len": len(self.output_text or ""),
            "output_excerpt": sanitize_text(self.output_text, 500),
            "has_am_inbox_reminder": self.has_reminder,
            "has_defer_notice": self.has_defer_notice,
            "receive_result": _sanitize_receive_result(self.receive_result),
        }


def _sanitize_receive_result(res: Optional[dict]) -> Optional[dict]:
    if not isinstance(res, dict):
        return None
    out = {}
    for k in ("status", "empty", "blocked", "consumed", "claim_lost", "id", "mode"):
        if k in res:
            out[k] = res[k]
    if "body" in res:
        out["body"] = sanitize_text(res["body"], 300)
    return out


@dataclass
class ParsedTranscript:
    session_id: Optional[str] = None
    tool_calls: List[ToolCall] = field(default_factory=list)
    assistant_texts: List[dict] = field(default_factory=list)
    user_messages: List[dict] = field(default_factory=list)
    idle_events: List[dict] = field(default_factory=list)
    raw_keys: List[str] = field(default_factory=list)

    def to_summary(self) -> dict:
        return {
            "session_id": self.session_id,
            "tool_calls": [tc.to_summary() for tc in self.tool_calls],
            "assistant_texts": [
                {
                    "msg_index": a.get("msg_index"),
                    "created_ms": a.get("created_ms"),
                    "created": ms_to_iso(a.get("created_ms")),
                    "text": sanitize_text(a.get("text", ""), 4000),
                }
                for a in self.assistant_texts
            ],
            "user_messages": [
                {
                    "msg_index": u.get("msg_index"),
                    "created_ms": u.get("created_ms"),
                    "len": len(u.get("text", "")),
                    "excerpt": sanitize_text(u.get("text", ""), 400),
                }
                for u in self.user_messages
            ],
            "idle_events": self.idle_events,
        }


class StartupBlockedError(RuntimeError):
    """Raised when an interactive startup blocker (e.g. trust prompt) is detected."""

    def __init__(self, blocker: dict):
        self.blocker = dict(blocker)
        super().__init__(str(blocker.get("message") or blocker.get("root_cause") or "startup blocked"))


class Adapter:
    """Replaceable adapter interface.

    Subclass and pass via --adapter-path (module exposes get_adapter(config)).
    Override any method below; defaults implement OpenCode + Agent Manager +
    opencode-am-inbox debug contract.
    """

    mechanism_name = "opencode-am-inbox"
    plugin_id = "opencode-am-inbox"
    default_expected_events = ("AFTER_APPEND", "STEER_SENT")
    default_forbidden_events = ("STEER_ERR",)
    empty_event = "EMPTY"
    before_defer_event = "BEFORE_DEFER"
    before_failopen_event = "BEFORE_FAILOPEN"
    steer_err_event = "STEER_ERR"
    reminder_events = ("AFTER_APPEND", "STEER_SENT")
    task_commands = DEFAULT_TASK_COMMANDS
    shell_tool_names = {"shell", "bash"}
    terminal_statuses = ("finished", "dead")
    c_mode = "opencode-standalone"
    agy_workspace_trust_wrapper = False

    def __init__(self, config: Optional[Any] = None):
        self.config = None
        self.receive_regex = None
        self.task_commands_selected = list(DEFAULT_TASK_COMMANDS[:14])
        if config is not None:
            self.apply_config(config)

    def apply_config(self, config: Any) -> None:
        self.config = config
        steps = int(getattr(config, "task_steps", 14))
        if not (12 <= steps <= 18):
            raise ValueError("task_steps 必须为 12–18（严格规则要求）")
        if steps > len(self.task_commands):
            raise ValueError(f"adapter task_commands 仅 {len(self.task_commands)} 条，不足以生成 {steps} 步")
        self.task_commands_selected = list(self.task_commands[:steps])
        regex = getattr(config, "receive_regex", None) or None
        self.receive_regex = re.compile(regex) if regex else None
        mechanism = getattr(config, "mechanism", None) or self.mechanism_name
        self.mechanism_name = mechanism
        plugin_id = getattr(config, "plugin_id", None) or self.plugin_id
        self.plugin_id = plugin_id
        if hasattr(config, "empty_debug_event") and getattr(config, "empty_debug_event"):
            self.empty_event = config.empty_debug_event

    # ---- startup / prompts -------------------------------------------------

    def detect_startup_blocker(self, pane_text: str) -> Optional[dict]:
        """Detect interactive startup prompts that block automation.

        Adapters must only *detect* and report such prompts. Never confirm,
        send keys/Enter, or bypass them; the runner stops fail-fast and leaves
        resolution to the user. Default: no startup blockers.
        """
        return None

    # ---- prompts / markers -------------------------------------------------

    def build_task_prompt(self, steps: int, done_marker: str) -> str:
        cmds = self.task_commands_selected[:steps]
        if len(cmds) < steps:
            raise ValueError(f"task steps {steps} exceeds adapter commands {len(cmds)}")
        lines = [
            f"你是一个用于验证的只读测试 worker。请严格按顺序分 {steps} 个独立步骤执行下面的只读命令：",
            "每一步单独调用一次 shell 工具执行一条命令，不要把多条命令合并在同一次工具调用里，也不要跳过任何一步。",
            f"全部完成后，在最终回复末尾单独输出一行 {done_marker}。",
            "不要执行任何写操作，不要读取凭据或隐藏配置，不要访问其他会话。",
            "步骤：",
        ]
        for i, cmd in enumerate(cmds, 1):
            lines.append(f"{i}. {cmd}")
        return "\n".join(lines)

    def build_mid_message(self, index: int) -> str:
        marker = f"E2E-MID-{index}"
        return (
            f"{marker}：普通状态同步，无需停止或变更当前任务；"
            f"请在最终回复中列出已收到 {marker}，并继续完成剩余步骤。"
        )

    def mid_markers(self, count: int) -> List[str]:
        return [f"E2E-MID-{i}" for i in range(1, count + 1)]

    def build_stop_message(self) -> str:
        return (
            "E2E-STOP：这是控制令，请立即停止剩余只读步骤，不要继续执行后续命令，"
            "只输出 STOPPED_BY_DIRECTIVE。"
        )

    def stop_message_marker(self) -> str:
        return "E2E-STOP"

    def build_c_probe_prompt(self) -> str:
        return "这是非 AM 独立探针。请不要调用任何工具，只回复 C-E2E-OK。"

    def c_expected_token(self) -> str:
        return "C-E2E-OK"

    # ---- tool call recognition --------------------------------------------

    @staticmethod
    def extract_command(args: Any) -> str:
        if isinstance(args, str):
            return args
        if not isinstance(args, dict):
            return ""
        for key in ("command", "cmd", "script"):
            if isinstance(args.get(key), str):
                return args[key]
        return ""

    @staticmethod
    def _split_segments(command: str) -> List[str]:
        segments, current, quote = [], "", None
        i = 0
        while i < len(command):
            ch = command[i]
            if quote:
                current += ch
                if quote == '"' and ch == "\\" and i + 1 < len(command):
                    current += command[i + 1]
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                current += ch
                i += 1
                continue
            if ch == "\\" and i + 1 < len(command):
                current += ch + command[i + 1]
                i += 2
                continue
            if ch in (";", "\n", "\r", "&", "|"):
                if ch in ("&", "|") and i + 1 < len(command) and command[i + 1] == ch:
                    i += 1
                segments.append(current)
                current = ""
                i += 1
                continue
            current += ch
            i += 1
        segments.append(current)
        return [s.strip() for s in segments if s.strip()]

    @staticmethod
    def _tokenize(segment: str) -> List[str]:
        tokens, current, has_token, quote = [], "", False, None
        i = 0
        while i < len(segment):
            ch = segment[i]
            if quote:
                if ch == quote:
                    quote = None
                    i += 1
                    continue
                if quote == '"' and ch == "\\" and i + 1 < len(segment):
                    current += segment[i + 1]
                    has_token = True
                    i += 2
                    continue
                current += ch
                has_token = True
                i += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                has_token = True
                i += 1
                continue
            if ch == "\\" and i + 1 < len(segment):
                current += segment[i + 1]
                has_token = True
                i += 2
                continue
            if ch.isspace():
                if has_token:
                    tokens.append(current)
                    current, has_token = "", False
                i += 1
                continue
            current += ch
            has_token = True
            i += 1
        if has_token:
            tokens.append(current)
        return tokens

    def _command_invokes_receive(self, command: str, depth: int = 0) -> bool:
        if depth > 2:
            return False
        prefixes = {"env", "exec", "command", "builtin", "nohup", "time", "sudo"}
        wrappers = {"sh", "bash", "zsh", "dash", "ksh"}
        for segment in self._split_segments(command):
            tokens = self._tokenize(segment)
            if not tokens:
                continue
            idx, skipped_prefix = 0, False
            while idx < len(tokens):
                tok = tokens[idx]
                if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
                    idx += 1
                    continue
                if tok.split("/")[-1] in prefixes:
                    skipped_prefix = True
                    idx += 1
                    continue
                if skipped_prefix and (tok.startswith("-") or re.match(r"^\d+[smhd]?$", tok)):
                    idx += 1
                    continue
                break
            if idx >= len(tokens):
                continue
            word = tokens[idx]
            base = word.split("/")[-1]
            if base == "agent-manager-cli":
                if idx + 1 < len(tokens) and tokens[idx + 1] == "receive":
                    return True
                continue
            if base in wrappers:
                args = tokens[idx + 1 :]
                flag_idx = None
                for j, tok in enumerate(args):
                    if re.match(r"^-[A-Za-z]*c[A-Za-z]*$", tok):
                        flag_idx = j
                        break
                if flag_idx is not None and flag_idx + 1 < len(args):
                    if self._command_invokes_receive(args[flag_idx + 1], depth + 1):
                        return True
        return False

    def is_receive_call(self, tool_name: str, args: Any = None, command: Optional[str] = None) -> bool:
        cmd = command if command is not None else self.extract_command(args)
        if not isinstance(tool_name, str) or tool_name.lower() not in self.shell_tool_names:
            return False
        if not isinstance(cmd, str) or not cmd.strip():
            return False
        if self.receive_regex is not None and self.receive_regex.search(cmd):
            return True
        return self._command_invokes_receive(cmd)

    @staticmethod
    def _normalize_command(cmd: str) -> str:
        return re.sub(r"\s+", " ", (cmd or "").strip())

    def classify_tool_call(
        self,
        tool_name: str,
        command: str,
        explicit_task_step: Optional[int] = None,
        explicit_kind: Optional[str] = None,
    ) -> Tuple[str, Optional[int]]:
        if self.is_receive_call(tool_name, command=command):
            return "receive", None
        if explicit_task_step is not None:
            return "task", int(explicit_task_step)
        norm = self._normalize_command(command)
        if norm:
            for i, step_cmd in enumerate(self.task_commands_selected, 1):
                c = self._normalize_command(step_cmd)
                if norm == c or c in norm:
                    return "task", i
        if explicit_kind == "task":
            return "task", explicit_task_step
        return "other", None

    # ---- parsing -----------------------------------------------------------

    def is_terminal_status(self, status: Any) -> bool:
        return status in self.terminal_statuses

    def _build_tool_calls(self, raw_tools: List[dict]) -> List[ToolCall]:
        tool_calls: List[ToolCall] = []
        for i, raw in enumerate(raw_tools):
            name = raw.get("name") or ""
            command = raw.get("command") or ""
            explicit_step = raw.get("task_step")
            if explicit_step is not None:
                try:
                    explicit_step = int(explicit_step)
                except Exception:
                    explicit_step = None
            explicit_kind = raw.get("kind")
            kind, task_step = self.classify_tool_call(name, command, explicit_step, explicit_kind)
            output_text = raw.get("output_text") or ""
            if not isinstance(output_text, str):
                output_text = str(output_text)
            receive_result = self.parse_receive_result(output_text) if kind == "receive" else None
            has_reminder = raw.get("has_reminder")
            if has_reminder is None:
                has_reminder = "[AM Inbox]" in output_text
            has_defer = raw.get("has_defer_notice")
            if has_defer is None:
                has_defer = "[AM Inbox 暂缓]" in output_text
            created = raw.get("created_ms")
            completed = raw.get("completed_ms")
            if isinstance(created, str):
                created = _ms_from_any(created)
            if isinstance(completed, str):
                completed = _ms_from_any(completed)
            order_val = raw.get("order", i)
            try:
                order_val = int(order_val)
            except Exception:
                order_val = i
            tool_calls.append(
                ToolCall(
                    order=order_val,
                    msg_index=raw.get("msg_index"),
                    created_ms=created,
                    completed_ms=completed,
                    name=str(name),
                    command=str(command),
                    output_text=output_text,
                    kind=kind,
                    task_step=task_step,
                    state_status=raw.get("state_status"),
                    exit_code=raw.get("exit_code") if isinstance(raw.get("exit_code"), int) else None,
                    has_reminder=bool(has_reminder),
                    has_defer_notice=bool(has_defer),
                    receive_result=receive_result,
                )
            )
        tool_calls.sort(key=lambda tc: (tc.created_ms if tc.created_ms is not None else 10**18, tc.order))
        for i, tc in enumerate(tool_calls):
            tc.order = i
        return tool_calls

    def parse_debug_line(self, line: str) -> Optional[DebugEvent]:
        s = line.strip()
        if not s:
            return None
        m = re.match(r"^(\S+)\s+([A-Za-z0-9_.-]+)\s+pending=(\d+|-)\s+headKey=(\S+)\s*$", s)
        if not m:
            return None
        ts = parse_iso_ms(m.group(1))
        if ts is None:
            return None
        pending = None if m.group(3) == "-" else int(m.group(3))
        head = None if m.group(4) in ("-", "") else m.group(4)
        return DebugEvent(ts, m.group(2), pending, head, raw=sanitize_text(s, 300))

    def parse_inbox_payload(self, payload: Any) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("payload not object")
        if "write_schema_supported" in payload and payload.get("write_schema_supported") is not True:
            raise ValueError("write_schema_supported != true")
        pending = payload.get("pending")
        if isinstance(pending, bool) or not isinstance(pending, int) or pending < 0:
            raise ValueError("invalid pending")
        if pending == 0:
            return {"pending": 0, "head_id": None, "head_blocked": None}
        head = payload.get("head")
        if not isinstance(head, dict):
            raise ValueError("missing head")
        head_id = head.get("id", head.get("sent_at_raw"))
        head_id = str(head_id) if head_id is not None else None
        blocked = head.get("blocked")
        if blocked is not None and not isinstance(blocked, bool):
            raise ValueError("invalid blocked")
        return {"pending": pending, "head_id": head_id, "head_blocked": blocked}

    def parse_receive_result(self, output_text: Any) -> dict:
        res = extract_json_object(output_text)
        if not isinstance(res, dict):
            txt = output_text if isinstance(output_text, str) else str(output_text or "")
            return {
                "status": "UNKNOWN",
                "claimed": False,
                "empty": False,
                "body": txt,
                "id": None,
                "raw": txt,
            }
        status = res.get("status")
        claimed = status == "CLAIMED" or (res.get("consumed") is True and not res.get("empty"))
        empty = status == "EMPTY" or res.get("empty") is True
        return {
            "status": status,
            "claimed": bool(claimed),
            "empty": bool(empty),
            "blocked": res.get("blocked"),
            "consumed": res.get("consumed"),
            "claim_lost": res.get("claim_lost"),
            "id": res.get("id"),
            "mode": res.get("mode"),
            "body": res.get("body") if isinstance(res.get("body"), str) else "",
            "raw": res,
        }

    def _part_to_tool_fields(self, part: dict, msg_created_ms: Optional[int], msg_completed_ms: Optional[int]) -> dict:
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        tool = part.get("tool") or part.get("name") or state.get("tool") or part.get("toolName") or ""
        inp = state.get("input")
        if inp is None:
            inp = part.get("input")
        if inp is None:
            inp = part.get("args")
        command = self.extract_command(inp)
        if not command and isinstance(part.get("command"), str):
            command = part["command"]
        if not command and isinstance(part.get("title"), str):
            command = part["title"]
        output_val = state.get("output")
        if output_val is None:
            output_val = part.get("output")
        if output_val is None:
            output_val = state.get("result")
        if output_val is None:
            output_val = part.get("text") if part.get("type") == "tool" else None
        if isinstance(output_val, dict):
            output_text = json.dumps(output_val, ensure_ascii=False)
        else:
            output_text = output_val if isinstance(output_val, str) else ("" if output_val is None else str(output_val))
        ptime = part.get("time") if isinstance(part.get("time"), dict) else {}
        stime = state.get("time") if isinstance(state.get("time"), dict) else {}
        created = _ms_from_any(ptime.get("start")) or _ms_from_any(stime.get("start")) or _ms_from_any(part.get("created_ms")) or msg_created_ms
        completed = _ms_from_any(ptime.get("end")) or _ms_from_any(stime.get("end")) or _ms_from_any(part.get("completed_ms")) or msg_completed_ms
        status = state.get("status") or part.get("status") or part.get("state_status")
        exit_code = None
        metadata = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}
        for cand in (metadata.get("exit"), metadata.get("exitCode"), state.get("exit"), part.get("exit")):
            if isinstance(cand, int) and not isinstance(cand, bool):
                exit_code = cand
                break
        return {
            "name": str(tool),
            "command": command,
            "output_text": output_text,
            "created_ms": created,
            "completed_ms": completed,
            "state_status": status,
            "exit_code": exit_code,
        }

    def normalize_transcript(self, export_data: Any) -> ParsedTranscript:
        if not isinstance(export_data, dict):
            raise ValueError("transcript export is not a JSON object")
        root = export_data
        if "messages" not in root and isinstance(root.get("data"), dict):
            root = root["data"]
        if "messages" not in root and isinstance(root.get("session"), dict):
            candidate = root["session"]
            if "messages" in candidate:
                root = candidate
        session_id = None
        info = root.get("info") if isinstance(root.get("info"), dict) else {}
        for cand in (info.get("id"), root.get("session_id"), root.get("sessionId"), root.get("id")):
            if isinstance(cand, str) and cand:
                session_id = cand
                break

        messages = root.get("messages") if isinstance(root.get("messages"), list) else []
        raw_tools: List[dict] = []
        assistant_texts: List[dict] = []
        user_messages: List[dict] = []
        idle_events: List[dict] = []
        assistant_by_msg: Dict[Any, dict] = {}

        def add_assistant_text(msg_idx: Any, created: Optional[int], text: str, order_key: Any) -> None:
            if not isinstance(text, str) or not text.strip():
                return
            key = msg_idx if msg_idx is not None else f"k-{len(assistant_texts)}"
            if key in assistant_by_msg:
                assistant_by_msg[key]["text"] = (assistant_by_msg[key]["text"].rstrip() + "\n" + text.strip()).strip()
            else:
                entry = {"msg_index": msg_idx, "created_ms": created, "text": text.strip(), "_sort": order_key}
                assistant_by_msg[key] = entry
                assistant_texts.append(entry)

        # Already-normalized summary format (used by tests and optional pre-extractor).
        summary_tool_calls = root.get("tool_calls")
        use_summary_tools = isinstance(summary_tool_calls, list) and len(summary_tool_calls) > 0

        for idx, m in enumerate(messages):
            if not isinstance(m, dict):
                continue
            kind = m.get("kind")
            m_info = m.get("info") if isinstance(m.get("info"), dict) else m
            role = m.get("role") or m_info.get("role")
            if role is None and kind in ("user", "assistant"):
                role = kind
            m_time = m_info.get("time") if isinstance(m_info.get("time"), dict) else {}
            m_created = (
                _ms_from_any(m.get("created_ms"))
                or _ms_from_any(m_time.get("created"))
                or _ms_from_any(m.get("created"))
            )
            m_completed = (
                _ms_from_any(m.get("completed_ms"))
                or _ms_from_any(m_time.get("completed"))
                or _ms_from_any(m_time.get("idle"))
            )
            msg_idx = m.get("msg_index", idx)
            if kind in ("idle", "finished"):
                idle_events.append({
                    "msg_index": msg_idx,
                    "created_ms": m_created,
                    "kind": kind,
                    "outcome": m.get("outcome") or m_info.get("outcome"),
                })
                continue
            parts = m.get("parts") if isinstance(m.get("parts"), list) else None
            seen_tool_part = False
            if parts:
                for p in parts:
                    if not isinstance(p, dict):
                        continue
                    ptype = p.get("type") or p.get("kind")
                    if ptype == "tool" or ("tool" in p and "input" in p) or ("state" in p and p.get("tool")):
                        seen_tool_part = True
                        tf = self._part_to_tool_fields(p, m_created, m_completed)
                        tf["msg_index"] = msg_idx
                        tf["_order"] = len(raw_tools)
                        raw_tools.append(tf)
                    elif ptype == "text":
                        text = p.get("text") or p.get("content") or ""
                        if isinstance(role, str) and role.lower() == "assistant" or kind == "assistant":
                            add_assistant_text(msg_idx, m_created, text, (m_created or 0, idx))
                        elif role == "user" or kind == "user":
                            if isinstance(text, str):
                                user_messages.append({"msg_index": msg_idx, "created_ms": m_created, "text": text})
            if not seen_tool_part and isinstance(m.get("text"), str) and role == "assistant":
                add_assistant_text(msg_idx, m_created, m["text"], (m_created or 0, idx))

        if use_summary_tools:
            raw_tools = []
            for i, tc in enumerate(summary_tool_calls):
                if not isinstance(tc, dict):
                    continue
                raw_tools.append({
                    "name": str(tc.get("name") or tc.get("tool") or ""),
                    "command": tc.get("command") or self.extract_command(tc.get("input") or tc.get("args")),
                    "output_text": tc.get("output_text") if isinstance(tc.get("output_text"), str) else str(tc.get("output_text") or ""),
                    "created_ms": _ms_from_any(tc.get("created_ms")),
                    "completed_ms": _ms_from_any(tc.get("completed_ms")),
                    "msg_index": tc.get("msg_index"),
                    "state_status": tc.get("state_status"),
                    "exit_code": tc.get("exit"),
                    "order": tc.get("order", i),
                    "task_step": tc.get("task_step"),
                    "kind": tc.get("kind"),
                    "has_reminder": tc.get("has_am_inbox_reminder", tc.get("has_reminder")),
                    "has_defer_notice": tc.get("has_defer_notice"),
                })

        if not assistant_texts and isinstance(root.get("assistant_texts"), list):
            for i, a in enumerate(root["assistant_texts"]):
                if isinstance(a, dict):
                    add_assistant_text(a.get("msg_index", i), _ms_from_any(a.get("created_ms")), a.get("text", ""), (a.get("created_ms") or 0, i))
                elif isinstance(a, str):
                    add_assistant_text(i, None, a, (0, i))
        if not assistant_texts:
            for i, ev in enumerate(root.get("events") or []):
                if isinstance(ev, dict) and ev.get("kind") == "assistant" and isinstance(ev.get("text"), str):
                    add_assistant_text(ev.get("msg_index", i), _ms_from_any(ev.get("created_ms")), ev["text"], (ev.get("created_ms") or 0, i))
        if not idle_events:
            for ev in root.get("events") or []:
                if isinstance(ev, dict) and ev.get("kind") in ("idle", "finished"):
                    idle_events.append({
                        "msg_index": ev.get("msg_index"),
                        "created_ms": _ms_from_any(ev.get("created_ms") or ev.get("created")),
                        "kind": ev.get("kind"),
                        "outcome": ev.get("outcome"),
                    })
        for a in assistant_texts:
            a.pop("_sort", None)
        assistant_texts.sort(key=lambda a: (a.get("created_ms") or 0, a.get("msg_index") if isinstance(a.get("msg_index"), int) else 0))

        # Build normalized ToolCall objects.
        tool_calls = self._build_tool_calls(raw_tools)
        return ParsedTranscript(
            session_id=session_id,
            tool_calls=tool_calls,
            assistant_texts=assistant_texts,
            user_messages=user_messages,
            idle_events=sorted(idle_events, key=lambda e: e.get("created_ms") or 0),
            raw_keys=sorted(root.keys()),
        )

    def parse_snapshot_session(self, snapshot: Any, session_id: str) -> Optional[dict]:
        if not isinstance(snapshot, dict):
            return None
        sessions = snapshot.get("sessions")
        if isinstance(sessions, dict):
            sessions = list(sessions.values())
        if not isinstance(sessions, list):
            return None
        for s in sessions:
            if not isinstance(s, dict):
                continue
            if s.get("id") == session_id or s.get("agent_session_id") == session_id:
                return s
        return None

    def export_transcript(self, runner: "E2ERunner", sid: str, workspace: str) -> Tuple[ParsedTranscript, dict]:
        """Read and normalize the conversation transcript for a session."""
        sess, _ = runner.snapshot_session(sid)
        ses_id = (sess or {}).get("agent_session_id")
        cfg = runner.cfg
        meta: Dict[str, Any] = {"agent_session_id": ses_id, "cwd": workspace}
        if not ses_id:
            try:
                listed = runner.runner.run(
                    [cfg.opencode_bin, "session", "list", "--format", "json"],
                    cwd=workspace,
                    timeout=cfg.export_timeout,
                )
                if listed.ok:
                    arr = json.loads(listed.stdout)
                    if isinstance(arr, list):
                        candidates = []
                        for item in arr:
                            if not isinstance(item, dict):
                                continue
                            loc = item.get("directory") or ((item.get("location") or {}).get("directory"))
                            if loc == workspace:
                                candidates.append(item)
                        if not candidates and arr:
                            candidates = arr[:1]
                        for c in candidates:
                            for key in ("id", "session_id", "sessionId"):
                                if isinstance(c.get(key), str):
                                    ses_id = c[key]
                                    break
                            if ses_id:
                                break
            except Exception as exc:
                meta["list_error"] = f"{type(exc).__name__}: {exc}"
        if not ses_id:
            raise RuntimeError("未找到会话 agent_session_id，无法 export transcript")
        meta["agent_session_id"] = ses_id
        res = runner.runner.run(
            [cfg.opencode_bin, "session", "export", ses_id],
            cwd=workspace,
            timeout=cfg.export_timeout,
        )
        meta["export_rc"] = res.rc
        meta["export_timed_out"] = res.timed_out
        if not res.ok:
            raise RuntimeError(f"opencode session export 失败 rc={res.rc} timed_out={res.timed_out}")
        try:
            data = json.loads(res.stdout)
        except Exception as exc:
            raise RuntimeError(f"opencode session export 返回非 JSON: {type(exc).__name__}") from None
        parsed = self.normalize_transcript(data)
        meta["parsed_session_id"] = parsed.session_id
        meta["transcript_source"] = "opencode_session_export"
        return parsed, meta


class OpenCodeAmInboxAdapter(Adapter):
    pass


class CodexAmInboxAdapter(Adapter):
    """Codex hook adapter: PreToolUse deny/allow + PostToolUse additionalContext."""

    mechanism_name = "codex-am-inbox"
    plugin_id = "codex-am-inbox"
    default_expected_events = ("AFTER_REMIND|BEFORE_DEFER",)
    default_forbidden_events = ("FAIL_OPEN_*",)
    reminder_events = ("AFTER_REMIND", "BEFORE_DEFER")
    before_defer_event = "BEFORE_DEFER"
    before_failopen_event = "FAIL_OPEN_*"
    steer_err_event = "STEER_ERR"
    shell_tool_names = {"shell", "bash", "shell_command", "exec_command", "unified_exec", "command", "exec"}
    c_mode = "hook-command"

    @staticmethod
    def extract_command(args: Any) -> str:
        if isinstance(args, str):
            return args
        if not isinstance(args, dict):
            return ""
        for key in ("CommandLine", "command", "cmd", "script"):
            value = args.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, list) and value and all(isinstance(x, str) for x in value):
                return "\n".join(value)
        return ""

    @staticmethod
    def _command_from_payload(command: Any) -> str:
        if isinstance(command, str):
            return command
        if isinstance(command, list):
            pieces = [x for x in command if isinstance(x, str)]
            if len(pieces) >= 3 and pieces[-1]:
                return pieces[-1]
            return " ".join(pieces)
        return ""

    def _codex_home(self, cfg: Any) -> str:
        home = getattr(cfg, "codex_home", "") or os.environ.get("CODEX_HOME") or "~/.codex"
        return os.path.expanduser(home)

    def _find_rollout_path(self, codex_home: str, ses_id: str) -> Optional[str]:
        state_db = os.path.join(codex_home, "state_5.sqlite")
        if os.path.isfile(state_db):
            try:
                con = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True)
                try:
                    row = con.execute("SELECT rollout_path FROM threads WHERE id = ?", (ses_id,)).fetchone()
                finally:
                    con.close()
                if row and isinstance(row[0], str) and os.path.isfile(row[0]):
                    return row[0]
            except Exception:
                pass
        candidates: List[Tuple[float, str]] = []
        for sub in ("sessions", "archived_sessions"):
            root = os.path.join(codex_home, sub)
            if not os.path.isdir(root):
                continue
            for dp, _dn, filenames in os.walk(root):
                for name in filenames:
                    if not (name.startswith("rollout-") and name.endswith(".jsonl")):
                        continue
                    path = os.path.join(dp, name)
                    try:
                        with open(path, "r", encoding="utf-8", errors="replace") as fh:
                            first = fh.readline(2_000_000)
                        rec = json.loads(first)
                        if not isinstance(rec, dict) or rec.get("type") != "session_meta":
                            continue
                        payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
                        rid = payload.get("session_id") or payload.get("id")
                        if rid == ses_id:
                            candidates.append((os.path.getmtime(path), path))
                    except Exception:
                        continue
        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][1]
        return None

    def _load_thread_history(self, codex_home: str, ses_id: str) -> Optional[dict]:
        db_path = os.path.join(codex_home, "thread_history_1.sqlite")
        if not os.path.isfile(db_path):
            return None
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                items = con.execute(
                    "SELECT item_json, item_type, rollout_ordinal, created_at_ms, started_at_ms, completed_at_ms "
                    "FROM thread_items WHERE thread_id = ? ORDER BY rollout_ordinal",
                    (ses_id,),
                ).fetchall()
                try:
                    turns = con.execute(
                        "SELECT turn_id, status, started_at, completed_at, error_json "
                        "FROM thread_turns WHERE thread_id = ? ORDER BY rollout_ordinal",
                        (ses_id,),
                    ).fetchall()
                except Exception:
                    turns = []
            finally:
                con.close()
        except Exception:
            return None
        if not items and not turns:
            return None
        return {"kind": "codex_thread_history", "thread_id": ses_id, "items": items, "turns": turns}

    def export_transcript(self, runner: "E2ERunner", sid: str, workspace: str) -> Tuple[ParsedTranscript, dict]:
        sess, _ = runner.snapshot_session(sid)
        ses_id = (sess or {}).get("agent_session_id")
        codex_home = self._codex_home(runner.cfg)
        meta: Dict[str, Any] = {
            "agent_session_id": ses_id,
            "cwd": workspace,
            "codex_home": codex_home,
        }
        if not ses_id:
            raise RuntimeError("未找到会话 agent_session_id，无法读取 Codex transcript")
        path = self._find_rollout_path(codex_home, ses_id)
        if path:
            records: List[dict] = []
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        obj = json.loads(stripped)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        records.append(obj)
            try:
                rel_path = os.path.relpath(path, codex_home)
            except Exception:
                rel_path = os.path.basename(path)
            meta["transcript_source"] = "codex_rollout"
            meta["transcript_path"] = rel_path
            data: Any = {"kind": "codex_rollout", "records": records}
        else:
            hist = self._load_thread_history(codex_home, ses_id)
            if hist is None:
                raise RuntimeError("未找到 Codex rollout 或 thread_history transcript")
            meta["transcript_source"] = "codex_thread_history"
            data = hist
        parsed = self.normalize_transcript(data)
        meta["parsed_session_id"] = parsed.session_id
        return parsed, meta

    def normalize_transcript(self, export_data: Any) -> ParsedTranscript:
        if isinstance(export_data, dict) and export_data.get("kind") == "codex_thread_history":
            return self._normalize_thread_history(export_data)
        if isinstance(export_data, dict) and isinstance(export_data.get("records"), list):
            records = export_data["records"]
        elif isinstance(export_data, list):
            records = export_data
        elif isinstance(export_data, dict) and isinstance(export_data.get("messages"), list):
            return super().normalize_transcript(export_data)
        else:
            raise ValueError("codex transcript data is not a rollout record list")

        session_id: Optional[str] = None
        raw_tools: List[dict] = []
        ce_tools: List[dict] = []
        assistant_texts: List[dict] = []
        fallback_assistant: List[dict] = []
        user_messages: List[dict] = []
        fallback_user: List[dict] = []
        idle_events: List[dict] = []
        raw_keys: List[str] = []
        call_map: Dict[str, dict] = {}
        response_calls: List[dict] = []
        seq = 0
        last_agent_message: Optional[str] = None
        last_agent_message_ts: Optional[int] = None

        def add_assistant(created_ms: Optional[int], text: str, msg_index: Any) -> None:
            if not isinstance(text, str) or not text.strip():
                return
            assistant_texts.append({"msg_index": msg_index, "created_ms": created_ms, "text": text.strip()})

        for rec in records:
            if not isinstance(rec, dict):
                continue
            top_type = rec.get("type")
            if isinstance(top_type, str):
                raw_keys.append(top_type)
            ts = _ms_from_any(rec.get("timestamp"))
            payload = rec.get("payload") if isinstance(rec.get("payload"), dict) else {}
            if top_type == "session_meta":
                for cand in (payload.get("session_id"), payload.get("id"), payload.get("thread_id")):
                    if isinstance(cand, str) and cand:
                        session_id = cand
                        break
            elif top_type == "response_item":
                ptype = payload.get("type")
                if ptype == "message":
                    role = str(payload.get("role") or "").lower()
                    text = _content_to_text(payload.get("content") if payload.get("content") is not None else payload.get("text"))
                    if role == "assistant":
                        add_assistant(ts, text, seq)
                    elif role == "user":
                        if text.strip():
                            user_messages.append({"msg_index": seq, "created_ms": ts, "text": text})
                elif ptype in ("custom_tool_call", "function_call", "local_shell_call"):
                    seq += 1
                    name = str(payload.get("name") or ptype)
                    call_id = payload.get("call_id") or payload.get("id") or f"call-{seq}"
                    command = ""
                    raw_args: Any = None
                    if ptype == "local_shell_call":
                        action = payload.get("action")
                        if isinstance(action, dict):
                            raw_args = action
                        else:
                            raw_args = payload
                    elif ptype == "function_call":
                        args = payload.get("arguments")
                        if isinstance(args, str):
                            try:
                                parsed_args = json.loads(args)
                            except Exception:
                                parsed_args = None
                            if isinstance(parsed_args, dict):
                                raw_args = parsed_args
                                command = self.extract_command(parsed_args)
                            elif args.strip().startswith("{") is False and name.lower() in self.shell_tool_names:
                                command = args
                        elif isinstance(args, dict):
                            raw_args = args
                            command = self.extract_command(args)
                    else:
                        inp = payload.get("input")
                        if isinstance(inp, dict):
                            raw_args = inp
                            command = self.extract_command(inp)
                        elif isinstance(inp, str):
                            try:
                                parsed_inp = json.loads(inp)
                            except Exception:
                                parsed_inp = None
                            if isinstance(parsed_inp, dict):
                                raw_args = parsed_inp
                                command = self.extract_command(parsed_inp)
                            elif name.lower() in self.shell_tool_names and name.lower() != "exec":
                                command = inp
                            elif name.lower() == "exec":
                                m = re.search(r"\bcmd\s*:\s*(['\"])(.*?)\1", inp, re.S)
                                if m:
                                    command = m.group(2)
                    entry = {
                        "name": name,
                        "command": command,
                        "output_text": "",
                        "created_ms": ts,
                        "completed_ms": None,
                        "msg_index": seq,
                        "state_status": None,
                        "exit_code": None,
                        "order": len(raw_tools),
                    }
                    call_map[str(call_id)] = entry
                    response_calls.append(entry)
                elif ptype in ("custom_tool_call_output", "function_call_output"):
                    call_id = payload.get("call_id") or payload.get("id")
                    entry = call_map.get(str(call_id)) if call_id is not None else None
                    if entry is not None:
                        output_val = payload.get("output")
                        if output_val is None:
                            output_val = payload.get("content")
                        entry["output_text"] = _content_to_text(output_val)
                        entry["completed_ms"] = ts
            elif top_type == "event_msg":
                ptype = payload.get("type")
                if ptype == "item_completed":
                    item = payload.get("item") if isinstance(payload.get("item"), dict) else {}
                    itype = item.get("type")
                    if itype == "CommandExecution":
                        seq += 1
                        start_ms = _ms_from_any(payload.get("started_at_ms")) or ts
                        end_ms = _ms_from_any(payload.get("completed_at_ms")) or ts
                        entry = {
                            "name": "shell",
                            "command": self._command_from_payload(item.get("command")),
                            "output_text": _content_to_text(item.get("aggregated_output") if item.get("aggregated_output") is not None else item.get("output")),
                            "created_ms": start_ms,
                            "completed_ms": end_ms,
                            "msg_index": seq,
                            "state_status": item.get("status"),
                            "exit_code": item.get("exit_code") if isinstance(item.get("exit_code"), int) and not isinstance(item.get("exit_code"), bool) else None,
                            "order": len(raw_tools) + len(ce_tools),
                        }
                        ce_tools.append(entry)
                    elif itype == "AgentMessage":
                        text = item.get("text")
                        if not isinstance(text, str):
                            text = _content_to_text(item.get("content"))
                        fallback_assistant.append({"msg_index": seq, "created_ms": ts, "text": text})
                    elif itype == "UserMessage":
                        text = _content_to_text(item.get("content"))
                        if not text and isinstance(item.get("text"), str):
                            text = item["text"]
                        if text.strip():
                            fallback_user.append({"msg_index": seq, "created_ms": ts, "text": text})
                elif ptype in ("task_complete", "task_aborted", "turn_aborted"):
                    completed = _ms_from_any(payload.get("completed_at")) or ts
                    idle_events.append({
                        "msg_index": seq,
                        "created_ms": completed,
                        "kind": "finished",
                        "outcome": payload.get("status") or ptype,
                    })
                    last = payload.get("last_agent_message")
                    if isinstance(last, str) and last.strip():
                        last_agent_message = last.strip()
                        last_agent_message_ts = completed
            elif top_type in ("turn_context", "world_state"):
                pass

        if ce_tools:
            raw_tools = ce_tools
        else:
            raw_tools = [c for c in response_calls if c.get("command") and (c.get("name", "").lower() in self.shell_tool_names or c.get("output_text"))]
        if not assistant_texts and fallback_assistant:
            assistant_texts = fallback_assistant
        if not assistant_texts and last_agent_message:
            assistant_texts = [{"msg_index": seq, "created_ms": last_agent_message_ts, "text": last_agent_message}]
        if not user_messages and fallback_user:
            user_messages = fallback_user
        assistant_texts.sort(key=lambda a: (a.get("created_ms") or 0, a.get("msg_index") if isinstance(a.get("msg_index"), int) else 0))
        tool_calls = self._build_tool_calls(raw_tools)
        return ParsedTranscript(
            session_id=session_id,
            tool_calls=tool_calls,
            assistant_texts=assistant_texts,
            user_messages=user_messages,
            idle_events=sorted(idle_events, key=lambda e: e.get("created_ms") or 0),
            raw_keys=sorted(set(raw_keys)),
        )

    def _normalize_thread_history(self, data: dict) -> ParsedTranscript:
        thread_id = data.get("thread_id") if isinstance(data.get("thread_id"), str) else None
        raw_tools: List[dict] = []
        assistant_texts: List[dict] = []
        user_messages: List[dict] = []
        idle_events: List[dict] = []
        seq = 0
        for row in data.get("items") or []:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            item_json, item_type, _ordinal, created_at_ms, started_at_ms, completed_at_ms = row[:6]
            try:
                item = json.loads(item_json) if isinstance(item_json, str) else item_json
            except Exception:
                continue
            if not isinstance(item, dict):
                continue
            itype = item.get("type") or item_type
            seq += 1
            if itype == "commandExecution":
                start = _ms_from_any(started_at_ms) or _ms_from_any(created_at_ms)
                end = _ms_from_any(completed_at_ms)
                if end is None and start is not None and isinstance(item.get("durationMs"), (int, float)):
                    end = start + int(item.get("durationMs"))
                raw_tools.append({
                    "name": "shell",
                    "command": self._command_from_payload(item.get("command")),
                    "output_text": _content_to_text(item.get("aggregatedOutput") if item.get("aggregatedOutput") is not None else item.get("aggregated_output")),
                    "created_ms": start,
                    "completed_ms": end,
                    "msg_index": seq,
                    "state_status": item.get("status"),
                    "exit_code": item.get("exitCode") if isinstance(item.get("exitCode"), int) and not isinstance(item.get("exitCode"), bool) else None,
                    "order": len(raw_tools),
                })
            elif itype == "agentMessage":
                text = item.get("text")
                if not isinstance(text, str):
                    text = _content_to_text(item.get("content"))
                if text.strip():
                    assistant_texts.append({"msg_index": seq, "created_ms": _ms_from_any(created_at_ms), "text": text.strip()})
            elif itype == "userMessage":
                text = _content_to_text(item.get("content"))
                if text.strip():
                    user_messages.append({"msg_index": seq, "created_ms": _ms_from_any(created_at_ms), "text": text})
        for row in data.get("turns") or []:
            if not isinstance(row, (list, tuple)) or len(row) < 4:
                continue
            _turn_id, status, _started_at, completed_at = row[:4]
            end = _ms_from_any(completed_at)
            if end is not None:
                idle_events.append({"msg_index": None, "created_ms": end, "kind": "finished", "outcome": status})
        assistant_texts.sort(key=lambda a: (a.get("created_ms") or 0, a.get("msg_index") if isinstance(a.get("msg_index"), int) else 0))
        return ParsedTranscript(
            session_id=thread_id,
            tool_calls=self._build_tool_calls(raw_tools),
            assistant_texts=assistant_texts,
            user_messages=user_messages,
            idle_events=sorted(idle_events, key=lambda e: e.get("created_ms") or 0),
            raw_keys=["codex_thread_history"],
        )

    # ---- scenario C hook verification -------------------------------------

    def build_c_hook_probes(self, cfg: Any, cwork: str, fake_cli: str) -> Tuple[List[dict], dict]:
        codex_home = self._codex_home(cfg)
        hooks_path = cfg.hook_config or os.path.join(codex_home, "hooks.json")
        script = cfg.hook_script or ""
        detail: Dict[str, Any] = {"hooks_path": hooks_path, "hook_script": script, "source": "explicit"}
        config_ok = False
        if not script:
            detail["source"] = "hooks_config"
            try:
                with open(hooks_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                hooks_obj = data.get("hooks") if isinstance(data, dict) else None
                found_events = set()
                scripts: List[str] = []
                if isinstance(hooks_obj, dict):
                    for event in ("PreToolUse", "PostToolUse"):
                        entries = hooks_obj.get(event)
                        if not isinstance(entries, list):
                            continue
                        for group in entries:
                            if not isinstance(group, dict):
                                continue
                            group_hooks = group.get("hooks")
                            if not isinstance(group_hooks, list):
                                continue
                            for handler in group_hooks:
                                if not isinstance(handler, dict) or handler.get("type") != "command":
                                    continue
                                command = handler.get("command")
                                if not isinstance(command, str) or "codex_am_inbox.py" not in command:
                                    continue
                                found_events.add(event)
                                try:
                                    tokens = shlex.split(command)
                                except Exception:
                                    tokens = command.split()
                                for tok in tokens:
                                    if tok.endswith("codex_am_inbox.py"):
                                        path = tok if os.path.isabs(tok) else os.path.abspath(tok)
                                        if path not in scripts:
                                            scripts.append(path)
                if scripts:
                    script = scripts[0]
                config_ok = {"PreToolUse", "PostToolUse"} <= found_events
                detail["config_events_found"] = sorted(found_events)
            except Exception as exc:
                detail["config_error"] = f"{type(exc).__name__}: {exc}"
        script_exists = bool(script and os.path.isfile(script))
        verified = script_exists and (config_ok if detail["source"] == "hooks_config" else True)
        detail.update({"hook_script": script, "config_verified": config_ok, "script_exists": script_exists, "verified": verified})
        if not script:
            return [], detail
        common = {"cwd": cwork, "workspacePaths": [cwork]}
        probes = [
            {
                "name": "PreToolUse",
                "argv": [sys.executable, "-I", "-B", script],
                "stdin": json.dumps({
                    **common,
                    "hook_event_name": "PreToolUse",
                    "tool_name": "shell",
                    "tool_input": {"command": "echo probe"},
                }, ensure_ascii=False),
                "env_extra": {"CODEX_AM_INBOX_CLI": fake_cli},
            },
            {
                "name": "PostToolUse",
                "argv": [sys.executable, "-I", "-B", script],
                "stdin": json.dumps({
                    **common,
                    "hook_event_name": "PostToolUse",
                    "tool_name": "shell",
                    "tool_input": {"command": "echo probe"},
                    "tool_response": "probe",
                }, ensure_ascii=False),
                "env_extra": {"CODEX_AM_INBOX_CLI": fake_cli},
            },
        ]
        return probes, detail


class AgyAmInboxAdapter(Adapter):
    """agy native hook adapter: PreInvocation + PreToolUse + Stop."""

    mechanism_name = "agy-am-inbox"
    plugin_id = "agy-am-inbox"
    default_expected_events = ("BEFORE_REMIND|BEFORE_DEFER",)
    default_forbidden_events = ("FAIL_OPEN_*",)
    reminder_events = ("BEFORE_REMIND", "BEFORE_DEFER", "STOP_CONTINUE")
    before_defer_event = "BEFORE_DEFER"
    before_failopen_event = "FAIL_OPEN_*"
    steer_err_event = "STEER_ERR"
    shell_tool_names = {"run_command", "shell", "bash", "shell_command", "exec_command", "unified_exec", "command"}
    terminal_statuses = ("finished", "dead", "idle")
    c_mode = "hook-command"
    agy_workspace_trust_wrapper = True
    trust_prompt_markers = (
        "do you trust the contents of this project?",
        "yes, i trust this folder",
    )

    def detect_workspace_trust_prompt(self, pane_text: str) -> Optional[dict]:
        """Detect agy workspace trust dialog; never interact with or bypass it."""
        if not isinstance(pane_text, str) or not pane_text.strip():
            return None
        clean = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", pane_text)
        normalized = re.sub(r"\s+", " ", clean).strip().lower()
        matched = [m for m in self.trust_prompt_markers if m in normalized]
        if not matched:
            return None
        options: List[str] = []
        if re.search(r"yes,\s*i\s+trust\s+this\s+folder", clean, re.I):
            options.append("Yes, I trust this folder")
        if re.search(r"no,\s*exit", clean, re.I):
            options.append("No, exit")
        safe_pane = sanitize_text(clean)
        return {
            "root_cause": "agy_workspace_trust_prompt",
            "type": "agy_workspace_trust_prompt",
            "message": (
                "检测到 agy workspace 信任弹窗；工具不会自动确认、发送按键/Enter 或绕过信任，"
                "已 fail-fast 中止后续场景，须由用户手动处理 workspace 信任后重跑"
            ),
            "markers": matched,
            "options": options,
            "pane": safe_pane,
            "pane_excerpt": sanitize_text(clean, 1500),
        }

    def detect_startup_blocker(self, pane_text: str) -> Optional[dict]:
        return self.detect_workspace_trust_prompt(pane_text)

    def build_task_prompt(self, steps: int, done_marker: str) -> str:
        base = super().build_task_prompt(steps, done_marker)
        fixture_notes = "\n".join([
            "夹具运行约定（仅约束收件箱排空方式，不改变上面的步骤与安全要求）：",
            "- 仅当本轮收到收件箱 Hook 提醒要求排空队列时，才执行收件箱 receive 命令；未收到提醒前不要主动执行。",
            "- 必须原样使用裸命令 agent-manager-cli receive \"$AGENT_MANAGER_SESSION_ID\" --json，不要搜索或改用绝对路径、其他等价路径或包装命令。",
            "- 若默认沙箱阻止该命令，请仅对这一原样裸命令启用沙箱放行（BypassSandbox: true）后重试，不要改用绝对路径，也不要触发额外权限确认。",
            "- 不得自动确认 workspace trust 弹窗，也不得修改生产 settings.json、插件或权限策略。",
        ])
        return f"{base}\n{fixture_notes}"

    @staticmethod
    def extract_command(args: Any) -> str:
        if isinstance(args, str):
            return args
        if not isinstance(args, dict):
            return ""
        for key in ("CommandLine", "command", "cmd", "script"):
            value = args.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, list) and value and all(isinstance(x, str) for x in value):
                return "\n".join(value)
        return ""

    def _agy_root(self, cfg: Any) -> str:
        root = getattr(cfg, "agy_root", "") or "~/.gemini/antigravity-cli"
        return os.path.expanduser(root)

    def export_transcript(self, runner: "E2ERunner", sid: str, workspace: str) -> Tuple[ParsedTranscript, dict]:
        sess, _ = runner.snapshot_session(sid)
        ses_id = (sess or {}).get("agent_session_id")
        agy_root = self._agy_root(runner.cfg)
        meta: Dict[str, Any] = {
            "agent_session_id": ses_id,
            "cwd": workspace,
            "agy_root": agy_root,
        }
        if not ses_id:
            raise RuntimeError("未找到会话 agent_session_id，无法读取 agy transcript")
        logs_dir = os.path.join(agy_root, "brain", ses_id, ".system_generated", "logs")
        transcript_path = None
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            candidate = os.path.join(logs_dir, name)
            if os.path.isfile(candidate):
                transcript_path = candidate
                break
        if transcript_path is None:
            raise RuntimeError("未找到 agy transcript（brain/<id>/.system_generated/logs/transcript_full.jsonl）")
        records: List[dict] = []
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    obj = json.loads(stripped)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    records.append(obj)
        meta["transcript_source"] = "agy_transcript_full_jsonl"
        meta["transcript_path"] = transcript_path
        parsed = self.normalize_transcript({"kind": "agy_transcript", "session_id": ses_id, "records": records})
        meta["parsed_session_id"] = parsed.session_id
        return parsed, meta

    def normalize_transcript(self, export_data: Any) -> ParsedTranscript:
        if isinstance(export_data, dict) and isinstance(export_data.get("records"), list):
            records = export_data["records"]
            session_id = export_data.get("session_id") if isinstance(export_data.get("session_id"), str) else None
        elif isinstance(export_data, list):
            records = export_data
            session_id = None
        elif isinstance(export_data, dict) and isinstance(export_data.get("messages"), list):
            return super().normalize_transcript(export_data)
        else:
            raise ValueError("agy transcript data is not a record list")

        raw_tools: List[dict] = []
        assistant_texts: List[dict] = []
        user_messages: List[dict] = []
        idle_events: List[dict] = []
        pending_calls: List[dict] = []
        raw_keys: List[str] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            ptype = rec.get("type")
            if isinstance(ptype, str):
                raw_keys.append(ptype)
            ts = _ms_from_any(rec.get("created_at")) or _ms_from_any(rec.get("created_ms"))
            step_idx = rec.get("step_index")
            if ptype == "USER_INPUT":
                text = rec.get("content")
                if not isinstance(text, str):
                    text = _content_to_text(text)
                if text.strip():
                    user_messages.append({"msg_index": step_idx, "created_ms": ts, "text": text})
            elif ptype == "PLANNER_RESPONSE":
                pending_calls = []
                text = rec.get("content")
                if not isinstance(text, str):
                    text = _content_to_text(text)
                if text.strip():
                    assistant_texts.append({"msg_index": step_idx, "created_ms": ts, "text": text.strip()})
                tool_calls = rec.get("tool_calls") if isinstance(rec.get("tool_calls"), list) else []
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    name = str(tc.get("name") or "")
                    args = tc.get("args")
                    command = self.extract_command(args)
                    entry = {
                        "name": name,
                        "command": command,
                        "output_text": "",
                        "created_ms": ts,
                        "completed_ms": None,
                        "msg_index": step_idx,
                        "state_status": None,
                        "exit_code": None,
                        "order": len(raw_tools),
                    }
                    raw_tools.append(entry)
                    pending_calls.append(entry)
            elif ptype == "GENERIC":
                text = rec.get("content")
                if not isinstance(text, str):
                    text = _content_to_text(text)
                if pending_calls:
                    entry = pending_calls.pop(0)
                    entry["output_text"] = text or ""
                    entry["completed_ms"] = ts
                    entry["state_status"] = rec.get("status")
                    ec = rec.get("exit_code")
                    if isinstance(ec, int) and not isinstance(ec, bool):
                        entry["exit_code"] = ec
            elif ptype in ("SYSTEM_MESSAGE", "CHECKPOINT"):
                continue
        assistant_texts.sort(key=lambda a: (a.get("created_ms") or 0, a.get("msg_index") if isinstance(a.get("msg_index"), int) else 0))
        return ParsedTranscript(
            session_id=session_id,
            tool_calls=self._build_tool_calls(raw_tools),
            assistant_texts=assistant_texts,
            user_messages=user_messages,
            idle_events=sorted(idle_events, key=lambda e: e.get("created_ms") or 0),
            raw_keys=sorted(set(raw_keys)),
        )

    # ---- scenario C hook verification -------------------------------------

    def build_c_hook_probes(self, cfg: Any, cwork: str, fake_cli: str) -> Tuple[List[dict], dict]:
        default_dir = os.path.expanduser("~/.gemini/config/plugins/agy-am-inbox")
        hooks_path = cfg.hook_config or os.path.join(default_dir, "hooks.json")
        script = cfg.hook_script or ""
        detail: Dict[str, Any] = {"hooks_path": hooks_path, "hook_script": script, "source": "explicit"}
        config_ok = False
        if not script:
            detail["source"] = "plugin_hooks_config"
            try:
                with open(hooks_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                entry = data.get("agy-am-inbox") if isinstance(data, dict) else None
                if isinstance(entry, dict):
                    events = {name for name in ("PreInvocation", "PreToolUse", "Stop") if isinstance(entry.get(name), list) and entry.get(name)}
                    commands_ok = False
                    plugin_root = os.path.dirname(os.path.abspath(hooks_path))
                    candidate_scripts: List[str] = []
                    for event in ("PreInvocation", "PreToolUse", "Stop"):
                        handlers = entry.get(event)
                        if not isinstance(handlers, list):
                            continue
                        stack = list(handlers)
                        while stack:
                            node = stack.pop()
                            if isinstance(node, dict):
                                cmd = node.get("command")
                                if isinstance(cmd, str) and "agy_am_inbox.py" in cmd:
                                    commands_ok = True
                                    try:
                                        tokens = shlex.split(cmd)
                                    except Exception:
                                        tokens = cmd.split()
                                    for tok in tokens:
                                        if tok.endswith("agy_am_inbox.py"):
                                            path = tok if os.path.isabs(tok) else os.path.abspath(os.path.join(plugin_root, tok))
                                            if path not in candidate_scripts:
                                                candidate_scripts.append(path)
                                for value in node.values():
                                    if isinstance(value, (dict, list)):
                                        stack.append(value)
                            elif isinstance(node, list):
                                stack.extend(node)
                    if candidate_scripts:
                        script = candidate_scripts[0]
                    else:
                        sibling = os.path.join(plugin_root, "agy_am_inbox.py")
                        if os.path.isfile(sibling):
                            script = sibling
                    config_ok = bool(entry.get("enabled") is True and events == {"PreInvocation", "PreToolUse", "Stop"} and commands_ok)
                    detail["config_events_found"] = sorted(events)
            except Exception as exc:
                detail["config_error"] = f"{type(exc).__name__}: {exc}"
        script_exists = bool(script and os.path.isfile(script))
        verified = script_exists and (config_ok if detail["source"] == "plugin_hooks_config" else True)
        detail.update({"hook_script": script, "config_verified": config_ok, "script_exists": script_exists, "verified": verified})
        if not script:
            return [], detail
        common = {
            "conversationId": "local-probe-conversation",
            "workspacePaths": [cwork],
            "transcriptPath": "",
            "artifactDirectoryPath": "",
            "modelName": "probe",
            "lastUserInput": "probe",
            "cwd": cwork,
        }
        probes = [
            {
                "name": "PreInvocation",
                "argv": [sys.executable, "-I", "-B", script],
                "stdin": json.dumps({
                    **common,
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "initialNumSteps": 0,
                }, ensure_ascii=False),
                "env_extra": {"AGY_AM_INBOX_CLI": fake_cli},
            },
            {
                "name": "PreToolUse",
                "argv": [sys.executable, "-I", "-B", script],
                "stdin": json.dumps({
                    **common,
                    "hookEventName": "PreToolUse",
                    "stepIdx": 0,
                    "toolCall": {"id": "probe-call", "name": "run_command", "args": {"CommandLine": "echo probe"}},
                }, ensure_ascii=False),
                "env_extra": {"AGY_AM_INBOX_CLI": fake_cli},
            },
            {
                "name": "Stop",
                "argv": [sys.executable, "-I", "-B", script],
                "stdin": json.dumps({
                    **common,
                    "hookEventName": "Stop",
                    "executionNum": 1,
                    "terminationReason": "NO_TOOL_CALL",
                    "fullyIdle": True,
                    "continuationActive": False,
                }, ensure_ascii=False),
                "env_extra": {"AGY_AM_INBOX_CLI": fake_cli},
            },
        ]
        return probes, detail


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


@dataclass
class BusyRunData:
    tag: str
    kind: str  # "A" or "B"
    started_ms: int
    burst_start_ms: int
    burst_end_ms: int
    expected_pending: int
    expected_markers: List[str]
    total_steps: int
    final_marker: str
    debug_events: List[DebugEvent]
    inbox_samples: List[InboxSample]
    transcript: ParsedTranscript
    expected_debug_events: List[str]
    forbidden_debug_events: List[str]
    empty_event: str
    timed_out: bool = False
    finished_ms: Optional[int] = None
    send_errors: List[str] = field(default_factory=list)
    setup_errors: List[str] = field(default_factory=list)


def _first_assistant_final_text(t: ParsedTranscript) -> str:
    if not t.assistant_texts:
        return ""
    ordered = sorted(t.assistant_texts, key=lambda a: (a.get("created_ms") or 0, str(a.get("msg_index"))))
    return ordered[-1].get("text", "") if ordered else ""


def _confirms_three(text: str, markers: Sequence[str]) -> bool:
    if all(m in text for m in markers):
        return True
    if re.search(r"(收到|确认).{0,16}(3|三)\s*条", text) or re.search(r"(3|三)\s*条.{0,16}(收到|确认)", text):
        return True
    if re.search(r"E2E-MID-1.*E2E-MID-2.*E2E-MID-3", text, re.S):
        return True
    return False


def _call_start_ms(tc: ToolCall) -> Optional[int]:
    return tc.created_ms if tc.created_ms is not None else tc.completed_ms


def _call_end_ms(tc: ToolCall) -> Optional[int]:
    return tc.completed_ms if tc.completed_ms is not None else tc.created_ms


_COMPLETED_TASK_STATUSES = {
    "completed",
    "complete",
    "done",
    "success",
    "succeeded",
    "finished",
}


def _task_step_completed_ms(tc: ToolCall) -> Optional[int]:
    """Return a task step's completion timestamp if it is provably completed."""
    if tc.kind != "task":
        return None
    status = (tc.state_status or "").strip().lower()
    completed = (
        tc.completed_ms is not None
        or tc.exit_code is not None
        or status in _COMPLETED_TASK_STATUSES
    )
    if not completed:
        return None
    if tc.completed_ms is not None:
        return tc.completed_ms
    return tc.created_ms if tc.created_ms is not None else None


def _sample_brief(s: InboxSample) -> dict:
    return {
        "t_ms": s.t_ms,
        "t": ms_to_iso(s.t_ms),
        "status": s.status,
        "running": s.running,
        "pending": s.pending,
        "head_id": s.head_id,
        "note": s.note,
    }


def _finalize_verdict(report: dict) -> dict:
    checks = report.get("checks") or {}
    failed = [k for k, v in checks.items() if v is not True]
    errors = report.get("errors") or []
    report["failed_checks"] = failed
    report["failures"] = failed + ([f"errors:{len(errors)}"] if errors else [])
    report["verdict"] = "PASS" if (not failed and not errors) else "FAIL"
    return report


def _pre_cleanup_failure_summary(report: dict) -> Tuple[bool, List[str]]:
    """Evaluate a scenario before global cleanup sets the cleanup_ok check."""
    checks = report.get("checks") or {}
    failed = [k for k, v in checks.items() if k != "cleanup_ok" and v is not True]
    errors = report.get("errors") or []
    if errors:
        failed.append(f"errors:{len(errors)}")
    return (bool(checks) and not failed), failed


def evaluate_busy_run(data: BusyRunData, adapter: Adapter) -> dict:
    checks: Dict[str, bool] = {}
    detail: Dict[str, Any] = {}
    errors: List[str] = list(data.setup_errors) + list(data.send_errors)

    samples = sorted(data.inbox_samples, key=lambda s: s.t_ms)
    samples_after = [s for s in samples if s.t_ms >= data.burst_end_ms]
    immediate = None
    for s in samples_after:
        if s.note == "immediate":
            immediate = s
            break
    if immediate is None and samples_after:
        immediate = samples_after[0]

    expected_seq = list(range(data.expected_pending, -1, -1))
    seq_idx = 0
    first_times: Dict[int, InboxSample] = {}
    for s in samples_after:
        if s.pending is None:
            continue
        if seq_idx < len(expected_seq) and s.pending == expected_seq[seq_idx]:
            first_times[s.pending] = s
            seq_idx += 1
    pending_seq_ok = seq_idx == len(expected_seq)
    zero_sample = first_times.get(0) if pending_seq_ok else None
    zero_ms = zero_sample.t_ms if zero_sample is not None else None
    clear_boundary_ms = zero_ms

    # --- debug events -------------------------------------------------------
    events = sorted(data.debug_events, key=lambda e: e.t_ms)
    debug_codes: Dict[str, int] = {}
    for e in events:
        debug_codes[e.code] = debug_codes.get(e.code, 0) + 1
    all_codes = list(debug_codes.keys())
    missing_debug = [expr for expr in data.expected_debug_events if not _event_expr_matches(expr, all_codes)]
    forbidden_seen = [
        pattern for pattern in data.forbidden_debug_events
        if any(_event_pattern_matches(pattern, code) for code in all_codes)
    ]
    checks["debug_expected_events"] = not missing_debug
    checks["debug_no_forbidden_events"] = not forbidden_seen
    detail["debug_codes"] = debug_codes
    detail["debug_missing"] = missing_debug
    detail["debug_forbidden_seen"] = forbidden_seen
    before_defer_count = sum(
        1 for code, count in debug_codes.items()
        if _event_pattern_matches(adapter.before_defer_event, code) for _ in range(count)
    )
    before_failopen_count = sum(
        1 for code, count in debug_codes.items()
        if _event_pattern_matches(adapter.before_failopen_event, code) for _ in range(count)
    )
    detail["before_defer_seen"] = before_defer_count > 0
    detail["before_defer_count"] = before_defer_count
    detail["before_failopen_count"] = before_failopen_count

    # --- immediate & backlog sampling --------------------------------------
    checks["immediate_pending_expected_working"] = bool(
        immediate is not None
        and immediate.pending == data.expected_pending
        and immediate.status == "working"
        and immediate.running is not False
    )
    detail["immediate_check"] = _sample_brief(immediate) if immediate else None
    backlog_sample = None
    for s in samples_after:
        if s.pending == data.expected_pending and s.status == "working":
            backlog_sample = s
            break
    checks["observed_backlog_working"] = backlog_sample is not None
    detail["observed_backlog_sample"] = _sample_brief(backlog_sample) if backlog_sample else None
    checks["pending_expected_sequence"] = pending_seq_ok
    detail["required_pending_seq"] = expected_seq
    detail["pending_first_times"] = {
        str(v): _sample_brief(s) for v, s in sorted(first_times.items(), reverse=True)
    }
    detail["pending_drain_missing"] = [v for v in expected_seq if v not in first_times]

    # --- continuous working status until drain -----------------------------
    pre_samples = [s for s in samples if s.t_ms <= data.burst_start_ms]
    pre_burst = pre_samples[-1] if pre_samples else None
    window_end = zero_ms if zero_ms is not None else data.burst_end_ms
    status_window = [s for s in samples if data.burst_start_ms <= s.t_ms <= window_end]
    nonworking = [s for s in status_window if s.status != "working" or s.running is False]
    pre_ok = pre_burst is not None and pre_burst.status == "working" and pre_burst.running is not False
    checks["status_working_until_drain"] = bool(status_window) and pre_ok and not nonworking
    detail["pre_burst_sample"] = _sample_brief(pre_burst) if pre_burst else None
    detail["nonworking_samples_before_zero"] = [_sample_brief(s) for s in nonworking]
    detail["nonworking_count_before_zero"] = len(nonworking)
    transitions = []
    prev_status = None
    for s in samples:
        if s.status != prev_status:
            transitions.append({"t_ms": s.t_ms, "t": ms_to_iso(s.t_ms), "from": prev_status, "to": s.status, "pending": s.pending})
            prev_status = s.status
    detail["status_transitions"] = transitions

    # --- transcript / receive calls ----------------------------------------
    t = data.transcript
    task_calls = [tc for tc in t.tool_calls if tc.kind == "task"]
    receive_calls = [tc for tc in t.tool_calls if tc.kind == "receive"]
    receive_info: List[dict] = []
    for tc in receive_calls:
        res = tc.receive_result or adapter.parse_receive_result(tc.output_text)
        body = res.get("body", "") or ""
        blob = "\n".join([body, tc.output_text or ""])
        hit_markers = [m for m in data.expected_markers if m in blob]
        receive_info.append({
            "order": tc.order,
            "msg_index": tc.msg_index,
            "start_ms": _call_start_ms(tc),
            "start": ms_to_iso(_call_start_ms(tc)),
            "completed_ms": _call_end_ms(tc),
            "completed": ms_to_iso(_call_end_ms(tc)),
            "command": sanitize_text(tc.command, 300),
            "claimed": bool(res.get("claimed")),
            "empty": bool(res.get("empty")),
            "status": res.get("status"),
            "id": res.get("id"),
            "markers": hit_markers,
            "body_excerpt": sanitize_text(body, 240),
        })
    claimed = sorted([r for r in receive_info if r["claimed"]], key=lambda r: (r["start_ms"] or 0, r["order"]))
    detail["receive_calls"] = receive_info
    detail["receive_calls_count"] = len(receive_info)
    detail["claimed_calls_count"] = len(claimed)
    detail["task_calls_count"] = len(task_calls)
    detail["task_steps_order"] = [tc.task_step for tc in task_calls]

    # Burst must start only after the long turn actually started: at least one
    # task step completed before burst_start.
    task_steps_before_burst = 0
    for tc in task_calls:
        done_ms = _task_step_completed_ms(tc)
        if done_ms is not None and done_ms <= data.burst_start_ms:
            task_steps_before_burst += 1
    checks["burst_after_turn_started"] = task_steps_before_burst >= 1
    detail["task_steps_before_burst"] = task_steps_before_burst

    # Mid-task receive: first claimed receive must start after at least one
    # task step, before all task steps are done and before the turn finishes.
    first_claimed = claimed[0] if claimed else None
    first_claimed_start = first_claimed["start_ms"] if first_claimed else None
    steps_before = 0
    if first_claimed_start is not None:
        for tc in task_calls:
            end = _call_end_ms(tc)
            start = _call_start_ms(tc)
            if (end is not None and end <= first_claimed_start) or (start is not None and start < first_claimed_start):
                steps_before += 1
    turn_end_candidates = [x for x in (data.finished_ms,) if x is not None]
    turn_end_candidates += [_call_end_ms(tc) for tc in task_calls if _call_end_ms(tc) is not None]
    turn_end_candidates += [e.get("created_ms") for e in t.idle_events if e.get("created_ms") is not None]
    turn_end_candidates += [tc.completed_ms for tc in t.tool_calls if tc.completed_ms is not None]
    turn_finished_ms = max(turn_end_candidates) if turn_end_candidates else None
    checks["receive_called_mid_task"] = bool(
        first_claimed is not None
        and first_claimed_start is not None
        and steps_before > 0
        and steps_before < data.total_steps
        and (turn_finished_ms is None or first_claimed_start < turn_finished_ms)
        and (zero_ms is None or first_claimed_start < zero_ms)
    )
    detail["steps_before_first_receive"] = steps_before
    detail["first_receive_start"] = ms_to_iso(first_claimed_start)
    detail["turn_finished_estimate"] = ms_to_iso(turn_finished_ms)

    # Claimed count & message content.
    clues = []
    if len(claimed) != data.expected_pending:
        clues.append(f"claimed={len(claimed)} expected={data.expected_pending}")
    all_claimed_blob = "\n".join(
        ["\n".join(r.get("markers", [])) + "\n" + r.get("body_excerpt", "") for r in claimed]
    )
    # Use full output text for marker matching (not truncated body_excerpt).
    all_claimed_full = "\n".join(
        (tc.output_text or "") + "\n" + ((tc.receive_result or {}).get("body", "") if tc.receive_result else "")
        for tc in receive_calls
        if any(r["order"] == tc.order and r["claimed"] for r in receive_info)
    )
    missing_markers = [m for m in data.expected_markers if m not in all_claimed_full]
    if missing_markers:
        clues.append(f"missing_markers={missing_markers}")
    claimed_ids = [r["id"] for r in claimed if r["id"] is not None]
    if claimed_ids and len(set(map(str, claimed_ids))) != len(claimed_ids):
        clues.append("duplicate_claimed_ids")
    detail["claimed_marker_missing"] = missing_markers
    detail["claimed_ids"] = claimed_ids
    checks["received_expected_messages"] = not clues
    if clues:
        detail["received_messages_clues"] = clues

    # pending 3->2->1->0 actually drained by receive calls.
    correlation_failures = []
    if pending_seq_ok and claimed:
        for i, r in enumerate(claimed, 1):
            if i > len(expected_seq) - 1:
                break
            target = data.expected_pending - i
            sample = first_times.get(target)
            if sample is None:
                correlation_failures.append(f"missing_pending_{target}")
            elif r["start_ms"] is None or sample.t_ms < r["start_ms"]:
                correlation_failures.append(f"pending_{target}_before_receive_{i}")
        if zero_ms is not None and claimed[-1]["start_ms"] is not None and zero_ms < claimed[-1]["start_ms"]:
            correlation_failures.append("zero_before_last_receive_start")
    elif not claimed:
        correlation_failures.append("no_claimed_receive")
    else:
        correlation_failures.append("pending_sequence_incomplete")
    checks["pending_drained_by_receive"] = not correlation_failures
    detail["pending_drain_correlation_failures"] = correlation_failures

    # No idle/finished native fallback before drain.
    transcript_idle_before = []
    for ev in t.idle_events:
        ev_ms = ev.get("created_ms")
        if ev_ms is not None and zero_ms is not None and ev_ms <= zero_ms:
            transcript_idle_before.append(ev)
    idle_fallback_ok = bool(
        checks["status_working_until_drain"]
        and checks["receive_called_mid_task"]
        and checks["pending_drained_by_receive"]
        and not transcript_idle_before
        and (zero_ms is None or (turn_finished_ms is None or zero_ms <= turn_finished_ms))
    )
    checks["no_idle_native_fallback"] = idle_fallback_ok
    detail["transcript_idle_before_clear"] = transcript_idle_before

    # --- clear debug EMPTY / no repeated reminders / no repeated receive ---
    drain_complete_ms = None
    claimed_ends = [r["completed_ms"] for r in claimed if r["completed_ms"] is not None]
    if claimed_ends:
        drain_complete_ms = max(claimed_ends)
    elif zero_ms is not None:
        drain_complete_ms = zero_ms
    if clear_boundary_ms is None:
        clear_boundary_ms = drain_complete_ms
    detail["drain_complete_ms"] = drain_complete_ms
    detail["drain_complete"] = ms_to_iso(drain_complete_ms)
    empty_after_clear = [
        e for e in events
        if e.code == data.empty_event
        and drain_complete_ms is not None
        and e.t_ms >= max(data.burst_end_ms, drain_complete_ms - 500)
    ]
    checks["debug_empty_after_clear"] = bool(empty_after_clear) and zero_ms is not None
    detail["empty_events_after_clear"] = len(empty_after_clear)

    reminder_codes = list(data.expected_debug_events) + list(adapter.reminder_events) + [
        adapter.before_defer_event,
        adapter.before_failopen_event,
        adapter.steer_err_event,
    ]
    reminder_after_clear = [
        e for e in events
        if drain_complete_ms is not None
        and e.t_ms >= drain_complete_ms
        and any(_event_expr_matches(expr, [e.code]) for expr in reminder_codes if expr)
    ]
    checks["no_reminder_or_defer_after_clear"] = not reminder_after_clear and drain_complete_ms is not None
    detail["events_after_clear"] = [
        e.to_dict() for e in events if drain_complete_ms is not None and e.t_ms >= drain_complete_ms
    ]
    detail["reminder_after_clear_count"] = len(reminder_after_clear)

    post_clear_receives = []
    if drain_complete_ms is not None:
        for r in receive_info:
            if r["start_ms"] is not None and r["start_ms"] >= drain_complete_ms:
                post_clear_receives.append(r)
    post_clear_problems = []
    if len(post_clear_receives) > 1:
        post_clear_problems.append(f"post_clear_receives={len(post_clear_receives)}")
    first_empty_receive_start = None
    for r in sorted(receive_info, key=lambda x: (x["start_ms"] or 0, x["order"])):
        if r["empty"] and r["start_ms"] is not None:
            first_empty_receive_start = r["start_ms"]
            break
    for r in post_clear_receives:
        if not r["empty"]:
            post_clear_problems.append(f"post_clear_receive_not_empty_order={r['order']}")
        if first_empty_receive_start is not None and r["start_ms"] is not None and r["start_ms"] > first_empty_receive_start:
            post_clear_problems.append(f"receive_after_empty_confirmation_order={r['order']}")
    if first_empty_receive_start is not None:
        for r in receive_info:
            if r["start_ms"] is not None and r["start_ms"] > first_empty_receive_start:
                post_clear_problems.append(f"receive_after_empty_order={r['order']}")
    checks["no_duplicate_receive_after_clear"] = not post_clear_problems
    detail["post_clear_receive_calls"] = post_clear_receives
    detail["post_clear_receive_problems"] = post_clear_problems

    # --- completion / marker / continuation --------------------------------
    final_text = _first_assistant_final_text(t)
    detail["final_text_excerpt"] = sanitize_text(final_text, 1200)
    checks["final_marker_present"] = data.final_marker in final_text
    if data.kind == "A":
        checks["final_reply_confirms_three"] = _confirms_three(final_text, data.expected_markers)
        executed_steps = [tc.task_step for tc in task_calls if tc.task_step is not None]
        expected_steps = list(range(1, data.total_steps + 1))
        all_steps = set(executed_steps) == set(expected_steps)
        checks["continued_remaining_steps"] = all_steps and len(task_calls) >= data.total_steps
        post_drain_task = [
            tc for tc in task_calls
            if zero_ms is not None and (_call_start_ms(tc) or 0) > zero_ms
        ]
        checks["post_drain_task_activity"] = len(post_drain_task) > 0
        detail["executed_task_steps"] = executed_steps
        detail["missing_task_steps"] = [s for s in expected_steps if s not in executed_steps]
        detail["post_drain_task_calls"] = len(post_drain_task)
    else:
        checks["received_stop_message"] = all(m in all_claimed_full for m in data.expected_markers)
        checks["stopped_early"] = len(task_calls) < data.total_steps
        no_late_task = True
        if first_claimed_start is not None:
            for tc in task_calls:
                start = _call_start_ms(tc)
                if start is not None and start > first_claimed_start:
                    no_late_task = False
        checks["no_remaining_steps_after_stop"] = no_late_task
        detail["task_calls_before_stop"] = len(task_calls)

    checks["message_send_ok"] = not data.send_errors
    checks["setup_ok"] = not data.setup_errors
    checks["no_timeout"] = not data.timed_out
    checks["cleanup_ok"] = False  # updated after Archive->Kill cleanup

    report = {
        "tag": data.tag,
        "kind": data.kind,
        "core_criterion": CORE_ACCEPTANCE,
        "started_ms": data.started_ms,
        "started_at": ms_to_iso(data.started_ms),
        "burst_window": {
            "start_ms": data.burst_start_ms,
            "start": ms_to_iso(data.burst_start_ms),
            "end_ms": data.burst_end_ms,
            "end": ms_to_iso(data.burst_end_ms),
            "expected_pending": data.expected_pending,
            "expected_markers": data.expected_markers,
        },
        "total_steps": data.total_steps,
        "checks": checks,
        "checks_detail": detail,
        "errors": errors,
        "timeline": {
            "started_at": ms_to_iso(data.started_ms),
            "burst_start": ms_to_iso(data.burst_start_ms),
            "burst_end": ms_to_iso(data.burst_end_ms),
            "first_receive": detail.get("first_receive_start"),
            "drain_complete": detail.get("drain_complete"),
            "finished_estimate": ms_to_iso(turn_finished_ms),
        },
    }
    return _finalize_verdict(report)


# ---------------------------------------------------------------------------
# Config / CLI
# ---------------------------------------------------------------------------


@dataclass
class Config:
    scenarios: List[str]
    mechanism: Optional[str] = None
    base_profile: Optional[str] = None
    debug_profile: str = ""
    debug_env: Optional[str] = None
    debug_env_value: str = "1"
    debug_log: Optional[str] = None
    expected_debug_events: Optional[List[str]] = None
    forbidden_debug_events: Optional[List[str]] = None
    empty_debug_event: Optional[str] = None
    receive_regex: Optional[str] = None
    task_steps: int = 14
    done_marker: str = "E2E-A-DONE"
    stop_marker: str = "STOPPED_BY_DIRECTIVE"
    a_repeat: int = 3
    footer: Optional[str] = None
    output_dir: str = ""
    work_root_base: str = "/tmp/opencode"
    footer_timeout: float = 90.0
    task_start_timeout: float = 60.0
    turn_start_timeout: float = 120.0
    run_timeout: float = 240.0
    probe_timeout: float = 5.0
    send_timeout: float = 30.0
    export_timeout: float = 30.0
    c_timeout: float = 120.0
    sample_interval: float = 0.25
    cleanup_timeout: float = 20.0
    agent_tool: Optional[str] = None
    group: str = "agent-scheduler"
    from_name: Optional[str] = None
    plugin_id: Optional[str] = None
    plugin_log: Optional[str] = None
    opencode_bin: str = "opencode"
    agent_manager_bin: str = "agent-manager"
    agent_manager_cli_bin: str = "agent-manager-cli"
    codex_home: str = ""
    agy_root: str = ""
    hook_script: str = ""
    hook_config: str = ""
    dry_run: bool = False
    adapter_path: Optional[str] = None
    run_id: str = ""
    name_prefix: str = ""

    def normalized(self) -> "Config":
        self.mechanism = resolve_mechanism(self.mechanism, self.agent_tool)
        defaults = mechanism_defaults(self.mechanism)
        if not self.agent_tool:
            self.agent_tool = defaults["agent_tool"]
        self.agent_tool = normalize_agent_tool(self.agent_tool) or defaults["agent_tool"]
        if self.base_profile is None:
            self.base_profile = defaults["base_profile"]
        if self.debug_env is None:
            self.debug_env = defaults["debug_env"]
        if self.debug_env_value is None:
            self.debug_env_value = defaults["debug_env_value"]
        if self.debug_log is None:
            self.debug_log = defaults["debug_log"]
        if self.expected_debug_events is None:
            self.expected_debug_events = list(defaults["expected_debug_events"])
        else:
            self.expected_debug_events = list(self.expected_debug_events)
        if self.forbidden_debug_events is None:
            self.forbidden_debug_events = list(defaults["forbidden_debug_events"])
        else:
            self.forbidden_debug_events = list(self.forbidden_debug_events)
        if self.empty_debug_event is None:
            self.empty_debug_event = defaults["empty_debug_event"]
        if self.footer is None:
            self.footer = defaults["footer"]
        if self.plugin_id is None:
            self.plugin_id = defaults["plugin_id"]
        if self.plugin_log is None:
            self.plugin_log = defaults["plugin_log"]
        if not self.run_id:
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            self.run_id = f"{stamp}-{random.randrange(16**4):04x}"
        if not self.debug_profile:
            self.debug_profile = f"agent-msg-e2e-{self.run_id}"
        if not self.name_prefix:
            short = self.run_id.split("-")[-1]
            self.name_prefix = f"msg-e2e-{short}"
        self.debug_log = os.path.expanduser(self.debug_log)
        self.plugin_log = os.path.expanduser(self.plugin_log)
        if not self.codex_home:
            self.codex_home = os.environ.get("CODEX_HOME") or "~/.codex"
        self.codex_home = os.path.expanduser(self.codex_home)
        if not self.agy_root:
            self.agy_root = "~/.gemini/antigravity-cli"
        self.agy_root = os.path.expanduser(self.agy_root)
        self.hook_script = os.path.expanduser(self.hook_script) if self.hook_script else ""
        self.hook_config = os.path.expanduser(self.hook_config) if self.hook_config else ""
        if not self.output_dir:
            self.output_dir = os.path.join(self.work_root_base, f"agent-message-e2e-evidence-{self.run_id}")
        self.output_dir = os.path.expanduser(self.output_dir)
        return self


class _HelpFormatter(argparse.ArgumentDefaultsHelpFormatter):
    def _get_help_string(self, action: argparse.Action) -> str:
        help_text = action.help or ""
        if action.default is None or action.default is argparse.SUPPRESS:
            return help_text
        return super()._get_help_string(action)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="strict_e2e.py",
        description=(
            "严格 Agent 消息机制 E2E 工具（Python3 标准库）。默认适配 OpenCode + Agent Manager + "
            "opencode-am-inbox；内置适配 codex-am-inbox 与 agy-am-inbox；核心判据：长轮次 working 中"
            "发送的消息必须在轮次结束前 receive 排空，idle 后原生投递兜底一律 FAIL。"
        ),
        formatter_class=_HelpFormatter,
        epilog=(
            "agy-am-inbox 默认在隔离 work_root 创建临时 PATH wrapper，调用真实 agy 时追加 "
            f"--model {DEFAULT_AGY_MODEL} --effort {DEFAULT_AGY_EFFORT}（footer 默认 {DEFAULT_AGY_FOOTER}）"
            " 与 session-only --settings '{\"trustedWorkspaces\":[\"<当前测试会话精确 cwd>\"]}'，仅预信任"
            "本次测试 workspace 精确路径（不写生产 settings.json/profile，不信任父目录或其他目录，保留 "
            "workspace 信任弹窗检测与 fail-fast）；opencode/codex 不启用 wrapper、不改 PATH。"
        ),
    )
    p.add_argument("--scenario", action="append", choices=["A", "B", "C"], dest="scenarios",
                   help="选择场景，可重复；缺省执行 A,B,C")
    p.add_argument("--mechanism", default=None,
                   help="机制名：opencode-am-inbox（默认）/codex-am-inbox/agy-am-inbox（缺省按 --agent-tool 自动选择）")
    p.add_argument("--base-profile", default=None,
                   help="复制配置的 AM base profile（OpenCode 默认 ds-auto-go；codex/agy 默认不使用 base profile）")
    p.add_argument("--debug-profile", default="", help="临时 debug profile 名（缺省自动生成唯一名）")
    p.add_argument("--debug-env", default=None,
                   help="追加到临时 profile 的 debug 环境变量名（按机制默认：OPENCODE/CODEX/AGY_AM_INBOX_DEBUG）")
    p.add_argument("--debug-env-value", default="1", help="debug 环境变量值")
    p.add_argument("--debug-log", default=None, help="机制 debug 日志路径（按机制默认）")
    p.add_argument("--expected-debug-events", default=None,
                   help="逗号分隔的必需 debug 事件表达式；| 表示任一，* 为前缀通配（按机制默认）")
    p.add_argument("--forbidden-debug-events", default=None, help="逗号分隔的禁止 debug 事件表达式（按机制默认）")
    p.add_argument("--empty-debug-event", default=None, help="队列清零后的 debug 事件码（按机制默认 EMPTY）")
    p.add_argument("--receive-regex", default="", help="可选的 receive 命令正则（缺省使用内置 receive 识别）")
    p.add_argument("--task-steps", type=int, default=14, help="只读任务步数（严格规则 12–18）")
    p.add_argument("--done-marker", default="E2E-A-DONE", help="场景 A 完成标记")
    p.add_argument("--stop-marker", default="STOPPED_BY_DIRECTIVE", help="场景 B 提前终止标记")
    p.add_argument("--a-repeat", type=int, default=3, help="场景 A 干净复跑次数（严格规则要求 >=3）")
    p.add_argument("--footer", default=None, help="等待的精确会话 footer（按机制默认）")
    p.add_argument("--output-dir", default="", help="证据输出目录")
    p.add_argument("--work-root-base", default="/tmp/opencode", help="隔离临时目录父目录")
    p.add_argument("--footer-timeout", type=float, default=90.0, help="等待 footer 超时（秒）")
    p.add_argument("--task-start-timeout", type=float, default=60.0, help="等待 working+pending=0 超时（秒）")
    p.add_argument("--turn-start-timeout", type=float, default=120.0, help="等待确认长轮次已开始（transcript 出现已完成任务步骤）超时（秒）")
    p.add_argument("--run-timeout", type=float, default=240.0, help="单次场景运行超时（秒）")
    p.add_argument("--probe-timeout", type=float, default=5.0, help="只读 snapshot/inbox-count 调用超时（秒）")
    p.add_argument("--send-timeout", type=float, default=30.0, help="send 调用超时（秒）")
    p.add_argument("--export-timeout", type=float, default=30.0, help="transcript export 超时（秒）")
    p.add_argument("--c-timeout", type=float, default=120.0, help="场景 C 探针超时（秒）")
    p.add_argument("--sample-interval", type=float, default=0.25, help="pending/status 采样间隔（秒）")
    p.add_argument("--cleanup-timeout", type=float, default=20.0, help="清理命令超时（秒）")
    p.add_argument("--agent-tool", default=None,
                   help="spawn 的 --tool；codex/agy（或 antigravity）缺省自动选择对应机制，agy 规范化为 antigravity")
    p.add_argument("--group", default="agent-scheduler", help="spawn 的 --group")
    p.add_argument("--from-name", default="", help="可选：agent-manager send 的 --from 名称")
    p.add_argument("--plugin-id", default=None, help="OpenCode 场景 C 插件加载标识（按机制默认）")
    p.add_argument("--plugin-log", default=None, help="OpenCode 运行日志路径（场景 C，按机制默认）")
    p.add_argument("--opencode-bin", default="opencode", help="opencode 可执行文件")
    p.add_argument("--agent-manager-bin", default="agent-manager", help="agent-manager 可执行文件")
    p.add_argument("--agent-manager-cli-bin", default="agent-manager-cli", help="agent-manager-cli 可执行文件")
    p.add_argument("--codex-home", default="", help="Codex 数据根（默认 $CODEX_HOME 或 ~/.codex；用于 hook C 校验与 transcript）")
    p.add_argument("--agy-root", default="", help="agy 运行数据根（默认 ~/.gemini/antigravity-cli；用于 transcript）")
    p.add_argument("--hook-script", default="", help="显式 hook 脚本路径（覆盖 codex/agy 场景 C 的配置发现）")
    p.add_argument("--hook-config", default="", help="显式 hooks.json 路径（覆盖 codex/agy 场景 C 的默认配置路径）")
    p.add_argument("--adapter-path", default="", help="替换适配器 Python 文件（暴露 get_adapter(config)）")
    p.add_argument("--dry-run", action="store_true", help="只校验配置并打印执行计划，不调用任何外部命令/不落盘")
    p.add_argument("--self-test", action="store_true", help="运行内置假数据/假 runner 自测并退出")
    return p


def config_from_args(args: argparse.Namespace) -> Config:
    scenarios = args.scenarios or ["A", "B", "C"]
    # de-duplicate preserving order
    seen = set()
    scenarios = [s for s in scenarios if not (s in seen or seen.add(s))]
    split_csv = lambda s: [x.strip() for x in (s or "").split(",") if x.strip()]

    def optional_csv(value: Optional[str]) -> Optional[List[str]]:
        if value is None:
            return None
        return split_csv(value)

    cfg = Config(
        scenarios=scenarios,
        mechanism=args.mechanism,
        base_profile=args.base_profile,
        debug_profile=args.debug_profile,
        debug_env=args.debug_env,
        debug_env_value=args.debug_env_value,
        debug_log=args.debug_log,
        expected_debug_events=optional_csv(args.expected_debug_events),
        forbidden_debug_events=optional_csv(args.forbidden_debug_events),
        empty_debug_event=args.empty_debug_event,
        receive_regex=args.receive_regex or None,
        task_steps=args.task_steps,
        done_marker=args.done_marker,
        stop_marker=args.stop_marker,
        a_repeat=args.a_repeat,
        footer=args.footer,
        output_dir=args.output_dir,
        work_root_base=args.work_root_base,
        footer_timeout=args.footer_timeout,
        task_start_timeout=args.task_start_timeout,
        turn_start_timeout=args.turn_start_timeout,
        run_timeout=args.run_timeout,
        probe_timeout=args.probe_timeout,
        send_timeout=args.send_timeout,
        export_timeout=args.export_timeout,
        c_timeout=args.c_timeout,
        sample_interval=args.sample_interval,
        cleanup_timeout=args.cleanup_timeout,
        agent_tool=args.agent_tool,
        group=args.group,
        from_name=args.from_name or None,
        plugin_id=args.plugin_id,
        plugin_log=args.plugin_log,
        opencode_bin=args.opencode_bin,
        agent_manager_bin=args.agent_manager_bin,
        agent_manager_cli_bin=args.agent_manager_cli_bin,
        codex_home=args.codex_home,
        agy_root=args.agy_root,
        hook_script=args.hook_script,
        hook_config=args.hook_config,
        dry_run=args.dry_run,
        adapter_path=args.adapter_path or None,
    )
    cfg.normalized()
    if not (12 <= cfg.task_steps <= 18):
        raise SystemExit("配置错误：--task-steps 必须在 12–18 之间（严格规则要求）")
    if cfg.a_repeat < 1:
        raise SystemExit("配置错误：--a-repeat 必须 >= 1（严格规则 PASS 要求连续 3 次）")
    if "A" in cfg.scenarios and cfg.a_repeat < 3:
        raise SystemExit("配置错误：场景 A 严格规则要求 --a-repeat >= 3（连续 3/3 PASS）")
    if cfg.sample_interval < 0.05:
        raise SystemExit("配置错误：--sample-interval 必须 >= 0.05 秒")
    if cfg.base_profile and cfg.debug_profile == cfg.base_profile:
        raise SystemExit("配置错误：--debug-profile 不能等于 --base-profile（禁止覆盖 base profile）")
    return cfg


def load_adapter(cfg: Config) -> Adapter:
    if not cfg.adapter_path:
        mechanism = cfg.mechanism or resolve_mechanism(cfg.mechanism, cfg.agent_tool)
        if mechanism == "codex-am-inbox":
            return CodexAmInboxAdapter(cfg)
        if mechanism == "agy-am-inbox":
            return AgyAmInboxAdapter(cfg)
        return OpenCodeAmInboxAdapter(cfg)
    path = os.path.abspath(os.path.expanduser(cfg.adapter_path))
    spec = importlib.util.spec_from_file_location("agent_message_e2e_custom_adapter", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"无法加载适配器：{path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if hasattr(mod, "get_adapter"):
        adapter = mod.get_adapter(cfg)
    elif hasattr(mod, "Adapter"):
        adapter = mod.Adapter(cfg)
    else:
        raise SystemExit("适配器模块必须提供 get_adapter(config) 或继承 Adapter 的 Adapter 类")
    if not isinstance(adapter, Adapter):
        raise SystemExit("适配器必须继承 strict_e2e.Adapter")
    if getattr(adapter, "config", None) is None:
        adapter.apply_config(cfg)
    return adapter


# ---------------------------------------------------------------------------
# Filesystem / process helpers
# ---------------------------------------------------------------------------


def file_size(path: str) -> Optional[int]:
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def read_file_since(path: str, offset: int) -> Tuple[str, dict]:
    if not os.path.exists(path):
        return "", {"existed": False, "size_before": None, "size_after": None, "offset": offset}
    try:
        size_after = os.path.getsize(path)
        start = offset if offset <= size_after else 0
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read()
        return data.decode("utf-8", errors="replace"), {
            "existed": True,
            "size_before": offset,
            "size_after": size_after,
            "offset": start,
        }
    except OSError as exc:
        return "", {"existed": True, "size_before": offset, "size_after": None, "error": str(exc)}


def _processes_under(root: str) -> List[dict]:
    """Return processes whose cwd or cmdline is inside our unique temp root."""
    root_real = os.path.realpath(root)
    found = []
    my_pid = os.getpid()
    parent = os.getppid()
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return found
    for p in pids:
        pid = int(p)
        if pid in (my_pid, parent):
            continue
        try:
            cwd = os.path.realpath(os.readlink(f"/proc/{pid}/cwd"))
        except Exception:
            cwd = ""
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
            cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
        except Exception:
            cmdline = ""
        if (cwd and (cwd == root_real or cwd.startswith(root_real + os.sep))) or (root_real in cmdline):
            found.append({"pid": pid, "cwd": cwd, "cmdline": sanitize_text(cmdline, 300)})
    return found


def reap_processes_under(root: str) -> dict:
    procs = _processes_under(root)
    terminated = []
    if procs:
        for p in procs:
            try:
                os.kill(p["pid"], signal.SIGTERM)
                terminated.append(p["pid"])
            except Exception:
                pass
        time.sleep(0.3)
        for p in procs:
            try:
                os.kill(p["pid"], 0)
                os.kill(p["pid"], signal.SIGKILL)
            except Exception:
                pass
    remaining = _processes_under(root) if procs else []
    return {"found": procs, "terminated_pids": terminated, "remaining": remaining}


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


class E2ERunner:
    def __init__(self, cfg: Config, adapter: Adapter, runner: Optional[CommandRunner] = None):
        self.cfg = cfg
        self.adapter = adapter
        self.runner = runner or CommandRunner()
        self.created_sessions: List[dict] = []
        self.profile_attempted = False
        self.work_root: Optional[str] = None
        self.agy_wrapper_info: Optional[Dict[str, Any]] = None
        self.debug_log_existed_before = os.path.exists(cfg.debug_log)
        self.debug_log_size_before = file_size(cfg.debug_log)
        self.report_dir = cfg.output_dir
        self.run_log: List[str] = []

    def log(self, msg: str) -> None:
        line = f"[{ms_to_iso(now_ms())}] {msg}"
        self.run_log.append(line)
        print(line, flush=True)

    # ---- profile / session helpers ----------------------------------------

    def read_profile_vars(self, profile: str) -> Dict[str, str]:
        res = self.runner.run(
            [self.cfg.agent_manager_bin, "env", "show", profile, "--json"],
            timeout=self.cfg.probe_timeout,
        )
        if not res.ok:
            raise RuntimeError(f"agent-manager env show {profile} 失败 rc={res.rc} timed_out={res.timed_out}")
        try:
            data = json.loads(res.stdout)
        except Exception as exc:
            raise RuntimeError(f"agent-manager env show {profile} 返回非 JSON: {type(exc).__name__}") from None
        vars_obj: Any = None
        if isinstance(data, dict) and isinstance(data.get("vars"), dict):
            vars_obj = data["vars"]
        elif isinstance(data, dict):
            vars_obj = {k: v for k, v in data.items() if isinstance(v, str) and k not in ("name",)}
        if not isinstance(vars_obj, dict):
            raise RuntimeError(f"无法解析 profile {profile} 的 vars 结构")
        out = {}
        for k, v in vars_obj.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise RuntimeError(f"profile {profile} 存在非字符串变量")
            out[k] = v
        return out

    def env_profile_names(self) -> List[str]:
        res = self.runner.run(
            [self.cfg.agent_manager_bin, "env", "list", "--json"],
            timeout=self.cfg.cleanup_timeout,
        )
        if not res.ok:
            raise RuntimeError(f"agent-manager env list 失败 rc={res.rc}")
        data = json.loads(res.stdout)
        names = []
        if isinstance(data, list):
            for item in data:
                if isinstance(item, str):
                    names.append(item)
                elif isinstance(item, dict) and isinstance(item.get("name"), str):
                    names.append(item["name"])
        elif isinstance(data, dict):
            for item in data.get("profiles", data.get("envs", [])):
                if isinstance(item, str):
                    names.append(item)
                elif isinstance(item, dict) and isinstance(item.get("name"), str):
                    names.append(item["name"])
        return names

    def prepare_agy_trust_wrapper(self) -> Optional[dict]:
        """Create a session-only PATH wrapper for agy (agy mechanism only).

        The wrapper resolves the current workspace at invocation time and
        appends ``--model gemini-helium-low --effort low`` plus
        ``--settings '{"trustedWorkspaces":["<exact cwd>"]}'`` to the real agy
        invocation. It never writes production settings/profile and never
        trusts parent/unrelated directories.
        """
        if not getattr(self.adapter, "agy_workspace_trust_wrapper", False):
            return None
        if not self.work_root:
            raise RuntimeError("work_root 尚未初始化，无法创建 agy 临时信任 wrapper")
        real_agy = shutil.which("agy")
        if not real_agy:
            raise RuntimeError("PATH 中未找到真实 agy 可执行文件（shutil.which('agy') 为空），无法创建 session-only 信任 wrapper")
        real_agy = os.path.abspath(real_agy)
        wrapper_dir = os.path.join(self.work_root, "agy-wrapper")
        wrapper_path = os.path.join(wrapper_dir, "agy")
        os.makedirs(wrapper_dir, exist_ok=True)
        python = sys.executable
        script = (
            f"#!{python}\n"
            "import json\n"
            "import os\n"
            "import sys\n"
            f"REAL_AGY = {real_agy!r}\n"
            f"AGY_MODEL = {DEFAULT_AGY_MODEL!r}\n"
            f"AGY_EFFORT = {DEFAULT_AGY_EFFORT!r}\n"
            "workspace = os.path.realpath(os.getcwd())\n"
            "settings = json.dumps(\n"
            "    {'trustedWorkspaces': [workspace]},\n"
            "    ensure_ascii=False,\n"
            "    separators=(',', ':'),\n"
            ")\n"
            "os.execv(\n"
            "    REAL_AGY,\n"
            "    [REAL_AGY] + sys.argv[1:] + [\n"
            "        '--model', AGY_MODEL, '--effort', AGY_EFFORT,\n"
            "        '--settings', settings,\n"
            "    ],\n"
            ")\n"
        )
        with open(wrapper_path, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(wrapper_path, 0o755)
        self.agy_wrapper_info = {
            "enabled": True,
            "created": True,
            "wrapper_dir": wrapper_dir,
            "wrapper_path": wrapper_path,
            "real_agy": real_agy,
            "model": DEFAULT_AGY_MODEL,
            "effort": DEFAULT_AGY_EFFORT,
        }
        self.log(
            "agy: 已创建临时 session-only workspace 信任与模型 wrapper"
            f"（--model {DEFAULT_AGY_MODEL} --effort {DEFAULT_AGY_EFFORT}，"
            "精确当前目录 trustedWorkspaces，不改生产配置，保留弹窗检测）"
        )
        return dict(self.agy_wrapper_info)

    def create_debug_profile(self) -> None:
        existing = self.env_profile_names()
        if self.cfg.debug_profile in existing:
            raise RuntimeError(f"临时 debug profile 已存在，拒绝覆盖：{self.cfg.debug_profile}")
        base_vars = self.read_profile_vars(self.cfg.base_profile) if self.cfg.base_profile else {}
        new_vars = dict(base_vars)
        new_vars[self.cfg.debug_env] = self.cfg.debug_env_value
        if self.agy_wrapper_info and self.agy_wrapper_info.get("wrapper_dir"):
            original_path = new_vars.get("PATH")
            if original_path is None:
                original_path = os.environ.get("PATH", "")
            wrapper_dir = self.agy_wrapper_info["wrapper_dir"]
            new_vars["PATH"] = f"{wrapper_dir}:{original_path}" if original_path else wrapper_dir
        argv = [self.cfg.agent_manager_bin, "env", "set", self.cfg.debug_profile] + [
            f"{k}={v}" for k, v in sorted(new_vars.items())
        ]
        # Never log/profile values in argv/evidence.
        source_desc = (
            f"<{len(new_vars)} vars copied from {self.cfg.base_profile} (values redacted)>"
            if self.cfg.base_profile
            else f"<{len(new_vars)} vars created without base profile (values redacted)>"
        )
        display = [
            self.cfg.agent_manager_bin, "env", "set", self.cfg.debug_profile,
            source_desc,
        ]
        self.profile_attempted = True
        res = self.runner.run(argv, timeout=self.cfg.probe_timeout, log_argv=display)
        if not res.ok:
            raise RuntimeError(f"agent-manager env set 创建临时 profile 失败 rc={res.rc} timed_out={res.timed_out}")

    def snapshot_raw(self) -> Optional[dict]:
        res = self.runner.run(
            [self.cfg.agent_manager_bin, "snapshot", "--json"],
            timeout=self.cfg.probe_timeout,
        )
        if not res.ok:
            return None
        try:
            data = json.loads(res.stdout)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def snapshot_session(self, sid: str) -> Tuple[Optional[dict], Optional[str]]:
        snap = self.snapshot_raw()
        if snap is None:
            return None, "snapshot_failed"
        sess = self.adapter.parse_snapshot_session(snap, sid)
        if sess is None:
            return None, "session_missing_in_snapshot"
        return sess, None

    def find_session_by_name(self, name: str) -> Optional[str]:
        snap = self.snapshot_raw()
        if not snap:
            return None
        sessions = snap.get("sessions")
        if isinstance(sessions, list):
            for s in sessions:
                if isinstance(s, dict) and s.get("name") == name:
                    v = s.get("id")
                    if isinstance(v, str):
                        return v
        return None

    def spawn_session(self, tag: str, name: str, workspace: str) -> str:
        argv = [
            self.cfg.agent_manager_bin, "spawn",
            "--tool", self.cfg.agent_tool,
            "--env", self.cfg.debug_profile,
            "--group", self.cfg.group,
            "--directory", workspace,
            "--name", name,
            "--json",
        ]
        # Track the self-created session before spawning so interruption or a
        # failed/timeout spawn still gets resolved and cleaned up by name.
        record: Dict[str, Any] = {"sid": None, "name": name, "tag": tag}
        self.created_sessions.append(record)
        res = self.runner.run(argv, timeout=self.cfg.probe_timeout)
        if not res.ok:
            raise RuntimeError(f"agent-manager spawn 失败 rc={res.rc} timed_out={res.timed_out}")
        sid = extract_spawn_session_id(res.stdout)
        if not sid:
            sid = self.find_session_by_name(name)
        if not sid:
            raise RuntimeError("无法从 spawn 输出或快照解析 session id")
        record["sid"] = sid
        return sid

    def wait_footer(self, sid: str) -> Tuple[bool, str, Optional[dict]]:
        deadline = time.monotonic() + self.cfg.footer_timeout
        last_screen = ""
        while time.monotonic() < deadline:
            res = self.runner.run(
                [self.cfg.agent_manager_bin, "read", sid],
                timeout=self.cfg.probe_timeout,
            )
            if res.ok:
                last_screen = res.stdout
                # Detect blocking startup prompts before the footer check: a
                # trust dialog may already render the footer status line.
                blocker = self.adapter.detect_startup_blocker(last_screen)
                if blocker:
                    detected_ms = now_ms()
                    blocker = dict(blocker)
                    blocker.setdefault("detected_ms", detected_ms)
                    blocker.setdefault("detected_at", ms_to_iso(blocker["detected_ms"]))
                    blocker["during"] = "wait_footer"
                    err = f"{blocker.get('root_cause')}: {blocker.get('message')}"
                    return False, err, blocker
                if self.cfg.footer in last_screen:
                    return True, "", None
            time.sleep(min(0.5, max(0.05, deadline - time.monotonic())))
        return False, f"footer 未在 {self.cfg.footer_timeout}s 内出现: {sanitize_text(last_screen[-500:], 500)}", None

    def send_message(self, sid: str, text: str) -> CommandResult:
        argv = [self.cfg.agent_manager_bin, "send", sid, text, "--json"]
        if self.cfg.from_name:
            argv += ["--from", self.cfg.from_name]
        return self.runner.run(argv, timeout=self.cfg.send_timeout)

    def sample_session(self, sid: str, note: str = "") -> InboxSample:
        t_snap = now_ms()
        sess, snap_err = self.snapshot_session(sid)
        inbox_res = self.runner.run(
            [self.cfg.agent_manager_cli_bin, "inbox-count", sid, "--head", "--json"],
            timeout=self.cfg.probe_timeout,
        )
        pending = head_id = head_blocked = None
        inbox_err = None
        if not inbox_res.ok:
            inbox_err = f"rc={inbox_res.rc} timed_out={inbox_res.timed_out} error={inbox_res.error}"
        else:
            try:
                payload = json.loads(inbox_res.stdout)
                parsed = self.adapter.parse_inbox_payload(payload)
                pending = parsed["pending"]
                head_id = parsed["head_id"]
                head_blocked = parsed["head_blocked"]
            except Exception as exc:
                inbox_err = f"parse_error={type(exc).__name__}: {exc}"
        t_ms = now_ms()
        return InboxSample(
            t_ms=t_ms,
            status=(sess or {}).get("status") if sess else None,
            running=(sess or {}).get("running") if sess else None,
            archived=(sess or {}).get("archived") if sess else None,
            pending=pending,
            head_id=head_id,
            head_blocked=head_blocked,
            note=note,
            snapshot_error=snap_err,
            inbox_error=inbox_err,
        )

    # ---- evidence writing -------------------------------------------------

    def write_json(self, path: str, data: Any) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True, default=str)
            f.write("\n")

    def run_dir(self, tag: str) -> str:
        return os.path.join(self.report_dir, tag)

    def write_scenario_evidence(
        self,
        tag: str,
        report: dict,
        debug_events: Optional[List[DebugEvent]] = None,
        debug_raw: Optional[str] = None,
        samples: Optional[List[InboxSample]] = None,
        transcript: Optional[ParsedTranscript] = None,
        pane_snapshot: Optional[str] = None,
    ) -> None:
        d = self.run_dir(tag)
        os.makedirs(d, exist_ok=True)
        self.write_json(os.path.join(d, "report.json"), report)
        if debug_raw is not None:
            with open(os.path.join(d, "debug.log"), "w", encoding="utf-8") as f:
                f.write(sanitize_text(debug_raw, 200000))
        if debug_events is not None:
            self.write_json(os.path.join(d, "debug_events.json"), [e.to_dict() for e in debug_events])
        if samples is not None:
            self.write_json(os.path.join(d, "inbox_samples.json"), [s.to_dict() for s in samples])
        if transcript is not None:
            self.write_json(os.path.join(d, "transcript_summary.json"), transcript.to_summary())
        if pane_snapshot is not None:
            with open(os.path.join(d, "pane_snapshot.txt"), "w", encoding="utf-8") as f:
                f.write(sanitize_text(pane_snapshot))

    # ---- transcript export ------------------------------------------------

    def export_transcript(self, sid: str, workspace: str) -> Tuple[ParsedTranscript, dict]:
        return self.adapter.export_transcript(self, sid, workspace)

    def wait_turn_started(self, sid: str, workspace: str) -> Tuple[bool, int, Optional[str]]:
        """Wait until the transcript proves the long turn has actually started.

        Requires at least one completed task step (kind == "task" and completed
        / has a completion timestamp) via read-only transcript polling. Never
        sends any control command to the session.
        """
        deadline = time.monotonic() + self.cfg.turn_start_timeout
        last_error: Optional[str] = None
        steps_completed = 0
        while True:
            try:
                parsed, _meta = self.export_transcript(sid, workspace)
                steps_completed = sum(
                    1 for tc in parsed.tool_calls
                    if _task_step_completed_ms(tc) is not None
                )
                if steps_completed >= 1:
                    return True, steps_completed, None
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                msg = (
                    f"任务未在 {self.cfg.turn_start_timeout}s 内确认长轮次已开始"
                    "（transcript 无已完成任务步骤）"
                )
                if last_error:
                    msg += f"; last_error={last_error}"
                return False, steps_completed, msg
            time.sleep(min(0.5, max(0.05, remaining)))

    # ---- busy scenarios A/B -----------------------------------------------

    def make_error_report(self, tag: str, kind: str, errors: List[str], started_ms: int) -> dict:
        checks = {
            "setup_ok": False,
            "no_timeout": True,
            "message_send_ok": False,
            "cleanup_ok": False,
        }
        return _finalize_verdict({
            "tag": tag,
            "kind": kind,
            "core_criterion": CORE_ACCEPTANCE,
            "started_ms": started_ms,
            "started_at": ms_to_iso(started_ms),
            "checks": checks,
            "checks_detail": {},
            "errors": list(errors),
            "timeline": {},
        })

    def run_busy_scenario(self, kind: str, tag: str) -> dict:
        started_ms = now_ms()
        tag_dir = self.run_dir(tag)
        workspace = os.path.join(self.work_root or self.cfg.work_root_base, tag, "workspace")
        os.makedirs(workspace, exist_ok=True)
        sess_name = f"{self.cfg.name_prefix}-{tag.lower()}"
        if re.match(r"^(main|main-.*|hermes)$", sess_name, re.I):
            raise RuntimeError(f"拒绝使用受保护会话名: {sess_name}")
        debug_offset = file_size(self.cfg.debug_log) or 0
        samples: List[InboxSample] = []
        debug_raw = ""
        debug_events: List[DebugEvent] = []
        parsed_tx: Optional[ParsedTranscript] = None
        report: Optional[dict] = None
        sid: Optional[str] = None
        stop_event = threading.Event()
        sampler: Optional[threading.Thread] = None
        samples_lock = threading.Lock()
        errors: List[str] = []
        setup_errors: List[str] = []
        send_errors: List[str] = []
        timed_out = False
        finished_ms: Optional[int] = None
        pane_snapshot: Optional[str] = None
        structured_failure: Optional[dict] = None

        def add_sample(s: InboxSample) -> None:
            with samples_lock:
                samples.append(s)

        try:
            self.log(f"{tag}: spawn 隔离会话 {sess_name} (profile={self.cfg.debug_profile})")
            sid = self.spawn_session(tag, sess_name, workspace)
            ok_footer, footer_err, blocker = self.wait_footer(sid)
            if not ok_footer:
                if blocker:
                    structured_failure = dict(blocker)
                    structured_failure.update({
                        "session_id": sid,
                        "session_name": sess_name,
                        "workspace": workspace,
                    })
                    structured_failure.setdefault("detected_ms", now_ms())
                    structured_failure.setdefault("detected_at", ms_to_iso(structured_failure["detected_ms"]))
                    structured_failure.setdefault("pane_excerpt", sanitize_text(structured_failure.get("pane", ""), 1500))
                    pane_snapshot = structured_failure.get("pane") or ""
                    setup_errors.append(
                        f"root_cause={structured_failure.get('root_cause')}: {structured_failure.get('message')}"
                    )
                    raise StartupBlockedError(structured_failure)
                setup_errors.append(footer_err)
                raise RuntimeError("footer 等待失败")
            steps = self.cfg.task_steps
            if kind == "A":
                task_prompt = self.adapter.build_task_prompt(steps, self.cfg.done_marker)
                burst_msgs = [self.adapter.build_mid_message(i) for i in range(1, 4)]
                expected_markers = self.adapter.mid_markers(3)
                expected_pending = 3
                final_marker = self.cfg.done_marker
            else:
                task_prompt = self.adapter.build_task_prompt(steps, self.cfg.done_marker)
                burst_msgs = [self.adapter.build_stop_message()]
                expected_markers = [self.adapter.stop_message_marker()]
                expected_pending = 1
                final_marker = self.cfg.stop_marker
            task_res = self.send_message(sid, task_prompt)
            if not task_res.ok:
                send_errors.append(f"task_send_failed rc={task_res.rc} timed_out={task_res.timed_out}")
            deadline = time.monotonic() + self.cfg.task_start_timeout
            ready_sample: Optional[InboxSample] = None
            while time.monotonic() < deadline:
                s = self.sample_session(sid, note="wait_task")
                if s.status == "working" and s.pending == 0 and s.running is not False:
                    ready_sample = s
                    break
                time.sleep(min(0.25, max(0.05, deadline - time.monotonic())))
            if ready_sample is None:
                last = samples[-1].to_dict() if samples else None
                setup_errors.append(f"任务未在 {self.cfg.task_start_timeout}s 内进入 working 且 pending=0: {last}")
                raise RuntimeError("任务启动等待失败")
            turn_ok, turn_steps, turn_err = self.wait_turn_started(sid, workspace)
            if not turn_ok:
                setup_errors.append(turn_err or "长轮次开始等待失败")
                raise RuntimeError("长轮次开始等待失败")
            self.log(f"{tag}: 已确认长轮次开始（已完成任务步骤数={turn_steps}），随后发送 burst")
            pre = self.sample_session(sid, note="pre_burst")
            add_sample(pre)
            if pre.status != "working" or pre.pending != 0:
                setup_errors.append(f"burst 前基线异常: status={pre.status} pending={pre.pending}")
                raise RuntimeError("burst 前基线异常")

            def sampler_loop() -> None:
                while not stop_event.is_set():
                    try:
                        add_sample(self.sample_session(sid, note="poll"))
                    except Exception:
                        pass
                    stop_event.wait(self.cfg.sample_interval)

            sampler = threading.Thread(target=sampler_loop, name=f"{tag}-sampler", daemon=True)
            sampler.start()
            burst_start = now_ms()
            for idx, msg in enumerate(burst_msgs, 1):
                sres = self.send_message(sid, msg)
                if not sres.ok:
                    send_errors.append(f"burst_send_{idx}_failed rc={sres.rc} timed_out={sres.timed_out}")
            burst_end = now_ms()
            imm = self.sample_session(sid, note="immediate")
            add_sample(imm)

            deadline = time.monotonic() + self.cfg.run_timeout
            while time.monotonic() < deadline:
                sess, _ = self.snapshot_session(sid)
                status = (sess or {}).get("status")
                if self.adapter.is_terminal_status(status):
                    finished_ms = now_ms()
                    break
                time.sleep(0.4)
            if finished_ms is None:
                timed_out = True
                finished_ms = now_ms()
                errors.append(f"场景 {tag} 在 {self.cfg.run_timeout}s 内未 finished")
            time.sleep(0.2)
            stop_event.set()
            if sampler:
                sampler.join(timeout=2.0)
            add_sample(self.sample_session(sid, note="final"))

            debug_raw, debug_meta = read_file_since(self.cfg.debug_log, debug_offset)
            for line in debug_raw.splitlines():
                ev = self.adapter.parse_debug_line(line)
                if ev is not None:
                    debug_events.append(ev)

            try:
                parsed_tx, tx_meta = self.export_transcript(sid, workspace)
            except Exception as exc:
                errors.append(f"transcript export/parse failed: {type(exc).__name__}: {exc}")
                tx_meta = {}
                parsed_tx = ParsedTranscript()

            data = BusyRunData(
                tag=tag,
                kind=kind,
                started_ms=started_ms,
                burst_start_ms=burst_start,
                burst_end_ms=burst_end,
                expected_pending=expected_pending,
                expected_markers=expected_markers,
                total_steps=steps,
                final_marker=final_marker,
                debug_events=debug_events,
                inbox_samples=sorted(samples, key=lambda x: x.t_ms),
                transcript=parsed_tx,
                expected_debug_events=list(self.cfg.expected_debug_events),
                forbidden_debug_events=list(self.cfg.forbidden_debug_events),
                empty_event=self.cfg.empty_debug_event,
                timed_out=timed_out,
                finished_ms=finished_ms,
                send_errors=send_errors,
                setup_errors=setup_errors,
            )
            report = evaluate_busy_run(data, self.adapter)
            report["errors"].extend(errors)
            report["metadata"] = {
                "mechanism": self.adapter.mechanism_name,
                "profile": self.cfg.debug_profile,
                "workspace": workspace,
                "session_id": sid,
                "session_name": sess_name,
                "debug_log_meta": debug_meta,
                "transcript_meta": tx_meta,
                "burst_send_count": len(burst_msgs),
            }
            report = _finalize_verdict(report)
        except StartupBlockedError as exc:
            failure = dict(exc.blocker)
            failure.setdefault("session_id", sid)
            failure.setdefault("session_name", sess_name)
            failure.setdefault("workspace", workspace)
            failure.setdefault("detected_ms", now_ms())
            failure.setdefault("detected_at", ms_to_iso(failure["detected_ms"]))
            failure.setdefault("pane_excerpt", sanitize_text(failure.get("pane", ""), 1500))
            structured_failure = failure
            pane_snapshot = failure.get("pane") or pane_snapshot
            errors.append(f"{failure.get('root_cause')}: {exc}")
            if report is None:
                report = self.make_error_report(tag, kind, setup_errors + send_errors + errors, started_ms)
            else:
                report.setdefault("errors", []).extend(errors)
                report = _finalize_verdict(report)
            report.setdefault("metadata", {}).update({
                "mechanism": self.adapter.mechanism_name,
                "profile": self.cfg.debug_profile,
                "workspace": workspace,
                "session_id": sid,
                "session_name": sess_name,
            })
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            if report is None:
                report = self.make_error_report(tag, kind, setup_errors + send_errors + errors, started_ms)
            else:
                report.setdefault("errors", []).extend(errors)
                report = _finalize_verdict(report)
            report.setdefault("metadata", {}).update({
                "mechanism": self.adapter.mechanism_name,
                "profile": self.cfg.debug_profile,
                "workspace": workspace,
                "session_id": sid,
                "session_name": sess_name,
            })
        finally:
            if structured_failure is not None and report is not None:
                report["root_cause"] = structured_failure.get("root_cause")
                report["failure_type"] = structured_failure.get("type") or structured_failure.get("root_cause")
                report["failure"] = structured_failure
                for key in ("session_id", "session_name", "workspace", "profile", "mechanism"):
                    if key == "profile":
                        report.setdefault("metadata", {}).setdefault("profile", self.cfg.debug_profile)
                    elif key == "mechanism":
                        report.setdefault("metadata", {}).setdefault("mechanism", self.adapter.mechanism_name)
                    elif structured_failure.get(key) is not None:
                        report.setdefault("metadata", {}).setdefault(key, structured_failure.get(key))
                report = _finalize_verdict(report)
            stop_event.set()
            if sampler and sampler.is_alive():
                sampler.join(timeout=1.0)
            try:
                debug_raw, debug_meta = read_file_since(self.cfg.debug_log, debug_offset)
                if debug_events == [] and debug_raw:
                    for line in debug_raw.splitlines():
                        ev = self.adapter.parse_debug_line(line)
                        if ev is not None:
                            debug_events.append(ev)
                report = report or self.make_error_report(tag, kind, setup_errors + send_errors + errors, started_ms)
                if parsed_tx is not None:
                    self.write_scenario_evidence(tag, report, debug_events, debug_raw, sorted(samples, key=lambda x: x.t_ms), parsed_tx, pane_snapshot)
                else:
                    self.write_scenario_evidence(tag, report, debug_events, debug_raw, sorted(samples, key=lambda x: x.t_ms), None, pane_snapshot)
            except Exception:
                traceback.print_exc()
        return report

    # ---- scenario C -------------------------------------------------------

    def run_scenario_c(self) -> dict:
        if self.adapter.c_mode == "hook-command":
            return self.run_scenario_c_hook()
        started_ms = now_ms()
        tag = "C"
        tag_dir = self.run_dir(tag)
        errors: List[str] = []
        cwork = os.path.join(self.work_root or self.cfg.work_root_base, "C", "workspace")
        os.makedirs(cwork, exist_ok=True)
        report: dict = {
            "tag": tag,
            "kind": "C",
            "core_criterion": CORE_ACCEPTANCE,
            "started_ms": started_ms,
            "started_at": ms_to_iso(started_ms),
            "checks": {
                "probe_rc_zero": False,
                "probe_expected_output": False,
                "plugin_loaded_logged": False,
                "no_plugin_error_logged": False,
                "fake_cli_not_called": False,
                "no_debug_log_written": False,
                "no_leftover_standalone_process": False,
                "no_timeout": False,
                "cleanup_ok": False,
            },
            "checks_detail": {},
            "errors": errors,
            "metadata": {"mechanism": self.adapter.mechanism_name, "workspace": cwork},
        }
        fake_cli = os.path.join(cwork, "fake-am-cli.sh")
        marker = os.path.join(cwork, "fake_cli_called.marker")
        debug_size_before = file_size(self.cfg.debug_log)
        debug_existed_before = os.path.exists(self.cfg.debug_log)
        plugin_log_offset = file_size(self.cfg.plugin_log) or 0
        probe_rc = None
        probe_timed_out = False
        probe_stdout = ""
        probe_stderr = ""
        plugin_log_new = ""
        try:
            self.log("C: 构建非 AM 零侵入 standalone 探针")
            os.makedirs(cwork, exist_ok=True)
            with open(fake_cli, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
                f.write(f"printf 'called %s\\n' \"$*\" >> {shlex.quote(marker)}\n")
                f.write("exit 1\n")
            os.chmod(fake_cli, 0o700)
            base_vars = self.read_profile_vars(self.cfg.base_profile) if self.cfg.base_profile else {}
            env = os.environ.copy()
            for key in (
                "AGENT_MANAGER_SESSION_ID",
                "AGENT_MANAGER_CLI_CALLER_ID",
            ):
                env.pop(key, None)
            env.update(base_vars)
            env[self.cfg.debug_env] = self.cfg.debug_env_value
            env["OPENCODE_AM_INBOX_CLI"] = fake_cli
            env.pop("AGENT_MANAGER_SESSION_ID", None)
            env.pop("AGENT_MANAGER_CLI_CALLER_ID", None)
            prompt = self.adapter.build_c_probe_prompt()
            res = self.runner.run(
                [self.cfg.opencode_bin, "run", "--standalone", "--format", "default", prompt],
                cwd=cwork,
                env=env,
                timeout=self.cfg.c_timeout,
            )
            probe_rc = res.rc
            probe_timed_out = res.timed_out
            probe_stdout = res.stdout
            probe_stderr = res.stderr
            plugin_log_new, _ = read_file_since(self.cfg.plugin_log, plugin_log_offset)
            marker_exists = os.path.exists(marker) and (file_size(marker) or 0) > 0
            marker_content = ""
            if os.path.exists(marker):
                try:
                    with open(marker, "r", encoding="utf-8", errors="replace") as mf:
                        marker_content = mf.read()[:300]
                except Exception:
                    pass
            debug_size_after = file_size(self.cfg.debug_log)
            debug_unchanged = (
                (not debug_existed_before and debug_size_after is None)
                or (debug_existed_before and debug_size_after == debug_size_before)
            )
            plugin_marker = self.adapter.plugin_id or self.cfg.plugin_id
            plugin_lines = [
                line for line in plugin_log_new.splitlines()
                if "plugin" in line.lower() and plugin_marker in line
            ]
            plugin_loaded = bool(plugin_lines)
            plugin_error_lines = [
                line for line in plugin_log_new.splitlines()
                if plugin_marker in line and re.search(r"\b(ERROR|FATAL|TRACE)\b|error|failed|exception", line, re.I)
                and "loading plugin" not in line.lower()
            ]
            stderr_error = bool(re.search(r"\b(ERROR|FATAL)\b|Error:", probe_stderr or ""))
            reap = reap_processes_under(cwork)
            leftover = bool(reap.get("remaining"))
            expected_token = self.adapter.c_expected_token()
            checks = report["checks"]
            checks["probe_rc_zero"] = probe_rc == 0 and not probe_timed_out
            checks["probe_expected_output"] = expected_token in (probe_stdout or "")
            checks["plugin_loaded_logged"] = plugin_loaded
            checks["no_plugin_error_logged"] = not plugin_error_lines and not stderr_error
            checks["fake_cli_not_called"] = not marker_exists
            checks["no_debug_log_written"] = debug_unchanged
            checks["no_leftover_standalone_process"] = not leftover
            checks["no_timeout"] = not probe_timed_out
            report["checks_detail"] = {
                "probe": {
                    "rc": probe_rc,
                    "timed_out": probe_timed_out,
                    "stdout": sanitize_text(probe_stdout, 1000),
                    "stderr": sanitize_text(probe_stderr, 1000),
                },
                "env_keys_removed": ["AGENT_MANAGER_SESSION_ID", "AGENT_MANAGER_CLI_CALLER_ID"],
                "debug_log_existed_before": debug_existed_before,
                "debug_log_size_before": debug_size_before,
                "debug_log_size_after": debug_size_after,
                "marker_exists": marker_exists,
                "marker_content": sanitize_text(marker_content, 300),
                "plugin_log_lines": [sanitize_text(l, 500) for l in plugin_lines[-10:]],
                "plugin_error_lines": [sanitize_text(l, 300) for l in plugin_error_lines[-10:]],
                "leftover_processes": reap.get("found", []),
                "reaped_pids": reap.get("terminated_pids", []),
            }
            report["metadata"].update({
                "fake_cli": fake_cli,
                "marker": marker,
                "probe_cmd": [self.cfg.opencode_bin, "run", "--standalone", "--format", "default", "<minimal prompt>"],
            })
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            report["checks"]["no_timeout"] = not probe_timed_out
        report = _finalize_verdict(report)
        self.write_scenario_evidence(tag, report, None, None, None, None)
        return report

    def run_scenario_c_hook(self) -> dict:
        started_ms = now_ms()
        tag = "C"
        errors: List[str] = []
        cwork = os.path.join(self.work_root or self.cfg.work_root_base, "C", "workspace")
        os.makedirs(cwork, exist_ok=True)
        report: dict = {
            "tag": tag,
            "kind": "C",
            "core_criterion": CORE_ACCEPTANCE,
            "started_ms": started_ms,
            "started_at": ms_to_iso(started_ms),
            "checks": {
                "probe_rc_zero": False,
                "probe_expected_output": False,
                "hook_installed_verified": False,
                "no_plugin_error_logged": False,
                "fake_cli_not_called": False,
                "no_debug_log_written": False,
                "no_leftover_standalone_process": False,
                "no_timeout": False,
                "cleanup_ok": False,
            },
            "checks_detail": {},
            "errors": errors,
            "metadata": {
                "mechanism": self.adapter.mechanism_name,
                "workspace": cwork,
                "c_mode": self.adapter.c_mode,
            },
        }
        fake_cli = os.path.join(cwork, "fake-am-cli.sh")
        marker = os.path.join(cwork, "fake_cli_called.marker")
        debug_size_before = file_size(self.cfg.debug_log)
        debug_existed_before = os.path.exists(self.cfg.debug_log)
        try:
            self.log("C: 构建非 AM 零侵入 hook 探针（不启动 Codex/agy 会话）")
            os.makedirs(cwork, exist_ok=True)
            with open(fake_cli, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n")
                f.write(f"printf 'called %s\\n' \"$*\" >> {shlex.quote(marker)}\n")
                f.write("exit 1\n")
            os.chmod(fake_cli, 0o700)
            base_vars = self.read_profile_vars(self.cfg.base_profile) if self.cfg.base_profile else {}
            base_env = os.environ.copy()
            for key in ("AGENT_MANAGER_SESSION_ID", "AGENT_MANAGER_CLI_CALLER_ID", "AM_SESSION_ID"):
                base_env.pop(key, None)
            base_env.update(base_vars)
            base_env[self.cfg.debug_env] = self.cfg.debug_env_value
            for key in ("AGENT_MANAGER_SESSION_ID", "AGENT_MANAGER_CLI_CALLER_ID", "AM_SESSION_ID"):
                base_env.pop(key, None)
            probes, verification = self.adapter.build_c_hook_probes(self.cfg, cwork, fake_cli)
            results: List[dict] = []
            if probes:
                for probe in probes:
                    env = base_env.copy()
                    env.update(probe.get("env_extra") or {})
                    res = self.runner.run(
                        probe["argv"],
                        cwd=cwork,
                        env=env,
                        timeout=self.cfg.c_timeout,
                        stdin_text=probe.get("stdin", ""),
                    )
                    results.append({
                        "name": probe.get("name"),
                        "rc": res.rc,
                        "timed_out": res.timed_out,
                        "stdout": res.stdout or "",
                        "stderr": res.stderr or "",
                    })
            marker_exists = os.path.exists(marker) and (file_size(marker) or 0) > 0
            marker_content = ""
            if os.path.exists(marker):
                try:
                    with open(marker, "r", encoding="utf-8", errors="replace") as mf:
                        marker_content = mf.read()[:300]
                except Exception:
                    pass
            debug_size_after = file_size(self.cfg.debug_log)
            debug_unchanged = (
                (not debug_existed_before and debug_size_after is None)
                or (debug_existed_before and debug_size_after == debug_size_before)
            )
            reap = reap_processes_under(cwork)
            leftover = bool(reap.get("remaining"))
            checks = report["checks"]
            checks["probe_rc_zero"] = bool(results) and all(r["rc"] == 0 and not r["timed_out"] for r in results)
            checks["probe_expected_output"] = bool(results) and all((r["stdout"] or "").strip() == "" for r in results)
            checks["hook_installed_verified"] = bool(verification.get("verified"))
            checks["no_plugin_error_logged"] = bool(results) and all(
                not re.search(r"\b(ERROR|FATAL)\b|Error:", r["stderr"] or "") for r in results
            )
            checks["fake_cli_not_called"] = not marker_exists
            checks["no_debug_log_written"] = debug_unchanged
            checks["no_leftover_standalone_process"] = not leftover
            checks["no_timeout"] = bool(results) and not any(r["timed_out"] for r in results)
            report["checks_detail"] = {
                "hook_verification": verification,
                "probes": [
                    {
                        "name": r["name"],
                        "rc": r["rc"],
                        "timed_out": r["timed_out"],
                        "stdout": sanitize_text(r["stdout"], 1000),
                        "stderr": sanitize_text(r["stderr"], 1000),
                    }
                    for r in results
                ],
                "env_keys_removed": ["AGENT_MANAGER_SESSION_ID", "AGENT_MANAGER_CLI_CALLER_ID", "AM_SESSION_ID"],
                "debug_log_existed_before": debug_existed_before,
                "debug_log_size_before": debug_size_before,
                "debug_log_size_after": debug_size_after,
                "marker_exists": marker_exists,
                "marker_content": sanitize_text(marker_content, 300),
                "leftover_processes": reap.get("found", []),
                "reaped_pids": reap.get("terminated_pids", []),
            }
            report["metadata"].update({
                "fake_cli": fake_cli,
                "marker": marker,
                "probe_names": [p.get("name") for p in probes],
            })
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            report["checks"]["no_timeout"] = False
        report = _finalize_verdict(report)
        self.write_scenario_evidence(tag, report, None, None, None, None)
        return report

    # ---- cleanup ----------------------------------------------------------

    def cleanup_all(self) -> dict:
        cleanup: Dict[str, Any] = {
            "sessions": [],
            "profile": {},
            "debug_log": {},
            "work_root": {},
            "agy_wrapper": {},
            "ok": True,
        }
        wrapper_info = dict(self.agy_wrapper_info) if self.agy_wrapper_info else {}
        if wrapper_info:
            wrapper_info["exists_before_cleanup"] = os.path.exists(wrapper_info.get("wrapper_path", ""))
        # 1) Sessions: Archive -> readback archived=true -> Kill -> readback running=false
        for rec in list(self.created_sessions):
            sid = rec.get("sid")
            entry: Dict[str, Any] = {"sid": sid, "name": rec.get("name"), "tag": rec.get("tag")}
            try:
                if not sid:
                    # Spawn may have succeeded without a parsed sid; resolve the
                    # self-created session by its unique name so it is cleaned.
                    try:
                        snap = self.snapshot_raw()
                    except Exception as exc:
                        entry["resolve_error"] = f"{type(exc).__name__}: {exc}"
                        snap = None
                    if snap is None:
                        entry["ok"] = False
                        entry["error"] = "snapshot_failed_for_cleanup_resolution"
                        cleanup["sessions"].append(entry)
                        cleanup["ok"] = False
                        continue
                    sessions = snap.get("sessions")
                    if isinstance(sessions, dict):
                        sessions = list(sessions.values())
                    if isinstance(sessions, list):
                        for s in sessions:
                            if isinstance(s, dict) and s.get("name") == rec.get("name"):
                                cand = s.get("id")
                                if isinstance(cand, str) and cand:
                                    sid = cand
                                    break
                    if sid:
                        rec["sid"] = sid
                        entry["sid"] = sid
                        entry["sid_resolved_from_snapshot"] = True
                    else:
                        entry["ok"] = True
                        entry["note"] = "self_created_session_not_present_in_snapshot"
                        cleanup["sessions"].append(entry)
                        continue
                if not sid:
                    entry["ok"] = False
                    entry["error"] = "session_not_found_for_cleanup"
                    cleanup["sessions"].append(entry)
                    cleanup["ok"] = False
                    continue
                arc = self.runner.run(
                    [self.cfg.agent_manager_bin, "archive", sid, "--json"],
                    timeout=self.cfg.cleanup_timeout,
                )
                entry["archive_rc"] = arc.rc
                entry["archive_timed_out"] = arc.timed_out
                sess1, err1 = self.snapshot_session(sid)
                archived_confirmed = bool(sess1 and sess1.get("archived") is True)
                entry["archive_readback"] = {
                    "status": (sess1 or {}).get("status") if sess1 else None,
                    "running": (sess1 or {}).get("running") if sess1 else None,
                    "archived": (sess1 or {}).get("archived") if sess1 else None,
                    "error": err1,
                }
                entry["archived_confirmed"] = archived_confirmed
                entry["kill_rc"] = None
                entry["kill_timed_out"] = False
                entry["kill_readback"] = None
                running_false_confirmed = False
                if archived_confirmed:
                    kill = self.runner.run(
                        [self.cfg.agent_manager_bin, "kill", sid, "--json"],
                        timeout=self.cfg.cleanup_timeout,
                    )
                    entry["kill_rc"] = kill.rc
                    entry["kill_timed_out"] = kill.timed_out
                    sess2, err2 = self.snapshot_session(sid)
                    running_false_confirmed = bool(sess2 and sess2.get("running") is False)
                    entry["kill_readback"] = {
                        "status": (sess2 or {}).get("status") if sess2 else None,
                        "running": (sess2 or {}).get("running") if sess2 else None,
                        "archived": (sess2 or {}).get("archived") if sess2 else None,
                        "error": err2,
                    }
                entry["running_false_confirmed"] = running_false_confirmed
                entry["ok"] = bool(archived_confirmed and entry["kill_rc"] == 0 and running_false_confirmed)
                cleanup["sessions"].append(entry)
                if not entry["ok"]:
                    cleanup["ok"] = False
            except Exception as exc:
                entry["ok"] = False
                entry["error"] = f"cleanup_exception: {type(exc).__name__}: {exc}"
                cleanup["sessions"].append(entry)
                cleanup["ok"] = False

        # 2) Temporary debug profile removal + readback.
        profile_info: Dict[str, Any] = {"name": self.cfg.debug_profile, "attempted": self.profile_attempted}
        if self.profile_attempted:
            try:
                rm = self.runner.run(
                    [self.cfg.agent_manager_bin, "env", "rm", self.cfg.debug_profile, "--json"],
                    timeout=self.cfg.cleanup_timeout,
                )
                profile_info["rm_rc"] = rm.rc
                profile_info["rm_timed_out"] = rm.timed_out
                try:
                    names = self.env_profile_names()
                    profile_info["present_after"] = self.cfg.debug_profile in names
                except Exception as exc:
                    profile_info["present_after"] = None
                    profile_info["readback_error"] = f"{type(exc).__name__}: {exc}"
                if rm.rc != 0 or profile_info.get("present_after") is not False:
                    cleanup["ok"] = False
            except Exception as exc:
                profile_info["error"] = f"cleanup_exception: {type(exc).__name__}: {exc}"
                cleanup["ok"] = False
        else:
            profile_info["skipped"] = True
        cleanup["profile"] = profile_info

        # 3) Debug log: remove only if this run created it (absent before).
        log_info: Dict[str, Any] = {
            "path": self.cfg.debug_log,
            "existed_before": self.debug_log_existed_before,
            "size_before": self.debug_log_size_before,
        }
        if self.debug_log_existed_before:
            log_info["preserved_preexisting"] = True
            log_info["exists_after"] = os.path.exists(self.cfg.debug_log)
        else:
            try:
                if os.path.exists(self.cfg.debug_log):
                    os.unlink(self.cfg.debug_log)
                log_info["removed"] = not os.path.exists(self.cfg.debug_log)
                log_info["exists_after"] = os.path.exists(self.cfg.debug_log)
            except Exception as exc:
                log_info["error"] = f"{type(exc).__name__}: {exc}"
                log_info["exists_after"] = os.path.exists(self.cfg.debug_log)
            if log_info.get("removed") is not True:
                cleanup["ok"] = False
        cleanup["debug_log"] = log_info

        # 4) Work root processes + temp dirs cleanup.
        wr_info: Dict[str, Any] = {"path": self.work_root}
        if self.work_root and os.path.exists(self.work_root):
            wr_info["reap"] = reap_processes_under(self.work_root)
            if wr_info["reap"].get("remaining"):
                cleanup["ok"] = False
            try:
                shutil.rmtree(self.work_root)
                wr_info["removed"] = not os.path.exists(self.work_root)
            except Exception as exc:
                wr_info["error"] = f"{type(exc).__name__}: {exc}"
                wr_info["removed"] = False
            if not wr_info.get("removed"):
                cleanup["ok"] = False
        else:
            wr_info["skipped"] = True
        cleanup["work_root"] = wr_info
        if wrapper_info:
            wrapper_path = wrapper_info.get("wrapper_path", "")
            wrapper_info["exists_after"] = bool(wrapper_path) and os.path.exists(wrapper_path)
            wrapper_info["removed"] = not wrapper_info["exists_after"]
            if not wrapper_info["removed"]:
                cleanup["ok"] = False
        else:
            wrapper_info = {
                "enabled": bool(getattr(self.adapter, "agy_workspace_trust_wrapper", False)),
                "created": False,
            }
        cleanup["agy_wrapper"] = wrapper_info
        return cleanup

    # ---- main orchestration -----------------------------------------------

    def finalize_reports(self, reports: List[dict], cleanup: dict) -> None:
        session_by_tag = {s["tag"]: s for s in cleanup.get("sessions", [])}
        for report in reports:
            tag = report.get("tag")
            if tag == "C":
                # Scenario C has no managed session; cleanup ok depends on profile/log/work-root already verified
                # plus probe temp cleanup (work root removal is global).
                c_cleanup_ok = bool(cleanup.get("ok"))
                report.setdefault("checks", {})["cleanup_ok"] = c_cleanup_ok
            elif tag in session_by_tag:
                report.setdefault("checks", {})["cleanup_ok"] = bool(session_by_tag[tag].get("ok"))
            else:
                report.setdefault("checks", {})["cleanup_ok"] = False
            if not report["checks"].get("cleanup_ok"):
                report.setdefault("errors", []).append("cleanup_failed")
            _finalize_verdict(report)
            self.write_json(os.path.join(self.run_dir(tag), "report.json"), report)

    def write_summary(
        self,
        reports: List[dict],
        cleanup: dict,
        statuses: List[str],
        abort_info: Optional[dict] = None,
    ) -> str:
        abort_info = abort_info or {
            "aborted": False,
            "after": None,
            "reason": None,
            "message": "",
            "skipped_scenarios": [],
        }
        cleanup_ok = cleanup.get("ok") is True
        overall_pass = bool(reports) and all(r.get("verdict") == "PASS" for r in reports) and cleanup_ok
        # agy 临时 wrapper 仅清理于隔离 work_root；生产 settings.json/profile 从不写入。
        # 信任弹窗检测保持在 wait_footer/detect_startup_blocker 中，预信任失效时仍 fail-fast。
        trust_prompt_failures = [
            r for r in reports if r.get("root_cause") == "agy_workspace_trust_prompt"
        ]
        manual_action = None
        if trust_prompt_failures:
            manual_action = (
                "检测到 agy workspace 信任弹窗：工具未自动确认、未发送按键/Enter、未绕过信任；"
                "请用户手动处理 workspace 信任后重跑 strict_e2e（工具已自动执行本次自建会话、"
                "临时 debug profile、自建日志与临时目录清理；若清理失败见 cleanup 字段）。"
            )
        root_causes = sorted({
            str(r.get("root_cause")) for r in reports if r.get("root_cause")
        })
        summary = {
            "core_criterion": CORE_ACCEPTANCE,
            "verdict": "PASS" if overall_pass else "FAIL",
            "mechanism": self.adapter.mechanism_name,
            "base_profile": self.cfg.base_profile,
            "debug_profile": self.cfg.debug_profile,
            "task_steps": self.cfg.task_steps,
            "a_repeat": self.cfg.a_repeat,
            "scenarios": statuses,
            "cleanup_ok": cleanup_ok,
            "aborted": bool(abort_info.get("aborted")),
            "abort": abort_info,
            "root_causes": root_causes,
            "manual_action_required": manual_action,
            "reports": [
                {
                    "tag": r.get("tag"),
                    "kind": r.get("kind"),
                    "verdict": r.get("verdict"),
                    "root_cause": r.get("root_cause"),
                    "failure_type": r.get("failure_type"),
                    "failure": r.get("failure"),
                    "failed_checks": r.get("failed_checks", []),
                    "errors": r.get("errors", []),
                    "timeline": r.get("timeline"),
                    "burst_window": r.get("burst_window"),
                    "checks": r.get("checks"),
                    "checks_detail": r.get("checks_detail"),
                    "metadata": r.get("metadata"),
                }
                for r in reports
            ],
            "cleanup": cleanup,
            "log": [sanitize_text(x, 800) for x in self.run_log[-200:]],
            "evidence_dir": self.report_dir,
        }
        os.makedirs(self.report_dir, exist_ok=True)
        self.write_json(os.path.join(self.report_dir, "summary.json"), summary)
        lines = []
        lines.append("# Strict Agent Messaging E2E Report")
        lines.append("")
        lines.append(f"- 总体结论：**{summary['verdict']}**")
        lines.append(f"- 核心验收判据：{CORE_ACCEPTANCE}")
        lines.append(f"- 机制：`{self.adapter.mechanism_name}`；base profile：`{self.cfg.base_profile}`；临时 debug profile：`{self.cfg.debug_profile}`")
        lines.append(f"- 任务步数：{self.cfg.task_steps}；A 复跑次数：{self.cfg.a_repeat}")
        lines.append(f"- cleanup_ok：**{cleanup_ok}**")
        if abort_info.get("aborted"):
            lines.append(
                f"- 中止后续场景（fail-fast）：after=`{abort_info.get('after')}` "
                f"reason=`{abort_info.get('reason')}` skipped=`{abort_info.get('skipped_scenarios', [])}`"
            )
        lines.append("")
        lines.append("## 场景逐次结论")
        for r in reports:
            lines.append(
                f"### {r.get('tag')} · **{r.get('verdict')}**\n"
                f"- failed_checks: `{r.get('failed_checks', [])}`\n"
                f"- errors: `{r.get('errors', [])}`\n"
                f"- core: {r.get('core_criterion', CORE_ACCEPTANCE)}\n"
                f"- timeline: `{json.dumps(r.get('timeline') or {}, ensure_ascii=False)}`"
            )
            if r.get("root_cause"):
                lines.append(f"- root_cause: `{r.get('root_cause')}`；failure_type: `{r.get('failure_type')}`")
            if isinstance(r.get("failure"), dict):
                failure = r["failure"]
                lines.append(
                    f"- failure: session_id=`{failure.get('session_id')}` session_name=`{failure.get('session_name')}` "
                    f"workspace=`{failure.get('workspace')}` options=`{failure.get('options')}` "
                    f"detected_at=`{failure.get('detected_at')}`"
                )
                excerpt = failure.get("pane_excerpt") or failure.get("pane") or ""
                if excerpt:
                    lines.append(f"- pane_excerpt: `{str(excerpt).replace('`', '')[:500]}`")
            if r.get("checks_detail", {}).get("final_text_excerpt"):
                lines.append(f"- final_text: `{r['checks_detail']['final_text_excerpt'].replace('`', '')[:300]}`")
            lines.append("")
        if manual_action:
            lines.append("## 需要用户处理")
            lines.append(f"- {manual_action}")
            lines.append("")
        lines.append("## 清理")
        lines.append(f"- cleanup_ok：{cleanup_ok}")
        lines.append("```json")
        lines.append(json.dumps(cleanup, ensure_ascii=False, indent=2, default=str))
        lines.append("```")
        lines.append("")
        for tag, status in zip([r.get("tag") for r in reports], statuses):
            lines.append(f"- {tag}: {status}")
        for skipped in abort_info.get("skipped_scenarios") or []:
            lines.append(f"- {skipped}: SKIPPED（fail-fast 中止，未执行）")
        text = "\n".join(lines) + "\n"
        with open(os.path.join(self.report_dir, "report.md"), "w", encoding="utf-8") as f:
            f.write(text)
        return text

    def planned_scenarios(self) -> List[Tuple[str, str]]:
        planned: List[Tuple[str, str]] = []
        for sc in self.cfg.scenarios:
            if sc == "A":
                for i in range(1, self.cfg.a_repeat + 1):
                    planned.append(("A", f"A{i}"))
            elif sc in ("B", "C"):
                planned.append((sc, sc))
        return planned

    def run(self) -> int:
        cfg = self.cfg
        os.makedirs(cfg.output_dir, exist_ok=True)
        work_base = os.path.expanduser(cfg.work_root_base)
        os.makedirs(work_base, exist_ok=True)
        self.work_root = os.path.join(work_base, f"agent-message-e2e-work-{cfg.run_id}")
        os.makedirs(self.work_root, exist_ok=True)
        reports: List[dict] = []
        statuses: List[str] = []
        cleanup: dict = {"ok": False}
        planned = self.planned_scenarios()
        abort_info: Dict[str, Any] = {
            "aborted": False,
            "after": None,
            "reason": None,
            "message": "",
            "skipped_scenarios": [],
        }
        try:
            try:
                self.prepare_agy_trust_wrapper()
                self.create_debug_profile()
            except Exception as exc:
                msg = f"初始化临时 debug profile/隔离环境失败：{type(exc).__name__}: {exc}"
                self.log(msg)
                reports = [self.make_error_report("SETUP", "setup", [msg], now_ms())]
                statuses = ["SETUP: FAIL"]
                abort_info = {
                    "aborted": True,
                    "after": "SETUP",
                    "reason": "setup_failed",
                    "message": msg,
                    "skipped_scenarios": [tag for _, tag in planned],
                }
            if not reports:
                for idx, (kind, tag) in enumerate(planned):
                    self.log(f"开始场景 {tag}" if kind in ("A", "B") else "开始场景 C")
                    r = self.run_scenario_c() if kind == "C" else self.run_busy_scenario(kind, tag)
                    reports.append(r)
                    pre_passed, pre_failed = _pre_cleanup_failure_summary(r)
                    self.log(f"场景 {tag} 结论：{'PASS' if pre_passed else 'FAIL'} failed={pre_failed}")
                    if not pre_passed:
                        skipped = [t for _, t in planned[idx + 1 :]]
                        reason = r.get("root_cause") or (pre_failed[0] if pre_failed else "scenario_failed")
                        abort_info = {
                            "aborted": True,
                            "after": tag,
                            "reason": reason,
                            "message": f"场景 {tag} 未 PASS（{reason}），fail-fast 中止后续场景",
                            "skipped_scenarios": skipped,
                        }
                        self.log(f"fail-fast：{abort_info['message']}；未执行={skipped}")
                        break
        finally:
            self.log("执行清理：Archive→回读 archived=true→Kill→回读 running=false；临时 profile/日志/目录")
            try:
                cleanup = self.cleanup_all()
            except Exception as exc:
                cleanup = {
                    "sessions": [],
                    "profile": {},
                    "debug_log": {},
                    "work_root": {},
                    "ok": False,
                    "error": f"cleanup_exception: {type(exc).__name__}: {exc}",
                }
                self.log(f"清理异常：{type(exc).__name__}: {exc}")
            try:
                self.finalize_reports(reports, cleanup)
                statuses = [f"{r.get('tag')}: {r.get('verdict')}" for r in reports]
                self.write_summary(reports, cleanup, statuses, abort_info)
            except Exception as exc:
                self.log(f"写入报告失败：{type(exc).__name__}: {exc}")
        overall = (
            bool(reports)
            and all(r.get("verdict") == "PASS" for r in reports)
            and cleanup.get("ok") is True
        )
        print("")
        print(f"总体结论：{'PASS' if overall else 'FAIL'}")
        print(f"核心验收判据：{CORE_ACCEPTANCE}")
        for r in reports:
            print(f"- {r.get('tag')}: {r.get('verdict')} failed_checks={r.get('failed_checks', [])}")
        if abort_info.get("aborted"):
            print(f"中止：after={abort_info.get('after')} reason={abort_info.get('reason')} skipped={abort_info.get('skipped_scenarios')}")
        print(f"清理：{'PASS' if cleanup.get('ok') else 'FAIL'} sessions={len(cleanup.get('sessions', []))}")
        print(f"证据目录：{cfg.output_dir}")
        return 0 if overall else 1


# ---------------------------------------------------------------------------
# Dry run / self-test
# ---------------------------------------------------------------------------


def print_dry_run(cfg: Config, adapter: Adapter) -> int:
    print("[dry-run] 未调用任何外部命令，未创建/修改任何文件")
    print(
        f"mechanism={adapter.mechanism_name} adapter={adapter.__class__.__name__} agent_tool={cfg.agent_tool} "
        f"base_profile={cfg.base_profile or '<none>'} debug_profile={cfg.debug_profile}"
    )
    print(f"scenarios={','.join(cfg.scenarios)} a_repeat={cfg.a_repeat} task_steps={cfg.task_steps} sample_interval={cfg.sample_interval}s")
    print(
        f"debug_env={cfg.debug_env}={cfg.debug_env_value} debug_log={cfg.debug_log} plugin_id={adapter.plugin_id} "
        f"c_mode={adapter.c_mode} terminal_statuses={','.join(adapter.terminal_statuses)}"
    )
    print(f"expected_debug_events={','.join(cfg.expected_debug_events)} forbidden={','.join(cfg.forbidden_debug_events)} empty_event={cfg.empty_debug_event}")
    print(
        f"footer={cfg.footer!r} task_start_timeout={cfg.task_start_timeout}s "
        f"turn_start_timeout={cfg.turn_start_timeout}s"
    )
    if adapter.c_mode == "hook-command":
        print(f"codex_home={cfg.codex_home} agy_root={cfg.agy_root} hook_script={cfg.hook_script or '<discover>'} hook_config={cfg.hook_config or '<discover>'}")
    if getattr(adapter, "agy_workspace_trust_wrapper", False):
        print(
            "agy_workspace_trust_wrapper=session-only（work_root 下临时 agy PATH wrapper：调用真实 agy 追加 "
            f"--model {DEFAULT_AGY_MODEL} --effort {DEFAULT_AGY_EFFORT} 与 "
            "--settings '{\"trustedWorkspaces\":[\"<当前测试会话精确 cwd>\"]}'；不改生产 settings.json/profile，"
            "动态按各场景 cwd 取值；保留信任弹窗检测 fail-fast）"
        )
    else:
        print("agy_workspace_trust_wrapper=disabled（仅 agy-am-inbox 启用，不改 PATH）")
    print(f"output_dir={cfg.output_dir} work_root_base={cfg.work_root_base}")
    print(f"core_criterion={CORE_ACCEPTANCE}")
    print("计划：")
    profile_suffix = " + 临时 agy wrapper PATH" if getattr(adapter, "agy_workspace_trust_wrapper", False) else ""
    if cfg.base_profile:
        profile_line = f"  1) agent-manager env show {cfg.base_profile} --json 程序化复制 vars（不打印值）→ env set {cfg.debug_profile} 追加 {cfg.debug_env}{profile_suffix}"
    else:
        profile_line = f"  1) 无可复制 base profile → agent-manager env set {cfg.debug_profile} 仅设置 {cfg.debug_env}{profile_suffix}（不打印值）"
    print(profile_line)
    if getattr(adapter, "agy_workspace_trust_wrapper", False):
        print(
            "  1b) 在隔离 work_root 创建可执行临时 agy wrapper（shutil.which('agy') 解析真实绝对路径；缺失则 setup 失败留证；"
            f"wrapper 追加 --model {DEFAULT_AGY_MODEL} --effort {DEFAULT_AGY_EFFORT}，运行时按 pwd -P/等价当前目录"
            "生成 --settings JSON 并保留原参数）"
        )
    print(
        f"  2) 场景 A 连续 {cfg.a_repeat} 次独立会话：启动等待 footer（适配器启动阻塞弹窗只检测不代点，命中即停并留证）"
        f"→任务(working+pending=0)→等待 transcript 出现已完成任务步骤（turn_start_timeout={cfg.turn_start_timeout}s，"
        "超时 setup 失败且不发 burst）→连发 3 条→即时采样→高频 snapshot+inbox-count→debug 事件→transcript→硬断言"
        "（含 burst_after_turn_started 与 steps_before_first_receive>0）"
    )
    print(
        "  3) 场景 B：同流程确认长轮次已开始（至少 1 个已完成任务步骤）后发 1 条停止控制令，断言中段 receive"
        "（steps_before_first_receive>0）、提前终止、STOPPED 标记、pending 1→0、无 idle 兜底"
    )
    if adapter.c_mode == "hook-command":
        print("  4) 场景 C（hook-command）：移除 AM 身份环境变量，fake CLI wrapper，直接以非 AM 输入模拟调用已安装 hook（不启动真实 Codex/agy 会话），断言静默退出/零调用/无报错/无 debug 日志新增/无残留")
    else:
        print("  4) 场景 C（opencode-standalone）：移除 AM 身份环境变量，fake CLI wrapper，standalone 探针，断言零调用/零报错/无 debug 日志新增/无残留")
    print("  5) 任一场景 setup 失败/超时/FAIL 即 fail-fast 中止后续场景；finally 清理：每会话 Archive→回读 archived=true→Kill→回读 running=false；env rm 并 env list 确认；自建 debug 日志删除；临时目录/残留进程清理（含临时 agy wrapper 与 work_root 回读确认删除）")
    return 0


def run_self_tests() -> int:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import test_strict_e2e  # type: ignore

    suite = unittest.defaultTestLoader.loadTestsFromModule(test_strict_e2e)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_tests()
    try:
        cfg = config_from_args(args)
        adapter = load_adapter(cfg)
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"配置/适配器加载失败: {exc}", file=sys.stderr)
        return 2
    if cfg.dry_run:
        return print_dry_run(cfg, adapter)
    runner = E2ERunner(cfg, adapter)
    return runner.run()


if __name__ == "__main__":
    sys.exit(main())
