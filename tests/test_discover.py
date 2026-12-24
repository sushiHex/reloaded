from __future__ import annotations

import json
import os
import time
import types

import pytest

import reloaded.discover as discover_mod
from reloaded.discover import (
    TranscriptInfo,
    read_transcript_info,
    strip_glyph,
    title_to_cwd,
    transcript_index,
)
from reloaded.paths import norm


def _write_jsonl(path, records):
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


@pytest.mark.parametrize("title, cleaned", [
    # One frame per range in _SPINNER_RANGES. Add one when you add a range: an
    # explicit list covered only two families, so when Claude Code moved to
    # circled halves a busy tab kept its glyph, stopped matching its repo, and
    # `capture` dropped it.
    *[(f"{frame} sample-repo", "sample-repo") for frame in "✳⠐⠂⠁◐◑◒◓"],
    # Not a frame anything ships today. Ranges, not literal codepoints.
    ("\u25f4 sample-repo", "sample-repo"),
    # A variation selector after the spinner is no symbol itself. Left behind,
    # it matched no path at all.
    ("\u2733\ufe0f sample-repo", "sample-repo"),
    ("⠐ Resume editor-app project", "Resume editor-app project"),
    # Anything else is the user's. Cleaned to "build", a tab of their own
    # resolved to a live repo of that name, and `down` typed /exit into it.
    *[(title, title) for title in (
        "▶ build", "■ stop", "→ deploy", "\u2699\ufe0f my-repo", "\U0001f44d\U0001f3fb repo",
        "-dash-lead", "_underscore", "2fa-service")],
    # The idle and busy forms of one tab clean to the same key, when its title
    # is itself a symbol too.
    ("\U0001f680", "\U0001f680"),
    ("✳ \U0001f680", "\U0001f680"),
    # A bare spinner is no title. Counted as one, it never lets `down` close
    # the window.
    *[(bare, "") for bare in ("✳", "⠐ ", "", "   ")],
])
def test_only_a_spinner_is_stripped_from_a_title(title, cleaned):
    assert strip_glyph(title) == cleaned


def test_read_transcript_info_ignores_non_string_fields(tmp_path):
    """A transcript record is untrusted input.

    cwd reaches os.path via paths.norm and customTitle reaches strip_glyph;
    both raise on a non-string. One record with a numeric title would take
    down capture and every reconcile run until that transcript rotated away.
    """
    for junk in (123, True, ["a"], {"a": 1}, None):
        p = tmp_path / f"t{abs(hash(repr(junk)))}.jsonl"
        _write_jsonl(p, [{"cwd": str(tmp_path)}, {"customTitle": junk}])
        info = read_transcript_info(str(p), need_title=True)
        assert info is not None, f"{junk!r} lost the whole record"
        assert info.title == "", f"{junk!r} leaked into title"
        assert title_to_cwd({"k": info}) == {}

    # A non-string cwd is not usable at all, so the record is skipped.
    p = tmp_path / "badcwd.jsonl"
    _write_jsonl(p, [{"cwd": 42}, {"customTitle": "fine"}])
    assert read_transcript_info(str(p), need_title=True) is None


def test_title_to_cwd_keys_stay_injective_on_decorated_titles():
    """Two decorated titles must not collapse onto one key.

    Keying this map on the stripped title makes "✳ api" and "🔧 api" the same
    key; the loser's cwd is discarded, so a live repo vanishes from the layout
    and a tab can be bound to another session's pid.
    """
    index = {
        "a": TranscriptInfo(
            cwd="C:\\repos\\api", title="✳ api", path="p1", mtime=1.0, size=1
        ),
        "b": TranscriptInfo(
            cwd="C:\\repos\\tools", title="🔧 api", path="p2", mtime=2.0, size=1
        ),
    }
    mapping = title_to_cwd(index)
    assert len(mapping) == 2, f"decorated titles collided: {mapping}"
    assert set(mapping.values()) == {"C:\\repos\\api", "C:\\repos\\tools"}


def test_read_transcript_info_takes_the_last_custom_title(tmp_path):
    # A session renamed mid-flight must report its current name.
    p = tmp_path / "s.jsonl"
    _write_jsonl(
        p,
        [
            {"cwd": r"C:\Users\k\repos\editor-app"},
            {"customTitle": "old name"},
            {"customTitle": "Resume editor-app project from previous session"},
        ],
    )
    info = read_transcript_info(p)
    assert info.title == "Resume editor-app project from previous session"


def test_read_transcript_info_without_custom_title_returns_empty_title(tmp_path):
    p = tmp_path / "s.jsonl"
    _write_jsonl(p, [{"cwd": r"C:\Users\k\repos\sample-mcp"}])
    info = read_transcript_info(p)
    assert info.cwd == r"C:\Users\k\repos\sample-mcp"
    assert info.title == ""


def test_read_transcript_info_survives_a_torn_final_line(tmp_path):
    p = tmp_path / "s.jsonl"
    _write_jsonl(p, [{"cwd": r"C:\Users\k\repos\editor-app"}, {"customTitle": "editor-app"}])
    with open(p, "a", encoding="utf-8") as fh:
        fh.write('{"type":"user","cwd":"C:\\\\Users')  # truncated, no newline
    info = read_transcript_info(p)
    assert info is not None
    assert info.title == "editor-app"


def test_need_title_false_skips_the_title_but_keeps_cwd_and_size(tmp_path):
    """The performance branch: size-only callers must still get cwd and size."""
    p = tmp_path / "s.jsonl"
    _write_jsonl(p, [{"cwd": r"C:\Users\k\repos\editor-app"}, {"customTitle": "editor-app"}])

    full = read_transcript_info(p)
    slim = read_transcript_info(p, need_title=False)

    assert full.title == "editor-app"
    assert slim.title == "", "title must be skipped, not read"
    assert slim.cwd == full.cwd
    assert slim.size == full.size


def test_a_long_transcript_is_read_at_its_two_ends_only(tmp_path):
    """They reach hundreds of MB. cwd is mandatory, so where the head lacks it
    the tail is read for it, title wanted or not."""
    p = tmp_path / "s.jsonl"
    line = {"type": "user", "text": "x" * 1000}
    _write_jsonl(p, [*[line] * (discover_mod._HEAD_BYTES // 1000 + 1),
                     {"cwd": r"C:\in-the-middle"},
                     *[line] * (discover_mod._TAIL_BYTES // 1000 + 1),
                     {"cwd": r"C:\Users\k\repos\editor-app"},
                     {"customTitle": "editor-app"}])

    assert read_transcript_info(p).title == "editor-app"
    for need_title in (True, False):
        info = read_transcript_info(p, need_title=need_title)
        assert info.cwd == r"C:\Users\k\repos\editor-app"


def test_transcript_index_propagates_need_title(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    _write_jsonl(d / "a.jsonl", [{"cwd": r"C:\p"}, {"customTitle": "titled"}])
    assert transcript_index(tmp_path)[norm(r"C:\p")].title == "titled"
    assert transcript_index(tmp_path, need_title=False)[norm(r"C:\p")].title == ""


def test_transcript_index_reads_claude_codes_own_directory_unless_told(tmp_path, monkeypatch):
    monkeypatch.setattr(discover_mod, "default_projects_dir", lambda: tmp_path)
    (tmp_path / "C--p").mkdir()
    _write_jsonl(tmp_path / "C--p" / "s.jsonl", [{"cwd": r"C:\p"}])

    assert list(transcript_index()) == [norm(r"C:\p")]


def test_transcript_index_passes_over_a_project_with_nothing_to_index(tmp_path):
    for name in ("a-no-transcript", "b-no-cwd", "c"):
        (tmp_path / name).mkdir()
    _write_jsonl(tmp_path / "b-no-cwd" / "s.jsonl", [{"type": "meta"}])
    _write_jsonl(tmp_path / "c" / "s.jsonl", [{"cwd": r"C:\p"}])

    assert list(transcript_index(tmp_path)) == [norm(r"C:\p")]


def test_transcript_index_picks_the_newest_transcript_per_project(tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    _write_jsonl(d / "old.jsonl", [{"cwd": r"C:\p"}, {"customTitle": "stale"}])
    time.sleep(0.01)
    _write_jsonl(d / "new.jsonl", [{"cwd": r"C:\p"}, {"customTitle": "current"}])
    idx = transcript_index(tmp_path)
    assert idx[norm(r"C:\p")].title == "current"


def test_transcript_index_uses_cwd_from_json_not_the_directory_name(tmp_path):
    # The directory encoding replaces both "\" and ":" with "-", which is lossy
    # for any path containing a dash. The JSON cwd is authoritative.
    d = tmp_path / "C--Users-k-repos-widget-cli"
    d.mkdir()
    _write_jsonl(
        d / "a.jsonl",
        [{"cwd": r"C:\Users\k\repos\widget-cli"}, {"customTitle": "widget-cli"}],
    )
    idx = transcript_index(tmp_path)
    assert idx[norm(r"C:\Users\k\repos\widget-cli")].cwd == r"C:\Users\k\repos\widget-cli"


class _FakeEntry:
    """Duck-types the subset of os.DirEntry that transcript_index touches."""

    def __init__(self, name, path, is_dir=False, is_file=False, mtime=0.0, raise_on_stat=False):
        self.name = name
        self.path = path
        self._is_dir = is_dir
        self._is_file = is_file
        self._mtime = mtime
        self._raise = raise_on_stat

    def is_dir(self):
        return self._is_dir

    def is_file(self):
        return self._is_file

    def stat(self):
        if self._raise:
            raise OSError("file vanished between listing and stat")
        return types.SimpleNamespace(st_mtime=self._mtime, st_size=123)


class _FakeScandir:
    def __init__(self, entries):
        self._entries = entries

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, *exc):
        return False


def test_transcript_index_survives_a_file_vanishing_between_listing_and_stat(tmp_path, monkeypatch):
    """A file deleted between scandir() and .stat() must not crash the whole index.

    Claude Code actively rotates transcripts in these directories, and this
    function runs unattended on a 5-minute scheduler — an unhandled OSError
    here would silently kill the reconcile task.
    """
    proj_a = _FakeEntry("proj_a", str(tmp_path / "proj_a"), is_dir=True)
    proj_b = _FakeEntry("proj_b", str(tmp_path / "proj_b"), is_dir=True)
    vanished = _FakeEntry("gone.jsonl", "gone.jsonl", is_file=True, raise_on_stat=True)

    (tmp_path / "proj_b").mkdir()
    _write_jsonl(tmp_path / "proj_b" / "ok.jsonl", [{"cwd": r"C:\ok"}, {"customTitle": "ok"}])

    real_scandir = os.scandir

    def fake_scandir(path):
        path = str(path)
        if path == str(tmp_path):
            return _FakeScandir([proj_a, proj_b])
        if path == proj_a.path:
            return _FakeScandir([vanished])  # this project's only file vanishes
        if path == proj_b.path:
            return real_scandir(path)  # real directory, unaffected
        raise AssertionError(f"unexpected scandir({path!r})")

    monkeypatch.setattr(os, "scandir", fake_scandir)
    idx = transcript_index(tmp_path)

    assert norm(r"C:\ok") in idx, "the unaffected project must still be indexed"
    assert len(idx) == 1, "the vanished-file project must be skipped, not crash the scan"


def test_title_to_cwd_skips_entries_without_a_title(tmp_path):
    d1 = tmp_path / "a"
    d1.mkdir()
    _write_jsonl(d1 / "a.jsonl", [{"cwd": r"C:\a"}, {"customTitle": "alpha"}])
    d2 = tmp_path / "b"
    d2.mkdir()
    _write_jsonl(d2 / "b.jsonl", [{"cwd": r"C:\b"}])
    mapping = title_to_cwd(transcript_index(tmp_path))
    assert mapping["alpha"] == r"C:\a"
    assert "" not in mapping
