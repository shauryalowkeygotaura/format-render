"""Sequences built from single recorded hits: steps coming closer, a heart that speeds up, a deep impact.

    python scripts/make_sounds.py        # writes assets/sounds/{steps,heart,boom}.wav
"""
import json
import subprocess
import wave
from pathlib import Path

import numpy as np

SR, HERE = 48000, Path(__file__).resolve().parent.parent / "assets" / "sounds"
rng = np.random.default_rng(4)


def load(name):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(next(HERE.glob(name + ".*"))), "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, np.float32)
    return x / np.abs(x).max()


def room(x, seconds, wet):
    ir = rng.standard_normal(int(SR * seconds)) * np.exp(-np.linspace(0, 7, int(SR * seconds)))
    n = len(x) + len(ir)
    y = np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(ir, n), n)
    return np.pad(x, (0, len(ir))) + wet * y / np.abs(y).max()


def save(name, x):
    x = (x / np.abs(x).max() * .9 * 32767).astype(np.int16)
    with wave.open(str(HERE / f"{name}.wav"), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR), w.writeframes(x.tobytes())


def thump(freq, seconds, drop=.5):
    t = np.arange(int(SR * seconds)) / SR
    return np.sin(2 * np.pi * freq * (t - drop * t * t / seconds / 2)) * np.exp(-t * 5 / seconds) * np.minimum(1, t * 250)


step, out = load("footsteps-stairs"), np.zeros(SR * 5)
for k in range(8):                                          # 4.2 s, louder and brighter as they come down
    s = np.interp(np.arange(0, len(step), rng.uniform(.92, 1.08) * (1 if k % 2 else .94)), np.arange(len(step)), step)
    near, at = (k + 1) / 8, int(SR * k * .54)
    out[at:at + len(s)] += s * (.18 + .82 * near ** 1.6)
save("steps", room(out, 1.1, .5))

out, at = np.zeros(SR * 14), 0.
for k in range(17):                                         # 62 to 112 beats a minute
    for d, g in ((0, 1.), (.17, .7)):
        b, i = thump(58, .2), int(SR * (at + d))
        out[i:i + len(b)] += b * g
    at += 60 / (62 + 50 * k / 16)
save("heart", out[:int(SR * (at + .4))])

hit = np.pad(thump(46, 1.6, .7), (0, SR // 2)) + .2 * np.pad(load("wooden-chest-close")[:SR // 4], (0, int(SR * 2.1) - SR // 4))
save("boom", room(hit, 1.6, .25))
f = HERE / "credits.json"
c = json.loads(f.read_text("utf-8"))
c["steps.wav"] = c["footsteps-stairs.mp3"]
c["heart.wav"] = c["boom.wav"] = {"title": "made here", "creator": "", "license": "cc0"}
f.write_text(json.dumps(c, indent=1, ensure_ascii=False), "utf-8")
