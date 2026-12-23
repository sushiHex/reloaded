"""Each tab relaunches with its own agent's command.

The invocation, the environment set up ahead of it and the fallback where it
finds nothing to resume differ by kind, and are the agent's (agents.py). The
restart loop and the ended prompt are properties of the shell and apply to
every tab.
"""
from __future__ import annotations

import pytest

import reloaded.agents as agents
import reloaded.deploy as deploy_mod
import reloaded.pwsh as pwsh
from reloaded.deploy import launcher_command
from reloaded.paths import shell_file_parts

CWD = r"C:\repos\beta"


@pytest.fixture(autouse=True)
def _pin_shell(monkeypatch):
    monkeypatch.setattr(deploy_mod.pwsh, "shell_executable", lambda: "pwsh")


def test_a_codex_tab_uses_the_codex_default():
    cmd = launcher_command(CWD, 0, 0, agent="codex")

    assert "codex resume --no-daemon --last --dangerously-bypass-approvals-and-sandbox" in cmd
    assert "claude --dangerously-skip-permissions" not in cmd


def test_a_captured_command_wins_over_the_default():
    """The whole point of capturing it: the flags are the user's choice."""
    cmd = launcher_command(CWD, 0, 0, agent="codex",
                           command="codex --profile fast")

    assert "codex --no-daemon --profile fast" in cmd
    assert "resume --last" not in cmd


def test_a_captured_command_is_used_for_claude_too():
    cmd = launcher_command(CWD, 0, 0, agent="claude",
                           command="claude --continue --model opus")

    assert "claude --continue --model opus" in cmd
    assert "--dangerously-skip-permissions" not in cmd


def test_an_unknown_kind_falls_back_to_claude():
    assert "claude" in launcher_command(CWD, 0, 0, agent="gemini")


def test_the_restart_loop_wraps_a_codex_tab_too():
    """In-place restart is a property of the shell, not of the agent."""
    assert "while ($true)" in launcher_command(CWD, 0, 0, agent="codex")


def test_each_kind_sets_up_only_its_own_environment():
    """Claude Code's variables are Claude Code's setup (agents.Agent.
    launch_env): a Codex tab used to run them too, as every tab did."""
    claude = launcher_command(CWD, 0, 0, agent="claude")
    codex = launcher_command(CWD, 0, 0, agent="codex")

    for statement in agents.CLAUDE.launch_env:
        assert statement in claude
        assert statement not in codex
    assert "CLAUDE_CODE" not in codex
    assert codex.startswith("$rlV=2; Write-Host '[reloaded] beta'")


def test_a_codex_tab_has_no_new_conversation_fallback():
    """Codex's `resume --last` starts a new conversation by itself where
    there is none (measured, 0.162.1); only Claude's exits 1 there."""
    assert agents.nothing_to_resume("codex", CWD) == ""
    assert "$LASTEXITCODE -eq 1" not in launcher_command(CWD, 0, 0, agent="codex")
    assert "$LASTEXITCODE -eq 1" in launcher_command(CWD, 0, 0, agent="claude")


def test_the_ended_prompt_applies_to_every_kind():
    assert "$rlAns=Read-Host" in deploy_mod.relaunch_script(CWD, 0, agent="codex")


def test_a_codex_tab_reads_its_shell_s_marker_too():
    """Keyed on the shell, not on the kind or the directory: a Claude and a
    Codex tab in one repo are two shells, two markers."""
    head, _tail = shell_file_parts("marker")

    assert f"$rlOwn={pwsh.literal(head)} + $PID" in launcher_command(CWD, 0, 0, agent="codex")
    assert f"$rlOwn={pwsh.literal(head)} + $PID" in launcher_command(CWD, 0, 0, agent="claude")
