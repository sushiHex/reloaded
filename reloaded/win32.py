"""Win32 geometry via ctypes. Reads and writes Windows Terminal window placement."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import NamedTuple

from .layout import Monitor

# No fallbacks for older Windows: Windows Terminal itself requires Windows 10
# 2004 (build 19041), and everything below is there from 1703 at the latest -
# SetProcessDpiAwarenessContext (1703), shcore's GetDpiForMonitor (8.1) and
# dwmapi (Vista).
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_shcore = ctypes.WinDLL("shcore", use_last_error=True)
_dwm = ctypes.WinDLL("dwmapi", use_last_error=True)

# The visible bounds of a window, as opposed to GetWindowRect's rect, which
# also covers the invisible resize border around it.
DWMWA_EXTENDED_FRAME_BOUNDS = 9

# Per-monitor DPI v2. Declared at import, before anything else can set it.
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


def _declare_dpi_aware() -> None:
    """Pin the process to physical-pixel coordinates.

    Without this, Windows virtualizes coordinates for a DPI-unaware process and
    every rect comes back divided by the display scale. That alone would be
    survivable, but `uiautomation` sets DPI awareness when it is imported — so
    reading one window's geometry before importing it and another's after
    yields two different coordinate systems in a single capture. Observed on a
    150%-scaled display: the same window measured 1168x624 and then 1752x936.
    Declaring it here, at import of the lowest-level module, makes the
    coordinate system deterministic regardless of import order.

    Its answer is not checked, as it never was: a refusal (awareness already
    set, by a manifest or an earlier call) returns FALSE rather than raising,
    and leaves the process in whatever mode it was, which nothing here could
    change anyway.
    """
    _u32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)


_declare_dpi_aware()

WT_CLASS = "CASCADIA_HOSTING_WINDOW_CLASS"

SW_NORMAL = 1
SW_MINIMIZED = 2
SW_MAXIMIZED = 3
_STATE_FROM_SHOWCMD = {SW_NORMAL: "normal", SW_MINIMIZED: "minimized", SW_MAXIMIZED: "maximized"}

MONITOR_DEFAULTTONEAREST = 2
WM_CLOSE = 0x0010


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", POINT),
        ("ptMaxPosition", POINT),
        ("rcNormalPosition", RECT),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM
)


def _class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _u32.GetClassNameW(wintypes.HWND(hwnd), buf, 256)
    return buf.value


def list_wt_windows() -> list[int]:
    """Visible Windows Terminal top-level windows, in Z-order as EnumWindows yields them."""
    found: list[int] = []

    @_ENUMPROC
    def _cb(hwnd, _lparam):
        if _u32.IsWindowVisible(hwnd) and _class_name(hwnd).upper() == WT_CLASS:
            found.append(int(hwnd))
        return True

    _u32.EnumWindows(_cb, 0)
    return found


_u32.GetWindow.restype = wintypes.HWND
_u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]


def tab_shells() -> dict[int, int]:
    """The first process of every Windows Terminal tab -> the window it is in.

    Each tab's console has a hidden `PseudoConsoleWindow`, belonging to the
    process the tab started - its shell - and owned by the Terminal window
    hosting the tab. Measured on 18 sessions across four windows, three
    directories each holding a Claude and a Codex tab: every one mapped to
    its own window, and a Codex process outside any tab mapped to nothing.
    Read-only; nothing is attached to.

    It is the only link from a tab to its process: the tab strip has titles,
    and two sessions in one directory have the same one.
    """
    found: dict[int, int] = {}

    @_ENUMPROC
    def _cb(hwnd, _lparam):
        if _class_name(hwnd) == "PseudoConsoleWindow":
            owner = _u32.GetWindow(hwnd, 4)  # GW_OWNER
            pid = wintypes.DWORD()
            _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if owner and pid.value:
                found[int(pid.value)] = int(owner)
        return True

    _u32.EnumWindows(_cb, 0)
    return found


class Proc(NamedTuple):
    """One process as the kernel's process list records it. `created` is in
    epoch seconds, the same clock as psutil's create_time()."""
    ppid: int
    name: str
    created: float


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                ("Buffer", ctypes.c_void_p)]


class _SYSTEM_PROCESS_INFORMATION(ctypes.Structure):
    """The leading fields of winternl.h's struct, which is all that is read."""
    _fields_ = [
        ("NextEntryOffset", wintypes.ULONG),
        ("NumberOfThreads", wintypes.ULONG),
        ("_reserved", ctypes.c_byte * 24),
        ("CreateTime", ctypes.c_longlong),
        ("UserTime", ctypes.c_longlong),
        ("KernelTime", ctypes.c_longlong),
        ("ImageName", _UNICODE_STRING),
        ("BasePriority", ctypes.c_long),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
    ]


_ntdll = ctypes.WinDLL("ntdll")
_ntdll.NtQuerySystemInformation.restype = ctypes.c_long
_ntdll.NtQuerySystemInformation.argtypes = [
    wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
_SYSTEM_PROCESS_INFORMATION_CLASS = 5
_STATUS_INFO_LENGTH_MISMATCH = ctypes.c_long(0xC0000004).value
# Either answer means "a bigger buffer", as psutil also reads them.
_TOO_SMALL = (_STATUS_INFO_LENGTH_MISMATCH, ctypes.c_long(0xC0000023).value)
_MAX_TABLE_BYTES = 1 << 28  # far past any real machine; a bound, not a budget
_FILETIME_EPOCH = 116444736000000000  # 1601-01-01 to 1970-01-01, in 100ns


def _kernel_table(what: str, size: int, query):
    """(buffer, bytes written) of a list the kernel fills in, asked for again
    with room to spare until it fits. `query(buf, size, needed)` asks once;
    `what` names it in the error."""
    while True:
        buf = ctypes.create_string_buffer(size)
        needed = wintypes.ULONG()
        status = query(buf, size, ctypes.byref(needed))
        if status not in _TOO_SMALL or size >= _MAX_TABLE_BYTES:
            break
        # The list grows between the two calls.
        size = min(max(size * 2, needed.value + (1 << 16)), _MAX_TABLE_BYTES)
    if status < 0:
        raise OSError(f"{what} failed: 0x{status & 0xFFFFFFFF:08X}")
    return buf, min(needed.value, size)


def epoch_seconds(filetime: int) -> float:
    """A Windows file time as time.time() counts."""
    return (filetime - _FILETIME_EPOCH) / 1e7


def process_table() -> dict[int, Proc]:
    """Every process on the machine: pid -> (parent pid, image name, created).

    One kernel snapshot. psutil answers `ppid()` with a snapshot of the whole
    machine per call, so walking a parent chain through it cost one per hop:
    126 of them, 3.3s of a 4.5s `status`. This is that same list, read once,
    with the creation times that tell a live parent from a reused pid.
    """
    # Room for twice the processes measured here (2.3 MB at 1,222): too small,
    # and the kernel builds the whole list again.
    buf, written = _kernel_table(
        "NtQuerySystemInformation", 1 << 22, lambda *args: _ntdll.NtQuerySystemInformation(
            _SYSTEM_PROCESS_INFORMATION_CLASS, *args))

    table: dict[int, Proc] = {}
    base, offset = ctypes.addressof(buf), 0
    end = base + written  # what was written, not what was allocated
    malformed = OSError("NtQuerySystemInformation returned a malformed process list")
    while True:
        if base + offset + ctypes.sizeof(_SYSTEM_PROCESS_INFORMATION) > end:
            raise malformed
        info = _SYSTEM_PROCESS_INFORMATION.from_address(base + offset)
        image = info.ImageName
        if image.Buffer and not base <= image.Buffer <= end - image.Length:
            raise malformed
        name = ctypes.wstring_at(image.Buffer, image.Length // 2) if image.Buffer else ""
        table[info.UniqueProcessId or 0] = Proc(
            info.InheritedFromUniqueProcessId or 0, name,
            epoch_seconds(info.CreateTime))
        if not info.NextEntryOffset:
            return table
        offset += info.NextEntryOffset


class _PROCESS_HANDLE_TABLE_ENTRY_INFO(ctypes.Structure):
    _fields_ = [
        ("HandleValue", ctypes.c_void_p),
        ("HandleCount", ctypes.c_size_t),
        ("PointerCount", ctypes.c_size_t),
        ("GrantedAccess", wintypes.ULONG),
        ("ObjectTypeIndex", wintypes.ULONG),
        ("HandleAttributes", wintypes.ULONG),
        ("Reserved", wintypes.ULONG),
    ]


_ntdll.NtQueryInformationProcess.restype = ctypes.c_long
_ntdll.NtQueryInformationProcess.argtypes = [
    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG,
    ctypes.POINTER(wintypes.ULONG)]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.GetCurrentProcess.restype = wintypes.HANDLE
_k32.DuplicateHandle.argtypes = [
    wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE),
    wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.GetFinalPathNameByHandleW.argtypes = [
    wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
_PROCESS_HANDLE_INFORMATION_CLASS = 51
_QUERY_AND_DUPLICATE = 0x0400 | 0x0040  # PROCESS_QUERY_INFORMATION | PROCESS_DUP_HANDLE
_FILE_READ_ATTRIBUTES = 0x80
_FILE_GENERIC_WRITE = 0x120116
_FILE_WRITE_DATA = 0x2
# As it was opened, which asks the filesystem nothing about the folders above.
_FILE_NAME_OPENED = 0x8


def append_files(pid: int) -> list[str]:
    """The files process `pid` holds open for appending.

    From that process's own handle table, by the access each handle was
    granted: everything a writer gets except writing in place. That is what
    an append mode asks for, and what no end of any pipe has (measured).

    The access is the point, not a shortcut. Asking a pipe handle about
    itself can block for good, which psutil's `open_files()` answers with a
    thread per handle, killed after 100 ms. On a busy machine it kills threads
    that were only slow, and after that the process could start no thread at
    all (measured): captures hung until Task Scheduler ended them, and saved
    nothing. The same ids took 2.5-4.7 s a session that way and 25 ms this way.
    """
    process = _k32.OpenProcess(_QUERY_AND_DUPLICATE, False, pid)
    if not process:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf, _written = _kernel_table(
            "NtQueryInformationProcess", 1 << 16, lambda *args: _ntdll.NtQueryInformationProcess(
                process, _PROCESS_HANDLE_INFORMATION_CLASS, *args))
        # A count and a reserved word, then the entries.
        count = ctypes.c_size_t.from_buffer(buf).value
        entries = (_PROCESS_HANDLE_TABLE_ENTRY_INFO * count).from_buffer(
            buf, 2 * ctypes.sizeof(ctypes.c_size_t))
        paths = [_path_of(process, entry.HandleValue) for entry in entries
                 if entry.GrantedAccess & _FILE_GENERIC_WRITE
                 == _FILE_GENERIC_WRITE & ~_FILE_WRITE_DATA]
        return [path for path in dict.fromkeys(paths) if path]
    finally:
        _k32.CloseHandle(process)


def _path_of(process, handle: int) -> str:
    """The path of the file behind another process's `handle`, or "" when it
    has none, as a pipe has, or was closed since it was listed."""
    ours = wintypes.HANDLE()
    if not _k32.DuplicateHandle(process, handle, _k32.GetCurrentProcess(), ctypes.byref(ours),
                                _FILE_READ_ATTRIBUTES, False, 0):
        return ""
    try:
        name = ctypes.create_unicode_buffer(1 << 15)  # the longest path Windows has
        length = _k32.GetFinalPathNameByHandleW(ours, name, len(name), _FILE_NAME_OPENED)
        return name.value if 0 < length < len(name) else ""
    finally:
        _k32.CloseHandle(ours)


def _dpi_for_monitor(hmon) -> int:
    dx, dy = wintypes.UINT(), wintypes.UINT()
    try:
        _shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
        return int(dx.value) or 96
    except Exception:
        return 96


def list_monitors() -> list[Monitor]:
    out: list[Monitor] = []

    @_MONITORENUMPROC
    def _cb(hmon, _hdc, _rect, _lparam):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if _u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            out.append(
                Monitor(
                    device=mi.szDevice,
                    primary=bool(mi.dwFlags & 1),
                    work=[mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom],
                    dpi=_dpi_for_monitor(hmon),
                )
            )
        return True

    _u32.EnumDisplayMonitors(None, None, _cb, 0)
    return out


def frame_inset(hwnd: int) -> list[int]:
    """How far the window's visible edges sit inside its GetWindowRect rect,
    as [left, top, right, bottom].

    Every rect this module reads and writes (GetWindowRect,
    WINDOWPLACEMENT.rcNormalPosition) includes the invisible resize border
    Windows draws around a window, but a monitor's work area is expressed in
    the pixels you can actually see. A window snapped flush to the left half of
    a screen therefore reports a rect starting at x=-9, and one snapped flush
    right reports a right edge 9px past the screen. Without this measurement
    clamp_rect reads that overhang as "off-screen" and pulls the window inward,
    which is what left snapped windows with a gap at the outer screen edges and
    an overlap down the middle.

    Measured rather than derived: the inset is the window's own frame, not a
    system constant. On a 144-DPI display Windows Terminal measures 9px while
    GetSystemMetricsForDpi(SM_CXSIZEFRAME + SM_CXPADDEDBORDER) reports 11, so
    computing it from DPI would be wrong for the very windows this tool places.

    Returns zeros when DWM cannot answer (it has nothing to report for a
    minimized window), which reproduces the old un-inset behaviour rather than
    inventing an offset.
    """
    visible = RECT()
    if _dwm.DwmGetWindowAttribute(
        wintypes.HWND(hwnd),
        ctypes.c_uint(DWMWA_EXTENDED_FRAME_BOUNDS),
        ctypes.byref(visible),
        ctypes.sizeof(visible),
    ) != 0:
        return [0, 0, 0, 0]
    full = RECT()
    if not _u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(full)):
        return [0, 0, 0, 0]
    if visible.right <= visible.left or visible.bottom <= visible.top:
        return [0, 0, 0, 0]
    return [
        visible.left - full.left,
        visible.top - full.top,
        full.right - visible.right,
        full.bottom - visible.bottom,
    ]


def get_geometry(hwnd: int) -> tuple[list[int], str, str, int]:
    """Return (rect, state, monitor_device, dpi).

    For a "normal"-state window, rect is its actual current on-screen bounds
    (GetWindowRect). This matters specifically for a window Aero-Snapped to
    half a monitor: Windows reports showCmd as SW_SHOWNORMAL for a snapped
    window, indistinguishable from a genuinely floating one, but
    GetWindowPlacement's rcNormalPosition for it is the size the window
    would return to if *un*-snapped - not its current half-screen bounds.
    Capturing rcNormalPosition here would silently drop a snap-managed
    layout: the window comes back at some unrelated earlier float size and
    position instead of back in its snapped half, restored via
    SetWindowPlacement to a rect nobody currently sees the window at.
    Verified directly: on a real snapped 2x2 layout (two monitors, one
    window snapped to each half), rcNormalPosition reported the same
    generic non-half-monitor size for every window regardless of which
    half it was actually snapped to, while GetWindowRect correctly reported
    each one's real half-monitor bounds.

    For a maximized/minimized window, rect is still rcNormalPosition (via
    GetWindowPlacement) - the opposite problem applies there instead:
    GetWindowRect for a maximized window returns the full-screen covering
    rect, not the size it should restore to. rcNormalPosition is what makes
    it possible to restore both the maximized state and the size the window
    would return to if un-maximized.
    """
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    _u32.GetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(wp))
    state = _STATE_FROM_SHOWCMD.get(wp.showCmd, "normal")

    if state == "normal":
        r = RECT()
        _u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    else:
        r = wp.rcNormalPosition
    rect = [r.left, r.top, r.right - r.left, r.bottom - r.top]

    hmon = _u32.MonitorFromWindow(wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST)
    mi = MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
    device = ""
    if _u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        device = mi.szDevice
    return rect, state, device, _dpi_for_monitor(hmon)


_u32.GetForegroundWindow.restype = wintypes.HWND


# How long a window may take to read as in front once asked. Measured between
# Terminal windows: 6 to 31 ms.
FOREGROUND_SETTLE_SECONDS = 1.0
FOREGROUND_POLL_SECONDS = 0.01


def wait_until(done, seconds: float, poll: float = 0.1) -> bool:
    """Whether `done()` comes true within `seconds`."""
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)
    return True


def set_foreground(hwnd: int) -> bool:
    """Bring a window to the foreground and verify it actually happened.

    Re-checks the window class first, the same HWND-reuse guard
    set_geometry already applies: teardown's per-tab loop can take up to
    EXIT_TIMEOUT_SECONDS per holdout, real time for a just-closed window's
    HWND to be handed to an unrelated app - foregrounding, let alone typing
    into, that window would be wrong no matter what GetForegroundWindow
    reports.

    SetForegroundWindow can also be silently refused by Windows depending on
    which process last had input focus - the call succeeding is not proof
    the window is now frontmost. A caller about to send real keystrokes
    (which go to whatever has OS focus, not to whatever HWND was asked for)
    must know whether this actually worked before typing into what might be
    the wrong window entirely.

    Nor is it done when the call returns: asked at once, the window before
    still reads as in front. Read once, that skipped every session in a window
    not already there.
    """
    if not _wt_class(hwnd):
        return False
    _u32.SetForegroundWindow(wintypes.HWND(hwnd))
    # GetForegroundWindow.restype is set to HWND above so this compares
    # correctly regardless of the handle's sign bit - left as plain c_int
    # (ctypes' default), a HWND with bit 31 set would read back negative and
    # never equal the positive hwnd, always reporting failure.
    return wait_until(lambda: _u32.GetForegroundWindow() == hwnd,
                      FOREGROUND_SETTLE_SECONDS, FOREGROUND_POLL_SECONDS)


def is_foreground(hwnd: int) -> bool:
    """Whether `hwnd` has OS focus at this instant.

    set_foreground proves this once, and returns. Keystrokes sent a second
    later go to whatever has focus THEN - a notification that stole it, another
    application, the user clicking away. A caller typing a sequence with pauses
    in it has to re-ask between the keys, because the tab staying selected
    inside its terminal says nothing about whether that terminal is still the
    window receiving input.
    """
    return _u32.GetForegroundWindow() == hwnd


def is_wt_window(hwnd: int) -> bool:
    """Whether `hwnd` is still a live Windows Terminal window.

    Lets callers tell "this window refused to close" apart from "this window is
    already gone" — close_window returns False for both, since a destroyed HWND
    fails the same class check that guards against HWND reuse.
    """
    return _wt_class(hwnd)


def _wt_class(hwnd: int) -> bool:
    """The HWND-reuse guard in front of every call that acts on a window.
    Separate from is_wt_window, which tests stub to steer teardown: stubbing
    that must not also wave a fake handle through to a real user32 call."""
    return _class_name(hwnd).upper() == WT_CLASS


def close_window(hwnd: int) -> bool:
    """Politely ask a window to close (WM_CLOSE) - the same signal its own
    title-bar X button sends. Does not force it: a window that ignores this
    (e.g. Windows Terminal's own "close all tabs?" prompt) stays open.

    Re-checks the window class first, same HWND-reuse rationale as
    set_foreground/set_geometry.

    Returns whether the window is actually GONE, not whether the message was
    accepted. PostMessageW only proves WM_CLOSE reached a queue - the window
    can ignore it, and Windows Terminal does exactly that when it raises its
    own "close all tabs?" prompt. Reporting the queueing as the outcome made
    `down` print "closed window 0x205A8" about a window still on screen with a
    dialog waiting on it.
    """
    if not _wt_class(hwnd):
        return False
    if not _u32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0):
        return False
    return wait_until(lambda: not is_wt_window(hwnd), CLOSE_SETTLE_SECONDS)


# How long to give a window to act on WM_CLOSE before calling it a refusal.
# A window that is going to close does so promptly; one holding a confirmation
# prompt never will, and waiting longer only delays an accurate answer.
CLOSE_SETTLE_SECONDS = 1.0


class Placed(NamedTuple):
    """Whether a window ended up where it was told, and why not.

    Two facts, and they were one bool: a window that is no longer a Terminal
    window, a placement call that refused, and a placement Terminal moved back
    all read as False. A real logon reported two of four windows as "geometry
    could not be applied" and there was nothing to say which of the three it
    was - the same shape as `teardown.Sent`, for the same reason.
    """

    ok: bool
    why: str  # "" when ok

    def __bool__(self) -> bool:
        # A NamedTuple is always truthy: `if set_geometry(...)` would pass on
        # a failure, silently.
        return self.ok


def _apply_geometry(hwnd: int, rect: list[int], state: str) -> bool:
    x, y, w, h = rect
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not _u32.GetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(wp)):
        return False
    wp.rcNormalPosition = RECT(x, y, x + w, y + h)
    # Always restore to normal first so rcNormalPosition takes effect, then
    # apply the target state — setting showCmd directly to maximized/minimized
    # in one call ignores the new rect.
    wp.showCmd = SW_NORMAL
    ok = bool(_u32.SetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(wp)))
    if ok and state == "maximized":
        _u32.ShowWindow(wintypes.HWND(hwnd), SW_MAXIMIZED)
    elif ok and state == "minimized":
        _u32.ShowWindow(wintypes.HWND(hwnd), SW_MINIMIZED)
    return ok


def set_geometry(hwnd: int, rect: list[int], state: str = "normal") -> "Placed":
    """Place a window at an exact pixel rect, then apply maximized/minimized state.

    Re-checks the window class before touching anything. A destroyed HWND
    fails `GetWindowPlacement` on its own, but a *reused* one — Windows can
    hand the same numeric HWND to an unrelated window once the original
    closes — would pass that call while no longer being a Windows Terminal
    window at all. The gap between identifying a just-launched window and
    this call being reached (up to ~2.5s when disambiguating between several
    candidates in deploy.launch_window) is enough for that to happen in
    principle, so this must not move/resize whatever the HWND now refers to.

    This is the immediate, one-shot placement only - it does not wait for or
    verify against Windows Terminal's own startup layout settling, which can
    still be in progress right when a freshly launched window is first
    detected and can clobber a placement applied into it shortly after. See
    `verify_and_fix_geometry`, a separate call a caller makes after its own
    wait (batched across every window in a deploy in `deploy.execute`,
    rather than paid here per window).
    """
    if not _wt_class(hwnd):
        return Placed(False, "the window is no longer a Windows Terminal window")
    if not _apply_geometry(hwnd, rect, state):
        return Placed(False, "SetWindowPlacement refused")
    return Placed(True, "")


def verify_and_fix_geometry(hwnd: int, rect: list[int], state: str) -> "Placed":
    """Re-check a placement `set_geometry` already applied, reapplying once
    if Windows Terminal's own startup layout clobbered it.

    Callers are expected to have already waited out WT's startup-settling
    window (see deploy.GEOMETRY_SETTLE_SECONDS) before calling this. Re-checks
    the window class again first: real time has passed since the original
    `set_geometry` call, so the same HWND-reuse hazard applies here too - a
    blind reapply with no re-check would defeat the guard `set_geometry`
    itself uses, and could move/resize a since-unrelated window.

    Only reapplies if the placement actually drifted (compares both the
    restored-position rect and the min/normal/maximized state read back from
    `get_geometry`), so a window that already stuck - the common case - is
    never touched again: a maximized/minimized window is never visibly
    re-transitioned, and a transient failure reading back an already-correct
    placement can never be reported as if the placement itself had failed.
    """
    if not _wt_class(hwnd):
        return Placed(False, "the window is no longer a Windows Terminal window")
    actual_rect, actual_state, _device, _dpi = get_geometry(hwnd)
    if actual_rect == rect and actual_state == state:
        return Placed(True, "")
    if not _apply_geometry(hwnd, rect, state):
        return Placed(
            False,
            f"Terminal moved it to {actual_rect} ({actual_state}) and the "
            "reapply was refused - drift",
        )
    return Placed(True, "")
