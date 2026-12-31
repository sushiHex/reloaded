"""`reloaded restart <repo>`: named sessions, each brought back in its own tab.

Run against conftest's fakes. Each tab is a shell in the fake process table with
its agent session under it, and the real plan_down and execute_down read the tab
strip and type into it. A session keeps its pid until it really quits, so a
timeout cannot pass for a restart.
"""
from __future__ import annotations

import re
import time
import types

import pytest

import reloaded.__main__ as main_mod
from conftest import cli_args, make_layout, make_window
from reloaded import agents, relaunch
from reloaded.discover import LOOP_VERSION
from reloaded.layout import Tab, save
from reloaded.paths import layout_path, relaunch_script_path, restart_marker_dir, shell_marker

LOOP = f"pwsh -NoExit -Command $rlV={LOOP_VERSION}; while ($true) {{ claude }}"
HAND = r"C:\Program Files\PowerShell\7\pwsh.exe"
ANOTHER_VERSION = f"pwsh -NoExit -Command $rlV={LOOP_VERSION + 1}; while ($true) {{ claude }}"

CLAUDE_QUIT = ["{Esc}", "/exit", "{Enter}"]


class Machine:
    """A Terminal window, and the sessions in its tabs."""

    def __init__(self, desk, procs, capsys):
        self.desk, self.procs, self.capsys = desk, procs, capsys
        self.pids = iter(range(100, 1000, 10))
        self.tabs = []
        self.armed = []         # per session that quit: the requests waiting then
        self.written = []       # the shells the launcher was written into
        self.reopened = []      # the directories given a new tab
        self.starts = True      # whether what the restart starts does its work
        desk.window(1)
        desk.on_key(self._key)

    def session(self, cwd, kind="claude", argv=None, shell=0, created=None):
        """A running session. In no tab this tool can see, without `shell`."""
        cwd = cwd if ":" in cwd else rf"C:\repos\{cwd}"
        agent = agents.AGENTS[kind]
        return self.procs.add(next(self.pids), agent.process, ppid=shell, cwd=cwd,
                              argv=argv or [agent.binary], created=created)

    def back(self, cwd, kind="claude", shell=0):
        """A session the restart brought back, started now."""
        return self.session(cwd, kind, shell=shell, created=time.time())

    def tab(self, name, loop=LOOP, then="loops", kind="claude", argv=None, hwnd=1):
        """A tab holding a session. `then` is what its shell does once that has
        quit: "loops" takes the request waiting for it and starts the session
        again; "fails" takes it, and what it starts dies; "prompt" sits at its
        prompt; "deaf" does too, and starts nothing that is written into it;
        "closes" goes, and its tab with it; "ends" goes, leaving its tab.
        None: the session never quits."""
        shell = self.procs.add(next(self.pids), "pwsh.exe", argv=[loop])
        self.procs.shells[shell.pid] = hwnd
        t = types.SimpleNamespace(shell=shell.pid, then=then, kind=kind,
                                  item=self.desk.add_tab(hwnd, name),
                                  session=self.session(name, kind, argv, shell.pid))
        self.tabs.append(t)
        return t

    def _key(self, item, key):
        for t in self.tabs:
            if t.item is item and t.then and key == agents.AGENTS[t.kind].quit_keys[-1]:
                self._quit(t)

    def _quit(self, t):
        self.procs.end(t.session.pid)
        self.armed.append([p.read_text() + " " + p.name
                           for p in restart_marker_dir().glob("*.marker")])
        if t.then in ("loops", "fails") and shell_marker(t.shell).exists():
            shell_marker(t.shell).unlink()
            if t.then == "loops":
                t.session = self.back(t.session.cwd_path, t.kind, t.shell)
        if t.then in ("closes", "ends"):
            self.procs.end(t.shell)
        if t.then == "closes":
            self.desk.windows[1].remove(t.item)

    def popen(self, argv, **kw):
        """What the restart starts: `wt` for a new tab, or the process that
        writes the launcher into a shell's console."""
        if argv[0] == "wt":
            cwd = argv[argv.index("-d") + 1]
            self.reopened.append(cwd)
            if self.starts:
                self.back(cwd)
            return None
        if not self.starts:
            return types.SimpleNamespace(
                returncode=1, communicate=lambda timeout: (b"", b"OSError: no console"))
        shell = int(re.search(r"type_into_console\((\d+), ", argv[-1])[1])
        self.written.append(shell)
        [t] = [t for t in self.tabs if t.shell == shell]
        if t.then != "deaf":
            t.session = self.back(t.session.cwd_path, t.kind, shell)
        return types.SimpleNamespace(returncode=0, communicate=lambda timeout: (b"", b""))

    def restart(self, *repos, **kw):
        rc = main_mod.cmd_restart(cli_args(repos=list(repos), **kw))
        return rc, self.capsys.readouterr().out

    def untouched(self):
        return (self.desk.typed == [] and self.written == [] and self.reopened == []
                and list(restart_marker_dir().iterdir()) == [])


@pytest.fixture
def world(monkeypatch, fake_desktop, fake_processes, capsys):
    machine = Machine(fake_desktop, fake_processes, capsys)
    monkeypatch.setattr(relaunch.subprocess, "Popen", machine.popen)
    monkeypatch.setattr(main_mod.discover_mod, "transcript_index", lambda *a, **k: {})
    return machine


def _request(t):
    return f"restart {shell_marker(t.shell).name}"


# ── a tab running reloaded's loop ────────────────────────────────────────


def test_a_named_session_comes_back_in_its_own_tab(world):
    a = world.tab("app-a")
    world.tab("app-b")
    old = a.session.pid

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert f"restarted in place -> C:\\repos\\app-a (pid {a.session.pid})" in out
    assert a.session.pid != old
    # Only its own tab was typed into, by way of its own shell's marker.
    assert world.desk.typed == [(1, a.item, k) for k in CLAUDE_QUIT]
    assert world.armed == [[_request(a)]]
    # And nothing else about the desktop, or the saved layout, changed.
    assert (world.written, world.reopened) == ([], [])
    assert (world.desk.closed_tabs, world.desk.close_attempts) == ([], [])
    assert not layout_path("default").exists()


def test_only_the_tab_in_the_session_s_own_window_is_typed_into(world):
    """An idle shell can be in a tab of the same name, in the window in front:
    the quit keys went there, and the session was said never to have quit."""
    world.desk.add_tab(1, "app-a")
    world.desk.window(2)
    a = world.tab("app-a", hwnd=2)

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert world.desk.typed == [(2, a.item, k) for k in CLAUDE_QUIT]


def test_several_are_each_armed_as_their_own_turn_comes(world):
    """Armed up front, the last marker would spend every earlier session's
    exit wait ageing toward its TTL."""
    a, b = world.tab("app-a"), world.tab("app-b")

    rc, out = world.restart("app-a", "app-b")

    assert rc == 0, out
    assert world.armed == [[_request(a)], [_request(b)]]


@pytest.mark.parametrize("loop, promised", [(LOOP, True), (HAND, False)])
def test_a_session_that_never_quit_is_left_armed(world, loop, promised):
    """Its old process is still there, so a poll that accepted any pid would
    call it restarted, and a second one would share its transcript. It may yet
    exit a moment later: disarmed, it would not come back. Only a tab known to
    run the loop is promised that."""
    a = world.tab("app-a", loop, then=None)

    rc, out = world.restart("app-a")

    assert rc == 1
    assert "never exited" in out and "restarted in place" not in out
    assert ("still armed" in out) is promised
    assert shell_marker(a.shell).exists()
    assert (world.written, world.reopened) == ([], [])


@pytest.mark.parametrize("starts, rc", [(True, 0), (False, 1)])
def test_a_tab_that_closed_is_reopened(world, starts, rc):
    a = world.tab("app-a", then="closes")
    world.starts = starts

    got, out = world.restart("app-a")

    assert got == rc, out
    assert "reopening" in out and ("start it by hand" in out) is not starts
    assert world.reopened == [r"C:\repos\app-a"]
    assert not shell_marker(a.shell).exists()


@pytest.mark.parametrize("meanwhile", [
    "nothing", "another tab closes", "the strip cannot be read"])
def test_a_tab_still_there_gets_no_second_one(world, meanwhile):
    """It is open on purpose, showing the error, and its window may count fewer
    tabs all the same. A second tab would resume the conversation the first may
    still be starting."""
    world.tab("app-a", then="fails")
    other = world.tab("app-b")

    def happens(item, key):
        if meanwhile == "another tab closes":
            world.desk.windows[1] = [t for t in world.desk.windows[1] if t is not other.item]
        elif meanwhile == "the strip cannot be read" and key == CLAUDE_QUIT[-1]:
            world.desk.unreadable.add(1)

    world.desk.on_key(happens)

    rc, out = world.restart("app-a")

    assert rc == 1 and "still has its tab" in out
    assert world.reopened == []


def test_a_marker_that_will_not_delete_does_not_stop_the_reopen(world):
    """It is the closed shell's own: the new tab's shell has another pid and
    never reads it."""
    a = world.tab("app-a", then="closes")
    held = []
    # A file Python has open is one Windows will not delete.
    world.desk.on_key(lambda item, key: held.append(shell_marker(a.shell).open()))

    rc, out = world.restart("app-a")

    for handle in held:
        handle.close()
    assert "could not remove the restart marker" in out
    assert (rc, world.reopened) == (0, [r"C:\repos\app-a"]), out


def test_a_codex_session_comes_back_with_the_command_it_was_running(world):
    """Read while it runs. Read off its dead pid instead, it is "", and the
    relaunch takes Codex's default - which turns approvals and the sandbox off
    in a session that had them."""
    a = world.tab("app-a", HAND, then="prompt", kind="codex",
                  argv=["codex", "resume", "--last"])

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert [k for _, _, k in world.desk.typed] == ["{Esc}", "{Ctrl}c"]
    script = relaunch_script_path(a.shell).read_text(encoding="utf-8-sig")
    assert "codex resume --no-daemon --last" in script
    assert "--dangerously-bypass-approvals-and-sandbox" not in script


@pytest.mark.parametrize("kind, argv, asked", [
    ("claude", ["claude", "--resume", "11111111-old", "--chrome"],
     "claude --chrome --resume 22222222-new"),
    ("codex", ["codex", "resume", "--last"], "codex resume --no-daemon 22222222-new"),
    # Its loop's own command opens the latest, which is that one - and after
    # the next `/clear` too.
    ("claude", ["claude", "--continue"], "restart"),
])
def test_a_session_comes_back_in_the_conversation_it_is_in(world, monkeypatch, kind, argv, asked):
    """After `/clear`. Its loop's own command is how the tab was launched, and
    run again it brought back the conversation from before."""
    a = world.tab("app-a", kind=kind, argv=argv)
    monkeypatch.setattr(main_mod.discover_mod, "held_threads", lambda pid, kind: ["22222222-new"])

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert world.armed == [[f"{asked} {shell_marker(a.shell).name}"]]


def test_a_session_whose_command_is_unreadable_is_left_to_its_own_loop(world, monkeypatch):
    """The loop knows its command. The one made up for it here is Codex's
    default, which turns off the approvals and the sandbox it may have had."""
    a = world.tab("app-a", kind="codex", argv=["codex", "resume", "--last"])
    a.session.fail["cmdline"] = PermissionError("denied")
    monkeypatch.setattr(main_mod.discover_mod, "held_threads", lambda pid, kind: ["22222222-new"])

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert world.armed == [[_request(a)]]


def test_an_unreadable_one_whose_loop_starts_it_empty_is_named_too(world, monkeypatch):
    """What is known of its conversation does not reach the loop, which runs
    its own command: the saved one, as far as anything says."""
    a = world.tab("app-a", kind="codex", argv=["codex"])
    a.session.fail["cmdline"] = PermissionError("denied")
    monkeypatch.setattr(main_mod.discover_mod, "held_threads", lambda pid, kind: ["22222222-new"])
    save(make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=r"C:\repos\app-a", title="app-a", agent="codex", command="codex")])]),
        layout_path("default"))

    _rc, out = world.restart("app-a")

    assert world.armed == [[_request(a)]]
    assert "EMPTY" in out and "running: codex\n" in out


def test_a_hand_started_one_comes_back_in_its_conversation_all_the_same(world, monkeypatch):
    """No loop knows its command, so the saved one stands in for it - but not
    for the conversation it is in."""
    a = world.tab("app-a", HAND, then="prompt", kind="codex", argv=["codex"])
    a.session.fail["cmdline"] = PermissionError("denied")
    monkeypatch.setattr(main_mod.discover_mod, "held_threads", lambda pid, kind: ["22222222-new"])
    save(make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=r"C:\repos\app-a", title="app-a", agent="codex",
            command="codex resume 11111111-old --search")])]), layout_path("default"))

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert world.armed == [[_request(a)]]
    script = relaunch_script_path(a.shell).read_text(encoding="utf-8-sig")
    assert "codex resume --no-daemon 22222222-new --search" in script


def test_a_session_that_will_come_back_empty_is_named_before_it_quits(world):
    """Said afterwards it is a post-mortem: the choice it offers is gone."""
    world.tab("app-a", kind="codex", argv=["codex"])
    said = []
    world.desk.on_key(lambda item, key: said.append(world.capsys.readouterr().out))

    world.restart("app-a")

    assert "EMPTY" in said[0]


# ── another session opened there meanwhile ───────────────────────────────


@pytest.fixture
def opened_meanwhile(world):
    """Opens a session of a kind in app-a, in a shell of its own, as the first
    key is typed: before the one asked for is back."""
    def of(kind):
        shell = world.procs.add(next(world.pids), "pwsh.exe").pid

        def opens(item, key):
            if key == "{Esc}":
                time.sleep(0.5)     # later than the restart began
                world.back("app-a", kind, shell)

        world.desk.on_key(opens)
    return of


@pytest.mark.parametrize("kind", ["codex", "claude"])
@pytest.mark.parametrize("then, said", [
    ("fails", "still has its tab"),
    ("closes", "start it by hand"),
])
def test_it_is_not_reported_as_the_restart_that_failed(world, opened_meanwhile, kind, then, said):
    world.tab("app-a", then=then)
    world.starts = False
    opened_meanwhile(kind)

    rc, out = world.restart("app-a")

    assert rc == 1, out
    assert "restarted in place" not in out and said in out


@pytest.mark.parametrize("kind", ["codex", "claude"])
def test_nor_in_place_of_the_one_that_worked(world, opened_meanwhile, kind):
    a = world.tab("app-a")
    opened_meanwhile(kind)

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert f"(pid {a.session.pid})" in out


# ── a shell its user started ─────────────────────────────────────────────


def test_a_hand_started_session_is_brought_back_into_its_shell(world):
    """Its shell only returns to a prompt, tab and all: nothing took the
    request, which left there would fire on the user's next quit in the tab
    the launcher has just upgraded."""
    a = world.tab("app-a", HAND, then="prompt")
    world.tab("app-b")

    rc, out = world.restart("app-a", "app-b")

    assert rc == 0, out
    assert world.written == [a.shell]
    assert world.reopened == [] and not shell_marker(a.shell).exists()
    assert out.count("now upgraded") == 1


def test_a_hand_tab_upgraded_earlier_takes_the_request_itself(world):
    """Its loop runs inside the hand shell, which its command line does not
    show. Anything written would land in the session the loop just started."""
    world.tab("app-a", HAND)

    rc, out = world.restart("app-a")

    assert rc == 0, out
    assert world.written == []


@pytest.mark.parametrize("loop, brought_back", [(HAND, True), (LOOP, False)])
def test_a_session_gone_before_its_turn(world, loop, brought_back):
    """Nothing was armed for it, so no marker being there says nothing about a
    loop having taken one. A hand shell is at its prompt, and is written into;
    a loop is at a prompt of its own, and is not."""
    a = world.tab("app-a")
    b = world.tab("app-b", loop, then="prompt")
    gone = b.session.pid
    world.desk.on_key(lambda item, key: world.procs.end(gone))

    rc, out = world.restart("app-a", "app-b")

    assert (rc == 0) is brought_back, out
    assert world.written == ([b.shell] if brought_back else [])
    assert {item for _, item, _ in world.desk.typed} == {a.item}


@pytest.mark.parametrize("then, starts, why", [
    ("ends", True, "is gone"), ("prompt", False, "no console"),
    ("deaf", True, "did not come back")])
def test_a_session_that_cannot_be_brought_back_is_reported(world, then, starts, why):
    world.tab("app-a", HAND, then=then)
    world.starts = starts

    rc, out = world.restart("app-a")

    assert rc == 1
    assert why in out and "start it by hand" in out
    assert world.reopened == [], "its tab is still there"


# ── refused whole, before anything quits ─────────────────────────────────


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_loop_of_another_version_refuses_the_batch(world, dry_run):
    """It may read a request differently, or not at all."""
    world.tab("app-a", ANOTHER_VERSION)
    world.tab("app-b")

    rc, out = world.restart("app-a", "app-b", dry_run=dry_run)

    assert rc == 1 and world.untouched()
    assert "another version" in out and "reopen" in out


def test_a_repo_that_is_not_running_is_refused(world):
    world.tab("app-a")

    rc, out = world.restart("app-b")

    assert rc == 1 and world.untouched()
    assert r"Not running: C:\repos\app-b" in out


def test_a_repo_with_no_visible_tab_refuses_the_batch(world):
    """`restart a b` where UIA resolves only a's tab used to restart a, skip b
    silently, and return 0 - with b's marker left armed."""
    world.tab("app-a")
    world.session("app-b")

    rc, out = world.restart("app-a", "app-b")

    assert rc == 1 and world.untouched()
    assert r"No Windows Terminal tab found for C:\repos\app-b" in out


@pytest.mark.parametrize("kinds", [("claude", "codex"), ("claude", "claude")])
def test_two_sessions_in_one_directory_refuse_the_batch(world, kinds):
    """Nothing says which tab holds which, and equal kinds make them no more
    identifiable."""
    world.tab("alone")
    for kind in kinds:
        world.tab("shared", kind=kind)

    rc, out = world.restart("alone", "shared")

    assert rc == 1 and world.untouched()
    assert rf"2 agent sessions share C:\repos\shared ({', '.join(kinds)})" in out
    assert "which tab holds" in out and "own directory" in out
    assert "Nothing was restarted" in out


def test_a_shared_directory_elsewhere_refuses_nothing(world):
    world.tab("alone")
    world.tab("shared")
    world.tab("shared", kind="codex")

    rc, out = world.restart("alone")

    assert rc == 0, out


def test_two_directories_of_one_name_are_refused_for_that_reason(world):
    """#60: a tab is found by its title, its directory's name, so neither
    twin's tab could be found - and the refusal blamed Windows Terminal and
    UIA. Case does not separate them: Windows paths are case-insensitive."""
    world.session(r"C:\repos\a\twin")
    world.session(r"C:\repos\b\Twin")

    rc, out = world.restart(r"C:\repos\a\twin")

    assert rc == 1 and world.untouched()
    assert ("2 running sessions are in directories named twin, among them "
            r"C:\repos\a\twin") in out
    assert "Rename one of the directories" in out
    assert "UIA" not in out


# ── --dry-run ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("loop, upgraded", [(LOOP, False), (HAND, True)])
def test_a_dry_run_says_what_would_happen_from_one_walk(world, monkeypatch, loop, upgraded):
    """A hand-started tab runs the loop from then on: the one consequence a
    preview is worth having for. One census answers for the refusals and the
    teardown plan both."""
    world.tab("app-a", loop)
    walks = []
    census = main_mod.discover_mod.census
    monkeypatch.setattr(main_mod.discover_mod, "census",
                        lambda: walks.append(1) or census())

    rc, out = world.restart("app-a", dry_run=True)

    assert rc == 0 and world.untouched()
    assert r"Would restart C:\repos\app-a" in out
    assert ("Started by hand" in out and "upgraded" in out) is upgraded
    assert walks == [1]
