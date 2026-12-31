from __future__ import annotations

import json
import re
import sys
from dataclasses import replace

import pytest

from conftest import MONITORS, make_layout as _lo, make_window as _win, park, sessions_at

import reloaded.discover as discover_mod
import reloaded.tabs as tabs_mod
import reloaded.win32 as win32_mod
from reloaded.capture import build_layout, capture_live, merge_pinned, resolve_tab
from reloaded.layout import LAYOUT_VERSION, Layout, Tab, Window
from reloaded.paths import norm

# Bound at import, before the autouse fixture swaps in its empty answer.
real_sessions = discover_mod.sessions

REPOS = r"C:\Users\k\repos"


def test_a_capture_saves_the_desktop_as_it_stands(
        monkeypatch, tmp_path, fake_desktop, fake_processes):
    """Everything between the desktop and the layout: a window with a Codex
    and a Claude tab of one directory, which only the saved order tells apart,
    a tab renamed in its session, and one parked. What was closed since the
    last capture is gone, but for the pin."""
    app, chat, site, pin = (rf"C:\repos\{n}" for n in ("app", "chat", "site", "pin"))
    fake_desktop.window(100, "app", "", "a chat of mine", "site", "app")
    monkeypatch.setattr(win32_mod, "list_monitors", lambda: MONITORS)
    monkeypatch.setattr(win32_mod, "get_geometry",
                        lambda hwnd: ([1, 2, 3, 4], "maximized", "D2", 144))
    monkeypatch.setattr(win32_mod, "frame_inset", lambda hwnd: [9, 0, 9, 8])
    monkeypatch.setattr(win32_mod, "tab_shells", lambda: dict.fromkeys((10, 11, 12, 13), 100))
    monkeypatch.setattr(discover_mod, "sessions", real_sessions)
    for shell in (10, 11, 12, 13):
        fake_processes.add(shell, "pwsh.exe")
    fake_processes.add(20, "codex.exe", ppid=10, cwd=app, argv=["codex", "resume", "--last"])
    fake_processes.add(21, "claude.exe", ppid=11, cwd=app, argv=["claude", "-c"])
    fake_processes.add(22, "claude.exe", ppid=12, cwd=chat, argv=["claude", "--resume", "it"])
    park(site, command="codex resume a-thread", pid=13, created=13)
    monkeypatch.setattr(discover_mod, "default_projects_dir", lambda: tmp_path)
    (tmp_path / "chat").mkdir()
    (tmp_path / "chat" / "t.jsonl").write_text(
        json.dumps({"cwd": chat}) + "\n" + json.dumps({"customTitle": "a chat of mine"}) + "\n",
        encoding="utf-8")
    pinned = Tab(cwd=pin, title="pin", pinned=True)
    previous = _lo([_win([0, 0, 800, 600], [
        Tab(cwd=app, title="app", agent="claude"), Tab(cwd=r"C:\repos\closed", title="closed"),
        Tab(cwd=site, title="site", agent="codex"), Tab(cwd=app, title="app", agent="codex"),
        pinned])])

    lo = capture_live(r"C:\repos", previous)

    claude = Tab(cwd=app, title="app", low_confidence=True, command="claude -c")
    renamed = Tab(cwd=chat, title="a chat of mine", command="claude --resume it")
    parked = Tab(cwd=site, title="site", low_confidence=True, agent="codex",
                 command="codex resume a-thread", parked=True)
    codex = Tab(cwd=app, title="app", low_confidence=True, agent="codex",
                command="codex resume --last")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", lo.saved_ts)
    assert lo == Layout(
        version=LAYOUT_VERSION, saved_ts=lo.saved_ts, monitors=MONITORS,
        windows=[Window(monitor="D2", rect=[1, 2, 3, 4], state="maximized", dpi=144,
                        inset=[9, 0, 9, 8], tabs=[claude, renamed, parked, codex, pinned])])
    # The first capture there is: no order to follow, and nothing to keep.
    assert capture_live(r"C:\repos").windows[0].tabs == [codex, renamed, parked, claude]



@pytest.mark.parametrize("ppid, cwd", [
    (11, None),
    # Its line does not reach its shell: what started it has exited.
    (99, None), (99, r"C:\repos\app"),
])
def test_an_elevated_window_stops_a_save_only_with_an_agent_in_it(
        monkeypatch, fake_desktop, fake_processes, ppid, cwd):
    """One with a plain prompt stopped every save until it was closed (#92). An
    agent's directory there cannot be read: left out, its saved tab would be
    dropped as closed."""
    app = r"C:\repos\app"
    fake_desktop.window(100, "app")
    fake_desktop.window(200, "Administrator: PowerShell")
    fake_desktop.unreadable.add(200)
    monkeypatch.setattr(win32_mod, "list_monitors", lambda: MONITORS)
    monkeypatch.setattr(win32_mod, "get_geometry",
                        lambda hwnd: ([1, 2, 3, 4], "normal", "D2", 96))
    monkeypatch.setattr(win32_mod, "frame_inset", lambda hwnd: [0, 0, 0, 0])
    monkeypatch.setattr(win32_mod, "tab_shells", lambda: {10: 100, 11: 200})
    monkeypatch.setattr(discover_mod, "sessions", real_sessions)
    for shell in (10, 11):
        fake_processes.add(shell, "pwsh.exe")
    fake_processes.add(20, "claude.exe", ppid=10, cwd=app, argv=["claude"])

    assert [t.cwd for t in capture_live(r"C:\repos").tabs()] == [app]

    fake_processes.add(21, "claude.exe", ppid=ppid, cwd=cwd)
    with pytest.raises(tabs_mod.UIAUnavailable, match="0xC8"):
        capture_live(r"C:\repos")


def test_no_window_is_left_out_without_uiautomation(monkeypatch, fake_desktop):
    """Read as unreadable windows with nothing in them, the reason would go
    unsaid."""
    fake_desktop.window(100, "app")
    monkeypatch.setattr(tabs_mod, "agent_in", lambda hwnd: False)
    monkeypatch.setitem(sys.modules, "uiautomation", None)
    monkeypatch.setattr(win32_mod, "list_monitors", lambda: MONITORS)

    with pytest.raises(tabs_mod.UIAUnavailable, match="not installed"):
        capture_live(r"C:\repos")


def test_resolve_tab_prefers_the_transcript_title_map():
    title_map = {"Resume editor-app project": r"C:\Users\k\repos\editor-app"}
    live = {norm(r"C:\Users\k\repos\editor-app"): 1234}
    assert resolve_tab("Resume editor-app project", title_map, live, REPOS) == (
        r"C:\Users\k\repos\editor-app",
        False,
    )


def test_resolve_tab_falls_back_to_basename_under_repos_root():
    live = {norm(r"C:\Users\k\repos\demo-app"): 99}
    cwd, low = resolve_tab("demo-app", {}, live, REPOS)
    assert norm(cwd) == norm(r"C:\Users\k\repos\demo-app")
    assert low is True, "basename guesses must be flagged low confidence"


def test_resolve_tab_returns_none_for_a_non_claude_tab():
    # A plain shell tab resolves to nothing live -> not managed.
    assert resolve_tab("Windows PowerShell", {}, {norm(r"C:\x"): 1}, REPOS) is None


def test_resolve_tab_rejects_a_title_map_hit_with_no_live_session():
    title_map = {"editor-app": r"C:\Users\k\repos\editor-app"}
    assert resolve_tab("editor-app", title_map, {}, REPOS) is None


def test_build_layout_preserves_window_grouping_and_tab_order():
    sessions = sessions_at({
        r"C:\Users\k\repos\demo-app": 1,
        r"C:\Users\k\repos\widget-cli": 2,
        r"C:\Users\k\repos\editor-app": 3,
    })
    title_map = {
        "demo-app": r"C:\Users\k\repos\demo-app",
        "widget-cli": r"C:\Users\k\repos\widget-cli",
        "editor-app": r"C:\Users\k\repos\editor-app",
    }
    windows_data = [
        {
            "rect": [221, 228, 1168, 624],
            "state": "normal",
            "monitor": r"\\.\DISPLAY1",
            "dpi": 96,
            "titles": ["demo-app", "widget-cli"],
        },
        {
            "rect": [1400, 25, 1168, 624],
            "state": "maximized",
            "monitor": r"\\.\DISPLAY1",
            "dpi": 96,
            "titles": ["editor-app"],
        },
    ]
    lo = build_layout(windows_data, MONITORS, title_map, sessions, REPOS, "2026-07-20T00:00:00Z")
    assert len(lo.windows) == 2
    assert [t.title for t in lo.windows[0].tabs] == ["demo-app", "widget-cli"]
    assert lo.windows[0].rect == [221, 228, 1168, 624]
    assert lo.windows[1].state == "maximized"
    assert lo.windows[1].tabs[0].cwd == r"C:\Users\k\repos\editor-app"


def test_an_emoji_custom_title_resolves_both_idle_and_busy():
    """The raw-keyed title map and the stripped lookup must agree.

    They do because strip_glyph removes only spinner frames, and a customTitle
    never carries one - the spinner decorates the terminal title, not the
    transcript. A matcher that stripped any symbol broke this: the key kept the
    emoji, the tab lost it, and the session fell out of the layout.
    """
    from reloaded.discover import strip_glyph, title_to_cwd
    from reloaded.discover import TranscriptInfo

    cwd = "C:\\repos\\svc"
    live = {norm(cwd): 1234}
    title_map = title_to_cwd(
        {"k": TranscriptInfo(cwd=cwd, title="🚀 svc", path="p", mtime=1.0, size=1)}
    )

    idle = strip_glyph("🚀 svc")
    busy = strip_glyph("◐ 🚀 svc")
    assert idle == busy == "🚀 svc"
    for tab in (idle, busy):
        assert resolve_tab(tab, title_map, live, "C:\\repos") == (cwd, False)


def test_build_layout_never_emits_one_repo_twice():
    """deploy launches a tab per entry, so a duplicate becomes two sessions.

    Two titles resolving to the same cwd would put two `claude --continue` in
    one directory seconds apart, both against a single transcript. merge_pinned
    only compares a capture against the previous layout, never against itself.
    """
    sessions = sessions_at({"C:\\repos\\api": 1111})
    windows_data = [
        {"monitor": "\\\\.\\DISPLAY1", "rect": [0, 0, 100, 100], "titles": ["api"]},
        {"monitor": "\\\\.\\DISPLAY1", "rect": [100, 0, 100, 100], "titles": ["api"]},
    ]
    lo = build_layout(
        windows_data, MONITORS, {"api": "C:\\repos\\api"}, sessions, "C:\\repos", "now"
    )
    all_cwds = [t.cwd for w in lo.windows for t in w.tabs]
    assert len(all_cwds) == 1, all_cwds


def test_build_layout_drops_windows_with_no_claude_tabs():
    windows_data = [
        {
            "rect": [0, 0, 800, 600],
            "state": "normal",
            "monitor": r"\\.\DISPLAY1",
            "dpi": 96,
            "titles": ["Windows PowerShell"],
        }
    ]
    lo = build_layout(windows_data, MONITORS, {}, [], REPOS, "2026-07-20T00:00:00Z")
    assert lo.windows == []


def test_merge_pinned_carries_a_hand_added_tab_into_a_fresh_capture():
    previous = _lo([
        _win([0, 0, 800, 600], [
            Tab(cwd=r"C:\Users\k\repos\demo-app", title="demo-app"),
            Tab(cwd=r"C:\Users\k\repos\sample-repo", title="sample-repo", pinned=True),
        ])
    ])
    # `sample-repo` is not running, so a fresh capture cannot see it.
    fresh = _lo([
        _win([10, 10, 800, 600], [Tab(cwd=r"C:\Users\k\repos\demo-app", title="demo-app")])
    ])
    merged = merge_pinned(fresh, previous)
    titles = [t.title for t in merged.windows[0].tabs]
    assert titles == ["demo-app", "sample-repo"]
    assert merged.windows[0].rect == [10, 10, 800, 600], "fresh geometry still wins"


def test_a_pinned_tab_keeps_everything_it_was_saved_with():
    """It is not running, so nothing can re-derive any of it - its kind, its
    command, its thread - and the reconcile rebuilds it every five minutes.
    Not that it was parked: its record is gone, or carry_parked had it."""
    tab = Tab(cwd=r"C:\repos\beta", title="beta", low_confidence=True, pinned=True,
              agent="codex", command="codex resume --last", session_id="a-thread", parked=True)

    merged = merge_pinned(_lo([_win([0, 0, 800, 600], [])]),
                          _lo([_win([0, 0, 800, 600], [tab])]))

    assert merged.windows[0].tabs == [replace(tab, parked=False)]


def test_a_pin_keeps_its_window_and_goes_to_the_first_when_that_is_gone():
    """Matched by position. A pin saved twice is one tab all the same."""
    pin = [Tab(cwd=rf"C:\repos\{n}", title=n, pinned=True) for n in ("a", "b", "c", "a")]
    previous = _lo([_win([0, 0, 800, 600], [t]) for t in pin])
    fresh = _lo([_win([0, 0, 800, 600], []), _win([800, 0, 800, 600], [])])

    merged = merge_pinned(fresh, previous)

    assert [[t.title for t in w.tabs] for w in merged.windows] == [["a", "c"], ["b"]]
    assert merge_pinned(_lo([]), previous).windows == [], "a pin alone opens no window"


def test_merge_pinned_handles_no_previous_layout():
    fresh = _lo([])
    assert merge_pinned(fresh, None) is fresh


def test_build_layout_drops_only_the_non_claude_tabs_from_a_mixed_window():
    sessions = sessions_at({r"C:\Users\k\repos\demo-app": 1})
    windows_data = [
        {
            "rect": [0, 0, 800, 600],
            "state": "normal",
            "monitor": r"\\.\DISPLAY1",
            "dpi": 96,
            "titles": ["Windows PowerShell", "demo-app"],
        }
    ]
    lo = build_layout(windows_data, MONITORS, {"demo-app": r"C:\Users\k\repos\demo-app"},
                      sessions, REPOS, "t")
    assert len(lo.windows) == 1
    assert [t.title for t in lo.windows[0].tabs] == ["demo-app"]
