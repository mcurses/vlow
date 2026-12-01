"""Meeting mode: the third tap, the audio written while recording, and the
list of meetings waiting to be transcribed."""

import wave
from datetime import datetime

import numpy as np
import pytest

from vlow import hotkey, meeting


# ── the third tap ──────────────────────────────────────────────────────


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def taps(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(hotkey.time, "monotonic", clock)
    fired = []
    det = hotkey.TapHoldDetector(
        on_tap=lambda: fired.append("double"), on_triple=lambda: fired.append("triple"))

    def tap(after=0.1):
        clock.t += after
        det._on_physical_press()
        clock.t += 0.05
        det._on_physical_release()

    yield tap, fired, det
    det._cancel_timers_locked()


def test_double_tap_fires_at_once_and_a_third_upgrades_it(taps):
    tap, fired, _ = taps
    tap(); tap()
    assert fired == ["double"]  # nothing waits for a third tap
    tap()
    assert fired == ["double", "triple"]


def test_a_late_third_tap_is_a_new_first_tap(taps):
    tap, fired, _ = taps
    tap(); tap(); tap(after=0.6)
    assert fired == ["double"]


def test_a_fourth_tap_does_not_stop_the_meeting(taps):
    tap, fired, _ = taps
    tap(); tap(); tap(); tap()
    assert fired == ["double", "triple"]
    tap()  # fourth and fifth: an ordinary double tap, which stops
    assert fired == ["double", "triple", "double"]


def test_without_a_triple_handler_three_taps_are_a_double_and_a_first(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(hotkey.time, "monotonic", clock)
    fired = []
    det = hotkey.TapHoldDetector(on_tap=lambda: fired.append("double"))
    for _ in range(3):
        clock.t += 0.1
        det._on_physical_press()
        clock.t += 0.05
        det._on_physical_release()
    det._cancel_timers_locked()
    assert fired == ["double"]


# ── audio on disk ──────────────────────────────────────────────────────


def test_writer_moves_chunks_to_a_valid_wav(tmp_path):
    chunks = [np.full((16000, 1), 0.5, dtype=np.float32)]
    w = meeting.MeetingWriter(chunks, tmp_path / "audio" / "m.wav")
    w.spill()
    assert chunks == []  # memory stays flat
    with wave.open(str(w.path)) as f:  # valid between writes
        assert f.getnframes() == 16000
    chunks.append(np.full((8000, 1), -2.0, dtype=np.float32))  # clipped, not wrapped
    path = w.close()
    w.close()  # twice is fine
    with wave.open(str(path)) as f:
        assert (f.getnchannels(), f.getsampwidth(), f.getframerate()) == (1, 2, 16000)
        data = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
    assert data.size == 24000 and data[-1] == -32767
    assert w.seconds == 1.5


def test_new_paths_never_reuse_a_name(tmp_path):
    when = datetime(2026, 12, 1, 9, 30)
    audio, md = meeting.new_paths(when, tmp_path)
    assert audio == tmp_path / "audio" / "261201_0930_meeting.wav"
    assert md == tmp_path / "261201_0930_meeting.md"
    md.write_text("x")
    audio2, md2 = meeting.new_paths(when, tmp_path)
    assert audio2.name == "261201_0930_meeting-2.wav" and md2.name == "261201_0930_meeting-2.md"


# ── the waiting list ───────────────────────────────────────────────────


@pytest.fixture
def lists(tmp_path, monkeypatch):
    monkeypatch.setattr(meeting, "WAITING_DIR", tmp_path / "waiting")
    made = []

    def make(name="a", state="waiting"):
        audio = tmp_path / "audio" / f"{name}.wav"
        audio.parent.mkdir(exist_ok=True)
        audio.write_bytes(b"RIFF")
        item = meeting.register(audio, tmp_path / f"{name}.md")
        item.state = state
        item.save()
        made.append(item)
        return item

    return make


def test_recover_finishes_meetings_a_quit_interrupted(lists):
    lists("a", "recording")
    lists("b", "recording")
    fixed = meeting.recover_interrupted({"b"})  # b is the one recording now
    assert [i.id for i in fixed] == ["a"]
    assert {i.id: i.state for i in meeting.waiting()} == {"a": "waiting", "b": "recording"}


def test_an_entry_whose_audio_is_gone_is_dropped(lists):
    item = lists("a")
    __import__("pathlib").Path(item.audio).unlink()
    assert meeting.waiting() == []
    assert not item.file().exists()


def test_offline_leaves_everything_waiting(lists, monkeypatch):
    lists("a")
    called, news = [], []
    monkeypatch.setattr(meeting, "transcribe", lambda i: called.append(i))
    left = meeting.run_waiting(notify=lambda k, i, d: news.append(k), is_online=lambda: False)
    assert (left, called, news) == (1, [], ["offline"])


def test_done_drops_the_entry(lists, monkeypatch, tmp_path):
    lists("a")
    monkeypatch.setattr(meeting, "transcribe", lambda i: tmp_path / "a.md")
    news = []
    left = meeting.run_waiting(notify=lambda k, i, d: news.append((k, d)), is_online=lambda: True)
    assert left == 0 and news == [("done", str(tmp_path / "a.md"))]


def test_failures_count_until_given_up_and_force_retries(lists, monkeypatch):
    lists("a")

    def boom(_):
        raise RuntimeError("AssemblyAI: bad audio")

    monkeypatch.setattr(meeting, "transcribe", boom)
    for _ in range(meeting.MAX_ATTEMPTS):
        meeting.run_waiting(is_online=lambda: True)
    (item,) = meeting.waiting()
    assert item.state == "failed" and item.attempts == meeting.MAX_ATTEMPTS
    assert "bad audio" in item.last_error
    called = []
    monkeypatch.setattr(meeting, "transcribe", lambda i: called.append(i.id) or i.audio)
    meeting.run_waiting(is_online=lambda: True)  # failed ones wait for a click
    assert called == []
    meeting.run_waiting(force=True, is_online=lambda: True)
    assert called == ["a"] and meeting.waiting() == []


def test_a_connection_lost_mid_run_does_not_count_against_the_meeting(lists, monkeypatch):
    lists("a")
    lists("b")
    state = {"up": True}

    def drop(_):
        state["up"] = False
        raise OSError("connection reset")

    monkeypatch.setattr(meeting, "transcribe", drop)
    news = []
    meeting.run_waiting(notify=lambda k, i, d: news.append(k), is_online=lambda: state["up"])
    assert news == ["offline"]
    assert [(i.state, i.attempts) for i in meeting.waiting()] == [("waiting", 0)] * 2


def test_menu_line():
    W = meeting.Waiting
    assert meeting.describe_waiting([]) == ""
    one = [W("a", "a", "", state="waiting")]
    assert meeting.describe_waiting(one) == "1 meeting waiting to be transcribed"
    mixed = one * 2 + [W("c", "c", "", state="failed"), W("d", "d", "", state="recording")]
    assert meeting.describe_waiting(mixed) == "2 meetings waiting to be transcribed; 1 failed, click to retry"


def test_elapsed_caption():
    assert meeting.elapsed_caption(65.4) == "● Meeting · 01:05"
    assert meeting.elapsed_caption(3725) == "● Meeting · 1:02:05"
