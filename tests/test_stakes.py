"""Played shots: silence where the script asks for it, a dead stop in the music, sounds on their moment, and the score."""
import json
import subprocess

import numpy as np
import pytest

from formatrender import brief, compose, stakes, tidy


def test_hold_puts_silence_between_two_words_and_moves_the_rest():
    sr = 24000
    x = (np.sin(np.arange(sr * 2) / 9) * 9000).astype(np.int16)
    x[int(sr * .9):int(sr * 1.1)] = 0
    pcm, words = tidy.hold(x.tobytes(), sr, [("He", 0, .9), ("lifts.", 1.1, 2)], {0: 1.5})
    y = np.frombuffer(pcm, np.int16)
    assert len(y) == sr * 3.5 and not y[int(sr * 1.05):int(sr * 2.4)].any()
    assert words[0][1:] == (0, .9) and words[1][1] == pytest.approx(2.6)


def test_acting_is_whitelisted():
    assert brief._acting({"mood": "sad", "pause": 9, "sounds": [["steps", 1, 5]]}, "x") == {"mood": "sad", "pause": 4.0, "sounds": [("steps", 1.0, 0.0)]}
    for bad in ({"mood": "[loud]"}, {"sounds": [["../x", 0, 0]]}, {"sounds": [["steps", 0]]}):
        with pytest.raises(brief.BriefError):
            brief._acting(bad, "x")


def tone(path, seconds):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"sine=300:d={seconds}", str(path)], check=True)


def level(path, a, b):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", "8000", "-"], capture_output=True, check=True).stdout
    return np.abs(np.frombuffer(raw, np.int16).astype(int))[int(a * 8000):int(b * 8000)].max()


def test_music_stops_dead_inside_a_beat(tmp_path, monkeypatch):
    (tmp_path / "themes").mkdir()
    tone(tmp_path / "themes/dread.mp3", 8)
    (tmp_path / "CREDITS.json").write_text(json.dumps({"themes/dread.mp3": "by K"}))
    monkeypatch.setattr(compose, "MUSIC_DIR", tmp_path)
    bed, said = compose.story_music([(-1, "dread", 0), (0, "silence", 1), (0, "dread", 2)], [0, 3], 12, tmp_path, 0, {0: [3, 5, 8]})
    assert level(bed, 5.3, 7.9) < 20 < level(bed, 2, 4) and level(bed, 9, 11) > 300 and said == "by K"


def test_sounds_land_on_their_second_and_are_credited(tmp_path, monkeypatch):
    tone(tmp_path / "steps.wav", 1)
    monkeypatch.setattr(compose, "SOUND_DIR", tmp_path)
    out, said = compose.story_sounds([("steps", 2, -10), ("nope", 0, -10)], 5, tmp_path)
    assert level(out, 0, 1.9) < 5 and 6500 < level(out, 2.1, 2.9) < 13000 and "MISSING" in said


def test_shipped_sounds_have_credits():
    have = json.loads((compose.SOUND_DIR / "credits.json").read_text("utf-8"))
    assert {f.name for f in compose.SOUND_DIR.iterdir() if f.suffix != ".json"} <= set(have)


def test_a_scene_without_a_person_scores_low():
    rows = [{"n": 0, "who": "him", "changed": "locked in", "worry": "is he caught?", "danger": 9}, {"n": 1, "who": "", "changed": "", "worry": "", "danger": 5}]
    assert stakes.rate(rows) == [9, 0]
    assert stakes.judge(["a", "b"], lambda m, n: json.dumps({"scenes": rows})) == rows
    with pytest.raises(ValueError):
        stakes.judge(["a", "b", "c"], lambda m, n: json.dumps({"scenes": rows}))
