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
    def __init__(self):
        self.started = {}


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

    assert main_mod._wait_for_session(CWD, not_pid=OLD) == 73020


def test_a_relaunch_that_died_is_not_a_restart(polls):
    polls += [OLD, 82008, 82008, None]

    assert main_mod._wait_for_session(CWD, not_pid=OLD) is None


def test_the_old_session_still_running_is_not_a_restart(polls):
    polls += [OLD]

    assert main_mod._wait_for_session(CWD, not_pid=OLD) is None


def test_a_session_that_stays_is_confirmed(polls):
    polls += [OLD, 222]

    assert main_mod._wait_for_session(CWD, not_pid=OLD) == 222


def test_a_session_that_has_been_up_that_long_is_confirmed_at_once(polls, fake_clock):
    """The wait was counted from when each was first asked about, so a restart
    of six took thirty seconds more after all six were back."""
    polls += [222]
    polls.started[222] = time.time() - 5.0
    asked = time.time()

    assert main_mod._wait_for_session(CWD, not_pid=OLD) == 222
    assert time.time() == asked
