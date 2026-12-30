"""A restart is confirmed by the pid that stays, not the first one seen (#69).

`restart alpha`, in a trusted Claude repo with no conversation, reported
"restarted in place (pid 82008)". 82008 was the tab's `--continue` attempt,
which exited 1 two seconds later; the session that came back was 73020, the
fallback's. Had there been no fallback, a dead relaunch would have been
reported as a restart all the same.
"""
from __future__ import annotations

import time

import pytest

import reloaded.__main__ as main_mod
import reloaded.discover as discover_mod

CWD = r"C:\repos\alpha"
OLD = 111


class Script(list):
    """`began` is when the restart did; the old session is older."""

    def __init__(self):
        self.began = time.time()
        self.started = {OLD: self.began - 100.0}

    def wait(self, agent="claude"):
        return main_mod._wait_for_session(main_mod._Restarting(
            hwnd=1, window_tabs=1, cwd=CWD, pid=OLD, agent=agent, command="",
            size_bytes=0, read_at=self.began), self.began)


@pytest.fixture
def polls(monkeypatch, fake_clock):
    """The census answers from a script, one pid per poll, the last repeating;
    each poll's sleep advances the fake clock. A pid starts at the first poll
    that shows it, or when the script's `started` says. Returns the script."""
    script = Script()

    def census():
        pid = script.pop(0) if len(script) > 1 else script[0]
        return discover_mod.Census.of([] if pid is None else [discover_mod.Session(
            pid, CWD, "claude", script.started.setdefault(pid, time.time()), None)])

    monkeypatch.setattr(main_mod.discover_mod, "census", census)
    monkeypatch.setattr(main_mod, "RELAUNCH_POLL_SECONDS", 1.0)
    monkeypatch.setattr(main_mod, "RELAUNCH_SETTLE_SECONDS", 5.0)
    monkeypatch.setattr(main_mod, "RELAUNCH_WAIT_SECONDS", 20.0)
    return script


def test_the_pid_reported_is_the_one_that_stayed(polls):
    polls += [OLD, 82008, 82008, 73020]

    assert polls.wait() == 73020


def test_a_relaunch_that_died_is_not_a_restart(polls):
    polls += [OLD, 82008, 82008, None]

    assert polls.wait() is None


@pytest.mark.parametrize("seen", [
    [OLD],
    # Another session of that directory, which the restart did not start: one
    # it could not see at first, say, and which shows up once or stays.
    [None, 333, None],
    [None, 333],
])
def test_a_session_older_than_the_restart_is_not_its_result(polls, seen):
    polls.started[333] = polls.began - 10.0
    polls += seen

    assert polls.wait() is None


def test_a_session_that_stays_is_confirmed(polls):
    polls += [OLD, 222]

    assert polls.wait() == 222


def test_a_session_of_the_other_kind_is_not_its_result(polls):
    """Where its tab was reopened, no shell is known to tell them apart."""
    polls += [OLD, 222]

    assert polls.wait("codex") is None


def test_a_session_that_has_been_up_that_long_is_confirmed_at_once(polls):
    """The wait was counted from when each was first asked about, so a restart
    of six took thirty seconds more after all six were back."""
    time.sleep(20.0)
    polls += [222]
    polls.started[222] = time.time() - 5.0
    asked = time.time()

    assert polls.wait() == 222
    assert time.time() == asked


def test_one_that_dies_while_the_census_is_read_was_not_up_that_long(polls, monkeypatch):
    """Just started when it was seen; the walk took six seconds more."""
    time.sleep(1.0)
    polls += [82008, None]
    census = main_mod.discover_mod.census

    def slow():
        found = census()
        time.sleep(6.0)
        return found

    monkeypatch.setattr(main_mod.discover_mod, "census", slow)

    assert polls.wait() is None
