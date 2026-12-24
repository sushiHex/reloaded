"""Shared test setup and model factories.

Also the blast door. This package drives a real desktop - it synthesizes
keystrokes into whatever window has focus, and closes windows and tabs. A test
that reaches those functions for real does not fail; it types into the user's
live sessions.

That is not hypothetical. A commit renamed send_exit_keystrokes to
send_quit_keystrokes while several tests still stubbed the old name, so those
tests called the REAL sender. It typed `/exit` + Enter into whatever was
focused, over and over, and killed six live Claude Code sessions inside 31
seconds - the transcripts all stop between 15:04:06 and 15:04:37. The only
symptom at the time was the suite getting slower, which was written off as the
real function's sleeps.

Every entry point that touches the desktop is therefore blocked at the module
boundary for the whole suite. A test that needs one must stub it deliberately,
and a test that forgets gets a loud error instead of a wrecked desktop.
"""
import functools
import itertools
import os
import pathlib
import re
import shutil
import site
import subprocess
import sys
import types

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# The user's conversations, and the Startup folder, are nowhere: under a file,
# where nothing can be read and nothing made, so a test that wants one points
# at its own. Set before reloaded is imported, which reads the agents' homes
# once. A Python the suite starts finds its user packages through APPDATA
# unless told otherwise.
os.environ.setdefault("PYTHONUSERBASE", site.getuserbase())
for _name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "APPDATA"):
    os.environ[_name] = os.path.join(os.path.abspath(__file__), "nowhere", _name)

import reloaded.discover as discover_mod  # noqa: E402
import reloaded.tasks as tasks_mod  # noqa: E402
import reloaded.win32 as win32_mod  # noqa: E402
from fakes import install_processes  # noqa: E402
from reloaded.agents import AGENTS  # noqa: E402
from reloaded.layout import LAYOUT_VERSION, Layout, Monitor, Tab, Window  # noqa: E402

# Should a script ever get past _guarded_popen, the task it changes is not the
# user's. Before any test module imports the name.
tasks_mod.TASK_RECONCILE = "Reloaded-Tests"

# What reads the machine's own processes: (module, name, the real one).
_PROCESS_READERS = [(mod, name, getattr(mod, name)) for mod, name in (
    (win32_mod, "process_table"), (win32_mod, "append_files"), (discover_mod, "_ps"))]

# Everything the blast door refused during the current test.
_TRIPS: list = []


def _refuse(what: str, why: str):
    """Refuse `what`, on the record. A refusal alone can go unseen: where
    production catches `Exception` it becomes an answer - an unreadable tab
    strip reads as no tabs - and a test could pass on one it never set up. The
    fixture below fails any test that has a refusal on the record."""
    _TRIPS.append(what)
    raise AssertionError(f"{what}: reached for real during a test. {why}")


# What no test may start for real. The agents come from agents.AGENTS, the one
# place kinds differ, so a third kind is blocked the day it is added rather
# than the day someone remembers this list.
_AGENTS = {os.path.splitext(exe.lower())[0]
           for agent in AGENTS.values() for exe in (agent.process, agent.binary)}
_FORBIDDEN = {"wt", "wscript", "pyw"} | _AGENTS
_AGENT_BY_PATH = re.compile(
    rf"[\\/](?:{'|'.join(sorted(_AGENTS))})\.(?:exe|com|cmd|bat|ps1)\b", re.IGNORECASE)
# Task Scheduler, by any cmdlet of its module. Naming the module goes past a
# function of the cmdlet's name, so that spelling is never a fake's.
_SCHEDULER = re.compile(r"(?:ScheduledTasks\\)?\b\w+-ScheduledTask\w*|\bschtasks\b", re.IGNORECASE)
_FAKED = re.compile(r"\bfunction\s+(\w+-ScheduledTask\w*)", re.IGNORECASE)


class _PoisonedUIAutomation:
    """Stands in for the real uiautomation package during tests.

    Guarding at the import rather than at each wrapper is what makes this hold:
    a function can be renamed out from under a stub - which is exactly what
    happened - but everything that reaches the desktop reaches it through this
    module, and it cannot be renamed away. A test that genuinely exercises the
    keystroke path substitutes its own fake into sys.modules, which takes
    precedence over this.
    """

    def __getattr__(self, name):
        _refuse(f"uiautomation.{name}",
                "SendKeys goes to whatever window has focus, so this types into "
                "the user's live sessions. Substitute a fake uiautomation module "
                "with monkeypatch.setitem(sys.modules, 'uiautomation', fake).")


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "trips_the_blast_door: the test reaches what the blast door refuses "
        "on purpose, so its trips are not a failure")


@pytest.fixture(autouse=True)
def _no_real_desktop_effects(monkeypatch, request, tmp_path_factory):
    """Keep the suite off the real desktop. autouse, so it cannot be forgotten.

    What is blocked, and why:

    `uiautomation` - everything that synthesizes input goes through it, and
    SendKeys targets whatever has focus rather than anything the caller named.
    No fake argument can make that safe.

    the four user32 calls that CHANGE a window - close it, move it, show it,
    focus it. Everything else win32.py calls only reads. Blocking the syscalls
    rather than the wrappers around them is the same reasoning as poisoning
    `uiautomation` rather than each sender: a wrapper can be renamed out from
    under a stub, and `close_window` takes a raw HWND, so a test that passes a
    real one closes a real window with a real session in it.

    `win32.set_foreground` - moves the real focus. Its syscall is one of the
    four; the wrapper is blocked by name as well, purely so the common mistake
    gets the clearer message.

    `subprocess.Popen` of a terminal, an agent, relaunch's helper, or a script
    that changes Task Scheduler; ending a real process through psutil; and the
    kernel32 calls that attach to or type into a real console. Each is
    explained where it is blocked, below.

    Every refusal is recorded, and the test fails afterwards if it has one -
    see _refuse.

    The machine's processes, and three answers - `win32.is_foreground`,
    `discover.sessions` and `discover.running` - are pinned rather than
    blocked, because they would make the suite depend on what the developer
    has open. So are the agents' homes and the Startup folder, at the top of
    this file.

    Not blocked: select_tab, close_tab. Those act on the UIA element they are
    handed, so a test passing a fake acts on the fake. Blocking them would put
    ceremony on ~40 tests that were never dangerous, and a guard that cries
    wolf stops being read.

    A test that genuinely needs one of these substitutes its own - monkeypatch
    inside a test runs after this fixture, so it wins.
    """
    _TRIPS.clear()
    monkeypatch.setitem(sys.modules, "uiautomation", _PoisonedUIAutomation())

    def _blocked_foreground(hwnd):
        _refuse("win32.set_foreground",
                "It moves the desktop's focus, which is what makes a stray "
                "SendKeys land on a live session. Stub it.")

    monkeypatch.setattr(win32_mod, "set_foreground", _blocked_foreground)

    # Not a block - a deterministic answer. is_foreground compares a hwnd
    # against the REAL desktop's focused window, so under test it reports
    # whatever the developer happened to be looking at, and the suite behaves
    # one way here and another in CI. Tests get a desktop where the window
    # they asked for has focus; a test about LOSING focus says so itself.
    monkeypatch.setattr(win32_mod, "is_foreground", lambda hwnd: True)

    # Also deterministic answers rather than blocks: a machine with no
    # processes, and no sessions on it. Discovery walks the process table and
    # the desktop's tabs, so `up` under test would skip or launch by whatever
    # agents the developer has open. A test about either supplies its own: a
    # machine from fake_processes, or the real one from real_processes.
    install_processes(monkeypatch)
    monkeypatch.setattr(discover_mod, "sessions", lambda: [])
    # Empty, so every directory falls back to the `live_sessions` a test
    # supplies - see discover.claim_running.
    from collections import Counter

    monkeypatch.setattr(discover_mod, "running", lambda: Counter())

    # Spawning is a desktop effect too, and this one got out. A test whose
    # wait loop fell through to the reopen fallback called Popen on `wt` for
    # real, once per suite run, and opened terminal tabs on the user's desktop
    # trying to start a session in a fixture's imaginary directory.
    #
    # Blocked by what is being launched rather than by Popen itself: the suite
    # deliberately runs real PowerShell to exercise the launcher loop and the
    # relaunch script, and blocking that would cost more than it saves. What
    # nothing may do is open a terminal window or start an agent.
    #
    # By name, with or without an extension (_FORBIDDEN) - and an agent named
    # by its path anywhere in the command line (_AGENT_BY_PATH), which is how
    # a shell is told to start one. Only a stub of an agent, which a test
    # writes under pytest's temporary directory, may be named that way.
    _real_popen = subprocess.Popen
    stubs = re.compile(re.escape(str(tmp_path_factory.getbasetemp())) + r"[^'\"\s]*",
                       re.IGNORECASE)

    def _guarded_popen(argv, *a, **kw):
        words = [str(w) for w in argv] if isinstance(argv, (list, tuple)) else [str(argv)]
        line = " ".join(words)
        by_path = _AGENT_BY_PATH.search(stubs.sub("", line))
        name = os.path.basename(by_path.group() if by_path else words[0]).lower()
        if by_path or os.path.splitext(name)[0] in _FORBIDDEN:
            _refuse(f"Popen({name!r})",
                    "That opens a window on the user's desktop, or starts an "
                    "agent. Stub the function that spawns it - deploy.open_tab, "
                    "deploy.execute, or whatever called Popen.")
        # Any process bootstrapped from relaunch, not one function name: the
        # helper is started through an intermediate, and a name-based guard
        # is the kind a rename walks straight past.
        if "reloaded.relaunch import" in line:
            _refuse("relaunch's helper",
                    "It is detached, outlives the suite, and types /exit into "
                    "the session it watches. Stub relaunch._spawn_helper.")
        # The five-minute capture is a scheduled task, and `install-tasks`
        # replaces it. Allowed where the script defines every such cmdlet it
        # names, which is how test_tasks.py runs one over a fake scheduler:
        # PowerShell resolves a function ahead of a cmdlet.
        real = ({m.lower() for m in _SCHEDULER.findall(line)}
                - {m.lower() for m in _FAKED.findall(line)})
        if real:
            _refuse(f"Task Scheduler ({', '.join(sorted(real))})",
                    "It replaces or removes the user's own five-minute capture. "
                    "Stub pwsh.run, or run the script over test_tasks.py's "
                    "fake cmdlets.")
        return _real_popen(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", _guarded_popen)

    # `/relaunch` ends a process and writes into a console. Both at the
    # boundary: a test that forgot to stub owning_session() would otherwise
    # find the very agent session running the suite and end it.
    import psutil

    def _blocked_end(self, *a, **k):
        _refuse(f"ending pid {self.pid}",
                "It is as likely as not the agent session running the suite. "
                "Use a fake process object.")

    monkeypatch.setattr(psutil.Process, "terminate", _blocked_end)
    monkeypatch.setattr(psutil.Process, "kill", _blocked_end)

    import reloaded.relaunch as relaunch_mod

    for name in ("AttachConsole", "FreeConsole", "WriteConsoleInputW"):
        def _blocked_console(*a, _name=name, **k):
            _refuse(f"kernel32.{_name}",
                    "It attaches to, or types into, a real console. Stub "
                    "relaunch.type_into_console and relaunch.send_keys.")

        monkeypatch.setattr(relaunch_mod._k32, name, _blocked_console)

    for name, effect in (
        ("PostMessageW", "closes a real window, and every session in it"),
        ("SetWindowPlacement", "moves and resizes a real window"),
        ("ShowWindow", "minimizes, maximizes or restores a real window"),
        ("SetForegroundWindow", "moves the desktop's focus"),
    ):
        def _blocked(*a, _name=name, _effect=effect, **k):
            _refuse(f"user32.{_name}",
                    f"It {_effect}. Stub it: "
                    f"monkeypatch.setattr(win32_mod._u32, {_name!r}, fake).")

        monkeypatch.setattr(win32_mod._u32, name, _blocked)

    yield _TRIPS

    if _TRIPS and not request.node.get_closest_marker("trips_the_blast_door"):
        pytest.fail(
            f"the test reached the real thing: {', '.join(_TRIPS)}. The "
            "refusal may have been caught and read as an answer - an "
            "unreadable tab strip reads as no tabs - so the test passed on "
            "something it did not set up. Stub what it reaches: "
            "tabs.list_tab_items or a fake uiautomation module for the tab "
            "strip, pwsh.run for the scheduler.",
            pytrace=False)


@pytest.fixture(scope="session")
def _state_dirs(tmp_path_factory):
    """Where each test's state directory goes, and their numbers. One
    directory from pytest for the session: it lists every earlier one to
    number the next, so one a test cost the most of any fixture here."""
    return tmp_path_factory.mktemp("reloaded-state"), itertools.count()


@pytest.fixture(autouse=True)
def _no_real_state_dir(monkeypatch, _state_dirs):
    """Keep the suite out of the user's real ~/.reloaded. autouse, so it
    cannot be forgotten.

    The blast door above covers the desktop. It did not cover the state
    directory, and that gap got out: `deploy.execute` marks a restore in
    progress, `tests/test_deploy.py` calls `execute` five times, and none of
    those tests isolated the path - so running the suite wrote a real
    `restoring.marker` into `~/.reloaded` and the next reconcile declined to
    save the user's layout. Observed in the log, not theorised:

        02:36:54  [reloaded] a restore is still starting (2s left) —
                  not overwriting the layout

    Same reasoning as poisoning `uiautomation` rather than each sender: three
    test modules were isolating `state_dir` by hand, which means every module
    that forgets is a live write. One autouse redirect, at the one function
    every state path is built from, cannot be forgotten.

    Beside each test's `tmp_path` rather than inside it: a test that lists its
    own tmp_path is entitled to see only what it put there, and one of them
    asserts exactly that. Made when first asked for, which most tests never do.
    """
    import reloaded.paths as paths_mod

    base, numbers = _state_dirs
    root = base / str(next(numbers))

    @functools.cache
    def state_dir():
        root.mkdir()
        return root

    monkeypatch.setattr(paths_mod, "state_dir", state_dir)


@pytest.fixture(autouse=True)
def _fresh_shell_lookup():
    """pwsh.shell_executable caches its PATH lookup for the process. A test
    that narrows PATH (test_restart_loop's stub directory) and resolves it
    there would leave "powershell" cached for every later test in that
    process - which, under xdist, depends on which worker drew what. Each
    test starts and ends with nothing cached."""
    import reloaded.pwsh as pwsh_mod

    # Held, not looked up again after: a test may have swapped the name
    # for a lambda by then.
    lookup = pwsh_mod.shell_executable
    lookup.cache_clear()
    yield
    lookup.cache_clear()


# ── shared fakes (tests/fakes.py) ────────────────────────────────────────
#
# Opt-in, each at a boundary rather than a function name: a test asks for
# the one it needs. None of them loosens the blast door above - fake_desktop
# swaps the poisoned uiautomation for a recording fake for that one test,
# exactly as a test substituting its own module always could.


@pytest.fixture
def fake_clock(monkeypatch):
    """Virtual time for the whole `time` module: `time.time`,
    `time.monotonic` and `time.sleep`. Sleeping advances the clock and
    returns at once, so a wait loop runs to its real timeout in no time and
    production's timing constants stay as they are. `sleeps` records each
    sleep; `on_sleep(hook)` runs the test's world while the code waits.

    The functions are replaced on the module, so `time.sleep` reaches the
    fake from every module that did `import time`. pytest's own timing and
    subprocess's timeouts bound theirs at import and keep real time."""
    import time as time_mod

    from fakes import FakeClock

    clock = FakeClock(time_mod.time())
    monkeypatch.setattr(time_mod, "time", clock.time)
    monkeypatch.setattr(time_mod, "monotonic", clock.monotonic)
    monkeypatch.setattr(time_mod, "sleep", clock.sleep)
    return clock


@pytest.fixture
def fake_processes(monkeypatch):
    """One fake machine behind `win32.process_table` and psutil (through
    `discover._ps`), so discovery, `same_process` and the ancestry walks run
    for real against processes the test adds: `fake_processes.add(pid,
    image, ppid=..., created=..., argv=..., cwd=...)`. Ending one (`end`)
    makes it gone to both readers."""
    return install_processes(monkeypatch)


@pytest.fixture
def real_processes(monkeypatch):
    """The machine's own processes again, for a test of what reads them, or
    of a process the test itself started."""
    for mod, name, real in _PROCESS_READERS:
        monkeypatch.setattr(mod, name, real)


@pytest.fixture
def fake_desktop(monkeypatch, fake_clock):
    """Windows Terminal windows and tabs behind a recording `uiautomation`
    module, so `tabs.select_tab`, `send_quit_keystrokes`, `list_tab_items`
    and `close_tab` run for real. `fake_desktop.window(hwnd, *titles)` adds
    a window and returns its tabs - the items a teardown target carries.

    The win32 wrappers that act on a window - `set_foreground`,
    `close_window`, plus `is_foreground`, `is_wt_window` and
    `list_wt_windows` - answer from the same desktop: focus is where the
    last set_foreground put it, and SendKeys lands on that window's selected
    tab. Brings fake_clock with it, since the real sender pauses between
    keys."""
    from fakes import FakeDesktop

    desk = FakeDesktop(clock=fake_clock)
    monkeypatch.setitem(sys.modules, "uiautomation", desk.uiautomation)
    for name in ("set_foreground", "is_foreground", "is_wt_window",
                 "list_wt_windows", "close_window"):
        monkeypatch.setattr(win32_mod, name, getattr(desk, name))
    return desk


@pytest.fixture
def key_log(fake_desktop, fake_clock):
    """Every key the fake desktop was sent and every sleep, in the order
    they happened: ("keys", key) and ("sleep", seconds). For a test about
    the pacing of a quit sequence rather than where it landed."""
    log = []
    fake_desktop.on_key(lambda tab, key: log.append(("keys", key)))
    fake_clock.on_sleep(lambda clock: log.append(("sleep", clock.sleeps[-1])))
    return log


# The shells the tab loop runs in: pwsh 7 where installed, and Windows
# PowerShell 5.1, pwsh.shell_executable's fallback. Resolved at import,
# before any fixture narrows PATH to a stub directory.
POWERSHELLS = {"pwsh": shutil.which("pwsh"), "powershell": shutil.which("powershell")}


@pytest.fixture(params=sorted(POWERSHELLS))
def shell_exe(request):
    """Each installed PowerShell in turn, for a test that runs generated
    script in a real shell. A shell that is not installed is skipped - unless
    RELOADED_REQUIRE_SHELLS is set, as CI sets it, where a skip would hide
    that half of the coverage going missing."""
    exe = POWERSHELLS[request.param]
    if exe is None:
        if os.environ.get("RELOADED_REQUIRE_SHELLS"):
            pytest.fail(f"{request.param} is not installed, and "
                        "RELOADED_REQUIRE_SHELLS says it must be")
        pytest.skip(f"{request.param} is not installed")
    return exe


PRIMARY = r"\\.\DISPLAY1"

# One 2560x1392 primary. Tests that need a different display topology build
# their own Monitor list rather than mutating this.
MONITORS = [Monitor(device=PRIMARY, primary=True, work=[0, 0, 2560, 1392], dpi=96)]


def make_window(rect, tabs, state="normal", monitor=PRIMARY, dpi=96) -> Window:
    return Window(monitor=monitor, rect=rect, state=state, dpi=dpi, tabs=tabs)


def make_layout(windows, monitors=None, saved_ts="t") -> Layout:
    return Layout(
        version=LAYOUT_VERSION,
        saved_ts=saved_ts,
        monitors=list(MONITORS if monitors is None else monitors),
        windows=windows,
    )


def one_window_layout(*repos) -> Layout:
    """One 800x600 window holding a tab per repo name, each at C:\\repos\\<name>."""
    return make_layout([make_window(
        [0, 0, 800, 600], [Tab(cwd=rf"C:\repos\{r}", title=r) for r in repos])])


def cli_args(**kw) -> types.SimpleNamespace:
    """The parsed arguments a `cmd_*` function receives, defaulted the way the
    commands under test expect. A test that needs a different value passes it."""
    d = {"layout": "default", "repos_root": r"C:\repos", "unattended": False,
         "force": False, "dry_run": False, "repos": [], "self_": False}
    d.update(kw)
    return types.SimpleNamespace(**d)


def sessions_at(live: dict, kind: str = "claude") -> list:
    """discover.Session for each {cwd: pid}, all of `kind`, outside any tab."""
    return [discover_mod.Session(pid, cwd, kind, 0.0, None) for cwd, pid in live.items()]


def census_of(live: dict, kind: str = "claude"):
    """The discover.Census of `sessions_at(live, kind)`."""
    return discover_mod.Census.of(sessions_at(live, kind))


def target(title, cwd, pid, item, kind="claude", created=0.0):
    """A teardown.Target for a session of `kind`. Production takes both the
    kind and the start time from the census that found the session."""
    import reloaded.agents as agents_mod
    import reloaded.teardown as teardown_mod

    return teardown_mod.Target(title, cwd, pid, item, agents_mod.for_kind(kind), created)


def staggered_plan(n):
    """One planned window of `n` tabs at C:\\repos\\r<i>, staggered as `execute`
    staggers them."""
    import reloaded.deploy as deploy_mod

    tabs = [Tab(cwd=rf"C:\repos\r{i}", title=f"r{i}") for i in range(n)]
    return [deploy_mod.PlanEntry(
        id="w1", state="normal", rect=[0, 0, 800, 600], tabs=tabs, skipped=[],
        missing=[],
        delays=[i * deploy_mod.STAGGER_SECONDS for i in range(n)],
        argv=["wt"],
    )]


def spawned(plan):
    """Results for a plan whose windows all came up at once. The offset only
    matters when windows are spawned slowly; the tests using this are about the
    other half of the condition."""
    import reloaded.deploy as deploy_mod

    return [deploy_mod.LaunchResult(window_id=e.id, hwnd=1, placed=True,
                                    spawned_at=0.0) for e in plan]


class OpaqueTab:
    """A UIA tab element the code under test only threads through.

    Nothing about it is read. Code that does try gets an AttributeError, the
    same as from a tab element that has gone away.
    """


class SelectableTab:
    """A UIA tab element with a selection pattern and nothing else: selected
    unless told otherwise, and Select() selects it."""

    def __init__(self, selected=True):
        self.selected = selected

    def GetSelectionItemPattern(self):
        tab = self

        class _P:
            IsSelected = property(lambda _self: tab.selected)

            def Select(_self):
                tab.selected = True

        return _P()


def drive_editor(monkeypatch, layout, path, commands, *, ending=("q", "y"),
                 save=None, prompts=None) -> int:
    """Run the interactive editor over `layout`, typing `commands` and then
    `ending` - by default quit, and yes to saving. A run that changed nothing
    is never asked about saving, so it ends with ("q",) alone.

    `save` defaults to the real layout.save, writing to `path`. `prompts`, if
    given, collects every prompt the editor showed. Returns editor.run's code.
    """
    import reloaded.editor as editor_mod

    typed = iter(list(commands) + list(ending))

    def answer(prompt=""):
        if prompts is not None:
            prompts.append(prompt)
        return next(typed)

    monkeypatch.setattr("builtins.input", answer)
    return editor_mod.run(layout, path, r"C:\repos",
                          save or editor_mod.layout_mod.save)


def stub_capture_world(monkeypatch, tmp_path, capture_live, **overrides):
    """Replace everything `cmd_capture` reads besides the tab scan itself.

    `capture_live` stands in for the scan. The rest default to an empty machine:
    no live sessions, no transcripts, the layout at tmp_path/default.json and
    the log at tmp_path/reloaded.log. Pass any of them by name to override it
    (`sessions` with `sessions_at`). Returns the layout and log paths.
    """
    import reloaded.__main__ as main_mod

    path = tmp_path / "default.json"
    log = tmp_path / "reloaded.log"
    stubs = {
        "layout_path": (main_mod, lambda name: path),
        "log_path": (main_mod, lambda: log),
        "capture_live": (main_mod.capture_mod, capture_live),
        "sessions": (main_mod.discover_mod, lambda: []),
        "title_to_cwd": (main_mod.discover_mod, lambda idx: {}),
        "transcript_index": (main_mod.discover_mod, lambda: {}),
        "prune_torn_backups": (main_mod.transcript_mod, lambda d: []),
        "default_projects_dir": (main_mod.discover_mod, lambda: tmp_path),
    }
    unknown = set(overrides) - set(stubs)
    if unknown:
        raise TypeError(f"stub_capture_world has no stub named {sorted(unknown)}")
    for name, (module, stub) in stubs.items():
        monkeypatch.setattr(module, name, overrides.get(name, stub))
    return types.SimpleNamespace(path=path, log=log)
