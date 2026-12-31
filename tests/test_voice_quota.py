"""Groq's daily voice quota runs out in the middle of a story."""
import pytest

from formatrender import paced, voice
from formatrender.tts import Narration

orpheus = pytest.importorskip("paralang.orpheus")
say = pytest.importorskip("paralang.say")

FIRST = "The lamp went out in the first winter storm and nobody on the island had a match left to light it again. " * 4
SECOND = "Then a ship came past the northern point at dawn and every man on the beach began to shout at once. " * 4
LINES = [{"text": FIRST.strip(), "mood": "serious", "pause": 0}, {"text": SECOND.strip(), "mood": "sad", "pause": 0}]
TEXT = " ".join(x["text"] for x in LINES)


@pytest.fixture
def groq(monkeypatch, tmp_path):
    """Groq with `left` voice requests; the edge voice always answers."""
    class Groq:
        left = 99
        asked: list[str] = []
    g = Groq()
    g.asked = []

    def synth(text, voice="diana", *, live=False):
        if g.left <= 0:
            raise orpheus.RateLimited("all Groq keys rate-limited")
        g.left -= 1
        g.asked.append(text)
        return b"\x10\x20" * 24000

    async def edge(*a, **k):
        return b"\x01\x02" * 24000

    def heard(pcm, text="", sr=24000):
        return [(w, i * .01, i * .01 + .01) for i, w in enumerate(TEXT.split())]

    def backup(text, out_dir, slug):
        f = out_dir / f"{slug}.mp3"
        out_dir.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"edge")
        return Narration(f, 1.0, [("edge", 0.0, 1.0)])
    monkeypatch.setattr(orpheus, "synth", synth)
    monkeypatch.setattr(orpheus, "align", heard)
    monkeypatch.setattr(say, "_synth", edge)
    monkeypatch.setattr(voice, "edge_narrate", backup)
    monkeypatch.setattr(voice.aura, "narrate", lambda *a, **k: None)
    monkeypatch.setattr(voice, "FALLBACKS", [])
    return g


def test_a_segment_half_read_by_the_backup_voice_is_reported_and_not_kept(groq, tmp_path):
    groq.left = 1
    voice.narrate(TEXT, tmp_path, "beat0", provider="paralang", warn=False, shots=LINES)
    assert len(groq.asked) == 1                              # the quota ended inside this segment
    assert "beat0" in voice.FALLBACKS
    assert not (tmp_path / "beat0.take.json").exists()
