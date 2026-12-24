"""capture, down, restart and edit as commands: what each says, its exit code,
and the order it does things in."""
from __future__ import annotations

import pytest

from conftest import (MONITORS, cli_args, make_layout, make_window, one_window_layout,
                      sessions_at, stub_capture_world, target)
import reloaded.__main__ as main_mod
from reloaded.layout import Tab, load
from reloaded.tabs import UIAUnavailable


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """A desktop whose one session is in app-a: a capture holds it, and a
    teardown plan names it. `events` is what a command did, in order;
    `exits` is whether the session quits when asked."""
    desk = stub_capture_world(monkeypatch, tmp_path, lambda *a, **k: desk.layout)
    desk.layout, desk.exits, desk.events = one_window_layout("app-a"), True, []
    desk.plans = [main_mod.teardown_mod.WindowPlan(hwnd=0x100, total_tabs=1, targets=[
        target("app-a", r"C:\repos\app-a", 111, object())])]

    def plan_down(*a, **k):
        saved = load(desk.path) if desk.path.exists() else None
        desk.events.append(("plan", saved and saved.windows))
        return desk.plans

    def execute_down(plans, **k):
        desk.events.append("quit")
        sessions = [(t.title, t.cwd) for p in plans for t in p.targets]
        hwnds = [p.hwnd for p in plans]
        return dict(zip(("exited", "timed_out", "closed", "left_open"),
                        (sessions, [], hwnds, []) if desk.exits else ([], sessions, [], hwnds)))

    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", plan_down)
    monkeypatch.setattr(main_mod.teardown_mod, "execute_down", execute_down)
    monkeypatch.setattr(main_mod.tasks_mod, "logon_launcher_installed", lambda: False)
    monkeypatch.setattr(main_mod, "_deploy_layout",
                        lambda lo, args, apart: desk.events.append(("deploy", lo)) or 0)
    return desk


@pytest.mark.parametrize("command, fails", [
    ("capture", "capture_live"), ("edit", "capture_live"), ("restart", "capture_live"),
    ("down", "plan_down"),
    ("restart", "plan_down"),  # its capture worked; the teardown reads the tabs again
])
def test_a_missing_uiautomation_is_reported_not_a_traceback(desk, monkeypatch, capsys,
                                                            command, fails):
    """On a fresh install without the package it came straight out of main()."""
    def unavailable(*a, **k):
        raise UIAUnavailable("uiautomation is not installed")

    module = main_mod.capture_mod if fails == "capture_live" else main_mod.teardown_mod
    monkeypatch.setattr(module, fails, unavailable)

    assert getattr(main_mod, f"cmd_{command}")(cli_args()) == 1
    out = capsys.readouterr().out
    assert "uiautomation is not installed" in out
    assert "pip install uiautomation" in out


@pytest.mark.parametrize("command", ["down", "restart"])
def test_a_dry_run_changes_nothing(desk, capsys, command):
    assert getattr(main_mod, f"cmd_{command}")(cli_args(dry_run=True)) == 0

    out = capsys.readouterr().out
    assert "Dry run" in out and "app-a" in out
    assert desk.events == ([("plan", None)] if command == "down" else [])
    assert not desk.path.exists()


# ── down ─────────────────────────────────────────────────────────────────


def test_down_with_no_live_tabs_has_nothing_to_exit(desk, capsys):
    desk.plans = []

    assert main_mod.cmd_down(cli_args()) == 0
    assert "nothing to exit" in capsys.readouterr().out


def test_down_warns_when_the_logon_launcher_is_installed(desk, monkeypatch, capsys):
    monkeypatch.setattr(main_mod.tasks_mod, "logon_launcher_installed", lambda: True)

    main_mod.cmd_down(cli_args(dry_run=True))

    assert "next logon unless you also run `reloaded uninstall-tasks`" in capsys.readouterr().out


@pytest.mark.parametrize("exits, code, said", [
    (True, 0, ["Exited 1 session", "closed 1 window"]),
    (False, 1, ["did not exit in time"]),
])
def test_down_reports_what_exited(desk, capsys, exits, code, said):
    desk.exits = exits

    assert main_mod.cmd_down(cli_args()) == code
    out = capsys.readouterr().out
    assert all(s in out for s in said)


# ── one discovery per capture ────────────────────────────────────────────


def test_a_capture_is_taken_from_the_snapshot_it_returns(monkeypatch, tmp_path):
    """The whole point of returning census/title_map is that a caller
    (restart) can feed the exact same snapshot into plan_down afterward
    instead of triggering another process walk and transcript-corpus walk -
    so capture_live must receive the very sessions _capture_layout found,
    not merely equal-looking ones, and the census must be their view."""
    found, titles, got = sessions_at({r"c:\repos\app-a": 1}), {"sentinel": "title"}, {}
    stub_capture_world(monkeypatch, tmp_path,
                       lambda root, previous=None, **kw: got.update(kw) or make_layout([]),
                       sessions=lambda: found, title_to_cwd=lambda index: titles)

    _lo, _path, census, title_map, captured = main_mod._capture_layout(cli_args())

    assert got["sessions"] is found
    assert got["title_map"] is titles is title_map
    assert got["captured"] is captured
    assert census.live() == {r"c:\repos\app-a": 1}


def test_a_capture_walks_the_processes_once(tmp_path, monkeypatch):
    """The capture, its shrinkage guard and its summary of unresolved repos
    each walked every process on the machine. `sessions()` places the tabs
    and has to be read; everything else is a view of it."""
    walks = []
    for walk in ("census", "running", "live_sessions"):
        monkeypatch.setattr(main_mod.discover_mod, walk,
                            lambda walk=walk: walks.append(walk))
    stub_capture_world(monkeypatch, tmp_path, lambda *a, **k: one_window_layout("app-a"),
                       sessions=lambda: walks.append("sessions") or [])

    main_mod.cmd_capture(cli_args())

    assert walks == ["sessions"]


# ── restart ──────────────────────────────────────────────────────────────


def test_restart_with_no_live_tabs_has_nothing_to_restart(desk, capsys):
    desk.layout = make_layout([])

    assert main_mod.cmd_restart(cli_args()) == 1
    assert "nothing to restart" in capsys.readouterr().out
    assert desk.events == []


@pytest.mark.parametrize("exits", [True, False])
def test_a_restart_saves_quits_and_relaunches_in_that_order(desk, capsys, exits):
    """The capture is the only record of "exactly as it was", and would be
    lost if sessions closed first. A session that will not quit costs the exit
    code, not the relaunch of the others."""
    desk.exits = exits

    assert main_mod.cmd_restart(cli_args()) == (0 if exits else 1)
    assert desk.events == [("plan", desk.layout.windows), "quit", ("deploy", desk.layout)]
    assert ("did not exit in time" in capsys.readouterr().out) is not exits


def test_a_restart_quits_each_session_by_the_kind_its_census_found(
        monkeypatch, tmp_path, fake_desktop, fake_processes):
    """`/exit` and Enter typed into a Codex TUI are ignored. The kind is the
    one the capture's own walk found, carried by the target."""
    fake_desktop.window(1, "app")
    fake_processes.add(222, "codex.exe", created=4.0)
    fake_desktop.on_key(lambda tab, key: key == "{Ctrl}c" and fake_processes.end(222))
    stub_capture_world(monkeypatch, tmp_path,
                       lambda *a, captured, **k: captured.add(222) or one_window_layout("app"),
                       sessions=lambda: [main_mod.discover_mod.Session(
                           222, r"C:\repos\app", "codex", 4.0, None)])
    monkeypatch.setattr(main_mod, "_deploy_layout", lambda layout, args, apart: 0)

    main_mod.cmd_restart(cli_args())

    assert fake_desktop.keys() == ["{Esc}", "{Ctrl}c"]


def test_a_restart_exits_only_what_its_capture_can_bring_back(
        monkeypatch, tmp_path, fake_desktop, fake_processes, capsys):
    """Two Claude sessions in one directory, the second in a window whose tabs
    could not be read: never saved, so nothing refuses the restart. It was the
    one aimed at, being the last there - exited if its window could be read by
    then, and either way counted as the first one, which was then not
    relaunched."""
    app = str(tmp_path)
    fake_desktop.window(1, "app")
    fake_desktop.window(2, "app")
    for pid in (222, 333):
        fake_processes.add(pid, "claude.exe", cwd=app)
    fake_desktop.on_key(lambda tab, key: key == "{Enter}" and fake_processes.end(222))
    layout = make_layout([make_window([0, 0, 800, 600], [Tab(cwd=app, title="app")])])
    stub_capture_world(
        monkeypatch, tmp_path, lambda *a, captured, **k: captured.add(222) or layout,
        sessions=lambda: [main_mod.discover_mod.Session(pid, app, "claude", float(pid), hwnd)
                          for pid, hwnd in ((222, 1), (333, 2))],
        title_to_cwd=lambda index: {"app": app}, transcript_index=lambda **k: {})
    launched = []
    monkeypatch.setattr(main_mod.win32_mod, "list_monitors", lambda: MONITORS)
    monkeypatch.setattr(main_mod.deploy_mod, "execute",
                        lambda plan: launched.extend(plan) or [])

    main_mod.cmd_restart(cli_args())

    assert "not in the layout just captured" in capsys.readouterr().out
    assert set(fake_processes.procs) == {333}
    assert fake_desktop.keys() == ["{Esc}", "/exit", "{Enter}"]
    assert [t.cwd for entry in launched for t in entry.tabs] == [app]


def test_the_repos_root_is_normalized_as_it_is_parsed():
    """#61: typed with forward slashes, it was saved as `C:/x/repos\\app`."""
    args = main_mod.build_parser().parse_args(
        ["--repos-root", "C:/Users/me/repos/", "status"])

    assert args.repos_root == r"C:\Users\me\repos"
    assert main_mod.resolve_repo("app", args.repos_root) == r"C:\Users\me\repos\app"
