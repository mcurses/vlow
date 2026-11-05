import os
import subprocess
import sys
import textwrap

import pytest

from vlow import single

HOLDER = textwrap.dedent("""
    import fcntl, os, sys
    f = open(sys.argv[1], "a+")
    fcntl.flock(f, fcntl.LOCK_EX)
    f.seek(0); f.truncate(); f.write(sys.argv[2]); f.flush()
    print("ready", flush=True)
    sys.stdin.read()
""")


@pytest.fixture
def lock(tmp_path, monkeypatch):
    path = tmp_path / "vlow" / "app.lock"
    monkeypatch.setattr(single, "LOCK_PATH", path)
    monkeypatch.setattr(single, "_held", None)
    yield path
    if single._held is not None:
        single._held.close()


def hold(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    p = subprocess.Popen([sys.executable, "-c", HOLDER, str(path), content],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "ready"
    return p


def release(p):
    p.stdin.close()
    p.wait(timeout=10)


def test_nothing_running_without_file(lock):
    assert single.running_pid() is None


def test_stale_file_does_not_block(lock):
    lock.parent.mkdir(parents=True)
    lock.write_text("99999")
    assert single.running_pid() is None
    assert single.claim() is None
    assert lock.read_text() == str(os.getpid())


def test_claim_writes_pid_and_is_seen(lock):
    assert single.claim() is None
    assert lock.read_text() == str(os.getpid())
    assert single.running_pid() == os.getpid()


def test_other_holder_blocks_claim(lock):
    p = hold(lock, "12345")
    try:
        assert single.running_pid() == 12345
        assert single.claim() == 12345
        assert single._held is None
    finally:
        release(p)
    assert single.running_pid() is None
    assert single.claim() is None


def test_unreadable_pid_is_minus_one(lock):
    p = hold(lock, "not-a-pid")
    try:
        assert single.running_pid() == -1
        assert single.claim() == -1
    finally:
        release(p)


def test_lock_released_when_holder_is_killed(lock):
    p = hold(lock, "777")
    p.kill()
    p.wait(timeout=10)
    assert single.running_pid() is None
    assert single.claim() is None
