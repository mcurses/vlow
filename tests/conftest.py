"""Shared setup: every test runs against a throwaway home folder.

vlow computes its paths (~/Library/..., ~/.config/vlow, ~/.local/bin) when a
module is imported, so HOME is pointed at a temporary directory here, before
any test imports vlow. Nothing a test does can reach the real home folder.
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

_FAKE_HOME = Path(tempfile.mkdtemp(prefix="vlow-tests-home-"))
os.environ["HOME"] = str(_FAKE_HOME)
os.environ["HF_HOME"] = str(_FAKE_HOME / ".cache" / "huggingface")
for _key in ("VLOW_BACKEND", "VLOW_LOCAL_MODEL", "ASSEMBLYAI_API_KEY", "VLOW_AUTO_THRESHOLD_SEC"):
    os.environ.pop(_key, None)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

FAKE_HOME = _FAKE_HOME


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for key in ("VLOW_BACKEND", "VLOW_LOCAL_MODEL", "ASSEMBLYAI_API_KEY", "VLOW_AUTO_THRESHOLD_SEC"):
        monkeypatch.delenv(key, raising=False)
