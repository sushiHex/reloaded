from __future__ import annotations

import subprocess

import pytest

import reloaded.deploy as deploy_mod
from reloaded.deploy import (
    SESSION_STARTED_AT,
    LOOP_VERSION,
    LaunchResult,
    PlanEntry,
    execute,
    human_size,
    launch_window,
    launcher_command,
    open_tab,
    plan_deploy,
    wt_argvs,
)
from conftest import MONITORS, census_of, make_layout as _layout, make_window as _window

from reloaded.agents import tab_label
from reloaded.discover import Census
from reloaded.layout import LAYOUT_VERSION, Layout, Monitor, Tab, Window
from reloaded.paths import norm, shell_marker, shell_marker_parts
from reloaded.pwsh import literal

CHILD_SESSION_CLEAR = "$env:CLAUDE_CODE_CHILD_SESSION=$null"
RESUME_SUPPRESSOR = "$env:CLAUDE_CODE_RESUME_TOKEN_THRESHOLD='999999999'"


def test_the_loop_names_its_shell_s_marker_as_paths_does():
    """Python writes a shell's marker through `paths`, and the loop builds
    its name from its `$PID`. Spelled twice, a rename on one side would leave
    every request unread, and nothing would fail."""
    loop = launcher_command(r"C:\repos\app", 0, 0)
    head, tail = shell_marker_parts()

    assert f"$rlOwn={literal(head)} + $PID + {literal(tail)};" in loop
    assert head + "1234" + tail == str(shell_marker(1234))


def test_the_loop_stamps_its_version_first():
    """Where discover.Shell.loop reads it: first, so nothing a captured
    command or a directory name spells can pass for it."""
    assert launcher_command(r"C:\repos\app", 4, 0).startswith(f"$rlV={LOOP_VERSION}; ")
    assert launcher_command(r"C:\repos\app", 0, 0, parked=True).startswith(
        f"$rlV={LOOP_VERSION}; ")


@pytest.fixture(autouse=True)
def _repos_exist_by_default(monkeypatch):
    """Every fixture in this file uses fabricated paths like C:\\repos\\a that
    are never real directories. Without this, plan_deploy's missing-repo check
    would reclassify every tab in every other test as "missing" instead of
    "to_launch". Tests for the missing-repo behavior itself override this."""
    monkeypatch.setattr(deploy_mod.os.path, "isdir", lambda p: True)


@pytest.fixture(autouse=True)
def _pin_shell_to_pwsh(monkeypatch):
    """shell_executable() depends on whether pwsh is actually installed on
    the machine running the tests — pin it so test output doesn't vary by
    environment. The fallback logic itself is tested separately, unpinned."""
    monkeypatch.setattr(deploy_mod.pwsh, "shell_executable", lambda: "pwsh")


def test_a_claude_tab_sets_up_its_environment_first_in_the_agents_order():
    """The setup is the agent's (agents.Agent.launch_env) and opens the
    launcher, in the order it lists - the text every Claude tab ran before it
    moved there."""
    cmd = launcher_command(r"C:\repos\editor-app", 0, 1024)

    assert cmd.startswith(
        f"$rlV={LOOP_VERSION}; {CHILD_SESSION_CLEAR}; {RESUME_SUPPRESSOR}; Write-Host ")


def test_launcher_never_closes_its_tab():
    """Quitting to restart is common, and a closed tab's place in its window
    is gone for good. When the session ends, the tab waits for an Enter."""
    cmd = launcher_command(r"C:\repos\editor-app", 0, 1024)
    assert cmd.index(SESSION_STARTED_AT) < cmd.index("else { claude ")
    assert cmd.index("Read-Host") > cmd.index("else { claude ")
    # The one exit left is `down`'s, behind the stop in its marker.
    assert cmd.count("{ exit }") == 1
    assert cmd.index("'stop'") < cmd.index("{ exit }") < cmd.index("Read-Host")


def test_launcher_ended_prompt_survives_wt_argument_escaping():
    """wt treats ';' inside an argument as a subcommand separator, so an
    unescaped statement would be torn into extra tabs rather than run."""
    cmd = launcher_command(r"C:\repos\editor-app", 0, 1024)
    escaped = open_tab(Tab(cwd=r"C:\repos\editor-app"), 1024, launch=False)[-1]
    assert "$rlAns=Read-Host" in escaped
    unescaped = [
        i for i, ch in enumerate(escaped) if ch == ";" and (i == 0 or escaped[i - 1] != "\\")
    ]
    assert unescaped == []
    assert cmd.count(";") == escaped.count("\\;")


def test_launcher_uses_continue_and_never_a_fresh_session():
    cmd = launcher_command(r"C:\repos\editor-app", 0, 1024)
    assert "claude --dangerously-skip-permissions --continue" in cmd
    assert "--resume" not in cmd


def test_launcher_never_disables_auto_compact():
    cmd = launcher_command(r"C:\repos\editor-app", 0, 1024)
    assert "DISABLE_AUTO_COMPACT" not in cmd


def test_launcher_includes_a_sleep_only_when_delay_is_positive():
    assert "Start-Sleep" not in launcher_command(r"C:\repos\a", 0, 10)
    assert "Start-Sleep 8" in launcher_command(r"C:\repos\a", 8, 10)


def test_launcher_warns_on_an_oversized_transcript_but_still_continues():
    big = 483 * 1024 * 1024
    cmd = launcher_command(r"C:\repos\editor-app", 0, big)
    assert "483 MB" in cmd
    assert "claude --dangerously-skip-permissions --continue" in cmd


def test_launcher_escapes_single_quotes_in_the_banner():
    cmd = launcher_command(r"C:\repos\it's", 0, 10)
    # A raw apostrophe would terminate the PowerShell single-quoted string.
    assert "it''s" in cmd


NAME = "reloaded-w1-test"


def wt_argv(rect, tabs, delays, sizes):
    """All the invocations as one list, for tests about escaping and order."""
    window, rest = wt_argvs(NAME, rect, tabs, delays, sizes)
    return window + [arg for argv in rest for arg in (";", *argv[3:])]


def test_the_window_is_made_with_its_first_tab_and_the_rest_added_by_name():
    """A tab gets the window's size only if it exists after the window has it:
    Windows Terminal resizes a background tab not when the window is resized
    but when the tab is first shown, by which time its agent has drawn for
    120x30. Measured on a logon restore: 11 of 15 tabs at 120x30, each one
    jumbled when switched to."""
    tabs = [Tab(cwd=r"C:\repos\a", title="a"), Tab(cwd=r"C:\repos\b", title="b"),
            Tab(cwd=r"C:\repos\c", title="c")]
    window, [rest] = wt_argvs(NAME, [221, 228, 1168, 624], tabs, [0, 4, 8], [0, 0, 0])

    assert window[:4] == ["wt", "-w", NAME, "--pos=221,228"]
    assert window.count("new-tab") == 1 and r"C:\repos\a" in window
    assert rest[:3] == ["wt", "-w", NAME], "added to the same window, by name"
    assert "--pos=221,228" not in rest
    assert rest.count("new-tab") == 2 and rest.count(";") == 1
    assert rest.index(r"C:\repos\b") < rest.index(r"C:\repos\c")


def test_a_one_tab_window_has_nothing_to_add():
    _, rest = wt_argvs(NAME, [0, 0, 800, 600], [Tab(cwd=r"C:\repos\a", title="a")],
                       [0], [0])
    assert rest == []


def test_each_planned_window_gets_its_own_name():
    """wt adds to a window it already knows by that name - a previous restore's,
    or the window before this one."""
    lo = _layout([
        _window([0, 0, 800, 600], [Tab(cwd=r"C:\repos\a", title="a")]),
        _window([900, 0, 800, 600], [Tab(cwd=r"C:\repos\b", title="b")]),
    ])
    names = [entry.argv[2] for entry in plan_deploy(lo, Census({}), MONITORS, {})]
    assert len(set(names)) == 2
    assert names != [entry.argv[2] for entry in plan_deploy(lo, Census({}), MONITORS, {})]


def test_wt_argv_places_the_window_and_orders_tabs():
    tabs = [Tab(cwd=r"C:\repos\demo-app", title="demo-app"), Tab(cwd=r"C:\repos\lb", title="lb")]
    argv = wt_argv([221, 228, 1168, 624], tabs, [0, 4], [10, 10])
    assert argv[:4] == ["wt", "-w", NAME, "--pos=221,228"]
    assert argv.count("new-tab") == 2
    assert argv.count(";") == 1
    first = argv.index("new-tab")
    assert argv[first + 1:first + 4] == [
        "--title", "demo-app​", "--suppressApplicationTitle"]
    assert argv[first + 4] == "-d"
    assert argv[first + 5] == r"C:\repos\demo-app"
    # Second tab's directory comes after the separator, preserving order.
    sep = argv.index(";")
    assert r"C:\repos\lb" in argv[sep:]


def test_wt_argv_golden_string_for_a_single_tab():
    tabs = [Tab(cwd=r"C:\repos\demo-app", title="demo-app")]
    argv = wt_argv([10, 20, 800, 600], tabs, [0], [1024])
    assert argv[:11] == [
        "wt", "-w", NAME, "--pos=10,20",
        "new-tab",
        # Named at launch. A tab reloaded did not name shows the running
        # program - `claude` - which matches no repo and no recorded title, so
        # the tab it just opened is one it cannot find again. The invisible
        # mark ending the title says which kind it holds.
        "--title", "demo-app​", "--suppressApplicationTitle",
        "-d", r"C:\repos\demo-app", "pwsh",
    ]
    assert argv[11:13] == ["-NoExit", "-Command"]
    assert len(argv) == 14


def test_wt_argv_uses_the_equals_form_for_pos_so_a_negative_x_is_not_misparsed():
    """A monitor left of the primary has negative virtual-desktop coordinates.
    `--pos -1920,0` would read as two options to wt's parser; `--pos=-1920,0`
    cannot."""
    tabs = [Tab(cwd=r"C:\repos\demo-app", title="demo-app")]
    argv = wt_argv([-1920, 0, 800, 600], tabs, [0], [0])
    assert "--pos=-1920,0" in argv
    assert "--pos" not in argv, "must not appear as a separate token"


def test_plan_omits_a_window_entirely_when_every_tab_is_live():
    tabs = [Tab(cwd=r"C:\repos\demo-app", title="demo-app")]
    lo = _layout([_window([0, 0, 800, 600], tabs)])
    assert plan_deploy(lo, census_of({r"C:\repos\demo-app": 1}), MONITORS, {}) == []


def test_plan_staggers_delays_globally_across_windows():
    lo = _layout([
        _window([0, 0, 800, 600], [
            Tab(cwd=r"C:\repos\a", title="a"), Tab(cwd=r"C:\repos\b", title="b")]),
        _window([900, 0, 800, 600], [Tab(cwd=r"C:\repos\c", title="c")]),
    ])
    plan = plan_deploy(lo, Census({}), MONITORS, {})
    assert plan[0].delays == [0, 4]
    assert plan[1].delays == [8], "the index must continue across windows, not reset"


def test_plan_clamps_a_rect_whose_monitor_disappeared():
    lo = Layout(
        version=LAYOUT_VERSION, saved_ts="t",
        monitors=[Monitor(device=r"\\.\DISPLAY2", primary=False, work=[2560, 0, 5120, 1392], dpi=96)],
        windows=[Window(monitor=r"\\.\DISPLAY2", rect=[2578, 25, 1168, 624],
                        state="normal", dpi=96,
                        tabs=[Tab(cwd=r"C:\repos\a", title="a")])],
    )
    plan = plan_deploy(lo, Census({}), MONITORS, {})  # only DISPLAY1 available now
    x, y, w, h = plan[0].rect
    assert x + w <= 2560, "must be pulled onto the surviving monitor"


def test_wt_argv_escapes_semicolons_inside_the_command():
    """wt splits on `;` inside arguments, so an unescaped launcher becomes one
    tab per statement. Observed live: a 2-tab window opened with 7 tabs."""
    tabs = [Tab(cwd=r"C:\repos\demo-app", title="demo-app")]
    argv = wt_argv([0, 0, 800, 600], tabs, [4], [10])
    command = argv[-1]
    assert ";" in command, "sanity: the command really does contain separators"
    # Every semicolon in the command must be backslash-escaped.
    for i, ch in enumerate(command):
        if ch == ";":
            assert command[i - 1] == "\\", f"unescaped semicolon at {i}: {command!r}"


def test_wt_argv_keeps_the_structural_separator_unescaped():
    tabs = [Tab(cwd=r"C:\repos\a", title="a"), Tab(cwd=r"C:\repos\b", title="b")]
    argv = wt_argv([0, 0, 800, 600], tabs, [0, 4], [10, 10])
    assert ";" in argv, "the between-tabs separator must remain a bare ';' element"
    assert argv.count(";") == 1


def test_wt_argv_escapes_a_semicolon_in_a_repo_path():
    tabs = [Tab(cwd=r"C:\repos\weird;name", title="weird")]
    argv = wt_argv([0, 0, 800, 600], tabs, [0], [10])
    assert r"C:\repos\weird\;name" in argv


def test_single_tab_argv_targets_the_current_window_and_escapes():
    """`launch` builds its argv through the same primitive as `up`, so escaping
    cannot be forgotten at one call site and applied at the other."""
    argv = open_tab(Tab(cwd=r"C:\repos\demo-app"), launch=False)
    assert argv[:3] == ["wt", "-w", "0"], "must target the current window"
    assert argv[3] == "new-tab"
    command = argv[-1]
    for i, ch in enumerate(command):
        if ch == ";":
            assert command[i - 1] == "\\", f"unescaped semicolon: {command!r}"


def test_single_tab_argv_shares_the_new_tab_shape_with_multi_tab():
    single = open_tab(Tab(cwd=r"C:\repos\demo-app"), launch=False)
    multi = wt_argv([0, 0, 800, 600], [Tab(cwd=r"C:\repos\demo-app", title="demo-app")], [0], [0])
    # Everything from `new-tab` onward is produced by the same primitive.
    assert single[3:] == multi[4:]


def test_plan_entries_carry_a_position_derived_window_id():
    lo = _layout([
        _window([0, 0, 800, 600], [Tab(cwd=r"C:\repos\a", title="a")]),
        _window([900, 0, 800, 600], [Tab(cwd=r"C:\repos\b", title="b")]),
    ])
    plan = plan_deploy(lo, Census({}), MONITORS, {})
    assert [e.id for e in plan] == ["w1", "w2"]


DEMO = tab_label("claude", r"C:\repos\demo-app")


@pytest.mark.parametrize("opened, expected", [
    # The only new one, whatever it shows.
    ({42: ["Windows PowerShell"]}, 42),
    ({101: ["Windows PowerShell"], 202: ["x", DEMO]}, 202),
    # It closed mid check, or UIA is briefly unavailable.
    ({101: None, 202: [DEMO]}, 202),
    # Told apart by nothing.
    ({202: [], 101: ["x"]}, 101),
    ({}, None),
], ids=["alone", "by title", "unreadable", "lowest", "none"])
def test_the_window_a_launch_opened_is_told_from_the_others(
        fake_desktop, monkeypatch, opened, expected):
    """Another opened by the user, or restored by Windows Terminal itself,
    while it was looked for."""
    fake_desktop.window(7, DEMO)  # open already
    read = fake_desktop.uiautomation.ControlFromHandle

    def readable(hwnd):
        if opened[hwnd] is None:
            raise OSError("uia")
        return read(hwnd)

    fake_desktop.uiautomation.ControlFromHandle = readable
    monkeypatch.setattr(deploy_mod.subprocess, "Popen", lambda argv, **kw: [
        fake_desktop.window(hwnd, *(titles or [])) for hwnd, titles in opened.items()])

    assert launch_window(["wt"], Tab(cwd=r"C:\repos\demo-app")) == expected


def test_a_window_that_closed_before_its_tabs_were_read_is_not_the_one(
        fake_desktop, fake_clock, monkeypatch):
    monkeypatch.setattr(deploy_mod.subprocess, "Popen", lambda argv, **kw: [
        fake_desktop.window(hwnd, "x") for hwnd in (101, 202)])
    # Both are seen at 0.25s, and read half a second later.
    fake_clock.on_sleep(lambda clock: clock.now > 0.5 and fake_desktop.windows.pop(101, None))

    assert launch_window(["wt"], Tab(cwd=r"C:\repos\demo-app")) == 202


def test_launch_window_returns_none_instead_of_raising_when_popen_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(deploy_mod.win32, "list_wt_windows", lambda: [])

    def raising_popen(*a, **k):
        raise OSError("wt.exe not found")

    monkeypatch.setattr(deploy_mod.subprocess, "Popen", raising_popen)
    assert launch_window(["wt"], Tab(cwd=str(tmp_path)), timeout=1) is None


def test_new_tab_args_uses_whatever_shell_executable_resolves_to(monkeypatch):
    monkeypatch.setattr(deploy_mod.pwsh, "shell_executable", lambda: "powershell")
    args = deploy_mod.new_tab_args(r"C:\repos\demo-app", "Write-Host hi")
    assert "powershell" in args
    assert "pwsh" not in args


def test_human_size_formats_megabytes_and_gigabytes():
    assert human_size(1024 * 1024) == "1 MB"
    assert human_size(483 * 1024 * 1024) == "483 MB"
    assert human_size(2 * 1024 * 1024 * 1024) == "2.0 GB"


def test_plan_passes_transcript_size_through_to_the_banner():
    big = 676 * 1024 * 1024
    lo = _layout([_window([0, 0, 800, 600], [Tab(cwd=r"C:\repos\demo-app", title="demo-app")])])
    plan = plan_deploy(lo, Census({}), MONITORS, {norm(r"C:\repos\demo-app"): big})
    assert "676 MB" in " ".join(plan[0].argv)


def _entry(id_="w1", rect=None, state="normal"):
    return PlanEntry(
        id=id_, state=state, rect=rect or [0, 0, 100, 100],
        tabs=[Tab(cwd=r"C:\repos\a", title="a")], skipped=[], missing=[],
        delays=[0], argv=["wt"],
    )


def test_the_rest_of_the_tabs_go_in_only_once_every_window_is_placed(monkeypatch, fake_clock):
    """Added any earlier, a tab starts at whatever size the window had - and
    a background tab is not resized until it is first shown."""
    events = []
    monkeypatch.setattr(deploy_mod, "launch_window",
                        lambda argv, tab: events.append(("window", argv[0])) or 100)
    monkeypatch.setattr(deploy_mod.win32, "set_geometry", lambda hwnd, rect, state:
                        events.append(("place",)) or deploy_mod.win32.Placed(True, ""))
    monkeypatch.setattr(deploy_mod.win32, "verify_and_fix_geometry", lambda hwnd, rect, state:
                        events.append(("verify",)) or deploy_mod.win32.Placed(True, ""))
    monkeypatch.setattr(deploy_mod.subprocess, "Popen",
                        lambda argv, **kw: events.append(("rest", argv[0])))
    first, second = _entry("w1"), _entry("w2")
    first.argv, first.rest_argvs = ["w1-window"], [["w1-rest"]]
    second.argv, second.rest_argvs = ["w2-window"], []

    execute([first, second])

    assert events == [("window", "w1-window"), ("place",),
                      ("window", "w2-window"), ("place",),
                      ("verify",), ("verify",),
                      ("rest", "w1-rest")]


def test_a_window_too_wide_for_one_command_is_opened_in_several():
    """Past Windows' limit nothing was spawned: the window came back with its
    first tab alone, and `up` again failed the same way."""
    names = [f"repo-{i}" for i in range(20)]
    tabs = [Tab(cwd=rf"C:\repos\{n}", title=n) for n in names]

    _window, rest = wt_argvs(NAME, [0, 0, 800, 600], tabs, [0] * 20, [0] * 20)

    assert len(rest) > 1
    assert all(len(subprocess.list2cmdline(argv)) < 32_767 for argv in rest)
    assert all(argv[:3] == ["wt", "-w", NAME] for argv in rest)
    opened = [argv[i + 1] for argv in rest for i, a in enumerate(argv) if a == "-d"]
    assert opened == [t.cwd for t in tabs[1:]]


def test_the_next_command_waits_for_the_last_one_s_tabs(monkeypatch, fake_clock):
    """Sent any sooner, the two commands' tabs came out mixed."""
    sent, shown = [], [1]

    def spawn(argv, **kw):
        sent.append((argv, shown[0]))
        fake_clock.on_sleep(lambda _s: shown.__setitem__(0, shown[0] + 1))

    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: 100)
    for name in ("set_geometry", "verify_and_fix_geometry"):
        monkeypatch.setattr(deploy_mod.win32, name, lambda hwnd, rect, state:
                            deploy_mod.win32.Placed(True, ""))
    monkeypatch.setattr(deploy_mod.tabs_mod, "list_tab_items",
                        lambda hwnd: [("", None)] * shown[0])
    monkeypatch.setattr(deploy_mod.subprocess, "Popen", spawn)
    entry = _entry("w1")
    entry.rest_argvs = [["b1", ";", "b2", ";", "b3"], ["c1"]]

    execute([entry])

    assert [argv for argv, _shown in sent] == entry.rest_argvs
    assert sent[1][1] == 4


def test_a_window_that_cannot_be_read_still_gets_all_its_tabs(monkeypatch, fake_clock):
    sent = []
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: None)
    monkeypatch.setattr(deploy_mod.subprocess, "Popen", lambda argv, **kw: sent.append(argv))
    entry = _entry("w1")
    entry.rest_argvs = [["b"], ["c"]]

    execute([entry])

    assert sent == [["b"], ["c"]]
    assert fake_clock.now >= deploy_mod.TABS_SHOWN_SECONDS


def test_the_new_window_is_identified_by_its_first_tab_only(monkeypatch):
    """The window holds only that tab when it is looked for. Looking for the
    others could pick another window that happens to show their names."""
    seen = []
    monkeypatch.setattr(deploy_mod, "launch_window",
                        lambda argv, tab: seen.append(tab.title))
    entry = _entry("w1")
    entry.tabs = [Tab(cwd=r"C:\repos\a", title="a"), Tab(cwd=r"C:\repos\b", title="b")]

    execute([entry])

    assert seen == ["a"]


def test_a_window_that_could_not_be_found_still_gets_the_rest_of_its_tabs(monkeypatch):
    """Added by the window's name, not its handle: its sessions start, just
    not necessarily at the right size."""
    rest = []
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: None)
    monkeypatch.setattr(deploy_mod.subprocess, "Popen",
                        lambda argv, **kw: rest.append(argv))
    entry = _entry("w1")
    entry.rest_argvs = [["wt", "-w", "reloaded-w1-x"]]

    execute([entry])

    assert rest == [["wt", "-w", "reloaded-w1-x"]]


def test_the_first_tab_keeps_its_own_spawn_time(monkeypatch):
    """Timed from the later call that added the others, a first tab that never
    started would read as newly spawned - and the one check after `execute`
    would say nothing about it."""
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: 100)
    monkeypatch.setattr(deploy_mod.win32, "set_geometry", lambda hwnd, rect, state:
                        deploy_mod.win32.Placed(True, ""))
    monkeypatch.setattr(deploy_mod.win32, "verify_and_fix_geometry", lambda hwnd, rect, state:
                        deploy_mod.win32.Placed(True, ""))
    monkeypatch.setattr(deploy_mod.time, "sleep", lambda s: None)
    clock = iter([0.0, 1.0, 30.0, 31.0, 32.0])
    monkeypatch.setattr(deploy_mod.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(deploy_mod.subprocess, "Popen", lambda argv, **kw: None)
    entry = _entry("w1")
    entry.rest_argvs = [["wt", "-w", "reloaded-w1-x"]]

    result = execute([entry])[0]

    assert result.spawned_at == 1.0
    assert result.rest_spawned == [30.0]


def test_the_rest_failing_to_spawn_is_recorded(monkeypatch):
    def _refused(argv, **kw):
        raise OSError("wt.exe not found")

    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: None)
    monkeypatch.setattr(deploy_mod.subprocess, "Popen", _refused)
    entry = _entry("w1")
    entry.rest_argvs = [["wt", "-w", "reloaded-w1-x"]]

    result = execute([entry])[0]

    assert result.rest_error == "wt.exe not found"
    assert result.rest_spawned == []


def test_a_command_failing_after_another_keeps_what_that_one_opened(monkeypatch, fake_clock):
    sent = []

    def spawn(argv, **kw):
        if sent:
            raise OSError("no more")
        sent.append(argv)

    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: None)
    monkeypatch.setattr(deploy_mod.subprocess, "Popen", spawn)
    entry = _entry("w1")
    entry.rest_argvs = [["b1", ";", "b2"], ["c"], ["d"]]

    result = execute([entry])[0]

    assert result.rest_spawned == [0.0, 0.0]
    assert result.rest_error == "no more"


def test_execute_batches_the_settle_wait_once_not_per_window(monkeypatch):
    """N windows must pay GEOMETRY_SETTLE_SECONDS once total, not once each -
    the whole point of moving the wait out of win32.set_geometry."""
    hwnds = iter([100, 200, 300])
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: next(hwnds))
    monkeypatch.setattr(deploy_mod.win32, "set_geometry", lambda hwnd, rect, state: deploy_mod.win32.Placed(True, ""))
    monkeypatch.setattr(
        deploy_mod.win32, "verify_and_fix_geometry", lambda hwnd, rect, state: deploy_mod.win32.Placed(True, "")
    )
    sleeps = []
    monkeypatch.setattr(deploy_mod.time, "sleep", lambda s: sleeps.append(s))

    results = execute([_entry("w1"), _entry("w2"), _entry("w3")])

    assert sleeps == [deploy_mod.GEOMETRY_SETTLE_SECONDS]  # one sleep total, not three
    assert [r.placed for r in results] == [True, True, True]


def test_execute_verifies_each_placed_window_with_its_own_target_after_the_wait(monkeypatch, fake_clock):
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: 100)
    monkeypatch.setattr(deploy_mod.win32, "set_geometry", lambda hwnd, rect, state: deploy_mod.win32.Placed(True, ""))
    verify_calls = []
    monkeypatch.setattr(
        deploy_mod.win32,
        "verify_and_fix_geometry",
        lambda hwnd, rect, state: verify_calls.append((hwnd, rect, state))
        or deploy_mod.win32.Placed(True, ""),
    )

    entry = _entry("w1", rect=[1, 2, 3, 4], state="maximized")
    results = execute([entry])

    assert verify_calls == [(100, [1, 2, 3, 4], "maximized")]
    assert results[0].placed is True


def test_execute_skips_settle_and_verify_when_launch_fails(monkeypatch):
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: None)

    def boom(*a, **k):
        raise AssertionError("must not sleep/verify/place when nothing launched")

    monkeypatch.setattr(deploy_mod.win32, "set_geometry", boom)
    monkeypatch.setattr(deploy_mod.win32, "verify_and_fix_geometry", boom)
    monkeypatch.setattr(deploy_mod.time, "sleep", boom)

    results = execute([_entry("w1")])
    assert results == [LaunchResult(window_id="w1", hwnd=None, placed=False)]


def test_execute_skips_settle_and_verify_when_initial_placement_fails(monkeypatch):
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: 100)
    monkeypatch.setattr(deploy_mod.win32, "set_geometry", lambda hwnd, rect, state: deploy_mod.win32.Placed(False, "refused"))

    def boom(*a, **k):
        raise AssertionError("must not sleep/verify a placement that never succeeded")

    monkeypatch.setattr(deploy_mod.win32, "verify_and_fix_geometry", boom)
    monkeypatch.setattr(deploy_mod.time, "sleep", boom)

    results = execute([_entry("w1")])
    # The reason travels with the result: a failure that reached the log as
    # "geometry could not be applied" and nothing else is what left a real
    # wrong-monitor logon undiagnosable.
    #
    # `spawned_at` is a measured duration, so it is checked for presence rather
    # than value - pinning a clock reading would fail on a slower machine.
    assert [(r.window_id, r.hwnd, r.placed, r.why) for r in results] == [
        ("w1", 100, False, "refused")]
    assert results[0].spawned_at is not None


def test_execute_final_placed_reflects_the_verify_step_not_just_the_initial_apply(monkeypatch, fake_clock):
    """Even when the initial set_geometry succeeds, the reported placed
    status is whatever verify_and_fix_geometry ultimately determines - it
    may have had to correct drift, or found the window gone by then."""
    monkeypatch.setattr(deploy_mod, "launch_window", lambda argv, tab: 100)
    monkeypatch.setattr(deploy_mod.win32, "set_geometry", lambda hwnd, rect, state: deploy_mod.win32.Placed(True, ""))
    monkeypatch.setattr(
        deploy_mod.win32, "verify_and_fix_geometry", lambda hwnd, rect, state: deploy_mod.win32.Placed(False, "drift")
    )

    results = execute([_entry("w1")])
    assert results[0].placed is False
