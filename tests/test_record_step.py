"""The step that writes a finished video into rendered.txt, run exactly as the workflow has it."""
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
BASH = next((b for b in (r"C:\Program Files\Git\bin\bash.exe", shutil.which("bash")) if b and Path(b).exists()), None)


def git(where, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=where, check=True, capture_output=True, text=True).stdout


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_a_push_during_the_render_does_not_lose_the_record(tmp_path):
    step = (ROOT / ".github/workflows/render.yml").read_text(encoding="utf-8").split("- name: Record rendered brief")[1].split("run: |\n")[1]
    step = re.sub(r"\$\{\{.*?\}\}", "7", textwrap.dedent(step))
    git(tmp_path, "init", "-q", "--bare", "-b", "master", "origin.git")
    git(tmp_path, "clone", "-q", "origin.git", "owner")
    owner = tmp_path / "owner"
    (owner / "rendered.txt").write_text("old-story\n", newline="\n")
    git(owner, "add", "."); git(owner, "commit", "-qm", "one"); git(owner, "push", "-q", "origin", "HEAD:master")
    git(tmp_path, "clone", "-q", "--depth", "1", (tmp_path / "origin.git").as_uri(), "runner")       # as actions/checkout does
    (owner / "README.md").write_text("changed while the video was drawn")
    git(owner, "add", "."); git(owner, "commit", "-qm", "two"); git(owner, "push", "-q", "origin", "HEAD:master")
    (tmp_path / "step.sh").write_text(step, newline="\n")
    import os
    r = subprocess.run([BASH, "../step.sh"], cwd=tmp_path / "runner", env={**os.environ, "BRIEF": "new-story"}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert git(tmp_path / "origin.git", "show", "master:rendered.txt").split() == ["old-story", "new-story"]
    assert git(tmp_path / "origin.git", "show", "master:README.md")
