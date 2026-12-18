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
  marker - its shell's own (paths.shell_marker). The marker is armed before
  the session ends, and the loop takes it the moment the agent exits.
- A tab started by hand is a plain shell, which just drops to its prompt. The
  marker is still there, so the helper knows nothing took it, removes it, and
  brings the session back into that shell (bring_back_into_shell): the
  launcher, run by a line written into the shell's console input buffer.
  Written, not typed: it needs no focus and cannot land in any other window.
  The tab is upgraded to the loop by it, as `restart <repo>` upgrades one.

Telling the two apart by what happened to the marker (taken_by_loop), rather
than by reading the shell's command line, is also right for a hand tab that
an earlier restart upgraded to the loop without its command line showing it.

A loop launched before 2026-10-01 is refused (discover.RETIRED): it reads
only its directory's marker, which every tab there shares, and the oldest
replays how its tab was launched whatever the marker says. Reopening the tab
replaces it.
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
from . import deploy as deploy_mod
from . import discover as discover_mod
from . import paths as paths_mod
from . import pwsh
from . import win32 as win32_mod
from .deploy import RESTART_MARKER_TTL_SECONDS
from .paths import log_path, shell_marker, stamped, write_atomic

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

# The same for a v1 loop, which reads a request and only then deletes it: a
# delete here that lands between the two leaves the loop running a request
# this side then brings back as well, typing into the session it started.
# A v1 loop has the request well inside this unless its PowerShell stalls,
# so only a v1 tab left at its prompt pays the wait.
V1_GRACE_SECONDS = 10.0


def grace_for(loop: str) -> float:
    """How long a tab running `loop` (discover.loop_version) gets to take
    its request before the caller concludes nothing will."""
    return V1_GRACE_SECONDS if loop == discover_mod.V1 else LOOP_GRACE_SECONDS

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


def retired(cwd: str) -> list:
    """What to say about a tab whose loop is discover.RETIRED, line by line."""
    return [f"{cwd}'s tab runs a loop from before 2026-10-01, which reloaded no "
            "longer drives:",
            "    it reads a request meant for any tab in its directory, and may "
            "replay how it was launched",
            "    instead of what was asked. Quit it, close the tab and reopen it "
            f"(`reloaded open {paths_mod.tab_title(cwd)}`);",
            "    the new tab restarts in place. Nothing was restarted."]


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

    # Its command line, read once: which loop the tab runs. Unreadable reads
    # as a hand-started tab, as everywhere (discover.loop_version).
    loop = discover_mod.version_of(found.command)
    if loop == discover_mod.RETIRED:
        for line in retired(cwd):
            say(line)
        return 1
    # Checked before anything is ended: a loop tab needs no shell of ours, but
    # a plain one has to be something the launcher can be written into.
    # Ending a session under, say, cmd.exe would leave it at a prompt that
    # cannot parse what the helper writes.
    if loop == discover_mod.HAND and found.name.lower() not in SHELLS:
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

    # Addressed to this tab's shell, whatever it runs: every loop reads its
    # own marker (v1 before its directory's, v2 alone), and for a plain shell
    # only the helper looks. No sibling in the directory can take it.
    #
    # The command, not just a flag: a loop runs it in place of the one its
    # tab was launched with (deploy.restart_loop), so a looping tab comes back
    # to this conversation too. Written whole: a loop that took a half-written
    # one would run part of a command.
    marker = shell_marker(shell.pid)
    write_atomic(marker, command.encode("utf-8"))
    try:
        _spawn_helper(session, shell, kind, command, marker, cwd, loop)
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


def _spawn_helper(session, shell, kind: str, command: str, marker,
                  cwd: str, loop: str) -> None:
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
            kind, command, str(marker), cwd, loop)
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
    return [sys.executable, "-u", "-c", paths_mod.bootstrap(
        paths_mod.package_dir(),
        f"from reloaded.relaunch import bring_back; bring_back(*{call!r})")]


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
               marker: str, cwd: str, loop: str, record: str = "") -> None:
    """The helper: have the session quit, then see it back into its tab.

    Runs detached, so it prints to the log rather than to anyone - and leaves
    how it ended in `record`, for the next `/relaunch` here (report_earlier).
    "ok" means it did its part: handed the session to its loop, or wrote the
    launcher into its shell. Whether that then starts is not something it
    watches.
    """
    try:
        status, said = _bring_back(session_pid, session_created, shell_pid,
                                   shell_created, kind, command,
                                   pathlib.Path(marker), cwd, loop)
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
                command, marker_path, cwd, loop):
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
        write_atomic(marker_path, command.encode("utf-8"))
        try:
            _end(discover_mod._ps().Process(session_pid), session_created)
        except Exception as exc:
            _note(f"could not end pid {session_pid}: {exc}")
        if not _wait_until_gone(session_pid, session_created, EXIT_WAIT_SECONDS):
            marker_path.unlink(missing_ok=True)
            return "failed", (f"pid {session_pid} did not end - nothing "
                              "written to its tab")

    if taken_by_loop(marker_path, _note, grace_for(loop)):
        return "ok", f"pid {session_pid} ended; its tab's loop is bringing it back"

    # Nobody took it, so this is a plain shell sitting at its prompt.
    if not _alive(shell_pid, shell_created):
        return "failed", (f"pid {session_pid} ended, but its shell (pid "
                          f"{shell_pid}) went with it - reopen it by hand")
    try:
        bring_back_into_shell(shell_pid, shell_created, cwd, kind, command)
    except AlreadyBack as exc:
        return "ok", f"pid {session_pid} ended; {exc}"
    except (NotBroughtBack, OSError) as exc:
        return "failed", f"pid {session_pid} ended, but {exc}"
    return "ok", f"pid {session_pid} ended; started `{command}` in its tab"


def taken_by_loop(marker, say=print, grace: float = LOOP_GRACE_SECONDS) -> bool:
    """Whether the tab's loop took `marker`, the request armed for a session
    that has now ended - or nothing did, and the session has to be brought
    back into its shell.

    A loop takes it on the line after its agent returns, so it is given
    `grace` (grace_for). Then the unlink decides, not the check before it: a
    v2 loop takes a request by renaming it, and a rename and a delete of one
    name cannot both succeed - so either the loop has it, or it is removed
    here and no loop will run it. (A v1 loop reads and then deletes, and can
    still be between the two; bring_back_into_shell checks for an agent it
    started before writing anything.)

    One that will not delete is still there, so nothing took it. It expires
    on its own; the tab would not, so the session is brought back anyway.
    """
    _wait_until(lambda: not marker.exists(), grace)
    try:
        marker.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        say(f"could not remove the restart marker ({exc}); it expires in "
            f"{RESTART_MARKER_TTL_SECONDS // 60} min")
    return False


class NotBroughtBack(Exception):
    """Why a session could not be brought back into its shell."""


class ShellGone(NotBroughtBack):
    """The shell is gone - with its tab, as a closed tab takes its shell."""


class AlreadyBack(Exception):
    """The shell is already running an agent - its loop's, which took the
    request after all - so nothing was written into it."""


def run_script_line(path) -> str:
    """The line that runs the launcher at `path` in a shell's prompt.

    As a script block made from the file's text, not `& '<path>'`: a script
    file is refused under the Restricted and AllSigned execution policies,
    which leave a typed command alone, and `exit` in a script file leaves
    only the script - `down`'s stop would leave the tab at its prompt rather
    than closed. Measured, pwsh 7 and Windows PowerShell 5.1: from a script
    block, `exit` ends the shell, and the loop's labels hold. The file is
    written with a byte-order mark, which `ReadAllText` honours.
    """
    return f"& ([scriptblock]::Create([IO.File]::ReadAllText({pwsh.literal(str(path))})))"


def bring_back_into_shell(shell_pid: int, shell_created: float, cwd: str, kind: str,
                          command: str, *, size_bytes: int = 0, typist=None) -> None:
    """Bring a session back into the hand-started shell it ran in, now at its
    prompt: the one way, for `restart <repo>` and `/relaunch` alike.

    The launcher (deploy.relaunch_script) running `command` is written to a
    file of this shell's (paths.relaunch_script_path) and run by one short
    line written into the shell's console input (run_script_line) - no
    focus needed, and nowhere else it can land. The tab is upgraded to the
    loop by it: from the next restart on it comes back by itself.

    Written with a byte-order mark: Windows PowerShell 5.1 reads a file
    without one in the ANSI code page, and everything non-ASCII in it - a
    captured command's arguments, a marker path under a home directory with
    an accent - came back mangled (measured).

    Refused (NotBroughtBack) unless the shell is still the process it was -
    pids are reused - and is PowerShell, which is what the launcher is. Not
    written (AlreadyBack) into a shell already running an agent: its loop
    took the request after all, and the line would land in that session.

    `typist` writes the line; type_into_console by default. That detaches
    the process calling it from its own console, which only a helper with
    none worth keeping can afford: a command someone is reading passes
    type_from_outside.
    """
    try:
        table = win32_mod.process_table()
    except Exception as exc:
        raise NotBroughtBack(f"the process table could not be read ({exc})") from exc
    entry = table.get(shell_pid)
    if entry is None or not discover_mod.same_start(entry.created, shell_created):
        raise ShellGone(f"its shell (pid {shell_pid}) is gone - reopen it by hand")
    if entry.name.lower() not in SHELLS:
        raise NotBroughtBack(f"its shell (pid {shell_pid}) is {entry.name}, not "
                             "PowerShell - start it again by hand")
    agents = {agent.process for agent in agents_mod.AGENTS.values()}
    if any(p.ppid == shell_pid and p.name.lower() in agents for p in table.values()):
        raise AlreadyBack("its tab's loop is bringing it back")
    path = paths_mod.relaunch_script_path(shell_pid)
    path.write_text(deploy_mod.relaunch_script(cwd, size_bytes, kind, command),
                    encoding="utf-8-sig")
    (typist or type_into_console)(shell_pid, run_script_line(path))


def type_from_outside(shell_pid: int, text: str) -> None:
    """type_into_console, from a short-lived windowless process of its own.

    Attaching to the shell's console means freeing this process's first, and
    nothing gives it back: `restart <repo>` doing it itself would print the
    rest of its report to no console. The child has a windowless console of
    its own to lose. Waited for, and an error it raised is raised here.
    """
    argv = [sys.executable, "-u", "-c", paths_mod.bootstrap(
        paths_mod.package_dir(),
        f"from reloaded.relaunch import type_into_console; "
        f"type_into_console({shell_pid!r}, {text!r})")]
    proc = subprocess.Popen(argv, creationflags=0x08000000,  # CREATE_NO_WINDOW
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, close_fds=True)
    try:
        _out, err = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
        raise OSError("writing into the shell's console did not finish") from None
    if proc.returncode != 0:
        lines = (err or b"").decode("utf-8", "replace").strip().splitlines()
        raise OSError(lines[-1] if lines else f"exited {proc.returncode}")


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
