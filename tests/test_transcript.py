from __future__ import annotations

import json
import os
import pathlib
import time
import types

import pytest

import reloaded.transcript as transcript_mod
from reloaded.deploy import transcripts_to_repair
from reloaded.discover import TranscriptInfo
from reloaded.layout import Tab
from reloaded.paths import norm
from reloaded.transcript import (
    human_size,
    prune_torn_backups,
    repair_torn_tail,
)


def _write(path, lines, trailing_newline=True):
    data = "".join(json.dumps(o) + "\n" for o in lines)
    if not trailing_newline:
        data = data.rstrip("\n")
    path.write_text(data, encoding="utf-8")


def test_human_size_formats_megabytes_and_gigabytes():
    assert human_size(1024 * 1024) == "1 MB"
    assert human_size(483 * 1024 * 1024) == "483 MB"
    assert human_size(2 * 1024 * 1024 * 1024) == "2.0 GB"


@pytest.mark.parametrize("trailing_newline", [True, False])
def test_an_intact_transcript_is_left_alone(tmp_path, trailing_newline):
    """A last line without its newline is whole all the same."""
    p = tmp_path / "s.jsonl"
    _write(p, [{"a": 1}, {"b": 2}], trailing_newline=trailing_newline)
    before = p.read_bytes()

    assert repair_torn_tail(p) is False
    assert p.read_bytes() == before
    assert [q.name for q in tmp_path.iterdir()] == ["s.jsonl"]


def test_repair_moves_the_partial_line_beside_the_transcript(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(p, [{"a": 1}, {"b": 2}])
    with open(p, "a", encoding="utf-8") as fh:
        fh.write('{"c":')
    assert repair_torn_tail(p) is True

    lines = [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert [json.loads(l) for l in lines] == [{"a": 1}, {"b": 2}]
    assert pathlib.Path(f"{p}.torn").read_text(encoding="utf-8") == '{"c":'
    assert repair_torn_tail(p) is False  # nothing torn is left


def test_repair_handles_an_empty_file(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text("", encoding="utf-8")
    assert repair_torn_tail(p) is False


def _age(path, days_old: float) -> None:
    old = time.time() - days_old * 86400
    os.utime(path, (old, old))


def test_prune_removes_torn_files_older_than_the_cutoff(tmp_path):
    old = tmp_path / "sess1.jsonl.torn"
    old.write_bytes(b"partial")
    _age(old, 45)
    removed = prune_torn_backups(tmp_path, max_age_days=30)
    assert removed == [str(old)]
    assert not old.exists()


def test_prune_leaves_recent_torn_files_alone(tmp_path):
    recent = tmp_path / "sess2.jsonl.torn"
    recent.write_bytes(b"partial")
    _age(recent, 5)
    removed = prune_torn_backups(tmp_path, max_age_days=30)
    assert removed == []
    assert recent.exists()


def test_prune_only_touches_torn_files_not_transcripts(tmp_path):
    transcript = tmp_path / "sess3.jsonl"
    transcript.write_text('{"a": 1}\n', encoding="utf-8")
    _age(transcript, 400)  # ancient, but not a .torn file
    prune_torn_backups(tmp_path, max_age_days=30)
    assert transcript.exists()


def test_prune_looks_in_each_project_folder(tmp_path):
    sub = tmp_path / "C--Users-k-repos-editor-app"
    sub.mkdir()
    old = sub / "sess4.jsonl.torn"
    old.write_bytes(b"partial")
    _age(old, 45)
    removed = prune_torn_backups(tmp_path, max_age_days=30)
    assert removed == [str(old)]


def test_prune_does_not_walk_below_the_project_folders(tmp_path):
    """Repair only touches a project's own transcripts, so nothing it leaves is
    deeper; walking a session's subagent and tool-result folders cost 0.9s of
    every capture to find none. If repair ever reaches deeper, so must this."""
    deep = tmp_path / "C--Users-k-repos-editor-app" / "sess5" / "subagents"
    deep.mkdir(parents=True)
    old = deep / "agent.jsonl.torn"
    old.write_bytes(b"partial")
    _age(old, 45)
    assert prune_torn_backups(tmp_path, max_age_days=30) == []
    assert old.exists()


def test_prune_handles_a_missing_root_without_crashing(tmp_path):
    assert prune_torn_backups(tmp_path / "does-not-exist") == []


def test_repair_computes_the_offset_exactly_once(tmp_path, monkeypatch):
    """Regression guard: repair_torn_tail must not recompute the offset.

    An earlier version called last_line_offset once to decide and again
    separately before truncating. If the file changed size between the
    two calls, the offset used to decide "torn" and the offset used to
    truncate could disagree, letting the truncate discard more than the
    torn-ness check ever looked at. Pinning the call count keeps that fix in
    place even if this module is edited again.
    """
    p = tmp_path / "s.jsonl"
    _write(p, [{"a": 1}])
    with open(p, "a", encoding="utf-8") as fh:
        fh.write('{"c":')

    calls = []
    real = transcript_mod.last_line_offset

    def counting(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(transcript_mod, "last_line_offset", counting)
    assert repair_torn_tail(p) is True
    assert len(calls) == 1, f"expected exactly one offset computation, got {len(calls)}"


# ── Claude Code's transcripts, and nothing else's ────────────────────────


@pytest.mark.parametrize("kind, guarded", [
    ("claude", True), ("  CLAUDE ", True),
    # Absent means Claude Code, as in a layout.
    ("", True), (None, True),
    # The repair ends in a truncation, and nothing here has been verified
    # against a rollout file.
    ("codex", False), ("gemini", False),
])
def test_only_claude_has_a_torn_tail_guard(kind, guarded):
    assert transcript_mod.guards_for(kind) is guarded


@pytest.mark.parametrize("agent, repaired", [
    ("claude", [r"C:\t\a.jsonl"]),
    # The repo has a Claude transcript from before it ran Codex. Repairing it
    # on this tab's behalf truncates a file the session will never read.
    ("codex", []),
])
def test_a_tab_has_its_own_agents_transcript_repaired(agent, repaired):
    cwd = r"C:\repos\app"
    entry = types.SimpleNamespace(tabs=[Tab(cwd=cwd, title="app", agent=agent)])
    index = {norm(cwd): TranscriptInfo(cwd=cwd, title="app", path=r"C:\t\a.jsonl",
                                       mtime=0.0, size=1)}

    assert transcripts_to_repair([entry], index) == repaired
