"""Weather and water for survival stories, made from noise: python scripts/make_nature.py writes assets/sounds/*.wav."""
import json
import wave
from pathlib import Path

import numpy as np

SR, HERE = 48000, Path(__file__).resolve().parent.parent / "assets" / "sounds"
rng = np.random.default_rng(11)


def band(seconds, lo, hi):
    n = int(SR * seconds)
    f, spec = np.fft.rfftfreq(n, 1 / SR), np.fft.rfft(rng.standard_normal(n))
    x = np.fft.irfft(spec / (1 + (lo / np.maximum(f, 1)) ** 4) / (1 + (f / hi) ** 4), n)
    return x / np.abs(x).max()


def swell(seconds, every, low):
    """A slow random rise and fall between `low` and 1."""
    k = max(4, int(seconds / every) + 2)
    return np.interp(np.linspace(0, k - 1, int(SR * seconds)), np.arange(k), rng.uniform(low, 1, k))


def ticks(seconds, per_second, lo, hi, length):
    """Many tiny knocks: rain drops, a fire."""
    out, n = np.zeros(int(SR * seconds)), int(SR * length)
    for at in rng.integers(0, len(out) - n, int(seconds * per_second)):
        out[at:at + n] += band(length, lo, hi) * np.exp(-np.linspace(0, 7, n)) * rng.uniform(.1, 1) ** 2
    return out / np.abs(out).max()


def save(name, x, fade=.8):
    n = int(SR * fade)
    x = x.copy()
    x[-n:] *= np.linspace(1, 0, n)
    if fade > .5:
        x[:n] *= np.linspace(0, 1, n)
    with wave.open(str(HERE / f"{name}.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((x / np.abs(x).max() * .9 * 32767).astype(np.int16).tobytes())


def main():
    save("wind", band(9, 180, 700) * swell(9, 1.1, .25) + .25 * band(9, 900, 1600) * swell(9, .7, 0) ** 2)
    t = np.arange(SR * 10) / SR
    save("waves", band(10, 90, 900) * (.18 + .82 * np.clip(np.sin(2 * np.pi * t / 5), 0, 1) ** 1.5) + .2 * band(10, 1500, 5000) * np.clip(np.sin(2 * np.pi * (t - .5) / 5), 0, 1) ** 3)
    save("rain", .5 * band(9, 900, 7000) + .8 * ticks(9, 90, 1200, 6000, .012))
    save("fire", .25 * band(8, 80, 500) * swell(8, .5, .4) + ticks(8, 14, 700, 5000, .02))
    t = np.arange(SR * 6) / SR
    save("thunder", band(6, 25, 130) * np.minimum(1, t * 14) * np.exp(-t * .75) * swell(6, .35, .3) + .3 * band(6, 200, 1500) * np.exp(-t * 6))
    t = np.arange(int(SR * 1.6)) / SR
    save("crack", band(1.6, 500, 6000) * np.exp(-t * 26) + .6 * band(1.6, 60, 260) * np.exp(-t * 6), .3)
    f = HERE / "credits.json"
    c = json.loads(f.read_text("utf-8"))
    c.update({f"{n}.wav": {"title": "made here", "creator": "", "license": "cc0"} for n in ("wind", "waves", "rain", "fire", "thunder", "crack")})
    f.write_text(json.dumps(c, indent=1, ensure_ascii=False), "utf-8")


if __name__ == "__main__":
    main()
