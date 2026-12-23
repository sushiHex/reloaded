"""`restart --self`: what `/relaunch` runs.

The command itself only finds the session it is running inside and hands it to
`relaunch`, which has its own tests. What is tested here is the part in front of
that: the refusals, and the walk up the process tree that finds the session.
"""
from __future__ import annotations

import os

import pytest

from conftest import cli_args
import reloaded.__main__ as main_mod
import reloaded.discover as discover_mod
import reloaded.win32 as win32_mod

CWD = r"C:\repos\app"


@pytest.fixture
def session(monkeypatch):
    """A Claude session above this process, and a record of what relaunch was
    asked to do."""
    handed = []
    monkeypatch.setattr(discover_mod, "owning_session",
                        lambda: (111, CWD, "claude"))
    monkeypatch.setattr(
        main_mod.relaunch_mod, "relaunch",
        lambda pid, cwd, kind, dry_run=False: handed.append(
            (pid, cwd, kind, dry_run)) or 0)
    return handed


def test_it_hands_the_session_it_is_inside_to_relaunch(session):
    assert main_mod.cmd_restart(cli_args(self_=True)) == 0
    assert session == [(111, CWD, "claude", False)]


def test_the_dry_run_is_passed_through(session):
    main_mod.cmd_restart(cli_args(self_=True, dry_run=True))

    assert session[0][3] is True


def test_outside_a_session_it_refuses_and_says_what_to_run(capsys, monkeypatch):
    monkeypatch.setattr(discover_mod, "owning_session", lambda: None)

    assert main_mod.cmd_restart(cli_args(self_=True)) == 1
    assert "restart <repo>" in capsys.readouterr().out


def test_a_session_whose_directory_cannot_be_read_is_refused(monkeypatch, capsys):
    """The marker is addressed by a hash of the cwd. Without one there is no
    marker, and guessing at the directory would arm someone else's."""
    monkeypatch.setattr(discover_mod, "owning_session", lambda: (111, "", "claude"))
    monkeypatch.setattr(main_mod.relaunch_mod, "relaunch",
                        lambda *a, **k: pytest.fail("relaunched without a cwd"))

    assert main_mod.cmd_restart(cli_args(self_=True)) == 1


def test_naming_a_repo_alongside_self_is_refused(session, capsys):
    """`--self` is checked first, so naming both would restart the calling
    session and ignore what was named - a different restart than the one asked
    for, reported as success."""
    assert main_mod.cmd_restart(cli_args(self_=True, repos=["other-repo"])) == 1
    assert session == []
    assert "cannot also take a repo name" in capsys.readouterr().out


def test_there_is_nothing_else_to_type(capsys):
    """`/relaunch` is one command with no options. The flags the old design
    needed - `--arm-only`, `--cancel`, `--after` - are gone, and asking for one
    is an error rather than a silent no-op."""
    for gone in ("--arm-only", "--cancel", "--after"):
        with pytest.raises(SystemExit):
            main_mod.build_parser().parse_args(["restart", "--self", gone])


# ── finding the session you are inside ───────────────────────────────────


@pytest.fixture
def under(fake_processes):
    """Put this process below `line`, outermost first: images, or (image,
    options) for `fake_processes.add`. They take pids 1, 2, ..."""
    def put(*line):
        for pid, entry in enumerate(line, 1):
            image, kw = entry if isinstance(entry, tuple) else (entry, {})
            fake_processes.add(pid, image, ppid=pid - 1, **{"cwd": CWD, **kw})
        fake_processes.add(os.getpid(), "python.exe", ppid=len(line))
        return fake_processes
    return put


DAEMON = ("codex.exe", {"argv": ["codex.exe", "app-server", "--listen", "unix://"]})


@pytest.mark.parametrize("line, found", [
    # Walking up, not matching directories. A shell a session spawns can be
    # anywhere, and the parent chain is the only thing that says "I am inside
    # this one".
    (["WindowsTerminal.exe", "claude.exe", "pwsh.exe"], (2, CWD, "claude")),
    (["codex.exe", "pwsh.exe"], (1, CWD, "codex")),
    (["CLAUDE.EXE", "pwsh.exe"], (1, CWD, "claude")),
    # `--no-daemon`: its tool calls are its own children again (measured).
    ([("codex.exe", {"argv": ["codex.exe", "--no-daemon"]}), "pwsh.exe"], (1, CWD, "codex")),
    # Losing the cwd is not losing the session: "not inside a session" would
    # be a confidently wrong answer.
    ([("claude.exe", {"cwd": None}), "pwsh.exe"], (1, "", "claude")),
    # Run from an ordinary terminal. Picking the nearest live session would
    # not be the truthful answer.
    (["explorer.exe", "pwsh.exe"], None),
    # An agent that cannot be read ends the walk. Its command line might be a
    # server's, and past it --self would end the Claude session outside.
    (["claude.exe", "pwsh.exe",
      ("codex.exe", {"fail": {"cmdline": PermissionError("denied")}}), "pwsh.exe"], None),
])
def test_the_session_above_this_process_is_found(under, line, found):
    under(*line)

    assert discover_mod.owning_session() == found


def test_a_shared_server_is_nobodys_session(under, monkeypatch, capsys):
    """Codex 0.162.1 runs every attached tab's tool calls in its shared
    daemon (measured): the chain is pwsh <- daemon, with no parent above it."""
    under(DAEMON, "pwsh.exe")
    monkeypatch.setattr(main_mod.relaunch_mod, "relaunch",
                        lambda *a, **k: pytest.fail("relaunched the shared server"))

    assert discover_mod.owning_session() is None
    assert main_mod.cmd_restart(cli_args(self_=True)) == 1
    assert "shared background server" in capsys.readouterr().out


def test_a_pid_loop_ends_the_walk(fake_processes):
    fake_processes.add(1, "pwsh.exe", ppid=1)
    fake_processes.add(os.getpid(), "python.exe", ppid=1)

    assert discover_mod.owning_session() is None


def test_an_agent_whose_pid_was_handed_out_again_ends_the_walk(under):
    """The table named a Claude session there; psutil now reads a process
    that started later. Walking past it could reach an outer session."""
    under("claude.exe", "claude.exe", "pwsh.exe").procs[2].create_time = lambda: 60.0

    assert discover_mod.owning_session() is None


def test_the_line_is_read_from_one_process_table(under, monkeypatch):
    """psutil's parent() snapshots every process on the machine, once per
    hop; the walk reads one table and asks psutil only about the agent."""
    reads, table = [], under("claude.exe", "pwsh.exe").table()
    monkeypatch.setattr(win32_mod, "process_table", lambda: reads.append(1) or table)

    assert discover_mod.owning_session() == (1, CWD, "claude")
    assert reads == [1]


def test_a_process_table_that_cannot_be_read_ends_the_walk(under, monkeypatch):
    under("claude.exe", "pwsh.exe")

    def _unreadable():
        raise OSError("NtQuerySystemInformation failed")

    monkeypatch.setattr(win32_mod, "process_table", _unreadable)

    assert discover_mod.owning_session() is None
