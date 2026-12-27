"""The 2026-12-25 fine-art render planned 414 s and shipped 124 s: repeated photos were dropped, the
picture track ran short, and -shortest cut the voice to match. These tests hold the length."""
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from formatrender import broll, compose, queries, shorts, shots, visuals, voice
from formatrender.brief import Beat, Brief
from formatrender.tts import Narration


def _tone(path: Path, seconds: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                    f"sine=frequency=300:duration={seconds}:sample_rate=24000", str(path)], check=True)
    return path


def test_frame_counts_never_lose_a_frame():
    for total in (1, 77, 219, 1801):
        for n in range(1, min(total, 24) + 1):
            c = shots.frame_counts(total, n)
            assert sum(c) == total and len(c) == n and max(c) - min(c) <= 1


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(compose.config, "RESOLUTION", (320, 180))
    monkeypatch.setattr(queries, "plan", lambda *a: None)
    monkeypatch.setattr(compose, "pick_music", lambda seed: None)
    lengths = {"hook": 7.31, "beat0": 5.47}
    monkeypatch.setattr(voice, "narrate", lambda text, d, slug, **_: Narration(
        _tone(Path(d) / f"{slug}.wav", lengths[slug]), lengths[slug], []))

    def download(url, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (640, 360), (200, 40, 40) if url == "u/a.jpg" else (30, 90, 200)).save(dest)
        return True
    monkeypatch.setattr(visuals, "_download", download)
    return sum(lengths.values())


@pytest.mark.parametrize("found", [["u/a.jpg"], []])
def test_voice_is_never_cut_when_pictures_run_out(monkeypatch, tmp_path, offline, found):
    monkeypatch.setattr(visuals, "_commons_candidates", lambda q: found)
    words = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    brief = Brief(title="t", topic="paint", format_slug="", hook=words, beats=[Beat(index=0, narration=words, visual="paint", seconds=0)])
    res = compose.compose(brief, {}, tmp_path / "work", drawn="stock", verbose=False)
    assert abs(compose.stream_seconds(res.video_path, "a") - offline) < 0.15
    assert abs(compose.stream_seconds(res.video_path, "v") - offline) < 0.15


def test_short_master_is_an_error_not_a_success(tmp_path):
    f = _tone(tmp_path / "a.wav", 2)
    with pytest.raises(compose.ComposeError):
        compose.check_length(f, 2.0)      # no video stream at all
    with pytest.raises(compose.ComposeError):
        compose.check_length(tmp_path / "missing.mp4", 10)


def test_unusable_short_is_dropped_and_deleted(monkeypatch, tmp_path):
    monkeypatch.setattr(shorts, "select_segments", lambda *a, **k: [(0.0, 30.0, 1.0)])
    monkeypatch.setattr(shorts, "cut_vertical", lambda m, s, e, c, out: out.write_bytes(b"x" * 262))
    (tmp_path / "work").mkdir()
    assert shorts.slice_shorts(tmp_path / "m.mp4", [], [], tmp_path / "work") == []
    assert not (tmp_path / "short0.mp4").exists()


def test_photo_used_once_per_video_and_judged_in_one_call(monkeypatch, tmp_path):
    monkeypatch.setattr(visuals, "_commons_candidates", lambda q: ["u/book.jpg", "u/a.jpg", "u/b.jpg"])

    def download(url, dest):
        dest.write_bytes(url.encode())
        return True
    monkeypatch.setattr(visuals, "_download", download)
    calls = []

    def judge(urls):
        calls.append(urls)
        return frozenset({"u/a.jpg", "u/b.jpg"})
    used = broll.Claims()
    got = [visuals.fetch_still("Mona Lisa", tmp_path / f"{i}.jpg", (320, 180), subject="art",
                               judge=judge, used=used) for i in range(3)]
    assert [ok for _, ok in got] == [True, True, False]
    assert got[0][0].read_bytes() == b"u/a.jpg" and got[1][0].read_bytes() == b"u/b.jpg"
    assert len(calls) == 3   # one per shot, however many candidates


def test_shot_searches_are_whitelisted(monkeypatch):
    import drawn_scenes
    monkeypatch.setattr(drawn_scenes, "groq_chat", lambda *a: (
        '{"shots": [{"i": 0, "video": "restorer; cleaning & painting", "photo": "Ecce Homo"},'
        ' {"i": 9, "video": "out of range"}, {"i": 1, "video": "one"}]}'))
    assert queries.plan(["a", "b"], "art") == [
        {"video": "restorer cleaning painting", "photo": "Ecce Homo"}, {"video": "", "photo": ""}]
    monkeypatch.setattr(drawn_scenes, "groq_chat", lambda *a: "not json")
    assert queries.plan(["a"], "art") is None


def test_only_cards_never_touches_the_web_and_keeps_full_length(monkeypatch, tmp_path, offline):
    def no(*a, **k):
        raise AssertionError("no footage, photo or search is allowed in this mode")
    for mod, name in ((visuals, "_commons_candidates"), (visuals, "fetch_still"), (broll, "fetch_clip"), (queries, "plan")):
        monkeypatch.setattr(mod, name, no)
    seen = []
    monkeypatch.setattr(compose.ds, "plan", lambda lines, **k: [{"word": f"w{i}", "icon": "eye"} for i in range(len(lines))])

    def card(look, spec, seconds, out_dir, **k):
        seen.append(seconds)
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"c{len(seen)}.mp4"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        f"color=c=red:s=320x180:r=30:d={seconds}", "-pix_fmt", "yuv420p", str(out)], check=True)
        return out
    monkeypatch.setattr(compose.ds, "render", card)
    words = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    brief = Brief(title="t", topic="paint", format_slug="", hook=words, beats=[Beat(index=0, narration=words, visual="paint", seconds=0)])
    res = compose.compose(brief, {}, tmp_path / "work", verbose=False, drawn="only", use_broll=True)
    assert len(seen) >= 3
    assert abs(compose.stream_seconds(res.video_path, "v") - offline) < 0.15
