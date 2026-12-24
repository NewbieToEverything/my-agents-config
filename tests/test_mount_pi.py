#!/usr/bin/env python3
"""Unit tests for scripts/mount_pi.py using isolated temporary HOME and repo."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "mount_pi.py"


def create_fixture_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "AGENTS.md").write_text("# test agents\n", encoding="utf-8")
    skill_dir = repo / "skills" / "agent-scheduling"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text("# test skill\n", encoding="utf-8")


def run_mount(repo: Path, home: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--repo", str(repo), "--home", str(home)],
        capture_output=True,
        text=True,
        check=False,
    )


class TestMountPi(unittest.TestCase):
    def test_first_run_creates_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            home = root / "home"
            home.mkdir()
            create_fixture_repo(repo)

            res = run_mount(repo, home)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("created:", res.stdout)

            agents_dst = home / ".pi" / "agent" / "AGENTS.md"
            skill_dst = home / ".pi" / "agent" / "skills" / "agent-scheduling"
            self.assertTrue(agents_dst.is_symlink())
            self.assertTrue(skill_dst.is_symlink())
            self.assertEqual(agents_dst.resolve(), (repo / "AGENTS.md").resolve())
            self.assertEqual(skill_dst.resolve(), (repo / "skills" / "agent-scheduling").resolve())

    def test_repeat_run_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            home = root / "home"
            home.mkdir()
            create_fixture_repo(repo)

            first = run_mount(repo, home)
            self.assertEqual(first.returncode, 0, first.stderr)

            agents_dst = home / ".pi" / "agent" / "AGENTS.md"
            skill_dst = home / ".pi" / "agent" / "skills" / "agent-scheduling"
            agents_ino = os.lstat(agents_dst).st_ino
            skill_ino = os.lstat(skill_dst).st_ino

            second = run_mount(repo, home)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertIn("ok:", second.stdout)
            self.assertNotIn("created:", second.stdout)
            self.assertEqual(os.lstat(agents_dst).st_ino, agents_ino)
            self.assertEqual(os.lstat(skill_dst).st_ino, skill_ino)

    def test_unrelated_files_are_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            home = root / "home"
            create_fixture_repo(repo)

            pi_agent = home / ".pi" / "agent"
            ext_dir = pi_agent / "extensions"
            other_skill = pi_agent / "skills" / "other-skill"
            ext_dir.mkdir(parents=True)
            other_skill.mkdir(parents=True)

            settings_file = pi_agent / "settings.json"
            ext_file = ext_dir / "keep.js"
            other_skill_file = other_skill / "SKILL.md"
            settings_file.write_text('{"keep": true}\n', encoding="utf-8")
            ext_file.write_text("// keep\n", encoding="utf-8")
            other_skill_file.write_text("# keep\n", encoding="utf-8")

            res = run_mount(repo, home)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(settings_file.read_text(encoding="utf-8"), '{"keep": true}\n')
            self.assertEqual(ext_file.read_text(encoding="utf-8"), "// keep\n")
            self.assertEqual(other_skill_file.read_text(encoding="utf-8"), "# keep\n")

    def test_conflict_regular_file_prevents_partial_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            home = root / "home"
            create_fixture_repo(repo)

            agents_dst = home / ".pi" / "agent" / "AGENTS.md"
            agents_dst.parent.mkdir(parents=True)
            agents_dst.write_text("existing custom\n", encoding="utf-8")

            res = run_mount(repo, home)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("conflict:", res.stderr)
            self.assertFalse(agents_dst.is_symlink())
            self.assertEqual(agents_dst.read_text(encoding="utf-8"), "existing custom\n")
            self.assertFalse(os.path.lexists(home / ".pi" / "agent" / "skills" / "agent-scheduling"))

    def test_conflict_wrong_symlink_prevents_partial_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            home = root / "home"
            other = root / "other-skill"
            create_fixture_repo(repo)
            other.mkdir()

            skill_dst = home / ".pi" / "agent" / "skills" / "agent-scheduling"
            skill_dst.parent.mkdir(parents=True)
            skill_dst.symlink_to(other)

            res = run_mount(repo, home)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("conflict:", res.stderr)
            self.assertEqual(skill_dst.resolve(), other.resolve())
            self.assertFalse(os.path.lexists(home / ".pi" / "agent" / "AGENTS.md"))

    def test_missing_source_fails_without_creating_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            home = root / "home"
            home.mkdir()
            repo.mkdir()
            (repo / "AGENTS.md").write_text("# test agents\n", encoding="utf-8")

            res = run_mount(repo, home)
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("missing_source:", res.stderr)
            self.assertFalse(os.path.lexists(home / ".pi" / "agent" / "AGENTS.md"))
            self.assertFalse(os.path.lexists(home / ".pi" / "agent" / "skills" / "agent-scheduling"))


if __name__ == "__main__":
    unittest.main()
