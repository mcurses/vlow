# Using vlow

vlow lives in the menubar. Everything below assumes it is running and that
you have granted **Microphone** and **Accessibility** (see
[Troubleshooting](troubleshooting.md#permissions) if a gesture does nothing).

## Gestures

Two interaction modes, picked in **Settings → Mode**. The hotkey is Fn by
default; Right Option, Left Option and Right Command are the alternatives.

### `toggle` (default) — one hotkey, two gestures

| Gesture | Action |
|---|---|
| Hotkey × 2 (within 350 ms) | Start recording. Double-tap again to stop; the recording is queued, transcribed and pasted once. |
| Hotkey × 3 | Record a [meeting](#meetings-in-the-room): the third tap turns the recording the double tap just started into one. |
| Hold the hotkey | Live streaming. Text pastes into the focused app as you speak. Release to stop. |
| Option + Return × 2, while recording | Stop, and press Return once the text is pasted: the message is sent. |
| Re-paste shortcut | Paste the last transcript again. Off until you set one in Settings. |

**Start and stop with** (Settings) switches the double-tap to a single tap.
A tap only counts on its own: the hotkey held together with another key
(Option+e, Fn+←) is typing, not a tap, so a single-tap Option key doesn't
start recordings while you write. With Fn as the hotkey, set *System
Settings → Keyboard → Press 🌐 key to* **Do Nothing**, or macOS reacts to
the same taps. Settings warns next to the hotkey while it isn't, with a
button to that page.

If you never want the hold gesture, turn off **Hold to stream live** — the
hotkey then only reacts to taps.

**Escape** while recording or streaming throws the dictation away, like
menubar → Discard Recording; that Escape doesn't reach the app either. If a
paste lands nowhere, **Copy Last Transcript** in the menu puts the text on
the clipboard.

The two Returns of the send gesture never reach the app you dictate into;
vlow catches them, but only while a recording runs. If the text can't go
where it belongs (the app wouldn't come forward, the meum tab is closed),
it is pasted or left on the clipboard as usual, without the Return.

#### Where streaming runs

Streaming follows the **Backend** setting, like batch transcription does, with
one constraint: only Parakeet can stream on-device. Whisper attends over whole
30-second windows, so it cannot produce text as you speak.

| Backend | On-device model | Hold gesture streams |
|---|---|---|
| On-device (MLX) | Parakeet | on-device, no network |
| On-device (MLX) | Whisper | *refused* — vlow tells you rather than uploading |
| Auto | Parakeet | on-device |
| Auto | Whisper | AssemblyAI |
| AssemblyAI | either | AssemblyAI |

Choosing the on-device backend explicitly never falls back to the cloud
behind your back; *auto* does, because that is what auto means.

On-device streaming commits text once three successive decodes agree on it,
about 1.5 s behind your voice, and flushes whatever is left when you release.
Pasting cannot be undone, so it waits for that agreement rather than pasting a
first guess it might revise.

### Recording while something is still transcribing

You don't have to wait for a transcription to come back. Stopping a
recording only queues it, so the next double-tap starts recording straight
away. The overlay shows one glass blob per queued transcription, budding out
of the left of the recording pill; each blob dissolves when its text lands.

Transcriptions of long recordings routed to AssemblyAI run in parallel, while
on-device ones run one at a time (MLX inference is single-threaded).

**Text always arrives in the order you spoke it — per app.** A transcription
waits for older ones headed to the *same* app, but never for one going
somewhere else. So a quick note dictated into Slack is not held up by the
five-minute recording still uploading for Notes, while two recordings for
Slack always paste in the order you made them.

### `ptt` — hold-only

No double-tap behaviour at all; the chosen modifier is dedicated to
push-to-talk streaming while vlow runs.

| Gesture | Action |
|---|---|
| Hold the hotkey | Live streaming with progressive paste: on-device with Parakeet, otherwise AssemblyAI (see the table above). Release to stop. |
| Re-paste shortcut | Paste the last transcript again. |

## Where the text lands

Batch recordings remember the app that was in front when you double-tapped.
If you have switched elsewhere by the time the text is ready, vlow brings the
original app forward, pastes, and returns focus to where you are now — both
halves are toggles in Settings (*Paste into the app I started in*, *Return to
where I was afterwards*), on by default.

In [meum](https://github.com/mcurses/meum), a terminal app with many tabs in
one window, vlow remembers the tab, not just the app. The text is pasted
into that tab even if you have moved to another workspace, without
switching to it and without touching the clipboard. If the tab has been
closed or meum has quit by then, the text is left on the clipboard and a
notification says so; vlow does not paste it into some other tab. A meum
without tab pasting gets the ordinary app paste.

The recording pill shows above itself where the text will go: the meum
workspace and, when meum shows labels on that tab, those labels
("→ Shop · reviewer"). A recording started in the wrong tab is caught
while you speak. This is only shown; the text always goes to the tab itself.

Streaming pastes into whatever is focused right now, because the text
arrives while you are still talking. In meum you can turn on **Stream into
the start tab** (Settings): live text then keeps going to the tab where you
started holding the key, even if you switch tabs meanwhile. If that tab
closes mid-stream, the rest goes where focus is rather than being lost.

vlow never pastes into itself.

Pasting goes through the clipboard for a moment; your own clipboard is put
back right after. The dictated text is marked so clipboard managers don't
record it, and it stays on this Mac (no Universal Clipboard). Only text left
on the clipboard for you to paste yourself is an ordinary entry.

## Menubar

The menu's first lines say how to dictate with your current settings, for
example "Double-tap Fn / Globe to record · hold to stream" and "⌥ Return
twice while recording: paste and send". "hold to stream" only appears when
holding can stream right now. The next line names the backend.

The icon reflects state: vlow's mark idle, dimmed while loading, purple while recording,
waveform transcribing, warning triangle error. The menu's top line and the
icon's tooltip say the same in words, and for the warning triangle they name
the reason ("Parakeet TDT 0.6B v3 download failed: Settings → On-device
model → Download"); while the model downloads, the top line shows its
progress. A small floating overlay also
shows the current state while you record.

When a dictation ends up nowhere, a notification says why: the
transcription failed (with the reason), no speech was heard, or the
microphone delivered only silence, which usually means vlow has no
Microphone permission. The audio is kept either way (see
[Recovery](#recovery--the-last-three-recordings-are-always-on-disk)).
If vlow loses the Accessibility permission while it runs, it says so too.

If the hotkey misfires, the dropdown has reliable fallbacks:

- **Stop & Transcribe** — same as the second double-tap (queues the recording)
- **Discard Recording** — stop without pasting (Escape does the same); the audio is kept with the recent recordings
- **Re-paste Last** — works even without a re-paste shortcut configured
- **Reveal Last Recording** — opens the raw audio in Finder
- **N meetings waiting to be transcribed** — only while some wait; a click tries them now (see [Meetings](#meetings-in-the-room))
- **Input Device** — see below

## Input device

vlow follows the macOS system default input. PortAudio caches its device list
at import, so a headset that connects *after* vlow launched would normally be
invisible; vlow re-scans on every recording start to compensate.

The **Input Device** submenu lists every detected input plus a **Refresh
Devices** action. Pinning a specific device holds for all later sessions
until you switch back to *Use System Default* or quit — the choice is
in-memory only, so a relaunch returns to the system default.

## Command line

Everything vlow does is a subcommand of the one `vlow` command.

```bash
vlow                      # run the menubar app
vlow test                 # record 4s from the mic, print the transcript
vlow test 8               # ... for 8 seconds
vlow transcribe talk.m4a  # transcribe a file to stdout
vlow transcripts find talk.m4a   # transcribed before? stored copies and transcripts
vlow status               # is vlow running (every running copy), and what did it last say
vlow selftest             # check this install can load everything it needs
vlow logs                 # follow the log (Ctrl-C to stop)
vlow start|stop|restart   # steer the background vlow
vlow uninstall            # remove vlow from this Mac (see Uninstall)
```

Only one vlow runs at a time: a second copy refuses to start and names the
running one with its pid. An older copy
from before that rule (a source checkout, an earlier release) can still run
beside a new one. `vlow status` lists every running copy with its pid and path.
While another copy runs, vlow leaves the `vlow` command and the login item
alone and tells you which copy to quit. It never quits that copy itself.

### Getting `vlow` on your PATH

On first launch vlow symlinks itself into `~/.local/bin`, which needs no
administrator rights because the folder is yours. Most shells already have it
on `PATH`; if yours does not, vlow says so in **Settings → Command line**, and
one line fixes it:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
```

Open a new terminal afterwards. If the link is ever missing or points at an
old install, **Settings → Command line → Install** rewrites it, as does
`vlow install-cli` (add `--force` to replace a `vlow` that something else put
there).

Without the link you can always call the executable directly: `uv run vlow`
from a checkout, or `/Applications/vlow.app/Contents/MacOS/vlow`.

`vlow transcribe` takes any format ffmpeg can decode, including the audio
track of a video, and several files at once:

```bash
vlow transcribe interview.m4a > interview.txt
vlow transcribe -o notes.md day1.wav day2.wav
vlow transcribe --backend assemblyai long-meeting.mp3
vlow transcribe --model parakeet-tdt-0.6b-v3 mixed-language.m4a
```

It goes through the same backend, the same model and the same known-words
biasing as dictation does; `--backend` and `--model` override the
configuration for that one run without touching `config.toml`. Transcripts
go to stdout and progress to stderr, so piping gives you the text alone.

### Meetings: who said what, when

With `--speakers`, `vlow transcribe` labels the speakers and writes Markdown:
one `### Speaker A` heading per change of speaker, one `- [mm:ss] text` line
per utterance. This always uses AssemblyAI (it needs your key), whatever
backend dictation uses.

```bash
vlow transcribe --speakers call.m4a > call.md
vlow transcribe --speakers --out-dir transcripts/ mon.m4a tue.m4a   # transcripts/mon.md, transcripts/tue.md
vlow transcribe --name-speakers "Anna,Ben" --language de review.m4a
```

| Flag | What it does |
|---|---|
| `--speakers` | Label who speaks when (diarization). |
| `--name-speakers [NAMES]` | Also put names to the labels, from what is said ("this is Ben"). Optional comma-separated hints. Implies `--speakers`. |
| `--language CODE` | Pin the language instead of detecting it. |
| `--keyterms TERMS` | Comma-separated extra terms for this run, on top of `known_words`. |
| `--out-dir DIR` | Write `<file name>.md` per file into `DIR`. |

What leaves your Mac, all in the region set by `aai_region` (EU by default):

- The audio file goes to AssemblyAI's transcription API, as with dictation.
- Only with `--name-speakers`: AssemblyAI's LLM gateway reads that transcript
  to name the speakers. It is a second service at AssemblyAI; nothing new is
  uploaded.
- As soon as the transcript has come back (or the run fails), vlow deletes
  it at AssemblyAI, before writing the Markdown; the uploaded audio and the
  naming result go with it, unless `aai_keep_remote` is set. If writing the
  file then fails, run it again: the audio is still on your Mac. If the delete fails, vlow prints
  the transcript id so you can delete it by hand.

### Has this audio been transcribed before?

```bash
vlow transcripts find recording.m4a          # stored copies and transcripts, in words
vlow transcripts find --json recording.m4a   # the same as JSON, for scripts
```

vlow recognises the audio by its content, not its name, so a copy under a
different name counts. It answers with:

- the stored copies: files with the same content in the audio folder of
  `meetings_dir` (`~/Transcriptions/audio` by default), including ones stored
  before vlow kept a record;
- the transcripts made from it that still exist, plus a meeting's Markdown
  next to its audio;
- transcripts it once wrote that are gone ("transcript was at X, gone").

Each time vlow writes a transcript to a file (`--out-dir`, `-o`, or a
meeting), it appends one line to `~/Library/Application Support/vlow/transcribed.jsonl`.
The line holds the audio's SHA-256, the audio path, the transcript path and the time,
and nothing else. A transcript printed to stdout is not recorded, because vlow
does not know where it ends up; neither is dictation, which keeps no
transcript file. The record is only a hint: `find` checks every path against
the disk before it answers.

`--json` prints one object per file (a list when several are given):
`audio`, `sha256`, `stored` (paths), `transcripts` and `gone` (each
`{transcript, audio, at}`).

Set `VLOW_DEBUG=1` to print hotkey diagnostics while the app runs.

## Meetings in the room

For a conversation among people in the same room, tap the hotkey three
times. The double tap starts recording as always, at once; the third tap
turns that recording into a meeting. The caption above the pill then shows
"● Meeting · mm:ss". The microphone is the only source: this is for people
around the table, not for an online call.

Stop it like any recording (double tap, or **Stop & Transcribe**). Nothing
is pasted. vlow sends the audio to AssemblyAI in the background, with the
speakers told apart and, unless `meeting_name_speakers = false`, named from
what is said; `known_words` help with names and terms. A notification says
when the transcript is ready, and clicking it opens the file. Meetings
always go to AssemblyAI, also when dictation runs on this Mac; without a
key, the third tap says so in the caption and the recording stays an
ordinary dictation. Every meeting starts with the caption
"Meeting → AssemblyAI EU · Esc undoes".

A third tap by mistake: press **Escape** within the first 30 seconds. The
recording turns back into the dictation it started as, nothing is uploaded,
and stopping it pastes as usual. Stopping a meeting the usual way (double
tap, **Stop & Transcribe**, Option+Return) uploads it. Later, Escape does
nothing, so one stray key can't throw an hour away; **Discard Recording**
stops a meeting without uploading it and keeps the audio file.

**Where it goes.** `meetings_dir` (default `~/Transcriptions`) is vlow's
folder for meetings, created at the first one if it doesn't exist:

```
~/Transcriptions/
├── 261201_0930_meeting.md      the transcript: one heading per speaker change, [mm:ss] per line
└── audio/
    └── 261201_0930_meeting.wav the recording, 16 kHz mono
```

The audio is written to that file while the meeting runs, so a crash or a
quit loses at most the last two seconds; vlow transcribes what was recorded
at its next launch.

**What leaves your Mac.** The meeting's audio goes to AssemblyAI in the
region set by `aai_region` (EU by default), and, for naming the speakers,
AssemblyAI's LLM gateway reads the transcript there. Once the transcript is
back, vlow deletes it at AssemblyAI with the uploaded audio, unless
`aai_keep_remote` is set. The local audio file stays until you delete it;
vlow writes meeting files readable by your user account only. If the
connection drops while AssemblyAI works, vlow keeps the transcript's id and
picks it up later instead of uploading the meeting again; a meeting given
up on is deleted at AssemblyAI.

**Offline.** When AssemblyAI can't be reached, a notification says the
meeting is saved and will be transcribed later. vlow tries again every five
minutes and at each launch, without asking; this applies only to meetings,
never to dictations. After three failures in a row with the connection up,
the meeting counts as failed: a notification says so, and vlow keeps trying
at each launch and every three hours. A meeting still failing after three
days stops there; the menu line names the cause, and a click retries it.
If you delete a waiting meeting's audio, vlow also deletes what AssemblyAI
holds of it.

## Recovery — the last three recordings are always on disk

Every session, batch or streaming, writes its raw audio to
`~/Library/Application Support/vlow/recordings/<date>_<time>.wav` *before*
any network round-trip. If MLX crashes, the WebSocket hangs, or you hit
Discard by mistake, the audio is still there. If vlow is terminated
mid-capture (a restart, `kill`, logout, an update relaunch), a
SIGTERM/SIGINT/SIGHUP hook writes whatever was captured up to that moment
before the process exits. SIGKILL cannot be intercepted.

Once a recording has been transcribed, its text is saved next to it as
`<date>_<time>.txt`. vlow keeps the three newest recordings with their
transcripts and deletes older ones as new recordings arrive. Each file is
written atomically, so it is always either absent or complete. Because a
queue can hold several recordings at once, each queued one *also* gets its
own file in `~/Library/Application Support/vlow/pending/`, kept until its
text has been pasted, so a crash with more jobs in flight can't lose any.

```bash
# Reveal the newest one (or use the menubar item)
open -R "$(ls -d "$HOME/Library/Application Support/vlow/recordings/"*.wav | tail -1)"

# Transcribe one again, with any backend
vlow transcribe "$HOME/Library/Application Support/vlow/recordings/<date>_<time>.wav"
```

## A board in vinea

If you use vinea for dashboards, vlow can
show its state there: whether it is ready, how you dictate right now,
the last dictations with their length, engine and outcome, what didn't get
pasted and why, and how many minutes went to AssemblyAI this month. Only
lengths, engines and outcomes are sent, never what you said.

Turn on **Settings → On this Mac → Show a board in vinea**, or:

```bash
vlow board connect          # create the board (<you>/<this Mac's name>/vlow) and fill it
vlow board                  # is one connected, and its link
vlow board disconnect       # stop feeding it; the board stays in vinea
vlow board feed             # feed it once now, without waiting for the app
vlow status --json          # the same data, for scripts
```

The running vlow feeds the board every five minutes and a few seconds after
each dictation. Its cards turn grey when vlow stops feeding them (vlow quit,
or the Mac asleep). vlow only runs the `vinea` command; vinea's address and
login stay in vinea's own settings. While a board is connected, each
dictation's outcome is kept in
`~/Library/Application Support/vlow/history.jsonl` for about two months;
without a board nothing is recorded. The board is named after the Mac (its
local host name), so several Macs get one each; `--board <owner>/<project>/<board>`
picks another.

## Uninstall

**Settings → On this Mac → Uninstall…**, or from a terminal:

```bash
vlow uninstall               # asks whether to delete your data too
vlow uninstall --yes         # no questions; keeps your data
vlow uninstall --delete-data # also deletes models, recordings, settings, logs
```

Either way vlow quits, stops starting at login and removes the `vlow`
command from `~/.local/bin`. Your data goes only if you say so: the
downloaded models (in `~/.cache/huggingface`, only vlow's own two),
`~/Library/Application Support/vlow`, `~/.config/vlow` (which holds the
AssemblyAI key) and `~/Library/Logs/vlow`. Then move vlow.app to the Trash;
vlow shows you where it is.
