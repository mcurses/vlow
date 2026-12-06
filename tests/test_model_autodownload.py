"""A missing on-device model the backend needs is fetched by itself, once per
run; a model the person removed is not."""

import types

import pytest

app = pytest.importorskip("vlow.app")


@pytest.fixture
def bare(monkeypatch, tmp_path):
    monkeypatch.setattr(app.local_models, "REMOVED_DIR", tmp_path / "models-removed")
    model = types.SimpleNamespace(key="parakeet", display="Parakeet", approx_bytes=2.5e9)
    downloads, notes, icons = [], [], []
    monkeypatch.setattr(app.local_models, "selected", lambda: model)
    monkeypatch.setattr(app.local_models, "is_downloaded", lambda m: False)
    monkeypatch.setattr(app.local_models, "is_downloading", lambda: False)
    monkeypatch.setattr(app.rumps, "notification", lambda *a, **k: notes.append(a))
    monkeypatch.setattr(app, "on_main_thread", lambda f: f())

    class NoThread:
        def __init__(self, target, args, daemon):
            downloads.append(args[0].key)

        def start(self):
            pass

    monkeypatch.setattr(app.threading, "Thread", NoThread)
    a = object.__new__(app.VlowApp)
    a._mode, a._ready, a._model_prompted, a._download_line = "toggle", False, False, ""
    a._update_busy = False
    a._needs_model = lambda: True
    a._set_status_icon = lambda key, why="": icons.append((key, why))
    return a, downloads, notes, icons


def test_the_needed_model_downloads_by_itself_once(bare):
    a, downloads, notes, icons = bare
    a._warmup()
    assert downloads == ["parakeet"] and icons == [("loading", "")]
    assert "2.5 GB" in notes[0][1]  # the size, said once
    assert a._download_line.startswith("Downloading Parakeet")
    a._warmup()  # e.g. after a failed download: no second automatic try
    assert downloads == ["parakeet"] and icons[-1][0] == "error"


def test_a_double_tap_during_the_download_says_nothing_was_recorded(bare):
    a, downloads, notes, icons = bare
    a._warmup()
    a._say_not_ready()
    assert "Nothing was recorded" in notes[-1][2]


def test_a_removed_model_stays_removed_after_a_relaunch(bare):
    a, downloads, notes, icons = bare
    app.local_models.note_removed(app.local_models.selected())
    a._warmup()  # a fresh launch: _model_prompted is False again
    assert downloads == [] and icons[-1][0] == "error"


def test_no_recording_starts_while_an_update_installs(bare):
    a, downloads, notes, icons = bare
    a._update_busy, a._ready, a._state = True, True, app.State.IDLE
    a._start_recording = lambda: pytest.fail("recorded during an update")
    a._on_double_tap()
    assert "Nothing was recorded" in notes[-1][1]
