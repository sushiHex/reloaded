"""Which commands bring a conversation back, and saying so before it is lost.

`restart` replays the command a session was actually running, because the flags
are the user's choice. That is right, and it has a sharp edge: a tab started by
typing plain `codex` comes back as plain `codex` — a NEW thread, at the same
directory, with none of the conversation in it. Nothing errors. The run reports
a successful restart for having discarded the thing it exists to preserve.

Found by asking Codex what `resume --last` actually does. It is arguably a
larger hole than anything in the launch defaults, because it silently costs
real work.
"""
from __future__ import annotations

import pytest

import reloaded.__main__ as main_mod
import reloaded.agents as agents_mod


# ── what counts as resuming ──────────────────────────────────────────────


@pytest.mark.parametrize("kind,command,expected", [
    # Empty means the kind's own default, and both defaults resume.
    ("codex", "", True),
    ("claude", "", True),
    # The defaults themselves.
    ("codex", "codex resume --last --dangerously-bypass-approvals-and-sandbox", True),
    ("claude", "claude --dangerously-skip-permissions --continue", True),
    # The ones that quietly start over.
    ("codex", "codex", False),
    ("codex", "codex --dangerously-bypass-approvals-and-sandbox", False),
    ("claude", "claude", False),
    ("claude", "claude --dangerously-skip-permissions", False),
    # Other ways of asking for it.
    ("claude", "claude -c", True),
    ("claude", "claude --resume", True),
    ("codex", "codex resume 01a04603-b178-7272-ab41-c7c9474afa8a", True),
    ("claude", "claude --resume=01a04603-b178-7272-ab41-c7c9474afa8a", True),
    ("codex", "codex --no-daemon -m gpt resume --last", True),
    # `--cloud` takes no value (0.180.0).
    ("codex", "codex --cloud resume 01a04603-b178-7272-ab41-c7c9474afa8a", True),
    # The word, but not as the subcommand: a prompt, or an option's value.
    ("codex", "codex 'please resume the work'", False),
    ("codex", "codex resume-notes", False),
    ("codex", "codex -C resume", False),
    ("claude", "claude 'then --continue'", False),
    ("claude", "claude --model --continue", False),
    ("claude", "claude -- --continue", False),
    # It makes a resumed conversation a new one; alone it resumes nothing.
    ("claude", "claude --fork-session", False),
])
def test_resumes(kind, command, expected):
    assert agents_mod.resumes(kind, command) is expected


def test_an_unknown_kind_is_judged_as_claude():
    """Same defaulting as everywhere else - an unknown kind is what every
    layout meant before a second kind existed."""
    assert agents_mod.resumes("gemini", "claude --continue") is True


# ── saying so before anything is exited ──────────────────────────────────


def _session(**kw):
    fields = dict(hwnd=1, window_tabs=1, cwd=r"C:\repos\app", pid=111,
                  agent="codex", command="codex", size_bytes=0, read_at=0.0,
                  shell=main_mod.discover_mod.Shell(10, "pwsh.exe", 1.0, "pwsh -Command $rlV=2; codex"))
    fields.update(kw)
    return main_mod._Restarting(**fields)


def test_it_names_the_sessions_that_will_come_back_empty(capsys):
    main_mod._warn_about_empty_relaunches([_session()])

    out = capsys.readouterr().out
    assert "EMPTY" in out
    assert r"C:\repos\app" in out
    assert "running: codex" in out, "it never shows the command at fault"


def test_it_says_what_to_do_about_it(capsys):
    """A warning with no way out is just an apology."""
    main_mod._warn_about_empty_relaunches([_session()])

    out = capsys.readouterr().out.lower()
    assert "ctrl+c now" in out
    assert "resume flag" in out


def test_a_resuming_session_produces_no_noise(capsys):
    main_mod._warn_about_empty_relaunches([
        _session(command="codex resume --last"),
        _session(agent="claude", command="claude --continue"),
    ])

    assert capsys.readouterr().out == ""


def test_a_captured_empty_command_is_not_warned_about(capsys):
    """"" means the kind's default, which resumes. Warning here would fire on
    every session whose command line could not be read."""
    main_mod._warn_about_empty_relaunches([_session(command="")])

    assert capsys.readouterr().out == ""


# ── CODEX_HOME ───────────────────────────────────────────────────────────


def test_the_codex_state_directory_follows_codex_home(monkeypatch):
    """A session started under a different CODEX_HOME has a different thread
    store and a different name index entirely."""
    monkeypatch.setenv("CODEX_HOME", r"D:\elsewhere\.codex")

    assert agents_mod._codex_home() == r"D:\elsewhere\.codex"


def test_it_falls_back_to_the_home_directory(monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)

    assert agents_mod._codex_home().endswith(".codex")


# ── CLAUDE_CONFIG_DIR ────────────────────────────────────────────────────


def test_claudes_home_follows_claude_config_dir(monkeypatch):
    """Its conversations move with it. Looked for under ~/.claude instead,
    the folder #63's fallback checks would be empty beside a real
    conversation, and a quick exit 1 there would start a new latest one."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", r"D:\elsewhere\claude")

    assert agents_mod._claude_home() == r"D:\elsewhere\claude"


def test_claudes_home_falls_back_to_the_home_directory(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    assert agents_mod._claude_home().endswith(".claude")


def test_discovery_reads_the_same_folder_the_fallback_checks():
    """One answer to "where are Claude's conversations", not two."""
    import reloaded.discover as discover_mod

    assert str(discover_mod.default_projects_dir()) == agents_mod.CLAUDE.sessions_dir
