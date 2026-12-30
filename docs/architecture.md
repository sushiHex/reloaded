# Architecture

[Back to the README](../README.md)

Reloaded discovers local terminal sessions, captures a layout, and replays its
launch commands. The same deployment path serves interactive `up`, full restart,
and unattended logon restoration.

## Discovery and identity

`psutil` supplies process identity and working directories. Process ancestry
excludes the Codex desktop app and agents nested inside another agent.
Claude transcript files under `~/.claude/projects/` provide custom titles;
UI Automation supplies Windows Terminal windows, tab titles, and ordering.

Resolution combines recorded titles and repository directory names. Reloaded
sets `--title <repo> --suppressApplicationTitle` for tabs it creates, keeping
those titles stable even when an agent would normally replace them. That makes
newly opened sessions discoverable before they write transcript titles, at the
cost of hiding later conversation-name changes in the tab strip.

That title ends in one zero-width character naming the tab's agent kind
(`agents.tab_label`; U+200B for Claude Code, U+2060 for Codex). The tab strip
draws nothing for it, so both of a directory's tabs still read as its name, but
UIA returns it, and that is the only thing that tells the two apart: nothing in
a tab's UIA properties, its hidden console window or Terminal's own state links
an unselected tab to its shell (#77, measured on Terminal 1.24). A title without
a mark - a tab opened by hand - could hold either kind.

Capture saves one tab per live session, not per directory, so a repository
running Claude Code in one tab and Codex in another keeps both. Their tabs carry
the same title, so no title can tell them apart; each session is placed by its
own process instead. Every Windows Terminal tab's console has a hidden
`PseudoConsoleWindow` belonging to the tab's shell and owned by the Terminal
window hosting it (`win32.tab_shells`), and an agent runs under its tab's shell.
Titles now only order a window's tabs, and a marked title takes a session of its
own kind before any unmarked title can take one. Where titles cannot order them -
a directory's unmarked tabs - the tabs keep the kind order the saved layout already has
for them, taken from the one saved window that holds the most of what this one
does. They fall back to the order their agents started where that window holds
other kinds there, or where two saved windows match equally. A swap of two such
tabs is therefore not recorded, but a correction made in `reloaded edit` is
kept (#77). A tab opened by hand shows its agent's own title (Codex's reads
`retro | retro`), which names no repository; it keeps its place if the title
names, as a word of its own, exactly one directory among the window's sessions
no other title took. Otherwise its session goes to the end of the window, in
start order. This only orders tabs, so it stays out of `resolve_tab`, which
teardown aims by. A window whose tab strip could not be read is left out of the
capture rather than filled in by shell, which would put its tabs in start
order; its sessions are then missing, and the save is refused. A restore then
skips a tab only when that directory and agent kind are both already running.

Teardown aims by directory, window and kind. `plan_down` reads one census
(the machine's sessions, or the capture's own) and gives a target the one
session its tab can hold: in its directory and window, of the kind its title
mark names. The target carries that session's pid, agent - and so its quit
keys - and start time, and teardown waits on the pid only while it still names
the process that started then (`discover.same_process`). A tab no session fits
is not a target, and one that several fit - two of its kind in one window, or
for a tab with no mark any two - is left alone, with a line saying so. A directory's marked Claude and Codex tabs are each their own
target. Restart's completion wait is still keyed by directory. `status` notes
any directory hosting more than one agent, since `restart` refuses one. A
kind's background processes are not sessions (`agents.Agent.services`): Codex's
servers, and the process Claude Code runs a backgrounded session under.

A saved tab records its agent kind and command, and a conversation ID where
its session showed which one it was in (`discover.held_threads`):

- A Codex on its own server holds its conversation's rollout open. See
  [Codex session identity](codex-session-identity.md) for the investigation
  and limits of reconstructing identities from rollout files.
- Claude Code holds nothing open, but writes a record of each running process
  to `sessions/<pid>.json` under its configuration home. Measured with
  2.1.357, it is there within two seconds of the start and follows the session:
  after `/clear` it names the new conversation, which the command line never
  does. It is believed only if its `procStart` is the process's own start time,
  and only for a conversation that has a transcript in the process's own
  directory: `--resume` exits for one with none, which is one nothing was ever
  sent in. The file is Claude Code's own and undocumented; if it changes, a tab
  comes back by its command, as before.

The command is saved naming that conversation (`agents.bringing_back`), with one
exception: a Claude that runs `--continue` keeps it where no other Claude is
running or parked in its directory, which is asked again when the tab is
launched (`deploy.tab_states`). Its tab's Enter prompt runs the same command
for as long as the tab is open, and a name would go back to the conversation
from before the next `/clear`. A tab whose command names a conversation does go
back to it on Enter. Named restart reads the conversation while the session
runs, and asks a loop whose command names another for the right one. Where the
session's command line cannot be read it asks the loop for its own command, and
never makes one up.

`up` and `status` use the same IDs to tell which of several saved tabs of one
directory and kind are running (`deploy.tab_states`): first those whose
conversation a running session holds, then by count. A full restart does not
need to tell: its capture says which tab each session got, and such a tab is
running while that process is.

`restart <repo>` refuses such a directory outright, and refuses the whole batch
rather than the one repository. A tab's kind mark tells a Claude tab from a
Codex one only while the tab runs what it was opened for - a different CLI
typed at its ended-session prompt runs under the old mark - two sessions of
one kind there are told apart by nothing a tab shows, and an unmarked tab
only names its directory - so a target can still
carry one session's pid beside another session's tab: the quit keys reach one,
the wait watches the other, and the outcome is reported against the wrong one
(#78). `restart --self`
does not refuse: it takes its session's pid from its own process ancestry and
ends exactly that process.

Both write the request into the marker of the session's shell, named by the
shell's pid, so a second loop in the same directory cannot take it - whatever
the tab runs. A loop reads that marker, and a hand-started shell is brought
back by the caller itself when nothing took it. A tab whose loop is of
another version than this Reloaded writes is refused before anything quits,
with the advice to reopen it (see Restart markers).

## Capture and placement

`layout.py` stores windows, ordered tabs, monitor identifiers, DPI, and pixel
geometry as JSON. Writes use atomic replacement. Optional fields have defaults
so older layouts continue to load; missing agent kinds mean Claude Code.

Win32 placement APIs restore real pixel positions and dimensions. Saved frame
insets account for Terminal's invisible resize borders, and changed monitor
layouts trigger re-anchoring and DPI scaling. A launch must be associated with
its new window before geometry can be applied; failures are reported.

Every layout writer — capture, `restart`, and the editor — records what it
changed in `~/.reloaded/reloaded.log` through one function: tabs gained or
lost, compared per tab as (directory, agent kind) so one of two tabs in a
directory going is a loss, tabs whose command changed, and windows whose tabs
now run in another order (`layout.reordered`, each window matched to its saved
one by content, comparing only the tabs both hold). Captures also record
refusals. Nothing is written when none of that changed. Recorded regardless of whether the run was
attended, unlike deploy output, because it describes the user's saved state
rather than the run; a loss is printed as well, since the capture summary shows
what remains and never what went. The reconcile task rewrites the layout every
five minutes under `pyw.exe` with no console, so before this it changed the one
durable artifact thousands of times without leaving a trace.

A refusal that recurs every reconcile is recorded once, then every six hours
as "still refusing", and closed by the next save of that layout (`refusal.py`).
Each run is a fresh process, so what has been said lives in a small per-layout
file under `~/.reloaded/refusals/`. It records what the log was told, not
anything about the user's sessions, so losing or racing on it costs at most a
repeated or missing line, never a hidden new refusal. That is why it carries
none of a layout's recovery or locking concerns (#20).

Pinned editor entries survive capture even when their sessions are absent.
A capture refuses to drop previously saved repositories that are still running
but were missed by the tab scan — one check, shared by `capture` and a full
restart, differing in what it says proceeding would cost and what it offers
instead. A restart's relaunch deploys from the
capture, so a repository the capture missed is dropped from the layout for
certain. The refusal therefore lands before the save and before any keystroke.
A session the capture missed that was never saved refuses nothing. So a full
restart works out its relaunch first, and exits only the sessions whose own tab
that starts again (`deploy.brought_back`): not one the capture has no tab for,
one whose directory is gone, or a Codex whose conversation is not known and
whose command resumes none.
`--force` accepts the
capture deliberately in both commands; for a restart the message names
`restart <repo>`, which takes no capture, before it names `--force`.

## Launching and closing

Each tab runs its captured command, or the agent kind's fallback, inside a
PowerShell loop. PowerShell 7 is selected when available, otherwise Windows
PowerShell 5.1. Startup is staggered by four seconds between sessions.

A window is created, under a name unique to the launch, with its first tab
only. Its remaining tabs are added to it by that name once every window has
been placed. Windows Terminal passes a window's new size only to the tab in
front; a background tab keeps the size it was created at until it is first
shown, and its agent has drawn for that size by then. When a restore created
every tab at once, 11 of 15 tabs were still at the default 120x30 in windows
holding 133x71, and each was drawn jumbled - overlaid lines, a footer stuck
mid-window - when switched to, until the window was resized by hand. A tab
added to a window that already has its size starts at that size.

Windows limits a command line to 32,767 characters, and a tab's launcher takes
about 3,850, so a window of about ten tabs or more is filled by several `wt`
commands. Each is sent once the window shows the tabs of the one before
(`deploy._await_tabs`): sent any sooner, their tabs came out mixed, 10 times of
10.

That stagger is a sleep inside each launched shell, not something the deploy
waits out, so a thirteen-session restore is still starting its last session
nearly a minute after the deploy returns. A deploy therefore leaves a marker
covering that window: a capture taken inside it would see tabs whose agents
have not started, read them as closed, and write a layout with them missing.
The marker expires on its own, because the process that wrote it returns long
before the sessions it started have finished starting. For the same reason a
deploy only reports a tab as failed once its own staggered turn has passed.
A tab does not close when its session ends. It prints that the session ended
and waits: a bare Enter starts the same command again (the exact resume a
`restart --self` last handed it, where there was one), a typed command runs in
the session's place inside the loop, so restart markers still reach it, and
Ctrl+C leaves for the shell's prompt. A session that ended by updating its
agent does not wait: when the agent's file on PATH was installed while the
session ran, within the minute before it ended (`deploy.updated_test`, the
later of its creation and write times, since Codex's installer sets one and
Claude Code's the other), the loop starts the same command again - if that
command is the tab's own or one a request handed it, not one typed at the
prompt, however it names the agent. The minute
is what keeps Claude Code's background updates, which do not end the session,
from restarting one quit long after. `down` is the exception: as each
target's turn comes, it writes the word `stop` into that shell's marker,
overwriting any restart left armed there, and removes it when the teardown
ends unless something else has been written since. The loop takes it like any
request and closes the tab, as tabs used to, so neither an Enter nor a marker
left by a timed-out `restart` can start a session again under the teardown
closing it.

A Claude command Reloaded launches always resumes something
(`agents.resuming`): a bare `--resume`, which opens a picker, becomes
`--continue`, and `--continue` is added where nothing resumes. An opening
prompt is dropped, since a resumed conversation would receive it again.
Commands are read one argument at a time, the way Claude Code's parser reads
them (`agents._roles`, measured on 2.1.296): an option with a required value
takes the next argument even when it starts with `-`; an optional value
(`[value]`) is taken only when the argument does not start with `-`.

Where `--continue` finds no conversation, Claude exits 1. That is at once, or,
in a directory not yet trusted, once its folder-trust question is answered.
The tab then runs the same command without the resume
(`agents.nothing_to_resume`), but only when Claude's folder for that directory
holds no `*.jsonl` (`agents.conversations_dir`). The folder is the path with
every character but a letter or digit replaced by `-`, under `projects` in
`CLAUDE_CONFIG_DIR` or `~/.claude`. A name over 200 characters is cut and
hashed by Claude, so it gets no fallback rather than a guess. A quick exit 1
where a conversation exists is left on screen: a new conversation there would
become the latest, the one every later restart resumes. Codex's
`resume --last` starts a new session by itself where there is none.

Teardown selects the intended tab and verifies foreground focus before sending
input. Claude receives `/exit` and Enter separately; Codex receives separated
Ctrl+C presses. A prompt, review, or side conversation may consume a key instead
of quitting. Teardown retries once and checks process exit rather than treating
sent keystrokes as success. A send that typed no key is reported as one of
three things:

- the session had already gone;
- it ended before the quit keys were typed, because the Escape sent first to
  clear an overlay can answer a prompt (Claude's folder-trust dialog reads it
  as "No, exit");
- it lost focus first, with the session still running.

Only windows whose original tabs were all recognized targets and whose sessions
exited qualify for closure. Closing a window is verified afterward. Ordinary
tabs and holdouts remain open; agent processes are not forcibly killed.

## Restart markers

A named restart arms a marker as each target's turn begins, unless that
session has already ended on its own. On agent exit, its shell consumes the
marker and starts the command again in the same tab. The marker is
`shell-<the shell's pid>.marker`, and holds one request: `restart` (the
tab's own command, the one it was launched with - so a tab a `/relaunch`
moved to an exact resume returns to what its launch command resumes), `stop`
(close the tab), or a command to run in its
place, such as `/relaunch`'s exact resume. Markers expire after 120 seconds
and are consumed once. A request is armed only as its target's turn comes;
one whose session ended before its turn gets none, and is then brought back
into its shell if that is a hand-started one, rather than read as taken.

Every launcher starts `$rlV=<n>;`, the version of the protocol its loop speaks
(`discover.LOOP_VERSION`), and `discover.Shell.loop` reads it off the shell's
command line:

- **current** reads only its shell's marker. It claims a request by
  renaming it to `.taken` before reading it, so a caller's delete and the
  loop's claim cannot both win: either the loop runs the request or the caller
  brings the session back itself, never both. A marker it cannot claim, an
  empty one, or one past its life ends the loop rather than relaunching
  against it. It uses `[IO.File]` throughout - the provider cmdlets resolve
  wildcards and the current location - and runs a typed or requested command
  in a child scope, so a command cannot overwrite the loop's variables, and a
  `break` or `continue` in it ends that pass only. Measured in pwsh 7 and
  Windows PowerShell 5.1, the child scope changes nothing else: `exit` still
  ends the tab with its code, `$LASTEXITCODE`, `Set-Location` and `$env:`
  still carry over. Variables and functions a typed command defines no longer
  outlive it.
- **retired**: a loop of any other version. Tabs keep the loop they were
  launched with, so after a change to the protocol some still run another. It
  may read a request differently, so `restart <repo>`, `/relaunch` and their
  dry runs refuse it before anything quits and say to reopen the tab, and
  `down` writes it no stop. A full `restart` replaces its tab anyway.
- **hand**: anything else, including a shell whose command line cannot be
  read. A loop typed into such a shell by an earlier restart reads its marker
  like any other, which its command line does not show, so requests go there
  too, `down`'s stop included. In a plain prompt nothing reads them.

A named restart counts a session as back once one that started after the
restart did is five seconds old, and reports its pid. The first new pid can be a
resume that fails about two seconds in, replaced by the fallback above.

The restart coordinator leaves timed-out markers in place because a slow
session may still exit within the valid interval. The launcher handles expiry;
subsequent named restarts sweep stale markers, re-checking each one's age just
before deleting it, so a concurrent restart can lose its marker only by
re-arming it in the instant between the two.

When nothing took the request - a hand-started shell at its prompt - the
session is brought back into that shell by one function for `restart <repo>`
and `/relaunch` alike (`relaunch.bring_back_into_shell`). It checks the shell
is still the process it was and is PowerShell, and that no agent already runs
under it, then writes the launcher to a file of that shell's
(`~/.reloaded/relaunch/shell-<pid>.ps1`) and writes one line running it into
the shell's console input buffer with `WriteConsoleInputW`, which needs no
focus. The line makes a script block from the file's text rather than calling
the file, which the Restricted and AllSigned execution policies would refuse,
and in which `exit` - `down`'s stop - would end only the script. The file
carries a byte-order mark, because Windows PowerShell 5.1 reads one without it
in the ANSI code page. The tab runs the loop from then on. Writing into
another console frees the writer's own first, so `restart <repo>`, whose
report is still being read, does it from a short-lived windowless process.

Self restart (`relaunch.py`) does not use the teardown path at all. Aimed at
itself, that path's UI Automation keystrokes need keyboard focus, which Windows
refuses a background process once the user looks elsewhere. Instead a detached
helper writes the agent's quit keys into the session's console input buffer
with `WriteConsoleInputW`, which needs no focus. Claude Code takes `/exit` even
while it is running the `!` line that started the helper, and that command
waits for it, so the session quits before any model request is made.

It is asked to quit rather than ended by pid, which is what this first did.
The change was made after relaunched sessions came back drawn wrongly, but
every tab that happened in had been created at 120x30 in the background by a
logon restore (see Launching and closing), which is the likelier cause. A quit
is still the better way down: the session shuts its MCP servers and its
transcript itself. Ending by pid - its children with it, except the helper's
own line - is the fallback for a session that has not quit within a minute, on
a marker written fresh first.

The helper then waits for the pid to die and gives a loop two seconds to take
the marker. Its own attempt to delete the marker settles it: if the file is
already gone, the tab's loop took it and the helper writes nothing; if the
delete succeeds, it brings the session back into its shell as above. The
buffer belongs to the shell's console, so it cannot land in another window.
It does queue behind anything already typed there, and it assumes the shell
is an interactive prompt; a `pwsh -Command "claude; exit"` tab closes instead,
and the helper can only log that.

The helper is started through an intermediate process that exits at once.
Claude Code ends the process tree of the command it is running when it quits,
and the command is still running then - waiting for that quit - so a helper
started from it directly died with the session. It is spawned windowless and
with breakaway-from-job, and nothing changes if Windows refuses that. The
dispatcher builds the helper's command line, and the intermediate runs a
standard-library-only program that starts it: importing the package there
roughly doubled its cost. Before sending the quit keys the helper waits to be
outside the session's tree: it walks its line once, then asks only whether
the processes between it and the session are still there. It removes the
marker if the session outlives its wait.

Once the session is gone, the helper has nobody to tell, so each attempt
leaves a record in `~/.reloaded/attempts/` for the next `--self` in that
directory to read. The dispatching process creates it before the spawn, since
a helper that dies cannot be relied on to; the helper writes how it ended
into it. One file per attempt, named by directory, dispatch time and a token,
so overlapping attempts never settle each other. The record is held open from
creation on - by the dispatcher until the intermediate exits, and by the
handle each child inherits - and Windows refuses to rename a file held that
way. A reader claims a record by renaming it, so "still running" is the OS's
answer about the helper rather than a sum of timeouts, and two readers cannot
take one record. A record whose helper wrote nothing, or not all of it, is
reported as never having reported back. A reader that dies between claiming
and saying loses that report; re-reading abandoned claims let a second, living
reader repeat one that was about to be said. Records wait for the next `--self`
in their directory, so there are at most a few per directory ever restarted.

There is no generation or nonce on a restart marker. Overlapping restarts of
one session collapse into one request; full and named restarts do not
coordinate. Reconcile can temporarily capture the gap between old and new
processes. If a fallback must open a new tab, Terminal's most-recent window may
receive it instead of the original one.

## Transcript handling

Claude transcript sizes produce startup warnings at 100 MB and above.
Reloaded reads transcripts and never writes one. A crash or a power cut can
leave one ending in half a record or a run of zero bytes. Claude Code resumes
such a file by itself: it starts a new line and continues from the last whole
message (measured with `--resume` and `--continue` on transcripts up to
130 MB, December 2026). Until then `up` cut the damaged end off first, and
could cut the last record of a session that was still writing it.

A Claude tab's launcher clears `CLAUDE_CODE_CHILD_SESSION` for its child and
sets `CLAUDE_CODE_RESUME_TOKEN_THRESHOLD=999999999` (`agents.Agent.launch_env`;
a Codex tab runs neither). The project observed that the latter suppresses
Claude's resume-summary choice without changing automatic compaction; this is
version-dependent behavior, not a guaranteed API contract.

## Automation

A per-user Startup VBS entry launches `up --unattended` through `pyw.exe -3`.
A separate task registered through PowerShell runs periodic capture with an
execution limit and battery restrictions disabled. Both embed the package
location, the selected layout and the repository root, and use system Python
dependencies rather than assuming the interactive environment is available.
A scheduled run has its own working directory and its own default root, so
configuration not baked in at registration is not recoverable later; an
install prints what it registered, because a later run that omits an option
replaces it with a default. The root governs the reconcile, which resolves
tab titles against it; `up` deploys from the absolute paths in the layout and
does not read it. See [automation](automation.md)
for setup and diagnostics.
