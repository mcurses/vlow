"""Long dictations are decoded in short pieces: one long pass silently drops
whole sentences."""

import types

import numpy as np
import pytest

pytest.importorskip("mlx.core")
from vlow import transcribe_parakeet as tp


def test_pieces_stay_short():
    assert tp.CHUNK_SEC <= 30
    assert 0 < tp.OVERLAP_SEC < tp.CHUNK_SEC / 2


def test_a_minute_is_not_one_pass(monkeypatch):
    calls = []
    monkeypatch.setattr(tp, "_load", lambda: object())
    monkeypatch.setattr(tp, "_generate", lambda m, a: calls.append("one") or types.SimpleNamespace(text="x"))
    monkeypatch.setattr(tp, "_generate_chunked", lambda m, a: calls.append("pieces") or types.SimpleNamespace(text="x"))
    monkeypatch.setattr(tp.mx, "clear_cache", lambda: None)
    tp._transcribe_on_worker(np.zeros(int(57 * tp.SAMPLE_RATE), dtype=np.float32))
    tp._transcribe_on_worker(np.zeros(int(20 * tp.SAMPLE_RATE), dtype=np.float32))
    assert calls == ["pieces", "one"]
