"""Telling a hand-launched session from a reloaded-launched one.

They need opposite handling on restart. A reloaded tab's shell runs the
launcher, so /exit either relaunches in place (new tabs) or closes the tab
(older ones). A hand-launched tab's shell is a plain interactive prompt: /exit
leaves it sitting there with no session and nothing to close it, so the
launcher has to be put into that shell instead.

The two are distinguishable from the parent shell's own command line - the
launcher is right there in it.
"""
from __future__ import annotations

import reloaded.discover as discover_mod
import reloaded.win32 as win32_mod
from reloaded.discover import HAND, RELOADED, launcher_kind
from reloaded.win32 import Proc

RELOADED_CMDLINE = [
    "pwsh", "-NoExit", "-Command",
    "$env:CLAUDE_CODE_CHILD_SESSION=$null; $env:CLAUDE_CODE_RESUME_TOKEN_THRESHOLD"
    "='999999999'; Write-Host '[reloaded] retro' -ForegroundColor DarkGray; "
    "$rlStart=Get-Date; claude --dangerously-skip-permissions --continue; "
    "if (((Get-Date)-$rlStart).TotalSeconds -gt 10) { exit }",
]
HAND_CMDLINE = [r"C:\Program Files\PowerShell\7\pwsh.exe"]


class _Proc:
    def __init__(self, cmdline=None, raises=None, created=1.0):
        self._cmdline = cmdline or []
        self._raises = raises
        self._created = created

    def create_time(self):
        return self._created

    def cmdline(self):
        if self._raises:
            raise self._raises
        return list(self._cmdline)


def _stub(monkeypatch, parent):
    """Session 999 under shell 1, which psutil reads as `parent`."""
    class _Fake:
        @staticmethod
        def Process(pid):
            if pid != 1:
                raise LookupError(pid)
            return parent

    monkeypatch.setattr(discover_mod, "_ps", lambda: _Fake)
    monkeypatch.setattr(win32_mod, "process_table", lambda: {
        999: Proc(1, "claude.exe", 2.0), 1: Proc(0, "pwsh.exe", 1.0)})


def test_a_shell_running_the_launcher_is_reloaded_launched(monkeypatch):
    _stub(monkeypatch, _Proc(cmdline=RELOADED_CMDLINE))
    assert launcher_kind(999) == RELOADED


def test_a_plain_interactive_shell_is_hand_launched(monkeypatch):
    _stub(monkeypatch, _Proc(cmdline=HAND_CMDLINE))
    assert launcher_kind(999) == HAND


def test_an_unreadable_parent_is_treated_as_hand_launched(monkeypatch):
    """The safe default. Assuming `reloaded` means restart waits for a
    relaunch that no loop will ever perform, then declares failure. Assuming
    `hand` means it types the launcher into a shell - which a reloaded tab,
    having closed itself, will not be around to receive."""
    _stub(monkeypatch, _Proc(raises=PermissionError("denied")))
    assert launcher_kind(999) == HAND


def test_a_vanished_process_is_treated_as_hand_launched(monkeypatch):
    _stub(monkeypatch, _Proc(cmdline=HAND_CMDLINE))
    assert launcher_kind(12345) == HAND


def test_a_shell_pid_handed_out_again_is_hand_launched(monkeypatch):
    """The table named the session's shell; the process at that pid now
    started later. Its command line says nothing about this session's tab."""
    _stub(monkeypatch, _Proc(cmdline=RELOADED_CMDLINE, created=60.0))
    assert launcher_kind(999) == HAND


def test_the_marker_is_the_launcher_variable_not_the_word_reloaded(monkeypatch):
    """A repo literally named `reloaded` puts that word in every launcher's
    Write-Host banner AND in a hand-launched shell's window title. Matching on
    it would classify by repo name."""
    _stub(monkeypatch, _Proc(
        cmdline=[r"C:\Program Files\PowerShell\7\pwsh.exe", "-WorkingDirectory",
                 r"C:\Users\kfaim\repos\reloaded"],
    ))
    assert launcher_kind(999) == HAND
