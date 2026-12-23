"""A restore is not finished when `execute` returns, and nothing may write a
layout until it is.

`execute` returns once the last `wt` has been spawned. The stagger is a
`Start-Sleep` inside each launched shell, so a thirteen-session restore is
still starting its last session forty-eight seconds later - and a session that
has not started looks exactly like one the user closed. A capture in that gap
once took four repositories out of the saved layout.
"""
from __future__ import annotations

import time

import pytest

from conftest import (cli_args, drive_editor, one_window_layout, staggered_plan,
                      stub_capture_world)
import reloaded.__main__ as main_mod
import reloaded.deploy as deploy_mod
import reloaded.editor as editor_mod
from reloaded.layout import save
from reloaded.paths import restore_marker


# ── the window a restore is still inside ─────────────────────────────────


def test_the_window_covers_the_last_session_and_then_some():
    """The last tab sleeps `(n-1) * STAGGER` before it starts, and then needs
    time to actually start."""
    assert deploy_mod.restore_window(staggered_plan(13)) > 12 * deploy_mod.STAGGER_SECONDS


def test_a_mark_is_a_restore_in_flight_until_it_lapses(monkeypatch):
    """Nothing can clear it at the right moment: `execute` returns long before
    the sessions it started have finished starting. So it has to lapse."""
    assert deploy_mod.restoring_for() == 0

    deploy_mod.mark_restoring(staggered_plan(3))
    assert deploy_mod.restoring_for() > 0

    later = time.time() + deploy_mod.restore_window(staggered_plan(3)) + 1
    monkeypatch.setattr(time, "time", lambda: later)
    assert deploy_mod.restoring_for() == 0


def test_a_clock_that_jumped_backwards_does_not_wedge_capture(monkeypatch):
    """A logon is exactly when w32time resyncs and when a VM resumes. An mtime
    ahead of the clock would otherwise leave `left` unbounded, and every
    capture refusing for hours through a reconcile with no console."""
    deploy_mod.mark_restoring(staggered_plan(3))
    monkeypatch.setattr(time, "time", lambda: 0.0)

    assert 0 < deploy_mod.restoring_for() <= deploy_mod.restore_window(staggered_plan(3))


def test_an_unreadable_mark_does_not_block_forever():
    """A capture that could never save again because of a corrupt marker is a
    worse failure than the one this prevents."""
    restore_marker().write_text("not a number", encoding="utf-8")

    assert deploy_mod.restoring_for() == 0


@pytest.mark.parametrize("sessions", [(8, 1), (1, 8)])
def test_the_longer_of_two_restores_decides(sessions):
    """The marker is one file for the machine. A three-session restore of one
    layout replacing a thirteen-session restore's deadline lets the reconcile
    capture the longer one's half-finished desktop."""
    for n in sessions:
        deploy_mod.mark_restoring(staggered_plan(n))

    assert deploy_mod.restoring_for() >= deploy_mod.restore_window(staggered_plan(8)) - 1


# ── every way to write a layout stands down inside it ────────────────────


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """A desktop to capture, and the layouts saved from it. `during` runs in
    the middle of the scan, which takes seconds: a restore can begin there."""
    def scan(*a, **k):
        state.during()
        return one_window_layout("app")

    state = stub_capture_world(monkeypatch, tmp_path, scan)
    state.saved, state.during = [], lambda: None
    monkeypatch.setattr(main_mod.layout_mod, "save", lambda lo, p: state.saved.append(lo))
    monkeypatch.setattr(main_mod.teardown_mod, "plan_down",
                        lambda *a, **k: pytest.fail("went on to quit the sessions"))
    return state


def _restore():
    deploy_mod.mark_restoring(staggered_plan(13))


@pytest.mark.parametrize("command", ["capture", "restart"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_a_capture_beside_a_restore_writes_nothing(desk, capsys, command, when):
    """Checked on the way in and again at the write: the scans between them
    are where a logon restore begins."""
    if when == "before":
        _restore()
        desk.during = lambda: pytest.fail("scanned a desktop still filling up")
    else:
        desk.during = _restore

    assert getattr(main_mod, f"cmd_{command}")(cli_args()) == 1

    assert desk.saved == [], "the layout was overwritten while a restore was starting"
    out = capsys.readouterr().out
    assert "still starting" in out and "s left" in out
    # Unattended, the log is the only trace of a reconcile standing down.
    assert "still starting" in desk.log.read_text(encoding="utf-8")


def test_force_overrides_the_stand_down(desk):
    """The same escape every other capture refusal has. A user who knows the
    restore failed should not have to wait it out."""
    _restore()

    assert main_mod.cmd_capture(cli_args(force=True)) == 0
    assert desk.saved


def test_the_editors_first_capture_stands_down_too(desk, capsys):
    """`cmd_edit` captures when the named layout does not exist yet, so
    `reloaded --layout new edit` followed by `s` is another way to persist a
    half-restored desktop."""
    _restore()
    desk.during = lambda: pytest.fail("captured while a restore was still starting")

    assert main_mod.cmd_edit(cli_args()) == 1
    assert "still starting" in capsys.readouterr().out


def test_the_editor_opens_an_existing_layout_during_a_restore(monkeypatch, desk):
    """Only the capture is refused. Editing a layout already on disk reads
    nothing from the live desktop and is none of this guard's business."""
    _restore()
    save(one_window_layout("app"), desk.path)
    monkeypatch.setattr(editor_mod, "run", lambda lo, p, root, **kw: 0)

    assert main_mod.cmd_edit(cli_args()) == 0


@pytest.mark.parametrize("restoring", [True, False])
def test_the_editors_recapture_stands_down_during_a_restore(monkeypatch, capsys, restoring):
    """`c` recaptures and `s` saves it: the third way to write a layout that
    is missing every session which has not started yet."""
    captured = []
    monkeypatch.setattr(
        editor_mod.capture_mod, "capture_live",
        lambda root, previous: captured.append(1) or one_window_layout("app"))
    if restoring:
        _restore()

    drive_editor(monkeypatch, one_window_layout("app"), "layout.json", ["c"],
                 ending=("q",) if restoring else ("q", "y"),
                 save=lambda *a: pytest.fail("nothing here saves"))

    assert captured == ([] if restoring else [1])
    assert ("still starting" in capsys.readouterr().out) is restoring
