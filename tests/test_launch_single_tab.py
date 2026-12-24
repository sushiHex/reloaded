"""Opening one repo as a tab must open the right CLI in it.

The function once grew agent/command parameters and a call site kept passing
neither, so a Codex repo came back as Claude. Found by auditing the call sites,
not by a failing test.
"""
from __future__ import annotations

import json

import pytest

from conftest import cli_args, make_layout, make_window
import reloaded.__main__ as main_mod
from reloaded.layout import Tab, save
from reloaded.paths import layout_path, norm, parked_record

CWD = r"C:\repos\constructicon"
OTHER = r"C:\repos\somewhere-else"


def _session(**kw) -> main_mod._Restarting:
    """A reloaded-launched Claude session, unless a test says otherwise."""
    fields = dict(hwnd=1, window_tabs=1, cwd=CWD,
                  pid=111, agent="claude", command="", size_bytes=0)
    fields.update(kw)
    return main_mod._Restarting(**fields)


@pytest.fixture
def spawned(monkeypatch):
    """Record the wt argv, without spawning anything. Nothing is running, and
    every directory exists."""
    argvs = []

    monkeypatch.setattr(main_mod.discover_mod, "transcript_index",
                        lambda *a, **k: {})
    monkeypatch.setattr(main_mod.discover_mod, "live_sessions", lambda: {})
    monkeypatch.setattr(main_mod.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(main_mod.deploy_mod.pwsh, "shell_executable", lambda: "pwsh")

    import subprocess

    monkeypatch.setattr(subprocess, "Popen",
                        lambda argv, **kw: argvs.append(argv) or None)
    return argvs


def _command(argv):
    """The PowerShell command wt was told to run."""
    return argv[-1]


@pytest.mark.parametrize("agent, command, runs", [
    ("claude", "", "claude --dangerously-skip-permissions"),
    ("codex", "", "codex resume --no-daemon --last"),
    ("codex", "codex --profile fast", "codex --no-daemon --profile fast"),
])
def test_a_closed_tab_is_reopened_with_what_it_ran(spawned, agent, command, runs):
    main_mod._launch_single_tab(_session(agent=agent, command=command))

    assert runs in _command(spawned[0])


# ── `reloaded open` ──────────────────────────────────────────────────────

THREAD = "01a1414f-f035-76b1-a2e3-5ddb2b3db568"


@pytest.mark.parametrize("saved, runs", [
    ({"agent": "codex", "command": "codex resume --last"}, "codex resume --no-daemon --last"),
    # `--last` is the directory's newest conversation, which may be another.
    ({"agent": "codex", "command": "codex resume --last", "session_id": THREAD},
     f"codex resume --no-daemon {THREAD}"),
    # Of a kind no layout says: what every repo meant before a second existed.
    ({"cwd": OTHER, "agent": "codex"},
     "claude --dangerously-skip-permissions"),
    (None, "claude --dangerously-skip-permissions"),
], ids=["command", "thread", "another repo", "no layout"])
def test_open_starts_what_the_layout_recorded(spawned, saved, runs):
    if saved is not None:
        save(make_layout([make_window([0, 0, 100, 100], [Tab(**{"cwd": CWD, **saved})])]),
             layout_path("default"))

    assert main_mod.cmd_open(cli_args(repo="constructicon")) == 0

    assert runs in _command(spawned[0])


def test_open_starts_a_tab_saved_parked_whose_record_is_gone(spawned):
    """Taken back since the capture. The loop first: opened parked, it would
    wait at its prompt, and write the record straight back."""
    save(make_layout([make_window([0, 0, 100, 100], [
        Tab(cwd=CWD, agent="codex", parked=True)])]), layout_path("default"))

    main_mod.cmd_open(cli_args(repo="constructicon"))

    command = _command(spawned[0])
    assert command.index(":rlRun") < command.index("$rlParked=$true")


# ── one way to open one tab ──────────────────────────────────────────────


@pytest.mark.parametrize("live, parked, there, code, said", [
    # A second session over one conversation.
    ({norm(CWD): 7}, None, True, 0, f"Already running: {CWD} (pid 7)"),
    # Started here, it would take its conversation back from the phone.
    ({}, CWD, True, 1, f"Parked: {CWD} (codex). Press Enter in its tab"),
    ({}, None, False, 1, f"Not a directory: {CWD}"),
    # Another repo, running and parked, is no reason.
    ({norm(OTHER): 7}, OTHER, True, 0, f"Launched {CWD}"),
], ids=["running", "parked", "missing", "another repo"])
def test_open_opens_only_a_repo_that_is_closed(
        spawned, monkeypatch, capsys, live, parked, there, code, said):
    monkeypatch.setattr(main_mod.discover_mod, "live_sessions", lambda: live)
    monkeypatch.setattr(main_mod.os.path, "isdir", lambda p: there)
    if parked:
        parked_record(parked, "codex").write_text(
            json.dumps({"cwd": parked, "agent": "codex"}), encoding="utf-8")

    assert main_mod.cmd_open(cli_args(repo="constructicon")) == code

    assert capsys.readouterr().out.startswith(said)
    assert len(spawned) == said.startswith("Launched")


def test_open_and_the_restart_fallback_open_the_same_tab(spawned):
    """Both used to build their own argv and spawn it themselves - the
    duplication that let one of them keep passing no agent while the other
    learned to. They now go through deploy.open_tab."""
    main_mod.cmd_open(cli_args(repo="constructicon"))
    main_mod._launch_single_tab(_session())

    assert len(spawned) == 2 and spawned[0] == spawned[1]


def test_a_dry_run_shows_the_tab_without_opening_it(spawned, capsys):
    assert main_mod.cmd_open(cli_args(repo="constructicon", dry_run=True)) == 0

    assert spawned == []
    out = capsys.readouterr().out
    assert "'wt'" in out and "claude --dangerously-skip-permissions" in out
