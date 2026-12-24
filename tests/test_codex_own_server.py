"""Codex tabs on a server of their own, and `/relaunch` naming the thread.

Measured on Codex 0.162.1: attached to the shared daemon, a tab's tool calls
and MCP servers are the daemon's children, the daemon holds every attached
thread's rollout, and a turn outlives its tab. With `--no-daemon` they are the
tab's own again (agents.CODEX.own_server_flag).
"""
from __future__ import annotations

import json

import pytest

import reloaded.agents as agents_mod
import reloaded.capture as capture_mod
import reloaded.deploy as deploy_mod
import reloaded.discover as discover_mod
import reloaded.relaunch as relaunch_mod
import reloaded.win32 as win32_mod
from conftest import MONITORS, sessions_at


# ── own_server ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("command,expected", [
    ("codex resume --last --dangerously-bypass-approvals-and-sandbox",
     "codex resume --no-daemon --last --dangerously-bypass-approvals-and-sandbox"),
    ("codex --dangerously-bypass-approvals-and-sandbox",
     "codex --no-daemon --dangerously-bypass-approvals-and-sandbox"),
    # Before the prompt, where it is still an option.
    ("codex -m gpt 'fix it'", "codex --no-daemon -m gpt 'fix it'"),
    ("codex resume abc", "codex resume --no-daemon abc"),
    # Already its own.
    ("codex --no-daemon resume --last", "codex --no-daemon resume --last"),
    # Codex refuses --no-daemon beside --remote.
    ("codex --remote ws://h:1 resume --last", "codex --remote ws://h:1 resume --last"),
    # A full path to the program is still the program.
    ("'C:\\Program Files\\codex.exe' resume --last",
     "'C:\\Program Files\\codex.exe' resume --no-daemon --last"),
])
def test_a_codex_launch_gets_a_server_of_its_own(command, expected):
    assert agents_mod.own_server("codex", command) == expected


@pytest.mark.parametrize("command,expected", [
    # Booleans the help does not list: read as taking a value, `--yolo`
    # swallowed `resume`, and hid the `--remote` after `--not-so-yolo`.
    ("codex --yolo resume --last", "codex --yolo resume --no-daemon --last"),
    ("codex --not-so-yolo --remote ws://h:1 resume --last",
     "codex --not-so-yolo --remote ws://h:1 resume --last"),
    ("codex --remote=ws://h:1", "codex --remote=ws://h:1"),
    ("codex fork --last", "codex fork --no-daemon --last"),
    # A prompt, not the subcommand: the CLI tells them apart by case.
    ("codex REVIEW", "codex --no-daemon REVIEW"),
    # Not a session: `codex agents` browses the ones there are.
    ("codex agents", "codex agents"),
    ("codex exec 'do it'", "codex exec 'do it'"),
])
def test_only_a_session_in_the_tab_is_given_its_own_server(command, expected):
    assert agents_mod.own_server("codex", command) == expected


def test_claude_has_no_such_flag():
    assert agents_mod.own_server("claude", "claude --continue") == "claude --continue"


def test_every_codex_tab_reloaded_opens_is_on_its_own_server():
    """Captured from a tab opened by hand on the daemon, and from the default."""
    for command in ("codex resume --last --dangerously-bypass-approvals-and-sandbox", ""):
        launcher = deploy_mod.launcher_command(r"C:\repos\app", 0, 0, "codex", command)
        assert "codex resume --no-daemon --last" in launcher


def test_the_subcommand_is_read_past_options_and_their_values():
    assert agents_mod.subcommand("codex", ["codex.exe", "-c", "a=b", "app-server"]) == "app-server"
    assert agents_mod.subcommand("codex", ["codex.exe", "--no-daemon", "resume"]) == "resume"
    assert agents_mod.subcommand("codex", ["codex.exe"]) == ""
    # A prompt, by its case: clap runs `update` and nothing else.
    assert agents_mod.subcommand("codex", ["codex.exe", "-mgpt-5", "UPDATE"]) == "UPDATE"


# ── held_threads ─────────────────────────────────────────────────────────


def _rollout(tmp_path, name, thread_id, source="cli"):
    path = tmp_path / f"rollout-2026-10-15T13-45-20-{name}.jsonl"
    meta = {"type": "session_meta", "payload": {"id": thread_id, "source": source}}
    path.write_text(json.dumps(meta) + "\n{}\n", encoding="utf-8")
    return str(path)


def test_the_threads_a_codex_writes_are_its_root_rollouts(tmp_path, fake_processes):
    """A subagent's rollout is held beside its root's (measured), and is not
    the tab's conversation."""
    fake_processes.add(1, "codex.exe", files=[
        _rollout(tmp_path, "root", "T-root"),
        _rollout(tmp_path, "sub", "T-sub", {"subagent": {"thread_spawn": {}}}),
        str(tmp_path / "not-a-rollout.log")])

    assert discover_mod.held_threads(1, "codex") == ["T-root"]


def test_unreadable_handles_or_files_hold_nothing(tmp_path, fake_processes):
    bad = tmp_path / "rollout-x.jsonl"
    bad.write_text("not json\n", encoding="utf-8")
    odd = tmp_path / "rollout-y.jsonl"
    odd.write_text('{"type": "other", "payload": {"id": "T-odd"}}\n', encoding="utf-8")
    # Beside one that reads: which of the two the tab shows is not known.
    root = _rollout(tmp_path, "root", "T-root")
    for unread in (bad, odd, tmp_path / "rollout-gone.jsonl"):
        fake_processes.add(1, "codex.exe", files=[root, str(unread)])
        assert discover_mod.held_threads(1, "codex") == []

    fake_processes.add(2, "codex.exe", fail={"append_files": PermissionError("denied")})
    assert discover_mod.held_threads(2, "codex") == []


# ── /relaunch names the thread ───────────────────────────────────────────


TID = "01a1414f-f035-76b1-a2e3-5ddb2b3db568"


@pytest.fixture
def relaunched(tmp_path, fake_processes):
    """What `/relaunch` would bring back a session as, and whether it would:
    a Codex holding the record of each thread named, or another `kind`."""
    def run(*threads, kind="codex", argv=("codex.exe", "resume", "--last",
                                          "--dangerously-bypass-approvals-and-sandbox")):
        fake_processes.add(10, "pwsh.exe")
        fake_processes.add(20, f"{kind}.exe", ppid=10, argv=argv,
                           files=[_rollout(tmp_path, t, t) for t in threads])
        said = []
        rc = relaunch_mod.relaunch(20, r"C:\repos\app", kind, dry_run=True, say=said.append)
        return rc, "\n".join(said).rpartition(" as: ")[2]
    return run


def test_a_codex_comes_back_to_the_thread_it_holds(monkeypatch, relaunched):
    monkeypatch.setenv("CODEX_SESSION_ID", TID)

    assert relaunched(TID) == (
        0, f"codex resume --no-daemon {TID} --dangerously-bypass-approvals-and-sandbox")


def test_an_id_its_process_does_not_hold_is_not_taken(monkeypatch, relaunched):
    """Inherited from some other Codex - a variable alone says nothing about
    whose it is. The restart resumes as the command does, as before."""
    monkeypatch.setenv("CODEX_SESSION_ID", "01a14150-1856-70a1-b9a9-59b8e88a5552")

    assert relaunched(TID) == (
        0, "codex resume --no-daemon --last --dangerously-bypass-approvals-and-sandbox")


def test_an_unconfirmed_id_with_nothing_to_resume_is_refused(monkeypatch, relaunched):
    """Started as plain `codex`: without the id, the restart would end this
    conversation and open an empty one."""
    monkeypatch.setenv("CODEX_SESSION_ID", TID)

    rc, said = relaunched(argv=["codex.exe", "--yolo"])

    assert rc == 1 and TID in said and "Nothing confirms" in said


@pytest.mark.parametrize("threads, rc", [([TID], 0), ([], 1), ([TID, "01a14150-1856"], 1)])
def test_a_codex_handed_no_id_is_asked_what_it_holds(monkeypatch, relaunched, threads, rc):
    """Started as plain `codex` with nothing handed down, it was ended and
    came back empty. The one record it holds open names its conversation;
    with none, or two, it is refused while it still runs."""
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)

    code, said = relaunched(*threads, argv=["codex.exe", "--yolo"])

    assert code == rc
    assert (said == f"codex resume --no-daemon {TID} --yolo") if rc == 0 else (
        "back empty" in said and "handed" not in said)


def test_claude_still_needs_its_own_pid_beside_the_id(monkeypatch, relaunched):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", TID)
    argv = ["claude.exe", "--continue"]

    monkeypatch.setenv("CLAUDE_PID", "999")
    assert relaunched(kind="claude", argv=argv) == (0, "claude --continue")
    monkeypatch.setenv("CLAUDE_PID", "20")
    assert relaunched(kind="claude", argv=argv) == (0, f"claude --resume {TID}")


# ── capture records the thread; the launch resumes it ────────────────────


def test_a_kind_that_holds_no_record_is_not_asked(monkeypatch):
    """Claude Code keeps no transcript open, so its handles say nothing."""
    monkeypatch.setattr(win32_mod, "append_files", lambda pid: pytest.fail("read handles"))

    assert discover_mod.held_threads(1, "claude") == []


@pytest.mark.parametrize("command,expected", [
    ("codex resume --last --dangerously-bypass-approvals-and-sandbox",
     f"codex resume {TID} --dangerously-bypass-approvals-and-sandbox"),
    # The program as written: a smoke fake's full path stays the fake.
    (r"C:\smoke\.fakes\codex.exe resume --last", rf"C:\smoke\.fakes\codex.exe resume {TID}"),
    ("codex -c 'model=\"x\"' 'fix it'", f"codex resume {TID} -c 'model=\"x\"'"),
    # Whatever chose a conversation goes, and a variadic option keeps every
    # value: the id sits where none can take it.
    ("codex resume --all old --no-daemon", f"codex resume {TID} --no-daemon"),
    ("codex -i a.png b.png", f"codex resume {TID} -i a.png b.png"),
    # A short option's value attached to it: it takes no other.
    ("codex resume -mgpt-5 --last", f"codex resume {TID} -mgpt-5"),
    ("codex -cmodel=x 'fix it'", f"codex resume {TID} -cmodel=x"),
    # Codex refuses this one with a conversation that exists.
    ("codex --worktree -m gpt", f"codex resume {TID} -m gpt"),
    ("", f"codex resume {TID} --dangerously-bypass-approvals-and-sandbox"),
])
def test_a_captured_thread_is_resumed_by_name(command, expected):
    assert agents_mod.resuming_exactly("codex", command, TID) == expected


def test_an_id_that_is_not_a_plain_id_is_not_spliced_in():
    command = "codex resume --last"
    assert agents_mod.resuming_exactly("codex", command, "x; Remove-Item -Recurse C:\\") == command
    assert agents_mod.resuming_exactly("codex", command, "") == command


def test_a_tab_with_a_thread_launches_into_it():
    """Two Codex tabs in one directory both came back as `--last`: the same
    conversation twice, and the other one out of reach."""
    launcher = deploy_mod.launcher_command(
        r"C:\repos\app", 0, 0, "codex",
        "codex resume --last --dangerously-bypass-approvals-and-sandbox", TID)

    assert f"codex resume --no-daemon {TID} --dangerously-bypass-approvals-and-sandbox" in launcher
    assert "--last" not in launcher


@pytest.mark.parametrize("held,expected", [
    ([TID], TID),
    # Two roots: a switch inside the TUI leaves no way to tell which is shown.
    ([TID, "01a14150-1856-70a1-b9a9-59b8e88a5552"], ""),
    # None: on the shared daemon, or before its first prompt.
    ([], ""),
])
def test_capture_records_the_thread_only_when_it_is_the_only_one(monkeypatch, held, expected):
    monkeypatch.setattr(discover_mod, "session_command", lambda pid: "codex resume --last")
    monkeypatch.setattr(discover_mod, "held_threads", lambda pid, kind: held)
    lo = capture_mod.build_layout(
        [{"titles": ["app"], "rect": [0, 0, 100, 100]}], MONITORS, {},
        sessions_at({r"C:\repos\app": 7}, "codex"), r"C:\repos", "t")

    assert [t.session_id for w in lo.windows for t in w.tabs] == [expected]
