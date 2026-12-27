"""Make a narration say the script and nothing else.

The voice model acts [mood] cues, but it reads unusual ones aloud ("soft tone"), sighs, or says a line twice. Those
stray sounds sit in the pauses between the script's own words, so they can be cut without touching a word.
"""
from __future__ import annotations

import difflib
import re

import numpy as np

from .aura import _norm, place

MOODS = {"neutral", "serious", "dramatic", "curious", "calm", "surprised", "sad", "excited", "happy", "angry", "sarcastic", "embarrassed"}
STEP = .02          # loudness is measured in slices this long
QUIET = .014        # RMS (of full scale) under this is a pause
APART = .10         # a stray sound has at least this much quiet on both sides
KEEP = .45          # pause left where something was cut
HITCH, HITCH_KEEP = .2, .12    # a silence inside a phrase ("in Paris to ... look at") is a hesitation: cut to HITCH_KEEP
LONGEST = .8        # no silence is longer: the voice sometimes stops for two seconds inside a sentence


def moods_only(marked: str) -> str:
    """Drop every [cue] that is not a plain mood, all but the last of a run, and one with no words after it."""
    s = re.sub(r"\[([^\]]*)\]", lambda m: f"[{m[1].strip().lower()}]" if m[1].strip().lower() in MOODS else " ", marked)
    s = re.sub(r"(\[\w+\]\s*)+(?=\[\w+\])", "", s)
    s = re.sub(r"(\s*\[\w+\])+\s*$", "", s)
    return re.sub(r"[ \t]+", " ", s).strip()


def _sounds(pcm: np.ndarray, sr: int) -> list[tuple[float, float]]:
    """[(start, end)] of every stretch of sound; quiet shorter than APART does not split one."""
    n = int(sr * STEP)
    x = pcm[: len(pcm) // n * n].astype(np.float32).reshape(-1, n) / 32768
    loud = np.sqrt((x ** 2).mean(axis=1)) > QUIET
    out: list[list[float]] = []
    for i in np.flatnonzero(loud):
        a = float(i) * STEP
        if out and a - out[-1][1] < APART:
            out[-1][1] = a + STEP
        else:
            out.append([a, a + STEP])
    return [(a, b) for a, b in out]


def strays(pcm: np.ndarray, sr: int, words: list[tuple[str, float, float]]) -> list[tuple[float, float]]:
    """Sounds that lie wholly in a pause between two script words, or after the last one."""
    total = len(pcm) / sr
    gaps = [(a[2], b[1]) for a, b in zip(words, words[1:])] + [(words[-1][2], total)] if words else []
    return [(a, b) for a, b in _sounds(pcm, sr) for lo, hi in gaps if a >= lo - .02 and b <= hi + .02 and hi - lo > .3]


def hitches(sounds: list[tuple[float, float]], words: list[tuple[str, float, float]]) -> list[tuple[float, float]]:
    """Silences with no punctuation near them in the script. Word times can be one word off, so the word on each side
    and the one before must all be bare: a real comma or full stop is never shortened."""
    out = []
    for (_, a), (b, _) in zip(sounds, sounds[1:]):
        if b - a <= HITCH:
            continue
        i = max((k for k, w in enumerate(words) if (w[1] + w[2]) / 2 < (a + b) / 2), default=0)
        near = words[max(0, i - 1):i + 2]
        if 0 < i < len(words) - 1 and not any(re.search(r"[^\w\s'’]$", w[0]) for w in near):
            out.append((a, b))
    return out


def cut(pcm: np.ndarray, sr: int, words: list[tuple[str, float, float]]) -> tuple[np.ndarray, list[tuple[str, float, float]]]:
    """The audio without its strays, and the word times moved to match. Such a pause becomes KEEP long, and
    any other silence at most LONGEST."""
    bad, sounds, total = strays(pcm, sr, words), _sounds(pcm, sr), len(pcm) / sr
    good = [s for s in sounds if s not in bad]
    spans: list[tuple[float, float]] = []
    for a, b in bad:
        before = max((e for _, e in good if e <= a), default=0.0)
        after = min((s for s, _ in good if s >= b), default=total)
        lo, hi = before + KEEP / 2, after - KEEP / 2 if after < total else total
        if hi > lo and (lo, hi) not in spans:
            spans.append((lo, hi))
    for (_, a), (b, _) in zip(good, good[1:]):
        if b - a > LONGEST + .1 and not any(lo < b and hi > a for lo, hi in spans):
            spans.append((a + LONGEST / 2, b - LONGEST / 2))
    for a, b in hitches(good, words):
        if not any(lo < b and hi > a for lo, hi in spans):
            spans.append((a + HITCH_KEEP / 2, b - HITCH_KEEP / 2))
    if not spans:
        return pcm, words
    spans.sort()
    fade, parts, at = int(sr * .01), [], 0
    for lo, hi in spans:
        parts.append(pcm[at:int(lo * sr)].astype(np.float32))
        at = int(hi * sr)
    parts.append(pcm[at:].astype(np.float32))
    for k, p in enumerate(parts):
        if len(p) > 2 * fade:
            if k:
                p[:fade] *= np.linspace(0, 1, fade)
            if k < len(parts) - 1:
                p[-fade:] *= np.linspace(1, 0, fade)

    def moved(t: float) -> float:
        return t - sum(min(t, hi) - lo for lo, hi in spans if t > lo)
    return np.concatenate(parts).astype(np.int16), [(w, moved(a), moved(b)) for w, a, b in words]


def hold(pcm: bytes, sr: int, words: list[tuple[str, float, float]], holds: dict[int, float]) -> tuple[bytes, list[tuple[str, float, float]]]:
    """Real silence after a word: {word index: seconds}. It goes into the quietest moment between that word and the next,
    because word times are a little off and a cut inside a word is heard at once."""
    x = np.frombuffer(pcm, dtype=np.int16)
    n, total, puts = int(sr * STEP), len(x) / sr, []
    for i, secs in sorted(holds.items()):
        if not 0 <= i < len(words) or secs <= 0:
            continue
        lo, hi = (words[i][1] + words[i][2]) / 2, (words[i + 1][1] + words[i + 1][2]) / 2 if i + 1 < len(words) else total
        if i + 1 == len(words):
            puts.append((total, secs, i))
            continue
        part = x[int(lo * sr):int(hi * sr)].astype(np.float32)
        part = part[: len(part) // n * n].reshape(-1, n)
        if not len(part):
            continue
        loud = np.convolve(np.sqrt((part ** 2).mean(axis=1)), np.ones(3) / 3, mode="same")
        puts.append((lo + (int(loud.argmin()) + .5) * STEP, secs, i))
    out, at = [], 0
    for t, secs, _ in puts:
        out += [x[at:int(t * sr)], np.zeros(int(secs * sr), dtype=np.int16)]
        at = int(t * sr)
    out.append(x[at:])
    late = lambda k: sum(secs for _, secs, i in puts if i < k)  # noqa: E731
    return np.concatenate(out).tobytes(), [(w, a + late(k), b + late(k)) for k, (w, a, b) in enumerate(words)]


def extra_words(heard: list[tuple[str, float, float]], text: str) -> list[str]:
    """Words that were really spoken (they took time) but are not in the script."""
    script, got = [_norm(w) for w in text.split()], [_norm(h[0]) for h in heard]
    ops = difflib.SequenceMatcher(None, script, got, autojunk=False).get_opcodes()
    return [heard[j][0] for op, _, _, j1, j2 in ops if op == "insert" for j in range(j1, j2) if got[j] and heard[j][2] - heard[j][1] > .12]


def tidy(pcm: bytes, sr: int, text: str, heard: list[tuple[str, float, float]], listen) -> tuple[bytes, list, list[str]]:
    """(audio, word times, words still not in the script). `listen(pcm)` transcribes; the cut version is transcribed
    again and only used when no script word went missing."""
    words = place(text.split(), heard)
    if not words:
        return pcm, [], extra_words(heard, text)
    x = np.frombuffer(pcm, dtype=np.int16)
    y, moved = cut(x, sr, words)
    if len(y) == len(x):
        return pcm, words, extra_words(heard, text)
    again = listen(y.tobytes())
    if _hits(again, text) < _hits(heard, text):
        return pcm, words, extra_words(heard, text)
    return y.tobytes(), place(text.split(), again) or moved, extra_words(again, text)


NUMBERS = dict(zip(map(str, range(13)), "zero one two three four five six seven eight nine ten eleven twelve".split()))


def _hits(heard: list, text: str) -> int:
    """Script words found in the transcript. The transcriber writes 7 one time and seven the next: the same word."""
    a, b = ([NUMBERS.get(_norm(w), _norm(w)) for w in ws] for ws in (text.split(), [h[0] for h in heard]))
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return sum(b.size for b in m.get_matching_blocks())
