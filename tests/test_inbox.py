"""单文件 CLI 的 inbox 两命令单测（标准库 unittest，临时 fixture 库）。

fixture schema 与真实 session_inbox 表一致。
禁止对真实 state.db 做任何写（含 receive 消耗）；本文件只碰临时库。
receive 只有一个版本：默认调用即取回最旧一条并清掉它（消耗一条）。
运行：python3 -m unittest tests.test_inbox -v
（或在仓库根执行 python3 tests/test_inbox.py）
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SCRIPT_CANDIDATES = (
    ROOT / "agent-manager-cli.py",
    ROOT / "tools" / "agent-manager-cli.py",
    ROOT.parent / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
    ROOT.parent.parent / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
    Path.home() / "projects" / "settings-services" / "agent-manager-cli" / "agent-manager-cli.py",
)
SCRIPT = next((p for p in _SCRIPT_CANDIDATES if p.is_file()), _SCRIPT_CANDIDATES[0])


def _load_cli_module():
    """按路径载入单文件 CLI 模块（文件名带连字符，不能用普通 import）。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("agent_manager_cli_inbox", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

# 与真实库 sqlite_master 中 session_inbox 的 CREATE 语句一致。
SCHEMA_SQL = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, archived INTEGER NOT NULL DEFAULT 0, agent_session_id TEXT NOT NULL DEFAULT '');
CREATE TABLE session_inbox (
			id           INTEGER PRIMARY KEY AUTOINCREMENT,
			session_id   TEXT    NOT NULL,
			sender_id    TEXT    NOT NULL,
			sender_name  TEXT    NOT NULL,
			body         TEXT    NOT NULL,
			fingerprint  TEXT    NOT NULL,
			sent_at      INTEGER NOT NULL,
			claimed_at   INTEGER NOT NULL DEFAULT 0,
			delivered_at INTEGER NOT NULL DEFAULT 0,
			read_at      INTEGER NOT NULL DEFAULT 0
		, dropped_at INTEGER NOT NULL DEFAULT 0);
CREATE INDEX session_inbox_queue ON session_inbox (session_id, delivered_at, id);
CREATE INDEX session_inbox_sender ON session_inbox (session_id, sender_id, sent_at);
"""

COLUMNS = (
    "id, session_id, sender_id, sender_name, body, fingerprint, "
    "sent_at, claimed_at, delivered_at, read_at, dropped_at"
)

# (session_id, sender_id, sender_name, body, fingerprint, sent_at,
#  claimed_at, delivered_at, read_at, dropped_at)
FIXTURE_ROWS = [
    # sessA: pending 未领取（最旧 pending，receive 目标）
    ("sessA", "s1", "Alice", "A-first-oldest", "fp-a1", 111, 0, 0, 0, 0),
    # sessA: pending 已领取（仍算 pending）
    ("sessA", "s2", "Bob", "A-second-claimed-pending", "fp-a2", 222,
     1700000000000000001, 0, 0, 0),
    # sessA: 已 delivered
    ("sessA", "s1", "Alice", "A-delivered", "fp-a3", 333,
     1700000000000000002, 1700000000000000003, 1700000000000000004, 0),
    # sessA: 已 dropped（原生投递同时置 delivered_at 与 dropped_at）
    ("sessA", "s3", "Carol", "A-dropped", "fp-a4", 444,
     1700000000000000005, 1700000000000000006, 0, 1700000000000000006),
    # sessB: 最旧的是已 delivered 行（receive 必须跳过它）
    ("sessB", "s1", "Alice", "B-delivered-old", "fp-b1", 555,
     1700000000000000007, 1700000000000000008, 0, 0),
    # sessB: pending 未领取
    ("sessB", "s2", "Bob", "B-pending", "fp-b2", 666, 0, 0, 0, 0),
    # sessB: 已 dropped
    ("sessB", "s3", "Carol", "B-dropped", "fp-b3", 777,
     1700000000000000009, 1700000000000000010, 0, 1700000000000000010),
    # sessEmpty: 只有已 delivered 行，无 pending
    ("sessEmpty", "s1", "Alice", "E-delivered-only", "fp-e1", 888,
     1700000000000000011, 1700000000000000012, 0, 0),
    # sessC: 两条未领取 pending（二次 receive 应取下一条）
    ("sessC", "s1", "Alice", "C-first", "fp-c1", 901, 0, 0, 0, 0),
    ("sessC", "s1", "Alice", "C-second", "fp-c2", 902, 0, 0, 0, 0),
]

# AM 行 ID -> OpenCode agent_session_id（ses_ 形式，仅 CLI 收件/计数可解析）
SESSION_SES = {
    "sessA": "ses_aaaa0001",
    "sessB": "ses_bbbb0002",
    "sessC": "ses_cccc0003",
    "sessEmpty": "ses_eeee0004",
}


class InboxCliTest(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self.db_path = Path(self._tmpdir.name) / "fixture.db"
        con = sqlite3.connect(str(self.db_path))
        try:
            con.executescript(SCHEMA_SQL)
            con.executemany(
                "INSERT INTO sessions(id, agent_session_id) VALUES (?, ?)",
                [(sid, SESSION_SES[sid]) for sid in {r[0] for r in FIXTURE_ROWS}],
            )
            con.executemany(
                "INSERT INTO session_inbox (session_id, sender_id, "
                "sender_name, body, fingerprint, sent_at, claimed_at, "
                "delivered_at, read_at, dropped_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                FIXTURE_ROWS,
            )
            con.commit()
        finally:
            con.close()

    # -- 工具 ------------------------------------------------------------
    def run_cli(self, *args, extra_env=None):
        env = dict(os.environ)
        env.pop("AGENT_MANAGER_STATE_DB", None)
        env.pop("AGENT_MANAGER_CLI_CALLER_ID", None)
        env.pop("AGENT_MANAGER_SESSION_ID", None)
        fake = Path(self._tmpdir.name) / "fake-am"
        fake.write_text('#!/bin/sh\necho "agent-manager v0.50.0"\n')
        fake.chmod(0o700)
        env["AGENT_MANAGER_BIN"] = str(fake)
        if args[0] == "receive" and len(args)>1 and not args[1].startswith("-"):
            env["AGENT_MANAGER_CLI_CALLER_ID"] = args[1]
            env["AGENT_MANAGER_STATE_DB"] = args[args.index("--state-db")+1] if "--state-db" in args else str(self.db_path)
        if extra_env:
            for key, value in extra_env.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = value
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(ROOT),
        )

    def run_json(self, *args, extra_env=None):
        proc = self.run_cli(*args, extra_env=extra_env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def snapshot(self):
        """逐字段全行快照（按 id 排序的元组列表）。"""
        con = sqlite3.connect(str(self.db_path))
        try:
            return con.execute(
                f"SELECT {COLUMNS} FROM session_inbox ORDER BY id ASC"
            ).fetchall()
        finally:
            con.close()

    # -- count -----------------------------------------------------------
    def test_count_pending_includes_claimed_not_delivered(self):
        # sessA: 未领取 pending + 已领取 pending = 2（与管理器 COUNT 一致）
        data = self.run_json(
            "inbox-count", "sessA", "--state-db", str(self.db_path), "--json"
        )
        self.assertEqual(data["session_id"], "sessA")
        self.assertEqual(data["pending"], 2)
        self.assertEqual(data["state_db"], str(self.db_path))
        # sessB: 仅 1 条 pending（delivered/dropped 不算）
        data_b = self.run_json(
            "inbox-count", "sessB", "--state-db", str(self.db_path), "--json"
        )
        self.assertEqual(data_b["pending"], 1)

    def test_count_human_readable_one_line(self):
        proc = self.run_cli(
            "inbox-count", "sessA", "--state-db", str(self.db_path)
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("pending=2", lines[0])
        self.assertIn("session_id=sessA", lines[0])

    def test_count_nonexistent_session_is_zero(self):
        data = self.run_json(
            "inbox-count", "no-such-session",
            "--state-db", str(self.db_path), "--json",
        )
        self.assertEqual(data["pending"], 0)

    # -- receive（单一版本：取回最旧一条并清掉）---------------------------
    def test_receive_returns_oldest_and_consumes_it(self):
        # 默认 receive（无任何选项）即消耗：取回最旧 pending 并清掉一条，
        # 仅目标行 claimed_at/delivered_at 同置非零相等，pending 减一。
        before = self.snapshot()
        before_ns = time.time_ns()
        data = self.run_json(
            "receive", "sessA", "--state-db", str(self.db_path), "--json"
        )
        after_ns = time.time_ns()
        after = self.snapshot()
        self.assertTrue(data["consumed"])
        self.assertFalse(data["empty"])
        self.assertEqual(data["mode"], "consume")
        self.assertEqual(data["body"], "A-first-oldest")
        self.assertEqual(data["sender_id"], "s1")
        self.assertEqual(data["sender_name"], "Alice")
        self.assertEqual(data["sent_at"], 111)
        claimed_at = data["claimed_at"]
        self.assertNotEqual(claimed_at, 0)
        self.assertGreaterEqual(claimed_at, before_ns)
        self.assertLessEqual(claimed_at, after_ns)
        # id 应是 sessA 中最小的 pending 行（第一行插入）
        self.assertEqual(data["id"], before[0][0])
        # 仅目标行变化：claimed_at==delivered_at 非零（同一 now_ns），
        # read_at/dropped_at 仍为 0，其余行逐字段不变。
        for idx, (old_row, new_row) in enumerate(zip(before, after)):
            if idx == 0:
                self.assertEqual(old_row[:7], new_row[:7])
                self.assertEqual(new_row[7], claimed_at)
                self.assertEqual(new_row[8], claimed_at)
                self.assertEqual(new_row[9:], (0, 0))
            else:
                self.assertEqual(old_row, new_row)

    def test_receive_skips_older_delivered_row(self):
        data = self.run_json(
            "receive", "sessB", "--state-db", str(self.db_path), "--json"
        )
        self.assertEqual(data["body"], "B-pending")
        self.assertTrue(data["consumed"])
        self.assertEqual(data["mode"], "consume")

    def test_receive_human_output_marks_consumed(self):
        proc = self.run_cli(
            "receive", "sessA", "--state-db", str(self.db_path)
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("consumed=true", proc.stdout)
        self.assertIn("mode=consume", proc.stdout)
        self.assertIn("body=A-first-oldest", proc.stdout)

    # -- receive（续）：pending 递减与连续取回 ----------------------------
    def test_receive_success_only_target_row_changes(self):
        before = self.snapshot()
        pending_before = self.run_json(
            "inbox-count", "sessA", "--state-db", str(self.db_path), "--json"
        )["pending"]
        before_ns = time.time_ns()
        data = self.run_json(
            "receive", "sessA", "--state-db", str(self.db_path),
            "--json",
        )
        after_ns = time.time_ns()
        after = self.snapshot()
        pending_after = self.run_json(
            "inbox-count", "sessA", "--state-db", str(self.db_path), "--json"
        )["pending"]

        self.assertTrue(data["consumed"])
        self.assertFalse(data["empty"])
        self.assertEqual(data["body"], "A-first-oldest")
        claimed_at = data["claimed_at"]
        self.assertNotEqual(claimed_at, 0)
        self.assertGreaterEqual(claimed_at, before_ns)
        self.assertLessEqual(claimed_at, after_ns)
        # 原子消耗一条：pending 减少 1（sessA 2 -> 1）。
        self.assertEqual(pending_before, 2)
        self.assertEqual(pending_after, pending_before - 1)

        # 仅目标行（首行）变化，且仅 claimed_at/delivered_at 两列变化，
        # 二者非零且相等（同一 now_ns）；read_at/dropped_at 仍为 0，
        # 未碰 body/fingerprint 等其余列，其余行逐字段不变。
        self.assertEqual(len(before), len(after))
        for idx, (old_row, new_row) in enumerate(zip(before, after)):
            if idx == 0:
                self.assertEqual(old_row[:7], new_row[:7])
                self.assertEqual(new_row[7], claimed_at)
                self.assertEqual(new_row[8], claimed_at)
                self.assertEqual(old_row[9:], new_row[9:])
                self.assertEqual(new_row[9:], (0, 0))
            else:
                self.assertEqual(old_row, new_row)

    def _pending(self, session_id):
        return self.run_json(
            "inbox-count", session_id, "--state-db", str(self.db_path), "--json"
        )["pending"]

    def test_second_receive_takes_next_unclaimed_row(self):
        # sessC 有两条未领取 pending：连续两次 receive 各消耗最旧一条，
        # 第二次取下一条（不报 CLAIM_LOST），pending 2 -> 1 -> 0。
        before = self.snapshot()
        self.assertEqual(self._pending("sessC"), 2)

        first = self.run_json(
            "receive", "sessC", "--state-db", str(self.db_path),
            "--json",
        )
        self.assertTrue(first["consumed"])
        self.assertEqual(first["body"], "C-first")
        self.assertEqual(self._pending("sessC"), 1)

        second = self.run_json(
            "receive", "sessC", "--state-db", str(self.db_path),
            "--json",
        )
        self.assertTrue(second["consumed"])
        self.assertEqual(second["body"], "C-second")
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(self._pending("sessC"), 0)

        # 两行均 claimed==delivered 非零、read/dropped 仍 0；
        # 非 sessC 行与起始快照逐字段一致。
        after = self.snapshot()
        for old_row, new_row in zip(before, after):
            if new_row[1] == "sessC":
                self.assertEqual(old_row[:7], new_row[:7])
                self.assertNotEqual(new_row[7], 0)
                self.assertEqual(new_row[7], new_row[8])
                self.assertEqual(new_row[9:], (0, 0))
            else:
                self.assertEqual(old_row, new_row)

    def test_receive_skips_already_claimed_pending_row(self):
        # sessA 第二行是已领取未 delivered 的 pending：取回选择谓词
        # （claimed_at=0）跳过它。消耗首行后第二次 receive 应 empty，
        # 且整库逐字段不变、该行 claimed_at 保持原值未被碰。
        first = self.run_json(
            "receive", "sessA", "--state-db", str(self.db_path),
            "--json",
        )
        self.assertTrue(first["consumed"])
        after_first = self.snapshot()

        data = self.run_json(
            "receive", "sessA", "--state-db", str(self.db_path),
            "--json",
        )
        self.assertTrue(data["blocked"])
        self.assertFalse(data["empty"])
        self.assertFalse(data["consumed"])
        self.assertEqual(self.snapshot(), after_first)
        second_row = self.snapshot()[1]
        self.assertEqual(second_row[7], 1700000000000000001)
        self.assertEqual(second_row[8], 0)

    def test_receive_claim_lost_when_cas_misses_no_retry_no_touch(self):
        # BEGIN IMMEDIATE 事务内的真实竞态不可达；用连接包装在 SELECT 后、
        # CAS 前模拟他人抢先取走同一行，验证 CAS rowcount=0 分支：
        # 回滚报 claim_lost，整库逐字段不变（回滚连带撤销模拟抢占），
        # 不重试、不碰下一条。（CLI 退出码 3 的映射代码与此分支一一对应。）
        module = _load_cli_module()
        real_connect = module.sqlite3.connect
        fired = {"hit": False}

        class RacingConn:
            def __init__(self, con):
                self._con = con

            def execute(self, sql, params=(), *args, **kwargs):
                if not fired["hit"] and sql.startswith(
                    "UPDATE session_inbox SET claimed_at"
                ):
                    fired["hit"] = True
                    self._con.execute(
                        "UPDATE session_inbox SET claimed_at = 424242 WHERE id = ?",
                        (params[2],),
                    )
                return self._con.execute(sql, params, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self._con, name)

        def fake_connect(*args, **kwargs):
            return RacingConn(real_connect(*args, **kwargs))

        before = self.snapshot()
        module.sqlite3.connect = fake_connect
        try:
            status, row, attempted = module.claim_oldest(self.db_path, "sessA")
        finally:
            module.sqlite3.connect = real_connect

        self.assertTrue(fired["hit"])
        self.assertEqual(status, "claim_lost")
        self.assertIsNone(row)
        self.assertEqual(attempted, before[0][0])
        self.assertEqual(self.snapshot(), before)

    def test_receive_no_pending_exit0_empty(self):
        data = self.run_json(
            "receive", "sessEmpty", "--state-db", str(self.db_path),
            "--json",
        )
        self.assertTrue(data["empty"])
        self.assertFalse(data["consumed"])
        self.assertEqual(data["mode"], "consume")

    def test_receive_rejects_removed_claim_option(self):
        # receive 已无 --claim：作为未知参数 argparse 退出 2，不消耗任何行。
        before = self.snapshot()
        proc = self.run_cli(
            "receive", "sessA", "--state-db", str(self.db_path), "--claim"
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("--claim", proc.stderr)
        self.assertEqual(self.snapshot(), before)

    # -- 路径解析与缺库 ----------------------------------------------------
    def test_missing_db_exit1_and_not_created(self):
        missing = Path(self._tmpdir.name) / "missing.db"
        for args in (
            ("inbox-count", "sessA"),
            ("receive", "sessA"),
        ):
            proc = self.run_cli(*args, "--state-db", str(missing))
            self.assertEqual(proc.returncode, 1, args)
            self.assertIn("not found", proc.stderr)
            self.assertFalse(missing.exists())

    def test_env_var_resolution_and_explicit_override(self):
        data = self.run_json(
            "inbox-count", "sessB", "--json",
            extra_env={"AGENT_MANAGER_STATE_DB": str(self.db_path)},
        )
        self.assertEqual(data["pending"], 1)
        # --state-db 优先于（错误的）环境变量
        data2 = self.run_json(
            "inbox-count", "sessA", "--state-db", str(self.db_path), "--json",
            extra_env={
                "AGENT_MANAGER_STATE_DB": str(
                    Path(self._tmpdir.name) / "bogus.db"
                )
            },
        )
        self.assertEqual(data2["pending"], 2)

    def test_fifo_does_not_skip_claimed_head(self):
        con = sqlite3.connect(self.db_path)
        con.execute("UPDATE session_inbox SET claimed_at=123 WHERE session_id='sessC' AND body='C-first'")
        con.commit(); con.close()
        before = self.snapshot()
        data = self.run_json("receive", "sessC", "--state-db", str(self.db_path), "--json")
        self.assertTrue(data["blocked"])
        self.assertEqual(self.snapshot(), before)
        data = self.run_json("inbox-count", "sessC", "--state-db", str(self.db_path), "--json")
        self.assertEqual((data["pending"], data["claimable"], data["claimed_pending"]), (2,0,1))

    def test_wrong_identity_and_db_rejected(self):
        before = self.snapshot()
        for env in ({"AGENT_MANAGER_CLI_CALLER_ID":"sessB"},
                    {"AGENT_MANAGER_CLI_CALLER_ID":None, "AGENT_MANAGER_SESSION_ID":None},
                    {"AGENT_MANAGER_STATE_DB":str(self.db_path)+".other"}):
            proc = self.run_cli("receive", "sessA", "--state-db", str(self.db_path), extra_env=env)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertEqual(self.snapshot(), before)

    def test_receive_derived_from_session_id_without_bound_env(self):
        # 无 AGENT_MANAGER_STATE_DB / AGENT_MANAGER_CLI_CALLER_ID，
        # 仅运行时 AGENT_MANAGER_SESSION_ID=自身时 receive 成功（fixture DB 经显式路径）。
        before = self.snapshot()
        data = self.run_json(
            "receive", "sessA", "--state-db", str(self.db_path), "--json",
            extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                       "AGENT_MANAGER_STATE_DB": None,
                       "AGENT_MANAGER_SESSION_ID": "sessA"},
        )
        self.assertTrue(data["consumed"])
        self.assertEqual(data["body"], "A-first-oldest")
        after = self.snapshot()
        self.assertEqual(before[0][:7], after[0][:7])
        self.assertNotEqual(after[0][7], 0)
        self.assertEqual(after[0][7], after[0][8])
        self.assertEqual(before[1:], after[1:])

    def test_receive_session_id_mismatch_rejected(self):
        # SESSION_ID 与目标不符（且无 CALLER）拒写，零写入。
        before = self.snapshot()
        proc = self.run_cli(
            "receive", "sessA", "--state-db", str(self.db_path),
            extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                       "AGENT_MANAGER_STATE_DB": None,
                       "AGENT_MANAGER_SESSION_ID": "sessB"},
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_receive_caller_id_takes_priority_over_session_id(self):
        data = self.run_json(
            "receive", "sessA", "--state-db", str(self.db_path), "--json",
            extra_env={"AGENT_MANAGER_CLI_CALLER_ID": "sessA",
                       "AGENT_MANAGER_SESSION_ID": "sessB"},
        )
        self.assertTrue(data["consumed"])
        self.assertEqual(data["body"], "A-first-oldest")

    def test_receive_wrong_db_caller_row_missing_rejected_zero_writes(self):
        # 串库：目标 DB 中没有 caller 会话行（仅有同名收件行）时 fail-closed。
        other_path = Path(self._tmpdir.name) / "other.db"
        con = sqlite3.connect(str(other_path))
        try:
            con.executescript(SCHEMA_SQL)
            con.execute("INSERT INTO sessions(id) VALUES ('sessOther')")
            con.execute(
                "INSERT INTO session_inbox (session_id, sender_id, sender_name, "
                "body, fingerprint, sent_at, claimed_at, delivered_at, read_at, "
                "dropped_at) VALUES ('sessA','s1','Alice','A-first-oldest',"
                "'fp-a1',111,0,0,0,0)"
            )
            con.commit()
            def other_snapshot():
                return con.execute(f"SELECT {COLUMNS} FROM session_inbox ORDER BY id ASC").fetchall()
            other_before = other_snapshot()
        finally:
            con.close()
        before = self.snapshot()
        proc = self.run_cli(
            "receive", "sessA", "--state-db", str(other_path), "--json",
            extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                       "AGENT_MANAGER_STATE_DB": None,
                       "AGENT_MANAGER_SESSION_ID": "sessA"},
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(self.snapshot(), before)
        con = sqlite3.connect(str(other_path))
        try:
            self.assertEqual(other_snapshot(), other_before)
        finally:
            con.close()
        self.assertFalse((other_path.parent / (other_path.name + ".amcli-receipts")).exists())

    # -- ses_ 形式解析（仅 inbox-count/receive；输出回填 AM 行 ID）-------
    def test_ses_inbox_count_resolves_to_row_id(self):
        data = self.run_json(
            "inbox-count", SESSION_SES["sessA"], "--state-db", str(self.db_path), "--json"
        )
        self.assertEqual(data["session_id"], "sessA")
        self.assertEqual(data["pending"], 2)

    def test_ses_receive_self_succeeds_and_output_is_row_id(self):
        # SESSION_ID=sessA（行 ID），arg 为 ses_ 指向自身行：解析后比对通过，输出行 ID。
        data = self.run_json(
            "receive", SESSION_SES["sessA"], "--state-db", str(self.db_path), "--json",
            extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                       "AGENT_MANAGER_STATE_DB": None,
                       "AGENT_MANAGER_SESSION_ID": "sessA"},
        )
        self.assertTrue(data["consumed"])
        self.assertEqual(data["session_id"], "sessA")
        self.assertEqual(data["body"], "A-first-oldest")

    def test_ses_receive_pointing_to_other_rejected(self):
        before = self.snapshot()
        proc = self.run_cli(
            "receive", SESSION_SES["sessB"], "--state-db", str(self.db_path),
            extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                       "AGENT_MANAGER_STATE_DB": None,
                       "AGENT_MANAGER_SESSION_ID": "sessA"},
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_ses_nonexistent_rejected(self):
        before = self.snapshot()
        for args in (("inbox-count", "ses_nope0000"),
                     ("receive", "ses_nope0000")):
            proc = self.run_cli(
                *args, "--state-db", str(self.db_path),
                extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                           "AGENT_MANAGER_STATE_DB": None,
                           "AGENT_MANAGER_SESSION_ID": "sessA"},
            )
            self.assertEqual(proc.returncode, 1, args)
            self.assertEqual(self.snapshot(), before)

    def test_ses_duplicate_resolution_rejected(self):
        con = sqlite3.connect(str(self.db_path))
        try:
            con.execute(
                "UPDATE sessions SET agent_session_id=? WHERE id='sessB'",
                (SESSION_SES["sessA"],),
            )
            con.commit()
        finally:
            con.close()
        before = self.snapshot()
        for args in (("inbox-count", SESSION_SES["sessA"]),
                     ("receive", SESSION_SES["sessA"])):
            proc = self.run_cli(
                *args, "--state-db", str(self.db_path),
                extra_env={"AGENT_MANAGER_CLI_CALLER_ID": None,
                           "AGENT_MANAGER_STATE_DB": None,
                           "AGENT_MANAGER_SESSION_ID": "sessA"},
            )
            self.assertEqual(proc.returncode, 1, args)
            self.assertEqual(self.snapshot(), before)

    def test_unknown_version_rejected(self):
        fake = Path(self._tmpdir.name) / "new-am"
        fake.write_text('#!/bin/sh\necho "agent-manager v0.51.0"\n'); fake.chmod(0o700)
        before = self.snapshot()
        proc = self.run_cli("receive", "sessA", "--state-db", str(self.db_path), extra_env={"AGENT_MANAGER_BIN":str(fake)})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_new_schema_count_and_write_refusal(self):
        con = sqlite3.connect(self.db_path)
        con.execute("ALTER TABLE session_inbox ADD COLUMN submitted_at INTEGER NOT NULL DEFAULT 0")
        con.execute("ALTER TABLE session_inbox ADD COLUMN unsubmitted_at INTEGER NOT NULL DEFAULT 0")
        con.execute("UPDATE session_inbox SET submitted_at=123 WHERE body='A-delivered'")
        con.commit(); con.close()
        before = self.snapshot()
        data = self.run_json("inbox-count", "sessA", "--state-db", str(self.db_path), "--json")
        self.assertEqual(data["pending"], 3)
        self.assertFalse(data["write_schema_supported"])
        proc = self.run_cli("receive", "sessA", "--state-db", str(self.db_path))
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_receipt_recovery_and_isolation(self):
        args = ("--state-db", str(self.db_path), "--json")
        first = self.run_json("receive", "sessA", *args)
        before = self.snapshot()
        records = self.run_json("receive", "sessA", *args, "--recover")
        self.assertEqual(records[0]["receipt_id"], first["receipt_id"])
        self.assertNotIn("body", records[0])
        recovered = self.run_json("receive", "sessA", *args, "--recover", first["receipt_id"])
        self.assertEqual(recovered[0]["body"], first["body"])
        self.assertEqual(self.run_json("receive", "sessB", *args, "--recover", first["receipt_id"]), [])
        self.assertEqual(self.snapshot(), before)
        receipt_dir = self.db_path.parent / (self.db_path.name + ".amcli-receipts")
        self.assertEqual(receipt_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(next(receipt_dir.glob("*.json")).stat().st_mode & 0o777, 0o600)

    def test_receipt_failure_before_commit_rolls_back(self):
        module = _load_cli_module()
        before = self.snapshot()
        def fail(*args): raise OSError("injected disk failure")
        module._save_receipt = fail
        with self.assertRaises(OSError): module.claim_oldest(self.db_path,"sessA")
        self.assertEqual(self.snapshot(), before)

    def test_receipt_failure_after_commit_recovers_prepared(self):
        module = _load_cli_module()
        save = module._save_receipt
        def fail(path, record):
            if record["committed"]: raise OSError("injected after commit")
            save(path, record)
        module._save_receipt = fail
        with self.assertRaises(OSError): module.claim_oldest(self.db_path,"sessA")
        records = module.recover_receipts(self.db_path,"sessA","list")
        self.assertEqual(records[0]["status"], "confirmed")
        got = module.recover_receipts(self.db_path,"sessA",records[0]["receipt_id"])
        self.assertEqual(got[0]["body"],"A-first-oldest")

    def test_wal_concurrent_claims(self):
        import concurrent.futures
        con = sqlite3.connect(self.db_path)
        con.execute("PRAGMA journal_mode=WAL"); con.close()
        module = _load_cli_module()
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda _: module.claim_oldest(self.db_path,"sessC"), range(8)))
        self.assertEqual(sorted(x[1]["body"] for x in results if x[0]=="claimed"), ["C-first","C-second"])
        con = sqlite3.connect(self.db_path)
        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok"); con.close()

    def test_stdout_failure_after_commit_has_recovery(self):
        import contextlib
        import io
        from unittest.mock import patch
        module = _load_cli_module()
        class BrokenOutput(io.StringIO):
            def write(self, text):
                raise BrokenPipeError("injected stdout failure")
        with patch.dict(os.environ, {"AGENT_MANAGER_STATE_DB": str(self.db_path),
                                     "AGENT_MANAGER_CLI_CALLER_ID": "sessA"}), \
             patch.object(module, "run_am", return_value=(0,None,"agent-manager v0.50.0", "")), \
             contextlib.redirect_stdout(BrokenOutput()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(module.main(["receive", "sessA", "--json"]), 1)
        self.assertEqual(module.count_pending(self.db_path,"sessA"),1)
        records = module.recover_receipts(self.db_path,"sessA","list")
        self.assertEqual(records[0]["status"],"confirmed")
        self.assertEqual(module.recover_receipts(self.db_path,"sessA",records[0]["receipt_id"])[0]["body"], "A-first-oldest")

    # -- help ------------------------------------------------------------
    def test_help_documents_semantics_and_exit_codes(self):
        proc = self.run_cli("receive", "--help")
        self.assertEqual(proc.returncode, 0)
        for needle in (
            "取回", "清掉", "CLAIM_LOST",
            "退出码", "0=", "1=", "2=", "3=",
            "原子", "不可逆", "claimed_at", "delivered_at", "--recover", "ses_",
        ):
            self.assertIn(needle, proc.stdout)
        self.assertNotIn("--claim ", proc.stdout)
        self.assertNotIn("peek", proc.stdout)

        proc = self.run_cli("inbox-count", "--help")
        self.assertEqual(proc.returncode, 0)
        for needle in ("只读", "退出码", "0=", "1=", "2=", "3="):
            self.assertIn(needle, proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
