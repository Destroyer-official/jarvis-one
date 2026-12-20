"""
Windows Service host for the JARVIS ONE gateway.

Registered with ``sc.exe`` (see ``system_ops.windows_service_sc_argv``); the
service runs the same FastAPI/uvicorn gateway as ``jarvis up``. The SCM
handshake is implemented directly with ``ctypes``/``advapi32``
(``RegisterServiceCtrlHandlerExW`` + ``SetServiceStatus``) so the host works
when launched as a plain script path by ``sc.exe`` — no pywin32 hosting model
required. Installation needs an elevated token:
``jarvis service install --winservice --execute``.

Run directly by path (that is how ``sc.exe`` launches it), so this module
adds its own ``src`` directory to ``sys.path`` before importing the package.
Without the ``serve`` argument it runs the gateway in the console.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Optional

SERVICE_NAME = "JARVISOneGateway"
DISPLAY_NAME = "JARVIS ONE Gateway"
DESCRIPTION = "JARVIS ONE local-first AI gateway (kernel, memory, console)"

# SCM constants (winbase.h / winsvc.h)
SERVICE_WIN32_OWN_PROCESS = 0x00000010
# dwControlsAccepted bits (distinct namespace from control codes):
SERVICE_ACCEPT_STOP = 0x00000001
SERVICE_ACCEPT_SHUTDOWN = 0x00000004
# dwControl codes:
SERVICE_CONTROL_STOP = 0x00000001
SERVICE_CONTROL_PAUSE = 0x00000002
SERVICE_CONTROL_INTERROGATE = 0x00000004
SERVICE_CONTROL_SHUTDOWN = 0x00000005
SERVICE_STOPPED = 0x00000001
SERVICE_START_PENDING = 0x00000002
SERVICE_STOP_PENDING = 0x00000003
SERVICE_RUNNING = 0x00000004

# ctypes.WINFUNCTYPE exists only on Windows; fall back so this module stays
# importable (and unit-testable) elsewhere.
_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

# LPHANDLER_FUNCTION_EX: DWORD WINAPI (DWORD dwControl, DWORD dwEventType,
# LPVOID lpEventData, LPVOID lpContext)
HANDLER_FUNCTION_EX = _WINFUNCTYPE(
    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p
)


class SERVICE_STATUS(ctypes.Structure):
    # Use fixed 32-bit unsigned ints so the Win32 ABI layout matches 7*4=28 bytes
    # on both Windows and 64-bit Linux (where wintypes.DWORD may map to 8-byte c_ulong).
    _fields_ = [
        ("dwServiceType", ctypes.c_uint32),
        ("dwCurrentState", ctypes.c_uint32),
        ("dwControlsAccepted", ctypes.c_uint32),
        ("dwWin32ExitCode", ctypes.c_uint32),
        ("dwServiceSpecificExitCode", ctypes.c_uint32),
        ("dwCheckPoint", ctypes.c_uint32),
        ("dwWaitHint", ctypes.c_uint32),
    ]


def _service_main_type() -> Any:
    return _WINFUNCTYPE(None, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR))


class SERVICE_TABLE_ENTRY(ctypes.Structure):
    _fields_ = [
        ("lpServiceName", wintypes.LPWSTR),
        ("lpServiceProc", _service_main_type()),
    ]


def ensure_importable() -> None:
    """Make ``jarvis_one`` importable when launched as a bare script path."""
    here = Path(__file__).resolve()
    for candidate in (here.parents[2], here.parents[1]):
        if (candidate / "jarvis_one").is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))


def gateway_server() -> Any:
    """Build the uvicorn server for the gateway app (settings-driven host/port)."""
    import uvicorn

    os.environ.setdefault("JARVIS_PROFILE", "assistant")
    from jarvis_one.gateway.app import app
    from jarvis_one.platform.settings import load_settings

    gateway = load_settings().get("gateway") or {}
    host = str(gateway.get("host", "127.0.0.1"))
    port = int(gateway.get("port", 8000))
    from jarvis_one.gateway.state import validate_bind_auth

    validate_bind_auth(host)
    config = uvicorn.Config(app, host=host, port=port, log_level="info")
    return uvicorn.Server(config)


def handle_control(
    control: int,
    stop_event: threading.Event,
    report: Callable[[int], None],
) -> bool:
    """Service-control callback logic: STOP/SHUTDOWN request a clean exit."""
    if control in (SERVICE_CONTROL_STOP, SERVICE_CONTROL_SHUTDOWN):
        report(SERVICE_STOP_PENDING)
        stop_event.set()
        return True
    return False


def _svc_log(stage: str) -> None:
    """Diagnostic logging, only when JARVIS_WINSERVICE_DEBUG=1 (never in prod)."""
    if os.environ.get("JARVIS_WINSERVICE_DEBUG") != "1":
        return
    try:
        log = Path(__file__).resolve().parents[3] / "artifacts" / "winservice-debug.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{stage}\n")
    except Exception:  # noqa: BLE001
        pass


def run_service() -> Optional[int]:
    """SCM entry point. Returns None when not launched by SCM (console debug).

    Flow: main thread calls StartServiceCtrlDispatcher, SCM invokes
    ServiceMain on a new thread, ServiceMain registers the control handler
    (RegisterServiceCtrlHandlerExW), reports START_PENDING/RUNNING via
    SetServiceStatus, and serves until a STOP/SHUTDOWN control arrives.
    """
    _svc_log("run_service entered")
    advapi32 = ctypes.WinDLL("advapi32", use_errno=True)

    handler_type = HANDLER_FUNCTION_EX

    advapi32.RegisterServiceCtrlHandlerExW.argtypes = [
        wintypes.LPCWSTR,
        handler_type,
        ctypes.c_void_p,
    ]
    advapi32.RegisterServiceCtrlHandlerExW.restype = wintypes.HANDLE
    advapi32.SetServiceStatus.argtypes = [wintypes.HANDLE, ctypes.POINTER(SERVICE_STATUS)]
    advapi32.SetServiceStatus.restype = wintypes.BOOL
    advapi32.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(SERVICE_TABLE_ENTRY)]
    advapi32.StartServiceCtrlDispatcherW.restype = wintypes.BOOL

    stop_event = threading.Event()
    status_handle: list[Any] = [None]
    current_state: list[int] = [SERVICE_STOPPED]
    result: list[int] = [0]

    def report(state: int, *, checkpoint: int = 0, wait_hint: int = 0, win32_exit: int = 0) -> bool:
        status = SERVICE_STATUS()
        status.dwServiceType = SERVICE_WIN32_OWN_PROCESS
        status.dwCurrentState = state
        # Controls are only accepted while RUNNING (0 in pending/stopped states).
        status.dwControlsAccepted = (
            SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN if state == SERVICE_RUNNING else 0
        )
        status.dwWin32ExitCode = win32_exit
        status.dwServiceSpecificExitCode = 0
        status.dwCheckPoint = checkpoint
        status.dwWaitHint = wait_hint
        ctypes.set_errno(0)
        ok = advapi32.SetServiceStatus(status_handle[0], ctypes.byref(status))
        err = ctypes.get_errno()
        if ok:
            current_state[0] = state
        _svc_log(f"SetServiceStatus({state}) -> {ok} err={err}")
        return bool(ok)

    def _handler(
        control: int, _event_type: int, _event_data: Any, _context: Any
    ) -> int:
        if control == SERVICE_CONTROL_INTERROGATE:
            report(current_state[0])
            return 0
        handle_control(control, stop_event, lambda state: report(state))
        return 0

    handler = handler_type(_handler)

    def service_main(_argc: int, _argv: Any) -> None:
        _svc_log("ServiceMain entered")
        ctypes.set_errno(0)
        handle = advapi32.RegisterServiceCtrlHandlerExW(SERVICE_NAME, handler, None)
        _svc_log(f"RegisterServiceCtrlHandlerExW -> {handle} err={ctypes.get_errno()}")
        if not handle:
            result[0] = 1
            return
        status_handle[0] = handle

        # Report START_PENDING before the heavy imports so SCM does not time out.
        if not report(SERVICE_START_PENDING, checkpoint=1, wait_hint=30000):
            _svc_log("failed to report START_PENDING; aborting")
            result[0] = 1
            return
        _svc_log("reported START_PENDING")
        try:
            server = gateway_server()
        except Exception:  # noqa: BLE001 - report failure to SCM, then exit
            import traceback

            _svc_log("gateway_server failed:\n" + traceback.format_exc())
            report(SERVICE_STOPPED, win32_exit=1)
            result[0] = 1
            return
        _svc_log("gateway_server built")

        if stop_event.is_set():
            # STOP arrived during startup: never report RUNNING after STOP_PENDING.
            report(SERVICE_STOPPED)
            result[0] = 0
            return

        thread = threading.Thread(target=server.run, daemon=True, name="jarvis-gateway")
        thread.start()
        _svc_log("gateway thread started")

        # Report RUNNING only after the server is actually serving; a thread
        # that dies during startup must surface as STOPPED-with-error.
        import time as _time

        deadline = _time.monotonic() + 30
        exit_reason = "deadline"
        try:
            while not stop_event.is_set():
                if not thread.is_alive():
                    _svc_log("gateway thread died during startup")
                    report(SERVICE_STOPPED, win32_exit=1)
                    result[0] = 1
                    return
                started = getattr(server, "started", None)
                # uvicorn versions differ: `started` is an asyncio.Event in
                # some, a plain bool in others.
                is_started = started.is_set() if hasattr(started, "is_set") else bool(started)
                if is_started:
                    exit_reason = "started"
                    break
                if _time.monotonic() >= deadline:
                    exit_reason = "deadline"
                    break
                stop_event.wait(0.1)
        except Exception:  # noqa: BLE001 - log; never die silently in ServiceMain
            import traceback

            _svc_log("bind-wait loop failed:\n" + traceback.format_exc())
            report(SERVICE_STOPPED, win32_exit=1)
            result[0] = 1
            return
        _svc_log(f"bind-wait loop exit: {exit_reason}")

        if stop_event.is_set():
            server.should_exit = True
            thread.join(timeout=15)
            report(SERVICE_STOPPED)
            result[0] = 0
            return

        report(SERVICE_RUNNING)
        while not stop_event.wait(0.5):
            if not thread.is_alive():
                _svc_log("gateway thread died while running")
                report(SERVICE_STOPPED, win32_exit=1)
                result[0] = 1
                return
        server.should_exit = True
        thread.join(timeout=15)
        report(SERVICE_STOPPED)
        result[0] = 0

    service_main_cb = _service_main_type()(service_main)
    table = (SERVICE_TABLE_ENTRY * 2)()
    table[0].lpServiceName = SERVICE_NAME
    table[0].lpServiceProc = service_main_cb
    # table[1] stays zero-initialised: {NULL, NULL} terminator. (Assigning
    # None to the function-pointer field raises TypeError.)

    ctypes.set_errno(0)
    ok = advapi32.StartServiceCtrlDispatcherW(ctypes.byref(table[0]))
    err = ctypes.get_errno()
    _svc_log(f"StartServiceCtrlDispatcherW -> {ok} err={err}")
    if not ok:
        # FALSE here means the dispatcher connection failed (typically 1063,
        # ERROR_FAILED_SERVICE_CONTROLLER_CONNECT, when not launched by SCM).
        # errno capture via ctypes is unreliable for this call, and a FALSE
        # return from this function only happens on connect failure, so any
        # immediate FALSE is treated as "not under SCM" (console debug).
        return None
    return result[0]


def main(argv: Optional[list[str]] = None) -> int:
    _svc_log(f"main argv={sys.argv!r}")
    ensure_importable()
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        from jarvis_one.platform.paths import REPO_ROOT

        os.chdir(REPO_ROOT)
    except Exception:  # noqa: BLE001 - service must still try to start
        pass

    if args and args[0] == "serve":
        rc = run_service()
        if rc is None:
            # Not launched by SCM (console debugging): serve directly.
            gateway_server().run()
            return 0
        return rc
    gateway_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
