from __future__ import annotations

import ctypes
from ctypes import wintypes

import pytest

import reloaded.win32 as win32_mod
from reloaded.win32 import (
    RECT,
    WINDOWPLACEMENT,
    close_window,
    get_geometry,
    set_foreground,
    set_geometry,
    verify_and_fix_geometry,
)


def _fake_get_window_placement(showcmd, normal_rect):
    """A GetWindowPlacement replacement that writes real values into the
    caller's WINDOWPLACEMENT struct via its byref, the way the real Win32
    call does - a plain True/False stub can't exercise get_geometry's field
    reads."""
    l, t, w, h = normal_rect

    def fake(hwnd, ref):
        wp = ctypes.cast(ref, ctypes.POINTER(WINDOWPLACEMENT)).contents
        wp.showCmd = showcmd
        wp.rcNormalPosition = RECT(l, t, l + w, t + h)
        return True

    return fake


def _fake_get_window_rect(rect):
    l, t, w, h = rect

    def fake(hwnd, ref):
        r = ctypes.cast(ref, ctypes.POINTER(RECT)).contents
        r.left, r.top, r.right, r.bottom = l, t, l + w, t + h
        return True

    return fake


def test_get_geometry_uses_actual_bounds_for_a_normal_state_window(monkeypatch):
    """The regression this guards: a window Aero-Snapped to half a monitor
    reports showCmd as ordinary SW_SHOWNORMAL, identical to a floating
    window, but GetWindowPlacement's rcNormalPosition for it is the size it
    would return to if un-snapped - not its current half-screen bounds.
    Capturing that instead of GetWindowRect's actual bounds silently drops
    a snap-managed layout on restore."""
    monkeypatch.setattr(
        win32_mod._u32,
        "GetWindowPlacement",
        _fake_get_window_placement(win32_mod.SW_NORMAL, [999, 999, 111, 111]),
    )
    monkeypatch.setattr(
        win32_mod._u32, "GetWindowRect", _fake_get_window_rect([1920, 0, 1920, 2088])
    )
    monkeypatch.setattr(win32_mod._u32, "MonitorFromWindow", lambda hwnd, flags: 0)
    monkeypatch.setattr(win32_mod._u32, "GetMonitorInfoW", lambda hmon, ref: False)

    rect, state, _device, _dpi = get_geometry(12345)
    assert state == "normal"
    assert rect == [1920, 0, 1920, 2088]  # GetWindowRect's actual bounds, not rcNormalPosition


def test_get_geometry_uses_restore_rect_for_a_maximized_window(monkeypatch):
    """The opposite case: GetWindowRect for a maximized window returns the
    full-screen covering rect, not the size it should restore to -
    rcNormalPosition must be used here instead, or "maximized" could never
    be restored to its pre-maximize size."""
    monkeypatch.setattr(
        win32_mod._u32,
        "GetWindowPlacement",
        _fake_get_window_placement(win32_mod.SW_MAXIMIZED, [100, 100, 800, 600]),
    )

    def boom(*a, **k):
        raise AssertionError("must not call GetWindowRect for a maximized window")

    monkeypatch.setattr(win32_mod._u32, "GetWindowRect", boom)
    monkeypatch.setattr(win32_mod._u32, "MonitorFromWindow", lambda hwnd, flags: 0)
    monkeypatch.setattr(win32_mod._u32, "GetMonitorInfoW", lambda hmon, ref: False)

    rect, state, _device, _dpi = get_geometry(12345)
    assert state == "maximized"
    assert rect == [100, 100, 800, 600]  # rcNormalPosition, the restore-to size


@pytest.mark.parametrize("act", [
    lambda: set_geometry(12345, [0, 0, 100, 100], "normal"),
    lambda: verify_and_fix_geometry(12345, [0, 0, 100, 100], "normal"),
    lambda: set_foreground(12345),
    lambda: close_window(12345),
], ids=["set_geometry", "verify_and_fix_geometry", "set_foreground", "close_window"])
def test_another_programs_window_is_not_touched(monkeypatch, act):
    """Windows hands a closed window's number to the next one, and real time
    passes before each of these. The check comes before anything is read."""
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: "Notepad")
    for name in ("GetWindowPlacement", "SetWindowPlacement", "ShowWindow",
                 "SetForegroundWindow", "PostMessageW"):
        monkeypatch.setattr(win32_mod._u32, name,
                            lambda *a, name=name: pytest.fail(f"called {name}"))

    answer = act()

    if isinstance(answer, win32_mod.Placed):
        assert "no longer a Windows Terminal window" in answer.why
        answer = answer.ok
    assert answer is False


@pytest.mark.parametrize("place, why", [
    (set_geometry, "SetWindowPlacement refused"),
    # "Terminal moved it back and we could not stop it", not the same thing.
    (verify_and_fix_geometry, "drift"),
])
def test_a_refused_placement_says_which_step_refused(monkeypatch, place, why):
    """Two windows of a real logon came back on the wrong monitor, and a bare
    False was all there was to go on."""
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(win32_mod, "get_geometry",
                        lambda hwnd: ([99, 99, 800, 600], "normal", "D1", 96))
    monkeypatch.setattr(win32_mod, "_apply_geometry", lambda hwnd, rect, state: False)

    placed = place(1, [0, 0, 800, 600], "normal")

    assert not placed.ok
    assert why in placed.why


def test_set_geometry_applies_exactly_once_no_settle_no_retry(monkeypatch):
    """set_geometry is the immediate, one-shot placement only now - waiting
    for WT to settle and reapplying if it drifted is verify_and_fix_geometry's
    job, called separately (and batched across windows) by deploy.execute."""
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    calls = []
    monkeypatch.setattr(
        win32_mod._u32, "GetWindowPlacement", lambda hwnd, ref: calls.append("get") or True
    )
    monkeypatch.setattr(
        win32_mod._u32, "SetWindowPlacement", lambda hwnd, ref: calls.append("set") or True
    )
    placed = set_geometry(12345, [0, 0, 100, 100], "normal")
    assert placed.ok is True
    assert placed.why == ""
    assert calls == ["get", "set"]


def test_verify_and_fix_geometry_does_nothing_when_placement_already_stuck(monkeypatch):
    """The common case: no drift, no reapply, no maximize/minimize flicker,
    and no risk of a transient second-call failure masking the real
    success."""
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(
        win32_mod, "get_geometry", lambda hwnd: ([0, 0, 100, 100], "normal", "\\\\.\\DISPLAY1", 96)
    )

    def boom(*a, **k):
        raise AssertionError("must not reapply when nothing drifted")

    monkeypatch.setattr(win32_mod._u32, "SetWindowPlacement", boom)
    assert verify_and_fix_geometry(12345, [0, 0, 100, 100], "normal").ok is True


def test_verify_and_fix_geometry_reapplies_when_rect_drifted(monkeypatch):
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(
        win32_mod, "get_geometry", lambda hwnd: ([9, 9, 9, 9], "normal", "\\\\.\\DISPLAY1", 96)
    )
    calls = []
    monkeypatch.setattr(
        win32_mod._u32, "GetWindowPlacement", lambda hwnd, ref: calls.append("get") or True
    )
    monkeypatch.setattr(
        win32_mod._u32, "SetWindowPlacement", lambda hwnd, ref: calls.append("set") or True
    )
    assert verify_and_fix_geometry(12345, [0, 0, 100, 100], "normal").ok is True
    assert calls == ["get", "set"]


def test_verify_and_fix_geometry_reapplies_when_state_drifted(monkeypatch):
    """Rect alone isn't enough to verify a maximized/minimized target - state
    must be checked too, since rcNormalPosition (what the rect comparison
    reads) stays the same restore-to rect regardless of current state."""
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(
        win32_mod, "get_geometry", lambda hwnd: ([0, 0, 100, 100], "normal", "\\\\.\\DISPLAY1", 96)
    )
    calls = []
    monkeypatch.setattr(win32_mod._u32, "GetWindowPlacement", lambda hwnd, ref: True)
    monkeypatch.setattr(
        win32_mod._u32, "SetWindowPlacement", lambda hwnd, ref: calls.append("set") or True
    )
    monkeypatch.setattr(
        win32_mod._u32, "ShowWindow", lambda hwnd, cmd: calls.append(("show", cmd))
    )
    assert verify_and_fix_geometry(12345, [0, 0, 100, 100], "maximized").ok is True
    assert calls == ["set", ("show", win32_mod.SW_MAXIMIZED)]


def test_set_foreground_waits_for_the_window_to_come_to_the_front(monkeypatch, fake_clock):
    """Windows moves the focus some milliseconds after the call returns. Asked
    at once, every window not already in front read as refused, and the
    sessions in it were skipped."""
    moved = fake_clock.now + 0.03
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(win32_mod._u32, "SetForegroundWindow", lambda hwnd: 1)
    monkeypatch.setattr(win32_mod._u32, "GetForegroundWindow",
                        lambda: 12345 if fake_clock.now >= moved else 777)

    assert set_foreground(12345) is True


def test_set_foreground_true_only_when_the_os_actually_moved_focus(monkeypatch, fake_clock):
    """SetForegroundWindow can be silently refused by Windows depending on
    which process last had input focus — the call succeeding is not proof.
    A caller about to send real keystrokes must be able to tell the
    difference, so this verifies via GetForegroundWindow rather than trusting
    the request call's own return value."""
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(win32_mod._u32, "SetForegroundWindow", lambda hwnd: True)
    monkeypatch.setattr(win32_mod._u32, "GetForegroundWindow", lambda: 12345)
    assert set_foreground(12345) is True
    assert set_foreground(99999) is False


def test_a_window_handle_is_read_unsigned():
    """ctypes' default is a signed int: a handle with the sign bit set came
    back negative, and a focus that had moved read as refused."""
    assert win32_mod._u32.GetForegroundWindow.restype is wintypes.HWND


def test_close_window_sends_wm_close_and_confirms_the_window_went(monkeypatch):
    """Success means GONE, not "the message was accepted".

    PostMessageW only proves WM_CLOSE reached a queue. The window can ignore
    it, and Windows Terminal does exactly that while its own "close all tabs?"
    prompt is up - so reporting the queueing as the outcome printed
    "closed window 0x205A8" about a window still on screen.
    """
    calls = []
    gone = []

    def fake_post(hwnd, msg, w, l):
        calls.append((hwnd.value, msg))
        gone.append(True)   # this window does what it was asked
        return True

    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(win32_mod._u32, "PostMessageW", fake_post)
    monkeypatch.setattr(win32_mod, "is_wt_window", lambda hwnd: not gone)

    assert close_window(12345) is True
    assert calls == [(12345, win32_mod.WM_CLOSE)]


def test_a_window_that_ignores_wm_close_is_not_reported_as_closed(monkeypatch, fake_clock):
    """The Windows Terminal confirmation-prompt case. The message is accepted
    and the window stays exactly where it was."""
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(win32_mod._u32, "PostMessageW", lambda h, m, w, l: True)
    monkeypatch.setattr(win32_mod, "is_wt_window", lambda hwnd: True)

    assert close_window(12345) is False


def test_close_window_reports_failure(monkeypatch):
    monkeypatch.setattr(win32_mod, "_class_name", lambda hwnd: win32_mod.WT_CLASS)
    monkeypatch.setattr(win32_mod._u32, "PostMessageW", lambda hwnd, msg, w, l: False)
    assert close_window(12345) is False


def test_the_process_reads_physical_pixels():
    """Declared at import with no fallbacks: per-monitor v2, which every
    Windows that runs Windows Terminal (10 2004+) has. Read-only."""
    u32 = ctypes.WinDLL("user32")
    u32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u32.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    assert u32.AreDpiAwarenessContextsEqual(
        u32.GetThreadDpiAwarenessContext(),
        win32_mod.DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)


def test_the_monitors_are_read_for_real():
    """Read-only. A desktop without one is an empty list, never None."""
    assert isinstance(win32_mod.list_monitors(), list)
