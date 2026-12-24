"""What a restart reads off each session, and where it reads it from.

The kind is the target's: the census that found the session named it, and
teardown quits the session by it. The command has three sources, each knowing
strictly less than the one before: the live process, then the saved layout,
then the kind's own default.

The agent and the command are ONE fact about ONE process, so they are read
together and fall back together. Split apart they can be sourced from
different places and produce a pair that never existed - agent "codex"
carrying a command line that runs claude, or the reverse. Teardown picks its
quit keystrokes from the agent while launcher_command picks the invocation
from the command, so a mismatched pair interrupts one CLI and relaunches the
other. That is the exact failure this branch exists to prevent, arrived at
from a new direction.
"""
from __future__ import annotations

import pytest

import reloaded.__main__ as main_mod
from conftest import cli_args, make_layout, make_window, OpaqueTab, target
from reloaded.layout import Tab, save
from reloaded.paths import layout_path, norm

CWD = r"C:\repos\thing"


def _plans(kind):
    return [main_mod.teardown_mod.WindowPlan(
        hwnd=7, total_tabs=3,
        targets=[target("thing", CWD, 111, OpaqueTab(), kind)])]


@pytest.fixture
def sources(monkeypatch):
    """What a restart can learn about a session.

    `kind` is the target's, from the census. `live` is the pair
    session_launch returns from one process - both or neither. `saved` is the
    same pair, as the layout on disk has it.
    """
    state = {"kind": "claude", "live": ("", ""), "saved": None}

    monkeypatch.setattr(main_mod.discover_mod, "transcript_index",
                        lambda *a, **k: {})
    monkeypatch.setattr(main_mod.discover_mod, "shell_of", lambda pid: main_mod.discover_mod.Shell(
        10, "pwsh.exe", 1.0, "pwsh -NoExit -Command $rlV=2; claude"))
    monkeypatch.setattr(main_mod.discover_mod, "census",
                        lambda: pytest.fail("a second walk for a kind the target carries"))
    monkeypatch.setattr(main_mod.discover_mod, "session_launch",
                        lambda pid: state["live"])
    return state


def _snapshot(sources) -> main_mod._Restarting:
    if sources["saved"]:
        agent, command = sources["saved"]
        save(make_layout([make_window([0, 0, 800, 600], [
            Tab(cwd=CWD.upper(), agent=agent, command=command)])]), layout_path("default"))
    return main_mod._snapshot_restarts(_plans(sources["kind"]), cli_args())[0]


def _script(s) -> str:
    """What this record would actually run. An empty command reads as harmless
    right up until launcher_command turns it into something."""
    return main_mod.deploy_mod.relaunch_script(s.cwd, 0, s.agent, s.command)


def test_the_live_process_wins(sources):
    sources["kind"] = "codex"
    sources["live"] = ("codex", "codex resume --last")
    sources["saved"] = ("codex", "codex resume")

    s = _snapshot(sources)

    assert (s.agent, s.command) == ("codex", "codex resume --last")


def test_the_layout_fills_in_an_unreadable_process(sources):
    """Nothing could be read off the pid, but the census named the kind."""
    sources["kind"] = "codex"
    sources["saved"] = ("codex", "codex resume --last")

    s = _snapshot(sources)

    assert (s.agent, s.command) == ("codex", "codex resume --last")


def test_a_layout_that_disagrees_about_the_kind_lends_nothing(sources):
    """The repo has changed CLI since the last capture. Its old command line
    describes a different agent, and launcher_command would run it."""
    sources["kind"] = "codex"
    sources["saved"] = ("claude", "claude --dangerously-skip-permissions")

    s = _snapshot(sources)

    assert s.agent == "codex"
    assert s.command == "", "claude's command line was paired with codex"
    assert "claude --dangerously-skip-permissions" not in _script(s)
    assert "codex" in _script(s)


def test_the_layout_does_not_override_the_targets_kind(sources):
    """The census read this pid as claude, and teardown sends it claude's
    keys. Trusting a layout that calls it codex would then relaunch claude's
    tab as codex."""
    sources["kind"] = "claude"
    sources["live"] = ("claude", "claude --continue")
    sources["saved"] = ("codex", "codex resume --last")

    s = _snapshot(sources)

    assert s.agent == "claude", "the layout overrode what the census said"
    assert s.command == "claude --continue"


def test_a_command_read_off_another_kind_is_not_this_sessions(sources):
    """The census found a Codex session at this pid; the pid now reads as
    claude. Windows reuses pids, so that is another process - and its command
    line, paired with the codex kind teardown quits by, is the mismatched pair
    this module exists to prevent."""
    sources["kind"] = "codex"
    sources["live"] = ("claude", "claude --dangerously-skip-permissions")

    s = _snapshot(sources)

    assert s.agent == "codex"
    assert s.command == ""
    assert "claude" not in _script(s)


def test_nothing_read_leaves_the_kinds_default(sources):
    s = _snapshot(sources)

    assert (s.agent, s.command) == ("claude", "")


def test_everything_is_read_before_anything_is_asked_to_quit(sources):
    """The whole point of the record. Stated as a test so it cannot quietly
    stop being true: the snapshot is complete when it is returned."""
    sources["live"] = ("codex", "codex resume --last")

    s = _snapshot(sources)

    assert (s.pid, s.hwnd, s.window_tabs) == (111, 7, 3)
    assert (s.shell.loop, s.shell.pid) == (main_mod.discover_mod.CURRENT, 10)
    assert s.key == norm(CWD)
