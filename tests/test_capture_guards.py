"""Guards added after a max-effort review found silent, damaging failures.

Each test names the failure it prevents, not the code shape it asserts.
"""
from __future__ import annotations

import threading
import time
from collections import Counter

import pytest

import reloaded.__main__ as main_mod
import reloaded.tabs as tabs_mod
from reloaded.__main__ import _capture_shrinkage, _unresolved_sessions
from reloaded.capture import merge_pinned
from reloaded.discover import Census
from reloaded.layout import Layout, save, Tab, Window
from reloaded.paths import norm
from conftest import census_of, make_layout, make_window, park

CWD_A = "C:\\repos\\alpha"
CWD_B = "C:\\repos\\beta"


def _lo(*cwds_per_window, pinned=()):
    windows = []
    for cwds in cwds_per_window:
        windows.append(
            Window(
                monitor="\\\\.\\DISPLAY1",
                rect=[0, 0, 100, 100],
                state="normal",
                dpi=96,
                inset=[0, 0, 0, 0],
                tabs=[Tab(cwd=c, title=c, pinned=(c in pinned)) for c in cwds],
            )
        )
    return Layout(version=3, saved_ts="now", monitors=[], windows=windows)


# ── the capture must not quietly shrink the layout ──────────────────────


def _tabs(names):
    """A tab in a directory of each name: "alpha" is a Claude one, "alpha
    codex" a Codex one and "alpha parked" a parked Codex one."""
    return [Tab(cwd=rf"C:\repos\{name}", title=name, parked=kind == "parked",
                agent="codex" if kind else "claude")
            for name, _space, kind in (n.partition(" ") for n in names)]


@pytest.mark.parametrize("saved, captured, running, lost", [
    # A window whose tab read timed out: beta did not go away, the capture
    # failed to see it - and the reconcile wrote that over a good layout.
    (["alpha", "beta"], ["alpha"], ["alpha", "beta"], "beta"),
    # Beta was closed. Refusing every shrink would wedge the reconcile against
    # a layout that could only ever grow.
    (["alpha", "beta"], ["alpha"], ["alpha"], ""),
    # By directory, or as a set, the tab that was kept stood in for the other.
    (["alpha", "alpha codex"], ["alpha"], ["alpha", "alpha codex"], "alpha"),
    (["alpha", "alpha"], ["alpha"], ["alpha", "alpha"], "alpha"),
    (["alpha", "alpha codex"], ["alpha"], ["alpha"], ""),
    (["alpha", "alpha"], ["alpha"], ["alpha"], ""),
    # A captured parked tab answers for no live session.
    (["alpha codex", "alpha parked"], ["alpha parked"], ["alpha codex"], "alpha"),
    # Nor is a tab that was and is parked a session the capture lost: the one
    # running there is one the layout never had.
    (["alpha parked"], ["alpha parked"], ["alpha codex"], ""),
    # Taken back since, it is a session again.
    (["alpha parked"], [], ["alpha codex"], "alpha"),
    (list("abcdefgh"), [], list("abcdefgh"), "a, b, c, d, e, f (+2 more)"),
])
def test_a_save_is_refused_for_a_session_still_running(tmp_path, saved, captured, running, lost):
    path = tmp_path / "layout.json"
    save(make_layout([make_window([0, 0, 100, 100], _tabs(saved))]), path)
    fresh = make_layout([make_window([0, 0, 100, 100], _tabs(captured))])
    for tab in fresh.tabs():
        if tab.parked:
            park(tab.cwd, tab.agent)
    live = {}
    for pid, tab in enumerate(_tabs(running), 1):
        live.setdefault(norm(tab.cwd), []).append((pid, tab.agent))

    detail = _capture_shrinkage(fresh, path, Census(live))

    count, _said, names = detail.partition(" running session(s) missing from this capture — ")
    assert names == lost
    assert count == ("" if not lost else "8" if "more" in lost else "1")


def test_a_session_the_captures_own_walk_could_not_read_still_blocks(tmp_path,
                                                                     monkeypatch):
    """The capture and its guard share one walk. A session whose process
    could not be read during it is missing from both, and judged by that walk
    alone it reads as closed and is saved away. A capture that dropped a
    saved tab is judged again against a walk of its own."""
    path = tmp_path / "layout.json"
    save(_lo([CWD_A, CWD_B]), path)
    monkeypatch.setattr(main_mod.discover_mod, "running", lambda: Counter(
        {(norm(CWD_A), "claude"): 1, (norm(CWD_B), "claude"): 1}))

    detail = _capture_shrinkage(_lo([CWD_A]), path, census_of({norm(CWD_A): 1}))

    assert "beta" in detail, detail


def test_a_capture_that_kept_every_saved_tab_walks_nothing_more(tmp_path, monkeypatch):
    path = tmp_path / "layout.json"
    save(_lo([CWD_A]), path)
    monkeypatch.setattr(main_mod.discover_mod, "running",
                        lambda: pytest.fail("a second walk for a capture that lost nothing"))

    assert _capture_shrinkage(_lo([CWD_A, CWD_B]), path,
                              census_of({norm(CWD_A): 1, norm(CWD_B): 2})) == ""


def test_no_saved_layout_never_blocks_a_first_capture(tmp_path):
    assert _capture_shrinkage(_lo([CWD_A]), tmp_path / "missing.json",
                              census_of({})) == ""


# ── an unrecognised title must be visible, not silent ───────────────────


def test_every_session_with_no_tab_of_its_own_is_named():
    """strip_glyph leaves an unfamiliar spinner attached, so the tab resolves
    to nothing and is dropped. Safe, but silent - which is how the last stale
    frame list went unnoticed. Per session: alpha's captured Claude tab does
    not answer for its Codex one, nor for a second Claude; nor does a parked
    tab, whose session is not running."""
    fresh = _lo([CWD_A])
    fresh.windows[0].tabs.append(Tab(cwd=CWD_B, title="beta", parked=True))
    running = Counter({(norm(CWD_A), "claude"): 2, (norm(CWD_A), "codex"): 1,
                       (norm(CWD_B), "claude"): 1})

    assert _unresolved_sessions(fresh, running) == ["alpha", "alpha", "beta"]
    assert _unresolved_sessions(fresh, Counter({(norm(CWD_A), "claude"): 1})) == []


# ── a pin outlives the session it launched ──────────────────────────────


def test_a_pin_survives_a_capture_taken_while_that_repo_is_running():
    """The pin used to last exactly until its first successful launch: a
    capture saw an ordinary running tab, merge_pinned skipped it, and the repo
    vanished for good the next time the session closed."""
    previous = _lo([CWD_A, CWD_B], pinned={CWD_B})
    fresh = _lo([CWD_A, CWD_B])  # beta is running now, so not marked pinned

    merged = merge_pinned(fresh, previous)

    beta = [t for w in merged.windows for t in w.tabs if norm(t.cwd) == norm(CWD_B)]
    assert len(beta) == 1, "the pinned repo was duplicated"
    assert beta[0].pinned is True, "the pin was dropped once the repo was running"


# ── the tab-read timeout must not hold the process open ─────────────────


def test_a_hung_tab_read_does_not_keep_the_interpreter_alive(monkeypatch, capsys):
    """shutdown(wait=False) does not abandon a worker: threading._shutdown()
    joins every live non-daemon thread before any atexit hook, so a hung COM
    call kept the whole command alive long past its timeout."""
    started = threading.Event()

    def hangs(hwnd, wait):
        started.set()
        time.sleep(30)

    monkeypatch.setattr(tabs_mod, "_list_tab_items_uia", hangs)

    began = time.monotonic()
    assert tabs_mod.list_tab_items(1, timeout=0.2) == []
    assert time.monotonic() - began < 1.0, "it did not return at its timeout"
    assert "tab read timed out" in capsys.readouterr().err
    assert started.wait(5), "the worker never ran"

    worker = next(
        (t for t in threading.enumerate() if t.name.startswith("reloaded-uia-")),
        None,
    )
    assert worker is not None, "worker thread not found"
    assert worker.daemon is True, "a non-daemon worker is joined at exit"
