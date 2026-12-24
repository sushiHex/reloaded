# reloaded

[![CI](https://github.com/sushiHex/reloaded/actions/workflows/ci.yml/badge.svg)](https://github.com/sushiHex/reloaded/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Bring your [Claude Code](https://claude.com/claude-code) and
[Codex CLI](https://github.com/openai/codex) sessions back to their Windows
Terminal layout: repositories, window positions, sizes, and tab order.
Capture an arrangement once, restore missing sessions later, or restart a
session in its existing tab with its conversation intact. A session that ends
leaves its tab open, one Enter from starting again.

Reloaded is a **Windows command-line tool**. It manages terminal sessions;
Codex desktop sessions and agents running inside another agent are excluded.

## Get started

Use **Windows**, **Python 3.9+**, **Git**, and **Windows Terminal**. The `claude`
and/or `codex` commands for your sessions must be on PATH. PowerShell 7 (`pwsh`)
is preferred; Windows PowerShell 5.1 is used when it is unavailable.
`reloaded status` checks readiness and warns about unverified older Terminal
versions; the project's placement checks used Terminal 1.24.11911.0.

Install [pipx](https://pipx.pypa.io/latest/how-to/install-pipx.html) if needed
(current pipx requires Python 3.10+):

```powershell
py -m pip install --user pipx
py -m pipx ensurepath
```

Open a new PowerShell terminal, then clone and install:

```powershell
git clone https://github.com/sushiHex/reloaded.git
cd reloaded
pipx install -e .
```

Keep the checkout in place: this editable installation runs its source directly.
If you prefer a virtual environment, see [source installation](docs/usage.md#source-installation).

### Save your first layout

Open your agent sessions in Windows Terminal and arrange the windows and tabs
as you want them restored. Then run:

```powershell
reloaded capture
reloaded status
reloaded up --dry-run
```

`capture` saves the arrangement to `~/.reloaded/layouts/default.json`.
`status` shows what is running and what would launch. The preview prints launch
commands without opening tabs; if everything is already running, there is
nothing to launch.

Later, restore missing sessions with:

```powershell
reloaded up
```

`up` skips repositories already running and opens missing sessions in new
windows. It does not rearrange existing windows. Use `reloaded edit` to change
the saved layout, then preview the next deployment.

**Check how your sessions resume.** Capture preserves the running command's
arguments. A plain `claude` or `codex` invocation may reopen a fresh conversation.
When no command was recorded, the bundled defaults bypass agent approval
prompts and, for Codex, the sandbox. Review [launch commands and resumption](docs/usage.md#launch-commands-and-resumption)
before using those defaults.

**Codex tabs get a server of their own.** By default Codex runs sessions on a
shared background server, where a tab is not where its session runs: Reloaded
cannot restart it in place, and quitting the tab leaves its turn running.
Reloaded launches every Codex tab with `--no-daemon` and resumes the exact
thread it captured (`codex resume <id>`) rather than the directory's newest.
`reloaded status` names any session still on the shared server.

## Commands

| Command | Purpose |
| --- | --- |
| `reloaded status` | Compare the saved layout with live sessions and check readiness; `--json` for scripts. |
| `reloaded capture` | Save the current arrangement, retaining pinned tabs. |
| `reloaded edit` | Edit the saved layout; also the default when running `reloaded` alone. |
| `reloaded up` | Launch missing sessions from the saved layout. |
| `reloaded open <repo>` | Add one repository as a tab in Terminal's current/recent window. |
| `reloaded restart <repo>...` | Restart named live sessions, keeping their tabs where possible. |
| `reloaded restart --self` | Restart the agent session it is run from, in the same tab. |
| `reloaded restart` | Capture the live arrangement, exit its sessions, and redeploy it. |
| `reloaded down` | Gracefully exit recognized live sessions and close eligible empty windows. |
| `reloaded unpark <repo>` | Forget that a repository's tab is [parked](#hand-a-session-off), without starting it. |
| `reloaded install-tasks` | Enable logon restoration and capture every five minutes. |
| `reloaded uninstall-tasks` | Remove both automation entries. |

`up`, `open`, `down`, and `restart` accept `--dry-run`. Put global options before
the command: `reloaded --layout work --repos-root "D:\repos" capture`.
A repository argument can be an absolute path or a name under `--repos-root`
(default `~/repos`). See [layouts and the editor](docs/usage.md#layouts-and-the-editor).

## Restart sessions deliberately

From another terminal or agent session, preview a named restart before running it:

```powershell
reloaded restart "C:\work\my-project" --dry-run
reloaded restart "C:\work\my-project"
```

`down` and `restart` take keyboard focus and send the agent's quit keys:
`/exit` then Enter for Claude Code, two Ctrl+C presses for Codex. Finish active
work first. Unresponsive sessions are reported; Reloaded does not force-kill them.

A bare `restart` saves a fresh capture over the selected layout before exiting
sessions. `--layout` selects a file; it does **not** restrict `down` or a full
`restart` to that layout's members. Name repositories when targeting a subset.

A tab Reloaded launches stays open when its session ends: press Enter to start
it again with the command that last ran, type a different command to run in
its place, or press Ctrl+C for a plain shell. Only `down` and a full `restart` close it. A session
that quit to update its agent, as Codex does when you accept its update
prompt, starts again on its own.
Hand-started sessions are upgraded to Reloaded's launcher during a named
restart, after which their tab behaves the same way. A tab keeps the launcher
it started with until Reloaded next launches it; one from a version that reads
requests differently is refused by a named restart and `--self`, and has to be
reopened (`reloaded open <repo>`) once. See [restart behavior](docs/usage.md#restarting-sessions)
for timeouts, fallback tabs, and concurrent restart limits.

### Hand a session off

To continue a conversation somewhere else, such as from your phone through
Codex's remote control, the terminal session has to quit first: the Codex tabs
Reloaded launches keep their conversation open while they run. Quit it, then
press `P` and Enter at the tab's prompt. The tab stays where it is, saved as parked:
captures keep it, and a restore after a reboot reopens it waiting rather than
starting the session and taking the conversation back. Press Enter in the tab
to take the conversation back here. `reloaded status` shows parked tabs, and
`reloaded unpark <repo>` forgets one you closed.

## For agents

Invoke Reloaded through your shell tool. Start with `reloaded status` (add
`--json` for [a document to parse](docs/usage.md#status-as-json)), inspect
the relevant `--dry-run`, and check the command's output and status afterward.
An opened tab does not prove a conversation resumed.

To restart the session you are running inside, in its own tab:

```powershell
reloaded restart --self --dry-run
reloaded restart --self
```

It quits the session straight away, so save anything worth keeping first. It works
in a Reloaded tab and in a PowerShell tab started by hand, and cannot take a
repository name. The same conversation comes back: Claude Code's by session
id, Codex's by thread id when it runs on its own server. A Codex session on the
shared server is refused. See [self restart](docs/usage.md#self-restart) for a
`/relaunch` command for Claude Code and a `$relaunch` skill for Codex.

## Restore at sign-in

First verify the saved layout and launch commands. Automation uses the system
Python that `pyw.exe -3` selects, not your pipx environment. `install-tasks`
checks that it can run Reloaded before installing anything, and prints the
`pip install` command for that interpreter if it cannot:

```powershell
reloaded install-tasks
```

The logon launcher runs `up --unattended`. A separate five-minute task runs
`capture`; it refreshes the saved arrangement without launching sessions.
Both are registered with the global options you install with, so pass
`--repos-root` there too if your repositories live elsewhere.
Use `reloaded uninstall-tasks` to disable both. `down` alone leaves automation
installed. See [automation setup and troubleshooting](docs/automation.md).

## Guides

| Guide | Read it for |
| --- | --- |
| [Layouts and sessions](docs/usage.md) | Installation alternatives, editing, launch defaults, restart behavior, and agent workflows. |
| [Automation](docs/automation.md) | Logon setup, shared state, logs, and troubleshooting. |
| [Architecture](docs/architecture.md) | Discovery, window placement, restart markers, transcript handling, and design limits. |
| [Codex session identity](docs/codex-session-identity.md) | How a Codex tab is tied to its thread, and what Codex's shared server breaks. |
| [Smoke testing](docs/smoke-testing.md) | Checking a release live, with throwaway repos, without disturbing your own sessions. |

## Development

From a checkout, create and activate a virtual environment, then install and test:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip   # editable installs need pip 21.3+; 3.9 may ship older
python -m pip install -e ".[dev]"
python -m pytest -v
```

CI runs on Windows with Python 3.9 and 3.14. Tests mock desktop operations and guard
against sending real keystrokes, changing windows, or launching live agents;
they do run real PowerShell to exercise the tab's launcher loop. Preserve those
guards when adding tests. A live check against throwaway repositories is
`tools/smoke.py` ([smoke testing](docs/smoke-testing.md)); it opens windows and
takes keyboard focus while it runs.

## License

[MIT](LICENSE)
