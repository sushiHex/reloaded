# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`AGENTS.md` carries the same project conventions in a tool-neutral form; keep the two consistent when either changes.

## Commands

```powershell
python -m pip install -e ".[dev]"      # editable install + pytest, pytest-xdist
python -m pytest -v -n logical --dist loadgroup   # full suite, as CI runs it
python -m pytest -q                    # the same, serially
python -m pytest tests/test_layout.py -q                                   # one module
python -m pytest tests/test_layout.py::test_every_field_survives_a_roundtrip -q  # one test
python -m pip wheel . --no-deps -w dist                                    # build
python -m reloaded status              # inspect saved vs. live sessions
python -m reloaded up --dry-run        # preview a deployment without opening tabs
python tools/smoke.py setup --fake alpha:claude  # live smoke test: takes the desktop's focus; see docs/smoke-testing.md
```

No formatter or linter is configured. CI (`.github/workflows/ci.yml`) is `windows-latest` with Python 3.9 (the floor) and 3.14.

## Hard constraints

- **Windows-only, not by preference.** `win32.py` calls `ctypes.WinDLL("user32")` at import time; `ctypes.WinDLL` does not exist on other platforms. The test suite runs without a live desktop or real Windows Terminal, but only on Windows.
- **Python 3.9 floor.** Every module opens with `from __future__ import annotations`, which is what makes `list[int]` / `str | None` legal on 3.9. Keep that import when adding a module.
- **The checkout is live** once `install-tasks` has run from it: the five-minute capture task and the logon launcher put the directory of the `reloaded` package they were installed from on `sys.path`, so they run whatever is checked out there, uncommitted edits included, until reinstalled from elsewhere. Develop in a `git worktree` and keep that checkout on `master`.
- Runtime dependencies are `psutil` (process identity) and `uiautomation` (Windows Terminal tab strip). A missing `psutil` degrades to 0 live sessions; a missing `uiautomation` raises `tabs.UIAUnavailable`.

## The blast door (`tests/conftest.py`)

An autouse fixture blocks everything that can touch the real desktop, or the user's own data. This is not defensive ceremony: a rename of `send_exit_keystrokes` left several tests stubbing a dead name, the real sender ran, and six live Claude Code sessions died in 31 seconds.

The guard sits on what cannot be renamed away — the `uiautomation` module itself (replaced with a poisoned stand-in), `win32.set_foreground`, the four `user32` calls that *change* a window (`PostMessageW`, `SetWindowPlacement`, `ShowWindow`, `SetForegroundWindow`), and `subprocess.Popen` for `wt`/`claude`/`codex`/`wscript`/`pyw`, for a command line naming an agent's program by its path, which is how a shell is told to start one, and for a script calling a scheduled-task cmdlet it does not define itself: the five-minute capture is the user's own task. `is_foreground` is pinned to `True`, and the machine has no processes (`real_processes` gives a test the real ones), so the suite does not depend on what the developer has open.

The user's data is out of reach rather than refused. `CLAUDE_CONFIG_DIR`, `CODEX_HOME` and `APPDATA`, which holds the Startup folder, are set before `reloaded` is imported to a path under a file, where nothing exists and nothing can be made; `paths.state_dir` is a temporary directory. A test that wants one points at its own.

A test that needs one of these substitutes its own fake (monkeypatch inside a test wins over the fixture). Never weaken the fixture to make a test pass, and never stub by name where the guard is at the module or syscall boundary. `tests/test_the_blast_door.py` falls into the guard on purpose to prove it still holds, and is marked `trips_the_blast_door` for it.

A refusal alone can be swallowed: production code that reads the tab strip catches its errors (an unreadable strip reads as "no tabs"), so a test could reach the poisoned `uiautomation` and still pass. Every refusal, of anything above, is therefore recorded, and the autouse fixture fails any unmarked test that has one. A test that fails that way needs its own stub for what it reached.

## Architecture

Layered bottom-up; each layer only reads what Windows and the agent CLIs already record, so no session cooperation is required:

- `win32.py` — ctypes geometry, monitor enumeration, DPI. Declares per-monitor-DPI-v2 awareness at import so coordinates are deterministic regardless of whether `uiautomation` was imported first.
- `discover.py` — live sessions from `psutil` ancestry, plus titles from Claude transcripts (bounded head/tail reads; transcripts reach hundreds of MB).
- `tabs.py` — Windows Terminal tabs via UI Automation. WT is one XAML surface, so tabs are unreachable through Win32; the window title only reflects the *active* tab.
- `layout.py` — the persisted model (`Monitor`/`Window`/`Tab`/`Layout`), atomic per-pid writes, `clamp_rect` re-anchoring.
- `capture.py` / `deploy.py` / `teardown.py` — snapshot, launch, graceful quit. One deployment path serves interactive `up`, full `restart`, and unattended logon restore.
- `relaunch.py` — `restart --self`: ends its own session by exact pid and has its tab's loop, or a detached helper typing into a hand-started shell, bring it back.
- `__main__.py` — argparse dispatch; all `cmd_*` functions live here.

State lives under `~/.reloaded/` (`layouts/`, `restart/`, `relaunch/`, `attempts/`, `refusals/`, `parked/`, `reloaded.log`). Never commit it.

### Invariants that bite

- **`agents.py` is the only place agent kinds differ.** Process name, PATH binary, default launch command, quit keystrokes, resume tokens. Everything else — placement, geometry, restart markers, staggered launch — is identical for Claude Code and Codex. Adding a per-kind branch elsewhere is almost always wrong. Every fact in that file was measured on a live machine; the module docstring says why inference has repeatedly produced confident wrong answers here.
- **All Windows path comparison goes through `paths.norm`.** A cwd from `psutil`, one from a transcript, and one from the layout file only agree after `normcase(normpath(...))`.
- **A persisted field needs a default, and a reader if JSON does not hold its type.** The dataclasses in `layout.py` are the file format: `asdict()` writes every field and `layout._read` loads every field, converting by its declared type as spelled there (`layout._READERS`; a type not listed is taken as the file holds it, so a nested dataclass or a tuple needs an entry). The default is what keeps older layouts loading — an absent `agent` reads as Claude Code, which is what made the second agent kind a migration-free addition. A key present but `null` defeats a default; `Tab.__post_init__` handles that for the fields it names. `tests/test_layout.py::test_every_field_survives_a_roundtrip` guards the round trip.
- **The README's Commands table is tested.** `tests/test_readme.py` asserts every argparse subcommand appears in `README.md`; adding or renaming one without touching the README fails CI.
- **Restart markers** live under `~/.reloaded/restart/` as `shell-<shell pid>.marker`, consumed exactly once by the tab's own PowerShell loop, TTL 120s. One holds `restart`, `stop` (`down`), or a command to run instead. Every request goes to the session's shell's marker, whatever the tab runs; no sibling tab reads it. A running loop's PowerShell cannot be changed, so each launcher opens with its version (`$rlV=<discover.LOOP_VERSION>;`) and `discover.Shell.loop` reads it off the shell's command line: **current** reads only its own marker and claims it by renaming to `.taken`, so a caller's delete and its claim cannot both win; **retired** (any other version) is refused by `restart <repo>` and `/relaunch` with advice to reopen, and is written no `stop`; **hand** (a plain shell, or one an earlier restart put the loop in, which its command line does not show) is sent the same requests, and is brought back by `relaunch.bring_back_into_shell` when nothing took one. A request the loop cannot claim, read, or that is expired ends the loop rather than relaunching forever. There is no generation or nonce, so overlapping restarts of one session collapse into one.
- **Commands are read as Claude Code's parser reads them.** `agents._roles` is the one walk behind `agents.launching`, the one composition of what a tab runs, and behind `resumes` and `fresh`: a required option value takes the next argument even when it starts with `-` (`--model --version` sets the model), an optional `[value]` does not. An option missing from `bare_flags` / `variadic_flags` / `optional_flags` reads as taking the next argument, so refresh them from `claude --help` when Claude's options change.
- **A directory's Claude conversations are in `agents.conversations_dir(kind, cwd)`.** The path with every non-alphanumeric character replaced by `-`, under `projects` in `CLAUDE_CONFIG_DIR` or `~/.claude`. The tab's new-conversation fallback (`agents.nothing_to_resume`) runs only where that folder holds no `*.jsonl`, so a wrong folder reads as "no conversation" — the unsafe direction, where a new conversation becomes the latest one every restart resumes.
- **A tab reloaded opens is titled `agents.tab_label(kind, cwd)`**: the directory's name and the kind's invisible mark, which is the only thing telling a directory's Claude tab from its Codex one. Read a title from the tab strip through `agents.title_kind`, and compare it with `tab_label`, never with `paths.tab_title`, which is the bare name used as a repo argument.
- **A session's conversation comes from its process, through `discover.held_thread`**: the rollout a Codex holds open, or the `sessions/<pid>.json` Claude Code keeps, checked against the process's start time. Its command line names the conversation it started in, not the one it is in after `/clear`; `agents.bringing_back` makes the command that is saved.
- **Teardown acts on a tab only one session fits** (directory, window, kind mark), and a full restart only on the sessions its own relaunch starts again (`deploy.brought_back`). Anything else is left running and named; never pick one.
- **Teardown verifies process exit, not keystrokes sent.** A prompt or side conversation can eat `/exit` or a Ctrl+C. Nothing is force-killed; a holdout is reported.
- **Transcripts are read, never written.** Claude Code resumes one with a damaged end by itself (measured; `docs/architecture.md`), and nothing here can tell damage from a record a running session is halfway through.

## Testing conventions

Files `test_*.py`, functions `test_<behavior>`. Use `tmp_path` for filesystem state and `monkeypatch` for OS boundaries. The suite deliberately runs real PowerShell to exercise the launcher loop and relaunch script — what is forbidden is opening a terminal window or starting an agent. Add a regression test for behavior changes, and a serialization round-trip test when layout fields change.

Shared fakes, opt-in from `conftest.py` (`tests/fakes.py`), each at a boundary rather than a function name:
- `fake_clock` — virtual `time.time`/`monotonic`/`sleep`. A wait loop runs to production's own timeout instantly; don't shrink `*_SECONDS` constants to make a test fast.
- `fake_processes` — one machine behind `win32.process_table`, `win32.tab_shells` and psutil (`discover._ps`), so discovery and `same_process` run for real.
- `fake_desktop` — Terminal windows, where they are, and their tabs, behind a recording `uiautomation` module, so `select_tab`/`send_quit_keystrokes` run for real; `key_log` records keys and sleeps in order.
- `shell_exe` — each installed PowerShell (pwsh 7, Windows PowerShell 5.1) for a test running generated script in a real shell. CI sets `RELOADED_REQUIRE_SHELLS`, so a missing shell fails instead of skipping.

The suite runs under pytest-xdist: state goes through `tmp_path` or the redirected `paths.state_dir`, never a shared path. Tests sharing one expensive batch (a PowerShell start) carry one `xdist_group`.

## Mainframe

- Search before answering from training data: `mcp__mainframe__search("specific technical terms")`
- Use specific nouns and function names, not natural language questions
- One topic per search. Multi-topic queries scatter results.
- Trust `rerank_score` (higher = better). Above 0.85 is strong. Below 0.3 is noise.
- `limit=2-3` for targeted lookups, `limit=5-10` for exploratory coverage
- After adding `research/` or `docs/` files, run `mcp__mainframe__sync_index` to index them
- Cross-project results are expected — knowledge from any repo is available here

## Commits and docs

Conventional Commits, scoped: `fix(tabs): confirm tab focus`, `feat(reloaded): ...`, `test: ...`. Distinguish mocked tests from live verification in PR descriptions. Knowledge goes in `docs/` (architecture, usage, automation, design notes) — no loose `.md` files in the repository root.
