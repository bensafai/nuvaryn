"""The source scan of the reload supervisor."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from nuvaryn.runtime.supervisor import snapshot


def test_scans_python_files_outside_the_skipped_folders(tmp_path: Path) -> None:
    for name in ("app/a.py", ".venv/lib/b.py", "app/__pycache__/c.py", "app/d.txt"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    assert list(snapshot(tmp_path)) == [tmp_path / "app" / "a.py"]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need a privilege on Windows")
def test_a_file_that_is_gone_at_stat_time_is_left_out(tmp_path: Path) -> None:
    (tmp_path / "kept.py").touch()
    (tmp_path / "gone.py").symlink_to(tmp_path / "missing.py")  # listed, but stat fails

    assert list(snapshot(tmp_path)) == [tmp_path / "kept.py"]
