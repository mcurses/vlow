"""Transcribe a recording with several speakers into Markdown.

`vlow transcribe --speakers FILE` uploads the file to AssemblyAI with speaker
labels on, and writes one heading per change of speaker with [mm:ss]
timestamps. Meetings, interviews and calls are the use.

Data flows, both in the configured region (EU by default):
- the audio goes to AssemblyAI's transcription API, as with dictation;
- only with --name-speakers, AssemblyAI's LLM gateway is asked to put names to
  the speaker labels from what is said. It reads the transcript that is
  already there; nothing new is uploaded.
Unless keep_remote is set, the transcript is deleted at AssemblyAI as soon as
the Markdown text is built (before the caller writes it), also when the run
fails. The uploaded audio and the
naming result go with it.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .config import AAI_REGIONS, aai_keep_remote, aai_region, known_words
from .transcribe_aai import MODELS, delete_remote

# The LLM gateway that does speaker naming, per region.
GATEWAYS = {
    "eu": "https://llm-gateway.eu.assemblyai.com",
    "us": "https://llm-gateway.assemblyai.com",
}
# keyterms_prompt limits.
MAX_TERMS = 1000
MAX_TERM_LEN = 50


@dataclass
class Utterance:
    start_ms: int
    speaker: str
    text: str


def log(msg: str) -> None:
    print(f"[vlow] {msg}", file=sys.stderr, flush=True)


def stamp(ms: int) -> str:
    """[mm:ss], or [h:mm:ss] from one hour on."""
    s = max(0, int(ms)) // 1000
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"[{h}:{m:02d}:{s:02d}]" if h else f"[{m:02d}:{s:02d}]"


def terms(extra: list[str]) -> list[str]:
    """known_words from the config plus this run's extras, deduplicated and
    cut to what AssemblyAI accepts."""
    out: list[str] = []
    for t in [*known_words(), *extra]:
        t = t.strip()
        if t and len(t) <= MAX_TERM_LEN and t not in out:
            out.append(t)
    return out[:MAX_TERMS]


def speaker_names(response: dict | None) -> dict[str, str]:
    """The label → name mapping from a gateway speaker-identification reply.
    An unnamed speaker maps to its own label; that is kept as no name."""
    if not response:
        return {}
    mapping = (
        ((response.get("speech_understanding") or {}).get("response") or {})
        .get("speaker_identification") or {}
    ).get("mapping") or {}
    return {k: v for k, v in mapping.items() if v and v != k}


def render(
    title: str,
    utterances: list[Utterance],
    names: dict[str, str],
    *,
    plain_text: str = "",
    source: str = "",
    language: str = "",
    note: str = "",
) -> str:
    """The Markdown transcript: a header, the speakers, then one `### name`
    heading per change of speaker and one `- [mm:ss] text` line per utterance."""
    lines = [f"# Transcript: {title}", ""]
    meta = [m for m in (note, f"language: {language}" if language else "") if m]
    if meta:
        lines += [f"_{'; '.join(meta)}_", ""]
    if source:
        lines += [f"_Source audio: `{source}`_", ""]

    def who(label: str) -> str:
        return names.get(label) or f"Speaker {label}"

    if not utterances:
        lines += [plain_text.strip() or "(no speech found)"]
        return "\n".join(lines) + "\n"

    speakers = sorted({who(u.speaker) for u in utterances})
    tag = " (named)" if names else ""
    lines += [f"**Speakers{tag}:** " + ", ".join(speakers)]
    current = None
    for u in utterances:
        if u.speaker != current:
            lines += ["", f"### {who(u.speaker)}"]
            current = u.speaker
        lines.append(f"- {stamp(u.start_ms)} {u.text}")
    return "\n".join(lines) + "\n"


def _identify(transcript_id: str, hints: list[str], key: str, region: str) -> dict | None:
    body = {
        "transcript_id": transcript_id,
        "speech_understanding": {
            "request": {"speaker_identification": {"speaker_type": "name", "known_values": hints}}
        },
    }
    req = urllib.request.Request(
        f"{GATEWAYS[region]}/v1/understanding",
        data=json.dumps(body).encode(),
        headers={"authorization": key, "content-type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read())
    except Exception as e:
        log(f"speaker naming failed, keeping the labels: {e}")
        return None


def transcribe_file(
    path: Path,
    *,
    language: str | None = None,
    extra_terms: list[str] | None = None,
    name_speakers: bool = False,
    speaker_hints: list[str] | None = None,
) -> str:
    """Transcribe one file with speaker labels and return the Markdown."""
    import assemblyai as aai

    key = os.environ.get("ASSEMBLYAI_API_KEY")
    if not key:
        raise RuntimeError("No AssemblyAI API key: add yours in Settings → AssemblyAI.")
    region = aai_region()
    keep = aai_keep_remote()
    aai.settings.api_key = key
    aai.settings.base_url = AAI_REGIONS[region][0]

    opts: dict = {"speech_models": MODELS, "speaker_labels": True}
    if language:
        opts["language_code"] = language
    else:
        opts["language_detection"] = True
    words = terms(extra_terms or [])
    if words:
        opts["keyterms_prompt"] = words

    log(f"{path.name}: uploading to AssemblyAI ({region.upper()})…")
    transcript = aai.Transcriber(config=aai.TranscriptionConfig(**opts)).transcribe(str(path))
    try:
        if transcript.status == aai.TranscriptStatus.error:
            raise RuntimeError(f"AssemblyAI: {transcript.error}")
        detected = getattr(transcript, "language_code", None) or language or ""
        detected = getattr(detected, "value", detected)

        names: dict[str, str] = {}
        if name_speakers and transcript.utterances:
            log(f"{path.name}: naming speakers through AssemblyAI's LLM gateway ({region.upper()})…")
            names = speaker_names(_identify(transcript.id, speaker_hints or [], key, region))

        utterances = [
            Utterance(u.start or 0, u.speaker or "?", (u.text or "").strip())
            for u in (transcript.utterances or [])
            if (u.text or "").strip()
        ]
        when = datetime.date.today().isoformat()
        note = (
            f"Transcribed with AssemblyAI on {when}, region {region.upper()}, "
            + ("remote copy kept" if keep else "remote copy deleted")
        )
        return render(
            path.stem,
            utterances,
            names,
            plain_text=transcript.text or "",
            source=str(path),
            language=str(detected),
            note=note,
        )
    finally:
        # Also after an error: the uploaded audio sits with the transcript.
        if transcript.id and not keep:
            if not delete_remote(transcript.id):
                log(f"could not delete transcript {transcript.id} at AssemblyAI; delete it by hand")
