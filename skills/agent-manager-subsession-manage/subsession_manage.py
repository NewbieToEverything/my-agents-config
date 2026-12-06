#!/usr/bin/env python3
"""Safely stop explicitly selected Agent Manager sessions.

The worker only uses the official `agent-manager kill` command.  It never
matches process names, never kills a tmux server, and never touches a session
that is working, is the caller, or is named like a main session.

The request list lives in SQLite.  `arm` schedules one transient user
systemd-run job; while requests remain, that job schedules the next one-shot
run and then exits.  When the list is empty, no timer or worker remains.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

DEFAULT_DB = Path(os.environ.get(
    "SUBSESSION_MANAGE_DB",
    "~/.local/state/agent-manager/agent-manager-subsession-manage/requests.db",
)).expanduser()
DEFAULT_MANAGER = os.environ.get("SUBSESSION_MANAGE_MANAGER", "~/.local/bin/agent-manager")
DEFAULT_SCHEDULER = os.environ.get("SUBSESSION_MANAGE_SCHEDULER", "systemd-run")
MAIN_PREFIX = "main"


def now() -> float:
    return time.time()


def iso(value: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(value))


def jprint(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def db_path(value: str | None) -> Path:
    return Path(value).expanduser() if value else DEFAULT_DB


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            agent_session_id TEXT,
            name TEXT,
            reason TEXT NOT NULL,
            requested_by TEXT,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            state TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at REAL NOT NULL DEFAULT 0,
            allow_starting INTEGER NOT NULL DEFAULT 0,
            archive INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            result TEXT,
            updated_at REAL NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_open_request
            ON requests(session_id) WHERE state IN ('pending', 'processing');
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS protected (
            session_id TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        """
    )
    return con


def log_line(con: sqlite3.Connection, event: str, **fields: object) -> None:
    row = {"event": event, "at": iso(now()), **fields}
    path = Path(con.execute("PRAGMA database_list").fetchone()[2]).parent / "subsession.log"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    os.chmod(path, 0o600)


def manager_sessions(manager: str) -> list[dict]:
    manager = str(Path(manager).expanduser())
    result = subprocess.run(
        [manager, "sessions", "--json"],
        capture_output=True, text=True, timeout=20,
    )
    if result.returncode:
        raise RuntimeError(
            f"agent-manager sessions failed ({result.returncode}): "
            f"{(result.stderr or result.stdout).strip()[-500:]}"
        )
    payload = json.loads(result.stdout)
    if not isinstance(payload, list):
        raise RuntimeError("agent-manager sessions returned non-list JSON")
    return [row for row in payload if isinstance(row, dict)]


def find_session(rows: list[dict], session_id: str) -> dict | None:
    for row in rows:
        if row.get("id") == session_id:
            return row
    return None


def static_protected(row: dict) -> str | None:
    """Protections that do not depend on mutable local state."""
    tool = str(row.get("tool") or "").lower()
    name = str(row.get("name") or "")
    if "hermes" in tool or "hermes" in name.lower():
        return "hermes-excluded"
    session_id = str(row.get("id") or "")
    if "::" in session_id or row.get("host"):
        return "remote-session"
    if row.get("self"):
        return "self"
    if row.get("group") == "main":
        return "main-group"
    if name == MAIN_PREFIX or name.startswith(MAIN_PREFIX + "-"):
        return "main-session"
    return None


def protected_reason(con: sqlite3.Connection, row: dict) -> str | None:
    reason = static_protected(row)
    if reason:
        return reason
    stored = con.execute(
        "SELECT reason FROM protected WHERE session_id = ?",
        (str(row.get("id") or ""),),
    ).fetchone()
    return "protected:" + stored["reason"] if stored else None


def refresh_protected(con: sqlite3.Connection, rows: list[dict]) -> None:
    """Persist automatically detected main/self IDs so a later rename cannot evade them."""
    for row in rows:
        reason = static_protected(row)
        if reason in {"self", "main-session", "main-group"}:
            con.execute(
                "INSERT OR IGNORE INTO protected(session_id, reason, created_at) VALUES (?, ?, ?)",
                (str(row.get("id") or ""), reason, now()),
            )
    con.commit()


def eligible(row: dict, allow_starting: bool) -> tuple[bool, str]:
    status = str(row.get("status") or "unknown")
    if status == "working":
        return False, "working"
    if status == "starting" and not allow_starting:
        return False, "starting"
    if status in {"idle", "finished", "dead"}:
        return True, status
    if status == "starting" and allow_starting:
        return True, status
    return False, "status:" + status


def add_request(con: sqlite3.Connection, args: argparse.Namespace) -> int:
    rows = manager_sessions(args.manager)
    refresh_protected(con, rows)
    row = find_session(rows, args.session)
    if row is None:
        jprint({"ok": False, "error": "unknown-session", "session": args.session})
        return 2
    reason = protected_reason(con, row)
    if reason == "hermes-excluded":
        jprint({"ok": False, "error": "hermes-excluded", "session": args.session})
        return 2
    if reason == "remote-session":
        jprint({"ok": False, "error": "remote-session", "session": args.session})
        return 2
    if reason:
        jprint({"ok": False, "error": "protected", "detail": reason, "session": args.session})
        return 2
    status = str(row.get("status") or "")
    if status == "working":
        jprint({"ok": False, "error": "working", "session": args.session})
        return 2
    if status == "starting" and not args.allow_starting:
        jprint({"ok": False, "error": "starting-needs-allow-starting", "session": args.session})
        return 2
    if status not in {"idle", "finished", "dead", "starting"}:
        jprint({"ok": False, "error": "unsupported-status", "status": status, "session": args.session})
        return 2
    created = now()
    expires = created + max(60, args.ttl)
    try:
        cur = con.execute(
            """INSERT INTO requests
               (session_id, agent_session_id, name, reason, requested_by,
                created_at, expires_at, state, allow_starting, archive, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)""",
            (args.session, row.get("agent_session_id"), row.get("name"), args.reason,
             args.requested_by, created, expires, int(args.allow_starting),
             int(args.archive), created),
        )
        con.commit()
    except sqlite3.IntegrityError:
        jprint({"ok": False, "error": "already-pending", "session": args.session})
        return 2
    request_id = int(cur.lastrowid)
    jprint({"ok": True, "request_id": request_id, "session": args.session,
            "name": row.get("name"), "status": status, "expires_at": iso(expires)})
    return 0


def list_requests(con: sqlite3.Connection, args: argparse.Namespace) -> int:
    rows = con.execute("SELECT * FROM requests ORDER BY id DESC LIMIT ?", (args.limit,)).fetchall()
    payload = []
    for row in rows:
        payload.append({
            "request_id": row["id"], "session": row["session_id"],
            "name": row["name"], "state": row["state"], "reason": row["reason"],
            "requested_by": row["requested_by"], "attempts": row["attempts"],
            "created_at": iso(row["created_at"]), "expires_at": iso(row["expires_at"]),
            "last_error": row["last_error"], "result": row["result"],
        })
    if args.json:
        jprint(payload)
    else:
        for item in payload:
            print(f'{item["request_id"]:4} {item["session"]:12} {item["state"]:10} '
                  f'{item["name"] or "":24} {item["reason"]}')
    return 0


def cancel_request(con: sqlite3.Connection, args: argparse.Namespace) -> int:
    cur = con.execute(
        "UPDATE requests SET state='cancelled', updated_at=? WHERE session_id=? "
        "AND state IN ('pending','processing')",
        (now(), args.session),
    )
    con.commit()
    jprint({"ok": bool(cur.rowcount), "cancelled": cur.rowcount, "session": args.session})
    return 0 if cur.rowcount else 2


def protect_request(con: sqlite3.Connection, args: argparse.Namespace, remove: bool = False) -> int:
    session_id = args.session.strip()
    if not session_id:
        jprint({"ok": False, "error": "empty-session"})
        return 2
    if remove:
        cur = con.execute("DELETE FROM protected WHERE session_id = ?", (session_id,))
    else:
        con.execute(
            "INSERT INTO protected(session_id, reason, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET reason=excluded.reason",
            (session_id, args.reason, now()),
        )
        cur = True
    con.commit()
    jprint({"ok": True, "session": session_id, "protected": not remove,
            "removed": bool(cur.rowcount) if remove else None})
    return 0


def manager_kill(manager: str, session_id: str, timeout: int = 20) -> tuple[bool, str]:
    manager = str(Path(manager).expanduser())
    result = subprocess.run(
        [manager, "kill", session_id, "--json"],
        capture_output=True, text=True, timeout=timeout,
    )
    output = (result.stdout or result.stderr).strip()
    if result.returncode:
        return False, output[-1000:]
    return True, output[-1000:]


def manager_archive(manager: str, session_id: str) -> tuple[bool, str]:
    manager = str(Path(manager).expanduser())
    result = subprocess.run(
        [manager, "archive", session_id, "--json"],
        capture_output=True, text=True, timeout=20,
    )
    output = (result.stdout or result.stderr).strip()
    return result.returncode == 0, output[-1000:]


def archive_sessions(con: sqlite3.Connection, args: argparse.Namespace) -> int:
    """Stop (when requested) and archive explicitly listed completed child sessions."""
    try:
        sessions = manager_sessions(args.manager)
    except Exception as error:  # noqa: BLE001
        jprint({"ok": False, "error": "manager-unavailable", "detail": str(error)})
        return 2
    refresh_protected(con, sessions)
    results = []
    for session_id in args.session:
        row = find_session(sessions, session_id)
        if row is None:
            results.append({"session": session_id, "ok": False, "error": "unknown-session"})
            continue
        if row.get("archived"):
            results.append({"session": session_id, "ok": True, "skipped": "already-archived"})
            continue
        reason = protected_reason(con, row)
        if reason:
            results.append({"session": session_id, "ok": False, "error": "protected", "detail": reason})
            continue
        status = str(row.get("status") or "")
        if status not in {"finished", "dead", "idle"}:
            results.append({"session": session_id, "ok": False, "error": "not-finished", "status": status})
            continue
        if status == "idle" and not args.kill_if_running:
            results.append({"session": session_id, "ok": False, "error": "idle-needs-kill-if-running"})
            continue
        if row.get("running") and not args.kill_if_running:
            results.append({"session": session_id, "ok": False, "error": "running-needs-kill-if-running"})
            continue
        killed = False
        if row.get("running"):
            killed, detail = manager_kill(args.manager, session_id)
            if not killed:
                results.append({"session": session_id, "ok": False, "error": "kill-failed", "detail": detail})
                continue
            try:
                after = find_session(manager_sessions(args.manager), session_id)
            except Exception as error:  # noqa: BLE001
                results.append({"session": session_id, "ok": False, "error": "post-kill-check-failed",
                                "detail": str(error)})
                continue
            if after is not None and after.get("running"):
                results.append({"session": session_id, "ok": False, "error": "still-running"})
                continue
        ok, detail = manager_archive(args.manager, session_id)
        results.append({"session": session_id, "ok": ok, "killed": killed, "detail": detail})
        log_line(con, "archive", session=session_id, ok=ok, killed=killed)
    jprint({"ok": all(item["ok"] for item in results), "results": results})
    return 0 if all(item["ok"] for item in results) else 2


def schedule_run(script: str, args: argparse.Namespace, delay: int) -> tuple[bool, str]:
    unit = "agent-manager-subsession-manage-" + uuid.uuid4().hex[:12]
    command = [
        args.scheduler, "--user", "--collect", f"--unit={unit}",
        "--timer-property=AccuracySec=1s",
        f"--on-active={max(1, delay)}s", "--service-type=oneshot", "--",
        sys.executable, script,
        "--manager", args.manager, "--db", str(args.db),
        "--scheduler", args.scheduler,
        "run", "--once", "--max", str(args.max),
        "--schedule-next", "--interval", str(args.interval),
        "--retry-delay", str(getattr(args, "retry_delay", 60)),
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    output = (result.stdout or result.stderr).strip()
    return result.returncode == 0, output[-1000:]


def arm(con: sqlite3.Connection, script: str, args: argparse.Namespace) -> int:
    pending = con.execute("SELECT COUNT(*) FROM requests WHERE state='pending'").fetchone()[0]
    if pending == 0:
        jprint({"ok": True, "armed": False, "pending": 0, "detail": "queue empty"})
        return 0
    ok, output = schedule_run(script, args, args.delay)
    jprint({"ok": ok, "armed": ok, "pending": pending, "detail": output})
    return 0 if ok else 2


def process_request(con: sqlite3.Connection, args: argparse.Namespace,
                    request: sqlite3.Row, sessions: list[dict]) -> str:
    session_id = request["session_id"]
    row = find_session(sessions, session_id)
    if row is None:
        con.execute("UPDATE requests SET state='done', result='already-absent', updated_at=? WHERE id=?",
                    (now(), request["id"]))
        con.commit()
        log_line(con, "absent", request=request["id"], session=session_id)
        return "absent"
    if request["agent_session_id"] and row.get("agent_session_id") != request["agent_session_id"]:
        con.execute("UPDATE requests SET state='refused', last_error='identity-changed', updated_at=? WHERE id=?",
                    (now(), request["id"]))
        con.commit()
        log_line(con, "refused", request=request["id"], session=session_id, detail="identity-changed")
        return "identity-changed"
    reason = protected_reason(con, row)
    if reason:
        con.execute("UPDATE requests SET state='refused', last_error=?, updated_at=? WHERE id=?",
                    (reason, now(), request["id"]))
        con.commit()
        log_line(con, "refused", request=request["id"], session=session_id, detail=reason)
        return "refused:" + reason
    ok, detail = eligible(row, bool(request["allow_starting"]))
    if not ok:
        # Working/starting/protected sessions are rechecked later, never killed now.
        con.execute(
            "UPDATE requests SET state='pending', next_attempt_at=?, last_error=?, updated_at=? WHERE id=?",
            (now() + args.retry_delay, detail, now(), request["id"]),
        )
        con.commit()
        log_line(con, "deferred", request=request["id"], session=session_id, detail=detail)
        return "deferred:" + detail
    if args.dry_run:
        log_line(con, "dry-run", request=request["id"], session=session_id,
                 status=row.get("status"), running=row.get("running"))
        return "would-kill"
    con.execute("UPDATE requests SET state='processing', attempts=attempts+1, updated_at=? WHERE id=?",
                (now(), request["id"]))
    con.commit()
    if row.get("running") is False or row.get("status") == "dead":
        if request["archive"]:
            archived, archive_detail = manager_archive(args.manager, session_id)
            if not archived:
                log_line(con, "archive-error", request=request["id"], session=session_id,
                         detail=archive_detail)
        con.execute("UPDATE requests SET state='done', result='already-stopped', updated_at=? WHERE id=?",
                    (now(), request["id"]))
        con.commit()
        log_line(con, "already-stopped", request=request["id"], session=session_id)
        return "already-stopped"
    killed, detail = manager_kill(args.manager, session_id)
    # Re-read the exact row; a failed kill may be because the process just exited.
    post_ok = True
    try:
        after = find_session(manager_sessions(args.manager), session_id)
    except Exception as error:  # noqa: BLE001
        after = None
        post_ok = False
        detail = f"{detail}; post-check: {error}"
    stopped = post_ok and (after is None or after.get("running") is False
                            or after.get("status") == "dead")
    if killed or stopped:
        archive_ok = True
        archive_detail = "not-requested"
        if request["archive"]:
            archive_ok, archive_detail = manager_archive(args.manager, session_id)
        result = "killed" if killed else "stopped-after-failed-kill"
        con.execute("UPDATE requests SET state='done', result=?, last_error=?, updated_at=? WHERE id=?",
                    (result, None if archive_ok else "archive:" + archive_detail, now(), request["id"]))
        con.commit()
        log_line(con, "done", request=request["id"], session=session_id, result=result,
                 detail=detail if not killed else "")
        return result
    attempts = int(request["attempts"]) + 1
    state = "failed" if attempts >= args.max_attempts else "pending"
    con.execute(
        "UPDATE requests SET state=?, attempts=?, next_attempt_at=?, last_error=?, updated_at=? WHERE id=?",
        (state, attempts, now() + args.retry_delay, detail, now(), request["id"]),
    )
    con.commit()
    log_line(con, "kill-error", request=request["id"], session=session_id,
             attempts=attempts, state=state, detail=detail)
    return "error:" + detail


def run_once(con: sqlite3.Connection, script: str, args: argparse.Namespace) -> int:
    lock_path = Path(args.db).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(lock_path.parent, 0o700)
    with lock_path.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            jprint({"ok": True, "busy": True, "detail": "another worker holds the lock"})
            return 0
        current = now()
        con.execute("UPDATE requests SET state='expired', updated_at=? "
                    "WHERE state='pending' AND expires_at <= ?", (current, current))
        # Recover a worker that died while a request was marked processing.
        con.execute("UPDATE requests SET state='pending', next_attempt_at=?, updated_at=? "
                    "WHERE state='processing' AND updated_at < ?",
                    (current, current, current - 300))
        con.commit()
        rows = con.execute(
            "SELECT * FROM requests WHERE state='pending' AND next_attempt_at <= ? "
            "ORDER BY id LIMIT ?", (current, args.max),
        ).fetchall()
        if not rows:
            remaining = con.execute(
                "SELECT COUNT(*) FROM requests WHERE state='pending'").fetchone()[0]
            scheduled = False
            if remaining and args.schedule_next and not args.dry_run:
                scheduled, output = schedule_run(script, args, args.interval)
                if not scheduled:
                    log_line(con, "schedule-error", detail=output)
            jprint({"ok": True, "processed": 0, "pending": remaining,
                    "scheduled": scheduled})
            log_line(con, "idle", pending=remaining, scheduled=scheduled)
            return 0
        try:
            sessions = manager_sessions(args.manager)
        except Exception as error:  # noqa: BLE001
            jprint({"ok": False, "error": "manager-unavailable", "detail": str(error)})
            log_line(con, "manager-unavailable", detail=str(error))
            if args.schedule_next:
                schedule_run(script, args, args.interval)
            return 2
        refresh_protected(con, sessions)
        results = []
        for request in rows:
            results.append({"request": request["id"], "session": request["session_id"],
                            "result": process_request(con, args, request, sessions)})
        remaining = con.execute(
            "SELECT COUNT(*) FROM requests WHERE state='pending'").fetchone()[0]
        scheduled = False
        if remaining and args.schedule_next and not args.dry_run:
            scheduled, output = schedule_run(script, args, args.interval)
            if not scheduled:
                log_line(con, "schedule-error", detail=output)
        jprint({"ok": True, "processed": len(results), "pending": remaining,
                "scheduled": scheduled, "results": results})
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(DEFAULT_DB), help="request database")
    parser.add_argument("--manager", default=DEFAULT_MANAGER, help="agent-manager binary")
    parser.add_argument("--scheduler", default=DEFAULT_SCHEDULER, help="systemd-run binary")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="add one explicit session request")
    add.add_argument("--session", required=True)
    add.add_argument("--reason", required=True)
    add.add_argument("--requested-by", default=os.environ.get("AGENT_MANAGER_SESSION_ID", "unknown"))
    add.add_argument("--ttl", type=int, default=900, help="seconds before the request expires")
    add.add_argument("--allow-starting", action="store_true",
                     help="allow a stuck starting session; never allows working")
    add.add_argument("--archive", action="store_true", help="archive after a successful stop")

    listing = sub.add_parser("list", help="show requests")
    listing.add_argument("--limit", type=int, default=50)
    listing.add_argument("--json", action="store_true")

    cancel = sub.add_parser("cancel", help="cancel a pending request")
    cancel.add_argument("--session", required=True)

    archive = sub.add_parser("archive", help="archive explicitly listed completed child sessions")
    archive.add_argument("--session", action="append", required=True,
                         help="finished/dead/idle session ID; repeat for multiple sessions")
    archive.add_argument("--kill-if-running", action="store_true",
                         help="stop an idle/finished running process before archiving")

    protect = sub.add_parser("protect", help="permanently protect a session ID")
    protect.add_argument("--session", required=True)
    protect.add_argument("--reason", default="explicit")

    unprotect = sub.add_parser("unprotect", help="remove an explicit protection")
    unprotect.add_argument("--session", required=True)

    run = sub.add_parser("run", help="process pending requests once")
    run.add_argument("--once", action="store_true", help="process once and exit")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--schedule-next", action="store_true",
                     help="schedule another one-shot run only while requests remain")
    run.add_argument("--max", type=int, default=3)
    run.add_argument("--max-attempts", type=int, default=6)
    run.add_argument("--retry-delay", type=int, default=60)
    run.add_argument("--interval", type=int, default=30)

    arm_parser = sub.add_parser("arm", help="schedule one transient worker run")
    arm_parser.add_argument("--delay", type=int, default=10)
    arm_parser.add_argument("--max", type=int, default=3)
    arm_parser.add_argument("--interval", type=int, default=30)
    arm_parser.add_argument("--retry-delay", type=int, default=60)

    args = parser.parse_args()
    args.db = db_path(args.db)
    con = connect(args.db)
    try:
        if args.command == "add":
            return add_request(con, args)
        if args.command == "list":
            return list_requests(con, args)
        if args.command == "cancel":
            return cancel_request(con, args)
        if args.command == "archive":
            return archive_sessions(con, args)
        if args.command == "protect":
            return protect_request(con, args)
        if args.command == "unprotect":
            return protect_request(con, args, remove=True)
        if args.command == "run":
            return run_once(con, str(Path(__file__).resolve()), args)
        if args.command == "arm":
            return arm(con, str(Path(__file__).resolve()), args)
        parser.error("unknown command")
    finally:
        con.close()
    return 2


if __name__ == "__main__":
    sys.exit(main())
