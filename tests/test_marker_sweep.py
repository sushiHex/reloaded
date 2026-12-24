"""_sweep_stale_markers — housekeeping for markers that never reached a tab.

`restart` deliberately never deletes a marker it just wrote: the shell reads it
moments after its session exits, and deleting eagerly is a race the writer
loses. deploy's TTL already makes an old marker inert, so this only stops the
directory growing. It must never touch a marker that could still be read.
"""
from __future__ import annotations

import os
import time

import pytest

import reloaded.__main__ as main_mod
from reloaded.deploy import RESTART_MARKER_TTL_SECONDS
from reloaded.paths import restart_marker_dir, shell_marker

STALE = RESTART_MARKER_TTL_SECONDS + 60


@pytest.mark.parametrize("beside, age, kept", [
    # The one that matters. Swept, a restart would silently not happen.
    ("", 0, True),
    # The sweep must agree with the shell about what is still good, or one
    # would obey a marker the other had already thrown away.
    ("", RESTART_MARKER_TTL_SECONDS - 30, True),
    ("", STALE, False),
    # A taken request a loop could not delete, and the temporary file of a
    # writer that died (paths.write_atomic): judged by the same TTL.
    (".taken", 0, True),
    (".taken", STALE, False),
    (".4242.tmp", 0, True),
    (".4242.tmp", STALE, False),
])
def test_a_marker_is_swept_once_past_its_ttl(beside, age, kept):
    marker = shell_marker(1)
    marker = marker.with_name(marker.name + beside)
    marker.write_text("restart", encoding="utf-8")
    then = time.time() - age
    os.utime(marker, (then, then))

    main_mod._sweep_stale_markers()

    assert marker.exists() is kept


def test_the_sweep_ignores_files_that_are_not_markers():
    other = restart_marker_dir() / "notes.txt"
    other.write_text("", encoding="utf-8")
    os.utime(other, (0, 0))

    main_mod._sweep_stale_markers()

    assert other.exists()


def test_the_sweep_survives_a_missing_directory(monkeypatch, tmp_path):
    """First run on a fresh install, or the directory removed underneath us."""
    monkeypatch.setattr(main_mod, "restart_marker_dir", lambda: tmp_path / "gone")

    main_mod._sweep_stale_markers()  # must not raise
