"""`down` tells each tab it is emptying to close when its session goes.

A reloaded tab no longer closes when its session ends: it waits for an Enter
to start it again (deploy.ended_prompt). Under `down`, an Enter landing between
the session's exit and the tab's close would start it again, and the close
would end what it had just started - so teardown leaves a stop for each
target's shell as its turn comes, in the form the loop it runs reads, and
removes them all when it is done.
"""
from __future__ import annotations

import pytest

import frozen_v1_loop
from conftest import target
import reloaded.teardown as teardown_mod
from reloaded.deploy import launcher_command
from reloaded.discover import Shell
from reloaded.paths import shell_marker, shell_stop

CWD = r"C:\repos\t"
HAND = r"C:\Program Files\PowerShell\7\pwsh.exe"
PRE_OCTOBER = "pwsh -NoExit -Command $rlStart=Get-Date; while ($true) { claude }"


# Built when asked, not at import: a launcher names the restart directory,
# which is created where it is named - before conftest points the state
# directory away from the real one.
def V2():
    return "pwsh -NoExit -Command " + launcher_command(CWD, 0, 0)


def V1():
    return "pwsh -NoExit -Command " + frozen_v1_loop.launcher_command(CWD, 0, 0)


def _plan(*pids):
    return teardown_mod.WindowPlan(hwnd=0x10, total_tabs=len(pids), targets=[
        target(f"t{p}", rf"C:\repos\t{p}", p, object()) for p in pids])


def _stops(shell):
    """Every stop written for `shell`, as (file, what it says)."""
    return [(path.suffix, path.read_text(encoding="utf-8"))
            for path in (shell_marker(shell), shell_stop(shell)) if path.exists()]


def _world(monkeypatch, shells, command=V2):
    """Session pid -> its shell's pid, every shell running `command`."""
    command = command() if callable(command) else command
    monkeypatch.setattr(teardown_mod.discover, "shell_of", lambda pid: (
        Shell(shells[pid], "pwsh.exe", 1.0, command) if pid in shells else None))
    seen = []

    def _send(hwnd, t, **kw):
        seen.append((t.pid, {p: _stops(p) for p in shells.values() if _stops(p)}))
        return teardown_mod.Sent(reached=False, keys=0)

    monkeypatch.setattr(teardown_mod, "_send_exit", _send)
    return seen


def test_each_target_s_stop_is_written_as_its_turn_comes(monkeypatch):
    """Targets wait up to EXIT_TIMEOUT_SECONDS each; a stop written for all of
    them at the start would be stale - and ignored - by the eighth."""
    seen = _world(monkeypatch, {20: 10, 21: 11})

    teardown_mod.execute_down([_plan(20, 21)], log=lambda *_: None)

    stop = [(".marker", "stop")]
    assert seen == [(20, {10: stop}), (21, {10: stop, 11: stop})]
    assert not _stops(10) and not _stops(11), "a holdout that quits later keeps its tab"


@pytest.mark.parametrize("command, expected", [
    (V2, [(".marker", "stop")]),
    # v1 reads `.stop` before its markers; `stop` in its marker it would run.
    (V1, [(".stop", "stop")]),
    # An upgraded hand tab can run a loop of any generation since October,
    # and those before 2026-10-28 would run `stop` found in their marker.
    (HAND, [(".stop", "stop")]),
    # Reads neither.
    (PRE_OCTOBER, []),
])
def test_the_stop_is_what_the_shell_s_loop_reads(monkeypatch, command, expected):
    seen = _world(monkeypatch, {20: 10}, command)

    teardown_mod.execute_down([_plan(20)], log=lambda *_: None)

    assert seen == [(20, {10: expected} if expected else {})]


def test_a_hand_shell_s_pending_restart_is_withdrawn(monkeypatch):
    """A loop an earlier restart typed into it reads its marker, which its
    command line does not show. A restart a timed-out `restart` left armed
    there would start the session again under the teardown, which then
    closes the tab with that session in it."""
    shell_marker(10).write_text("restart", encoding="utf-8")
    seen = _world(monkeypatch, {20: 10}, HAND)

    teardown_mod.execute_down([_plan(20)], log=lambda *_: None)

    assert seen == [(20, {10: [(".stop", "stop")]})]


def test_a_marker_rewritten_since_is_not_removed(monkeypatch):
    """A `restart` written over the stop meanwhile is someone's request."""
    _world(monkeypatch, {20: 10})

    def _send(hwnd, t, **kw):
        shell_marker(10).write_text("restart", encoding="utf-8")
        return teardown_mod.Sent(reached=False, keys=0)

    monkeypatch.setattr(teardown_mod, "_send_exit", _send)

    teardown_mod.execute_down([_plan(20)], log=lambda *_: None)

    assert shell_marker(10).read_text(encoding="utf-8") == "restart"


def test_a_restart_writes_none(monkeypatch):
    """`restart` puts the session back into the very tab being emptied."""
    seen = _world(monkeypatch, {20: 10})

    teardown_mod.execute_down([_plan(20)], log=lambda *_: None, close_emptied=False)

    assert seen == [(20, {})]


def test_a_target_whose_shell_cannot_be_read_is_still_asked_to_quit(monkeypatch):
    seen = _world(monkeypatch, {})

    teardown_mod.execute_down([_plan(20)], log=lambda *_: None)

    assert seen == [(20, {})]
