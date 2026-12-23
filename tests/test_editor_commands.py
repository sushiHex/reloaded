"""What each editor command does with good and bad arguments.

Written against the if-chain before it became a table of handlers, so the
table had to keep every message and every refusal it replaced.
"""
from __future__ import annotations

import copy

import pytest

import reloaded.editor as editor_mod
from conftest import drive_editor, make_layout, make_window, one_window_layout
from reloaded.layout import Tab


def _two_windows():
    return make_layout([
        make_window([0, 0, 800, 600], [Tab(cwd=r"C:\repos\a", title="a"),
                                       Tab(cwd=r"C:\repos\b", title="b")]),
        make_window([800, 0, 640, 480], [Tab(cwd=r"C:\repos\c", title="c")]),
    ])


def _titles(lo):
    return [[t.title for t in w.tabs] for w in lo.windows]


@pytest.fixture
def run(monkeypatch, tmp_path, capsys):
    """Type `commands` into the editor over two windows, then quit without
    saving. Returns (layout, everything printed after the first listing)."""
    monkeypatch.setattr(editor_mod, "_live_agent", lambda cwd: ("claude", ""))
    monkeypatch.setattr(editor_mod.os.path, "isdir", lambda p: True)

    def go(*commands, ending=("q", "y")):
        lo = _two_windows()
        rc = drive_editor(monkeypatch, lo, tmp_path / "x.json", commands,
                          ending=ending,
                          save=lambda *a: pytest.fail("nothing here saves"))
        return lo, capsys.readouterr().out, rc

    return go


@pytest.mark.parametrize("line", [
    "d", "d 1.1 extra", "m 1.1", "m 1.1 2 3", "o 1.1", "a 1", "a 1 x y", "zz", "zz 1",
])
def test_a_wrong_argument_count_is_unrecognized(run, line):
    lo, out, _rc = run(line, ending=("q",))

    assert "unrecognized command" in out
    assert _titles(lo) == [["a", "b"], ["c"]]


@pytest.mark.parametrize("line, said", [
    ("d 9.1", "no such tab"),
    ("d 1.9", "no such tab"),
    ("d 0.1", "no such tab"),
    ("d 1.0", "no such tab"),
    ("d x", "no such tab"),
    ("d 1.1.1", "no such tab"),
    ("m 1.1 x", "destination window must be a number"),
    ("m 9.1 1", "no such tab or window"),
    ("m 1.1 9", "no such tab or window"),
    ("m 1.1 0", "no such tab or window"),
    ("m x 1", "no such tab or window"),
    ("o 1.1 x", "position must be a number"),
    ("o 9.1 1", "no such tab"),
    ("a x thing", "window must be a number"),
    ("a 9 thing", "no such window"),
    ("a 0 thing", "no such window"),
])
def test_a_bad_reference_changes_nothing(run, line, said):
    lo, out, _rc = run(line, ending=("q",))

    assert said in out
    assert _titles(lo) == [["a", "b"], ["c"]]


def test_a_number_is_checked_before_the_reference(run):
    """`m 9.9 x` complains about the number, not the tab."""
    _lo, out, _rc = run("m 9.9 x", ending=("q",))

    assert "destination window must be a number" in out
    assert "no such tab" not in out


def test_deleting_a_windows_last_tab_drops_the_window(run):
    lo, out, _rc = run("d 2.1")

    assert _titles(lo) == [["a", "b"]]
    assert "removed c" in out


def test_moving_a_windows_last_tab_drops_the_window(run):
    lo, out, _rc = run("m 2.1 1")

    assert _titles(lo) == [["a", "b", "c"]]
    assert "moved c" in out


@pytest.mark.parametrize("line, order", [
    ("o 1.2 1", ["b", "a"]),
    ("o 1.1 99", ["b", "a"]),
    ("o 1.2 0", ["b", "a"]),
    ("o 1.1 1", ["a", "b"]),
])
def test_a_position_is_clamped_into_the_window(run, line, order):
    lo, out, _rc = run(line)

    assert _titles(lo)[0] == order
    assert "reordered" in out


def test_commands_are_case_insensitive(run):
    lo, _out, _rc = run("D 1.1")

    assert _titles(lo) == [["b"], ["c"]]


def test_a_new_window_copies_the_last_ones_geometry(run):
    lo, _out, _rc = run("n")

    assert len(lo.windows) == 3
    assert lo.windows[2].rect == lo.windows[1].rect
    assert lo.windows[2].tabs == []


def test_a_new_window_in_an_empty_layout_has_a_default_place(monkeypatch, tmp_path):
    lo = make_layout([])
    drive_editor(monkeypatch, lo, tmp_path / "x.json", ["n"],
                 save=lambda *a: None, ending=("s",))

    assert lo.windows[0].rect == [100, 100, 1168, 624]


def test_quitting_with_changes_asks_and_no_keeps_editing(monkeypatch, tmp_path):
    """`n` to discarding keeps the editor open: the command after it still
    runs, and the next `q` asks again."""
    monkeypatch.setattr(editor_mod, "_live_agent", lambda cwd: ("claude", ""))
    prompts = []
    lo = _two_windows()

    rc = drive_editor(monkeypatch, lo, tmp_path / "x.json", ["d 1.1", "q", "n", "d 1.1"],
                      prompts=prompts, save=lambda *a: pytest.fail("saved"))

    assert rc == 1
    assert _titles(lo) == [["c"]]
    assert sum("discard" in p for p in prompts) == 2


def test_quitting_unchanged_does_not_ask(monkeypatch, tmp_path):
    prompts = []
    rc = drive_editor(monkeypatch, one_window_layout("a"), tmp_path / "x.json", [],
                      ending=("q",), prompts=prompts)

    assert rc == 1
    assert not any("discard" in p for p in prompts)


def test_save_ignores_extra_words_and_saves(monkeypatch, tmp_path):
    saved = []
    lo = one_window_layout("a")
    before = copy.deepcopy(lo)

    rc = drive_editor(monkeypatch, lo, tmp_path / "x.json", ["s now"], ending=(),
                      save=lambda layout, path: saved.append((layout, path)))

    assert rc == 0
    assert saved == [(before, tmp_path / "x.json")]


def test_an_empty_line_does_nothing(run):
    lo, out, _rc = run("", "   ", ending=("q",))

    assert "unrecognized" not in out
    assert _titles(lo) == [["a", "b"], ["c"]]


def test_end_of_input_quits(monkeypatch, tmp_path):
    def eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)

    assert editor_mod.run(one_window_layout("a"), tmp_path / "x.json", r"C:\repos",
                          lambda *a: pytest.fail("saved")) == 1
