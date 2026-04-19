"""One-command post-reset recovery sequence.

Runs the standard restart checks in order and returns the worst status code:
- 0 = PASS
- 1 = WARN
- 2 = CRITICAL

The Story 23 validator is included while it exists on disk. Once that temporary
validator is removed after sign-off, this wrapper will skip it automatically.

Usage:
    uv run python -m scripts.post_restart_recover
    uv run python -m scripts.post_restart_recover --json
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASS = 0
WARN = 1
CRITICAL = 2


@dataclass
class StepResult:
    name: str
    command: list[str]
    status: int
    summary: str
    details: list[str]


def _label(status: int) -> str:
    return {PASS: "PASS", WARN: "WARN", CRITICAL: "CRITICAL"}[status]


def _tail_lines(text: str, limit: int = 5) -> list[str]:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-limit:]


def _module_path(module: str) -> Path:
    return ROOT / (module.replace(".", os.sep) + ".py")


def _status_from_returncode(returncode: int) -> int:
    if returncode <= PASS:
        return PASS
    if returncode == WARN:
        return WARN
    return CRITICAL


def _build_steps() -> list[tuple[str, str, list[str], bool]]:
    steps: list[tuple[str, str, list[str], bool]] = [
        (
            "health_post_restart",
            "scripts.health_check",
            ["--post-restart"],
            True,
        ),
        (
            "validate_execution",
            "scripts.validate_v2_execution",
            ["--hours", "24"],
            True,
        ),
        (
            "validate_collectors",
            "scripts.validate_v2_collectors",
            ["--hours", "48", "--check"],
            True,
        ),
        (
            "post_restart_gate",
            "scripts.post_restart_gate",
            [],
            True,
        ),
        (
            "story23_daily_validation",
            "scripts.story23_daily_validation",
            [],
            False,
        ),
    ]
    return steps


def _run_step(name: str, module: str, args: list[str]) -> StepResult:
    command = [sys.executable, "-m", module, *args]
    try:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
        output = "\n".join(part for part in [completed.stdout, completed.stderr] if part)
        status = _status_from_returncode(completed.returncode)
        summary = f"{module} returned {_label(status)} ({completed.returncode})"
        return StepResult(
            name=name,
            command=command,
            status=status,
            summary=summary,
            details=_tail_lines(output) or ["No output captured"],
        )
    except subprocess.TimeoutExpired:
        return StepResult(
            name=name,
            command=command,
            status=CRITICAL,
            summary=f"{module} timed out",
            details=["Timeout after 600 seconds"],
        )


def run_recovery() -> tuple[int, list[StepResult]]:
    results: list[StepResult] = []
    for name, module, args, required in _build_steps():
        if not _module_path(module).exists():
            if required:
                results.append(
                    StepResult(
                        name=name,
                        command=[sys.executable, "-m", module, *args],
                        status=CRITICAL,
                        summary=f"Required module missing: {module}",
                        details=[str(_module_path(module))],
                    )
                )
            else:
                results.append(
                    StepResult(
                        name=name,
                        command=[sys.executable, "-m", module, *args],
                        status=PASS,
                        summary=f"Optional module not present, skipped: {module}",
                        details=[str(_module_path(module))],
                    )
                )
            continue
        results.append(_run_step(name, module, args))

    if any(result.status == CRITICAL for result in results):
        return CRITICAL, results
    if any(result.status == WARN for result in results):
        return WARN, results
    return PASS, results


def print_report(status: int, results: list[StepResult]):
    print(f"POST-RESET RECOVERY: {_label(status)}")
    print(f"Run at: {datetime.now(timezone.utc).isoformat()}")
    print()
    for result in results:
        print(f"[{_label(result.status):8s}] {result.name}: {result.summary}")
        for detail in result.details:
            print(f"  - {detail}")


def main() -> int:
    parser = argparse.ArgumentParser(description="One-command post-reset recovery sequence")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text")
    args = parser.parse_args()

    status, results = run_recovery()
    if args.json:
        payload = {
            "status": _label(status),
            "exit_code": status,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "steps": [asdict(result) for result in results],
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print_report(status, results)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
