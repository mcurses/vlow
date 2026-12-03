# Development

## Running from source

Requires [`uv`](https://docs.astral.sh/uv/) and `ffmpeg`.

```bash
brew install ffmpeg     # decoding audio formats other than wav
git clone https://github.com/mcurses/vlow && cd vlow
uv sync
uv run vlow             # menubar app
uv run vlow test        # 4s mic check
```

Model weights are downloaded on request from **Settings → On-device model →
Download**, into `~/.cache/huggingface/hub/`.

The SwiftUI parts (the glass overlay and the Settings window) compile to a
dylib that the checkout loads from `dist/`:

```bash
scripts/build-glass.sh  # → dist/libVlowGlass.dylib
```

### Tests

```bash
uv run --with pytest pytest -q
```

The suite in `tests/` covers the pure logic: the menu and notification
wording, the dictation history, the board widgets, the single-instance lock,
the transcription queue's paste order and `uninstall`'s removal. It points
`HOME` at a temporary folder before importing vlow, so it never touches the
real `~/Library`, `~/.config/vlow`, `~/.local/bin` or launchd, and it never
starts the app.

### Running the checkout under launchd

Turning on **Start vlow at login** works from a checkout too, but by default
it registers the interpreter — so Privacy & Security says "python3.12" and
the Accessibility grant is attached to that binary. Building the thin app
bundle first makes macOS say "vlow" instead:

```bash
scripts/dev-install.sh    # build dist/vlow.app, write the agent, start it now
scripts/dev-uninstall.sh  # stop it and remove the agent
```

Those scripts only do the things a *checkout* needs (building a bundle a
release would ship prebuilt). Steering the agent afterwards is not a dev
task, so it lives in the CLI itself: `vlow start|stop|restart|status|logs`.

`scripts/build-app-bundle.sh` builds that bundle on its own. It is thin: the
bundle executable is a *copy of the venv's Python binary* (made
venv-equivalent by a `pyvenv.cfg` and a `lib` symlink), because TCC
attributes permissions to the running process's executable and a shell-script
launcher would still show as `python3.12`. It also sets `LSUIElement`, so no
Dock icon.

`src/vlow/login_item.py` is the only place that writes
`~/Library/LaunchAgents/com.vlow.plist`; the Settings toggle,
`scripts/dev-install.sh` and `src/vlow/service.py` all go through it —
`service.py` reads the label and paths from it rather than repeating them.

## Building the DMG

```bash
scripts/build-release.sh                    # → dist/release/vlow.app + dist/vlow-<version>-arm64.dmg
VLOW_SKIP_DMG=1 scripts/build-release.sh    # just the .app
```

The script downloads a relocatable CPython 3.12 (python-build-standalone, via
`uv python install`), installs the locked dependencies into it (minus `torch`,
which mlx-whisper declares but never imports at runtime), compiles
`native/launcher.c` — a tiny executable that embeds libpython and runs
`-m vlow`, so TCC sees `vlow` rather than `python` — adds the icons and
`libVlowGlass.dylib`, signs everything, runs an import smoke test from inside
the bundle, and wraps it in a DMG. About 90 s on an M-series Mac; ~600 MB
unpacked, ~290 MB as a DMG (0.3.1). `vlow selftest --bundled` is that smoke
test; run `vlow selftest` against any install.

Signing defaults to ad-hoc. For a Developer ID build set
`VLOW_SIGN_IDENTITY="Developer ID Application: …"` (which adds the hardened
runtime plus `scripts/entitlements.plist`). `VLOW_NOTARIZE=1` then notarizes
and staples the .app and the DMG. Locally it uses the notarytool keychain
profile `vlow` (an App Store Connect API key; override the name with
`VLOW_NOTARY_PROFILE`), created once with

```bash
xcrun notarytool store-credentials vlow --key ~/.appstoreconnect/private_keys/AuthKey_<KEYID>.p8 \
  --key-id <KEYID> --issuer <ISSUER-ID>
```

With `APPLE_ID`, `APPLE_TEAM_ID` and `APPLE_APP_PASSWORD` set, it uses those
instead (that is what CI passes).

## Releasing

Releases are built, signed and notarized on a Mac with the Developer ID
certificate and a notarytool keychain profile, then published, in one command:

```bash
scripts/release.sh --check X.Y.Z docs/releases/X.Y.Z.md   # only the checks
scripts/release.sh X.Y.Z docs/releases/X.Y.Z.md           # release
```

It refuses uncommitted changes (other than the notes file), a version not
newer than the latest release, and an existing tag. Then it sets the
version, commits "Release X.Y.Z" with the notes, runs
`VLOW_NOTARIZE=1 scripts/build-release.sh`, pushes main and publishes the
GitHub release with the DMG. If a later step fails, the same command
resumes after the commit.

Then set `version` and `sha256` (`shasum -a 256` of the DMG) in
`Casks/vlow.rb` of the [mcurses/homebrew-vlow](https://github.com/mcurses/homebrew-vlow)
tap.

CI ([`.github/workflows/release.yml`](../.github/workflows/release.yml)) runs
the same script on `macos-26` runners for every `v*` tag, and *Run workflow*
on the Actions tab builds a downloadable artifact. Without the signing
secrets listed at the top of the workflow it only uploads the artifact and
publishes nothing, so it cannot replace a signed DMG with an ad-hoc one. With
those secrets it publishes the release and bumps the cask itself.

## Layout

```
src/vlow/
├── __main__.py        CLI entry: the menubar app and every `vlow <subcommand>`
├── single.py          the lock that keeps one menubar vlow per user
├── instances.py       lists running menubar vlows (older copies without the lock)
├── describe.py        the words menu, notification and hold gesture use for the current setup
├── app.py             rumps.App, state machine, menubar items, permission prompt
├── audio.py           sounddevice InputStream → numpy float32 16 kHz mono; file decoding
├── transcribe.py      backend dispatcher (VLOW_BACKEND, VLOW_LOCAL_MODEL)
├── jobs.py            queue of in-flight transcriptions, per-app paste ordering
├── transcribe_mlx.py  local Whisper large-v3 via mlx-whisper
├── transcribe_parakeet.py  local Parakeet TDT 0.6B v3 via parakeet-mlx
├── known_words_fix.py fuzzy post-correction toward known words (Parakeet)
├── transcribe_aai.py  cloud universal-3.5-pro/2 via the AssemblyAI SDK
├── transcribe_speakers.py  `transcribe --speakers`: AssemblyAI speaker labels → Markdown
├── meeting.py         meeting mode: audio to disk while recording, waiting list, retries
├── transcripts.py     record of transcribed audio by hash; `transcripts find`
├── stream_aai.py      live AssemblyAI Universal Streaming session (hold gesture)
├── stream_mlx.py      on-device streaming via parakeet-mlx, LocalAgreement commits
├── hotkey.py          double-tap + hold detectors over NSEvent flagsChanged
├── overlay.py         borderless non-activating NSPanel hosting the SwiftUI glass pill
├── paste.py           pbcopy + synthesized Cmd+V via CGEvent
├── meum.py            paste into the meum tab a dictation started in (control socket)
├── replay.py          pynput global shortcut → re-paste last text
├── recordings.py      the last three recordings + transcripts, pending/ queue files
├── history.py         one line per dictation (no text) for status --json and the board
├── board.py           the vinea board: connect, disconnect, feed (definition in board.json)
├── resources.py       finds icons / dylib / .env in both the checkout and the .app
├── config.py          config.toml + .env loading, env mirroring
├── settings.py        settings schema, validation, TOML writer, first-run seeding
├── settings_window.py PyObjC bridge to the SwiftUI Settings window
├── login_item.py      the LaunchAgent behind "Start vlow at login"
├── service.py         `vlow start|stop|restart|status|logs` over that agent
├── cli_link.py        the ~/.local/bin/vlow symlink that puts the CLI on PATH
├── uninstall.py       `vlow uninstall`: login agent, CLI link, optionally data
├── local_models.py    on-device model registry, status + download with progress
├── diag.py            signal stack dumps, power logging, watchdog
└── updater.py         GitHub Releases check, DMG download, in-place swap, relaunch
native/
├── VlowGlass.swift    SwiftUI glass pill        ─┐
├── VlowSettings.swift SwiftUI Settings window   ─┴→ dist/libVlowGlass.dylib
└── launcher.c         vlow.app main executable: embeds libpython, runs -m vlow
scripts/
├── release.sh          one signed, notarized release from this Mac (see Releasing)
├── build-release.sh    self-contained vlow.app + DMG (what CI ships)
├── build-app-bundle.sh thin launchd wrapper around the local .venv
├── build-glass.sh      the SwiftUI modules → dist/libVlowGlass.dylib
├── gen-menubar-icons.py SF Symbol renders for the menubar states
├── dev-install.sh      run this checkout under launchd, the way an install runs
├── dev-uninstall.sh    undo that
├── make-dev-signing-cert.sh a local signing identity so permissions survive rebuilds
└── entitlements.plist  hardened-runtime entitlements for signed builds
```
