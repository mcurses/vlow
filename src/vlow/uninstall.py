"""Remove vlow from this Mac: `vlow uninstall` and Settings → Uninstall….

Dragging vlow.app to the Trash leaves two things behind that keep acting:
the login agent (launchd would try to start a missing app at every login)
and the `vlow` link in ~/.local/bin. Those always go. The user's data is
removed only when asked: the downloaded models, the recordings, the settings
(which may hold the AssemblyAI key) and the logs. The app itself, or the
source checkout, is left for the user to delete; vlow says where it is.
"""

import os
import shutil
import subprocess

from . import cli_link, local_models, login_item
from .config import CONFIG_PATH
from .recordings import RECORDINGS_DIR

DATA_DIR = RECORDINGS_DIR.parent  # ~/Library/Application Support/vlow


def data_summary() -> str:
    """One line on what deleting the data would remove, with the size."""
    models = [m for m in local_models.MODELS.values() if local_models.is_downloaded(m)]
    size = sum(local_models.size_on_disk(m) for m in models)
    parts = []
    if models:
        names = " and ".join(m.display for m in models)
        parts.append(f"the downloaded {names} ({size / 1e9:.1f} GB)")
    parts.append("the recordings")
    parts.append("your settings (with the AssemblyAI key)")
    parts.append("the logs")
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def leftover() -> str:
    """What the user still has to delete by hand, in one sentence."""
    from .updater import app_path, source_checkout

    app = app_path()
    if app is not None:
        return f"Move {app} to the Trash to finish."
    repo = source_checkout()
    if repo is not None:
        return f"This copy runs from the checkout at {repo}; delete that folder to finish."
    return "Delete the vlow program files to finish."


def remove(delete_data: bool, log=print) -> None:
    """Undo everything vlow put on this Mac except the program itself.
    Does not stop the running vlow; callers do that last."""
    login_item.set_enabled(False)
    log(f"removed the login agent ({login_item.PLIST_PATH})")
    cli_link.uninstall()
    log(f"removed the `vlow` command ({cli_link.LINK_PATH}) if vlow had put it there")
    if not delete_data:
        log(f"kept the models, recordings ({DATA_DIR}), settings ({CONFIG_PATH.parent}) and logs")
        return
    for model in local_models.MODELS.values():
        try:
            freed = local_models.remove(model)
        except Exception as e:
            log(f"could not remove {model.display}: {e}")
            continue
        if freed:
            log(f"removed {model.display} ({freed / 1e9:.1f} GB)")
    for path in (DATA_DIR, CONFIG_PATH.parent, login_item.LOG_DIR):
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            log(f"removed {path}")


def stop_running() -> str:
    """Stop the menubar vlow, however it was started. Returns what happened."""
    service = f"gui/{os.getuid()}/{login_item.LABEL}"
    if subprocess.run(["launchctl", "print", service], capture_output=True).returncode == 0:
        subprocess.run(["launchctl", "bootout", service], capture_output=True)
        return "stopped the running vlow"
    from . import single

    pid = single.running_pid()
    if pid and pid > 0 and pid != os.getpid():
        try:
            os.kill(pid, 15)
            return f"quit the running vlow (pid {pid})"
        except ProcessLookupError:
            pass
    return "vlow was not running"


def cli(yes: bool = False, delete_data: bool | None = None) -> int:
    """`vlow uninstall`. Asks twice at most: whether to go on, and whether to
    delete the data too (unless --yes / --delete-data / --keep-data said so)."""
    print("This stops vlow, stops it starting at login and removes the `vlow` command.")
    if not yes and not _ask("Uninstall vlow?"):
        print("Nothing changed.")
        return 1
    if delete_data is None:
        delete_data = False if yes else _ask(f"Also delete {data_summary()}?")
    remove(delete_data, log=lambda line: print(f"  {line}"))
    print(f"  {stop_running()}")
    print(leftover())
    return 0


def _ask(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False
