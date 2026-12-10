#!/usr/bin/env python3
"""agent-manager-cli: Agent Manager 会话运维单文件 CLI (R8-AMCLI W04 集成).

Single-file, standard-library-only CLI wrapping the local ``agent-manager``
binary, ``clipbridge/tools/spawn-worker.sh`` and read-only access to the
Manager ``state.db`` inbox queue.  Subcommands: ``audit``, ``kill``,
``spawn``, ``spawn-check``, ``spawn-resume``, ``poll-status``,
``inbox-count``, ``receive``.

Global options (accepted before or after the subcommand; if the same
global option is given both before and after the subcommand, the explicit
subcommand-level (later) value wins):

  --json                 machine-readable JSON output on stdout
  --sessions-file <path> load sessions from a JSON file (a list, or
                         {"sessions": [...]}) instead of calling am-bin;
                         takes priority for the initial listing (tests)
  --am-bin <path>        agent-manager executable (default:
                         $AGENT_MANAGER_BIN or "agent-manager")
  --version              print version

Spawn locator order for spawn-worker.sh: ``--spawn-worker`` >
``$AGENT_MANAGER_CLI_SPAWN_WORKER`` > ``$SPAWN_WORKER_SH`` >
``~/projects/clipbridge/tools/spawn-worker.sh`` > ``./tools/spawn-worker.sh``.
Each spawn command makes exactly one passthrough call (no retry, no sleep)
and forwards stdout, stderr and exit code unchanged.

``inbox-count`` / ``receive`` read ``session_inbox`` in the Manager
state.db (``--state-db`` > ``$AGENT_MANAGER_STATE_DB`` > default path).
``receive`` default is read-only peek; ``--claim`` atomically consumes
exactly one row (single CAS setting claimed_at and delivered_at to the
same time_ns(), irreversible).  Measured 2026-12-10 on this machine's
manager with a one-shot live row: after consumption the target session
went idle/finished without the marker ever entering its pane (two
screen reads, zero hits), the row was left field-for-field unchanged,
pending dropped to 0 and message-status derived "delivered" from
delivered_at; Prune timing and other manager versions untested.  It
never sets dropped_at/read_at, never deletes rows, never touches
body/fingerprint, never delivers by typing, never touches delivered rows.

Data source: ``<am-bin> sessions --json``.

Failure semantics for ``kill`` (also in ``kill --help``):

  * Archive first, then kill: ``archive <id>`` -> read back
    ``archived=true`` -> ``kill <id>`` -> read back ``running=false``/dead.
  * If archive fails (or its readback does not confirm), that item is NOT
    killed; the failure is recorded and remaining items still run.
  * If kill fails, the item stays archived so it can be resumed: re-running
    the same command re-processes only unfinished items.
  * Any failed item makes the final exit code 1; all-done/skipped exits 0.
  * Dry-run is the default: without ``--execute`` nothing is changed and,
    with ``--sessions-file``, no am-bin call is made at all.

Safety invariants (hard-coded): exact session IDs only (``--prefix`` only
enumerates candidates by name/id prefix, each then handled exactly);
protected sessions are always skipped (see ``protection_reason``); no
``pkill``, no Manager state-DB edits (inbox claim CAS excepted, see
``claim_oldest``), no name-pattern bulk kills.

Historical background: ``archive`` alone does not end the process, so
archived&&running sessions accumulated (117 live TUIs / ~15.9 GB measured
2026-12).  Manager status can also be stale (a stuck ``working`` flag on
an idle archived session), so ``audit`` and ``poll-status`` mark
working-stale suspects UNKNOWN and ``kill --execute`` re-checks fresh
state before acting.  ``poll-status`` is one-shot only: the fleet patrol
timer stays with the native OpenCode automation MCP (``automation=UNKNOWN``).
Idle-spin detection is out of scope.
"""

import argparse
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import quote

__version__ = "0.1.0"

TERMINATED = ("finished", "dead", "errored", "idle")
ACTIVE_PROTECTED = ("working", "starting", "waiting")
KNOWN_STATUSES = TERMINATED + ACTIVE_PROTECTED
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
        "running": bool(s.get("running")) if "running" in s else False,
        "archived": bool(s.get("archived")) if "archived" in s else False,
        "self": bool(s.get("self")) if "self" in s else False,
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
    except FileNotFoundError as exc:
        raise AmError("am-bin not found: %s (%s)" % (am_bin, exc))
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
    """Re-fetch before acting: am-bin first, sessions-file as fallback."""
    try:
        return fetch_sessions(am_bin)
    except AmError:
        if sessions_file:
            return load_sessions_file(sessions_file)
        raise


def find_row(rows, sid):
    for row in rows:
        if row["id"] == sid:
            return row
    return None


def _row_confirms(row, kind):
    if row is None:
        return False
    if kind == "archive":
        return row.get("archived") is True
    return row.get("running") is False or row.get("status") == "dead"


def verify_after(sessions_file, am_bin, sid, kind, cmd_data):
    """Readback confirmation: fresh sessions, then sessions-file, then the
    mutating command's own JSON output (only if it explicitly confirms)."""
    try:
        if _row_confirms(find_row(fetch_sessions(am_bin), sid), kind):
            return True
    except AmError:
        pass
    if sessions_file:
        try:
            if _row_confirms(find_row(load_sessions_file(sessions_file), sid), kind):
                return True
        except AmError:
            pass
    if isinstance(cmd_data, dict):
        payload = cmd_data.get("session") if isinstance(cmd_data.get("session"), dict) else cmd_data
        if kind == "archive" and payload.get("archived") is True:
            return True
        if kind == "kill" and (payload.get("running") is False or payload.get("status") == "dead"
                               or payload.get("killed") == sid or payload.get("killed") is True):
            return True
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
    if sid in keep_ids:
        return ("protected: --keep", False)
    if row.get("self"):
        return ("protected: self=true", False)
    if name == "main" or name.startswith("main-"):
        return ("protected: main/main-*", False)
    if "hermes" in name.lower():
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
    if row["status"] not in TERMINATED and not stale:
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
        # default; --execute still applies protections + terminated checks
        # per item). Prefer --prefix for scoped closeout runs.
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
    if row["status"] not in TERMINATED and not stale:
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
    try:
        rows = load_initial(args.sessions_file, args.am_bin)
    except AmError as exc:
        return emit_error(args, "kill", str(exc))

    keep_ids = set(args.keep or [])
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
            execute_item(item, args, keep_ids)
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
    "~/projects/clipbridge/tools/spawn-worker.sh > ./tools/spawn-worker.sh"
)


class SpawnWorkerNotFoundError(FileNotFoundError):
    """spawn-worker.sh was not found at any configured location."""


class SessionsLoadError(RuntimeError):
    """The sessions snapshot could not be loaded."""


def resolve_spawn_worker(explicit=None, environ=None, home=None, cwd=None):
    """Locate ``spawn-worker.sh`` in the fixed search order.

    Order: ``--spawn-worker`` value, ``AGENT_MANAGER_CLI_SPAWN_WORKER`` then
    ``SPAWN_WORKER_SH`` environment variables, ``~/projects/clipbridge/tools/spawn-worker.sh``, then
    ``./tools/spawn-worker.sh`` relative to the current directory.

    An explicitly configured value (parameter or environment) that does
    not point at an existing file is an error, never a silent fallback
    to a later candidate. ``environ``/``home``/``cwd`` are injectable for
    tests and for W04's single-file integration.
    """
    env = os.environ if environ is None else environ
    resolved_home = Path.home() if home is None else Path(home)
    resolved_cwd = Path.cwd() if cwd is None else Path(cwd)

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
        resolved_cwd / "tools/spawn-worker.sh",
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
            "~/projects/clipbridge/tools/spawn-worker.sh, then "
            "./tools/spawn-worker.sh relative to cwd"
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

# 管理器二进制内自带 SQL（ROOT 提取，本文件复核 schema 一致）。
_COUNT_SQL = (
    "SELECT COUNT(*) FROM session_inbox "
    "WHERE session_id = ? AND delivered_at = 0"
)
_SELECT_OLDEST_SQL = (
    "SELECT id, sender_id, sender_name, sent_at, claimed_at, body "
    "FROM session_inbox "
    "WHERE session_id = ? AND delivered_at = 0 "
    "ORDER BY id ASC LIMIT 1"
)
# --claim 原子消耗：选最旧未领取 pending（delivered_at=0 且 claimed_at=0）。
_SELECT_OLDEST_CLAIMABLE_SQL = (
    "SELECT id, sender_id, sender_name, sent_at, claimed_at, body "
    "FROM session_inbox "
    "WHERE session_id = ? AND delivered_at = 0 AND claimed_at = 0 "
    "ORDER BY id ASC LIMIT 1"
)
# 单条 CAS：把管理器已证实的 claim 守卫（claimed_at=? 未领取未投递才可置）
# 与投递完成置 delivered_at 合并为一次原子消耗（用户拍板）。claimed_at 与
# delivered_at 写同一 now_ns；禁止写 dropped_at/read_at（保持 0）。
# 2026-12-10 实弹（一次性会话行 3385）：消耗后标记未进 pane、行未被改动，
# 结论见 _PEEK_TEXT。
_CLAIM_SQL = (
    "UPDATE session_inbox SET claimed_at = ?, delivered_at = ? "
    "WHERE id = ? AND claimed_at = 0 AND delivered_at = 0"
)
_SCHEMA_SQL = (
    "SELECT name FROM sqlite_master "
    "WHERE type = 'table' AND name = 'session_inbox'"
)
_REQUIRED_COLUMNS = {
    "id",
    "session_id",
    "sender_id",
    "sender_name",
    "body",
    "fingerprint",
    "sent_at",
    "claimed_at",
    "delivered_at",
    "read_at",
    "dropped_at",
}

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CLAIM_LOST = 3

_DEFAULT_STATE_DB = Path("~/.config/agent-manager/state.db")

_EXIT_CODES_TEXT = """\
退出码：0=成功（含无 pending 的 empty=true、计数为 0）；
1=状态库缺失/schema 不含 session_inbox/数据库错误；
2=参数用法错误（argparse）；
3=CLAIM_LOST（仅 receive --claim：最旧可领取 pending 行的 CAS 未命中
（已被他人 claim），已 ROLLBACK，未重试、未碰下一条）。"""

_PEEK_TEXT = """\
默认 peek 只读：本命令不写库、消息未被消耗（consumed=false），
管理器仍可能原生投递该条。--claim 才原子消耗一条：单事务
BEGIN IMMEDIATE（busy_timeout=5000）内选最旧未领取 pending 行
（delivered_at=0 且 claimed_at=0，ORDER BY id LIMIT 1），执行单条 CAS：
SET claimed_at=delivered_at=time.time_ns()（同一时刻），
WHERE id=? AND claimed_at=0 AND delivered_at=0。成功 consumed=true，
该行退出 pending，管理器 Prune 后续自然删已投递旧行；CAS 失败输出
CLAIM_LOST 并以退出码 3 退出（回滚，不重试、不碰下一条）；
无可领取 pending 时退出码 0 且 empty=true。
不可逆边界：--claim 直接置 claimed+delivered 消耗一条，无法撤销。
实测结论（2026-12-10 本机管理器，一次性会话行 3385）：消耗后目标会话
结束长任务并终结，标记从未进 pane（两次读屏出现次数均为 0），该行
逐字段未被管理器改动，pending 归零，message-status 由 delivered_at
派生为 delivered。Prune 最终删除时机未实测，其他管理器版本未测。
本命令禁止写
dropped_at/read_at、禁止修改 body/fingerprint、禁止 DELETE 任何行、
禁止代投递打字、禁止动 delivered_at!=0 的已投递行。"""

_COUNT_TEXT = """\
只读计数：用管理器原查询统计 delivered_at=0 的 pending 行数
（已 claim 但未 delivered 仍算 pending）。本命令从不写库。"""


class _DbError(Exception):
    """状态库缺失、schema 不符或数据库错误（退出码 1）。"""


def resolve_state_db(explicit=None):
    """解析状态库路径：--state-db > $AGENT_MANAGER_STATE_DB > 默认路径。"""
    if explicit:
        return Path(explicit).expanduser()
    env_value = os.environ.get("AGENT_MANAGER_STATE_DB")
    if env_value:
        return Path(env_value).expanduser()
    return _DEFAULT_STATE_DB.expanduser()


def _ensure_db_file(db_path):
    if not db_path.is_file():
        raise _DbError(f"state_db not found: {db_path}")


def _ro_connect(db_path):
    """只读打开（mode=ro URI，不创建新库）并核对 schema。"""
    _ensure_db_file(db_path)
    uri = "file:" + quote(str(db_path.resolve()), safe="/") + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise _DbError(f"cannot open state_db read-only: {db_path} ({exc})") from exc
    try:
        row = con.execute(_SCHEMA_SQL).fetchone()
        if row is None:
            raise _DbError(
                f"session_inbox table not found in state_db: {db_path}"
            )
        columns = {
            r[1] for r in con.execute("PRAGMA table_info(session_inbox)")
        }
        missing = sorted(_REQUIRED_COLUMNS - columns)
        if missing:
            raise _DbError(
                "session_inbox missing columns "
                f"{','.join(missing)} in state_db: {db_path}"
            )
    except _DbError:
        con.close()
        raise
    except sqlite3.Error as exc:
        con.close()
        raise _DbError(f"cannot read schema of state_db: {db_path} ({exc})") from exc
    return con


def _row_to_dict(row):
    return {
        "id": row[0],
        "sender_id": row[1],
        "sender_name": row[2],
        "sent_at": row[3],
        "claimed_at": row[4],
        "body": row[5],
    }


def count_pending(db_path, session_id):
    """只读返回该会话 pending 数（delivered_at=0，管理器原口径）。"""
    con = _ro_connect(db_path)
    try:
        row = con.execute(_COUNT_SQL, (session_id,)).fetchone()
        return int(row[0])
    except sqlite3.Error as exc:
        raise _DbError(f"count failed: {exc}") from exc
    finally:
        con.close()


def peek_oldest(db_path, session_id):
    """只读返回最旧一条 pending（dict），无则 None。不写库。"""
    con = _ro_connect(db_path)
    try:
        row = con.execute(_SELECT_OLDEST_SQL, (session_id,)).fetchone()
        return _row_to_dict(row) if row is not None else None
    except sqlite3.Error as exc:
        raise _DbError(f"peek failed: {exc}") from exc
    finally:
        con.close()


def claim_oldest(db_path, session_id):
    """恰好执行一次原子消耗（claim+delivered 同置一条）。

    返回 (status, row_dict_or_None, attempted_id_or_None)，
    status 为 "claimed" / "empty" / "claim_lost"。
    先以只读连接核对 schema，再读写连接在 BEGIN IMMEDIATE 事务内
    选最旧未领取 pending（delivered_at=0 且 claimed_at=0）并执行单条
    CAS（claimed_at 与 delivered_at 写同一 now_ns）；不重试，
    不写 dropped_at/read_at，不动已投递行。
    """
    # 第一阶段：只读核对 schema（含 session_inbox 与必需列）。
    con_ro = _ro_connect(db_path)
    con_ro.close()

    _ensure_db_file(db_path)
    try:
        con = sqlite3.connect(
            str(db_path.resolve()), timeout=5.0, isolation_level=None
        )
    except sqlite3.Error as exc:
        raise _DbError(
            f"cannot open state_db for claim: {db_path} ({exc})"
        ) from exc
    try:
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(_SELECT_OLDEST_CLAIMABLE_SQL, (session_id,)).fetchone()
        if row is None:
            con.execute("ROLLBACK")
            return "empty", None, None
        attempted_id = row[0]
        now_ns = time.time_ns()
        cur = con.execute(_CLAIM_SQL, (now_ns, now_ns, attempted_id))
        if cur.rowcount == 1:
            con.execute("COMMIT")
            result = _row_to_dict(row)
            result["claimed_at"] = now_ns
            result["delivered_at"] = now_ns
            return "claimed", result, attempted_id
        # rowcount != 1：该行已被他人 claim，CAS 未命中。
        con.execute("ROLLBACK")
        return "claim_lost", None, attempted_id
    except sqlite3.Error as exc:
        try:
            if con.in_transaction:
                con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise _DbError(f"claim failed: {exc}") from exc
    finally:
        con.close()


def _fail(message):
    print(f"error: {message}", file=sys.stderr)
    return EXIT_ERROR


def _cmd_inbox_count(args):
    db_path = resolve_state_db(getattr(args, "state_db", None))
    try:
        pending = count_pending(db_path, args.session_id)
    except _DbError as exc:
        return _fail(str(exc))
    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "session_id": args.session_id,
                    "pending": pending,
                    "state_db": str(db_path),
                },
                ensure_ascii=False,
            )
        )
    else:
        print(
            f"session_id={args.session_id} pending={pending} "
            f"state_db={db_path}"
        )
    return EXIT_OK


def _print_row_human(row, consumed, mode):
    print(f"id={row['id']}")
    print(f"sender_id={row['sender_id']}")
    print(f"sender_name={row['sender_name']}")
    print(f"sent_at={row['sent_at']}")
    print(f"claimed_at={row['claimed_at']}")
    print(f"consumed={'true' if consumed else 'false'}")
    print(f"mode={mode}")
    if mode == "peek":
        print(
            "note=peek only; not consumed; "
            "manager may still deliver this message natively"
        )
    else:
        print(
            "note=consumed via atomic CAS (claimed_at and delivered_at "
            "set to the same time_ns); irreversible; measured 2026-12-10 "
            "on this machine: manager did not re-deliver the consumed "
            "row; other versions untested"
        )
    print(f"body={row['body']}")


def _receive_payload(session_id, db_path, mode, row, consumed):
    if row is None:
        return {
            "session_id": session_id,
            "empty": True,
            "consumed": False,
            "mode": mode,
            "id": None,
            "sender_id": None,
            "sender_name": None,
            "sent_at": None,
            "claimed_at": None,
            "body": None,
            "state_db": str(db_path),
        }
    return {
        "session_id": session_id,
        "empty": False,
        "consumed": consumed,
        "mode": mode,
        "id": row["id"],
        "sender_id": row["sender_id"],
        "sender_name": row["sender_name"],
        "sent_at": row["sent_at"],
        "claimed_at": row["claimed_at"],
        "body": row["body"],
        "state_db": str(db_path),
    }


def _cmd_receive(args):
    db_path = resolve_state_db(getattr(args, "state_db", None))
    use_json = bool(getattr(args, "json", False))
    mode = "claim" if args.claim else "peek"
    try:
        if not args.claim:
            row = peek_oldest(db_path, args.session_id)
            if row is None:
                if use_json:
                    print(
                        json.dumps(
                            _receive_payload(
                                args.session_id, db_path, mode, None, False
                            ),
                            ensure_ascii=False,
                        )
                    )
                else:
                    print(
                        f"empty=true session_id={args.session_id} "
                        f"consumed=false mode={mode}"
                    )
                return EXIT_OK
            if use_json:
                print(
                    json.dumps(
                        _receive_payload(
                            args.session_id, db_path, mode, row, False
                        ),
                        ensure_ascii=False,
                    )
                )
            else:
                _print_row_human(row, consumed=False, mode=mode)
            return EXIT_OK

        status, row, attempted_id = claim_oldest(db_path, args.session_id)
        if status == "empty":
            if use_json:
                print(
                    json.dumps(
                        _receive_payload(
                            args.session_id, db_path, mode, None, False
                        ),
                        ensure_ascii=False,
                    )
                )
            else:
                print(
                    f"empty=true session_id={args.session_id} "
                    f"consumed=false mode={mode}"
                )
            return EXIT_OK
        if status == "claim_lost":
            if use_json:
                print(
                    json.dumps(
                        {
                            "session_id": args.session_id,
                            "empty": False,
                            "consumed": False,
                            "mode": mode,
                            "status": "CLAIM_LOST",
                            "claim_lost": True,
                            "id": attempted_id,
                            "state_db": str(db_path),
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                print("CLAIM_LOST")
                print(f"session_id={args.session_id}")
                print(f"id={attempted_id}")
                print("consumed=false")
                print(f"mode={mode}")
                print(
                    "note=oldest claimable pending row CAS missed "
                    "(already claimed); rolled back, no retry, "
                    "next row untouched"
                )
            return EXIT_CLAIM_LOST
        # status == "claimed"
        if use_json:
            print(
                json.dumps(
                    _receive_payload(
                        args.session_id, db_path, mode, row, True
                    ),
                    ensure_ascii=False,
                )
            )
        else:
            _print_row_human(row, consumed=True, mode=mode)
        return EXIT_OK
    except _DbError as exc:
        return _fail(str(exc))


def register_inbox_subparsers(subparsers, parents=None):
    """把 inbox-count 与 receive 两个子命令注册到给定的 subparsers 上。

    ``parents`` 非空（W04 顶层集成）时 --json 由全局 common 提供，不重复定义。
    """
    parents = parents or []
    p_count = subparsers.add_parser(
        "inbox-count",
        parents=parents,
        help="Count pending session_inbox messages for a session (read-only)",
        description="只读计数某会话 session_inbox 中 pending（delivered_at=0）行数。",
        epilog=_COUNT_TEXT + "\n" + _EXIT_CODES_TEXT,
    )
    p_count.add_argument("session_id", help="目标会话 ID")
    p_count.add_argument(
        "--state-db",
        default=None,
        metavar="PATH",
        help=(
            "state.db 路径（默认按 "
            "--state-db > $AGENT_MANAGER_STATE_DB > "
            "~/.config/agent-manager/state.db 解析；缺库报错退出 1，"
            "不创建新库）"
        ),
    )
    if not parents:
        p_count.add_argument(
            "--json",
            action="store_true",
            help="以 JSON 输出 {session_id, pending, state_db}",
        )
    p_count.set_defaults(func=_cmd_inbox_count, handler=_cmd_inbox_count)

    p_recv = subparsers.add_parser(
        "receive",
        parents=parents,
        help="Peek (default) or atomically consume the oldest pending message",
        description=(
            "取某会话最旧一条 pending 消息（ORDER BY id ASC LIMIT 1）。"
            "默认只读 peek；--claim 原子消耗一条（同置 claimed+delivered）。"
        ),
        epilog=_PEEK_TEXT + "\n" + _EXIT_CODES_TEXT,
    )
    p_recv.add_argument("session_id", help="目标会话 ID")
    p_recv.add_argument(
        "--state-db",
        default=None,
        metavar="PATH",
        help=(
            "state.db 路径（默认按 "
            "--state-db > $AGENT_MANAGER_STATE_DB > "
            "~/.config/agent-manager/state.db 解析；缺库报错退出 1，"
            "不创建新库）"
        ),
    )
    if not parents:
        p_recv.add_argument(
            "--json",
            action="store_true",
            help="以 JSON 输出（含 consumed/empty 与消息字段）",
        )
    p_recv.add_argument(
        "--claim",
        action="store_true",
        help=(
            "原子消耗最旧一条未领取 pending（CAS 同置 claimed_at 与 "
            "delivered_at，不可逆）；不带此项时为只读 peek，不消耗消息"
        ),
    )
    p_recv.set_defaults(func=_cmd_receive, handler=_cmd_receive)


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
               "$SPAWN_WORKER_SH > ~/projects/clipbridge/tools/spawn-worker.sh > "
               "./tools/spawn-worker.sh.")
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
                    "as a candidate (prefer --prefix for scoped runs). "
                    "Default is dry-run: prints each item's "
                    "id/name/status/running/archived and action "
                    "(archive+kill or SKIP+reason) and changes nothing "
                    "(with --sessions-file, makes zero am-bin calls). "
                    "With --execute each item is re-checked against fresh "
                    "sessions (only finished/dead/errored/idle may be killed), "
                    "then archive -> readback archived=true -> kill -> "
                    "readback running=false/dead. Protected: self=true, "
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
