"""`restart <repo>` will not type into a directory it cannot aim at.

Two agents in one directory collapse to one entry everywhere: the layout saves
one tab with one kind, and a restore brings back one session. `status` already
names that. `restart` is the command with the keystrokes, and it did not.

What it did instead was pick twice, independently. `discover._sessions` keeps
the *last* process enumerated at a cwd; `teardown.plan_down` keeps the *first*
tab that resolves to it and logs that "which one this is cannot be established".
The `Target` built from those two choices can therefore hold one process's pid
beside another process's tab — so the quit keys go to one session, the wait
watches the other, and the outcome is reported against the wrong one.

Three directories on this machine hold two agents each. Refusing is the only
answer that does not guess, and it is refused whole, for the same reason
`_no_tab_to_type_into` refuses whole: acting on the resolvable subset restarts
some repos, skips the rest without a word, and returns 0.
"""
from __future__ import annotations

import pytest

from conftest import census_of, cli_args, OpaqueTab, target
import reloaded.__main__ as main_mod
from reloaded.paths import norm

SHARED = r"C:\repos\shared"
ALONE = r"C:\repos\alone"


def _plan(*cwds):
    return main_mod.teardown_mod.WindowPlan(
        hwnd=1, total_tabs=len(cwds),
        targets=[target(c.rsplit("\\", 1)[-1], c, 111,
                                              OpaqueTab())
                 for c in cwds])


@pytest.fixture
def desktop(monkeypatch):
    """A machine with both directories live, crowding settable per test."""
    state = {"crowded": {}, "swept": 0, "executed": 0}

    def _census():
        state["swept"] += 1
        found = {norm(SHARED): [(111, "claude")], norm(ALONE): [(222, "claude")]}
        for cwd, kinds in state["crowded"].items():
            found[cwd] = [(300 + i, k) for i, k in enumerate(kinds)]
        return main_mod.discover_mod.Census(
            found, {pid: 0.0 for s in found.values() for pid, _k in s})

    monkeypatch.setattr(main_mod.discover_mod, "census", _census)
    monkeypatch.setattr(
        main_mod.discover_mod, "live_sessions",
        lambda: pytest.fail("a second process sweep for a question census() "
                            "already answered"))
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down",
                        lambda root, **k: [_plan(SHARED, ALONE)])
    monkeypatch.setattr(main_mod, "_snapshot_restarts", lambda plans, args: [])
    monkeypatch.setattr(main_mod, "_sweep_stale_markers", lambda: None)
    monkeypatch.setattr(main_mod, "_warn_about_empty_relaunches", lambda s: None)
    monkeypatch.setattr(main_mod, "_print_down_result", lambda *a, **k: None)

    def _execute_down(plans, **kw):
        state["executed"] += 1
        return {"exited": [], "timed_out": [], "closed": [], "left_open": []}

    monkeypatch.setattr(main_mod.teardown_mod, "execute_down", _execute_down)
    return state


def test_a_shared_directory_is_refused(desktop):
    desktop["crowded"] = {norm(SHARED): ["claude", "codex"]}

    assert main_mod.cmd_restart_one(cli_args(), [SHARED]) == 1
    assert desktop["executed"] == 0, "it typed at a tab it could not aim at"


def test_the_refusal_names_what_is_there(desktop, capsys):
    desktop["crowded"] = {norm(SHARED): ["claude", "codex"]}

    main_mod.cmd_restart_one(cli_args(), [SHARED])

    out = capsys.readouterr().out
    assert SHARED in out
    assert "claude, codex" in out, "it never says what is sharing the directory"


def test_the_refusal_says_what_cannot_be_established(desktop, capsys):
    """A refusal without a reason reads as a bug in the tool rather than a
    fact about the machine, and the way out is not guessable."""
    desktop["crowded"] = {norm(SHARED): ["claude", "codex"]}

    main_mod.cmd_restart_one(cli_args(), [SHARED])

    out = capsys.readouterr().out
    assert "which" in out
    assert "own directory" in out, "it never says how to make this restartable"


def test_two_of_the_same_kind_are_refused_too(desktop):
    """The kinds being equal does not make the tab any more identifiable. A
    refusal that only caught the mixed pair would be answering the example
    rather than the problem."""
    desktop["crowded"] = {norm(SHARED): ["claude", "claude"]}

    assert main_mod.cmd_restart_one(cli_args(), [SHARED]) == 1
    assert desktop["executed"] == 0


def test_the_whole_batch_is_refused(desktop, capsys):
    """Restarting the clean one and silently skipping the other is what
    `_no_tab_to_type_into` already refuses to do."""
    desktop["crowded"] = {norm(SHARED): ["claude", "codex"]}

    assert main_mod.cmd_restart_one(cli_args(), [ALONE, SHARED]) == 1
    assert desktop["executed"] == 0
    assert "Nothing was restarted" in capsys.readouterr().out


def test_a_directory_of_its_own_restarts_normally(desktop):
    desktop["crowded"] = {norm(SHARED): ["claude", "codex"]}

    main_mod.cmd_restart_one(cli_args(), [ALONE])

    assert desktop["executed"] == 1


def test_crowding_elsewhere_is_not_this_restarts_problem(desktop):
    """Three directories on this machine are shared. Refusing every restart
    because one of them is would be refusing the command."""
    desktop["crowded"] = {norm(r"C:\repos\other"): ["claude", "codex"]}

    main_mod.cmd_restart_one(cli_args(), [ALONE])

    assert desktop["executed"] == 1


A_TWIN, B_TWIN = r"C:\repos\a\twin", r"C:\repos\b\Twin"


def test_two_directories_of_one_name_are_refused_for_that_reason(desktop, monkeypatch,
                                                                  capsys):
    """#60: a tab is found by its title, its directory's name, so neither
    twin's tab could be found - and the refusal blamed Windows Terminal and
    UIA. Case does not separate them: Windows paths are case-insensitive."""
    monkeypatch.setattr(main_mod.discover_mod, "census",
                        lambda: census_of({norm(A_TWIN): 111, norm(B_TWIN): 222}))

    assert main_mod.cmd_restart_one(cli_args(), [A_TWIN]) == 1

    out = capsys.readouterr().out
    assert desktop["executed"] == 0
    assert f"2 running sessions are in directories named twin, among them {A_TWIN}" in out
    assert "Rename one of the directories" in out
    assert "UIA" not in out


def test_the_check_costs_no_extra_walk_of_the_process_table(desktop):
    """One census answers these questions and the teardown plan: asked
    separately, they pay one process sweep each."""
    main_mod.cmd_restart_one(cli_args(), [ALONE])

    assert desktop["swept"] == 1

