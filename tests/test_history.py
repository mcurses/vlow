import json
from datetime import datetime, timedelta, timezone

import pytest

from vlow import history


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(history, "enabled", True)


@pytest.fixture
def hist(tmp_path, monkeypatch):
    path = tmp_path / "vlow" / "history.jsonl"
    monkeypatch.setattr(history, "PATH", path)
    monkeypatch.setattr(history, "_writes", 0)
    monkeypatch.setattr(history, "on_record", None)
    return path


def _line(t: datetime, **extra) -> str:
    return json.dumps({"t": t.isoformat(timespec="seconds"), "kind": "recording", "seconds": 1.0,
                       "engine": "on-device", "result": "ok", **extra})


def test_record_and_read(hist):
    history.record("recording", 3.14159, "on-device", "ok", chars=42)
    history.record("stream", 10, "assemblyai", "failed", reason="  timeout\nsecond line", sent=True)
    entries = history.read()
    assert [e["kind"] for e in entries] == ["recording", "stream"]
    first, second = entries
    assert first["seconds"] == 3.1 and first["chars"] == 42
    assert "reason" not in first and "sent" not in first
    assert second["reason"] == "timeout" and second["sent"] is True and "chars" not in second
    assert isinstance(first["_t"], datetime) and first["_t"].tzinfo is not None


def test_record_never_writes_text_field(hist):
    history.record("recording", 1, "on-device", "ok", chars=5)
    raw = json.loads(hist.read_text().splitlines()[0])
    assert set(raw) == {"t", "kind", "seconds", "engine", "result", "chars"}


def test_reason_is_capped(hist):
    history.record("recording", 1, "on-device", "failed", reason="x" * 500)
    assert len(history.read()[0]["reason"]) == 160


def test_read_missing_file(hist):
    assert history.read() == []


def test_read_since_and_skips_garbage(hist):
    now = datetime.now(timezone.utc)
    hist.parent.mkdir(parents=True)
    hist.write_text("\n".join([
        _line(now - timedelta(days=3)),
        "not json",
        json.dumps({"no": "time"}),
        _line(now - timedelta(hours=1), kind="stream"),
    ]) + "\n")
    assert len(history.read()) == 2
    recent = history.read(since=now - timedelta(days=1))
    assert [e["kind"] for e in recent] == ["stream"]


def test_on_record_hook_called_and_errors_swallowed(hist, monkeypatch):
    calls = []
    monkeypatch.setattr(history, "on_record", lambda: calls.append(1))
    history.record("recording", 1, "on-device", "ok")
    assert calls == [1]

    def boom():
        raise RuntimeError("hook broke")

    monkeypatch.setattr(history, "on_record", boom)
    history.record("recording", 1, "on-device", "ok")  # must not raise
    assert len(history.read()) == 2


def test_record_survives_unwritable_path(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setattr(history, "PATH", blocker / "sub" / "history.jsonl")
    history.record("recording", 1, "on-device", "ok")  # OSError swallowed


def test_trim_drops_old_entries(hist):
    now = datetime.now(timezone.utc)
    hist.parent.mkdir(parents=True)
    hist.write_text("\n".join([
        _line(now - timedelta(days=history.KEEP_DAYS + 5), kind="old"),
        "garbage",
        _line(now - timedelta(days=1), kind="new"),
    ]) + "\n")
    history._trim()
    assert [json.loads(l)["kind"] for l in hist.read_text().splitlines()] == ["new"]


def test_trim_caps_line_count(hist, monkeypatch):
    monkeypatch.setattr(history, "MAX_LINES", 3)
    now = datetime.now(timezone.utc)
    hist.parent.mkdir(parents=True)
    hist.write_text("".join(_line(now - timedelta(minutes=10 - i), chars=i) + "\n" for i in range(6)))
    history._trim()
    assert [json.loads(l)["chars"] for l in hist.read_text().splitlines()] == [3, 4, 5]
    assert not list(hist.parent.glob("*.tmp"))


def test_trim_leaves_file_alone_when_nothing_to_drop(hist):
    now = datetime.now(timezone.utc)
    hist.parent.mkdir(parents=True)
    content = _line(now) + "\n"
    hist.write_text(content)
    before = hist.stat().st_mtime_ns
    history._trim()
    assert hist.read_text() == content and hist.stat().st_mtime_ns == before


def test_first_record_triggers_trim(hist):
    now = datetime.now(timezone.utc)
    hist.parent.mkdir(parents=True)
    hist.write_text(_line(now - timedelta(days=history.KEEP_DAYS + 1), kind="old") + "\n")
    history.record("stream", 1, "assemblyai", "ok")
    assert [e["kind"] for e in history.read()] == ["stream"]


def test_records_nothing_without_a_board(tmp_path, monkeypatch):
    from vlow import history
    monkeypatch.setattr(history, "PATH", tmp_path / "h.jsonl")
    monkeypatch.setattr(history, "enabled", False)
    history.record("recording", 1.0, "on-device", "ok")
    assert not (tmp_path / "h.jsonl").exists()
