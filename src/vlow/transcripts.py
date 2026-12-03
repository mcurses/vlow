"""Which audio has vlow already transcribed, and where did the transcript go?

Every time vlow writes a transcript to a file, it appends one line to
`transcribed.jsonl` in its support folder: the audio's SHA-256, the audio
path, the transcript path, the time. Nothing else: no title, no names, no
text.

`vlow transcripts find FILE` hashes FILE and answers from the disk:
- the stored copies: files in the meetings audio folder (`meetings_dir`/audio)
  with the same content, found by size first and then by hash, so audio
  stored before the record existed is found too;
- the transcripts: those the record names for this content that still exist,
  plus a meeting's Markdown next to a stored copy. A transcript the record
  names that is gone is reported as gone, never as there.

The record is a hint; the disk is the truth.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

RECORD = Path.home() / "Library" / "Application Support" / "vlow" / "transcribed.jsonl"
AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".ogg", ".opus", ".flac", ".aac", ".mp4", ".webm", ".caf", ".aiff"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def note(audio: Path, transcript: Path, *, digest: str | None = None) -> None:
    """Record that `transcript` was written from `audio`. Never raises: a
    transcript that was written must not fail over its record."""
    try:
        line = {
            "sha256": digest or sha256(audio),
            "audio": str(Path(audio).expanduser().resolve()),
            "transcript": str(Path(transcript).expanduser().resolve()),
            "at": datetime.now().isoformat(timespec="seconds"),
        }
        RECORD.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(RECORD, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    except Exception as e:
        print(f"[vlow] could not note the transcript in {RECORD.name}: {e!r}", flush=True)


def _lines() -> list[dict]:
    if not RECORD.is_file():
        return []
    out = []
    for raw in RECORD.read_text(encoding="utf-8").splitlines():
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if isinstance(line, dict) and {"sha256", "audio", "transcript"} <= line.keys():
            out.append(line)
    return out


def store_dir() -> Path:
    from .meeting import meetings_dir

    return meetings_dir() / "audio"


def _same_content(path: Path, size: int, digest: str) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size and sha256(path) == digest
    except OSError:
        return False


def find(path: Path) -> dict:
    """What vlow knows about this audio, checked against the disk."""
    path = Path(path).expanduser().resolve()
    size = path.stat().st_size
    digest = sha256(path)

    stored: list[str] = []
    store = store_dir()
    if store.is_dir():
        for f in sorted(store.iterdir()):
            if f.suffix.lower() in AUDIO_SUFFIXES and _same_content(f, size, digest):
                stored.append(str(f.resolve()))

    transcripts: list[dict] = []
    gone: list[dict] = []
    seen: set[str] = set()
    for line in _lines():
        if line["sha256"] != digest or line["transcript"] in seen:
            continue
        seen.add(line["transcript"])
        entry = {"transcript": line["transcript"], "audio": line["audio"], "at": line.get("at", "")}
        (transcripts if Path(line["transcript"]).is_file() else gone).append(entry)
        audio = Path(line["audio"])
        if str(audio) not in stored and audio.parent != store and _same_content(audio, size, digest):
            stored.append(str(audio))

    # A meeting's Markdown sits next to the audio folder under the same name.
    for copy in stored:
        md = store.parent / (Path(copy).stem + ".md")
        if Path(copy).parent == store and md.is_file() and str(md.resolve()) not in seen:
            seen.add(str(md.resolve()))
            transcripts.append({"transcript": str(md.resolve()), "audio": copy, "at": ""})

    return {
        "audio": str(path),
        "sha256": digest,
        "stored": stored,
        "transcripts": transcripts,
        "gone": gone,
    }


def describe(found: dict) -> str:
    lines = []
    if found["stored"]:
        lines += [f"stored as {p}" for p in found["stored"]]
    else:
        lines.append(f"not stored in {store_dir()}")
    if found["transcripts"]:
        lines += [f"transcript: {t['transcript']}" + (f" ({t['at']})" if t["at"] else "")
                  for t in found["transcripts"]]
    else:
        lines.append("no transcript found")
    lines += [f"transcript was at {g['transcript']}, gone" for g in found["gone"]]
    return "\n".join(lines)


def cli(files: list[str], as_json: bool) -> int:
    results, missing = [], 0
    for f in files:
        p = Path(f).expanduser()
        if not p.is_file():
            print(f"vlow: no such file: {p}", file=sys.stderr, flush=True)
            missing += 1
            continue
        results.append(find(p))
    if as_json:
        print(json.dumps(results if len(files) > 1 else (results[0] if results else None), indent=2))
    else:
        for r in results:
            if len(files) > 1:
                print(f"# {r['audio']}")
            print(describe(r))
    return 2 if missing else 0
