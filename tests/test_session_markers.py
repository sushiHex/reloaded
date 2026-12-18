"""A restart request goes to the session, not to its directory (#37), and is
neither swept nor armed out from under it (#33).

A directory's marker is watched by every tab in that directory, so in one
holding two reloaded tabs whichever exited first took the request: the other
session did not come back, and the one that took it restarted unasked. Every
loop since f28e60c reads a marker named by its own shell's pid, and a v2 loop
reads nothing else. So a request goes there whatever the tab runs - a hand
shell too, where only `restart` itself looks - and no Python writes a
directory's marker any more.
"""
from __future__ import annotations

import os
import time
import types

import pytest

import frozen_v1_loop
from conftest import target
from fakes import install_processes
import reloaded.__main__ as main_mod
import reloaded.discover as discover_mod
import reloaded.paths as paths_mod
import reloaded.teardown as teardown_mod
from reloaded.deploy import RESTART_MARKER_TTL_SECONDS, launcher_command

CWD = r"C:\repos\shared"


def test_a_shells_files_keep_the_names_open_tabs_read(tmp_path, monkeypatch):
    """Written out, not derived: the tests that hand a loop its marker build
    the name from paths.shell_file_parts, as the loop does, so a renamed
    prefix would move both together and pass - while every tab already open
    goes on reading the old name, its loop text fixed when it started."""
    monkeypatch.setattr(paths_mod, "restart_marker_dir", lambda: tmp_path)

    assert paths_mod.shell_marker(4321) == tmp_path / "shell-4321.marker"
    assert paths_mod.shell_stop(4321) == tmp_path / "shell-4321.stop"
    assert paths_mod.shell_file_parts("marker") == (str(tmp_path / "shell-"), ".marker")


# Built when asked, not at import: a launcher names the restart directory,
# which is created where it is named - before conftest points the state
# directory away from the real one.
def V2_LOOP():
    return ["pwsh", "-NoExit", "-Command", launcher_command(CWD, 0, 0)]


def V1_LOOP():
    return ["pwsh", "-NoExit", "-Command", frozen_v1_loop.launcher_command(CWD, 0, 0)]


OLD_LOOP = ["pwsh", "-NoExit", "-Command",
            "while ($true) { $rlStart=Get-Date; claude --continue }"]
HAND = [r"C:\Program Files\PowerShell\7\pwsh.exe"]


def _table(monkeypatch, shell_cmdline=None, unreadable=False, name="pwsh.exe"):
    """Session 20 under shell 10."""
    machine = install_processes(monkeypatch)
    machine.add(10, name, created=1.0,
                argv=shell_cmdline() if callable(shell_cmdline) else shell_cmdline,
                fail={"cmdline": PermissionError("denied")} if unreadable else None)
    machine.add(20, "claude.exe", ppid=10, created=2.0)


def _snapshot(monkeypatch):
    monkeypatch.setattr(main_mod.discover_mod, "transcript_index", lambda **k: {})
    monkeypatch.setattr(main_mod, "_recorded_launches", lambda args: {})
    monkeypatch.setattr(main_mod.discover_mod, "session_launch",
                        lambda pid: ("claude", "claude --continue"))
    plan = teardown_mod.WindowPlan(hwnd=1, total_tabs=1, targets=[
        target("shared", CWD, 20, object())])
    [s] = main_mod._snapshot_restarts([plan], types.SimpleNamespace())
    return s


@pytest.mark.parametrize("cmdline, loop", [
    (V2_LOOP, discover_mod.V2), (V1_LOOP, discover_mod.V1),
    (HAND, discover_mod.HAND), (OLD_LOOP, discover_mod.RETIRED)])
def test_the_snapshot_reads_the_shell_and_its_loop_while_the_session_lives(
        monkeypatch, cmdline, loop):
    _table(monkeypatch, cmdline)

    s = _snapshot(monkeypatch)

    assert (s.shell.pid, s.loop) == (10, loop)


@pytest.mark.parametrize("cmdline", [V2_LOOP, V1_LOOP, HAND])
def test_every_request_goes_to_the_shell_s_own_marker(monkeypatch, cmdline):
    """v1 reads it before its directory's, v2 alone; for a hand shell only
    `restart` looks, and a loop an earlier restart put there takes it."""
    _table(monkeypatch, cmdline)

    assert _snapshot(monkeypatch).marker == paths_mod.shell_marker(10)


def test_a_loop_from_before_october_is_refused_before_anything_quits(monkeypatch):
    _table(monkeypatch, OLD_LOOP)
    s = _snapshot(monkeypatch)

    refusal = main_mod._cannot_bring_back([(s.cwd, s.shell, s.loop)])

    assert "before 2026-10-01" in refusal and "reopen" in refusal


def test_a_hand_session_outside_powershell_is_refused(monkeypatch):
    """Nothing could be written into that prompt once it has quit."""
    _table(monkeypatch, ["cmd.exe"], name="cmd.exe")
    s = _snapshot(monkeypatch)

    assert "cmd.exe" in main_mod._cannot_bring_back([(s.cwd, s.shell, s.loop)])


def test_an_unreadable_shell_is_refused(monkeypatch):
    s = main_mod._Restarting(hwnd=1, item=object(), cwd=CWD, pid=20,
                             loop=discover_mod.HAND, agent="claude",
                             command="", size_bytes=0, shell=None)

    assert "Cannot read the shell" in main_mod._cannot_bring_back(
        [(s.cwd, s.shell, s.loop)])


@pytest.mark.parametrize("cmdline", [V2_LOOP, V1_LOOP, HAND])
def test_what_can_be_brought_back_is_not_refused(monkeypatch, cmdline):
    _table(monkeypatch, cmdline)
    s = _snapshot(monkeypatch)

    assert main_mod._cannot_bring_back([(s.cwd, s.shell, s.loop)]) == ""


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


def test_a_gone_session_is_not_armed(monkeypatch):
    """Its turn came after it had ended on its own. Its loop had already
    looked for a marker, so one written now waits for the next quit there
    and relaunches a session the user meant to close."""
    monkeypatch.setattr(teardown_mod.tabs, "select_tab", lambda hwnd, item: True)
    monkeypatch.setattr(teardown_mod.tabs, "send_quit_keystrokes",
                        lambda keys, **k: 0)
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: False)
    armed = []

    sent = teardown_mod._send_exit(1, target("app", r"C:\repos\app", 4321, object()),
                                   before_send=lambda: armed.append(1))

    assert armed == []
    assert sent.keys == 0


def test_a_running_session_is_armed_before_its_keys(monkeypatch):
    order = []
    monkeypatch.setattr(teardown_mod.tabs, "select_tab", lambda hwnd, item: True)
    monkeypatch.setattr(teardown_mod.tabs, "send_quit_keystrokes",
                        lambda keys, **k: order.append("keys") or 2)
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: True)

    teardown_mod._send_exit(1, target("app", r"C:\repos\app", 4321, object()),
                            before_send=lambda: order.append("arm"))

    assert order == ["arm", "keys"]
