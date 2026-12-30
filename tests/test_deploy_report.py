"""What a deploy says happened, and where it says it.

`execute` returns once the last `wt` has been spawned, not once the last
session has started: a tab sleeps out its delay in a shell that does not exist
until its window does. So a tab is judged from the call that opened it, and
only once its turn has passed - a warning that fires on nearly every healthy
restore teaches the reader that it failed when it had not.

An unattended run's only reader is the log. Task Scheduler runs it under
pythonw, where anything printed is gone.
"""
from __future__ import annotations

from collections import Counter

import pytest

from conftest import cli_args, make_layout, staggered_plan
import reloaded.__main__ as main_mod
import reloaded.deploy as deploy_mod
from reloaded.deploy import LaunchResult, SESSION_START_ALLOWANCE
from reloaded.layout import Tab, session_key


def _tabs(*names):
    return [Tab(cwd=rf"C:\repos\{n}", title=n) for n in names]


def _started(*tabs):
    """The sessions of `tabs`, as discover.running counts them."""
    return Counter(map(session_key, tabs))


def _window(id_, *delays):
    """A planned window with a tab for each delay, at C:\\repos\\<id>-<delay>."""
    return deploy_mod.PlanEntry(
        id=id_, state="normal", rect=[0, 0, 800, 600],
        tabs=_tabs(*(f"{id_}-{d}" for d in delays)),
        skipped=[], missing=[], delays=list(delays), argv=["wt"])


def _opened(plan):
    """What `execute` returns of a plan whose every tab was opened at once."""
    return [LaunchResult(e.id, hwnd=1, placed=True, spawned_at=0.0,
                         rest_spawned=[0.0] * (len(e.tabs) - 1))
            for e in plan]


# ── which tabs never started ─────────────────────────────────────────────


@pytest.mark.parametrize("tabs, up, elapsed, silent", [
    # The real incident: 13 tabs, checked at +5s. None has failed.
    (13, [], 5, []),
    # Mid-stagger: the first has had its chance, to the second.
    (5, [], SESSION_START_ALLOWANCE, ["r0"]),
    # Every turn has passed: whichever has no session.
    (3, ["r0"], 10_000, ["r1", "r2"]),
])
def test_a_tab_whose_turn_passed_without_a_session_is_named(tabs, up, elapsed, silent):
    """And every other tab has started, or is still waiting for its turn."""
    plan = staggered_plan(tabs)
    waiting = [r for r in (f"r{i}" for i in range(tabs)) if r not in up and r not in silent]

    assert main_mod._not_started(plan, _opened(plan), _started(*_tabs(*up)), elapsed)[0] == [
        rf"C:\repos\{r}" for r in silent]
    assert main_mod._not_started(plan, _opened(plan), Counter(), elapsed)[1] == [
        rf"C:\repos\{r}" for r in waiting]


def test_only_the_tabs_this_deploy_opened_are_judged():
    """One whose directory is gone was skipped and reported as that. Named
    here too, it was blamed on a trust prompt nobody had shown it."""
    plan = [_window("w1", 0)]
    plan[0].skipped, plan[0].missing = _tabs("running"), _tabs("gone")

    assert main_mod._not_started(plan, _opened(plan), Counter(), 10_000)[0] == [r"C:\repos\w1-0"]


# ── judged from the call that opened it ──────────────────────────────────


@pytest.fixture
def slow(monkeypatch, fake_clock):
    """Windows that each take 20s to identify, `launch_window`'s own timeout,
    and are then placed at once."""
    placed = deploy_mod.win32.Placed(True, "")
    monkeypatch.setattr(deploy_mod, "launch_window",
                        lambda argv, tab: fake_clock.sleep(20) or 1)
    monkeypatch.setattr(deploy_mod.win32, "set_geometry", lambda *a: placed)
    monkeypatch.setattr(deploy_mod.win32, "verify_and_fix_geometry", lambda *a: placed)


def test_a_tab_is_judged_from_its_own_windows_spawn(slow):
    """w2's shell did not exist until 20s in, so its turn falls at 38s and at
    30s it has not had it. w1's, spawned at 0s, is overdue."""
    plan = [_window("w1", 0), _window("w2", 8)]

    results = deploy_mod.execute(plan)

    # The spawn, not the end of the twenty-second hunt for the window.
    assert [r.spawned_at for r in results] == [0.0, 20.0]
    assert main_mod._not_started(plan, results, Counter(), 30.0)[0] == [r"C:\repos\w1-0"]


def test_captures_are_held_off_again_after_every_spawn(slow, monkeypatch, fake_clock):
    """Four slow windows outlast a deadline computed only from in-shell
    delays, so it has to move with the spawning."""
    held, start = [], fake_clock.monotonic()
    monkeypatch.setattr(deploy_mod, "hold_captures", lambda window: held.append(
        (fake_clock.monotonic() - start, window)))
    plan = [_window(f"w{i}", i * 4) for i in range(4)]

    deploy_mod.execute(plan)

    # Before the first, after each, and once the windows' other tabs are in.
    window = deploy_mod.restore_window(plan)
    assert held == [(t, window) for t in (
        0, 20, 40, 60, 80, 80 + deploy_mod.GEOMETRY_SETTLE_SECONDS)]


def test_a_window_that_never_launched_judges_nothing(slow, monkeypatch):
    """No spawn time means no turn. Blaming a tab whose window was never
    identified would be blaming it for someone else's failure."""
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: None)
    plan = [_window("w1", 0)]

    results = deploy_mod.execute(plan)

    assert results[0].spawned_at is None
    assert main_mod._not_started(plan, results, Counter(), 10_000)[0] == []


@pytest.mark.parametrize("rest, silent, starting", [
    # Timed from the later call, a first tab that never started would pass
    # for one still starting.
    ({"rest_spawned": [100.0, 100.0]}, ["w1-0"], ["w1-4", "w1-8"]),
    # Each from its own: the second command waited for the first one's tabs.
    ({"rest_spawned": [0.0, 25.0]}, ["w1-0", "w1-4"], ["w1-8"]),
    # Their `wt` could not be spawned: reported by name, as that failure.
    ({"rest_error": "no wt"}, ["w1-0"], []),
    ({"rest_spawned": [0.0], "rest_error": "no wt"}, ["w1-0", "w1-4"], []),
])
def test_a_windows_other_tabs_are_timed_from_the_call_that_added_them(rest, silent, starting):
    """They go in only once every window is placed (deploy.wt_argvs)."""
    entry = _window("w1", 0, 4, 8)
    results = [LaunchResult("w1", hwnd=1, placed=True, spawned_at=0.0, **rest)]

    assert main_mod._not_started([entry], results, Counter(), 30.0)[0] == [
        rf"C:\repos\{n}" for n in silent]
    assert main_mod._not_started([entry], results, Counter(), 30.0)[1] == [
        rf"C:\repos\{n}" for n in starting]


# ── where it is said ─────────────────────────────────────────────────────


@pytest.mark.parametrize("unattended, logged, printed", [
    # A timestamped empty line is litter in a log file.
    (True, ["headline", "detail"], ""),
    (False, [], "\nheadline\ndetail\n"),
])
def test_a_run_reports_to_the_log_or_the_console(monkeypatch, capsys, unattended,
                                                 logged, printed):
    lines = []
    monkeypatch.setattr(main_mod, "_log", lines.append)

    say = main_mod._reporter(cli_args(unattended=unattended))
    say("headline", blank=True)
    say("detail")

    assert (lines, capsys.readouterr().out) == (logged, printed)


@pytest.fixture
def deploy(monkeypatch, capsys, fake_clock):
    """An unattended `_deploy_layout` of `plan`, `took` seconds long, with
    `meanwhile` happening to the machine during it. Returns what it logged;
    nothing may be printed."""
    lines = []
    monkeypatch.setattr(main_mod, "_log", lines.append)
    monkeypatch.setattr(main_mod.win32_mod, "list_monitors", lambda: [])
    monkeypatch.setattr(main_mod.discover_mod, "transcript_index", lambda **k: {})

    def run(plan, results=None, took=0.0, meanwhile=lambda: None):
        monkeypatch.setattr(deploy_mod, "plan_deploy", lambda *a, **k: plan)
        monkeypatch.setattr(deploy_mod, "execute", lambda p: (
            fake_clock.sleep(took) or meanwhile() or results or _opened(plan)))
        code = main_mod._deploy_layout(make_layout([]), cli_args(unattended=True))
        assert capsys.readouterr().out == "", "printed where nobody can read it"
        return code, "\n".join(lines)

    return run


@pytest.fixture
def start(fake_processes):
    """The sessions of `tabs` start, under the pids from `pid`."""
    def start(pid, *tabs):
        for n, tab in enumerate(tabs, pid):
            fake_processes.add(n, f"{tab.agent}.exe", cwd=tab.cwd)

    return start


def test_a_deploy_logs_its_plan_and_what_is_still_coming(deploy):
    """The only record of a logon run. Without the second half a restore that
    launched 13 and reported nothing reads as though it did nothing."""
    code, log = deploy(staggered_plan(13))

    assert code == 0
    assert "r12" in log and "Launched 13 session(s) in 1 window(s)" in log
    assert "still starting" in log and "reloaded status" in log
    assert "no session started" not in log
    assert "argv" not in log, "the command lines are the dry run's"


def test_every_line_of_the_no_session_report_reaches_the_log(deploy):
    """The header was logged and its details were not, so an unattended
    deploy recorded that something failed without recording what."""
    _code, log = deploy(staggered_plan(1), took=10_000)

    assert "1 tab(s) opened but no session started" in log
    assert r"    - C:\repos\r0" in log
    assert "trust a directory" in log
    assert "still starting" not in log


def test_a_session_answers_only_for_its_own_tab(deploy, start):
    """Judged by directory, one Claude session there hid a Codex tab stuck at
    its trust prompt, and one running since before the deploy hid them all."""
    claude, codex, twin = (Tab(cwd=r"C:\repos\app", agent=k) for k in ("claude", "codex", "claude"))
    plan = [_window("w1", 0, 4, 8)]
    plan[0].tabs = [claude, codex, twin]

    start(1, claude, codex)
    _code, log = deploy(plan, took=10_000, meanwhile=lambda: start(10, claude))

    # The Codex one, and the second of the two Claude ones.
    assert "2 tab(s) opened but no session started" in log


@pytest.mark.parametrize("pid", [10, 1], ids=["another pid", "its pid"])
def test_a_session_that_closed_does_not_hide_one_that_started(deploy, start, fake_processes, pid):
    """Of two saved Claude tabs in one directory one was running, and closed
    while `up` opened the other. Counted by directory, nothing had started -
    nor by pid alone, where the new one was handed the closed one's."""
    plan = [_window("w1", 0)]
    (tab,) = plan[0].tabs

    def meanwhile():
        fake_processes.end(1)
        fake_processes.add(pid, cwd=tab.cwd, created=60.0)

    start(1, tab)
    _code, log = deploy(plan, took=10_000, meanwhile=meanwhile)

    assert "no session started" not in log


def test_a_session_is_not_credited_to_a_tab_still_waiting_its_turn(deploy, start):
    """w1's other tabs go in only once every window is placed, so its second
    comes after w2's first. The one session is w2's; given to the tab waiting
    in w1, it left w2's reported as never started."""
    plan = [_window("w1", 0, 4), _window("w2", 8)]
    plan[0].tabs[1] = plan[1].tabs[0]
    first, second = _opened(plan)
    first.rest_spawned = [29.0]

    _code, log = deploy(plan, [first, second], took=30.0,
                        meanwhile=lambda: start(1, plan[0].tabs[0], plan[1].tabs[0]))

    assert "no session started" not in log
    assert "1 session(s) still starting" in log


def test_a_window_only_partly_filled_says_how_many_tabs_are_missing(deploy):
    """All its other tabs counted as unopened, and its parked ones as waiting
    whether they were opened or not: a negative number of sessions."""
    entry = _window("w1", 0, 4, 8, 12)
    for tab in entry.tabs[2:]:
        tab.parked = True
    result = LaunchResult("w1", hwnd=1, placed=True, spawned_at=0.0,
                          rest_spawned=[0.0], rest_error="no wt")

    code, log = deploy([entry], [result])

    assert code == 1
    assert "its last 2 tab(s) could not be opened — no wt" in log
    assert "Launched 2 session(s) in 1 window(s)." in log


@pytest.mark.parametrize("hwnd, why, said", [
    (None, "", "could not identify the new window"),
    (1, "SetWindowPlacement refused", "SetWindowPlacement refused"),
])
def test_a_failed_placement_is_logged_with_its_reason(deploy, hwnd, why, said):
    """Two windows of a real logon came back on the wrong monitor, and
    "geometry could not be applied" was all there was to go on."""
    code, log = deploy(staggered_plan(1), [LaunchResult("w1", hwnd, placed=False, why=why)])

    assert code == 1
    assert said in log
