"""Launch construction: turn a Layout into wt invocations."""
from __future__ import annotations

import os
import subprocess
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace

from . import agents as agents_mod
from . import discover
from . import parked as parked_mod
from . import pwsh
from . import tabs as tabs_mod
from . import win32
from .discover import LOOP_VERSION
from .layout import Layout, Monitor, Tab, clamp_rect, session_key, window_id
from .paths import (norm, parked_record, restore_marker, shell_marker_parts,
                    tab_title)

STAGGER_SECONDS = 4

# A Claude transcript this large is worth a warning as its tab opens.
SIZE_WARN_BYTES = 100 * 1024 * 1024

# How long to let Windows Terminal settle its own startup layout before
# verifying/fixing a window's placement - see execute(). Waited once, after
# every window in the plan has already been placed, rather than once per
# window: the wait is about giving WT's own in-progress layout time to
# finish clobbering (or not) whatever we just applied, not about anything
# specific to a single window, so paying it N times for N windows would be
# pure added serial latency for the same one-time settling.
GEOMETRY_SETTLE_SECONDS = 0.3

# When the session now running started: stamped at the head of every pass of
# the run loop (restart_loop), and again by an agent's new-conversation
# fallback, which starts a second process inside one pass.
SESSION_STARTED_AT = "$rlStart=Get-Date"

# How recently the agent's program must have been installed, when its session
# ends, for the tab to read the session as one that updated itself and quit.
UPDATED_WITHIN_SECONDS = 60


def human_size(n: int) -> str:
    mb = n / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{int(round(mb))} MB"


def park_write(cwd: str, kind: str) -> str:
    """Statements, in the tab, that record it as parked (parked.py) and set
    `$rlParked` - only once the record is there.

    The record holds its directory and kind, the agent command it takes back
    (`$rlAgent`, an exact resume a marker last handed the loop, else the tab's
    own invocation `$rlInv` - never a command typed at the prompt), and its
    shell, by pid and start time, so a record left by a shell since gone is
    told from the tab open now. Written to a temporary file and moved into
    place, so a reader never sees half of one; by .NET, for an absolute path
    and UTF-8 without a byte-order mark in both PowerShell versions. A
    failure says so and leaves the tab unparked: a tab that reads as parked
    with no record is one a restore would start, taking the conversation
    back."""
    path = str(parked_record(cwd, kind))
    record, tmp = pwsh.literal(path), pwsh.literal(path + ".tmp")
    return ("try { $rlCmd=$rlInv; if ($rlAgent) { $rlCmd=$rlAgent }; "
            f"$rlRec=[ordered]@{{cwd={pwsh.literal(cwd)}; agent={pwsh.literal(kind)}; "
            "command=$rlCmd; shell_pid=$PID; "
            "shell_created=[DateTimeOffset]::new((Get-Process -Id $PID).StartTime)"
            ".ToUnixTimeMilliseconds()}; "
            f"[IO.File]::WriteAllText({tmp}, ($rlRec | ConvertTo-Json -Compress)); "
            f"Move-Item -LiteralPath {tmp} -Destination {record} -Force -ErrorAction Stop; "
            "$rlParked=$true } catch { "
            "Write-Host \"[reloaded] could not park this tab: $_\" -ForegroundColor Red }")


def park_remove(cwd: str, kind: str) -> str:
    """Statements that remove the tab's record and clear `$rlParked` - only
    once it is gone: one left behind would keep the tab parked for every
    restore, while its session runs."""
    record = pwsh.literal(str(parked_record(cwd, kind)))
    return (f"try {{ [IO.File]::Delete({record}) }} catch {{}}; "
            f"if ([IO.File]::Exists({record})) {{ "
            "Write-Host '[reloaded] could not unpark this tab: its record would not delete.' "
            "-ForegroundColor Red } else { $rlParked=$false }")


def updated_test(binary: str) -> str:
    """The test, in the tab, that the session just ended was its agent
    updating itself: `binary`'s file on PATH was installed while the session
    ran (`$rlStart`), within UPDATED_WITHIN_SECONDS of it ending.

    Codex asks at startup to update, installs, and exits ("Please restart
    Codex"). Installed is the later of the file's two times, since the two
    installers keep different ones (measured): Codex's standalone installer
    extracts a new release whose files keep the build's write time and get a
    new creation time; Claude Code's overwrites `~/.local/bin/claude.exe`, which
    keeps its creation time and gets a new write time.

    Recent, because Claude Code updates itself in the background without
    exiting: one updated an hour into its session was not quit by the update.

    Once per install (`$rlDone`), and never for a time ahead of the clock: a
    file dated in the future would otherwise pass on every exit until the
    clock caught up. UTC, so a DST change cannot shift the window.

    Only when what ran was the agent, which the loop knows rather than
    guesses: nothing in `$rlRan` is the tab's own invocation, and a command
    equal to `$rlAgent` is the exact resume a marker handed it. A command
    typed at the prompt is neither, even one that starts the agent, so it is
    not replayed because the agent updated. Case-sensitive, so a typed command
    that only resembles the marker's is not it.

    .NET reads the file's times: `Get-Item` cost 30-60 ms on every exit
    (measured, #104). `$rlBin.Source` is absolute, which .NET needs - it does
    not know PowerShell's current directory. A file gone meanwhile reads as
    1601, never newer than the session.

    Not proof that this session did the updating: another tab's update, or a
    background one, landing in the minute before a deliberate quit restarts it
    too, and the tab says so; Ctrl+C or a second quit leaves it.
    """
    return ("$rlUp=$false; if ((-not $rlRan) -or ($rlRan -ceq $rlAgent)) { "
            f"$rlBin=Get-Command {pwsh.literal(binary)} -CommandType Application "
            "-ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if ($rlBin) { try { $rlT=[IO.File]::GetLastWriteTimeUtc($rlBin.Source); "
            "$rlC=[IO.File]::GetCreationTimeUtc($rlBin.Source); "
            "if ($rlC -gt $rlT) { $rlT=$rlC }; "
            "$rlAge=([DateTime]::UtcNow-$rlT).TotalSeconds; "
            "$rlUp=($rlT -gt $rlStart.ToUniversalTime()) -and ($rlAge -ge 0) -and "
            f"($rlAge -lt {UPDATED_WITHIN_SECONDS}) -and ($rlT -ne $rlDone); "
            "if ($rlUp) { $rlDone=$rlT } } catch {} } }")


# The key, typed alone, that parks an ended tab. PowerShell's -eq ignores
# case, so `p` and `P` both do.
PARK_KEY = "P"


def ended_prompt(name: str, binary: str, cwd: str, kind: str) -> str:
    """What a tab does once its session ends with no restart asked for: it
    stays, and a bare Enter starts the session again.

    Tabs used to close themselves here, once their session had run 10s. A
    closed tab's place in its window is gone - Windows Terminal cannot put a
    tab back at an index - and quitting to restart quickly is common. `down`
    does not need the self-close: teardown closes a tab whose session it saw
    exit through the tab's own button (teardown._close_if_emptied).

    `down` is the exception: it leaves the word `stop` in the shell's marker
    before quitting the session, and the loop closes the tab when it finds it
    (restart_loop), as tabs always used to. Otherwise an Enter landing between
    the session's exit and teardown closing the tab would start it again, and
    the close would end what it had just started.

    Only an empty answer starts the session again: the command the last pass
    ran (`$rlRan`). Anything typed runs in its place, inside the loop - so
    restart markers reach it as they reach the session, and a resume command
    relaunch's helper types when no loop took its marker works. Ctrl+C leaves
    for the shell. End of input reads as $null, not "", so a shell with no
    console never loops (measured, pwsh 7 and Windows PowerShell 5.1).

    A session that ended by updating its agent (updated_test) is started
    again without asking: the update said to restart, and Enter was all the
    prompt would have been given.

    `P` (PARK_KEY) is not run: it records the tab as parked (parked.py,
    park_write) and asks again, under a prompt that says so. Parked, only a
    bare Enter takes the tab back: its record is removed, and the agent
    command it was parked with starts (`$rlAgent`, else the tab's own) - not
    a command typed earlier, which a restored tab would not have. Anything
    else typed is ignored, so keystrokes meant for another window - a
    teardown's `/exit`, or typing that lands in a window that took the focus
    - cannot start a session and take the conversation back. End of input
    leaves it parked. A tab opened parked (`$rlParked`, from launcher_command)
    starts here, without a session - and so with nothing that could have
    updated (`$rlStart` unset).

    Every answer leaves by a labeled `break`: `rlAsk` back to the run loop
    with `$rlNext` set, `rlTab` out of the tab's loop for good.
    """
    say = (f"[reloaded] {name} ended. Enter starts it again; [{PARK_KEY}] parks it so "
           "its conversation can continue elsewhere; a typed command runs in its "
           "place; Ctrl+C leaves you at the shell.")
    parked = (f"[reloaded] {name} is parked: its conversation is free to continue "
              "elsewhere, such as Codex's remote control. Enter takes it back here.")
    again = f"[reloaded] {binary} was updated; starting {name} again."
    ask = (":rlAsk while ($true) { "
           f"if ($rlParked) {{ Write-Host {pwsh.literal(parked)} -ForegroundColor Cyan }} "
           f"else {{ Write-Host {pwsh.literal(say)} -ForegroundColor DarkGray }}; "
           "$rlAns=Read-Host; "
           "if ($null -eq $rlAns) { break rlTab } "
           f"elseif ($rlParked) {{ if ($rlAns -eq '') {{ {park_remove(cwd, kind)}; "
           "if (-not $rlParked) { $rlNext=$rlAgent; break rlAsk } } } "
           f"elseif ($rlAns.Trim() -eq '{PARK_KEY}') {{ {park_write(cwd, kind)} }} "
           "else { if ($rlAns -ne '') { $rlNext=$rlAns } else { $rlNext=$rlRan }; "
           "break rlAsk } }")
    return (f"if ($rlParked -or -not $rlStart) {{ $rlUp=$false }} "
            f"else {{ {updated_test(binary)} }}; "
            f"if ($rlUp) {{ Write-Host {pwsh.literal(again)} -ForegroundColor DarkGray; "
            f"$rlNext=$rlRan }} else {{ {ask} }}")


# How long a restart marker stays good for. `restart` writes one, then has at
# most teardown.EXIT_TIMEOUT_SECONDS to get the session to end, so anything
# beyond a couple of minutes means the restart never reached its tab - the
# window would not come to the foreground, or reloaded itself died. The marker
# outlives the attempt either way, and obeying it later would relaunch a
# session the user had just deliberately exited by hand.
RESTART_MARKER_TTL_SECONDS = 120


def restart_loop(invocation: str) -> str:
    """The run loop: run the session, then take this shell's restart request,
    if there is one, and run again - so `restart <repo>` and `restart --self`
    can relaunch a session without the tab ever closing. Left by `break
    rlRun`, to the prompt (ended_prompt), when there is no request to take.

    `invocation` is whatever this tab runs - the agent kind's default, or the
    command capture read off the live process. Everything around it is a
    property of the shell rather than of the agent, so it is identical for
    every kind. It runs in the loop's own scope: an agent's new-conversation
    fallback sets `$rlStart` there.

    A tab's slot in the window is lost the moment it closes, and Windows
    Terminal ships no keybinding for moving a tab to an index - so the only way
    to keep a restarted session where it was is to not let the tab go. The
    shell that already owns the tab runs the agent again instead.

    `$rlStart` is stamped at the head of every pass, so it is the start of the
    session now running.

    `$rlNext` - a request's command, or what the prompt was given - runs in a
    scope of its own (`& ([scriptblock]::Create(...))`), so a command typed at
    the prompt cannot overwrite the loop's variables. Measured against
    `Invoke-Expression` in pwsh 7 and Windows PowerShell 5.1 (#104): `exit`,
    `exit <n>`, `$LASTEXITCODE`, `throw`, a parse error, `Set-Location` and
    `$env:` behave the same; only variables and functions it defines no
    longer outlive it. It is cleared before it runs, and the pass runs inside
    a `do { } while ($false)`: an unlabeled `break` or `continue` - typed, or
    in a profile's function shadowing the agent - ends the pass there rather
    than skipping the request below, or running `continue` again forever.

    The request is the shell's own marker (paths.shell_marker, named by its
    `$PID`), and only that: no other tab reads it, so none can take a request
    meant for this one.

    Taken by renaming it (`[IO.File]::Move`) before reading it. Python decides
    the same race by deleting it (relaunch.taken_by_loop): a rename and a
    delete of one name cannot both succeed, so exactly one side has it - a
    request is either the loop's or typed into the shell, never both. A
    marker that cannot be taken - locked, or a directory at its path - is no
    request, and the loop leaves for the prompt: a request it read but could
    not delete would be found fresh after every pass, relaunching forever.

    What it holds:
    - `stop`: `down` is ending this session for good, and the tab closes
      (`exit`), as tabs always used to - an Enter cannot start it again under
      the teardown closing it. A timed-out `restart` left armed is
      overwritten by it, so it cannot bring the session back.
    - `restart`: run the tab's own invocation again.
    - anything else: a command to run, once, in its place. `restart --self`
      writes its exact resume command there: `invocation` is how the tab was
      first launched, and replayed it brought back the directory's latest
      conversation, or an empty one, or Claude Code's picker - not the
      session that asked. It becomes `$rlAgent`, the agent command a park
      records (park_write).
    Empty or unreadable is no request: Python writes markers whole
    (paths.write_atomic), so that is a write that failed, not `restart`.

    Older than RESTART_MARKER_TTL_SECONDS, it is discarded unread: a restart
    that never reached its tab must not fire on a deliberate quit hours later.

    .NET throughout, not `Test-Path`/`Get-Item`/`Get-Content`: this runs on
    every exit, and the cmdlets cost 30-60 ms there (measured, #104). Every
    path is absolute, as .NET needs. `ReadAllText` reads BOM-less UTF-8,
    which is what Python writes, in Windows PowerShell 5.1 too.
    """
    ttl = RESTART_MARKER_TTL_SECONDS
    body = "; ".join((
        SESSION_STARTED_AT,
        "$rlRan=$rlNext; $rlNext=$null",
        "do { if ($rlRan) { & ([scriptblock]::Create($rlRan)) } "
        f"else {{ {invocation} }} }} while ($false)",
        "if (-not [IO.File]::Exists($rlOwn)) { break rlRun }",
        "$rlTake=$rlOwn + '.taken'",
        "try { [IO.File]::Delete($rlTake) } catch {}",
        "try { [IO.File]::Move($rlOwn, $rlTake) } catch { break rlRun }",
        "$rlAge=([DateTime]::UtcNow-[IO.File]::GetLastWriteTimeUtc($rlTake)).TotalSeconds",
        "try { $rlNext=[IO.File]::ReadAllText($rlTake).Trim() } catch {}",
        "try { [IO.File]::Delete($rlTake) } catch {}",
        f"if ((-not $rlNext) -or ($rlAge -ge {ttl})) {{ $rlNext=$null; break rlRun }}",
        "if ($rlNext -eq 'stop') { exit }",
        "if ($rlNext -eq 'restart') { $rlNext=$null }",
        "$rlAgent=$rlNext",
    ))
    return f":rlRun while ($true) {{ {body} }}"


def _wt_escape(s: str) -> str:
    """Escape a value being passed as one wt argument.

    wt treats `;` as a subcommand separator *inside* arguments, not just between
    them. Left raw, a multi-statement PowerShell command is torn apart: a single
    launcher became seven tabs in testing, one per statement. The documented
    escape is a backslash. This applies to directory paths too — a repo path
    containing a semicolon would split the command just as readily.
    """
    return s.replace(";", "\\;")


def launcher_command(cwd: str, delay: int, size_bytes: int,
                     agent: str = agents_mod.DEFAULT_KIND, command: str = "",
                     session_id: str = "", parked: bool = False) -> str:
    """The PowerShell command run inside one tab.

    `command` is what capture read off the live process; empty falls back to
    the kind's default. `session_id` is the conversation capture saw it in,
    which it resumes by name, unless `command` follows the directory's latest
    (agents.bringing_back). What differs between agent kinds -
    the invocation, the environment set up ahead of it
    (agents.Agent.launch_env), and the fallback where it finds nothing to
    resume (agents.nothing_to_resume) - is asked of the agent. The restart
    loop and the ended prompt are properties of the shell and apply to every
    tab.

    A conversation named and gone is not swapped for another: its resume
    fails on screen, where `--last` would open some other conversation and a
    fresh start an empty one.

    It opens with `$rlV=<LOOP_VERSION>;`, first, where discover.Shell.loop
    reads it off the shell's command line - not a substring anywhere, which a
    captured argument or a directory name could spell.

    The tab's loop (`rlTab`) alternates the run loop (restart_loop) and the
    prompt (ended_prompt). A parked tab opens at the prompt, its session not
    started, so its loop has the prompt first; Python picks the order.
    """

    kind = agents_mod.for_kind(agent)
    # The agent command alone, for a park to record (park_write).
    if command and agents_mod.follows_latest(agent, command):
        session_id = ""
    agent_command = invocation = agents_mod.launching(agent, command, session_id)
    none_found = agents_mod.nothing_to_resume(agent, cwd)
    fresh = agents_mod.fresh(agent, invocation) if none_found else ""
    if fresh:
        invocation += f"; if ({none_found}) {{ {SESSION_STARTED_AT}; {fresh} }}"
    name = tab_title(cwd)
    parts = [f"$rlV={LOOP_VERSION}"] + list(kind.launch_env)

    if size_bytes >= SIZE_WARN_BYTES:
        warn = f"[reloaded] {name} - transcript {human_size(size_bytes)}, consider /compact"
        parts.append(f"Write-Host {pwsh.literal(warn)} -ForegroundColor Yellow")
    else:
        parts.append(f"Write-Host {pwsh.literal('[reloaded] ' + name)} -ForegroundColor DarkGray")

    if delay > 0:
        parts.append(f"Start-Sleep {delay}")

    # A parked tab records itself again: the shell that parked it is gone, and
    # this one is it now.
    head, tail = map(pwsh.literal, shell_marker_parts())
    parts.append(f"$rlOwn={head} + $PID + {tail}; $rlNext=$null; "
                 f"$rlInv={pwsh.literal(agent_command)}; $rlRan=$null; $rlAgent=$null; "
                 "$rlParked=$false")
    if parked:
        parts.append(park_write(cwd, agent))
    run = restart_loop(invocation)
    prompt = ended_prompt(name, kind.binary, cwd, agent)
    first, second = (prompt, run) if parked else (run, prompt)
    parts.append(f":rlTab while ($true) {{ {first}; {second} }}")
    return "; ".join(parts)


def relaunch_script(cwd: str, size_bytes: int,
                    agent: str = agents_mod.DEFAULT_KIND, command: str = "") -> str:
    """The launcher, as a script to run inside a shell that already exists.

    `restart <repo>` and `/relaunch` use this on a session started by hand
    rather than by reloaded (relaunch.bring_back_into_shell): its plain
    interactive shell is left sitting at a prompt in a tab nothing will
    close, so the launcher is put into that shell instead and the tab comes
    out behaving like any reloaded-launched one.

    A file, and one short line typed to run it (relaunch.run_script_line),
    so what goes into the console is short and literal.

    It is the launcher as it is: leaving the tab's loop ends it, and the
    shell that ran it is back at its prompt - what a reloaded tab does too.
    """
    return launcher_command(cwd, 0, size_bytes, agent, command) + "\n"


def new_tab_args(cwd: str, command: str,
                 agent: str = agents_mod.DEFAULT_KIND) -> list[str]:
    """The `new-tab` fragment of a wt command line, with escaping applied.

    Every wt argv in the package is assembled from this, so escaping is a
    property of the boundary rather than something each call site has to
    remember. Callers never need `_wt_escape` themselves.

    The tab is NAMED here, and that is what makes it findable. Reloaded
    resolves a tab by its title, and a tab it had not named showed the running
    program instead - `claude` - which matches no repo and no recorded title.
    Measured: a freshly opened session stayed unresolvable for the full two
    minutes it was watched, so `open` handed back a tab that `down` and
    `restart` could not touch until the user had talked to it and Claude Code
    had written a transcript to take a title from.

    `--suppressApplicationTitle` is required, not belt-and-braces. With
    `--title` alone the running program overwrote it inside five seconds and it
    never came back - watched at 5, 15, 30, 60 and 90 seconds, `claude` every
    time.

    The cost is real and worth naming: a session the user renames will not show
    that name in the tab strip, because reloaded is holding the title. On the
    machine this was measured on, every recorded title was already its repo's
    directory name, so nothing changed visually - but a person who renames
    sessions loses that, and the fix is to drop this one flag.

    The title also ends in the kind's invisible mark (agents.tab_label), which
    is how capture tells a directory's Claude tab from its Codex one.
    """
    return [
        "new-tab",
        "--title", _wt_escape(agents_mod.tab_label(agent, cwd)),
        "--suppressApplicationTitle",
        "-d", _wt_escape(cwd),
        pwsh.shell_executable(), "-NoExit", "-Command", _wt_escape(command),
    ]


def open_tab(tab: Tab, size_bytes: int = 0, *, launch: bool = True) -> list[str]:
    """Open `tab` in Windows Terminal's most recently used window, its session
    started even if it was saved parked, and return the `wt` argv that does it
    - without running it when `launch` is False, for a dry run that shows what
    would be.

    The one way a single tab is opened outside a layout: `reloaded open`, and
    `restart <repo>`'s fallback when a tab closed instead of relaunching.
    `-w 0` is the MRU window, or a new one if there is none, so where the tab
    lands is best-effort - see __main__._launch_single_tab.
    """
    argv = ["wt", "-w", "0"] + new_tab_args(tab.cwd, launcher_command(
        tab.cwd, 0, size_bytes, tab.agent, tab.command, tab.session_id), tab.agent)
    if launch:
        subprocess.Popen(argv, close_fds=True)
    return argv


# The longest `wt` command to build. Windows' limit is 32,767 characters, and
# past it nothing is spawned at all; a tab's launcher is about 3,850 of them.
MAX_COMMAND_CHARS = 30_000


def wt_argvs(name: str, rect: list[int], tabs: list[Tab], delays: list[int],
             sizes: list[int]) -> tuple[list[str], list[list[str]]]:
    """The wt invocations for one window: one creating it, named `name`, with
    its first tab; and those adding the rest of its tabs to it, in order - one,
    or as many as MAX_COMMAND_CHARS makes of it, or none.

    Split because a tab only gets the window's size if it exists after the
    window has it. Windows Terminal resizes the tab in front when the window
    is resized, and a background tab not until it is first shown - by which
    time its agent has drawn for 120x30. Measured on a real logon restore: 11
    of 15 tabs still read 120x30 in windows holding 133x71, and every one of
    them was jumbled when switched to, until the window was resized by hand.

    `--pos` gets the window born in the right place so it does not visibly jump.
    Size is deliberately not passed: wt's `--size` is in character cells, not
    pixels, so an exact rect is applied afterwards via SetWindowPlacement -
    between the two invocations.
    """
    def tab_args(i: int) -> list[str]:
        tab = tabs[i]
        return new_tab_args(tab.cwd, launcher_command(
            tab.cwd, delays[i], sizes[i], tab.agent, tab.command, tab.session_id,
            tab.parked), tab.agent)

    x, y = rect[0], rect[1]
    # `--pos=x,y` rather than `--pos x,y`: a monitor left of the primary yields
    # a negative x, and a bare "-1920,..." argument is parsed as an option, not
    # a value, for the two-token form.
    window = ["wt", "-w", name, f"--pos={x},{y}"] + tab_args(0)
    rest: list[list[str]] = []
    for i in range(1, len(tabs)):
        added = tab_args(i)
        longer = rest[-1] + [";"] + added if rest else []  # `;` must stay unescaped
        if longer and len(subprocess.list2cmdline(longer)) <= MAX_COMMAND_CHARS:
            rest[-1] = longer
        else:
            rest.append(["wt", "-w", name] + added)
    return window, rest


@dataclass
class PlanEntry:
    """One window's worth of work: what to launch, what to skip, and why.

    A dataclass rather than a dict — the plan is threaded through three
    modules and this file's own tests; a typo in a string key would surface
    as a runtime KeyError instead of a static/IDE-catchable error, which is
    exactly the class of mistake that made the last two refactors require
    careful manual find-and-fix across every call site.
    """

    id: str
    state: str
    rect: list[int]
    tabs: list[Tab]
    skipped: list[Tab]
    missing: list[Tab]
    delays: list[int]
    argv: list[str]
    # The rest of the window's tabs, added once `argv`'s window is sized. See
    # wt_argvs.
    rest_argvs: list[list[str]] = field(default_factory=list)


@dataclass
class LaunchResult:
    window_id: str
    hwnd: int | None
    placed: bool
    # Seconds into `execute` at which this window's `wt` was spawned, or None
    # if it never was. A tab's staggered delay is a sleep inside a shell that
    # does not exist until then, so this is the origin its turn is measured
    # from - `execute`'s own start can be a minute earlier.
    spawned_at: float | None = None
    # Why the placement failed, "" when it did not. Carried so the warning can
    # say which of three different failures this was; see win32.Placed.
    why: str = ""
    # The same pair for the call that added the window's other tabs (see
    # wt_argvs), the last of them if there were several: when it was spawned,
    # and why it could not be, "" if it was.
    rest_spawned_at: float | None = None
    rest_error: str = ""


def _claimed(tabs: list[Tab], running: int, held: list[str]) -> list[Tab]:
    """Which of `tabs`, saved for one directory and kind, its `running`
    sessions are: each whose conversation a session holds (`held`), then the
    first of the rest.

    By order alone, two saved conversations with only the second running read
    as the first: `up` skipped the one that was gone, and opened a second
    session on the one that was not."""
    held, named, rest = list(held), [], []
    for tab in tabs:
        if tab.conversation in held:
            held.remove(tab.conversation)
            named.append(tab)
        else:
            rest.append(tab)
    return (named + rest)[:running]


def tab_states(lo: Layout, census: discover.Census,
               captured: dict | None = None) -> list[list[tuple[str, Tab]]]:
    """What `up` does with each saved tab, by window and in order: a state,
    and the tab as it would be launched. The one answer `up` acts on and
    `status` reports.

    - "running": its session is live, so it is skipped - which makes deploy
      idempotent and therefore safe to re-run after a partial failure.
    - "launch".
    - "missing": its directory is gone. readiness.wait_for_ready deliberately
      never blocks on this - a deleted repo's directory would never come back -
      so this is where a stale pinned tab is dropped.
    - "parked": parked, and open already: skipped like a running session.
    - "reopen": parked, and closed: opened waiting, with the command its
      record says it takes back.

    A session answers one tab of its directory and kind: a Codex tab is not
    running because the directory's Claude one is, and two saved Claude tabs
    are not both answered by one live session. Which one it is, see _claimed.

    `captured` (capture.build_layout) says it for a layout just captured, by
    pid: such a tab is running while its own session is, no other tab is
    answered by it, and it is no parked tab.
    """
    held = parked_mod.by_key(parked_mod.load_all())
    table = win32.process_table() if held else {}
    own = {id(tab): pid for pid, tab in (captured or {}).items()}
    owner = parked_mod.owners(lo, held, besides=own)
    live = {i for i, pid in own.items() if census.holds(pid)}
    others = census.without(own.values())
    saved: dict = {}
    for tab in lo.tabs():
        if owner.get(session_key(tab)) is not tab and id(tab) not in own:
            saved.setdefault(session_key(tab), []).append(tab)
    counts, running = others.running(), census.running()
    tabs = Counter(session_key(tab) for tab in lo.tabs())
    for key, alike in saved.items():
        # Asked of the processes only where it decides anything.
        open_now = others.conversations(key) if 0 < counts[key] < len(alike) else []
        live.update(id(tab) for tab in _claimed(alike, counts[key], open_now))

    def state(tab: Tab) -> tuple[str, Tab]:
        # Parked: what decides is its record, not the layout's flag, which is
        # only as fresh as the last capture.
        key = session_key(tab)
        record = held[key] if owner.get(key) is tab else None
        if record is not None and parked_mod.is_open(record, table):
            return "parked", tab
        if id(tab) in live:
            return "running", tab
        if not os.path.isdir(tab.cwd):
            return "missing", tab
        if record is None:
            # Asked again here: another session may have started there since
            # the capture, and `unpark` leaves two saved tabs, one following
            # the latest.
            return "launch", replace(tab, parked=False, command=agents_mod.bringing_back(
                tab.agent, tab.command, tab.session_id,
                alone=key not in held and not running[key] and tabs[key] == 1))
        return "reopen", replace(
            tab, parked=True, command=record.command or tab.command,
            session_id="" if record.command else tab.session_id)

    return [[state(tab) for tab in window.tabs] for window in lo.windows]


def brought_back(lo: Layout, census: discover.Census, captured: dict) -> set[int]:
    """The pids of the `captured` sessions that deploying `lo` starts again once
    they have all ended: those whose own tab it launches, in a conversation.
    Not one whose directory is gone, or a Codex whose command resumes nothing
    and whose conversation is not known."""
    states = tab_states(lo, census.without(captured), captured)
    launched = {id(tab) for window, there in zip(lo.windows, states)
                for tab, (state, _t) in zip(window.tabs, there) if state == "launch"}
    return {pid for pid, tab in captured.items() if id(tab) in launched
            and agents_mod.resumes(tab.agent, agents_mod.launching(
                tab.agent, tab.command, tab.session_id))}


def plan_deploy(
    lo: Layout,
    census: discover.Census,
    monitors: list[Monitor],
    sizes: dict[str, int],
    captured: dict | None = None,
) -> list[PlanEntry]:
    """Compute exactly what would be launched (tab_states), without launching
    it."""
    plan: list[PlanEntry] = []
    index = 0
    states = tab_states(lo, census, captured)
    for position, (window, tabs) in enumerate(zip(lo.windows, states)):
        to_launch = [tab for state, tab in tabs if state in ("launch", "reopen")]
        if not to_launch:
            continue

        delays = []
        tab_sizes = []
        for tab in to_launch:
            # A parked tab starts nothing, so it takes no turn in the stagger.
            delays.append(0 if tab.parked else index * STAGGER_SECONDS)
            tab_sizes.append(int(sizes.get(norm(tab.cwd), 0)))
            index += 0 if tab.parked else 1

        rect = clamp_rect(
            window.rect, window.dpi, window.monitor, monitors, window.inset
        )
        # Unique per launch: a name wt already knows adds tabs to that window.
        name = f"reloaded-{window_id(position)}-{uuid.uuid4().hex[:8]}"
        argv, rest_argvs = wt_argvs(name, rect, to_launch, delays, tab_sizes)
        plan.append(
            PlanEntry(
                id=window_id(position),
                state=window.state,
                rect=rect,
                tabs=to_launch,
                skipped=[tab for state, tab in tabs if state in ("running", "parked")],
                missing=[tab for state, tab in tabs if state == "missing"],
                delays=delays,
                argv=argv,
                rest_argvs=rest_argvs,
            )
        )
    return plan


def _pick_window(candidates: set[int], title: str) -> int | None:
    """Which candidate HWND was just launched, with one tab titled `title`.

    With one candidate there is nothing to decide. With more - another WT
    window opened by the user, or restored by WT itself, during the same poll
    window - the first showing that title, and the lowest HWND where none
    does. One whose titles cannot be read (it closed mid check, or UIA is
    transiently unavailable) does not show it.
    """
    def shows_it(hwnd: int) -> bool:
        try:
            return title in tabs_mod.tab_titles(hwnd)
        except Exception:
            return False

    ordered = sorted(candidates)
    if len(ordered) <= 1:
        return ordered[0] if ordered else None
    return next(filter(shows_it, ordered), ordered[0])


def launch_window(argv: list[str], tab: Tab, timeout: float = 20.0) -> int | None:
    """Spawn one wt window and return its HWND.

    Takes just the two things it needs (the command and the tab it launches,
    for disambiguation) rather than a whole PlanEntry — the narrower
    signature is what makes it obvious this function has no business reading
    an entry's rect or state.

    Windows Terminal hosts every window in a single process, so a PID cannot
    identify the new window. Diffing the top-level window list before and
    after is the primary signal; see _pick_window for how ties are broken.
    """
    before = set(win32.list_wt_windows())
    try:
        subprocess.Popen(argv, close_fds=True)
    except OSError:
        # wt.exe missing or unlaunchable despite readiness having passed
        # earlier. Report as unidentified rather than aborting callers still
        # mid-loop over the rest of the plan.
        return None

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.25)
        new = set(win32.list_wt_windows()) - before
        if not new:
            continue
        if len(new) > 1:
            time.sleep(0.5)  # let tabs render before reading titles to disambiguate
            new = set(win32.list_wt_windows()) - before  # a sibling may have closed meanwhile
        return _pick_window(new, agents_mod.tab_label(tab.agent, tab.cwd))
    return None


# How long after its staggered turn a session should have appeared as a
# process. Below this it has not failed to start; it has not been asked.
SESSION_START_ALLOWANCE = 10

# How long after its last staggered launch a restore is still starting.
RESTORE_GRACE_SECONDS = 30


def restore_window(plan: list[PlanEntry]) -> float:
    """Seconds from now until this plan's last session should have started.

    The stagger is a `Start-Sleep` inside each launched shell, not something
    `execute` waits out, so a thirteen-session restore is still starting its
    last session forty-eight seconds after `execute` returned.
    """
    last = max((d for entry in plan for d in entry.delays), default=0)
    return last + RESTORE_GRACE_SECONDS


def mark_restoring(plan: list[PlanEntry]) -> None:
    """Say that sessions are coming up, so a capture does not read the gap.

    A reconcile firing inside this window sees tabs whose agents have not
    started, finds them absent from `live`, and cannot tell that from the user
    having closed them - so it writes a layout with them missing. Measured on a
    real logon: a capture 43 seconds into a 48-second stagger took four
    repositories out of the saved layout.

    Expiry rather than a clearing call, for the same reason the restart marker
    uses one: `execute` returns long before the sessions it started have
    finished starting, so there is no moment at which this process could
    honestly remove it.
    """
    hold_captures(restore_window(plan))


def hold_captures(window: float) -> None:
    """Have captures skip for `window` seconds from now (restoring_for)."""
    # Never shorten a restore already in flight. The marker is one file for the
    # machine, so a three-session restore of one layout would otherwise replace
    # a thirteen-session restore's deadline with its own - and the reconcile
    # would then capture the longer one's half-finished desktop.
    #
    # Read-then-write, not a lock: `save`'s docstring is right that a lock here
    # needs a stale-lock story on a machine that crashes. The race this leaves
    # is two marks landing together and the shorter winning, which is the
    # behaviour of every mark before this one.
    if restoring_for() > window:
        return
    try:
        restore_marker().write_text(f"{window:.0f}", encoding="utf-8")
    except OSError:
        # Best effort. Failing a restore because a hint could not be written
        # would trade a recoverable layout for an unrecoverable desktop.
        pass


def restoring_for() -> float:
    """Seconds left of a restore still starting, or 0 when none is.

    Anything unreadable reads as "no restore": a capture that could never save
    again because of a corrupt marker is a worse failure than the one this
    prevents.
    """
    marker = restore_marker()
    try:
        window = float(marker.read_text(encoding="utf-8").strip())
        left = window - (time.time() - marker.stat().st_mtime)
    except (OSError, ValueError):
        return 0.0
    # Clamped to the window that was written. An mtime ahead of the clock -
    # a logon is exactly when w32time resyncs, when a VM resumes, and when a
    # dual-boot machine corrects an RTC written as local time - would
    # otherwise make `left` arbitrarily large and stop every capture for
    # hours, through a reconcile with no console to say so.
    return min(left, window) if left > 0 else 0.0


# How long to wait for a window to show the tabs one command gave it before
# sending the next. Measured: 11 tabs took 3.5 s.
TABS_SHOWN_SECONDS = 10.0


def _await_tabs(hwnd: int | None, count: int) -> None:
    """Wait until window `hwnd` shows `count` tabs. Two commands under way at
    once mix their tabs: measured 10 times of 10, the second sent as soon as
    the first's `wt` had exited or before. A window that cannot be read, or
    was never found, gets the whole wait: its tabs may come out of order, but
    they come."""
    deadline = time.monotonic() + TABS_SHOWN_SECONDS
    while time.monotonic() < deadline:
        try:
            if hwnd is not None and len(tabs_mod.list_tab_items(hwnd)) >= count:
                return
        except Exception:
            pass
        time.sleep(0.25)


def execute(plan: list[PlanEntry]) -> list[LaunchResult]:
    """Launch every window in the plan and apply its exact geometry."""
    mark_restoring(plan)
    started_at = time.monotonic()
    results: list[LaunchResult] = []
    # (result, target rect, target state) for every window placed below, so
    # the settle-and-verify pass after the loop knows what each one should
    # look like without re-deriving it from the plan.
    to_verify: list[tuple[LaunchResult, list[int], str]] = []

    for entry in plan:
        # Before the call, not after. `launch_window` runs Popen and then polls
        # for the window for up to twenty seconds, so timing from its return
        # pushes a delay-zero tab's turn twenty seconds into the future - and a
        # session stuck at a trust prompt is then reported as "still starting"
        # rather than failed, with nothing checking again later.
        spawned_at = time.monotonic() - started_at
        # Identified by its first tab alone: the others are not in it yet, and
        # looking for them could pick another window that shows their names.
        hwnd = launch_window(entry.argv, entry.tabs[0])
        # Refreshed per spawn, not once at the top. `launch_window` polls for
        # up to twenty seconds before giving up on an HWND, so four slow
        # windows outlast a deadline computed from in-shell delays alone - and
        # a reconcile arriving in that gap overwrites the layout mid-restore,
        # which is the failure this marker exists to prevent.
        mark_restoring(plan)
        placed = win32.Placed(False, "")
        if hwnd is not None:
            # wt --pos got it close; this makes the rect exact and restores
            # maximized state, which --size (character cells) cannot express.
            placed = win32.set_geometry(hwnd, entry.rect, entry.state)
        result = LaunchResult(window_id=entry.id, hwnd=hwnd,
                              placed=placed.ok, why=placed.why,
                              spawned_at=None if hwnd is None else spawned_at)
        results.append(result)
        if placed.ok:
            to_verify.append((result, entry.rect, entry.state))

    if to_verify:
        # One shared wait for Windows Terminal's own startup layout to
        # settle, not one per window - every placement above already
        # happened; this only decides whether any of them need correcting.
        time.sleep(GEOMETRY_SETTLE_SECONDS)
        for result, rect, state in to_verify:
            verified = win32.verify_and_fix_geometry(result.hwnd, rect, state)
            result.placed, result.why = verified.ok, verified.why

    # Only now, with every window at its final size, do the rest of the tabs
    # go in - see wt_argvs. By name, so a window that could not be found or
    # placed still gets its sessions; they just start at whatever size it has.
    for entry, result in zip(plan, results):
        opened = 1
        for n, argv in enumerate(entry.rest_argvs):
            if n:
                _await_tabs(result.hwnd, opened)
                mark_restoring(plan)
            opened += 1 + argv.count(";")
            result.rest_spawned_at = time.monotonic() - started_at
            try:
                subprocess.Popen(argv, close_fds=True)
            except OSError as exc:
                result.rest_spawned_at = None
                result.rest_error = str(exc) or type(exc).__name__
                break
    mark_restoring(plan)

    return results
