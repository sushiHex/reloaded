from __future__ import annotations

from conftest import cli_args, make_layout, make_window, sessions_at, stub_capture_world

import reloaded.__main__ as main_mod
from reloaded.layout import Tab
from reloaded.tabs import UIAUnavailable


def test_cmd_capture_reports_a_missing_uiautomation_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    """The regression this guards: capture_live's UIAUnavailable propagated
    straight out of main() as a raw traceback on a fresh install without the
    uiautomation package -- psutil already degraded gracefully, this did not."""
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")

    def raises(*a, **k):
        raise UIAUnavailable("uiautomation is not installed")

    monkeypatch.setattr(main_mod.capture_mod, "capture_live", raises)
    rc = main_mod.cmd_capture(cli_args())
    assert rc == 1
    out = capsys.readouterr().out
    assert "uiautomation is not installed" in out
    assert "pip install uiautomation" in out


def test_cmd_edit_reports_a_missing_uiautomation_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")

    def raises(*a, **k):
        raise UIAUnavailable("uiautomation is not installed")

    monkeypatch.setattr(main_mod.capture_mod, "capture_live", raises)
    rc = main_mod.cmd_edit(cli_args())
    assert rc == 1
    out = capsys.readouterr().out
    assert "pip install uiautomation" in out


def test_cmd_down_reports_a_missing_uiautomation_instead_of_a_traceback(monkeypatch, capsys):
    def raises(repos_root):
        raise UIAUnavailable("uiautomation is not installed")

    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", raises)
    rc = main_mod.cmd_down(cli_args(dry_run=False))
    assert rc == 1
    out = capsys.readouterr().out
    assert "pip install uiautomation" in out


def test_cmd_down_reports_nothing_to_exit_when_no_live_tabs(monkeypatch, capsys):
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", lambda repos_root: [])
    rc = main_mod.cmd_down(cli_args(dry_run=False))
    assert rc == 0
    assert "nothing to exit" in capsys.readouterr().out.lower()


def _fake_plan(hwnd=0x100, total_tabs=1, targets=None):
    return main_mod.teardown_mod.WindowPlan(
        hwnd=hwnd,
        total_tabs=total_tabs,
        targets=targets or [main_mod.teardown_mod.Target(
            "app-a", r"C:\repos\app-a", 111, object())],
    )


def test_cmd_down_dry_run_sends_nothing(monkeypatch, capsys):
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", lambda repos_root: [_fake_plan()])
    monkeypatch.setattr(main_mod.tasks_mod, "logon_launcher_installed", lambda: False)

    def must_not_run(*a, **k):
        raise AssertionError("execute_down must not run on --dry-run")

    monkeypatch.setattr(main_mod.teardown_mod, "execute_down", must_not_run)

    rc = main_mod.cmd_down(cli_args(dry_run=True))
    assert rc == 0
    out = capsys.readouterr().out
    assert "Dry run" in out
    assert "app-a" in out


def test_cmd_down_warns_when_logon_launcher_installed(monkeypatch, capsys):
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", lambda repos_root: [_fake_plan()])
    monkeypatch.setattr(main_mod.tasks_mod, "logon_launcher_installed", lambda: True)

    main_mod.cmd_down(cli_args(dry_run=True))

    out = capsys.readouterr().out
    assert "logon" in out.lower()
    assert "uninstall-tasks" in out


def test_cmd_down_executes_and_summarizes_results(monkeypatch, capsys):
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", lambda repos_root: [_fake_plan()])
    monkeypatch.setattr(main_mod.tasks_mod, "logon_launcher_installed", lambda: False)
    monkeypatch.setattr(
        main_mod.teardown_mod,
        "execute_down",
        lambda plans, **kw: {
            "exited": [("app-a", r"C:\repos\app-a")],
            "timed_out": [],
            "closed": [0x100],
            "left_open": [],
        },
    )

    rc = main_mod.cmd_down(cli_args(dry_run=False))
    assert rc == 0
    out = capsys.readouterr().out
    assert "Exited 1 session" in out
    assert "closed 1 window" in out


def test_cmd_down_nonzero_exit_when_a_session_times_out(monkeypatch, capsys):
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", lambda repos_root: [_fake_plan()])
    monkeypatch.setattr(main_mod.tasks_mod, "logon_launcher_installed", lambda: False)
    monkeypatch.setattr(
        main_mod.teardown_mod,
        "execute_down",
        lambda plans, **kw: {
            "exited": [],
            "timed_out": [("app-a", r"C:\repos\app-a")],
            "closed": [],
            "left_open": [0x100],
        },
    )

    rc = main_mod.cmd_down(cli_args(dry_run=False))
    assert rc == 1
    out = capsys.readouterr().out
    assert "did not exit in time" in out


def _fake_captured_layout():
    return make_layout([make_window([0, 0, 100, 100], [Tab(cwd=r"C:\repos\app-a", title="app-a")])])


def test_capture_layout_passes_its_own_discovery_snapshot_into_capture_live(tmp_path, monkeypatch):
    """The whole point of returning census/title_map is that a caller
    (restart) can feed the exact same snapshot into plan_down afterward
    instead of triggering another process walk and transcript-corpus walk -
    so capture_live must receive the very sessions _capture_layout found,
    not merely equal-looking ones, and the census must be their view."""
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")
    sentinel_sessions = sessions_at({r"c:\repos\app-a": 1})
    sentinel_title_map = {"sentinel": "title"}
    monkeypatch.setattr(main_mod.discover_mod, "sessions", lambda: sentinel_sessions)
    monkeypatch.setattr(
        main_mod.discover_mod, "title_to_cwd", lambda index: sentinel_title_map
    )
    monkeypatch.setattr(main_mod.discover_mod, "transcript_index", lambda: {})

    captured = {}

    def fake_capture_live(repos_root, previous=None, *, live=None, title_map=None,
                          sessions=None):
        captured.update(live=live, title_map=title_map, sessions=sessions)
        return _fake_captured_layout()

    monkeypatch.setattr(main_mod.capture_mod, "capture_live", fake_capture_live)

    lo, path, census, title_map = main_mod._capture_layout(cli_args())

    assert captured["sessions"] is sentinel_sessions
    assert captured["title_map"] is sentinel_title_map
    assert captured["live"] == census.live() == {r"c:\repos\app-a": 1}
    assert title_map is sentinel_title_map


def test_a_capture_walks_the_processes_once(tmp_path, monkeypatch):
    """The capture, its shrinkage guard and its summary of unresolved repos
    each walked every process on the machine. `sessions()` places the tabs
    and has to be read; everything else is a view of it."""
    walks = []
    for walk in ("census", "running", "live_sessions", "sweep"):
        monkeypatch.setattr(main_mod.discover_mod, walk,
                            lambda walk=walk: walks.append(walk))
    stub_capture_world(monkeypatch, tmp_path, lambda *a, **k: _fake_captured_layout(),
                       sessions=lambda: walks.append("sessions") or [])

    main_mod.cmd_capture(cli_args())

    assert walks == ["sessions"]


def test_cmd_restart_reports_a_missing_uiautomation_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")

    def raises(*a, **k):
        raise UIAUnavailable("uiautomation is not installed")

    monkeypatch.setattr(main_mod.capture_mod, "capture_live", raises)
    rc = main_mod.cmd_restart(cli_args(dry_run=False))
    assert rc == 1
    out = capsys.readouterr().out
    assert "pip install uiautomation" in out


def test_cmd_restart_reports_nothing_to_restart_when_no_live_tabs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")
    monkeypatch.setattr(main_mod.capture_mod, "capture_live", lambda *a, **k: make_layout([]))

    rc = main_mod.cmd_restart(cli_args(dry_run=False))
    assert rc == 1
    assert "nothing to restart" in capsys.readouterr().out.lower()


def test_cmd_restart_dry_run_captures_nothing_and_sends_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")
    monkeypatch.setattr(main_mod.capture_mod, "capture_live", lambda *a, **k: _fake_captured_layout())

    def must_not_run(*a, **k):
        raise AssertionError("dry-run must not save, exit, or relaunch anything")

    monkeypatch.setattr(main_mod.layout_mod, "save", must_not_run)
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", must_not_run)
    monkeypatch.setattr(main_mod, "_deploy_layout", must_not_run)

    rc = main_mod.cmd_restart(cli_args(dry_run=True))
    assert rc == 0
    out = capsys.readouterr().out
    assert "app-a" in out
    assert "Dry run" in out


def test_cmd_restart_saves_the_fresh_capture_before_exiting(tmp_path, monkeypatch, capsys):
    """The capture must be saved BEFORE anything is exited - it's the only
    record of "exactly as it was", and would be lost if sessions closed first."""
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")
    lo = _fake_captured_layout()
    monkeypatch.setattr(main_mod.capture_mod, "capture_live", lambda *a, **k: lo)

    order = []
    monkeypatch.setattr(
        main_mod.layout_mod, "save", lambda layout, path: order.append(("save", layout))
    )
    monkeypatch.setattr(
        main_mod.teardown_mod,
        "plan_down",
        lambda repos_root, **kw: order.append("plan_down") or [],
    )
    monkeypatch.setattr(main_mod, "_deploy_layout", lambda layout, args: order.append("deploy") or 0)

    rc = main_mod.cmd_restart(cli_args(dry_run=False))
    assert rc == 0
    assert order[0] == ("save", lo)
    assert order[1] == "plan_down"
    assert order[2] == "deploy"


def test_cmd_restart_relaunches_from_the_captured_layout_even_if_a_session_times_out(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")
    monkeypatch.setattr(main_mod.capture_mod, "capture_live", lambda *a, **k: _fake_captured_layout())
    monkeypatch.setattr(main_mod.layout_mod, "save", lambda layout, path: None)
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", lambda repos_root, **kw: [_fake_plan()])
    monkeypatch.setattr(
        main_mod.teardown_mod,
        "execute_down",
        lambda plans, **kw: {
            "exited": [],
            "timed_out": [("app-a", r"C:\repos\app-a")],
            "closed": [],
            "left_open": [0x100],
        },
    )
    deployed = []
    monkeypatch.setattr(
        main_mod, "_deploy_layout", lambda layout, args: deployed.append(layout) or 0
    )

    rc = main_mod.cmd_restart(cli_args(dry_run=False))
    assert rc == 1  # nonzero because of the timeout, even though deploy itself "succeeded"
    assert len(deployed) == 1
    out = capsys.readouterr().out
    assert "did not exit in time" in out


def test_cmd_restart_reports_teardown_uiautomation_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")
    monkeypatch.setattr(main_mod.capture_mod, "capture_live", lambda *a, **k: _fake_captured_layout())
    monkeypatch.setattr(main_mod.layout_mod, "save", lambda layout, path: None)

    def raises(repos_root, **kw):
        raise UIAUnavailable("uiautomation is not installed")

    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", raises)

    rc = main_mod.cmd_restart(cli_args(dry_run=False))
    assert rc == 1
    assert "pip install uiautomation" in capsys.readouterr().out


def test_the_repos_root_is_normalized_as_it_is_parsed():
    """#61: typed with forward slashes, it was saved as `C:/x/repos\\app`."""
    args = main_mod.build_parser().parse_args(
        ["--repos-root", "C:/Users/me/repos/", "status"])

    assert args.repos_root == r"C:\Users\me\repos"
    assert main_mod.resolve_repo("app", args.repos_root) == r"C:\Users\me\repos\app"
