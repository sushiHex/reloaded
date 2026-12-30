"""Discovery sees both kinds, and only the ones that are actually tabs.

An agent process is a managed session when it IS a terminal tab. Two shapes
are not, and both were live on this machine at once:

  the Codex desktop app hosts its own codex.exe, under ChatGPT.exe;

  an agent running a tool call spawns another agent - `ask_codex` from a
  Claude Code session is a `codex exec` three hops below claude.exe.

Neither has a tab. The rule that covers both is ancestry: an agent nested
inside another program is that program's, not a session of its own.

Measured, not reasoned about. Of five live codex.exe processes here, three
were ephemeral exec runs under Claude sessions, and discovery reported all
three as Codex sessions in repos with no Codex tab. One shared a directory
with a real Claude session, where keying by cwd let last-writer-wins decide
what kind that directory was — and a Codex verdict there sends Ctrl+C to a
Claude session.
"""
from __future__ import annotations

import pytest

import reloaded.discover as discover_mod
from reloaded.paths import norm

REPOS = r"C:\Users\k\repos"


@pytest.fixture
def running(fake_processes):
    """Add an agent and what it runs under, named outward: the immediate
    parent first. A tab's agent has its shell there and nothing above it that
    matters. Every process is older than the one it started."""
    def add(pid, image, cwd, above=("pwsh.exe",), **kw):
        parent = 0
        for hop in range(len(above), 0, -1):
            parent = fake_processes.add(pid * 100 + hop, above[hop - 1],
                                        ppid=parent, created=-hop).pid
        return fake_processes.add(pid, image, ppid=parent, created=0, cwd=cwd, **kw)
    return add


def test_both_kinds_are_reported_together(running):
    running(1, "claude.exe", REPOS + r"\alpha")
    running(2, "codex.exe", REPOS + r"\beta")

    assert discover_mod.census().found == {
        norm(REPOS + r"\alpha"): [(1, "claude")],
        norm(REPOS + r"\beta"): [(2, "codex")],
    }


@pytest.mark.parametrize("starter", ["explorer.exe", "sihost.exe"])
def test_a_tab_under_windows_terminal_is_kept(running, starter):
    """The real shape: agent, its shell, the terminal. Nothing above the shell
    is an agent, so nothing about this is nested. The Terminal is itself an
    app, which Windows may have started as one."""
    running(1, "codex.exe", REPOS + r"\beta",
            above=("pwsh.exe", "WindowsTerminal.exe", starter))

    assert discover_mod.live_sessions() == {norm(REPOS + r"\beta"): 1}


# ── the two things that are not tabs ─────────────────────────────────────


def test_the_claude_desktop_app_is_no_session(running):
    """It is a claude.exe, in System32, and was listed as one."""
    running(1, "claude.exe", r"C:\Windows\System32", above=("sihost.exe", "svchost.exe"))
    running(2, "claude.exe", REPOS + r"\alpha")

    assert discover_mod.live_sessions() == {norm(REPOS + r"\alpha"): 2}


def test_a_terminal_codex_beside_a_desktop_one_is_still_found(running):
    """Both run at once here. Excluding by image name would lose the real tab
    along with the desktop app."""
    running(3, "codex.exe", r"C:\Program Files\WindowsApps\OpenAI.Codex\app",
            above=("ChatGPT.exe",))
    running(4, "codex.exe", REPOS + r"\beta")

    assert discover_mod.live_sessions() == {norm(REPOS + r"\beta"): 4}


def test_a_nested_agent_does_not_steal_a_directory_from_a_real_one(running):
    """The damaging case, and the one that was live. Sessions are keyed by
    cwd, so a tool call in the same directory as a real session could win on
    last-writer and flip that directory's kind. Ctrl+C then goes to Claude."""
    running(1, "claude.exe", REPOS + r"\delta")
    running(5, "codex.exe", REPOS + r"\delta",
            above=("python.exe", "hardline-mcp.exe", "claude.exe"))

    assert discover_mod.census().found == {norm(REPOS + r"\delta"): [(1, "claude")]}
    assert discover_mod.live_sessions() == {norm(REPOS + r"\delta"): 1}


def test_a_claude_inside_a_claude_is_also_excluded(running):
    """Not Codex-specific. A subagent, or any Claude spawned by a tool call,
    is that session's, not a tab."""
    running(6, "claude.exe", REPOS + r"\eps", above=("pwsh.exe", "claude.exe", "pwsh.exe"))

    assert discover_mod.live_sessions() == {}


def test_an_agent_past_the_search_depth_is_not_a_host(running):
    """Eight ancestors is the reach. The observed nesting is three."""
    running(7, "codex.exe", REPOS + r"\zeta", above=("pwsh.exe",) * 7 + ("claude.exe",))
    running(8, "codex.exe", REPOS + r"\eta", above=("pwsh.exe",) * 8 + ("claude.exe",))

    assert discover_mod.live_sessions() == {norm(REPOS + r"\eta"): 8}


@pytest.mark.parametrize("argv", [
    # Codex 0.162.1's managed daemon: two codex.exe with no parent, both
    # reported as tabs that no capture found.
    ["codex.exe", "app-server", "--listen", "unix://", "--managed-daemon"],
    ["codex.exe", "app-server", "daemon", "pid-update-loop"],
    # The desktop app's (measured): the option's value comes first.
    ["codex.exe", "-c", "features.code_mode_host=true", "app-server"],
])
def test_codexs_background_server_is_not_a_session(running, argv):
    running(13, "codex.exe", REPOS + r"\srv", above=(), argv=argv)
    running(15, "codex.exe", REPOS + r"\beta",
            argv=["codex.exe", "--no-daemon", "resume", "--last"])

    assert discover_mod.live_sessions() == {norm(REPOS + r"\beta"): 15}


@pytest.mark.parametrize("argv", [
    # What a session moved to the background runs under, in its directory and
    # with no parent left (measured, 2.1.357).
    ["claude.exe", "--bg-pty-host", r"\\.\pipe\cc-daemon-ea13-pty-782e", "133", "71", "--",
     "claude.exe", "--session-id", "782ebaea"],
    # And what started it, once the session that started that has gone.
    ["claude.exe", "daemon", "run", "--origin", "transient"],
])
def test_claude_s_background_processes_are_not_sessions(running, argv):
    """Beside the session in a tab there, one read as a second: `restart`
    refused the directory, and `up` took it for the tab's own."""
    running(13, "claude.exe", REPOS + r"\beta", above=(), argv=argv)
    running(15, "claude.exe", REPOS + r"\beta", argv=["claude.exe", "--continue"])

    assert discover_mod.census().found == {norm(REPOS + r"\beta"): [(15, "claude")]}


def test_a_prompt_that_names_a_background_process_is_a_prompt(running):
    running(13, "claude.exe", REPOS + r"\beta",
            argv=["claude.exe", "--model", "sonnet", "daemon"])

    assert discover_mod.live_sessions() == {norm(REPOS + r"\beta"): 13}


# ── failures that must not drop a real session ───────────────────────────


def test_an_unreadable_command_line_keeps_the_session(running):
    running(17, "codex.exe", REPOS + r"\beta", fail={"cmdline": PermissionError("denied")})

    assert discover_mod.live_sessions() == {norm(REPOS + r"\beta"): 17}


@pytest.mark.parametrize("started, found", [
    # Its recorded parent exited, and Windows gave that pid to a Claude
    # session started later. A parent younger than its child is not its
    # parent; believed, it would make a real tab look nested and drop it.
    (5, {norm(REPOS + r"\eta"): 8}),
    # The other side of that rule, which is psutil's: equal is a parent.
    (0, {}),
])
def test_a_parent_is_believed_only_if_it_is_no_younger(fake_processes, started, found):
    fake_processes.add(9, "claude.exe", created=started)
    fake_processes.add(8, "codex.exe", ppid=9, created=0, cwd=REPOS + r"\eta")

    assert discover_mod.live_sessions() == found


def test_a_pid_loop_ends_the_walk(fake_processes):
    fake_processes.add(8, "codex.exe", ppid=9, created=0, cwd=REPOS + r"\eta")
    fake_processes.add(9, "pwsh.exe", ppid=8, created=0)

    assert discover_mod.live_sessions() == {norm(REPOS + r"\eta"): 8}


def test_a_session_pid_reused_since_the_snapshot_is_not_read(running):
    """The table named a Codex session at that pid; the process there now
    started later and is something else. Its cwd would be filed under the
    old session's kind."""
    running(8, "codex.exe", REPOS + r"\eta").create_time = lambda: 5.0

    assert discover_mod.live_sessions() == {}


@pytest.mark.parametrize("image, cwd", [
    ("codex.exe", None),  # cannot be read
    ("notepad.exe", REPOS + r"\iota"),
])
def test_what_is_not_a_readable_agent_is_skipped(running, image, cwd):
    running(10, image, cwd)

    assert discover_mod.live_sessions() == {}


# ── one rule for whether a pid is still its process ─────────────────────


@pytest.mark.parametrize("started, same", [
    # PowerShell records a shell's start to the millisecond (measured), and
    # psutil and the process table agree exactly.
    (100.0009, True),
    # relaunch._end checks every descendant before terminating it, and a
    # short-lived child's pid can go to a stranger well inside a second. A
    # second's tolerance read that stranger as the child, and terminated it.
    (100.4, False),
    (105.0, False),
])
def test_a_process_is_the_same_only_if_it_started_when_it_did(fake_processes, started, same):
    fake_processes.add(7, "pwsh.exe", created=started)

    assert discover_mod.same_process(7, 100.0) is same
    assert discover_mod.same_process(7, 100.0, fake_processes.table()) is same


def test_only_a_process_that_is_not_there_is_gone(fake_processes):
    """Read as gone, a session that merely could not be inspected would have
    its tab closed or a command typed into it."""
    assert not discover_mod.same_process(7, 100.0)
    assert not discover_mod.same_process(7, 100.0, {})

    fake_processes.add(7, "pwsh.exe", fail={"create_time": PermissionError("denied")})
    assert discover_mod.same_process(7, 100.0)
