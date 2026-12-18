"""`restart <repo>` against a session that was started by hand.

Its shell is a plain interactive prompt, so /exit leaves a live shell sitting in
a tab with no session in it. Nothing takes the restart request armed in its
shell's marker, and the tab does not close, so the reopen-a-new-tab fallback
would both fail its own tab-count check and be wrong if it didn't.

What happens instead is that the launcher is brought into that waiting shell
(relaunch.bring_back_into_shell), which upgrades the tab: from then on it
behaves like a reloaded-launched one - and a hand tab upgraded that way
earlier, whose command line does not show it, takes the request like any
loop.
"""
from __future__ import annotations

import pytest

from conftest import census_of, cli_args, OpaqueTab, target
import reloaded.__main__ as main_mod
from reloaded.discover import Shell
from reloaded.paths import norm, shell_marker

CWD_H = r"C:\repos\by-hand"
CWD_R = r"C:\repos\by-reloaded"
HAND = r"C:\Program Files\PowerShell\7\pwsh.exe"
V2 = "pwsh -NoExit -Command $rlV=2; $rlStart=Get-Date"


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = {
        "pids": {norm(CWD_H): 111, norm(CWD_R): 222},
        "shells": {111: Shell(1111, "pwsh.exe", 1.0, HAND),
                   222: Shell(2222, "pwsh.exe", 1.0, V2)},
        # Shells whose loop takes their marker when the session ends.
        "looping": {2222},
        "typed": [], "typists": [], "launched": [], "brings_back": True,
        "tabs": 2,
    }

    monkeypatch.setattr(main_mod, "restart_marker_dir", lambda: tmp_path)
    monkeypatch.setattr(main_mod, "layout_path", lambda n: tmp_path / "l.json")
    monkeypatch.setattr(main_mod.discover_mod, "transcript_index", lambda *a, **k: {})
    monkeypatch.setattr(main_mod.discover_mod, "live_sessions", lambda: dict(w["pids"]))
    monkeypatch.setattr(main_mod.discover_mod, "census",
                        lambda: census_of(main_mod.discover_mod.live_sessions()))
    monkeypatch.setattr(main_mod.discover_mod, "shell_of", lambda pid: w["shells"].get(pid))
    monkeypatch.setattr(main_mod.relaunch_mod, "LOOP_GRACE_SECONDS", 0)
    monkeypatch.setattr(main_mod, "RELAUNCH_WAIT_SECONDS", 0.2, raising=False)
    monkeypatch.setattr(main_mod, "RELAUNCH_SETTLE_SECONDS", 0)
    monkeypatch.setattr(main_mod, "RELAUNCH_POLL_SECONDS", 0.01, raising=False)
    monkeypatch.setattr(main_mod, "_live_tab_count", lambda hwnd: w["tabs"])
    monkeypatch.setattr(main_mod, "_launch_single_tab",
                        lambda s: w["launched"].append(s.cwd))

    def plan_down(repos_root, **kw):
        only = {norm(c) for c in (kw.get("only") or [])}
        targets = [target(f"t{i}", c, w["pids"][norm(c)], OpaqueTab())
                   for i, c in enumerate([CWD_H, CWD_R])
                   if not only or norm(c) in only]
        if not targets:
            return []
        return [main_mod.teardown_mod.WindowPlan(hwnd=1, total_tabs=w["tabs"],
                                                 targets=targets)]

    monkeypatch.setattr(main_mod.teardown_mod, "plan_down", plan_down)

    def execute_down(plans, log=print, **kw):
        before = kw.get("before_exit")
        exited = []
        for plan in plans:
            for title, cwd, *_ in plan.targets:
                if before:
                    before(cwd)
                exited.append((title, cwd))
                pid = w["pids"].pop(norm(cwd))
                shell = w["shells"][pid].pid
                # A tab with a loop takes its marker and comes straight back.
                # A plain one does not - its shell just returns to a prompt,
                # tab still there, no session.
                if shell in w["looping"]:
                    shell_marker(shell).unlink()
                    w["pids"][norm(cwd)] = 900
        return {"exited": exited, "timed_out": [], "closed": [], "left_open": [1]}

    monkeypatch.setattr(main_mod.teardown_mod, "execute_down", execute_down)

    def bring_back(shell_pid, shell_created, cwd, kind, command, **kw):
        if not w["brings_back"]:
            raise main_mod.relaunch_mod.NotBroughtBack("its shell is gone")
        w["typed"].append((shell_pid, cwd))
        w["typists"].append(kw.get("typist"))
        w["pids"][norm(cwd)] = 777    # the shell runs it and the agent comes up

    monkeypatch.setattr(main_mod.relaunch_mod, "bring_back_into_shell", bring_back)
    return w


def test_a_hand_launched_session_is_brought_back_into_its_shell(world, capsys):
    rc = main_mod.cmd_restart(cli_args(repos=["by-hand"]))

    assert world["typed"] == [(1111, CWD_H)], capsys.readouterr().out
    assert rc == 0


def test_it_is_written_from_another_process(world):
    """Writing into the shell's console frees this one's own first: the rest
    of the report would print to nothing."""
    main_mod.cmd_restart(cli_args(repos=["by-hand"]))

    assert world["typists"] == [main_mod.relaunch_mod.type_from_outside]


def test_a_hand_tab_upgraded_earlier_takes_the_request_itself(world):
    """Its loop runs inside the hand shell, which its command line does not
    show, and reads that shell's marker like any loop. Nothing is typed: it
    would land in the session the loop just started."""
    world["looping"].add(1111)

    assert main_mod.cmd_restart(cli_args(repos=["by-hand"])) == 0
    assert world["typed"] == []


def test_the_request_nothing_took_is_not_left_armed(world):
    """It would fire on the next quit in the tab the launcher just upgraded,
    restarting a session the user meant to close."""
    main_mod.cmd_restart(cli_args(repos=["by-hand"]))

    assert not shell_marker(1111).exists()


def test_a_hand_launched_session_is_not_sent_to_the_new_tab_fallback(world):
    """Its tab never closed. Opening another would leave two tabs for one repo,
    one of them a dead prompt."""
    main_mod.cmd_restart(cli_args(repos=["by-hand"]))

    assert world["launched"] == []


def test_a_reloaded_session_still_uses_the_marker(world):
    main_mod.cmd_restart(cli_args(repos=["by-reloaded"]))

    assert world["typed"] == [], "a reloaded tab relaunches itself"
    assert world["launched"] == []


def test_a_mixed_batch_handles_each_by_its_own_kind(world, capsys):
    rc = main_mod.cmd_restart(cli_args(repos=["by-hand", "by-reloaded"]))

    assert rc == 0, capsys.readouterr().out
    assert world["typed"] == [(1111, CWD_H)]


def test_the_output_says_the_tab_was_upgraded(world, capsys):
    """The tab's behaviour changes permanently - it runs the reloaded loop
    from now on. That is worth one line rather than a silent change."""
    main_mod.cmd_restart(cli_args(repos=["by-hand"]))

    assert "upgrad" in capsys.readouterr().out.lower()


def test_the_dry_run_warns_that_a_hand_launched_tab_gets_changed(world, capsys):
    """Restarting a hand-launched session rewrites what its tab runs, for good
    - it runs the reloaded loop from then on. A preview that reads the same
    for both kinds hides the one consequence worth previewing."""
    main_mod.cmd_restart(cli_args(repos=["by-hand"], dry_run=True))

    out = capsys.readouterr().out.lower()
    assert "hand" in out
    assert "upgrad" in out


def test_the_dry_run_does_not_warn_about_a_reloaded_tab(world, capsys):
    main_mod.cmd_restart(cli_args(repos=["by-reloaded"], dry_run=True))

    assert "upgrad" not in capsys.readouterr().out.lower()


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_loop_from_before_october_is_refused_whole(world, capsys, dry_run):
    """Retired (#104): it reads its directory's marker, which every tab
    there shares. Refused before anything quits, the batch's other tab too,
    and the preview says the same."""
    world["shells"][222] = Shell(2222, "pwsh.exe", 1.0,
                                 "pwsh -Command $rlStart=Get-Date; while ($true) { claude }")

    rc = main_mod.cmd_restart(cli_args(repos=["by-hand", "by-reloaded"], dry_run=dry_run))

    out = capsys.readouterr().out
    assert rc == 1
    assert "before 2026-10-01" in out and "reopen" in out
    assert world["pids"] == {norm(CWD_H): 111, norm(CWD_R): 222}, "something was exited"


def test_a_hand_launched_timeout_does_not_claim_a_restart_is_armed(world, capsys):
    """Seen in a real run against `fonts`: it timed out and was told "its
    restart is still armed: it will restart if it exits within 2 min". A
    plain shell reads no marker, so the user was told to expect a restart
    that cannot happen."""
    def execute_timeout(plans, log=print, **kw):
        for plan in plans:
            for title, cwd, *_ in plan.targets:
                if kw.get("before_exit"):
                    kw["before_exit"](cwd)
        return {"exited": [], "timed_out": [("t0", CWD_H)],
                "closed": [], "left_open": [1]}

    monkey = main_mod.teardown_mod.execute_down
    main_mod.teardown_mod.execute_down = execute_timeout
    try:
        main_mod.cmd_restart(cli_args(repos=["by-hand"]))
    finally:
        main_mod.teardown_mod.execute_down = monkey

    out = capsys.readouterr().out.lower()
    assert "never exited" in out
    assert "still armed" not in out, out


def test_a_session_that_cannot_be_brought_back_is_reported(world, capsys):
    world["brings_back"] = False

    rc = main_mod.cmd_restart(cli_args(repos=["by-hand"]))

    assert rc == 1
    out = capsys.readouterr().out.lower()
    assert "start it by hand" in out and "shell is gone" in out


def test_a_hand_session_that_ended_before_its_turn_is_still_brought_back(world,
                                                                        monkeypatch):
    """Teardown arms nothing for a session already gone, so no marker being
    there says nothing about a loop having taken one. Read as taken, the
    restart waited for a session nothing was bringing back."""
    def execute_ended(plans, log=print, **kw):
        for plan in plans:
            for _title, cwd, *_ in plan.targets:
                world["pids"].pop(norm(cwd))      # gone before its turn
        return {"exited": [("t0", CWD_H)], "timed_out": [], "closed": [],
                "left_open": [1]}

    monkeypatch.setattr(main_mod.teardown_mod, "execute_down", execute_ended)

    assert main_mod.cmd_restart(cli_args(repos=["by-hand"])) == 0
    assert world["typed"] == [(1111, CWD_H)]


@pytest.mark.parametrize("loop_line, grace", [
    (V2, "LOOP_GRACE_SECONDS"),
    ("pwsh -NoExit -Command $rlStart=Get-Date; $rlOwn='x' + $PID", "V1_GRACE_SECONDS")])
def test_a_v1_loop_is_given_longer_to_take_its_request(world, monkeypatch,
                                                       loop_line, grace):
    """v1 reads a request and only then deletes it; a delete here landing
    between the two would have this side bring back a session its loop
    started as well."""
    world["shells"][222] = Shell(2222, "pwsh.exe", 1.0, loop_line)
    given = []
    real = main_mod.relaunch_mod.taken_by_loop
    monkeypatch.setattr(main_mod.relaunch_mod, "taken_by_loop",
                        lambda m, say, g: given.append(g) or real(m, say, 0))

    main_mod.cmd_restart(cli_args(repos=["by-reloaded"]))

    assert given == [getattr(main_mod.relaunch_mod, grace)]
