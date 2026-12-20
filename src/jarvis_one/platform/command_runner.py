"""Bounded capture and tree cleanup for noninteractive argv execution."""
from __future__ import annotations

import locale
import os
import signal
import subprocess
import time
from typing import BinaryIO

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    # Windows anonymous pipes do not support select(). Peek before reading
    # so a grandchild inheriting either handle cannot block the deadline.
    _peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
    _peek.argtypes = (
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD,
        wintypes.LPDWORD, wintypes.LPDWORD,
    )
    _peek.restype = wintypes.BOOL


def _read_ready(stream: BinaryIO) -> bytes:
    size = 65536
    if os.name == "nt":
        available = wintypes.DWORD()
        handle = msvcrt.get_osfhandle(stream.fileno())
        if not _peek(handle, None, 0, None, ctypes.byref(available), None):
            error = ctypes.get_last_error()
            if error in {109, 232, 233}:  # broken pipe, no data, disconnected
                return b""
            raise ctypes.WinError(error)
        size = min(size, available.value)
        if not size:
            return b""
    try:
        return os.read(stream.fileno(), size)
    except BlockingIOError:
        return b""


def _stop_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            taskkill = os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe")
            subprocess.run(
                [taskkill, "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=3, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=2)


def _decode(data: bytearray, limit: int) -> str:
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError:
        value = data.decode(locale.getpreferredencoding(False), errors="replace")
    # Retain a single extra character for the tool's truncation indicator.
    return value.replace("\r\n", "\n")[:limit + 1]


def run_command(argv, *, timeout, cwd, cancel=None, output_limit=8000,
                capture_output=True, text=True, shell=False, env=None):
    if shell or not (capture_output and text):
        raise ValueError("Expected a captured text argv command")
    if cancel is not None and cancel.is_set():
        raise subprocess.TimeoutExpired(argv, timeout)
    windows = os.name == "nt"
    if env is None:
        from .credential_broker import minimal_worker_env

        child_env = minimal_worker_env(os.environ)
    else:
        child_env = dict(env)
    proc = subprocess.Popen(
        argv, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, bufsize=0, start_new_session=not windows,
        creationflags=subprocess.CREATE_NO_WINDOW if windows else 0,
    )
    streams = (proc.stdout, proc.stderr)
    buffers = (bytearray(), bytearray())
    capacity = 8 * (output_limit + 1)
    try:
        if not windows:
            for stream in streams:
                os.set_blocking(stream.fileno(), False)
        deadline = time.monotonic() + timeout
        drain_until = None
        while True:
            now = time.monotonic()
            finished = proc.poll() is not None
            if finished:
                if drain_until is None:
                    drain_until = now + 0.1
                elif now >= drain_until:
                    break
            elif now >= deadline or (cancel is not None and cancel.is_set()):
                raise subprocess.TimeoutExpired(argv, timeout)
            received = False
            for stream, buffer in zip(streams, buffers):
                block = _read_ready(stream)
                if block:
                    received = True
                    buffer.extend(block[:capacity - len(buffer)])
            if not received:
                if finished:
                    break
                time.sleep(0.01)
        stdout, stderr = (_decode(data, output_limit) for data in buffers)
        return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
    finally:
        for stream in streams:
            stream.close()
        if proc.poll() is None:
            _stop_tree(proc)
