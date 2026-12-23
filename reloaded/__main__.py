"""Reloaded CLI."""
from __future__ import annotations

import argparse
import math
from collections import Counter
import os
import pathlib
import sys
import time
from dataclasses import dataclass, field

from . import agents as agents_mod
from . import capture as capture_mod
from . import deploy as deploy_mod
from . import discover as discover_mod
from . import editor as editor_mod
from . import layout as layout_mod
from . import parked as parked_mod
from . import readiness as readiness_mod
from . import refusal as refusal_mod
from . import relaunch as relaunch_mod
from . import tabs as tabs_mod
from . import tasks as tasks_mod
from . import teardown as teardown_mod
from . import transcript as transcript_mod
from . import win32 as win32_mod
from .paths import (
    layout_path,
    log_path,
    norm,
    resolve_repo,
    restart_marker_dir,
    shell_marker,
    stamped,
    tab_title,
    write_atomic,
)

DEFAULT_REPOS_ROOT = os.path.join(os.path.expanduser("~"), "repos")


def _configure_stdout() -> None:
    # Windows consoles default to a legacy codepage that cannot encode the
    # glyphs in session titles.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _report_uia_unavailable(exc: tabs_mod.UIAUnavailable) -> int:
    print(f"[reloaded] {exc}")
    print(tabs_mod.install_hint())
    return 1


def _print_window_tree(lo) -> None:
    for w in lo.windows:
        print(f"  {layout_mod.window_header(w)}")
        for t in w.tabs:
            print(f"    - {t.title}{layout_mod.tab_flags(t)}")


def _print_capture_summary(lo, path) -> None:
    total = sum(len(w.tabs) for w in lo.windows)
    print(f"Captured {len(lo.windows)} window(s), {total} session(s) -> {path}")
    _print_window_tree(lo)


def _print_down_result(result: dict, *, timed_out_note: str = "") -> None:
    print(
        f"Exited {len(result['exited'])} session(s); "
        f"closed {len(result['closed'])} window(s)."
    )
    if result["timed_out"]:
        print(f"[warn] {len(result['timed_out'])} session(s) did not exit in time{timed_out_note}:")
        for title, cwd in result["timed_out"]:
            print(f"    - {title}  [{cwd}]")
    if result["left_open"]:
        print(f"{len(result['left_open'])} window(s) left open (see warnings above).")


def _announce_quit(plans) -> None:
    """Name the keystrokes about to be sent.

    Named rather than assumed: half these tabs may be quit with an interrupt
    rather than `/exit`, and this line is the user's only record of what the
    command did to their desktop. Each target carries its agent, so what is
    named is what `execute_down` sends.

    Says nothing when there is nothing to send. `cmd_restart` reaches here
    through a `plan_down` separate from its capture, so a window that closed in
    between leaves a non-empty layout and an empty plan - which used to print
    "Sending  to 0 session(s)", an empty label list and a threat to steal focus
    for no reason.
    """
    labels = sorted({t.agent.quit_label for t in teardown_mod.targets(plans)})
    if not labels:
        return
    total = sum(len(p.targets) for p in plans)
    print(f"\nSending {' / '.join(labels)} to {total} session(s) — "
          "this will steal keyboard focus...")


def _restore_in_flight(args) -> bool:
    """Whether a restore is still starting its sessions, reported.

    A restore still staggering its launches has tabs whose agents have not
    started, and a session that has not started is absent from `live` - which
    is indistinguishable from one the user closed. The shrinkage guard cannot
    tell those apart, so the capture must not be taken at all rather than taken
    and second-guessed.
    """
    left = deploy_mod.restoring_for()
    if not left or getattr(args, "force", False):
        return False

    # Rounded up: "0s left" while refusing reads as a contradiction.
    message = (f"[reloaded] a restore is still starting "
               f"({math.ceil(left)}s left) — not overwriting the layout")
    _record(message)
    print(message)
    print("    Sessions that have not started yet read as closed, and a "
          "capture now would drop them.")
    print("    It resolves itself; pass --force to capture anyway.")
    return True


def _saved_layout(path):
    """The layout on disk, or None when there is no readable one.

    An unreadable layout reads as empty rather than raising: this only exists
    to describe a change afterwards, and a save must not fail because the file
    it is about to replace could not be parsed.
    """
    try:
        return layout_mod.load(path)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _report_layout_change(before, after, layout: str, writer: str) -> None:
    """Record what this save did to the saved layout, and say so if it took
    something away.

    Recorded whenever a tab is gained or lost, or launches differently, or a
    window's tabs change order - a restore that comes back in the wrong order
    otherwise leaves no trace of which order was saved (#80); printed only
    for losses. A gain is already visible in the summary below it
    and needs no warning. A loss is the surprising half, and the console said
    nothing about it at all - a user watching three repos vanish saw
    "Captured 4 window(s)" and nothing else.

    Silent when nothing of that changed, which is almost every run: the
    reconcile fires every five minutes forever, and 288 lines a day of "same
    as last time" is a log nobody skims - the same as having none, which is
    the thing being fixed.

    Per tab and kind (layout.tab_changes), with full paths, the layout's name
    and what wrote it. This line exists to be read months later by someone
    asking which sessions went missing: a directory-level line could not show
    one of two tabs in a directory going, and two checkouts can share a name.
    """
    lost, gained, changed = layout_mod.tab_changes(before, after)
    moved = layout_mod.reordered(before, after)
    if not (lost or gained or changed or moved):
        return

    def tabs(keys):
        return ", ".join(f"{kind} {cwd}" for cwd, kind in keys)

    def launch(command):
        return f"`{command}`" if command else "(default)"

    parts = []
    if lost:
        parts.append(f"lost {len(lost)} ({tabs(lost)})")
    if gained:
        parts.append(f"gained {len(gained)} ({tabs(gained)})")
    if changed:
        parts.append(f"changed the command of {len(changed)} (" + "; ".join(
            f"{kind} {cwd}: {launch(a)} -> {launch(b)}"
            for (cwd, kind), a, b in changed) + ")")
    if moved:
        parts.append(f"reordered {len(moved)} window(s) (" + "; ".join(
            ", ".join(f"{kind} {os.path.basename(cwd)}" for cwd, kind in keys)
            for keys in moved) + ")")
    _record(f"[reloaded] layout {layout} {' and '.join(parts)} [{writer}]")

    if lost:
        print(f"[reloaded] dropped {len(lost)} tab(s) from the layout:")
        for cwd, kind in lost:
            print(f"    - {cwd} ({kind})")


def _save_layout(lo, path, layout: str, writer: str) -> None:
    """Write `lo` over the saved layout and record what that changed. Every
    writer goes through here, so none of them can change what comes back
    without the log hearing of it."""
    before = _saved_layout(path)
    layout_mod.save(lo, path)
    _report_layout_change(before, lo, layout, writer)


def _save_capture(lo, path, args, writer: str = "capture") -> None:
    """A capture's save, which also ends any refusal the log is tracking."""
    _save_layout(lo, path, args.layout, writer)
    refusal_mod.saved(args.layout, _record,
                      forced=bool(getattr(args, "force", False)))


def _capture_layout(args):
    """Load the previous layout (if any) and capture the current live
    arrangement. Returns (Layout, path, census, title_map) - the last two are
    the raw discovery snapshot capture_live used, so a caller doing more
    work against the same live state (the shrinkage guard, restart's teardown
    plan) can reuse it instead of re-scanning. Raises UIAUnavailable; callers
    report it via _report_uia_unavailable.

    One process walk per capture: `sessions()`, which placing the tabs needs
    anyway, and the census is its view. The capture, the guard and the
    teardown plan each walked the machine before.
    """
    path = layout_path(args.layout)
    # Load the existing layout first so pinned tabs survive the reconcile.
    previous = layout_mod.load(path) if path.exists() else None
    found = discover_mod.sessions()
    census = discover_mod.Census.of(found)
    title_map = discover_mod.title_to_cwd(discover_mod.transcript_index())
    lo = capture_mod.capture_live(args.repos_root, previous, live=census.live(),
                                  title_map=title_map, sessions=found)
    return lo, path, census, title_map


def cmd_capture(args) -> int:
    # First, before the UIA tab scan and the transcript walk below. A capture
    # taken inside a restore is going to be discarded anyway, and driving a
    # per-window tab scan against Windows Terminal while it is creating
    # thirteen tabs is the condition `_capture_shrinkage` blames for its own
    # failure mode.
    if _restore_in_flight(args):
        return 1

    try:
        lo, path, census, _title_map = _capture_layout(args)
    except tabs_mod.UIAUnavailable as exc:
        # Printed only, this was silent under pyw on every reconcile.
        refusal_mod.note(args.layout,
                         f"[reloaded] capture could not read tabs: {exc}", _record)
        return _report_uia_unavailable(exc)

    # capture runs every 5 minutes forever via the reconcile task — cheap,
    # regular hook to keep stale .torn backups from accumulating on a machine
    # that crashes periodically.
    pruned = transcript_mod.prune_torn_backups(discover_mod.default_projects_dir())
    if pruned:
        print(f"[reloaded] pruned {len(pruned)} stale .torn backup(s)")

    unresolved = _unresolved_live_repos(lo, census.live())
    if not lo.windows:
        if unresolved:
            # Every tab unreadable is the same failed read as some tabs
            # unreadable, only total - and it returned here, before the
            # shrinkage guard, so it was the one case the log never heard of.
            # Nothing found and nothing running is not a refusal at all.
            refusal_mod.note(
                args.layout,
                f"[reloaded] captured nothing, though {len(unresolved)} "
                f"repo(s) have a running session — {', '.join(unresolved)}",
                _record)
        print("No agent sessions found — nothing captured, existing layout untouched.")
        return 1

    if unresolved:
        print(
            f"[reloaded] {len(unresolved)} running session(s) did not match any tab: "
            + ", ".join(unresolved[:6])
        )
        print(
            "    Usually a title this build does not recognise — if Claude Code "
            "changed its spinner, add the range to discover._SPINNER_RANGES."
        )

    if _refused_for_shrinkage(
        lo, path, census, args,
        cost="Saving now would drop them from `up`.",
        escape="Re-run once they read cleanly, or pass --force to accept it.",
    ):
        return 1

    # Again, here. The entrance check was seconds ago, and the scans between
    # then and now are exactly where a logon restore starts - an `up` that
    # began inside them wrote its marker after that check passed, and this
    # snapshot was taken while its sessions were still coming up.
    if _restore_in_flight(args):
        return 1

    _save_capture(lo, path, args)
    _print_capture_summary(lo, path)
    return 0


def _unresolved_live_repos(fresh, live) -> list[str]:
    """Running sessions that no captured tab accounts for.

    strip_glyph only removes spinner frames it recognises, so an unfamiliar one
    stays attached, the title matches neither the transcript map nor a repo
    basename, and the tab is dropped. That is the safe failure - far better
    than stripping any symbol and acting on someone else's tab - but it is
    invisible, which is how the previous stale frame list went unnoticed for
    long enough to overwrite a good layout. Naming the sessions turns a silent
    drop into something a person can act on.
    """
    captured = {norm(t.cwd) for w in fresh.windows for t in w.tabs}
    return sorted(
        tab_title(cwd)
        for cwd in live
        if norm(cwd) not in captured
    )


def _capture_shrinkage(fresh, path, census) -> str:
    """Describe sessions the saved layout has that this capture lost *while
    they were still running*. Returns "" when there are none.

    Only total loss was guarded before, but partial loss is the common case and
    the damaging one: `tabs.list_tab_items` degrades a per-window UIA timeout to
    an empty list, `capture_live` leaves that window out entirely, and the 5-minute
    reconcile writes the result over a layout that was correct. Nothing says so
    on screen - that warning goes to a stderr with no destination under pythonw.

    Keyed on liveness, not on counts. A session the user deliberately closed is
    *supposed* to leave the layout, and a plain size comparison would refuse
    that shrink forever, wedging the reconcile task against a layout that can
    only ever grow. A repo that is still in `live` but absent from the capture
    is the opposite: it did not go anywhere, so the capture failed to see it.

    `census` is the capture's own (_capture_layout), so a capture that kept
    every saved session costs no second walk. One that dropped a saved tab is
    judged again against a walk of its own: a session whose process could not
    be read during the capture's walk is missing from the capture *and* its
    census, and judged by that census alone it would read as closed and be
    saved away.
    """
    try:
        previous = layout_mod.load(path)
    except Exception:
        return ""
    if previous is None or not previous.windows:
        return ""

    # Per session, not per directory: a capture that kept a directory's Claude
    # tab and lost its Codex one has still lost a session. The fresh layout's
    # tabs claim the live sessions first; a saved tab is lost if it still
    # finds one of its own unclaimed.
    # Counted, not a set: two saved Claude tabs in one directory need two
    # captured to be matched.
    held = parked_mod.by_key(parked_mod.load_all())

    def lost_against(running, live) -> tuple[list, bool]:
        """The saved tabs' directories still running in `running` but missing
        from the capture, and whether any saved tab went uncaptured at all."""
        unclaimed = Counter(running)
        captured = Counter()
        # A parked tab answers to no live session (parked.py): counted, it
        # would stand in for a live sibling of its directory and kind that
        # this capture lost.
        for w in fresh.windows:
            for t in w.tabs:
                if t.parked:
                    continue
                discover_mod.claim_running(unclaimed, live, t.cwd, t.agent)
                captured[layout_mod.session_key(t)] += 1
        lost_cwds, dropped = set(), False
        # Saved parked and parked still: one taken back since is a session
        # again, and a live sibling of its directory and kind was never parked.
        for w in previous.windows:
            for t in w.tabs:
                key = layout_mod.session_key(t)
                if t.parked and key in held:
                    continue
                if captured[key] > 0:
                    captured[key] -= 1
                    continue
                dropped = True
                if discover_mod.claim_running(unclaimed, live, t.cwd, t.agent):
                    lost_cwds.add(t.cwd)
        return sorted(lost_cwds), dropped

    lost, dropped = lost_against(census.running(), census.live())
    if not lost and dropped:
        # Its directory fallback read from the same walk, not the capture's.
        again = discover_mod.running()
        lost, _ = lost_against(again, {cwd: 0 for cwd, _kind in again})
    if not lost:
        return ""

    names = ", ".join(tab_title(c) for c in lost[:6])
    if len(lost) > 6:
        names += f" (+{len(lost) - 6} more)"
    return f"{len(lost)} running session(s) missing from this capture — {names}"


# Past this, the log is moved to `reloaded.log.1` (replacing the last one) and
# started again. Nothing else ever trims it, and a month of a real machine's
# log is about 50 KB, so this is years of history kept, not a budget.
LOG_MAX_BYTES = 1024 * 1024


def _append(line: str) -> bool:
    """Write one line to the log; whether it landed."""
    path = log_path()
    try:
        if path.stat().st_size > LOG_MAX_BYTES:
            path.replace(path.with_name(path.name + ".1"))
    except OSError:
        # Missing, or held open by a relaunch helper (which writes to it
        # directly, so it cannot rotate it). The next write tries again.
        pass
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return True
    except OSError:
        # Losing a log line must never fail the run that produced it.
        return False


def _record(message: str) -> bool:
    """Append one timestamped line to the log, without printing it.

    Separate from `_log` because the two answer different questions. `_log` is
    run output, written to the file only when an unattended run has nowhere
    else to send it. This is an audit line about the user's saved state, and
    that is worth keeping whether or not a console was attached.
    """
    return _append(stamped(message))


def _refused_for_shrinkage(lo, path, census, args, *, cost: str, escape: str) -> bool:
    """Whether this capture drops sessions that are still running, reported.

    One decision with one cause, so one implementation. `tabs.list_tab_items`
    degrades a per-window UIA timeout to an empty list, `build_layout` drops
    that window entirely, and what looks like a capture is a failed read. Both
    `capture` and a full `restart` take that same fresh capture and write it
    over the saved layout, so both have the same reason to stop.

    Two sentences differ, and they are the two the caller alone knows. `cost`
    is what proceeding takes from you. `escape` is what to do instead - which
    is not a detail: for `capture` the only way past is `--force`, while a
    restart has a safe door (`restart <repo>` takes no capture at all), and a
    message that named `--force` as the sole option would be funnelling the
    user into the outcome this check exists to prevent.

    A dry run says "would refuse" and records nothing: a preview must leave
    nothing behind, and the log is something behind.
    """
    shrink = _capture_shrinkage(lo, path, census)
    if not shrink or getattr(args, "force", False):
        return False

    dry = getattr(args, "dry_run", False)
    if not dry:
        # The record matters most for `capture`, which the reconcile runs
        # unattended with nowhere to print; a restart is always interactive and
        # gets the line anyway, because what changed about the saved layout is
        # worth the same entry whoever was watching. Once, though: the same
        # refusal again is only a periodic "still" (see refusal.py).
        refusal_mod.note(args.layout,
                         f"[reloaded] refused to overwrite the layout: {shrink}",
                         _record)
    print(f"[reloaded] {'would refuse' if dry else 'refusing'} to overwrite "
          f"the layout: {shrink}")
    print(
        "    Those sessions are still running, so this capture failed to read "
        "them (a UIA timeout, or a window still starting) rather than them "
        f"having gone away. {cost}"
    )
    print(f"    {escape}")
    return True


def _log(message: str) -> None:
    # One clock read, not two. Building the printed line and the written line
    # from separate `now()` calls lets them disagree by a second whenever the
    # write lands across a tick, and lining console up against log is the whole
    # reason anyone reads both for the same run.
    line = stamped(message)
    print(line)
    _append(line)


def _transcript_sizes(index) -> dict[str, int]:
    return {norm(info.cwd): info.size for info in index.values()}


def _reporter(args):
    """Where this run's output goes, decided once instead of at every message.

    An unattended run is started by Task Scheduler under pythonw, where stdout
    has no destination at all - so anything printed there is simply lost, and
    choosing between `print` and `_log` is a correctness question rather than a
    formatting one. That choice was being made four separate times in one
    function, and the last of them left its detail lines on bare `print`: which
    repos failed to start, and the explanation of Codex's trust prompt, were
    invisible in exactly the run nobody is watching.

    `blank` asks for a separating line, which only the console gets. A
    timestamped empty line is litter in a log file.
    """
    def say(message: str, *, blank: bool = False) -> None:
        if args.unattended:
            _log(message)
            return
        if blank:
            print()
        print(message)

    return say


def _deploy_layout(lo, args) -> int:
    """Deploy an already-loaded Layout: plan, print, repair torn transcripts,
    launch, and place. Shared by `up` (loads the saved layout from disk) and
    `restart` (deploys a layout it just captured in the same run)."""
    say = _reporter(args)
    live = discover_mod.live_sessions()
    monitors = win32_mod.list_monitors()
    # Built once and reused by both the size guard and the torn-tail repair —
    # this scan walks every transcript on the machine.
    index = discover_mod.transcript_index(need_title=False)
    plan = deploy_mod.plan_deploy(lo, live, monitors, _transcript_sizes(index),
                                  running=discover_mod.running())

    if not plan:
        total = sum(len(w.tabs) for w in lo.windows)
        say(f"All {total} session(s) already running — nothing to do.")
        return 0

    for entry in plan:
        x, y, w, h = entry.rect
        say(f"window {entry.id}  ({x},{y} {w}x{h}, {entry.state})")
        for tab, delay in zip(entry.tabs, entry.delays):
            say(f"    +{delay:>3}s  {tab.title}  [{tab.cwd}]"
                + ("  (parked: opens waiting)" if tab.parked else ""))
        for tab in entry.skipped:
            say(f"      --   {tab.title}  (already running)")
        for tab in entry.missing:
            say(f"      --   {tab.title}  [warn] directory not found: {tab.cwd}")
        if args.dry_run:
            say("    argv: " + " ".join(repr(a) for a in entry.argv))
            if entry.rest_argv:
                say("    then, once placed: "
                    + " ".join(repr(a) for a in entry.rest_argv))

    if args.dry_run:
        # `--dry-run` and `--unattended` are independent flags, so they can be
        # combined - and then the preview, which is the entire output of that
        # run, went to a console that does not exist.
        say("Dry run — nothing launched.", blank=True)
        return 0

    # Repair before launching; reporting lives here, where the rest of the
    # user-facing output does.
    for transcript_path, outcome in transcript_mod.repair_all(
        deploy_mod.transcripts_to_repair(plan, index)
    ):
        if isinstance(outcome, OSError):
            say(f"[warn] could not repair {transcript_path}: {outcome}")
        elif outcome:
            say(f"[reloaded] repaired torn transcript: {transcript_path}")

    started_at = time.monotonic()
    results = deploy_mod.execute(plan)
    failures = 0
    for r in results:
        if r.hwnd is None:
            say(f"[warn] window {r.window_id}: could not identify the new "
                "window; geometry not applied")
            failures += 1
        elif not r.placed:
            say(f"[warn] window {r.window_id}: launched but geometry could "
                f"not be applied — {r.why}" if r.why else
                f"[warn] window {r.window_id}: launched but geometry could "
                "not be applied")
            failures += 1
    unopened = 0
    for entry, r in zip(plan, results):
        if r.rest_error:
            unopened += len(entry.tabs) - 1
            say(f"[warn] window {r.window_id}: its other "
                f"{len(entry.tabs) - 1} tab(s) could not be opened — "
                f"{r.rest_error}")
            failures += 1
    launched = sum(len(e.tabs) for e in plan) - unopened
    # A parked tab opens waiting: a tab, not a session.
    waiting = sum(t.parked for e in plan for t in e.tabs)
    say(f"Launched {launched - waiting} session(s) in {len(plan)} window(s)"
        + (f", and reopened {waiting} parked tab(s) waiting." if waiting else "."),
        blank=True)

    elapsed = time.monotonic() - started_at
    silent = _never_started(plan, results, discover_mod.live_sessions(), elapsed)
    if silent:
        say(f"[reloaded] {len(silent)} tab(s) opened but no session started:",
            blank=True)
        for cwd in silent[:6]:
            say(f"    - {cwd}")
        say("    Codex asks whether to trust a directory it has not seen")
        say("    before it starts. Answer it in the tab - this tool will not")
        say("    answer a security question on your behalf.")

    pending = _still_starting(plan, results, elapsed)
    if pending:
        last = max(d for entry in plan for d in entry.delays)
        say(f"[reloaded] {len(pending)} session(s) still starting; the last "
            f"begins {last}s in.", blank=True)
        say("    `reloaded status` afterwards shows any that did not come up.")

    return 1 if failures else 0


def _never_started(plan, results, live, elapsed: float) -> list[str]:
    """Tabs THIS deploy opened whose turn has come and gone without a session.

    `elapsed` is how long ago the launches were spawned, and it is the whole
    point. The stagger is a `Start-Sleep` inside each launched shell, not
    something `execute` waits out, so a tab scheduled at +44s has not been
    asked to do anything when `execute` returns. Judging it then reported 12
    of 13 tabs as failed five seconds into a forty-eight second start, under
    an explanation about a Codex trust prompt that had not been shown yet.

    Usually Codex asking whether to trust a directory it has not seen: the tab
    opens, the prompt waits, and no session ever appears. Reported rather than
    answered - it is a security question, and a launcher has no business
    clicking through one for the user.

    Not Codex-specific. A session that failed to start for any reason is worth
    naming, because the tab looks perfectly healthy either way.

    Scoped to the plan, not to the whole layout. Taking the layout meant a repo
    whose directory is missing - which plan_deploy had already skipped and
    reported as missing, correctly - came back here as "opened but no session
    started", under an explanation about a trust prompt that had nothing to do
    with it. A tab that was never opened cannot have failed to start.
    """
    return [
        t.cwd
        for t, delay, spawned_at in _spawn_offsets(plan, results)
        if not t.parked  # opened waiting, on purpose
        and spawned_at is not None
        and spawned_at + delay + deploy_mod.SESSION_START_ALLOWANCE <= elapsed
        and norm(t.cwd) not in live
    ]


def _spawn_offsets(plan, results):
    """Each opened tab, with its delay and when its `wt` was actually spawned.

    A window's first tab comes from the call that made the window, its others
    from the one that added them once it was placed (deploy.wt_argvs) - each
    tab is timed from its own. A window whose HWND was never identified has
    no spawn time for its first tab, and that tab has had no turn to miss -
    blaming it would be blaming it for the window's failure, which is
    reported separately and by name. Tabs whose `wt` could not be spawned at
    all were never opened, and are left out; that too is reported by name.
    """
    out = []
    for entry, result in zip(plan, results):
        for i, (tab, delay) in enumerate(zip(entry.tabs, entry.delays)):
            if i == 0 or not entry.rest_argv:
                out.append((tab, delay, result.spawned_at))
            elif not result.rest_error:
                out.append((tab, delay, result.rest_spawned_at))
    return out


def _still_starting(plan, results, elapsed: float) -> list[str]:
    """Tabs whose launch delay has not run out yet.

    Named because the alternative is silence: a restore that launched thirteen
    sessions and reported nothing about twelve of them reads as one that did
    nothing.
    """
    return [
        t.cwd
        for t, delay, spawned_at in _spawn_offsets(plan, results)
        if not t.parked
        and (spawned_at is None
             or spawned_at + delay + deploy_mod.SESSION_START_ALLOWANCE > elapsed)
    ]


def cmd_up(args) -> int:
    say = _reporter(args)
    path = layout_path(args.layout)
    if not path.exists():
        # Through the reporter, not print. This is the first thing a logon
        # deploy can fail on and the least visible: under pythonw there is no
        # console, so the whole run said nothing at all about why it restored
        # nothing.
        say(f"No layout at {path}. Run `reloaded capture` first.")
        return 1

    try:
        lo = layout_mod.load(path)
    except Exception as exc:
        # A layout torn by a crash, or half-written by a concurrent save. The
        # traceback would reach the top-level handler, but naming the file is
        # what makes it actionable.
        say(f"[reloaded] could not read the layout at {path}: {exc}")
        return 1

    if args.unattended:
        ready, reason = readiness_mod.wait_for_ready(lo)
        _log(f"readiness: {reason}")
        if not ready:
            _log("proceeding anyway — windows will be clamped onto available monitors")

        # One-shot, not part of the retry loop above (an old WT will not
        # become new by waiting) — only worth the ~3s PowerShell round trip
        # for the unattended path, where nobody is watching it happen live.
        wt_ok, wt_detail = readiness_mod.check_wt_version()
        if not wt_ok:
            _log(f"[warn] {wt_detail} — window placement may not work correctly")

        if not args.dry_run:
            # Until `execute` marks the restore itself: a reconcile in this
            # wait would save a desktop whose tabs are not open yet.
            deploy_mod.hold_captures(readiness_mod.UPDATE_WAIT_SECONDS
                                     + deploy_mod.RESTORE_GRACE_SECONDS)
            readiness_mod.update_agents(lo, discover_mod.running, _log)

    return _deploy_layout(lo, args)


# How long to wait for a restarted session to reappear before concluding its
# tab closed instead of relaunching. live_sessions() matches on process name
# and cwd, so a session counts the moment claude.exe exists - well before it
# has finished reading a large transcript. This is a wait for a spawn, not for
# a startup.
RELAUNCH_WAIT_SECONDS = 20.0
# A sweep of every process per tick, which teardown's own polling
# loop avoids precisely because it is "real, avoidable cost". It cannot be
# avoided here - the pid being waited for does not exist yet, so there is
# nothing cheaper to poll - so the tick is kept coarse instead. Nobody
# restarting a session needs the answer a quarter-second sooner.
RELAUNCH_POLL_SECONDS = 1.0
# How long a relaunched pid has to stay the session at its directory before it
# counts. A relaunch can start and die at once: Claude Code's `--continue`
# with nothing to continue exits 1 about two seconds in (measured, 2.1.296),
# and the tab's fallback starts another (agents.nothing_to_resume).
RELAUNCH_SETTLE_SECONDS = 5.0


@dataclass(frozen=True)
class _Restarting:
    """One session `restart <repo>` is putting back.

    Every field is read while that session is still running, because once
    teardown has finished there is nothing left to read: the pid is gone,
    psutil raises, and each lookup quietly falls back to a default. For Codex
    that default disables the sandbox. Snapshotting is not an optimisation
    here, it is the only correct order to ask the questions in.

    One record rather than the four dictionaries keyed by cwd this replaced.
    Those cost nine `.get(norm(cwd), default)` lookups, wrote the same two
    defaults twice each, and let three call sites hand a Codex tab Claude's
    launch command by forgetting an optional argument.
    """

    # Where to type: the window, and the tab element inside it.
    hwnd: int
    item: object
    # What was running there.
    cwd: str
    pid: int
    # WHAT ITS TAB RUNS: which loop, or none (discover.loop_version). A
    # different question from `agent`, and conflating the two sends a Codex
    # tab `/exit`.
    loop: str
    # WHICH CLI it is. Decides how it is asked to quit, and what comes back.
    agent: str
    # The exact command line it was running. Empty means the kind's default,
    # which is the outcome this whole record exists to avoid arriving at by
    # accident.
    command: str
    size_bytes: int
    # The shell it runs in (discover.shell_of), which its restart request is
    # addressed to and a hand-started one is brought back into. None when it
    # could not be read, which refuses the restart before anything quits.
    shell: discover_mod.Shell | None = None

    @property
    def key(self) -> str:
        """Its normalized cwd, which is how every map around it is keyed."""
        return norm(self.cwd)

    @property
    def marker(self) -> pathlib.Path:
        """Where its restart request goes, and the only file it may delete:
        its shell's own marker, whatever that shell runs."""
        return shell_marker(self.shell.pid if self.shell else 0)


def _launch_single_tab(s: _Restarting) -> None:
    """Open `s` as a new tab via `wt -w 0`.

    Reached only as `restart <repo>`'s fallback, when the tab closed instead of
    relaunching in place. Placement is genuinely best-effort and the caller
    must not promise otherwise: `-w 0` means Windows Terminal's *most recently
    used* window, which is usually the one teardown just brought forward, but
    is not the same thing as a captured HWND. If the original window closed
    with its last tab, the session lands in whichever WT window is MRU, or in a
    brand-new one if none exists. Either way it arrives at the end of a tab
    strip rather than in its old slot - restoring the slot is what the in-place
    restart is for, and this path exists because that did not happen.
    """
    deploy_mod.open_tab(s.cwd, s.size_bytes, s.agent, s.command)


def _live_tab_count(hwnd: int) -> int:
    """How many tabs that window has now, or 0 if it is gone."""
    try:
        return len(tabs_mod.list_tab_items(hwnd))
    except Exception:
        return 0


def _wait_for_session(cwd: str, *, not_pid: int | None = None) -> int | None:
    """Poll for a live session at `cwd`, returning its pid or None on timeout.

    ``not_pid`` is the pid this restart tried to end, and a match for it is not
    an answer. Accepting any pid meant a session that ignored /exit - still
    running, still the same process - satisfied the poll on the first tick and
    got reported as restarted. That was not a narrow reaping race: it held for
    as long as the old process stayed alive, which for a timed-out exit is
    indefinitely.

    Nor is the first new pid: it counts once it has stayed the session there
    for RELAUNCH_SETTLE_SECONDS. Taken at once, a relaunch that died seconds
    later was reported as restarted, under the pid of the attempt that died
    rather than of the session that replaced it (#69). The pid returned is
    the one still there.
    """
    key = norm(cwd)
    deadline = time.time() + RELAUNCH_WAIT_SECONDS + RELAUNCH_SETTLE_SECONDS
    seen, since = None, 0.0
    while True:
        pid = discover_mod.live_sessions().get(key)
        now = time.time()
        if pid in (None, not_pid):
            seen = None
        elif pid != seen:
            seen, since = pid, now
        if seen is not None and now - since >= RELAUNCH_SETTLE_SECONDS:
            return seen
        if now >= deadline:
            return None
        time.sleep(RELAUNCH_POLL_SECONDS)


def _sweep_stale_markers() -> None:
    """Drop restart markers left by an attempt that never reached its tab.

    Markers are deliberately never deleted by the writer: the shell that reads
    one does so moments after its session exits, and deleting eagerly would be
    a race we lose. deploy's TTL already makes an old marker inert, so this is
    housekeeping, not correctness.
    """
    cutoff = time.time() - deploy_mod.RESTART_MARKER_TTL_SECONDS
    try:
        # Markers, a v2 loop's taken requests it could not delete, and v1's
        # stop files left by a teardown that died before removing them. The
        # loops judge all three by the same TTL.
        markers = [m for pattern in ("*.marker", "*.marker.taken", "*.stop")
                   for m in restart_marker_dir().glob(pattern)]
    except OSError:
        return
    for m in markers:
        # Judged as it is deleted, not when listed: a restart running alongside
        # this one can re-arm a listed path in between, and deleting that fresh
        # marker closes the tab it was meant to bring back.
        try:
            if m.stat().st_mtime < cutoff:
                m.unlink()
        except OSError:
            pass


def cmd_restart_one(args, repos: list[str]) -> int:
    """Restart only the named sessions, in place, without closing their tabs."""
    cwds = [resolve_repo(r, args.repos_root) for r in repos]

    # One walk for every question below, the teardown plan's included: asked
    # separately, they are one process sweep each.
    census = discover_mod.census()
    live, crowded = census.live(), census.crowded()

    refusal = _nothing_running_there(cwds, live)
    if refusal:
        print(refusal)
        return 1

    refusal = _shared_directory(cwds, crowded) or _shared_name(cwds, live)
    if refusal:
        print(refusal)
        return 1

    try:
        plans = teardown_mod.plan_down(args.repos_root, census=census, only=cwds)
    except tabs_mod.UIAUnavailable as exc:
        return _report_uia_unavailable(exc)

    refusal = _no_tab_to_type_into(cwds, plans)
    if refusal:
        print(refusal)
        return 1

    if args.dry_run:
        return _preview_restart(plans)

    tabs_before = {plan.hwnd: plan.total_tabs for plan in plans}
    sessions = _snapshot_restarts(plans, args)
    refusal = _cannot_bring_back([(s.cwd, s.shell, s.loop) for s in sessions])
    if refusal:
        print(refusal)
        return 1
    _sweep_stale_markers()
    by_key = {s.key: s for s in sessions}
    armed = set()

    def arm(cwd):
        # Every tab gets the same request in the same place, its shell's own
        # marker: v1 and v2 loops take it, and a hand-started shell - plain,
        # or upgraded by an earlier restart without its command line showing
        # it - is told apart afterwards by whether anything did
        # (relaunch.taken_by_loop). Written whole: a loop that read a
        # half-written one would take it for no request.
        s = by_key.get(norm(cwd))
        if s is not None:
            write_atomic(s.marker, b"restart")
            armed.add(s.key)

    _warn_about_empty_relaunches(sessions)

    print("Exiting the named sessions — this will steal keyboard focus...")
    # Armed per tab, as its turn comes, rather than all up front: targets are
    # exited serially with a wait each, so a marker written now for the last
    # target would spend every earlier target's wait ageing toward its TTL.
    down = teardown_mod.execute_down(plans, close_emptied=False, before_exit=arm)
    _print_down_result(down, timed_out_note=" — not restarted")

    stuck = {norm(cwd) for _t, cwd in down["timed_out"]}
    print("\nWaiting for them to come back...")
    failed = False
    for s in sessions:
        if s.key in stuck:
            came_back = _report_never_exited(s)
        elif s.key not in armed:
            # It ended on its own before its turn, so nothing was asked of
            # it, and a marker gone says nothing: a loop is at its prompt,
            # a hand shell at its own.
            came_back = (_relaunch_by_typing(s, tabs_before)
                         if s.loop == discover_mod.HAND
                         else _await_relaunch(s, tabs_before))
        elif relaunch_mod.taken_by_loop(s.marker,
                                        lambda line: print(f"    [warn] {line}"),
                                        relaunch_mod.grace_for(s.loop)):
            came_back = _await_relaunch(s, tabs_before)
        else:
            came_back = _relaunch_by_typing(s, tabs_before)
        failed = failed or not came_back
    return 1 if failed else 0


def _cannot_bring_back(sessions) -> str:
    """Why this batch cannot start, or "" if every session can be brought
    back: `sessions` as (cwd, shell, loop version) while they still run.

    Refused whole, before anything quits, for `_no_tab_to_type_into`'s
    reason. A tab whose loop is RETIRED is told to be reopened (#104); a
    session whose shell cannot be read, or that runs outside PowerShell with
    no loop, has nowhere its launcher could be written once it has quit.
    """
    lines = []
    for cwd, shell, loop in sessions:
        if loop == discover_mod.RETIRED:
            lines += relaunch_mod.retired(cwd)
        elif shell is None:
            lines.append(f"Cannot read the shell {cwd} runs in, so there is "
                         "nothing to bring it back into. Nothing was restarted.")
        elif (loop == discover_mod.HAND
              and shell.name.lower() not in relaunch_mod.SHELLS):
            lines.append(f"{cwd} runs directly under {shell.name}, not a "
                         "PowerShell prompt, so there is nothing to bring it "
                         "back into. Restart it by hand. Nothing was restarted.")
    return "\n".join(lines)


def _nothing_running_there(cwds, live) -> str:
    """Why this batch cannot start, or "" if every named repo has a session."""
    missing = [c for c in cwds if norm(c) not in live]
    if not missing:
        return ""
    return "\n".join([f"Not running: {c}" for c in missing]
                     + ["", "`reloaded status` lists the live sessions."])


def _shared_directory(cwds, crowded) -> str:
    """Why this batch cannot be aimed, or "" if every repo holds one session.

    Two agents in one directory are one entry everywhere downstream, and the
    two choices that produce a target are made independently: `_sessions` keeps
    the last process enumerated at a cwd, `plan_down` keeps the first tab that
    resolves to it and says in its own log that which one cannot be
    established. The `Target` can therefore carry one session's pid beside
    another session's tab - quit keys to one, the wait watching the other, the
    outcome reported against the wrong one.

    `status` already names these directories. This is the command that types.

    Refused whole rather than per repo, matching `_no_tab_to_type_into`: acting
    on the resolvable subset restarts some, skips the rest without a word, and
    returns 0.

    Counted, not compared: two Claude sessions are exactly as unidentifiable as
    a Claude and a Codex. Refusing only the mixed pair would answer the example
    rather than the problem.
    """
    shared = [(c, crowded[norm(c)]) for c in cwds if norm(c) in crowded]
    if not shared:
        return ""
    lines = []
    for cwd, kinds in shared:
        lines.append(f"{len(kinds)} agent sessions share {cwd} "
                     f"({', '.join(kinds)}).")
    lines += [
        "",
        "    Nothing connects a Windows Terminal tab to the process inside "
        "it, so which tab holds",
        "    which session cannot be established — and restarting the wrong "
        "one ends a session you",
        "    did not ask to end. Move one to its own directory, or restart it "
        "by hand.",
        "    Nothing was restarted.",
    ]
    return "\n".join(lines)


def _shared_name(cwds, live) -> str:
    """Why this batch cannot be aimed, or "" if each repo's name is its own.

    A tab is found by its title, and the title Reloaded gives a tab is its
    directory's name (paths.tab_title). Two running sessions in directories of
    one name - `a\\twin` and `b\\twin` - leave the title saying neither, so
    `_shared_directory`'s problem returns one level up. Refused before the tab
    walk, with that reason: the walk found no tab, and the refusal it led to
    sent the user looking outside Windows Terminal and at UIA (#60).

    Refused whole, for `_shared_directory`'s reason.
    """
    names = Counter(norm(tab_title(k)) for k in live)
    shared = [(c, names[norm(tab_title(c))]) for c in cwds
              if names[norm(tab_title(c))] > 1]
    if not shared:
        return ""
    lines = [f"{n} running sessions are in directories named {tab_title(c)}, "
             f"among them {c}." for c, n in shared]
    lines += [
        "",
        "    A tab is found by its title, which is its directory's name, so "
        "which tab holds which",
        "    session cannot be established — and restarting the wrong one ends "
        "a session you did",
        "    not ask to end. Rename one of the directories, or restart it by "
        "hand.",
        "    Nothing was restarted.",
    ]
    return "\n".join(lines)


def _no_tab_to_type_into(cwds, plans) -> str:
    """Why this batch cannot proceed, or "" if every repo resolved to a tab.

    Every requested repo must have a tab this tool can drive, or the batch is
    refused whole. Acting on the resolvable subset used to restart some repos,
    skip the rest without a word, and still return 0 - leaving the skipped
    repos' markers armed on disk.
    """
    planned = {norm(t.cwd) for t in teardown_mod.targets(plans)}
    unresolved = [c for c in cwds if norm(c) not in planned]
    if not unresolved:
        return ""
    return "\n".join(
        [f"No Windows Terminal tab found for {c}" for c in unresolved]
        + ["",
           "    Running, but no tab this tool can drive — started outside "
           "Windows Terminal, or UIA cannot read its title.",
           "    Nothing was restarted; re-run without it to restart the rest."]
    )


def _preview_restart(plans) -> int:
    """`--dry-run`: what would happen, and the one consequence worth
    previewing - or the refusal the real run would give, and 1."""
    targets = list(teardown_mod.targets(plans))
    shells = [discover_mod.shell_of(t.pid) for t in targets]
    loops = [discover_mod.version_of(sh.command if sh else "") for sh in shells]
    refusal = _cannot_bring_back(
        [(t.cwd, sh, loop) for t, sh, loop in zip(targets, shells, loops)])
    if refusal:
        print(refusal)
        return 1
    for t, loop in zip(targets, loops):
        print(f"Would restart {t.cwd} (pid {t.pid}) in place, leaving its window open.")
        if loop == discover_mod.HAND:
            # Restarting a hand-launched session rewrites what its tab runs,
            # permanently. A preview that reads the same for both kinds hides
            # that until after the fact.
            print("    Started by hand, so restarting it changes the tab:")
            print("    its tab would be upgraded to the reloaded launcher, "
                  "which offers to start")
            print("    the session again (Enter) when it exits.")
    print("\nDry run — no marker written, nothing sent.")
    return 0


def _snapshot_restarts(plans, args) -> list[_Restarting]:
    """Everything the relaunch will need, read while the sessions are alive.

    The single place these facts are gathered, and it runs before anything is
    asked to quit. See _Restarting for why the order is load-bearing rather
    than merely tidy.
    """
    sizes = _transcript_sizes(discover_mod.transcript_index(need_title=False))
    saved = _recorded_launches(args)

    sessions = []
    for plan in plans:
        for t in plan.targets:
            key = norm(t.cwd)
            saved_agent, saved_command = saved.get(
                key, (agents_mod.DEFAULT_KIND, ""))
            # The kind is the target's, from the census that found it - the
            # same answer teardown quits it by. The command is read off its
            # process, and kept only if that process still reads as the same
            # kind: one that does not is no longer this session, and its
            # command would relaunch another CLI (see session_launch).
            agent = t.agent.kind
            kind, command = discover_mod.session_launch(t.pid)
            if kind != agent:
                command = ""
            if not command and agent == saved_agent:
                # The layout lends its command line only to the agent it
                # recorded it for. A repo that has changed CLI since the last
                # capture would otherwise hand claude's flags to a Codex tab,
                # and launcher_command trusts the command over the agent.
                command = saved_command
            # Its shell and what that runs, from one read of its command line.
            shell = discover_mod.shell_of(t.pid)
            sessions.append(_Restarting(
                hwnd=plan.hwnd,
                item=t.item,
                cwd=t.cwd,
                pid=t.pid,
                loop=discover_mod.version_of(shell.command if shell else ""),
                agent=agent,
                command=command,
                size_bytes=sizes.get(key, 0),
                shell=shell,
            ))
    return sessions


def _warn_about_empty_relaunches(sessions) -> None:
    """Say, before anything is exited, which sessions will come back empty.

    `restart` replays the command a session was actually running. Someone who
    started a tab by typing plain `codex`, or plain `claude` with no
    `--continue`, gets that back: a new conversation at the same directory,
    with none of the old one in it. Nothing errors, and the run reports success
    for having discarded exactly what it exists to preserve.

    A warning rather than a rewrite. The flags are the user's, and appending
    `resume` to something they typed is a guess about intent. This is the last
    moment the choice is still theirs, so it belongs here rather than in the
    summary afterwards.
    """
    # Judged on what the tab will really run: a Claude command that resumes
    # nothing gets `--continue` added at launch (agents.resuming), so only a
    # kind without that - Codex - is still warned about.
    empty = [s for s in sessions
             if not agents_mod.resumes(s.agent,
                                       agents_mod.resuming(s.agent, s.command))]
    if not empty:
        return
    print(f"[warn] {len(empty)} session(s) will come back EMPTY — the command "
          "they are running does not resume:")
    for s in empty:
        print(f"    - {s.cwd}")
        print(f"        running: {s.command}")
    print("    Restarting these starts a fresh conversation at the same "
          "directory. Ctrl+C now if")
    print("    that is not what you want; relaunch them by hand with the "
          "resume flag and they will")
    print("    be captured with it from then on.\n")


def _report_never_exited(s: _Restarting) -> bool:
    """It did not quit inside the timeout, so nothing was restarted.

    Its marker is deliberately left armed. "Timed out" only means it had not
    exited within EXIT_TIMEOUT_SECONDS, not that it never will - and if the
    marker is gone when it does, the shell breaks out of the restart loop and
    the tab waits for an Enter (deploy.ended_prompt) instead of bringing the
    session back. Disarming here would undo the very restart this command was
    asked for. Left armed, the worst case is
    a late restart, which is what was requested, bounded by the TTL.
    """
    print(f"    {s.cwd} never exited — still running as pid {s.pid}, not restarted")
    # Only a tab whose loop shows in its command line is known to read the
    # marker. Saying so of a hand-started one promises a delayed restart
    # nothing may perform - seen for real against a plain shell.
    if s.loop == discover_mod.HAND:
        return False
    # Read, not assumed: the marker has been ageing through the whole wait, so
    # quoting the TTL as a constant would describe a window that is partly gone.
    left = _marker_life_left(s)
    if left > 0:
        print(f"        its restart is still armed: it will restart if it "
              f"exits in the next {left:.0f}s")
    else:
        print("        its restart is no longer armed — quitting it now "
              "closes the tab, as an ordinary quit does")
    return False


def _marker_life_left(s: _Restarting) -> float:
    """How much of `s`'s restart marker is left, in seconds, or 0.

    The tab's own shell compares the marker's age at the moment its agent exits
    against the same TTL (`deploy.restart_loop`), so this is the same question
    that shell will ask, asked early.
    """
    try:
        age = time.time() - s.marker.stat().st_mtime
    except OSError:
        return 0.0
    return max(0.0, deploy_mod.RESTART_MARKER_TTL_SECONDS - age)


def _relaunch_by_typing(s: _Restarting, tabs_before: dict[int, int]) -> bool:
    """Nothing took its restart request: its shell is idle at a prompt in a
    tab nothing will close - started by hand, or a loop left with Ctrl+C.

    The launcher is brought into that shell (relaunch.bring_back_into_shell),
    through its console's input from a process of its own, so this one keeps
    its console and no focus is needed. The tab is upgraded by it and behaves
    like a reloaded-launched one from here on.
    """
    print(f"    {s.cwd}: no loop took the restart — bringing it back into its shell")
    try:
        relaunch_mod.bring_back_into_shell(
            s.shell.pid, s.shell.created, s.cwd, s.agent, s.command,
            size_bytes=s.size_bytes, typist=relaunch_mod.type_from_outside)
    except relaunch_mod.AlreadyBack:
        return _await_relaunch(s, tabs_before)
    except relaunch_mod.ShellGone as exc:
        # Gone with its tab: there is no slot left to restart into.
        if _live_tab_count(s.hwnd) < tabs_before.get(s.hwnd, 0):
            return _reopen_in_a_new_tab(s)
        print(f"    [warn] could not bring {s.cwd} back ({exc}) — start it by hand")
        return False
    except (relaunch_mod.NotBroughtBack, OSError) as exc:
        print(f"    [warn] could not bring {s.cwd} back ({exc}) — start it by hand")
        return False
    pid = _wait_for_session(s.cwd, not_pid=s.pid)
    if pid is None:
        print(f"    [warn] {s.cwd} did not come back — start it by hand")
        return False
    print(f"    restarted in place -> {s.cwd} (pid {pid}); its tab is "
          "now upgraded: when the session exits, Enter starts it again")
    return True


def _await_relaunch(s: _Restarting, tabs_before: dict[int, int]) -> bool:
    """Reloaded-launched: its own shell reads the marker and relaunches in place."""
    pid = _wait_for_session(s.cwd, not_pid=s.pid)
    if pid is not None:
        print(f"    restarted in place -> {s.cwd} (pid {pid})")
        return True

    # Nothing live at that cwd. Either the tab closed (no restart loop, in a
    # session started before this existed) or the relaunch failed fast enough
    # that the startup guard kept the tab open to show the error. Those need
    # opposite responses, so ask the window rather than inferring from the
    # absent pid: a second tab beside an error message is the worst of both.
    if _live_tab_count(s.hwnd) >= tabs_before.get(s.hwnd, 0):
        print(f"    [warn] {s.cwd} did not come back, but still has its tab — "
              "read the error in that window rather than opening another")
        return False
    return _reopen_in_a_new_tab(s)


def _reopen_in_a_new_tab(s: _Restarting) -> bool:
    """Its tab is gone, so there is no slot left to restart into.

    The tab going means the shell that could have read this marker went with
    it, so its request is cleared and the session reopened in a new tab.
    """
    print(f"    {s.cwd} did not relaunch in place — its tab closed; reopening it")
    # Best effort. It is the closed shell's own, named by a pid the new tab's
    # shell does not have, so nothing there inherits it; and a later shell
    # given that pid would find it past its TTL, or swept. (A directory's
    # marker, which every tab there read, is what once made a failed delete
    # here a reason not to reopen.)
    try:
        s.marker.unlink(missing_ok=True)
    except OSError:
        pass
    _launch_single_tab(s)
    if _wait_for_session(s.cwd) is None:
        print(f"    [warn] {s.cwd} did not come back — start it by hand")
        return False
    return True


# A marker is deleted in two places above: once its session has ended, by
# relaunch.taken_by_loop, whose delete races the loop's own take and is the
# decision between "the loop has it" and "bring it back into the shell"; and
# after the tab that could have read it is confirmed gone. Anywhere else,
# deleting means guessing that a live shell will not read it, and that guess
# is unrecoverable when wrong - the shell leaves the restart loop, and the
# session the restart was meant to bring back waits at its tab's prompt
# instead. A timed-out target
# is therefore left armed, because "did not exit in 20s" is not "will never
# exit". The rest of staleness is handled where being wrong costs nothing:
# deploy's TTL makes an old marker inert, and _sweep_stale_markers clears the
# directory on the next run.


def cmd_restart_self(args) -> int:
    """Restart the session this command is running inside. See `relaunch`."""
    repos = list(getattr(args, "repos", None) or [])
    if repos:
        # `--self` is checked before `repos`, so naming both would restart the
        # calling session and silently ignore what was named. Refuse rather
        # than pick.
        print(f"`--self` restarts the session you are calling from, so it "
              f"cannot also take a repo name ({', '.join(repos)}).")
        print("    Drop `--self` to restart those, or drop them to restart this one.")
        return 1

    found = discover_mod.owning_session()
    if found is None and discover_mod.server_above():
        print("This session's commands run in its agent's shared background "
              "server, not under its tab,")
        print("    so nothing says which tab it is in. Tabs reloaded opens run "
              "their own server (--no-daemon);")
        print("    quit this one and start it again yourself, or restart it "
              "by name: `reloaded restart <repo>`.")
        return 1
    if found is None:
        print("Not running inside an agent session.")
        print("    `restart --self` restarts the session it is called from, so "
              "it has to be called from")
        print("    inside one. From an ordinary terminal, name the repo "
              "instead: `reloaded restart <repo>`.")
        return 1

    pid, cwd, kind = found
    if not cwd:
        print(f"Found the session (pid {pid}) but cannot read its directory.")
        print("    Quit it and start it again yourself.")
        return 1
    return relaunch_mod.relaunch(pid, cwd, kind, dry_run=args.dry_run)


def cmd_restart(args) -> int:
    if getattr(args, "self_", False):
        return cmd_restart_self(args)

    repos = list(getattr(args, "repos", None) or [])
    if repos:
        return cmd_restart_one(args, repos)

    # The same blind spot as `capture`, and a worse outcome: a restart saves
    # its fresh capture and then deploys from it, so a session that has not
    # finished starting is dropped from the layout and not relaunched.
    if _restore_in_flight(args):
        return 1

    try:
        lo, path, census, title_map = _capture_layout(args)
    except tabs_mod.UIAUnavailable as exc:
        return _report_uia_unavailable(exc)

    if not lo.windows:
        print("No agent sessions found — nothing to restart.")
        # Total loss is the most severe instance of the failure the check
        # below exists for, and it lands here instead - where the honest
        # reading of "nothing found" is "nothing is running". Say which
        # sessions are running but unreadable, or a wedged UIA looks like an
        # empty desktop.
        for name in _unresolved_live_repos(lo, census.live()):
            print(f"    still running but unreadable: {name}")
        return 1

    total = sum(len(w.tabs) for w in lo.windows)

    # Before the save, and before anything is exited.
    #
    # The certain harm is the layout: the relaunch deploys from this capture,
    # so a session it missed is dropped whatever else happens. Whether that
    # session is also exited depends on a race - `plan_down` builds its targets
    # from `tabs.list_tab_items`, the same call that timed out here, so a
    # window still wedged at teardown yields no targets and its sessions
    # survive, while one that recovers in between is exited and then not
    # brought back. Naming only the worse outcome would be stating a coin flip
    # as a certainty; naming only the milder one would undersell it.
    refused = _refused_for_shrinkage(
        lo, path, census, args,
        cost="Restarting now would relaunch from this capture, so a session it "
             "missed is dropped from the layout — and exited without being "
             "brought back if its window recovers before teardown.",
        escape="Re-run once they read cleanly, or name the repos instead — "
               "`reloaded restart <repo>` takes no capture. --force accepts "
               "this one.",
    )

    if args.dry_run:
        if not refused:
            print(f"Would capture {len(lo.windows)} window(s), {total} session(s):")
            _print_window_tree(lo)
            print(f"\nWould gracefully exit all {total} session(s), then relaunch them from this capture.")
        print("\nDry run — nothing captured, sent, closed, or relaunched.")
        # Non-zero for a preview of a run that would stop: the exit code
        # answers "would this work", and the preview itself succeeded either way.
        return 1 if refused else 0

    if refused:
        return 1

    # Again, here. The entrance check was seconds ago, and the scans between
    # then and now are exactly where a logon restore starts - an `up` that
    # began inside them wrote its marker after that check passed, and this
    # snapshot was taken while its sessions were still coming up.
    if _restore_in_flight(args):
        return 1

    _save_capture(lo, path, args, writer="restart")
    _print_capture_summary(lo, path)

    try:
        plans = teardown_mod.plan_down(args.repos_root, census=census, title_map=title_map)
    except tabs_mod.UIAUnavailable as exc:
        return _report_uia_unavailable(exc)

    _announce_quit(plans)
    down_result = teardown_mod.execute_down(plans)
    _print_down_result(
        down_result,
        timed_out_note=" — the relaunch below will skip them rather than duplicate them",
    )

    print("\nRelaunching...")
    rc = _deploy_layout(lo, args)
    return 1 if (rc or down_result["timed_out"]) else 0


def cmd_down(args) -> int:
    try:
        plans = teardown_mod.plan_down(args.repos_root)
    except tabs_mod.UIAUnavailable as exc:
        return _report_uia_unavailable(exc)

    if not plans:
        print("No live agent sessions found — nothing to exit.")
        return 0

    total = sum(len(p.targets) for p in plans)
    print(f"{total} live session(s) across {len(plans)} window(s):")
    for p in plans:
        note = ""
        if len(p.targets) != p.total_tabs:
            note = f"  ({p.total_tabs - len(p.targets)} other tab(s) here — window stays open)"
        print(f"  window 0x{p.hwnd:X}{note}")
        for t in p.targets:
            print(f"    - {t.title}  [{t.cwd}]")

    if tasks_mod.logon_launcher_installed():
        print(
            "\n[warn] the logon launcher is installed — it will relaunch these "
            "sessions at your next logon unless you also run "
            "`reloaded uninstall-tasks`."
        )

    if args.dry_run:
        print("\nDry run — nothing sent, nothing closed.")
        return 0

    _announce_quit(plans)
    result = teardown_mod.execute_down(plans)
    print()
    _print_down_result(result)
    return 1 if result["timed_out"] else 0


def cmd_install_tasks(args) -> int:
    package_dir = str(pathlib.Path(__file__).resolve().parents[1])
    # Resolved here, not passed through. A relative root is legal everywhere
    # else because `resolve_repo` reads it against the caller's directory, but
    # a scheduled task starts somewhere else entirely - `..\repos` baked into
    # the launcher means a different directory at every logon, and
    # `resolve_tab` then joins tab titles to a place that does not exist.
    repos_root = str(pathlib.Path(args.repos_root).expanduser().resolve())
    return tasks_mod.install(package_dir, args.layout, repos_root)


def cmd_uninstall_tasks(args) -> int:
    return tasks_mod.uninstall()


# What `status --json` emits. Bumped only when an existing field changes
# meaning or goes away; a new field is not a new version.
STATUS_SCHEMA = 1


@dataclass
class _Status:
    """Everything `status` reports, collected once and then rendered as text
    or as JSON - so the two cannot give different answers.

    Only `path` and `census` are known without a layout; the rest stay at
    their defaults when there is none.
    """
    path: object
    census: discover_mod.Census
    layout: layout_mod.Layout | None = None
    # Saved and current monitor devices, each sorted.
    monitors: tuple = ((), ())
    readiness: tuple = (False, "")
    terminal: tuple = (False, "")
    # Per window, per tab, in layout order: "running", "launch", "missing" or
    # "parked" (parked.py).
    states: list = field(default_factory=list)
    # (cwd, kind) of every live session no saved tab claimed, one per session.
    orphans: list = field(default_factory=list)
    # (cwd, kind) of every live session not on a server of its own - which
    # reloaded's next launch of it would change (agents.own_server).
    shared_server: list = field(default_factory=list)

    @property
    def would_launch(self) -> int:
        return sum(st == "launch" for states in self.states for st in states)


def cmd_status(args) -> int:
    s = _collect_status(args)
    if getattr(args, "json", False):
        import json

        print(json.dumps(_status_json(s), indent=2))
    else:
        _print_status(s)
    return 0 if s.layout is not None else 1


def _collect_status(args) -> _Status:
    import concurrent.futures

    path = layout_path(args.layout)
    # A PowerShell package query, ~1.7s: started now, it runs during the sweep.
    # Only with a layout to report on - without one, `status` returns before
    # reading it, and the exiting process would still wait for the query.
    has_layout = path.exists()
    if has_layout:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        wt_check = pool.submit(readiness_mod.check_wt_version)
        pool.shutdown(wait=False)
    # One walk for every live-session answer below.
    s = _Status(path, discover_mod.census())
    s.shared_server = _on_shared_server(s.census)
    if not has_layout:
        return s

    s.layout = lo = layout_mod.load(path)
    s.monitors = (sorted({m.device for m in lo.monitors}),
                  sorted({m.device for m in win32_mod.list_monitors()}))
    # readiness.wait_for_ready only ever runs inside `up --unattended`, so an
    # attended `up` or a manual `status` never exercises it — the one piece
    # of this package's logic with no everyday path. timeout=0 makes this an
    # instant single check rather than the real (bounded) logon wait.
    s.readiness = readiness_mod.wait_for_ready(lo, timeout=0)
    s.terminal = wt_check.result()

    # The same per-session answer `up` acts on, so the count is what it would
    # really do: a directory's Codex tab is not "running" because its Claude
    # one is.
    unclaimed = s.census.running()
    live = s.census.live()
    held = parked_mod.by_key(parked_mod.load_all())
    for w in lo.windows:
        states = []
        for t in w.tabs:
            # What deploy.plan_deploy decides by: the record, open or not.
            if layout_mod.session_key(t) in held:
                states.append("parked")
            elif discover_mod.claim_running(unclaimed, live, t.cwd, t.agent):
                states.append("running")
            else:
                # deploy.plan_deploy skips a tab whose directory is gone, so
                # `up` would not launch it either.
                states.append("launch" if os.path.isdir(t.cwd) else "missing")
        s.states.append(states)
    # What is left of `unclaimed` after the layout's tabs took theirs is live
    # and unsaved - a directory's Codex session beside a saved Claude one
    # included.
    s.orphans = sorted(unclaimed.elements())
    return s


def _on_shared_server(census) -> list:
    """(cwd, kind) of each live session whose command lacks its kind's
    own-server flag: a Codex attached to the shared daemon, where `--self`
    cannot find it and ending its tab does not end its work. An unreadable
    command line says nothing either way and is left out."""
    out = []
    for cwd in sorted(census.found):
        for pid, kind in census.found[cwd]:
            if not agents_mod.for_kind(kind).own_server_flag:
                continue
            command = discover_mod.session_command(pid)
            if command and agents_mod.own_server(kind, command) != command:
                out.append((cwd, kind))
    return out


def _parked_json() -> list:
    """Every parked tab (parked.py), and whether its tab is open now."""
    records = parked_mod.load_all()
    table = win32_mod.process_table() if records else {}
    return [{"path": r.cwd, "agent": r.agent, "open": parked_mod.is_open(r, table)}
            for r in records]


def _status_json(s: _Status) -> dict:
    """The schema documented in docs/usage.md. Live paths are normalized
    (paths.norm); saved ones are as the layout records them."""
    found = s.census.found
    doc = {
        "schema": STATUS_SCHEMA,
        "layout": {"path": str(s.path), "exists": s.layout is not None,
                   "saved": s.layout.saved_ts if s.layout else None},
        # Every session, so a shared directory appears once per session.
        "live": [{"path": cwd, "pid": pid, "agent": kind}
                 for cwd in sorted(found) for pid, kind in found[cwd]],
        "shared": [{"path": cwd, "agents": kinds}
                   for cwd, kinds in sorted(s.census.crowded().items())],
        "shared_server": [{"path": cwd, "agent": kind} for cwd, kind in s.shared_server],
        "parked": _parked_json(),
    }
    if s.layout is None:
        return doc
    saved, current = s.monitors
    doc.update({
        "monitors": {"saved": saved, "current": current},
        "readiness": {"ok": bool(s.readiness[0]), "detail": s.readiness[1]},
        "terminal": {"ok": bool(s.terminal[0]), "detail": s.terminal[1]},
        "tabs": [{"window": layout_mod.window_id(i), "title": t.title,
                  "path": t.cwd, "agent": t.agent or agents_mod.DEFAULT_KIND,
                  "state": state}
                 for i, (w, states) in enumerate(zip(s.layout.windows, s.states))
                 for t, state in zip(w.tabs, states)],
        "not_in_layout": [{"path": cwd, "agent": kind} for cwd, kind in s.orphans],
        "would_launch": s.would_launch,
    })
    return doc


def _print_status(s: _Status) -> None:
    live = s.census.live()
    print(f"live sessions : {len(live)}")
    for cwd in sorted(live):
        print(f"    {cwd}")

    # Here rather than in `capture`: this needs a process sweep of its own, and
    # the reconcile runs capture every five minutes forever. `status` is the
    # command someone runs to find out what is going on, which is also the
    # moment this is worth knowing - the loss it describes happens at the next
    # restore, not now.
    for cwd, kinds in sorted(s.census.crowded().items()):
        print(f"\n[note] {len(kinds)} agent sessions share {cwd} "
              f"({', '.join(kinds)}).")
        print("       Capture saves each as its own tab (drift below says if the "
              "saved layout")
        print("       lacks one). `restart` refuses this directory, and `down` "
              "may leave one")
        print("       running: quitting is aimed by directory, not by session.")

    if s.shared_server:
        print(f"\n[note] {len(s.shared_server)} session(s) run on their agent's shared "
              "background server:")
        for cwd, kind in s.shared_server:
            print(f"    {cwd} ({kind})")
        print("       `restart --self` cannot find them, and ending their tab does "
              "not end their work.")
        print("       The next time reloaded launches them, they get a server of "
              "their own.")

    lo = s.layout
    if lo is None:
        print(f"\nno layout saved at {s.path} — run `reloaded capture`")
        return

    print(f"\nlayout        : {s.path}")
    print(f"saved         : {lo.saved_ts}")

    saved, current = s.monitors
    if saved != current:
        print(f"[warn] monitors changed: saved {saved}, now {current}")
        print("       windows will be clamped onto available monitors")

    ready, reason = s.readiness
    print(f"readiness     : {reason}" if ready else f"[warn] readiness: {reason}")
    wt_ok, wt_detail = s.terminal
    print(f"terminal      : {wt_detail}" if wt_ok else f"[warn] terminal: {wt_detail}")

    marks = {"running": "running", "launch": "would launch", "missing": "missing",
             "parked": "parked"}
    for i, (w, states) in enumerate(zip(lo.windows, s.states)):
        print(f"\n  {layout_mod.window_id(i)}  {layout_mod.window_header(w)}")
        for t, state in zip(w.tabs, states):
            print(f"      {marks[state]:12}  {t.title}{layout_mod.tab_flags(t)}")

    if s.orphans:
        print(f"\n[drift] {len(s.orphans)} live session(s) are not in the layout:")
        for line in sorted(f"{cwd} ({kind})" for cwd, kind in s.orphans):
            print(f"    {line}")
        print("        run `reloaded capture` to fold them in")

    print(f"\n`up` would launch {s.would_launch} session(s).")


def _recorded_launches(args) -> dict[str, tuple[str, str]]:
    """(agent, command) per repo, as the saved layout records them.

    The fallback for a session whose live process cannot be read. Empty when
    there is no layout, or none can be parsed - callers then fall back again,
    to the kind's default.

    Loaded once for the whole batch. The per-repo version of this re-read and
    re-parsed the entire layout file for every repo being restarted.
    """
    try:
        lo = layout_mod.load(layout_path(args.layout))
    except Exception:
        return {}
    # First match wins, not last. Capture dedups by cwd, but a hand-edited
    # layout can hold two tabs for one repo, and a dict comprehension would
    # quietly reverse which of them this reads - a behaviour change smuggled
    # inside a refactor is worse than the duplicate itself.
    out: dict[str, tuple[str, str]] = {}
    for w in lo.windows:
        for t in w.tabs:
            out.setdefault(norm(t.cwd), (t.agent, t.command))
    return out


def cmd_open(args) -> int:
    cwd = resolve_repo(args.repo, args.repos_root)
    if not os.path.isdir(cwd):
        print(f"Not a directory: {cwd}")
        return 1

    live = discover_mod.live_sessions()
    if norm(cwd) in live:
        print(f"Already running: {cwd} (pid {live[norm(cwd)]})")
        return 0
    # Started here, it would take its conversation back from wherever it was
    # handed off to.
    kinds = sorted(r.agent for r in parked_mod.load_all() if r.key[0] == norm(cwd))
    if kinds:
        print(f"Parked: {cwd} ({', '.join(kinds)}). Press Enter in its tab to take it "
              f"back, or `reloaded unpark {args.repo}` first.")
        return 1

    sizes = _transcript_sizes(discover_mod.transcript_index(need_title=False))
    # Nothing is running to read the kind off, so the saved layout is the
    # only record of what this repo runs. Absent from it, or no layout at
    # all, means Claude Code - which is what every repo meant before a
    # second kind existed.
    agent, command = _recorded_launches(args).get(
        norm(cwd), (agents_mod.DEFAULT_KIND, ""))
    argv = deploy_mod.open_tab(cwd, sizes.get(norm(cwd), 0), agent, command,
                               launch=not args.dry_run)

    if args.dry_run:
        print(" ".join(repr(a) for a in argv))
        return 0

    print(f"Launched {cwd}")
    return 0


def cmd_unpark(args) -> int:
    """Forget that a tab is parked, without starting anything.

    For a tab parked and then closed, or a conversation that will not come
    back here: the record otherwise keeps the tab in the layout, and every
    restore reopens it waiting. A parked tab that is open still shows its
    prompt; Enter there starts the session as before.
    """
    cwd = resolve_repo(args.repo, args.repos_root)
    gone = parked_mod.remove(cwd, sorted(agents_mod.AGENTS))
    if not gone:
        print(f"Not parked: {cwd}")
        return 1
    print(f"Unparked {cwd} ({', '.join(gone)}). The next capture saves it as it is, "
          "and a restore starts it.")
    return 0


def cmd_edit(args) -> int:
    path = layout_path(args.layout)
    if path.exists():
        lo = layout_mod.load(path)
    else:
        print(f"No layout at {path} — capturing the current arrangement to start from.")
        # The `c` command already stands down; this is the other capture the
        # editor does, and `s` persists it just the same.
        if _restore_in_flight(args):
            return 1
        try:
            lo, path, _census, _title_map = _capture_layout(args)
        except tabs_mod.UIAUnavailable as exc:
            return _report_uia_unavailable(exc)
        if not lo.windows:
            print("No agent sessions found. Open some sessions first.")
            return 1
    return editor_mod.run(lo, path, args.repos_root,
                          save=lambda lo, p: _save_layout(lo, p, args.layout, "editor"))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="reloaded", description="Windows Terminal launcher for Claude Code and Codex CLI."
    )
    p.add_argument("--layout", default="default", help="layout name (default: default)")
    # Normalized once, here: a root typed with forward slashes, as Git Bash
    # users type it, was joined to tab titles as given and saved paths read
    # `C:/x/repos\app`. Comparison never minded (paths.norm), a reader did.
    p.add_argument("--repos-root", default=DEFAULT_REPOS_ROOT, type=os.path.normpath,
                   help="root directory holding repos")
    sub = p.add_subparsers(dest="command")

    cap = sub.add_parser("capture", help="snapshot the current arrangement into the layout")
    cap.add_argument(
        "--force", action="store_true",
        help="save even if a restore is still starting, or the capture holds "
             "fewer sessions than the saved layout",
    )

    up = sub.add_parser("up", help="deploy the saved layout")
    up.add_argument("--dry-run", action="store_true", help="print what would launch, spawn nothing")
    up.add_argument("--unattended", action="store_true",
                    help="non-interactive: wait for readiness, log to file, never prompt")

    status = sub.add_parser("status", help="compare the saved layout against live sessions")
    status.add_argument("--json", action="store_true",
                        help="print one JSON document instead (schema in docs/usage.md)")

    open_ = sub.add_parser("open", help="add one repo as a new tab in the current window (see also: up)")
    open_.add_argument("repo", help="repo name under --repos-root, or an absolute path")
    open_.add_argument("--dry-run", action="store_true", help="print the command, spawn nothing")

    sub.add_parser("edit", help="open the interactive layout editor")

    unpark = sub.add_parser(
        "unpark",
        help="forget that a repo's tab is parked (type `park` at an ended tab's "
             "prompt to park it), without starting it")
    unpark.add_argument("repo", help="repo name under --repos-root, or an absolute path")

    down = sub.add_parser(
        "down",
        help="gracefully quit every recognized live agent session (waits up to 20s each), then close emptied windows",
    )
    down.add_argument("--dry-run", action="store_true", help="print what would be exited/closed, send nothing")

    restart = sub.add_parser(
        "restart",
        help="restart named sessions in place; with no names, capture the current "
             "arrangement, gracefully quit recognized agent sessions, then relaunch it exactly as it was",
    )
    restart.add_argument(
        "repos",
        nargs="*",
        help="repo name or path to restart in place, keeping its tab and window "
             "(default: every session, via a full capture and relaunch)",
    )
    restart.add_argument(
        "--force", action="store_true",
        help="with no repo names, capture and restart even if the capture lost "
             "sessions that are still running; a named or --self restart takes "
             "no capture and ignores this",
    )
    restart.add_argument(
        "--self", dest="self_", action="store_true",
        help="restart the session this is run from, in place (call from "
             "inside a session - it is what /relaunch runs)",
    )
    restart.add_argument(
        "--dry-run", action="store_true", help="print what would be captured/exited/relaunched, do nothing"
    )
    restart.set_defaults(unattended=False)

    sub.add_parser("install-tasks", help="register the logon deploy and periodic reconcile")
    sub.add_parser("uninstall-tasks", help="remove the scheduled tasks")
    return p


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except SystemExit:
        raise
    except BaseException:
        return _report_crash(args)


def _report_crash(args) -> int:
    """Put a traceback somewhere it can be found.

    An unattended run is started by Task Scheduler through pythonw, where
    stdout and stderr have no destination at all. An uncaught exception there
    printed a traceback into nothing: the logon deploy restored no sessions,
    every morning, with no record anywhere of why. The one run nobody watches
    is the one that most needs a durable report.

    Logged either way, because a traceback in the log costs nothing and is
    worth having. Re-raised only when someone is watching, so an interactive
    user still gets the console traceback they expect - swallowing it there
    would trade one silence for another.
    """
    import traceback

    detail = traceback.format_exc().rstrip()
    try:
        _log(f"[reloaded] {args.command or 'edit'} failed:\n{detail}")
    except Exception:
        pass
    if not getattr(args, "unattended", False):
        raise
    return 1


def _dispatch(args) -> int:
    """argparse rejects anything else; no subcommand opens the editor."""
    return {
        "capture": cmd_capture,
        "up": cmd_up,
        "status": cmd_status,
        "open": cmd_open,
        "down": cmd_down,
        "restart": cmd_restart,
        "unpark": cmd_unpark,
        "install-tasks": cmd_install_tasks,
        "uninstall-tasks": cmd_uninstall_tasks,
    }.get(args.command, cmd_edit)(args)


if __name__ == "__main__":
    raise SystemExit(main())
