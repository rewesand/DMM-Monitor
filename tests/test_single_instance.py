"""Exercise the Windows launch gate across real processes without using the user's event."""

import os
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack

import pytest

from dmm_monitor import launcher

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop activation")


def test_install_check_does_not_create_desktop_state(tmp_path):
    subprocess.run(
        [sys.executable, "-m", "dmm_monitor", "--check-install"],
        cwd=tmp_path,
        env={**os.environ, "LOCALAPPDATA": str(tmp_path)},
        check=True,
        timeout=30,
    )
    assert not (tmp_path / "DMMMonitor").exists()


@pytest.fixture
def event_name(monkeypatch):
    name = "Local\\DMMMonitor.Test." + uuid.uuid4().hex
    monkeypatch.setattr(launcher, "_EVENT_NAME", name)
    return name


# No Qt and no instrument discovery. Hold the winner until every other
# process has returned, including when a slow process starts last.
_RACE = """
import os, sys, time
from pathlib import Path
from dmm_monitor import launcher

launcher._EVENT_NAME = sys.argv[1]
root = Path(sys.argv[2])
deadline = time.monotonic() + 15
def wait_for(name):
    while not (root / name).exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)

(root / ('ready-' + str(os.getpid()))).touch()
wait_for('start')
with launcher.desktop_activation() as activation:
    if activation is not None:
        (root / ('owner-' + str(os.getpid()))).touch()
        wait_for('release')
        assert activation() and not activation()
    else:
        (root / ('follower-' + str(os.getpid()))).touch()
"""


def test_simultaneous_processes_elect_one_owner_before_qt(event_name, tmp_path):
    count = 6

    def wait_files(pattern, total):
        until = time.monotonic() + 12
        while len(list(tmp_path.glob(pattern))) < total:
            assert time.monotonic() < until, pattern
            time.sleep(0.025)

    with ExitStack() as stack:
        processes = []
        for i in range(count):
            cwd = tmp_path / str(i)
            cwd.mkdir()
            process = subprocess.Popen(
                [sys.executable, "-c", _RACE, event_name, str(tmp_path)],
                cwd=cwd,
                env={**os.environ, "LOCALAPPDATA": str(cwd)},
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            processes.append(stack.enter_context(process))
        stack.callback((tmp_path / "release").touch)
        stack.callback((tmp_path / "start").touch)
        wait_files("ready-*", count)
        (tmp_path / "start").touch()
        wait_files("follower-*", count - 1)
        wait_files("owner-*", 1)
        assert len(list(tmp_path.glob("owner-*"))) == 1
        (tmp_path / "release").touch()
        for process in processes:
            assert process.wait(timeout=10) == 0
    with launcher.desktop_activation() as activation:
        assert activation is not None and not activation()


def test_crash_releases_event(event_name, tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os,sys; from dmm_monitor import launcher; launcher._EVENT_NAME=sys.argv[1];"
            "guard=launcher.desktop_activation(); assert guard.__enter__() is not None; os._exit(7)",
            event_name,
        ],
        cwd=tmp_path,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=10,
    )
    assert result.returncode == 7
    with launcher.desktop_activation() as activation:
        assert activation is not None and not activation()
