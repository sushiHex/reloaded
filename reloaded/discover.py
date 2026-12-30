"""Read-only session discovery: live processes and transcript metadata.

Reloaded requires no cooperation from the sessions it manages. Everything here
reads what Claude Code and Windows already record.
"""
from __future__ import annotations

import itertools
import json
import os
import pathlib
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Container, Iterator, NamedTuple

from . import agents as agents_mod
from . import win32
from .paths import norm

# Bounded reads: a transcript can be hundreds of megabytes, and this runs on a
# timer. cwd appears on nearly every record so the head is enough; customTitle
# must come from the tail because a rename appends a newer one.
_HEAD_BYTES = 64 * 1024
_TAIL_BYTES = 256 * 1024


@dataclass
class TranscriptInfo:
    cwd: str
    # Empty when the session has no custom title *or* when it was read with
    # need_title=False — the two are indistinguishable, so do not use an index
    # built that way for title lookups.
    title: str
    path: str
    mtime: float
    size: int


# The spinner families Claude Code has shipped, as ranges rather than single
# codepoints so a new frame *within* a family still matches without a code
# change. That is the whole point: an exact frame list went stale once already
# (Braille dots -> circled halves) and failed silently.
#
# Deliberately NOT "any symbol". Matching every category-So character also ate
# user decoration: a hand-renamed shell tab "▶ build" (U+25B6) cleaned to
# "build", resolved against a live repo of that name, and `down` typed /exit
# into the user's shell and could close its window. A spinner and a decoration
# are textually identical - symbol, space, name - so breadth cannot be traded
# for safety here. Prefer the recoverable failure: an unrecognised frame leaves
# the title alone and the tab is skipped, which a re-capture fixes.
#
# To add a family: append its range, add a case to
# test_strip_glyph_removes_every_shipped_spinner_family.
_SPINNER_RANGES = (
    (0x2733, 0x2733),  # ✳   ready marker
    (0x2800, 0x28FF),  # ⠐⠂⠁ Braille patterns
    (0x25D0, 0x25D3),  # ◐◑◒◓ circled halves
    (0x25F0, 0x25F7),  # ◰◱◲◳ quadrant squares/circles, same visual family
)

# Characters that only ever modify the glyph before them: variation selectors
# (Mn), skin-tone modifiers (Sk), zero-width joiner (Cf). They are not So, so a
# category match left them behind as invisible debris - "⚙️ x" kept an orphan
# U+FE0F, which then never matched any path.
_GLYPH_MODIFIERS = frozenset({"Mn", "Sk", "Cf"})


def _is_spinner_char(ch: str) -> bool:
    o = ord(ch)
    return any(lo <= o <= hi for lo, hi in _SPINNER_RANGES)


def strip_glyph(title: str) -> str:
    """Drop Claude Code's leading status glyph, whichever frame it is showing.

    Strips a leading run of whitespace and known spinner frames, plus any
    modifier that trails one. Anything else - including an emoji the user chose
    as their title - is left alone, so "🚀" and the busy "✳ 🚀" both clean to
    "🚀" and a tab keeps matching its own key while it works.
    """
    s = title if isinstance(title, str) else ""
    i = 0
    while i < len(s):
        ch = s[i]
        if ch.isspace() or _is_spinner_char(ch):
            i += 1
        elif i > 0 and unicodedata.category(ch) in _GLYPH_MODIFIERS:
            i += 1
        else:
            break
    return s[i:].strip()


# What a session's tab runs (Shell.loop). Every request Python writes to a tab
# branches on this.
HAND = "hand"          # a plain shell, or one that cannot be read
CURRENT = "current"    # the loop this code writes: LOOP_VERSION
RETIRED = "retired"    # a loop of another version, which it does not drive

# The loop's generation, stamped first in its command line as `$rlV=<n>;`
# (deploy.launcher_command). Raise it whenever what Python writes to a running
# loop, or how the loop reads it, changes: tabs keep the loop they were
# launched with until they are replaced, so Python has to know which one it
# is talking to.
LOOP_VERSION = 2

_psutil = None


def _ps():
    """psutil, imported on first use. A module attribute so tests can replace
    it, matching how live_sessions imports it lazily rather than at module
    load - psutil is optional and this package degrades without it."""
    global _psutil
    if _psutil is None:
        import psutil

        _psutil = psutil
    return _psutil


# How far up its parent chain a process looks for the session it is inside.
# Three or four processes is usual; anything longer is a pid loop or a
# surprise, and neither is worth hanging on.
_ANCESTORS_LOOKED_AT = 12


def owning_session() -> tuple | None:
    """The agent session this process is running INSIDE: (pid, cwd, kind).

    None when there is no agent above us - reloaded run from an ordinary
    terminal rather than from inside a session's tool call.

    Found by walking up the parent chain, not by matching the current
    directory against live_sessions(). A shell a session spawns can be
    anywhere: a subdirectory of the repo, a sibling, or somewhere else
    entirely, and a session can be running with a cwd that no longer exists.
    Matching on directory would then answer with the wrong session, or with
    none, and be indistinguishable from a correct answer either way. The
    parent chain is the only thing that actually says "I am inside this one".

    The line is read from one `win32.process_table`, not a psutil parent()
    per hop, each of which snapshots every process on the machine. psutil is
    asked only about the agent the walk stops at.
    """
    for ancestor, kind, proc in _agents_above():
        # A kind's background server runs commands for every session attached
        # to it - Codex 0.162.1's shared daemon runs each tab's tool calls
        # (measured) - so it is nobody's session, and nothing above it is
        # this process's either: the walk ends. So does an agent that cannot
        # be read, or whose command line cannot - walking past it could
        # reach an outer session, and --self ends what it finds.
        if proc is None or _serving(proc, kind, unreadable=True):
            return None
        try:
            cwd = proc.cwd()
        except Exception:
            # Its identity is the part that matters, and losing the cwd here
            # would be reported as "not inside a session" - a confidently
            # wrong answer, when the truthful one is "inside one I cannot
            # fully read".
            cwd = ""
        return ancestor, cwd, kind
    return None


def _agents_above() -> Iterator[tuple[int, str, object]]:
    """(pid, kind, psutil process) for each agent among this process's nearest
    ancestors, nearest first, from one process table; the process is None
    where `opened` has none. Nothing when the table cannot be read."""
    try:
        table = win32.process_table()
    except Exception:
        return
    for ancestor in itertools.islice(ancestry(os.getpid(), table),
                                     _ANCESTORS_LOOKED_AT):
        kind = agents_mod.BY_PROCESS.get(table[ancestor].name.lower())
        if kind is not None:
            yield ancestor, kind, opened(ancestor, table[ancestor].created)


def held_threads(pid: int, kind: str) -> list[str]:
    """The conversations session `pid` is writing: the ids of the root-thread
    rollouts it has open, for a kind whose sessions hold their record open
    (agents.Agent.held_record_prefix), or the one its kind's record of it
    names (_recorded_thread). [] when it holds none, or one of them cannot be
    read: what is left could be a conversation it has moved on from.

    Only a Codex on its own server holds its rollouts; on the shared daemon
    the daemon holds every attached tab's (measured, 0.162.1). A subagent's
    rollout is held beside its root's and says so in its first line's
    `source`. A thread that has had no prompt yet has no rollout.

    Found among the files the session holds open for appending, which is how
    Codex opens a rollout (measured, 0.180.0). Should that change, this
    answers [], and a tab comes back to what its own command line names.
    """
    prefix = agents_mod.for_kind(kind).held_record_prefix
    if not prefix:
        recorded = _recorded_thread(pid, kind)
        return [recorded] if recorded else []
    try:
        paths = [path for path in win32.append_files(pid)
                 if os.path.basename(path).startswith(prefix)
                 and path.endswith(".jsonl")]
    except Exception:
        return []
    ids = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                meta = json.loads(fh.readline())
        except (OSError, ValueError):
            return []
        payload = meta.get("payload") if isinstance(meta, dict) else None
        if (not isinstance(payload, dict) or meta.get("type") != "session_meta"
                or not isinstance(payload.get("id"), str)):
            return []
        source = payload.get("source")
        if not (isinstance(source, dict) and "subagent" in source):
            ids.append(payload["id"])
    return ids


def _recorded_thread(pid: int, kind: str) -> str:
    """The conversation a kind's own record of its process `pid` names
    (agents.Agent.process_records_dir), or "".

    Claude Code holds no transcript open, but keeps `sessions/<pid>.json`.
    Measured, 2.1.357: it is there within two seconds of the start, and it
    follows the session - after `/clear` it names the new conversation, which
    the command line never does. `procStart` is the process's start as a
    Windows file time: a record outlives a session that crashed, and its pid
    is handed out again.

    "" too where that conversation has no transcript under the directory the
    process is in. Claude writes one with the first message, and `--resume`
    with an id that has none there exits. And "" for anything unexpected: the
    file is Claude Code's own, and undocumented.
    """
    folder = agents_mod.for_kind(kind).process_records_dir
    if not folder:
        return ""
    try:
        with open(os.path.join(folder, f"{pid}.json"), encoding="utf-8") as fh:
            record = json.load(fh)
        thread = record["sessionId"]
        proc = opened(pid, win32.epoch_seconds(int(record["procStart"])))
        transcripts = proc and agents_mod.conversations_dir(kind, proc.cwd())
        there = transcripts and os.path.isfile(
            os.path.join(transcripts, thread + ".jsonl"))
    except Exception:
        return ""
    return thread if there else ""


def held_thread(pid: int, kind: str) -> str:
    """The one conversation session `pid` holds (held_threads), or "" when it
    holds none or several: a switch inside the TUI leaves the last one open
    beside the one it shows, and nothing says which that is."""
    held = held_threads(pid, kind)
    return held[0] if len(held) == 1 else ""


def server_above() -> str | None:
    """The kind whose background server this process runs under, if any -
    what `owning_session` walked past. A command Codex's shared daemon runs
    for a tab has no line back to that tab's process."""
    for _pid, kind, proc in _agents_above():
        if proc is not None and _serving(proc, kind):
            return kind
    return None


class Shell(NamedTuple):
    """The process a session runs under - its tab's shell - as one process
    table and one psutil read saw it. `command` is "" when unreadable."""
    pid: int
    name: str
    created: float
    command: str

    @property
    def loop(self) -> str:
        """Which loop it runs: HAND, CURRENT or RETIRED, by the stamp that
        opens what follows the first `-Command` - so a captured argument or a
        directory name spelling one further on is not read as it. A stamp
        other than this code's is a loop that may read a request differently,
        and is refused.

        Unreadable counts as HAND, the recoverable guess: a request left for
        a loop that is not there is followed by bringing the session back into
        the shell (relaunch.bring_back_into_shell), while typing into a shell
        whose loop already relaunched would land in the new session.

        HAND too is a hand-started shell an earlier restart upgraded
        (deploy.relaunch_script), whose command line does not show its loop.
        That loop reads its shell's marker like any other, so every request
        reaches it all the same.
        """
        launcher = self.command.partition(" -Command ")[2].lstrip()
        if not launcher.startswith("$rlV="):
            return HAND
        return CURRENT if launcher.startswith(f"$rlV={LOOP_VERSION};") else RETIRED


def shell_of(pid: int) -> Shell | None:
    """The process session `pid` runs under, from one `win32.process_table`
    and one read of its command line. None when the session or its parent is
    not in the table, or that pid now names a process started since."""
    try:
        table = win32.process_table()
    except Exception:
        return None
    parent = next(ancestry(pid, table), None)
    proc = None if parent is None else opened(parent, table[parent].created)
    if proc is None:
        return None
    try:
        command = " ".join(proc.cmdline())
    except Exception:
        command = ""
    return Shell(parent, table[parent].name, table[parent].created, command)


def runs_under(pid: int, shell: Shell) -> bool:
    """Whether process `pid` was started by `shell`, or by something it started:
    by that shell, not by another process its pid was handed to since."""
    table = win32.process_table()
    return (shell.pid in ancestry(pid, table)
            and same_start(table[shell.pid].created, shell.created))


# Codex also runs as a child of its desktop app, where it is not a terminal tab
# at all - both are live on this machine at once. Excluding by image name would
# lose the real tab along with it, so the parent process is what distinguishes
# them.
DESKTOP_HOSTS = ("chatgpt.exe",)

# How far up to look for a host. The observed nesting is three hops
# (codex.exe <- python.exe <- hardline-mcp.exe <- claude.exe); a tab's agent
# has its shell as the immediate parent.
_HOST_SEARCH_DEPTH = 8

# How far two readings of a process's start time may differ and still be the
# same process. Windows hands a pid out again once its process has gone, so a
# pid alone can name a stranger; its start time cannot. psutil's create_time()
# and win32.process_table agree exactly (measured: 881 of 881 processes), and
# the start time PowerShell records for a parked tab's shell is truncated to
# the millisecond (measured: 744 of 744 within 1 ms). Ten milliseconds covers
# both with room. A pid handed out again belongs to a process started after
# the recorded one ended, so this confuses the two only when one ended and
# the next took its pid within that window - which matters because it is not
# only sessions and shells that are checked: relaunch._end checks every
# descendant it is about to terminate, and a short-lived child's pid can be
# handed on within a second. Wider is not safer either way: a live session
# read as a stranger is a session read as gone, and a stranger read as the
# session is one terminated or typed at.
SAME_START_SECONDS = 0.01


def same_start(a: float, b: float) -> bool:
    """Whether two start times are one process's (SAME_START_SECONDS)."""
    return abs(a - b) < SAME_START_SECONDS


def same_process(pid: int, created: float, table: dict | None = None) -> bool:
    """Whether `pid` is still the process that started at `created`.

    Read from `table` (win32.process_table) when the caller holds one, and
    asked of psutil otherwise. Only a process that is not there, or that
    started at another time, is gone: any other failure to look reads as
    still there, which at worst runs out a wait - read as gone, it would type
    into a tab or close one whose session is still running.
    """
    if table is not None:
        proc = table.get(pid)
        return proc is not None and same_start(proc.created, created)
    ps = _ps()
    try:
        return same_start(ps.Process(pid).create_time(), created)
    except ps.NoSuchProcess:
        return False
    except Exception:
        return True


def opened(pid: int, created: float):
    """psutil's process for `pid`, if it is the one that started at
    `created`. None otherwise, or where that cannot be read: a pid is handed
    out again, so one looked up is not yet the process it was recorded for."""
    try:
        proc = _ps().Process(pid)
        return proc if same_start(proc.create_time(), created) else None
    except Exception:
        return None


def ancestry(pid: int, table: dict) -> Iterator[int]:
    """The pids above `pid`, nearest first, read from one `win32.process_table`.

    A parent pid outlives its process, and Windows hands it out again, so a
    recorded parent is only believed if it is no younger than its child -
    psutil.Process.parent()'s own rule, checked against the same snapshot
    instead of a fresh one per hop. A pid loop ends the walk.
    """
    seen = {pid}
    child = table.get(pid)
    while child is not None:
        parent = table.get(child.ppid)
        if child.ppid in seen or parent is None or parent.created > child.created:
            return
        yield child.ppid
        seen.add(child.ppid)
        child = parent


def _hosted_elsewhere(pid: int, table: dict, agent_images: Container[str]) -> bool:
    """Whether this agent process is running inside something that is not a tab.

    Two shapes, one rule: an agent nested inside another program is that
    program's, not a tab of its own.

    The desktop app hosts its own codex.exe. And an agent running a tool call
    spawns another agent - `ask_codex` from a Claude Code session is a
    `codex exec` whose ancestors include claude.exe. Neither has a tab, and
    counting either as a managed session is a claim about the desktop that is
    simply false.

    Measured here rather than reasoned about: of five live codex.exe processes
    on this machine, three were ephemeral `codex exec` runs nested under Claude
    Code sessions, and discovery reported all three as Codex sessions in repos
    with no Codex tab. One shared a directory with a real Claude session, where
    keying by cwd let last-writer-wins decide what kind that directory was -
    and a Codex verdict there sends Ctrl+C to a Claude session.

    A chain that ends - a parent that has exited, or a pid since reused - ends
    the search and the process is kept: dropping a real session is the worse
    failure.
    """
    for ancestor in itertools.islice(ancestry(pid, table), _HOST_SEARCH_DEPTH):
        name = table[ancestor].name.lower()
        if name in DESKTOP_HOSTS or name in agent_images:
            return True
    return False


def _installed_app(proc, table: dict) -> bool:
    """Whether an agent process is a desktop app of the same name: Claude's is a
    claude.exe too, running in System32 (measured).

    Windows starts an installed app itself, from sihost.exe, and keeps it under
    WindowsApps. Both are asked, of the process and its parent only: the
    Terminal is such an app as well, a program can be started that way without
    being one, and dropping a real session is the worse failure. One whose
    program cannot be read is kept.
    """
    parent = next(ancestry(proc.pid, table), None)
    if parent is None or table[parent].name.lower() != "sihost.exe":
        return False
    try:
        return "\\windowsapps\\" in proc.exe().lower()
    except Exception:
        return False


def agent_in(hwnd: int) -> bool | None:
    """Whether an agent runs in a tab of Terminal window `hwnd`. False only
    where that is known: the window's tabs are, by their shells, and every
    agent there is runs in another window's or is known to be in no tab. None
    where it is not: one that cannot be placed, its parent gone say, may be in
    this window.

    Placed by the process list - names and parents - which holds an elevated
    window's processes too. `sessions` does not list those: their directories
    cannot be read, and an agent it leaves out is still there.
    """
    try:
        # In this order: a tab opened in between leaves its agent unplaced.
        shells = win32.tab_shells()
        table = win32.process_table()
    except Exception:
        return None
    known = hwnd in shells.values()
    for pid in table:
        kind = agents_mod.BY_PROCESS.get(table[pid].name.lower())
        if kind is None:
            continue
        window = next((shells[a] for a in (pid, *ancestry(pid, table)) if a in shells), None)
        if window == hwnd:
            return True
        if window is None and not _hosted_elsewhere(pid, table, agents_mod.BY_PROCESS):
            proc = opened(pid, table[pid].created)
            if proc is None or not (_installed_app(proc, table) or _serving(proc, kind)):
                known = False
    return False if known else None


def _agent_processes(table: dict) -> Iterator[tuple[int, str, str]]:
    """(pid, kind, cwd) for every agent process in `table` that is a session
    of its own, in pid order - the order psutil.process_iter gave.

    Names and ancestry come from the table; psutil is asked only for the cwd
    of what is left, which nothing cheaper records - and only from the
    process the table described: a pid that has exited and been reused since
    starts later, and is the next sweep's to see. Without psutil there is
    nothing, as everywhere else here.
    """
    by_process = agents_mod.BY_PROCESS
    for pid in sorted(table):
        kind = by_process.get(table[pid].name.lower())
        if kind is None or _hosted_elsewhere(pid, table, by_process):
            continue
        # A failure to look skips rather than keeps, unlike same_process: the
        # next sweep sees whatever this one could not read.
        proc = opened(pid, table[pid].created)
        if proc is None or _installed_app(proc, table):
            continue
        try:
            cwd = proc.cwd()
        except Exception:
            continue
        if cwd and not _serving(proc, kind):
            yield pid, kind, cwd


def _serving(proc, kind: str, unreadable: bool = False) -> bool:
    """Whether an agent process is one of its kind's background processes
    (agents.Agent.services), judged by its subcommand: the desktop app starts
    one as `codex.exe -c ... app-server`. By its first argument alone for a
    kind whose subcommands are not known: a word further on is a prompt. Its
    command line is read only for a kind that has any. An unreadable one counts as `unreadable`: a session
    for discovery, where dropping a real session is the worse failure."""
    agent = agents_mod.AGENTS[kind]
    if not agent.services:
        return False
    try:
        argv = proc.cmdline()
    except Exception:
        return unreadable
    runs = agents_mod.subcommand(kind, argv) if agent.subcommands else "".join(argv[1:2])
    return runs in agent.services


class Session(NamedTuple):
    """One live agent session, as a process: nothing here collapses two
    sessions that share a directory. `hwnd` is the Windows Terminal window
    its tab is in, or None when it is not in a tab."""
    pid: int
    cwd: str
    kind: str
    started: float
    hwnd: int | None


def sessions() -> list[Session]:
    """Every live agent session, each with the window its tab is in.

    The window is found through the process's own line: an agent runs under
    its tab's shell, and `win32.tab_shells` knows which window every tab's
    shell is in. That, not the tab's title, is what places a session - two
    sessions in one directory share a title, and keyed on the directory the
    second one was never saved, so it was never restored.
    """
    table = win32.process_table()
    shells = win32.tab_shells()
    return [Session(pid, cwd, kind, table[pid].created,
                    next((shells[a] for a in ancestry(pid, table) if a in shells),
                         None))
            for pid, kind, cwd in _agent_processes(table)]


def running() -> Counter:
    """How many sessions of each (normalized cwd, kind) are live - which,
    unlike `live_sessions`, says that a directory's Codex session is running
    even when its Claude one is too, and that two Claude sessions there are
    two. From the plain process sweep, not `sessions()`: liveness must not
    depend on finding a session's window."""
    return census().running()


def claim_running(running: Counter, key: tuple[str, str]) -> bool:
    """Whether a saved tab's session (layout.session_key) is live, claiming one
    of `running` so a second saved tab of the same directory and kind is not
    answered by the same process. Pass a copy; it is spent."""
    if running[key] <= 0:
        return False
    running[key] -= 1
    return True


class Census(NamedTuple):
    """Every live agent session from one process walk: normalized cwd ->
    [(pid, kind), ...] in pid order.

    The directory-keyed answers are views of it, so a caller that wants
    several - `status` wants all three - pays one walk rather than one each.

    `live` keeps one session per directory, the last reported, and `crowded`
    names the directories where that dropped one. Capture does not use `live`
    to decide what is saved - `sessions()` places every session by its tab's
    shell. Teardown aims by directory, kind and window (teardown.plan_down):
    each target's pid, kind and start time are one entry here. Two sessions
    of one kind in one directory and window are told apart by nothing a tab
    shows, so plan_down leaves both running and says so.

    `started` is each pid's start time as the walk saw it, so that a pid can
    later be checked to still be that session (same_process). `windows` is
    each pid's Terminal window, None or absent where the walk found none.
    """
    found: dict[str, list[tuple[int, str]]]
    started: dict = {}
    windows: dict = {}

    @classmethod
    def of(cls, sessions) -> "Census":
        """The census of sessions already found - `sessions()`, which a
        capture reads anyway - rather than a walk of its own."""
        found: dict[str, list[tuple[int, str]]] = {}
        started, windows = {}, {}
        for s in sessions:
            found.setdefault(norm(s.cwd), []).append((s.pid, s.kind))
            started[s.pid] = s.started
            windows[s.pid] = s.hwnd
        return cls(found, started, windows)

    def live(self) -> dict[str, int]:
        return {cwd: s[-1][0] for cwd, s in self.found.items()}

    def crowded(self) -> dict[str, list[str]]:
        return {cwd: sorted(k for _p, k in s)
                for cwd, s in self.found.items() if len(s) > 1}

    def running(self) -> Counter:
        return Counter((cwd, k) for cwd, s in self.found.items() for _p, k in s)

    def conversations(self, key: tuple[str, str]) -> list[str]:
        """The conversations the sessions of `key`, a (normalized cwd, kind),
        hold now (held_thread), one per session that says."""
        cwd, kind = key
        held = (held_thread(pid, k) for pid, k in self.found.get(cwd, []) if k == kind)
        return [thread for thread in held if thread]

    def holds(self, pid: int) -> bool:
        return any(p == pid for there in self.found.values() for p, _k in there)

    def without(self, pids) -> "Census":
        """This census less the sessions `pids`."""
        found = {cwd: [s for s in there if s[0] not in pids]
                 for cwd, there in self.found.items()}
        return self._replace(found={cwd: s for cwd, s in found.items() if s})

    def since(self, before: "Census") -> Counter:
        """`running`, of the sessions `before` did not hold. By process: a
        difference of counts would have one that closed meanwhile cancel one
        that started."""
        known = {(p, before.started.get(p)) for s in before.found.values() for p, _k in s}
        return Counter((cwd, k) for cwd, s in self.found.items() for p, k in s
                       if (p, self.started.get(p)) not in known)


def census() -> Census:
    """The walk under every directory-keyed answer below."""
    table = win32.process_table()
    return Census.of(Session(pid, cwd, kind, table[pid].created, None)
                     for pid, kind, cwd in _agent_processes(table))


def live_sessions() -> dict[str, int]:
    """Map normalized cwd -> pid for every running agent session.

    Ground truth for liveness, and correct for an idle session, which is why no
    heartbeat is needed.

    The signature is unchanged from when this only knew about Claude Code.
    A caller that needs a session's kind, or the sessions a directory shares,
    reads `census()`, whose view this is: a kind looked up beside it by
    directory was a second walk that could disagree with the first.
    """
    return census().live()


def session_command(pid: int, created: float) -> str:
    """The command line session `pid`, started at `created`, is running, safe
    to paste into PowerShell (agents.format_command) - or "" where it cannot be
    read, or that pid is another process by now: its command, put beside this
    session's kind, would relaunch the wrong CLI, or none."""
    try:
        command = agents_mod.format_command(_ps().Process(pid).cmdline())
    except Exception:
        return ""
    # Asked after the read: one that is still that process was it throughout.
    return command if opened(pid, created) is not None else ""


def _str_field(obj: dict, key: str) -> bool:
    """Whether `obj[key]` is a non-empty string.

    A transcript record is untrusted input: these fields are whatever the JSON
    held, and nothing downstream re-checks them. `cwd` reaches os.path via
    paths.norm and `customTitle` reaches strip_glyph, both of which raise on a
    non-string. A single record with a numeric title - a format change, or a
    corrupt line that still parses - would otherwise take down capture and
    every reconcile run with a traceback until that transcript rotates away.

    Screening at the read boundary keeps every consumer safe without each one
    repeating the check.
    """
    value = obj.get(key)
    return isinstance(value, str) and bool(value)


def _iter_json_lines(blob: str, having: str = ""):
    """The JSON objects among `blob`'s lines - only those with `having` in
    them, which is far cheaper than parsing a line to find it is not there."""
    for line in blob.splitlines():
        line = line.strip()
        if not line or having not in line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue  # torn or partial line — skip it
        if isinstance(obj, dict):
            yield obj


def read_transcript_info(jsonl_path, stat_result=None, need_title: bool = True) -> TranscriptInfo | None:
    """Read cwd (and optionally the session title) from a transcript.

    `stat_result` lets a caller that already stat'ed the file avoid a second
    syscall. `need_title=False` skips the tail read entirely — most transcripts
    here exceed the tail threshold, so callers that only want the size or path
    would otherwise pay a 256 KB read and parse for a field they discard.

    Note that `need_title=False` does *not* help the periodic reconcile: that
    path resolves tab titles, so it needs the tail. The flag benefits the
    logon deploy and single-repo launch, which only read cwd and size.
    """
    p = pathlib.Path(jsonl_path)
    st = stat_result
    if st is None:
        try:
            st = p.stat()
        except OSError:
            return None

    cwd = ""
    title = ""
    try:
        with open(p, "rb") as fh:
            head = fh.read(_HEAD_BYTES).decode("utf-8", errors="replace")
            for obj in _iter_json_lines(head):
                if _str_field(obj, "cwd"):
                    cwd = obj["cwd"]
                    break

            # The tail is also where cwd hides when the head scan missed it, so
            # a size-only caller still reads it in that (rare) case.
            must_read_tail = need_title or not cwd
            if must_read_tail:
                # Size from the open handle, never the cached scandir stat. A
                # transcript can rotate between enumeration and open, and a
                # stale larger size makes seek(-_TAIL_BYTES, SEEK_END) land
                # before the start of the file: OSError [Errno 22], swallowed
                # below as "unreadable", so the project silently disappeared
                # from the index and every session in it from the layout.
                size = os.fstat(fh.fileno()).st_size
                if size > _TAIL_BYTES:
                    fh.seek(-_TAIL_BYTES, os.SEEK_END)
                    tail = fh.read().decode("utf-8", errors="replace")
                    tail = tail.split("\n", 1)[1] if "\n" in tail else ""
                else:
                    fh.seek(0)
                    tail = fh.read().decode("utf-8", errors="replace")
                for obj in _iter_json_lines(tail, '"customTitle"' if cwd else ""):
                    if _str_field(obj, "customTitle"):
                        title = obj["customTitle"]  # last one wins
                    if not cwd and _str_field(obj, "cwd"):
                        cwd = obj["cwd"]
    except OSError:
        return None

    if not cwd:
        return None
    return TranscriptInfo(
        cwd=cwd, title=title, path=str(p), mtime=st.st_mtime, size=st.st_size
    )


def default_projects_dir() -> pathlib.Path:
    return pathlib.Path(agents_mod.CLAUDE.sessions_dir)


def transcript_index(projects_dir=None, need_title: bool = True) -> dict[str, TranscriptInfo]:
    """Newest transcript per project, keyed by normalized cwd.

    Uses scandir rather than glob+stat over a corpus of >1,000 files: on Windows
    a DirEntry's stat is served from the directory enumeration itself, so
    selecting the newest costs no syscalls, and the winner's stat is reused
    instead of being taken again.
    """
    root = pathlib.Path(projects_dir) if projects_dir else default_projects_dir()
    index: dict[str, TranscriptInfo] = {}
    if not root.is_dir():
        return index

    try:
        with os.scandir(root) as it:
            children = sorted(it, key=lambda e: e.name)
    except OSError:
        return index

    for child in children:
        if not child.is_dir():
            continue
        # Claude Code actively creates and rotates transcripts in these
        # directories, so a file can disappear between being listed and being
        # stat'ed — cover the whole selection, not just the listing.
        try:
            with os.scandir(child.path) as entries:
                transcripts = [
                    e for e in entries if e.name.endswith(".jsonl") and e.is_file()
                ]
            newest = max(transcripts, key=lambda e: e.stat().st_mtime, default=None)
            if newest is None:
                continue
            newest_stat = newest.stat()
        except OSError:
            continue

        info = read_transcript_info(
            newest.path, stat_result=newest_stat, need_title=need_title
        )
        if info is None:
            continue
        key = norm(info.cwd)
        prior = index.get(key)
        if prior is None or info.mtime > prior.mtime:
            index[key] = info
    return index


def title_to_cwd(index: dict[str, TranscriptInfo]) -> dict[str, str]:
    """Reverse map for resolving a tab title to a repo. Newest wins on collision.

    Keyed on the *raw* customTitle, deliberately, and that is sound because
    strip_glyph only removes spinner frames. A customTitle is what the user set
    via /title; the spinner decorates the terminal title, not the transcript.
    So the key and the stripped tab title agree, including for an emoji title -
    "🚀 svc" keys and resolves, idle and busy alike.

    Keying on the stripped title instead looks like a repair and is worse:
    stripping is not injective, so two repos titled "✳ api" and "🔧 api"
    collapse to one key and the loser's cwd is *discarded*, erasing a live repo
    from the layout, binding a tab to another session's pid, and letting
    teardown close a window whose session is still working. Measured, not
    theorised.

    Residual miss: a customTitle that itself begins with a spinner character
    ("✳ odd") keeps it here but loses it on the lookup side, so it falls
    through to the repos-root basename guess.
    """
    best: dict[str, TranscriptInfo] = {}
    for info in index.values():
        if not info.title:
            continue
        prior = best.get(info.title)
        if prior is None or info.mtime > prior.mtime:
            best[info.title] = info
    return {title: info.cwd for title, info in best.items()}
