"""A video that changes voice or loses its captions halfway never counts as finished."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import check_long  # noqa: E402

LIMIT = "  ! orpheus: every Groq key rate-limited; this chunk -> edge\n"


def manifest(tmp_path, *words):
    m = tmp_path / "manifest.json"
    m.write_text(json.dumps({"beats": [{"index": i, "narration": "He waits.", "word_timings": w} for i, w in enumerate(words)]}), encoding="utf-8")
    return m


def test_a_part_without_captions_is_refused(tmp_path):
    assert "no captions in part 1" in check_long.problems("", manifest(tmp_path, [["He", 0, 1]], []))


def test_the_backup_voice_is_refused(tmp_path):
    assert any("backup voice" in p for p in check_long.problems(LIMIT, manifest(tmp_path, [["He", 0, 1]])))


def test_a_good_story_has_neither(tmp_path):
    assert check_long.problems("  segments 8\n", manifest(tmp_path, [["He", 0, 1]])) == ["there is no video"]


def test_the_job_stops_before_drawing(tmp_path):
    log = tmp_path / "log"
    for text, code in ((LIMIT, 1), ("  segments 8\n", 0)):
        log.write_text(text, encoding="utf-8")
        assert subprocess.run([sys.executable, str(ROOT / "scripts/check_long.py"), "--voice", str(log)]).returncode == code
    sh = (ROOT / "scripts/render_ci.sh").read_text(encoding="utf-8")
    assert sh.index("--voice") < sh.index("build_story.py") and "tee -a" in sh
