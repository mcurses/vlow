import threading
import time

import numpy as np
import pytest

from vlow import jobs


class App:
    def __init__(self, pid):
        self.pid = pid

    def processIdentifier(self):
        return self.pid


def wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def harness(monkeypatch):
    """Transcription is scripted: audio is one sample whose value names the
    job; gates[n] holds that job until set, results[n] is its text (or an
    exception to raise)."""
    gates: dict[int, threading.Event] = {}
    results: dict[int, object] = {}
    discarded = []

    def fake_transcribe(audio):
        n = int(audio[0])
        if n in gates:
            assert gates[n].wait(10)
        r = results.get(n, f"text {n}")
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(jobs, "transcribe", fake_transcribe)
    monkeypatch.setattr(jobs, "resolve_backend", lambda audio: "assemblyai")
    monkeypatch.setattr(jobs.recordings, "save_pending", lambda seq, audio: f"pending-{seq}")
    monkeypatch.setattr(jobs.recordings, "save_float32", lambda audio: None)
    monkeypatch.setattr(jobs.recordings, "save_transcript", lambda path, text: None)
    monkeypatch.setattr(jobs.recordings, "discard_pending", lambda path: discarded.append(path))

    delivered, nothing = [], []
    q = jobs.TranscriptionQueue(
        deliver=lambda job: delivered.append((job.seq, job.text)),
        on_change=lambda: None,
        on_nothing=lambda job: nothing.append((job.seq, job.error)),
    )

    def submit(n, target=None):
        return q.submit(np.array([n], dtype=np.float32), target)

    h = type("H", (), {})()
    h.q, h.submit, h.gates, h.results = q, submit, gates, results
    h.delivered, h.nothing, h.discarded = delivered, nothing, discarded
    yield h
    for g in gates.values():
        g.set()
    q.shutdown()


def test_later_job_for_other_app_is_not_held_up(harness):
    h = harness
    h.gates[1] = threading.Event()
    a, b = App(100), App(200)
    h.submit(1, a)
    h.submit(2, a)
    h.submit(3, b)
    assert wait_for(lambda: len(h.delivered) == 1)
    time.sleep(0.1)
    assert h.delivered == [(3, "text 3")]
    assert h.q.pending_ids() == ["job1", "job2"]
    h.gates[1].set()
    assert wait_for(lambda: len(h.delivered) == 3)
    assert [s for s, _ in h.delivered] == [3, 1, 2]
    assert h.q.depth() == 0 and not h.q.is_busy()
    assert sorted(h.discarded) == ["pending-1", "pending-2", "pending-3"]


def test_no_target_means_strict_order(harness):
    h = harness
    h.gates[1] = threading.Event()
    for n in (1, 2, 3):
        h.submit(n)
    time.sleep(0.2)
    assert h.delivered == []
    assert h.q.pending_ids() == ["job1", "job2", "job3"]
    h.gates[1].set()
    assert wait_for(lambda: len(h.delivered) == 3)
    assert [s for s, _ in h.delivered] == [1, 2, 3]


def test_target_without_pid_shares_the_none_bucket(harness):
    class Broken:
        def processIdentifier(self):
            raise RuntimeError("gone")

    h = harness
    h.gates[1] = threading.Event()
    h.submit(1)
    h.submit(2, Broken())
    time.sleep(0.2)
    assert h.delivered == []
    h.gates[1].set()
    assert wait_for(lambda: len(h.delivered) == 2)
    assert [s for s, _ in h.delivered] == [1, 2]


def test_failed_and_empty_jobs_go_to_on_nothing_in_order(harness):
    h = harness
    h.gates[1] = threading.Event()
    h.results[1] = RuntimeError("upload failed")
    h.results[2] = "   "
    h.submit(1)
    h.submit(2)
    h.submit(3)
    time.sleep(0.2)
    assert h.nothing == [] and h.delivered == []
    h.gates[1].set()
    assert wait_for(lambda: len(h.nothing) == 2 and len(h.delivered) == 1)
    assert h.nothing == [(1, "upload failed"), (2, "")]
    assert h.delivered == [(3, "text 3")]
    assert sorted(h.discarded) == ["pending-1", "pending-2", "pending-3"]


def test_job_records_backend_and_length(harness):
    h = harness
    job = h.submit(5)
    assert job.backend == "assemblyai"
    assert job.seconds == pytest.approx(1 / 16000)
    ok = wait_for(lambda: h.delivered == [(1, "text 5")])
    assert ok, (h.delivered, h.nothing, job)
    assert job.done and job.audio.size == 0


def test_delivery_error_is_logged_and_pending_still_discarded(monkeypatch, harness):
    h = harness
    logs = []

    def bad_deliver(job):
        raise RuntimeError("paste failed")

    monkeypatch.setattr(h.q, "_deliver", bad_deliver)
    monkeypatch.setattr(h.q, "_log", logs.append)
    h.submit(1)
    assert wait_for(lambda: h.discarded == ["pending-1"])
    assert any("delivery failed" in line for line in logs)
