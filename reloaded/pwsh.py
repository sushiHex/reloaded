"""PowerShell: one rule for the single-quoted literals every module writes,
and one way to run a script."""
from __future__ import annotations

import subprocess

# Every character PowerShell reads as a single quote - the ASCII one and four
# typographic ones. Doubled, each is a literal; left single, a U+2019 in a
# captured argument closed the string and the rest ran as commands, in both
# PowerShell 7 and 5.1.
SINGLE_QUOTES = "'‘’‚‛"

# powershell is a console-subsystem program, so Windows gives it a console
# unless told not to - and on Win11 that console is a visible Windows Terminal
# window. `up --unattended` and the reconcile run under pythonw precisely so
# nothing flashes on screen. getattr: the constant is Windows-only.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def escape(s: str) -> str:
    """`s` made safe inside a PowerShell single-quoted string.

    A single-quoted string is literal all the way through - no variable
    expansion, no subexpressions, no escapes - so the quote characters are the
    only thing to handle, each doubled.
    """
    for quote in SINGLE_QUOTES:
        s = s.replace(quote, quote * 2)
    return s


def literal(s: str) -> str:
    """`s` as a complete PowerShell single-quoted string."""
    return "'" + escape(s) + "'"


def run(script: str, timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run `script` in Windows PowerShell, windowless, and capture its output.

    Windows PowerShell rather than pwsh: it is on every machine this runs on.
    errors="replace": the output is read for status words and shown as a
    reason, so an undecodable byte must not raise - least of all after the
    script has already changed something. Raises OSError when PowerShell
    cannot be started, and TimeoutExpired past `timeout`.
    """
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, errors="replace", timeout=timeout,
        creationflags=NO_WINDOW,
    )
