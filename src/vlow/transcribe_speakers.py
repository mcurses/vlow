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
it has been read (before the caller writes the Markdown), also when
AssemblyAI reports an error. The uploaded audio and the naming result go with
it. A caller that can resume (meetings) gets the transcript id right after
the submit; if the connection drops while waiting, the remote copy is left
for that caller to pick up by id instead of uploading the audio again.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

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


def _gone(error: Exception) -> bool:
    """AssemblyAI answered that the transcript does not exist (as opposed to
    not answering at all)."""
    return getattr(error, "status_code", None) in (400, 404)


def transcribe_file(
    path: Path,
    *,
    language: str | None = None,
    extra_terms: list[str] | None = None,
    name_speakers: bool = False,
    speaker_hints: list[str] | None = None,
    resume_id: str | None = None,
    on_submitted: Callable[[str], None] | None = None,
) -> str:
    """Transcribe one file with speaker labels and return the Markdown.

    `on_submitted(id)` is called once AssemblyAI has the audio; with it, a
    run cut off while waiting leaves the remote transcript for a later call
    with `resume_id`, which picks it up instead of uploading again."""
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

    transcript = None
    if resume_id:
        try:
            found = aai.Transcript.get_by_id(resume_id)
        except Exception as e:
            if not _gone(e):
                # Offline or AssemblyAI unwell: the remote copy may well be
                # there. Keep the id and let the caller try later, rather than
                # upload the meeting a second time and lose the first copy.
                raise
            log(f"{path.name}: transcript {resume_id} not found at AssemblyAI ({e}), uploading again")
            found = None
        if found is not None and (found.text or "") == "Deleted by user.":
            found = None
        elif found is not None and found.status == aai.TranscriptStatus.error:
            log(f"{path.name}: transcript {resume_id} failed at AssemblyAI ({found.error}), uploading again")
            if not keep and not delete_remote(resume_id):
                log(f"could not delete transcript {resume_id} at AssemblyAI; delete it by hand")
            found = None
        if found is not None:
            transcript = found
            log(f"{path.name}: picking up transcript {resume_id} at AssemblyAI")
    if transcript is None:
        log(f"{path.name}: uploading to AssemblyAI ({region.upper()})…")
        transcript = aai.Transcriber(config=aai.TranscriptionConfig(**opts)).submit(str(path))
        if on_submitted and transcript.id:
            on_submitted(transcript.id)
    finished = False  # AssemblyAI gave its answer, done or error
    transcript_deleted = False
    try:
        if transcript.status not in (aai.TranscriptStatus.completed, aai.TranscriptStatus.error):
            transcript = transcript.wait_for_completion()
        finished = True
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
        if keep:
            remote = "remote copy kept"
        else:
            deleted = delete_remote(transcript.id)
            remote = "remote copy deleted" if deleted else (
                f"remote copy NOT deleted: delete transcript {transcript.id} by hand")
            if not deleted:
                log(f"could not delete transcript {transcript.id} at AssemblyAI; delete it by hand")
            transcript_deleted = True
        note = f"Transcribed with AssemblyAI on {when}, region {region.upper()}, {remote}"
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
        # A run cut off while waiting leaves it to a caller that resumes.
        if transcript.id and not keep and not transcript_deleted and (finished or on_submitted is None):
            if not delete_remote(transcript.id):
                log(f"could not delete transcript {transcript.id} at AssemblyAI; delete it by hand")
