from __future__ import annotations

import argparse
import filecmp
import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE = REPO_ROOT / ".codex" / "skills" / "polymarket-ops"
DEST = Path.home() / ".codex" / "skills" / "polymarket-ops"


def _dirs_match(left: Path, right: Path) -> bool:
    comparison = filecmp.dircmp(left, right)
    if (
        comparison.left_only
        or comparison.right_only
        or comparison.diff_files
        or comparison.funny_files
    ):
        return False
    return all(_dirs_match(left / name, right / name) for name in comparison.common_dirs)


def install(*, dry_run: bool = False, force: bool = False) -> tuple[Path, Path]:
    if not SOURCE.exists():
        raise FileNotFoundError(f"Missing source skill: {SOURCE}")
    if not (SOURCE / "SKILL.md").exists():
        raise FileNotFoundError(f"Missing source SKILL.md: {SOURCE / 'SKILL.md'}")

    if dry_run:
        return SOURCE, DEST

    if DEST.exists() or DEST.is_symlink():
        if DEST.is_dir() and not DEST.is_symlink() and _dirs_match(SOURCE, DEST):
            return SOURCE, DEST
        if not force:
            raise FileExistsError(f"Destination exists and differs; rerun with --force: {DEST}")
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
    parser.add_argument(
        "--force", action="store_true", help="Replace an existing installed skill if it differs."
    )
    args = parser.parse_args()

    source, dest = install(dry_run=args.dry_run, force=args.force)
    action = "Would install" if args.dry_run else "Installed"
    print(f"{action} {source} -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
