"""The command a session was launched with is read while it is still running.

`restart` puts a session back the way it was, and the flags are half of "the
way it was". Both places that need them run after execute_down, so reading a
command line at the point of use means reading it off a process that has
already quit. psutil raises, session_command returns "", and the relaunch
quietly uses the kind's default instead.

For Claude Code that costs the user's own flags. For Codex the default is
`--dangerously-bypass-approvals-and-sandbox`, so a session deliberately
started WITHOUT the bypass comes back WITH it, silently. That is a security
setting escalating itself during a routine restart.

Windows also reuses pids. A dead pid that has been handed to something else
returns that process's command line, which then gets typed into a terminal.
"""
from __future__ import annotations

import types

import pytest

from conftest import census_of, cli_args, OpaqueTab, target
import reloaded.__main__ as main_mod
from reloaded.discover import Shell
from reloaded.paths import norm

CWD = r"C:\repos\safe-codex"
SAFE = "codex resume --last"


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = {"alive": {111}, "typed": [], "launched": [], "asked_dead": []}

    monkeypatch.setattr(main_mod, "restart_marker_dir", lambda: tmp_path)
    monkeypatch.setattr(main_mod, "layout_path", lambda n: tmp_path / "l.json")
    monkeypatch.setattr(main_mod.discover_mod, "transcript_index", lambda *a, **k: {})
    monkeypatch.setattr(main_mod.discover_mod, "live_sessions",
                        lambda: {norm(CWD): 111} if 111 in w["alive"] else {})
    monkeypatch.setattr(main_mod.discover_mod, "census",
                        lambda: census_of(main_mod.discover_mod.live_sessions(), "codex"))
    monkeypatch.setattr(main_mod.discover_mod, "shell_of",
                        lambda pid: Shell(10, "pwsh.exe", 1.0, "pwsh"))
    monkeypatch.setattr(main_mod.relaunch_mod, "LOOP_GRACE_SECONDS", 0)
    monkeypatch.setattr(main_mod, "RELAUNCH_WAIT_SECONDS", 0.2, raising=False)
    monkeypatch.setattr(main_mod, "RELAUNCH_SETTLE_SECONDS", 0)
    monkeypatch.setattr(main_mod, "RELAUNCH_POLL_SECONDS", 0.01, raising=False)
    monkeypatch.setattr(main_mod, "_live_tab_count", lambda hwnd: 2)

    def session_launch(pid):
        """What psutil actually does: a dead pid has neither name nor cmdline.

        Both come back together or not at all - see discover.session_launch.
        """
        if pid not in w["alive"]:
            w["asked_dead"].append(pid)
            return "", ""
        return "codex", SAFE

    monkeypatch.setattr(main_mod.discover_mod, "session_launch", session_launch)

    def plan_down(repos_root, **kw):
        # Aimed as the real one aims: the session, and so its kind, is the
        # census's entry for the tab's directory.
        pid, kind = kw["census"].found[norm(CWD)][-1]
        return [main_mod.teardown_mod.WindowPlan(
            hwnd=1, total_tabs=2, targets=[target("t", CWD, pid, OpaqueTab(), kind)])]

    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", plan_down)

    def execute_down(plans, log=print, **kw):
        # Record each target's kind rather than ignoring it. It decides which
        # keystrokes a tab receives, so a Codex tab being handed Claude's
        # `/exit` would otherwise pass every test in this file.
        w["kinds"] = {norm(t.cwd): t.agent.kind for p in plans for t in p.targets}
        for plan in plans:
            for _title, cwd, *_ in plan.targets:
                if kw.get("before_exit"):
                    kw["before_exit"](cwd)
        w["alive"].discard(111)          # the session is gone from here on
        return {"exited": [("t", CWD)], "timed_out": [], "closed": [],
                "left_open": [1]}

    monkeypatch.setattr(main_mod.teardown_mod, "execute_down", execute_down)
    def _bring_back(shell_pid, shell_created, cwd, kind, command, **kw):
        w["typed"].append(types.SimpleNamespace(
            cwd=cwd, agent=kind, command=command, size_bytes=kw.get("size_bytes", 0)))

    monkeypatch.setattr(main_mod.relaunch_mod, "bring_back_into_shell", _bring_back)
    monkeypatch.setattr(
        main_mod, "_launch_single_tab",
        lambda s: w["launched"].append(s),
        raising=False)
    return w


def test_the_relaunch_uses_the_command_the_session_was_running(world):
    main_mod.cmd_restart(cli_args(repos=["safe-codex"]))

    assert [s.command for s in world["typed"]] == [SAFE]


def test_teardown_is_told_this_is_a_codex_tab(world):
    """The kind that picks the quit keystrokes, carried by the target from
    the census restart walked. Without asserting it, a Codex tab handed
    Claude's `/exit` passes every other test in this file."""
    main_mod.cmd_restart(cli_args(repos=["safe-codex"]))

    assert world["kinds"] == {norm(CWD): "codex"}


def test_no_command_line_is_read_off_a_dead_pid(world):
    """The pid is gone by the time the relaunch needs it. Asking anyway gets
    "" on a good day and a recycled process's command line on a bad one."""
    main_mod.cmd_restart(cli_args(repos=["safe-codex"]))

    assert world["asked_dead"] == []


def test_the_bypass_flag_is_not_added_to_a_session_that_lacked_it(world):
    """The failure this prevents, stated as itself: falling back to the Codex
    default turns approvals and the sandbox off in a session that had them.

    Asserted against the script that actually gets run, not against the string
    passed along to build it. An empty command reads as harmless right up until
    launcher_command turns it into the kind's default - which is the whole
    mechanism, so a test that stops short of it proves nothing.

    Built from the record's OWN agent, not from a hardcoded "codex". Naming the
    kind here would have let a wrong `s.agent` through, which is precisely the
    defect this file exists to catch.
    """
    import reloaded.deploy as deploy_mod

    main_mod.cmd_restart(cli_args(repos=["safe-codex"]))

    assert world["typed"], "nothing was relaunched"
    s = world["typed"][0]
    assert s.agent == "codex", "the relaunch was aimed at the wrong CLI"
    script = deploy_mod.relaunch_script(s.cwd, s.size_bytes, s.agent, s.command)
    assert "--dangerously-bypass-approvals-and-sandbox" not in script
    assert "codex resume --no-daemon --last" in script
