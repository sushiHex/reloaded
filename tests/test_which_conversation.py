"""Two sessions of one kind in one directory, told apart by the conversation each
is in - when they are saved, and when a restore asks which of them is gone.

A Codex says so by the rollout it holds open (test_codex_own_server.py). A
Claude holds nothing open, but keeps a record of its own process that names
its conversation (discover._recorded_thread).
"""
from __future__ import annotations

import dataclasses
import json
import pathlib

import pytest

import reloaded.agents as agents_mod
import reloaded.capture as capture_mod
import reloaded.deploy as deploy_mod
import reloaded.discover as discover_mod
from conftest import MONITORS, make_layout, make_window
from reloaded.layout import Tab
from reloaded.parked import Record, owners
from reloaded.paths import norm

A = "aaaaaaaa-1111-4111-8111-111111111111"
B = "bbbbbbbb-2222-4222-8222-222222222222"
C = "cccccccc-3333-4333-8333-333333333333"
APP = r"C:\repos\app"


@pytest.fixture
def claude(monkeypatch, tmp_path, fake_processes):
    """`claude(pid, thread, ...)`: a Claude session running in APP, the record
    it keeps of itself, and its conversation's transcript.

    APP is no real directory: one under tmp_path names a folder of
    conversations whose path is over Windows' limit."""
    monkeypatch.setattr(deploy_mod.os.path, "isdir", lambda path: True)
    home = tmp_path / "home"
    (home / "sessions").mkdir(parents=True)
    kind = dataclasses.replace(agents_mod.CLAUDE, sessions_dir=str(home / "projects"),
                               process_records_dir=str(home / "sessions"))
    monkeypatch.setattr(agents_mod, "CLAUDE", kind)
    monkeypatch.setitem(agents_mod.AGENTS, "claude", kind)

    def start(pid, thread, *, argv=("claude", "--continue"), messages=True, **record):
        fake_processes.add(pid, "claude.exe", cwd=APP, argv=list(argv))
        if messages:
            folder = pathlib.Path(agents_mod.conversations_dir("claude", APP))
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{thread}.jsonl").touch()
        written = {"pid": pid, "sessionId": thread, "cwd": APP,
                   "procStart": str((pid + 11_644_473_600) * 10_000_000), **record}
        (home / "sessions" / f"{pid}.json").write_text(json.dumps(written), encoding="utf-8")

    start.home = home
    return start


# ── what a Claude's own record says ──────────────────────────────────────


def test_a_claude_s_record_names_its_conversation(claude):
    claude(20, A)

    assert discover_mod.held_threads(20, "claude") == [A]


@pytest.mark.parametrize("record", [
    # A crashed session's, whose pid this one was given.
    {"procStart": str((5 + 11_644_473_600) * 10_000_000)},
    # Nothing sent yet: `--resume` exits, for an id with no transcript.
    {"messages": False},
    # Not as measured.
    {"procStart": None}, {"procStart": "soon"}, {"procStart": 1e999}, {"procStart": 10 ** 400},
    {"sessionId": None}, {"sessionId": [A]},
])
def test_a_record_that_does_not_settle_it_says_nothing(claude, record):
    claude(20, A, **record)

    assert discover_mod.held_threads(20, "claude") == []


def test_a_conversation_held_in_another_directory_says_nothing(claude, fake_processes):
    """`--resume` looks for it where the tab is."""
    claude(20, A)
    fake_processes.procs[20].cwd_path = r"C:\repos\other"

    assert discover_mod.held_threads(20, "claude") == []


@pytest.mark.parametrize("written", [
    "", "{", "[]", "7", "\ufeff{}", pytest.param("[" * 100_000, id="nested")])
def test_a_record_that_is_no_record_says_nothing(claude, written):
    claude(20, A)
    (claude.home / "sessions" / "20.json").write_text(written, encoding="utf-8")

    assert discover_mod.held_threads(20, "claude") == []


# ── saved, and launched ──────────────────────────────────────────────────


def _capture(previous=None, **kw):
    return capture_mod.build_layout(
        [{"titles": ["app", "app"], "rect": [0, 0, 800, 600]}], MONITORS, {},
        [discover_mod.Session(pid, cwd, kind, float(pid), None)
         for cwd, found in discover_mod.census().found.items() for pid, kind in found],
        r"C:\repos", "t", previous=previous, **kw)


def _launched(lo):
    plan = deploy_mod.plan_deploy(lo, discover_mod.Census({}), MONITORS, {})
    return " ".join(arg for entry in plan for argv in (entry.argv, *entry.rest_argvs)
                    for arg in argv)


def test_two_claudes_in_one_directory_each_come_back_to_their_own(claude):
    """Both were saved as `claude --continue`: the latest conversation, twice."""
    claude(20, A)
    claude(21, B)

    lo = _capture()

    assert [t.session_id for t in lo.tabs()] == [A, B]
    argv = _launched(lo)
    assert 0 < argv.index(f"claude --resume {A}") < argv.index(f"claude --resume {B}")
    assert "--continue" not in argv


def test_a_claude_cleared_since_it_started_comes_back_to_what_it_shows(claude):
    """`/clear` starts another conversation, and the command line still names
    the one before."""
    claude(20, B, argv=("claude", "--resume", A))

    argv = _launched(_capture())

    assert f"claude --resume {B}" in argv
    assert A not in argv


def test_a_claude_alone_keeps_the_command_that_follows_the_latest(claude):
    """By name, Enter in its tab after a `/clear` went back to the
    conversation from before. And launched by name even once, the next
    capture read that name off it."""
    claude(20, A)

    lo = _capture()

    assert [(t.command, t.session_id) for t in lo.tabs()] == [("claude --continue", A)]
    argv = _launched(lo)
    assert "$rlInv='claude --continue'" in argv and A not in argv


def test_a_claude_beside_a_parked_one_comes_back_by_name(claude):
    """The latest conversation there may be the parked one's."""
    claude(20, A)

    [tab] = _capture(handed_off={(norm(APP), "claude")}).tabs()

    assert tab.command == f"claude --resume {A}"


def test_a_tab_whose_command_was_not_read_opens_the_conversation_seen():
    """Two of them beside each other would both open the latest."""
    assert f"$rlInv='claude --dangerously-skip-permissions --resume {A}'" in (
        deploy_mod.launcher_command(APP, 0, 0, "claude", "", A))


def test_a_command_that_could_not_be_read_is_not_made_up(claude, fake_processes):
    """The kind's default stood in for it, saved as if the session had been
    running that; Codex's turns off approvals and the sandbox."""
    for pid, thread in ((20, A), (21, B)):
        claude(pid, thread)
        fake_processes.procs[pid].fail["cmdline"] = PermissionError("denied")

    assert [(t.command, t.session_id) for t in _capture().tabs()] == [("", A), ("", B)]


# ── which of the saved ones is running ───────────────────────────────────


def _states(tabs):
    lo = make_layout([make_window([0, 0, 800, 600], tabs)])
    [states] = deploy_mod.tab_states(lo, discover_mod.census())
    return [state for state, _tab in states]


def _saved(*threads):
    return [Tab(cwd=APP, title="app", session_id=thread) for thread in threads]


@pytest.mark.parametrize("beside, command", [
    ([], "claude --continue"),
    # Saved while the other was parked, and that one unparked since.
    ([f"claude --resume {B}"], f"claude --resume {A}"),
])
def test_a_tab_follows_the_latest_only_where_no_other_is_saved(
        fake_processes, monkeypatch, beside, command):
    monkeypatch.setattr(deploy_mod.os.path, "isdir", lambda path: True)
    lo = make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=APP, title="app", command=c, session_id=thread)
        for c, thread in zip(["claude --continue", *beside], (A, B))])])

    [states] = deploy_mod.tab_states(lo, discover_mod.census())

    assert [state for state, _tab in states] == ["launch"] * len(states)
    assert states[0][1].command == command


@pytest.mark.parametrize("running, states", [
    ([A], ["running", "launch", "launch"]),
    # Counted in order, the first read as running: `up` opened a second
    # session on B and left A closed.
    ([B], ["launch", "running", "launch"]),
    ([C, A], ["running", "launch", "running"]),
    # Held by neither: how many are running is still known.
    (["dddddddd-4444"], ["running", "launch", "launch"]),
    ([A, B, C], ["running"] * 3),
    ([], ["launch"] * 3),
])
def test_the_saved_tab_whose_conversation_is_open_is_the_one_running(claude, running, states):
    for pid, thread in enumerate(running, 20):
        claude(pid, thread)

    assert _states(_saved(A, B, C)) == states


def test_one_session_answers_one_of_two_tabs_naming_its_conversation(claude):
    claude(20, B)

    assert _states(_saved(A, B, B)) == ["launch", "running", "launch"]


@pytest.mark.parametrize("second, states", [
    # Saved before conversations were. Launched, it would open B again.
    (f"claude --resume {B}", ["launch", "running"]),
    # A fork of B is not B: these are counted.
    (f"claude --resume {B} --fork-session", ["running", "launch"]),
])
def test_a_tab_saved_without_one_is_matched_by_what_it_would_open(claude, second, states):
    claude(20, B)

    assert _states([Tab(cwd=APP, command="claude --continue"),
                    Tab(cwd=APP, command=second)]) == states


# ── a parked tab beside another conversation ─────────────────────────────


@pytest.mark.parametrize("live, saved, kept", [
    # Another conversation: the parked tab is not in the capture, and dropped
    # here it could never be reopened.
    (dict(session_id=B), dict(parked=True), True),
    # Parked and closed before a capture saw it parked.
    (dict(session_id=B), dict(session_id=A), True),
    # The parked one itself, resumed by hand.
    (dict(session_id=A), dict(parked=True), False),
    # A session that does not say may be it, whatever it was started with.
    (dict(), dict(parked=True), False),
    (dict(command=f"codex resume {B}"), dict(parked=True), False),
    # And nothing says this saved tab was the parked one.
    (dict(session_id=B), dict(), False),
])
def test_a_parked_tab_is_kept_beside_a_session_known_to_be_another(live, saved, kept):
    record = Record(APP, "codex", f"codex resume {A}", 7, 7.0)
    previous = make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=APP, title="parked", agent="codex", **saved)])])
    fresh = make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=APP, title="live", agent="codex", **live)])])

    out = capture_mod.carry_parked(fresh, previous, {record.key: record})

    assert sorted(t.title for t in out.tabs()) == (["live", "parked"] if kept else ["live"])


def test_a_record_is_of_the_tab_in_its_conversation_whatever_was_saved_parked(monkeypatch):
    """A was parked at the last capture. Since then it was taken back, and B
    parked. Going by the flag, A opened waiting with B's record and B started,
    in the conversation just handed off."""
    monkeypatch.setattr(deploy_mod.os.path, "isdir", lambda path: True)
    record = Record(APP, "codex", f"codex resume {B}", 0, 0.0)
    monkeypatch.setattr(deploy_mod.parked_mod, "load_all", lambda: [record])
    lo = make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=APP, title="a", agent="codex", command=f"codex resume {A}", parked=True),
        Tab(cwd=APP, title="b", agent="codex", session_id=B)])])

    [states] = deploy_mod.tab_states(lo, discover_mod.Census({}))
    carried = capture_mod.carry_parked(make_layout([]), lo, {record.key: record})

    assert [(state, tab.title) for state, tab in states] == [("launch", "a"), ("reopen", "b")]
    assert [t.title for t in carried.tabs()] == ["b"]


def test_the_parked_one_of_two_tabs_naming_a_conversation_has_its_record():
    """The other was started in it, and moved on to one that cannot be read."""
    named = f"claude --resume {A}"
    lo = make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=APP, title="moved on", command=named),
        Tab(cwd=APP, title="parked", command=named, parked=True)])])
    record = Record(APP, "claude", named, 0, 0.0)

    assert owners(lo, {record.key: record})[record.key].title == "parked"
