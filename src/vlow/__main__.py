"""The `vlow` command — every capability vlow has, under the one name.

    vlow                    run the menubar app (what the .app bundle does)
    vlow test [SECONDS]     record from the mic and print the transcript
    vlow transcribe FILE…   transcribe audio files and print the transcript
                            (--speakers: Markdown with who said what, when)
    vlow transcripts find FILE…  has this audio been transcribed, and where to
    vlow selftest           check this install can load everything it needs
    vlow start|stop|restart control the background vlow (launchd)
    vlow status|logs        is it running, and what has it been saying
    vlow install-cli        put `vlow` on your PATH (~/.local/bin)
    vlow uninstall          remove vlow from this Mac
    vlow board …            show vlow's state on a vinea board

The service commands used to be a separate shell script also called vlow,
which shadowed this one on PATH — see service.py.
"""

import argparse
import contextlib
import os
import sys
import time


def _log(msg: str) -> None:
    print(f"[vlow {time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def _override_backend(backend: str | None, model: str | None) -> None:
    """Apply --backend / --model for this process only (config.toml is not
    touched); the transcribe dispatcher reads both from the environment."""
    if backend:
        os.environ["VLOW_BACKEND"] = backend
    if model:
        os.environ["VLOW_LOCAL_MODEL"] = model


def test_record(seconds: float = 4.0) -> None:
    """Record from the default mic for N seconds, transcribe, print result."""
    from .audio import Recorder
    from .transcribe import transcribe, warmup

    print("loading model...")
    t0 = time.time()
    warmup()
    print(f"  warmup: {time.time() - t0:.1f}s")

    rec = Recorder()
    print(f"recording {seconds}s — speak now...")
    rec.start()
    time.sleep(seconds)
    audio = rec.stop()
    print(f"  captured: {audio.size / 16000:.2f}s of audio")

    t0 = time.time()
    text = transcribe(audio)
    print(f"  transcribe: {time.time() - t0:.1f}s")
    print(f"\n>> {text!r}")


def transcribe_files(paths: list[str], out_path: str | None = None) -> int:
    """Transcribe each file with the configured backend. Transcripts go to
    stdout (or --output); progress and errors go to stderr, so the output
    stays pipeable. Returns the process exit code."""
    from pathlib import Path

    from .audio import SAMPLE_RATE, load_file
    from .transcribe import transcribe

    chunks: list[str] = []
    done: list[str] = []
    failed = 0
    for path in paths:
        try:
            audio = load_file(path)
        except (FileNotFoundError, RuntimeError) as e:
            print(f"vlow: {e}", file=sys.stderr)
            failed += 1
            continue
        duration = audio.size / SAMPLE_RATE
        print(
            f"[vlow] {os.path.basename(path)}: {duration:.1f}s audio…",
            file=sys.stderr,
            flush=True,
        )
        try:
            # The backends log progress to stdout (that is the launchd log);
            # here stdout is the transcript, so send their chatter to stderr.
            with contextlib.redirect_stdout(sys.stderr):
                text = transcribe(audio).strip()
        except Exception as e:
            print(f"vlow: {os.path.basename(path)}: {e}", file=sys.stderr)
            failed += 1
            continue
        # Only label the files when there is more than one, so the common
        # single-file call stays a clean transcript you can pipe onward.
        chunks.append(f"# {os.path.basename(path)}\n{text}" if len(paths) > 1 else text)
        done.append(path)

    if not chunks:
        return 1
    result = "\n\n".join(chunks) + "\n"
    if out_path:
        with open(out_path, "w") as f:
            f.write(result)
        print(f"[vlow] wrote {out_path}", file=sys.stderr)
        from .transcripts import note

        for path in done:
            note(Path(path), Path(out_path))
    else:
        sys.stdout.write(result)
    return 1 if failed else 0


def transcribe_speakers(args) -> int:
    """`vlow transcribe --speakers`: Markdown per file to --out-dir, --output
    or stdout. Progress and errors go to stderr."""
    from pathlib import Path

    from .transcribe_speakers import transcribe_file
    from .transcripts import note

    def split(s: str | None) -> list[str]:
        return [t.strip() for t in (s or "").split(",") if t.strip()]

    if args.out_dir and args.output:
        print("vlow: use either --out-dir or --output", file=sys.stderr)
        return 2
    out_dir = Path(args.out_dir).expanduser() if args.out_dir else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    docs: list[str] = []
    done: list[Path] = []
    failed = 0
    for f in args.files:
        src = Path(f).expanduser()
        if not src.is_file():
            print(f"vlow: no such file: {src}", file=sys.stderr)
            failed += 1
            continue
        try:
            # delete_remote reports on stdout (the app's log); here stdout is
            # the transcript.
            with contextlib.redirect_stdout(sys.stderr):
                md = transcribe_file(
                    src.resolve(),
                    language=args.language,
                    extra_terms=split(args.keyterms),
                    name_speakers=args.name_speakers is not None,
                    speaker_hints=split(args.name_speakers),
                )
        except Exception as e:
            print(f"vlow: {src.name}: {e}", file=sys.stderr)
            failed += 1
            continue
        if out_dir:
            # Only the file's own name: never a path taken from the input.
            dest = out_dir / (Path(src.name).stem + ".md")
            dest.write_text(md, encoding="utf-8")
            print(f"[vlow] wrote {dest}", file=sys.stderr)
            note(src, dest)
        else:
            docs.append(md)
            done.append(src)

    if docs:
        result = "\n".join(docs)
        if args.output:
            Path(args.output).expanduser().write_text(result, encoding="utf-8")
            print(f"[vlow] wrote {args.output}", file=sys.stderr)
            for src in done:
                note(src, Path(args.output))
        else:
            sys.stdout.write(result)
    return 1 if failed else 0


def selftest(require_bundle: bool = False) -> int:
    """Import the whole app stack and check the files it needs are reachable.

    The release build runs this from inside the .app (`selftest --bundled`),
    which is why it has to go through the bundle executable rather than a
    bare interpreter: only then is sys.executable Contents/MacOS/vlow, which
    is what resources.bundle_contents() keys off.
    """
    import vlow.app  # noqa: F401
    import vlow.local_models  # noqa: F401
    import vlow.overlay  # noqa: F401
    import vlow.settings_window  # noqa: F401
    import vlow.stream_aai  # noqa: F401
    import vlow.transcribe_mlx  # noqa: F401
    import vlow.transcribe_parakeet  # noqa: F401
    import vlow.updater  # noqa: F401
    import mlx.core
    import mlx_whisper  # noqa: F401
    import numba  # noqa: F401
    import rumps  # noqa: F401
    import sounddevice  # noqa: F401

    from . import resources

    problems = []
    contents = resources.bundle_contents()
    if require_bundle and contents is None:
        problems.append(f"not running from an .app bundle: {sys.executable}")
    dylib = resources.glass_dylib()
    if not dylib.exists():
        problems.append(f"missing glass dylib: {dylib} (run scripts/build-glass.sh)")
    icon = resources.menubar_icon_dir() / "mark.png"
    if not icon.exists():
        problems.append(f"missing menubar icons: {icon}")

    where = "bundle" if contents is not None else "checkout"
    print(
        f"   python {sys.version.split()[0]} | mlx {mlx.core.__version__} "
        f"| {where} | {'ok' if not problems else 'FAILED'}"
    )
    for p in problems:
        print(f"   ✗ {p}", file=sys.stderr)
    return 1 if problems else 0


def run_app() -> None:
    from . import single

    other = single.claim()
    if other is not None:
        who = f" (pid {other})" if other > 0 else ""
        print(
            f"vlow is already running{who}; it sits in the menubar.\n"
            "Use 'vlow restart' to restart it, or see 'vlow --help' for the commands.",
            file=sys.stderr,
        )
        # Under launchd a failing exit would be retried every few seconds
        # (KeepAlive restarts unsuccessful exits); a refusal is no failure.
        sys.exit(0 if os.environ.get("XPC_SERVICE_NAME") == "com.vlow" else 1)

    from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

    from .app import VlowApp

    # The .app bundle sets LSUIElement, but Contents/MacOS/vlow execs into the
    # venv interpreter — so the running executable is Homebrew's Python.app and
    # macOS reads *its* Info.plist, which has no LSUIElement. Result: a Dock
    # rocket for a menu-bar-only daemon. Set the policy at runtime instead,
    # where bundle identity doesn't matter. Must happen before the runloop.
    NSApplication.sharedApplication().setActivationPolicy_(
        NSApplicationActivationPolicyAccessory
    )
    app = VlowApp()
    _log("entering runloop")
    app.run()


def _board(action: str | None, board_id: str | None) -> int:
    from . import board
    from . import settings as settings_mod

    try:
        if action == "connect":
            for line in board.connect(board_id):
                print(line)
            return 0
        if action == "disconnect":
            print(board.disconnect())
            return 0
        current = board_id or settings_mod.current().get("board", "")
        if action == "feed":
            if not current:
                print("vlow: no board connected; run 'vlow board connect' first", file=sys.stderr)
                return 1
            print(f"fed {', '.join(board.feed(current))} to {current}")
            return 0
    except RuntimeError as e:
        print(f"vlow: {e}", file=sys.stderr)
        return 1
    print(f"the board answers: {board.QUESTION}")
    if current:
        print(f"connected: {current}, fed by the running vlow every {board.FEED_EVERY_S // 60} minutes")
        print(f"open it: {board.link(current)}")
    else:
        why = board.availability()
        print("not connected: 'vlow board connect' shows vlow on a vinea board "
              f"({board.default_board_id()})" + (f". {why}" if why else ""))
    return 0


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vlow",
        description="Local voice dictation for macOS. Without a subcommand, "
        "vlow runs as a menubar app.",
    )
    sub = p.add_subparsers(dest="command")

    test = sub.add_parser("test", help="record from the mic and print the transcript")
    test.add_argument(
        "seconds", nargs="?", type=float, default=4.0, help="how long to record (default 4)"
    )

    st = sub.add_parser("selftest", help="check this install can load everything")
    st.add_argument(
        "--bundled", action="store_true",
        help="also require running from inside vlow.app (used by the release build)",
    )

    for name, blurb in (
        ("start", "start vlow in the background (needs Start at login)"),
        ("stop", "stop the background vlow until the next start or login"),
        ("restart", "restart the background vlow, picking up new code"),
    ):
        sub.add_parser(name, help=blurb)
    stp = sub.add_parser("status", help="whether vlow is running, whether it reaches meum, and the last log lines")
    stp.add_argument(
        "--json", action="store_true",
        help="setup, recent dictations (lengths and outcomes, no text) and usage, as JSON",
    )

    bd = sub.add_parser(
        "board", help="show vlow's state on a board in vinea (connect | disconnect | feed)",
        description="Without an action: whether a board is connected. The running vlow feeds "
        "a connected board every 5 minutes and after each dictation; no dictated text is sent.",
    )
    bd.add_argument("action", nargs="?", choices=("connect", "disconnect", "feed"))
    bd.add_argument("--board", metavar="ID", help="<owner>/<project>/<board> (default: <you>/<this Mac's name>/vlow)")

    lg = sub.add_parser("logs", help="follow vlow's log (Ctrl-C to stop)")
    lg.add_argument(
        "-n", "--lines", type=int, default=20, metavar="N",
        help="how much backlog to print before following (default 20)",
    )

    ic = sub.add_parser("install-cli", help="put `vlow` on your PATH (~/.local/bin)")
    ic.add_argument(
        "--force", action="store_true",
        help="replace whatever is at that path, even if vlow did not put it there",
    )

    un = sub.add_parser(
        "uninstall",
        help="remove vlow from this Mac (login agent, the `vlow` command, optionally your data)",
    )
    un.add_argument("-y", "--yes", action="store_true", help="don't ask; keeps your data unless --delete-data")
    data = un.add_mutually_exclusive_group()
    data.add_argument(
        "--delete-data", dest="delete_data", action="store_const", const=True,
        help="also delete the models, recordings, settings and logs",
    )
    data.add_argument(
        "--keep-data", dest="delete_data", action="store_const", const=False,
        help="keep the models, recordings, settings and logs",
    )

    ts = sub.add_parser(
        "transcripts", help="has vlow transcribed this audio before? (find FILE)",
        description="find: hash each FILE and list its stored copies and transcripts that still exist. "
        "The record holds only the audio's hash, the two paths and the time.",
    )
    ts.add_argument("action", choices=("find",))
    ts.add_argument("files", nargs="+", metavar="FILE")
    ts.add_argument("--json", action="store_true", help="answer as JSON (one object, or a list for several files)")

    tr = sub.add_parser("transcribe", help="transcribe audio files")
    tr.add_argument("files", nargs="+", metavar="FILE", help="any format ffmpeg can decode")
    tr.add_argument("-o", "--output", metavar="PATH", help="write to a file instead of stdout")
    sp = tr.add_argument_group(
        "speakers",
        "Meetings and calls: Markdown with one heading per speaker and [mm:ss] "
        "timestamps. Uses AssemblyAI whatever the configured backend; the "
        "transcript is deleted there afterwards unless you keep remote copies.",
    )
    sp.add_argument("--speakers", action="store_true", help="label who speaks when")
    sp.add_argument(
        "--name-speakers",
        nargs="?",
        const="",
        metavar="NAMES",
        help="also put names to the speakers (implies --speakers). This sends the "
        "transcript to AssemblyAI's LLM gateway in the same region; it is deleted "
        "with the transcript. NAMES: optional comma-separated hints",
    )
    sp.add_argument("--language", metavar="CODE", help="pin the language (e.g. en, de) instead of detecting it")
    sp.add_argument("--keyterms", metavar="TERMS", default="", help="comma-separated extra terms for this run, on top of known_words")
    sp.add_argument("--out-dir", metavar="DIR", help="write <file name>.md per file into DIR")
    for q in (test, tr):
        q.add_argument(
            "--backend",
            choices=("mlx", "assemblyai", "auto"),
            help="override the configured backend for this run",
        )
        q.add_argument(
            "--model",
            metavar="KEY",
            help="override the on-device model for this run "
            "(whisper-large-v3 | parakeet-tdt-0.6b-v3)",
        )
    return p


def main() -> None:
    from .config import load as load_config
    from .diag import install_power_logging, install_signal_dump

    args = _parser().parse_args()  # before any logging, so --help stays clean

    # Service commands talk to launchd and print a report; they want neither
    # the startup banner nor a config load, and `logs` execs into tail.
    if args.command == "status" and args.json:
        import json as _json

        from . import board

        print(_json.dumps(board.collect(), indent=2, ensure_ascii=False))
        sys.exit(0)
    if args.command == "transcripts":
        from . import transcripts

        sys.exit(transcripts.cli(args.files, args.json))
    if args.command == "board":
        sys.exit(_board(args.action, args.board))
    if args.command == "uninstall":
        from . import uninstall

        sys.exit(uninstall.cli(args.yes, args.delete_data))
    if args.command in ("start", "stop", "restart", "status", "logs", "install-cli"):
        from . import service

        if args.command == "logs":
            sys.exit(service.logs(args.lines))
        if args.command == "install-cli":
            sys.exit(service.install_cli(args.force))
        sys.exit(getattr(service, args.command)())

    _log("starting…")
    install_signal_dump()
    install_power_logging()
    load_config()

    if args.command == "selftest":
        sys.exit(selftest(args.bundled))
    if args.command == "test":
        _override_backend(args.backend, args.model)
        test_record(args.seconds)
    elif args.command == "transcribe":
        speakers = args.speakers or args.name_speakers is not None
        if speakers and ((args.backend and args.backend != "assemblyai") or args.model):
            sys.exit(
                "vlow: --speakers needs AssemblyAI, so the file would be uploaded; "
                "drop --backend/--model to do that."
            )
        if speakers:
            sys.exit(transcribe_speakers(args))
        if args.language or args.keyterms or args.out_dir:
            sys.exit("vlow: --language, --keyterms and --out-dir go with --speakers")
        _override_backend(args.backend, args.model)
        sys.exit(transcribe_files(args.files, args.output))
    else:
        run_app()


if __name__ == "__main__":
    main()
