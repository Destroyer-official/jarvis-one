"""Comprehensive tests for generic package inventory, resolution, removal, and dual-source verification (D10)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jarvis_one.platform import package_manager as pm
from jarvis_one.platform.package_manager import (
    DispatchResult,
    PackageRecord,
    ProviderResult,
    _build_uninstall_command,
    _parse_appx_json,
    _parse_winget_list_table,
    inventory_packages,
    is_valid_appx_fullname,
    is_valid_msi_guid,
    is_valid_winget_id,
    preview_package_action,
    preview_uninstall,
    resolve_package,
    uninstall_package,
    verify_package_absence,
)
from jarvis_one.plugins.system_os.plugin import SystemOSPlugin


def _pkg(**overrides) -> PackageRecord:
    base = dict(
        id="winget:Acme.ZyloxPad",
        name="ZyloxPad",
        provider="winget",
        scope="user",
        publisher="Acme Corp",
        version="2.4.1",
        architecture="x64",
        winget_id="Acme.ZyloxPad",
        source="winget",
        quiet_uninstall_supported=True,
    )
    base.update(overrides)
    return PackageRecord(**base)


def test_strict_identifier_validators_block_injection():
    assert is_valid_msi_guid("{12345678-1234-1234-1234-123456789ABC}")
    assert not is_valid_msi_guid("{12345678-1234-1234-1234-123456789ABC}; calc.exe")
    assert not is_valid_msi_guid("12345678-1234-1234-1234-123456789ABC")

    assert is_valid_winget_id("Acme.ZyloxPad")
    assert not is_valid_winget_id("-evil")
    assert not is_valid_winget_id("Acme.App && whoami")
    assert not is_valid_winget_id("Acme.App $(id)")

    assert is_valid_appx_fullname("Acme.QuantaNote_1.2.3.0_x64__8wekyb3d8bbwe")
    assert not is_valid_appx_fullname("Acme.App; Remove-Item C:\\")
    assert not is_valid_appx_fullname("Acme.App | Out-Null")


@pytest.mark.parametrize(
    ("action", "expected_verb"),
    (("install", "install"), ("upgrade", "upgrade")),
)
def test_preview_package_action_is_typed_and_side_effect_free(action, expected_verb):
    dispatched = []
    plan = preview_package_action(action, "Acme.ZyloxPad")

    assert plan["status"] == "dry_run"
    assert plan["dry_run"] is True
    assert plan["changed"] is False
    assert plan["argv"][1] == expected_verb
    assert plan["argv"][4] == "Acme.ZyloxPad"
    assert dispatched == []


def test_preview_package_action_rejects_invalid_action_and_id():
    invalid_action = preview_package_action("purge", "Acme.ZyloxPad")
    assert invalid_action["status"] == "invalid_action"
    assert invalid_action["changed"] is False

    invalid_id = preview_package_action("install", "Acme.ZyloxPad && whoami")
    assert invalid_id["status"] == "invalid_query"
    assert invalid_id["reason"] == "invalid_winget_id"


def test_registry_record_never_exposes_raw_uninstall_string():
    rec = pm._registry_entry_to_record(
        {
            "DisplayName": "HeliosDeck",
            "Publisher": "Solaris Labs",
            "DisplayVersion": "3.0.0",
            "UninstallString": 'C:\\Secret\\uninst.exe /S --token=SUPERSECRET',
            "QuietUninstallString": 'C:\\Secret\\uninst.exe /qn',
            "WindowsInstaller": 0,
        },
        scope="machine",
        architecture="x64",
        subkey_name="HeliosDeck",
        source="HKLM64\\Uninstall",
    )
    assert rec is not None
    d = rec.to_dict()
    assert "SUPERSECRET" not in str(d)
    assert "uninstall_string" not in d
    assert d["has_uninstall_string"] is True
    assert d["removal_method"] == "none"


def test_parse_winget_list_table_and_appx_json():
    table = "\n".join([
        "Name              Id                 Version Available Source",
        "-------------------------------------------------------------",
        "ZyloxPad          Acme.ZyloxPad      2.4.1   2.5.0     winget",
        "LegacyApp         ARP\\Machine\\X64\\1 1.0.0",
    ])
    parsed = _parse_winget_list_table(table)
    assert len(parsed) == 2
    assert parsed[0].winget_id == "Acme.ZyloxPad"
    assert parsed[0].removal_method == "winget"
    assert parsed[1].winget_id == ""  # ARP entries are not directly winget-removable
    assert parsed[1].scope == "machine"
    assert parsed[1].architecture == "x64"

    appx_raw = '[{"Name":"QuantaNote","PackageFullName":"Acme.QuantaNote_1.0_x64__abc","Publisher":"CN=Acme","Version":"1.0","Architecture":"X64","NonRemovable":false},{"Name":"CoreSys","PackageFullName":"MS.Core_1.0_x64__abc","NonRemovable":true}]'
    appx = _parse_appx_json(appx_raw)
    assert len(appx) == 1
    assert appx[0].name == "QuantaNote"
    assert appx[0].removal_method == "appx"


def test_inventory_pagination_sorts_before_slice_and_tracks_completeness():
    providers = {
        "registry": lambda: ProviderResult(
            provider="registry",
            available=True,
            packages=(
                _pkg(id="reg:z", name="ZebraTool", provider="registry", winget_id=""),
                _pkg(id="reg:a", name="AlphaTool", provider="registry", winget_id=""),
                _pkg(id="reg:m", name="MiddleTool", provider="registry", winget_id=""),
            ),
            complete=True,
        ),
        "winget": lambda: ProviderResult(
            provider="winget",
            available=False,
            complete=False,
            error="winget_not_installed",
        ),
    }
    page1 = inventory_packages(limit=2, offset=0, providers=providers)
    assert [a["name"] for a in page1["apps"]] == ["AlphaTool", "MiddleTool"]
    assert page1["total_count"] == 3
    assert page1["truncated"] is True
    assert page1["complete"] is False
    assert page1["sources_searched"] == ["registry"]
    assert page1["sources_failed"][0]["provider"] == "winget"

    page2 = inventory_packages(limit=2, offset=2, providers=providers)
    assert [a["name"] for a in page2["apps"]] == ["ZebraTool"]
    assert page2["truncated"] is False


def test_resolve_preserves_multi_edition_and_fuzzy_ambiguity():
    providers = {
        "registry": lambda: ProviderResult(
            provider="registry",
            available=True,
            packages=(
                _pkg(id="reg:user", name="NebulaView", provider="registry", scope="user", version="1.0", winget_id=""),
                _pkg(id="reg:mach", name="NebulaView", provider="registry", scope="machine", version="1.0", winget_id=""),
                _pkg(id="reg:sim", name="ChronoEditor Pro", provider="registry", scope="user", version="2.0", winget_id=""),
            ),
            complete=True,
        )
    }
    # Same exact name in two scopes -> ambiguous (never silently picks one!)
    amb = resolve_package("NebulaView", providers=providers)
    assert amb["status"] == "ambiguous"
    assert len(amb["candidates"]) == 2

    # Prefix / fuzzy match only -> ambiguous (never auto-mutates on fuzzy alone!)
    fuzzy = resolve_package("ChronoEditor", providers=providers)
    assert fuzzy["status"] == "ambiguous"
    assert fuzzy["exact_match"] is None
    assert fuzzy["candidates"][0]["name"] == "ChronoEditor Pro"

    missing = resolve_package("TotallyAbsentApp", providers=providers)
    assert missing["status"] == "not_found"


def test_build_uninstall_command_uses_argv_and_env_not_shell():
    method, argv, env, err = _build_uninstall_command(_pkg().to_dict())
    assert err == "" and method == "winget" and env == {}
    assert argv[1:6] == ["uninstall", "--exact", "--id", "Acme.ZyloxPad", "--source"]

    msi_pkg = _pkg(provider="registry", winget_id="", product_code="{AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE}").to_dict()
    method, argv, env, err = _build_uninstall_command(msi_pkg)
    assert err == "" and method == "msiexec"
    assert argv == ["msiexec.exe", "/x", "{AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE}", "/qn", "/norestart"]

    appx_pkg = _pkg(
        provider="appx",
        winget_id="",
        package_full_name="Acme.QuantaNote_1.0.0_x64__8wekyb3d8bbwe",
    ).to_dict()
    method, argv, env, err = _build_uninstall_command(appx_pkg)
    assert err == "" and method == "appx"
    assert env == {"JARVIS_APPX_PKG": "Acme.QuantaNote_1.0.0_x64__8wekyb3d8bbwe"}
    assert "Acme.QuantaNote_1.0.0_x64__8wekyb3d8bbwe" not in " ".join(argv)

    unsafe_pkg = _pkg(provider="registry", winget_id="", product_code="", package_full_name="", has_uninstall_string=True).to_dict()
    method, argv, env, err = _build_uninstall_command(unsafe_pkg)
    assert method == "none" and argv == [] and err == "unsupported_provider_method"


def test_uninstall_lifecycle_all_exit_and_verification_states():
    # Mutable dual-source state for honest before/after verification.
    reg_items = [_pkg(id="reg:z", provider="registry", winget_id="")]
    win_items = [_pkg(id="winget:Acme.ZyloxPad", provider="winget")]
    providers = {
        "registry": lambda: ProviderResult("registry", True, tuple(reg_items), complete=True),
        "winget": lambda: ProviderResult("winget", True, tuple(win_items), complete=True),
    }

    # 1. Preview detects matching running window and safe method.
    prev = preview_uninstall(
        "ZyloxPad",
        providers=providers,
        running_windows_fn=lambda _: {"windows": [{"title": "ZyloxPad - Untitled", "process": "zylox.exe", "pid": 4242}]},
    )
    assert prev["status"] == "ready"
    assert prev["can_uninstall_safely"] is True
    assert prev["removal_method"] == "winget"
    assert len(prev["running_windows"]) == 1

    # 2. Approval binding mismatch -> blocked without dispatching.
    dispatched = []
    bad_bind = uninstall_package(
        "ZyloxPad",
        expected_package_id="reg:DIFFERENT",
        providers=providers,
        dispatch_fn=lambda argv, env, t: dispatched.append(argv) or DispatchResult(True, 0),
    )
    assert bad_bind["status"] == "blocked"
    assert bad_bind["reason"] == "target_identity_changed"
    assert dispatched == []

    # 3. Exit code 0 while BOTH sources still list it -> still_installed (never false success!).
    still = uninstall_package(
        "ZyloxPad",
        providers=providers,
        dispatch_fn=lambda argv, env, t: DispatchResult(True, 0),
    )
    assert still["status"] == "still_installed"
    assert still["removed"] is False
    assert still["ok"] is False

    # 4. Exit code 0 while only ONE source removes it -> inconsistent_inventory.
    def remove_only_winget(argv, env, t):
        win_items.clear()
        return DispatchResult(True, 0)

    inconsistent = uninstall_package("ZyloxPad", providers=providers, dispatch_fn=remove_only_winget)
    assert inconsistent["status"] == "inconsistent_inventory"
    assert inconsistent["removed"] is False

    # 5. Restore winget; return 3010 -> pending_restart.
    win_items.append(_pkg(id="winget:Acme.ZyloxPad", provider="winget"))
    reboot = uninstall_package(
        "ZyloxPad",
        providers=providers,
        dispatch_fn=lambda argv, env, t: DispatchResult(False, 3010),
    )
    assert reboot["status"] == "pending_restart"
    assert reboot["pending_restart"] is True
    assert reboot["removed"] is False

    # 6. Cancellation code 1602, busy 1618, timeout -> unknown.
    assert uninstall_package("ZyloxPad", providers=providers, dispatch_fn=lambda a, e, t: DispatchResult(False, 1602))["status"] == "cancelled"
    assert uninstall_package("ZyloxPad", providers=providers, dispatch_fn=lambda a, e, t: DispatchResult(False, 1618))["status"] == "blocked"
    assert uninstall_package("ZyloxPad", providers=providers, dispatch_fn=lambda a, e, t: DispatchResult(False, None, timed_out=True))["status"] == "unknown"

    # 7. Real dual-source removal -> removed!
    def remove_both(argv, env, t):
        reg_items.clear()
        win_items.clear()
        return DispatchResult(True, 0)

    ok = uninstall_package("ZyloxPad", providers=providers, dispatch_fn=remove_both)
    assert ok["status"] == "removed"
    assert ok["removed"] is True
    assert ok["ok"] is True
    assert set(ok["verification"]["absent_in"]) == {"registry", "winget"}

    # 8. Calling again when absent -> already_absent (changed=False, removed=False).
    again = uninstall_package("ZyloxPad", providers=providers, dispatch_fn=lambda a, e, t: DispatchResult(True, 0))
    assert again["status"] == "already_absent"
    assert again["changed"] is False
    assert again["removed"] is False


def test_verify_package_absence_marks_failed_source_unknown():
    providers = {
        "winget": lambda: ProviderResult("winget", False, complete=False, error="offline"),
    }
    res = verify_package_absence(_pkg().to_dict(), providers=providers, was_present_before=True)
    assert res["status"] == "unknown"
    assert res["removed"] is False


def test_system_plugin_package_uninstall_always_requires_approval():
    plugin = SystemOSPlugin()
    plugin.enabled = True
    plugin.require_approval = False
    res = asyncio.run(plugin._tool_package_uninstall(query="ZyloxPad", approved=False))
    assert res["allowed"] is False
    assert res["decision"] == "approval_required"
