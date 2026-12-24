"""tools/smoke.py, where it can be checked without a desktop.

The kit drives a real desktop and is never run by the suite. What is tested
here is what it decides before typing, and what it types through: a fake
uiautomation records the keys, so nothing reaches a real window.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import json
import pathlib
import sys
import types

import pytest

import reloaded.agents as agents_mod
import reloaded.layout as layout_mod
import reloaded.tabs as tabs_mod
import reloaded.win32 as win32_mod
from conftest import make_layout, make_window, SelectableTab

_PATH = pathlib.Path(__file__).resolve().parents[1] / "tools" / "smoke.py"
_spec = importlib.util.spec_from_file_location("smoke", _PATH)
smoke = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(smoke)


# ── the fake agent's quit keys come from agents.AGENTS ───────────────────


def _rules():
    return {line.split("\t")[0]: line.split("\t")[1:]
            for line in smoke.quit_keys().splitlines()}


def test_every_kind_has_its_quit_keys_written_out():
    assert set(_rules()) == set(agents_mod.AGENTS)


def test_the_quit_keys_are_the_keystrokes_teardown_types():
    assert _rules() == {
        "claude": ["/", "e", "x", "i", "t", "Enter"],
        "codex": ["Ctrl+C", "Ctrl+C"],
    }


def test_a_changed_quit_key_reaches_the_fake(monkeypatch):
    """The point of writing them out: the fake quits on what agents.py says,
    so a change to it cannot pass the smoke run while real agents fail."""
    monkeypatch.setitem(agents_mod.AGENTS, "claude", dataclasses.replace(
        agents_mod.CLAUDE, quit_keys=("/quit", "{Enter}")))

    assert _rules()["claude"] == ["/", "q", "u", "i", "t", "Enter"]


@pytest.mark.parametrize("key", ["{Esc}", "{Ctrl}", "{Ctrl}cc", "{Ctrl}1", "a\tb"])
def test_a_key_the_fake_cannot_read_is_refused(key):
    with pytest.raises(ValueError):
        smoke._strokes(key)


# ── teardown deletes what the run made ───────────────────────────────────


@pytest.fixture
def run(monkeypatch, tmp_path):
    """A finished run of one repo, `alpha`, with nothing left running; and
    Claude's folders, written by the test."""
    root = tmp_path / "reloaded-smoke"
    monkeypatch.setattr(smoke, "HOME", tmp_path)
    monkeypatch.setattr(smoke, "ROOT", root)
    monkeypatch.setattr(smoke, "BACKUP", root / ".backup" / "default.json")
    claude = dataclasses.replace(agents_mod.CLAUDE, sessions_dir=str(tmp_path / "projects"))
    monkeypatch.setattr(agents_mod, "CLAUDE", claude)
    monkeypatch.setitem(agents_mod.AGENTS, "claude", claude)
    alpha = root / "alpha"
    alpha.mkdir(parents=True)
    smoke.BACKUP.parent.mkdir()
    layout_mod.save(make_layout([make_window([0, 0, 9, 9], [
        layout_mod.Tab(cwd=str(alpha))])]), smoke.layout_path("smoke"))

    def converse(cwd, name):
        folder = pathlib.Path(agents_mod.conversations_dir("claude", str(cwd)))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.jsonl").write_text(
            json.dumps({"cwd": str(cwd)}) + "\n", encoding="utf-8")
        (folder / name).mkdir()
        (folder / name / "agent.jsonl").write_text("{}", encoding="utf-8")
        return folder

    def default(*tabs):
        return json.dumps({"windows": [{"tabs": list(tabs)}]})

    def layouts(backup, live):
        smoke.BACKUP.write_text(default(*backup), encoding="utf-8")
        smoke.layout_path().write_text(default(*live), encoding="utf-8")

    layouts([], [])
    return types.SimpleNamespace(root=root, alpha=alpha, beside=tmp_path,
                                 converse=converse, layouts=layouts)


def test_a_repo_that_shares_the_folder_keeps_its_conversations(run, capsys):
    """#109: `reloaded-smoke-alpha` beside the root and `alpha` in it have
    one folder, and teardown deleted it whole."""
    shared = run.converse(run.alpha, "smoke1")
    assert run.converse(run.beside / "reloaded-smoke-alpha", "real1") == shared
    prefixed = run.converse(run.beside / "reloaded-smoke-tools", "real2")

    smoke.teardown()

    assert sorted(p.name for p in shared.iterdir()) == ["real1", "real1.jsonl"]
    assert (prefixed / "real2.jsonl").exists()
    assert "holds more than the smoke run's" in capsys.readouterr().out
    assert not run.root.exists() and not smoke.layout_path("smoke").exists()


def test_a_folder_of_the_runs_own_goes(run):
    """With the empty `memory` folder Claude makes in it."""
    folder = run.converse(run.alpha, "smoke1")
    (folder / "memory").mkdir()

    smoke.teardown()

    assert not folder.exists()


@pytest.mark.parametrize("field", ["session_id", "command", "title", "pinned"])
def test_a_real_tab_changed_in_any_field_keeps_the_backup_back(run, field):
    """A capture during the run saved the tab's new conversation; the backup
    names the old one."""
    tab = {"cwd": r"C:\repos\app", "agent": "codex", field: "old"}
    run.layouts([tab], [{**tab, field: "new"}])

    with pytest.raises(SystemExit, match="changed outside the smoke tabs"):
        smoke.teardown()

    assert '"new"' in smoke.layout_path().read_text(encoding="utf-8")


def test_smoke_tabs_alone_do_not(run):
    tab = {"cwd": r"C:\repos\app"}
    run.layouts([tab], [tab, {"cwd": str(run.alpha)}])

    smoke.teardown()

    assert "alpha" not in smoke.layout_path().read_text(encoding="utf-8")


# ── keys ─────────────────────────────────────────────────────────────────


@pytest.fixture
def desk(monkeypatch, fake_clock):
    """A tab that selects, a window that has focus, and a uiautomation that
    records what was typed instead of typing it."""
    monkeypatch.delenv("MSYSTEM", raising=False)
    typed = []
    fake = types.SimpleNamespace(SendKeys=lambda key, *a, **k: typed.append(key))
    monkeypatch.setitem(sys.modules, "uiautomation", fake)
    monkeypatch.setattr(win32_mod, "set_foreground", lambda hwnd: True)
    item = SelectableTab()
    monkeypatch.setattr(smoke, "_tab", lambda repo: (0x1234, item))
    return types.SimpleNamespace(typed=typed, item=item)


def test_each_press_is_sent_on_its_own(desk, capsys):
    smoke.keys("alpha", "/exit", "{Enter}")

    assert desk.typed == ["/exit", "{Enter}"]
    assert "sent ['/exit', '{Enter}']" in capsys.readouterr().out


def test_nothing_is_sent_to_a_tab_that_will_not_select(desk, monkeypatch):
    monkeypatch.setattr(tabs_mod, "select_tab", lambda hwnd, item: False)

    with pytest.raises(SystemExit, match="nothing sent"):
        smoke.keys("alpha", "/exit")
    assert desk.typed == []


def test_focus_is_asked_again_before_every_key(desk, monkeypatch):
    """The window lost focus after the first key: the second is not typed
    into whatever took it."""
    answers = iter([True, True, False])
    monkeypatch.setattr(win32_mod, "is_foreground", lambda hwnd: next(answers))

    with pytest.raises(SystemExit, match="1 key"):
        smoke.keys("alpha", "/exit", "{Enter}")
    assert desk.typed == ["/exit"]


def test_selection_is_asked_again_before_every_key(desk, monkeypatch):
    def deselect(key, *a, **k):
        desk.typed.append(key)
        desk.item.selected = False

    sys.modules["uiautomation"].SendKeys = deselect

    with pytest.raises(SystemExit):
        smoke.keys("alpha", "{Ctrl}c", "{Ctrl}c")
    assert desk.typed == ["{Ctrl}c"]


def test_git_bash_is_refused_before_anything_is_aimed(desk, monkeypatch):
    """By MSYSTEM, which Git Bash sets wherever it is installed - not by what
    one install path looks like. Even `/exit` as typed: the old check passed
    it, and an install path without "Git" in it, too."""
    monkeypatch.setenv("MSYSTEM", "MINGW64")
    monkeypatch.setattr(smoke, "_tab", lambda repo: pytest.fail("aimed"))

    for press in ("/exit", "D:/Tools/MSYS/exit"):
        with pytest.raises(SystemExit, match="PowerShell"):
            smoke.keys("alpha", press)
    assert desk.typed == []


def test_setup_leaves_a_root_it_did_not_make(run, capsys):
    """Teardown deletes the root, and every conversation held under it."""
    smoke.BACKUP.unlink()
    layout = smoke.layout_path("smoke").read_bytes()

    with pytest.raises(SystemExit, match="exists"):
        smoke.setup("--real", "alpha:claude")

    assert not smoke.BACKUP.exists()
    assert smoke.layout_path("smoke").read_bytes() == layout


@pytest.mark.parametrize("root", [True, False])
def test_teardown_deletes_nothing_where_setup_made_nothing(run, root):
    """A root of the user's own, or none; and a layout they named `smoke`."""
    smoke.shutil.rmtree(smoke.BACKUP.parent if root else run.root)

    with pytest.raises(SystemExit, match="no smoke run"):
        smoke.teardown()

    assert run.alpha.exists() is root and smoke.layout_path("smoke").exists()


def test_setup_leaves_a_layout_named_smoke_alone(run):
    smoke.shutil.rmtree(run.root)

    with pytest.raises(SystemExit, match="smoke.json exists"):
        smoke.setup("--real", "alpha:claude")

    assert not run.root.exists()


def test_a_teardown_a_fixture_held_open_can_be_run_again(run, monkeypatch, fake_clock):
    """The mark of a run goes last: gone with the first try, the second would
    not know the root for its own."""
    real = smoke.shutil.rmtree
    monkeypatch.setattr(smoke.shutil, "rmtree",
                        lambda path, **k: None if "alpha" in str(path) else real(path, **k))
    with pytest.raises(SystemExit, match="still held open"):
        smoke.teardown()

    monkeypatch.setattr(smoke.shutil, "rmtree", real)
    smoke.teardown()

    assert not run.root.exists()


def test_setup_makes_nothing_outside_its_root(run, tmp_path):
    smoke.shutil.rmtree(run.root)
    smoke.layout_path("smoke").unlink()

    with pytest.raises(SystemExit, match="is not under"):
        smoke.setup("--real", "../elsewhere:claude")

    assert not (tmp_path / "elsewhere").exists() and not run.root.exists()


def test_teardown_waits_for_a_session_moved_to_the_background(run, fake_processes):
    """In no tab, so it is no session to the rest of reloaded; but it works on
    in its fixture."""
    fake_processes.add(20, "claude.exe", cwd=str(run.alpha),
                       argv=["claude.exe", "--bg-pty-host", "pipe"])

    with pytest.raises(SystemExit, match="still running"):
        smoke.teardown()

    assert run.alpha.exists()
