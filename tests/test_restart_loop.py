"""The launcher's relaunch loop, exercised as PowerShell rather than as text.

Every other test of `launcher_command` asserts on the string. That is enough
for a flat list of statements. This is the first construct in it with control
flow, and a string match cannot tell a loop that runs twice from one that never
stops, nor a guard that fires from one that is merely present. So these run the
real command in a real shell, with a stub on PATH standing in for `claude`.

Every test here runs under each installed PowerShell (conftest's `shell_exe`):
pwsh 7, and Windows PowerShell 5.1, pwsh.shell_executable's fallback. A
tab keeps the shell it was opened with, so the loop has to hold in both.
"""
from __future__ import annotations

import os
import pathlib
import json
import subprocess
import sys
import time

import pytest

import reloaded.deploy as deploy_mod
import reloaded.parked as parked_mod
import reloaded.paths as paths_mod
import reloaded.pwsh as pwsh_mod
from reloaded.deploy import (
    RESTART_MARKER_TTL_SECONDS,
    launcher_command,
    new_tab_args,
)

CWD = r"C:\repos\stub-repo"


def _own_marker() -> str:
    """The PowerShell expression naming the running shell's own marker -
    built from paths.shell_marker_parts, the one spelling the loop and
    Python share."""
    head, tail = paths_mod.shell_marker_parts()
    return f"({pwsh_mod.literal(str(head))} + $PID + {pwsh_mod.literal(str(tail))})"


def _own_marker_prelude(pending: pathlib.Path) -> str:
    """PowerShell, run in the tab's shell ahead of its launcher, that moves
    `pending` to that shell's own marker. Its pid is not known before the
    shell starts; a move keeps the file's write time, so its age too."""
    return (f"if (Test-Path -LiteralPath {pwsh_mod.literal(str(pending))}) {{ Move-Item -LiteralPath "
            f"{pwsh_mod.literal(str(pending))} -Destination {_own_marker()} }}; ")


@pytest.fixture
def run_launcher(monkeypatch, tmp_path, shell_exe):
    """Run the real launcher command with `claude` stubbed, in `shell_exe`.

    The stub appends a line per invocation, so the return value is the number
    of times the loop actually launched a session. A marker given is the
    shell's own (paths.shell_marker), the only one the loop reads.

    Every run is of the exact string wt is handed, put back through wt's
    documented unescape: what the shell of a real tab receives. And every
    run's state directory is spelt like the loop itself - found by review, the
    loop's text was once split at its first `while ($true)`, which a home
    directory can spell.
    """
    state = tmp_path / "while ($true)"
    state.mkdir()
    monkeypatch.setattr(paths_mod, "restart_marker_dir", lambda: state)
    pending = tmp_path / "pending.request"
    # Where the loop looks for this directory's conversations: none, unless a
    # test files one.
    monkeypatch.setattr(deploy_mod.agents_mod, "conversations_dir",
                        lambda kind, cwd: str(tmp_path / "conversations"))

    tally = tmp_path / "runs.txt"
    stub = tmp_path / "claude.cmd"
    # A .cmd on PATH is what `claude` resolves to for a shell, and it needs no
    # interpreter of its own. `>>` appends, so the tally counts every launch.
    stub.write_text(f"@echo run>>{tally}\r\n", encoding="ascii")
    monkeypatch.setenv("PATH", str(tmp_path) + ";" + str(pathlib.Path().cwd()))

    def _run(*, marker_body: str | None = None, marker_age_seconds: float = 0.0,
             answers: str = "", after: str = "", parked: bool = False,
             before: str = "", **launch):
        if tally.exists():
            tally.unlink()
        if marker_body is not None:
            pending.write_text(marker_body, encoding="utf-8")
            if marker_age_seconds:
                old = time.time() - marker_age_seconds
                os.utime(pending, (old, old))
        cmd = new_tab_args(CWD, launcher_command(CWD, 0, 0, parked=parked, **launch))[-1]
        cmd = _own_marker_prelude(pending) + before + cmd.replace("\\;", ";") + after
        # The tab's answers when its session ends (deploy.ended_prompt); end
        # of input hands the shell back, so the launcher finishes.
        proc = subprocess.run([shell_exe, "-NoProfile", "-Command", cmd],
                              input=answers, capture_output=True, text=True,
                              timeout=60, cwd=str(tmp_path))
        runs = len(tally.read_text(encoding="ascii").split()) if tally.exists() else 0
        head, tail = paths_mod.shell_marker_parts()
        left = bool(list(state.glob(f"{pathlib.Path(head).name}*{tail}*")))
        return runs, left, proc

    _run.shell, _run.tally = shell_exe, tally
    return _run


# How each installer leaves the agent's file (measured): Claude Code's
# overwrites it, a new write time; Codex's extracts a new release, a new
# creation time and the build's old write time.
#
# Codex's needs a creation time, which os.utime cannot set, so a few lines
# of Python call SetFileTime: a Python start where a nested PowerShell to do
# the same cost most of two seconds a run (#104).
_SET_FILE_TIME = '''\
import ctypes, sys, time
from ctypes import wintypes
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
def stamp(t):
    n = int((t + 11644473600) * 10_000_000)
    return ctypes.byref(wintypes.FILETIME(n & 0xFFFFFFFF, n >> 32))
now = time.time()
h = k32.CreateFileW(sys.argv[1], 0x0100, 7, None, 3, 0x80, None)  # FILE_WRITE_ATTRIBUTES
if h in (None, wintypes.HANDLE(-1).value):
    sys.exit("open failed: %d" % ctypes.get_last_error())
ok = k32.SetFileTime(wintypes.HANDLE(h), stamp(now), None, stamp(now - 3 * 86400))
k32.CloseHandle(wintypes.HANDLE(h))
sys.exit(0 if ok else "SetFileTime failed: %d" % ctypes.get_last_error())
'''


def _reinstall(installer: str, tmp_path) -> str:
    """The batch line that reinstalls the stub running it as `installer`
    would."""
    if installer == "claude":
        return 'copy /b "%~f0"+,, "%~f0" >nul'
    script = tmp_path / "set_file_time.py"
    script.write_text(_SET_FILE_TIME, encoding="utf-8")
    return f'"{sys.executable}" -I "{script}" "%~f0"'



@pytest.mark.parametrize("installer", ["claude", "codex"])
def test_a_session_that_updated_its_agent_starts_again_unasked(run_launcher, tmp_path,
                                                               installer):
    """Codex installs its update and exits saying to restart it. The stub's
    first run reinstalls itself the way `installer` would, and the tab starts
    the session again without waiting for an Enter; the next end asks."""
    flag = tmp_path / "updated.flag"
    stub = tmp_path / "claude.cmd"
    stub.write_text(
        f"@echo run>>{tmp_path / 'runs.txt'}\r\n"
        f'@if not exist "{flag}" (echo.>"{flag}" & {_reinstall(installer, tmp_path)})\r\n'
        # Exit 1 would read as a resume with nothing to resume, and the
        # loop's new-conversation fallback would add a run of its own.
        "@exit /b 0\r\n",
        encoding="ascii")
    runs, _m, proc = run_launcher()
    assert runs == 2, proc.stderr
    assert proc.stdout.count("claude was updated; starting stub-repo again") == 1
    assert proc.stdout.count("ended. Enter starts it again") == 1
    if installer == "codex":
        # The reinstall really kept the build's old write time: a SetFileTime
        # that failed would leave the write time new, and pass as Claude's.
        assert stub.stat().st_mtime < time.time() - 86400


def test_an_install_dated_in_the_future_is_no_update(run_launcher, tmp_path):
    """A file dated ahead of the clock would pass "installed since the session
    started, and recently" on every exit until the clock caught up."""
    stub = tmp_path / "claude.cmd"
    stub.write_text(f"@echo run>>{tmp_path / 'runs.txt'}\r\n@exit /b 0\r\n",
                    encoding="ascii")
    # Dated ahead before the run rather than by the stub during it: the loop
    # reads the time only once the session has ended, so it sees the same
    # file either way, and no second process has to start mid-run.
    ahead = time.time() + 86400
    os.utime(stub, (ahead, ahead))
    runs, _m, proc = run_launcher()
    assert runs == 1, proc.stderr
    assert "was updated" not in proc.stdout
    # The stub really was dated ahead: a touch that failed would pass the above.
    assert (tmp_path / "claude.cmd").stat().st_mtime > time.time() + 3600


def test_a_typed_command_runs_once_in_the_session_s_place(run_launcher):
    """With no request the session runs once and the tab waits. A command typed
    there - relaunch's helper types a resume, and a teardown resend's `/exit`
    can land there as text - runs in its place, and the tab waits again.

    Neither end is an update. The stub is written moments before the run, well
    within the updated-agent window but before the session started; and what
    ran next was not the agent, so the install the typed command makes says
    nothing about why it ended."""
    touch = "(Get-Item -LiteralPath (Get-Command claude).Source).LastWriteTime=Get-Date; 'typed-ran'"
    runs, left, proc = run_launcher(answers=touch + "\n", after="; 'AFTER'")
    assert runs == 1, proc.stderr
    assert not left
    # Once as the typed line echoed back, once as its output.
    assert proc.stdout.splitlines().count("typed-ran") == 1, proc.stdout
    assert proc.stdout.count("ended. Enter starts it again") == 2
    assert "was updated" not in proc.stdout
    assert "AFTER" in proc.stdout


def _record():
    path = paths_mod.parked_record(CWD, "claude", create=False)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_park_records_the_tab_and_ignores_anything_but_enter(run_launcher):
    """Typed at the ended prompt, `P` is not run: the shell records the tab -
    its directory, kind, the agent command it takes back (not one typed
    earlier), and itself - and asks again under a prompt that says it is
    parked. Keystrokes meant for another window - a teardown's `/exit`, typing
    in a window that took the focus - must not start the session and take the
    conversation back. End of input leaves it parked."""
    runs, _m, proc = run_launcher(answers="'typed-ran'\np\n/exit\nhello\n")  # either case
    assert runs == 1, proc.stderr
    assert proc.stdout.splitlines().count("typed-ran") == 1, proc.stdout
    assert proc.stdout.count("stub-repo is parked") == 3
    assert "[P] parks it" in proc.stdout
    record = _record()
    assert record is not None, proc.stderr
    assert record["cwd"] == CWD and record["agent"] == "claude"
    assert record["command"].startswith("claude ")
    assert record["shell_pid"] > 0 and record["shell_created"] > 0
    assert [r.key for r in parked_mod.load_all()] == [(paths_mod.norm(CWD), "claude")]


def test_enter_takes_a_parked_tab_back(run_launcher):
    """With the agent, as a restored tab would - not with the command typed
    before it was parked."""
    runs, _m, proc = run_launcher(answers="'typed-ran'\nP\n\n")
    assert runs == 2, proc.stderr
    assert proc.stdout.splitlines().count("typed-ran") == 1, proc.stdout
    assert _record() is None


def test_a_tab_opened_parked_starts_its_session_on_enter(run_launcher):
    runs, _m, proc = run_launcher(parked=True, answers="\n")
    assert runs == 1, proc.stderr
    assert _record() is None


def test_park_records_a_marker_s_exact_resume(run_launcher):
    runs, _m, proc = run_launcher(marker_body="claude --resume abc-123", answers="P\n")
    assert runs == 2, proc.stderr
    assert _record()["command"] == "claude --resume abc-123"


def test_a_park_that_cannot_be_recorded_leaves_the_tab_unparked(run_launcher):
    """A tab that reads as parked with no record is one a restore starts."""
    path = paths_mod.parked_record(CWD, "claude")
    path.write_text("{}", encoding="utf-8")
    with path.open():  # held open, the record cannot be moved into its place
        runs, _m, proc = run_launcher(answers="P\n\n")
    assert "could not park this tab" in proc.stdout
    assert "stub-repo is parked" not in proc.stdout
    assert runs == 2, proc.stderr


def test_a_parked_tab_is_open_exactly_while_its_shell_runs(run_launcher, tmp_path,
                                                           real_processes):
    """A restore reopens a parked tab waiting, with no session, and its new
    shell records itself: the one that parked it is gone. The record names
    that shell by pid and PowerShell's StartTime; parked.is_open checks them
    against the kernel's process list. Measured here rather than assumed: the
    two clocks have to agree."""
    from reloaded import win32

    cmd = launcher_command(CWD, 0, 0, parked=True)
    proc = subprocess.Popen([run_launcher.shell, "-NoProfile", "-Command", cmd], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            cwd=str(tmp_path))
    try:
        deadline = time.time() + 30
        while _record() is None and time.time() < deadline:
            time.sleep(0.2)
        [record] = parked_mod.load_all()
        assert record.shell_pid == proc.pid
        assert parked_mod.is_open(record, win32.process_table())
    finally:
        out, _err = proc.communicate(timeout=30)
    # The kernel's list can still hold a process whose exit has been reported:
    # seen once, on CI.
    deadline = time.time() + 10
    while parked_mod.is_open(record, win32.process_table()):
        assert time.time() < deadline, "its shell ended, and it still reads as open"
        time.sleep(0.05)
    assert "stub-repo is parked" in out
    assert not run_launcher.tally.exists(), "a session was started"


def test_a_typed_command_is_restarted_by_a_marker(run_launcher, tmp_path):
    """Found by review: run outside the loop, a typed agent ignored the
    restart marker `restart <repo>` armed, and the restart failed with the
    tab still open. The stub stands in for an agent typed at the prompt that
    `restart` then asks to quit: it files the shell's own marker on its first
    run, and the loop brings it back."""
    tally = tmp_path / "runs.txt"
    (tmp_path / "typed.ps1").write_text(
        f"Add-Content -LiteralPath {pwsh_mod.literal(str(tally))} 'typed'\n"
        f"if (-not (Test-Path '{tmp_path}\\filed')) {{\n"
        f"  New-Item '{tmp_path}\\filed' | Out-Null\n"
        f"  Set-Content -LiteralPath {_own_marker()} 'restart'\n"
        f"}}\n", encoding="utf-8")

    _runs, _m, proc = run_launcher(answers="typed\n")

    # The session, the typed command, then the marker's restart - of the
    # tab's own invocation, as a `restart` marker asks.
    assert tally.read_text(encoding="utf-8").split() == ["run", "typed", "run"], proc.stderr


def test_down_s_stop_overwrites_a_restart_left_armed(run_launcher, tmp_path):
    """`down` writes `stop` into the shell's marker before quitting its
    session, and the tab closes as tabs always did - an Enter cannot start
    the session again under the teardown that is closing it.

    Found by review: a `restart` that timed out leaves its marker armed, and a
    `down` right after would have had the session restarted under it. The stop
    is written into the same file, over it. A PowerShell stub runs in the
    loop's own process, so its `$PID` is the loop shell's."""
    tally = tmp_path / "runs.txt"
    (tmp_path / "claude.cmd").unlink()
    (tmp_path / "claude.ps1").write_text(
        f"Add-Content -LiteralPath {pwsh_mod.literal(str(tally))} 'run'\n"
        f"Set-Content -NoNewline -LiteralPath {_own_marker()} 'stop'\n",
        encoding="utf-8")

    runs, left, proc = run_launcher(marker_body="restart", answers="\n", after="; 'AFTER'")

    assert runs == 1, proc.stderr
    assert "AFTER" not in proc.stdout, "the tab waited instead of closing"
    assert not left, "a stop is read once"


def test_a_stale_marker_is_discarded_and_enter_starts_the_session(run_launcher, tmp_path):
    """A restart that never reached its tab leaves a marker; hours later the
    user quits by hand and must not have it come back. The tab waits instead,
    and each Enter starts the session again - not the stale command. Found by
    review: that was already in `$rlNext` when the loop refused it, and Enter
    then ran a conversation nobody had asked for."""
    tally = tmp_path / "runs.txt"
    (tmp_path / "other.cmd").write_text(f"@echo other>>{tally}\r\n", encoding="ascii")

    _runs, left, proc = run_launcher(marker_body="other --resume OTHER",
                                     marker_age_seconds=RESTART_MARKER_TTL_SECONDS + 60,
                                     answers="\n\n")

    assert tally.read_text(encoding="ascii").split() == ["run"] * 3, proc.stderr
    assert not left, "a stale marker must still be cleaned up"


def test_an_old_stop_is_not_obeyed(run_launcher):
    """A holdout `down` gave up on keeps its tab when the user quits it later."""
    runs, left, proc = run_launcher(marker_body="stop", marker_age_seconds=600,
                                    after="; 'AFTER'")

    assert runs == 1 and "AFTER" in proc.stdout, proc.stderr
    assert not left


def test_enter_brings_back_the_command_that_last_ran(run_launcher, tmp_path):
    """`restart --self` writes its exact resume command into the marker. The
    tab's own invocation is how it was first launched - replayed, it brought
    back the directory's latest conversation, an empty one, or Claude Code's
    picker - so the restart runs the command instead, once, and Enter after it
    brings that conversation back too."""
    tally = tmp_path / "runs.txt"
    (tmp_path / "resume-exact.cmd").write_text(f"@echo exact>>{tally}\r\n",
                                               encoding="ascii")

    _runs, left, proc = run_launcher(marker_body="resume-exact --resume 0673eda5",
                                     answers="\n")

    # Once from the marker, which is consumed; once more for the Enter.
    assert tally.read_text(encoding="ascii").split() == ["run", "exact", "exact"], proc.stderr
    assert not left


@pytest.mark.parametrize("command, launches", [
    ("claude --continue", ["--resume 0673eda5", "--continue", "--continue"]),
    # One that names its conversation keeps to it.
    ("claude --resume 11111111", ["--resume 0673eda5"] * 3),
])
def test_a_tab_opens_the_conversation_saved_then_follows_the_latest(
        run_launcher, tmp_path, command, launches):
    """By a restart request, and by Enter. At first the latest may be another
    session's; later it is this tab's own, after a `/clear` too."""
    (tmp_path / "conversations").mkdir()
    (tmp_path / "conversations" / "one.jsonl").touch()
    said = tmp_path / "said.txt"
    (tmp_path / "claude.cmd").write_text(f"@echo %*>>{said}\r\n", encoding="ascii")

    _runs, _left, proc = run_launcher(marker_body="restart", answers="\n",
                                      command=command, session_id="0673eda5")

    assert said.read_text(encoding="ascii").splitlines() == launches, proc.stderr


def test_a_fresh_marker_relaunches_the_session_in_place(run_launcher):
    """The whole point: the tab does not close and reopen, it runs claude
    again inside the shell it already had. And the marker is consumed, so the
    next exit is final: left behind, one restart request would relaunch the
    session forever.

    Production does not pass -NoProfile, and PowerShell resolves an
    unqualified name to a function before an executable, so a profile can
    wrap `claude`. The one here ends in a `break`, which binds to whatever
    loop called it: were the session run straight in the tab's loop, that
    would end it with the marker unread."""
    runs, marker_left, proc = run_launcher(
        marker_body="restart", before="function claude { & claude.cmd @args; break }; ")
    assert runs == 2, proc.stderr
    assert not marker_left, proc.stderr


def test_a_request_taken_earlier_and_left_over_does_not_block_the_next(run_launcher,
                                                                      tmp_path):
    """A taken request that could not be deleted is in the way of the
    rename that takes the next one."""
    leftover = tmp_path / "pending.taken"
    leftover.write_text("old", encoding="utf-8")

    runs, left, proc = run_launcher(marker_body="restart", before=(
        f"Move-Item -LiteralPath {pwsh_mod.literal(str(leftover))} -Destination ({_own_marker()} + '.taken'); "))

    assert runs == 2, proc.stderr
    assert not left


def test_a_typed_command_cannot_overwrite_the_loop_s_variables(run_launcher, tmp_path):
    """It runs in a scope of its own: `$rlOwn` pointed elsewhere would make
    every later request go unread. Typed inline - a script file would get a
    scope of its own either way."""
    tally = tmp_path / "runs.txt"
    typed = (f"$rlOwn='{tmp_path}\\elsewhere'; Set-Content -LiteralPath "
             f"{_own_marker()} 'restart'")

    runs, _m, proc = run_launcher(answers=typed + "\n")

    # The session, then (after the typed command) the restart it filed.
    assert tally.read_text(encoding="ascii").split() == ["run", "run"], proc.stderr
    assert runs == 2


def test_a_typed_loop_keyword_ends_its_pass_only(run_launcher):
    """Unlabeled, it would bind to the run loop: `continue` ran `continue`
    again forever, and `break` skipped the request below it."""
    runs, _m, proc = run_launcher(answers="continue\nbreak\n", after="; 'AFTER'")

    assert runs == 1, proc.stderr
    assert proc.stdout.count("ended. Enter starts it again") == 3
    assert "AFTER" in proc.stdout


def test_a_restart_after_an_exact_resume_that_updated_starts_again(run_launcher,
                                                                    tmp_path):
    """`restart --self` handed the tab an exact resume; that session then
    updated its agent and quit. It is the agent - `$rlAgent` says so - so it
    starts again unasked, with the same command."""
    tally = tmp_path / "runs.txt"
    flag = tmp_path / "updated.flag"
    (tmp_path / "claude.cmd").write_text(
        f"@echo %*>>{tally}\r\n"
        f'@if "%1"=="--resume" if not exist "{flag}" (echo.>"{flag}" & {_reinstall("claude", tmp_path)})\r\n'
        "@exit /b 0\r\n", encoding="ascii")

    _runs, _m, proc = run_launcher(marker_body="claude --resume abc-123")

    lines = tally.read_text(encoding="ascii").splitlines()
    assert lines[1:] == ["--resume abc-123", "--resume abc-123"], (lines, proc.stderr)
    assert proc.stdout.count("claude was updated") == 1


@pytest.mark.parametrize("shell_exe", ["powershell"], indirect=True)
def test_a_marker_command_is_read_as_utf8(run_launcher, tmp_path):
    """Python writes the marker as BOM-less UTF-8, and Windows PowerShell 5.1 -
    the fallback shell - reads such a file in the ANSI code page unless told
    otherwise, mangling a non-ASCII path or name. Run under 5.1 alone because
    pwsh 7 defaults to UTF-8 and would pass either way. What the shell read is
    written back by PowerShell itself, so no console re-encoding intervenes."""
    out = tmp_path / "read.txt"

    run_launcher(marker_body=(f"Set-Content -LiteralPath {pwsh_mod.literal(str(out))} "
                              "-Value 'café' -Encoding UTF8"))

    assert out.read_text(encoding="utf-8-sig").strip() == "café"


def test_no_loop_semicolon_reaches_wt_unescaped():
    """wt treats `;` as a subcommand separator inside an argument. The loop
    added ten semicolons to a command that had four; one left raw tears the
    launcher into fragments and the tab runs something else entirely.

    Asserted on the argument itself rather than by round-tripping it: escaping
    and then unescaping proves nothing, because unescaping a string that was
    never escaped returns it unchanged. Verified by mutation — with _wt_escape
    stubbed to `return s`, a round-trip version of this test still passed.
    """
    arg = new_tab_args(CWD, launcher_command(CWD, 0, 0))[-1]
    raw = [i for i, ch in enumerate(arg) if ch == ";" and (i == 0 or arg[i - 1] != "\\")]
    assert raw == [], f"{len(raw)} unescaped semicolon(s) in the wt argument"


def test_a_marker_that_cannot_be_taken_does_not_spin_forever(run_launcher, tmp_path):
    """A request read but left on disk is found again, still fresh, after
    every pass: the tab relaunches the agent in a tight loop forever.

    Reproduced with a non-empty directory at the marker path, which no
    delete without recursion removes; a locked or ACL-protected file does the
    same. The loop takes a request by renaming it first, so one it cannot
    take is no request at all.
    """
    runs, _left, proc = run_launcher(before=(
        f"$d = {_own_marker()}; New-Item -ItemType Directory $d "
        "| Out-Null; Set-Content -LiteralPath ($d + '\\occupied.txt') 'x'; "))

    assert runs == 1, f"relaunched {runs} times on an undeletable marker"


def test_a_locked_marker_is_no_request(run_launcher, tmp_path):
    """Held open without sharing delete, it cannot be renamed: nothing runs
    from it, and the loop does not spin."""
    runs, _left, proc = run_launcher(marker_body="restart", before=(
        f"$rlLock=[IO.File]::Open({_own_marker()}, "
        "'Open', 'Read', 'Read'); "), after="; $rlLock.Close()")

    assert runs == 1, proc.stderr


def _claude_without_a_conversation(tmp_path):
    """A stub `claude` in a directory with no conversation yet. `--continue`
    exits 1 there, as the real one does (measured, 2.1.296), until a run
    without it has started one. Returns its command lines, one per run.

    It always exits explicitly, as an executable does: a script that does not
    leaves `$LASTEXITCODE` at whatever ran before it."""
    tally = tmp_path / "runs.txt"
    started = tmp_path / "started"
    (tmp_path / "claude.cmd").unlink()
    (tmp_path / "claude.ps1").write_text(
        f"Add-Content -LiteralPath {pwsh_mod.literal(str(tally))} ($args -join ' ')\n"
        f"if ($args -notcontains '--continue') {{ New-Item -Force {pwsh_mod.literal(str(started))} | Out-Null }}\n"
        f"elseif (-not (Test-Path {pwsh_mod.literal(str(started))})) {{ exit 1 }}\n"
        "exit 0\n", encoding="utf-8")
    return lambda: tally.read_text(encoding="utf-8").splitlines()


def test_where_a_conversation_exists_a_failed_resume_is_left_on_screen(run_launcher,
                                                                      tmp_path):
    """A quick exit 1 there is a resume that failed some other way. A new
    conversation would become the latest, the one every restart continues."""
    lines = _claude_without_a_conversation(tmp_path)
    (tmp_path / "conversations").mkdir()
    (tmp_path / "conversations" / "0673eda5.jsonl").write_text("{}\n", encoding="utf-8")

    _runs, _left, proc = run_launcher()

    assert lines() == ["--dangerously-skip-permissions --continue"], proc.stderr


def test_a_directory_with_no_conversation_starts_one(run_launcher, tmp_path):
    """#59: a repo first opened through Reloaded never started - its tab sat
    at "No conversation found to continue". It starts a new one instead, and
    the restart after that resumes it: decided in the tab on every pass, not
    once at launch, or a tab launched without `--continue` would come back
    empty from every restart."""
    lines = _claude_without_a_conversation(tmp_path)

    _runs, _left, proc = run_launcher(marker_body="restart")

    assert lines() == ["--dangerously-skip-permissions --continue",
                       "--dangerously-skip-permissions",
                       "--dangerously-skip-permissions --continue"], proc.stderr
