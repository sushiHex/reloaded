"""The live smoke test's fixtures and probes (#9), so a run is a few commands.

This drives the real desktop. It is never run by the test suite: pytest
collects `tests/` only. Run it from PowerShell, not Git Bash, which rewrites
an argument like `/exit` into `C:/Program Files/Git/exit` before Python sees
it; `keys` refuses to run under it (MSYSTEM set).

    python tools/smoke.py setup --fake alpha:claude beta:codex a/twin:claude b/twin:codex
    python tools/smoke.py setup --real alpha:claude beta:codex   # real agents
    python -m reloaded --layout smoke up
    python tools/smoke.py wait 4
    python tools/smoke.py screen alpha
    python tools/smoke.py keys alpha /exit '{Enter}'   # quoted: {Enter} bare is a script block
    python tools/smoke.py end
    python tools/smoke.py teardown

`setup` backs up the default layout first. Periodic capture saves the smoke
tabs into it while they run, so `teardown` puts the backup back, after
checking that nothing but smoke tabs changed. It also deletes the fixtures
and their Claude transcripts, and lists the trust entries the agents
recorded for them - those files are the agents' own and are left alone.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from reloaded import agents, discover, layout, tabs, win32  # noqa: E402
from reloaded.paths import layout_path, norm, tab_title, write_atomic  # noqa: E402

HOME = pathlib.Path.home()
ROOT = HOME / "reloaded-smoke"
BACKUP = ROOT / ".backup" / "default.json"
FAKES = ROOT / ".fakes"


def _is_smoke(path: str) -> bool:
    return norm(path).startswith(norm(str(ROOT)) + os.sep)


def _digest(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


CSC = pathlib.Path(os.environ.get("WINDIR", r"C:\Windows"),
                   r"Microsoft.NET\Framework64\v4.0.30319\csc.exe")
# Beside the fakes, which read it: fake_agent.cs names it too.
QUIT_KEYS = "quit-keys.txt"


def _strokes(key: str) -> list[str]:
    """The keystrokes one of `agents.Agent.quit_keys` types, in the fake's
    notation: a character each, `Enter`, or `Ctrl+<letter>`. Raises
    ValueError on any other `{...}`, which the fake could never match."""
    if key == "{Enter}":
        return ["Enter"]
    letter = key[len("{Ctrl}"):]
    if key.startswith("{Ctrl}") and len(letter) == 1 and letter.isalpha():
        return ["Ctrl+" + letter.upper()]
    if "{" in key or "}" in key or "\t" in key:
        raise ValueError(f"the fake agent cannot read the quit key {key!r}")
    return list(key)


def quit_keys() -> str:
    """quit-keys.txt: each kind and the keystrokes its quit keys type, from
    agents.AGENTS - so the fake quits on what teardown and `/relaunch` send,
    not on a copy of it."""
    return "".join(
        "\t".join([kind] + [s for key in agent.quit_keys for s in _strokes(key)]) + "\n"
        for kind, agent in agents.AGENTS.items())


def _build_fakes() -> pathlib.Path:
    """tools/fake_agent.cs compiled as claude.exe and codex.exe, for a run
    that must not start a real agent, with the quit keys they read."""
    if " " in str(FAKES):
        # The launcher splices the command into PowerShell unquoted.
        sys.exit(f"{FAKES} has a space in it; the fakes cannot be launched from there")
    FAKES.mkdir(parents=True, exist_ok=True)
    source = pathlib.Path(__file__).with_name("fake_agent.cs")
    # One build, copied per kind: the fake reads its kind off its own image
    # name, so the copies differ only in that.
    first, *rest = (FAKES / agent.process for agent in agents.AGENTS.values())
    subprocess.run([str(CSC), "/nologo", f"/out:{first}", str(source)], check=True)
    for exe in rest:
        shutil.copy2(first, exe)
    (FAKES / QUIT_KEYS).write_text(quit_keys(), encoding="utf-8")
    return FAKES


def setup(*specs: str) -> None:
    """Repos under ~/reloaded-smoke, one per `name:kind`, none with a
    conversation, and a one-window layout `smoke` holding them in order.
    With `--fake` first, each tab runs tools/fake_agent.cs in place of its
    agent. Refused while the root exists. From an earlier run, its backup may
    be the only clean copy of the default layout. From anything else, teardown
    would delete what is in it, conversations held there included."""
    # Real agents cost model turns, and a real Codex on the shared daemon
    # ended up showing the maintainer's live thread (#87), so they are asked
    # for by name, never the default.
    if not specs or specs[0] not in ("--fake", "--real"):
        sys.exit("say `--fake` (no real agent) or `--real` first")
    fake = specs[0] == "--fake"
    specs = specs[1:]
    if ROOT.exists():
        sys.exit(f"{ROOT} exists: `teardown` the last run first, which deletes "
                 "it - or move it, if it is not a smoke run's")
    if layout_path("smoke").exists():
        sys.exit(f"{layout_path('smoke')} exists, and `teardown` would delete it")
    for spec in specs:
        if not _is_smoke(str(ROOT / spec.partition(":")[0])):
            sys.exit(f"{spec} is not under {ROOT}")
    BACKUP.parent.mkdir(parents=True)
    fakes = _build_fakes() if fake else None
    shutil.copy2(layout_path(), BACKUP)
    print("backed up default.json", _digest(BACKUP))
    tabs_ = []
    for spec in specs:
        name, _, kind = spec.partition(":")
        agent = agents.for_kind(kind)
        repo = ROOT / pathlib.Path(name)
        repo.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        # The kind's own launch, with the fake's path for its binary: deploy
        # keeps a command's program as written.
        command = (" ".join([str(fakes / agent.process)] + agent.launch.split()[1:])
                   if fakes else "")
        tabs_.append(layout.Tab(cwd=str(repo), title=tab_title(str(repo)),
                                pinned=True, agent=agent.kind, command=command))
        print(f"  {agent.kind:6} {repo}")
    monitor = win32.list_monitors()[0]
    layout.save(layout.Layout(
        version=layout.LAYOUT_VERSION, saved_ts="2026-01-01T00:00:00Z",
        monitors=[monitor],
        windows=[layout.Window(monitor=monitor.device, rect=[200, 200, 1400, 1000],
                               state="normal", dpi=monitor.dpi, tabs=tabs_)],
    ), layout_path("smoke"))
    print("`up` opens a window that takes keyboard focus: whoever uses this "
          "desktop should step away first, or their typing lands in the tabs.")


def _sessions() -> list:
    return sorted((s for s in discover.sessions() if _is_smoke(s.cwd)),
                  key=lambda s: s.cwd)


def _agents() -> list:
    """(pid, name, directory) of every agent process in a fixture: a session
    moved to the background too, which is in no tab and so none of
    `_sessions`."""
    found = []
    for pid, p in win32.process_table().items():
        proc = discover.opened(pid, p.created) if p.name.lower() in agents.BY_PROCESS else None
        try:
            cwd = proc.cwd() if proc else ""
        except Exception:
            continue
        if cwd and _is_smoke(cwd):
            found.append((pid, p.name, cwd))
    return sorted(found)


def wait(want: str = "1", timeout: str = "60") -> None:
    """Poll until `want` smoke sessions are live, then list them."""
    deadline = time.time() + float(timeout)
    while len(found := _sessions()) < int(want) and time.time() < deadline:
        time.sleep(2)
    for s in found:
        print(f"{s.kind:6} {s.cwd}  pid={s.pid}  window={hex(s.hwnd or 0)}")
    print(f"{len(found)} of {want} live")


def _tab(repo: str):
    """The window and tab item holding smoke repo `repo` (a path under the
    root, or a name). Refused where its title, kind mark and all, is not
    unique in its window."""
    cwd = norm(str(ROOT / pathlib.Path(repo)))
    session = next((s for s in _sessions() if norm(s.cwd) == cwd), None)
    if session is None or not session.hwnd:
        sys.exit(f"no live smoke session in a tab at {cwd}")
    title = agents.tab_label(session.kind, session.cwd)
    items = [i for t, i in tabs.list_tab_items(session.hwnd) if t == title]
    if len(items) != 1:
        sys.exit(f"{len(items)} tabs titled {title!r} in that window; cannot aim")
    return session.hwnd, items[0]


def screen(repo: str, lines: str = "25") -> None:
    """Print the last lines of the tab's terminal text. Selects the tab."""
    import uiautomation as auto

    hwnd, item = _tab(repo)
    tabs.select_tab(hwnd, item)
    time.sleep(0.5)
    term = auto.ControlFromHandle(hwnd).Control(searchDepth=25, ClassName="TermControl")
    text = term.GetPattern(auto.PatternId.TextPattern).DocumentRange.GetText(-1)
    print("\n".join([ln.rstrip() for ln in text.splitlines() if ln.strip()][-int(lines):]))


def keys(repo: str, *presses: str) -> None:
    """Send each press on its own, through teardown's own path and for its
    reasons: tabs.select_tab proves the tab selected and its window in front,
    and both are asked again before every press, so a press is never typed
    into whatever took focus in the pause before it. A press is one SendKeys
    call: the characters within it are not re-checked."""
    if os.environ.get("MSYSTEM"):
        # Set by Git Bash (and MSYS2) for everything it starts, wherever it
        # is installed: under it an argument like `/exit` has already been
        # rewritten into a path before Python sees it.
        sys.exit(f"run this from PowerShell: under Git Bash (MSYSTEM="
                 f"{os.environ['MSYSTEM']}) `/exit` arrives as a path")
    hwnd, item = _tab(repo)
    if not tabs.select_tab(hwnd, item):
        sys.exit("could not bring the tab to the front; nothing sent")
    sent = tabs.send_quit_keystrokes(
        presses, dismiss_overlay=False,
        still_needed=lambda: tabs.tab_is_selected(item) and win32.is_foreground(hwnd))
    print("sent", list(presses[:sent]))
    if sent < len(presses):
        sys.exit(f"the tab lost selection or focus; {len(presses) - sent} "
                 "key(s) not sent")


def end() -> None:
    """Stop every smoke agent with its process tree. Its tab stays, at the
    loop's prompt (deploy.ended_prompt), as any tab does when its session
    ends."""
    import psutil

    for pid, name, cwd in _agents():
        try:
            root = psutil.Process(pid)
            tree = root.children(recursive=True) + [root]
        except psutil.NoSuchProcess:
            continue  # with the tree of one before it
        for p in tree:
            try:
                p.terminate()
            except psutil.NoSuchProcess:
                pass
        print(f"stopped {name} {cwd} (pid {pid})")


def _real_tabs(path: pathlib.Path) -> list:
    """Each window's tabs, in order, without the smoke ones - and without
    the window order, which the smoke window can shift. Whole and raw, not
    through layout.load: a field left out here, or one it would default, is a
    change the backup would be copied over."""
    lo = json.loads(path.read_text(encoding="utf-8"))
    windows = [[json.dumps(t, sort_keys=True)
                for t in w["tabs"] if not _is_smoke(t["cwd"])]
               for w in lo["windows"]]
    return sorted(w for w in windows if w)


def _delete_conversations(repo: str) -> None:
    """Delete the Claude conversations held in smoke repo `repo`, and their
    folder once it holds no other file: Claude makes a `memory` folder in it,
    empty until it has something to remember.

    Each by the directory it records, never by its folder: Claude names one
    by replacing every character but a letter or digit, so a repo beside the
    root called `reloaded-smoke-alpha` shares `reloaded-smoke/alpha`'s (#109).
    """
    folder = agents.conversations_dir("claude", repo)
    if not folder or not os.path.isdir(folder):
        return
    folder = pathlib.Path(folder)
    for transcript in folder.glob("*.jsonl"):
        info = discover.read_transcript_info(transcript, need_title=False)
        if info is None or not _is_smoke(info.cwd):
            continue
        # Its subagents and tool results are in a folder of its name.
        shutil.rmtree(transcript.with_suffix(""), ignore_errors=True)
        transcript.unlink()
    others = list(folder.rglob("*"))
    try:
        if all(p.is_dir() for p in others):
            for empty in sorted(others, reverse=True) + [folder]:
                empty.rmdir()  # fails unless it is empty
            print("removed", folder.name)
            return
    except OSError:
        pass
    print(f"left {folder}: it holds more than the smoke run's conversations")


def teardown() -> None:
    """Put the default layout back, if only smoke tabs changed in it; delete
    the smoke repos' transcripts, the smoke layout that names them, and the
    fixtures; list what the agents themselves kept about them."""
    if _agents():
        sys.exit("smoke sessions are still running; `end` them first")
    # Made by `setup` and deleted last, below: without it, nothing says that a
    # smoke run made this root, or the smoke layout.
    if not BACKUP.parent.exists():
        sys.exit(f"no smoke run at {ROOT}; nothing deleted")
    live = layout_path()
    # The backup lives under the root, so a teardown stopped by a fixture
    # held open has already restored and lost it: run again, it only cleans.
    if BACKUP.exists():
        if _real_tabs(live) != _real_tabs(BACKUP):
            sys.exit("default.json changed outside the smoke tabs; left as it is, "
                     f"with the backup at {BACKUP}")
        write_atomic(live, BACKUP.read_bytes())
        print("default.json restored", _digest(live))
    else:
        print("no backup: default.json was restored by an earlier teardown")
    smoke = layout_path("smoke")
    if smoke.exists():
        for tab in layout.load(smoke).tabs():
            _delete_conversations(tab.cwd)
        smoke.unlink()
    # An agent's MCP servers can outlive it by a few seconds, holding a
    # fixture as their working directory.
    for _ in range(10):
        for made in ROOT.glob("*"):
            if made != BACKUP.parent:
                shutil.rmtree(made, ignore_errors=True)
        if not [p for p in ROOT.glob("*") if p.is_dir() and p != BACKUP.parent]:
            shutil.rmtree(ROOT, ignore_errors=True)
        if not ROOT.exists():
            break
        time.sleep(2)
    else:
        sys.exit(f"{ROOT} is still held open; delete it once its processes exit")
    for kept in (HOME / ".claude.json", pathlib.Path(agents._codex_home()) / "config.toml"):
        if kept.exists() and "reloaded-smoke" in kept.read_text(encoding="utf-8").lower():
            print(f"left in {kept}: trust entries for the deleted fixtures")


if __name__ == "__main__":
    commands = {f.__name__: f for f in (setup, wait, screen, keys, end, teardown)}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit(f"usage: smoke.py {{{','.join(commands)}}} [args]")
    commands[sys.argv[1]](*sys.argv[2:])
