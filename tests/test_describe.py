import pytest

from vlow import describe, local_models

PARAKEET = "parakeet-tdt-0.6b-v3"


@pytest.fixture
def setup(monkeypatch):
    """setup(backend, model, downloaded, key) sets the environment the way
    the running app would have it."""

    def apply(backend="mlx", model="whisper-large-v3", downloaded=True, key=""):
        monkeypatch.setenv("VLOW_BACKEND", backend)
        monkeypatch.setenv("VLOW_LOCAL_MODEL", model)
        if key:
            monkeypatch.setenv("ASSEMBLYAI_API_KEY", key)
        else:
            monkeypatch.delenv("ASSEMBLYAI_API_KEY", raising=False)
        monkeypatch.setattr(local_models, "is_downloaded", lambda m: downloaded)

    return apply


@pytest.mark.parametrize(
    "backend, model, downloaded, key, route",
    [
        ("mlx", PARAKEET, True, "", "on-device"),
        ("mlx", PARAKEET, True, "k", "on-device"),
        ("auto", PARAKEET, True, "", "on-device"),
        ("mlx", "whisper-large-v3", True, "k", "whisper"),
        ("mlx", PARAKEET, False, "k", "whisper"),
        ("auto", "whisper-large-v3", True, "k", "assemblyai"),
        ("auto", "whisper-large-v3", True, "", "no-key"),
        ("auto", PARAKEET, False, "", "no-key"),
        ("assemblyai", PARAKEET, True, "k", "assemblyai"),
        ("assemblyai", PARAKEET, True, "", "no-key"),
    ],
)
def test_streaming_route(setup, backend, model, downloaded, key, route):
    setup(backend, model, downloaded, key)
    assert describe.streaming_route() == route


def test_streaming_route_defaults_to_mlx_whisper(monkeypatch):
    monkeypatch.setattr(local_models, "is_downloaded", lambda m: True)
    assert describe.streaming_route() == "whisper"


@pytest.mark.parametrize(
    "backend, model, label",
    [
        ("mlx", "whisper-large-v3", "Backend: On-device (Whisper)"),
        ("mlx", PARAKEET, "Backend: On-device (Parakeet)"),
        ("auto", PARAKEET, "Backend: Auto (Parakeet; AssemblyAI over 60 s)"),
        ("assemblyai", PARAKEET, "Backend: AssemblyAI"),
    ],
)
def test_backend_label(setup, backend, model, label):
    setup(backend, model, key="k")
    assert describe.backend_label() == label


def test_backend_label_auto_without_key_says_what_is_missing(setup):
    setup("auto", PARAKEET)
    assert describe.backend_label() == (
        "Backend: Auto (Parakeet; add an AssemblyAI key for recordings over 60 s)")


def test_backend_label_uses_auto_threshold(setup, monkeypatch):
    setup("auto", "whisper-large-v3", key="k")
    monkeypatch.setenv("VLOW_AUTO_THRESHOLD_SEC", "90")
    assert describe.backend_label() == "Backend: Auto (Whisper; AssemblyAI over 90 s)"


def test_hotkey_name():
    assert describe.hotkey_name("fn") == "Fn / Globe"
    assert describe.hotkey_name("right_cmd") == "Right Command"
    assert describe.hotkey_name("some_new_key") == "Some New Key"


def test_gesture_lines_ptt(setup):
    setup("mlx", PARAKEET)
    assert describe.gesture_lines({"mode": "ptt", "hotkey": "right_opt"}) == ["Hold Right Option to talk"]


def test_gesture_lines_toggle_streams(setup):
    setup("mlx", PARAKEET)
    lines = describe.gesture_lines({})
    assert lines == ["Double-tap Fn / Globe to record · hold to stream",
                     "⌥ Return twice while recording: paste and send"]


def test_gesture_lines_single_tap(setup):
    setup("assemblyai", key="k")
    assert describe.gesture_lines({"tap_to_record": "single"})[0] == "Tap Fn / Globe to record · hold to stream"


@pytest.mark.parametrize("backend, model, key", [("mlx", "whisper-large-v3", "k"), ("auto", "whisper-large-v3", "")])
def test_gesture_lines_no_hold_when_route_cannot_stream(setup, backend, model, key):
    setup(backend, model, key=key)
    assert describe.gesture_lines({})[0] == "Double-tap Fn / Globe to record"


def test_gesture_lines_no_hold_when_off(setup):
    setup("mlx", PARAKEET)
    assert describe.gesture_lines({"hold_to_stream": False})[0] == "Double-tap Fn / Globe to record"


def test_ready_notification_toggle_streaming(setup):
    setup("mlx", PARAKEET)
    assert describe.ready_notification({}) == (
        "vlow ready", "On-device (Parakeet) · hold streams on this Mac",
        "Double-tap Fn / Globe to record, hold to stream.")


def test_ready_notification_toggle_no_key(setup):
    setup("auto", "whisper-large-v3")
    title, subtitle, message = describe.ready_notification({"tap_to_record": "single"})
    assert subtitle == ("Auto (Whisper; add an AssemblyAI key for recordings over 60 s)"
                        " · hold can't stream: no AssemblyAI key")
    assert message == "Tap Fn / Globe to record."


def test_ready_notification_whisper(setup):
    setup("mlx", "whisper-large-v3", key="k")
    _, subtitle, message = describe.ready_notification({})
    assert subtitle == "On-device (Whisper) · hold can't stream with Whisper (pick Parakeet)"
    assert message == "Double-tap Fn / Globe to record."


def test_ready_notification_hold_off(setup):
    setup("assemblyai", key="k")
    assert describe.ready_notification({"hold_to_stream": False}) == (
        "vlow ready", "AssemblyAI · hold to stream is off", "Double-tap Fn / Globe to record.")


def test_ready_notification_ptt(setup):
    setup("assemblyai", key="k")
    assert describe.ready_notification({"mode": "ptt", "hotkey": "left_opt"}) == (
        "vlow ready", "Push to talk · streams via AssemblyAI", "Hold Left Option to talk.")


def test_auto_without_key_keeps_long_recordings_on_this_mac(setup):
    import numpy as np
    from vlow import transcribe
    setup("auto", PARAKEET)
    long = np.zeros(16000 * 120, dtype=np.float32)
    assert transcribe.resolve_backend(long) == "mlx"
    setup("auto", PARAKEET, key="k")
    assert transcribe.resolve_backend(long) == "assemblyai"


def test_failure_reasons_never_carry_raw_details():
    from vlow.app import _reason_phrase
    assert _reason_phrase("HTTPError 401: Unauthorized at https://api.eu.assemblyai.com/v2") == \
        "AssemblyAI rejected the API key"
    assert _reason_phrase("[Errno 2] No such file: '/Users/someone/x.wav'") == \
        "transcription error (details in vlow logs)"
    assert _reason_phrase("") == ""
