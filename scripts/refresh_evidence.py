"""跑一遍完整 pytest 并把原始输出写成 evidence/tests.txt（UTF-8、LF）。

用法：python scripts/refresh_evidence.py
"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence" / "tests.txt"


def main() -> int:
    completed = subprocess.run(
        [sys.executable, "-m", "pytest"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = completed.stdout + completed.stderr
    stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    header = (
        f"# pytest run at {stamp}\n"
        f"# command: {Path(sys.executable).name} -m pytest (cwd: repo root)\n"
        f"# exit code: {completed.returncode}\n"
        "=" * 78 + "\n"
    )
    EVIDENCE.write_text(header + output, encoding="utf-8", newline="\n")
    tail = [line for line in output.splitlines() if "passed" in line or "failed" in line]
    print("\n".join(tail[-3:]))
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
