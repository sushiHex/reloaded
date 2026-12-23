from __future__ import annotations

import base64
import subprocess

import pytest

from conftest import cli_args
import reloaded.paths as paths_mod
import reloaded.pwsh as pwsh
import reloaded.tasks as tasks_mod
from reloaded.tasks import (
    RECONCILE_EXECUTION_TIME_LIMIT_MINUTES,
    RECONCILE_INTERVAL_MINUTES,
    STARTUP_VBS_NAME,
    TASK_RECONCILE,
    Said,
    _bootstrap_command,
    _build_vbs,
    _vbs_quote,
    install,
    logon_launcher_installed,
    startup_vbs_path,
    uninstall,
)


ROOT = r"C:\repos"

# The real ones, taken before the fixture below replaces them on the module.
_real_preflight = tasks_mod._preflight
_real_run_powershell = pwsh.run


@pytest.fixture(autouse=True)
def _interpreter_is_fine(monkeypatch):
    """The preflight starts a real interpreter, which no test may do; the ones
    about the preflight call `_real_preflight` with subprocess.run faked."""
    monkeypatch.setattr(tasks_mod, "_preflight", lambda package_dir: "")


def test_vbs_quote_wraps_in_double_quotes():
    assert _vbs_quote("hello") == '"hello"'


def test_vbs_quote_escapes_embedded_double_quotes():
    # A raw " would terminate the VBScript string literal early.
    assert _vbs_quote('a"b') == '"a""b"'


def test_ps_quote_wraps_in_single_quotes():
    assert pwsh.literal("hello") == "'hello'"


def test_ps_quote_escapes_embedded_single_quotes():
    assert pwsh.literal("O'Brien") == "'O''Brien'"
    assert pwsh.literal("O’Brien") == "'O’’Brien'"


# ── the configured repository root reaches both launchers ────────────────
#
# `--layout` was forwarded into the scheduled commands and `--repos-root` was
# not, so automation installed with a custom root silently ran against the
# default one. The reconcile then resolves tab titles under a directory the
# user never chose: `capture.resolve_tab` falls back to matching a title
# against `repos_root`, and a Codex tab has no transcript title to match on
# first, so that fallback is its only route.
#
# The same omission at a different spawn point as the `--self` helper's
# (fix/self-restart-absolute-target). Both launchers are argv lists embedded in
# Python source, so these assert on the decoded list rather than on the text -
# a root renders there as `D:\\\\work` and matching that proves nothing about
# what the scheduled process parses.


def _scheduled_argv(text: str) -> list[str]:
    """The argv list out of a bootstrap — the Python source, already unwrapped.

    Deliberately does not unwrap anything itself. Its callers peel the VBScript
    or PowerShell literal first, with Windows' own parser, because a helper
    that guessed which encoding it was looking at would hide exactly the layer
    those tests exist to check — which is how an earlier draft of them managed
    to call a correctly-escaped `""` a corruption.
    """
    import ast

    start = text.index("[", text.index("main("))
    return ast.literal_eval(text[start:text.index("]", start) + 1])


def test_the_bootstrap_carries_the_configured_root():
    argv = _scheduled_argv(
        _bootstrap_command(r"C:\pkg", "work", r"D:\work", ["capture"]))

    assert argv == ["--layout", "work", "--repos-root", r"D:\work", "capture"]


def test_the_scheduled_argv_is_one_the_real_parser_accepts():
    """The ordering matters only because of what it prevents, so parse it with
    the parser it will meet rather than comparing indices: `--layout` and
    `--repos-root` sit on the top-level parser, and after the subcommand
    argparse exits 2 on them."""
    import reloaded.__main__ as main_mod

    argv = _scheduled_argv(
        _bootstrap_command(r"C:\pkg", "work", r"D:\work", ["capture"]))
    parsed = main_mod.build_parser().parse_args(argv)

    assert parsed.command == "capture"
    assert parsed.repos_root == r"D:\work"
    assert parsed.layout == "work"


def _win_argv(command_line: str) -> list[str]:
    """Split a command line the way the started process will see it.

    `CommandLineToArgvW` is the function Windows itself uses, so it is the only
    honest answer to "what does pyw.exe receive". Approximating it is how this
    kind of test ends up agreeing with the bug: an earlier draft here compared
    the *encoded* text and called a correctly-escaped `""` a corruption.

    A pure string function with no side effects - it touches nothing the
    conftest guards protect.
    """
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR,
                                           ctypes.POINTER(ctypes.c_int)]
    n = ctypes.c_int(0)
    p = shell32.CommandLineToArgvW(command_line, ctypes.byref(n))
    if not p:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return [p[i] for i in range(n.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(p)


def _argv_the_logon_launcher_delivers(vbs: str) -> list[str]:
    inner = vbs[vbs.index('shell.Run "'):vbs.rindex(", 0, False")]
    command_line = inner[len('shell.Run "'):-1].replace('""', '"')  # WSH reads it
    return _scheduled_argv(_win_argv(command_line)[3])              # pyw -3 -c <this>


def _argv_the_reconcile_task_delivers(script: str) -> list[str]:
    start = script.index("-Argument '") + len("-Argument '")
    argument = script[start:script.index("'\n", start)].replace("''", "'")
    return _scheduled_argv(_win_argv("pyw.exe " + argument)[3])


HOSTILE_ROOTS = [
    r"D:\my work",          # a space, the one everybody remembers
    "D:\\work\\",           # trailing backslash, list2cmdline's classic hazard
    'D:\\wo"rk',            # a double quote: VBScript's own escape character
    "D:\\o'brien",          # a single quote: flips repr() to double-quoting
    'D:\\o\'b"r',           # both, so neither quoting style is a safe harbour
    "D:\\r\u00e9pos",       # non-ASCII, decoded from wchar_t by the child
    r"D:\a&b",              # safe only because neither launcher goes via a shell
    r"D:\a^b",
]


@pytest.mark.parametrize("root", HOSTILE_ROOTS)
def test_the_root_reaches_both_launchers_intact(root, monkeypatch):
    """Every encoding between here and the running process, for each layer.

    The root crosses `repr()` into Python source, `list2cmdline` into the pyw
    command line, and then either a VBScript string literal or a PowerShell one
    plus PowerShell's own parsing. Nine characters that break the naive version
    of at least one of those.
    """
    scripts = []
    monkeypatch.setattr(pwsh, "run", lambda script: scripts.append(script) or _ok())
    tasks_mod._register_reconcile_task(r"C:\pkg", "default", root)

    bootstrap = _scheduled_argv(
        _bootstrap_command(r"C:\pkg", "default", root, ["capture"]))
    logon = _argv_the_logon_launcher_delivers(_build_vbs(r"C:\pkg", "default", root))
    reconcile = _argv_the_reconcile_task_delivers(scripts[0])

    assert bootstrap[3] == root
    assert logon[3] == root
    assert reconcile[3] == root
    assert logon[-2:] == ["up", "--unattended"]
    assert reconcile[-1] == "capture"


def test_a_percent_in_the_root_is_expanded_by_the_logon_launcher():
    """The one input where the three layers legitimately disagree.

    `WScript.Shell.Run` expands environment variables in the command string it
    is given, so a `%NAME%` pair in the root is substituted before the process
    starts. Measured, not read: a launcher built with `D:\\%USERPROFILE%\\r`
    delivered `D:\\C:\\Users\\<user>\\r` to the child.

    An earlier version of the parametrized test above carried this root with
    the comment "WSH does not expand these; prove it" — asserting the opposite
    of the truth, in a test structurally incapable of noticing, because it
    decodes with CommandLineToArgvW and never invokes WSH. Pinned here as the
    limitation it is rather than left as a false claim.

    Not fixed: WSH has no escape for this, avoiding it means a different launch
    mechanism entirely, and a repository root containing `%` is pathological.
    The reconcile path is unaffected — it never goes through WSH.
    """
    root = r"D:\%USERPROFILE%\r"

    bootstrap = _scheduled_argv(
        _bootstrap_command(r"C:\pkg", "default", root, ["capture"]))

    # Intact in the source the launcher carries; WSH substitutes at run time,
    # which is past anything this suite can observe without starting one.
    assert bootstrap[3] == root
    assert "%USERPROFILE%" in _build_vbs(r"C:\pkg", "default", root)


def _ok():
    return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")


def test_install_tasks_hands_over_the_root_it_was_invoked_with(monkeypatch):
    """The seam the bug actually lived at.

    `tasks.install` can thread a root through flawlessly and the command can
    still never give it one — which is what happened: `cmd_install_tasks`
    passed the package directory and the layout, and the root the user typed
    went no further than argparse.
    """
    import reloaded.__main__ as main_mod

    got = []
    monkeypatch.setattr(main_mod.tasks_mod, "install",
                        lambda pkg, layout, repos_root: got.append(
                            (layout, repos_root)) or 0)

    main_mod.cmd_install_tasks(cli_args(layout="work", repos_root=r"D:\work"))

    assert got == [("work", r"D:\work")]


def test_install_tasks_resolves_a_relative_root_before_baking_it_in(monkeypatch):
    """A relative root is legal everywhere else — `resolve_repo` reads it
    against the caller's directory. A scheduled task has a different one, so
    `..\\repos` baked into the launcher names a different place at every logon,
    and `resolve_tab` joins tab titles to somewhere that does not exist."""
    import os
    import reloaded.__main__ as main_mod

    got = []
    monkeypatch.setattr(main_mod.tasks_mod, "install",
                        lambda pkg, layout, repos_root: got.append(repos_root) or 0)

    main_mod.cmd_install_tasks(cli_args(repos_root=os.path.join("..", "repos")))

    assert os.path.isabs(got[0]), f"a relative root was persisted: {got[0]!r}"
    assert ".." not in got[0]


def test_install_says_what_it_baked_in(monkeypatch, fake_startup, capsys):
    """A bare re-run replaces omitted options with defaults, and the documented
    upgrade path is "re-run install-tasks after moving the checkout" — so a
    re-run that silently reverts a custom root to `~/repos` is a trap the docs
    walk you into. It has to say what it just registered."""
    _mock_powershell(monkeypatch, 0)

    install(str(fake_startup / "pkg"), "work", r"D:\work")

    out = capsys.readouterr().out
    assert "--layout work" in out
    assert r"--repos-root D:\work" in out


def test_bootstrap_command_needs_no_pythonpath_env_var():
    """The package directory goes to the FRONT of sys.path from the command
    itself - behind an installed copy, the launcher would run that instead.
    Read back by parsing the source rather than by substring, so an escaped
    form of the path that Python would decode to something else cannot pass."""
    import ast

    cmd = _bootstrap_command(r"C:\pkg", "default", ROOT, ["up", "--unattended"])
    inserted = [tuple(ast.literal_eval(a) for a in node.args)
                for node in ast.walk(ast.parse(cmd))
                if isinstance(node, ast.Call) and ast.unparse(node.func) == "sys.path.insert"]
    assert inserted == [(0, r"C:\pkg")]
    assert "from reloaded.__main__ import main" in cmd


def test_bootstrap_command_survives_a_package_dir_with_a_single_quote(tmp_path):
    # repr() switches to double-quoted Python literals when the string
    # contains a single quote -- must not break the surrounding construction.
    weird = str(tmp_path) + "\\o'brien"
    cmd = _bootstrap_command(weird, "default", ROOT, ["capture"])
    # The resulting text must still be a single valid Python expression -- if
    # this compiles, the quoting held together correctly end-to-end.
    compile(cmd, "<bootstrap>", "exec")


def test_build_vbs_runs_hidden_and_non_blocking():
    vbs = _build_vbs(r"C:\pkg", "default", ROOT)
    assert "shell.Run" in vbs
    assert vbs.rstrip().endswith(", 0, False")


def test_build_vbs_needs_no_pythonpath_environment_line():
    # The old design set PYTHONPATH via shell.Environment; the bootstrap
    # approach folds sys.path setup into the command itself instead.
    vbs = _build_vbs(r"C:\pkg", "default", ROOT)
    assert "Environment" not in vbs


def test_build_vbs_targets_pyw_with_the_stable_launcher_flag():
    vbs = _build_vbs(r"C:\pkg", "default", ROOT)
    assert "pyw.exe -3 -c" in vbs


def test_build_vbs_embeds_the_unattended_up_command():
    vbs = _build_vbs(r"C:\pkg", "work", ROOT)
    assert _scheduled_argv(vbs) == [
        "--layout", "work", "--repos-root", ROOT, "up", "--unattended"]


@pytest.fixture
def fake_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    return tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def test_startup_vbs_path_is_under_the_startup_folder(fake_startup):
    assert startup_vbs_path() == fake_startup / STARTUP_VBS_NAME


def _mock_powershell(monkeypatch, returncode, stdout="", stderr=""):
    """Fake every PowerShell run with one answer. Returns the scripts it was
    handed, in order."""
    scripts = []

    def fake_run(argv, **kwargs):
        # Accepts **kwargs rather than a fixed signature so the fake does not
        # pin the real call's exact keyword set. Asserts the one keyword that
        # is load-bearing: powershell is console-subsystem, so without this
        # flag it gets a visible window - and install/uninstall are reachable
        # from a windowless parent.
        assert argv[0] == "powershell", f"not PowerShell: {argv[0]!r}"
        assert kwargs.get("creationflags") == pwsh.NO_WINDOW, (
            "PowerShell spawned without CREATE_NO_WINDOW"
        )
        scripts.append(argv[-1])
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(tasks_mod.subprocess, "run", fake_run)
    return scripts


def test_install_registers_the_reconcile_task_with_battery_and_timeout_settings(fake_startup, monkeypatch, tmp_path):
    """The two MEDIUM-severity findings this guards: the task must run on
    battery (laptops), and must not be able to wedge reconciliation
    indefinitely (ExecutionTimeLimit below the trigger interval)."""
    scripts = _mock_powershell(monkeypatch, 0)
    rc = install(str(tmp_path / "pkg"), "default", ROOT)
    assert rc == 0
    script = scripts[-1]
    assert "-AllowStartIfOnBatteries" in script
    assert "-DontStopIfGoingOnBatteries" in script
    assert f"-Minutes {RECONCILE_EXECUTION_TIME_LIMIT_MINUTES}" in script
    assert f"-Minutes {RECONCILE_INTERVAL_MINUTES}" in script
    assert "-MultipleInstances IgnoreNew" in script
    # The default is below normal, where a capture on a busy machine is too
    # slow to read every window's tabs, and saves nothing.
    assert "-Priority 5" in script
    assert "pyw.exe" in script
    assert TASK_RECONCILE in script


def test_install_writes_a_vbs(fake_startup, monkeypatch, tmp_path):
    _mock_powershell(monkeypatch, 0)

    rc = install(str(tmp_path / "pkg"), "default", ROOT)
    assert rc == 0
    assert (fake_startup / STARTUP_VBS_NAME).exists()


def test_install_writes_a_vbs_windows_script_host_can_actually_read(
    fake_startup, monkeypatch, tmp_path
):
    """Assert on bytes, not text.

    read_text() applies universal newlines, so it returns the same string for
    a correct \\r\\n file and a broken \\r\\r\\n one - the obvious regression
    test cannot see this bug. Only the bytes distinguish them.

    Encoding is load-bearing, not cosmetic: wscript decodes a BOM-less file
    with the ANSI code page, so a non-ASCII install path arrives mojibake'd
    and the logon launcher silently starts nothing. utf-8-sig is not an
    alternative - WSH rejects it with "Invalid character".
    """
    _mock_powershell(monkeypatch, 0)
    fake_startup.mkdir(parents=True)

    assert install(str(tmp_path / "pkg"), "default", ROOT) == 0
    raw = (fake_startup / STARTUP_VBS_NAME).read_bytes()

    assert raw[:2] in (b"\xff\xfe", b"\xfe\xff"), "no UTF-16 BOM; WSH will assume ANSI"
    assert raw[:3] != b"\xef\xbb\xbf", "utf-8-sig BOM is rejected by WSH"

    text = raw.decode("utf-16")
    assert "\r\r\n" not in text, "newline translation doubled the carriage returns"
    assert text.count("\r\n") == text.count("\n"), "mixed terminators"


def test_install_leaves_a_working_launcher_when_the_write_fails(
    fake_startup, monkeypatch, tmp_path
):
    """The write must not truncate a good launcher before it can fail.

    open(path, "w") truncates on open, so a failure mid-write left a 0-byte
    VBS that logon_launcher_installed() still reports as installed - having
    destroyed a launcher that worked, and leaving `down` to warn about a
    logon relaunch that can no longer happen.

    Also pins the handler's exception class: encoding errors are ValueError,
    not OSError, so `except OSError` alone would let one escape as a traceback
    out of an unattended install.
    """
    _mock_powershell(monkeypatch, 0)
    fake_startup.mkdir(parents=True)
    target = fake_startup / STARTUP_VBS_NAME
    assert install(str(tmp_path / "pkg"), "default", ROOT) == 0
    good = target.read_bytes()

    # Fail the move that publishes the new file. On Windows this is a real
    # failure mode - the Startup folder file can be held open by the shell.
    import reloaded.tasks as tasks_mod

    def denied(src, dst):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(tasks_mod.os, "replace", denied)
    rc = install(str(tmp_path / "pkg"), "default", ROOT)

    assert rc != 0
    assert target.read_bytes() == good, "a failed install damaged the launcher"
    assert not list(fake_startup.glob("*.tmp")), "left a temp file behind"


def test_install_fails_cleanly_when_task_registration_is_denied(
        fake_startup, monkeypatch, tmp_path, capsys):
    _mock_powershell(monkeypatch, 1, stdout="TASK:KEPT\n", stderr="Access is denied.")
    rc = install(str(tmp_path / "pkg"), "default", ROOT)
    assert rc != 0
    out = capsys.readouterr().out
    assert "Access is denied." in out, "failed for some other reason"
    assert "is as it was before this install" in out


# ── a failed install leaves both launchers as they were (#23) ─────────────


def test_a_first_install_that_fails_removes_the_launcher_it_wrote(
        fake_startup, monkeypatch, tmp_path):
    """The case that left a launcher the user did not know they had."""
    _mock_powershell(monkeypatch, 1, stdout="TASK:KEPT\n", stderr="denied")

    assert install(str(tmp_path / "pkg"), "default", ROOT) != 0
    assert not (fake_startup / STARTUP_VBS_NAME).exists()


def test_a_reinstall_that_fails_puts_the_previous_launcher_back(
        fake_startup, monkeypatch, tmp_path):
    """Byte for byte: the previous one carries the previous layout and root,
    which is what keeps the two launchers agreeing with each other."""
    fake_startup.mkdir(parents=True)
    target = fake_startup / STARTUP_VBS_NAME
    target.write_bytes(b"previous launcher")
    _mock_powershell(monkeypatch, 1, stdout="TASK:KEPT\n", stderr="denied")

    assert install(str(tmp_path / "pkg"), "work", r"D:\work") != 0
    assert target.read_bytes() == b"previous launcher"
    assert not list(fake_startup.glob("*.tmp"))


def test_a_launcher_that_cannot_be_read_is_never_taken_for_absent(
        fake_startup, monkeypatch, tmp_path):
    """Read as absent, a failed install would delete a launcher it replaced."""
    fake_startup.mkdir(parents=True)
    (fake_startup / STARTUP_VBS_NAME).write_bytes(b"previous launcher")
    monkeypatch.setattr(tasks_mod.pathlib.Path, "read_bytes",
                        lambda self: (_ for _ in ()).throw(PermissionError(13, "denied")))
    monkeypatch.setattr(tasks_mod.subprocess, "run",
                        lambda *a, **k: pytest.fail("touched the task"))

    assert install(str(tmp_path / "pkg"), "default", ROOT) == 1


def test_powershell_that_will_not_start_still_rolls_the_launcher_back(
        fake_startup, monkeypatch, tmp_path, capsys):
    """No exit code to look at, and it was once outside every handler."""
    def missing(argv, **kwargs):
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setattr(tasks_mod.subprocess, "run", missing)

    assert install(str(tmp_path / "pkg"), "default", ROOT) != 0
    assert not (fake_startup / STARTUP_VBS_NAME).exists()
    assert "is as it was before this install" in capsys.readouterr().out


@pytest.mark.parametrize("stdout, said", [
    ("TASK:CHANGED access denied\n", "could not be put back"),
    ("", "could not tell whether"),
])
def test_a_task_that_may_have_changed_is_not_reported_as_kept(
        stdout, said, fake_startup, monkeypatch, tmp_path, capsys):
    _mock_powershell(monkeypatch, 1, stdout=stdout, stderr="denied")

    install(str(tmp_path / "pkg"), "default", ROOT)

    out = capsys.readouterr().out
    assert said in out
    assert "as it was before" not in out


def test_a_launcher_that_cannot_be_put_back_says_what_it_will_run(
        fake_startup, monkeypatch, tmp_path, capsys):
    """Restoring is a second write that can fail like the first. What is left
    behind is then the new launcher, and the message says what that runs."""
    fake_startup.mkdir(parents=True)
    (fake_startup / STARTUP_VBS_NAME).write_bytes(b"previous launcher")
    _mock_powershell(monkeypatch, 1, stdout="TASK:KEPT\n", stderr="denied")
    real_publish = paths_mod.write_atomic
    calls = []

    def publish(path, data):
        calls.append(data)
        if len(calls) > 1:
            raise PermissionError(13, "Access is denied")
        real_publish(path, data)

    monkeypatch.setattr(paths_mod, "write_atomic", publish)

    install(str(tmp_path / "pkg"), "work", r"D:\work")

    out = capsys.readouterr().out
    assert "could not put the previous logon launcher back" in out
    assert r"--layout work --repos-root D:\work" in out


def test_an_interpreter_that_cannot_run_reloaded_stops_the_install_first(
        fake_startup, monkeypatch, tmp_path, capsys):
    """#22: before either launcher exists, not at the next sign-in."""
    monkeypatch.setattr(tasks_mod, "_preflight", lambda package_dir: "no psutil")
    monkeypatch.setattr(tasks_mod.subprocess, "run",
                        lambda *a, **k: pytest.fail("touched the task"))

    assert install(str(tmp_path / "pkg"), "default", ROOT) == 1
    assert not (fake_startup / STARTUP_VBS_NAME).exists()
    assert "no psutil" in capsys.readouterr().out


# ── the registration script's own rollback, run in real PowerShell ────────
#
# Python fakes cannot tell whether the script restores anything; this runs it
# with the scheduled-task cmdlets replaced by functions (which PowerShell
# resolves ahead of cmdlets) over an in-memory table. Nothing reaches Task
# Scheduler.

_FAKE_CMDLETS = r"""
$global:defs = @{}
$global:restored = 0
function Root($TaskPath) { if ($TaskPath -ne '\') { throw "wrong folder: $TaskPath" } }
function Get-ScheduledTask {
    # Advanced, as the real cmdlet is, so -ErrorAction is honoured: a script
    # that asked for SilentlyContinue would read every error here as no task.
    # The ids are the real ones (measured on 5.1); a missing module shares
    # ObjectNotFound with a missing task, and only the id tells them apart.
    [CmdletBinding()] param($TaskPath, $TaskName)
    Root $TaskPath
    if ($global:unreadable) { Write-Error -Category PermissionDenied -ErrorId 'HRESULT 0x80070005' 'unreadable'; return }
    if ($global:noModule) { Write-Error -Category ObjectNotFound -ErrorId 'CommandNotFoundException' 'no scheduler module'; return }
    if (-not $global:defs.ContainsKey($TaskName)) { Write-Error -Category ObjectNotFound -ErrorId 'CmdletizationQuery_NotFound' 'none'; return }
    [pscustomobject]@{ TaskName = $TaskName }
}
function Export-ScheduledTask { param($TaskPath, $TaskName) Root $TaskPath; $global:defs[$TaskName] }
function New-ScheduledTaskAction { 'action' }
function New-ScheduledTaskTrigger { 'trigger' }
function New-ScheduledTaskSettingsSet { 'settings' }
function Register-ScheduledTask {
    param($TaskPath, $TaskName, $Action, $Trigger, $Settings, $Xml, [switch]$Force)
    Root $TaskPath
    if ($Xml) {
        $global:restored++
        if ($global:restoreFails) { throw 'restore denied' }
        $global:defs[$TaskName] = $Xml; return
    }
    if ($global:half) { $global:defs[$TaskName] = $global:half }
    if ($global:registerFails) { throw 'register denied' }
    $global:defs[$TaskName] = '<Task>new</Task>'
}
function Unregister-ScheduledTask { param($TaskPath, $TaskName, $Confirm) Root $TaskPath; $global:defs.Remove($TaskName) }
"""


_GLOBALS = ("defs", "restored", "unreadable", "noModule", "half", "registerFails",
            "restoreFails")


def _wrapped(setup: str, script: str) -> str:
    """`script` over the fake cmdlets, reporting the task table as it ends."""
    return (_FAKE_CMDLETS + setup + "\ntry {\n" + script + "\n} finally { "
            f"'STATE:' + $global:defs['{TASK_RECONCILE}']; "
            "'RESTORES:' + $global:restored }")


def _scripts() -> tuple[str, str]:
    """The registration and removal scripts, as tasks.py writes them: recorded,
    not run. Neither depends on what the scheduler holds."""
    seen = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(pwsh, "run", lambda script: seen.append(script) or _ok())
        tasks_mod._register_reconcile_task(r"C:\pkg", "default", ROOT)
        tasks_mod._remove_reconcile_task()
    register, remove = seen
    return register, remove


def _existing(xml):
    return f"\n$global:defs['{TASK_RECONCILE}'] = '{xml}'"


# (setup, kept, state, restores) for a registration that fails.
_FAILED_REGISTRATIONS = [
    # Changed, then failed: the old definition goes back. Differs only in case,
    # which PowerShell's -eq would have called equal.
    (_existing("<Task>A</Task>") + "; $global:half = '<Task>a</Task>'; $global:registerFails = 1",
     True, "<Task>A</Task>", 1),
    # Created, then failed, with nothing before: removed, not restored.
    ("\n$global:half = '<Task>half</Task>'; $global:registerFails = 1", True, "", 0),
    # Failed without changing anything: nothing to put back.
    (_existing("<Task>A</Task>") + "; $global:registerFails = 1", True, "<Task>A</Task>", 0),
    # Putting it back failed too.
    (_existing("<Task>A</Task>") + "; $global:half = '<Task>a</Task>'; "
     "$global:registerFails = 1; $global:restoreFails = 1", False, "<Task>a</Task>", 1),
    # Could not read what was there: nothing touched, and never read as absent.
    (_existing("<Task>A</Task>") + "; $global:unreadable = 1", True, "<Task>A</Task>", 0),
    # Nor when the scheduler cmdlets will not load, which is ObjectNotFound too.
    (_existing("<Task>A</Task>") + "; $global:noModule = 1", True, "<Task>A</Task>", 0),
]
_REGISTERED = _existing("<Task>A</Task>")

# (setup, ok, said, state) for a removal.
_REMOVALS = [
    (_existing("<Task>A</Task>"), True, "Removed", ""),
    ("", True, "No scheduled task named", ""),
    # The bug: -ErrorAction SilentlyContinue read this as "no task", and
    # uninstall-tasks exited 0 over a task still scheduled.
    (_existing("<Task>A</Task>") + "; $global:unreadable = 1", False,
     "could not remove", "<Task>A</Task>"),
    # Same category as a missing task, ObjectNotFound: the id decides.
    (_existing("<Task>A</Task>") + "; $global:noModule = 1", False,
     "no scheduler module", "<Task>A</Task>"),
]


def _run_batch(cases, folder) -> dict:
    """Every (setup, script) case in ONE Windows PowerShell, as each would
    have read run alone with `pwsh.run`: a PowerShell start per case was most
    of this file's time (#104).

    Each case's script runs from a file of its own, which is what keeps one
    case's `exit` from ending the batch: in a script file it ends the script
    and sets $LASTEXITCODE, the code `-Command` would have exited with. A
    throw that leaves the script is what `-Command` reports as exit 1 with
    the error on stderr, so it is caught and reported as that; an error the
    script writes without leaving is that case's stderr too, as it would be
    the process's. Every global the fakes read is cleared between cases, and
    the fakes defined again.
    `test_a_batched_case_reads_as_its_own_powershell_would` holds this to
    real single runs, every case.

    Scripts run from files, so the batch sets a process-scoped execution
    policy first: `-Command` text is not subject to one, a .ps1 is, and a
    machine set to Restricted would otherwise fail every case here while
    production's own runs were fine.
    """
    lines = ["[Console]::OutputEncoding=[Text.Encoding]::UTF8",
             "Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force"]
    for i, (setup, script) in enumerate(cases):
        path = folder / f"case{i}.ps1"
        path.write_text(script, encoding="utf-8-sig")
        lines += [
            f"'CASE {i}'",
            "Remove-Variable -Scope Global -ErrorAction Ignore -Name "
            + ",".join(_GLOBALS),
            _FAKE_CMDLETS + setup,
            "try { $global:LASTEXITCODE = 0; & "
            f"{pwsh.literal(str(path))} 2>&1 | ForEach-Object {{ "
            "if ($_ -is [Management.Automation.ErrorRecord]) { 'ERR:' + "
            "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($_ | Out-String))) "
            "} else { $_ } }; 'RC:' + $global:LASTEXITCODE } "
            "catch { 'RC:1'; 'ERR:' + [Convert]::ToBase64String("
            "[Text.Encoding]::UTF8.GetBytes(($_ | Out-String))) }",
            f"'STATE:' + $global:defs['{TASK_RECONCILE}']; 'RESTORES:' + $global:restored",
            f"'END {i}'",
        ]
    proc = _real_run_powershell("\n".join(lines))
    out = proc.stdout.splitlines()
    results = {}
    for i, case in enumerate(cases):
        if f"CASE {i}" not in out or f"END {i}" not in out:
            pytest.fail(f"the batch stopped at case {i}\nstdout:\n{proc.stdout}\n"
                        f"stderr:\n{proc.stderr}")
        own = out[out.index(f"CASE {i}") + 1:out.index(f"END {i}")]
        code = int(next(l[3:] for l in own if l.startswith("RC:")))
        err = "".join(base64.b64decode(l[4:]).decode("utf-8")
                      for l in own if l.startswith("ERR:"))
        stdout = "\n".join(l for l in own if not l.startswith(("RC:", "ERR:")))
        results[case] = subprocess.CompletedProcess(
            ["powershell"], code, stdout=stdout + "\n", stderr=err)
    return results


@pytest.fixture(scope="module")
def scheduler(tmp_path_factory):
    """`scheduler(setup, script)`: that script's run over the fake cmdlets.

    Every case in this file runs in the one batch, on first use - inside a
    test rather than as the fixture is set up, since a module fixture is set
    up before conftest's function-scoped blast door, and nothing here should
    start outside it. Under xdist the cases share an xdist_group, so one
    worker runs them all and starts the batch once.
    """
    results = {}

    def run(setup: str, script: str) -> subprocess.CompletedProcess:
        if not results:
            register, remove = _scripts()
            cases = ([(s, register) for s, *_ in _FAILED_REGISTRATIONS]
                     + [(_REGISTERED, register)]
                     + [(s, remove) for s, *_ in _REMOVALS])
            results.update(_run_batch(list(dict.fromkeys(cases)),
                                      tmp_path_factory.mktemp("scheduler")))
        try:
            return results[(setup, script)]
        except KeyError:
            raise AssertionError("a case the batch does not hold: add its "
                                 "setup to this file's case lists") from None

    return run


def _fake_cmdlets(monkeypatch, scheduler, setup: str):
    """Run every scheduled-task script over the fake cmdlets, in real
    PowerShell. Returns a function reading the last run's (state, restores)."""
    runs = []

    def run(script):
        runs.append(scheduler(setup, script))
        return runs[-1]

    monkeypatch.setattr(pwsh, "run", run)

    def after():
        out = runs[-1].stdout.splitlines()
        state = next(l[6:] for l in out if l.startswith("STATE:"))
        restores = int(next(l[9:] for l in out if l.startswith("RESTORES:")))
        return state, restores

    return after


def _run_with_fake_cmdlets(monkeypatch, scheduler, setup: str):
    after = _fake_cmdlets(monkeypatch, scheduler, setup)
    rc, detail, kept = tasks_mod._register_reconcile_task(r"C:\pkg", "default", ROOT)
    return (rc, kept, *after())


_ONE_WORKER = pytest.mark.xdist_group("scheduler-batch")


@_ONE_WORKER
@pytest.mark.parametrize("setup, kept, state, restores", _FAILED_REGISTRATIONS)
def test_a_failed_registration_puts_the_task_back(monkeypatch, scheduler, setup, kept,
                                                  state, restores):
    rc, got_kept, got_state, got_restores = _run_with_fake_cmdlets(
        monkeypatch, scheduler, setup)

    assert rc != 0
    assert (got_kept, got_state, got_restores) == (kept, state, restores)


@_ONE_WORKER
def test_a_successful_registration_reports_success(monkeypatch, scheduler):
    rc, _kept, state, restores = _run_with_fake_cmdlets(monkeypatch, scheduler,
                                                        _REGISTERED)

    assert rc == 0
    assert (state, restores) == ("<Task>new</Task>", 0)


# ── removal, through the same lookup and the same fakes ───────────────────
#
# Every fake cmdlet refuses a call without `-TaskPath '\'`, so a run that
# passes these touched only the root folder's task.


@_ONE_WORKER
@pytest.mark.parametrize("setup, ok, said, state", _REMOVALS)
def test_removal_tells_absent_from_unreadable(monkeypatch, scheduler, setup, ok, said,
                                              state):
    after = _fake_cmdlets(monkeypatch, scheduler, setup)

    got_ok, message = tasks_mod._remove_reconcile_task()

    assert (got_ok, after()[0]) == (ok, state)
    assert said in message


@_ONE_WORKER
def test_an_unreadable_task_fails_the_uninstall(fake_startup, monkeypatch, scheduler,
                                                capsys):
    _fake_cmdlets(monkeypatch, scheduler, _REMOVALS[2][0])

    assert uninstall() == 1
    assert "unreadable" in capsys.readouterr().out


_EVERY_CASE = ([(case[0], 0) for case in _FAILED_REGISTRATIONS]
               + [(_REGISTERED, 0)]
               + [(case[0], 1) for case in _REMOVALS])


# Not in the batch's xdist_group: each case's own PowerShell start is the
# cost here, and it spreads across workers. A worker that runs one of these
# without the group starts its own batch, once.
@pytest.mark.parametrize("setup, which", _EVERY_CASE,
                         ids=[f"register{i}" for i in range(len(_FAILED_REGISTRATIONS))]
                         + ["registered"] + [f"remove{i}" for i in range(len(_REMOVALS))])
def test_a_batched_case_reads_as_its_own_powershell_would(scheduler, monkeypatch,
                                                          setup, which):
    """The batch stands in for a PowerShell start per case, so it has to
    report what that start would - every case, alone and in the batch. As
    tasks.py reads it (`_schedule`): the exit code, the outcome it said and
    why, and whether there was an error and what its first line says; and
    the task table each leaves."""
    script = _scripts()[which]
    alone = _real_run_powershell(_wrapped(setup, script))
    batched = scheduler(setup, script)

    def read(proc):
        monkeypatch.setattr(pwsh, "run", lambda s: proc)
        run = tasks_mod._schedule(script)
        error = run.error.splitlines()[0] if run.error else ""
        state = [line for line in (proc.stdout or "").splitlines()
                 if line.startswith(("STATE:", "RESTORES:"))]
        return run.code, run.said, run.why, error, state

    assert read(batched) == read(alone)


def test_removal_and_registration_share_one_lookup(monkeypatch):
    scripts = []
    monkeypatch.setattr(pwsh, "run", lambda script: scripts.append(script) or _ok())

    tasks_mod._register_reconcile_task(r"C:\pkg", "default", ROOT)
    tasks_mod._remove_reconcile_task()

    lookup = tasks_mod._lookup(pwsh.literal(TASK_RECONCILE))
    assert all(lookup in s for s in scripts)
    assert not any("SilentlyContinue" in s for s in scripts)


def test_powershell_that_will_not_start_fails_the_removal(monkeypatch):
    """Registration already caught this; removal let it escape as a traceback."""
    monkeypatch.setattr(pwsh, "run", lambda script: (_ for _ in ()).throw(
        FileNotFoundError(2, "no powershell")))

    ok, message = tasks_mod._remove_reconcile_task()

    assert not ok
    assert "no powershell" in message


# ── the scheduler seam ────────────────────────────────────────────────────


def _says(monkeypatch, stdout, returncode=0, stderr=""):
    monkeypatch.setattr(pwsh, "run", lambda script: subprocess.CompletedProcess(
        [], returncode, stdout=stdout, stderr=stderr))
    return tasks_mod._schedule("script")


def test_the_one_word_is_the_outcome(monkeypatch):
    run = _says(monkeypatch, "noise\nTASK:CHANGED access denied\n", 1, " boom ")

    assert run == tasks_mod.TaskRun(1, Said.CHANGED, "access denied", "boom")


@pytest.mark.parametrize("stdout", [
    "TASK:MAYBE\n",
    "TASK:REMOVED\nTASK:ABSENT\n",
    "TASK:REMOVED\nTASK:UNKNOWN\n",
])
def test_an_unknown_or_second_word_decides_nothing(monkeypatch, stdout):
    """Every script says one thing. Read as success, noise like this would
    be an uninstall reporting what it cannot know."""
    assert _says(monkeypatch, stdout).said is None


def test_an_uninstall_that_said_two_things_fails(fake_startup, monkeypatch):
    _mock_powershell(monkeypatch, 0, stdout="TASK:REMOVED\nTASK:ABSENT\n")

    assert uninstall() == 1


def test_a_word_must_open_its_line(monkeypatch):
    assert _says(monkeypatch, "said TASK:REMOVED\n").said is None


def test_powershell_that_never_started_has_no_exit_code(monkeypatch):
    monkeypatch.setattr(pwsh, "run", lambda script: (_ for _ in ()).throw(OSError("gone")))

    assert tasks_mod._schedule("script") == tasks_mod.TaskRun(None, None, "", "gone")


# ── the interpreter the launchers will start (#22) ────────────────────────


def _interpreter(monkeypatch, returncode, stdout="", stderr="", raises=None):
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        if raises:
            raise raises
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(tasks_mod.subprocess, "run", run)
    return seen


# A directory that does not exist, so no sibling python.exe is found on the
# machine running the suite.
INTERPRETER = "interpreter 'C:\\\\NoSuchPython\\\\pythonw.exe'\n"


def test_the_preflight_runs_what_the_launchers_run(monkeypatch):
    """Exactly the argv both launchers start, decoded from each, up to the
    code: not sys.executable, which is whatever ran this install."""
    seen = _interpreter(monkeypatch, 0, INTERPRETER + "imports ok\n")
    assert _real_preflight(r"C:\pkg") == ""
    scripts = []
    monkeypatch.setattr(pwsh, "run", lambda script: scripts.append(script) or _ok())
    tasks_mod._register_reconcile_task(r"C:\pkg", "default", ROOT)

    vbs = _build_vbs(r"C:\pkg", "default", ROOT)
    run = vbs[vbs.index('shell.Run "') + len('shell.Run "'):vbs.rindex('", 0, False')]
    logon = _win_argv(run.replace('""', '"'))
    execute = scripts[0].split("-Execute ")[1].split(" -Argument")[0]
    argument = scripts[0].split("-Argument '")[1].split("'\n")[0].replace("''", "'")
    reconcile = _win_argv(execute.strip("'") + " " + argument)

    assert seen[0][:-1] == logon[:-1] == reconcile[:-1] == ["pyw.exe", "-3", "-c"]
    assert "psutil" in seen[0][-1] and "uiautomation" in seen[0][-1]


def test_a_missing_dependency_names_the_interpreter_and_the_fix(monkeypatch):
    _interpreter(monkeypatch, 1, INTERPRETER,
                 "Traceback ...\nModuleNotFoundError: No module named 'psutil'\n")

    problem = _real_preflight(r"C:\pkg")

    assert r"C:\NoSuchPython\pythonw.exe" in problem
    assert "No module named 'psutil'" in problem
    # A quoted path runs in PowerShell only behind the call operator.
    assert "& 'C:\\NoSuchPython\\pythonw.exe' -m pip install psutil uiautomation" in problem


def test_an_apostrophe_in_the_interpreter_path_is_still_read(monkeypatch):
    """ascii() switches to double quotes for it."""
    record = "interpreter " + ascii("C:\\Users\\O'Brien\\pythonw.exe") + "\n"
    _interpreter(monkeypatch, 1, record,
                 "ModuleNotFoundError: No module named 'psutil'\n")

    problem = _real_preflight(r"C:\pkg")

    assert "C:\\Users\\O'Brien\\pythonw.exe, which" in problem
    assert "'C:\\Users\\O''Brien\\pythonw.exe' -m pip" in problem


def test_another_failure_is_shown_as_it_is(monkeypatch):
    """A broken checkout is not fixed by installing two packages."""
    _interpreter(monkeypatch, 1, INTERPRETER, "SyntaxError: invalid syntax\n")

    problem = _real_preflight(r"C:\pkg")

    assert "SyntaxError: invalid syntax" in problem
    assert "pip install" not in problem


def test_a_non_ascii_interpreter_path_survives(monkeypatch):
    _interpreter(monkeypatch, 1, "interpreter 'C:\\\\r\\xe9pos\\\\pythonw.exe'\n",
                 "ModuleNotFoundError: No module named 'uiautomation'\n")

    assert "C:\\r\u00e9pos\\pythonw.exe" in _real_preflight(r"C:\pkg")


def test_exit_zero_without_the_closing_record_is_not_success(monkeypatch):
    """PYLAUNCHER_DRYRUN, for one, exits 0 without running Python."""
    _interpreter(monkeypatch, 0, "C:\\NoSuchPython\\pythonw.exe -3 -c ...\n")

    assert _real_preflight(r"C:\pkg") != ""


def test_no_launcher_is_not_reported_as_missing_imports(monkeypatch):
    _interpreter(monkeypatch, 0, raises=FileNotFoundError(2, "not found"))

    problem = _real_preflight(r"C:\pkg")

    assert "pyw.exe was not found" in problem
    assert "pip install" not in problem


def test_a_launcher_that_starts_no_python_says_so(monkeypatch):
    _interpreter(monkeypatch, 103, "", "No suitable Python runtime found\n")

    problem = _real_preflight(r"C:\pkg")

    assert "did not start a Python" in problem
    assert "No suitable Python runtime found" in problem


def test_uninstall_reports_success_when_the_task_is_actually_removed(fake_startup, monkeypatch):
    _mock_powershell(monkeypatch, 0, stdout="TASK:REMOVED\n")
    assert uninstall() == 0


def test_a_launcher_that_cannot_be_removed_fails_the_uninstall(
        fake_startup, monkeypatch, capsys):
    """Not "no logon deploy": exists() answered False for a file it could not
    stat, and the launcher stayed behind a success."""
    _mock_powershell(monkeypatch, 0, stdout="TASK:REMOVED\n")
    monkeypatch.setattr(tasks_mod.pathlib.Path, "unlink",
                        lambda self, *a: (_ for _ in ()).throw(PermissionError(13, "denied")))

    assert uninstall() == 1
    out = capsys.readouterr().out
    assert "could not remove" in out
    assert "No logon deploy" not in out


def test_logon_launcher_installed_true_when_the_vbs_exists(fake_startup):
    fake_startup.mkdir(parents=True)
    (fake_startup / STARTUP_VBS_NAME).write_text("stub", encoding="utf-8")
    assert logon_launcher_installed() is True


def test_logon_launcher_installed_false_when_absent(fake_startup):
    assert logon_launcher_installed() is False


def test_uninstall_reports_failure_when_deletion_is_denied(fake_startup, monkeypatch):
    """The bug this guards: a real failure (access denied, task locked) must
    not be reported as success just because it also exits non-zero the way
    "not found" used to."""
    _mock_powershell(monkeypatch, 1, stderr="Access is denied.")
    assert uninstall() == 1


def test_uninstall_removes_the_vbs_launcher(fake_startup, monkeypatch):
    """ABSENT is a task that never existed, and reads as success.
    Locale-independent by construction: this checks Get-ScheduledTask's
    structured ABSENT/REMOVED marker, never schtasks.exe's translated error
    text -- the previous version misread a real failure as "not found" on
    any non-English Windows install."""
    _mock_powershell(monkeypatch, 0, stdout="TASK:ABSENT\n")
    fake_startup.mkdir(parents=True)
    (fake_startup / STARTUP_VBS_NAME).write_text("stub", encoding="utf-8")
    assert uninstall() == 0
    assert not (fake_startup / STARTUP_VBS_NAME).exists()
