<div align="center">
  <img src="assets/icon-1024.png" width="128" alt="">
  <h1>vlow</h1>
  <p><strong>Meeting transcripts processed in the EU. Dictation that stays on your Mac.</strong></p>
  <br>
  <img src="assets/overlay.png" width="257" alt="vlow's recording overlay: a glass pill showing a live waveform">
</div>

Tap a key three times and vlow records the meeting in the room. AssemblyAI
transcribes it on its EU servers, with who said what and when. The Markdown
transcript lands in a folder on your Mac, and AssemblyAI's copy is deleted as
soon as vlow has it. No bot joins anything, there is no vlow account and no
vlow server: the only service involved is AssemblyAI, with your own key.

**Meetings use the Mac's microphone:** they are for people in the same room.
vlow does not record online calls.

Dictation works the way local dictation does: double-tap a modifier key,
speak, double-tap again, and the text is pasted into the app you were in. It
runs on-device through MLX (Whisper or Parakeet). After a one-time model
download it needs no network, and it never needs a key. Apple Silicon only;
tested on macOS 26.

Grab the `.dmg` from [Releases](https://github.com/mcurses/vlow/releases)
and drag it to Applications. The app bundles its own Python, MLX and overlay.
On first launch it downloads the on-device model it needs (~2.5–3 GB,
once); a notification says the size, and the menu shows the progress.

## How it works

**Two gestures on one key.** A double-tap starts a batch recording: vlow
records until you double-tap again, transcribes the whole thing and pastes it
in one go. Holding the key streams instead, typing text as you speak. With
Parakeet selected, streaming runs on-device too.

**Local or cloud, chosen per recording.** With the backend set to *auto*,
short recordings are transcribed locally and anything over a threshold (60 s
by default) goes to AssemblyAI. You don't switch modes by hand.

**A queue instead of a busy hotkey.** When you stop a recording, it goes into
a queue and the hotkey is free again right away. Each pending transcription
shows up as a small glass blob next to the recording pill, and text is pasted
in the order you spoke it.

**Pasting into the app you started in.** A batch recording remembers which app
was in front when it began. If you switch to something else while it
transcribes, vlow pastes into the original app and then puts you back where
you were.

## Details

- **Two on-device models.** Whisper large-v3 for accuracy in a single
  language. Parakeet TDT v3 for speed (about 25× realtime, so a minute of
  speech takes two or three seconds) and for mixing languages within a
  sentence, which Whisper handles badly because it picks one language per
  30-second window.
- **Known words.** A list of names and jargon that biases every backend: a
  prompt for Whisper, key terms for AssemblyAI, fuzzy post-correction for
  Parakeet.
- **Audio is saved first.** Every session writes its raw audio to disk before
  transcription starts, and quitting vlow mid-recording still saves what was
  captured. Re-run it later with `vlow transcribe`.
- **Native Settings window.** SwiftUI, no Save button; changes apply
  immediately. Hotkey, backend, models with download progress, API keys, known
  words, start at login.
- **Updates.** vlow checks GitHub Releases once a day. One click downloads the
  new version, replaces the app and relaunches. Or turn on *Install updates
  when vlow is idle* (downloaded app only): no dialog, the update goes in
  after ten quiet minutes, never during a recording or a meeting upload, and
  the relaunched vlow tells you which version it installed.

> **About "no network":** that only holds for dictation with the on-device
> backend. In *auto* mode, recordings over the threshold are uploaded to
> AssemblyAI, and normal dictation goes past a minute fairly often. A meeting
> (three taps) is always uploaded to AssemblyAI, whatever the backend. See
> [Configuration](docs/configuration.md#transcription-backends).

## Also a CLI

```bash
vlow transcribe interview.m4a > interview.txt
```

`vlow transcribe` takes anything ffmpeg can read, several files at a time, and
uses the same backend and known words as dictation. For meetings,
`--speakers` writes Markdown with who said what and when
([Usage](docs/usage.md#meetings-who-said-what-when)); in the app, three taps
record a meeting in the room and transcribe it the same way, which always
uploads the meeting to AssemblyAI; Escape within 30 seconds turns it back
into a dictation ([Meetings](docs/usage.md#meetings-in-the-room)). The same command also
controls the running app: `vlow status`, `vlow logs`, `vlow restart`. On first
launch vlow links itself into `~/.local/bin`, so no sudo is needed; see
[Usage](docs/usage.md#getting-vlow-on-your-path) if that folder isn't on your
`PATH`.

## Documentation

| | |
|---|---|
| [Usage](docs/usage.md) | Gestures, modes, the menubar, input devices, the CLI, recovery |
| [Configuration](docs/configuration.md) | Backends, models, AssemblyAI, known words, start-at-login, `config.toml` |
| [Troubleshooting](docs/troubleshooting.md) | Permissions, wedged app, logs, Gatekeeper |
| [Development](docs/development.md) | Running from source, building the DMG, releasing, repo layout |

## License

MIT — see [LICENSE](LICENSE).
