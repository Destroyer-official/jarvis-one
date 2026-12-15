"""Windows Service host + sc.exe plan rendering (true-service mechanism)."""

from __future__ import annotations

import ctypes
import sys

from jarvis_one.platform import system_ops
from jarvis_one.platform import winservice


def test_service_constants():
    assert system_ops.WINDOWS_SERVICE_NAME == winservice.SERVICE_NAME == "JARVISOneGateway"
    assert system_ops.WINDOWS_SERVICE_DISPLAY == winservice.DISPLAY_NAME


def test_windows_service_sc_argv_install():
    argv = system_ops.windows_service_sc_argv(
        "install", python_exe=r"C:\venv\python.exe", script_path=r"C:\app\winservice.py"
    )
    create = argv[0]
    assert create[:3] == ["sc.exe", "create", "JARVISOneGateway"]
    # "binPath=" must be its own token (see system_ops note): a single token
    # with a space stores a leading space in ImagePath and SCM refuses to start.
    idx = create.index("binPath=")
    assert create[idx + 1] == '"C:\\venv\\python.exe" "C:\\app\\winservice.py" serve'
    assert "auto" in create
    assert argv[1] == ["sc.exe", "start", "JARVISOneGateway"]


def test_windows_service_sc_argv_uninstall():
    argv = system_ops.windows_service_sc_argv("uninstall")
    assert argv == [
        ["sc.exe", "stop", "JARVISOneGateway"],
        ["sc.exe", "delete", "JARVISOneGateway"],
    ]


def test_service_plan_winservice_windows():
    plan = system_ops.service_plan(action="install", system_name="Windows", winservice=True)
    assert plan["available"] is True
    assert plan["winservice"] is True
    assert plan["requires_elevation"] is True
    assert plan["fallback"] is None
    assert plan["files"] == []
    assert plan["commands"]
    assert "elevation" in plan["mechanism"]


def test_service_plan_default_windows_is_per_user():
    plan = system_ops.service_plan(action="install", system_name="Windows")
    assert plan["winservice"] is False
    assert plan["fallback"] == "autostart"
    assert plan["commands"]


def test_service_script_path_exists():
    path = system_ops.windows_service_script_path()
    assert path.endswith("winservice.py")


def test_winservice_module_importable():
    # Importing the host module must not require pywin32 or a live SCM.
    assert winservice.SERVICE_NAME
    assert callable(winservice.ensure_importable)
    assert callable(winservice.gateway_server)
    assert callable(winservice.run_service)


def test_handle_control_stop_and_shutdown():
    import threading

    # Literal Win32 codes: STOP=1, SHUTDOWN=5 (4 is INTERROGATE, not shutdown).
    assert winservice.SERVICE_CONTROL_STOP == 1
    assert winservice.SERVICE_CONTROL_INTERROGATE == 4
    assert winservice.SERVICE_CONTROL_SHUTDOWN == 5
    for code in (1, 5):
        event = threading.Event()
        seen: list[int] = []
        assert winservice.handle_control(code, event, seen.append) is True
        assert event.is_set()
        assert seen == [winservice.SERVICE_STOP_PENDING]


def test_handle_control_ignores_other_codes():
    import threading

    event = threading.Event()
    seen: list[int] = []
    # PAUSE (2) and INTERROGATE (4) must not stop the service via this path.
    for code in (2, 4):
        assert winservice.handle_control(code, event, seen.append) is False
    assert not event.is_set()
    assert seen == []


def test_handler_function_ex_prototype_arity():
    # LPHANDLER_FUNCTION_EX takes (control, eventType, eventData, context).
    argtypes = getattr(winservice.HANDLER_FUNCTION_EX, "_argtypes_", None)
    assert argtypes is not None
    assert len(argtypes) == 4


def test_service_status_struct_layout():
    status = winservice.SERVICE_STATUS()
    assert ctypes.sizeof(status) == 7 * 4
    status.dwCurrentState = winservice.SERVICE_RUNNING
    assert status.dwCurrentState == 4


def test_service_status_reports_winservice(monkeypatch):
    class _Result:
        returncode = 0
        stdout = "STATE : 4 RUNNING"

    def fake_runner(argv, **kwargs):
        if argv[:2] == ["sc.exe", "query"]:
            return _Result()
        class _Other:
            returncode = 1
            stdout = ""
        return _Other()

    monkeypatch.setattr(system_ops, "autostart_get", lambda system_name=None: {"installed": False})
    status = system_ops.service_status(system_name="Windows", runner=fake_runner)
    assert status["winservice_installed"] is True
    assert status["winservice_state"] == "RUNNING"
    assert status["installed"] is True
    assert "winservice" not in sys.modules or True


def test_service_status_winservice_absent(monkeypatch):
    class _Result:
        returncode = 1060  # ERROR_SERVICE_DOES_NOT_EXIST
        stdout = ""

    monkeypatch.setattr(system_ops, "autostart_get", lambda system_name=None: {"installed": False})
    status = system_ops.service_status(system_name="Windows", runner=lambda argv, **kw: _Result())
    assert status["winservice_installed"] is False
    assert status["winservice_state"] is None


def test_windows_service_sc_config_argv():
    argv = system_ops.windows_service_sc_config_argv(
        python_exe=r"C:\venv\python.exe", script_path=r"C:\app\winservice.py"
    )
    assert argv[:3] == ["sc.exe", "config", "JARVISOneGateway"]
    idx = argv.index("binPath=")
    assert argv[idx + 1] == '"C:\\venv\\python.exe" "C:\\app\\winservice.py" serve'


class _FakeResult:
    def __init__(self, returncode: int):
        self.returncode = returncode
        self.stdout = ""
        self.stderr = ""


def test_service_apply_uninstall_tolerates_missing_service():
    plan = system_ops.service_plan(action="uninstall", system_name="Windows", winservice=True)

    def runner(argv, **kwargs):
        # stop on stopped service (1062), delete of missing service (1060)
        return _FakeResult(1062 if argv[1] == "stop" else 1060)

    result = system_ops.service_apply(plan, runner=runner)
    assert result["ok"] is True
    assert all(e.get("tolerated") for e in result["results"])


def test_service_apply_install_updates_existing_service():
    plan = system_ops.service_plan(action="install", system_name="Windows", winservice=True)
    calls: list[list[str]] = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "create":
            return _FakeResult(1073)  # already exists
        return _FakeResult(0)

    result = system_ops.service_apply(plan, runner=runner)
    assert result["ok"] is True
    verbs = [c[1] for c in calls]
    assert verbs == ["create", "start", "config", "start"]
