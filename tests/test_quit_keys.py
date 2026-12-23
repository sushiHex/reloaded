"""tabs.send_quit_keystrokes: each kind's own keys, one at a time, and none
once the sequence stops being aimed at anything.

One at a time, never joined. Typing `/` opens Claude Code's slash-command
menu, and an Enter ten milliseconds behind `/exit` arrives while it is still
filtering, and submits nothing (read back from the terminal's buffer). Two
interrupts sent together read as one, and a Codex session survives.

The pause that takes is also long enough for the session to end and its tab
with it, and the next key would land on whatever took its place. So every key
is asked for, the first included: `/exit` typed into live sessions is how six
of them died.
"""
from __future__ import annotations

import pytest

import reloaded.agents as agents_mod
import reloaded.tabs as tabs_mod

KINDS = pytest.mark.parametrize("agent", agents_mod.AGENTS.values(), ids=lambda a: a.kind)


@KINDS
def test_each_key_goes_out_on_its_own_with_a_pause_before_the_next(key_log, agent):
    """Escape first: it clears an overlay that would eat the first key."""
    first, second = agent.quit_keys

    assert tabs_mod.send_quit_keystrokes(agent.quit_keys) == 2

    assert key_log == [("keys", "{Esc}"), ("sleep", 0.1),
                       ("keys", first), ("sleep", tabs_mod.MENU_SETTLE_SECONDS),
                       ("keys", second)]
    # About ten milliseconds was too soon; 1.2 s works (both measured).
    assert tabs_mod.MENU_SETTLE_SECONDS >= 0.5


@KINDS
def test_the_retry_skips_the_escape(key_log, agent):
    """Escape would cancel the very confirmation a retry exists to answer."""
    tabs_mod.send_quit_keystrokes(agent.quit_keys, dismiss_overlay=False)

    assert [k for what, k in key_log if what == "keys"] == list(agent.quit_keys)


@pytest.mark.parametrize("answers, typed", [
    ([True, True, True], ["{Esc}", "{Ctrl}c", "{Ctrl}c"]),
    # The one that would land on the next tab.
    ([True, True, False], ["{Esc}", "{Ctrl}c"]),
    # Lost in the overlay's own pause: Escape is a keystroke and 0.1 s.
    ([True, False], ["{Esc}"]),
    # Gone before its turn: not even the Escape. A terminal was found holding
    # about fifty copies of `/exit`, typed into a shell with nothing in it.
    ([False], []),
])
def test_every_key_waits_for_a_yes(key_log, answers, typed):
    left = iter(answers)

    sent = tabs_mod.send_quit_keystrokes(("{Ctrl}c", "{Ctrl}c"),
                                         still_needed=lambda: next(left))

    assert [k for what, k in key_log if what == "keys"] == typed
    assert sent == typed.count("{Ctrl}c")
    assert next(left, None) is None, "a key went out unasked"
