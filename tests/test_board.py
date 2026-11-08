from datetime import datetime, timedelta

import pytest

from vlow import board

NOW = datetime(2026, 11, 15, 12, 0).astimezone()
MONTH_START = NOW.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def entry(ago: timedelta, result="ok", kind="recording", seconds=30.0, engine="on-device", **extra):
    return {"t": (NOW - ago).isoformat(timespec="seconds"), "kind": kind, "seconds": seconds,
            "engine": engine, "result": result, **extra}


def data(**over):
    d = {
        "at": NOW.isoformat(timespec="seconds"),
        "running": True, "pid": 4242, "state": None, "queued": None, "accessibility": True,
        "gesture": ["Double-tap Fn / Globe to record · hold to stream", "⌥ Return twice while recording: paste and send"],
        "backend": "On-device (Parakeet)",
        "streaming": "on-device",
        "model": {"name": "Parakeet TDT 0.6B v3", "downloaded": True},
        "recordings": {"count": 3, "bytes": 2_500_000, "pending": 0, "dir": "/x"},
        "dictations": [],
        "month_start": MONTH_START.isoformat(timespec="seconds"),
    }
    d.update(over)
    return d


def test_widget_keys_and_components():
    w = board.widgets(data())
    assert {k: c for k, (c, _) in w.items()} == {
        "summary": "Summary", "setup": "Status", "trouble": "Status",
        "recent": "Table", "activity": "Metric", "aai": "Metric"}


def test_widget_keys_match_definition():
    keys = {w["key"] for w in board.render_definition("o/p/b")["widgets"]}
    assert set(board.widgets(data())) == keys


@pytest.mark.parametrize("over, status, state", [
    ({"running": False}, "not running", "bad"),
    ({"state": "recording"}, "recording", "running"),
    ({"state": "streaming", "queued": 2}, "streaming", "running"),
    ({"queued": 2}, "2 transcribing", "running"),
    ({"dictations": [entry(timedelta(days=1), "failed")]}, "1 failed this week", "warn"),
    ({"dictations": [entry(timedelta(days=8), "failed")]}, "ready", "ok"),
    ({}, "ready", "ok"),
])
def test_summary_status(over, status, state):
    summary = board.widgets(data(**over))["summary"][1]
    assert (summary["status"], summary["state"]) == (status, state)


def test_summary_figures():
    d = data(queued=1, dictations=[
        entry(timedelta(days=2)), entry(timedelta(hours=1), "failed"), entry(timedelta(minutes=5))])
    figs = {f["label"]: f for f in board.widgets(d)["summary"][1]["figures"]}
    assert figs["today"]["value"] == 2
    assert figs["failed, 7 days"]["value"] == 1 and figs["failed, 7 days"]["tone"] == "bad"
    assert figs["transcribing"]["value"] == 1


def test_trouble_empty():
    items = board.widgets(data(dictations=[entry(timedelta(hours=1))]))["trouble"][1]["items"]
    assert items == [{"label": "nothing failed in 7 days", "state": "ok"}]


def test_trouble_lists_newest_first_with_reasons():
    d = data(dictations=[
        entry(timedelta(days=2), "silence"),
        entry(timedelta(days=1), "no speech", kind="stream"),
        entry(timedelta(hours=1), "failed", reason="HTTP 500"),
        entry(timedelta(minutes=1)),
    ])
    items = board.widgets(d)["trouble"][1]["items"]
    assert [i["state"] for i in items] == ["bad", "warn", "warn"]
    assert items[0]["detail"] == "HTTP 500"
    assert items[1]["detail"] == "no speech heard"
    assert "Microphone" in items[2]["detail"]
    assert items[1]["label"].endswith("stream, 30 s")


def test_trouble_capped_at_20():
    d = data(dictations=[entry(timedelta(minutes=i + 1), "failed") for i in range(30)])
    assert len(board.widgets(d)["trouble"][1]["items"]) == 20


def test_setup_items():
    items = board.widgets(data())["setup"][1]["items"]
    by = {i["label"]: i for i in items}
    assert by["vlow"]["detail"] == "running (pid 4242)"
    assert by["Hold to stream"] == {"label": "Hold to stream", "state": "ok", "detail": "streams on this Mac"}
    assert by["Recordings"]["detail"] == "the last 3 kept on this Mac (2.5 MB)"
    assert "Accessibility" not in by


def test_setup_items_problems():
    d = data(running=False, pid=None, accessibility=False, streaming="no-key",
             model={"name": "Parakeet TDT 0.6B v3", "downloaded": False},
             recordings={"count": 1, "bytes": 0, "pending": 2, "dir": "/x"})
    items = board.widgets(d)["setup"][1]["items"]
    assert items[1]["label"] == "Accessibility" and items[1]["state"] == "bad"
    by = {i["label"]: i for i in items}
    assert by["vlow"]["state"] == "bad" and by["vlow"]["detail"].startswith("not running")
    assert by["Hold to stream"]["state"] == "warn"
    assert by["Hold to stream"]["detail"] == "can't stream: no AssemblyAI key"
    assert by["On-device model"]["state"] == "warn" and by["On-device model"]["detail"].endswith("not downloaded (Settings)")
    assert by["Recordings"]["detail"].endswith("; 2 waiting to be pasted")


def test_recent_table_newest_first_limited_to_30():
    d = data(dictations=[entry(timedelta(minutes=40 - i), chars=i) for i in range(35)])
    d["dictations"][-1]["result"] = "failed"
    d["dictations"][-1]["engine"] = "assemblyai"
    d["dictations"][-1]["sent"] = True
    rows = board.widgets(d)["recent"][1]["rows"]
    assert len(rows) == 30
    assert rows[0]["chars"] == 34 and rows[-1]["chars"] == 5
    assert rows[0]["_tone"] == "bad" and rows[0]["engine"] == "AssemblyAI" and rows[0]["sent"] == "yes"
    assert rows[0]["result"] == {"state": "bad", "text": "failed"}
    assert rows[1]["engine"] == "on this Mac" and "_tone" not in rows[1] and rows[1]["sent"] == ""


def test_activity_and_assemblyai_month():
    d = data(dictations=[
        entry(NOW - MONTH_START + timedelta(days=3), engine="assemblyai", seconds=600),  # last month
        entry(timedelta(days=6), engine="assemblyai", seconds=120, kind="stream"),
        entry(timedelta(days=1), engine="assemblyai", seconds=60),
        entry(timedelta(hours=1), engine="on-device", seconds=180),
    ])
    w = board.widgets(d)
    act = w["activity"][1]
    assert act["value"] == 3
    assert act["sub"] == "6 min spoken, 1 streamed"
    assert len(act["spark"]) == 7 and sum(act["spark"]) == 3 and act["spark"][-1] == 1
    aai = w["aai"][1]
    assert aai["value"] == "3" and aai["unit"] == "min"
    assert aai["sub"].startswith("2 dictations;")


def test_assemblyai_singular():
    d = data(dictations=[entry(timedelta(hours=1), engine="assemblyai")])
    assert board.widgets(d)["aai"][1]["sub"].startswith("1 dictation;")


def test_render_definition_without_ask_to():
    d = board.render_definition("me/laptop/vlow")
    assert (d["project"], d["board"]) == ("me/laptop", "vlow")
    assert all(w["ttl_s"] == 2 * board.FEED_EVERY_S + 60 == 660 for w in d["widgets"])
    assert "ask_to" not in d
    assert "answers" not in [s["id"] for s in d["sections"]]


def test_vinea_env_carries_no_secrets(monkeypatch):
    monkeypatch.setenv("ASSEMBLYAI_API_KEY", "secret")
    monkeypatch.setenv("VINEA_URL", "https://example.invalid")
    env = board._env("/usr/local/bin/vinea")
    assert "ASSEMBLYAI_API_KEY" not in env
    assert env["VINEA_URL"] == "https://example.invalid"
    assert "/usr/local/bin" in env["PATH"].split(":")


@pytest.mark.parametrize("bad", ["o/p", "o/p/b/x", "o//b", "/p/b", ""])
def test_render_definition_rejects_bad_ids(bad):
    with pytest.raises(RuntimeError):
        board.render_definition(bad)


@pytest.mark.parametrize("out, name", [("amo\n", "amo"), ("Max's MacBook Pro\n", "max-s-macbook-pro"), ("", "mac")])
def test_default_board_id_names_the_machine(monkeypatch, out, name):
    class R:
        stdout = out
    monkeypatch.setattr(board.subprocess, "run", lambda *a, **k: R)
    monkeypatch.setattr(board.getpass, "getuser", lambda: "me")
    assert board.default_board_id() == f"me/{name}/vlow"
