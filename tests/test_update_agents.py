"""A logon restore updates Codex once, before opening its tabs.

After a reboot every restored Codex tab stopped at Codex's own "Update
available" menu. Updating ahead of the tabs replaces the menu, so what matters
is that it runs once, first, and can never keep the tabs from opening.
"""
from __future__ import annotations

import subprocess
import sys
import types
from collections import Counter

import pytest

from conftest import cli_args, make_layout, make_window
import reloaded.__main__ as main_mod
import reloaded.deploy as deploy_mod
import reloaded.discover as discover_mod
import reloaded.paths as paths_mod
import reloaded.readiness as readiness_mod
from reloaded.layout import Tab

CODEX = r"C:\bin\codex.exe"


def _layout(*kinds):
    return make_layout([make_window([0, 0, 800, 600], [
        Tab(cwd=rf"C:\repos\r{i}", title=f"r{i}", agent=kind)
        for i, kind in enumerate(kinds)])])


@pytest.fixture
def updater(monkeypatch):
    """The updater's process, faked at Popen: `calls` holds each launch, and
    `result` is its exit code or what waiting for it raises."""
    fake = types.SimpleNamespace(calls=[], result=0)

    class Proc:
        def __init__(self, argv, **kwargs):
            fake.calls.append((argv, kwargs))

        def wait(self, timeout=None):
            assert timeout == readiness_mod.UPDATE_WAIT_SECONDS
            if isinstance(fake.result, Exception):
                raise fake.result
            return fake.result

    monkeypatch.setattr(readiness_mod.shutil, "which", lambda name: CODEX)
    monkeypatch.setattr(readiness_mod.subprocess, "Popen", Proc)
    return fake


def _update(lo, running=()):
    said = []
    readiness_mod.update_agents(lo, lambda: Counter(running), said.append)
    return said


def test_codex_updates_once_however_many_tabs_it_has(updater):
    said = _update(_layout("codex", "claude", "codex"))

    (argv, kwargs), = updater.calls
    assert argv == [CODEX, "update"]
    assert kwargs["creationflags"] == 0x08000000, "a window at every logon"
    assert kwargs["stdin"] == subprocess.DEVNULL, "a question would wait forever"
    assert len(said) == 1 and "[warn]" not in said[0]


def test_a_layout_without_codex_updates_nothing(updater):
    assert _update(_layout("claude", "")) == []
    assert updater.calls == []


def test_a_parked_codex_tab_is_no_reason_to_update(updater):
    lo = _layout("codex")
    lo.windows[0].tabs[0].parked = True
    assert _update(lo) == []
    assert updater.calls == []


def test_an_unreadable_process_list_does_not_stop_the_restore(updater):
    def unreadable():
        raise OSError("no snapshot")

    said = []
    readiness_mod.update_agents(_layout("codex"), unreadable, said.append)
    assert "no snapshot" in said[0] and updater.calls == []


def test_an_update_still_running_is_not_a_tabs_session(fake_processes):
    """It is a codex.exe in some directory. Counted as that directory's
    session, it kept the saved Codex tab there from being opened."""
    cwd = r"C:\repos\r0"
    fake_processes.add(50, "codex.exe", cwd=cwd, argv=[CODEX, "update"])
    assert not discover_mod.census().running()

    fake_processes.add(51, "codex.exe", cwd=cwd, argv=[CODEX, "resume", "--last"])
    assert sum(discover_mod.census().running().values()) == 1


def test_a_running_codex_is_not_updated_under_its_session(updater):
    _update(_layout("codex"), running=[(r"c:\elsewhere", "codex")])
    assert updater.calls == []

    _update(_layout("codex"), running=[(r"c:\elsewhere", "claude")])
    assert len(updater.calls) == 1


@pytest.mark.parametrize("result, expected", [
    (1, "failed (exit 1)"),
    (subprocess.TimeoutExpired("codex", 120), "still running"),
])
def test_an_update_that_does_not_succeed_is_only_reported(updater, result, expected):
    updater.result = result
    said, = _update(_layout("codex"))
    assert said.startswith("[warn]") and expected in said


def test_an_updater_that_cannot_start_is_only_reported(monkeypatch, updater):
    def refuse(*a, **k):
        raise OSError("blocked")

    monkeypatch.setattr(readiness_mod.subprocess, "Popen", refuse)
    said, = _update(_layout("codex"))
    assert said.startswith("[warn]") and "blocked" in said


def test_a_slow_update_is_left_running_and_not_waited_for(monkeypatch):
    """With a real process: killed, it would leave half an install; captured
    through a pipe, it would hold the restore until it was done."""
    import reloaded.agents as agents_mod

    procs = []
    real = subprocess.Popen

    def spawn(*a, **k):
        procs.append(real(*a, **k))
        return procs[-1]

    slow = agents_mod.Agent(**{
        **agents_mod.CODEX.__dict__,
        "update_args": ("-I", "-c", "import time; print('begun', flush=True); time.sleep(60)")})
    monkeypatch.setitem(agents_mod.AGENTS, "codex", slow)
    monkeypatch.setattr(readiness_mod.shutil, "which", lambda name: sys.executable)
    monkeypatch.setattr(readiness_mod.subprocess, "Popen", spawn)
    monkeypatch.setattr(readiness_mod, "UPDATE_WAIT_SECONDS", 0.2)

    said, = _update(_layout("codex"))
    proc, = procs
    try:
        assert "still running" in said
        assert proc.poll() is None, "the update was killed"
    finally:
        proc.kill()
        proc.wait()


def test_the_updaters_output_is_kept(monkeypatch):
    import reloaded.agents as agents_mod

    failing = agents_mod.Agent(**{
        **agents_mod.CODEX.__dict__,
        "update_args": ("-I", "-c", "import sys; print('no network'); sys.exit(3)")})
    monkeypatch.setitem(agents_mod.AGENTS, "codex", failing)
    monkeypatch.setattr(readiness_mod.shutil, "which", lambda name: sys.executable)

    said, = _update(_layout("codex"))

    log = paths_mod.update_log("codex")
    assert "exit 3" in said and str(log) in said
    assert "no network" in log.read_text(encoding="utf-8")


@pytest.fixture
def up(monkeypatch, tmp_path):
    """cmd_up around a one-Codex layout, recording the order things happen."""
    order = []
    path = tmp_path / "layout.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(main_mod, "layout_path", lambda name: path)
    monkeypatch.setattr(main_mod.layout_mod, "load", lambda p: _layout("codex"))
    monkeypatch.setattr(main_mod, "_log", lambda line: None)
    monkeypatch.setattr(readiness_mod, "wait_for_ready", lambda lo: (True, "ready"))
    monkeypatch.setattr(readiness_mod, "check_wt_version", lambda: (True, ""))
    monkeypatch.setattr(readiness_mod, "update_agents",
                        lambda lo, running, say: order.append(
                            "update" if deploy_mod.restoring_for() > 120
                            else "update with captures not held"))
    monkeypatch.setattr(main_mod, "_deploy_layout",
                        lambda lo, args: order.append("deploy") or 0)

    def run(**kw):
        order.clear()
        assert main_mod.cmd_up(cli_args(**kw)) == 0
        return list(order)

    return run


def test_only_a_real_logon_restore_updates_and_before_its_tabs(up):
    assert up(unattended=True, dry_run=False) == ["update", "deploy"]
    assert up(unattended=True, dry_run=True) == ["deploy"]
    assert up(unattended=False, dry_run=False) == ["deploy"]
