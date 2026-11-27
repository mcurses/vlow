import sys

import pytest

from vlow import __main__ as cli
from vlow import transcribe_speakers as ts
from vlow.transcribe_speakers import Utterance


def test_stamp_minutes_and_hours():
    assert ts.stamp(0) == "[00:00]"
    assert ts.stamp(83_400) == "[01:23]"
    assert ts.stamp(3_723_000) == "[1:02:03]"


def test_render_groups_by_speaker_and_uses_names():
    utts = [
        Utterance(0, "A", "Hello."),
        Utterance(2_000, "A", "Shall we start?"),
        Utterance(5_000, "B", "Yes."),
    ]
    md = ts.render("call", utts, {"A": "Ana"}, source="/x/call.m4a", language="en", note="n")
    assert md.splitlines()[0] == "# Transcript: call"
    assert "**Speakers (named):** Ana, Speaker B" in md
    assert "### Ana\n- [00:00] Hello.\n- [00:02] Shall we start?\n\n### Speaker B\n- [00:05] Yes." in md
    assert "_n; language: en_" in md
    assert "_Source audio: `/x/call.m4a`_" in md


def test_render_without_utterances_falls_back_to_text():
    assert ts.render("t", [], {}, plain_text=" hi ").endswith("hi\n")


def test_speaker_names_ignores_unnamed():
    resp = {"speech_understanding": {"response": {"speaker_identification": {"mapping": {"A": "Ana", "B": "B"}}}}}
    assert ts.speaker_names(resp) == {"A": "Ana"}
    assert ts.speaker_names(None) == {}


def test_terms_merges_dedupes_and_limits(monkeypatch):
    monkeypatch.setattr(ts, "known_words", lambda: ["vlow", "x"])
    assert ts.terms(["x", " y ", "", "z" * 51]) == ["vlow", "x", "y"]


def _quiet_start(monkeypatch):
    from vlow import config, diag

    monkeypatch.setattr(config, "load", lambda: None)
    monkeypatch.setattr(diag, "install_signal_dump", lambda: None)
    monkeypatch.setattr(diag, "install_power_logging", lambda: None)
    monkeypatch.setattr(cli, "_log", lambda *a: None)


def test_plain_transcribe_unchanged(monkeypatch):
    """No new flag: the old path runs, with the old arguments."""
    seen = {}
    monkeypatch.setattr(cli, "transcribe_files", lambda files, out: seen.setdefault("plain", (files, out)) and 0)
    monkeypatch.setattr(cli, "transcribe_speakers", lambda a: seen.setdefault("speakers", True) and 0)
    monkeypatch.setattr(cli, "_override_backend", lambda *a: None)
    _quiet_start(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["vlow", "transcribe", "a.wav", "-o", "out.txt"])
    with pytest.raises(SystemExit):
        cli.main()
    assert seen == {"plain": (["a.wav"], "out.txt")}


def test_speaker_flags_need_speakers(monkeypatch):
    _quiet_start(monkeypatch)
    monkeypatch.setattr(sys, "argv", ["vlow", "transcribe", "a.wav", "--language", "de"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert "go with --speakers" in str(e.value.code)


@pytest.mark.parametrize("extra", [["--backend", "mlx"], ["--backend", "auto"], ["--model", "parakeet-tdt-0.6b-v3"]])
def test_speakers_refuse_a_local_backend(monkeypatch, extra):
    """Naming a local backend means the audio stays on the Mac: no upload."""
    _quiet_start(monkeypatch)
    monkeypatch.setattr(cli, "transcribe_speakers", lambda a: pytest.fail("would upload"))
    monkeypatch.setattr(sys, "argv", ["vlow", "transcribe", "a.wav", "--speakers", *extra])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert "needs AssemblyAI" in str(e.value.code)


def test_out_dir_uses_only_the_file_name(monkeypatch, tmp_path):
    src = tmp_path / "in" / "meet.m4a"
    src.parent.mkdir()
    src.write_bytes(b"x")
    monkeypatch.setattr(ts, "transcribe_file", lambda *a, **k: "# md\n")

    class A:
        files = [str(src)]
        out_dir = str(tmp_path / "out")
        output = None
        language = None
        keyterms = ""
        name_speakers = None

    assert cli.transcribe_speakers(A) == 0
    assert (tmp_path / "out" / "meet.md").read_text() == "# md\n"
