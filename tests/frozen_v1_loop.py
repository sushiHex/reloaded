"""The tab loop as master generated it until the version stamp (`$rlV`), frozen.

Tabs running this loop stay open across the change to v2: they are replaced
only by the next `up`, logon restore or `restart`. Until then Python has to
keep driving them - a restart through the shell's own marker, `down`'s stop
through the `.stop` file - so the tests run requests against this text, not
against today's generator. Copied from deploy.py at 7d58443 with the
docstrings dropped; do not edit it to follow deploy.py.
"""
from __future__ import annotations

import re

from reloaded import agents as agents_mod
from reloaded import pwsh
from reloaded.paths import (_digest, parked_record, restart_marker_dir,
                            shell_file_parts, tab_title)
from reloaded.transcript import SIZE_WARN_BYTES, human_size

CLAUDE_STARTED_AT = "$rlStart=Get-Date"
UPDATED_WITHIN_SECONDS = 60
PARK_KEY = "P"
RESTART_MARKER_TTL_SECONDS = 120


def _directory_marker(cwd: str):
    return restart_marker_dir() / f"{_digest(cwd)}.marker"


def _names_agent(binary: str) -> str:
    return pwsh.escape(f"^\\s*{re.escape(binary)}(\\.exe)?(\\s|$)")


def park_write(cwd: str, kind: str) -> str:
    path = pwsh.escape(str(parked_record(cwd, kind)))
    return ("try { $rlCmd=$rlInv; if ($rlAgent) { $rlCmd=$rlAgent }; "
            f"$rlRec=[ordered]@{{cwd='{pwsh.escape(cwd)}'; agent='{pwsh.escape(kind)}'; "
            "command=$rlCmd; shell_pid=$PID; "
            "shell_created=[DateTimeOffset]::new((Get-Process -Id $PID).StartTime)"
            ".ToUnixTimeMilliseconds()}; "
            f"[IO.File]::WriteAllText('{path}.tmp', ($rlRec | ConvertTo-Json -Compress)); "
            f"Move-Item -LiteralPath '{path}.tmp' -Destination '{path}' -Force -ErrorAction Stop; "
            "$rlParked=$true } catch { "
            "Write-Host \"[reloaded] could not park this tab: $_\" -ForegroundColor Red }")


def park_remove(cwd: str, kind: str) -> str:
    path = pwsh.escape(str(parked_record(cwd, kind)))
    return (f"Remove-Item -LiteralPath '{path}' -Force -ErrorAction SilentlyContinue; "
            f"if (Test-Path -LiteralPath '{path}') {{ "
            "Write-Host '[reloaded] could not unpark this tab: its record would not delete.' "
            "-ForegroundColor Red } else { $rlParked=$false }")


def updated_test(binary: str) -> str:
    return (f"$rlUp=$false; if ((-not $rlRan) -or ($rlRan -match '{_names_agent(binary)}')) {{ "
            f"$rlBin=Get-Command '{pwsh.escape(binary)}' -CommandType Application "
            "-ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if ($rlBin) { $rlI=Get-Item -LiteralPath $rlBin.Source -ErrorAction SilentlyContinue; "
            "if ($rlI) { $rlT=$rlI.LastWriteTimeUtc; "
            "if ($rlI.CreationTimeUtc -gt $rlT) { $rlT=$rlI.CreationTimeUtc }; "
            "$rlAge=([DateTime]::UtcNow-$rlT).TotalSeconds; "
            "$rlUp=($rlT -gt $rlStart.ToUniversalTime()) -and ($rlAge -ge 0) -and "
            f"($rlAge -lt {UPDATED_WITHIN_SECONDS}) -and ($rlT -ne $rlDone); "
            "if ($rlUp) { $rlDone=$rlT } } } }")


def ended_prompt(name: str, binary: str, cwd: str, kind: str) -> str:
    say = (f"[reloaded] {name} ended. Enter starts it again; [{PARK_KEY}] parks it so "
           "its conversation can continue elsewhere; a typed command runs in its "
           "place; Ctrl+C leaves you at the shell.")
    parked = (f"[reloaded] {name} is parked: its conversation is free to continue "
              "elsewhere, such as Codex's remote control. Enter takes it back here.")
    again = f"[reloaded] {binary} was updated; starting {name} again."
    ask = ("$rlGo=$false; $rlQuit=$false; while (-not $rlGo) { "
           f"if ($rlParked) {{ Write-Host '{pwsh.escape(parked)}' -ForegroundColor Cyan }} "
           f"else {{ Write-Host '{pwsh.escape(say)}' -ForegroundColor DarkGray }}; "
           "$rlAns=Read-Host; "
           "if ($null -eq $rlAns) { $rlQuit=$true; $rlGo=$true } "
           f"elseif ($rlParked) {{ if ($rlAns -eq '') {{ {park_remove(cwd, kind)}; "
           "if (-not $rlParked) { $rlNext=$rlAgent; $rlGo=$true } } } "
           f"elseif ($rlAns.Trim() -eq '{PARK_KEY}') {{ {park_write(cwd, kind)} }} "
           "else { if ($rlAns -ne '') { $rlNext=$rlAns } else { $rlNext=$rlRan }; "
           "$rlGo=$true } }; "
           "if ($rlQuit) { break }")
    return (f"if ($rlParked) {{ $rlUp=$false }} else {{ {updated_test(binary)} }}; "
            f"if ($rlUp) {{ Write-Host '{pwsh.escape(again)}' -ForegroundColor DarkGray; "
            f"$rlNext=$rlRan }} else {{ {ask} }}; "
            "$rlStart=Get-Date")


def _pid_named(suffix: str) -> str:
    head, tail = shell_file_parts(suffix)
    return f"{pwsh.literal(head)} + $PID + {pwsh.literal(tail)}"


def restart_loop(cwd: str, invocation: str) -> tuple[str, str]:
    m = pwsh.escape(str(_directory_marker(cwd)))
    body = "; ".join((
        f"$rlRan=$rlNext; if ($rlNext) {{ Invoke-Expression $rlNext }} else {{ {invocation} }}",
        f"$rlStop={_pid_named('stop')}",
        "if (Test-Path -LiteralPath $rlStop) { "
        "$rlAge=((Get-Date)-(Get-Item -LiteralPath $rlStop).LastWriteTime).TotalSeconds; "
        "Remove-Item -LiteralPath $rlStop -Force -ErrorAction SilentlyContinue; "
        f"if ($rlAge -lt {RESTART_MARKER_TTL_SECONDS}) {{ exit }} }}",
        f"$rlM=$null; if (Test-Path -LiteralPath $rlOwn) {{ $rlM=$rlOwn }} "
        f"elseif (Test-Path -LiteralPath '{m}') {{ $rlM='{m}' }}",
        "if (-not $rlM) { break }",
        "$rlAge=((Get-Date)-(Get-Item -LiteralPath $rlM).LastWriteTime).TotalSeconds",
        "$rlNext=(Get-Content -Raw -Encoding UTF8 -LiteralPath $rlM -ErrorAction SilentlyContinue)",
        "if ($rlNext) { $rlNext=$rlNext.Trim() }",
        "if ($rlNext -eq 'restart') { $rlNext=$null }",
        "Remove-Item -LiteralPath $rlM -Force -ErrorAction SilentlyContinue",
        "if (Test-Path -LiteralPath $rlM) { break }",
        f"if ($rlAge -gt {RESTART_MARKER_TTL_SECONDS}) {{ break }}",
        "$rlAgent=$rlNext",
        "$rlStart=Get-Date",
    ))
    return (f"$rlNext=$null; $rlOwn={_pid_named('marker')}; ",
            f"while ($true) {{ {body} }}")


def launcher_command(cwd: str, delay: int, size_bytes: int,
                     agent: str = agents_mod.DEFAULT_KIND, command: str = "",
                     session_id: str = "", parked: bool = False) -> str:
    kind = agents_mod.for_kind(agent)
    invocation = agents_mod.resuming(agent, command) or kind.launch
    invocation = agents_mod.own_server(
        agent, agents_mod.resuming_exactly(agent, invocation, session_id))
    agent_command = invocation
    none_found = agents_mod.nothing_to_resume(agent, cwd)
    fresh = agents_mod.fresh(agent, invocation) if none_found else ""
    if fresh:
        invocation += f"; if ({none_found}) {{ $rlStart=Get-Date; {fresh} }}"
    name = tab_title(cwd)
    parts = list(kind.launch_env)
    if size_bytes >= SIZE_WARN_BYTES:
        warn = f"[reloaded] {name} - transcript {human_size(size_bytes)}, consider /compact"
        parts.append(f"Write-Host '{pwsh.escape(warn)}' -ForegroundColor Yellow")
    else:
        parts.append(f"Write-Host '{pwsh.escape('[reloaded] ' + name)}' -ForegroundColor DarkGray")
    if delay > 0:
        parts.append(f"Start-Sleep {delay}")
    parts.append(CLAUDE_STARTED_AT)
    setup, loop = restart_loop(cwd, invocation)
    setup += (f"$rlInv='{pwsh.escape(agent_command)}'; $rlRan=$null; $rlAgent=$null; "
              f"$rlParked=$false; $rlSkip=${str(parked).lower()}; ")
    if parked:
        setup += f"{park_write(cwd, agent)}; "
    prompt = ended_prompt(name, kind.binary, cwd, agent)
    parts.append(f"{setup}while ($true) {{ if ($rlSkip) {{ $rlSkip=$false }} "
                 f"else {{ {loop} }}; {prompt} }}")
    return "; ".join(parts)
