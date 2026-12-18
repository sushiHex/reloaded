"""`/relaunch`: end the session by pid and let its tab bring it back.

The design this replaced asked the session to quit, by stealing keyboard focus
and typing `/exit` into it from a detached helper. Both halves failed for real:
Windows refused the focus the moment the user looked at another window, and a
busy session - one running an auto-compaction - swallowed the keystroke.

Nothing here types into a session. The session is ended, exactly, and its tab
brings it back: a looping tab from the restart marker, a plain shell from a
command written into its console's input buffer once the session is gone.
"""
from __future__ import annotations

import os
import types

import pytest

import reloaded.agents as agents_mod
import reloaded.discover as discover_mod
import reloaded.relaunch as relaunch_mod

CWD = r"C:\repos\app"
# A loop from before shells had markers of their own, reading commands
# from its directory's.
LOOP = ["pwsh", "-NoExit", "-Command",
        "$rlNext=$null; while ($true) { $rlStart=Get-Date; claude }"]
HAND_SHELL = [r"C:\Program Files\PowerShell\7\pwsh.exe"]


class _Proc:
    def __init__(self, pid, name="claude.exe", parent=None, cmdline=(),
                 children=(), created=100.0):
        self.pid = pid
        self._name = name
        self._parent = parent
        self._cmdline = list(cmdline)
        self._children = list(children)
        self._created = created
        self.ended = False

    def parent(self):
        return self._parent

    def name(self):
        return self._name

    def cmdline(self):
        return list(self._cmdline)

    def children(self, recursive=False):
        return list(self._children)

    def create_time(self):
        return self._created

    def terminate(self):
        self.ended = True


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """A Claude session in a PowerShell tab, with this process running inside
    it the way a `!` step does: session -> bash -> us."""
    shell = _Proc(10, "pwsh.exe", cmdline=LOOP)
    session = _Proc(20, "claude.exe", parent=shell,
                    cmdline=["claude", "--dangerously-skip-permissions",
                             "--continue"])
    bash = _Proc(30, "bash.exe", parent=session)
    me = _Proc(os.getpid(), "python.exe", parent=bash)
    mcp = _Proc(40, "node.exe", parent=session)
    helper = _Proc(50, "python.exe", parent=me)
    # From a venv, python.exe is a redirector: the helper's real work runs in
    # its child, whose pid nobody was handed.
    helper_child = _Proc(60, "python.exe", parent=helper)
    mcp_child = _Proc(70, "python.exe", parent=mcp)
    session._children = [bash, me, mcp, helper, helper_child, mcp_child]
    table = {p.pid: p for p in (shell, session, bash, me, mcp, helper,
                                helper_child, mcp_child)}

    def _process(pid):
        if pid not in table:
            raise LookupError(pid)
        return table[pid]

    monkeypatch.setattr(discover_mod, "_ps",
                        lambda: types.SimpleNamespace(Process=_process))
    # The same machine as the kernel's process list, read when asked, so a
    # test that rewires a parent first is seen as it leaves it.
    monkeypatch.setattr(relaunch_mod.win32_mod, "process_table", lambda: {
        p.pid: relaunch_mod.win32_mod.Proc(p._parent.pid if p._parent else 0,
                                           p._name, p._created)
        for p in table.values()})
    marker = tmp_path / "m.marker"
    monkeypatch.setattr(relaunch_mod, "restart_marker", lambda cwd: marker)
    own_marker = tmp_path / "shell.marker"
    monkeypatch.setattr(relaunch_mod, "shell_marker", lambda pid: own_marker)
    spawned, stale = [], []
    monkeypatch.setattr(
        relaunch_mod, "_spawn_helper",
        lambda s, sh, kind, command, m, st=False: (spawned.append(command),
                                                   stale.append(st)))
    waited = []
    monkeypatch.setattr(relaunch_mod, "_wait_until_gone",
                        lambda pid, created, seconds: waited.append(pid) or True)
    monkeypatch.delenv("CLAUDE_PID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    return types.SimpleNamespace(shell=shell, session=session, bash=bash, me=me,
                                 mcp=mcp, mcp_child=mcp_child, helper=helper,
                                 helper_child=helper_child, marker=marker, own_marker=own_marker,
                                 spawned=spawned, stale=stale, waited=waited)


def _run(desk, **kw):
    return relaunch_mod.relaunch(desk.session.pid, CWD, "claude",
                                 say=lambda *_: None, **kw)


# ── the hand-off ─────────────────────────────────────────────────────────


def test_it_arms_the_marker_and_hands_off_without_ending_anything(desk):
    """The session quits on the helper's `/exit`, and shuts its MCP servers
    and transcript down itself; ending it by pid is only the fallback."""
    assert _run(desk) == 0
    # The command itself: a loop runs it in place of the one its tab was
    # launched with, so a looping tab comes back to this conversation too.
    assert desk.marker.read_text(encoding="utf-8") == desk.spawned[0]
    assert desk.spawned, "no helper was started"
    assert not desk.session.ended


def test_a_loop_that_reads_its_own_marker_is_addressed_by_it(desk):
    """The directory's marker is shared by every tab in it: in one holding a
    Claude and a Codex tab, the other exiting first took this session's
    resume command. A loop with a marker of its own gets the request there."""
    desk.shell._cmdline = ["pwsh", "-Command",
                           "$rlNext=$null; $rlOwn='x' + $PID; $rlStart=Get-Date"]

    _run(desk)

    assert desk.own_marker.read_text(encoding="utf-8") == desk.spawned[0]
    assert not desk.marker.exists()


def test_a_loop_older_than_that_still_gets_the_directory_marker(desk):
    """It watches nothing else."""
    desk.shell._cmdline = ["pwsh", "-Command", "$rlStart=Get-Date; while ($true) { claude }"]

    _run(desk)

    assert desk.marker.exists() and not desk.own_marker.exists()


OLD_LOOP = ["pwsh", "-NoExit", "-Command", "$rlStart=Get-Date; while ($true) { claude }"]


def test_an_old_loop_that_would_replay_the_picker_is_stopped(desk, monkeypatch):
    """Measured: constructicon's tab, launched before markers carried a
    command, replayed its bare `--resume` and came back at the picker."""
    desk.shell._cmdline = OLD_LOOP
    desk.session._cmdline = ["claude", "--dangerously-skip-permissions", "--resume"]
    monkeypatch.setenv("CLAUDE_PID", str(desk.session.pid))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc-123")

    _run(desk)

    assert desk.stale == [True]


def test_an_old_loop_already_naming_this_conversation_is_left_to_replay(
        desk, monkeypatch):
    """Its replay is the exact command, so the tab keeps its loop."""
    desk.shell._cmdline = OLD_LOOP
    desk.session._cmdline = ["claude", "--dangerously-skip-permissions",
                             "--resume", "abc-123"]
    monkeypatch.setenv("CLAUDE_PID", str(desk.session.pid))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc-123")

    _run(desk)

    assert desk.stale == [False]


@pytest.mark.parametrize("launched", [
    ["claude", "--dangerously-skip-permissions"],
    ["claude", "--dangerously-skip-permissions", "-r"],
])
def test_an_old_loop_that_would_replay_no_conversation_is_stopped(desk, launched):
    """An empty conversation is no restart either - and without the
    session's id, nothing better than a picker is known to be coming."""
    desk.shell._cmdline = OLD_LOOP
    desk.session._cmdline = launched

    _run(desk)

    assert desk.stale == [True]


@pytest.mark.parametrize("launched,stale", [
    # Found by review: `resuming` leaves a Codex command alone, so a plain
    # `codex` replay - an empty thread - was never judged stale.
    (["codex", "--no-daemon"], True),
    (["codex", "resume", "--last"], False),
])
def test_an_old_codex_loop_is_judged_by_whether_it_resumes(desk, launched, stale):
    desk.shell._cmdline = OLD_LOOP
    desk.session._cmdline = launched

    relaunch_mod.relaunch(desk.session.pid, CWD, "codex", say=lambda *_: None)

    assert desk.stale == [stale]


def test_an_old_loop_replaying_a_conversation_is_not_killed_loading_it(desk, monkeypatch):
    """`--continue` brings back the directory's latest, which is this one
    unless a sibling wrote since. Ended on startup, it would be killed while
    reading its transcript - and that was never shown to be safe."""
    desk.shell._cmdline = OLD_LOOP
    monkeypatch.setenv("CLAUDE_PID", str(desk.session.pid))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc-123")

    _run(desk)

    assert desk.session.cmdline()[-1] == "--continue"
    assert desk.stale == [False]


def test_a_loop_that_reads_commands_is_never_stopped(desk, monkeypatch):
    """It runs the marker's command itself, however it was launched."""
    desk.shell._cmdline = ["pwsh", "-Command",
                           "$rlStart=Get-Date; $rlNext=$null; $rlOwn='x' + $PID"]
    desk.session._cmdline = ["claude", "--dangerously-skip-permissions", "--resume"]
    monkeypatch.setenv("CLAUDE_PID", str(desk.session.pid))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc-123")

    _run(desk)

    assert desk.stale == [False]


def test_a_loop_that_reads_commands_but_not_its_own_marker_is_never_stopped(
        desk, monkeypatch):
    """Found by review: loops from 6f94eb7 until shells had markers of their
    own read the command from the directory's marker. Judged by `$rlOwn=`
    alone, one launched with a bare `--resume` was stopped after it had
    already started the exact conversation, which then started twice."""
    desk.shell._cmdline = ["pwsh", "-Command", "$rlStart=Get-Date; $rlNext=$null; "
                           "while ($true) { claude --resume }"]
    desk.session._cmdline = ["claude", "--dangerously-skip-permissions", "--resume"]
    monkeypatch.setenv("CLAUDE_PID", str(desk.session.pid))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc-123")

    _run(desk)

    assert desk.stale == [False]
    assert desk.marker.exists() and not desk.own_marker.exists()


def test_the_shells_command_line_is_read_once(desk):
    """What launched the tab and which marker its loop reads are one fact,
    read from one line."""
    reads = []
    line = desk.shell.cmdline
    desk.shell.cmdline = lambda: reads.append(1) or line()

    _run(desk)

    assert reads == [1]


def test_a_shell_whose_pid_was_handed_out_again_is_not_read(desk):
    """The table named the session's shell; the process at that pid now
    started later and is something else, whose command line would decide
    how the tab is brought back."""
    desk.shell.create_time = lambda: 160.0  # the table still says 100

    assert relaunch_mod.relaunch(desk.session.pid, CWD, "claude",
                                 say=lambda *_: None) == 1
    assert not desk.spawned


def test_a_loop_that_cannot_be_read_is_not_judged_stale(desk):
    """Stopping a replay that was the right command costs the session. It
    reads as started by hand, as discover.launcher_kind reads it."""
    def unreadable():
        raise PermissionError
    desk.shell.cmdline = unreadable
    desk.session._cmdline = ["claude", "--dangerously-skip-permissions"]

    _run(desk)

    assert desk.stale == [False]


def test_a_plain_tab_has_no_loop_to_stop(desk, monkeypatch):
    desk.shell._cmdline = HAND_SHELL

    _run(desk)

    assert desk.stale == [False]


def test_a_plain_tab_is_addressed_by_its_shell(desk, monkeypatch):
    """Nothing but the helper reads it, so no sibling can take it."""
    desk.shell._cmdline = HAND_SHELL

    _run(desk)

    assert desk.own_marker.exists() and not desk.marker.exists()


def test_without_its_session_id_the_command_still_resumes(desk):
    """Plain `claude` came back as an empty conversation."""
    desk.session._cmdline = ["claude", "--dangerously-skip-permissions"]

    _run(desk)

    assert desk.spawned == ["claude --dangerously-skip-permissions --continue"]


def test_it_waits_for_its_session_to_quit(desk):
    """Returned at once, the session would ask the model about the command's
    output - over a large conversation, the expensive part - and be cut off
    by `/exit` partway. Waiting, it quits before asking anything."""
    _run(desk)

    assert desk.waited == [desk.session.pid]


def test_a_session_still_here_after_the_wait_is_told_where_to_look(desk, monkeypatch):
    """Only a session that did not quit reads the output - in its model
    turn. Saying it is restarting and no more would be the whole story."""
    monkeypatch.setattr(relaunch_mod, "_wait_until_gone",
                        lambda pid, created, seconds: False)
    said = []

    assert relaunch_mod.relaunch(desk.session.pid, CWD, "claude",
                                 say=said.append) == 0
    assert any("has not quit" in s and "reloaded.log" in s for s in said)


def test_a_plain_powershell_tab_is_not_refused(desk, monkeypatch):
    """What the old design refused, for the sake of not upgrading the tab.
    Nothing is upgraded now: the helper writes the resume command into the
    plain shell and it stays a plain shell."""
    desk.shell._cmdline = HAND_SHELL

    assert _run(desk) == 0


def test_a_plain_tab_under_something_else_is_refused_first(desk, monkeypatch):
    """The resume command is quoted for PowerShell, so a session under any
    other parent would be ended into a prompt that cannot run it back."""
    desk.shell._cmdline = HAND_SHELL
    desk.shell._name = "cmd.exe"

    assert _run(desk) == 1
    assert not desk.session.ended
    assert not desk.marker.exists()


def test_a_looping_tab_is_fine_under_any_parent(desk):
    desk.shell._name = "cmd.exe"

    assert _run(desk) == 0


def test_an_earlier_failure_here_is_said_before_restarting(desk):
    """Issue #36: the next `/relaunch` in the directory is where a helper's
    failure, logged after its session was gone, reaches anyone."""
    import datetime

    import reloaded.paths as paths_mod

    at = datetime.datetime(2026, 10, 13, 9, 30, 5)
    paths_mod.relaunch_attempt(CWD, at.timestamp()).write_text(
        "failed\ncould not write to shell pid 10\n", encoding="utf-8")
    said = []

    relaunch_mod.relaunch(desk.session.pid, CWD, "claude", say=said.append)

    assert said[0] == ("[relaunch] The /relaunch here at 2026-10-13 09:30:05 "
                       "did not bring its session back: could not write to "
                       "shell pid 10")
    assert desk.spawned, "history is no reason not to restart"


def test_the_dry_run_changes_nothing(desk):
    assert _run(desk, dry_run=True) == 0
    assert not desk.marker.exists()
    assert not desk.spawned
    assert not desk.session.ended


def test_a_helper_that_cannot_start_ends_nothing(desk, monkeypatch):
    """Nothing is lost if nothing is ended. The marker goes too: left, it
    would fire on the user's next deliberate quit."""
    def _boom(*a):
        raise OSError("no")

    monkeypatch.setattr(relaunch_mod, "_spawn_helper", _boom)

    assert _run(desk) == 1
    assert not desk.session.ended
    assert not desk.marker.exists()


def test_a_marker_that_will_not_go_is_reported_not_raised(desk, monkeypatch):
    """Still armed, it would relaunch the session on a quit the user meant.
    That is theirs to know, and the reason nothing was ended still is."""
    def _boom(*a):
        raise OSError("no")

    def _locked(self, missing_ok=False):
        raise PermissionError("in use")

    said = []
    monkeypatch.setattr(relaunch_mod, "_spawn_helper", _boom)
    monkeypatch.setattr(type(desk.marker), "unlink", _locked)

    assert relaunch_mod.relaunch(desk.session.pid, CWD, "claude",
                                 say=said.append) == 1
    assert any("Nothing was changed" in s for s in said)
    assert any("would relaunch the session" in s for s in said)


# ── starting the helper ──────────────────────────────────────────────────


class _Started:
    def __init__(self, argv, returncode=0):
        self.argv = argv
        self.returncode = returncode

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture
def popen(monkeypatch, tmp_path):
    calls = []

    def _popen(argv, creationflags=0, **kw):
        calls.append((argv, creationflags))
        return _Started(argv)

    monkeypatch.setattr(relaunch_mod.subprocess, "Popen", _popen)
    monkeypatch.setattr(relaunch_mod, "log_path", lambda: tmp_path / "log")
    return calls


def _spawn(tmp_path):
    relaunch_mod._spawn_helper(_Proc(20), _Proc(10), "claude", "claude",
                               tmp_path / "m")


def test_the_helper_is_started_through_an_intermediate(popen, tmp_path):
    """Claude Code ends its running command's process tree when it quits, and
    this command is still running then. A helper started from it directly
    died with the session; one whose parent has already exited is nobody's
    descendant."""
    _spawn(tmp_path)

    ((argv, _flags),) = popen
    assert argv[3] == relaunch_mod._INTERMEDIATE
    assert "bring_back(*(20," in argv[-1], "the helper's command line is built here"


def test_an_intermediate_that_fails_starts_nothing(popen, monkeypatch, tmp_path):
    monkeypatch.setattr(relaunch_mod.subprocess, "Popen",
                        lambda argv, **kw: _Started(argv, returncode=1))

    with pytest.raises(OSError):
        _spawn(tmp_path)


def test_a_slow_intermediate_is_stopped(monkeypatch, tmp_path):
    """Left running, it could still start a helper after `relaunch` has
    reported that nothing changed."""
    class _Slow(_Started):
        killed = waited_after_kill = False

        def wait(self, timeout=None):
            if _Slow.killed:
                _Slow.waited_after_kill = True
                return 1
            raise relaunch_mod.subprocess.TimeoutExpired("python", timeout)

        def kill(self):
            _Slow.killed = True

    monkeypatch.setattr(relaunch_mod.subprocess, "Popen",
                        lambda argv, **kw: _Slow(argv))
    monkeypatch.setattr(relaunch_mod, "log_path", lambda: tmp_path / "log")

    with pytest.raises(OSError):
        _spawn(tmp_path)
    assert _Slow.killed
    assert _Slow.waited_after_kill, "reported failed while it could still run"


def test_a_helper_is_never_started_without_breakaway(monkeypatch, tmp_path):
    """Windows refuses breakaway only to a process in a job that forbids it -
    exactly where a helper started without it could die with the session and
    strand the tab. So there is no fallback: the refusal changes nothing."""
    calls = []

    def _popen(argv, creationflags=0, **kw):
        calls.append(creationflags)
        raise OSError("breakaway refused")

    monkeypatch.setattr(relaunch_mod.subprocess, "Popen", _popen)
    monkeypatch.setattr(relaunch_mod, "log_path", lambda: tmp_path / "log")

    with pytest.raises(OSError):
        _spawn(tmp_path)
    assert len(calls) == 1 and calls[0] & 0x01000000


def test_the_helper_opens_no_window(popen, tmp_path):
    """Detached, a venv redirector's child was given a console of its own,
    which Windows Terminal showed as a blank window on every `/relaunch`. A
    windowless console is inherited instead; the two flags are exclusive."""
    _spawn(tmp_path)

    argv, flags = popen[0]
    assert flags & 0x08000000, "CREATE_NO_WINDOW"
    assert not flags & 0x00000008, "DETACHED_PROCESS"
    assert argv[5] == str(flags), "the helper is started the way its intermediate is"


# ── the fallback: ending it by pid ───────────────────────────────────────


def test_its_children_are_ended_too(desk):
    """Ended by pid, a session does not get to shut its MCP servers down the
    way `/exit` would. Left alone they would outlive it."""
    relaunch_mod._end(desk.session, 100.0)

    assert desk.session.ended
    assert desk.mcp.ended
    assert desk.mcp_child.ended


def test_this_process_and_what_hangs_off_it_are_spared(desk):
    """From a pipx venv a spawned pid is a redirector, and the interpreter
    doing the work is its child. Spared by pid alone, that child was once
    ended with the session on every run, silently."""
    relaunch_mod._end(desk.session, 100.0)

    assert not desk.me.ended
    assert not desk.bash.ended
    assert not desk.helper.ended
    assert not desk.helper_child.ended


def test_its_descendants_come_from_the_process_table(desk):
    """psutil's children() is a second snapshot of the machine; the table
    already read holds the same lines."""
    def _asked(recursive=False):
        raise AssertionError("asked psutil for the children")

    desk.session.children = _asked

    relaunch_mod._end(desk.session, 100.0)

    assert desk.mcp.ended and desk.mcp_child.ended


def test_a_descendant_whose_pid_was_handed_out_since_is_spared(desk):
    desk.mcp_child.create_time = lambda: 160.0  # the table still says 100

    relaunch_mod._end(desk.session, 100.0)

    assert desk.mcp.ended
    assert not desk.mcp_child.ended


def test_a_session_whose_pid_names_another_process_takes_no_one_with_it(desk):
    """The pid was looked up again after the wait, and now names a stranger:
    neither it nor what hangs off it is ended."""
    desk.session.create_time = lambda: 160.0

    relaunch_mod._end(desk.session, 100.0)

    assert not desk.session.ended
    assert not desk.mcp.ended and not desk.mcp_child.ended


def test_a_table_entry_that_is_not_the_session_ends_nothing(desk, monkeypatch):
    """The session the caller waited on started at 50; the table and psutil
    agree on a process at its pid that started at 100 - a stranger."""
    relaunch_mod._end(desk.session, 50.0)

    assert not desk.session.ended
    assert not desk.mcp.ended


def test_a_child_the_process_table_does_not_hold_is_spared(desk):
    """Started since the table was read, or gone already, it has no line to be
    judged by - so it is left, as one whose parents() failed always was."""
    late = _Proc(80, "node.exe", parent=desk.session)
    desk.session._children.append(late)

    relaunch_mod._end(desk.session, 100.0)

    assert not late.ended
    assert desk.mcp.ended


def test_the_fallback_works_from_outside_the_session(desk):
    """The helper that runs it is nobody's descendant by then."""
    desk.me._parent = None

    relaunch_mod._end(desk.session, 100.0)

    assert desk.session.ended
    assert desk.mcp.ended
    assert not desk.marker.exists()


# ── what a plain tab gets back ───────────────────────────────────────────


def test_the_relaunch_names_this_conversation(desk, monkeypatch):
    """Claude Code hands its children its pid and session id. Bare `--resume`
    opens a picker and plain `claude` starts empty; neither is a restart."""
    monkeypatch.setenv("CLAUDE_PID", str(desk.session.pid))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "abc-123")

    _run(desk)

    assert desk.spawned == [
        "claude --dangerously-skip-permissions --resume abc-123"]


def test_another_sessions_id_is_not_used(desk, monkeypatch):
    """The variables belong to whichever session spawned this process. If that
    is not the one being relaunched, its id would resume someone else."""
    monkeypatch.setenv("CLAUDE_PID", "999")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "someone-else")

    _run(desk)

    assert "someone-else" not in desk.spawned[0]


@pytest.mark.parametrize("argv, expected", [
    (["claude", "--continue"], ["claude", "--resume", "id"]),
    (["claude", "-c", "--model", "x"], ["claude", "--model", "x", "--resume", "id"]),
    (["claude", "--resume"], ["claude", "--resume", "id"]),
    (["claude", "--resume", "old"], ["claude", "--resume", "id"]),
    (["claude", "-r", "old", "--verbose"], ["claude", "--verbose", "--resume", "id"]),
    (["claude", "--resume=old"], ["claude", "--resume", "id"]),
    (["claude"], ["claude", "--resume", "id"]),
    # A fork is a new conversation, and that is not a restart.
    (["claude", "-c", "--fork-session"], ["claude", "--resume", "id"]),
    # After `--` is the opening prompt; resuming would send it again.
    (["claude", "--verbose", "--", "fix it"], ["claude", "--verbose", "--resume", "id"]),
    (["claude", "--", "-r", "x"], ["claude", "--resume", "id"]),
    # A bare word no option claims is the opening prompt: resuming would send
    # it again, into a session that may already have done it.
    (["claude", "fix the tests"], ["claude", "--resume", "id"]),
    (["claude", "--continue", "fix the tests"], ["claude", "--resume", "id"]),
    (["claude", "--dangerously-skip-permissions", "fix"],
     ["claude", "--dangerously-skip-permissions", "--resume", "id"]),
    (["claude", "--model", "opus", "fix"], ["claude", "--model", "opus", "--resume", "id"]),
    (["claude", "--model=opus", "fix"], ["claude", "--model=opus", "--resume", "id"]),
    # ...but an option's values stay, all of them for a variadic one.
    (["claude", "--add-dir", "a", "b", "--verbose"],
     ["claude", "--add-dir", "a", "b", "--verbose", "--resume", "id"]),
    # An option newer than the table keeps its value rather than lose it.
    (["claude", "--brand-new", "x"], ["claude", "--brand-new", "x", "--resume", "id"]),
    # A required value is the next argument whatever it looks like (#68).
    (["claude", "--append-system-prompt", "-c"],
     ["claude", "--append-system-prompt", "-c", "--resume", "id"]),
    # An optional one is not taken when it looks like an option.
    (["claude", "--debug", "-r", "old"], ["claude", "--debug", "--resume", "id"]),
    # Unreadable argv: the default launch, still aimed at this conversation.
    ([], ["claude", "--dangerously-skip-permissions", "--resume", "id"]),
])
def test_whatever_resumed_before_is_replaced_by_the_id(argv, expected):
    assert agents_mod.resume_exactly("claude", argv, "id") == expected


@pytest.mark.parametrize("argv,expected", [
    (["codex", "resume", "--last", "--dangerously-bypass-approvals-and-sandbox"],
     ["codex", "resume", "id", "--dangerously-bypass-approvals-and-sandbox"]),
    (["codex", "resume", "old", "--no-daemon"], ["codex", "resume", "id", "--no-daemon"]),
    (["codex", "--no-daemon", "--dangerously-bypass-approvals-and-sandbox"],
     ["codex", "resume", "id", "--no-daemon", "--dangerously-bypass-approvals-and-sandbox"]),
    # The opening prompt goes: resumed, it would be sent again.
    (["codex", "-m", "gpt", "fix the tests"], ["codex", "resume", "id", "-m", "gpt"]),
    (["codex", "resume", "--all", "-c", "model=x"], ["codex", "resume", "id", "-c", "model=x"]),
    # A variadic option keeps every value; the id sits where none can take it.
    (["codex", "-i", "a.png", "b.png"], ["codex", "resume", "id", "-i", "a.png", "b.png"]),
    ([], ["codex", "resume", "id", "--dangerously-bypass-approvals-and-sandbox"]),
])
def test_codex_names_its_thread_with_the_resume_subcommand(argv, expected):
    """`codex resume <id>` (0.162.1). `--last` would take the directory's
    newest thread, which in a directory with two is not this one."""
    assert agents_mod.resume_exactly("codex", argv, "id") == expected


def test_no_id_means_no_rewrite():
    argv = ["claude", "--continue"]

    assert agents_mod.resume_exactly("claude", argv, None) == argv


# ── the helper ───────────────────────────────────────────────────────────


@pytest.fixture
def helper(monkeypatch, tmp_path):
    """bring_back against a controllable world and clock. By default the
    session quits on its quit keys, the way a real one does."""
    state = {"session_alive": True, "shell_alive": True, "typed": [],
             "keys": [], "ended": [], "now": 0.0, "loop_takes_marker": False,
             "quits_on_keys": True, "dies_when_ended": True}
    marker = tmp_path / "m.marker"
    marker.write_text("restart", encoding="utf-8")

    def _alive(pid, created):
        return state["session_alive"] if pid == 20 else state["shell_alive"]

    def _sleep(seconds):
        state["now"] += seconds
        # A loop, when there is one, takes the marker once its agent is gone.
        if state["loop_takes_marker"] and not state["session_alive"]:
            marker.unlink(missing_ok=True)

    def _send_keys(pid, keys, created=None):
        state["keys"].append((pid, tuple(keys)))
        if state["quits_on_keys"]:
            state["session_alive"] = False

    def _end(proc, created):
        state["ended"].append(proc.pid)
        if marker.exists():
            state["marker_when_ended"] = marker.read_text(encoding="utf-8")
        if state["dies_when_ended"]:
            state["session_alive"] = False

    monkeypatch.setattr(relaunch_mod, "_alive", _alive)
    monkeypatch.setattr(relaunch_mod, "time", types.SimpleNamespace(
        time=lambda: state["now"], sleep=_sleep))
    monkeypatch.setattr(relaunch_mod, "type_into_console",
                        lambda pid, text: state["typed"].append((pid, text)))
    monkeypatch.setattr(relaunch_mod, "send_keys", _send_keys)
    monkeypatch.setattr(relaunch_mod, "_end", _end)
    monkeypatch.setattr(discover_mod, "_ps", lambda: types.SimpleNamespace(
        Process=lambda pid: _Proc(pid)))
    # This process is nobody's child here: the helper is outside the session.
    monkeypatch.setattr(relaunch_mod.win32_mod, "process_table", _outside)
    state["marker"] = marker
    return state


def _bring_back(helper):
    relaunch_mod.bring_back(20, 1.0, 10, 1.0, "claude", "claude --resume id",
                            str(helper["marker"]))


def test_a_plain_shell_gets_the_command_written_into_it(helper, capsys):
    _bring_back(helper)

    assert helper["typed"] == [(10, "claude --resume id")]
    assert not helper["marker"].exists(), "left to fire on a later quit"


def test_the_session_is_asked_to_quit_with_its_own_keys(helper):
    """Claude's `/exit`, from agents.py - the one place agent kinds differ.
    It quits and cleans up after itself, so nothing is ended by pid."""
    _bring_back(helper)

    assert helper["keys"] == [(20, ("/exit", "{Enter}"))]
    assert helper["ended"] == []


def _outside():
    """A process table holding this process, with no parent."""
    return {os.getpid(): relaunch_mod.win32_mod.Proc(0, "python.exe", 2.0)}


def _inside_until(helper, monkeypatch, moment, redirector=False):
    """This process descends from the session (pid 20) through the
    intermediate that started it (pid 15), which exits at `moment`. From a
    venv, between the two is the redirector that runs this process (pid 16),
    which lives as long as it does."""
    proc = relaunch_mod.win32_mod.Proc
    line = {os.getpid(): proc(16 if redirector else 15, "python.exe", 2.0),
            16: proc(15, "python.exe", 1.8), 15: proc(20, "python.exe", 1.5),
            20: proc(0, "claude.exe", 1.0)}
    reads = []
    monkeypatch.setattr(relaunch_mod.win32_mod, "process_table", lambda: (
        reads.append(1) or line if helper["now"] < moment else _outside()))
    alive = relaunch_mod._alive
    monkeypatch.setattr(relaunch_mod, "_alive", lambda pid, created: (
        helper["now"] < moment if pid == 15 else True if pid == 16
        else alive(pid, created)))
    return reads


def _unreadable():
    raise OSError("NtQuerySystemInformation failed")


@pytest.mark.parametrize("table", [_unreadable, dict], ids=["unreadable", "without-us"])
def test_a_process_table_that_says_nothing_is_not_read_as_outside(helper, monkeypatch,
                                                                  table):
    """One that failed, or does not hold this process, cannot show it has left
    the session's tree. Read as outside, the session would be quit with the
    helper possibly still inside it - so the restart is called off instead."""
    monkeypatch.setattr(relaunch_mod.win32_mod, "process_table", table)

    _bring_back(helper)

    assert helper["keys"] == []
    assert not helper["marker"].exists()


def test_the_keys_wait_until_the_helper_is_outside_the_session(helper, monkeypatch):
    """Quitting ends the session's process tree, and the intermediate that
    started the helper may not have exited yet. Keys sent while it lives
    would take the helper down with the session, and the tab with it."""
    _inside_until(helper, monkeypatch, moment=1.0)
    sent_at = []
    monkeypatch.setattr(relaunch_mod, "send_keys",
                        lambda pid, keys, created=None: sent_at.append(helper["now"]))

    _bring_back(helper)

    assert sent_at and sent_at[0] >= 1.0


def test_the_line_is_walked_once_and_then_only_its_links_are_asked(helper, monkeypatch):
    """A process table is a snapshot of the machine, 27 ms a poll (measured).
    Windows never gives a process a new parent, so once the line is read,
    only a link of it going can take this process outside."""
    reads = _inside_until(helper, monkeypatch, moment=1.0)

    _bring_back(helper)

    assert reads == [1]
    assert helper["keys"]


def test_a_venvs_redirector_does_not_keep_it_inside(helper, monkeypatch):
    """The redirector lives exactly as long as this process. Waiting on the
    nearest link alone, every restart from a venv would be called off."""
    _inside_until(helper, monkeypatch, moment=1.0, redirector=True)

    _bring_back(helper)

    assert helper["keys"]


def test_a_helper_that_never_gets_outside_calls_it_off(helper, monkeypatch):
    """Quitting the session then could end the helper with it, before it
    brings a plain tab back. Called off, the session just keeps running."""
    _inside_until(helper, monkeypatch, moment=float("inf"))

    _bring_back(helper)

    assert helper["keys"] == []
    assert not helper["marker"].exists(), "left to fire on a later quit"


def test_a_restart_called_off_leaves_the_session_alone(helper):
    """`relaunch` removes the marker when it gives up on a slow helper. One
    that starts anyway must not quit a session nothing will bring back."""
    helper["marker"].unlink()

    _bring_back(helper)

    assert helper["keys"] == []
    assert helper["ended"] == []
    assert helper["typed"] == []


def test_a_session_that_does_not_quit_is_ended(helper):
    """A prompt or a confirmation can hold `/exit`. The fallback ends it by
    pid, on a marker written fresh so that however long the wait was, the
    loop still takes it."""
    helper["quits_on_keys"] = False
    helper["marker"].write_text("stale", encoding="utf-8")

    _bring_back(helper)

    assert helper["ended"] == [20]
    assert helper["marker_when_ended"] == "claude --resume id"
    assert helper["typed"] == [(10, "claude --resume id")]


def test_keys_that_cannot_be_written_fall_back_to_ending_it(helper, monkeypatch):
    def _refused(pid, keys, created=None):
        raise OSError("AttachConsole failed (6)")

    monkeypatch.setattr(relaunch_mod, "send_keys", _refused)

    _bring_back(helper)

    assert helper["ended"] == [20]


def test_a_looping_tab_is_left_to_its_loop(helper):
    """The loop takes the marker on its next line. Writing into that console
    as well would put the command into the relaunched session's prompt."""
    helper["loop_takes_marker"] = True

    _bring_back(helper)

    assert helper["typed"] == []


def _old_loop_replays(helper, monkeypatch, appears=True):
    """The tab's loop takes the marker and relaunches an agent (pid 21) in
    shell 10, which lives until it is ended."""
    helper["loop_takes_marker"] = True
    replay = _Proc(21, "claude.exe")
    shell = _Proc(10, "pwsh.exe", children=[replay] if appears else [])
    monkeypatch.setattr(discover_mod, "_ps", lambda: types.SimpleNamespace(
        Process=lambda pid: shell if pid == 10 else _Proc(pid)))
    monkeypatch.setattr(relaunch_mod, "_alive", lambda pid, created: (
        helper["session_alive"] if pid == 20
        else pid not in helper["ended"] if pid == 21
        else helper["shell_alive"]))


def test_an_old_loops_replay_is_ended_and_the_command_written(helper, monkeypatch):
    """Ended on startup, the replay leaves the old loop at its prompt, which
    then gets this conversation like a plain shell."""
    _old_loop_replays(helper, monkeypatch)

    relaunch_mod.bring_back(20, 1.0, 10, 1.0, "claude", "claude --resume id",
                            str(helper["marker"]), True)

    assert helper["ended"] == [21]
    assert helper["typed"] == [(10, "claude --resume id")]


def test_a_replay_that_never_appears_gets_nothing_written(helper, monkeypatch):
    """Written blind, the command could land in an agent's prompt."""
    _old_loop_replays(helper, monkeypatch, appears=False)

    relaunch_mod.bring_back(20, 1.0, 10, 1.0, "claude", "claude --resume id",
                            str(helper["marker"]), True)

    assert helper["ended"] == []
    assert helper["typed"] == []


def test_a_loop_that_is_not_stale_keeps_its_replay(helper, monkeypatch):
    _old_loop_replays(helper, monkeypatch)

    _bring_back(helper)

    assert helper["ended"] == []
    assert helper["typed"] == []


def test_nothing_is_written_while_the_session_is_alive(helper, monkeypatch):
    """The session reads that console. Anything written while it lives goes
    into its prompt, not the shell's."""
    monkeypatch.setattr(relaunch_mod, "_alive", lambda pid, created: True)

    _bring_back(helper)

    assert helper["typed"] == []
    assert not helper["marker"].exists(), "left to fire on a later quit"


def test_the_wait_outlasts_the_marker(helper, monkeypatch):
    """A session that exits late after being ended must still find the
    marker armed. Given up on any sooner, it would be gone with nothing to
    bring it back."""
    exits_at = (relaunch_mod.QUIT_WAIT_SECONDS
                + relaunch_mod.RESTART_MARKER_TTL_SECONDS - 1)
    helper["quits_on_keys"] = helper["dies_when_ended"] = False
    monkeypatch.setattr(relaunch_mod, "_alive", lambda pid, created:
                        pid != 20 or helper["now"] < exits_at)

    _bring_back(helper)

    assert helper["typed"] == [(10, "claude --resume id")]


def test_a_marker_taken_at_the_last_moment_is_the_loops(helper, monkeypatch):
    """The unlink decides, not the check before it. A loop that takes the
    marker in between has relaunched the agent, and a command written now
    would land in that agent's prompt."""
    class _TakenLate:
        def __init__(self, _path):
            pass

        def exists(self):
            return True

        def unlink(self, missing_ok=False):
            if not missing_ok:
                raise FileNotFoundError

    monkeypatch.setattr(relaunch_mod, "pathlib",
                        types.SimpleNamespace(Path=_TakenLate))

    _bring_back(helper)

    assert helper["typed"] == []


def test_a_marker_that_will_not_delete_still_brings_it_back(helper, monkeypatch):
    """Still there means nothing took it, and the session is already gone.
    A locked marker expires on its own; an empty tab would not."""
    class _Locked:
        def __init__(self, _path):
            pass

        def exists(self):
            return True

        def unlink(self, missing_ok=False):
            raise PermissionError("in use")

    monkeypatch.setattr(relaunch_mod, "pathlib",
                        types.SimpleNamespace(Path=_Locked))

    _bring_back(helper)

    assert helper["typed"] == [(10, "claude --resume id")]


class _Gone(Exception):
    pass


@pytest.mark.parametrize("error, alive", [(_Gone, False), (PermissionError, True)])
def test_only_a_missing_process_counts_as_ended(monkeypatch, error, alive):
    """Read as ended, a session that merely could not be inspected would get
    a command written into its prompt. Read as alive, the wait runs out and
    nothing is written."""
    def _process(pid):
        raise error()

    monkeypatch.setattr(discover_mod, "_ps", lambda: types.SimpleNamespace(
        Process=_process, NoSuchProcess=_Gone))

    assert relaunch_mod._alive(20, 1.0) is alive


def test_nothing_is_written_to_a_shell_that_is_gone(helper):
    helper["shell_alive"] = False

    _bring_back(helper)

    assert helper["typed"] == []


# ── what is written ──────────────────────────────────────────────────────


def test_each_character_is_a_key_press_and_release_ending_in_enter(monkeypatch):
    """Written into the input buffer as key events, which PowerShell's line
    editor reads as typing. Verified against a real Windows Terminal tab; this
    pins the encoding that was verified."""
    captured = {}

    def _write(handle, buf, count, written):
        captured["keys"] = [(buf[i].Event.KeyEvent.uChar,
                             buf[i].Event.KeyEvent.bKeyDown,
                             buf[i].Event.KeyEvent.wVirtualKeyCode,
                             buf[i].Event.KeyEvent.dwControlKeyState)
                            for i in range(count)]
        return 1

    k32 = types.SimpleNamespace(
        FreeConsole=lambda: 1, AttachConsole=lambda pid: 1,
        CreateFileW=lambda *a: 5, CloseHandle=lambda h: 1,
        WriteConsoleInputW=_write)
    monkeypatch.setattr(relaunch_mod, "_k32", k32)

    relaunch_mod.type_into_console(10, "aB")

    keys = captured["keys"]
    assert [(c, down) for c, down, _vk, _state in keys] == [
        ("a", True), ("a", False), ("B", True), ("B", False),
        ("\r", True), ("\r", False)]
    assert keys[-1][2] == 0x0D, "Enter is what makes the shell run it"
    # VkKeyScanW takes a WCHAR. Handed a string, it answered -1 for every
    # letter: key 255 with Shift held.
    assert (keys[0][2], keys[0][3]) == (ord("A"), 0)
    assert (keys[2][2], keys[2][3]) == (ord("B"), 0x0010)


def _pressed(key):
    return [(r.Event.KeyEvent.uChar, r.Event.KeyEvent.wVirtualKeyCode,
             r.Event.KeyEvent.dwControlKeyState)
            for r in relaunch_mod._key_records(key) if r.Event.KeyEvent.bKeyDown]


def test_quit_keys_are_read_in_the_notation_agents_py_writes():
    assert _pressed("{Enter}") == [("\r", 0x0D, 0)]
    # Codex's quit chord: the control character, with Ctrl held, as a
    # keyboard sends it.
    assert _pressed("{Ctrl}c") == [("\x03", ord("C"), 0x0008)]
    assert [ch for ch, _vk, _state in _pressed("/exit")] == list("/exit")


def test_quit_keys_go_in_one_at_a_time(monkeypatch):
    """Written in one burst, Claude Code reads `/exit` and its Enter as a
    paste, and the Enter becomes a newline in the prompt instead of sending
    it. Measured with a longer line; `/exit` is not left to chance."""
    events = []
    monkeypatch.setattr(relaunch_mod, "_write_input",
                        lambda pid, records: events.append(("write", len(records))))
    monkeypatch.setattr(relaunch_mod, "time", types.SimpleNamespace(
        sleep=lambda s: events.append(("pause", s))))

    relaunch_mod.send_keys(20, ("/exit", "{Enter}"))

    assert events == [("write", 10),
                      ("pause", relaunch_mod.KEY_PAUSE_SECONDS),
                      ("write", 2)]


def test_quit_keys_stop_once_the_session_has_quit(monkeypatch):
    """An idle Codex quits on the first of its two Ctrl+C (measured,
    0.162.1). The second has no console left to go into, and its failure
    read as a quit that had not worked."""
    writes = []
    monkeypatch.setattr(relaunch_mod, "_write_input",
                        lambda pid, records: writes.append(pid))
    monkeypatch.setattr(relaunch_mod, "time", types.SimpleNamespace(sleep=lambda s: None))
    monkeypatch.setattr(relaunch_mod, "_alive", lambda pid, created: not writes)

    relaunch_mod.send_keys(20, ("{Ctrl}c", "{Ctrl}c"), 1.0)

    assert writes == [20]
