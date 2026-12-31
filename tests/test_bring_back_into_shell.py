"""relaunch.bring_back_into_shell: the one way a session is brought back into
the hand-started shell it ran in, for `restart <repo>` and `/relaunch` alike.

It writes the launcher for the session's own kind and command to a file of
that shell's, and puts one line running it into the shell's console input -
no focus, nowhere else to land. Two earlier failures it pins: a caller that
got Claude's launcher for a Codex tab by forgetting an argument, and typing
at a tab that was not confirmed to be the target (SendKeys, which this
replaced).
"""
from __future__ import annotations

import subprocess

import pytest

import reloaded.relaunch as relaunch_mod
from reloaded.paths import relaunch_script_path
from reloaded.win32 import Proc

CWD = r"C:\repos\by-hand"


@pytest.fixture
def shell(monkeypatch):
    """Shell 10 (pwsh, started at 1.0), at its prompt with something other
    than an agent running under it, and a typist that records what it was
    given."""
    state = {"table": {10: Proc(0, "pwsh.exe", 1.0), 11: Proc(10, "ssh-agent.exe", 2.0)},
             "typed": []}
    monkeypatch.setattr(relaunch_mod.win32_mod, "process_table", lambda: dict(state["table"]))
    monkeypatch.setattr(relaunch_mod, "type_into_console",
                        lambda pid, text: state["typed"].append((pid, text)))
    return state


def _bring_back(**kw):
    args = dict(shell_pid=10, shell_created=1.0, cwd=CWD, kind="claude", command="")
    args.update(kw)
    relaunch_mod.bring_back_into_shell(**args)


def _script():
    return relaunch_script_path(10).read_text(encoding="utf-8-sig")


def test_a_codex_tab_gets_the_codex_launcher(shell):
    """A hand-launched Codex session handed the CLAUDE launcher came back as
    Claude."""
    _bring_back(kind="codex")

    assert "codex resume --no-daemon --last" in _script()
    assert "claude --dangerously-skip-permissions" not in _script()


def test_a_captured_command_is_used(shell):
    _bring_back(kind="codex", command="codex --profile fast")

    assert "codex --no-daemon --profile fast" in _script()


def test_an_exact_resume_survives_the_launcher_s_rewrites(shell):
    """`/relaunch` passes the command it already made exact."""
    _bring_back(command="claude --dangerously-skip-permissions --resume abc-123")

    assert "claude --dangerously-skip-permissions --resume abc-123" in _script()


def test_one_line_running_the_script_is_written_into_the_shell(shell):
    _bring_back()

    assert shell["typed"] == [(10, relaunch_mod.run_script_line(relaunch_script_path(10)))]
    assert shell["typed"][0][1].startswith("& ([scriptblock]::Create([IO.File]::ReadAllText(")


def test_each_shell_has_a_script_of_its_own(shell):
    """A Claude and a Codex tab in one directory brought back at once would
    otherwise write each other's launcher into one file."""
    assert relaunch_script_path(10) != relaunch_script_path(11)


def test_a_shell_handed_out_again_is_not_written_into(shell):
    shell["table"] = {10: Proc(0, "pwsh.exe", 60.0)}

    with pytest.raises(relaunch_mod.NotBroughtBack, match="gone"):
        _bring_back()
    assert shell["typed"] == []


def test_a_shell_that_is_not_powershell_is_not_written_into(shell):
    """The launcher is PowerShell."""
    shell["table"] = {10: Proc(0, "cmd.exe", 1.0)}

    with pytest.raises(relaunch_mod.NotBroughtBack, match="cmd.exe"):
        _bring_back()
    assert shell["typed"] == []


@pytest.mark.parametrize("since", ["before", "the launcher was being made"])
def test_a_shell_already_running_an_agent_is_not_written_into(shell, monkeypatch, since):
    """Its loop took the request after all, or the user started one there. The
    line would land in that session. Making the launcher reads the disk, which
    can take long enough for that."""
    def starts(*_a):
        shell["table"][30] = Proc(10, "claude.exe", 5.0)
        return 0

    if since == "before":
        starts()
    else:
        monkeypatch.setattr(relaunch_mod.deploy_mod.discover, "transcript_size", starts)

    with pytest.raises(relaunch_mod.AlreadyBack):
        _bring_back()
    assert shell["typed"] == []


def test_a_command_someone_reads_types_from_another_process(monkeypatch, shell):
    """Writing into another console frees this process's own first."""
    calls = []
    _bring_back(typist=lambda pid, text: calls.append(pid))

    assert calls == [10] and shell["typed"] == []


def test_the_shell_that_ran_it_is_handed_back(shell, tmp_path, shell_exe):
    """Run for real: the launcher returns to the shell the line was typed
    into, which outlives it - and Enter starts the session again first. It
    once stopped its shell by pid, which closed the tab and lost its place in
    the window.

    One Enter, then end of input: the session runs twice, and the end of input
    hands the shell back rather than starting a third run."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    tally = tmp_path / "runs.txt"
    (stub_dir / "claude.cmd").write_text(f"@echo run>>{tally}\r\n", encoding="ascii")
    _bring_back()
    [(_pid, line)] = shell["typed"]

    proc = subprocess.run(
        [shell_exe, "-NoProfile", "-Command",
         f"$env:PATH='{stub_dir}';{line};'SHELL SURVIVED'"],
        input="\n", capture_output=True, text=True, timeout=90,
    )

    assert "SHELL SURVIVED" in proc.stdout, proc.stderr
    assert len(tally.read_text(encoding="ascii").split()) == 2
    assert "Stop-Process" not in _script()


@pytest.mark.parametrize("shell_exe", ["powershell"], indirect=True)
def test_windows_powershell_reads_the_script_as_written(shell, tmp_path, shell_exe):
    """Windows PowerShell 5.1 - the fallback shell - reads a file with no
    byte-order mark in the ANSI code page: measured, `café` came back
    `cafÃ©`, and with it a captured command's arguments and every marker path
    under a home directory with an accent. Read the way the typed line reads
    it, by 5.1 itself, which writes what it read back as UTF-8, so no console
    re-encoding intervenes."""
    _bring_back(cwd=r"C:\repos\café")
    read = tmp_path / "read.txt"

    subprocess.run(
        [shell_exe, "-NoProfile", "-Command",
         f"[IO.File]::ReadAllText('{relaunch_script_path(10)}') | "
         f"Set-Content -LiteralPath '{read}' -Encoding UTF8"],
        check=True, timeout=60)

    assert "[reloaded] café" in read.read_text(encoding="utf-8-sig")


def test_the_typed_line_runs_the_launcher_and_stop_closes_the_shell(tmp_path, shell_exe):
    """Run for real, in both shells: the line runs the file without the
    execution policy's say (a script block, not a script file), and `exit` in
    it - `down`'s stop - ends the shell, where in a script file it would only
    end the script and leave the tab at its prompt."""
    script = tmp_path / "launcher.ps1"
    script.write_text("'in-launcher'\nexit 4\n", encoding="utf-8-sig")

    proc = subprocess.run(
        [shell_exe, "-NoProfile", "-ExecutionPolicy", "Restricted", "-NoExit",
         "-Command", "-"],
        input=relaunch_mod.run_script_line(script) + "\n'after'\n",
        capture_output=True, text=True, timeout=60)

    assert "in-launcher" in proc.stdout, proc.stderr
    assert proc.returncode == 4
    assert "after" not in proc.stdout.split()
