"""Reading back the command line a live session is running.

Capture stores it on the tab so a session comes back with the flags it was
actually running, rather than with whatever this package would have chosen.

The string does not stay data. deploy.launcher_command splices it into a
PowerShell command, which is then typed into a terminal - so how it is quoted
is a correctness question, not a formatting one.
"""
from __future__ import annotations

import pytest

import reloaded.discover as discover_mod

DENIED = PermissionError("denied")


@pytest.mark.parametrize("argv, command", [
    # Reduced to its bare name: a captured absolute path would pin the saved
    # layout to one install location.
    ([r"C:\Program Files\x\claude.exe", "--continue"], "claude --continue"),
    # A plain flag is left unquoted. Quoting every argument would be safe and
    # unreadable, and a saved layout is something the user reads.
    ([r"C:\x\codex.exe", "resume", "--last", "--dangerously-bypass-approvals-and-sandbox"],
     "codex resume --last --dangerously-bypass-approvals-and-sandbox"),
    ([r"C:\x\codex.exe", "--profile", "my profile"], "codex --profile 'my profile'"),
    # Unquoted, `;` ends the invocation and whatever follows runs as its own
    # PowerShell statement, inside the tab, at launch.
    ([r"C:\x\codex.exe", "--flag", "a; Remove-Item x"], "codex --flag 'a; Remove-Item x'"),
    # Single quotes: PowerShell expands `$` inside double ones, and would have
    # run it at launch.
    ([r"C:\x\codex.exe", "--p", "$(Get-Date)"], "codex --p '$(Get-Date)'"),
    # A backslash escape does nothing inside single quotes. Doubling does.
    ([r"C:\x\codex.exe", "--p", "it's here"], "codex --p 'it''s here'"),
    # argv[0] is the command itself, so it cannot be quoted out of harm's way:
    # PowerShell would print the name instead of running it.
    ([r"C:\x\co dex;evil.exe", "--last"], ""),
    ([], ""),
])
def test_the_running_command_is_read_back(fake_processes, argv, command):
    fake_processes.add(7, "", argv=argv)

    assert discover_mod.session_command(7, 7.0) == command


@pytest.mark.parametrize("there", [True, False])
def test_an_unreadable_process_yields_no_command(fake_processes, there):
    """Falls back to the kind's default rather than failing the capture. A
    capture that dropped a tab over one unreadable cmdline would be worse than
    one that relaunches it with default flags."""
    if there:
        fake_processes.add(7, fail={"cmdline": DENIED})

    assert discover_mod.session_command(7, 7.0) == ""


def test_a_pid_that_is_another_process_by_now_yields_no_command(fake_processes):
    """Windows hands pids out again. Beside this session's kind, another
    process's command line would interrupt one CLI and relaunch the other, or
    type `svchost -k netsvcs` into a terminal."""
    fake_processes.add(7, "claude.exe", created=50.0, argv=["claude.exe", "--continue"])

    assert discover_mod.session_command(7, 7.0) == ""
    assert discover_mod.session_command(7, 50.0) == "claude --continue"


def test_nor_does_one_handed_out_again_while_it_was_being_read(fake_processes):
    first = fake_processes.add(7, "claude.exe", argv=["claude.exe", "--continue"])

    def reused():
        fake_processes.add(7, "svchost.exe", created=50.0)
        return ["svchost.exe", "-k", "netsvcs"]

    first.cmdline = reused

    assert discover_mod.session_command(7, 7.0) == ""
