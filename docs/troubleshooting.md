# Troubleshooting

## Permissions

macOS attaches both permissions to the *running executable*, not to your
terminal, and permission changes never apply to an already-running process —
**relaunch vlow after granting anything**.

1. **Microphone** — auto-prompted on the first recording.
2. **Accessibility** — auto-prompted on launch. Required for the modifier-key
   monitor and the synthesized `Cmd+V`.

macOS asks again when it sees vlow as a new app: the first install of a
Developer ID signed release (0.3.1 or later) over an older ad-hoc signed one,
or a dev bundle in `dist/vlow.app` signed ad-hoc or with a different
certificate. Updates between signed releases keep the grants. When it does
happen:

1. Open **System Settings → Privacy & Security → Accessibility**.
2. Find **vlow** and toggle it on. Stale `python3.12` entries from older
   installs can be removed with the ⊖ button.
3. Relaunch vlow. The Microphone prompt reappears on the first recording.

## Common problems

**The double-tap does nothing.** Run with `VLOW_DEBUG=1`. If hotkey presses
print but no callback fires, your gap is over the 350 ms threshold. Switch
**Settings → Start and stop with** to a single tap, or tap faster (the
threshold is `dt_threshold` in `src/vlow/hotkey.py`). If the presses
don't print at all, Accessibility isn't actually active for the running
executable; re-check it as above, then relaunch.

**Stuck in "Recording" forever.** Use the **Stop & Transcribe** menubar item.
If the menu is unresponsive, Quit and restart — the in-flight buffer is lost,
but the audio is still on disk (see
[Recovery](usage.md#recovery--the-last-three-recordings-are-always-on-disk)).

**"vlow needs a restart" after a recording.** macOS's audio system stopped
responding while vlow closed the microphone. This can happen when the input
device changes at that moment, such as a Bluetooth headset connecting or
dropping. vlow waits up to five seconds, then gives up on the close and
transcribes what it recorded, so nothing is lost. The microphone can't be
opened again in that run: quit vlow and open it again.

**Empty transcript, or just "Thank you."** Whisper hallucinates that string
on near-silent audio. Confirm the mic is reaching the recorder with
`vlow test` and watch the reported captured duration.

**Paste produces nothing.** Some apps suppress synthesized `Cmd+V`, or no
text field had focus. vlow puts your own clipboard back after every paste,
so the transcript is not on it: use **Copy Last Transcript** from the
menubar, then paste with ⌘V. The text is also saved next to the recording
(**Reveal Last Recording**).

**A model won't download.** Unauthenticated Hugging Face downloads are
rate-limited; see [Configuration](configuration.md#on-device-models) for the
token file.

## The app is wedged

Hotkey dead, menubar icon visible but clicking it does nothing. Before
restarting, capture diagnostics so the cause is findable afterwards:

```sh
# 1. Dump all Python thread stacks into vlow.err
kill -USR1 "$(pgrep -f -- '-m vlow')"

# 2. Read the trail: stack dump, heartbeat lines (every ~5 min: app state,
#    status-item health, whether modifier-key events still arrive), power
#    events, state transitions
tail -150 ~/Library/Logs/vlow/vlow.err

# 3. Restart
launchctl kickstart -k "gui/$UID/com.vlow"
```

A watchdog thread self-heals one variant of this on its own: if the main
runloop stops servicing pings for ~3 minutes while the app is idle, it dumps
stacks and exits so launchd relaunches it.

## Logs

Logs exist when **Start at login** is on — that is what routes vlow's output
to files. They show up in Console.app under "Log Reports".

- `~/Library/Logs/vlow/vlow.err` — startup phases (`[vlow HH:MM:SS] …`) and
  Python stderr
- `~/Library/Logs/vlow/vlow.log` — MLX / AssemblyAI stdout

`vlow` reads and steers the agent for you:

```bash
vlow status     # running? plus the last log lines
vlow logs       # live tail (Ctrl-C to stop)
vlow restart    # force-restart, picking up new code
vlow stop       # stop until 'vlow start' or the next login
vlow start      # start it again
```

If your shell cannot find `vlow`, see [the CLI](usage.md#command-line).

## Gatekeeper

Releases from 0.3.1 on are signed with a Developer ID and notarized by
Apple, so they open without a warning. Older ad-hoc signed builds made macOS
say the app "cannot be verified"; for those, open **System Settings →
Privacy & Security**, scroll down and click **Open Anyway**.
