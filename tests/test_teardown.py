"""Tests for reloaded.teardown — the `down` command's plan/execute pair.

Run against conftest's fakes rather than stubs of teardown's own helpers: the
real list_tab_items, select_tab and send_quit_keystrokes read and type into a
fake Terminal window, each session is a process in a fake process table that
ends when its quit lands, and the waits run on a fake clock - at production's
own timeouts, in no time.
"""
from __future__ import annotations

import types

import pytest

import reloaded.agents as agents_mod
import reloaded.discover as discover_mod
import reloaded.tabs as tabs_mod
import reloaded.teardown as teardown_mod
import reloaded.win32 as win32_mod
from conftest import census_of, sessions_at, target
from reloaded.deploy import launcher_command
from reloaded.paths import norm, shell_marker

REPOS = r"C:\Users\k\repos"
CWD_A, CWD_B, CWD_C = (rf"{REPOS}\app-{x}" for x in "abc")
LIVE = {norm(CWD_A): 111, norm(CWD_B): 222, norm(CWD_C): 333}


# ── plan_down ────────────────────────────────────────────────────────────


@pytest.fixture
def planned(fake_desktop, fake_processes):
    """plan_down for the sessions of a census, LIVE's by default, each of them
    a running process."""
    def planned(census=None, **kw):
        census = census or census_of(LIVE)
        for pid, started in census.started.items():
            fake_processes.add(pid, created=started)
        return teardown_mod.plan_down(REPOS, census=census, title_map={}, **kw)
    return planned


def test_plan_down_groups_live_claude_tabs_by_window(fake_desktop, planned):
    [tab] = fake_desktop.window(1, "app-a")
    fake_desktop.window(2, "app-b")

    plans = planned()

    assert [(p.hwnd, p.total_tabs, len(p.targets)) for p in plans] == [(1, 1, 1), (2, 1, 1)]
    t = plans[0].targets[0]
    assert (t.title, norm(t.cwd), t.pid, t.agent.kind) == ("app-a", norm(CWD_A), 111, "claude")
    assert t.item is tab


@pytest.mark.parametrize("other", ["", "Windows PowerShell"])
def test_a_tab_that_is_no_session_still_counts(fake_desktop, other, planned):
    """Dropped from the count, `len(targets) == total_tabs` goes true and
    execute_down sends WM_CLOSE to a window still holding that tab. A title
    that cleans to "" was dropped so, once."""
    fake_desktop.window(1, "app-a", other)

    [plan] = planned()

    assert plan.total_tabs == 2
    assert [t.title for t in plan.targets] == ["app-a"]


def test_plan_down_reads_the_machine_only_when_handed_nothing(monkeypatch, fake_desktop, planned):
    """A caller that already has a discovery snapshot (restart, right after
    its own capture) passes it straight through instead of paying for
    another process walk and transcript-corpus walk."""
    fake_desktop.window(1, "app-a")
    calls = []
    monkeypatch.setattr(discover_mod, "sessions",
                        lambda: calls.append("sessions") or sessions_at(LIVE))
    monkeypatch.setattr(discover_mod, "transcript_index",
                        lambda: calls.append("index") or {})

    assert planned()[0].targets[0].pid == 111
    assert calls == []
    assert teardown_mod.plan_down(REPOS)[0].targets[0].pid == 111
    assert calls == ["sessions", "index"]


@pytest.mark.parametrize("only, picked", [
    (None, {1: ["app-a", "app-b"], 2: ["app-c"]}),
    # Window 2 contributes nothing and must not appear at all, or a filtered
    # restart would close a window it was never asked to touch.
    ([CWD_B], {1: ["app-b"]}),
    ([CWD_A, CWD_C], {1: ["app-a"], 2: ["app-c"]}),
    # A typed argument, against a cwd that came from psutil.
    ([r"c:/users/k/repos/APP-A"], {1: ["app-a"]}),
    # Rather than falling back to every session.
    ([rf"{REPOS}\nope"], {}),
])
def test_only_the_named_repos_are_targets(fake_desktop, only, picked, planned):
    fake_desktop.window(1, "app-a", "app-b")
    fake_desktop.window(2, "app-c")

    plans = planned(only=only)

    assert {p.hwnd: [t.title for t in p.targets] for p in plans} == picked
    # The tabs left out still occupy their window: total_tabs is what stops
    # execute_down closing it over them.
    assert all(p.total_tabs == len(fake_desktop.windows[p.hwnd]) for p in plans)


@pytest.mark.parametrize("agent", [False, True, None])
def test_a_window_that_cannot_be_read_stops_nothing_where_no_agent_is_in_it(
        fake_desktop, fake_clock, monkeypatch, capsys, agent, planned):
    fake_desktop.window(1, "app-a")
    fake_desktop.window(2, "Administrator: PowerShell")
    fake_desktop.unreadable.add(2)
    monkeypatch.setattr(tabs_mod, "agent_in", {2: agent}.get)

    if agent is not False:
        with pytest.raises(tabs_mod.UIAUnavailable):
            planned()
        return
    assert [p.hwnd for p in planned()] == [1]
    assert "0x2" in capsys.readouterr().err
    # Its strip never shows: every command took 2 s longer while one was open.
    assert fake_clock.now == 0


def test_a_window_that_may_hold_an_agent_is_given_time_to_show_its_tabs(
        fake_desktop, fake_clock, monkeypatch, planned):
    """One just opened has no strip yet, and one look would refuse the lot."""
    fake_desktop.window(1, "app-a")
    fake_desktop.unreadable.add(1)
    fake_clock.on_sleep(lambda clock: fake_desktop.unreadable.clear())
    monkeypatch.setattr(tabs_mod, "agent_in", {1: True}.get)

    assert [t.pid for t in teardown_mod.targets(planned())] == [111]


def test_a_session_that_ends_in_a_window_left_out_leaves_other_tabs_alone(
        fake_desktop, fake_processes, monkeypatch, planned):
    """In no known window, and gone by the time its window was asked about: a
    tab of that name in another one, read before it, was taken for its, and
    closed."""
    fake_desktop.window(2, "app-a", "app-b")
    fake_desktop.window(1, "Administrator: PowerShell")
    fake_desktop.unreadable.add(1)
    monkeypatch.setattr(tabs_mod, "agent_in", lambda hwnd: bool(fake_processes.end(111)))

    [plan] = planned()

    assert (plan.hwnd, [t.pid for t in plan.targets]) == (2, [222])


@pytest.mark.parametrize("sessions, picked", [
    # Its window is known, so the tab is its own, left there to close.
    ([(222, "claude", 2.0, 1)], [222]),
    # Not known, but one of the two tabs may be: the keys for the session
    # still running went into whichever came first.
    ([(222, "claude", 2.0), (333, "claude", 3.0, 1)], []),
])
def test_a_session_that_ended_while_the_windows_were_read(
        fake_desktop, fake_processes, monkeypatch, planned, sessions, picked):
    fake_desktop.window(1, "app-a", "app-a")
    windows = tabs_mod.windows
    monkeypatch.setattr(tabs_mod, "windows",
                        lambda: fake_processes.end(222) or windows())

    plans = planned(_shared_dir_census(*sessions))

    assert [t.pid for t in teardown_mod.targets(plans)] == picked


def test_two_tabs_for_one_repo_are_one_target_in_two_tabs(fake_desktop, planned):
    """Seen for real: one window held two tabs both titled `constructicon`,
    resolving to a single session. Undeduped, `down` types the quit keys twice
    for one session and `restart` arms its marker twice."""
    fake_desktop.window(1, "app-a", "app-a")

    [plan] = planned()

    assert [t.pid for t in plan.targets] == [111]
    assert plan.total_tabs == 2


def test_plan_down_skips_a_window_with_no_live_claude_tabs(fake_desktop, planned):
    fake_desktop.window(1, "app-a", "Windows PowerShell")

    assert planned(census_of({})) == []


# ── which session a tab holds: the census's, by directory and kind ───────


def _shared_dir_census(*sessions):
    """Sessions in one directory: (pid, kind, start time[, window])."""
    return discover_mod.Census.of(
        discover_mod.Session(pid, CWD_A, kind, started, *(window or [None]))
        for pid, kind, started, *window in sessions)


def test_a_marked_tab_holds_the_session_of_its_kind(fake_desktop, planned):
    """Claude and Codex in one directory. The Codex-marked tab is the Codex
    session - its pid, its quit keys, its start time - not whichever session
    the directory happened to list last."""
    fake_desktop.window(1, agents_mod.tab_label("codex", CWD_A))

    [plan] = planned(_shared_dir_census((222, "codex", 2.0), (333, "claude", 3.0)))

    [t] = plan.targets
    assert (t.pid, t.agent.kind, t.created) == (222, "codex", 2.0)
    assert t.title == "app-a", "the kind mark is not part of the printed name"


def test_a_directory_s_claude_and_codex_tabs_are_both_targets(fake_desktop, planned):
    """One target per directory left the second of every such pair running:
    `down` did not quit it, and a full restart did not restart it."""
    fake_desktop.window(1, agents_mod.tab_label("codex", CWD_A),
                        agents_mod.tab_label("claude", CWD_A))

    [plan] = planned(_shared_dir_census((222, "codex", 2.0), (333, "claude", 3.0)))

    assert [(t.pid, t.agent.kind) for t in plan.targets] == [(222, "codex"), (333, "claude")]


@pytest.mark.parametrize("title, kinds", [
    # Started by hand: no mark, so its directory is all its title says. The
    # last session there was taken, and quit by its own kind's keys - typed
    # into whichever tab this is.
    ("app-a", ("codex", "claude")),
    ("app-a", ("claude", "claude")),
    # Its mark does not choose between two of its kind.
    (agents_mod.tab_label("claude", CWD_A), ("claude", "claude")),
])
def test_a_tab_two_sessions_fit_is_left_alone(fake_desktop, capsys, title, kinds, planned):
    fake_desktop.window(1, title, title)

    assert planned(_shared_dir_census(*((n, kind, float(n), 1)
                                         for n, kind in enumerate(kinds, 2)))) == []

    out = capsys.readouterr().out
    assert out.count("leaving the tab app-a alone") == 1
    assert "nothing says which" in out


def test_two_sessions_alike_are_told_apart_by_their_windows(fake_desktop, planned):
    fake_desktop.window(1, "app-a")
    fake_desktop.window(2, "app-a")

    plans = planned(_shared_dir_census((222, "claude", 2.0, 2), (333, "claude", 3.0, 1)))

    assert [(p.hwnd, [t.pid for t in p.targets]) for p in plans] == [(1, [333]), (2, [222])]


def test_a_session_whose_window_is_not_known_could_be_the_one_in_the_tab(fake_desktop, capsys, planned):
    """The other is known to be in this window, but may be in the tab beside
    it, under a title of its own: the keys would reach one session while the
    wait watched the other."""
    fake_desktop.window(1, "app-a", "a chat of mine")

    assert planned(_shared_dir_census((222, "claude", 2.0, 1), (333, "claude", 3.0))) == []
    assert "nothing says which" in capsys.readouterr().out


def test_a_session_in_another_window_is_not_this_tab_s(fake_desktop, planned):
    """An idle tab of a directory whose session runs in another window."""
    fake_desktop.window(1, "app-a")
    fake_desktop.window(2, "app-a")

    [plan] = planned(_shared_dir_census((222, "claude", 2.0, 2)))

    assert (plan.hwnd, [t.pid for t in plan.targets]) == (2, [222])


def test_only_sessions_that_come_back_are_targets_when_asked(fake_desktop, capsys, planned):
    fake_desktop.window(1, "app-a", "app-b")

    [plan] = planned(returning={111})

    assert [t.pid for t in plan.targets] == [111]
    assert plan.total_tabs == 2, "the one left running still occupies the window"
    assert f"leaving the tab app-b alone  [{CWD_B}]" in capsys.readouterr().out


def test_a_marked_tab_whose_kind_is_not_running_there_is_no_target(fake_desktop, planned):
    """Its session has ended and the one still running in that directory is
    in another tab. Aimed at this one, the quit keys would go to an idle
    prompt while the wait watched a session nobody asked to quit."""
    fake_desktop.window(1, agents_mod.tab_label("codex", CWD_A),
                        agents_mod.tab_label("claude", CWD_A))

    [plan] = planned(_shared_dir_census((333, "claude", 3.0)))

    assert [(t.pid, t.agent.kind) for t in plan.targets] == [(333, "claude")]
    assert plan.total_tabs == 2, "the idle tab still occupies the window"


# ── execute_down ─────────────────────────────────────────────────────────

FIRST = ["{Esc}", "/exit", "{Enter}"]  # dismiss an overlay, then Claude's quit
RESEND = ["/exit", "{Enter}"]          # and never Escape on the resend


def _plan(hwnd, total_tabs, targets):
    return teardown_mod.WindowPlan(hwnd=hwnd, total_tabs=total_tabs, targets=targets)


def _loop_tab(procs, shell, session, cwd):
    """A shell running today's loop and the session in it."""
    procs.add(shell, "pwsh.exe",
              argv=["pwsh", "-NoExit", "-Command", launcher_command(cwd, 0)])
    procs.add(session, "claude.exe", ppid=shell)


def _marker(shell):
    """What `shell`'s marker says, or None."""
    marker = shell_marker(shell)
    return marker.read_text(encoding="utf-8") if marker.exists() else None


@pytest.fixture
def world(fake_desktop, fake_processes, fake_clock, monkeypatch):
    """Window 1 holding app-a's tab, its shell pid 10 running the loop and
    its session pid 111: Claude's, unless a test sets `kind`.

    The session quits on the `quits_on`-th time the last of its quit keys is
    typed into its tab - the first, unless a test changes it; None never
    quits. `plan(total_tabs)` is the teardown plan for that one target.
    `submits` holds the clock's time at each of those keys, `marked` what the
    shell's marker said at every key, `polls` counts the looks at the session,
    and `log` records each line with its time."""
    [tab] = fake_desktop.window(1, "app-a")
    _loop_tab(fake_processes, 10, 111, CWD_A)
    world = types.SimpleNamespace(desk=fake_desktop, clock=fake_clock,
                                  procs=fake_processes, tab=tab, kind="claude",
                                  quits_on=1, submits=[], marked=[], polls=0, logs=[])

    def quit_on_the_last_key(into, key):
        world.marked.append(_marker(10))
        if into is tab and key == agents_mod.for_kind(world.kind).quit_keys[-1]:
            world.submits.append(fake_clock.now)
            if len(world.submits) == world.quits_on:
                fake_processes.end(111)

    fake_desktop.on_key(quit_on_the_last_key)
    looked = discover_mod.same_process

    def counted(*a, **kw):
        world.polls += 1
        return looked(*a, **kw)

    # Counts, and answers from fake_processes all the same.
    monkeypatch.setattr(discover_mod, "same_process", counted)
    world.plan = lambda total_tabs=1: _plan(
        1, total_tabs=total_tabs,
        targets=[target("app-a", CWD_A, 111, tab, world.kind, created=111.0)])
    world.log = lambda line: world.logs.append((fake_clock.now, line))
    return world


def _typed(world, keys):
    """Every key typed, where it landed: all of them into app-a's tab."""
    return [(1, world.tab, k) for k in keys]


def _said(world):
    return "\n".join(line for _, line in world.logs)


def test_execute_down_closes_a_window_once_all_its_tabs_exit(world):
    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.typed == _typed(world, FIRST)
    assert result["exited"] == [("app-a", CWD_A)]
    assert result["timed_out"] == []
    assert result["closed"] == [1]
    # Its dead tab first, through the tab's own button, then the window.
    assert world.desk.closed_tabs == [world.tab]
    assert world.desk.close_attempts == [1]
    assert world.desk.closed_windows == [1]


def test_a_restart_leaves_the_tab_and_its_window_standing(world):
    """close_emptied=False: the session comes back into that very tab, so
    neither may close, nor is its loop told to - and no line explains the
    window by tabs nobody opened, since it stands because the caller asked it
    to."""
    result = teardown_mod.execute_down([world.plan()], log=world.log, close_emptied=False)

    assert result == {"exited": [("app-a", CWD_A)], "timed_out": [], "closed": [],
                      "left_open": [1]}
    assert world.desk.closed_tabs == [] and world.desk.close_attempts == []
    assert world.marked == [None] * len(FIRST)
    assert "open" not in _said(world)


def test_a_codex_target_is_quit_with_codex_s_keys(world, monkeypatch):
    """The kind travels with the target, from the census that found it. It
    used to travel beside the plan in a map keyed by directory, and one the
    map missed got `/exit` typed into a Codex tab."""
    world.kind, world.quits_on = "codex", 2
    monkeypatch.setattr(discover_mod, "census",
                        lambda: pytest.fail("asked the machine for the kind"))

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.typed == _typed(world, ["{Esc}", "{Ctrl}c", "{Ctrl}c"])
    assert result["exited"] == [("app-a", CWD_A)]


def test_execute_down_resends_exit_after_a_partial_wait(world):
    """If a session hasn't exited by EXIT_RETRY_AFTER_SECONDS - the concrete
    case being Claude Code's own /exit confirmation when background agents
    are still running, which the first /exit alone does not satisfy -
    resending it once should give it another chance before the full
    timeout. The resend must NOT dismiss an overlay first: Escape would
    cancel that very confirmation instead of answering it."""
    world.quits_on = 2

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.typed == _typed(world, FIRST + RESEND)
    assert world.desk.focused == [1, 1]  # re-foregrounded before resending
    # Resent - the window brought forward again - at the first poll past
    # EXIT_RETRY_AFTER_SECONDS, counted from the first send: not before, and
    # not a poll later.
    waited = world.desk.focused_at[1] - world.submits[0]
    assert teardown_mod.EXIT_RETRY_AFTER_SECONDS <= waited
    assert waited < teardown_mod.EXIT_RETRY_AFTER_SECONDS + 2 * teardown_mod.EXIT_POLL_SECONDS
    assert "resending /exit" in _said(world)
    assert result["exited"] == [("app-a", CWD_A)]
    assert result["timed_out"] == []


def test_a_session_that_never_quits_is_resent_to_once_and_left_alone(world):
    """The resend is a single extra attempt, not a repeated poke. Then it
    times out, and keeps its tab: closing that would kill the session."""
    world.quits_on = None

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.typed == _typed(world, FIRST + RESEND)  # never more
    # Given up EXIT_TIMEOUT_SECONDS after the first send, at the first poll
    # past it.
    [gave_up] = [t for t, line in world.logs if "did not exit" in line]
    waited = gave_up - world.submits[0]
    assert teardown_mod.EXIT_TIMEOUT_SECONDS <= waited
    assert waited < teardown_mod.EXIT_TIMEOUT_SECONDS + 2 * teardown_mod.EXIT_POLL_SECONDS
    assert result == {"exited": [], "timed_out": [("app-a", CWD_A)], "closed": [],
                      "left_open": [1]}
    assert world.desk.closed_tabs == [] and world.desk.close_attempts == []


def test_a_resend_that_typed_nothing_is_not_said_to_have_resent(world, monkeypatch):
    """The session ends as its tab is brought forward for the second time."""
    world.quits_on = None
    focus = world.desk.set_foreground

    def focusing(hwnd):
        if world.desk.focused:
            world.procs.end(111)
        return focus(hwnd)

    monkeypatch.setattr(win32_mod, "set_foreground", focusing)

    teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.focused == [1, 1]
    assert world.desk.typed == _typed(world, FIRST)
    assert "resend" not in _said(world)


def test_execute_down_logs_when_the_resend_cannot_foreground(world):
    """The retry's foreground failure must be logged like the initial send's
    is - silently discarding it left operators with no clue the resend
    never actually happened."""
    world.quits_on = None
    # The window takes the focus once, then refuses it.
    world.desk.on_key(lambda into, key: key == "{Enter}" and world.desk.unfocusable.add(1))

    teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.typed == _typed(world, FIRST), "typed without the focus"
    assert any("resend" in line and "app-a" in line for _, line in world.logs)
    assert world.desk.close_attempts == [], "tried to close the window of a session that never exited"


@pytest.mark.parametrize("other", ["visible", "unread"])
def test_execute_down_never_closes_a_window_with_a_non_claude_tab(world, other):
    """A manual/plain tab shares the window: two tabs, one target. Whether
    the strip still shows it afterwards ("visible") or not ("unread": gone
    from the strip, or never read from it), the plan said the window holds
    a tab this teardown did not touch, and that alone keeps it open - the
    recount after the tabs close is a second guard, not this one."""
    if other == "visible":
        world.desk.add_tab(1, "Windows PowerShell")

    result = teardown_mod.execute_down([world.plan(total_tabs=2)], log=world.log)

    assert world.desk.typed == _typed(world, FIRST)
    assert result["exited"] == [("app-a", CWD_A)]
    assert result["closed"] == []
    assert result["left_open"] == [1]
    # The dead tab goes all the same; only the window stays.
    assert world.desk.closed_tabs == [world.tab]
    assert world.desk.close_attempts == []
    assert "tabs this teardown did not touch" in _said(world)
    assert "gained a tab" not in _said(world)


def test_a_tab_opened_during_teardown_keeps_its_window_open(world):
    """total_tabs was counted when the plan was built, and teardown can spend
    EXIT_TIMEOUT_SECONDS on every target since. A tab opened meanwhile - by
    the user, by `reloaded open` - is in neither number, and WM_CLOSE would
    take it and its session with the window."""
    world.desk.on_key(lambda into, key: key == "{Enter}" and world.desk.add_tab(1, "new-repo"))

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert (result["closed"], result["left_open"]) == ([], [1])
    assert world.desk.close_attempts == []
    assert "gained a tab" in _said(world)


@pytest.mark.parametrize("quits_on, closed", [(1, [1]), (None, [])])
def test_a_window_that_cannot_be_read_is_closed_unless_a_session_is_left(
        world, quits_on, closed):
    """Unreadable is not evidence that something is in it: read as that, it
    would strand a window on every UIA hiccup. A session that never quit is,
    and needs no reading."""
    world.desk.unreadable.add(1)
    world.quits_on = quits_on

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert result["closed"] == world.desk.close_attempts == closed


def test_a_session_opened_in_a_window_that_cannot_be_read_keeps_it_open(world, monkeypatch):
    """Its tab cannot be seen, but its shell says which window it is in."""
    def opens(into, key):
        world.desk.unreadable.add(1)
        monkeypatch.setattr(discover_mod, "agent_in", {1: True}.get)

    world.desk.on_key(opens)

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert (result["left_open"], world.desk.close_attempts) == ([1], [])


def test_execute_down_never_types_into_a_window_that_did_not_actually_foreground(world):
    """select_tab returning False means SetForegroundWindow was refused by
    the OS — sending keystrokes anyway could type '/exit' into whatever
    unrelated window actually has focus. Must skip, not guess. Nor is it
    armed: it will not read a marker, and one left on disk is a booby trap
    for the user's next manual exit."""
    world.desk.unfocusable.add(1)
    armed = []

    result = teardown_mod.execute_down([world.plan()], log=world.log,
                                       before_exit=armed.append)

    assert (world.desk.typed, armed) == ([], [])
    assert teardown_mod._send_exit(1, world.plan().targets[0]) == (False, 0, False)
    # Nor waited on, or looked at, a session that was never asked to quit.
    assert world.clock.now == 0
    assert world.polls == 0
    assert result["timed_out"] == [("app-a", CWD_A)]
    assert result["left_open"] == [1]
    assert world.desk.close_attempts == []


def test_execute_down_reports_close_failure_without_crashing(world):
    # Still a live window - it refused WM_CLOSE rather than having vanished,
    # which is what makes this a reportable failure instead of a self-close.
    world.desk.refuse_close.add(1)

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.close_attempts == [1]
    assert result["closed"] == []
    assert result["left_open"] == [1]


def test_execute_down_counts_a_self_closed_window_as_closed(world):
    """A window whose last tab closed itself is gone before WM_CLOSE lands.

    close_window returns False for a destroyed HWND for the same reason it does
    for a foreign one - the class check - so without is_wt_window this would be
    reported as a failure to close a window that is already exactly where the
    caller wanted it.
    """
    world.desk.closes_when_empty = True

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.closed_windows == [], "the window went with its last tab"
    assert result["closed"] == [1]
    assert result["left_open"] == []


# ── aimed again before every key, and what is said when nothing went out ──


@pytest.mark.parametrize("lose, sends", [
    (lambda w: w.procs.end(111), 1),
    # Its pid handed to another process: known by its start time as well.
    (lambda w: w.procs.add(111, "node.exe", created=999.0), 1),
    # Still running, so it is asked once more - and that send stops as short.
    (lambda w: w.desk.selected.update({1: w.desk.windows[1][1]}), 2),
    (lambda w: setattr(w.desk, "foreground", None), 2),
    (lambda w: setattr(w.desk, "foreground", 2), 2),
], ids=["ended", "pid reused", "another tab", "no terminal", "another terminal"])
def test_no_key_follows_one_after_which_the_aim_is_lost(world, lose, sends):
    """Selection is proved once a send, and the keys after it are more than a
    second apart: long enough for the session to end, for another tab to take
    its window, or another window the focus, which SendKeys follows."""
    world.desk.add_tab(1, "neighbour")
    world.desk.window(2, "elsewhere")
    world.desk.on_key(lambda into, key: key == "/exit" and lose(world))

    teardown_mod.execute_down([world.plan(total_tabs=2)], log=world.log)

    assert world.desk.typed == _typed(world, ["{Esc}"] + ["/exit"] * sends)
    assert "sent /exit" in _said(world)


def test_a_session_gone_before_its_turn_is_neither_typed_at_nor_armed(world):
    """Its loop has already looked for a marker, so one armed now would wait
    for the user's next quit there. And "sent /exit" would describe something
    that did not happen, in the log a user reads to decide whether to look."""
    world.procs.end(111)
    armed = []

    result = teardown_mod.execute_down([world.plan()], log=world.log,
                                       before_exit=armed.append)

    assert (world.desk.typed, armed) == ([], [])
    assert "had already gone" in _said(world)
    assert "sent /exit" not in _said(world)
    assert result["exited"] == [("app-a", CWD_A)]


@pytest.mark.parametrize("escape, said", [
    # #62: at Claude Code's folder-trust dialog the Escape sent ahead of
    # /exit means "No, exit".
    (lambda w: w.procs.end(111), "app-a ended before /exit was typed"),
    (lambda w: setattr(w.desk, "foreground", 2), "app-a lost focus before /exit was typed"),
], ids=["ended", "lost focus"])
def test_a_session_there_for_its_turn_is_not_said_to_have_gone(world, escape, said):
    world.desk.on_key(lambda into, key: key == "{Esc}" and escape(world))

    teardown_mod.execute_down([world.plan()], log=world.log)

    assert said in _said(world)
    assert "had already gone" not in _said(world)


def test_each_target_is_armed_as_its_own_turn_comes(fake_desktop, fake_processes):
    """Just before its own keys. Up front, a marker had to stay valid for the
    whole batch - 20s of wait per target - and the sixth outlived its TTL;
    after them, the shell has already decided to close. The stop for its loop
    is written then too, and all of them are removed at the end."""
    tabs = fake_desktop.window(1, "app-a", "app-b")
    cwds = {111: CWD_A, 222: CWD_B}
    for shell, session in ((10, 111), (20, 222)):
        _loop_tab(fake_processes, shell, session, cwds[session])
    order, stops = [], []

    def quits(tab, key):
        order.append(key)
        if key == "{Esc}":
            stops.append((_marker(10), _marker(20)))
        if key == "{Enter}":
            fake_processes.end([111, 222][tabs.index(tab)])

    fake_desktop.on_key(quits)
    plan = _plan(1, 2, [target(tab.Name, cwds[pid], pid, tab, created=float(pid))
                        for tab, pid in zip(list(tabs), cwds)])

    teardown_mod.execute_down([plan], log=lambda *_: None, before_exit=order.append)

    assert order == [CWD_A, *FIRST, CWD_B, *FIRST]
    assert stops == [("stop", None), ("stop", "stop")]
    assert (_marker(10), _marker(20)) == (None, None)


# ── the stop left for the loop in each tab being emptied ─────────────────
#
# A reloaded tab does not close when its session ends: it waits for an Enter
# to start it again (deploy.ended_prompt). Under `down`, an Enter landing
# between the exit and the tab's close would start it again, and the close
# would end what it had just started.


@pytest.mark.parametrize("argv, stopped", [
    (None, True),
    # An earlier restart may have left the loop in it, which its command line
    # does not show; in one that runs none, nothing reads it.
    (["pwsh"], True),
    # May take it for something else - a command to run, say.
    (["pwsh", "-Command", "$rlV=99; while ($true) { claude }"], False),
], ids=["loop", "hand", "another version"])
def test_a_stop_goes_to_every_shell_whose_loop_reads_it(world, argv, stopped):
    """Over a restart a timed-out `restart` left armed there, which would
    start the session again under the teardown that then closes the tab."""
    if argv is not None:
        world.procs.procs[10].argv = argv
    shell_marker(10).write_text("restart", encoding="utf-8")

    teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.marked == ["stop" if stopped else "restart"] * len(FIRST)
    assert _marker(10) == (None if stopped else "restart")


def test_a_holdout_that_quits_later_keeps_its_tab(world):
    world.quits_on = None

    teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.marked == ["stop"] * len(FIRST + RESEND)
    assert _marker(10) is None


def test_a_marker_rewritten_since_is_not_removed(world):
    """A `restart` written over the stop meanwhile is someone's request."""
    world.desk.on_key(lambda into, key: shell_marker(10).write_text("restart", encoding="utf-8"))

    teardown_mod.execute_down([world.plan()], log=world.log)

    assert _marker(10) == "restart"


def test_a_target_whose_shell_cannot_be_read_is_still_asked_to_quit(world):
    world.procs.end(10)

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert result["exited"] == [("app-a", CWD_A)]
    assert world.marked == [None] * len(FIRST)
