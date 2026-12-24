"""`win32.append_files` names the files a process has open for appending, from
that process's own handle table.

psutil's `open_files()` starts a thread per handle and kills the slow ones. On
a busy machine that left the capture unable to start another thread, and it
hung until Task Scheduler ended it. These tests read this process's own real
handles.
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

import pytest

import reloaded.win32 as win32_mod

pytestmark = pytest.mark.usefixtures("real_processes")

GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
# What Rust's OpenOptions asks for to append, and to read and append.
APPEND = 0x120116 & ~0x2
READ_APPEND = APPEND | GENERIC_READ
CREATE_NEW, OPEN_EXISTING, SHARE_ALL = 1, 3, 7


@pytest.fixture
def opened():
    """Opens a file or a pipe with exactly the access asked for, which
    Python's own open() does not: it appends with ordinary write access."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = k32.CreateNamedPipeW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, *[wintypes.DWORD] * 6, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handles = []

    def _keep(handle):
        assert handle != wintypes.HANDLE(-1).value, ctypes.WinError(ctypes.get_last_error())
        handles.append(handle)
        return handle

    def _open(path, access, disposition=CREATE_NEW):
        return _keep(k32.CreateFileW(str(path), access, SHARE_ALL, None, disposition, 0, None))

    def _pipe(name):
        return _keep(k32.CreateNamedPipeW(name, 3, 0, 1, 4096, 4096, 0, None))

    yield _open, _pipe
    for handle in handles:
        k32.CloseHandle(handle)


def _held(tmp_path) -> list[str]:
    return sorted(os.path.basename(p) for p in win32_mod.append_files(os.getpid())
                  if os.path.basename(os.path.dirname(p)) == tmp_path.name)


def test_only_files_open_for_appending_are_named(tmp_path, opened):
    open_, _pipe = opened
    open_(tmp_path / "append.jsonl", APPEND)
    open_(tmp_path / "read-append.jsonl", READ_APPEND)
    open_(tmp_path / "write.jsonl", GENERIC_WRITE)
    open_(tmp_path / "read-write.jsonl", GENERIC_READ | GENERIC_WRITE)

    assert _held(tmp_path) == ["append.jsonl", "read-append.jsonl"]


def test_a_file_open_twice_is_named_once(tmp_path, opened):
    """Twice would read as two conversations, so as neither."""
    open_, _pipe = opened
    open_(tmp_path / "append.jsonl", APPEND)
    open_(tmp_path / "append.jsonl", APPEND, OPEN_EXISTING)

    assert _held(tmp_path) == ["append.jsonl"]


def test_a_path_can_be_opened_as_it_is_given(tmp_path, opened):
    open_, _pipe = opened
    path = tmp_path / "rollout-ünï.jsonl"
    open_(path, APPEND)

    [given] = [p for p in win32_mod.append_files(os.getpid()) if p.endswith(path.name)]

    assert os.path.samefile(given, path)


def test_a_pipe_open_for_appending_is_not_a_file(tmp_path, opened):
    open_, pipe = opened
    name = rf"\\.\pipe\reloaded-test-{os.getpid()}"
    pipe(name)
    open_(name, APPEND, OPEN_EXISTING)

    assert not any("reloaded-test" in p for p in win32_mod.append_files(os.getpid()))


def test_a_handle_closed_since_it_was_listed_names_nothing():
    assert win32_mod._path_of(win32_mod._k32.GetCurrentProcess(), 0x7FFFFFF0) == ""


def test_a_process_that_cannot_be_opened_raises():
    """Pid 0 is the idle process, which nothing can open."""
    with pytest.raises(OSError):
        win32_mod.append_files(0)
