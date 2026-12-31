"""Windows Terminal tab enumeration via UI Automation.

WT tabs are not Win32 windows — the whole terminal is a single XAML surface —
so the tab strip is only reachable through UIA. The window title reflects the
*active* tab alone, which is why this is required rather than optional.
"""
from __future__ import annotations

import sys
import threading
import time
from collections.abc import Iterator

from . import win32
from .discover import agent_in, strip_glyph

# How long to let Claude Code's slash-command menu settle after `/exit` is
# typed, before Enter is pressed. Measured, not guessed: reading the terminal
# buffer back mid-keystroke showed the menu still filtering with `/exit`
# unsent, and 1.2s was the interval at which the session exited first time.
MENU_SETTLE_SECONDS = 1.2

# list_tab_items runs on a 5-minute scheduler forever via the reconcile task
# (capture.capture_live) and is also on down/restart's interactive
# path - either way, one wedged window must be skipped, not hang the caller
# for however long the underlying COM call takes to give up (which can be
# minutes, or effectively indefinite for a truly unresponsive process).
TAB_ITEMS_TIMEOUT_SECONDS = 5.0

# How long a window may take to show its tab strip: one just opened has none yet.
STRIP_WAIT_SECONDS = 2.0


class UIAUnavailable(RuntimeError):
    """Raised when the uiautomation package or the WT tab tree is unreachable."""


class WindowUnreadable(UIAUnavailable):
    """One window's tab strip could not be read. Others' may be."""


def install_hint() -> str:
    """User-facing guidance for a UIAUnavailable failure.

    Shared by every capture_live() call site so a fresh install without the
    uiautomation package gets a clear one-line fix instead of a raw
    traceback — a missing psutil already degrades gracefully (0 live
    sessions); this is the other required dependency and previously did not.
    """
    return "Fix: python -m pip install uiautomation"


def _list_tab_items_uia(hwnd: int, wait: float) -> list[tuple[str, object]]:
    """The actual UIA walk - see list_tab_items for the timeout wrapper.

    Tree shape (verified against WT 1.24):
        CASCADIA_HOSTING_WINDOW_CLASS
          -> TabView       (AutomationId="TabView")
            -> TabListView (AutomationId="TabListView")
              -> TabItemControl[]  (one per tab, in left-to-right order)

    Keeps the control reference alongside the title so a caller that wants to
    act on a specific tab (select it, ...) does not need a second UIA query
    racing a tab order that may have changed in between.
    """
    try:
        import uiautomation as auto
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise UIAUnavailable("uiautomation is not installed") from exc

    # This runs on list_tab_items' worker, a new thread every call. comtypes
    # initializes COM only on the thread that first imports it, and the
    # client uiautomation creates on first use cannot be created on any
    # other: "CoInitialize has not been called" (measured; #51). Released
    # again on the way out; the client and the items returned outlive it
    # (measured: every window, read from another thread afterwards).
    with auto.UIAutomationInitializerInThread():
        return _read_tab_strip(auto, hwnd, wait)


def _read_tab_strip(auto, hwnd: int, wait: float) -> list[tuple[str, object]]:
    root = auto.ControlFromHandle(hwnd)
    if root is None:
        raise WindowUnreadable(f"no UIA control for hwnd 0x{hwnd:X}")

    strip = root.Control(searchDepth=20, AutomationId="TabListView")
    if not strip.Exists(maxSearchSeconds=wait):
        raise WindowUnreadable(f"TabListView not found for hwnd 0x{hwnd:X}")

    items: list[tuple[str, object]] = []
    for item in strip.GetChildren():
        name = item.Name or ""
        if not name:
            # Fall back to the header text block when the item exposes no name.
            header = item.Control(searchDepth=8, AutomationId="HeaderTextBlock")
            if header.Exists(maxSearchSeconds=0):
                name = header.Name or ""
        # Every tab is returned, including one whose title cleans to "" (a tab
        # still rendering, or a control exposing no name — the case the
        # HeaderTextBlock fallback above exists for). Dropping those here made
        # them invisible to `WindowPlan.total_tabs`, so `down` counted fewer
        # tabs than the window held and closed it on top of one. Callers that
        # want only identifiable tabs filter; callers that need a true count
        # get one.
        items.append((strip_glyph(name), item))
    return items


def list_tab_items(
    hwnd: int, timeout: float = TAB_ITEMS_TIMEOUT_SECONDS, wait: float = STRIP_WAIT_SECONDS
) -> list[tuple[str, object]]:
    """Ordered (cleaned_title, TabItemControl) pairs for one WT window,
    bounded by a real timeout. `wait` is how long to look for its tab strip.

    The underlying UIA COM calls (ControlFromHandle, GetFirstChildControl/
    GetNextSiblingControl, the .Name property getter) do not consult
    uiautomation's own search-timeout setting - verified directly against
    the library source - so nothing bounds them without this. Running the
    walk in a worker thread is what makes an external timeout possible; a
    genuine failure (not a hang) still propagates normally, matching this
    function's documented "raises on UIA failure" contract.

    The thread is a *daemon*, and that detail is load-bearing. A thread stuck
    on a hung COM call cannot be killed from Python, so the timeout has to
    abandon it - but abandoning it is not what ThreadPoolExecutor does.
    `executor.shutdown(wait=False)` returns immediately and then the
    interpreter joins the worker anyway: `threading._shutdown()` runs before
    any atexit hook and joins every live non-daemon thread. Measured: a 5s
    timeout fired "as designed" and the process still sat for the full length
    of the hung call before exiting. So the timeout bounded the call but not
    the command, and one wedged window made `down` hang silently at exit and
    burned the reconcile task's whole kill limit every cycle. A daemon thread
    is exempt from that join, which is what the timeout always meant.
    """
    box: dict[str, object] = {}

    def _walk() -> None:
        try:
            box["value"] = _list_tab_items_uia(hwnd, wait)
        except BaseException as exc:  # re-raised on the calling thread below
            box["error"] = exc

    worker = threading.Thread(
        target=_walk, name=f"reloaded-uia-0x{hwnd:X}", daemon=True
    )
    worker.start()
    worker.join(timeout)

    if worker.is_alive():
        print(
            f"[reloaded] tab read timed out after {timeout:.0f}s on window 0x{hwnd:X} — "
            "skipping it this cycle",
            file=sys.stderr,
        )
        return []
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box.get("value", [])  # type: ignore[return-value]


def windows() -> Iterator[tuple[int, list[tuple[str, object]]]]:
    """Every Terminal window with its list_tab_items, in Z-order.

    One that cannot be read is left out where it is known to run no agent
    (discover.agent_in), and said so: an elevated window cannot be by a process
    that is not, and one of those kept every capture from saving for two days
    (#92). Otherwise the read fails as a whole, as without uiautomation: a
    session in it would be taken for closed, or for one in another window.

    One look decides whether to ask: an elevated window's strip never shows,
    and waiting for it held up every command for as long as one was open.
    """
    for hwnd in win32.list_wt_windows():
        try:
            items = list_tab_items(hwnd, wait=0)
        except WindowUnreadable as exc:
            if agent_in(hwnd) is False:
                print(f"[reloaded] {exc} — no agent runs in that window, so it is left out",
                      file=sys.stderr)
                continue
            items = list_tab_items(hwnd)
        yield hwnd, items


def tab_titles(hwnd: int) -> list[str]:
    """Ordered, glyph-stripped tab titles for one Windows Terminal window.

    Unnameable tabs are omitted — they identify nothing. Use `list_tab_items`
    directly when you need the window's true tab count.
    """
    return [title for title, _item in list_tab_items(hwnd) if title]


def tab_count(hwnd: int) -> int:
    """How many tabs that window has now, or 0 if it is gone or unreadable."""
    try:
        return len(list_tab_items(hwnd))
    except Exception:
        return 0


def close_tab(tab_item) -> bool:
    """Close one tab by invoking its own Close Tab button.

    Needs no focus, no foreground and no synthesized keystroke, so unlike
    send_quit_keystrokes it cannot land on the wrong tab - the failure mode
    select_tab exists to guard against. Verified by hand against a wedged tab
    that Ctrl+D would not close, with three live sessions in the same window
    left untouched.

    For a tab that must be GONE and whose session has already ended. A live
    session is still asked to quit through its own UI, so that it gets the
    chance to shut down cleanly rather than have its tab pulled out from
    under it.
    """
    try:
        children = tab_item.GetChildren()
    except Exception:
        return False

    # The control type matters as much as the name: a label or tooltip reading
    # "Close Tab" would otherwise be invoked instead.
    buttons = [c for c in children
               if getattr(c, "ControlTypeName", "") == "ButtonControl"]
    named = [c for c in buttons
             if "close" in (getattr(c, "Name", "") or "").lower()]

    # The name is English. Windows Terminal localizes it, so on a German or
    # Japanese install the match finds nothing and a hand-launched tab is left
    # sitting dead in the strip with no warning. A tab has one button, so when
    # the name cannot decide, being the only button can. Two or more unnamed
    # buttons stays a refusal - guessing which one closes a tab is not the kind
    # of guess this package makes.
    target = named[0] if named else (buttons[0] if len(buttons) == 1 else None)
    if target is None:
        return False
    try:
        target.GetInvokePattern().Invoke()
        return True
    except Exception:
        return False


def select_tab(hwnd: int, tab_item, attempts: int = 10, settle: float = 0.3) -> bool:
    """Select `tab_item`, confirm it actually took, and foreground its window.

    Returns False unless BOTH happened, because SendKeys goes to whatever has
    OS focus rather than to whatever UIA element was asked for. A caller that
    cannot confirm which tab it is about to type into must not type.

    Confirming the tab is the whole point, and used to be the gap. Select() was
    best-effort and swallowed, with only the window's foreground state checked,
    so a silently failed Select() sent every keystroke to whichever tab was
    already active. That is not theoretical: a tab read back selected=False
    immediately after this returned True, and the same {Enter} that had done
    nothing three times running landed the moment selection was verified. It
    accounts for every unexplained /exit failure in this package - a target
    that was not the active tab never received anything, while the tab that
    *was* active silently did.
    """
    for _attempt in range(attempts):
        try:
            pattern = tab_item.GetSelectionItemPattern()
            if pattern.IsSelected:
                break
            pattern.Select()
        except Exception:
            # No selection pattern at all: nothing about this tab can be
            # confirmed, and typing blind is exactly what this prevents.
            return False
        time.sleep(settle)
    else:
        # The loop checks before it acts, so N attempts contain only N-1
        # readbacks: the last Select() never has its effect read. One more.
        if not tab_is_selected(tab_item):
            return False

    return win32.set_foreground(hwnd)


def tab_is_selected(tab_item) -> bool:
    """Whether `tab_item` is the active tab right now. False if it cannot say.

    select_tab proves this once, then returns. Everything after that - a
    settle, a marker written to disk, the pause between two keystrokes - is a
    window in which the user, another window, or a tab closing itself can move
    the selection. Re-reading costs one UIA call and is the difference between
    typing into a confirmed target and typing into its neighbour.
    """
    try:
        return bool(tab_item.GetSelectionItemPattern().IsSelected)
    except Exception:
        return False


def send_quit_keystrokes(keys, still_needed, dismiss_overlay: bool = True) -> int:
    """Type one agent kind's quit sequence into whatever terminal has focus.

    Each element is sent on its own with MENU_SETTLE_SECONDS between them,
    never joined. Two separate reasons, one rule:

    Typing `/` opens Claude Code's slash-command menu, and sending
    "/exit{Enter}" as a single string puts Enter about ten milliseconds after
    the final character - while that menu is still filtering, where it does not
    submit. Diagnosed by reading the terminal buffer back between the two
    keystrokes: the menu was on screen with `/exit` sitting unsent in the
    prompt. The same keys with a pause exited the session first time. That is
    why `down` and `restart` timed out on session after session while appearing
    to type correctly.

    And two interrupts sent back to back read as one, which leaves a Codex
    session running.

    ``dismiss_overlay`` sends Escape first, clearing a transient overlay that
    would otherwise eat the first keystroke: Claude Code's "away summary"
    recap, shown on returning to a long-idle session - confirmed by a
    transcript ending in an away_summary event with no /exit ever received.
    Escape is a no-op when there is nothing to dismiss. Skipped on a retry,
    where Escape would cancel the very confirmation the retry exists to answer
    (Claude Code's warning that background agents are still running).

    ``still_needed`` is asked before EVERY key, including the first, and a
    False answer stops the sequence there. Three different windows close on it,
    and the third is why "including the first" has to be taken literally: the
    overlay dismissal above is itself a keystroke and a tenth of a second, so a
    check made only at the top would send key zero on an answer given before
    that sleep.

    Before the first key: teardown handles its targets serially, waiting up to
    twenty seconds on each, so a session can end on its own long before its
    turn arrives. Typing then puts `/exit` into a shell with nothing in it -
    which is not hypothetical, it is a terminal found holding about fifty
    copies of the word.

    Between the keys: the pause that stops two interrupts reading as one is
    ample for the session to have quit on the first. The tab closes itself, the
    terminal moves to the next one, and the remaining key lands on a neighbour
    that was working.

    Returns how many keys were actually sent, which is not the same as how many
    were asked for - a caller that reports "sent /exit" without looking is
    describing something that may not have happened.
    """
    import uiautomation as auto

    if not still_needed():
        return 0
    if dismiss_overlay:
        auto.SendKeys("{Esc}")
        time.sleep(0.1)
    sent = 0
    for i, key in enumerate(keys):
        if i:
            time.sleep(MENU_SETTLE_SECONDS)
        # After the pause above, and after the overlay dismissal below it -
        # which is a keystroke and a tenth of a second of its own. Asking only
        # at the top left the first key going out on an answer given before
        # that sleep, so the one interval the docstring did not cover was the
        # one right before key zero. Codex review of this branch.
        if not still_needed():
            break
        auto.SendKeys(key)
        sent += 1
    return sent
