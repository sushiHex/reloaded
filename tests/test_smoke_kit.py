"""tools/smoke.py, where it can be checked without a desktop.

The kit drives a real desktop and is never run by the suite. What is tested
here is what it decides before typing, and what it types through: a fake
uiautomation records the keys, so nothing reaches a real window.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import pathlib
import sys
import types

import pytest

import reloaded.agents as agents_mod
import reloaded.tabs as tabs_mod
import reloaded.win32 as win32_mod
from conftest import SelectableTab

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


# ── keys ─────────────────────────────────────────────────────────────────


@pytest.fixture
def desk(monkeypatch):
    """A tab that selects, a window that has focus, and a uiautomation that
    records what was typed instead of typing it."""
    monkeypatch.delenv("MSYSTEM", raising=False)
    typed = []
    fake = types.SimpleNamespace(SendKeys=lambda key, *a, **k: typed.append(key))
    monkeypatch.setitem(sys.modules, "uiautomation", fake)
    monkeypatch.setattr(tabs_mod, "MENU_SETTLE_SECONDS", 0)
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
