"""A `/relaunch` that failed is reported to the next one in its directory.

Once its session is gone, the helper has nobody to tell but the log, and
nobody reads that unprompted. So every attempt leaves a record, and the next
`/relaunch` in that directory says what became of any it finds.

Issue #36 recorded seven ways an earlier version got this wrong; these tests
are named for them. The record is written by the dispatching process before
the spawn (a helper that died never writes one), is one file per attempt (two
overlapping attempts cannot settle each other), and is claimed by renaming it
rather than read and then deleted. Whether its helper is still working is
answered by Windows, not by arithmetic: the record is held open by every
process in the attempt from creation on, and a file held that way cannot be
renamed. The holds here are real file handles, in this process.
"""
from __future__ import annotations

import datetime
import pathlib
import types

import pytest

import reloaded.discover as discover_mod
import reloaded.paths as paths_mod
import reloaded.relaunch as relaunch_mod

CWD = r"C:\repos\app"
WHEN = datetime.datetime(2026, 10, 13, 14, 2, 11)


def _record(cwd=CWD, at=WHEN, outcome=None):
    path = paths_mod.relaunch_attempt(cwd, at.timestamp())
    path.write_text(outcome or "", encoding="utf-8")
    return path


def _report(cwd=CWD):
    said = []
    relaunch_mod.report_earlier(cwd, said.append)
    return said


# ── reading what an earlier attempt left ─────────────────────────────────


def test_a_helper_that_never_reported_back_is_reported_with_its_time():
    """The seventh defect: a record that grew a second field made every
    timestamp render as "an unknown time", and a test that only checked the
    message was present could not tell. This one reads the time."""
    _record()

    said = _report()

    assert len(said) == 1
    assert "at 2026-10-13 14:02:11 never reported back" in said[0]
    assert paths_mod.relaunch_attempts(CWD) == [], "reported, and kept"


def test_a_failure_the_helper_recorded_is_reported_in_its_words():
    _record(outcome="failed\npid 20 ended, but its shell (pid 10) went with it\n")

    said = _report()

    assert said == ["[relaunch] The /relaunch here at 2026-10-13 14:02:11 did "
                    "not bring its session back: pid 20 ended, but its shell "
                    "(pid 10) went with it"]


def test_a_restart_called_off_is_reported_as_that():
    """Not as a session lost: it was left running."""
    _record(outcome="cancelled\nthe restart was called off - left running\n")

    (said,) = _report()

    assert "was called off" in said
    assert "did not bring" not in said


def test_one_that_worked_is_cleared_without_a_word():
    _record(outcome="ok\npid 20 ended; its tab's loop is bringing it back\n")

    assert _report() == []
    assert list(paths_mod.state_subdir("attempts").iterdir()) == [], "nor its claim"


def test_a_record_still_held_is_an_attempt_still_running():
    """The fourth defect: repeating `/relaunch` moments later finds one that
    has neither failed nor finished. Reporting it is wrong, and consuming it
    destroys the evidence. Held is the helper's real state - the sixth."""
    path = _record()
    with open(path, encoding="utf-8"):
        assert _report() == []
        assert paths_mod.relaunch_attempts(CWD) == [path]
    assert len(_report()) == 1, "once it lets go, it is reported"


def test_overlapping_attempts_are_settled_separately():
    """The second defect: keyed by directory alone, the older helper settled
    the newer one's record. Here the newer one is still running."""
    older = _record(at=WHEN)
    newer = _record(at=WHEN + datetime.timedelta(seconds=5))
    with open(newer, encoding="utf-8"):
        said = _report()
    assert len(said) == 1 and "14:02:11" in said[0]
    assert paths_mod.relaunch_attempts(CWD) == [newer]
    assert not older.exists()


def test_several_are_reported_oldest_first():
    _record(at=WHEN + datetime.timedelta(minutes=1), outcome="failed\nsecond\n")
    _record(at=WHEN, outcome="failed\nfirst\n")

    said = _report()

    assert [s.rsplit(": ", 1)[-1] for s in said] == ["first", "second"]


def test_another_directorys_attempts_are_not_this_ones():
    _record(cwd=r"C:\repos\other")

    assert _report() == []
    assert len(paths_mod.relaunch_attempts(r"C:\repos\other")) == 1


def test_the_directory_is_matched_however_it_is_spelled():
    _record(cwd=r"C:\Repos\App")

    assert len(_report(r"c:\repos\app\.")) == 1


def test_another_readers_claim_is_never_taken_from_it():
    """Found by review: re-reading claims that looked abandoned let a second,
    living reader take one the first was about to report - one failure, said
    twice. A claim belongs to whoever made it."""
    path = _record(outcome="failed\nit broke\n")
    path.rename(path.with_suffix(".claimed"))

    assert _report() == []


def test_a_record_cut_off_while_being_written_never_reported_back():
    """Written whole or not at all, from the reader's side: a helper killed
    mid-write has not said how it went, whatever the first bytes say."""
    _record(outcome="ok")

    (said,) = _report()

    assert "never reported back" in said


def test_an_undecodable_record_is_reported_not_raised():
    """Found by review: a decode error escaped, kept the claim, and would have
    stopped every later restart here before it began."""
    path = paths_mod.relaunch_attempt(CWD, WHEN.timestamp())
    path.write_bytes(b"\xff\xfe\n\xff\n")

    (said,) = _report()

    assert "never reported back" in said
    assert paths_mod.relaunch_attempts(CWD) == []


def test_an_unreadable_history_is_no_reason_to_refuse_a_restart(monkeypatch):
    def _broken(cwd):
        raise PermissionError("denied")

    monkeypatch.setattr(paths_mod, "relaunch_attempts", _broken)

    assert _report() == []


def test_a_dry_run_reads_nothing():
    """A dry run changes nothing, and consuming a report would."""
    _record()

    relaunch_mod.relaunch(99999999, CWD, "claude", dry_run=True,
                          say=lambda *_: None)

    assert len(paths_mod.relaunch_attempts(CWD)) == 1


# ── what the dispatcher writes ───────────────────────────────────────────


class _Started:
    def __init__(self, returncode=0):
        self.returncode = returncode

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture
def spawn(monkeypatch, tmp_path, fake_processes):
    """_spawn_helper with Popen faked, for `session` under its shell. Each
    call records what was true at the moment the process would have been
    created."""
    seen = []

    def _popen(argv, startupinfo=None, **kw):
        records = paths_mod.relaunch_attempts(CWD)
        held = False
        if records:
            try:
                records[0].rename(records[0])
            except OSError:
                held = True
        seen.append(types.SimpleNamespace(
            records=records, held=held, argv=argv,
            handles=(startupinfo.lpAttributeList["handle_list"]
                     if startupinfo else None)))
        return _Started(state["code"])

    state = {"code": 0}
    monkeypatch.setattr(relaunch_mod.subprocess, "Popen", _popen)

    shell = discover_mod.Shell(10, "pwsh.exe", 10.0, "pwsh")
    session = fake_processes.add(20)

    def _run():
        relaunch_mod._spawn_helper(session, shell, "claude", "claude --resume id",
                                   tmp_path / "m", CWD)

    return types.SimpleNamespace(run=_run, seen=seen, state=state, session=session)


def test_the_record_exists_before_anything_is_started(spawn):
    """The first defect: a record only a helper that lived could write would
    never report one that died."""
    spawn.run()

    (call,) = spawn.seen
    assert len(call.records) == 1
    assert call.held, "unheld, a reader could take it before the helper exists"


def test_the_intermediate_inherits_the_hold_and_nothing_else(spawn):
    spawn.run()

    (call,) = spawn.seen
    assert call.handles and len(call.handles) == 1
    assert call.argv[4] == str(call.handles[0]), "told which handle to hand on"
    assert repr(str(call.records[0])) in call.argv[-1], "the helper is told its record"


def test_the_dispatcher_lets_go_once_the_intermediate_is_gone(spawn):
    """From here on the hold is the children's: held by this process too, a
    dispatcher that outlived a dead helper would hide it."""
    spawn.run()

    (record,) = paths_mod.relaunch_attempts(CWD)
    record.rename(record)  # raises if still held


def test_a_launch_that_failed_is_not_reported_twice(spawn):
    """The caller says so, then and there. Deleting the record instead raced
    a reader claiming it between the close and the delete."""
    spawn.state["code"] = 1

    with pytest.raises(OSError):
        spawn.run()

    assert len(paths_mod.relaunch_attempts(CWD)) == 1
    assert _report() == []


def test_a_session_that_cannot_be_read_leaves_no_record(spawn):
    """Found by review: read after the record existed, a failure here left an
    empty one behind to be reported as a helper that stopped - for a helper
    that never started."""
    spawn.session.fail["create_time"] = OSError("gone")

    with pytest.raises(OSError):
        spawn.run()

    assert paths_mod.relaunch_attempts(CWD) == []


def test_the_hold_is_inherited_by_a_real_process():
    """The fakes above cannot inherit anything. A real child - a plain
    interpreter that waits, since the blast door rightly refuses anything
    bootstrapped from relaunch - handed the record the way _detached hands
    it: while it runs, the record cannot be claimed although this process
    has let go, and once it exits it can. It waits on its stdin, not a
    sleep: alive exactly until the claim has been refused, however slow the
    machine."""
    import subprocess
    import sys

    record = relaunch_mod._open_record(CWD)
    path = pathlib.Path(record.name)
    info = subprocess.STARTUPINFO()
    info.lpAttributeList = {
        "handle_list": [relaunch_mod.msvcrt.get_osfhandle(record.fileno())]}
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                             stdin=subprocess.PIPE, startupinfo=info, close_fds=True)
    record.close()

    try:
        with pytest.raises(PermissionError):
            path.rename(path.with_suffix(".claimed"))
    finally:
        child.stdin.close()
    child.wait(timeout=60)
    path.rename(path.with_suffix(".claimed"))


@pytest.mark.parametrize("owner, name", [
    (paths_mod, "relaunch_attempt"), (relaunch_mod.os, "set_handle_inheritable")])
def test_a_record_that_cannot_be_kept_still_starts_the_helper(spawn, monkeypatch, owner, name):
    """No file, or one the helper could not hold: that is no reason to refuse
    the restart. Left behind unheld, it would be reported as a helper that
    never answered."""
    def _denied(*args):
        raise PermissionError("denied")

    monkeypatch.setattr(owner, name, _denied)
    spawn.run()

    (call,) = spawn.seen
    assert call.records == []
    assert call.handles is None
    assert call.argv[4] == "0", "no lease to hand on"
    assert call.argv[-1].endswith("'C:\\\\repos\\\\app', ''))")


def test_the_intermediate_hands_the_hold_on_to_the_helper(monkeypatch, tmp_path):
    """Its program, run here against a fake Popen."""
    import sys

    seen = []
    monkeypatch.setattr(relaunch_mod.subprocess, "Popen",
                        lambda argv, creationflags=0, startupinfo=None, **kw: seen.append(
                            (argv, creationflags, startupinfo.lpAttributeList["handle_list"])))
    helper = ["python", "-c", "bring_back(*(20, 'rec'))"]
    monkeypatch.setattr(sys, "argv", ["-c", "1234", "7", str(tmp_path / "log"), *helper])

    exec(relaunch_mod._INTERMEDIATE, {"__name__": "__main__"})

    assert seen == [(helper, 7, [1234])]


def test_the_intermediate_imports_the_standard_library_alone():
    """Importing this package to call Popen took 221 ms against 115 ms
    (measured, #104), while the session waits."""
    import ast

    tree = ast.parse(relaunch_mod._INTERMEDIATE)
    imported = {alias.name for node in ast.walk(tree)
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names}
    assert imported == {"subprocess", "sys"}


def test_the_intermediate_runs_for_real(tmp_path):
    """A program held in a string is checked by nothing until it runs. This
    runs it, isolated from every path that could reach this package, and
    has it start a plain interpreter that leaves a file - windowless, and
    without breakaway, which is not this test's to need."""
    import subprocess
    import sys
    import time

    ran = tmp_path / "ran"
    intermediate = subprocess.run(
        [sys.executable, "-I", "-c", relaunch_mod._INTERMEDIATE, "0",
         str(0x08000000), str(tmp_path / "log"), sys.executable, "-I", "-c",
         "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('ran')",
         str(ran)], timeout=60)

    assert intermediate.returncode == 0
    # Written, not only there: the file exists a moment before its text does.
    deadline = time.time() + 30
    while not (ran.exists() and ran.read_text()) and time.time() < deadline:
        time.sleep(0.05)
    assert ran.read_text() == "ran"


# ── what the helper writes ───────────────────────────────────────────────


@pytest.fixture
def helper(monkeypatch):
    """bring_back with its work replaced by a chosen ending."""
    ending = {}

    def _work(*args):
        if "raise" in ending:
            raise ending["raise"]
        return ending["status"], ending["said"]

    monkeypatch.setattr(relaunch_mod, "_bring_back", _work)

    def _run(record):
        relaunch_mod.bring_back(20, 1.0, 10, 1.0, "claude", "c", "m", r"C:\repos\app",
                                str(record))

    return types.SimpleNamespace(ending=ending, run=_run)


@pytest.mark.parametrize("status", ["ok", "failed", "cancelled"])
def test_the_helper_records_how_it_ended(helper, status):
    record = _record()
    helper.ending.update(status=status, said="what happened")

    helper.run(record)

    assert record.read_text(encoding="utf-8") == f"{status}\nwhat happened\n"


def test_a_helper_given_no_record_only_logs(helper, capsys):
    helper.ending.update(status="ok", said="what happened")

    helper.run("")

    assert capsys.readouterr().out.count("[relaunch]") == 1


def test_a_helper_that_crashes_records_that_and_still_raises(helper):
    record = _record()
    helper.ending["raise"] = RuntimeError("boom")

    with pytest.raises(RuntimeError):
        helper.run(record)

    status, said = record.read_text(encoding="utf-8").split("\n", 1)
    assert status == "failed" and "boom" in said


def test_the_ending_is_recorded_even_if_the_log_cannot_be_written(helper,
                                                                  monkeypatch):
    """Found by review: logged first, a log that raised meant nothing was
    recorded - the one account that reaches anyone."""
    record = _record()
    helper.ending.update(status="failed", said="what happened")

    def _no_log(line):
        raise OSError("log gone")

    monkeypatch.setattr(relaunch_mod, "_note", _no_log)

    with pytest.raises(OSError):
        helper.run(record)

    assert record.read_text(encoding="utf-8") == "failed\nwhat happened\n"


def test_a_helper_failure_reaches_the_next_reader(helper):
    record = _record()
    helper.ending.update(status="failed", said="could not write to shell pid 10")

    helper.run(record)

    (said,) = _report()
    assert said.endswith("did not bring its session back: could not write to "
                         "shell pid 10")
