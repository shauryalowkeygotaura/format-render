"""Paced narration through paralang (Code/paralang): pauses and emphasis that
make the intense lines land, instead of one flat read.

    FR_TTS_PROVIDER=paralang                  the default provider (voice.py)
    FR_PARALANG_ENGINE=orpheus|aura           orpheus (default, voice diana) or aura = Andromeda with
                                              sentence gaps + "..." beats (DEEPGRAM_API_KEY);
                                              orpheus = Groq, ACTS [serious]/[dramatic],
                                              needs only GROQ_API_KEY
    FR_PARALANG_VOICE=diana                   engine voice (defaults per engine)
    FR_PARALANG_MARKUP=0                      skip the LLM markup pass (text is
                                              used as written, marks and all)

Why both engines exist: the 2026-10-08 A/B (Code/paralang/samples/ab) showed
Aura cannot be paced by cutting and slowing fragments (it became unintelligible)
but stays clean with sentence-level gaps; Orpheus performs the emotion itself
from one request per paragraph. Which sounds better is an ear decision.

Captions keep working on either engine. orpheus: Groq Whisper word timestamps
(paralang.orpheus.align, windowed for long scripts), Deepgram alignment as the
backup if Groq fails and a DEEPGRAM_API_KEY exists. aura: Deepgram alignment
on the CLEAN text, the same path Aura narration uses.
Returns None on any failure so voice.narrate falls back like every provider.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import wave
import zlib
from pathlib import Path

from . import aura, tidy
from .tts import Narration, probe_duration

ENGINE = os.environ.get("FR_PARALANG_ENGINE", "orpheus").strip().lower()   # Shaurya picked E_orpheus_diana_onecall by ear (2026-11-24)
VOICE = os.environ.get("FR_PARALANG_VOICE", "").strip() or None
MARKUP = os.environ.get("FR_PARALANG_MARKUP", "1").strip() != "0"


def available() -> str:
    try:
        import paralang  # noqa: F401
    except ImportError:
        return "not installed (pip install -e Code/paralang)"
    if ENGINE == "orpheus":
        need = []
        if not any(os.environ.get(k, "").strip() for k in ("GROQ_API_KEY", "GROQ_API_KEYS")):
            need = ["GROQ_API_KEY"]
    else:
        need = ["DEEPGRAM_API_KEY"] + (["GROQ_API_KEY"] if MARKUP else [])
    missing = [k for k in need if not os.environ.get(k, "").strip()]
    return f"engine={ENGINE}, " + (f"missing {', '.join(missing)}" if missing else "ready")


def _spoken_text(marked: str) -> str:
    """What is actually said: markup and [emotion] tags removed."""
    from paralang.emotion import _TAG_RE, clean
    return clean(_TAG_RE.sub(" ", marked))


class VoiceSpent(RuntimeError):
    """Every Groq key is out of voice quota."""


def _kept(kind: str, *what: str) -> Path | None:
    """Where this answer from Groq is kept for the next run, or None. FR_KEEP_SPEECH=<folder> turns it on (render.yml does):
    a run that hits the daily limit loses its machine, and the next one paid for the same lines again."""
    folder = os.environ.get("FR_KEEP_SPEECH", "").strip()
    return Path(folder) / f"{hashlib.sha256(json.dumps(what).encode()).hexdigest()}.{kind}" if folder else None


def _keep(file: Path | None, data: bytes) -> None:
    """All of it or nothing: a half-written file must not be read back as speech."""
    if not file or not data:
        return
    part = file.with_name(f"{file.name}.{threading.get_ident()}.part")
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(data)
        part.replace(file)
    except OSError as e:
        print(f"  ! speech not kept for the next run ({e})")


def _read(file: Path | None) -> bytes:
    try:
        return file.read_bytes() if file else b""
    except OSError:
        return b""


def _whole_voice() -> None:
    """paralang reads a chunk in the edge voice when Groq's quota is spent and tells nobody, so half a segment changed voice
    and the take was kept as good. An error it does not catch makes the whole segment fall back, which voice.py records."""
    from paralang import orpheus
    synth = orpheus.synth
    if getattr(synth, "whole_voice", False):
        return

    def speak(text: str, voice: str = "diana", *, live: bool = False) -> bytes:
        kept = _kept("pcm", orpheus.MODEL, voice, text)
        if pcm := _read(kept):
            return pcm
        try:
            pcm = synth(text, voice, live=live)
        except orpheus.RateLimited as e:
            raise VoiceSpent(str(e)) from e
        _keep(kept, pcm)
        return pcm
    speak.whole_voice = True
    orpheus.synth = speak


MARKUP_WAIT = 15.0    # seconds one key gets; three keys at most


def _marked(text: str, slug: str) -> str:
    """The text with pauses marked. paralang uses one key and sleeps as long as Groq says when its quota is spent, which
    hung a render for good (2026-12-26): so each key gets a time limit, the next one is tried, then the text goes unmarked."""
    from paralang.markup import annotate
    kept = _kept("txt", "marks", text)          # other marks would be other words to the voice: nothing kept would fit
    if was := _read(kept):
        return was.decode("utf-8")
    keys = [k.strip() for k in [*os.environ.get("GROQ_API_KEYS", "").split(","), os.environ.get("GROQ_API_KEY", "")] if k.strip()]
    keys = list(dict.fromkeys(keys))
    first = zlib.crc32(slug.encode()) % len(keys) if keys else 0
    for key in [*keys[first:], *keys[:first]][:3]:
        got: list[str] = []

        def ask(key: str = key, got: list[str] = got) -> None:
            try:
                got.append(annotate(text, key=key))
            except Exception:  # noqa: BLE001 - a dead key: the next one gets its turn
                pass
        t = threading.Thread(target=ask, daemon=True)
        t.start()
        t.join(MARKUP_WAIT)
        if got:
            _keep(kept, got[0].encode("utf-8"))
            return got[0]
    print(f"  ! no pause marks for {slug}: Groq gave no answer in time; read as written")
    return text


def narrate(text: str, out_dir: Path, slug: str, acting: list[list] | None = None) -> Narration | None:
    """`acting`: [[words, mood, pause after]], written by hand for a story; it replaces the pause marks a model guesses."""
    try:
        from paralang.emotion import express
        from paralang.say import SR, aura_pcm, orpheus_pcm
    except ImportError:
        return None
    if not text.strip():
        return None

    marked = text
    if acting:
        marked = tidy.moods_only(" ".join(f"[{mood}] {said}" if mood else said for said, mood, _ in acting))
    elif MARKUP:
        try:
            marked = tidy.moods_only(_marked(text, slug))
        except Exception as e:  # noqa: BLE001 - markup is an enhancement, never a blocker
            print(f"  ! paralang markup skipped ({type(e).__name__}); using the text as written")

    try:
        script = express(marked)
        if ENGINE == "orpheus":
            _whole_voice()
            pcm = orpheus_pcm(script, VOICE or "diana")
        else:
            pcm = aura_pcm(script, VOICE or aura.resolve_voice(None))
    except (Exception, SystemExit) as e:  # noqa: BLE001 - fall back, never lose a render
        print(f"  ! paralang {ENGINE} failed ({type(e).__name__}: {str(e)[:120]})")
        return None

    words: list[tuple[str, float, float]] = []
    if ENGINE == "orpheus":
        try:
            from paralang.orpheus import align
            pcm, words, extra = tidy.tidy(pcm, SR, text, align(pcm), align)
            if extra:
                print(f"  ! {slug}: the voice also says {' '.join(extra)!r}, which is not in the script")
        except Exception as e:  # noqa: BLE001 - keep the take as it is
            print(f"  ! {slug}: narration not checked against the script ({type(e).__name__}: {str(e)[:100]})")

    if acting and words:
        ends = [sum(len(a[0].split()) for a in acting[:k + 1]) - 1 for k in range(len(acting))]
        pcm, words = tidy.hold(pcm, SR, words, {e: a[2] for e, a in zip(ends, acting) if a[2]})

    out_dir.mkdir(parents=True, exist_ok=True)
    wav, mp3 = out_dir / f"{slug}.paced.wav", out_dir / f"{slug}.mp3"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm)
    proc = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav),
                           "-codec:a", "libmp3lame", "-q:a", "3", str(mp3)], capture_output=True)
    wav.unlink(missing_ok=True)
    if proc.returncode != 0:
        mp3.unlink(missing_ok=True)
        return None
    dur = probe_duration(mp3)
    if dur <= 0:
        mp3.unlink(missing_ok=True)
        return None
    # The markup is kept beside the audio, so a reviewer can see why a line paused.
    (out_dir / f"{slug}.marked.txt").write_text(marked, encoding="utf-8")
    spoken = re.sub(r"\s+", " ", _spoken_text(marked)).strip()
    return Narration(audio_path=mp3, duration_sec=dur, word_timings=words or _timings(pcm, mp3, spoken))


def _timings(pcm: bytes, mp3: Path, spoken: str) -> list[tuple[str, float, float]]:
    """Caption word timings. Orpheus: Groq Whisper first (Groq-only setups get
    captions), Deepgram as backup. Aura: Deepgram, as before."""
    if ENGINE == "orpheus":
        try:
            from paralang.orpheus import align
            words = align(pcm, spoken)
            if words:
                return words
        except Exception as e:  # noqa: BLE001 - try Deepgram, then no captions, never no render
            print(f"  ! groq alignment failed ({type(e).__name__}: {str(e)[:100]})")
        if not os.environ.get("DEEPGRAM_API_KEY", "").strip():
            return []
    return aura._word_timings(mp3, spoken)
