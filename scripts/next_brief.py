"""Print the next brief a scheduled CI run should render, or nothing.

    python scripts/next_brief.py            # -> brief stem, or empty when the queue is done

Next = the oldest brief (by the date in its name) that passed format-engine's differentiation gate and is not
listed in rendered.txt, and has a `story` (its own drawn scenes). A blocked brief is never picked: the gate is enforced here too.

A brief that failed on two nights (two goes a night) goes behind the others, or one that can never render would stop every video
after it. One night is not enough: when the voice quota ran out, the next run finishes from the speech that was kept. $FAILED holds the
titles of the open "Long video failed: <brief>" issues, one a line; closing the issues gives the brief its turn back.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from formatrender import config  # noqa: E402

STEM = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")   # whitelist: the stem lands on a command line


GOES = 4
DATE = re.compile(r"\d{4}-\d\d-\d\d")


def turn(stem: str, failed: list[str]) -> tuple[int, str, str]:
    times = failed.count(f"Long video failed: {stem}")
    day = DATE.search(stem)
    return (times if times >= GOES else 0, day[0] if day else "", stem)


def main() -> int:
    failed = [t.strip() for t in os.environ.get("FAILED", "").splitlines()]
    done_file = ROOT / "rendered.txt"
    done = set(done_file.read_text(encoding="utf-8").split()) if done_file.exists() else set()
    for p in sorted(config.BRIEF_DIR.glob("*.json"), key=lambda p: turn(p.stem, failed)):
        if p.stem in done or not STEM.match(p.stem):
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        # only stories with their own drawings: the owner turned down the older looks
        if (d.get("gate") or {}).get("passed", True) and d.get("beats") and d.get("story"):
            print(p.stem)
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
