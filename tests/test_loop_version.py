"""Which loop a session's tab runs, from its shell's command line.

Tabs keep the loop they were launched with until something replaces them, so
Python can meet three: none it can see (a hand-started shell), the one this
code writes, and one of another version, which is refused.
"""
from __future__ import annotations

import pytest

from fakes import install_processes
from reloaded.deploy import launcher_command, new_tab_args
from reloaded.discover import (CURRENT, HAND, LOOP_VERSION, RETIRED, Shell,
                               runs_under, shell_of)

CWD = r"C:\repos\retro"


def _argv(command: str) -> list:
    """The shell's argv as wt starts it: wt undoes its own `;` escaping."""
    return [a.replace("\\;", ";") for a in new_tab_args(CWD, command)[-4:]]


def _loop(line: str) -> str:
    return Shell(1, "pwsh.exe", 1.0, line).loop


HAND_CMDLINE = [r"C:\Program Files\PowerShell\7\pwsh.exe"]


def _stub(monkeypatch, argv=(), *, raises=None, started=None):
    """Session 999 under shell 1, whose command line psutil reads as `argv`
    or fails to read with `raises`. `started` is when psutil says the
    process now at pid 1 started, where that is not the table's 1.0."""
    machine = install_processes(monkeypatch)
    shell = machine.add(1, "pwsh.exe", created=1.0, argv=argv,
                        fail={"cmdline": raises} if raises else None)
    machine.add(999, "claude.exe", ppid=1, created=2.0)
    if started is not None:
        shell.create_time = lambda: started


def test_today_s_launcher_is_current(monkeypatch):
    _stub(monkeypatch, _argv(launcher_command(CWD, 0, 0)))
    assert shell_of(999).loop == CURRENT


def test_a_parked_or_staggered_launcher_is_current_too():
    for command in (launcher_command(CWD, 8, 0, parked=True),
                    launcher_command(CWD, 0, 0, "codex", "codex resume --last")):
        assert _loop(" ".join(_argv(command))) == CURRENT


def test_a_loop_of_another_version_is_retired():
    """It may read requests differently: one this code cannot drive is
    refused, not guessed at."""
    for stamp in (f"$rlV={LOOP_VERSION + 1};", f"$rlV={LOOP_VERSION}0;"):
        assert _loop(f"pwsh -NoExit -Command {stamp} $rlStart=Get-Date") == RETIRED, stamp


def test_a_shells_own_variables_do_not_make_it_a_loop():
    assert _loop("pwsh -NoExit -Command $rlCount=1; claude") == HAND


def test_a_stamp_anywhere_but_first_is_not_read():
    """A captured argument or a directory name can spell it."""
    stamp = f"$rlV={LOOP_VERSION};"
    for spelled in (stamp, f"repo -Command {stamp} demo"):
        assert _loop("pwsh -NoExit -Command $rlV=99; Write-Host '[reloaded] "
                     f"{spelled}'") == RETIRED, spelled


def test_a_plain_interactive_shell_is_hand(monkeypatch):
    _stub(monkeypatch, HAND_CMDLINE)
    assert shell_of(999).loop == HAND


def test_an_unreadable_parent_is_treated_as_hand(monkeypatch):
    """The recoverable guess: a request nothing takes is followed by
    bringing the session back into its shell."""
    _stub(monkeypatch, raises=PermissionError("denied"))
    assert shell_of(999).loop == HAND


def test_a_vanished_process_has_no_shell(monkeypatch):
    _stub(monkeypatch, HAND_CMDLINE)
    assert shell_of(12345) is None


def test_a_shell_pid_handed_out_again_is_not_read(monkeypatch):
    """The table named the session's shell; the process at that pid now
    started later. Its command line says nothing about this session's tab."""
    _stub(monkeypatch, _argv(launcher_command(CWD, 0, 0)), started=60.0)
    assert shell_of(999) is None


def test_the_marks_are_the_launcher_s_variables_not_the_word_reloaded(monkeypatch):
    """A repo literally named `reloaded` puts that word in every launcher's
    Write-Host banner AND in a hand-launched shell's window title. Matching on
    it would classify by repo name."""
    _stub(monkeypatch, [r"C:\Program Files\PowerShell\7\pwsh.exe", "-WorkingDirectory",
                        r"C:\Users\kfaim\repos\reloaded"])
    assert shell_of(999).loop == HAND


@pytest.mark.parametrize("between", [False, True])
def test_a_session_runs_under_the_shell_that_started_it(fake_processes, between):
    """Itself, or through a program between them."""
    fake_processes.add(10, "pwsh.exe", argv=["pwsh"])
    fake_processes.add(11, "pwsh.exe", argv=["pwsh"])
    fake_processes.add(20, "node.exe", ppid=10)
    fake_processes.add(30, "codex.exe", ppid=20 if between else 10)

    assert runs_under(30, Shell(10, "pwsh.exe", 10.0, "pwsh"))
    assert not runs_under(30, Shell(11, "pwsh.exe", 11.0, "pwsh"))


def test_nor_under_another_shell_given_its_pid(fake_processes):
    fake_processes.add(10, "pwsh.exe", created=20.0, argv=["pwsh"])
    fake_processes.add(30, "claude.exe", ppid=10)

    assert not runs_under(30, Shell(10, "pwsh.exe", 1.0, "pwsh"))
