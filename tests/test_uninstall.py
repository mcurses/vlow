"""uninstall.remove against a fake home folder.

conftest.py already points HOME at a temporary directory before vlow is
imported; on top of that every path remove() touches is pointed into this
test's tmp_path, and launchctl and stop_running are replaced, so nothing
here can reach the real login agent, CLI link or data.
"""

import os
import subprocess
from pathlib import Path

import pytest

from vlow import cli_link, local_models, login_item, uninstall


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    data = h / "Library" / "Application Support" / "vlow"
    config = h / ".config" / "vlow" / "config.toml"
    logs = h / "Library" / "Logs" / "vlow"
    plist = h / "Library" / "LaunchAgents" / "com.vlow.plist"
    link = h / ".local" / "bin" / "vlow"

    monkeypatch.setattr(uninstall, "DATA_DIR", data)
    monkeypatch.setattr(uninstall, "CONFIG_PATH", config)
    monkeypatch.setattr(login_item, "PLIST_PATH", plist)
    monkeypatch.setattr(login_item, "LOG_DIR", logs)
    monkeypatch.setattr(cli_link, "LINK_PATH", link)

    def no_subprocess(*a, **k):
        raise AssertionError(f"a test tried to run {a!r}")

    monkeypatch.setattr(subprocess, "run", no_subprocess)
    monkeypatch.setattr(login_item, "_launchctl", no_subprocess)
    monkeypatch.setattr(uninstall, "stop_running", no_subprocess)

    removed_models = []

    def fake_remove(model):
        removed_models.append(model.key)
        if model.key.startswith("parakeet"):
            raise RuntimeError("downloading")
        return 3_000_000_000

    monkeypatch.setattr(local_models, "remove", fake_remove)

    (data / "recordings").mkdir(parents=True)
    (data / "recordings" / "a.wav").write_bytes(b"x")
    config.parent.mkdir(parents=True)
    config.write_text('board = ""\n')
    logs.mkdir(parents=True)
    (logs / "vlow.log").write_text("log")
    plist.parent.mkdir(parents=True)
    plist.write_text("<plist/>")
    link.parent.mkdir(parents=True)
    os.symlink("/Applications/vlow.app/Contents/MacOS/vlow", link)

    for p in (data, config, logs, plist, link):
        assert str(p).startswith(str(tmp_path))

    class H:
        pass

    hh = H()
    hh.data, hh.config, hh.logs, hh.plist, hh.link = data, config, logs, plist, link
    hh.removed_models = removed_models
    return hh


def test_keep_data(home):
    lines = []
    uninstall.remove(False, log=lines.append)
    assert not home.plist.exists()
    assert not home.link.is_symlink()
    assert home.data.exists() and home.config.exists() and home.logs.exists()
    assert home.removed_models == []
    assert lines[-1].startswith("kept the models")


def test_delete_data(home):
    lines = []
    uninstall.remove(True, log=lines.append)
    assert not home.plist.exists() and not home.link.is_symlink()
    assert not home.data.exists()
    assert not home.config.parent.exists()
    assert not home.logs.exists()
    assert sorted(home.removed_models) == sorted(local_models.MODELS)
    text = "\n".join(lines)
    assert "removed Whisper large-v3 (3.0 GB)" in text
    assert "could not remove Parakeet TDT 0.6B v3: downloading" in text
    assert f"removed {home.data}" in text


def test_foreign_cli_link_is_left_alone(home):
    home.link.unlink()
    os.symlink("/usr/bin/true", home.link)
    uninstall.remove(False, log=lambda line: None)
    assert home.link.is_symlink()


def test_regular_file_named_vlow_is_left_alone(home):
    home.link.unlink()
    home.link.write_text("#!/bin/sh\n")
    uninstall.remove(False, log=lambda line: None)
    assert home.link.exists()


def test_delete_data_when_nothing_is_there(home, tmp_path):
    import shutil

    shutil.rmtree(tmp_path / "home")
    lines = []
    uninstall.remove(True, log=lines.append)
    assert not any(l.startswith("removed /") for l in lines)


def test_paths_point_into_fake_home():
    """Belt and braces: the module-level paths came from the conftest HOME."""
    real = Path(os.path.expanduser("~"))
    from conftest import FAKE_HOME

    assert real == FAKE_HOME
    for p in (uninstall.DATA_DIR, uninstall.CONFIG_PATH, login_item.PLIST_PATH, login_item.LOG_DIR, cli_link.LINK_PATH):
        assert str(p).startswith(str(FAKE_HOME))
