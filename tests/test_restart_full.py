"""`reloaded restart`, whole: what it exits is what it starts again.

The capture, the pinned and parked tabs merged into it, the teardown plan and
the deploy plan each work out for themselves which tab a session is. Where two
of them disagreed, a session was exited and another tab opened in its place, or
one still running was opened a second time. So all of them run here, over fake
windows and processes; only the launch itself is recorded instead of performed.
"""
from __future__ import annotations

import json

import pytest

import reloaded.__main__ as main_mod
import reloaded.agents as agents
import reloaded.capture as capture_mod
import reloaded.deploy as deploy_mod
import reloaded.discover as discover_mod
import reloaded.win32 as win32_mod
from conftest import MONITORS, cli_args, make_layout, make_window
from fakes import FakeTab
from reloaded.layout import Tab, save
from reloaded.paths import layout_path, parked_record

# Bound at import, before the autouse fixture swaps in its empty answer.
real_sessions = discover_mod.sessions

A = "aaaaaaaa-1111-4111-8111-111111111111"
B = "bbbbbbbb-2222-4222-8222-222222222222"
C = "cccccccc-3333-4333-8333-333333333333"


class Machine:
    def __init__(self, root, desk, procs, capsys):
        self.root, self.desk, self.procs, self.capsys = root, desk, procs, capsys
        self.shells, self.threads, self.items, self.launched = {}, {}, {}, []
        self.pids = iter(range(100, 1000, 10))
        desk.on_key(self._key)

    def repo(self, name):
        (self.root / name).mkdir(exist_ok=True)
        return str(self.root / name)

    def session(self, hwnd, name, kind, thread, *, readable=True, quits=True, argv=None):
        """A session in a tab of window `hwnd`, whose tab the strip shows only
        if `readable`. Its pid.

        A Claude's command names the conversation it was started in, which is
        not the one it is in now."""
        cwd, shell, pid = self.repo(name), next(self.pids), next(self.pids)
        agent = agents.AGENTS[kind]
        if argv is None:
            argv = [agent.binary] + ["--resume", "00000000-before"] * (kind == "claude")
        self.procs.add(shell, "pwsh.exe")
        self.procs.add(pid, agent.process, ppid=shell, cwd=cwd, argv=argv)
        self.shells[shell], self.threads[pid] = hwnd, thread
        if hwnd not in self.desk.windows:
            self.desk.window(hwnd)
        if readable:
            self.tab(hwnd, name, kind, pid if quits else None)
        return pid

    def tab(self, hwnd, name, kind, pid=None):
        item = FakeTab(self.desk, hwnd, agents.tab_label(kind, name))
        self.desk.windows[hwnd].append(item)
        self.desk.selected.setdefault(hwnd, item)
        self.items[id(item)] = (item, pid, agents.AGENTS[kind].quit_keys[-1])

    def _key(self, item, key):
        _item, pid, last = self.items.get(id(item), (None, None, None))
        if pid and key == last:
            self.procs.end(pid)

    def saved(self, *windows):
        save(make_layout([make_window([0, 0, 800, 600], list(tabs)) for tabs in windows]),
             layout_path("default"))

    def saved_tab(self, name, kind, thread="", **kw):
        return Tab(cwd=self.repo(name), title=name, agent=kind, session_id=thread, **kw)

    def park(self, name, thread, kind="codex", hwnd=None):
        """The record of a parked tab: closed, or open in window `hwnd`."""
        cwd = self.repo(name)
        if hwnd is not None:
            self.procs.add(2000, "pwsh.exe")
            self.shells[2000] = hwnd
            self.tab(hwnd, name, kind)
        parked_record(cwd, kind).write_text(json.dumps({
            "cwd": cwd, "agent": kind, "command": agents.launching(kind, "", thread),
            "shell_pid": 2000, "shell_created": 2000 * 1000}), encoding="utf-8")

    def restart(self):
        main_mod.cmd_restart(cli_args(repos_root=str(self.root)))
        return self.capsys.readouterr().out

    def running(self):
        return {pid for pid in self.threads if pid in self.procs.procs}

    def opened(self):
        """(kind, conversation, parked) of each tab opened; the conversation is
        in the command it is opened with."""
        out = []
        for entry in self.launched:
            # `wt` takes a command per tab, `;` between them.
            scripts = [arg for argv in (entry.argv, *entry.rest_argvs)
                       for arg in argv if arg.startswith("$rlV=")]
            for tab, script in zip(entry.tabs, scripts):
                assert tab.session_id in script
                out.append((tab.agent, tab.session_id, tab.parked))
        return sorted(out)


@pytest.fixture
def machine(monkeypatch, tmp_path, fake_desktop, fake_processes, capsys):
    m = Machine(tmp_path, fake_desktop, fake_processes, capsys)
    monkeypatch.setattr(discover_mod, "sessions", real_sessions)
    monkeypatch.setattr(discover_mod, "transcript_index", lambda *a, **k: {})
    monkeypatch.setattr(discover_mod, "held_threads",
                        lambda pid, kind: [m.threads[pid]] if m.threads.get(pid) else [])
    monkeypatch.setattr(win32_mod, "list_monitors", lambda: MONITORS)
    monkeypatch.setattr(win32_mod, "get_geometry",
                        lambda hwnd: ([0, 0, 800, 600], "normal", MONITORS[0].device, 96))
    monkeypatch.setattr(win32_mod, "frame_inset", lambda hwnd: [0, 0, 0, 0])
    monkeypatch.setattr(win32_mod, "tab_shells", lambda: m.shells)
    monkeypatch.setattr(deploy_mod, "execute", lambda plan: m.launched.extend(plan) or [])
    return m


def test_every_session_exited_is_started_again_in_its_conversation(machine):
    """A Claude and a Codex in one directory among them: one target per
    directory exited the first and left the other as it was."""
    machine.session(1, "app", "claude", A)
    machine.session(1, "app", "codex", B)
    machine.session(2, "site", "codex", C)

    machine.restart()

    assert machine.running() == set()
    assert machine.opened() == [("claude", A, False), ("codex", B, False), ("codex", C, False)]


def test_a_pinned_session_is_restarted_as_any_other(machine):
    machine.session(1, "app", "codex", A)
    machine.saved([machine.saved_tab("app", "codex", A, pinned=True)])

    machine.restart()

    assert machine.running() == set()
    assert machine.opened() == [("codex", A, False)]


def test_a_session_beside_a_parked_one_s_record_comes_back_as_itself(machine):
    """Two Codex tabs, A since parked and closed, before any capture saw it
    parked. A's record took the one Codex tab left, which was B's: B was
    exited, and A's parked tab opened in its place."""
    machine.session(1, "app", "claude", C)
    machine.session(1, "app", "codex", B)
    machine.park("app", A)
    machine.saved([machine.saved_tab("app", "claude", C), machine.saved_tab("app", "codex", A),
                   machine.saved_tab("app", "codex", B)])

    machine.restart()

    assert machine.running() == set()
    # A's own id gives way to its record's command.
    assert machine.opened() == [("claude", C, False), ("codex", "", True), ("codex", B, False)]


def test_the_latest_conversation_there_may_be_the_parked_one_s(machine):
    """The only Claude running there, by `--continue`, beside a closed parked
    one that was used last. By its command alone it came back as that one."""
    machine.session(1, "app", "claude", A, argv=["claude", "--continue"])
    machine.park("app", B, "claude")
    machine.saved([machine.saved_tab("app", "claude", A), machine.saved_tab("app", "claude", B)])

    machine.restart()

    assert machine.running() == set()
    assert machine.opened() == [("claude", "", True), ("claude", A, False)]


def test_an_open_parked_tab_is_not_opened_again(machine):
    """The Claude beside it was started in that conversation too. Which one it
    is in now is not known, and by its command it was taken for the parked
    tab - and the parked one opened as an ordinary session."""
    machine.session(1, "app", "claude", "", argv=["claude", "--resume", A])
    machine.park("app", A, "claude", hwnd=1)

    machine.restart()

    assert machine.running() == set()
    assert machine.opened() == [("claude", "", False)]


@pytest.mark.parametrize("parked", [False, True])
def test_a_codex_that_would_come_back_empty_is_left_running(machine, parked):
    """Started as plain `codex`, and nothing says which conversation it is in.
    Nor is it the parked one, whose tab is closed."""
    left = machine.session(1, "app", "codex", "")
    machine.session(1, "site", "claude", C)
    if parked:
        machine.park("app", A)

    out = machine.restart()

    assert machine.running() == {left}
    assert "would not bring its session back" in out


def test_a_pinned_session_the_capture_could_not_see_is_not_opened_twice(machine):
    """Its window's tabs could not be read, and its pin put the saved tab into
    the capture for it."""
    pinned = machine.session(2, "app", "codex", A, readable=False)
    machine.session(1, "site", "claude", C)
    machine.saved([machine.saved_tab("site", "claude", C)],
                  [machine.saved_tab("app", "codex", A, pinned=True)])

    machine.restart()

    assert machine.running() == {pinned}
    assert machine.opened() == [("claude", C, False)]


def test_a_session_never_saved_nor_captured_is_left_running(machine):
    """In the directory of one that is restarted: it was exited in its place,
    or passed for it afterwards."""
    unseen = machine.session(2, "app", "claude", B, readable=False)
    machine.session(1, "app", "claude", A)

    machine.restart()

    assert machine.running() == {unseen}
    assert machine.opened() == [("claude", A, False)]


def test_a_session_that_will_not_quit_is_not_opened_beside_itself(machine):
    stuck = machine.session(1, "app", "claude", A, quits=False)
    machine.session(1, "site", "claude", B)

    machine.restart()

    assert machine.running() == {stuck}
    assert machine.opened() == [("claude", B, False)]


def test_a_session_whose_directory_is_gone_is_left_running(machine, monkeypatch):
    """It cannot be started there again."""
    left = machine.session(1, "app", "claude", A)
    machine.session(1, "site", "claude", B)
    real = deploy_mod.os.path.isdir
    monkeypatch.setattr(deploy_mod.os.path, "isdir",
                        lambda p: not str(p).endswith("app") and real(p))

    machine.restart()

    assert machine.running() == {left}
    assert machine.opened() == [("claude", B, False)]


def test_a_session_started_meanwhile_is_not_the_one_exited(machine):
    """Someone starts another in the same directory during the teardown. The
    latest conversation there may be that one's by now."""
    machine.session(1, "app", "claude", A, argv=["claude", "--continue"])
    machine.desk.on_key(lambda item, key: key == "{Enter}" and machine.procs.add(
        999, "claude.exe", cwd=machine.repo("app")))

    machine.restart()

    assert machine.opened() == [("claude", A, False)]
