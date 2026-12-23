"""A logon restore updates Codex once, before opening its tabs.

After a reboot every restored Codex tab stopped at Codex's own "Update
available" menu. Updating ahead of the tabs replaces the menu, so what matters
is that it runs once, first, and can never keep the tabs from opening.
"""
from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import sys
import types
from collections import Counter

import pytest

from conftest import POWERSHELLS, cli_args, make_layout, make_window
import reloaded.__main__ as main_mod
import reloaded.agents as agents_mod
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

    monkeypatch.setattr(shutil, "which", lambda name: CODEX)
    monkeypatch.setattr(subprocess, "Popen", Proc)
    return fake


@pytest.fixture
def real_updater(monkeypatch, tmp_path):
    """Codex's updater as a real process that runs `source` instead, started
    as the real one is. Returns every process it was started through."""
    procs = []
    real_popen, real_which = subprocess.Popen, shutil.which

    def spawn(*a, **k):
        procs.append(real_popen(*a, **k))
        return procs[-1]

    def install(source, *args):
        script = tmp_path / "update.py"
        script.write_text(source, encoding="utf-8")
        monkeypatch.setitem(agents_mod.AGENTS, "codex", dataclasses.replace(
            agents_mod.CODEX, update_args=("-I", str(script), *map(str, args))))
        monkeypatch.setattr(shutil, "which", lambda name, *a, **k: (
            sys.executable if name == "codex" else real_which(name, *a, **k)))
        monkeypatch.setattr(subprocess, "Popen", spawn)
        return procs

    return install


def _update(lo, running=()):
    said = []
    readiness_mod.update_agents(lo, lambda: Counter(running), said.append)
    return said


def _printed():
    return paths_mod.update_log("codex").read_text(encoding="utf-8")


def test_codex_updates_once_however_many_tabs_it_has(updater):
    said = _update(_layout("codex", "claude", "codex"))

    (argv, kwargs), = updater.calls
    assert argv[-2:] == ["-Command", rf"& '{CODEX}' 'update'"]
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


def test_an_updater_that_cannot_start_is_only_reported(monkeypatch, updater):
    def refuse(*a, **k):
        raise OSError("blocked")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    said, = _update(_layout("codex"))
    assert said.startswith("[warn]") and "blocked" in said


def test_a_failed_update_is_only_reported_and_its_output_kept(real_updater):
    real_updater("import sys; print('no network'); sys.exit(3)")
    said, = _update(_layout("codex"))

    assert said.startswith("[warn]") and "failed" in said
    assert str(paths_mod.update_log("codex")) in said
    assert "no network" in _printed()


def test_a_slow_update_is_left_running_and_not_waited_for(monkeypatch, tmp_path, real_updater):
    """Killed, it would leave half an install; captured through a pipe, it
    would hold the restore until it was done - here, for the 30s after which
    the stand-in stops waiting to be let go."""
    busy = tmp_path / "busy"
    busy.touch()
    procs = real_updater("import os, sys, time\n"
                         "end = time.time() + 30\n"
                         "while os.path.exists(sys.argv[1]) and time.time() < end:\n"
                         "    time.sleep(0.05)\n"
                         "print('installed')", busy)
    monkeypatch.setattr(readiness_mod, "UPDATE_WAIT_SECONDS", 0.2)
    try:
        said, = _update(_layout("codex"))
    finally:
        busy.unlink()

    assert said.startswith("[warn]") and "still running" in said
    assert procs[0].wait(timeout=60) == 0, "the update was killed"
    assert "installed" in _printed()


def test_the_updater_gets_the_environment_a_tab_gives_it(monkeypatch, real_updater):
    """Codex's installer is a Windows PowerShell script, run with the user's
    profile, and fails where that loads the PSReadLine Windows ships. Typed in
    a pwsh 7 tab it works, because pwsh puts its own, newer modules ahead of
    those on PSModulePath. A process started at sign-in has only those."""
    if POWERSHELLS["pwsh"] is None:
        pytest.skip("pwsh is not installed")
    shipped = r"C:\Program Files\WindowsPowerShell\Modules"
    monkeypatch.setenv("PSModulePath", shipped)
    real_updater("import os; print(os.environ['PSModulePath'])")

    said, = _update(_layout("codex"))

    assert "[warn]" not in said
    modules = [paths_mod.norm(p) for p in _printed().strip().split(os.pathsep)]
    newer = os.path.join(os.path.dirname(POWERSHELLS["pwsh"]), "Modules")
    assert modules.index(paths_mod.norm(newer)) < modules.index(paths_mod.norm(shipped))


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
