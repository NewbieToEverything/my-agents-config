#!/usr/bin/env python3
"""Idempotently mount global AGENTS.md and agent-scheduling skill for pi."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Idempotently symlink AGENTS.md and skills/agent-scheduling into ~/.pi/agent."
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=default_repo,
        help="Repository root directory (default: parent directory of scripts/).",
    )
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Target HOME directory (default: HOME environment variable).",
    )
    return parser.parse_args(argv)


def mount_pi(repo_dir: Path, home_dir: Path) -> int:
    repo = repo_dir.resolve()
    home = home_dir.resolve()

    targets = [
        (home / ".pi" / "agent" / "AGENTS.md", repo / "AGENTS.md"),
        (
            home / ".pi" / "agent" / "skills" / "agent-scheduling",
            repo / "skills" / "agent-scheduling",
        ),
    ]

    # Pre-flight check: inspect all sources and destinations before making any change.
    errors: list[str] = []
    actions: list[tuple[str, Path, Path]] = []

    for dst, src in targets:
        if not src.exists():
            errors.append(f"missing_source: {src}")
            continue
        src_resolved = src.resolve()
        if os.path.lexists(dst):
            if dst.is_symlink() and dst.resolve() == src_resolved:
                actions.append(("ok", dst, src_resolved))
            else:
                errors.append(f"conflict: {dst} already exists and does not point to {src_resolved}")
        else:
            actions.append(("create", dst, src_resolved))

    if errors:
        for msg in errors:
            print(msg, file=sys.stderr)
        return 1

    for action, dst, src_resolved in actions:
        if action == "ok":
            print(f"ok: {dst} -> {src_resolved}")
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src_resolved)
            print(f"created: {dst} -> {src_resolved}")

    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.home is not None:
        home_dir = args.home
    else:
        env_home = os.environ.get("HOME")
        if not env_home:
            print("error: HOME is not set and --home was not provided", file=sys.stderr)
            return 1
        home_dir = Path(env_home)

    return mount_pi(args.repo, home_dir)


if __name__ == "__main__":
    raise SystemExit(main())
