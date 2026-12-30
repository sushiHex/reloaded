"""What a named restart tells you about a session that never exited.

Its marker is left armed on purpose - "did not exit in 20s" is not "will never
exit" - so the report is about that marker: how much of it is left, read off the
file, rather than the TTL quoted as though none had passed.
"""
from __future__ import annotations

import os
import time

import reloaded.__main__ as main_mod
import reloaded.deploy as deploy_mod

CWD = r"C:\repos\app"
SHELL = main_mod.discover_mod.Shell(4242, "pwsh.exe", 1.0, "pwsh -Command $rlV=2; claude")


def _holdout(shell=SHELL):
    return main_mod._Restarting(
        hwnd=1, window_tabs=1, cwd=CWD, pid=111,
        agent="claude", command="", size_bytes=0, read_at=0.0, shell=shell)


def test_a_holdout_is_told_what_is_really_left(capsys, fake_clock):
    marker = main_mod.shell_marker(SHELL.pid)
    marker.write_text("restart", encoding="utf-8")
    written = time.time() - 50
    os.utime(marker, (written, written))

    main_mod._report_never_exited(_holdout())

    out = capsys.readouterr().out
    assert "still armed" in out
    assert f"next {deploy_mod.RESTART_MARKER_TTL_SECONDS - 50}s" in out


def test_an_expired_marker_is_not_described_as_armed(capsys):
    path = main_mod.shell_marker(SHELL.pid)
    path.write_text("restart", encoding="utf-8")
    stale = time.time() - deploy_mod.RESTART_MARKER_TTL_SECONDS - 1
    os.utime(path, (stale, stale))

    main_mod._report_never_exited(_holdout())

    out = capsys.readouterr().out
    assert "still armed" not in out
    assert "waits for Enter" in out, "it never says what quitting now does"


def test_a_missing_marker_is_not_described_as_armed(capsys):
    main_mod._report_never_exited(_holdout())

    assert "still armed" not in capsys.readouterr().out


def test_a_hand_started_holdout_is_promised_nothing(capsys):
    """Armed, but nothing says a loop reads it, so there is no window to quote."""
    main_mod.shell_marker(SHELL.pid).write_text("restart", encoding="utf-8")

    main_mod._report_never_exited(_holdout(SHELL._replace(command="pwsh")))

    assert "armed" not in capsys.readouterr().out
