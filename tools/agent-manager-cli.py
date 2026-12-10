#!/usr/bin/env python3
"""Single-file local Agent Manager CLI. See README and HARDENING.md.
Inbox writes require a locally verified caller/instance binding and v0.50.0.
"""
import argparse
import json
import os
import re
import stat
import tempfile
import shlex
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

__version__ = "0.1.1"

TERMINATED = ("finished", "dead", "errored", "idle")
ACTIVE_PROTECTED = ("working", "starting", "waiting")
KNOWN_STATUSES = TERMINATED + ACTIVE_PROTECTED
KILLABLE = ("finished", "dead", "errored")
AM_TIMEOUT = 60

KILL_FAILURE_TEXT = (
    "失败口径: 先 archive 后 kill; archive 失败不 kill 该项(回读未确认 archived=true 同样不 kill); "
    "kill 失败保留 archived 状态待续跑(重跑同命令即可, 只处理未完成项: 已归档项跳过 archive 步, "
    "已释放的 archived+dead+not-running 项直接记完成). 任一项失败退出码 1, 其余项继续执行并汇总. "
    "archive 不结束进程, 只 archive 不 kill 不算释放."
)


class AmError(Exception):
    """Data fetch / parse failure (exit code 1)."""


# ---------------------------------------------------------------- sessions

def _truthy(value):
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


def normalize_row(s):
    return {
        "id": str(s.get("id") or s.get("session_id") or s.get("sessionId") or ""),
        "name": s.get("name") or "",
        "status": s.get("status") or "",
        "running": _truthy(s.get("running")),
        "complete_flags": all(type(s.get(k)) is bool for k in ("running", "archived")),
        "tool": str(s.get("tool") or ""),
        "role": str(s.get("role") or ""),
        "archived": _truthy(s.get("archived")) if "archived" in s else False,
        "self": _truthy(s.get("self")) if "self" in s else False,
        "remote": _truthy(s.get("remote")) if "remote" in s else False,
    }


def normalize_sessions(data):
    if isinstance(data, dict):
        if isinstance(data.get("sessions"), list):
            data = data["sessions"]
        else:
            raise AmError('sessions JSON object has no "sessions" list')
    if not isinstance(data, list):
        raise AmError("sessions JSON is neither a list nor {\"sessions\": [...]}")
    rows = []
    for entry in data:
        if not isinstance(entry, dict):
            raise AmError("sessions entry is not a JSON object: %r" % (entry,))
        rows.append(normalize_row(entry))
    return rows


def load_sessions_file(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise AmError("cannot load sessions file %s: %s" % (path, exc))
    return normalize_sessions(data)


def run_am(am_bin, argv):
    cmd = shlex.split(am_bin) + list(argv) if am_bin else list(argv)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=AM_TIMEOUT)
    except OSError as exc:
        raise AmError("cannot run am-bin: %s (%s)" % (am_bin, exc))
    except subprocess.TimeoutExpired:
        raise AmError("am-bin call timed out after %ss: %s" % (AM_TIMEOUT, " ".join(cmd)))
    data = None
    if proc.stdout and proc.stdout.strip():
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            data = None
    return proc.returncode, data, proc.stdout or "", proc.stderr or ""


def fetch_sessions(am_bin):
    rc, data, out, err = run_am(am_bin, ["sessions", "--json"])
    if rc != 0:
        detail = (err.strip() or out.strip())[:500]
        raise AmError("`%s sessions --json` failed rc=%s: %s" % (am_bin, rc, detail))
    if data is None:
        raise AmError("`%s sessions --json` output is not valid JSON" % am_bin)
    return normalize_sessions(data)


def load_initial(sessions_file, am_bin):
    if sessions_file:
        return load_sessions_file(sessions_file)
    return fetch_sessions(am_bin)


def fetch_fresh(sessions_file, am_bin):
    """Never use an offline snapshot for a mutation."""
    return fetch_sessions(am_bin)


def find_row(rows, sid):
    for row in rows:
        if row["id"] == sid:
            return row
    return None


def _row_confirms(row, kind):
    if row is None or not row.get("complete_flags"):
        return False
    if kind == "archive":
        return row.get("archived") is True
    return row.get("running") is False and row.get("status") == "dead"


def verify_after(sessions_file, am_bin, sid, kind, cmd_data):
    try:
        return _row_confirms(find_row(fetch_sessions(am_bin), sid), kind)
    except AmError:
        return False


def emit_error(args, command, message):
    if getattr(args, "json", False):
        print(json.dumps(
            {"command": command, "status": "error", "error": message},
            ensure_ascii=False, indent=2))
    else:
        print("error: %s" % message, file=sys.stderr)
    return 1


# ------------------------------------------------------------------- audit

def audit_categories(rows):
    archived_running = [r for r in rows if r["archived"] and r["running"]]
    terminated_not_archived = [
        r for r in rows if not r["archived"] and r["status"] in TERMINATED
    ]
    suspects = []
    for r in rows:
        reasons = []
        if r["archived"] and r["status"] == "working":
            reasons.append("archived but status=working")
        if r["running"] and r["status"] == "dead":
            reasons.append("running=true but status=dead")
        if not r["running"] and r["status"] == "working" and not r["archived"]:
            reasons.append("status=working but running=false")
        if reasons:
            suspect = dict(r)
            suspect["verdict"] = "UNKNOWN"
            suspect["reasons"] = reasons
            suspect["note"] = "working-stale 嫌疑, 以 screen/readback 为准, 不得断言"
            suspects.append(suspect)
    return archived_running, terminated_not_archived, suspects


def cmd_audit(args):
    try:
        all_rows = load_initial(args.sessions_file, args.am_bin)
    except AmError as exc:
        return emit_error(args, "audit", str(exc))

    rows = all_rows
    if args.prefix:
        rows = [r for r in rows
                if r["name"].startswith(args.prefix) or r["id"].startswith(args.prefix)]

    archived_running, terminated, suspects = audit_categories(rows)
    unknown_status = [r for r in rows if r["status"] not in KNOWN_STATUSES]
    counts = {
        "archived_running": len(archived_running),
        "terminated_not_archived": len(terminated),
        "working_stale": len(suspects),
        "unknown": len(unknown_status),
    }
    report = {
        "command": "audit",
        "total": len(all_rows),
        "matched": len(rows),
        "prefix": args.prefix or None,
        "check_terminated": bool(args.check_terminated),
        # Integer count keys (primary machine-readable contract); the
        # matching rows are under the *_sessions / *_suspects keys.
        "archived_running": counts["archived_running"],
        "terminated_not_archived": counts["terminated_not_archived"],
        "unknown": counts["unknown"],
        "archived_running_sessions": archived_running,
        "terminated_not_archived_sessions": terminated,
        "working_stale_suspects": suspects,
        "unknown_status_sessions": unknown_status,
        "counts": counts,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("total sessions: %d (matched by prefix: %d)" % (len(all_rows), len(rows)))
        sections = [
            ("archived-running (archived&&running, 进程仍占用)", archived_running),
            ("terminated-not-archived (finished/dead/errored/idle 且未归档)", terminated),
            ("working-stale suspects (UNKNOWN, 以 screen/readback 为准)", suspects),
            ("unknown-status sessions (status 缺失/未知, UNKNOWN)", unknown_status),
        ]
        for label, picked in sections:
            print("%s: %d" % (label, len(picked)))
            for r in picked:
                line = "  %s  %s  status=%s running=%s archived=%s" % (
                    r["id"], r["name"], r["status"] or "UNKNOWN", r["running"], r["archived"])
                if "verdict" in r:
                    line += " verdict=UNKNOWN reasons=%s 以 screen/readback 为准" % "; ".join(r["reasons"])
                print(line)
    return 0


# -------------------------------------------------------------------- kill

def protection_reason(row, keep_ids, allow_working_archived):
    """Return (reason_or_None, stale_override). Reason means: SKIP."""
    sid, name, status = row["id"], row["name"], row["status"]
    if not row.get("complete_flags"):
        return ("protected: missing/invalid state flags", False)
    if row.get("role", "").lower() == "root":
        return ("protected: root role", False)
    if sid in keep_ids:
        return ("protected: --keep", False)
    if row.get("self"):
        return ("protected: self=true", False)
    if name == "main" or name.startswith("main-"):
        return ("protected: main/main-*", False)
    if "hermes" in name.lower() or "hermes" in row.get("tool", "").lower():
        return ("protected: hermes", False)
    if "::" in sid:
        return ("protected: remote session id (contains '::')", False)
    if row.get("remote"):
        return ("protected: remote session (remote=true)", False)
    if status in ACTIVE_PROTECTED:
        if allow_working_archived and status == "working" and row["archived"]:
            return (None, True)
        return ("protected: status=%s" % status, False)
    return (None, False)


def eligibility(row, keep_ids, allow_working_archived):
    """Return (eligible, skip_reason_or_None, stale_override)."""
    reason, stale = protection_reason(row, keep_ids, allow_working_archived)
    if reason:
        return (False, reason, False)
    if row["status"] not in KILLABLE and not stale:
        return (False, "not terminated (status=%s)" % (row["status"] or "UNKNOWN"), stale)
    return (True, None, stale)


def build_candidates(rows, ids, prefix, keep_ids, allow_working_archived):
    by_id = {}
    for r in rows:
        by_id.setdefault(r["id"], r)

    candidate_ids = []
    seen = set()
    for sid in ids or []:
        if sid not in seen:
            seen.add(sid)
            candidate_ids.append(sid)
    if prefix:
        for r in rows:
            if (r["name"].startswith(prefix) or r["id"].startswith(prefix)) \
                    and r["id"] not in seen:
                seen.add(r["id"])
                candidate_ids.append(r["id"])
    if not ids and not prefix:
        # No selector: enumerate every session as a candidate (dry-run by
        # default). --execute requires an explicit selector.
        for r in rows:
            if r["id"] and r["id"] not in seen:
                seen.add(r["id"])
                candidate_ids.append(r["id"])

    items = []
    for sid in candidate_ids:
        row = by_id.get(sid)
        if row is None:
            items.append({
                "id": sid, "name": "", "status": "", "running": False,
                "archived": False, "self": False, "remote": False,
                "action": "SKIP", "reason": "not found in sessions",
                "stale_override": False, "result": "planned",
            })
            continue
        ok, reason, stale = eligibility(row, keep_ids, allow_working_archived)
        item = dict(row)
        item["action"] = "archive+kill" if ok else "SKIP"
        item["reason"] = reason
        item["stale_override"] = stale
        item["result"] = "planned"
        if stale:
            item["note"] = "STALE_OVERRIDE: archived+working allowed by --allow-working-archived"
        items.append(item)
    return items


def execute_item(item, args, keep_ids):
    """Run archive->kill for one eligible item; update item in place."""
    sid = item["id"]
    item["steps"] = []
    try:
        fresh_rows = fetch_fresh(args.sessions_file, args.am_bin)
    except AmError as exc:
        item["result"] = "failed"
        item["error"] = "recheck failed: %s" % exc
        return
    item["steps"].append("recheck")
    row = find_row(fresh_rows, sid)
    if row is None:
        item["result"] = "failed"
        item["error"] = "not found on recheck"
        return
    # Refresh display fields from the fresh record.
    for key in ("name", "status", "running", "archived", "self", "remote"):
        item[key] = row[key]

    reason, stale = protection_reason(row, keep_ids, args.allow_working_archived)
    if reason:
        item["result"] = "skipped"
        item["action"] = "SKIP"
        item["reason"] = "recheck: %s" % reason
        return
    if row["status"] not in KILLABLE and not stale:
        item["result"] = "skipped"
        item["action"] = "SKIP"
        item["reason"] = "recheck: not terminated (status=%s)" % (row["status"] or "UNKNOWN")
        return
    item["stale_override"] = stale
    if stale:
        item["note"] = "STALE_OVERRIDE: archived+working allowed by --allow-working-archived"

    if row["archived"] and not row["running"] and row["status"] == "dead":
        item["steps"].append("already-released")
        item["result"] = "done"
        item["note"] = "already released (archived=true, running=false, status=dead)"
        return

    if not row["archived"]:
        rc, data, out, err = run_am(args.am_bin, ["archive", sid, "--json"])
        item["steps"].append("archive")
        if rc != 0:
            item["result"] = "failed"
            item["error"] = "archive failed rc=%s: %s" % (rc, (err.strip() or out.strip())[:500])
            return  # archive failed: do NOT kill this item
        if not verify_after(args.sessions_file, args.am_bin, sid, "archive", data):
            item["result"] = "failed"
            item["error"] = "archive readback did not confirm archived=true"
            return  # unconfirmed archive: do NOT kill this item
        item["archived"] = True

    # Fresh state after archive, immediately before irreversible kill.
    try:
        latest = find_row(fetch_sessions(args.am_bin), sid)
    except AmError as exc:
        item.update(result="failed", error=f"pre-kill recheck failed: {exc}")
        return
    if latest is None or not latest["archived"]:
        item.update(result="failed", error="pre-kill archive not confirmed")
        return
    ok, reason, _ = eligibility(latest, keep_ids, args.allow_working_archived)
    if not ok:
        item.update(result="skipped", action="SKIP", reason=f"pre-kill: {reason}")
        return
    rc, data, out, err = run_am(args.am_bin, ["kill", sid, "--json"])
    item["steps"].append("kill")
    if rc != 0:
        item["result"] = "failed"
        item["error"] = "kill failed rc=%s: %s (archived state retained; re-run to resume)" % (
            rc, (err.strip() or out.strip())[:500])
        return
    if not verify_after(args.sessions_file, args.am_bin, sid, "kill", data):
        item["result"] = "failed"
        item["error"] = "kill readback did not confirm running=false/dead"
        return
    item["running"] = False
    item["result"] = "done"


def cmd_kill(args):
    root_id = os.environ.get("AGENT_MANAGER_CLI_ROOT_ID", "")
    caller_id = os.environ.get("AGENT_MANAGER_CLI_CALLER_ID", "")
    if args.execute:
        if not args.ids and not args.prefix:
            return emit_error(args, "kill", "--execute requires exact IDs or --prefix")
        if args.sessions_file:
            return emit_error(args, "kill", "--execute forbids --sessions-file")
        if not root_id or not caller_id:
            return emit_error(args, "kill", "verified ROOT and caller bindings required")
        if args.allow_working_archived and (args.prefix or not args.ids):
            return emit_error(args, "kill", "working override requires explicit IDs only")
    try:
        rows = load_initial(args.sessions_file, args.am_bin)
    except AmError as exc:
        return emit_error(args, "kill", str(exc))

    if args.execute and (not find_row(rows, root_id) or not find_row(rows, caller_id)):
        return emit_error(args, "kill", "ROOT/caller not found in live instance")
    keep_ids = set(args.keep or []) | {v for v in (root_id, caller_id) if v}
    items = build_candidates(rows, args.ids, args.prefix, keep_ids,
                              args.allow_working_archived)

    if args.execute:
        for item in items:
            if item["action"] == "SKIP" and item["id"] in \
                    {r["id"] for r in rows}:
                item["result"] = "skipped"
                item["steps"] = []
                continue
            if item["action"] == "SKIP":  # explicitly requested but not found
                item["result"] = "failed"
                item["steps"] = []
                item["error"] = "not found in sessions"
                continue
            try:
                execute_item(item, args, keep_ids)
            except AmError as exc:
                item.update(result="failed", error=str(exc))
    else:
        for item in items:
            item["steps"] = ["archive", "kill"] if item["action"] == "archive+kill" else []

    summary = {
        "total": len(items),
        "done": sum(1 for i in items if i["result"] == "done"),
        "skipped": sum(1 for i in items if i["result"] in ("skipped",) or
                       (not args.execute and i["action"] == "SKIP")),
        "failed": sum(1 for i in items if i["result"] == "failed"),
    }
    summary["succeeded"] = summary["done"]
    failed = summary["failed"]
    report = {
        "command": "kill",
        "mode": "execute" if args.execute else "dry-run",
        "execute": bool(args.execute),
        "prefix": args.prefix or None,
        "keep": sorted(keep_ids),
        "allow_working_archived": bool(args.allow_working_archived),
        "items": items,
        "summary": summary,
        "ok": failed == 0,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("kill %s: %d candidate(s)" % (report["mode"], len(items)))
        if not items:
            print("  (no candidate sessions)")
        for item in items:
            line = "  %s  %s  status=%s running=%s archived=%s action=%s result=%s" % (
                item["id"], item["name"], item["status"], item["running"],
                item["archived"], item["action"], item["result"])
            if item["action"] == "SKIP" and item.get("reason"):
                line += " reason=%s" % item["reason"]
            if item.get("stale_override"):
                line += " STALE_OVERRIDE"
            if item["result"] == "failed" and item.get("error"):
                line += " error=%s" % item["error"]
            if item["result"] == "done" and item.get("steps"):
                line += " steps=%s" % "->".join(item["steps"])
            print(line)
        print("summary: total=%d done=%d skipped=%d failed=%d" % (
            summary["total"], summary["done"], summary["skipped"], summary["failed"]))
    return 1 if failed else 0


# ---------------------------------------------------------- spawn/poll (W02)

DEFAULT_ENVIRONMENT = "muse-ember-free"
DEFAULT_AM_BIN = "agent-manager"
AUTOMATION_NAME = "R8-AMCLI-fleet-poll"
SPAWN_WORKER_ENV_VAR = "SPAWN_WORKER_SH"
SPAWN_WORKER_CLI_ENV_VAR = "AGENT_MANAGER_CLI_SPAWN_WORKER"
SPAWN_WORKER_TIMEOUT = 180
SESSIONS_TIMEOUT = 60

_SPAWN_WORKER_SEARCH_ORDER = (
    "--spawn-worker > AGENT_MANAGER_CLI_SPAWN_WORKER > SPAWN_WORKER_SH > "
    "~/projects/clipbridge/tools/spawn-worker.sh"
)


class SpawnWorkerNotFoundError(FileNotFoundError):
    """spawn-worker.sh was not found at any configured location."""


class SessionsLoadError(RuntimeError):
    """The sessions snapshot could not be loaded."""


def resolve_spawn_worker(explicit=None, environ=None, home=None, cwd=None):
    """Locate ``spawn-worker.sh`` in the fixed search order.

    Order: ``--spawn-worker`` value, ``AGENT_MANAGER_CLI_SPAWN_WORKER`` then
    ``SPAWN_WORKER_SH`` environment variables, then the fixed home path.

    An explicitly configured value (parameter or environment) that does
    not point at an existing file is an error, never a silent fallback
    to a later candidate. ``environ``/``home``/``cwd`` are injectable for
    tests and for W04's single-file integration.
    """
    env = os.environ if environ is None else environ
    resolved_home = Path.home() if home is None else Path(home)

    for label, value in (
        ("--spawn-worker", explicit),
        (SPAWN_WORKER_CLI_ENV_VAR, env.get(SPAWN_WORKER_CLI_ENV_VAR)),
        (SPAWN_WORKER_ENV_VAR, env.get(SPAWN_WORKER_ENV_VAR)),
    ):
        if value:
            candidate = Path(value).expanduser()
            if candidate.is_file():
                return candidate
            raise SpawnWorkerNotFoundError(
                f"spawn-worker.sh not found: {label}={value} "
                f"(search order: {_SPAWN_WORKER_SEARCH_ORDER})"
            )

    for candidate in (
        resolved_home / "projects/clipbridge/tools/spawn-worker.sh",
    ):
        if candidate.is_file():
            return candidate

    raise SpawnWorkerNotFoundError(
        "spawn-worker.sh not found "
        f"(search order: {_SPAWN_WORKER_SEARCH_ORDER}); "
        "pass --spawn-worker or set AGENT_MANAGER_CLI_SPAWN_WORKER / SPAWN_WORKER_SH"
    )


def run_spawn_worker(script, argv):
    """Run the entry script exactly once and forward output and exit code."""
    try:
        proc = subprocess.run(
            [str(script), *argv],
            capture_output=True,
            text=True,
            timeout=SPAWN_WORKER_TIMEOUT,
        )
    except (FileNotFoundError, PermissionError) as exc:
        print(f"error: cannot run spawn-worker.sh {script}: {exc}", file=sys.stderr)
        return 1
    except subprocess.TimeoutExpired:
        print(f"error: spawn-worker.sh timed out after {SPAWN_WORKER_TIMEOUT}s", file=sys.stderr)
        return 1
    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


def _run_spawn_passthrough(args, argv):
    try:
        script = resolve_spawn_worker(getattr(args, "spawn_worker", None))
    except SpawnWorkerNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return run_spawn_worker(script, argv)


def handle_spawn(args):
    """``spawn``: one passthrough call creating/sending via the entry script."""
    argv = ["--task-file", args.task_file]
    if args.name is not None:
        argv += ["--name", args.name]
    if args.directory is not None:
        argv += ["--directory", args.directory]
    if args.group is not None:
        argv += ["--group", args.group]
    argv += ["--environment", args.environment]
    return _run_spawn_passthrough(args, argv)


def handle_spawn_check(args):
    """``spawn-check``: read-only one-shot check (``--check-only``), sends nothing."""
    return _run_spawn_passthrough(args, ["--check-only", args.session_id])


def handle_spawn_resume(args):
    """``spawn-resume``: exactly one ``--resume`` attempt; PENDING(10) passes through.

    The session id may be given positionally or via ``--session-id``
    (one required; both given and different is a usage error, exit 2).
    """
    positional = getattr(args, "session_id", None)
    option = getattr(args, "session_id_opt", None)
    if positional and option and positional != option:
        print(
            "error: spawn-resume session id given both positionally "
            f"({positional}) and via --session-id ({option}); they differ",
            file=sys.stderr,
        )
        return 2
    session_id = option or positional
    if not session_id:
        print(
            "error: spawn-resume requires a session id "
            "(positional argument or --session-id)",
            file=sys.stderr,
        )
        return 2
    return _run_spawn_passthrough(
        args, ["--resume", session_id, "--task-file", args.task_file]
    )


def load_sessions(am_bin=DEFAULT_AM_BIN, sessions_file=None):
    """Load the Manager session list as a list of dicts.

    With ``sessions_file`` the file is read instead and ``am_bin`` is not
    invoked (test injection, same convention as the kill/audit module);
    otherwise ``<am-bin> sessions --json`` runs once.
    """
    if sessions_file:
        try:
            text = Path(sessions_file).read_text(encoding="utf-8")
        except OSError as exc:
            raise SessionsLoadError(f"cannot read sessions file {sessions_file}: {exc}") from exc
    else:
        try:
            proc = subprocess.run(
                [am_bin, "sessions", "--json"],
                capture_output=True,
                text=True,
                timeout=SESSIONS_TIMEOUT,
            )
        except (FileNotFoundError, PermissionError) as exc:
            raise SessionsLoadError(f"cannot run {am_bin} sessions --json: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise SessionsLoadError(
                f"{am_bin} sessions --json timed out after {SESSIONS_TIMEOUT}s"
            ) from exc
        if proc.returncode != 0:
            detail = proc.stderr.strip()
            raise SessionsLoadError(
                f"{am_bin} sessions --json exited {proc.returncode}" + (f": {detail}" if detail else "")
            )
        text = proc.stdout

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SessionsLoadError(f"invalid JSON from sessions source: {exc}") from exc

    if isinstance(data, dict):
        data = data.get("sessions")
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise SessionsLoadError(
            "sessions JSON must be a list of objects (or an object with a 'sessions' list)"
        )
    return data


def classify_sessions(sessions, prefix=""):
    """Pure classification of a session snapshot (no I/O, unit-testable).

    ``working``-stale suspects are UNKNOWN by construction: a row claims
    ``working`` while ``archived`` is true or ``running`` is false. The
    list status may be stale, so screen/readback is authoritative.
    """
    picked = [
        session
        for session in sessions
        if not prefix or str(session.get("name") or "").startswith(prefix)
    ]
    counts = Counter(str(session.get("status") or "UNKNOWN") for session in picked)
    archived_and_running = [
        session for session in picked if session.get("archived") and session.get("running")
    ]
    working_stale_suspects = [
        session
        for session in picked
        if session.get("status") == "working"
        and (session.get("archived") is True or session.get("running") is False)
    ]
    return {
        "prefix": prefix,
        "total": len(picked),
        "status_counts": dict(sorted(counts.items())),
        "archived_and_running": archived_and_running,
        "working_stale_suspects": working_stale_suspects,
    }


def format_poll_status(result):
    """Render :func:`classify_sessions` output as plain text lines."""
    lines = [f"prefix={result['prefix'] or '(all)'}", f"total={result['total']}"]

    counts = result["status_counts"]
    counts_text = " ".join(f"{status}={count}" for status, count in counts.items()) or "(none)"
    lines.append(f"status_counts: {counts_text}")

    archived_and_running = result["archived_and_running"]
    lines.append(f"archived_and_running={len(archived_and_running)}")
    for session in archived_and_running:
        lines.append(
            f"  {session.get('id', '?')} {session.get('name', '?')} "
            f"status={session.get('status', '?')} "
            f"running={session.get('running')} archived={session.get('archived')}"
        )

    suspects = result["working_stale_suspects"]
    lines.append(f"working_stale_suspects={len(suspects)} (UNKNOWN)")
    for session in suspects:
        lines.append(
            f"  {session.get('id', '?')} {session.get('name', '?')} "
            f"status={session.get('status', '?')} "
            f"running={session.get('running')} archived={session.get('archived')}"
        )
    lines.append(
        "working-stale note: working-stale 嫌疑只标 UNKNOWN;"
        "列表 status 可能陈旧,终判以 screen/readback 为准"
    )

    lines.append("automation=UNKNOWN")
    lines.append(
        "automation check: CLI 不可达 OpenCode automation 状态;"
        f"用 OpenCode automation MCP 的 list 工具找名 {AUTOMATION_NAME},"
        "看 status/runCount/lastRunAt/nextDueAt"
    )
    lines.append("automation healthy: active 且确有在途,或 paused 且在途清单经 screen 核实为空")
    lines.append(
        "区分真停表缺陷与状态陈旧: paused 且有在途经 screen/readback 核实存在"
        "才是真停表缺陷;status 与 screen/readback 不一致只是状态陈旧,"
        "不得凭 status 字符串断言定时器故障"
    )
    return "\n".join(lines) + "\n"


def handle_poll_status(args):
    """``poll-status``: one snapshot, print classification, exit 0 on success."""
    try:
        sessions = load_sessions(
            am_bin=getattr(args, "am_bin", None)
            or os.environ.get("AGENT_MANAGER_BIN")
            or DEFAULT_AM_BIN,
            sessions_file=getattr(args, "sessions_file", None),
        )
    except SessionsLoadError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(format_poll_status(classify_sessions(sessions, prefix=args.prefix or "")))
    return 0


def _add_spawn_worker_argument(parser):
    parser.add_argument(
        "--spawn-worker",
        dest="spawn_worker",
        metavar="PATH",
        default=None,
        help=(
            "path to spawn-worker.sh; overrides "
            "$AGENT_MANAGER_CLI_SPAWN_WORKER, then $SPAWN_WORKER_SH, then "
            "~/projects/clipbridge/tools/spawn-worker.sh"
        ),
    )


def register_spawn_subparsers(subparsers, parents=None):
    """Register spawn, spawn-check, spawn-resume and poll-status subcommands.

    With ``parents`` (top-level integration) the shared global options
    come from the parent parser's common group; without it (standalone
    tests) poll-status defines its own --am-bin/--sessions-file.
    """
    parents = parents or []
    spawn = subparsers.add_parser(
        "spawn",
        parents=parents,
        help="create a worker via spawn-worker.sh (one passthrough call)",
        description=(
            "透传调用一次 spawn-worker.sh:建空会话做一次 footer 检查,"
            "就绪才发任务一次;未就绪原样返回 PENDING 与退出码 10。"
            "不重试、不等待。"
        ),
    )
    spawn.add_argument("--task-file", required=True, metavar="F",
                       help="task body file sent by spawn-worker.sh")
    spawn.add_argument("--name", metavar="N", default=None,
                       help="session/worktree name (e.g. R8-AMCLI-W02-spawn-poll)")
    spawn.add_argument("--directory", metavar="D", default=None,
                       help="repository root passed to spawn --directory")
    spawn.add_argument("--group", metavar="G", default=None,
                       help="Agent Manager group")
    spawn.add_argument("--environment", metavar="E", default=DEFAULT_ENVIRONMENT,
                       help=f"Agent Manager environment profile (default: {DEFAULT_ENVIRONMENT})")
    _add_spawn_worker_argument(spawn)
    spawn.set_defaults(func=handle_spawn, handler=handle_spawn)

    spawn_check = subparsers.add_parser(
        "spawn-check",
        parents=parents,
        help="read-only readiness check via spawn-worker.sh --check-only",
        description=(
            "只读检查一次:透传 spawn-worker.sh --check-only <session-id>,"
            "不发送任何任务;READY 返回 0,PENDING 返回 10。"
        ),
    )
    spawn_check.add_argument("session_id", metavar="SESSION-ID",
                             help="exact Agent Manager session id")
    _add_spawn_worker_argument(spawn_check)
    spawn_check.set_defaults(func=handle_spawn_check, handler=handle_spawn_check)

    spawn_resume = subparsers.add_parser(
        "spawn-resume",
        parents=parents,
        help="resume a pending session via spawn-worker.sh --resume (once)",
        description=(
            "对已建空会话透传一次 spawn-worker.sh --resume <session-id> "
            "--task-file <F>:只发一次,不重试、不 sleep、不多发;"
            "仍未就绪时 PENDING 与退出码 10 原样透传,下次原生巡检再试。"
            "session id 可用位置参数或 --session-id(二选一必填)。"
        ),
    )
    spawn_resume.add_argument("session_id", nargs="?", metavar="SESSION-ID",
                              help="exact Agent Manager session id "
                                   "(or use --session-id; one is required)")
    spawn_resume.add_argument("--session-id", dest="session_id_opt", default=None,
                              metavar="SESSION-ID",
                              help="exact Agent Manager session id "
                                   "(alternative to the positional argument; one is required)")
    spawn_resume.add_argument("--task-file", required=True, metavar="F",
                              help="same task file used at spawn time")
    _add_spawn_worker_argument(spawn_resume)
    spawn_resume.set_defaults(func=handle_spawn_resume, handler=handle_spawn_resume)

    poll_status = subparsers.add_parser(
        "poll-status",
        parents=parents,
        help="one-shot fleet snapshot (no loop, no timer)",
        description=(
            "一发巡查:读一次会话列表,按 status 计数并列出 "
            "archived&&running 与 working-stale 嫌疑(UNKNOWN)。"
            "本命令不建任何循环/定时;巡检定时器仍归原生 automation MCP,"
            "其状态 CLI 不可达,输出 automation=UNKNOWN 与核查步骤。"
        ),
    )
    poll_status.add_argument("--prefix", default="",
                             help="only sessions whose name starts with this prefix")
    if not parents:
        poll_status.add_argument("--am-bin", dest="am_bin", default=argparse.SUPPRESS,
                                 metavar="PATH",
                                 help=f"agent-manager binary (default: {DEFAULT_AM_BIN})")
        poll_status.add_argument("--sessions-file", dest="sessions_file",
                                 default=argparse.SUPPRESS, metavar="F",
                                 help="read sessions JSON from F instead of running --am-bin (test injection)")
    poll_status.set_defaults(func=handle_poll_status, handler=handle_poll_status)

    return subparsers


# --------------------------------------------------------------- inbox (W05)

# Supported schemas: v0.50.0 writes only; main submitted-state count only.
_REQUIRED_COLUMNS = {"id", "session_id", "sender_id", "sender_name", "body",
                     "fingerprint", "sent_at", "claimed_at", "delivered_at",
                     "read_at", "dropped_at"}
_SUBMITTED_COLUMNS = _REQUIRED_COLUMNS | {"submitted_at", "unsubmitted_at"}
_CLAIM_SQL = ("UPDATE session_inbox SET claimed_at = ?, delivered_at = ? "
              "WHERE id = ? AND claimed_at = 0 AND delivered_at = 0 AND session_id = ? AND dropped_at = 0 AND read_at = 0")
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_CLAIM_LOST = range(4)
_DEFAULT_STATE_DB = Path("~/.config/agent-manager/state.db")


class _DbError(Exception):
    pass


def resolve_state_db(explicit=None):
    return Path(explicit or os.environ.get("AGENT_MANAGER_STATE_DB") or
                _DEFAULT_STATE_DB).expanduser().resolve()


def _bound_db(args):
    """Local launcher must bind actual instance and caller; no guessed writes."""
    bound = os.environ.get("AGENT_MANAGER_STATE_DB")
    caller = os.environ.get("AGENT_MANAGER_CLI_CALLER_ID")
    if not bound or not caller or caller != args.session_id:
        raise _DbError("receive requires launcher-bound state DB and matching caller ID")
    path = resolve_state_db(args.state_db)
    if path != Path(bound).expanduser().resolve():
        raise _DbError("explicit state DB conflicts with caller instance")
    return path


def _check_version(am_bin):
    rc, _, out, err = run_am(am_bin, ["--version"])
    # Strict full-line match: no dev builds, suffixes or unknown versions.
    if rc or not re.fullmatch(r"(?:agent-manager(?: version)?\s+)?v?0\.50\.0", out.strip(), re.I):
        raise _DbError("receive write disabled: unsupported Agent Manager version: " +
                       (out.strip() or err.strip())[:160])


def _connect(db_path, mode):
    if not db_path.is_file():
        raise _DbError(f"state_db not found: {db_path}")
    return sqlite3.connect(db_path.resolve().as_uri() + "?mode=" + mode,
                           uri=True, timeout=5.0, isolation_level=None)


def _schema(con, write=False):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_inbox'").fetchone():
        raise _DbError("session_inbox table not found")
    info = con.execute("PRAGMA table_info(session_inbox)").fetchall()
    columns = {r[1] for r in info}
    if columns not in (_REQUIRED_COLUMNS, _SUBMITTED_COLUMNS):
        raise _DbError("unsupported session_inbox schema: " + ",".join(sorted(columns)))
    if write:
        expected = {k: ("TEXT" if k in {"session_id", "sender_id", "sender_name", "body", "fingerprint"} else "INTEGER") for k in _REQUIRED_COLUMNS}
        if columns != _REQUIRED_COLUMNS or any(r[2].upper() != expected[r[1]] for r in info):
            raise _DbError("receive write disabled: unsupported schema")
        if not any(r[1] == "id" and r[5] == 1 for r in info) or con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name='session_inbox'"
        ).fetchone():
            raise _DbError("receive write disabled: unexpected key or trigger")
    return columns


def count_details(db_path, session_id):
    con = _connect(db_path, "ro")
    try:
        con.execute("BEGIN")
        columns = _schema(con)
        submitted = " OR submitted_at != 0" if columns == _SUBMITTED_COLUMNS else ""
        rows = con.execute("SELECT claimed_at, delivered_at" +
            (", submitted_at" if submitted else ", 0") +
            " FROM session_inbox WHERE session_id=? AND (delivered_at=0" + submitted +
            ") ORDER BY id", (session_id,)).fetchall()
        # Only the contiguous unclaimed prefix is claimable; never skip the head.
        n = 0
        for row in rows:
            if any(row):
                break
            n += 1
        return {"pending": len(rows), "claimable": n,
                "claimed_pending": sum(r[0] != 0 or r[2] != 0 for r in rows),
                "write_schema_supported": not bool(submitted)}
    finally:
        con.close()


def count_pending(db_path, session_id):
    return count_details(db_path, session_id)["pending"]


def _receipt_dir(db_path, create=False):
    # Per-instance sidecar; no schema changes. Directory must be private.
    path = db_path.parent / (db_path.name + ".amcli-receipts")
    if create:
        try:
            path.mkdir(mode=0o700)
            _sync_dir(path.parent)
        except FileExistsError:
            pass
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise _DbError("receipt directory must be owner-only, non-symlink: " + str(path))
    return path


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _save_receipt(path, record):
    # Atomic replacement and durable directory entry. tempfile creates 0600.
    fd, tmp = tempfile.mkstemp(prefix=".prepare-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _db_identity(db_path):
    st = db_path.stat()
    return [str(db_path.resolve()), st.st_dev, st.st_ino]


def claim_oldest(db_path, session_id):
    """Internal primitive; public CLI checks local caller and binary first."""
    if not db_path.is_file():
        raise _DbError(f"state_db not found: {db_path}")
    identity = _db_identity(db_path)
    con = _connect(db_path, "rw")
    try:
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("BEGIN IMMEDIATE")
        _schema(con, write=True)
        if _db_identity(db_path) != identity:
            raise _DbError("database identity changed; refusing consumption")
        if not con.execute("SELECT 1 FROM sessions WHERE id=? AND archived=0", (session_id,)).fetchone():
            raise _DbError("caller missing or archived in bound database")
        row = con.execute("SELECT id,sender_id,sender_name,sent_at,claimed_at,body,fingerprint,dropped_at,read_at "
                          "FROM session_inbox WHERE session_id=? AND delivered_at=0 ORDER BY id LIMIT 1",
                          (session_id,)).fetchone()
        if row is None:
            return "empty", None, None
        if row[7] != 0 or row[8] != 0:
            raise _DbError("unexpected dropped/read state on queue head")
        if row[4] != 0:
            return "blocked", None, row[0]
        stamp = time.time_ns()
        result = dict(zip(("id", "sender_id", "sender_name", "sent_at", "claimed_at", "body", "fingerprint"), row))
        result.update(claimed_at=stamp, delivered_at=stamp)
        cur = con.execute(_CLAIM_SQL, (stamp, stamp, row[0], session_id))
        if cur.rowcount != 1:
            return "claim_lost", None, row[0]
        record = {"database": identity, "session_id": session_id,
                  "message": result, "committed": False}
        receipt = _receipt_dir(db_path, create=True) / f"{row[0]}-{stamp}.json"
        _save_receipt(receipt, record)  # if this fails, native transaction rolls back
        if _db_identity(db_path) != identity:
            raise _DbError("database identity changed before commit")
        con.execute("COMMIT")
        record["committed"] = True
        _save_receipt(receipt, record)  # if this fails, prepared record remains recoverable
        result["receipt_id"] = receipt.stem
        result.pop("fingerprint")
        return "claimed", result, row[0]
    finally:
        # Closing an uncommitted SQLite transaction rolls it back.
        con.close()


def recover_receipts(db_path, session_id, receipt_id):
    """Explicit recovery, no native write or implicit duplicate delivery."""
    try:
        directory = _receipt_dir(db_path)
    except FileNotFoundError:
        return []
    if receipt_id != "list" and not re.fullmatch(r"[0-9]+-[0-9]+", receipt_id):
        raise _DbError("invalid receipt ID")
    files = sorted(directory.glob("[0-9]*.json")) if receipt_id == "list" else [directory / (receipt_id + ".json")]
    con = _connect(db_path, "ro")
    try:
        output = []
        for path in files:
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise _DbError("unsafe receipt file: " + str(path))
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["session_id"] != session_id or record["database"] != _db_identity(db_path):
                continue
            msg = record["message"]
            row = con.execute("SELECT claimed_at,delivered_at,fingerprint FROM session_inbox WHERE id=? AND session_id=?", (msg["id"], session_id)).fetchone()
            confirmed = row == (msg["claimed_at"], msg["delivered_at"], msg["fingerprint"])
            if row is None:
                status = "committed_history" if record["committed"] else "ambiguous_missing"
            else:
                status = "confirmed" if confirmed else "not_confirmed"
            entry = {"receipt_id": path.stem, "id": msg["id"], "status": status}
            if receipt_id != "list" and status in ("confirmed", "committed_history"):
                entry.update({k: v for k,v in msg.items() if k != "fingerprint"})
            output.append(entry)
        return output
    finally:
        con.close()


def _fail(message):
    print(f"error: {message}", file=sys.stderr)
    return EXIT_ERROR


def _cmd_inbox_count(args):
    try:
        db_path = resolve_state_db(args.state_db)
        result = dict(session_id=args.session_id, state_db=str(db_path), **count_details(db_path, args.session_id))
        print(json.dumps(result, ensure_ascii=False) if args.json else
              " ".join(f"{k}={v}" for k,v in result.items()))
        return EXIT_OK
    except (_DbError, sqlite3.Error, OSError) as exc:
        return _fail(str(exc))


def _cmd_receive(args):
    try:
        db_path = _bound_db(args)
        if args.recover is not None:
            print(json.dumps(recover_receipts(db_path, args.session_id, args.recover), ensure_ascii=False), flush=True)
            return EXIT_OK
        _check_version(args.am_bin)
        status, row, attempted_id = claim_oldest(db_path, args.session_id)
        result = dict(session_id=args.session_id, state_db=str(db_path), mode="consume",
                      status=status.upper(), empty=status == "empty", blocked=status == "blocked",
                      consumed=status == "claimed", claim_lost=status == "claim_lost", id=attempted_id)
        if row:
            result.update(row)
        # JSON is recommended for agent use. Escape control characters in human values.
        print(json.dumps(result, ensure_ascii=False) if args.json else "\n".join(
            f"{k}={json.dumps(v, ensure_ascii=False) if isinstance(v, (bool, type(None))) or (isinstance(v,str) and any(ord(c)<32 or ord(c)==127 for c in v)) else v}"
            for k,v in result.items()), flush=True)
        return EXIT_CLAIM_LOST if status == "claim_lost" else EXIT_OK
    except (_DbError, AmError, sqlite3.Error, OSError, ValueError, KeyError) as exc:
        return _fail(str(exc) + "; if consumption may have committed, inspect receive --recover")


def register_inbox_subparsers(subparsers, parents=None):
    parents = parents or []
    for name, handler, desc in (
        ("inbox-count", _cmd_inbox_count, "只读计数 pending/claimable/claimed_pending"),
        ("receive", _cmd_receive, "取回并清掉一条：原子消耗 claimed_at/delivered_at，不可逆；队首已领取则 blocked"),
    ):
        parser = subparsers.add_parser(name, parents=parents, help=desc, description=desc,
            epilog="退出码：0=成功/empty/blocked，1=错误，2=用法错误，3=CLAIM_LOST（回滚）")
        parser.add_argument("session_id", help="目标会话 ID；receive 必须与已绑定调用者一致")
        parser.add_argument("--state-db", metavar="PATH", help="状态库；receive 必须与启动器绑定路径一致")
        if name == "receive":
            parser.add_argument("--recover", nargs="?", const="list", metavar="RECEIPT_ID",
                help="只读列出自己收件凭据，指定 ID 恢复正文；不会再次消费")
        if not parents:
            parser.add_argument("--json", action="store_true")
        parser.set_defaults(func=handler, handler=handler)


# ---------------------------------------------------------------------- cli

def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="machine-readable JSON output")
    common.add_argument("--sessions-file", default=argparse.SUPPRESS, metavar="PATH",
                        help="load sessions from JSON file (list or {\"sessions\": [...]}) "
                             "instead of calling am-bin; takes priority for the initial listing")
    common.add_argument("--am-bin", default=argparse.SUPPRESS, metavar="PATH",
                        help="agent-manager executable (default: $AGENT_MANAGER_BIN "
                             "or \"agent-manager\")")
    common.add_argument("--version", action="version", version=__version__,
                        help="print version and exit")

    parser = argparse.ArgumentParser(
        parents=[common], prog="agent-manager-cli",
        description="Agent Manager 会话运维 CLI: audit/kill/spawn/poll/inbox (单文件).",
        epilog="全局选项 --json/--sessions-file/--am-bin/--version 可放在子命令前或后; "
               "前后重复时以子命令后的显式值为准. "
               "spawn-worker 定位: --spawn-worker > $AGENT_MANAGER_CLI_SPAWN_WORKER > "
               "$SPAWN_WORKER_SH > ~/projects/clipbridge/tools/spawn-worker.sh.")
    sub = parser.add_subparsers(dest="command")

    p_audit = sub.add_parser(
        "audit", parents=[common],
        help="read-only audit: archived&&running, terminated-not-archived, "
             "working-stale suspects (UNKNOWN)",
        description="Read-only audit. Lists three categories: "
                    "archived&&running (process still held), "
                    "terminated-not-archived (finished/dead/errored/idle and not "
                    "archived), and working-stale suspects. Suspects are always "
                    "marked UNKNOWN: 以 screen/readback 为准, 不得断言 (Manager "
                    "status can be stale). Exit 0 on success, 1 on fetch/parse failure.",
        epilog="--check-terminated is accepted for compatibility; the "
               "terminated-not-archived category is always reported.")
    p_audit.add_argument("--prefix", default=None, metavar="P",
                         help="only sessions whose name (or id) starts with P")
    p_audit.add_argument("--check-terminated", "--terminated-not-archived",
                         action="store_true", dest="check_terminated",
                         help="also check terminated-but-not-archived sessions "
                              "(reported by default; kept for compatibility)")
    p_audit.set_defaults(handler=cmd_audit, func=cmd_audit)

    p_kill = sub.add_parser(
        "kill", parents=[common],
        help="archive+kill release by exact ID or --prefix (dry-run by default)",
        description="Plan or execute archive+kill per exact session ID. "
                    "With neither IDs nor --prefix, every session is enumerated "
                    "as a dry-run candidate; --execute requires a scope and verified ROOT/caller bindings. "
                    "Default is dry-run: prints each item's "
                    "id/name/status/running/archived and action "
                    "(archive+kill or SKIP+reason) and changes nothing "
                    "(with --sessions-file, makes zero am-bin calls). "
                    "With --execute each item is re-checked against fresh "
                    "sessions (only finished/dead/errored may be killed), "
                    "then archive -> readback archived=true -> kill -> "
                    "readback running=false AND dead. Protected: self=true, "
                    "main/main-*, hermes in name (case-insensitive), "
                    "status working/starting/waiting (exception: archived=true "
                    "with status=working plus --allow-working-archived, "
                    "labelled STALE_OVERRIDE), --keep IDs, and remote sessions "
                    "(id containing '::' or remote=true). No pkill, no state-DB edits.\n"
                    + KILL_FAILURE_TEXT,
        epilog="Examples: agent-manager-cli kill --prefix R8-TEST- ; "
               "agent-manager-cli kill abc123 --execute ; "
               "agent-manager-cli kill --prefix R8-TEST- --keep abc123 --execute --json")
    p_kill.add_argument("ids", nargs="*", metavar="ID",
                        help="exact session ID(s) to process")
    p_kill.add_argument("--prefix", default=None, metavar="P",
                        help="enumerate candidates whose name (or id) starts with P")
    p_kill.add_argument("--keep", action="append", default=None, metavar="ID",
                        help="protect this exact ID from kill (repeatable)")
    p_kill.add_argument("--execute", action="store_true",
                        help="actually archive+kill (default: dry-run plan only)")
    p_kill.add_argument("--allow-working-archived", action="store_true",
                        help="allow archived=true sessions stuck at status=working "
                             "(labelled STALE_OVERRIDE); screen/readback is ground truth")
    p_kill.set_defaults(handler=cmd_kill, func=cmd_kill)

    register_spawn_subparsers(sub, parents=[common])
    register_inbox_subparsers(sub, parents=[common])

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    args.json = bool(getattr(args, "json", False))
    args.sessions_file = getattr(args, "sessions_file", None)
    args.am_bin = getattr(args, "am_bin", None) or \
        os.environ.get("AGENT_MANAGER_BIN") or "agent-manager"

    handler = getattr(args, "handler", None) or getattr(args, "func", None)
    if not getattr(args, "command", None) or handler is None:
        parser.print_help(sys.stderr)
        return 2
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
