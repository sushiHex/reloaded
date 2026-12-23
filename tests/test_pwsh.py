"""The one PowerShell runner, and the one bootstrap every self-started
process uses."""
from __future__ import annotations

import ast
import locale
import subprocess

import pytest

import reloaded.paths as paths_mod
import reloaded.pwsh as pwsh
import reloaded.readiness as readiness_mod


def _undecodable() -> bytes:
    """Bytes the encoding text-mode subprocess output is decoded with cannot
    decode - which ones depends on the machine's code page."""
    encoding = locale.getpreferredencoding(False)
    for candidate in (b"\x81", b"\xff", b"\x80", b"\x81\x7f", b"\xc3\x28"):
        try:
            candidate.decode(encoding)
        except UnicodeDecodeError:
            return candidate
    pytest.skip(f"no undecodable bytes found for {encoding}")


def test_an_undecodable_byte_is_replaced_not_raised():
    """readiness ran its own copy of this without errors="replace", so a byte
    the code page cannot decode raised out of `status`. Real PowerShell: what
    the decoder meets is what it really writes."""
    raw = _undecodable() + b"A"
    written = ", ".join(f"0x{b:02x}" for b in raw)
    proc = pwsh.run("$o = [Console]::OpenStandardOutput(); "
                    f"$o.Write([byte[]]({written}), 0, {len(raw)}); $o.Flush()")

    assert proc.returncode == 0
    assert proc.stdout == raw.decode(locale.getpreferredencoding(False), "replace")
    assert "\ufffd" in proc.stdout


def test_readiness_runs_through_it(monkeypatch):
    seen = []

    def run(script, timeout=None):
        seen.append(timeout)
        return subprocess.CompletedProcess([], 0, stdout="1.24.0.0\n", stderr="")

    monkeypatch.setattr(pwsh, "run", run)
    # The package API answers first; with nothing from it, PowerShell does.
    monkeypatch.setattr(readiness_mod, "_packaged_wt_versions", lambda: [])

    assert readiness_mod.wt_version() == (1, 24, 0, 0)
    assert seen == [10]


@pytest.mark.parametrize("found, expected", [
    ({"pwsh": r"C:\pwsh.exe"}, "pwsh"),
    ({}, "powershell"),
])
def test_a_tab_runs_pwsh_only_where_it_is_installed(monkeypatch, found, expected):
    """pwsh is a separate install most machines don't have. Assuming it exists
    silently kills every launched tab: the shell fails to start, but wt itself
    opened fine, so `up` still reports success."""
    monkeypatch.setattr(pwsh.shutil, "which", found.get)
    assert pwsh.shell_executable() == expected


def test_the_bootstrap_puts_the_package_first(tmp_path):
    """A path holding both quote kinds still reads back as itself: repr()
    writes the literal, and the result is valid Python."""
    weird = str(tmp_path) + "\\o'b\"r"
    code = paths_mod.bootstrap(weird, "from reloaded.relaunch import x")

    inserted = [tuple(ast.literal_eval(a) for a in node.args)
                for node in ast.walk(ast.parse(code))
                if isinstance(node, ast.Call) and ast.unparse(node.func) == "sys.path.insert"]
    assert inserted == [(0, weird)]
    assert code.endswith("; from reloaded.relaunch import x")


def test_the_package_dir_holds_this_package():
    import os

    assert os.path.isfile(os.path.join(paths_mod.package_dir(), "reloaded", "paths.py"))
