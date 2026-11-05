import io
import json
import plistlib

import pytest

from vlow import updater


def _release(url):
    return {"tag_name": "v9.9.9", "html_url": updater.RELEASES_URL,
            "assets": [{"name": "vlow-9.9.9-arm64.dmg", "browser_download_url": url, "size": 1}]}


def _serve(monkeypatch, release):
    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(updater.urllib.request, "urlopen",
                        lambda req, timeout=0: Resp(json.dumps(release).encode()))


def test_check_accepts_a_download_from_vlows_releases(monkeypatch):
    _serve(monkeypatch, _release(f"{updater.RELEASES_URL}/download/v9.9.9/vlow-9.9.9-arm64.dmg"))
    assert updater.check()["latest"] == "9.9.9"


def test_check_refuses_a_download_elsewhere(monkeypatch):
    _serve(monkeypatch, _release("https://example.invalid/vlow-9.9.9-arm64.dmg"))
    with pytest.raises(updater.UpdateError):
        updater.check()


def test_bundle_version_reads_the_staged_app(tmp_path):
    app = tmp_path / "vlow.app"
    (app / "Contents").mkdir(parents=True)
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleShortVersionString": "0.3.0"}, f)
    assert updater._bundle_version(app) == "0.3.0"
    assert not updater.is_newer(updater._bundle_version(app), "0.3.1")
