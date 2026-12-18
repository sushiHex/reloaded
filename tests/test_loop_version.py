"""Which loop a session's tab runs, from its shell's command line.

Tabs keep the loop they were launched with until something replaces them,
so Python talks to several generations at once: a hand-started shell, the
loop from 2026-10-01 until the version stamp (v1), the stamped one (v2), and
loops older than that, which are retired.
"""
from __future__ import annotations

import frozen_v1_loop
from fakes import install_processes
from reloaded.deploy import launcher_command, new_tab_args
from reloaded.discover import HAND, RETIRED, V1, V2, loop_version, version_of

CWD = r"C:\repos\retro"


def _argv(command: str) -> list:
    """The shell's argv as wt starts it: wt undoes its own `;` escaping."""
    return [a.replace("\\;", ";") for a in new_tab_args(CWD, command)[-4:]]


# Before 2026-10-01: the loop read only its directory's marker.
PRE_OCTOBER = [
    "pwsh", "-NoExit", "-Command",
    "$env:CLAUDE_CODE_CHILD_SESSION=$null; Write-Host '[reloaded] retro' "
    "-ForegroundColor DarkGray; $rlStart=Get-Date; $rlNext=$null; while ($true) "
    "{ claude --dangerously-skip-permissions --continue }",
]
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


def test_today_s_launcher_is_v2(monkeypatch):
    _stub(monkeypatch, _argv(launcher_command(CWD, 0, 0)))
    assert loop_version(999) == V2


def test_a_parked_or_staggered_launcher_is_v2_too():
    for command in (launcher_command(CWD, 8, 0, parked=True),
                    launcher_command(CWD, 0, 0, "codex", "codex resume --last")):
        assert version_of(" ".join(_argv(command))) == V2


def test_the_loop_tabs_ran_until_the_stamp_is_v1(monkeypatch):
    """Byte for byte what master generated before the stamp."""
    _stub(monkeypatch, _argv(frozen_v1_loop.launcher_command(CWD, 0, 0)))
    assert loop_version(999) == V1


def test_a_loop_from_before_october_is_retired(monkeypatch):
    _stub(monkeypatch, PRE_OCTOBER)
    assert loop_version(999) == RETIRED


def test_a_version_this_code_does_not_know_is_retired():
    """Written by a newer checkout, it may read requests differently: one
    this code cannot drive is refused, not guessed at."""
    assert version_of("pwsh -NoExit -Command $rlV=3; $rlStart=Get-Date") == RETIRED
    assert version_of("pwsh -NoExit -Command $rlV=20; $rlStart=Get-Date") == RETIRED


def test_a_stamp_anywhere_but_first_is_not_read():
    """A captured argument or a directory name can spell it."""
    for cwd in (r"C:\repos\$rlV=2; x", r"C:\repos\repo -Command $rlV=2; demo"):
        line = " ".join(_argv(frozen_v1_loop.launcher_command(cwd, 0, 0)))
        assert "$rlV=2;" in line
        assert version_of(line) == V1, cwd


def test_a_plain_interactive_shell_is_hand(monkeypatch):
    _stub(monkeypatch, HAND_CMDLINE)
    assert loop_version(999) == HAND


def test_an_unreadable_parent_is_treated_as_hand(monkeypatch):
    """The recoverable guess: a request nothing takes is followed by
    bringing the session back into its shell."""
    _stub(monkeypatch, raises=PermissionError("denied"))
    assert loop_version(999) == HAND


def test_a_vanished_process_is_treated_as_hand(monkeypatch):
    _stub(monkeypatch, HAND_CMDLINE)
    assert loop_version(12345) == HAND


def test_a_shell_pid_handed_out_again_is_hand(monkeypatch):
    """The table named the session's shell; the process at that pid now
    started later. Its command line says nothing about this session's tab."""
    _stub(monkeypatch, _argv(launcher_command(CWD, 0, 0)), started=60.0)
    assert loop_version(999) == HAND


def test_the_marks_are_the_launcher_s_variables_not_the_word_reloaded(monkeypatch):
    """A repo literally named `reloaded` puts that word in every launcher's
    Write-Host banner AND in a hand-launched shell's window title. Matching on
    it would classify by repo name."""
    _stub(monkeypatch, [r"C:\Program Files\PowerShell\7\pwsh.exe", "-WorkingDirectory",
                        r"C:\Users\kfaim\repos\reloaded"])
    assert loop_version(999) == HAND
