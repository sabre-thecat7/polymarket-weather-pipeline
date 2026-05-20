from __future__ import annotations

import argparse
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE = REPO_ROOT / ".codex" / "skills" / "polymarket-ops"
DEST = Path.home() / ".codex" / "skills" / "polymarket-ops"


def install(*, dry_run: bool = False) -> tuple[Path, Path]:
    if not SOURCE.exists():
        raise FileNotFoundError(f"Missing source skill: {SOURCE}")
    if not (SOURCE / "SKILL.md").exists():
        raise FileNotFoundError(f"Missing source SKILL.md: {SOURCE / 'SKILL.md'}")

    if dry_run:
        return SOURCE, DEST

    if DEST.exists() or DEST.is_symlink():
        if DEST.is_symlink() or DEST.is_file():
            DEST.unlink()
        else:
            shutil.rmtree(DEST)
    DEST.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SOURCE, DEST)
    return SOURCE, DEST


def main() -> int:
    parser = argparse.ArgumentParser(description="Install the repo Polymarket Codex ops skill.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show source and destination without writing."
    )
    args = parser.parse_args()

    source, dest = install(dry_run=args.dry_run)
    action = "Would install" if args.dry_run else "Installed"
    print(f"{action} {source} -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
