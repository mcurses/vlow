"""The remote copy at AssemblyAI: deleted before the header says so, kept by
id for a caller that resumes, never uploaded twice for one meeting."""

import sys
import types
from enum import Enum

import pytest

from vlow import transcribe_speakers as ts


class Status(str, Enum):
    queued = "queued"
    completed = "completed"
    error = "error"


class FakeTranscript:
    remote: dict = {}

    def __init__(self, id, status=Status.queued, text="hello"):
        self.id, self.status, self.text = id, status, text
        self.error = None
        self.utterances = [types.SimpleNamespace(start=0, speaker="A", text="hello")]
        self.language_code = "en"

    def wait_for_completion(self):
        if FakeAAI.drop_while_waiting:
            raise ConnectionError("connection reset")
        self.status = Status.completed
        return self

    @staticmethod
    def get_by_id(tid):
        if FakeAAI.unreachable:
            raise ConnectionError("no route to host")
        if tid not in FakeAAI.remote:
            raise NotFound(tid)
        return FakeAAI.remote[tid]


class NotFound(Exception):
    status_code = 404


class FakeAAI:
    remote: dict = {}
    uploads = 0
    drop_while_waiting = False
    unreachable = False


@pytest.fixture
def aai(monkeypatch):
    FakeAAI.remote, FakeAAI.uploads, FakeAAI.drop_while_waiting = {}, 0, False
    FakeAAI.unreachable = False

    class Transcriber:
        def __init__(self, config=None):
            pass

        def submit(self, path):
            FakeAAI.uploads += 1
            t = FakeTranscript(f"t{FakeAAI.uploads}")
            FakeAAI.remote[t.id] = t
            return t

    mod = types.SimpleNamespace(
        settings=types.SimpleNamespace(), Transcriber=Transcriber, Transcript=FakeTranscript,
        TranscriptStatus=Status, TranscriptionConfig=lambda **kw: kw)
    monkeypatch.setitem(sys.modules, "assemblyai", mod)
    monkeypatch.setenv("ASSEMBLYAI_API_KEY", "test")
    monkeypatch.setattr(ts, "aai_keep_remote", lambda: False)
    monkeypatch.setattr(ts, "aai_region", lambda: "eu")
    monkeypatch.setattr(ts, "known_words", lambda: [])

    def delete(tid):
        return FakeAAI.remote.pop(tid, None) is not None

    monkeypatch.setattr(ts, "delete_remote", delete)
    return FakeAAI


def test_header_says_deleted_only_after_the_delete(aai, tmp_path):
    md = ts.transcribe_file(tmp_path / "m.wav")
    assert "remote copy deleted" in md and aai.remote == {}


def test_a_failed_delete_is_written_into_the_header(aai, tmp_path, monkeypatch):
    monkeypatch.setattr(ts, "delete_remote", lambda tid: False)
    md = ts.transcribe_file(tmp_path / "m.wav")
    assert "NOT deleted" in md and "t1" in md


def test_a_dropped_connection_keeps_the_id_for_a_resuming_caller(aai, tmp_path):
    ids = []
    aai.drop_while_waiting = True
    with pytest.raises(ConnectionError):
        ts.transcribe_file(tmp_path / "m.wav", on_submitted=ids.append)
    assert ids == ["t1"] and "t1" in aai.remote  # left to pick up
    aai.drop_while_waiting = False
    md = ts.transcribe_file(tmp_path / "m.wav", resume_id="t1", on_submitted=ids.append)
    assert aai.uploads == 1 and ids == ["t1"]  # not uploaded again
    assert "remote copy deleted" in md and aai.remote == {}


def test_without_a_resuming_caller_a_dropped_run_still_deletes(aai, tmp_path):
    aai.drop_while_waiting = True
    with pytest.raises(ConnectionError):
        ts.transcribe_file(tmp_path / "m.wav")
    assert aai.remote == {}


def test_a_resume_id_that_is_gone_uploads_again(aai, tmp_path):
    ids = []
    ts.transcribe_file(tmp_path / "m.wav", resume_id="t9", on_submitted=ids.append)
    assert aai.uploads == 1 and ids == ["t1"]


def test_an_unreachable_resume_keeps_the_id_and_does_not_upload(aai, tmp_path):
    ids = []
    aai.remote["t7"] = FakeTranscript("t7")
    aai.unreachable = True
    with pytest.raises(ConnectionError):
        ts.transcribe_file(tmp_path / "m.wav", resume_id="t7", on_submitted=ids.append)
    assert aai.uploads == 0 and ids == [] and "t7" in aai.remote


def test_a_failed_remote_transcript_is_deleted_before_uploading_again(aai, tmp_path):
    ids = []
    aai.remote["t7"] = FakeTranscript("t7", status=Status.error)
    md = ts.transcribe_file(tmp_path / "m.wav", resume_id="t7", on_submitted=ids.append)
    assert aai.uploads == 1 and ids == ["t1"] and aai.remote == {}
    assert "remote copy deleted" in md
