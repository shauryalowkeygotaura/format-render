"""Refuse a long video that is broken, so nobody has to catch it by watching. Exit 1 with the reasons.

    python scripts/check_long.py render.log output/<slug>/manifest.json
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path


def _length(video: Path, stream: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "stream=duration", "-of", "csv=p=0", str(video)],
                       capture_output=True, text=True, timeout=60)
    try:
        return float(r.stdout.strip().splitlines()[0].strip(","))
    except (IndexError, ValueError):
        return 0.0


def problems(log: str, manifest: Path) -> list[str]:
    out = []
    if "using one track instead" in log:
        out.append("music tracks are missing: it would play one flat track")
    if "MUSIC CREDIT MISSING" in json.loads(manifest.read_text(encoding="utf-8")).get("description", ""):
        out.append("a music track has no credit")
    videos = sorted(manifest.parent.glob("*.mp4"), key=lambda v: -v.stat().st_size)
    if not videos:
        return [*out, "there is no video"]
    v = videos[0]
    pic, snd = _length(v, "v:0"), _length(v, "a:0")
    if pic < 45 or abs(pic - snd) > 1.0:
        out.append(f"picture {pic:.1f}s, sound {snd:.1f}s")
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(v), "-vf",
                        "scale=320:-2,blackdetect=d=1.5:pix_th=0.03,freezedetect=n=-65dB:d=8",
                        "-af", "volumedetect,silencedetect=n=-50dB:d=5", "-f", "null", "-"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=1200)
    if r.returncode:
        return [*out, f"it cannot be played: {r.stderr[-200:]}"]
    loud = re.search(r"mean_volume: (-?[\d.]+)", r.stderr)
    if not loud or float(loud[1]) < -30:
        out.append("it is almost silent")
    for what, found in (("black picture", r"black_start:([\d.]+)"), ("the picture freezes", r"freeze_start: ([\d.]+)"),
                        ("5 seconds without any sound", r"silence_start: ([\d.]+)")):
        out += [f"{what} at {float(t):.0f}s" for t in re.findall(found, r.stderr) if float(t) < pic - 8]
    return out


if __name__ == "__main__":
    bad = problems(Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace"), Path(sys.argv[2]))
    for b in bad:
        print(f"::error::video check: {b}")
    print("video check: " + ("FAILED" if bad else "ok"))
    sys.exit(bool(bad))
