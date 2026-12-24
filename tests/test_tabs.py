"""Tests for reloaded.tabs' selection/keystroke helpers used by `down`, plus
list_tab_items' timeout bound.

The real UIA walk (_list_tab_items_uia) is COM interop and, matching the
rest of this codebase's convention (see test_capture.py), is exercised
through a monkeypatched boundary rather than against real COM interop.
"""
from __future__ import annotations

import time

import reloaded.tabs as tabs_mod


def test_list_tab_items_returns_the_real_result_when_fast(monkeypatch):
    monkeypatch.setattr(
        tabs_mod, "_list_tab_items_uia", lambda hwnd: [("demo-app", object())]
    )
    result = tabs_mod.list_tab_items(123, timeout=2)
    assert [title for title, _item in result] == ["demo-app"]


def test_list_tab_items_keeps_an_unnameable_tab_that_tab_titles_omits(monkeypatch):
    """The two callers need different things from the same walk.

    An unnameable tab identifies nothing, so tab_titles omits it. It still
    occupies the window, so list_tab_items must report it: teardown counts
    those for WindowPlan.total_tabs, and dropping them made `down` close a
    window that still held one.
    """
    monkeypatch.setattr(
        tabs_mod,
        "_list_tab_items_uia",
        lambda hwnd: [("demo-app", object()), ("", object())],
    )

    assert len(tabs_mod.list_tab_items(1)) == 2, "the unnameable tab was dropped"
    assert tabs_mod.tab_titles(1) == ["demo-app"]


def test_list_tab_items_returns_empty_on_timeout_instead_of_blocking(monkeypatch):
    """The regression this guards: the underlying UIA calls have no timeout
    of their own, so a hung WT window previously blocked the caller
    indefinitely — both the 5-minute reconcile task (via capture -> tab_titles)
    and down/restart's interactive teardown path (via plan_down)."""

    def hangs(hwnd):
        time.sleep(5)
        return [("should never get here", object())]

    monkeypatch.setattr(tabs_mod, "_list_tab_items_uia", hangs)
    start = time.monotonic()
    result = tabs_mod.list_tab_items(123, timeout=0.2)
    elapsed = time.monotonic() - start
    assert result == []
    assert elapsed < 1.0, f"must return promptly at the timeout, took {elapsed:.2f}s"


def test_list_tab_items_still_propagates_a_real_failure(monkeypatch):
    """A genuine UIA failure (not a hang) must keep surfacing normally --
    only the "never returned" case degrades to an empty list."""

    def raises(hwnd):
        raise RuntimeError("UIA genuinely unavailable")

    monkeypatch.setattr(tabs_mod, "_list_tab_items_uia", raises)
    try:
        tabs_mod.list_tab_items(123, timeout=2)
        assert False, "expected the exception to propagate"
    except RuntimeError as exc:
        assert "UIA genuinely unavailable" in str(exc)


def test_the_walk_initializes_com_on_its_own_thread(monkeypatch):
    """#51: uiautomation imported on one thread and first used on another
    raised "CoInitialize has not been called" - 9 failed captures in a month.
    The walk runs on a new thread every call, so it initializes that one."""
    import sys
    import threading
    import types

    calls = []

    def note(what):
        calls.append((what, threading.get_ident()))

    class _Initializer:
        def __enter__(self):
            note("init")

        def __exit__(self, *exc):
            note("release")

    fake = types.SimpleNamespace(UIAutomationInitializerInThread=_Initializer,
                                 ControlFromHandle=lambda hwnd: note("use"))
    monkeypatch.setitem(sys.modules, "uiautomation", fake)

    try:
        tabs_mod.list_tab_items(123, timeout=2)
    except tabs_mod.UIAUnavailable:
        pass  # the fake has no control for it; only the order matters here

    assert [what for what, _t in calls] == ["init", "use", "release"]
    assert len({t for _w, t in calls}) == 1
    assert calls[0][1] != threading.get_ident()
