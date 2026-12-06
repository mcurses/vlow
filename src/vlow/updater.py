"""Check GitHub Releases for a newer vlow and install it in place.

Two install paths, picked by how vlow is running:

* Release bundle (scripts/build-release.sh): download the DMG, mount it,
  swap the .app directory next to the running one, relaunch. Releases are
  Developer ID signed, so TCC grants survive the swap (updating from an
  ad-hoc signed build before 0.3.1 asks for them once more).
* Source checkout (``uv run vlow`` or the thin launchd bundle from
  scripts/build-app-bundle.sh): ``git pull --ff-only``, ``uv sync``,
  rebuild the thin bundle and restart through launchd (or re-exec).

Progress callbacks receive ``(fraction, text)``; ``fraction`` is None for
steps without a measurable length (git, uv, the bundle build).
"""

import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

from .resources import bundle_contents, repo_root

REPO = "mcurses/vlow"
RELEASES_URL = f"https://github.com/{REPO}/releases"
_API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
_ASSET_SUFFIX = "-arm64.dmg"
_UA = "vlow-updater"
# Apple team that signs every release since 0.3.1 (Developer ID). A
# downloaded app signed by anyone else is never installed.
RELEASE_TEAM_ID = "XHXWK3RG86"
BUNDLE_ID = "com.vlow"


class UpdateError(RuntimeError):
    pass


def app_path() -> Path | None:
    """The running vlow.app if this is the self-contained release bundle."""
    contents = bundle_contents()
    if contents is None or not (contents / "Resources" / "python").is_dir():
        return None
    return contents.parent


def can_self_update() -> bool:
    """True for the self-contained release bundle (DMG swap)."""
    return app_path() is not None


def source_checkout() -> Path | None:
    """The git checkout to pull when running from source, else None."""
    if can_self_update():
        return None
    return repo_root()


def install_kind() -> str:
    """"bundle" | "source" | "none" — which install() path applies."""
    if can_self_update():
        return "bundle"
    if source_checkout() is not None:
        return "source"
    return "none"


def _bundle_version(app: Path) -> str:
    with open(app / "Contents" / "Info.plist", "rb") as f:
        return str(plistlib.load(f).get("CFBundleShortVersionString", "0"))


def current_version() -> str:
    contents = bundle_contents()
    if contents is not None:
        try:
            with open(contents / "Info.plist", "rb") as f:
                return str(plistlib.load(f).get("CFBundleShortVersionString", "0"))
        except Exception:
            pass
    try:
        from importlib.metadata import version

        return version("vlow")
    except Exception:
        return "0"


# What vlow installed without asking (Settings → Install updates when idle):
# written just before the install, read by the relaunched vlow, which says
# so once and keeps the line for Settings to show.
AUTO_NOTE = Path.home() / "Library" / "Application Support" / "vlow" / "auto-update.json"


def note_auto_update(info: dict | None) -> None:
    """Before an unasked install: what is being installed. None: it failed."""
    try:
        if info is None:
            note = _read_auto_note()
            if note and not note.get("shown"):
                AUTO_NOTE.unlink(missing_ok=True)
            return
        AUTO_NOTE.parent.mkdir(parents=True, exist_ok=True)
        AUTO_NOTE.write_text(json.dumps({
            "from": info.get("current", ""), "to": info["latest"],
            "notes_url": info.get("notes_url", RELEASES_URL),
            "at": datetime.now().isoformat(timespec="minutes"), "shown": False,
        }))
    except Exception:
        pass


def _read_auto_note() -> dict | None:
    try:
        note = json.loads(AUTO_NOTE.read_text())
        return note if isinstance(note, dict) and note.get("to") else None
    except Exception:
        return None


def take_auto_update_note() -> dict | None:
    """At launch: the unasked install that led here, once; else None."""
    note = _read_auto_note()
    if not note or note.get("shown"):
        return None
    if note["to"] != current_version():  # the install did not take
        AUTO_NOTE.unlink(missing_ok=True)
        return None
    note["shown"] = True
    try:
        AUTO_NOTE.write_text(json.dumps(note))
    except Exception:
        pass
    return note


def last_auto_update() -> str:
    """For Settings: the last update vlow installed by itself, in words."""
    note = _read_auto_note()
    if not note or not note.get("shown"):
        return ""
    return f"Last installed by itself: {note['to']} ({note.get('at', '').replace('T', ' ')})"


def _version_key(v: str) -> tuple:
    """'1.2.3' → (1, 2, 3); a trailing pre-release tag sorts below the plain
    version ('0.2.0-dev5' < '0.2.0'). Only used for ordering."""
    v = v.strip().lstrip("v")
    core, _, pre = v.partition("-")
    nums = tuple(int(x) if x.isdigit() else 0 for x in core.split("."))
    return nums + ((0,) if pre else (1,))


def is_newer(candidate: str, current: str) -> bool:
    return _version_key(candidate) > _version_key(current)


def check(timeout: float = 10.0) -> dict:
    """Latest release info: {"latest", "url", "notes_url", "is_newer",
    "current"}. Raises UpdateError when there is no release or no network."""
    req = urllib.request.Request(
        _API_LATEST, headers={"User-Agent": _UA, "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            release = json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError("No releases published yet.") from e
        raise UpdateError(f"GitHub returned HTTP {e.code}.") from e
    except Exception as e:
        raise UpdateError(f"Could not reach GitHub: {e}") from e
    latest = str(release.get("tag_name", "")).lstrip("v")
    asset = next(
        (a for a in release.get("assets", []) if a.get("name", "").endswith(_ASSET_SUFFIX)),
        None,
    )
    if not latest or asset is None:
        raise UpdateError("The latest release has no DMG for Apple Silicon.")
    current = current_version()
    url = asset["browser_download_url"]
    if not url.startswith(f"{RELEASES_URL}/download/"):
        raise UpdateError("The release's download is not on vlow's GitHub releases; not using it.")
    return {
        "latest": latest,
        "current": current,
        "url": url,
        "size": int(asset.get("size") or 0),
        "notes_url": release.get("html_url", RELEASES_URL),
        "is_newer": is_newer(latest, current),
    }


Progress = Callable[[float | None, str], None]


def install_update(info: dict, on_progress: Progress = lambda frac, text: None, relaunch: bool = True) -> None:
    """Install whichever way fits this copy of vlow (see module docstring)."""
    kind = install_kind()
    if kind == "bundle":
        install(info["url"], on_progress=on_progress, relaunch=relaunch)
    elif kind == "source":
        install_source(on_progress=on_progress, relaunch=relaunch)
    else:
        raise UpdateError("This copy of vlow cannot update itself.")


def install(
    url: str,
    on_progress: Progress = lambda frac, text: None,
    target: Path | None = None,
    relaunch: bool = True,
    require_newer: bool = True,
) -> Path:
    """Download the DMG at `url`, swap it in for `target` (default: the running
    bundle) and relaunch. Returns the installed path. Blocking — run on a
    worker thread."""
    target = target or app_path()
    if target is None:
        raise UpdateError("Only the downloaded vlow.app can update itself.")
    if not os.access(target.parent, os.W_OK):
        raise UpdateError(f"{target.parent} is not writable — move vlow.app to Applications.")

    work = Path(tempfile.mkdtemp(prefix="vlow-update-"))
    dmg = work / "vlow.dmg"
    mount = work / "mnt"
    mounted = False
    try:
        _download(url, dmg, on_progress)
        on_progress(1.0, "Installing…")
        verify_dmg(dmg)  # before mounting: a swapped asset never gets attached
        _run(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount), str(dmg)])
        mounted = True
        source = next(mount.glob("*.app"), None)
        if source is None:
            raise UpdateError("The DMG does not contain an app.")
        staged = target.parent / (target.name + ".update")
        shutil.rmtree(staged, ignore_errors=True)
        _run(["ditto", str(source), str(staged)])  # preserves signatures/xattrs
        try:
            verify_signature(staged)
            if require_newer:
                # The tag said newer; the app itself must say so too, or a
                # wrong asset could downgrade (and keep reinstalling).
                staged_version = _bundle_version(staged)
                if not is_newer(staged_version, current_version()):
                    raise UpdateError(
                        f"The downloaded app is version {staged_version}, not newer than "
                        f"{current_version()}; not installing it.")
        except Exception:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        # Swap: keep the old bundle until the new one is in place, then drop it.
        old = target.parent / (target.name + ".old")
        shutil.rmtree(old, ignore_errors=True)
        os.rename(target, old)
        try:
            os.rename(staged, target)
        except Exception:
            os.rename(old, target)  # roll back
            raise
        shutil.rmtree(old, ignore_errors=True)
    finally:
        if mounted:
            subprocess.run(["hdiutil", "detach", "-quiet", "-force", str(mount)], check=False)
        shutil.rmtree(work, ignore_errors=True)

    if relaunch:
        _relaunch(target)
    return target


def verify_dmg(dmg: Path, team_id: str = RELEASE_TEAM_ID) -> None:
    """Raise UpdateError unless the downloaded disk image is signed by a
    Developer ID certificate Apple issued to `team_id` and is notarized
    (Gatekeeper accepts it). Runs before hdiutil ever reads the image."""
    requirement = f'=anchor apple generic and certificate leaf[subject.OU] = "{team_id}"'
    _require(["codesign", "--verify", "--strict", "-R", requirement, str(dmg)],
             "The download is not a genuine vlow release")
    _require(["spctl", "--assess", "--type", "open", "--context", "context:primary-signature", str(dmg)],
             "macOS does not accept the download (not notarized, or revoked)")


def _require(cmd: list[str], message: str) -> None:
    check = subprocess.run(cmd, capture_output=True, text=True)
    if check.returncode != 0:
        reason = check.stderr.strip().splitlines()[-1:] or ["unknown reason"]
        raise UpdateError(f"{message}: {reason[0]}")


def verify_signature(app: Path, team_id: str = RELEASE_TEAM_ID) -> None:
    """Raise UpdateError unless `app` is vlow with an intact code signature
    from a Developer ID certificate Apple issued to `team_id`, and that
    Gatekeeper accepts. Guards the swap against a tampered or foreign
    download, including one signed with a self-made certificate that merely
    names the team."""
    requirement = (
        f'=anchor apple generic and identifier "{BUNDLE_ID}" '
        f'and certificate leaf[subject.OU] = "{team_id}"'
    )
    _require(["codesign", "--verify", "--deep", "--strict", "-R", requirement, str(app)],
             "The downloaded app is not a genuine vlow release")
    # Gatekeeper's own verdict on top: notarized, and the certificate not revoked.
    _require(["spctl", "--assess", "--type", "execute", str(app)],
             "macOS does not accept the downloaded app (not notarized, or revoked)")


def _download(url: str, dest: Path, on_progress: Progress) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last = 0.0
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                now = time.monotonic()
                if now - last >= 0.2:
                    last = now
                    frac = done / total if total else 0.0
                    on_progress(frac, f"Downloading… {done / 1e6:.0f} of {total / 1e6:.0f} MB")
    except UpdateError:
        raise
    except Exception as e:
        raise UpdateError(f"Download failed: {e}") from e


def install_source(
    repo: Path | None = None,
    on_progress: Progress = lambda frac, text: None,
    relaunch: bool = True,
    uv: str | None = None,
) -> Path:
    """Update a source checkout: fast-forward pull, ``uv sync``, rebuild the
    thin launchd bundle if one is in use, then restart. Blocking — run on a
    worker thread. Returns the repo path."""
    repo = repo or source_checkout()
    if repo is None:
        raise UpdateError("Not running from a source checkout.")
    git = ["git", "-C", str(repo)]

    on_progress(None, "Checking the working tree…")
    dirty = _run(git + ["status", "--porcelain", "--untracked-files=no"]).strip()
    if dirty:
        raise UpdateError(
            f"{repo} has uncommitted changes — commit or stash them, then update again."
        )
    branch = _run(git + ["rev-parse", "--abbrev-ref", "HEAD"]).strip()
    if branch == "HEAD":
        raise UpdateError(f"{repo} is on a detached HEAD — check out a branch first.")

    on_progress(None, f"Pulling {branch}…")
    before = _run(git + ["rev-parse", "HEAD"]).strip()
    _run(git + ["pull", "--ff-only", "--quiet"], env=_git_env())
    after = _run(git + ["rev-parse", "HEAD"]).strip()

    uv = uv or _find_uv()
    on_progress(None, "Syncing dependencies (uv sync)…")
    _run([uv, "sync", "--frozen"], cwd=repo, env=_git_env())

    thin_bundle = repo / "dist" / "vlow.app"
    if thin_bundle.is_dir():
        on_progress(None, "Rebuilding the app bundle…")
        _run([str(repo / "scripts" / "build-app-bundle.sh")], cwd=repo, env=_git_env())

    on_progress(1.0, "Restarting…" if before != after else "Restarting (already at the latest commit)…")
    if relaunch:
        _relaunch_source(repo, thin_bundle if thin_bundle.is_dir() else None)
    return repo


def _find_uv() -> str:
    for candidate in (
        shutil.which("uv"),
        Path.home() / ".local" / "bin" / "uv",
        Path("/opt/homebrew/bin/uv"),
        Path("/usr/local/bin/uv"),
    ):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise UpdateError("uv not found — install it from https://docs.astral.sh/uv/")


def _git_env() -> dict:
    """launchd gives us a minimal PATH; make sure git/ssh/uv helpers resolve
    and nothing waits on a terminal prompt."""
    env = dict(os.environ)
    extra = ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local" / "bin"), "/usr/bin", "/bin"]
    env["PATH"] = ":".join(extra + [p for p in env.get("PATH", "").split(":") if p and p not in extra])
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
    return env


def _run(cmd: list[str], cwd: Path | None = None, env: dict | None = None) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        name = Path(cmd[0]).name
        raise UpdateError(f"{name} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def _launchd_service() -> str | None:
    """'gui/<uid>/com.vlow' when the LaunchAgent is loaded, else None."""
    service = f"gui/{os.getuid()}/com.vlow"
    proc = subprocess.run(["launchctl", "print", service], capture_output=True, text=True)
    return service if proc.returncode == 0 else None


def _relaunch_source(repo: Path, thin_bundle: Path | None) -> None:
    """Restart the source install: via launchd when the agent is loaded
    (same executable path, so Accessibility survives), otherwise re-exec
    the current command line once this process has exited."""
    service = _launchd_service()
    if service is not None:
        # kickstart -k kills us and starts the new build; run it detached so
        # the kill doesn't take the launcher shell down with it.
        subprocess.Popen(
            ["launchctl", "kickstart", "-k", service],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    if thin_bundle is not None:
        _relaunch(thin_bundle)
        return
    cmd = " ".join(shlex.quote(a) for a in [sys.executable, *sys.argv])
    subprocess.Popen(
        ["/bin/sh", "-c", f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 0.2; done; cd {shlex.quote(str(repo))} && {cmd}"],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    from AppKit import NSApplication

    NSApplication.sharedApplication().terminate_(None)


def _relaunch(target: Path) -> None:
    """Start the new bundle once this process has exited, then quit."""
    subprocess.Popen(
        ["/bin/sh", "-c", f'while kill -0 {os.getpid()} 2>/dev/null; do sleep 0.2; done; open "{target}"'],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    from AppKit import NSApplication

    NSApplication.sharedApplication().terminate_(None)
