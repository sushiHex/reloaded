"""Tests for reloaded.teardown — the `down` command's plan/execute pair.

UIA (win32.list_wt_windows / tabs.list_tab_items) and the live-session set
are monkeypatched at the module boundary, matching test_capture.py's
convention for the same underlying dependencies.
"""
from __future__ import annotations

import types

import pytest

import reloaded.agents as agents_mod
import reloaded.discover as discover_mod
import reloaded.teardown as teardown_mod
from conftest import OpaqueTab, census_of, target
from reloaded.paths import norm

REPOS = r"C:\Users\k\repos"
CWD_A = r"C:\Users\k\repos\app-a"
CWD_B = r"C:\Users\k\repos\app-b"


def _stub_discovery(monkeypatch, *, live: dict, title_map: dict):
    monkeypatch.setattr(teardown_mod.discover, "census", lambda: census_of(live))
    monkeypatch.setattr(teardown_mod.discover, "title_to_cwd", lambda index: dict(title_map))
    monkeypatch.setattr(teardown_mod.discover, "transcript_index", lambda: {})


# ── plan_down ────────────────────────────────────────────────────────────


def test_plan_down_groups_live_claude_tabs_by_window(monkeypatch):
    _stub_discovery(
        monkeypatch,
        live={norm(CWD_A): 111, norm(CWD_B): 222},
        title_map={},
    )
    monkeypatch.setattr(teardown_mod.win32, "list_wt_windows", lambda: [1, 2])
    monkeypatch.setattr(
        teardown_mod.tabs,
        "list_tab_items",
        lambda hwnd: {1: [("app-a", OpaqueTab())], 2: [("app-b", OpaqueTab())]}[hwnd],
    )

    plans = teardown_mod.plan_down(REPOS)

    assert [p.hwnd for p in plans] == [1, 2]
    assert plans[0].total_tabs == 1 and len(plans[0].targets) == 1
    t = plans[0].targets[0]
    assert t.title == "app-a"
    assert norm(t.cwd) == norm(CWD_A)
    assert t.pid == 111
    assert t.agent.kind == "claude"


def test_plan_down_counts_an_unnameable_tab_toward_total_tabs(monkeypatch):
    """A tab whose title cleans to "" still occupies the window.

    Dropping it during enumeration made total_tabs smaller than the window's
    real tab count, so `len(targets) == total_tabs` went true and execute_down
    sent WM_CLOSE to a window that still held that tab.
    """
    _stub_discovery(monkeypatch, live={norm(CWD_A): 111}, title_map={})
    monkeypatch.setattr(teardown_mod.win32, "list_wt_windows", lambda: [1])
    monkeypatch.setattr(
        teardown_mod.tabs,
        "list_tab_items",
        lambda hwnd: [("app-a", OpaqueTab()), ("", OpaqueTab())],
    )

    plans = teardown_mod.plan_down(REPOS)

    assert len(plans) == 1
    assert plans[0].total_tabs == 2, "the unnameable tab vanished from the count"
    assert len(plans[0].targets) == 1, "the unnameable tab must not be a target"


def test_plan_down_reuses_a_precomputed_live_and_title_map(monkeypatch):
    """A caller that already has a discovery snapshot (restart, right after
    its own capture) can pass it straight through instead of paying for
    another process walk and transcript-corpus walk."""
    calls = []
    monkeypatch.setattr(
        teardown_mod.discover,
        "census",
        lambda: calls.append("census") or census_of({}),
    )
    monkeypatch.setattr(
        teardown_mod.discover,
        "transcript_index",
        lambda: calls.append("transcript_index") or {},
    )
    monkeypatch.setattr(teardown_mod.win32, "list_wt_windows", lambda: [1])
    monkeypatch.setattr(
        teardown_mod.tabs, "list_tab_items", lambda hwnd: [("app-a", OpaqueTab())]
    )

    plans = teardown_mod.plan_down(
        REPOS, census=census_of({norm(CWD_A): 111}), title_map={}
    )

    assert calls == []  # neither discovery call was made — the passthrough was used
    assert plans[0].targets[0].pid == 111  # pid came from the passed-in census


def test_plan_down_records_non_claude_tabs_as_extra_but_not_a_target(monkeypatch):
    _stub_discovery(monkeypatch, live={norm(CWD_A): 111}, title_map={})
    monkeypatch.setattr(teardown_mod.win32, "list_wt_windows", lambda: [1])
    monkeypatch.setattr(
        teardown_mod.tabs,
        "list_tab_items",
        lambda hwnd: [("app-a", OpaqueTab()), ("Windows PowerShell", OpaqueTab())],
    )

    plans = teardown_mod.plan_down(REPOS)

    assert len(plans) == 1
    assert plans[0].total_tabs == 2  # both tabs counted
    assert len(plans[0].targets) == 1  # only the Claude one is a target
    assert plans[0].targets[0].title == "app-a"


def test_plan_down_skips_a_window_with_no_live_claude_tabs(monkeypatch):
    _stub_discovery(monkeypatch, live={}, title_map={})
    monkeypatch.setattr(teardown_mod.win32, "list_wt_windows", lambda: [1])
    monkeypatch.setattr(
        teardown_mod.tabs, "list_tab_items", lambda hwnd: [("Windows PowerShell", OpaqueTab())]
    )

    assert teardown_mod.plan_down(REPOS) == []


# ── which session a tab holds: the census's, by directory and kind ───────


def _window_of(monkeypatch, *titles):
    monkeypatch.setattr(teardown_mod.win32, "list_wt_windows", lambda: [1])
    monkeypatch.setattr(teardown_mod.tabs, "list_tab_items",
                        lambda hwnd: [(t, OpaqueTab()) for t in titles])


def _shared_dir_census(*sessions):
    return discover_mod.Census.of(
        discover_mod.Session(pid, CWD_A, kind, started, None)
        for pid, kind, started in sessions)


def test_a_marked_tab_holds_the_session_of_its_kind(monkeypatch):
    """Claude and Codex in one directory. The Codex-marked tab is the Codex
    session - its pid, its quit keys, its start time - not whichever session
    the directory happened to list last."""
    _window_of(monkeypatch, agents_mod.tab_label("codex", CWD_A))
    census = _shared_dir_census((222, "codex", 2.0), (333, "claude", 3.0))

    plans = teardown_mod.plan_down(REPOS, census=census, title_map={})

    t = plans[0].targets[0]
    assert (t.pid, t.agent.kind, t.created) == (222, "codex", 2.0)
    assert t.title == "app-a", "the kind mark is not part of the printed name"


def test_an_unmarked_tab_holds_the_last_session_in_its_directory(monkeypatch):
    """A tab started by hand carries no mark, so its directory is all its
    title says: the census's last session there, as `live` has always kept."""
    _window_of(monkeypatch, "app-a")
    census = _shared_dir_census((222, "codex", 2.0), (333, "claude", 3.0))

    plans = teardown_mod.plan_down(REPOS, census=census, title_map={})

    t = plans[0].targets[0]
    assert (t.pid, t.agent.kind) == (333, "claude")


def test_a_marked_tab_whose_kind_is_not_running_there_is_no_target(monkeypatch):
    """Its session has ended and the one still running in that directory is
    in another tab. Aimed at this one, the quit keys would go to an idle
    prompt while the wait watched a session nobody asked to quit."""
    _window_of(monkeypatch, agents_mod.tab_label("codex", CWD_A),
               agents_mod.tab_label("claude", CWD_A))
    census = _shared_dir_census((333, "claude", 3.0))

    plans = teardown_mod.plan_down(REPOS, census=census, title_map={})

    assert [(t.pid, t.agent.kind) for t in plans[0].targets] == [(333, "claude")]
    assert plans[0].total_tabs == 2, "the idle tab still occupies the window"


# ── execute_down ─────────────────────────────────────────────────────────
#
# Run against conftest's fakes rather than stubs of teardown's own helpers:
# the real select_tab and send_quit_keystrokes type into a fake Terminal
# window, the session is a process in a fake process table that ends when
# its quit lands, and the waits run on a fake clock - at production's own
# timeouts, in no time.

FIRST = ["{Esc}", "/exit", "{Enter}"]  # dismiss an overlay, then Claude's quit
RESEND = ["/exit", "{Enter}"]          # and never Escape on the resend


def _plan(hwnd, total_tabs, targets):
    return teardown_mod.WindowPlan(hwnd=hwnd, total_tabs=total_tabs, targets=targets)


@pytest.fixture
def world(fake_desktop, fake_processes, fake_clock, monkeypatch):
    """Window 1 holding app-a's tab, its Claude session pid 111 running.

    The session quits on the `quits_on`-th Enter typed into its tab - the
    first, unless a test changes it; None never quits. `plan(total_tabs)` is
    the teardown plan for that one target. `enters` holds the clock's time at
    each Enter, `polls` counts the looks at the session, and `log` records
    each line with its time."""
    [tab] = fake_desktop.window(1, "app-a")
    fake_processes.add(111, "claude.exe", created=0.0)
    world = types.SimpleNamespace(desk=fake_desktop, clock=fake_clock, tab=tab,
                                  quits_on=1, enters=[], polls=0, logs=[])

    def quit_on_enter(into, key):
        if into is tab and key == "{Enter}":
            world.enters.append(fake_clock.now)
            if len(world.enters) == world.quits_on:
                fake_processes.end(111)

    fake_desktop.on_key(quit_on_enter)
    looked = discover_mod.same_process

    def counted(*a, **kw):
        world.polls += 1
        return looked(*a, **kw)

    # Counts, and answers from fake_processes all the same.
    monkeypatch.setattr(discover_mod, "same_process", counted)
    world.plan = lambda total_tabs=1: _plan(
        1, total_tabs=total_tabs, targets=[target("app-a", CWD_A, 111, tab)])
    world.log = lambda line: world.logs.append((fake_clock.now, line))
    return world


def _typed(world, keys):
    """Every key typed, where it landed: all of them into app-a's tab."""
    return [(1, world.tab, k) for k in keys]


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
    waited = world.desk.focused_at[1] - world.enters[0]
    assert teardown_mod.EXIT_RETRY_AFTER_SECONDS <= waited
    assert waited < teardown_mod.EXIT_RETRY_AFTER_SECONDS + 2 * teardown_mod.EXIT_POLL_SECONDS
    assert result["exited"] == [("app-a", CWD_A)]
    assert result["timed_out"] == []


def test_execute_down_only_resends_once(world):
    """A session that still hasn't exited after the retry just times out
    normally - the resend is a single extra attempt, not a repeated poke."""
    world.quits_on = None

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.typed == _typed(world, FIRST + RESEND)  # never more
    # Given up EXIT_TIMEOUT_SECONDS after the first send, at the first poll
    # past it.
    [(gave_up, _)] = [(t, line) for t, line in world.logs if "did not exit" in line]
    waited = gave_up - world.enters[0]
    assert teardown_mod.EXIT_TIMEOUT_SECONDS <= waited
    assert waited < teardown_mod.EXIT_TIMEOUT_SECONDS + 2 * teardown_mod.EXIT_POLL_SECONDS
    assert result["timed_out"] == [("app-a", CWD_A)]
    assert world.desk.close_attempts == [], "tried to close a holdout's window"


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


def test_execute_down_leaves_window_open_when_a_tab_times_out(world):
    world.quits_on = None

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert result["timed_out"] == [("app-a", CWD_A)]
    assert result["exited"] == []
    assert result["closed"] == []
    assert result["left_open"] == [1]
    assert world.desk.closed_tabs == [] and world.desk.close_attempts == []


@pytest.mark.parametrize("other", ["visible", "unread"])
def test_execute_down_never_closes_a_window_with_a_non_claude_tab(world, other):
    """A manual/plain tab shares the window: two tabs, one target. Whether
    the strip still shows it afterwards ("visible") or not ("unread": gone
    from the strip, or never read from it), the plan said the window holds
    a tab this teardown did not touch, and that alone keeps it open - the
    recount after the tabs close is a second guard, not this one."""
    if other == "visible":
        world.desk.windows[1].append(type(world.tab)(world.desk, 1, "Windows PowerShell"))

    result = teardown_mod.execute_down([world.plan(total_tabs=2)], log=world.log)

    assert world.desk.typed == _typed(world, FIRST)
    assert result["exited"] == [("app-a", CWD_A)]
    assert result["closed"] == []
    assert result["left_open"] == [1]
    assert world.desk.close_attempts == []
    assert any("tabs this teardown did not touch" in line for _, line in world.logs)


def test_execute_down_never_types_into_a_window_that_did_not_actually_foreground(world):
    """select_tab returning False means SetForegroundWindow was refused by
    the OS — sending keystrokes anyway could type '/exit' into whatever
    unrelated window actually has focus. Must skip, not guess."""
    world.desk.unfocusable.add(1)

    result = teardown_mod.execute_down([world.plan()], log=world.log)

    assert world.desk.typed == []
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
