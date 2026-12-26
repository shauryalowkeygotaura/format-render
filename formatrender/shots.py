"""Break one narrated beat into several short shots.

WHY
---
The old renderer was one beat, one still, one Ken-Burns push across the whole
beat. On a real render that meant a single photograph on screen for 29 seconds.
Educational faceless video wants the picture to change every 3 to 5 seconds, so
that was between 6x and 10x too slow, and no amount of script or caption work
survives a slideshow.

It also fixes a second defect. The old code searched ONE cue for the whole beat,
so a beat about uncharted asteroids fetched a picture of Mars and held it for
half a minute. Here each shot derives its own cue from the SPAN OF NARRATION IT
COVERS, so the picture tracks what is actually being said at that moment. A
wrong match now costs 4 seconds instead of 30, and is far less likely because
the query is narrower.

Shots are deduplicated by image CONTENT, not filename: Commons happily returns
the same file for two related queries, and repeating a picture inside one beat
looks worse than the beat having fewer, longer shots.
"""
from __future__ import annotations

import hashlib
import math
import re
import shutil
import subprocess
from pathlib import Path

# Middle of the 3 to 5 second window the retention research points at. Shots are
# derived from narration spans, so this is a target rather than a hard cut.
SHOT_SECONDS = 2.6
# A drawn card has a headline to read and its own build-up, so it stays up longer than footage.
CARD_SECONDS = 3.6
# Under this a shot reads as a flicker rather than an image.
MIN_SHOT_SECONDS = 2.2
# A cue needs a few words behind it to be worth searching separately.
MIN_WORDS_PER_SHOT = 3

_STOP = {
    "the", "a", "an", "and", "or", "but", "of", "to", "in", "on", "at", "by",
    "for", "with", "from", "that", "this", "these", "those", "it", "its",
    "is", "are", "was", "were", "be", "been", "being", "as", "than", "then",
    "there", "their", "they", "them", "we", "our", "you", "your", "has",
    "have", "had", "will", "would", "could", "can", "may", "might", "not",
    "one", "two", "about", "into", "over", "under", "more", "most", "very",
    "which", "what", "when", "where", "who", "how", "why", "all", "some",
}


def _keywords(text: str, limit: int = 4) -> list[str]:
    """Distinctive words from a narration span, in order of appearance.

    Proper nouns first: in this material they are the names (Apophis, Bennu,
    OSIRIS-REx) that make a search specific, and a generic query is exactly what
    returns yet another stock photograph of Earth.

    Partitioning is case-INSENSITIVE. Comparing against the capitalised list
    directly let a word that appears both sentence-initial and mid-sentence land
    in both buckets, burning two of the four keyword slots on one word.
    """
    words = re.findall(r"[A-Za-z][A-Za-z0-9'-]{2,}", text or "")
    proper, common, seen = [], [], set()
    for w in words:
        low = w.lower()
        if low in _STOP or low in seen:
            continue
        seen.add(low)
        (proper if w[0].isupper() else common).append(w)
    return (proper + common)[:limit]


def plan(duration: float, words: int | None = None, seconds: float = SHOT_SECONDS) -> int:
    """How many shots to cut this beat into.

    Guards the boundaries because `duration` comes from ffprobe, which can hand
    back NaN or a negative on a malformed file.
    """
    try:
        d = float(duration)
    except (TypeError, ValueError):
        return 1
    if not math.isfinite(d) or d <= MIN_SHOT_SECONDS:
        return 1
    n = max(1, int(round(d / seconds)))
    if words is not None and words > 0:
        # Never ask for more shots than the narration can supply distinct cues
        # for, or the extra shots fall back to one shared cue, dedupe away, and
        # leave the beat visually shorter than its audio.
        n = min(n, max(1, words // MIN_WORDS_PER_SHOT))
    return n


def frame_counts(total: int, n: int) -> list[int]:
    """`total` frames cut into n shots that add up to exactly `total` (no per-shot rounding loss)."""
    edges = [round(k * total / n) for k in range(n + 1)]
    return [b - a for a, b in zip(edges, edges[1:])]


def spans(narration: str, n: int) -> list[str]:
    """The words spoken during each of n equal shots."""
    words = (narration or "").split()
    return [" ".join(words[k * len(words) // n:(k + 1) * len(words) // n]) for k in range(n)]


def shot_cues(narration: str, fallback: str, n: int) -> list[str]:
    """One search cue per shot, each drawn from the words that shot covers."""
    words = (narration or "").split()
    if n <= 1 or not words:
        return [fallback or (narration or "")[:120]] * max(1, n)
    cues: list[str] = []
    total = len(words)
    for k in range(n):
        # Proportional slicing. Integer division with a fixed stride made the
        # LAST span absorb every remainder word, so the final shot got the
        # broadest, least specific cue, which is backwards.
        lo = (k * total) // n
        hi = ((k + 1) * total) // n
        span = words[lo:hi] or words[lo:lo + 1]
        kws = _keywords(" ".join(span))
        cues.append(" ".join(kws) if kws else (fallback or " ".join(span)))
    return cues


def digest(path: Path) -> str:
    """Content key for dedupe. Falls back to the path when unreadable, so an
    unreadable file still counts as itself rather than colliding with others."""
    try:
        return hashlib.sha1(Path(path).read_bytes()).hexdigest()
    except OSError:
        return f"path:{path}"


def concat(parts: list[Path], frames: list[int], out: Path, fps: int) -> Path:
    """Join a beat's shots into one silent track of exactly sum(frames) frames.

    Every shot is cut or held to its own frame count here, whatever length its file really has.
    Shots come from five sources that each round differently (drawn cards to 0.1 s), and a track
    that ran short used to take the end of the narration with it: 414 s planned, 124 s shipped.
    """
    if not parts or len(parts) != len(frames):
        raise RuntimeError(f"shot concat got {len(parts)} shots and {len(frames)} lengths")
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("ffmpeg not found on PATH")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    graph = []
    for k, (p, n) in enumerate(zip(parts, frames)):
        cmd += ["-threads", "2", "-i", str(p)]
        graph.append(f"[{k}:v]fps={fps},tpad=stop_mode=clone:stop_duration={n / fps:.3f},"
                     f"trim=end_frame={n},setpts=PTS-STARTPTS,setsar=1,format=yuv420p[v{k}]")
    graph.append("".join(f"[v{k}]" for k in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]")
    proc = subprocess.run(
        cmd + ["-filter_complex", ";".join(graph), "-map", "[v]", "-frames:v", str(sum(frames)),
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p", "-an", str(out)],
        capture_output=True, text=True)
    if proc.returncode != 0:
        tail = " | ".join((proc.stderr or "").strip().splitlines()[-2:])
        raise RuntimeError(f"shot concat failed (exit {proc.returncode})"
                           + (f": {tail}" if tail else " with no stderr"))
    return out
