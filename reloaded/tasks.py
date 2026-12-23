"""Logon and periodic scheduling, without requiring elevation.

Both mechanisms run through the stable `py`/`pyw` launcher (C:\\Windows\\pyw.exe,
part of Windows' unconditional executable search order, unaffected by any
single Python install being upgraded, moved, or reinstalled elsewhere) and
embed their own `sys.path` setup in a `-c` bootstrap rather than relying on a
PYTHONPATH environment variable or a cmd.exe wrapper -- so neither ever
allocates a console. Windows 11 makes Windows Terminal the default console
host, and a console -- even one from a scheduled task, even briefly -- risks
being adopted as a tab in an existing WT window; the original .cmd-based
logon launcher is exactly how that bug was first found.

* Logon deploy -- a .vbs in the Startup folder, run via wscript.exe (itself
  console-free) which launches pyw.exe directly. `schtasks /SC ONLOGON` is
  denied to a non-elevated user (verified), so a Startup entry is used
  instead. `up --unattended` handles its own readiness wait, so the lack of
  a fixed startup delay is not a problem.
* Periodic reconcile -- a scheduled task registered via PowerShell
  (Register-ScheduledTask), not `schtasks.exe`: classic schtasks has no flag
  for ExecutionTimeLimit or for clearing the battery-power conditions it
  defaults to (confirmed: `schtasks /Create /?` exposes neither). Both
  matter here -- with the defaults, an unbounded hung run can wedge
  reconciliation for days (MultipleInstances defaults to not queuing a
  second run, so one stuck instance blocks every subsequent trigger), and
  the default battery flags silently stop reconciliation on any unplugged
  laptop. PowerShell registration also lets a re-run of `install-tasks`
  cleanly replace an existing schtasks.exe-created task of the same name
  (verified) -- no separate migration path is needed for that part.
"""
from __future__ import annotations

import ast
import enum
import os
import pathlib
import subprocess
from typing import NamedTuple

from . import paths, pwsh

TASK_RECONCILE = "Reloaded-Reconcile"
STARTUP_VBS_NAME = "reloaded-up.vbs"

# The interpreter both launchers start, and the one the preflight checks:
# the py launcher's windowless twin, asked for its newest Python 3. One
# spelling, so the preflight cannot check a different interpreter from the
# one the launchers will run.
LAUNCHER = "pyw.exe"
LAUNCHER_ARGS = ("-3",)

RECONCILE_INTERVAL_MINUTES = 5
# Must stay below the interval: under MultipleInstances=IgnoreNew, a run that
# is never force-killed can block every later trigger indefinitely.
RECONCILE_EXECUTION_TIME_LIMIT_MINUTES = 4
# Normal CPU and I/O priority. The default, 7, is below both, and on a busy
# machine that ran a capture past the time a window gets to list its tabs
# (tabs.list_tab_items): its sessions read as missing, and nothing was saved.
RECONCILE_PRIORITY = 5
# Task Scheduler's XML schema rejects TimeSpan.MaxValue for a repetition
# duration (verified: it errors as out-of-range); this is the standard
# "effectively forever" stand-in.
_REPETITION_DURATION_DAYS = 3650


def startup_dir() -> pathlib.Path:
    appdata = os.environ.get("APPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Roaming"
    )
    return pathlib.Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def startup_vbs_path() -> pathlib.Path:
    return startup_dir() / STARTUP_VBS_NAME


def _vbs_quote(s: str) -> str:
    """Escape a value for embedding in a VBScript double-quoted string literal."""
    return '"' + s.replace('"', '""') + '"'


def _bootstrap_command(package_dir: str, layout: str, repos_root: str,
                       subcommand: list[str]) -> str:
    """A self-contained Python one-liner (paths.bootstrap) that runs a
    reloaded subcommand directly. Neither launcher needs a PYTHONPATH
    environment variable or a cmd.exe wrapper as a result -- both would
    otherwise risk allocating a console.
    """
    # Global options, so they precede the subcommand: after it argparse does
    # not treat them as options at all and exits 2 into a launcher with no
    # console. `repos_root` is required rather than defaulted - it went
    # missing here once already, and a parameter that can be omitted is how.
    argv = ["--layout", layout, "--repos-root", repos_root] + subcommand
    return paths.bootstrap(
        package_dir,
        f"from reloaded.__main__ import main; raise SystemExit(main({argv!r}))")


def _launcher_argv(code: str) -> list[str]:
    """The launcher's argv to run Python source `code`: the same for the logon
    launcher, the reconcile task and the preflight."""
    return [LAUNCHER, *LAUNCHER_ARGS, "-c", code]


def _command_line(argv: list[str]) -> str:
    """`argv` as a command line, quoted the way Windows' standard argv parser
    (the C runtime convention, also what CommandLineToArgvW expects) will read
    it back apart. Built with subprocess.list2cmdline rather than hand-rolled
    quoting -- this package already shipped one real bug from hand-rolled
    argument-splitting assumptions (wt's `;` handling)."""
    return subprocess.list2cmdline(argv)


def _build_vbs(package_dir: str, layout: str, repos_root: str) -> str:
    bootstrap = _bootstrap_command(
        package_dir, layout, repos_root, ["up", "--unattended"])
    run_command = _command_line(_launcher_argv(bootstrap))
    return (
        'Set shell = CreateObject("WScript.Shell")\r\n'
        f'shell.Run {_vbs_quote(run_command)}, 0, False\r\n'
    )


def _encode_vbs(vbs: str) -> bytes:
    """The launcher as bytes Windows Script Host reads back correctly.

    UTF-16: wscript.exe decodes a BOM-less file with the ANSI code page, so a
    non-ASCII install path arrives mojibake'd, sys.path.insert points at a
    directory that does not exist, the import raises, and - because wscript has
    no console - every logon silently restores nothing. utf-8-sig is not the
    fix and must not be substituted: WSH rejects it outright with "Invalid
    character". UTF-16 carries a BOM WSH does honour.

    Encoded rather than written in text mode: _build_vbs emits explicit \\r\\n,
    and text mode's default newline=None rewrites every \\n as os.linesep,
    storing each terminator as \\r\\r\\n (measured on the installed launcher: 4
    CR for 2 LF).
    """
    return vbs.encode("utf-16")


# ── the scheduler seam ───────────────────────────────────────────────────
#
# Each scheduled-task script reports what it did as one `TASK:<WORD>` line on
# stdout; everything Python knows about the outcome comes through _schedule.


class Said(enum.Enum):
    """What a scheduled-task script reported doing."""
    KEPT = "KEPT"          # registration failed; the task is as it was
    CHANGED = "CHANGED"    # registration failed, and putting it back did too
    ABSENT = "ABSENT"      # there was no task to remove
    REMOVED = "REMOVED"    # the task was removed


_MARK = "TASK:"


class TaskRun(NamedTuple):
    """One scheduled-task script's outcome.

    `code` is None when PowerShell never started, which changed nothing.
    `said` is the one TASK: word the script printed, and `why` the rest of
    its line. None when it printed none, a word this module does not write,
    or more than one: every script here says exactly one thing, so anything
    else cannot be trusted to mean what it says. `error` is its stderr, or
    why it did not start.
    """
    code: int | None
    said: Said | None
    why: str
    error: str


def _schedule(script: str) -> TaskRun:
    """Run a scheduled-task script and read back what it reported."""
    try:
        proc = pwsh.run(script)
    except OSError as exc:
        return TaskRun(None, None, "", str(exc))
    error = (proc.stderr or "").strip()
    marks = [line[len(_MARK):].partition(" ")
             for line in (proc.stdout or "").splitlines() if line.startswith(_MARK)]
    if len(marks) != 1 or marks[0][0] not in Said.__members__:
        return TaskRun(proc.returncode, None, "", error)
    word, _, why = marks[0]
    return TaskRun(proc.returncode, Said[word], why.strip(), error)


def _lookup(name: str) -> str:
    """PowerShell functions over the root-folder task `name` (a literal).

    `Present` is True or False, and throws when it cannot tell: absent only
    when the lookup's error id is CmdletizationQuery_NotFound - an id, so
    not localized (measured on 5.1: `CmdletizationQuery_NotFound,
    Get-ScheduledTask`). Not by its category, ObjectNotFound: a scheduler
    module that will not load fails with CommandNotFoundException, which
    carries the same category (measured). Any other error - access denied,
    the cmdlet missing - means the task could not be read, and read as
    absent, a rollback would delete it and an uninstall would report success
    over a task still scheduled. `Definition` is its exported XML, '' when
    there is none.

    Root folder only, by -TaskPath: a task of the same name in another folder
    is not ours, and an unscoped lookup could find it or remove it.
    """
    return f"""
function Present {{
    try {{ $null = Get-ScheduledTask -TaskPath '\\' -TaskName {name}; $true }}
    catch {{ if ($_.FullyQualifiedErrorId -notlike 'CmdletizationQuery_NotFound,*') {{ throw }}; $false }}
}}
function Definition {{
    if (Present) {{ Export-ScheduledTask -TaskPath '\\' -TaskName {name} }} else {{ '' }}
}}
"""


def _register_reconcile_task(package_dir: str, layout: str,
                             repos_root: str) -> tuple[int, str, bool | None]:
    """Register the reconcile task: (exit code, reason, task as it was).

    The third value matters only on failure. True means the task's definition
    is verifiably what it was before this call - untouched, or put back; False
    means it could not be put back; None means nothing said either way.

    The previous definition never leaves PowerShell: it is exported, compared
    and re-registered there, so no encoding sits between the snapshot and the
    restore. Verified on Windows PowerShell 5.1, unelevated, against a
    throwaway task: an export registered back with -Xml exports identically.

    A task that cannot be read is left alone (see _lookup). Compared
    ordinally, because PowerShell's -eq ignores case.
    """
    executable, *arguments = _launcher_argv(
        _bootstrap_command(package_dir, layout, repos_root, ["capture"]))
    name = pwsh.literal(TASK_RECONCILE)
    script = f"""
$ErrorActionPreference = 'Stop'
{_lookup(name)}
function Same($a, $b) {{ [string]::Equals([string]$a, [string]$b, [StringComparison]::Ordinal) }}
try {{ $before = Definition }} catch {{ 'TASK:KEPT'; throw }}
try {{
    $action = New-ScheduledTaskAction -Execute {pwsh.literal(executable)} -Argument {pwsh.literal(_command_line(arguments))}
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) `
        -RepetitionInterval (New-TimeSpan -Minutes {RECONCILE_INTERVAL_MINUTES}) `
        -RepetitionDuration (New-TimeSpan -Days {_REPETITION_DURATION_DAYS})
    $settings = New-ScheduledTaskSettingsSet `
        -ExecutionTimeLimit (New-TimeSpan -Minutes {RECONCILE_EXECUTION_TIME_LIMIT_MINUTES}) `
        -Priority {RECONCILE_PRIORITY} `
        -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskPath '\\' -TaskName {name} -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
}} catch {{
    $failure = $_
    try {{
        if (-not (Same (Definition) $before)) {{
            if ($before) {{ Register-ScheduledTask -TaskPath '\\' -TaskName {name} -Xml $before -Force | Out-Null }}
            else {{ Unregister-ScheduledTask -TaskPath '\\' -TaskName {name} -Confirm:$false }}
            if (-not (Same (Definition) $before)) {{ throw 'its definition still differs' }}
        }}
        'TASK:KEPT'
    }} catch {{ "TASK:CHANGED $_" }}
    throw $failure
}}
"""
    run = _schedule(script)
    if run.code is None:
        return 1, run.error, True  # PowerShell never started: nothing changed
    detail = run.error or f"exit {run.code}"
    if run.said is Said.CHANGED:
        detail += f" (putting it back failed too: {run.why})"
    return run.code, detail, {Said.KEPT: True, Said.CHANGED: False}.get(run.said)


_REQUIRED = ("psutil", "uiautomation")


def _preflight(package_dir: str) -> str:
    """Why the interpreter both launchers start cannot run them, or "".

    Run with the very argv they use (_launcher_argv), not `sys.executable`:
    that is a pipx venv or whatever ran this install, and the py launcher
    picks a system Python of its own. Imports that fail there fail at the
    next logon with no console, and the first symptom is a layout that
    stopped updating.

    Both dependencies are imported eagerly here although reloaded imports
    them lazily: without psutil a capture sees no sessions and still exits
    cleanly, which is the silent failure this exists to catch.

    The interpreter is reported in ascii() so its path survives any console
    code page, and success needs the closing record as well as exit 0: a
    launcher can exit 0 without running Python at all (PYLAUNCHER_DRYRUN).
    """
    probe = paths.bootstrap(
        package_dir,
        "print('interpreter', ascii(sys.executable), flush=True); "
        f"import {', '.join(_REQUIRED)}; from reloaded.__main__ import main; "
        "print('imports ok')")
    launcher = f"`{' '.join((LAUNCHER, *LAUNCHER_ARGS))}`"
    try:
        proc = subprocess.run(_launcher_argv(probe), capture_output=True,
                              text=True, errors="replace", timeout=60)
    except FileNotFoundError:
        return (f"{LAUNCHER} was not found. Both launchers start Python through it: "
                "install the Python launcher (python.org's installer includes it).")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"could not run {launcher} to check the interpreter it starts: {exc}"
    lines = (proc.stdout or "").splitlines()
    if proc.returncode == 0 and "imports ok" in lines:
        return ""
    exe = next(filter(None, map(_interpreter_record, lines)), None)
    errors = (proc.stderr or "").strip().splitlines()
    reason = errors[-1] if errors else f"exit {proc.returncode}"
    if exe is None:
        return f"{launcher} did not start a Python: {reason}"
    message = (f"{exe}, which {launcher} starts for both launchers, cannot "
               f"run reloaded: {reason}")
    # Only a missing dependency of ours has a known fix. Anything else - a
    # broken checkout, a DLL that will not load - is shown as it is.
    if any(reason == f"ModuleNotFoundError: No module named '{m}'" for m in _REQUIRED):
        python = pathlib.Path(exe).with_name("python.exe")
        # `&` and a literal: PowerShell will not run a quoted path without the
        # call operator, and expands `$` inside double quotes.
        message += (f"\n    Install them for that interpreter: "
                    f"& {pwsh.literal(str(python if python.exists() else exe))} "
                    f"-m pip install {' '.join(_REQUIRED)}")
    return message


def _interpreter_record(line: str) -> str | None:
    """The path in the probe's `interpreter <ascii literal>` line, else None.
    ascii() picks double quotes for a path holding an apostrophe."""
    if not line.startswith("interpreter "):
        return None
    try:
        return ast.literal_eval(line[len("interpreter "):])
    except (ValueError, SyntaxError):
        return None


def logon_launcher_installed() -> bool:
    """Whether the logon launcher (.vbs) exists - callers use this to warn
    before an action (like `down`) whose effect the launcher would undo at
    the next logon. The periodic reconcile task runs `capture`, not `up`
    (see _register_reconcile_task) - it only re-snapshots the current state
    and never relaunches anything, so it is not a source of this hazard."""
    return startup_vbs_path().exists()


def _remove_reconcile_task() -> tuple[bool, str]:
    """Returns (ok, message).

    "Never existed" is told from "could not look" by the same lookup
    registration uses (_lookup): an unscoped `Get-ScheduledTask
    -ErrorAction SilentlyContinue` read an access error as no task, and
    `uninstall-tasks` reported success over a task still scheduled. Never
    schtasks.exe's text, which is localized.
    """
    name = pwsh.literal(TASK_RECONCILE)
    script = f"""
$ErrorActionPreference = 'Stop'
{_lookup(name)}
if (-not (Present)) {{ 'TASK:ABSENT'; exit 0 }}
Unregister-ScheduledTask -TaskPath '\\' -TaskName {name} -Confirm:$false
'TASK:REMOVED'
"""
    run = _schedule(script)
    if run.code == 0 and run.said is Said.ABSENT:
        return True, f"No scheduled task named {TASK_RECONCILE}"
    if run.code == 0 and run.said is Said.REMOVED:
        return True, f"Removed {TASK_RECONCILE}"
    detail = run.error or (f"exit {run.code}" if run.code else "it reported no outcome")
    return False, f"[warn] could not remove {TASK_RECONCILE}: {detail}"


def install(package_dir: str, layout: str, repos_root: str) -> int:
    """Register both launchers with the layout AND the repository root.

    Both are configuration the user chose and neither is recoverable by the
    scheduled process: it starts with its own working directory and its own
    idea of a default root.

    The root changes behaviour for the reconcile, which runs `capture` and
    resolves tab titles against it. It changes nothing for the logon launcher
    today - `up` deploys from the absolute cwd saved in each tab and never
    reads `repos_root` - so passing it there is consistency rather than a fix,
    and worth having only because a launcher that carries half the
    configuration is how the other half went missing.

    Both commands are fixed here, at registration. A later run that omits
    either option replaces it with a default, so what was baked in is printed:
    the documented upgrade path is "re-run install-tasks after moving the
    checkout", and a bare re-run must not revert a custom root in silence.

    A failed install leaves both launchers as they were, or says which one it
    could not put back. The interpreter is checked before either is touched;
    the launcher file is replaced atomically, so failing to write it changes
    nothing; and a task that will not register is restored by the script that
    registers it, after which the previous launcher file is put back too.
    Best effort for failures it sees, not a transaction: the new launcher is
    live for the seconds registration takes, and a killed install does not
    roll back.
    """
    print(f"Registering with --layout {layout} --repos-root {repos_root}")
    problem = _preflight(package_dir)
    if problem:
        print(problem)
        print("Nothing was installed.")
        return 1

    path = startup_vbs_path()
    try:
        try:
            # Read rather than asked: exists() answers False for a file it
            # cannot stat, and the rollback would then delete a launcher it
            # had replaced.
            before = path.read_bytes()
        except FileNotFoundError:
            before = None
        path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic: open(path, "w") truncates before it can fail, and a crash
        # mid-write would leave a 0-byte launcher that
        # logon_launcher_installed() still reports as installed.
        paths.write_atomic(path, _encode_vbs(_build_vbs(package_dir, layout, repos_root)))
    except (OSError, ValueError) as exc:
        # ValueError as well as OSError: a lone surrogate in package_dir raises
        # UnicodeEncodeError, which is a ValueError, and would otherwise escape
        # this handler as a traceback out of an unattended install.
        print(f"could not write {path}: {exc}")
        print("Nothing was installed.")
        return 1

    # Nothing is printed between publishing and putting back: a print that
    # raises there would leave the new launcher beside the old task.
    rc, detail, kept = _register_reconcile_task(package_dir, layout, repos_root)
    if rc != 0:
        restored = _put_back(path, before, layout, repos_root)
        print(f"Failed to register {TASK_RECONCILE} (exit {rc}): {detail}")
        print(restored)
        print({True: f"{TASK_RECONCILE} is as it was before this install.",
               False: f"[warn] {TASK_RECONCILE} could not be put back as it was. "
                      "Check it in Task Scheduler, or run `reloaded uninstall-tasks`.",
               None: f"[warn] could not tell whether {TASK_RECONCILE} was changed. "
                     "Check it in Task Scheduler."}[kept])
        return rc

    print(f"Logon deploy   -> {path}")
    print(
        f"Reconcile task -> {TASK_RECONCILE}, every {RECONCILE_INTERVAL_MINUTES} min, "
        f"runs even on battery, force-killed after {RECONCILE_EXECUTION_TIME_LIMIT_MINUTES} min if hung"
    )
    return 0


def _put_back(path: pathlib.Path, before: bytes | None, layout: str,
              repos_root: str) -> str:
    """Restore the logon launcher to `before` (None: absent), saying what happened.

    A launcher this attempt created is removed; one it replaced is restored,
    never removed. If that fails, paths.write_atomic has left the new one
    intact, so what it now runs is known and is what gets said.
    """
    try:
        if before is None:
            path.unlink(missing_ok=True)
            return f"Removed the logon launcher this install wrote: {path}"
        paths.write_atomic(path, before)
        return f"Put the previous logon launcher back: {path}"
    except OSError as exc:
        what = ("could not remove the logon launcher this install wrote"
                if before is None else "could not put the previous logon launcher back")
        return (f"[warn] {what} ({exc}): {path} runs `up --unattended` with "
                f"--layout {layout} --repos-root {repos_root} at the next sign-in.")


def uninstall() -> int:
    """Remove both launchers. 1 when either could not be removed."""
    rc = 0
    path = startup_vbs_path()
    try:
        path.unlink()
        print(f"Removed {path}")
    except FileNotFoundError:
        print(f"No logon deploy at {path}")
    except OSError as exc:
        # Asked rather than checked with exists() first, which answers False
        # for a file it cannot stat: "no logon deploy" over one still there.
        print(f"could not remove {path}: {exc}")
        rc = 1

    ok, message = _remove_reconcile_task()
    print(message)
    return rc if ok else 1
