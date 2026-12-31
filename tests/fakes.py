"""The fakes behind conftest's `fake_clock`, `fake_processes` and
`fake_desktop` fixtures.

Each stands in at a boundary production code cannot rename its way past -
the `time` module, psutil plus the kernel's process list, and the
`uiautomation` module plus the four win32 wrappers that change a window - so
the code under test runs for real down to that line. A test that stubbed
`tabs.send_quit_keystrokes` by name proved nothing about the sender, and a
rename once left such stubs pointing at a dead name while the real sender
typed into live sessions (conftest's blast door).
"""
from __future__ import annotations

import types

import psutil

import reloaded.win32 as win32_mod


# ── time ─────────────────────────────────────────────────────────────────


class FakeClock:
    """Virtual time: it passes only when something sleeps.

    `time.time()` starts at the real clock, so a file the test writes is as
    old as it would be; `time.monotonic()` starts at 0. A wait loop with a
    20 s timeout and a 0.5 s poll runs its 40 polls at once, and the test
    keeps the production constants instead of shrinking each one.

    A loop that reads the clock without ever sleeping would spin forever on
    a clock that never moves, so a run of reads with no sleep fails loudly.
    """

    BUSY_READS = 100_000

    def __init__(self, epoch: float):
        self.epoch = epoch
        self.now = 0.0
        self.sleeps: list[float] = []
        self._hooks: list = []
        self._reads = 0

    def _stalled(self) -> None:
        """Counts a clock operation that did not move time; too many in a
        row is a loop spinning on a clock that will never move - reads with
        no sleep, or sleeps of zero."""
        self._reads += 1
        if self._reads > self.BUSY_READS:
            raise AssertionError(
                f"the clock was used {self.BUSY_READS} times without time "
                "passing: a wait loop that never sleeps, or sleeps 0, never "
                "sees fake_clock move")

    def monotonic(self) -> float:
        self._stalled()
        return self.now

    def time(self) -> float:
        self._stalled()
        return self.epoch + self.now

    def sleep(self, seconds: float) -> None:
        seconds = float(seconds)
        if seconds < 0:
            # As time.sleep does.
            raise ValueError("sleep length must be non-negative")
        self.sleeps.append(seconds)
        if seconds > 0:
            self._reads = 0
            self.now += seconds
        else:
            self._stalled()
        for hook in list(self._hooks):
            hook(self)

    def on_sleep(self, hook) -> None:
        """Call `hook(clock)` after every sleep: something the test's world
        does while the code under test waits."""
        self._hooks.append(hook)


# ── processes ────────────────────────────────────────────────────────────


class FakeProcess:
    """One process, readable the way psutil.Process reads one.

    `fail` maps a method name to the exception that method raises - a
    `cmdline` that is access-denied, a `cwd` that cannot be read. Assigning a
    method on the instance (`proc.cmdline = lambda: ...`) overrides it, as
    it would on any object.
    """

    def __init__(self, machine: "FakeProcesses", pid: int, image: str, ppid: int,
                 created: float, argv, cwd, files, fail):
        self._machine = machine
        self.pid = pid
        self.image = image
        self.ppid = ppid
        self.created = created
        self.argv = list(argv if argv is not None else [image])
        self.cwd_path = cwd
        self.exe_path = image
        self.files = list(files)
        self.fail = dict(fail or {})
        self.ended = False
        # False for a process psutil can read but the kernel's process list
        # did not hold when it was read: started since, say.
        self.in_table = True

    def _raise_if(self, what: str) -> None:
        if what in self.fail:
            raise self.fail[what]

    def name(self):
        self._raise_if("name")
        return self.image

    def cmdline(self):
        self._raise_if("cmdline")
        return list(self.argv)

    def cwd(self):
        self._raise_if("cwd")
        if self.cwd_path is None:
            raise psutil.AccessDenied(self.pid)
        return self.cwd_path

    def exe(self):
        self._raise_if("exe")
        return self.exe_path

    def create_time(self):
        self._raise_if("create_time")
        return self.created

    def terminate(self):
        """Ended: `ended` says it was asked, and the process is gone from
        both readers, as one that exits is."""
        self.ended = True
        self._machine.ended.append(self.pid)
        if self._machine.procs.get(self.pid) is self:
            self._machine.end(self.pid)

    kill = terminate

    def __repr__(self):
        return f"FakeProcess({self.pid}, {self.image!r}, ppid={self.ppid})"


class FakeProcesses:
    """One machine's processes, behind the readers production uses:
    `win32.process_table()`, `win32.append_files()` and psutil (through
    `discover._ps()`), so they always agree - the start time a table holds is
    the one psutil reports. And `win32.tab_shells()`, from `shells`: the pid of
    each tab's shell, and the window it is in.

    `table()` and `psutil` read `procs` at the moment they are asked, so a
    process added or ended mid-test is seen from then on. A pid not in
    `procs` raises psutil's own NoSuchProcess.
    """

    def __init__(self):
        self.procs: dict[int, FakeProcess] = {}
        self.shells: dict[int, int] = {}
        self.ended: list[int] = []
        machine = self

        def _process(pid):
            try:
                return machine.procs[pid]
            except KeyError:
                raise psutil.NoSuchProcess(pid) from None

        self.psutil = types.SimpleNamespace(
            Process=_process, NoSuchProcess=psutil.NoSuchProcess,
            AccessDenied=psutil.AccessDenied, Error=psutil.Error)

    def add(self, pid: int, image: str = "claude.exe", *, ppid: int = 0,
            created: float | None = None, argv=None, cwd=None, files=(),
            fail=None) -> FakeProcess:
        """A process. `created` defaults to its pid, so a parent added with
        a lower pid is older than its child, as a real parent is."""
        proc = FakeProcess(self, pid, image, ppid,
                           float(pid) if created is None else float(created),
                           argv, cwd, files, fail)
        self.procs[pid] = proc
        return proc

    def end(self, pid: int) -> None:
        """The process exits."""
        self.procs.pop(pid, None)

    def append_files(self, pid: int) -> list[str]:
        proc = self.procs.get(pid)
        if proc is None:
            raise OSError(f"no process {pid}")
        proc._raise_if("append_files")
        return list(proc.files)

    def table(self) -> dict:
        return {p.pid: win32_mod.Proc(p.ppid, p.image, p.created)
                for p in self.procs.values() if p.in_table}


def install_processes(monkeypatch) -> FakeProcesses:
    """A FakeProcesses behind `win32.process_table`, `win32.tab_shells`,
    `win32.append_files` and `discover._ps`: what conftest's `fake_processes`
    fixture does, for a helper that is handed only a monkeypatch."""
    import reloaded.discover as discover_mod

    machine = FakeProcesses()
    monkeypatch.setattr(win32_mod, "process_table", machine.table)
    monkeypatch.setattr(win32_mod, "tab_shells", lambda: dict(machine.shells))
    monkeypatch.setattr(win32_mod, "append_files", machine.append_files)
    monkeypatch.setattr(discover_mod, "_ps", lambda: machine.psutil)
    return machine


# ── the desktop ──────────────────────────────────────────────────────────


class _Pattern:
    def __init__(self, tab: "FakeTab"):
        self._tab = tab

    @property
    def IsSelected(self) -> bool:
        return self._tab.selected

    def Select(self) -> None:
        if self._tab.selectable:
            self._tab.desk.selected[self._tab.hwnd] = self._tab


class _Button:
    ControlTypeName = "ButtonControl"

    def __init__(self, tab: "FakeTab", name: str):
        self._tab = tab
        self.Name = name

    def GetInvokePattern(self):
        tab = self._tab
        return types.SimpleNamespace(Invoke=lambda: tab.desk._close_tab(tab))


class _Absent:
    def Exists(self, maxSearchSeconds=0):
        return False


class FakeTab:
    """A Windows Terminal tab as UI Automation shows it: a TabItemControl
    with a name, a selection pattern and a Close Tab button."""

    def __init__(self, desk: "FakeDesktop", hwnd: int, title: str):
        self.desk = desk
        self.hwnd = hwnd
        self.Name = title
        self.selectable = True
        self.closed = False

    @property
    def selected(self) -> bool:
        return self.desk.selected.get(self.hwnd) is self

    def GetSelectionItemPattern(self):
        if self.closed:
            raise RuntimeError("element not available")
        return _Pattern(self)

    def GetChildren(self):
        if self.closed:
            raise RuntimeError("element not available")
        return [_Button(self, "Close Tab")]

    def Control(self, **kw):
        return _Absent()

    def __repr__(self):
        return f"FakeTab(0x{self.hwnd:X}, {self.Name!r})"


class _Strip:
    def __init__(self, desk, hwnd):
        self._desk, self._hwnd = desk, hwnd

    def _shown(self) -> bool:
        return self._hwnd in self._desk.windows and self._hwnd not in self._desk.unreadable

    def Exists(self, maxSearchSeconds=0):
        if not self._shown() and maxSearchSeconds and self._desk.clock is not None:
            self._desk.clock.sleep(maxSearchSeconds)
        return self._shown()

    def GetChildren(self):
        return list(self._desk.windows.get(self._hwnd, []))


class _Root:
    def __init__(self, desk, hwnd):
        self._desk, self._hwnd = desk, hwnd

    def Control(self, searchDepth=0, AutomationId=None, **kw):
        return _Strip(self._desk, self._hwnd) if AutomationId == "TabListView" else _Absent()


class _Initializer:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeDesktop:
    """Windows Terminal windows and their tabs, behind a fake `uiautomation`
    module and the win32 wrappers that act on a window.

    Records every effect: `typed` - (hwnd, tab, key) for each SendKeys,
    aimed at the focused window's selected tab as SendKeys is, the tab None
    when no Terminal window had focus; `focused` - each window brought to the
    foreground; `closed_tabs` and `closed_windows`; `close_attempts` - every
    window `close_window` was asked to close, refused or not. A test asserts
    on the whole of a record, not on a filtered view, so a key typed where it
    should not have been cannot hide. `on_key(hook)` lets the test's world
    react to a key, as a session that quits on its Enter does.

    `monitors`, and `geometry` and `inset` of whichever window is asked about,
    are what win32 says of the screen; a test about them sets its own.
    """

    def __init__(self, clock: FakeClock | None = None, monitors=()):
        # With a clock, `focused_at` holds its time at each focus, and looking
        # for a tab strip that is not there takes the time it is looked for.
        self.clock = clock
        self.monitors = list(monitors)
        self.geometry = ([0, 0, 800, 600], "normal",
                         self.monitors[0].device if self.monitors else "", 96)
        self.inset = [0, 0, 0, 0]
        self.focused_at: list[float] = []
        self.windows: dict[int, list[FakeTab]] = {}
        self.selected: dict[int, FakeTab] = {}
        self.foreground: int | None = None
        self.unfocusable: set[int] = set()
        # Windows whose tab strip cannot be read, as an elevated one's cannot.
        self.unreadable: set[int] = set()
        self.refuse_close: set[int] = set()
        # Windows Terminal closes a window with its last tab. Off unless a
        # test is about that, so a window outlives its tabs and a test can
        # see `close_window` asked to close it.
        self.closes_when_empty = False
        self.typed: list[tuple] = []
        self.focused: list[int] = []
        self.closed_tabs: list[FakeTab] = []
        self.closed_windows: list[int] = []
        self.close_attempts: list[int] = []
        self._key_hooks: list = []
        desk = self
        self.uiautomation = types.SimpleNamespace(
            SendKeys=self._send_keys,
            ControlFromHandle=lambda hwnd: _Root(desk, hwnd),
            UIAutomationInitializerInThread=_Initializer,
        )

    def window(self, hwnd: int, *titles: str) -> list[FakeTab]:
        """A window holding a tab per title, the first selected."""
        self.windows[hwnd] = []
        self.selected.pop(hwnd, None)
        return [self.add_tab(hwnd, t) for t in titles]

    def add_tab(self, hwnd: int, title: str) -> FakeTab:
        """One more tab in window `hwnd`, selected if it is the first."""
        tab = FakeTab(self, hwnd, title)
        self.windows[hwnd].append(tab)
        self.selected.setdefault(hwnd, tab)
        return tab

    def keys(self, tab: FakeTab | None = None) -> list[str]:
        """The keys typed - all of them, or those that landed in `tab` (that
        tab object: two tabs may share a title)."""
        return [k for hwnd, into, k in self.typed if tab is None or into is tab]

    def on_key(self, hook) -> None:
        """Call `hook(tab, key)` after each key lands; `tab` is None when no
        Terminal window had focus."""
        self._key_hooks.append(hook)

    def _send_keys(self, key, *a, **kw):
        hwnd = self.foreground
        tab = self.selected.get(hwnd) if hwnd in self.windows else None
        self.typed.append((hwnd, tab, key))
        for hook in list(self._key_hooks):
            hook(tab, key)

    def _close_tab(self, tab: FakeTab) -> None:
        tabs = self.windows.get(tab.hwnd, [])
        if tab in tabs:
            tabs.remove(tab)
        tab.closed = True
        self.closed_tabs.append(tab)
        if self.selected.get(tab.hwnd) is tab:
            if tabs:
                self.selected[tab.hwnd] = tabs[0]
            else:
                del self.selected[tab.hwnd]
        if not tabs and self.closes_when_empty and tab.hwnd in self.windows:
            del self.windows[tab.hwnd]
            if self.foreground == tab.hwnd:
                self.foreground = None

    # win32's wrappers, as the desktop answers them

    def set_foreground(self, hwnd: int) -> bool:
        if hwnd not in self.windows or hwnd in self.unfocusable:
            return False
        self.foreground = hwnd
        self.focused.append(hwnd)
        if self.clock is not None:
            self.focused_at.append(self.clock.now)
        return True

    def is_foreground(self, hwnd: int) -> bool:
        return hwnd == self.foreground

    def is_wt_window(self, hwnd: int) -> bool:
        return hwnd in self.windows

    def list_wt_windows(self) -> list[int]:
        return list(self.windows)

    def list_monitors(self) -> list:
        return self.monitors

    def get_geometry(self, hwnd: int) -> tuple:
        return self.geometry

    def frame_inset(self, hwnd: int) -> list[int]:
        return self.inset

    def close_window(self, hwnd: int) -> bool:
        self.close_attempts.append(hwnd)
        if hwnd not in self.windows or hwnd in self.refuse_close:
            return False
        del self.windows[hwnd]
        self.selected.pop(hwnd, None)
        if self.foreground == hwnd:
            self.foreground = None
        self.closed_windows.append(hwnd)
        return True
