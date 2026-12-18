"""Path normalization and state-directory resolution."""
from __future__ import annotations

import datetime
import hashlib
import os
import pathlib
import uuid


def norm(p: str) -> str:
    """Canonical form for comparing Windows paths.

    Windows paths are case-insensitive and mix separators, so every comparison
    between a cwd from psutil, a cwd from a transcript, and a cwd from the
    layout file must go through this.
    """
    if not p:
        return ""
    return os.path.normcase(os.path.normpath(p))


def resolve_repo(repo: str, repos_root: str) -> str:
    """Resolve a user-typed repo argument: absolute path, or name under the root."""
    return repo if os.path.isabs(repo) else os.path.join(repos_root, repo)


def package_dir() -> str:
    """The directory holding the `reloaded` package: what a process started
    outside it puts on sys.path to import this checkout and no other."""
    return str(pathlib.Path(__file__).resolve().parents[1])


def bootstrap(package_dir: str, body: str) -> str:
    """Python source for `-c`: put `package_dir` at the front of sys.path, then
    run `body`.

    The one spelling for every process reloaded starts from itself - the logon
    launcher, the reconcile task, the install preflight and `/relaunch`'s
    helper. At the front, because behind an installed copy the import would
    find that instead. repr() writes the path as a Python literal whatever it
    holds - a backslash, a quote of either kind, non-ASCII - rather than this
    re-deriving the escaping by hand.
    """
    return f"import sys; sys.path.insert(0, {package_dir!r}); {body}"


def write_atomic(path, data: bytes) -> None:
    """Replace `path` with `data`, or leave it exactly as it was.

    Written to a temporary file and moved into place, because `open(path,
    "w")` truncates before it can fail. The temp file is per-process: several
    writers save the same files (the five-minute reconcile, `capture`,
    `restart`, the editor), and one shared temp name let two of them write
    into one handle and move a half-written file into place. A pid in the name
    makes the writes independent, not ordered: the last one still wins.
    Raises what the write or the move raised; no temp file is left behind.
    """
    p = pathlib.Path(path)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, p)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def state_dir() -> pathlib.Path:
    """Directory holding layouts and logs. Created on demand."""
    d = pathlib.Path(os.path.expanduser("~")) / ".reloaded"
    d.mkdir(parents=True, exist_ok=True)
    return d


def layout_path(name: str = "default") -> pathlib.Path:
    d = state_dir() / "layouts"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}.json"


def log_path() -> pathlib.Path:
    return state_dir() / "reloaded.log"


def stamped(message: str) -> str:
    """A line for the log: every writer stamps it the same way."""
    return f"{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {message}"


def restore_marker() -> pathlib.Path:
    """The file a deploy leaves while its sessions are still starting.

    One per machine rather than one per layout: what it says is "agent sessions
    are coming up right now", which is true of the desktop, not of a file. The
    reconcile reads it whichever layout it was installed with.
    """
    return state_dir() / "restoring.marker"


def restart_marker_dir() -> pathlib.Path:
    """Where restart markers live. Swept by directory, so it has a name of its
    own rather than being reached through some arbitrary marker's parent."""
    d = state_dir() / "restart"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _digest(cwd: str) -> str:
    """How a cwd becomes a filename.

    A cwd is not a legal filename, and the spellings that have to agree on one
    — the user's argument, the path baked into a running tab's command, the one
    psutil reports — only match after normalization. Two files are keyed this
    way and both must land on the same name for the same directory, which is a
    reason to compute it once rather than twice identically.
    """
    return hashlib.sha256(norm(cwd).encode("utf-8")).hexdigest()[:16]


def relaunch_script_path(cwd: str) -> pathlib.Path:
    """Where the launcher is written for typing into a hand-launched tab.

    Named by the same digest as the marker, so the filename holds no character
    SendKeys would read as syntax - the whole point of using a file is that the
    line typed into the shell is short and literal.
    """
    d = state_dir() / "relaunch"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{_digest(cwd)}.ps1"


def _attempts_dir() -> pathlib.Path:
    d = state_dir() / "attempts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def relaunch_attempt(cwd: str, dispatched: float) -> pathlib.Path:
    """A new record of one `/relaunch`, for the next one in `cwd` to read
    (relaunch.report_earlier).

    Named `<digest>.<dispatched, ms>.<token>.attempt`: found by directory,
    dated by its name rather than by contents someone could half-write, and
    never shared by two attempts, however close together.
    """
    return _attempts_dir() / (f"{_digest(cwd)}.{int(dispatched * 1000)}."
                              f"{uuid.uuid4().hex}.attempt")


def relaunch_attempts(cwd: str) -> list[pathlib.Path]:
    """Every unread record of a `/relaunch` in `cwd`, oldest first."""
    return sorted(_attempts_dir().glob(f"{_digest(cwd)}.*.attempt"),
                  key=lambda p: p.name.split(".")[1])


def restart_marker(cwd: str) -> pathlib.Path:
    """The file `restart` drops to tell one tab's own shell to relaunch.

    Keyed by `_digest(norm(cwd))` rather than the path itself: a cwd is not a
    legal filename, and the two spellings that have to agree on this file — the
    user's argument and the path baked into the running tab's command — only
    match after normalization.
    """
    return restart_marker_dir() / f"{_digest(cwd)}.marker"


def shell_file_parts(suffix: str) -> tuple[str, str]:
    """A shell's own file under restart/, as the text either side of its pid.

    The one spelling of these names: Python fills the pid in (shell_marker,
    shell_stop), and the tab's loop puts its `$PID` there
    (deploy.restart_loop), so both always name the same file."""
    return str(restart_marker_dir() / "shell-"), f".{suffix}"


def shell_marker(pid: int) -> pathlib.Path:
    """A restart request addressed to one tab's shell, by its pid.

    A directory's marker is watched by every tab in that directory, so in one
    holding a Claude and a Codex tab, whichever exited first took the request
    - and with it the other session's resume command. A shell's own marker
    has one reader. deploy.restart_loop checks it before the directory's.
    """
    head, tail = shell_file_parts("marker")
    return pathlib.Path(f"{head}{pid}{tail}")


def shell_stop(pid: int) -> pathlib.Path:
    """`down`'s word to one tab's shell that its session is being ended for
    good: the tab closes when the session goes, instead of waiting for an
    Enter (deploy.ended_prompt). Beside the shell's marker."""
    head, tail = shell_file_parts("stop")
    return pathlib.Path(f"{head}{pid}{tail}")


def parked_dir(create: bool = True) -> pathlib.Path:
    """Where parked tabs' records live (parked.py). Created for a launcher,
    whose shell writes into it; a reader has nothing to read without it."""
    d = state_dir() / "parked"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def parked_record(cwd: str, kind: str, create: bool = True) -> pathlib.Path:
    """The record of a parked tab: one per directory and agent kind, the
    identity a saved tab has."""
    return parked_dir(create) / f"{_digest(cwd)}-{kind}.json"


def tab_title(cwd: str) -> str:
    """What reloaded calls a tab it launched.

    The repo's own directory name - which is also what resolve_tab's
    repos-root guess looks for, and what every recorded title on a real
    machine turned out to be. One definition, used for the tab itself, for the
    banner the shell prints, and, through the guess, for finding the tab again
    afterwards.
    """
    return os.path.basename(cwd.rstrip("\\/")) or cwd
