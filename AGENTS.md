# Repository Guidelines

## Project Structure & Module Organization

`reloaded/` contains the Windows Terminal launcher for Claude Code and Codex CLI. `__main__.py` handles CLI commands; `agents.py` defines agent differences; `capture.py`, `deploy.py`, and `teardown.py` manage session lifecycles. `layout.py` owns persisted models and geometry, while `tabs.py` and `win32.py` wrap desktop integration. Supporting modules cover discovery, transcripts, readiness, editing, and scheduled tasks.

`tests/` contains pytest suites and shared fixtures in `conftest.py`. `docs/` holds session-identity notes and design plans. `.github/workflows/ci.yml` defines Windows CI. `tools/smoke.py` drives the live smoke test against throwaway repos (`docs/smoke-testing.md`); it touches the real desktop and is never run by the suite. There is no separate assets directory.

## Build, Test, and Development Commands

Develop on Windows with Python 3.9+; CI tests Python 3.9 and 3.14. Live operation requires Windows Terminal, the relevant agent CLI on PATH, and PowerShell (7 preferred; 5.1 supported).

- `python -m pip install -e ".[dev]"`: install editable source, pytest and pytest-xdist.
- `python -m pip wheel . --no-deps -w dist`: build a wheel using the configured setuptools backend.
- `python -m pytest -v -n logical --dist loadgroup`: run the suite in parallel, matching CI (`python -m pytest -q` runs it serially).
- `python -m pytest tests/test_layout.py -q`: run a focused module.
- `python -m reloaded status`: inspect saved and live sessions.
- `python -m reloaded up --dry-run`: preview deployment.
- `python -m reloaded edit`: open the interactive layout editor.

Once `install-tasks` has run from a checkout, the five-minute capture task and the logon launcher import that checkout's files directly, uncommitted edits included, until reinstalled from elsewhere. Develop in a `git worktree` and keep that checkout on `master`.

## Coding Style & Naming Conventions

Use four-space indentation, snake_case functions/modules, PascalCase classes, and UPPER_CASE constants. Follow surrounding type hints, dataclasses, and module docstrings; keep Python 3.9 compatibility. No formatter or linter is configured. Centralize agent differences in `agents.py` and normalize Windows path comparisons through `paths.norm`. Read agent command lines only through `agents._roles`, which follows Claude Code's own parser; refresh its flag tables from `claude --help` when Claude's options change. Compose what a tab runs only with `agents.launching`. Title tabs with `agents.tab_label`, whose invisible kind mark is the only thing telling a directory's Claude tab from its Codex one; read titles from the tab strip through `agents.title_kind`. Find a directory's Claude conversations only through `agents.conversations_dir`, which honors `CLAUDE_CONFIG_DIR`: the new-conversation fallback treats an empty folder as "no conversation".

## Testing Guidelines

Name files `test_*.py` and functions `test_<behavior>`. Use `tmp_path` for filesystem state and `monkeypatch` for OS boundaries. Preserve the autouse desktop guards in `tests/conftest.py`; substitute deliberate fakes for keystrokes, window mutations, terminal/agent spawning, and scheduled-task scripts. Any test that reaches what they refuse fails, even where production code swallows the error, unless it is marked `trips_the_blast_door`. The agents' homes and the Startup folder point where nothing exists, and the machine has no processes; `real_processes` gives a test the real ones. Prefer conftest's shared fakes, which sit at a boundary rather than a function name: `fake_clock` (virtual time, so waits run to production's own timeouts instantly instead of shrinking `*_SECONDS` constants), `fake_processes` (one machine behind `win32.process_table` and psutil), `fake_desktop` (Terminal tabs behind a recording `uiautomation`), and `shell_exe` (each installed PowerShell, pwsh 7 and 5.1; CI sets `RELOADED_REQUIRE_SHELLS` so a missing one fails). The suite runs under pytest-xdist, so keep state in `tmp_path` or the redirected state directory, and put tests sharing one batch in one `xdist_group`. Add regression tests for behavior changes and serialization round trips when changing layout fields. No numerical coverage threshold is configured.

## Commit & Pull Request Guidelines

Follow history's Conventional Commit style: `fix(tabs): confirm tab focus`, `feat(reloaded): ...`, or `test: ...`. Keep commits focused. PRs should describe the problem, resulting behavior, related issues, and validation commands/results. Include screenshots or terminal output for visible changes and distinguish mocked tests from live verification.

## State & Compatibility

Read a session's conversation only through `discover.held_thread`, and never write a transcript: Claude Code resumes a damaged one itself. Teardown acts on a tab only where exactly one session fits it, and a full restart only on sessions its relaunch starts again (`deploy.brought_back`); leave the rest running and name them.

Runtime layouts, logs, and restart markers live under `~/.reloaded/`. Keep local state out of commits. Preserve atomic layout writes and backward-compatible defaults: `layout.py`'s dataclasses are the file format, so a new persisted field needs a default, and an entry in `layout._READERS` if JSON does not hold its type.

A tab's loop keeps the PowerShell it was launched with. Send restart and stop requests only to the shell's own marker (`shell-<pid>.marker`), and raise `discover.LOOP_VERSION` whenever what is written there, or how the loop reads it, changes. Branch on `discover.Shell.loop`: a loop of another version is refused with advice to reopen the tab, and hand-started shells are brought back through `relaunch.bring_back_into_shell`.
