"""Pluggable TTS backends, mirroring the two-tier design in Code/voicezero.

Default provider: paralang (Groq Orpheus, acts emotion, captions timed by Groq
Whisper; see paced.py). `tts.py`'s edge-tts path is the ALWAYS-THERE safety
net: no key, no install, no quota, and it returns the word timings the shorts
slicer needs for captions. FR_TTS_PROVIDER=edge makes it the primary again.

The contract every provider honours: if its package, model or key is missing,
or the call fails, the caller silently falls back to edge-tts. A render is
never lost to an un-installed optional backend.

    kokoro   Fully local, Apache-2.0, CPU-friendly. The best FREE quality bump
             for English narration and it stays $0 forever once the ~310 MB
             model is cached.  pip install kokoro-onnx
             NOTE: kokoro emits no word timings. Captions on shorts come from
             those timings, so a kokoro render either loses burned captions or
             pays for a forced-alignment pass. edge-tts remains the default for
             exactly this reason - the shorts are worth more than the timbre.

Deliberately NOT here: ElevenLabs. The whole point of this pipeline is $0, and
a metered voice in an unattended render loop is how a cheap channel becomes an
expensive one.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import config
from . import aura
from . import paced
from .tts import Narration, TTSError, narrate as edge_narrate, probe_duration

PROVIDER = os.environ.get("FR_TTS_PROVIDER", "paralang").strip().lower()  # Orpheus via paralang; edge-tts on failure

# Kokoro voice ids: af_* American female, am_* American male, bf_/bm_ British.
KOKORO_VOICE = os.environ.get("FR_KOKORO_VOICE", "am_michael")
KOKORO_CACHE = Path(os.environ.get(
    "VOICEZERO_CACHE", str(Path.home() / ".cache" / "voicezero")))


# Segments not read by the voice that was asked for. The manifest turns these into a blocker: two CI
# videos went out for review in the edge-tts voice because the only trace was a line in the log.
FALLBACKS: list[str] = []


def available() -> dict[str, str]:
    """What this machine can actually do, for the preflight command."""
    out = {"edge": "ready (fallback, no key, gives word timings)",
           "aura": aura.available(),
           "paralang": paced.available()}
    try:
        import kokoro_onnx  # noqa: F401
        model = KOKORO_CACHE / "kokoro-v1.0.onnx"
        out["kokoro"] = ("ready" if model.exists()
                         else f"installed, model not cached at {model}")
    except ImportError:
        out["kokoro"] = "not installed (pip install kokoro-onnx, ~310MB model)"
    return out


def _kokoro(text: str, out_dir: Path, slug: str) -> Narration | None:
    """Local Kokoro synthesis. Returns None so the caller can fall back."""
    try:
        import numpy as np
        import soundfile as sf
        from kokoro_onnx import Kokoro
    except ImportError:
        return None
    model = KOKORO_CACHE / "kokoro-v1.0.onnx"
    voices = KOKORO_CACHE / "voices-v1.0.bin"
    if not (model.exists() and voices.exists()):
        return None
    try:
        kok = Kokoro(str(model), str(voices))
        samples, rate = kok.create(text, voice=KOKORO_VOICE, speed=1.0, lang="en-us")
        out_dir.mkdir(parents=True, exist_ok=True)
        wav = out_dir / f"{slug}.wav"
        sf.write(str(wav), np.asarray(samples), rate)
    except Exception:
        # Any backend failure is a fallback, never a lost render.
        return None
    mp3 = out_dir / f"{slug}.mp3"
    if shutil.which("ffmpeg"):
        proc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav),
             "-c:a", "libmp3lame", "-b:a", "192k", str(mp3)],
            capture_output=True)
        if proc.returncode == 0:
            wav.unlink(missing_ok=True)
        else:
            mp3 = wav
    else:
        mp3 = wav
    dur = probe_duration(mp3)
    if dur <= 0:
        return None
    # No word timings: kokoro-onnx does not expose them. Shorts captions
    # degrade to none rather than to wrong.
    return Narration(audio_path=mp3, duration_sec=dur, word_timings=[])


TAKE_VERSION = "2"    # raise it when the voice code changes how a line is read, so old takes are not reused


def narrate(text: str, out_dir: Path, slug: str, *, provider: str | None = None,
            warn: bool = True, shots: list[dict] | None = None) -> Narration:
    """One segment read aloud. A take is kept while its text and voice settings stay the same, so a second run (new
    pictures, a crash) neither spends the voice quota again nor changes the timing. A fallback take is never kept."""
    kept = Path(out_dir) / f"{slug}.take.json"
    acting = [[s["text"], s.get("mood", ""), s.get("pause", 0)] for s in shots or []]
    acting = acting if any(m or p for _, m, p in acting) else []
    key = "|".join([TAKE_VERSION, text, provider or PROVIDER, *([json.dumps(acting)] if acting else []), *(f"{k}={v}" for k, v in sorted(os.environ.items())
                                                  if k.startswith(("FR_TTS", "FR_VOICE", "FR_PARALANG_", "PARALANG_")))])
    try:
        d = json.loads(kept.read_text(encoding="utf-8"))
        if d["key"] == key and Path(d["audio"]).stat().st_size == d["size"]:
            return Narration(audio_path=Path(d["audio"]), duration_sec=d["seconds"], word_timings=[tuple(w) for w in d["words"]])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    n = _narrate(text, out_dir, slug, provider=provider, warn=warn, acting=acting)
    audio = Path(n.audio_path)
    bare = (provider or PROVIDER).lower() in ("paralang", "paced") and not n.word_timings and bool(text.strip())
    if bare and slug not in FALLBACKS:      # keeping it would keep the segment without captions on every later run
        print(f"  ! {slug} has no word times, so no captions: read it again")
    if slug not in FALLBACKS and not bare and audio.is_file():
        kept.write_text(json.dumps({"key": key, "audio": str(audio.resolve()), "size": audio.stat().st_size,
                                    "seconds": n.duration_sec, "words": n.word_timings}), encoding="utf-8")
    return n


def _narrate(text: str, out_dir: Path, slug: str, *, provider: str | None = None,
             warn: bool = True, acting: list[list] | None = None) -> Narration:
    """Synthesise one segment through the selected provider, edge-tts on failure."""
    choice = (provider or PROVIDER).lower()
    if choice in ("paralang", "paced"):
        # Paced narration (beats + emphasis, see paced.py). Falls through to
        # plain Aura, then edge-tts, so pacing can never cost a render.
        result = paced.narrate(text, Path(out_dir), slug, acting or None)
        if result is not None:
            return result
        if warn:
            print("  ! paralang unavailable, falling back to plain aura")
        FALLBACKS.append(slug)
        choice = "aura"
    if choice in ("aura", "deepgram"):
        # Aura-2 keeps captions working, unlike kokoro: it recovers word
        # timings by sending its own output back through Deepgram STT and
        # pairing those timestamps with the SUBMITTED text.
        result = aura.narrate(text, Path(out_dir), slug)
        if result is not None:
            return result
        if warn:
            print("  ! aura unavailable, falling back to edge-tts "
                  "(check DEEPGRAM_API_KEY)")
    if choice in ("kokoro", "local"):
        result = _kokoro(text, Path(out_dir), slug)
        if result is not None:
            return result
        if warn:
            print("  ! kokoro unavailable, falling back to edge-tts "
                  "(pip install kokoro-onnx)")
    if choice != "edge":
        if slug not in FALLBACKS:
            FALLBACKS.append(slug)
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning::{slug} is read by the edge-tts fallback voice, not the chosen one")
    return edge_narrate(text, out_dir, slug)
