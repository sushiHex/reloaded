"""A quit sequence stops the moment it stops being aimed at anything.

Selection is proved once, before the first key. The keys after it are more than
a second apart, because two interrupts sent together read as one and an Enter
sent immediately behind `/exit` arrives while the slash-command menu is still
filtering. That pause is also long enough for the session to end: a tab this
package launched closes itself, the terminal moves to whatever tab is next, and
the remaining keys land on a neighbour that was busy working.

Codex makes this concrete. It quits on a single interrupt, so the second one in
its pair has nothing left to interrupt - it is a loose keystroke with a 1.2
second fuse. `/exit` typed into a live session is how six of them died. A stray
Ctrl+C is the same mistake with a smaller blast radius, and there is no reason
to keep making it.
"""
from __future__ import annotations

import sys
import types

import pytest

import reloaded.discover as discover_mod
import reloaded.tabs as tabs_mod
import reloaded.teardown as teardown_mod
from conftest import SelectableTab, target


@pytest.fixture
def keys(monkeypatch):
    log = []
    fake = types.ModuleType("uiautomation")
    fake.SendKeys = lambda text, **kw: log.append(text)
    monkeypatch.setitem(sys.modules, "uiautomation", fake)
    monkeypatch.setattr("time.sleep", lambda s: None)
    return log


def test_the_whole_sequence_is_sent_while_it_is_still_wanted(keys):
    tabs_mod.send_quit_keystrokes(("{Ctrl}c", "{Ctrl}c"), still_needed=lambda: True)

    assert keys == ["{Esc}", "{Ctrl}c", "{Ctrl}c"]


def test_the_second_interrupt_is_withheld_once_the_session_is_gone(keys):
    """The one that would land on the next tab.

    Three answers, not two: at the top, again before key zero because the
    overlay dismissal has slept in between, and again before key one."""
    alive = [True, True, False]
    tabs_mod.send_quit_keystrokes(("{Ctrl}c", "{Ctrl}c"),
                                  still_needed=lambda: alive.pop(0))

    assert keys == ["{Esc}", "{Ctrl}c"]


def test_the_first_key_is_withheld_if_the_overlay_pause_lost_the_target(keys):
    """The interval the old check did not cover. Escape is a keystroke and a
    tenth of a second, and `--cancel` landing inside it left key zero going out
    on an answer given before the sleep — ending a session whose tab will then
    close rather than relaunch. Codex review of this branch."""
    alive = [True, False]

    tabs_mod.send_quit_keystrokes(("{Ctrl}c", "{Ctrl}c"),
                                  still_needed=lambda: alive.pop(0))

    assert keys == ["{Esc}"], "it typed a quit key after losing its target"


def test_nothing_at_all_is_sent_when_the_target_has_already_gone(keys):
    """The first key is withheld too, and this used to be the opposite rule.

    The old reasoning was that select_tab had just proved the target, so
    asking again before the first key only re-litigated it. That confused two
    questions. Selection proves WHERE a keystroke goes. It says nothing about
    whether there is still anything there to receive it, and teardown handles
    its targets one at a time with a twenty-second wait on each - so a session
    can end on its own long before its turn arrives.

    A terminal was found holding about fifty copies of the word `/exit`,
    typed into a shell whose session had already ended. Escape is withheld on
    the same grounds: it is a keystroke like any other.
    """
    tabs_mod.send_quit_keystrokes(("/exit", "{Enter}"), still_needed=lambda: False)

    assert keys == []


def test_no_predicate_means_send_everything(keys):
    """Every existing caller, unchanged."""
    tabs_mod.send_quit_keystrokes(("/exit", "{Enter}"))

    assert keys == ["{Esc}", "/exit", "{Enter}"]


# ── what _send_exit asks ──────────────────────────────────────────────────


def _capture(monkeypatch):
    """Run _send_exit against fakes and hand back the predicate it built."""
    asked = {}
    monkeypatch.setattr(tabs_mod, "select_tab", lambda hwnd, item, **kw: True)

    def send(keys, *, dismiss_overlay=True, still_needed=None):
        asked["predicate"] = still_needed

    monkeypatch.setattr(teardown_mod.tabs, "send_quit_keystrokes", send)
    return asked


def test_a_dead_session_needs_no_more_keys(monkeypatch):
    asked = _capture(monkeypatch)
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: False)

    teardown_mod._send_exit(1, target("app", r"C:\repos\app", 4321, SelectableTab()))

    assert asked["predicate"]() is False


def test_a_tab_that_lost_the_selection_needs_no_more_keys(monkeypatch):
    """Still running, but no longer the tab in front. Typing now reaches
    whatever took its place."""
    asked = _capture(monkeypatch)
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: True)

    teardown_mod._send_exit(1, target("app", r"C:\repos\app", 4321, SelectableTab(selected=False)))

    assert asked["predicate"]() is False


def test_a_live_session_in_a_selected_tab_gets_the_rest(monkeypatch):
    asked = _capture(monkeypatch)
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: True)

    teardown_mod._send_exit(1, target("app", r"C:\repos\app", 4321, SelectableTab()))

    assert asked["predicate"]() is True


def test_the_session_is_known_by_its_start_time_as_well_as_its_pid(monkeypatch):
    """Windows hands a freed pid to the next process. Asked by pid alone, a
    session that ended while its turn waited reads as running again the
    moment anything else takes its number - and gets its keys."""
    asked = _capture(monkeypatch)
    seen = []
    monkeypatch.setattr(discover_mod, "same_process",
                        lambda pid, created: seen.append((pid, created)) or True)

    teardown_mod._send_exit(1, target("app", r"C:\repos\app", 4321, SelectableTab(),
                                      created=7.5))
    asked["predicate"]()

    assert seen and set(seen) == {(4321, 7.5)}


def test_claude_still_gets_its_enter(monkeypatch):
    """`/exit` alone quits nothing, so the process is necessarily still alive
    when the predicate is asked. A gate that swallowed Enter would break every
    Claude teardown."""
    asked = _capture(monkeypatch)
    monkeypatch.setattr(discover_mod, "same_process", lambda pid, *_: True)

    teardown_mod._send_exit(1, target("app", r"C:\repos\app", 4321, SelectableTab()))

    assert asked["predicate"]() is True
