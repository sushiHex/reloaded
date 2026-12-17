"""A captured argument must reach the agent as itself, never as PowerShell.

Found by cross-review: `_ps_arg` doubled only the ASCII apostrophe, but
PowerShell reads four typographic quotes as one too. A U+2019 in an argument
closed the string, and the rest ran as commands - reproduced in PowerShell 7
and 5.1. A leading `@` was left bare, and PowerShell splatted it: `@session`
arrived as nothing. Run for real, with `claude` a function that reports what
it was given.
"""
from __future__ import annotations

import base64
import shutil
import subprocess

import pytest

import reloaded.agents as agents_mod
from reloaded.discover import _format_command

SHELLS = [s for s in (shutil.which("pwsh"), shutil.which("powershell")) if s]
pytestmark = pytest.mark.skipif(not SHELLS, reason="no PowerShell on PATH")

ARGS = [
    "id’; Write-Output INJECTED; #",
    "‘also‘; Write-Output INJECTED",
    "@session",
    "it's",
    "$(Write-Output INJECTED)",
]


def _batch_script() -> str:
    """Every case in one PowerShell, each in a scriptblock of its own.

    A case reaches the shell as base64 and is decoded there, so nothing
    between this file and the parser - including pwsh.escape, part of what is
    under test - touches it. CASE and END lines mark each case's own output,
    and a case that throws reports it inside its slice instead of taking the
    rest of the batch down.
    """
    lines = ["[Console]::OutputEncoding=[Text.Encoding]::UTF8",
             "function claude { foreach ($a in $args) { "
             "Write-Output ('ARG:' + (([int[]][char[]]$a) -join ',')) } }"]
    for i, arg in enumerate(ARGS):
        command = _format_command(["claude", "--resume", arg])
        encoded = base64.b64encode(command.encode("utf-8")).decode("ascii")
        lines += [
            f"'CASE {i}'",
            "try { & ([scriptblock]::Create([Text.Encoding]::UTF8.GetString("
            f"[Convert]::FromBase64String('{encoded}')))) }} "
            "catch { 'ERROR: ' + $_ }",
            f"'END {i}'",
        ]
    return "\n".join(lines)


@pytest.fixture(scope="module")
def batch():
    """Each shell's run of every case: one start per shell rather than per case.

    Run on first use, inside a test, rather than when the fixture is set up: a
    module fixture is set up before conftest's function-scoped blast door, and
    nothing here should start outside it.
    """
    runs = {}

    def run(shell):
        if shell not in runs:
            runs[shell] = subprocess.run(
                [shell, "-NoProfile", "-Command", _batch_script()],
                capture_output=True, text=True, encoding="utf-8", timeout=120)
        return runs[shell]

    return run


def _slice(proc, i) -> list[str]:
    lines = proc.stdout.splitlines()
    if f"CASE {i}" not in lines or f"END {i}" not in lines:
        pytest.fail(f"batch stopped at case {i}\nstdout:\n{proc.stdout}\n"
                    f"stderr:\n{proc.stderr}")
    return lines[lines.index(f"CASE {i}") + 1:lines.index(f"END {i}")]


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("arg", ARGS)
def test_an_argument_arrives_as_itself(batch, shell, arg):
    out = _slice(batch(shell), ARGS.index(arg))

    assert not any("INJECTED" in line for line in out), out
    assert not any(line.startswith("ERROR: ") for line in out), out
    received = ["".join(map(chr, map(int, line[4:].split(","))))
                for line in out if line.startswith("ARG:")]
    assert received == ["--resume", arg], out


def test_the_tokenizer_reads_typographic_quotes_as_powershell_does():
    """`resuming` judges options by the tokens; a curly quote must open and
    close the same string PowerShell sees."""
    command = _format_command(["claude", "--append-system-prompt", "a’b c"])

    assert agents_mod.resuming("claude", command) == command + " --continue"
