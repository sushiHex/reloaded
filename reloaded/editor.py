"""Interactive console editor for a saved layout.

Standard library only — no TUI dependency, so it works over RDP and in a bare
console. `capture` remains the fastest way to change geometry; this handles what
dragging windows cannot express.
"""
from __future__ import annotations

import os

import math

from . import capture as capture_mod
from . import deploy as deploy_mod
from . import layout as layout_mod
from . import tabs as tabs_mod
from .layout import Layout, Tab, Window
from .paths import resolve_repo, tab_title


def _live_agent(cwd: str) -> tuple[str, str]:
    """The (agent, command) of a session running at `cwd` right now.

    Falls back to the default kind and no command when nothing is running
    there, which is the ordinary case for a pinned repo: `a` exists precisely
    so a repo that is NOT open can be added. Discovery is imported here rather
    than at module scope because it needs psutil, and the editor otherwise runs
    on the standard library alone.
    """
    from . import agents as agents_mod
    from . import discover as discover_mod
    from .paths import norm

    try:
        pid = discover_mod.live_sessions().get(norm(cwd))
        if pid is None:
            return agents_mod.DEFAULT_KIND, ""
        kind, command = discover_mod.session_launch(pid)
        return kind or agents_mod.DEFAULT_KIND, command
    except Exception:
        return agents_mod.DEFAULT_KIND, ""


def _render(lo: Layout) -> None:
    print("\n" + "=" * 64)
    print(f"layout saved {lo.saved_ts}   {len(lo.windows)} window(s)")
    print("=" * 64)
    for wi, w in enumerate(lo.windows, 1):
        print(f"\n[{wi}] {layout_mod.window_header(w)}")
        for ti, t in enumerate(w.tabs, 1):
            print(f"     {wi}.{ti}  {t.title}{layout_mod.tab_flags(t)}")
            print(f"           {t.cwd}")
    if not lo.windows:
        print("\n  (empty)")


MENU = r"""
commands:
  c            recapture from the live arrangement (replaces everything)
  m W.T W      move tab W.T into window W
  o W.T N      move tab W.T to position N within its window
  a W <repo>   add a repo as a new tab at the end of window W
               (a name under the repos root, or a path: "C:\work repos\app")
  d W.T        delete tab W.T
  n            add a new empty window (geometry copied from the last one)
  s            save and exit
  q            quit without saving
"""


def split_input(raw: str) -> list[str]:
    """Split an editor line on whitespace, with double quotes grouping.

    A quoted span is literal: backslashes are path separators, never escapes,
    so `"C:\\work repos\\app\\"` keeps its trailing backslash. shlex and
    CommandLineToArgvW both read `\\"` as an escaped quote and would swallow
    the rest of the line. A Windows path cannot contain `"`, so there is
    nothing a quote would need escaping for. Quotes may sit inside a token
    (`C:\\"work repos"\\app`); they are removed and the pieces join.
    Raises ValueError on an unterminated quote.
    """
    tokens: list[str] = []
    current = None  # None between tokens; "" for a token that is just `""`
    quoted = False
    for ch in raw:
        if ch == '"':
            quoted = not quoted
            current = current or ""
        elif ch.isspace() and not quoted:
            if current is not None:
                tokens.append(current)
            current = None
        else:
            current = (current or "") + ch
    if quoted:
        raise ValueError("unterminated quote")
    if current is not None:
        tokens.append(current)
    return tokens


def _find_tab(lo: Layout, ref: str) -> tuple[int, int] | None:
    """The 0-based (window, tab) a 1-based `W.T` names, or None when it is
    malformed or names no tab in `lo`."""
    try:
        w, t = ref.split(".")
        wi, ti = int(w) - 1, int(t) - 1
    except ValueError:
        return None
    if _has_window(lo, wi) and 0 <= ti < len(lo.windows[wi].tabs):
        return wi, ti
    return None


def _has_window(lo: Layout, wi: int) -> bool:
    return 0 <= wi < len(lo.windows)


def _parse_index(token: str, label: str) -> int | None:
    """Parse a 1-based argument into a 0-based index, or report and return None."""
    try:
        return int(token) - 1
    except ValueError:
        print(f"{label} must be a number")
        return None


def _drop_empty_windows(lo: Layout) -> None:
    """A window with no tabs has nothing to launch, so it stops being a window."""
    lo.windows = [w for w in lo.windows if w.tabs]


class _Session:
    """What the editor carries from one command to the next."""

    def __init__(self, lo: Layout, layout_file, repos_root: str, save):
        self.lo = lo
        self.layout_file = layout_file
        self.repos_root = repos_root
        self.save = save
        self.dirty = False


# Each handler takes the session and the command's arguments, and returns an
# exit code to leave the editor or None to carry on.


def _quit(s: _Session, args: list[str]) -> int | None:
    if s.dirty:
        confirm = input("unsaved changes — discard? [y/N] ").strip().lower()
        if confirm != "y":
            return None
    return 1


def _save(s: _Session, args: list[str]) -> int | None:
    s.save(s.lo, s.layout_file)
    print(f"saved -> {s.layout_file}")
    return 0


def _recapture(s: _Session, args: list[str]) -> None:
    left = deploy_mod.restoring_for()
    if left:
        # The third way to write a layout missing every session that has not
        # started yet. `capture` and `restart` already stand down;
        # recapturing here and saving with `s` would do the same damage by a
        # different door.
        print(f"a restore is still starting ({math.ceil(left)}s left) "
              "— not recapturing yet.")
        print("    Sessions that have not started read as closed. "
              "Try again shortly.")
        return
    try:
        fresh = capture_mod.capture_live(s.repos_root, s.lo)
    except tabs_mod.UIAUnavailable as exc:
        print(f"[reloaded] {exc}")
        print(tabs_mod.install_hint())
        return
    if not fresh.windows:
        print("no Claude tabs found — keeping the current layout")
        return
    s.lo = fresh
    s.dirty = True


def _new_window(s: _Session, args: list[str]) -> None:
    template = s.lo.windows[-1] if s.lo.windows else None
    s.lo.windows.append(
        Window(
            monitor=template.monitor if template else "",
            rect=list(template.rect) if template else [100, 100, 1168, 624],
            state="normal",
            dpi=template.dpi if template else 96,
            tabs=[],
        )
    )
    s.dirty = True


def _delete(s: _Session, args: list[str]) -> None:
    ref = _find_tab(s.lo, args[0])
    if ref is None:
        print("no such tab")
        return
    wi, ti = ref
    removed = s.lo.windows[wi].tabs.pop(ti)
    _drop_empty_windows(s.lo)
    print(f"removed {removed.title}")
    s.dirty = True


def _move(s: _Session, args: list[str]) -> None:
    dest = _parse_index(args[1], "destination window")
    if dest is None:
        return
    ref = _find_tab(s.lo, args[0])
    if ref is None or not _has_window(s.lo, dest):
        print("no such tab or window")
        return
    wi, ti = ref
    tab = s.lo.windows[wi].tabs.pop(ti)
    s.lo.windows[dest].tabs.append(tab)
    _drop_empty_windows(s.lo)
    print(f"moved {tab.title}")
    s.dirty = True


def _reorder(s: _Session, args: list[str]) -> None:
    pos = _parse_index(args[1], "position")
    if pos is None:
        return
    ref = _find_tab(s.lo, args[0])
    if ref is None:
        print("no such tab")
        return
    wi, ti = ref
    tabs_list = s.lo.windows[wi].tabs
    pos = max(0, min(pos, len(tabs_list) - 1))
    tab = tabs_list.pop(ti)
    tabs_list.insert(pos, tab)
    print(f"reordered {tab.title}")
    s.dirty = True


def _add(s: _Session, args: list[str]) -> None:
    wi = _parse_index(args[0], "window")
    if wi is None:
        return
    if not _has_window(s.lo, wi):
        print("no such window")
        return
    if not args[1].strip():
        # Only quoting can produce this, and resolved it is the repos root
        # itself - which exists, and would be added and pinned.
        print("no repo given")
        return
    cwd = resolve_repo(args[1], s.repos_root)
    if not os.path.isdir(cwd):
        print(f"not a directory: {cwd}")
        return
    # If something is running here right now, that is the best evidence of
    # what this tab should launch. Without asking, every repo added by hand
    # is recorded as Claude Code - including a Codex one that is running in
    # front of the user as they type the command.
    agent, command = _live_agent(cwd)
    # Pinned: this repo may not be running, and a capture only sees live
    # sessions. Without the flag the next reconcile would erase it.
    tab = Tab(cwd=cwd, title=tab_title(cwd), pinned=True,
              agent=agent, command=command)
    s.lo.windows[wi].tabs.append(tab)
    print(f"added {cwd}{layout_mod.tab_flags(tab)}")
    s.dirty = True


# Command -> (how many arguments it takes, None for any; its handler). A
# command given another number of arguments is unrecognized.
_COMMANDS = {
    "q": (None, _quit),
    "s": (None, _save),
    "c": (None, _recapture),
    "n": (None, _new_window),
    "d": (1, _delete),
    "m": (2, _move),
    "o": (2, _reorder),
    "a": (2, _add),
}


def run(lo: Layout, layout_file, repos_root: str, save) -> int:
    """Edit `lo` interactively. `save(lo, path)` writes it on `s`: required, so
    that no caller can skip the record every other writer keeps."""
    s = _Session(lo, layout_file, repos_root, save)
    while True:
        _render(s.lo)
        print(MENU)
        try:
            raw = input("reloaded> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 1
        try:
            parts = split_input(raw)
        except ValueError as exc:
            print(f"{exc} — nothing changed")
            continue
        if not parts:
            continue
        arity, handler = _COMMANDS.get(parts[0].lower(), (None, None))
        if handler is None or (arity is not None and len(parts) - 1 != arity):
            print("unrecognized command")
            continue
        code = handler(s, parts[1:])
        if code is not None:
            return code
