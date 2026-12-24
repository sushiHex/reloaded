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

    assert discover_mod.session_command(7) == command


@pytest.mark.parametrize("there", [True, False])
def test_an_unreadable_process_yields_no_command(fake_processes, there):
    """Falls back to the kind's default rather than failing the capture. A
    capture that dropped a tab over one unreadable cmdline would be worse than
    one that relaunches it with default flags."""
    if there:
        fake_processes.add(7, fail={"cmdline": DENIED})

    assert discover_mod.session_command(7) == ""


# ── session_launch: the kind and the command, from one process ───────────


@pytest.mark.parametrize("image, argv, launch", [
    ("codex.exe", [r"C:\x\codex.exe", "resume"], ("codex", "codex resume")),
    ("claude.exe", [r"C:\x\claude.exe", "--continue"], ("claude", "claude --continue")),
    ("CODEX.EXE", [r"C:\x\codex.exe"], ("codex", "codex")),
    # The image name does not read: a command line that starts with `claude`
    # is evidence about which agent it is, in whatever case the launcher used.
    (DENIED, [r"C:\x\claude.exe", "--continue"], ("claude", "claude --continue")),
    (DENIED, [r"C:\x\CODEX.EXE", "resume"], ("codex", "CODEX resume")),
    # The other way round, and the common one on Windows. The kind is worth
    # keeping.
    ("codex.exe", DENIED, ("codex", "")),
    ("codex.exe", [], ("codex", "")),
    # A pid now belonging to something else. The command alone would be the
    # dangerous half: the caller's only guard against a stale one is that it
    # comes back empty, so `svchost -k netsvcs` would have gone straight into
    # the relaunch script.
    ("svchost.exe", [r"C:\Windows\svchost.exe", "-k", "netsvcs"], ("", "")),
    ("wrapper.exe", [r"C:\x\wrapper.exe"], ("", "")),
    (DENIED, [r"C:\tools\node.exe", "cli.js"], ("", "")),
    ("co dex;evil.exe", [r"C:\x\co dex;evil.exe"], ("", "")),
    (DENIED, DENIED, ("", "")),
    (None, None, ("", "")),
])
def test_a_command_never_arrives_without_a_kind(fake_processes, image, argv, launch):
    """A caller that gets a command without a kind fills the kind in from
    somewhere else - a cwd-keyed sweep, or a saved layout - and can end up
    pairing one process's command line with another's identity. Teardown
    chooses quit keystrokes from the kind while launcher_command chooses the
    invocation from the command, so that pair interrupts one CLI and relaunches
    the other."""
    if image is not None:
        fail = {what: value for what, value in (("name", image), ("cmdline", argv))
                if value is DENIED}
        fake_processes.add(7, "" if image is DENIED else image,
                           argv=[] if argv is DENIED else argv, fail=fail)

    assert discover_mod.session_launch(7) == launch
