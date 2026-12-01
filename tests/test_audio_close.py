"""A microphone close that never returns must not take the recording, or the
caller's thread, with it."""

import threading
import time

import numpy as np
import pytest

from vlow import audio


class FakeStream:
    def __init__(self, hang: threading.Event | None = None, fail: Exception | None = None):
        self.hang = hang
        self.fail = fail
        self.stopped = self.closed = False

    def stop(self):
        if self.hang is not None:
            self.hang.wait()  # stands in for CoreAudio's deadlock
        if self.fail is not None:
            raise self.fail
        self.stopped = True

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def fresh_audio_state(monkeypatch):
    monkeypatch.setattr(audio, "_stuck", False)
    monkeypatch.setattr(audio, "_pa_lock", threading.RLock())
    monkeypatch.setattr(audio, "STOP_TIMEOUT", 0.2)
    monkeypatch.setattr(audio, "LOCK_TIMEOUT", 0.2)
    released = threading.Event()
    yield released
    released.set()  # let abandoned helper threads finish


def recorder_with(stream, seconds=1.0):
    rec = audio.Recorder()
    rec._stream = stream
    rec._chunks = [np.full((int(audio.SAMPLE_RATE * seconds), 1), 0.1, dtype=np.float32)]
    return rec


def test_normal_close_returns_the_audio():
    stream = FakeStream()
    out = recorder_with(stream).stop()
    assert out.size == audio.SAMPLE_RATE
    assert stream.stopped and stream.closed
    assert not audio.is_stuck()


def test_hung_close_keeps_the_audio_and_returns(fresh_audio_state):
    rec = recorder_with(FakeStream(hang=fresh_audio_state), seconds=2.0)
    t0 = time.monotonic()
    out = rec.stop()
    assert time.monotonic() - t0 < 2.0
    assert out.size == 2 * audio.SAMPLE_RATE
    assert audio.is_stuck()


def test_after_a_hang_a_new_recording_is_refused_fast(fresh_audio_state, monkeypatch):
    recorder_with(FakeStream(hang=fresh_audio_state)).stop()
    touched = []
    monkeypatch.setattr(audio.sd, "_terminate", lambda: touched.append("terminate"))
    t0 = time.monotonic()
    with pytest.raises(audio.AudioStuck):
        audio.Recorder().start()
    with pytest.raises(audio.AudioStuck):
        audio.prepare_input()
    assert time.monotonic() - t0 < 1.0
    assert touched == []  # PortAudio is left alone once stuck
    assert audio.list_input_devices() == []
    assert audio.default_input_name() == "unknown"


def test_start_gives_up_when_the_lock_stays_held(monkeypatch):
    holding, release = threading.Event(), threading.Event()

    def hold():
        with audio._pa_lock:
            holding.set()
            release.wait()

    threading.Thread(target=hold, daemon=True).start()
    holding.wait()
    try:
        t0 = time.monotonic()
        with pytest.raises(audio.AudioStuck):
            audio.Recorder().start()
        assert time.monotonic() - t0 < 1.0
    finally:
        release.set()


def test_close_error_is_raised_not_mistaken_for_a_hang():
    with pytest.raises(OSError):
        audio.close_stream(FakeStream(fail=OSError("device gone")))
    assert not audio.is_stuck()
