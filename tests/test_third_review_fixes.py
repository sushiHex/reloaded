"""Four fixes from a third review pass, each pinned where it can be seen.

Grouped because they share a shape rather than a module: every one is a place
where this package answered a question from a stale or second-hand source when
a first-hand one was in reach.

The pass's close-button fix (a localized name) is pinned in test_tabs_close.py,
beside the rest of close_tab's tests.
"""
from __future__ import annotations

import reloaded.__main__ as main_mod
import reloaded.discover as discover_mod
import reloaded.teardown as teardown_mod
import reloaded.layout as layout_mod
from conftest import cli_args, one_window_layout, OpaqueTab, target
from reloaded.paths import norm

CWD = r"C:\repos\app"


# ── the quit keys come from the census that found the session ────────────


class _TabItem:
    def GetChildren(self):
        return []


def test_a_bare_restart_quits_each_session_by_the_kind_its_census_found(
    tmp_path, monkeypatch, teardown_desktop
):
    """`cmd_down` was given `_agent_kinds`; `cmd_restart` was not, and kept
    handing `execute_down` the `live_agents()` sweep directly.

    A Codex session the sweep misses is treated as Claude Code, so `/exit` and
    Enter are typed into a TUI that ignores them. The resend types them again,
    the pid never goes away, and twenty seconds later the session is reported
    as "did not exit in time" - neither quit nor restarted, with nothing on
    screen saying the wrong keys were sent.

    There is no second source left to miss: the kind is the one the capture's
    own walk found, carried by the target.
    """
    monkeypatch.setattr(main_mod, "layout_path", lambda name: tmp_path / "default.json")
    monkeypatch.setattr(discover_mod, "sessions",
                        lambda: [discover_mod.Session(222, CWD, "codex", 4.0, None)])
    monkeypatch.setattr(main_mod.capture_mod, "capture_live",
                        lambda *a, **k: one_window_layout("app"))
    monkeypatch.setattr(main_mod.layout_mod, "save", lambda layout, path: None)

    def plan_down(repos_root, **kw):
        # Aimed as the real one aims (test_teardown.py pins that): the
        # census's entry for the tab's directory is the target's session.
        census = kw["census"]
        pid, kind = census.found[norm(CWD)][-1]
        return [teardown_mod.WindowPlan(hwnd=1, total_tabs=1, targets=[
            target("app", CWD, pid, _TabItem(), kind, census.started[pid])])]

    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", plan_down)
    monkeypatch.setattr(main_mod, "_deploy_layout", lambda layout, args: 0)

    # The real execute_down runs, with every desktop effect replaced. Stubbing
    # `execute_down` itself would assert that a particular argument was
    # passed, which is a claim about plumbing. What matters is which
    # keystrokes reach the tab.
    monkeypatch.setattr(main_mod.teardown_mod, "EXIT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(main_mod.teardown_mod, "EXIT_POLL_SECONDS", 0.01)
    desk = teardown_desktop()

    main_mod.cmd_restart(cli_args())

    assert desk.typed == [("{Ctrl}c", "{Ctrl}c")]


# ── an executable name reads the same in either case ─────────────────────


def test_an_uppercase_command_still_names_its_agent(monkeypatch):
    """Windows paths are case-insensitive, so argv[0] arrives in whatever case
    the launcher used. A case-sensitive miss does not give a wrong answer - it
    gives none, and the relaunch then comes from a default instead of from
    what was running."""
    class _Proc:
        def name(self):
            raise OSError("denied")

        def cmdline(self):
            return [r"C:\x\CODEX.EXE", "resume"]

    class _Fake:
        Process = staticmethod(lambda pid: _Proc())

    monkeypatch.setattr(discover_mod, "_ps", lambda: _Fake)

    assert discover_mod.session_launch(7)[0] == "codex"


# ── a failed marker delete is not a shrug ────────────────────────────────


def test_a_marker_that_will_not_delete_stops_the_reopen(monkeypatch, tmp_path, capsys):
    """The tab opened by this path DOES carry the restart loop. A marker that
    survives outlives the tab that ignored it and fires on the user's next
    /exit, restarting a session they meant to close. The docstring says
    deleting it is necessary, so a failed delete has to be treated as that."""
    launched = []
    monkeypatch.setattr(main_mod, "_launch_single_tab", launched.append)

    class _Marker:
        def unlink(self, missing_ok=False):
            raise OSError("in use by another process")

        def __str__(self):
            return str(tmp_path / "restart.marker")

    monkeypatch.setattr(main_mod, "restart_marker", lambda cwd: _Marker())

    s = main_mod._Restarting(hwnd=1, item=OpaqueTab(), cwd=CWD, pid=111,
                             launcher=main_mod.discover_mod.RELOADED,
                             agent="claude", command="", size_bytes=0)
    ok = main_mod._reopen_in_a_new_tab(s)

    assert ok is False
    assert launched == [], "a tab was opened that will inherit the marker"
    out = capsys.readouterr().out
    assert "could not clear" in out
    assert "restart on your next /exit" in out


# ── two writers do not share one temp file ───────────────────────────────


def test_the_layout_temp_file_is_per_process(tmp_path, monkeypatch):
    """The reconcile task saves every five minutes forever; capture, restart
    and the editor save on demand. Sharing one `default.json.tmp` meant two of
    them could write into the same handle and rename a half-written layout
    into place."""
    import os

    written = []
    path = tmp_path / "default.json"
    lo = one_window_layout("app")

    real_replace = os.replace

    def spy(src, dst):
        written.append(os.path.basename(src))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    layout_mod.save(lo, path)

    assert written == [f"default.json.{os.getpid()}.tmp"]
    assert layout_mod.load(path).windows[0].tabs[0].cwd == CWD


def test_no_temp_file_is_left_behind(tmp_path):
    path = tmp_path / "default.json"
    lo = one_window_layout("app")

    layout_mod.save(lo, path)

    assert [p.name for p in tmp_path.iterdir()] == ["default.json"]


def test_the_layout_is_written_with_lf_line_endings(tmp_path):
    """Bytes, not text mode: the same file on every Python, with no newline
    translation. A return to write_text would turn every line CRLF again."""
    path = tmp_path / "default.json"
    layout_mod.save(one_window_layout("app"), path)

    data = path.read_bytes()
    assert b"\n" in data and b"\r\n" not in data
