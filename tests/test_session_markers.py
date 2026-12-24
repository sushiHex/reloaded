"""A restart request goes to the session, not to its directory (#37), and is
neither swept nor armed out from under it (#33).

A directory's marker is watched by every tab in that directory, so in one
holding two reloaded tabs whichever exited first took the request: the other
session did not come back, and the one that took it restarted unasked. A loop
reads a marker named by its own shell's pid, and nothing else. So a request
goes there whatever the tab runs - a hand shell too, where only `restart`
itself looks.
"""
from __future__ import annotations

import os
import time
import types

import pytest

from conftest import cli_args, target
from fakes import install_processes
import reloaded.__main__ as main_mod
import reloaded.discover as discover_mod
import reloaded.paths as paths_mod
import reloaded.relaunch as relaunch_mod
import reloaded.teardown as teardown_mod
from reloaded.deploy import LOOP_VERSION, RESTART_MARKER_TTL_SECONDS, launcher_command

CWD = r"C:\repos\shared"


def test_a_shells_marker_keeps_the_name_open_tabs_read():
    """Written out, not derived: the tests that hand a loop its marker build
    the name from paths.shell_marker_parts, as the loop does, so a renamed
    prefix would move both together and pass - while every tab already open
    goes on reading the old name, its loop text fixed when it started."""
    d = paths_mod.restart_marker_dir()

    assert paths_mod.shell_marker(4321) == d / "shell-4321.marker"
    assert paths_mod.shell_marker_parts() == (str(d / "shell-"), ".marker")


# Built when asked, not at import: a launcher names the restart directory,
# which is created where it is named - before conftest points the state
# directory away from the real one.
def LOOP():
    return ["pwsh", "-NoExit", "-Command", launcher_command(CWD, 0, 0)]


OTHER_LOOP = ["pwsh", "-NoExit", "-Command",
              "$rlV=99; while ($true) { $rlStart=Get-Date; claude --continue }"]
HAND = [r"C:\Program Files\PowerShell\7\pwsh.exe"]


def _table(monkeypatch, shell_cmdline):
    """Session 20 under shell 10."""
    machine = install_processes(monkeypatch)
    machine.add(10, "pwsh.exe", created=1.0,
                argv=shell_cmdline() if callable(shell_cmdline) else shell_cmdline)
    machine.add(20, "claude.exe", ppid=10, created=2.0)


def _snapshot(monkeypatch):
    monkeypatch.setattr(main_mod.discover_mod, "transcript_index", lambda **k: {})
    monkeypatch.setattr(main_mod.discover_mod, "session_launch",
                        lambda pid: ("claude", "claude --continue"))
    plan = teardown_mod.WindowPlan(hwnd=1, total_tabs=1, targets=[
        target("shared", CWD, 20, object())])
    [s] = main_mod._snapshot_restarts([plan], cli_args())
    return s


@pytest.mark.parametrize("cmdline, loop", [
    (LOOP, discover_mod.CURRENT), (HAND, discover_mod.HAND),
    (OTHER_LOOP, discover_mod.RETIRED)])
def test_the_snapshot_reads_the_shell_and_its_loop_while_the_session_lives(
        monkeypatch, cmdline, loop):
    _table(monkeypatch, cmdline)

    s = _snapshot(monkeypatch)

    assert (s.shell.pid, s.shell.loop) == (10, loop)


@pytest.mark.parametrize("cmdline", [LOOP, HAND])
def test_every_request_goes_to_the_shell_s_own_marker(monkeypatch, cmdline):
    """For a plain shell only `restart` looks, and a loop an earlier restart
    put there takes it."""
    _table(monkeypatch, cmdline)

    assert _snapshot(monkeypatch).marker == paths_mod.shell_marker(10)


@pytest.mark.parametrize("name, cmdline, why", [
    # Nothing could be written into that prompt once the session has quit.
    ("cmd.exe", "cmd.exe", "runs directly under cmd.exe"),
    ("pwsh.exe", " ".join(OTHER_LOOP), "a loop from another version"),
    (None, None, "Cannot read the shell"),
    # A loop needs nothing written into its shell, whatever that is.
    ("cmd.exe", f"cmd.exe -Command $rlV={LOOP_VERSION}; while", None),
    ("PWSH.EXE", "pwsh", None),
])
def test_a_session_nothing_could_bring_back_is_refused(name, cmdline, why):
    shell = name and discover_mod.Shell(10, name, 1.0, cmdline)

    said = relaunch_mod.cannot_bring_back(CWD, shell)

    if why is None:
        assert said == []
    else:
        assert CWD in said[0] and why in said[0]
        assert said[-1].strip() == "Nothing was restarted."


def test_a_marker_rearmed_after_the_listing_is_not_swept(monkeypatch, tmp_path):
    """The sweep listed a stale marker, a restart running alongside re-armed
    that path, and the sweep then deleted the fresh one: the tab exited, found
    nothing, and closed instead of relaunching."""
    marker = tmp_path / paths_mod.shell_marker(10).name
    marker.write_text("restart", encoding="utf-8")
    old = time.time() - RESTART_MARKER_TTL_SECONDS - 60
    os.utime(marker, (old, old))

    def listing(pattern):
        yield marker
        os.utime(marker, None)  # the other restart arms it, between the two

    monkeypatch.setattr(main_mod, "restart_marker_dir",
                        lambda: types.SimpleNamespace(glob=listing))

    main_mod._sweep_stale_markers()

    assert marker.exists()
