"""Which file extensions count as "this binary is installed".

The persisted-PATH check exists because a long-lived process keeps the PATH it
started with, so an agent installed after it started reads as missing. The same
staleness applies to PATHEXT, and the old fallback made it worse: absent
PATHEXT meant `.EXE` only, which is wrong for exactly the binaries this checks.
An npm-installed `claude` is a `claude.cmd` shim. A readiness check that misses
it makes the logon deploy wait out its whole timeout for something that is
sitting right there.
"""
from __future__ import annotations

import os

import pytest

import reloaded.readiness as readiness_mod


@pytest.fixture
def path_dirs(monkeypatch, tmp_path):
    """A persisted PATH holding one directory, and nothing on the real one."""
    monkeypatch.setattr(readiness_mod.shutil, "which", lambda b: None)
    monkeypatch.setattr(readiness_mod, "_persisted_path_dirs",
                        lambda: [str(tmp_path)])
    return tmp_path


@pytest.mark.parametrize("pathext, file", [
    (None, "codex.exe"),
    (None, "codex.cmd"),
    (None, "codex.ps1"),
    # This process's PATHEXT is exactly as old as its PATH. A shorter one than
    # the machine now has must not shrink the search.
    (".COM", "codex.cmd"),
    # The environment adds to the defaults rather than being ignored.
    (os.pathsep.join([".EXE", ".WSF"]), "codex.wsf"),
])
def test_an_installed_binary_is_found(path_dirs, monkeypatch, pathext, file):
    if pathext is None:
        monkeypatch.delenv("PATHEXT", raising=False)
    else:
        monkeypatch.setenv("PATHEXT", pathext)
    (path_dirs / file).write_text("", encoding="utf-8")

    assert readiness_mod._on_path("codex")


def test_a_binary_that_is_not_there_is_still_not_there(path_dirs):
    assert not readiness_mod._on_path("codex")
