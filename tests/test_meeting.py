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
    meeting.run_waiting(is_online=lambda: True)  # not due again yet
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
    assert meeting.describe_waiting(mixed) == (
        "2 meetings waiting to be transcribed; 1 failed, trying again every few hours")
    stuck = [W("e", "e", "", state="failed", needs_you=True, last_error="AssemblyAI: bad audio\nmore")]
    assert meeting.describe_waiting(stuck) == (
        f"1 not transcribed after {meeting.GIVE_UP_DAYS} days (AssemblyAI: bad audio), click to retry")


def test_a_failed_meeting_retries_by_itself_then_waits_for_you(lists, monkeypatch):
    from datetime import timedelta

    lists("a")
    t0 = datetime(2026, 12, 6, 9, 0)
    tries, news = [], []

    def boom(i):
        tries.append(i.id)
        raise RuntimeError("AssemblyAI: bad audio")

    monkeypatch.setattr(meeting, "transcribe", boom)
    run = lambda at, **kw: meeting.run_waiting(
        is_online=lambda: True, now=at, notify=lambda k, i, d: news.append(k), **kw)
    for _ in range(meeting.MAX_ATTEMPTS):
        run(t0)
    assert news == ["failed"] and len(tries) == 3
    run(t0 + timedelta(hours=1))
    assert len(tries) == 3  # not due yet
    run(t0 + timedelta(hours=1), at_launch=True)
    assert len(tries) == 4  # a launch tries it
    run(t0 + timedelta(hours=5))
    assert len(tries) == 5 and news == ["failed"]  # retried quietly
    run(t0 + timedelta(days=meeting.GIVE_UP_DAYS, hours=1))
    (item,) = meeting.waiting()
    assert item.needs_you and news == ["failed", "needs_you"] and len(tries) == 5
    run(t0 + timedelta(days=9), at_launch=True)
    assert len(tries) == 5  # now only a click retries it
    run(t0 + timedelta(days=9), force=True)
    (item,) = meeting.waiting()
    assert len(tries) == 6 and not item.needs_you and item.failed_since.startswith("2026-12-15")


def test_elapsed_caption():
    assert meeting.elapsed_caption(65.4) == "● Meeting · 01:05"
    assert meeting.elapsed_caption(3725) == "● Meeting · 1:02:05"


def test_meeting_files_are_readable_by_the_owner_only(tmp_path):
    w = meeting.MeetingWriter([np.zeros((160, 1), dtype=np.float32)], tmp_path / "audio" / "m.wav")
    w.close()
    assert (w.path.stat().st_mode & 0o777) == 0o600


def test_take_back_returns_the_audio_and_removes_the_file(tmp_path):
    chunks = [np.full((16000, 1), 0.25, dtype=np.float32)]
    w = meeting.MeetingWriter(chunks, tmp_path / "audio" / "m.wav")
    w.spill()
    chunks.append(np.full((800, 1), 0.5, dtype=np.float32))  # recorded meanwhile
    back = w.take_back()
    assert back.shape == (16800, 1) and abs(float(back[0, 0]) - 0.25) < 1e-3
    assert not w.path.exists() and chunks == []


def test_transcribe_keeps_the_remote_id_and_resumes_with_it(lists, monkeypatch, tmp_path):
    item = lists("a")
    calls = []

    def fake(audio, *, name_speakers, resume_id, on_submitted):
        calls.append(resume_id)
        if resume_id is None:
            on_submitted("r1")
            raise ConnectionError("dropped")
        return "# done"

    import vlow.transcribe_speakers as ts
    monkeypatch.setattr(ts, "transcribe_file", fake)
    with pytest.raises(ConnectionError):
        meeting.transcribe(item)
    (saved,) = meeting.waiting()
    assert saved.remote_id == "r1"
    md = meeting.transcribe(saved)
    assert calls == [None, "r1"] and md.read_text() == "# done"
    assert (md.stat().st_mode & 0o777) == 0o600


def test_giving_up_deletes_the_remote_copy(lists, monkeypatch):
    item = lists("a")
    item.remote_id = "r1"
    item.save()
    deleted = []
    import vlow.transcribe_aai as ta
    monkeypatch.setattr(ta, "delete_remote", lambda tid: deleted.append(tid) or True)

    def boom(_):
        raise RuntimeError("AssemblyAI: bad audio")

    monkeypatch.setattr(meeting, "transcribe", boom)
    meeting.run_waiting(force=True, is_online=lambda: True)
    (failed,) = meeting.waiting()
    assert failed.state == "failed" and deleted == ["r1"] and failed.remote_id == ""


def test_an_entry_with_foreign_paths_is_ignored(lists):
    item = lists("a")
    item.markdown = "/etc/passwd"
    item.save()
    assert meeting.waiting() == []


def test_deleting_a_waiting_meetings_audio_deletes_its_remote_copy(lists, monkeypatch):
    item = lists("a")
    item.remote_id = "t5"
    item.save()
    gone = []
    monkeypatch.setattr(meeting, "forget_remote", lambda i: gone.append(i.remote_id))
    __import__("pathlib").Path(item.audio).unlink()
    assert meeting.waiting() == [] and gone == ["t5"]
