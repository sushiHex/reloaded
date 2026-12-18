"""The one PowerShell runner, and the one bootstrap every self-started
process uses."""
from __future__ import annotations

import ast
import subprocess

import reloaded.paths as paths_mod
import reloaded.pwsh as pwsh
import reloaded.readiness as readiness_mod


def test_an_undecodable_byte_is_replaced_not_raised():
    """readiness ran its own copy of this without errors="replace", so a byte
    the code page cannot decode raised out of `status`. 0x81 is undefined in
    cp1252 and cannot open a UTF-8 sequence, so it fails either decoding.
    Real PowerShell: what the decoder meets is what it really writes."""
    proc = pwsh.run("$o = [Console]::OpenStandardOutput(); "
                    "$o.Write([byte[]](0x81, 0x41), 0, 2); $o.Flush()")

    assert proc.returncode == 0
    assert proc.stdout.endswith("A")
    assert "\ufffd" in proc.stdout


def test_readiness_runs_through_it(monkeypatch):
    seen = []

    def run(script, timeout=None):
        seen.append(timeout)
        return subprocess.CompletedProcess([], 0, stdout="1.24.0.0\n", stderr="")

    monkeypatch.setattr(pwsh, "run", run)

    assert readiness_mod.wt_version() == (1, 24, 0, 0)
    assert seen == [10]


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
