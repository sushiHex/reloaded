"""Graceful shutdown: ask every live agent tab to quit, then close windows that
were entirely made up of sessions that exited cleanly.

How a tab is asked depends on which CLI is in it - `/exit` for Claude Code, an
interrupt for Codex. See agents.py; nothing else here differs by kind.

Mirrors capture.py's tab resolution (title -> live cwd) so `down` only ever
acts on tabs this tool already recognizes as agent sessions - the same scope as
capture and deploy. A window is only closed if every one of its tabs was a
recognized session and every one of them actually exited; a window with an
unrelated manual tab, or a holdout that didn't quit in time, is left open
rather than force-closed.

A tab does not close itself when its session ends: one this package launched
waits for an Enter to start it again (deploy.ended_prompt), and one started by
hand sits at its shell's prompt. So _close_if_emptied invokes the Close button of
each tab whose session it saw exit, which is what keeps a window with one
holdout from stranding the tabs that did exit. A tab's loop is told to close it
itself (_write_stop), so a window may be gone before the close below runs; see
is_wt_window.

Both the tab and the window close are governed by close_emptied, which
`restart` turns off: it is about to put a session back into the very tab and
window that are being emptied.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import NamedTuple

from . import agents, discover, tabs, win32
from .capture import resolve_tab
from .paths import norm, shell_marker, write_atomic

EXIT_TIMEOUT_SECONDS = 20.0
EXIT_POLL_SECONDS = 0.5
# If a session hasn't exited by this far into EXIT_TIMEOUT_SECONDS, resend
# the exit keystrokes once. Covers Claude Code's own /exit confirmation when
# background agents are still running for that session - a warning the
# first /exit alone does not satisfy, verified against the changelog
# ("Fixed /exit incorrectly warning about running background agents...").
EXIT_RETRY_AFTER_SECONDS = 6.0


class Target(NamedTuple):
    """One tab holding a live agent session, and how to reach it.

    A NamedTuple rather than a comment above a bare tuple. Every consumer used
    to unpack this positionally and throw away most of its fields, which
    reads as `for _t, cwd, _p, _i in ...` and says nothing about what was
    discarded or why.

    Everything here but the tab is one census entry: plan_down takes the pid,
    the kind and the start time together, so nothing downstream looks a
    session up again by its directory.
    """

    title: str
    cwd: str
    pid: int
    item: object  # the UIA TabItemControl; never touched outside tabs.py
    # Which CLI the session is, and so how it is asked to quit: the census's
    # answer for this pid, from the same walk that found it. Carried by the
    # target rather than looked up beside it by directory, where a lookup
    # that came back short fell back to Claude Code and typed `/exit` into
    # a Codex tab.
    agent: agents.Agent
    # When the session started, so the wait can tell it from a process later
    # handed its pid (discover.same_process).
    created: float


class Sent(NamedTuple):
    """What one attempt at asking a session to quit actually did.

    Two facts, and they were briefly one return value where a count doubled as
    a failure signal. That is the same mistake as a flag named after half of
    what it governs: a stub returning None then meant "could not reach the
    tab", and a real zero meant "the session had already gone", and nothing
    could tell them apart.

    And a third, for the same reason: zero keys from a session that was still
    running when its turn came is not one that had already gone. The Escape
    sent ahead of the keys answers a prompt that binds it to quitting - Claude
    Code's folder-trust dialog reads it as "No, exit" - and that session was
    reported as having gone on its own (#62).
    """

    reached: bool  # the tab was confirmed; False means nothing was typed
    keys: int      # how many quit keys actually went out
    alive: bool = False  # the session was running once its tab was reached


@dataclass
class WindowPlan:
    hwnd: int
    total_tabs: int
    targets: list[Target] = field(default_factory=list)


def targets(plans):
    """Every Target across every plan, in order.

    Lives beside WindowPlan rather than beside any one caller: several places
    walk a plan list this way, in both modules, and a plan's shape is this
    module's to know.
    """
    for plan in plans:
        yield from plan.targets


def plan_down(
    repos_root: str,
    *,
    census: discover.Census | None = None,
    title_map: dict[str, str] | None = None,
    only: list[str] | None = None,
    returning: set | None = None,
) -> list[WindowPlan]:
    """Every WT window with at least one live agent tab, and which of its tabs
    those are. Read-only: selects, types, and closes nothing.

    ``census``/``title_map`` let a caller that already computed them (restart,
    right after its own capture) pass them straight through instead of
    paying for the process walk and the transcript-corpus walk again.

    Each target's session is the census's: the one session in the tab's
    directory and window, of the kind its title mark names
    (agents.title_kind). Its pid, its kind - and so its quit keys - and its
    start time all come from that one entry. A tab no session fits holds none:
    one of another kind there is in another tab. A tab that more than one
    fits is left alone: two of its kind, or for a tab with no mark any two.
    Aimed at a guess, the quit keys reach one session while the
    wait watches another, and are typed again at the prompt the first left.

    The mark is the kind the tab was opened for. A different CLI typed at its
    ended-session prompt (deploy.ended_prompt) runs under the same mark, so
    where a directory runs two kinds the mark can still name the wrong
    session - the keys then match the session aimed at, not the tab (#78).

    ``only`` narrows the targets to those cwds — `restart <repo>` — and is
    compared through norm(), since it arrives from a typed argument while the
    cwds it matches came from psutil. It filters *targets*, never total_tabs:
    the untouched tabs still occupy their window, and execute_down relies on
    that count to decide the window is not empty enough to close.

    ``returning`` narrows them to those pids, and names what it leaves out:
    the sessions a full restart starts again (deploy.brought_back). Anything
    else it quit would be gone.
    """
    if census is None:
        census = discover.Census.of(discover.sessions())
    if title_map is None:
        title_map = discover.title_to_cwd(discover.transcript_index())
    live = census.live()
    wanted = {norm(c) for c in only} if only is not None else None

    # One session, one target, across the whole plan. Two tabs can carry the
    # same title and resolve to the same live session - seen for real, a window
    # holding two tabs both named `constructicon` behind one process. Undeduped
    # that types the quit keys twice for one session, and arms `restart`'s
    # marker twice with the second arming landing after the first was consumed.
    seen: set = set()
    # What has been said about a tab left alone, once however many are alike.
    said: set = set()

    def skip(name, cwd, why):
        if (norm(cwd), why) not in said:
            said.add((norm(cwd), why))
            print(f"    [warn] leaving the tab {name} alone  [{cwd}]: {why}")

    plans: list[WindowPlan] = []
    # Every window read before a tab is matched: see the check of `pid` below.
    for hwnd, items in list(tabs.windows()):
        targets = []
        for title, item in items:
            # An unnameable tab still counts toward total_tabs below, so the
            # window is correctly treated as holding something we did not
            # start. It can never resolve, and an empty title would otherwise
            # make the basename guess in resolve_tab test repos_root itself.
            if not title:
                continue
            resolved = resolve_tab(title, title_map, live, repos_root)
            if resolved is None:
                continue
            cwd, _low_confidence = resolved
            if wanted is not None and norm(cwd) not in wanted:
                continue
            # Named without its kind mark: the title is only ever printed.
            name, kind = agents.title_kind(title)
            fits = _sessions_fitting(census, cwd, kind, hwnd)
            if not fits:
                continue
            if len(fits) > 1:
                kinds = ", ".join(sorted(k for _p, k in fits))
                skip(name, cwd, f"{len(fits)} sessions there ({kinds}) could be the "
                     "one in it, and nothing says which. Quit it yourself.")
                continue
            [(pid, kind)] = fits
            # One that has ended since the census may have been in a window
            # that was left out (tabs.windows), being no agent there any more.
            # This tab would be closed as its own. Asked only of the one that
            # fits: an ended one beside another still leaves two tabs that
            # nothing tells apart.
            if (census.windows.get(pid) is None
                    and not discover.same_process(pid, census.started[pid])):
                continue
            if returning is not None and pid not in returning:
                skip(name, cwd, "this restart would not bring its session back.")
                continue
            # Deliberately NOT counted against total_tabs: a duplicate tab still
            # occupies the window, and execute_down relies on that count to know
            # the window still holds something.
            if pid in seen:
                print(f"    [warn] a second tab also resolves to {cwd} - acting "
                      "on the first only. Nothing connects a tab to a pid, so "
                      "which one this is cannot be established; if the wrong "
                      "session is left running, close the duplicate tab.")
                continue
            seen.add(pid)
            targets.append(Target(name, cwd, pid, item, agents.for_kind(kind),
                                  census.started[pid]))
        if targets:
            plans.append(WindowPlan(hwnd=hwnd, total_tabs=len(items), targets=targets))
    return plans


def _sessions_fitting(census, cwd: str, kind: str | None, hwnd: int) -> list:
    """(pid, kind) of every session a tab in window `hwnd`, resolved to `cwd`,
    could hold: those there of `kind`, or with no mark of any, whose window is
    this one or not known."""
    return [(pid, k) for pid, k in census.found.get(norm(cwd), [])
            if kind in (None, k) and census.windows.get(pid) in (None, hwnd)]


def _running(t: Target) -> bool:
    """Whether target `t`'s session is still running: its pid still names
    the process that started when the census saw it."""
    return discover.same_process(t.pid, t.created)


def _send_exit(hwnd: int, target: Target, *, dismiss_overlay: bool = True,
               before_send=None) -> "Sent":
    """Foreground `target`'s tab and type its agent's quit keys into it.

    Returns a `Sent`. `reached` False means the tab could not be confirmed and
    nothing was typed, so the caller must not assume the session was asked to
    quit. `keys` is how many of the quit keys actually went out, and zero is a
    real answer - with `alive`, whether the target was still running once its
    tab was reached, to tell one that had already gone from one that ended,
    or lost focus, before its first key.

    The keys are the target's own agent's: there is no default to fall back
    on. See tabs.send_quit_keystrokes for what dismiss_overlay controls.

    The target's pid is what makes stopping possible. Aim is proved once,
    before the first key, and the keys are more than a second apart - ample
    time for the session to end and for something else to take the screen.
    Three conditions are re-asked before every key, and any of them failing
    means the rest of the sequence would land somewhere it was never aimed:

    the session is still running - Codex quits on a single interrupt, so the
    second one has nothing left to interrupt;

    the tab is still the selected one inside its terminal;

    that terminal still has OS focus - which the tab's own selection says
    nothing about. A notification, another application, or the user clicking
    away moves focus while the tab stays exactly as selected as it was, and
    SendKeys follows focus rather than the element anyone named.
    """
    item = target.item
    if not tabs.select_tab(hwnd, item):
        return Sent(reached=False, keys=0)

    def still_needed() -> bool:
        return _running(target) and tabs.tab_is_selected(item) and win32.is_foreground(hwnd)

    # After the tab is focused, before anything is typed. `restart` arms its
    # marker here so a tab that could not be foregrounded is never armed: it
    # will never read the marker, and one left on disk would fire on the
    # user's next manual exit instead. Nor is a session that ended on its own
    # while its tab was being found: its loop has already looked for a marker.
    # It is also disk I/O between the proof and the typing, which is exactly
    # why the proof is re-asked below rather than trusted.
    alive = _running(target)
    if before_send is not None and alive:
        before_send()

    keys = tabs.send_quit_keystrokes(target.agent.quit_keys,
                                     dismiss_overlay=dismiss_overlay,
                                     still_needed=still_needed)
    return Sent(reached=True, keys=keys, alive=alive)


def execute_down(
    plans: list[WindowPlan],
    log=print,
    *,
    close_emptied: bool = True,
    before_exit=None,
) -> dict:
    """Send each planned tab its agent's quit keys, wait for each to actually
    end, then close each window whose tabs were all agent sessions and all
    exited.

    ``close_emptied=False`` skips every part of that clean-up, for
    `restart <repo>`: a restarted session comes back inside the very shell that
    is exiting, so both its tab and its window have to outlive the exit. A
    single-session window otherwise satisfies ``len(targets) == total_tabs``
    and gets WM_CLOSE'd out from under the tab that is about to reappear in it
    - and the tab itself gets closed by _close_if_emptied before anything can be
    typed into it.

    One flag, not two, because it is one fact: whether a session is coming back
    into these tabs. Naming it after only the window is what let the tab
    clean-up run during a restart unnoticed - the parameter said windows, so
    nobody looked for what else it governed.

    ``before_exit(cwd)`` runs once per target, after its tab is focused and
    before its keys are typed into it. Targets are handled serially with a
    wait of up to EXIT_TIMEOUT_SECONDS each, so work done here for target N
    would otherwise have to stay valid across every earlier target's wait —
    which is how `restart`'s marker TTL used to be a function of batch size
    rather than of one tab's exit.
    """
    exited: list[tuple[str, str]] = []
    timed_out: list[tuple[str, str]] = []
    closed: list[int] = []
    left_open: list[int] = []

    # Its tabs are being emptied for good, so each closes when its session
    # goes rather than waiting for an Enter that could start it again under
    # this teardown (deploy.ended_prompt). Each is written as its target's
    # turn comes - targets wait up to EXIT_TIMEOUT_SECONDS each, and one
    # written at the start would be stale by the eighth. Removed at the end: a
    # holdout that quits later is the user's, and gets the prompt.
    stops = []
    try:
        for plan in plans:
            gone = []
            for t in plan.targets:
                if close_emptied:
                    stops.append(_write_stop(t.pid))
                ended = _exit_one(plan.hwnd, t, log, before_exit)
                (exited if ended else timed_out).append((t.title, t.cwd))
                if ended:
                    gone.append(t)
            emptied = close_emptied and _close_if_emptied(plan, gone, log)
            (closed if emptied else left_open).append(plan.hwnd)
    finally:
        for stop in filter(None, stops):
            _remove_stop(stop)
    return {
        "exited": exited,
        "timed_out": timed_out,
        "closed": closed,
        "left_open": left_open,
    }


def _write_stop(pid: int):
    """Tell the loop in session `pid`'s tab to close it when the session goes
    (deploy.restart_loop): `stop` in its shell's own marker, over any restart
    left armed there. The marker written, or None.

    A hand-started shell gets one too: an earlier restart may have left the
    loop in it without its command line showing it, and in one that runs none
    nothing reads it. Not a loop of another version, which may take it for
    something else - a command to run, say."""
    try:
        shell = discover.shell_of(pid)
        if shell is None or shell.loop == discover.RETIRED:
            return None
        marker = shell_marker(shell.pid)
        write_atomic(marker, b"stop")
        return marker
    except Exception:
        return None


def _remove_stop(stop) -> None:
    """Remove a stop `_write_stop` left, at the end of the teardown: a
    holdout that quits later is the user's. Only while it still says `stop` -
    one rewritten since is someone's restart."""
    try:
        if stop.read_text(encoding="utf-8").strip() == "stop":
            stop.unlink()
    except OSError:
        pass


def _exit_one(hwnd: int, t: Target, log, before_exit) -> bool:
    """Ask one target's session to quit and wait for it to end: whether it
    did. Nothing is escalated, ever - a target that outlasts the wait is
    reported, not killed."""
    arm = None if before_exit is None else (lambda: before_exit(t.cwd))
    label = t.agent.quit_label
    sent = _send_exit(hwnd, t, before_send=arm)
    if not sent.reached:
        log(
            f"    [warn] could not bring window 0x{hwnd:X} to the "
            f"foreground - skipping {t.title!r} (exit it manually)"
        )
        return False

    # Targets are handled one at a time with a wait on each, so a session can
    # end on its own well before its turn. Saying "sent /exit" when no key
    # went out would describe something that did not happen, in the log a
    # user reads to decide whether to go looking - and so would saying it had
    # gone on its own when it was there for its turn.
    if sent.keys:
        log(f"    sent {label} -> {t.title}  [{t.cwd}]")
    elif not sent.alive:
        log(f"    {t.title} had already gone  [{t.cwd}]")
    elif not _running(t):
        log(f"    {t.title} ended before {label} was typed - the Escape sent "
            f"first can answer a prompt, such as a folder-trust dialog  [{t.cwd}]")
    else:
        log(f"    {t.title} lost focus before {label} was typed  [{t.cwd}]")

    # Polls the one process rather than re-walking every process on every
    # tick - real, avoidable cost across dozens of tabs - and polls it by
    # identity, so a pid Windows hands to something else reads as the
    # session gone rather than as a session that never exits.
    start = time.time()
    deadline = start + EXIT_TIMEOUT_SECONDS
    retry_at = start + EXIT_RETRY_AFTER_SECONDS
    retried = False
    while _running(t):
        now = time.time()
        if now >= deadline:
            # Nothing is escalated here, ever. This package types and waits;
            # it does not kill. So a target that outlasts the timeout is
            # almost always one whose keystrokes went somewhere that
            # swallowed them - a confirmation, a permission prompt, a mode
            # where the quit chord means something else. reloaded cannot read
            # that screen, and guessing at an answer to type into an unknown
            # prompt is how a package like this does real damage. Point at
            # the tab instead.
            log(f"    [warn] {t.title} did not exit within "
                f"{EXIT_TIMEOUT_SECONDS:.0f}s - look at that tab, it "
                "may be waiting on a prompt that ate the keys")
            return False
        if not retried and now >= retry_at:
            retried = True
            # dismiss_overlay=False: Escape would cancel rather than answer
            # Claude Code's background-agent /exit confirmation - the exact
            # thing this resend exists to get past. See
            # tabs.send_quit_keystrokes.
            resent = _send_exit(hwnd, t, dismiss_overlay=False)
            # `keys` as well as `reached`: a zero with the tab reached is the
            # session ending mid-resend, which the enclosing loop is about to
            # notice. "Resending" would describe keys that never went out.
            if resent.reached and resent.keys:
                log(f"    {t.title} still running after "
                    f"{EXIT_RETRY_AFTER_SECONDS:.0f}s - resending {label}")
            elif not resent.reached:
                log(f"    [warn] could not bring window 0x{hwnd:X} to the "
                    f"foreground to resend {label} -> {t.title!r}")
        time.sleep(EXIT_POLL_SECONDS)
    return True


def _close_if_emptied(plan: WindowPlan, gone: list[Target], log) -> bool:
    """Close what `plan`'s window no longer needs, once its targets have been
    asked: the tabs of the sessions in `gone`, and the window itself when
    every tab in it was a target and every target is gone. Whether the window
    is closed now - False leaves it open."""
    # A tab running the loop closes itself, told to by _write_stop. One
    # started by hand does not - its shell is a plain interactive prompt - so
    # `down` used to leave a dead tab where a session had been. Closed through
    # the tab's own button rather than by typing at it, so it cannot reach a
    # neighbour; WM_CLOSE would take the window's live sessions with it.
    # close_tab reports False for an element that has already gone.
    for t in gone:
        if tabs.close_tab(t.item):
            log(f"    closed the empty tab left by {t.title}")

    every_tab_ours = len(plan.targets) == plan.total_tabs
    if len(gone) != len(plan.targets):
        return False
    if not every_tab_ours:
        log(f"    left window 0x{plan.hwnd:X} open - it has tabs this "
            "teardown did not touch")
        return False
    # An unreadable window is no evidence that something is in it, but an
    # agent under one of its shells is. Not known is no reason to keep it: that
    # is the answer for a window whose shells have all gone, an emptied one.
    if tabs.tab_count(plan.hwnd) or discover.agent_in(plan.hwnd):
        # total_tabs was counted when the plan was built, and teardown can
        # spend EXIT_TIMEOUT_SECONDS on every target since. A tab opened in
        # that window in the meantime - by the user, by `reloaded open`, by a
        # concurrent `up` - is in neither `targets` nor `total_tabs`, and
        # WM_CLOSE would take it and its session with the window. Every tab
        # this teardown accounted for has closed itself or been closed by
        # the loop above, so anything still there is something else.
        log(f"    [warn] window 0x{plan.hwnd:X} gained a tab during "
            "teardown - leaving it open rather than closing over it")
        return False

    if win32.close_window(plan.hwnd):
        log(f"    closed window 0x{plan.hwnd:X}")
        return True
    if not win32.is_wt_window(plan.hwnd):
        # Its tabs closed - by the loop above, or by themselves at the stop -
        # and the last one took the window with it, so there was nothing left
        # for WM_CLOSE to reach.
        # Racing us to the same outcome is success, not a failure to report.
        log(f"    window 0x{plan.hwnd:X} closed itself")
        return True
    log(f"    [warn] could not close window 0x{plan.hwnd:X}")
    return False
