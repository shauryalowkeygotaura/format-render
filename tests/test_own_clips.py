"""Ready-made clips in a brief: read, fitted to the video, and skipped safely when unusable."""
import json
import subprocess

from formatrender import brief, visuals


def test_clips_are_read_and_bad_entries_dropped(tmp_path):
    p = tmp_path / "b.json"
    p.write_text(json.dumps({"title": "T", "topic": "t", "hook": "Something happened.", "gate": {"passed": True},
                             "hook_clips": [{"file": "a.mp4"}, "nope"],
                             "beats": [{"beat": 1, "narration": "One two three.", "visual": "sea",
                                        "clips": [{"file": "b.mp4", "from": 2}, {"from": 1}]}]}), encoding="utf-8")
    b = brief.load_brief(str(p))
    assert b.hook_clips == [{"file": "a.mp4"}]
    assert b.beats[0].clips == [{"file": "b.mp4", "from": 2}]


def test_own_clip_fills_the_shot_even_when_the_source_is_short(tmp_path):
    src = tmp_path / "s.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=640x480:r=25:d=1", str(src)], check=True)
    out = visuals.own_clip({"file": str(src), "from": 0.5}, tmp_path / "o", 2.0, (1280, 720))
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height:format=duration",
                                      "-of", "json", str(out)], capture_output=True, text=True).stdout)
    assert (info["streams"][0]["width"], info["streams"][0]["height"]) == (1280, 720)
    assert abs(float(info["format"]["duration"]) - 2.0) < 0.1
    assert visuals.own_clip({"file": "missing.mp4"}, tmp_path / "o", 2.0, (1280, 720)) is None


def test_a_square_photo_is_cropped_not_stretched(tmp_path):
    """A circle in a square photo must still be a circle in the 16:9 shot."""
    import cv2
    import numpy as np
    img = np.zeros((800, 800, 3), np.uint8)
    cv2.circle(img, (400, 300), 120, (255, 255, 255), -1)
    cv2.imwrite(str(tmp_path / "p.png"), img)
    out = visuals.ken_burns(tmp_path / "p.png", tmp_path / "o.mp4", 0.3, (640, 360))
    ok, frame = cv2.VideoCapture(str(out)).read()
    ys, xs = np.where(frame[:, :, 0] > 128)
    assert ok and abs((np.ptp(xs) + 1) / (np.ptp(ys) + 1) - 1) < 0.05
