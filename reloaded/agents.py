"""The only things that differ between agent kinds.

A managed tab may hold a Claude Code session or a Codex CLI one. Almost
everything this package does is the same either way - window placement,
geometry, the restart-marker loop, the staggered launch - so only what
genuinely differs belongs here.

Every fact below was measured on a live machine rather than assumed. The
history of this package is that inference about how these CLIs behave produces
confident wrong answers.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from . import pwsh
from .paths import tab_title


@dataclass(frozen=True)
class Agent:
    """One kind of agent CLI, and how this package has to treat it.

    Frozen because the registry is read from every module; a mutated field
    would be spooky action at a distance.
    """

    kind: str
    # The running image name, for discovery.
    process: str
    # What readiness waits for on PATH. Not the same thing as `process`:
    # `codex.exe` is what runs, `codex` is what shutil.which finds.
    binary: str
    # Used only when a tab carries no captured command of its own.
    launch: str
    # Sent one keystroke at a time, with a pause between - never joined.
    # Claude Code's slash-command menu does not accept an Enter arriving right
    # behind the command, and two interrupts sent together read as one.
    quit_keys: tuple
    # What to call `quit_keys` in a message to the user. "Sending /exit" is a
    # lie about a Codex tab, and a teardown that misreports what it did is
    # worse than a quiet one - the user reads it to decide whether to go
    # looking.
    quit_label: str
    # Substrings that mean an invocation picks its conversation back up rather
    # than starting a fresh one. See `resumes`.
    resume_tokens: tuple
    # Where this kind keeps its session records.
    #
    # Claude Code's are read, by discovery and by `conversations_dir`. Codex's
    # are not indexed, and they are not the interface that should be - only
    # the first line of a rollout a session holds open is read, to learn
    # which thread it is writing (discover.held_threads). A Codex
    # rollout's first line records how a thread was CREATED, not what hosts it
    # now - a terminal can resume a thread `codex exec` or the desktop app
    # started, and that line is never rewritten - so no field in this directory
    # answers "is this a tab?". Codex's own answer is the app-server
    # `thread/list` API. Kept because it is true, and marked because a plausible
    # index built on it would be confidently wrong.
    sessions_dir: str
    # The flag that resumes one named conversation, and its short form, for a
    # kind whose sessions can be named. Empty for one that cannot, which is
    # left resuming however it already does. See `resuming_exactly`.
    resume_by_id: tuple = ()
    # For a kind that names its conversation with a subcommand instead -
    # `codex resume <id>` - that subcommand. See `resuming_exactly`.
    resume_subcommand: str = ""
    # Options the CLI takes only with a new conversation, and refuses beside
    # `resume_subcommand`: dropped with the rest by `resuming_exactly`.
    new_only_flags: tuple = ()
    # The variable a session hands the commands it runs naming its
    # conversation, and the one naming its own pid, where it hands one.
    # See relaunch._session_id.
    session_id_env: str = ""
    session_pid_env: str = ""
    # The name prefix of the session record a running session holds open,
    # where it holds one - which is how capture learns which conversation a
    # tab is in. See discover.held_threads.
    held_record_prefix: str = ""
    # For a kind that holds none but keeps a record of each running session,
    # named by its pid: the folder they are in. See discover._recorded_thread.
    process_records_dir: str = ""
    # Options that take no value, that take every value after them, and that
    # take one only if it does not look like an option. Any other option takes
    # the next argument whatever it looks like. See `_roles`, which tells an
    # opening prompt from an option's value by them.
    bare_flags: tuple = ()
    variadic_flags: tuple = ()
    optional_flags: tuple = ()
    # What resumes the directory's latest conversation, standing in for a
    # `resume_by_id` flag given no id - which opens a picker. See
    # `resuming`, and `fresh` for a directory with none.
    resume_latest: str = ""
    # One zero-width character ending the title of every tab reloaded opens
    # for this kind - the only thing that tells a directory's Claude tab from
    # its Codex one, which otherwise carry the same name (#77). Measured on
    # Terminal 1.24: `wt --title` keeps it, UIA returns it, and the tab strip
    # draws nothing for it. See `tab_label` and `title_kind`.
    title_mark: str = ""
    # What runs in the background rather than as a session: subcommands, and
    # options given first. Such a process has this kind's image name and a
    # directory of its own, and is nobody's tab: discovery skips it.
    services: tuple = ()
    # The flag that gives a session a server of its own instead of a shared
    # one, which reloaded adds to every launch of this kind. See `own_server`.
    own_server_flag: str = ""
    # Options a launch cannot take together with `own_server_flag`.
    shared_server_options: tuple = ()
    # The subcommands the CLI has, and those of them that run a session in
    # the tab - which a first bare word that is neither is not: a prompt.
    subcommands: tuple = ()
    session_subcommands: tuple = ()
    # PowerShell statements a tab runs ahead of this kind's agent, each one
    # setting up the environment it starts in (deploy.launcher_command). Every
    # tab's shell is a child of Windows Terminal's one long-lived process, so
    # only a statement inside the tab reaches the agent: a sanitised `env=`
    # on the `wt` stub does not.
    launch_env: tuple = ()
    # Arguments that have this kind's binary update itself and exit, run once
    # before a logon restore (readiness.update_agents). Empty for a kind that
    # keeps itself current without asking, as Claude Code does.
    update_args: tuple = ()


def _codex_home() -> str:
    """Codex's state directory, which is not always ~/.codex.

    CODEX_HOME moves it, and a session started under one has a different
    thread store and a different name index entirely.
    """
    return os.environ.get("CODEX_HOME") or os.path.join(
        os.path.expanduser("~"), ".codex")


def _claude_home() -> str:
    """Claude Code's configuration home, which is not always ~/.claude.

    CLAUDE_CONFIG_DIR moves it ("the configuration home (CLAUDE_CONFIG_DIR)",
    2.1.296), and its conversations with it. Read past, the folder that
    `nothing_to_resume` looks in would be empty beside a real
    conversation - the one case its fallback must never start a new one in.
    """
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(
        os.path.expanduser("~"), ".claude")


DEFAULT_KIND = "claude"

CLAUDE = Agent(
    kind="claude",
    process="claude.exe",
    binary="claude",
    launch="claude --dangerously-skip-permissions --continue",
    quit_keys=("/exit", "{Enter}"),
    quit_label="/exit",
    # `--fork-session` only means anything beside a resume, where it makes it
    # a new conversation: `resuming_exactly` has to drop it with the rest.
    resume_tokens=("--continue", "-c", "--resume", "-r", "--fork-session"),
    sessions_dir=os.path.join(_claude_home(), "projects"),
    process_records_dir=os.path.join(_claude_home(), "sessions"),
    resume_by_id=("--resume", "-r"),
    # From `claude --help`, 2.1.296 and 2.1.358: every option with no <value>
    # or [value], every one whose value is <values...>, and every one whose
    # value is [value]. `--rc` is `--remote-control`, which the help does not
    # say. A flag added later reads as taking the next argument, which at
    # worst keeps a prompt or hides a resume flag - never drops a value.
    bare_flags=(
        "--allow-account-switch", "--allow-dangerously-skip-permissions",
        "--ax-screen-reader",
        "--background", "--bare", "--bg", "--brief", "--chrome", "--continue",
        "--dangerously-skip-permissions", "--desktop", "--disable-slash-commands",
        "--exclude-dynamic-system-prompt-sections", "--fork-session",
        "--forward-subagent-text", "--help", "--ide", "--include-hook-events",
        "--include-partial-messages", "--no-chrome", "--no-session-persistence",
        "--print", "--replay-user-messages", "--restricted", "--safe-mode",
        "--strict-mcp-config", "--tmux", "--verbose", "--version",
        "-c", "-h", "-p", "-v"),
    variadic_flags=(
        "--add-dir", "--allowed-tools", "--allowedTools", "--betas",
        "--disallowed-tools", "--disallowedTools", "--file", "--mcp-config",
        "--tools"),
    optional_flags=(
        "--cloud", "--debug", "--from-pr", "--prompt-suggestions",
        "--rc", "--remote-control", "--resume", "--teleport", "--worktree",
        "-d", "-r", "-w"),
    resume_latest="--continue",
    # `/background` moves a session to a daemon, which runs it under a process
    # that keeps its terminal: `claude.exe --bg-pty-host <pipe> ... --
    # claude.exe --session-id ...`, in the session's directory, with no parent
    # left (measured, 2.1.357).
    services=("--bg-pty-host", "daemon"),
    session_id_env="CLAUDE_CODE_SESSION_ID",
    session_pid_env="CLAUDE_PID",
    title_mark="​",  # ZERO WIDTH SPACE
    launch_env=(
        # Claude Code marks the shells it spawns with CLAUDE_CODE_CHILD_SESSION.
        # `up` and `restart` are normally run from inside a Claude Code
        # session, so without this every tab inherits the marker, decides it
        # is a nested child, and silently disables transcript saving - the
        # sessions come back looking healthy but stop recording history, so
        # the next `--continue` finds nothing. Assigning $null removes the
        # variable outright rather than setting it empty, so children of the
        # shell do not see it at all (verified).
        "$env:CLAUDE_CODE_CHILD_SESSION=$null",
        # Suppresses the resume-return prompt ("compact or continue as-is") by
        # pushing the token gate out of reach. Scoped to the launched process
        # only - not a global variable - and it does not affect mid-session
        # auto-compaction.
        "$env:CLAUDE_CODE_RESUME_TOKEN_THRESHOLD='999999999'",
    ),
)

CODEX = Agent(
    kind="codex",
    process="codex.exe",
    binary="codex",
    launch="codex resume --last --dangerously-bypass-approvals-and-sandbox",
    # Verified on a disposable session: the target process died and every
    # other session was untouched. `/quit` did nothing at all. The binary
    # carries "again to quit" (tui/src/bottom_pane/textarea.rs), which is the
    # chord these two presses answer.
    #
    # Ctrl+C is context-sensitive, though, and not every context is quitting.
    # The same binary carries "Press Ctrl+C now to cancel the review" and
    # "Press Ctrl+C to return to the main thread first" - so in a review or a
    # side conversation the first press does that instead, and the second only
    # raises the quit chord rather than answering it. The session survives, and
    # teardown's single resend six seconds later is what completes the quit.
    # If that is also eaten, it times out and says so. Nothing is forced.
    quit_keys=("{Ctrl}c", "{Ctrl}c"),
    quit_label="Ctrl+C",
    # `--last` and `--all` choose which conversation `resume` takes, so they
    # go with it when `resuming_exactly` names one.
    resume_tokens=("resume", "--last", "--all", "--include-non-interactive"),
    resume_subcommand="resume",
    # "`--worktree` supports new interactive sessions, `codex fork`, ..."
    # (cli/src/main.rs, rust-v0.180.0): `codex resume <id> --worktree` exits.
    # Without it, Codex asks whether to work in the conversation's own
    # directory, the worktree (tui/src/session_resume.rs).
    new_only_flags=("--worktree",),
    # The root session's id, measured in a tool call's environment (0.162.1)
    # and equal to its thread id there. A subagent's own thread is
    # CODEX_THREAD_ID; restarting the tab means its root. No pid comes with
    # it (exec_env.rs, rust-v0.162.1).
    session_id_env="CODEX_SESSION_ID",
    # On its own server a Codex holds its thread's rollout open, its
    # subagents' beside it; on the shared daemon it holds none (measured).
    held_record_prefix="rollout-",
    # From `codex --help` and `codex resume --help`, 0.180.0: the options
    # with no <value>, and the one whose value is <FILE>.... Every other
    # option takes one value. `--yolo` and `--not-so-yolo` are booleans the
    # help does not list (`codex --yolo --version` runs; `--full-auto` is
    # refused).
    bare_flags=(
        "--all", "--approve-for-me", "--cloud", "--dangerously-bypass-approvals-and-sandbox",
        "--dangerously-bypass-hook-trust", "--help", "--include-non-interactive",
        "--last", "--no-alt-screen", "--no-daemon", "--not-so-yolo", "--oss",
        "--search", "--strict-config", "--version", "--worktree", "--yolo", "-V", "-h"),
    variadic_flags=("--image", "-i"),
    # `codex --help`, 0.162.1 and 0.180.0. Of these only `resume` and `fork`
    # run a session in the terminal. `agents` browses the sessions there are,
    # and since 0.180.0 takes `--no-daemon` as they do; it is not given it.
    subcommands=(
        "agents", "app", "app-server", "apply", "archive", "cloud", "completion",
        "debug", "delete", "doctor", "exec", "exec-server", "features", "fork",
        "help", "login", "logout", "mcp", "migrate-nfs-db", "migrate-rollouts",
        "plugin", "queue", "remote-control", "resume", "review", "sandbox", "unarchive", "update"),
    session_subcommands=("fork", "resume"),
    sessions_dir=os.path.join(_codex_home(), "sessions"),
    title_mark="⁠",  # WORD JOINER
    # 0.162.1 keeps a managed daemon running with no parent at all, in
    # ~/.codex/app-server-daemon/workdir: `codex.exe app-server --listen
    # unix:// ... --managed-daemon` and `codex.exe app-server daemon
    # pid-update-loop`. Counted as sessions, they were two Codex tabs no
    # capture could find (measured 2026-10-15).
    #
    # `update` is the one a logon restore runs itself (`update_args`): still
    # going when the tabs are planned, it would read as the session of a saved
    # tab in its directory, and that tab would not be opened.
    services=("app-server", "update"),
    # Attached to that daemon, a tab is not where its session runs (measured,
    # 0.162.1): its tool calls and MCP servers are the daemon's children, so
    # `restart --self` cannot find its tab; its process holds none of its
    # thread's files; and ending it leaves its turn running in the daemon,
    # so a teardown that sees it exit has stopped nothing. With
    # `--no-daemon` all three are the tab's own again, and subagents still
    # work. `--remote` is refused alongside it (tui startup_orchestration.rs).
    own_server_flag="--no-daemon",
    shared_server_options=("--remote",),
    # At startup Codex stops at an "Update available" menu when a newer
    # version is out, in every tab of a restore (0.178.0, 2026-12-22).
    # `check_for_update_on_startup = false` in config.toml removes the menu;
    # this keeps Codex current without it. The standalone installer it runs
    # downloads nothing when current, and otherwise puts the release in a
    # directory of its own and retargets a junction (install.ps1).
    update_args=("update",),
)

AGENTS = {a.kind: a for a in (CLAUDE, CODEX)}

# Kind by image name (lowercase, as psutil reports it) and by launch binary.
BY_PROCESS = {a.process: a.kind for a in AGENTS.values()}
BY_BINARY = {a.binary: a.kind for a in AGENTS.values()}


def launching(kind, command: str, session_id: str = "") -> str:
    """What reloaded launches a session of `kind` with: the `command` it was
    captured running, or the kind's own, made to bring a conversation back
    (`resuming`) - `session_id` by name, where it is known
    (`resuming_exactly`) - on a server of its own (`own_server`)."""
    command = resuming(kind, command) or for_kind(kind).launch
    return own_server(kind, resuming_exactly(kind, command, session_id))


def resumes(kind, command: str) -> bool:
    """Whether `command` brings a conversation back, or starts an empty one.
    An empty command means the kind's own default.

    This matters because capture records what a session was actually running
    and the relaunch replays it. Someone who started a tab by typing plain
    `codex` gets plain `codex` back - a new thread, at the same directory,
    with none of the conversation in it. `restart` then reports success,
    having thrown the thing away that it exists to preserve.

    Not fixed by rewriting the command for a kind without `resume_latest`
    (Codex): there the warning before anything is exited is the answer. For
    Claude Code, `resuming` does rewrite it, at launch - a plain `claude`
    restored empty every time, and relaunches through its loop did too.
    """
    agent = for_kind(kind)
    argv = [value for _text, value in _ps_tokens(command or agent.launch)]
    return (bool(_resume_options(agent, _roles(agent, argv[1:])))
            or subcommand(kind, argv) in agent.resume_tokens)


def _resume_options(agent: Agent, roles: list) -> set:
    """The options among `roles` (`_roles`) that bring a conversation back.
    `--fork-session` only qualifies one; alone it resumes nothing."""
    return {option for role, option in roles if role == "option"
            and option in agent.resume_tokens} - {"--fork-session"}


_SESSION_ID = re.compile(r"[A-Za-z0-9-]{8,64}")


def resuming_exactly(kind, command: str, session_id: str) -> str:
    """`command` - a PowerShell command line - made to resume conversation
    `session_id` and no other, keeping every kept argument as written: the
    program too, which may be a full path (the smoke kit's fake agents).

    Whatever resume flag was there goes, with its value, and `--resume <id>`
    takes its place: bare `--resume` opens a picker and plain `claude` starts
    empty, and neither is a restart. The opening prompt goes too - after a
    `--`, or as a bare word no option claims - because resuming would send it
    into the conversation again.

    Codex names its conversation with a subcommand: `codex resume <id>`,
    the id straight after it, where no option can take it for a value. Its
    `resume` is a bare word to `_roles`, and goes with the prompt.

    Unchanged without an id, or with one that is not a plain id - it is
    spliced into PowerShell unquoted.
    """
    if not session_id or not _SESSION_ID.fullmatch(session_id):
        return command
    agent = for_kind(kind)
    (program, _value), *args = _ps_tokens(command or agent.launch)
    kept = [text for (text, _value), (role, option)
            in zip(args, _roles(agent, [value for _text, value in args]))
            if role != "word"
            and option not in agent.resume_tokens + agent.new_only_flags]
    if agent.resume_subcommand:
        return " ".join([program, agent.resume_subcommand, session_id] + kept)
    return " ".join([program] + kept + [agent.resume_by_id[0], session_id])


def conversation(kind, command: str) -> str:
    """The conversation `command` comes back to, or "" where it names none: it
    resumes the latest, opens a picker or starts a new one, as a fork does."""
    agent = for_kind(kind)
    values = [value for _text, value in _ps_tokens(command)[1:]]
    roles = _roles(agent, values)
    named = ""
    if agent.resume_subcommand:
        words = [value for value, (role, _o) in zip(values, roles) if role == "word"]
        # Beside `--last`, a word after the subcommand is a prompt.
        if words[:1] == [agent.resume_subcommand] and ("option", "--last") not in roles:
            named = words[1] if len(words) > 1 else ""
    for value, (role, option) in zip(values, roles):
        if option in agent.resume_by_id:
            named = value if role == "value" else value[len(option):].lstrip("=")
    if ("option", "--fork-session") in roles:
        return ""
    return named if _SESSION_ID.fullmatch(named) else ""


def resuming(kind, command: str) -> str:
    """`command`, made to bring a conversation back when Reloaded launches it.

    Two ways a captured command came back as no conversation at all, both
    measured on the user's tabs:

    - `--resume` with no id opens Claude Code's picker, and a restored tab sat
      at it: the session had been started by hand that way, and capture
      replays what it read. The bare flag becomes `resume_latest`.
    - A command with no resume flag starts an empty conversation. Captured
      from a session started as plain `claude`, every restore - and every
      relaunch through its tab's loop - came back empty, the long-running
      conversation out of reach. `resume_latest` is added.

    `resume_latest` is the directory's latest conversation, which is what the
    picker had at the top. This reverses `resumes`' rule against rewriting the
    user's flags, for a kind that has `resume_latest`: what Reloaded launches
    is a restore, and a restore that brings nothing back is not one. A command
    naming its conversation keeps that name.

    The opening prompt goes, for the reason `resuming_exactly` drops it: into a
    resumed conversation it is sent again, and its work done twice. Options
    are read the same way - a bare word no option claims is the prompt.
    """
    agent = for_kind(kind)
    if not command or not agent.resume_latest or not agent.resume_by_id:
        return command
    # Judged on what PowerShell passes, kept as written: `format_command`
    # quotes a whole `--system-prompt=has spaces` argument, and read raw that
    # option looked like prompt text and was dropped. The raw form is what is
    # rejoined, so the result is still the same valid PowerShell.
    tokens = _ps_tokens(command)
    roles = _roles(agent, [value for _text, value in tokens[1:]])
    kept = [tokens[0][0]]
    for i, ((text, value), (role, option)) in enumerate(zip(tokens[1:], roles)):
        if role == "word":
            continue  # the opening prompt: resuming would send it again
        if (role == "option" and option in agent.resume_by_id and value == option
                and roles[i + 1:i + 2] != [("value", option)]):
            text = agent.resume_latest  # bare: the picker
        kept.append(text)
    if not _resume_options(agent, roles):
        kept.append(agent.resume_latest)
    return " ".join(kept)


def fresh(kind, invocation: str) -> str:
    """`invocation` starting a new conversation instead of the directory's
    latest, for when it has none - or "" where nothing needs one.

    Measured, Claude Code 2.1.296: `--continue` in a directory with no
    conversation prints "No conversation found to continue" and exits 1 after
    about two seconds, so a repo first opened through Reloaded never started.
    Codex's `resume --last` (0.162.1) starts a new conversation instead, and
    a kind without `resume_latest` gets "".

    Only for an invocation whose one resume is the latest conversation. One
    naming its conversation fails for another reason, which a new
    conversation would hide.
    """
    agent = for_kind(kind)
    if not agent.resume_latest:
        return ""
    tokens = _ps_tokens(invocation)
    roles = _roles(agent, [value for _text, value in tokens[1:]])
    found = _resume_options(agent, roles)
    if not found or found & set(agent.resume_by_id):
        return ""
    # What is left takes no id: the latest conversation, its short form, and
    # the qualifier.
    return " ".join([tokens[0][0]] + [text for (text, _value), (role, option)
                                      in zip(tokens[1:], roles)
                                      if not (role == "option"
                                              and option in agent.resume_tokens)])


def follows_latest(kind, command: str) -> bool:
    """Whether reloaded launches `command` into whatever its directory's latest
    conversation is by then (`resuming`), not into one it names."""
    return bool(fresh(kind, launching(kind, command)))


def bringing_back(kind, command: str, session_id: str, alone: bool) -> str:
    """The command that brings back a session running `command` and seen in
    conversation `session_id`.

    By name (`resuming_exactly`): its command names the one it started in,
    which `/clear` leaves behind, or the directory's latest, which may be
    another session's. But the only session of its kind there (`alone`) that
    follows the latest goes on following it. Its tab's loop starts it again
    with this same command for as long as the tab is open, and a name would
    go back to the conversation from before the next `/clear`. The tab's
    first launch is by name all the same (deploy.launcher_command).

    One that could not be read stays "": in its place, the kind's default
    would be saved as what the session was running, and Codex's turns off
    approvals and the sandbox.
    """
    if not command or alone and follows_latest(kind, command):
        return command
    return resuming_exactly(kind, command, session_id)


def own_server(kind, command: str) -> str:
    """`command` with the kind's `own_server_flag`, as reloaded launches it.

    A policy, stated here rather than inferred, and the one rewrite of a
    captured Codex command: what reloaded's teardown, restart and `--self`
    rely on - a tab's process is its session, and its ending ends the work -
    holds only for a Codex with a server of its own (see the field). A tab a
    user opened on the shared daemon comes back on its own server the next
    time reloaded launches it; the conversation is the same one.

    Placed right after the program, or after a session subcommand (`resume`,
    `fork`) - before any `--` or prompt, where it is still read as an
    option. Left out where the command is already on its own server, names a
    remote one (looked for in every argument before `--`, so that a flag
    misread as taking a value cannot hide it), or runs a subcommand that is
    no session (`codex agents`).
    """
    agent = for_kind(kind)
    flag = agent.own_server_flag
    if not flag or not command:
        return command
    tokens = _ps_tokens(command)
    values = [value for _text, value in tokens[1:]]
    before_end = values[:values.index("--")] if "--" in values else values
    named = {value.split("=", 1)[0] for value in before_end}
    if flag in named or named & set(agent.shared_server_options):
        return command
    roles = _roles(agent, values)
    first = next((i for i, (role, _o) in enumerate(roles) if role == "word"), None)
    word = values[first] if first is not None else ""
    if word in agent.subcommands and word not in agent.session_subcommands:
        return command
    at = first + 2 if word in agent.session_subcommands else 1
    texts = [text for text, _value in tokens]
    return " ".join(texts[:at] + [flag] + texts[at:])


def subcommand(kind, argv: list) -> str:
    """The subcommand `argv` runs, "" for none: its first argument that is
    no option and no option's value - `codex -c x=1 app-server` runs
    app-server. As written: the CLIs match one by case, so `codex UPDATE` is
    a session with a prompt."""
    words = [value for value, (role, _o) in zip(argv[1:], _roles(for_kind(kind), argv[1:]))
             if role == "word"]
    return words[0] if words else ""


def _roles(agent: Agent, values: list) -> list:
    """What each argument after the program is, up to a `--`: ("option",
    its name), ("value", the option it belongs to), or ("word", "") - an
    opening prompt, which no option claims.

    Read as Claude Code's parser reads them, measured on 2.1.296. An option
    with a required value takes the next argument whatever it looks like:
    `--model --version` set the model to "--version". One with an optional
    value (`optional_flags`) takes it only if it does not look like an
    option: `--debug --version` printed the version. A variadic one takes
    each argument up to the next option. Judged by look alone, a value spelled
    like a resume flag - `--append-system-prompt -c` - was taken for one (#68).

    A value can be part of its option's own argument: after `=`, or straight
    after a short one (`-mgpt-5`; measured, Codex 0.180.0 reads `-sbogus` as
    `--sandbox bogus`). Such an option takes nothing more. Read as taking the
    next argument, `codex resume -mgpt-5 --last` kept its `--last` beside the
    conversation it was made to name.
    """
    roles, option, takes = [], "", "none"
    for value in values:
        if takes == "one" or (takes in ("maybe", "every") and not value.startswith("-")):
            roles.append(("value", option))
            takes = "every" if takes == "every" else "none"
        elif value == "--":
            break
        elif value.startswith("-"):
            option = value.split("=", 1)[0]
            if not option.startswith("--"):
                option = option[:2]
            roles.append(("option", option))
            takes = ("none" if value != option or option in agent.bare_flags
                     else "every" if option in agent.variadic_flags
                     else "maybe" if option in agent.optional_flags else "one")
        else:
            roles.append(("word", ""))
    return roles


# Claude Code's name for a directory's folder of conversations, from its
# source (2.1.296): every character but an ASCII letter or digit becomes `-`,
# and a name longer than this is cut and given a hash not reproduced here.
_CLAUDE_FOLDER_LIMIT = 200


def conversations_dir(kind, cwd: str) -> str:
    """The folder where `kind` keeps the conversations held in `cwd`, or ""
    where that is not known.

    Only Claude Code files them by directory. Codex files its sessions by
    date (see `sessions_dir`), so no folder answers the question for it.
    """
    if for_kind(kind) is not CLAUDE:
        return ""
    name = re.sub(r"[^a-zA-Z0-9]", "-", os.path.normpath(cwd))
    if len(name) > _CLAUDE_FOLDER_LIMIT:
        return ""
    return os.path.join(CLAUDE.sessions_dir, name)


def nothing_to_resume(kind, cwd: str) -> str:
    """The test, in the tab, that a resume of the latest conversation failed
    for want of one (`fresh`) - or "" where its folder of conversations is not
    known.

    Measured on Claude Code 2.1.296: it exits 1, and the directory's folder
    (`conversations_dir`) holds no conversation. Both, because neither alone
    is that failure. /exit returns 0, and so does declining Claude Code's
    folder-trust dialog. An exit 1 where a conversation exists is a resume
    that failed some other way: a new conversation there would become the
    latest, the one every later restart continues. The folder is looked at on
    every pass, since a restart can come before the first conversation exists
    or after.

    Not bounded by how long the session ran. In a directory not yet trusted,
    Claude asks first and looks for a conversation only once answered -
    measured, exit 1 at 35s - which is how a brand-new repo first opens. A
    session that was worked in has a conversation to show for it.
    """
    folder = conversations_dir(kind, cwd)
    if not folder:
        return ""
    return (f"$LASTEXITCODE -eq 1 -and "
            # The first file answers it: stop listing there, however many.
            f"-not (Get-ChildItem -LiteralPath {pwsh.literal(folder)} -Filter *.jsonl "
            f"-ErrorAction SilentlyContinue | Select-Object -First 1)")


_SINGLE = pwsh.SINGLE_QUOTES

_SAFE_EXE = re.compile(r"[A-Za-z0-9._+-]+")

# Everything PowerShell will not read as syntax: no space, no metacharacter.
# An allowlist rather than a list of things to escape, because the cost of
# forgetting one is a captured argument being executed as a command. `@` only
# after the first character: leading, `@name` is splatting, and PowerShell
# passed $null where `@session` was meant.
_SAFE_ARG = re.compile(r"[A-Za-z0-9._+=:/\\%-][A-Za-z0-9._+=:/\\@%-]*")


def _ps_arg(arg: str) -> str:
    """One captured argument, safe to paste into a PowerShell command line.

    A plain token is left alone, which keeps the common case (`resume`,
    `--last`) readable in a saved layout. Anything else is single-quoted
    (pwsh.literal), which nothing inside can escape - and so is `--%`, which
    bare stops PowerShell from parsing what comes after it.

    Double quotes would not do: PowerShell expands `$` inside them, so a
    captured argument holding `$(...)` would have run rather than been passed.
    """
    if arg != "--%" and arg and _SAFE_ARG.fullmatch(arg):
        return arg
    return pwsh.literal(arg)


def format_command(argv: list) -> str:
    """One process's argv as a command line safe to paste into PowerShell -
    the form `_ps_tokens` reads back.

    The executable is reduced to its bare name: an absolute path would pin the
    saved layout to one install location, and every agent binary is on PATH by
    the time readiness lets a deploy start.

    Returns "" when there is nothing usable, which the caller treats as "use
    the kind's default" rather than as a failure. A capture that dropped a tab
    because one cmdline was unreadable would be worse than one that relaunches
    it with default flags.

    The result is spliced into a PowerShell command by deploy.launcher_command,
    so every argument is quoted for PowerShell rather than only the ones with
    spaces in them. Single quotes, not double: PowerShell expands `$` inside
    double quotes, so a captured argument holding `$(...)` would have run.
    """
    if not argv:
        return ""

    exe = os.path.splitext(os.path.basename(argv[0]))[0]
    if not exe or not _SAFE_EXE.fullmatch(exe):
        # argv[0] is the command itself, so it cannot be quoted - quoting it
        # would make PowerShell print the name rather than run it. An
        # executable whose name is not a plain word is not something to invoke
        # on the strength of a guess; the kind's default is the safer answer.
        return ""
    return " ".join([exe] + [_ps_arg(a) for a in argv[1:]])


def _ps_tokens(command: str) -> list:
    """(text, value) for each argument of a PowerShell command line, in the
    form `format_command` writes: separated by whitespace outside quotes;
    inside single quotes - any of the five characters PowerShell reads as one -
    a doubled quote is a literal one. `text` is the raw token, `value` what
    PowerShell passes."""
    tokens, i, n = [], 0, len(command)
    while i < n:
        if command[i].isspace():
            i += 1
            continue
        start, value = i, []
        while i < n and not command[i].isspace():
            ch = command[i]
            if ch in _SINGLE or ch == '"':
                closers = _SINGLE if ch in _SINGLE else '"'
                i += 1
                while i < n:
                    if command[i] in closers:
                        if closers is _SINGLE and command[i + 1:i + 2] in tuple(_SINGLE):
                            value.append(command[i])  # doubled: a literal quote
                            i += 2
                            continue
                        break
                    value.append(command[i])
                    i += 1
            else:
                value.append(ch)
            i += 1
        tokens.append((command[start:i], "".join(value)))
    return tokens


def tab_label(kind, cwd: str) -> str:
    """The title reloaded gives a tab it opens: the directory's name, which
    is what the user sees, and the kind's invisible mark."""
    return tab_title(cwd) + for_kind(kind).title_mark


def title_kind(title: str) -> tuple[str, str | None]:
    """A tab title without its mark, and the kind the mark names - None for
    a title with none, which is a tab opened by hand, and could hold either
    kind."""
    for agent in AGENTS.values():
        if agent.title_mark and title.endswith(agent.title_mark):
            return title[:-len(agent.title_mark)], agent.kind
    return title, None


def for_kind(kind) -> Agent:
    """The agent for `kind`, defaulting to Claude Code.

    Defaulting rather than raising is what lets every layout written before a
    second kind existed keep working with no migration: an absent `agent` field
    reads as the only kind there used to be.
    """
    return AGENTS.get(str(kind or "").strip().lower(), CLAUDE)
