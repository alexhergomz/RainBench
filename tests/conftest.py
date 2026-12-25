import pathlib
import shutil
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def run_folder(tmp_path):
    """A run folder with the SDK, as the server creates it."""
    (tmp_path / "work").mkdir()
    shutil.copytree(ROOT / "sdk", tmp_path / "public/sdk")
    (tmp_path / "public/days").mkdir()
    (tmp_path / "days").mkdir()
    return tmp_path


@pytest.fixture(autouse=True)
def own_window_file(tmp_path_factory, monkeypatch):
    """Keep the tests from delaying a real game, which reads the gap between windows from this file."""
    from rainbench import machine

    monkeypatch.setattr(machine, "LAST", tmp_path_factory.mktemp("window") / "last")
