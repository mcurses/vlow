"""The record of transcribed audio and `vlow transcripts find`: found by
content, answered from the disk."""

import json

import pytest

from vlow import transcripts


@pytest.fixture
def env(tmp_path, monkeypatch):
    record = tmp_path / "support" / "transcribed.jsonl"
    store = tmp_path / "Transcriptions" / "audio"
    store.mkdir(parents=True)
    monkeypatch.setattr(transcripts, "RECORD", record)
    monkeypatch.setattr(transcripts, "store_dir", lambda: store)
    return tmp_path, store, record


def test_note_holds_only_hash_paths_and_time(env):
    tmp, _, record = env
    audio = tmp / "a.wav"
    audio.write_bytes(b"audio-a")
    md = tmp / "a.md"
    md.write_text("x")
    transcripts.note(audio, md)
    line = json.loads(record.read_text())
    assert set(line) == {"sha256", "audio", "transcript", "at"}
    assert line["sha256"] == transcripts.sha256(audio)
    assert record.stat().st_mode & 0o777 == 0o600


def test_find_by_content_under_another_name(env):
    tmp, store, _ = env
    src = tmp / "Voice Memo 12.m4a"
    src.write_bytes(b"same audio")
    copy = store / "261203_usertest.m4a"
    copy.write_bytes(b"same audio")
    (store / "261203_other.m4a").write_bytes(b"diff audio")  # same size, other content
    md = tmp / "proj" / "261203_usertest.md"
    md.parent.mkdir()
    md.write_text("# Transcript")
    transcripts.note(copy, md)

    found = transcripts.find(src)
    assert found["stored"] == [str(copy.resolve())]
    assert [t["transcript"] for t in found["transcripts"]] == [str(md.resolve())]
    assert found["gone"] == []


def test_gone_transcript_is_not_reported_as_there(env):
    tmp, store, _ = env
    copy = store / "x.wav"
    copy.write_bytes(b"xx")
    md = tmp / "x.md"
    md.write_text("t")
    transcripts.note(copy, md)
    md.unlink()
    found = transcripts.find(copy)
    assert found["transcripts"] == []
    assert [g["transcript"] for g in found["gone"]] == [str(md.resolve())]
    assert "gone" in transcripts.describe(found)


def test_meeting_markdown_next_to_stored_audio_counts(env):
    _, store, _ = env
    wav = store / "261201_2120_meeting.wav"
    wav.write_bytes(b"meeting")
    md = store.parent / "261201_2120_meeting.md"
    md.write_text("# Transcript")
    found = transcripts.find(wav)
    assert [t["transcript"] for t in found["transcripts"]] == [str(md.resolve())]


def test_unknown_audio(env, capsys):
    tmp, _, _ = env
    f = tmp / "new.wav"
    f.write_bytes(b"new")
    assert transcripts.cli([str(f)], as_json=True) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["stored"] == [] and out["transcripts"] == []
    assert transcripts.cli([str(tmp / "missing.wav")], as_json=False) == 2


def test_broken_record_lines_are_skipped(env):
    tmp, _, record = env
    record.parent.mkdir(parents=True)
    record.write_text("not json\n{}\n")
    f = tmp / "a.wav"
    f.write_bytes(b"a")
    assert transcripts.find(f)["gone"] == []
