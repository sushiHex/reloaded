"""Restart the agent session this process is running inside: `/relaunch`.

Every other restart drives a session from outside - find its tab, send the
quit keys through UI Automation, wait. Turned on yourself that fails, and it
was measured: the keys need keyboard focus, which Windows refuses a
background process the moment the user looks at another window.

So a detached helper writes the quit keys straight into the session's console
input buffer instead, which needs no focus and cannot land in another window.
Claude Code takes `/exit` even while it is running this command, and this
command waits for it: the session quits before asking the model anything,
the way a user's `/exit` would, and cleans up after itself.

This module first ended the session by pid instead. That was changed after
relaunched sessions came back drawn wrongly - lines stacked and overlaid,
until the window was resized - but the tabs it happened in turned out to be
ones a logon restore had created at 120x30 in the background (see
deploy.wt_argvs), so the kill was probably not the cause. A quit is still the
better way down: the session shuts its MCP servers and its transcript itself.
Ending by pid remains the fallback, for a session that does not quit in time.

The pid is exact either way - `discover.owning_session` walks up from this
process rather than guessing from a directory or a tab title.

Its tab then brings it back, and one detached helper covers both kinds of tab:

- A reloaded tab runs its agent in a loop that relaunches on a fresh restart
  marker. The marker is armed before the session ends, and the loop consumes
  it the moment the agent exits.
- A tab started by hand is a plain shell, which just drops to its prompt. The
  marker is still there, so the helper knows nothing took it, removes it, and
  writes the resume command into that shell's console input buffer. Written,
  not typed: it needs no focus and cannot land in any other window.

Telling the two apart by what happened to the marker, rather than by reading
the shell's command line, is also right for a hand tab that an earlier
`restart <repo>` upgraded to the loop without its command line showing it.

A loop launched before markers carried a command reads only that one exists,
and replays the command its tab was launched with - a bare `--resume` came
back as Claude Code's picker. No file can steer it, but it keeps its tab when
its agent dies on startup (it closes the tab only after 10s). So when that replay
brings back no conversation at all, the helper ends it as soon as it appears,
and the shell, left at its prompt, is brought back like a plain one. A replay
that resumes one is not killed while it loads it.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import datetime
import msvcrt
import os
import pathlib
import subprocess
import sys
import time

from . import agents as agents_mod
from . import discover as discover_mod
from . import paths as paths_mod
from . import win32 as win32_mod
from .deploy import RESTART_MARKER_TTL_SECONDS
from .paths import log_path, restart_marker, shell_marker, stamped

# The shells a resume command can be written into. The command is quoted for
# PowerShell (agents.format_command), so nothing else would parse it.
SHELLS = ("pwsh.exe", "powershell.exe")

# How long this command waits for its session to quit before returning. The
# session takes `/exit` while it is still running this command, so it quits
# before asking the model anything - over a large conversation that request
# is the expensive part. Returning sooner only costs that request.
SELF_WAIT_SECONDS = 30.0

# How long the helper waits to be out of the session's process tree before it
# sends the quit keys anyway. Its intermediate exits straight after starting it.
CALLER_WAIT_SECONDS = 10.0

# How long the session gets to quit on the keys before it is ended by pid.
# Well inside the marker's life, and the marker is refreshed before the kill.
QUIT_WAIT_SECONDS = 60.0

# Pause between quit keys. Written in one burst, Claude Code reads a line and
# its Enter as a paste, and the Enter becomes a newline in the prompt.
KEY_PAUSE_SECONDS = 0.5

# How long the helper waits for a killed session to be gone before giving up:
# as long as the marker can still deliver, so that a late exit is never met by
# a disarmed tab. Past it a loop ignores the marker anyway.
EXIT_WAIT_SECONDS = float(RESTART_MARKER_TTL_SECONDS)

# How long a looping tab gets to take the marker before the helper concludes
# there is no loop. The loop takes it on the line straight after the agent
# returns, so this is generous.
LOOP_GRACE_SECONDS = 2.0

# How long an old loop's replay gets to appear, and then to be gone once
# ended. Together well inside the 10 s an old loop keeps its tab for an agent
# that dies on startup.
REPLAY_WAIT_SECONDS = 3.0

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


def relaunch(pid: int, cwd: str, kind: str, *, dry_run: bool = False,
             say=print) -> int:
    """Have session `pid` quit and its tab bring it back. 0 on hand-off."""
    if not dry_run:
        report_earlier(cwd, say)
    found = discover_mod.shell_of(pid)
    try:
        if found is None:
            raise LookupError("not in the process table")
        session = discover_mod._ps().Process(pid)
        shell = discover_mod._ps().Process(found.pid)
    except Exception as exc:
        say(f"Cannot read session {pid} or the shell it runs in: {exc}")
        return 1

    # Its command line, read once: what launched the tab, and which marker
    # its loop reads. Unreadable reads as a hand-started tab, as everywhere
    # (discover.launcher_kind).
    loop = found.command
    # Checked before anything is ended: a loop tab needs no shell of ours, but
    # a plain one has to be something the resume command can be written into.
    # Ending a session under, say, cmd.exe would leave it at a prompt that
    # cannot parse what the helper writes.
    looping = discover_mod.launched_by(loop) == discover_mod.RELOADED
    if not looping and found.name.lower() not in SHELLS:
        say(f"{cwd} runs directly under {found.name}, not a PowerShell "
            "prompt, so there is nothing to bring it back into.")
        say("    Quit it and start it again yourself.")
        return 1

    try:
        command = _resume_command(session, kind)
    except Unconfirmed as exc:
        say(f"This session was handed conversation {exc}, but nothing confirms "
            f"it is pid {pid}'s own,")
        say("    and its command resumes nothing, so a restart would bring it "
            "back empty. Quit it and start it again yourself.")
        return 1
    if dry_run:
        say(f"Would quit {cwd} (pid {pid}, {kind}) and bring it back in the "
            f"same tab as: {command}")
        return 0

    # Addressed to this tab's shell where that shell can read it: a plain one
    # (only the helper looks), or a loop launched since shells had markers of
    # their own. The directory's marker is shared with every tab there, so a
    # sibling exiting first would take this session's command. Only a loop
    # older than that still needs the directory's, the one file it watches.
    if not looping:
        loop = ""
    own = not looping or discover_mod.OWN_MARKER in loop
    marker = shell_marker(shell.pid) if own else restart_marker(cwd)
    # The command, not just a flag: a loop runs it in place of the one its tab
    # was launched with (deploy.restart_loop), so a looping tab comes back to
    # this conversation too. A loop older than that (no `$rlNext=`) reads only
    # that the marker exists and replays its launch command - this session's
    # own. When that brings back no conversation at all - the picker, or an
    # empty one, what `agents.resuming` exists to fix - the helper stops it
    # (see bring_back). One that resumes something is left to: it has a
    # conversation loading. An unreadable loop is not judged stale: stopping
    # a replay that was the right command would cost the session a restart.
    replay = _launch_command(session)
    # A replay that brings back nothing: Claude's bare `--resume` or no
    # resume at all (what `resuming` rewrites), or, for a kind `resuming`
    # leaves alone, any command that does not resume (Codex's plain `codex`).
    stale = (bool(loop) and "$rlNext=" not in loop and bool(replay)
             and (agents_mod.resuming(kind, replay) != replay
                  or not agents_mod.resumes(kind, replay)))
    marker.write_text(command, encoding="utf-8")
    try:
        _spawn_helper(session, shell, kind, command, marker, stale)
    except Exception as exc:
        # Nothing has been touched, so nothing is lost. A marker left behind
        # would fire on the user's next deliberate quit instead.
        say(f"Could not start the helper that brings {cwd} back: {exc}")
        say("    Nothing was changed.")
        _disarm(marker, say)
        return 1

    say(f"Restarting {cwd}: this session quits in a moment and comes back in "
        "the same tab.")
    if not _wait_until_gone(session.pid, session.create_time(), SELF_WAIT_SECONDS):
        # Read only by a session that is still here: the model's turn.
        say(f"    It has not quit after {SELF_WAIT_SECONDS:.0f}s. The helper "
            f"ends it within a minute, or calls the restart off; either way "
            f"it says which in {log_path()}.")
    return 0


def _disarm(marker, say) -> None:
    """Remove the marker, or say it is still armed and for how long."""
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        say(f"    The restart marker could not be removed ({exc}): quitting "
            f"within {RESTART_MARKER_TTL_SECONDS}s would relaunch the session.")


def report_earlier(cwd: str, say=print) -> None:
    """Say what became of earlier `/relaunch`es here that nobody has read yet.

    Once a session is gone, its helper can only write to the log, and nobody
    reads that unprompted. Its record (_spawn_helper) is how the next one
    here finds out. A record still held is an attempt still running, and is
    left alone. One that is free is claimed by renaming it, so that two
    readers cannot both take it, and read: a helper that finished wrote what
    happened; one that stopped first wrote nothing, or not all of it.

    A reader that dies between claiming and saying loses that report. Picking
    such claims up again was tried, and let a second, living reader take a
    claim the first was about to report: one failure, said twice.

    Never in the way of the restart it runs ahead of: this is history.
    """
    try:
        records = paths_mod.relaunch_attempts(cwd)
    except OSError:
        return
    for path in records:
        claimed = path.with_suffix(".claimed")
        try:
            path.rename(claimed)
        except OSError:
            continue  # still held, or taken by another reader
        try:
            text = claimed.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            text = ""
        # Written whole, in one write ending in a newline (_settle); anything
        # short of that is a helper that stopped while writing.
        lines = text.splitlines() if text.endswith("\n") else []
        line = _earlier(path.name, *(lines + ["", ""])[:2])
        if line:
            say(line)
        _try_unlink(claimed)


def _earlier(name: str, status: str, said: str) -> str:
    """What to say about one earlier attempt, from its record."""
    if status in ("ok", "reported"):
        return ""
    try:
        at = datetime.datetime.fromtimestamp(int(name.split(".")[1]) / 1000)
        when = at.strftime("%Y-%m-%d %H:%M:%S")
    except (IndexError, ValueError, OverflowError, OSError):
        when = "an unknown time"
    if status == "cancelled":
        return f"[relaunch] The /relaunch here at {when} was called off: {said}"
    if status == "failed":
        return (f"[relaunch] The /relaunch here at {when} did not bring its "
                f"session back: {said}")
    return (f"[relaunch] The /relaunch here at {when} never reported back: its "
            f"helper stopped without saying how it went. Anything it did "
            f"write is in {log_path()}.")


def _try_unlink(path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _resume_command(session, kind: str) -> str:
    """What to write into a plain shell to bring this exact session back.

    Claude Code hands its children its own pid and session id. When those are
    this session's, the relaunch names the conversation outright: `--resume`
    with no id opens a picker, and plain `claude` starts an empty one - two of
    the hand-started sessions on the machine this was written on were running
    the first.
    """
    try:
        argv = session.cmdline()
    except Exception:
        argv = []
    try:
        session_id, unconfirmed = _session_id(session, kind), None
    except Unconfirmed as exc:
        session_id, unconfirmed = None, exc
    argv = agents_mod.resume_exactly(kind, argv, session_id)
    # Without the session's id that leaves its argv as it was - possibly a
    # bare `--resume`, no resume at all, or an opening prompt - so it goes
    # through the same rewrite as every launch. A named `--resume <id>` is
    # left as it is.
    command = agents_mod.own_server(kind, agents_mod.resuming(
        kind, agents_mod.format_command(argv) or agents_mod.for_kind(kind).launch))
    # An id handed down that is not this session's is not used, and the
    # command resumes as it would have. Where that resumes nothing - a Codex
    # started as plain `codex` - the restart would end the session and start
    # an empty one, so it is refused before anything is ended.
    if unconfirmed is not None and not agents_mod.resumes(kind, command):
        raise unconfirmed
    return command


def _session_id(session, kind: str) -> str | None:
    """The conversation `session` holds, from what it hands the commands it
    runs - or None, which leaves the restart resuming as its command does.

    An inherited variable could be an outer session's, so the id is taken
    only with a second source saying it is this one's: the pid the kind
    hands with it (Claude Code), or, for a kind that hands none (Codex), the
    session's own process holding that conversation's file open
    (discover.held_threads).

    An id that is there and not confirmed raises Unconfirmed, for
    `_resume_command` to decide on.
    """
    agent = agents_mod.for_kind(kind)
    claimed = os.environ.get(agent.session_id_env) if agent.session_id_env else None
    if not claimed:
        return None
    if agent.session_pid_env:
        confirmed = os.environ.get(agent.session_pid_env) == str(session.pid)
    else:
        confirmed = claimed in discover_mod.held_threads(session.pid, kind)
    if not confirmed:
        raise Unconfirmed(claimed)
    return claimed


class Unconfirmed(Exception):
    """A session id handed down that nothing confirms is this session's."""


def _launch_command(session) -> str:
    """The command `session` was started with, formatted as `_resume_command`
    formats - what an old loop replays. "" when unreadable, which leaves the
    loop to it, as before."""
    try:
        return agents_mod.format_command(session.cmdline())
    except Exception:
        return ""


def _spawn_helper(session, shell, kind: str, command: str, marker,
                  stale: bool = False) -> None:
    """Start `bring_back` in a process that outlives the session.

    CREATE_BREAKAWAY_FROM_JOB, so that a job this process may be in cannot
    take the helper down with the session. There is no fallback without it:
    CreateProcess refuses breakaway only when this process is in a job that
    forbids it, which is exactly when a helper started without it could die
    with the session. Refusing then ends nothing.

    CREATE_NO_WINDOW, not DETACHED_PROCESS. From a venv, python.exe is a
    redirector whose child - a console program - does the work; detached, that
    child found no console to inherit, was given a new one, and with Windows
    Terminal as the default terminal that opened as a blank window on every
    `/relaunch`. A windowless console is inherited instead. Measured.

    Started through an intermediate that exits at once, so that the helper is
    nobody's descendant by the time the session quits: Claude Code ends the
    process tree of the command it is running when it exits, and the helper
    started directly hung off this process, which is still waiting in that
    command. Measured: it died with the session and logged nothing.

    Bootstrapped through sys.path rather than the `reloaded` shim, which may
    not be on the PATH this process hands down. The intermediate imports none
    of this package (_INTERMEDIATE): this process builds the helper's command
    line, and the intermediate only starts it.

    The attempt is recorded here, before the spawn, for the next `/relaunch`
    in this directory to read (report_earlier): a record only a helper that
    lived could write would never report the ones that died. The record is
    held open from creation on - by this process until the intermediate has
    exited, and by the handle each child inherits from the moment it exists -
    and Windows refuses to rename a file held that way. So for exactly as long
    as any part of this attempt is running, the record cannot be claimed:
    "still working" is the helper's real state, not a sum of timeouts.
    Measured through a venv's redirector, which holds it for its child.
    """
    call = (session.pid, session.create_time(), shell.pid, shell.create_time(),
            kind, command, str(marker), stale)
    record = _open_record(session)
    lease = None if record is None else msvcrt.get_osfhandle(record.fileno())
    call += ("" if record is None else record.name,)
    try:
        intermediate = _detached(
            [sys.executable, "-u", "-c", _INTERMEDIATE, str(lease or 0),
             str(_DETACHED), str(log_path()), *_helper_argv(call)], lease)
        try:
            code = intermediate.wait(timeout=30)
        except subprocess.TimeoutExpired:
            intermediate.kill()
            intermediate.wait(timeout=10)  # gone before the marker is disarmed
            raise OSError("the helper's launcher did not finish starting it")
        if code != 0:
            raise OSError(f"the helper's launcher exited {code}")
    except BaseException:
        # The caller says this failed, now, to someone reading, so the record
        # says that much for the next one. A helper that did start holds it
        # and overwrites this with its own ending.
        if record is not None:
            try:
                record.write("reported\nthe helper could not be started\n")
            except OSError:
                pass
        raise
    finally:
        if record is not None:
            record.close()


def _open_record(session):
    """A new, open, inheritable record of this attempt, or None when there is
    none - the session's directory unreadable, say. Its absence costs only
    the report, never the restart."""
    try:
        path = paths_mod.relaunch_attempt(session.cwd(), time.time())
        record = open(path, "x", encoding="utf-8")
    except Exception:
        return None
    try:
        os.set_handle_inheritable(msvcrt.get_osfhandle(record.fileno()), True)
    except OSError:
        record.close()
        _try_unlink(path)
        return None
    return record


# How every process here is started: windowless, its own process group, out
# of any job (see _spawn_helper).
_DETACHED = 0x08000000 | 0x00000200 | 0x01000000  # NO_WINDOW|NEW_GROUP|BREAKAWAY

# The intermediate's whole program, standard library only: start the helper
# the way _detached starts a process, handing on the lease and nothing else,
# and exit. Importing this package to do that took 221 ms against 115 ms
# (measured, #104), and the session waits on it. Its arguments: the lease (0
# for none), the creation flags, the log, then the helper's command line.
_INTERMEDIATE = """\
import subprocess, sys
lease, flags, log, argv = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4:]
info = subprocess.STARTUPINFO()
if lease:
    info.lpAttributeList = {"handle_list": [lease]}
try:
    out = open(log, "a", buffering=1, encoding="utf-8")
except OSError:
    out = subprocess.DEVNULL
subprocess.Popen(argv, creationflags=flags, stdin=subprocess.DEVNULL,
                 stdout=out, stderr=out, close_fds=True, startupinfo=info)
"""


def _helper_argv(call: tuple) -> list:
    """The helper's command line: `bring_back(*call)` from this module."""
    package_dir = str(pathlib.Path(__file__).resolve().parents[1])
    return [sys.executable, "-u", "-c",
            f"import sys; sys.path.insert(0, {package_dir!r}); "
            f"from reloaded.relaunch import bring_back; bring_back(*{call!r})"]


def _detached(argv: list, lease: int | None = None):
    """Start `argv` in a new process: windowless, its own process group, out
    of any job, logging to the log file. `lease` is a handle the process
    inherits, and nothing else is."""
    inherit = {}
    if lease is not None:
        info = subprocess.STARTUPINFO()
        info.lpAttributeList = {"handle_list": [lease]}
        inherit["startupinfo"] = info
    try:
        account = open(log_path(), "a", buffering=1, encoding="utf-8")
    except OSError:
        account = subprocess.DEVNULL
    try:
        return subprocess.Popen(argv, creationflags=_DETACHED, stdin=subprocess.DEVNULL,
                                stdout=account, stderr=account, close_fds=True,
                                **inherit)
    finally:
        if account is not subprocess.DEVNULL:
            account.close()


def _end(session, created: float) -> None:
    """The fallback: end the session and everything it started, except this
    process's own line and whatever hangs off it.

    Its children too, because a session ended by pid does not get to shut down
    its MCP servers the way `/exit` would, and they would outlive it.

    Spared by ancestry, not by pid: from a venv, `python.exe` is a redirector
    that runs the real interpreter as its child, so the pid Popen returns is
    not the process doing the work. Sparing only that pid once killed the
    helper on every live run.

    Every line is read from one process table: psutil's parents() takes a
    snapshot of the machine per hop, and a session with 53 descendants took
    9.2s (measured) before anything was ended. Its descendants come from that
    table too, not from psutil's children(), a second snapshot: a process
    started since, or gone, has no line in it to judge by and is spared, as
    one whose parents() failed always was. One the table holds is ended only
    if its pid still names that process - a reused pid is a stranger.

    `created` is when the session started, as the caller knew it before its
    wait. Nothing is ended - the session included - unless both the table and
    `session` still name that process: the pid was looked up again after a
    wait of up to a minute, and may be a stranger's by now.
    """
    table = win32_mod.process_table()
    ours = set()
    for pid in (os.getpid(), *discover_mod.ancestry(os.getpid(), table)):
        if pid == session.pid:
            break
        ours.add(pid)
    ps = discover_mod._ps()
    try:
        here = (discover_mod.same_process(session.pid, created, table)
                and discover_mod.same_start(session.create_time(), created))
    except Exception:
        here = False
    if not here:
        return
    for pid in table:
        line = {pid, *discover_mod.ancestry(pid, table)}
        if pid == session.pid or session.pid not in line or line & ours:
            continue
        try:
            child = ps.Process(pid)
            if discover_mod.same_start(child.create_time(), table[pid].created):
                child.terminate()
        except Exception:
            pass
    session.terminate()


def bring_back(session_pid: int, session_created: float, shell_pid: int,
               shell_created: float, kind: str, command: str,
               marker: str, stale: bool = False, record: str = "") -> None:
    """The helper: have the session quit, then see it back into its tab.

    `stale`: the tab's loop is older than marker commands and will replay a
    command that brings back no conversation.

    Runs detached, so it prints to the log rather than to anyone - and leaves
    how it ended in `record`, for the next `/relaunch` here (report_earlier).
    "ok" means it did its part: handed the session to its loop, or wrote the
    command into its shell. Whether that command then starts is not something
    it watches.
    """
    try:
        status, said = _bring_back(session_pid, session_created, shell_pid,
                                   shell_created, kind, command,
                                   pathlib.Path(marker), stale)
    except BaseException as exc:
        _settle(record, "failed", f"the helper stopped on an error: {exc!r}")
        raise
    _settle(record, status, said)
    _note(said)


def _note(line: str) -> None:
    print(stamped(f"[relaunch] {line}"), flush=True)


def _settle(record: str, status: str, said: str) -> None:
    """Write how this attempt ended into its record. Written whole, once: a
    reader takes an empty or unreadable record as one that never reported."""
    if not record:
        return
    try:
        pathlib.Path(record).write_text(f"{status}\n{said}\n", encoding="utf-8")
    except OSError as exc:
        _note(f"could not record how this ended ({exc})")


def _bring_back(session_pid, session_created, shell_pid, shell_created, kind,
                command, marker_path, stale):
    """bring_back's work. Returns (status, what to say): "ok", "failed", or
    "cancelled" for a restart called off with its session left running."""

    # Not before this process is out of the session's tree: the quit ends the
    # tree, and the intermediate that started this may not have exited yet.
    if not _wait_until_outside(session_pid, CALLER_WAIT_SECONDS):
        # Quit now and the session's cleanup could end this too, before it
        # brings a plain tab back. Calling it off loses nothing.
        marker_path.unlink(missing_ok=True)
        return "cancelled", (f"still inside pid {session_pid}'s process tree "
                             f"after {CALLER_WAIT_SECONDS:.0f}s - restart "
                             "called off, left running")
    # The marker is the go-ahead. `relaunch` removes it when it gives up on a
    # helper that was slow to start - one that may yet start, like this - and
    # a session quit with no marker would not come back.
    if not marker_path.exists():
        return "cancelled", (f"pid {session_pid}: the restart was called off "
                             "- left running")
    try:
        send_keys(session_pid, agents_mod.for_kind(kind).quit_keys, session_created)
    except OSError as exc:
        _note(f"could not write the quit keys to pid {session_pid}: {exc}")

    if not _wait_until_gone(session_pid, session_created, QUIT_WAIT_SECONDS):
        _note(f"pid {session_pid} did not quit in {QUIT_WAIT_SECONDS:.0f}s - "
              "ending it")
        # Fresh, so that the loop still takes it however long the wait was.
        marker_path.write_text(command, encoding="utf-8")
        try:
            _end(discover_mod._ps().Process(session_pid), session_created)
        except Exception as exc:
            _note(f"could not end pid {session_pid}: {exc}")
        if not _wait_until_gone(session_pid, session_created, EXIT_WAIT_SECONDS):
            marker_path.unlink(missing_ok=True)
            return "failed", (f"pid {session_pid} did not end - nothing "
                              "written to its tab")

    # A loop takes the marker on the line after its agent returns.
    _wait_until(lambda: not marker_path.exists(), LOOP_GRACE_SECONDS)
    # The unlink is the decision, not the check before it: a loop that takes
    # the marker in between must not also get a command typed at its agent.
    try:
        marker_path.unlink()
    except FileNotFoundError:
        if not stale:
            return "ok", (f"pid {session_pid} ended; its tab's loop is "
                          "bringing it back")
        # Ended on startup, the replay leaves the loop at its prompt: no
        # marker, so it breaks, and too young for it to close the tab.
        if not _stop_replay(shell_pid, shell_created, kind):
            return "failed", (f"pid {session_pid} ended; its tab's loop "
                              "predates exact relaunch, and its replay could "
                              "not be stopped in time")
        _note(f"pid {session_pid} ended; stopped its tab's old loop replaying "
              "how the tab was launched")
    except OSError as exc:
        # Still there, so nothing took it: bring the session back anyway. The
        # marker expires on its own; the tab would not.
        _note(f"could not remove the restart marker ({exc}); it expires in 2 min")

    # Nobody took it, so this is a plain shell sitting at its prompt.
    if not _alive(shell_pid, shell_created):
        return "failed", (f"pid {session_pid} ended, but its shell (pid "
                          f"{shell_pid}) went with it - reopen it by hand")
    try:
        type_into_console(shell_pid, command)
    except OSError as exc:
        return "failed", f"could not write to shell pid {shell_pid}: {exc}"
    return "ok", f"pid {session_pid} ended; started `{command}` in its tab"


def _stop_replay(shell_pid: int, shell_created: float, kind: str) -> bool:
    """End the agent an old loop has just relaunched in `shell_pid`, and
    whatever it started. Whether it is gone.

    The shell's only agent child is the replay: the loop runs nothing else,
    and the session it replaced is already gone.
    """
    ps = discover_mod._ps()
    image = agents_mod.for_kind(kind).process
    replay = None

    def appeared() -> bool:
        nonlocal replay
        if not _alive(shell_pid, shell_created):
            return True  # nothing to wait for: the shell is gone
        try:
            replay = next((c for c in ps.Process(shell_pid).children()
                           if c.name().lower() == image), None)
        except Exception:
            replay = None
        return replay is not None

    if not _wait_until(appeared, REPLAY_WAIT_SECONDS) or replay is None:
        return False
    created = replay.create_time()
    _end(replay, created)
    return _wait_until_gone(replay.pid, created, REPLAY_WAIT_SECONDS)


def _wait_until_outside(session_pid: int, seconds: float) -> bool:
    """Whether, within `seconds`, no ancestor of this process is the session.

    The line is walked once, from one process table. Windows never gives a
    process a new parent, so inside the session's tree the only way out is a
    link between this process and the session going - the intermediate that
    started it, which exits at once - and each poll after the walk asks only
    whether those few processes are still there, not for a snapshot of the
    machine (27 ms a poll, measured, #104). Every link, not just the nearest:
    from a venv, this process's parent is the python.exe redirector that
    started it, which lives exactly as long as it does.

    A table that could not be read, or that does not hold this process, says
    nothing, and is asked again: read as "outside", it would have the session
    quit while it could still take this process down with it. So is a link
    that cannot be looked at (discover.same_process reads it as there)."""
    deadline = time.time() + seconds
    me = os.getpid()
    line = []

    def walked() -> bool:
        try:
            table = win32_mod.process_table()
        except Exception:
            return False
        if me not in table:
            return False
        line[:] = [(pid, table[pid].created)
                   for pid in discover_mod.ancestry(me, table)]
        return True

    if not _wait_until(walked, seconds):
        return False
    pids = [pid for pid, _created in line]
    if session_pid not in pids:
        return True
    links = line[:pids.index(session_pid)]
    return _wait_until(lambda: not all(_alive(pid, created) for pid, created in links),
                       deadline - time.time())


def _wait_until(done, seconds: float, poll: float = 0.1) -> bool:
    """Whether `done()` comes true within `seconds`, asking every `poll`."""
    deadline = time.time() + seconds
    while not done():
        if time.time() > deadline:
            return False
        time.sleep(poll)
    return True


def _wait_until_gone(pid: int, created: float, seconds: float) -> bool:
    """Whether `pid` is gone within `seconds`."""
    return _wait_until(lambda: not _alive(pid, created), seconds)


def _alive(pid: int, created: float) -> bool:
    """Whether `pid` is still the process it was - pids are reused.

    discover.same_process: only a missing process counts as gone, and any
    other failure to look reads as alive, which at worst runs out the wait
    and types nothing.
    """
    return discover_mod.same_process(pid, created)


class _KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bKeyDown", w.BOOL), ("wRepeatCount", w.WORD),
                ("wVirtualKeyCode", w.WORD), ("wVirtualScanCode", w.WORD),
                ("uChar", w.WCHAR), ("dwControlKeyState", w.DWORD)]


class _EVENT(ctypes.Union):
    _fields_ = [("KeyEvent", _KEY_EVENT_RECORD), ("_pad", ctypes.c_byte * 16)]


class _INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", w.WORD), ("Event", _EVENT)]


_k32.CreateFileW.restype = w.HANDLE
_k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD,
                             w.DWORD, w.HANDLE]
_k32.WriteConsoleInputW.argtypes = [w.HANDLE, ctypes.POINTER(_INPUT_RECORD),
                                    w.DWORD, ctypes.POINTER(w.DWORD)]
# Takes one WCHAR, not a string: undeclared, ctypes passes a pointer and every
# letter comes back -1. Returns a SHORT: virtual key in the low byte, shift
# state in the high.
win32_mod._u32.VkKeyScanW.argtypes = [ctypes.c_wchar]
win32_mod._u32.VkKeyScanW.restype = ctypes.c_short


def type_into_console(shell_pid: int, text: str) -> None:
    """Put `text` and Enter into the input buffer of `shell_pid`'s console.

    Verified against a real Windows Terminal tab: the shell ran it, and no
    window took focus. It queues behind anything already in the buffer, which
    is why it is only ever called once the session reading that buffer is gone.
    """
    _write_input(shell_pid, _key_records(text) + _key_records("{Enter}"))


def send_keys(pid: int, keys, created: float | None = None) -> None:
    """Write an agent's quit keys (`agents.Agent.quit_keys`) into `pid`'s
    console input, one at a time - see KEY_PAUSE_SECONDS.

    Given its `created` time, it stops once `pid` is no longer that process:
    an idle Codex quits on the first of its two Ctrl+C (measured, 0.162.1),
    and attaching to a console that has gone fails, which read as a quit
    that did not work."""
    for i, key in enumerate(keys):
        if i:
            time.sleep(KEY_PAUSE_SECONDS)
            if created is not None and not _alive(pid, created):
                return
        _write_input(pid, _key_records(key))


def _key_records(key: str) -> list:
    """Key-down and key-up records for `key`: text, `{Enter}`, or `{Ctrl}x` -
    the notation `agents.Agent.quit_keys` is written in."""
    if key == "{Enter}":
        presses = [("\r", 0x0D, 0)]
    elif key.startswith("{Ctrl}"):
        letter = key[len("{Ctrl}"):].upper()
        # The control character itself, as a keyboard sends it.
        presses = [(chr(ord(letter) - 0x40), ord(letter), 0x0008)]  # LEFT_CTRL
    else:
        presses = []
        for ch in key:
            scan = win32_mod._u32.VkKeyScanW(ch)
            shift = 0x0010 if (scan >> 8) & 1 else 0  # SHIFT_PRESSED
            presses.append((ch, scan & 0xFF, shift))
    records = []
    for ch, vk, state in presses:
        for down in (True, False):
            rec = _INPUT_RECORD()
            rec.EventType = 0x0001  # KEY_EVENT
            event = rec.Event.KeyEvent
            event.bKeyDown = down
            event.wRepeatCount = 1
            event.wVirtualKeyCode = vk
            event.uChar = ch
            event.dwControlKeyState = state
            records.append(rec)
    return records


def _write_input(pid: int, records: list) -> None:
    """Write `records` into the input buffer of `pid`'s console."""
    _k32.FreeConsole()
    if not _k32.AttachConsole(pid):
        raise OSError(f"AttachConsole failed ({ctypes.get_last_error()})")
    try:
        handle = _k32.CreateFileW("CONIN$", 0xC0000000, 0x3, None, 3, 0, None)
        if handle in (None, w.HANDLE(-1).value):
            raise OSError(f"CONIN$ could not be opened ({ctypes.get_last_error()})")
        try:
            buf = (_INPUT_RECORD * len(records))(*records)
            written = w.DWORD()
            if not _k32.WriteConsoleInputW(handle, buf, len(records),
                                           ctypes.byref(written)):
                raise OSError(f"WriteConsoleInputW failed "
                              f"({ctypes.get_last_error()})")
        finally:
            _k32.CloseHandle(handle)
    finally:
        _k32.FreeConsole()
