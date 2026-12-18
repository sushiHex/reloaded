"""Tests for reloaded.teardown — the `down` command's plan/execute pair.

UIA (win32.list_wt_windows / tabs.list_tab_items) and the live-session set
are monkeypatched at the module boundary, matching test_capture.py's
convention for the same underlying dependencies.
"""
from __future__ import annotations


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


def _plan(hwnd, total_tabs, targets):
    return teardown_mod.WindowPlan(hwnd=hwnd, total_tabs=total_tabs, targets=targets)


def _one_target():
    return _plan(1, total_tabs=1, targets=[target("app-a", CWD_A, 111, OpaqueTab())])


def test_execute_down_closes_a_window_once_all_its_tabs_exit(monkeypatch, teardown_desktop):
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.01)
    # The pid no longer exists on the first poll, simulating a clean exit.
    desk = teardown_desktop()

    result = teardown_mod.execute_down([_one_target()], log=lambda *_: None)

    assert result["exited"] == [("app-a", CWD_A)]
    assert result["timed_out"] == []
    assert result["closed"] == [1]
    assert desk.closed == [1]


def test_execute_down_resends_exit_after_a_partial_wait(monkeypatch, teardown_desktop):
    """If a session hasn't exited by EXIT_RETRY_AFTER_SECONDS - the concrete
    case being Claude Code's own /exit confirmation when background agents
    are still running, which the first /exit alone does not satisfy -
    resending it once should give it another chance before the full
    timeout. The resend must NOT dismiss an overlay first: Escape would
    cancel that very confirmation instead of answering it."""
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.02)
    monkeypatch.setattr(teardown_mod, "EXIT_RETRY_AFTER_SECONDS", 0.1)
    desk = teardown_desktop()

    send_calls = []
    monkeypatch.setattr(
        teardown_mod.tabs,
        "send_quit_keystrokes",
        lambda keys, *, dismiss_overlay=True, still_needed=None: send_calls.append(dismiss_overlay),
    )
    # Still "running" until the retry (2nd send) has happened.
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: len(send_calls) < 2)

    result = teardown_mod.execute_down([_one_target()], log=lambda *_: None)

    # Initial send dismisses an overlay; the resend must not.
    assert send_calls == [True, False]
    assert desk.selected == [1, 1]  # re-foregrounded before resending
    assert result["exited"] == [("app-a", CWD_A)]
    assert result["timed_out"] == []


def test_execute_down_only_resends_once(monkeypatch, teardown_desktop):
    """A session that still hasn't exited after the retry just times out
    normally - the resend is a single extra attempt, not a repeated poke."""
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.02)
    monkeypatch.setattr(teardown_mod, "EXIT_RETRY_AFTER_SECONDS", 0.05)
    teardown_desktop()
    send_calls = []
    monkeypatch.setattr(
        teardown_mod.tabs,
        "send_quit_keystrokes",
        lambda keys, *, dismiss_overlay=True, still_needed=None: send_calls.append(dismiss_overlay),
    )
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: True)  # never exits
    monkeypatch.setattr(
        teardown_mod.win32,
        "close_window",
        lambda hwnd: (_ for _ in ()).throw(AssertionError("must not close a holdout window")),
    )

    result = teardown_mod.execute_down([_one_target()], log=lambda *_: None)

    assert send_calls == [True, False]  # initial + exactly one resend, never more
    assert result["timed_out"] == [("app-a", CWD_A)]


def test_execute_down_logs_when_the_resend_cannot_foreground(monkeypatch, teardown_desktop):
    """The retry's foreground failure must be logged like the initial send's
    is - silently discarding it left operators with no clue the resend
    never actually happened."""
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.02)
    monkeypatch.setattr(teardown_mod, "EXIT_RETRY_AFTER_SECONDS", 0.05)
    desk = teardown_desktop()
    select_calls = []

    def fake_select(hwnd, item):
        select_calls.append(1)
        return len(select_calls) == 1  # succeeds initially, fails on the retry

    monkeypatch.setattr(teardown_mod.tabs, "select_tab", fake_select)
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: True)

    logs = []
    teardown_mod.execute_down([_one_target()], log=logs.append)

    assert any("resend" in line and "app-a" in line for line in logs)
    assert desk.closed == [], "closed the window of a session that never exited"


def test_execute_down_leaves_window_open_when_a_tab_times_out(monkeypatch, teardown_desktop):
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.01)
    teardown_desktop()
    # The pid never goes away -> the tab never "exits".
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: True)
    monkeypatch.setattr(
        teardown_mod.win32,
        "close_window",
        lambda hwnd: (_ for _ in ()).throw(AssertionError("must not close a window with a holdout")),
    )

    result = teardown_mod.execute_down([_one_target()], log=lambda *_: None)

    assert result["timed_out"] == [("app-a", CWD_A)]
    assert result["exited"] == []
    assert result["closed"] == []
    assert result["left_open"] == [1]


def test_execute_down_never_closes_a_window_with_a_non_claude_tab(monkeypatch, teardown_desktop):
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.01)
    teardown_desktop()  # the Claude tab exits
    monkeypatch.setattr(
        teardown_mod.win32,
        "close_window",
        lambda hwnd: (_ for _ in ()).throw(AssertionError("must not close a mixed window")),
    )

    # total_tabs=2 but only 1 target: a manual/plain tab shares this window.
    plan = _plan(1, total_tabs=2, targets=[target("app-a", CWD_A, 111, OpaqueTab())])
    result = teardown_mod.execute_down([plan], log=lambda *_: None)

    assert result["exited"] == [("app-a", CWD_A)]
    assert result["closed"] == []
    assert result["left_open"] == [1]


def test_execute_down_never_types_into_a_window_that_did_not_actually_foreground(
        monkeypatch, teardown_desktop):
    """select_tab returning False means SetForegroundWindow was refused by
    the OS — sending keystrokes anyway could type '/exit' into whatever
    unrelated window actually has focus. Must skip, not guess."""
    desk = teardown_desktop()
    monkeypatch.setattr(teardown_mod.tabs, "select_tab", lambda hwnd, item: False)
    monkeypatch.setattr(discover_mod, "same_process",
        lambda pid, *_: (_ for _ in ()).throw(AssertionError("must not poll without sending /exit")),
    )
    monkeypatch.setattr(
        teardown_mod.win32,
        "close_window",
        lambda hwnd: (_ for _ in ()).throw(AssertionError("must not close on a foreground failure")),
    )

    result = teardown_mod.execute_down([_one_target()], log=lambda *_: None)

    assert desk.typed == []
    assert result["timed_out"] == [("app-a", CWD_A)]
    assert result["left_open"] == [1]


def test_execute_down_reports_close_failure_without_crashing(monkeypatch, teardown_desktop):
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.01)
    teardown_desktop()
    monkeypatch.setattr(teardown_mod.win32, "close_window", lambda hwnd: False)
    # Still a live window (the fixture's is_wt_window) - it refused WM_CLOSE
    # rather than having vanished, which is what makes this a reportable
    # failure instead of a self-close.

    result = teardown_mod.execute_down([_one_target()], log=lambda *_: None)

    assert result["closed"] == []
    assert result["left_open"] == [1]


def test_execute_down_counts_a_self_closed_window_as_closed(monkeypatch, teardown_desktop):
    """A window whose last tab closed itself is gone before WM_CLOSE lands.

    close_window returns False for a destroyed HWND for the same reason it does
    for a foreign one - the class check - so without is_wt_window this would be
    reported as a failure to close a window that is already exactly where the
    caller wanted it.
    """
    monkeypatch.setattr(teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(teardown_mod, "EXIT_POLL_SECONDS", 0.01)
    teardown_desktop()
    monkeypatch.setattr(teardown_mod.win32, "close_window", lambda hwnd: False)
    monkeypatch.setattr(teardown_mod.win32, "is_wt_window", lambda hwnd: False)

    result = teardown_mod.execute_down([_one_target()], log=lambda *_: None)

    assert result["closed"] == [1]
    assert result["left_open"] == []
