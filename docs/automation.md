# Automation

[Back to the README](../README.md)

## Enable restoration at sign-in

First capture the arrangement you want and verify its launch commands with
`reloaded up --dry-run`. Test interactive restoration before enabling logon
runs, and resolve any agent sign-in or directory-trust prompts in its tab.

The automation runs through `pyw.exe -3`, independently of your pipx or virtual
environment, so its Python needs `psutil` and `uiautomation` of its own.
Before it writes anything, `install-tasks` runs `pyw.exe -3` from its own
environment, the way both entries will, and imports Reloaded and both
dependencies. If that fails it installs nothing and
names the interpreter and the error. When a dependency is missing, it also
prints the `pip install` command for that interpreter:

```powershell
reloaded install-tasks
```

Global options given to `install-tasks` are the ones the scheduled entries will
run with, so put both of them there if you use them:

```powershell
reloaded --layout work --repos-root "D:\repos" install-tasks
```

Installing again replaces the entries with those settings; this is one
automation setup per user, not a separate task pair for every layout.

A failed install puts back what was there before: the previous Startup entry
(or none) and the previous scheduled task definition (or none), so the two
never disagree about layout or root. If either cannot be put back, or whether
the task changed cannot be told, the output says so. This covers failures the
install sees. It is not a transaction: the new Startup entry is in place while
the task registers, an install that is killed partway does not roll back, and
two installs run at once can undo each other.

| Entry | Behavior |
| --- | --- |
| Startup folder's `reloaded-up.vbs` | Runs `up --unattended` at sign-in. |
| Scheduled task `Reloaded-Reconcile` | Runs `capture` every five minutes to refresh the saved arrangement. |

No elevation is normally required. Keep the installed package or editable
checkout where it was registered: both entries embed that location. Re-run
`install-tasks` after moving or reinstalling it.

Registration persists both `--layout` and `--repos-root` into the two generated
commands, and prints what it baked in. The root is what the reconcile resolves
tab titles against; the logon launcher deploys from the absolute paths already
in the layout and does not consult it, so carrying it there is consistency
rather than a fix.

**Both commands are fixed at install time, and a later `install-tasks` replaces
any option you leave out with its default.** Re-running after moving the
checkout therefore needs the same globals you installed with, or a custom root
silently reverts to `~/repos`. The line it prints is the check:

```
Registering with --layout work --repos-root D:\repos
```

An installation made before registration carried the root still runs against
`~/repos` until re-registered. Absolute paths already saved in a layout are
used when restoring its tabs either way.

A repository root containing a `%NAME%` pair is expanded by Windows Script Host
before the logon launcher starts, so avoid one — the reconcile task is
unaffected.

## What unattended mode does

At sign-in, `up --unattended` waits up to 120 seconds for Windows Terminal,
required agent executables, and saved monitors. A Codex-only layout does not
wait for Claude Code. Missing directories are reported and skipped rather than
holding up every launch.

Before opening any tab, it runs `codex update` once, in the PowerShell its tabs
use, if the layout has a Codex tab that is not parked and no Codex session is
running. The restore waits up to 120 seconds for it and logs whether it
succeeded; a slower update finishes in the background, reporting only to
`~/.reloaded/update-codex.log`.
Either way the tabs open, on whichever version is installed by then. Claude Code
updates itself.

Codex also has a startup menu of its own, "Update available", which holds every
restored Codex tab until you answer it. Reloaded does not change Codex's
settings; to turn the menu off, put this above the first `[section]` of
`~/.codex/config.toml`:

```toml
check_for_update_on_startup = false
```

Codex then updates only at sign-in, or when you run `codex update`.

When readiness times out, Reloaded logs the reason and still attempts deployment
using the available monitors. It checks the Terminal version and logs placement
warnings. An opened window is not proof that an agent started; inspect the log
and the tab for startup errors or prompts.

The logon entry uses `wscript.exe` and `pyw.exe` to avoid opening a helper console.
The reconcile task has a four-minute execution limit, ignores overlapping runs,
and is allowed on battery power. It runs at normal priority, because at Task
Scheduler's lower default a capture on a busy machine is too slow to save; run
`install-tasks` again for a task registered before that. It only captures: it
does not reopen sessions that you close during the day.

`capture` keeps an existing layout when it finds no sessions. Consequently,
closing everything does not necessarily clear what the next sign-in will restore.
Pinned entries also survive captures while absent. Use the editor to change the
saved arrangement or disable automation when you want restoration to stop.

## Disable automation

```powershell
reloaded uninstall-tasks
```

This removes the Startup entry and reconcile task. It leaves saved layouts and
live sessions in place. `reloaded down` exits sessions but does not uninstall
automation, so a later sign-in can restore the saved layout again.

## State and logs

| Path | Contents |
| --- | --- |
| `~/.reloaded/layouts/<name>.json` | Saved windows, tabs, geometry, and launch commands. |
| `~/.reloaded/reloaded.log` | Unattended deployment output, readiness results, crash reports, and every change a capture made to the layout. |
| `~/.reloaded/update-codex.log` | What the last `codex update` before a restore printed. |
| `~/.reloaded/refusals/` | Which capture refusal the log last reported, one file per layout, so a repeating one is not written every run. |
| `~/.reloaded/restart/` | Short-lived restart markers. |
| `~/.reloaded/relaunch/` | Launcher scripts used to upgrade hand-started tabs. |
| `~/.reloaded/attempts/` | One record per `restart --self`, read by the next one in that directory. |

In Windows, `~` denotes your user profile directory. To inspect the log in
PowerShell:

```powershell
Get-Content -LiteralPath "$env:USERPROFILE\.reloaded\reloaded.log" -Tail 80
```

Every write of a layout — periodic capture, `restart`, and the editor's `s` —
records what it changed: tabs gained or lost, each as its agent kind and full
path, and tabs that now launch with a different command. Each line names the
layout and, in brackets, what wrote it. Captures also record any refusal to
overwrite. It is recorded whether or not the run was attended, and nothing is
written when no tab changed, so the log stays short enough to skim: a capture
every five minutes that said "same as last time" would bury the one line that
matters.

Refusals follow the same rule. A capture that cannot read any tab while
sessions are running, or cannot reach Windows Terminal's tabs at all, is
recorded as a refusal too. The first refusal is recorded; the same refusal
again is recorded only every six hours, as `still refusing, since <time> (<n>
times)`; and the next save of that layout records how many refusals preceded it
and since when. A different refusal is recorded at once. What has already been
said is kept per layout in `~/.reloaded/refusals/`.

Past 1 MB the log is moved to `reloaded.log.1`, replacing any previous one, and
a new log is started.

```
2026-09-18 01:01:54  [reloaded] layout default gained 1 (claude c:\users\kfaim\repos\kakeibo) [capture]
2026-09-18 04:36:22  [reloaded] layout default lost 2 (claude c:\users\kfaim\repos\meta, codex c:\users\kfaim\repos\retro) [capture]
2026-09-18 09:12:40  [reloaded] layout default changed the command of 1 (claude c:\users\kfaim\repos\app: `claude --continue` -> (default)) [capture]
```

Geometry and window grouping change on almost every capture and are not
recorded. Repositories you close on purpose are recorded as losses, because
nothing distinguishes them from the ones that went missing — which is the
point of writing them down.

## Troubleshooting

| Symptom | Next step |
| --- | --- |
| `reloaded` is not found | Run `py -m pipx ensurepath`, then open a new terminal, or use your environment's executable by absolute path. |
| `capture`/`edit` reports missing UI Automation | Install `uiautomation` into the interpreter running Reloaded; the scheduled interpreter may differ from the interactive one. |
| Zero sessions or unmatched tabs | Confirm a terminal agent is running and `psutil` is installed. Check titles and repository-root matching. Desktop and nested agents are excluded intentionally. |
| Capture says a window's `TabListView` was not found | That Terminal window cannot be read, as an Administrator one cannot. Where no agent runs in its tabs it is left out and the rest is saved. Where one does, or that cannot be told, nothing is saved until the window can be read or is closed. |
| Capture refuses to replace a layout | Previously saved sessions are still running but did not match captured tabs. Let windows settle and retry; use `--force` only to accept that omission. |
| Logon restores nothing | Inspect `reloaded.log`, confirm the saved layout exists, check the registered package path, and re-run `install-tasks`, which checks the scheduled interpreter. |
| A tab opens without an agent | Read the tab's startup error or trust prompt. Verify the captured executable is on PATH and the repository exists. |
| Restored Codex tabs wait at "Update available" | Set `check_for_update_on_startup = false` in `~/.codex/config.toml`; see [What unattended mode does](#what-unattended-mode-does). |
| `down` or `restart` times out | Read the per-session result. Active prompts can consume quit keys; finish the work and retry the intended target. A waiting restart marker may still be active. |
| Geometry is wrong | Check `reloaded status` for changed monitors and the Terminal version. Placement can fall back when a window cannot be identified. |
