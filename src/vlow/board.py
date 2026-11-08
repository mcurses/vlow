"""vlow's board in vinea: how dictation is set up, the last dictations, what
failed and why, and what AssemblyAI was used for this month.

`vlow board connect` applies the definition shipped beside this file
(board.json) through the `vinea` command and records the board in
config.toml; the running menubar vlow then pushes the data every few
minutes and after each dictation, also through `vinea`. vinea's address and
token stay in vinea's own configuration: vlow only runs the command. Without
it there is no board, and nothing else changes. No dictated text is ever
sent, only lengths, engines and outcomes.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFINITION = Path(__file__).with_name("board.json")
QUESTION = json.loads(DEFINITION.read_text())["question"]
FEED_EVERY_S = 300
VINEA_TIMEOUT_S = 60


def machine_name() -> str:
    """This Mac's local host name ("amo" for amo.local), lower case and
    reduced to letters, digits and dashes; "mac" if it has none."""
    try:
        out = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    name = re.sub(r"[^a-z0-9-]+", "-", out.strip().lower()).strip("-")
    return name or "mac"


def default_board_id() -> str:
    """<user>/<machine>/vlow: a board of this Mac, not of a repo, so each
    Mac gets its own."""
    return f"{getpass.getuser()}/{machine_name()}/vlow"


def link(board_id: str) -> str:
    return f"vinea://board/{board_id}"


def vinea_bin() -> str | None:
    return os.environ.get("VLOW_VINEA") or shutil.which("vinea") or _common_path()


def _common_path() -> str | None:
    # A launchd-started vlow has a short PATH; look where installers put it.
    for d in (Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
        if (d / "vinea").exists():
            return str(d / "vinea")
    return None


def _env(exe: str) -> dict:
    """vinea may be a script whose interpreter sits next to it or in the
    usual places; a launchd-started vlow has only the system PATH."""
    # Only what a program needs to run, never vlow's own secrets (the
    # AssemblyAI key lives in this process's environment).
    env = {k: v for k, v in os.environ.items()
           if k in ("HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "PATH") or k.startswith("LC_")
           or k.startswith("VINEA_")}
    from .cli_link import shell_path

    # The user's login shell knows where vinea's runtime lives; the folder
    # vinea itself is in and the usual install places are the fallback for
    # when that shell can't be asked (it can be slow under launchd).
    extra = [str(Path(exe).parent), str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
    parts = shell_path().split(os.pathsep) + env.get("PATH", "").split(os.pathsep) + extra
    env["PATH"] = os.pathsep.join(dict.fromkeys(p for p in parts if p))
    return env


def availability() -> str:
    """"" when the vinea command is there, else why there can be no board."""
    if vinea_bin() is None:
        return "The vinea command isn't installed."
    return ""


def _vinea(args: list[str], stdin: str = "") -> str:
    exe = vinea_bin()
    if exe is None:
        raise RuntimeError("the vinea command is not on PATH: install vinea and set it up, then retry")
    try:
        res = subprocess.run([exe, *args], input=stdin, capture_output=True, text=True,
                             timeout=VINEA_TIMEOUT_S, env=_env(exe))
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"vinea {args[0]} did not answer within {VINEA_TIMEOUT_S} s") from None
    if res.returncode != 0:
        why = (res.stderr or res.stdout).strip().splitlines()
        raise RuntimeError(f"vinea {args[0]} failed: {why[-1] if why else f'exit {res.returncode}'}")
    return res.stdout


def _split(board_id: str) -> tuple[str, str]:
    parts = board_id.split("/")
    if len(parts) != 3 or not all(parts):
        raise RuntimeError(f"a board id is <owner>/<project>/<board>, got {board_id!r}")
    return "/".join(parts[:2]), parts[2]


def render_definition(board_id: str) -> dict:
    """The shipped definition for this board, every widget's ttl twice the
    feed interval plus a minute: grey on the board means the feed stopped."""
    d = json.loads(DEFINITION.read_text())
    d["project"], d["board"] = _split(board_id)
    for w in d["widgets"]:
        w["ttl_s"] = 2 * FEED_EVERY_S + 60
    return d


def connect(board_id: str | None = None) -> list[str]:
    from . import settings as settings_mod

    board_id = board_id or default_board_id()
    d = render_definition(board_id)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(d, f, indent=2)
        path = f.name
    try:
        out = _vinea(["apply", path])
    finally:
        os.unlink(path)
    lines = [line for line in out.strip().splitlines() if line]
    settings_mod.set_value("board", board_id)
    pushed = feed(board_id)
    lines.append(f"fed {len(pushed)} widgets; the running vlow feeds it every {FEED_EVERY_S // 60} minutes "
                 "and after each dictation")
    lines.append(f"open it: {link(board_id)}")
    return lines


def disconnect() -> str:
    from . import settings as settings_mod

    board_id = settings_mod.current().get("board", "")
    if not board_id:
        return "not connected"
    settings_mod.set_value("board", "")
    return f"vlow stops feeding {board_id}; the board stays in vinea until you delete it there"


# ---- the data ---------------------------------------------------------------------------------------------------

def collect(live: dict | None = None) -> dict:
    """Everything the board shows, also printed by `vlow status --json`.
    `live` comes from the running app (state, queue); without it the
    running copy is only found by its pid."""
    from . import describe, history, local_models, meum, single
    from .config import load as load_config
    from .recordings import PENDING_DIR, RECORDINGS_DIR

    config = load_config()
    now = datetime.now(timezone.utc)
    local_now = now.astimezone()
    month_start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    entries = history.read(since=min(month_start, local_now - timedelta(days=7)).astimezone(timezone.utc))
    for e in entries:
        e["t_local"] = e.pop("_t").astimezone()

    wavs = sorted(RECORDINGS_DIR.glob("*.wav")) if RECORDINGS_DIR.exists() else []
    pending = list(PENDING_DIR.glob("*.wav")) if PENDING_DIR.exists() else []
    model = local_models.selected()
    pid = single.running_pid()
    if live is None:
        live = {"running": bool(pid), "pid": pid if pid and pid > 0 else None}

    return {
        "at": now.isoformat(timespec="seconds"),
        "running": live.get("running", True),
        "pid": live.get("pid"),
        "state": live.get("state"),
        "queued": live.get("queued"),
        "accessibility": live.get("accessibility"),
        "gesture": describe.gesture_lines(config),
        "backend": describe.backend_label().removeprefix("Backend: "),
        "streaming": describe.streaming_route(),
        "model": {"name": model.display, "downloaded": local_models.is_downloaded(model)},
        "recordings": {
            "count": len(wavs),
            "bytes": sum(p.stat().st_size for p in wavs) + sum(
                p.with_suffix(".txt").stat().st_size for p in wavs if p.with_suffix(".txt").exists()),
            "pending": len(pending),
            "dir": str(RECORDINGS_DIR),
        },
        "dictations": [
            {k: v for k, v in e.items() if k != "t_local"} | {"t": e["t_local"].isoformat(timespec="seconds")}
            for e in entries
        ],
        "month_start": month_start.isoformat(timespec="seconds"),
        "meum": meum.diagnose(),
    }


_RESULT_STATE = {"ok": "ok", "failed": "bad", "no speech": "warn", "silence": "warn",
                 "on clipboard": "warn", "not sent": "warn"}


def widgets(data: dict) -> dict[str, tuple[str, dict]]:
    """{key: (component, props)} from collect()."""
    from .describe import _ROUTE_WORDS

    now = datetime.fromisoformat(data["at"]).astimezone()
    entries = [e | {"_t": datetime.fromisoformat(e["t"])} for e in data["dictations"]]
    week = [e for e in entries if e["_t"] >= now - timedelta(days=7)]
    today = [e for e in entries if e["_t"].date() == now.date()]
    trouble = [e for e in week if e["result"] != "ok"]
    failed = [e for e in week if e["result"] == "failed"]
    month = [e for e in entries if e["_t"] >= datetime.fromisoformat(data["month_start"])]
    aai_min = sum(e["seconds"] for e in month if e.get("engine") == "assemblyai") / 60

    if not data["running"]:
        status, st = "not running", "bad"
    elif data.get("state") in ("recording", "streaming"):
        status, st = data["state"], "running"
    elif data.get("queued"):
        status, st = f"{data['queued']} transcribing", "running"
    elif failed:
        status, st = f"{len(failed)} failed this week", "warn"
    else:
        status, st = "ready", "ok"
    summary = {
        "status": status, "state": st, "line": data["gesture"][0][:120],
        "figures": [
            {"label": "today", "value": len(today)},
            {"label": "failed, 7 days", "value": len(failed), "tone": "bad" if failed else "muted"},
            {"label": "transcribing", "value": data.get("queued") or 0},
        ],
    }

    route = data["streaming"]
    setup_items = [
        {"label": "vlow", "state": "ok" if data["running"] else "bad",
         "detail": (f"running (pid {data['pid']})" if data.get("pid") else "running") if data["running"]
         else "not running: start it from Applications or with vlow start"},
        {"label": "Gesture", "state": "ok", "detail": " · ".join(data["gesture"])[:160]},
        {"label": "Transcription", "state": "ok", "detail": data["backend"][:160]},
        {"label": "Hold to stream", "state": "ok" if route in ("on-device", "assemblyai") else "warn",
         "detail": _ROUTE_WORDS[route].removeprefix("hold ")},
        {"label": "On-device model", "state": "ok" if data["model"]["downloaded"] else "warn",
         "detail": data["model"]["name"] + ("" if data["model"]["downloaded"] else ": not downloaded (Settings)")},
    ]
    rec = data["recordings"]
    setup_items.append({
        "label": "Recordings", "state": "ok",
        "detail": (f"the last {rec['count']} kept on this Mac ({rec['bytes'] / 1e6:.1f} MB)"
                   + (f"; {rec['pending']} waiting to be pasted" if rec["pending"] else ""))[:160],
    })
    if data.get("accessibility") is False:
        setup_items.insert(1, {"label": "Accessibility", "state": "bad",
                               "detail": "not granted: the hotkey and pasting don't work"})

    trouble_items = [
        {"label": f"{e['_t'].strftime('%a %H:%M')} · {e['kind']}, {e['seconds']:.0f} s",
         "state": _RESULT_STATE.get(e["result"], "info"),
         "detail": (e.get("reason") or {"no speech": "no speech heard", "silence":
                    "the microphone gave only silence (Microphone permission?)"}.get(e["result"], e["result"]))[:160]}
        for e in reversed(trouble)
    ][:20] or [{"label": "nothing failed in 7 days", "state": "ok"}]

    rows = []
    for e in reversed(entries[-30:]):
        row = {
            "when": e["t"], "kind": e["kind"], "length": f"{e['seconds']:.0f} s",
            "engine": {"on-device": "on this Mac", "assemblyai": "AssemblyAI"}.get(e.get("engine", ""), e.get("engine") or "-"),
            "result": {"state": _RESULT_STATE.get(e["result"], "info"), "text": e["result"]},
            "chars": e.get("chars", 0), "sent": "yes" if e.get("sent") else "",
        }
        if e["result"] == "failed":
            row["_tone"] = "bad"
        rows.append(row)
    table = {
        "columns": [
            {"key": "when", "label": "When", "kind": "ago"}, {"key": "kind", "label": "Kind"},
            {"key": "length", "label": "Length"}, {"key": "engine", "label": "Engine"},
            {"key": "result", "label": "Result", "kind": "state"},
            {"key": "chars", "label": "Characters", "kind": "number"}, {"key": "sent", "label": "Sent"},
        ],
        "rows": rows, "empty": "no dictations recorded yet",
    }

    days = [(now - timedelta(days=i)).date() for i in range(6, -1, -1)]
    per_day = [sum(1 for e in week if e["_t"].date() == d) for d in days]
    minutes = sum(e["seconds"] for e in week) / 60
    activity = {"label": "dictations, 7 days", "value": len(week),
                "sub": f"{minutes:.0f} min spoken, {sum(1 for e in week if e['kind'] == 'stream')} streamed"[:120],
                "spark": per_day}
    aai = {"label": "AssemblyAI this month", "value": f"{aai_min:.0f}", "unit": "min",
           "sub": (f"{_count(sum(1 for e in month if e.get('engine') == 'assemblyai'), 'dictation')}; "
                   "transcripts deleted there after use unless kept in Settings")[:120]}
    return {
        "summary": ("Summary", summary), "setup": ("Status", {"items": setup_items}),
        "trouble": ("Status", {"items": trouble_items}), "recent": ("Table", table),
        "activity": ("Metric", activity), "aai": ("Metric", aai),
    }


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def feed(board_id: str, live: dict | None = None) -> list[str]:
    """Push every widget; one that vinea rejects doesn't keep the others
    from updating. Raises after the loop if any failed, naming them."""
    out, failed = [], []
    for key, (component, props) in widgets(collect(live)).items():
        try:
            _vinea(["push", board_id, key, "--type", component], stdin=json.dumps(props))
            out.append(key)
        except RuntimeError as e:
            failed.append(f"{key} ({e})")
    if failed:
        raise RuntimeError(f"pushed {len(out)}, rejected: {'; '.join(failed)}")
    return out
