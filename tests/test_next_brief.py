"""Which story a scheduled run draws."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent


def pick(home, names, failed=()):
    briefs = home / "data" / "briefs"
    briefs.mkdir(parents=True)
    for n in names:
        (briefs / f"{n}.json").write_text(json.dumps({"story": "s", "beats": [1], "gate": {"passed": True}}))
    env = {**os.environ, "FORMAT_ENGINE_HOME": str(home), "FAILED": "\n".join(f"Long video failed: {n}" for n in failed)}
    return subprocess.run([sys.executable, ROOT / "scripts/next_brief.py"], env=env, check=True, capture_output=True, text=True).stdout.strip()


def test_the_oldest_story_goes_first_whatever_its_name(tmp_path):
    assert pick(tmp_path, ["zebra-2031-01-01", "ant-2031-01-02"]) == "zebra-2031-01-01"


def test_a_story_that_failed_on_two_nights_lets_the_next_one_go_first(tmp_path):
    bad, good = "broken-2031-01-01", "fine-2031-01-02"
    assert pick(tmp_path / "once", [bad, good], [bad] * 2) == bad        # one night: the next run finishes from the kept speech
    assert pick(tmp_path / "twice", [bad, good], [bad] * 4) == good
    assert pick(tmp_path / "alone", [bad], [bad] * 5) == bad        # nothing else to draw: try it again


def test_the_workflow_tells_it_what_failed():
    y = (ROOT / ".github/workflows/render.yml").read_text(encoding="utf-8")
    assert 'export FAILED' in y.split("- name: Pick brief")[1].split("python scripts/next_brief.py")[0]
    assert '--title "Long video failed: ${BRIEF:-?}"' in y                # the title next_brief.py counts
