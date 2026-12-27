"""Unit tests for Scoop provider, search, Scoop-first install with WinGet fallback, and ensure_cli_tool."""

from __future__ import annotations

import sys

import pytest

from jarvis_one.platform import package_manager as pm
from jarvis_one.platform.package_manager import (
    DispatchResult,
    PackageRecord,
    _build_uninstall_command,
    _parse_scoop_list_output,
    _parse_scoop_search_output,
    _parse_winget_search_table,
    _windows_scoop_provider,
    default_providers,
    ensure_cli_tool,
    install_package,
    inventory_packages,
    is_valid_scoop_id,
    preview_uninstall,
    resolve_package,
    search_package,
)


# --------------------------------------------------------------------------- #
# Scoop ID validation & PackageRecord backward compatibility
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "value",
    [
        "jq",
        "7zip",
        "main/jq",
        "extras/vscode",
        "my-bucket/my_tool+1.2",
        "r",
        "versions/python312",
    ],
)
def test_is_valid_scoop_id_accepts_valid_ids(value: str):
    assert is_valid_scoop_id(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "-evil",
        "--global",
        "main/-evil",
        "-main/jq",
        "..",
        ".",
        "../jq",
        "main/..",
        "main/.",
        "a..b",
        "a/b/c",
        "/jq",
        "jq/",
        "main\\jq",
        "jq; calc.exe",
        "jq && whoami",
        "jq | Out-Null",
        "jq $(id)",
        "jq`whoami`",
        "jq app",
        "jq\nwhoami",
    ],
)
def test_is_valid_scoop_id_rejects_unsafe_ids(value: str):
    assert is_valid_scoop_id(value) is False


def test_package_record_scoop_id_backward_compatible():
    legacy = PackageRecord(id="winget:Acme.App", name="Acme", provider="winget", winget_id="Acme.App")
    assert legacy.scoop_id == ""
    assert legacy.removal_method == "winget"
    assert legacy.to_dict()["scoop_id"] == ""

    scoop_rec = PackageRecord(
        id="scoop:main/jq",
        name="jq",
        provider="scoop",
        scope="user",
        version="1.7.1",
        scoop_id="main/jq",
        source="scoop:main",
        quiet_uninstall_supported=True,
    )
    assert scoop_rec.removal_method == "scoop"
    assert scoop_rec.to_dict()["scoop_id"] == "main/jq"
    assert scoop_rec.to_dict()["removal_method"] == "scoop"


def test_build_uninstall_command_for_scoop(monkeypatch):
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: r"C:\Users\u\scoop\shims\scoop.ps1")
    monkeypatch.setattr(pm.shutil, "which", lambda name: r"C:\Windows\System32\powershell.exe" if name == "powershell" else None)

    pkg = PackageRecord(
        id="scoop:main/jq",
        name="jq",
        provider="scoop",
        scoop_id="main/jq",
    ).to_dict()
    method, argv, env, err = _build_uninstall_command(pkg)
    assert err == ""
    assert method == "scoop"
    assert env == {}
    assert argv[-3:] == [r"C:\Users\u\scoop\shims\scoop.ps1", "uninstall", "main/jq"]

    bad_pkg = {**pkg, "scoop_id": "main/jq; calc.exe", "removal_method": "scoop"}
    method, argv, env, err = _build_uninstall_command(bad_pkg)
    assert method == "none" and argv == [] and err == "invalid_scoop_id"


# --------------------------------------------------------------------------- #
# Scoop list parsing & provider
# --------------------------------------------------------------------------- #


def test_parse_scoop_list_modern_table_and_ansi():
    raw = "\n".join(
        [
            "\x1b[32mInstalled apps:\x1b[0m",
            "",
            "Name      Version  Source Updated             Info",
            "----      -------  ------ -------             ----",
            "7zip      24.08    main   2024-10-01 12:34:56",
            "ripgrep   14.1.1   main   2024-10-02 09:12:00 Global install",
        ]
    )
    records = _parse_scoop_list_output(raw)
    assert len(records) == 2
    assert records[0].name == "7zip"
    assert records[0].version == "24.08"
    assert records[0].scoop_id == "main/7zip"
    assert records[0].scope == "user"
    assert records[0].removal_method == "scoop"
    assert records[1].name == "ripgrep"
    assert records[1].scoop_id == "main/ripgrep"
    assert records[1].scope == "machine"


def test_parse_scoop_list_legacy_and_empty():
    legacy = "\n".join(
        [
            "Installed apps:",
            "  jq 1.7.1",
            "  git 2.47.0 [main]",
            "  fd 10.2.0 [main] *global*",
        ]
    )
    records = _parse_scoop_list_output(legacy)
    assert [r.scoop_id for r in records] == ["jq", "main/git", "main/fd"]
    assert records[2].scope == "machine"

    assert _parse_scoop_list_output("There aren't any apps installed.") == []
    assert _parse_scoop_list_output("") == []


def test_windows_scoop_provider_honest_unavailable_and_success(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: "")
    missing = _windows_scoop_provider()
    assert missing.provider == "scoop"
    assert missing.available is False
    assert missing.complete is False
    assert missing.error == "scoop_not_installed"

    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: r"C:\Users\u\scoop\shims\scoop.ps1")
    monkeypatch.setattr(pm.shutil, "which", lambda name: r"C:\pwsh.exe" if name == "pwsh" else None)
    captured = []

    def fake_dispatch(argv, env, timeout, stdout_limit=4000):
        captured.append(argv)
        return DispatchResult(
            ok=True,
            returncode=0,
            stdout="Name  Version Source\n----  ------- ------\njq    1.7.1   main\n",
        )

    monkeypatch.setattr(pm, "_default_dispatch", fake_dispatch)
    res = _windows_scoop_provider()
    assert res.available is True
    assert res.complete is True
    assert len(res.packages) == 1
    assert res.packages[0].scoop_id == "main/jq"
    assert captured[0][-2:] == [r"C:\Users\u\scoop\shims\scoop.ps1", "list"]

    # Timeout reports available=True, complete=False
    monkeypatch.setattr(pm, "_default_dispatch", lambda *a, **kw: DispatchResult(False, None, timed_out=True, error="provider_timeout"))
    timed = _windows_scoop_provider()
    assert timed.available is True
    assert timed.complete is False
    assert timed.error == "scoop_timeout"


def test_default_providers_wires_scoop_with_opt_out(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert "scoop" in default_providers()
    assert "scoop" not in default_providers(include_scoop=False)


def test_inventory_resolve_and_preview_with_scoop():
    scoop_pkg = PackageRecord(
        id="scoop:main/jq",
        name="jq",
        provider="scoop",
        scope="user",
        version="1.7.1",
        scoop_id="main/jq",
        source="scoop:main",
        quiet_uninstall_supported=True,
    )
    providers = {"scoop": lambda: pm.ProviderResult("scoop", True, (scoop_pkg,), complete=True)}
    inv = inventory_packages(query="main/jq", providers=providers)
    assert inv["count"] == 1
    assert inv["apps"][0]["scoop_id"] == "main/jq"

    resolved = resolve_package("main/jq", providers=providers)
    assert resolved["status"] == "exact"
    assert resolved["exact_match"]["removal_method"] == "scoop"

    prev = preview_uninstall("jq", providers=providers, running_windows_fn=lambda _: {"windows": []})
    assert prev["status"] == "ready"
    assert prev["can_uninstall_safely"] is True
    assert prev["removal_method"] == "scoop"


# --------------------------------------------------------------------------- #
# search_package
# --------------------------------------------------------------------------- #


def test_parse_search_outputs():
    scoop_table = "\n".join(
        [
            "Results from local buckets...",
            "",
            "Name    Version Source Binaries",
            "----    ------- ------ --------",
            "jq      1.7.1   main",
            "gojq    0.12.16 main   gojq.exe",
        ]
    )
    parsed = _parse_scoop_search_output(scoop_table)
    assert parsed == [
        {"provider": "scoop", "id": "main/jq", "name": "jq", "version": "1.7.1", "source": "main"},
        {"provider": "scoop", "id": "main/gojq", "name": "gojq", "version": "0.12.16", "source": "main"},
    ]

    scoop_legacy = "\n".join(
        [
            "'main' bucket:",
            "    jq (1.7.1)",
            "    gojq (0.12.16) --> includes 'gojq.exe'",
        ]
    )
    assert len(_parse_scoop_search_output(scoop_legacy)) == 2

    winget_table = "\n".join(
        [
            "Name   Id         Version Match   Source",
            "----------------------------------------",
            "jq     jqlang.jq  1.7.1           winget",
        ]
    )
    assert _parse_winget_search_table(winget_table) == [
        {"provider": "winget", "id": "jqlang.jq", "name": "jq", "version": "1.7.1", "source": "winget"}
    ]


def test_search_package_auto_and_validation(monkeypatch):
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: r"C:\scoop\scoop.ps1")
    monkeypatch.setattr(
        pm.shutil,
        "which",
        lambda name: r"C:\pwsh.exe" if name == "pwsh" else (r"C:\winget.exe" if name == "winget" else None),
    )

    calls = []

    def fake_runner(argv, env, timeout):
        calls.append(argv)
        if "search" in argv and "winget.exe" in argv[0]:
            return DispatchResult(
                True,
                0,
                stdout="Name  Id        Version Source\n----  --        ------- ------\njq    jqlang.jq 1.7.1   winget\n",
            )
        return DispatchResult(
            True,
            0,
            stdout="Name  Version Source\n----  ------- ------\njq    1.7.1   main\n",
        )

    res = search_package("jq", provider="auto", runner=fake_runner)
    assert res["ok"] is True
    assert res["sources_searched"] == ["scoop", "winget"]
    assert res["sources_failed"] == []
    assert res["count"] == 2
    assert {r["provider"] for r in res["results"]} == {"scoop", "winget"}
    assert len(calls) == 2

    bad_q = search_package("jq && whoami", runner=fake_runner)
    assert bad_q["ok"] is False and bad_q["error"] == "invalid_query"
    bad_p = search_package("jq", provider="apt", runner=fake_runner)
    assert bad_p["ok"] is False and bad_p["error"] == "invalid_provider"


def test_search_package_honest_when_providers_missing(monkeypatch):
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: "")
    monkeypatch.setattr(pm.shutil, "which", lambda name: None)
    res = search_package("jq", provider="auto")
    assert res["ok"] is False
    assert res["sources_searched"] == []
    assert {f["provider"] for f in res["sources_failed"]} == {"scoop", "winget"}


# --------------------------------------------------------------------------- #
# install_package
# --------------------------------------------------------------------------- #


def test_install_package_scoop_first_no_winget_call(monkeypatch):
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: r"C:\scoop\scoop.ps1")
    monkeypatch.setattr(
        pm.shutil,
        "which",
        lambda name: r"C:\pwsh.exe" if name == "pwsh" else (r"C:\winget.exe" if name == "winget" else None),
    )
    calls = []

    def fake_runner(argv, env, timeout):
        calls.append(argv)
        return DispatchResult(True, 0, stdout="Installing 'jq' (1.7.1)")

    res = install_package("main/jq", prefer="scoop", runner=fake_runner)
    assert res["ok"] is True
    assert res["provider"] == "scoop"
    assert res["package_id"] == "main/jq"
    assert len(calls) == 1
    assert calls[0][-2:] == ["install", "main/jq"]
    assert res["attempted"][0]["provider"] == "scoop"
    assert res["attempted"][0]["ok"] is True


def test_install_package_falls_back_to_winget(monkeypatch):
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: r"C:\scoop\scoop.ps1")
    monkeypatch.setattr(
        pm.shutil,
        "which",
        lambda name: r"C:\pwsh.exe" if name == "pwsh" else (r"C:\winget.exe" if name == "winget" else None),
    )
    calls = []

    def fake_runner(argv, env, timeout):
        calls.append(argv)
        if "scoop.ps1" in " ".join(argv):
            return DispatchResult(False, 1, stderr="Couldn't find manifest for 'jqlang.jq'")
        return DispatchResult(True, 0, stdout="Successfully installed")

    res = install_package("jqlang.jq", prefer="scoop", runner=fake_runner)
    assert res["ok"] is True
    assert res["provider"] == "winget"
    assert len(calls) == 2
    winget_argv = calls[1]
    assert winget_argv == [
        r"C:\winget.exe",
        "install",
        "--exact",
        "--id",
        "jqlang.jq",
        "--silent",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    assert [a["provider"] for a in res["attempted"]] == ["scoop", "winget"]
    assert res["attempted"][0]["ok"] is False
    assert res["attempted"][1]["ok"] is True


def test_install_package_rejects_invalid_id_and_prefer():
    called = []
    bad = install_package("jq; calc.exe", runner=lambda *a: called.append(a) or DispatchResult(True, 0))
    assert bad["ok"] is False
    assert bad["error"] == "invalid_package_id"
    assert bad["attempted"] == []
    assert called == []

    bad_flag = install_package("-evil", runner=lambda *a: called.append(a) or DispatchResult(True, 0))
    assert bad_flag["ok"] is False and bad_flag["error"] == "invalid_package_id"

    bad_pref = install_package("jq", prefer="choco")
    assert bad_pref["ok"] is False and bad_pref["error"] == "invalid_prefer_provider"


def test_install_package_honest_when_all_providers_unavailable(monkeypatch):
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: "")
    monkeypatch.setattr(pm.shutil, "which", lambda name: None)
    res = install_package("ripgrep")
    assert res["ok"] is False
    assert res["provider"] == ""
    assert [a["provider"] for a in res["attempted"]] == ["scoop", "winget"]
    assert all(a["available"] is False for a in res["attempted"])
    assert res["error"] == "winget_not_installed"


# --------------------------------------------------------------------------- #
# ensure_cli_tool
# --------------------------------------------------------------------------- #


def test_ensure_cli_tool_already_installed(monkeypatch):
    monkeypatch.setattr(pm.shutil, "which", lambda name: r"C:\tools\rg.exe" if name == "rg" else None)
    called = []
    res = ensure_cli_tool("rg", runner=lambda *a: called.append(a) or DispatchResult(True, 0))
    assert res["ok"] is True
    assert res["already_installed"] is True
    assert res["path"] == r"C:\tools\rg.exe"
    assert called == []


def test_ensure_cli_tool_delegates_to_install_package_with_map(monkeypatch):
    state = {"installed": False}
    monkeypatch.setattr(pm, "_find_scoop_binary", lambda: r"C:\scoop\scoop.ps1")

    def fake_which(name):
        if name == "pwsh":
            return r"C:\pwsh.exe"
        if name == "rg" and state["installed"]:
            return r"C:\Users\u\scoop\shims\rg.exe"
        return None

    monkeypatch.setattr(pm.shutil, "which", fake_which)
    calls = []

    def fake_runner(argv, env, timeout):
        calls.append(argv)
        state["installed"] = True
        return DispatchResult(True, 0, stdout="Installed ripgrep")

    res = ensure_cli_tool("rg", package_map={"rg": "main/ripgrep"}, runner=fake_runner)
    assert res["ok"] is True
    assert res["already_installed"] is False
    assert res["provider"] == "scoop"
    assert res["package_id"] == "main/ripgrep"
    assert res["path"] == r"C:\Users\u\scoop\shims\rg.exe"
    assert calls[0][-2:] == ["install", "main/ripgrep"]


def test_ensure_cli_tool_rejects_invalid_tool_name():
    res = ensure_cli_tool("rg; whoami")
    assert res["ok"] is False
    assert res["already_installed"] is False
    assert res["error"] == "invalid_tool_name"
