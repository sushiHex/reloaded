"""What `up` does with each saved tab, and that `status` says the same.

Both read deploy.tab_states. When each had its own copy of the rules they
disagreed wherever a tab was parked: `status` called every tab of its directory
and kind parked, and counted one whose directory was gone. So both commands are
run here, over one layout, with real directories, records and discovery.
"""
from __future__ import annotations

import json
import re

import pytest

import reloaded.__main__ as main_mod
import reloaded.deploy as deploy_mod
import reloaded.discover as discover_mod
import reloaded.readiness as readiness_mod
import reloaded.win32 as win32_mod
from conftest import cli_args, make_layout, make_window, MONITORS
from reloaded.layout import Tab, save
from reloaded.paths import layout_path, parked_record

# How `up --dry-run` shows a tab in each state it can be in.
LAUNCHED = r"^    \+ *\d+s  {}  \[.*\]$"
REOPENED = r"^    \+ *\d+s  {}  \[.*\]  \(parked: opens waiting\)$"
SKIPPED = r"^      --   {}  \(already running\)$"
MISSING = r"^      --   {}  \[warn\] directory not found: "

# (title, directory, kind, saved parked, status's state, how `up` shows it)
SAVED = [
    ("live", "app", "codex", False, "running", SKIPPED),
    # A directory's other kind, and a second tab alike, are not answered by it.
    ("its claude", "app", "claude", False, "launch", LAUNCHED),
    ("its twin", "app", "codex", False, "launch", LAUNCHED),
    # Two alike, each with a session of its own.
    ("one of two", "both", "claude", False, "running", SKIPPED),
    ("two of two", "both", "claude", False, "running", SKIPPED),
    ("gone", "gone", "claude", False, "missing", MISSING),
    # Running is asked first: a live session is not one `up` skips as missing.
    ("live in gone", "gone", "codex", False, "running", SKIPPED),
    # One record is one tab: the one saved parked, else the first.
    ("sibling of open", "open", "codex", False, "launch", LAUNCHED),
    ("open", "open", "codex", True, "parked", SKIPPED),
    ("closed", "closed", "codex", False, "parked", REOPENED),
    ("sibling of closed", "closed", "codex", False, "running", SKIPPED),
    ("closed and gone", "closed-gone", "codex", True, "missing", MISSING),
    # Taken back since the capture: the record decides, not the layout.
    ("taken back", "back", "codex", True, "launch", LAUNCHED),
]


@pytest.fixture
def machine(tmp_path, monkeypatch, fake_processes):
    for name in ("app", "both", "open", "closed", "back"):
        (tmp_path / name).mkdir()
    for pid, name in enumerate(("app", "gone", "closed"), 20):
        fake_processes.add(pid, "codex.exe", cwd=str(tmp_path / name),
                           argv=["codex", "--no-daemon"])
    for pid in (30, 31):
        fake_processes.add(pid, "claude.exe", cwd=str(tmp_path / "both"))
    fake_processes.add(10, "pwsh.exe")  # the shell "open" waits in
    for name, shell in (("open", 10), ("closed", 11), ("closed-gone", 12)):
        cwd = str(tmp_path / name)
        parked_record(cwd, "codex").write_text(json.dumps({
            "cwd": cwd, "agent": "codex", "command": "codex resume --last",
            "shell_pid": shell, "shell_created": shell * 1000}), encoding="utf-8")
    monkeypatch.setattr(win32_mod, "list_monitors", lambda: MONITORS)
    monkeypatch.setattr(readiness_mod, "check_wt_version", lambda: (True, "ok"))
    save(make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=str(tmp_path / where), title=title, agent=kind, parked=parked)
        for title, where, kind, parked, _state, _shown in SAVED])]), layout_path("default"))
    return tmp_path


def test_status_and_up_agree_on_every_tab(machine, capsys):
    assert main_mod.cmd_status(cli_args(json=True)) == 0
    doc = json.loads(capsys.readouterr().out)
    assert main_mod.cmd_up(cli_args(dry_run=True)) == 0
    up = capsys.readouterr().out

    assert [(t["title"], t["state"]) for t in doc["tabs"]] == [
        (title, state) for title, *_x, state, _shown in SAVED]
    assert [title for title, *_x, shown in SAVED
            if not re.search(shown.format(re.escape(title)), up, re.M)] == []
    # Each in one list only: launched, skipped or missing.
    assert len(re.findall(r"^ +(?:\+ *\d+s|--) +", up, re.M)) == len(SAVED)
    assert doc["would_launch"] == [state for *_x, state, _s in SAVED].count("launch")
    # Every live session answered for a tab; none is left over as unsaved.
    assert doc["not_in_layout"] == []
    assert doc["parked"] == [
        {"path": str(machine / name), "agent": "codex", "open": name == "open"}
        for name in sorted(("open", "closed", "closed-gone"),
                           key=lambda n: parked_record(str(machine / n), "codex").name)]


def test_up_leaves_every_transcript_as_it_is(machine, monkeypatch, capsys):
    """Two sessions run in `both` and `up` opens a third there. One of the two
    is halfway through writing a record: cut off as damage, it was lost, and
    the rest of it landed on the end of the line before."""
    folder = machine / "projects" / "both"
    folder.mkdir(parents=True)
    whole = json.dumps({"type": "user", "cwd": str(machine / "both")}) + "\n"
    transcripts = {folder / "writing.jsonl": whole + '{"type": "assis',
                   folder / "crashed.jsonl": whole + "\0" * 300}
    for path, text in transcripts.items():
        path.write_text(text, encoding="utf-8", newline="")
    monkeypatch.setattr(discover_mod, "default_projects_dir", lambda: machine / "projects")
    launched = []
    monkeypatch.setattr(deploy_mod, "execute", lambda plan: launched.extend(plan) or [])
    save(make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=str(machine / "both"), title=t) for t in ("one", "two", "three")])]),
         layout_path("default"))

    main_mod.cmd_up(cli_args())

    assert [t.title for e in launched for t in e.tabs] == ["three"]
    assert sorted(folder.iterdir()) == sorted(transcripts)
    assert {p: p.read_text(encoding="utf-8") for p in transcripts} == transcripts


def test_up_with_every_session_running_opens_nothing(machine, capsys):
    """The blast door fails this if `wt` is started."""
    save(make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=str(machine / "both"), title=t) for t in ("one", "two")])]), layout_path("default"))

    assert main_mod.cmd_up(cli_args()) == 0

    assert capsys.readouterr().out == "All 2 session(s) already running — nothing to do.\n"
