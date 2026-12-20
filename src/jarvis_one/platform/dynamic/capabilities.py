"""Universal capability registry with an inverted evidence/effect index (D03).

Capabilities are discovered from the tool catalog.  Each tool receives a
versioned :class:`CapabilitySpec` descriptor from (in priority order):

1. an explicit descriptor declared on the plugin's ``ToolSpec.capability``;
2. the built-in descriptor table below for shipped tools;
3. an explicit *legacy adapter* classification derived from its safety tag,
   marked with a visible ``legacy_adapter`` admission status and no declared
   verification path (so the UI can say *why* it cannot prove an effect).

The registry builds an inverted index from observation/effect evidence types to
producing capabilities and can resolve evidence chains backwards from a missing
predicate, returning structured gaps (``missing_capability``,
``capability_unavailable``, ``permission_denied``, ``unverified_capability``)
instead of guessing.
"""

from __future__ import annotations

import hashlib
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping, Optional, Sequence

from .contracts import CapabilityGap, CapabilitySpec, EffectClass, EvidenceType, RetryClass
from ..semantic_router import RouteEntry, SemanticRouter

ADMISSION_DECLARED = "declared"
ADMISSION_BUILTIN = "builtin"
ADMISSION_LEGACY = "legacy_adapter"
ADMISSION_UNCLASSIFIED = "unclassified"


def current_platform() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


# Evidence types that are *established by* observing a more atomic evidence type.
# ``producers_of(derived)`` returns the producers of these base types.
EVIDENCE_DERIVATIONS: dict[str, tuple[str, ...]] = {
    EvidenceType.SOFTWARE_INSTALLED: (EvidenceType.INSTALLED_APP_INVENTORY,),
    EvidenceType.SOFTWARE_ABSENT: (EvidenceType.INSTALLED_APP_INVENTORY,),
    EvidenceType.WINDOW_ABSENT: (EvidenceType.RUNNING_WINDOW_LIST,),
    EvidenceType.PROCESS_EXIT: (EvidenceType.RUNNING_PROCESS_LIST,),
    EvidenceType.FILE_CONTENT: (EvidenceType.FILE_CONTENT,),
}


def _spec(**kwargs: Any) -> dict[str, Any]:
    return CapabilitySpec(**kwargs).model_dump(mode="json")


# Built-in capability descriptors for the shipped plugin tools.
BUILTIN_CAPABILITY_DESCRIPTORS: dict[str, dict[str, Any]] = {
    # ── software inventory (read-only) ──────────────────────────────────────
    "system.apps_installed": _spec(
        version="1.0.0",
        description=(
            "Enumerate registered installed applications from OS package providers and registry views. "
            "Read-only inventory. Can establish whether a software package is present or absent within the searched scope, "
            "but never installs, removes or modifies software."
        ),
        produces=[EvidenceType.INSTALLED_APP_INVENTORY],
        observes=[EvidenceType.INSTALLED_APP_INVENTORY],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read", "software.inspect"],
        verification_adapter="inventory_state",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.5,
        subject_kinds=["software_package"],
        entity_argument="query",
    ),
    "system.power": _spec(
        version="1.0.0",
        description=(
            "Shut down, shutdown, restart, reboot, sleep, hibernate or lock the computer, PC, machine, or operating system power state. "
            "Requires approval; irreversible power state transition."
        ),
        changes=["power_state"],
        effect_class=EffectClass.IRREVERSIBLE_WRITE,
        permission_scope=["system.power"],
        verification_adapter="power_state",
        retry_class=RetryClass.NONE,
        cost_estimate=10.0,
        subject_kinds=["system_power"],
        entity_argument="action",
    ),
    "system.packages_list": _spec(
        version="1.0.0",
        description=(
            "Paginated installed software package inventory across OS providers (registry views, winget, Appx). "
            "Reports completeness, sources searched, scope, publisher, version and architecture. Read-only; never removes software."
        ),
        produces=[EvidenceType.INSTALLED_APP_INVENTORY],
        observes=[EvidenceType.INSTALLED_APP_INVENTORY],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read", "software.inspect"],
        verification_adapter="inventory_state",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.9,
        subject_kinds=["software_package"],
        entity_argument="query",
    ),
    "system.package_resolve": _spec(
        version="1.0.0",
        description=(
            "Resolve a software package name or ID to an exact candidate and inspect its metadata "
            "(scope, publisher, version, running windows, supported removal method). Read-only."
        ),
        produces=[EvidenceType.INSTALLED_APP_INVENTORY],
        observes=[EvidenceType.INSTALLED_APP_INVENTORY],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read", "software.inspect"],
        verification_adapter="inventory_state",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=1.0,
        subject_kinds=["software_package"],
        entity_argument="query",
    ),
    "system.package_uninstall": _spec(
        version="1.0.0",
        description=(
            "Uninstall, remove, delete or erase one exact, resolved installed application, program, or software package "
            "via a safe typed provider (winget, msiexec GUID, or Appx) and independently verify absence across two inventory sources. "
            "Requires approval; never executes arbitrary uninstall strings."
        ),
        produces=[EvidenceType.SOFTWARE_REMOVAL_RECEIPT, EvidenceType.SOFTWARE_REMOVAL_VERIFIED],
        requires=[EvidenceType.INSTALLED_APP_INVENTORY],
        changes=["software_installation_state"],
        effect_class=EffectClass.IRREVERSIBLE_WRITE,
        permission_scope=["software.manage"],
        verification_adapter="software_installation_state",
        retry_class=RetryClass.NONE,
        cost_estimate=8.0,
        subject_kinds=["software_package"],
        entity_argument="query",
    ),
    "system.apps_running": _spec(
        version="1.0.0",
        description="List visible running application windows and processes with PIDs. Establishes which windows/apps are running now, not whether software is installed.",
        produces=[EvidenceType.RUNNING_WINDOW_LIST],
        observes=[EvidenceType.RUNNING_WINDOW_LIST],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read", "process.inspect"],
        verification_adapter="window_state",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.3,
        subject_kinds=["application_window"],
    ),
    "system.processes": _spec(
        version="1.0.0",
        description="List running OS processes with PID and CPU usage. Evidence about running processes only; cannot prove installation or removal of software.",
        produces=[EvidenceType.RUNNING_PROCESS_LIST],
        observes=[EvidenceType.RUNNING_PROCESS_LIST],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read", "process.inspect"],
        verification_adapter="process_list",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.3,
        subject_kinds=["process"],
    ),
    "system.process": _spec(
        version="1.0.0",
        description="Detail for one process id (command line, memory, user).",
        observes=[EvidenceType.RUNNING_PROCESS_LIST],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read", "process.inspect"],
        verification_adapter="process_list",
        cost_estimate=0.2,
        subject_kinds=["process"],
        entity_argument="pid",
    ),
    # ── application window control ──────────────────────────────────────────
    "system.close_app": _spec(
        version="1.0.0",
        description=(
            "Gracefully close one visible Windows application window by exact executable name and verify the window closes. "
            "Produces a close receipt and window-absent evidence for that window; never force-kills processes."
        ),
        produces=[EvidenceType.WINDOW_CLOSE_RECEIPT, EvidenceType.WINDOW_ABSENT],
        requires=[EvidenceType.RUNNING_WINDOW_LIST],
        changes=["window_state"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["process.control", "ui.control"],
        verification_adapter="window_closed",
        compensation="reopen_application",
        retry_class=RetryClass.NONE,
        cost_estimate=1.5,
        subject_kinds=["application_window"],
        entity_argument="app",
    ),
    "system.terminate": _spec(
        version="1.0.0",
        description="Terminate a running process by pid. Produces a termination receipt; process exit must be confirmed by re-listing processes.",
        produces=[EvidenceType.PROCESS_TERMINATION_RECEIPT],
        requires=[EvidenceType.RUNNING_PROCESS_LIST],
        changes=["process_state"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["process.control"],
        verification_adapter="process_terminated",
        retry_class=RetryClass.NONE,
        cost_estimate=1.0,
        subject_kinds=["process"],
        entity_argument="pid",
    ),
    "system.open": _spec(
        version="1.0.0",
        description=(
            "Open an installed application, URL, or local path. Produces a launch/navigation receipt only; "
            "it cannot prove that the opened content was read, measured or verified."
        ),
        produces=[EvidenceType.APP_OPEN_RECEIPT],
        changes=["application_launch_state"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["app.launch"],
        verification_adapter="open_receipt",
        retry_class=RetryClass.NONE,
        cost_estimate=0.8,
        subject_kinds=["application", "url", "file"],
        entity_argument="target",
    ),
    "system.launch": _spec(
        version="1.0.0",
        description="Launch an executable directly via argv list. Produces a process launch receipt only.",
        produces=[EvidenceType.APP_OPEN_RECEIPT],
        changes=["application_launch_state"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["app.launch", "code.execute"],
        verification_adapter="open_receipt",
        retry_class=RetryClass.NONE,
        cost_estimate=0.8,
        subject_kinds=["application"],
        entity_argument="argv",
    ),
    # ── measurements / observations ─────────────────────────────────────────
    "system.download_speed": _spec(
        version="1.0.0",
        description=(
            "Measure live internet download throughput in Mbps with a controlled transfer and report source and timestamp. "
            "Proves a download measurement only; never full line capacity or upload rate."
        ),
        produces=[EvidenceType.DOWNLOAD_MEASUREMENT],
        observes=[EvidenceType.DOWNLOAD_MEASUREMENT],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["network.read"],
        verification_adapter="download_measurement",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=6.0,
        subject_kinds=["network_measurement"],
    ),
    "system.info": _spec(
        version="1.0.0",
        description="Report OS, CPU, RAM and disk summary snapshots.",
        produces=[EvidenceType.SYSTEM_INFO_SNAPSHOT],
        observes=[EvidenceType.SYSTEM_INFO_SNAPSHOT, EvidenceType.DISK_USAGE],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read"],
        verification_adapter="system_snapshot",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.2,
    ),
    "system.disks": _spec(
        version="1.0.0",
        description="Report disk partitions and usage.",
        produces=[EvidenceType.DISK_USAGE],
        observes=[EvidenceType.DISK_USAGE],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read"],
        verification_adapter="disk_usage",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.2,
    ),
    "system.time": _spec(
        version="1.0.0",
        description="Report current local and UTC time.",
        produces=[EvidenceType.TIME_READING],
        observes=[EvidenceType.TIME_READING],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["system.read"],
        verification_adapter="time_reading",
        cost_estimate=0.05,
    ),
    "system.network": _spec(
        version="1.0.0",
        description="Report hostname and local network interfaces (no external probe).",
        observes=[EvidenceType.SYSTEM_INFO_SNAPSHOT],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["network.read"],
        verification_adapter="system_snapshot",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.2,
    ),
    "system.wifi": _spec(
        version="1.0.0",
        description="Report current Wi-Fi SSID and signal.",
        observes=[EvidenceType.SYSTEM_INFO_SNAPSHOT],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["network.read"],
        verification_adapter="system_snapshot",
        cost_estimate=0.3,
    ),
    # ── files & documents ───────────────────────────────────────────────────
    "system.files": _spec(
        version="1.0.0",
        description="List files and folders in a directory or drive. Establishes a file listing, not file content.",
        produces=[EvidenceType.FILE_LISTING],
        observes=[EvidenceType.FILE_LISTING],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["files.read"],
        verification_adapter="file_listing",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.2,
        subject_kinds=["directory", "file"],
    ),
    "system.files_search": _spec(
        version="1.0.0",
        description="Recursively search files and folders in a directory or drive (bounded).",
        produces=[EvidenceType.FILE_LISTING],
        observes=[EvidenceType.FILE_LISTING],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["files.read"],
        verification_adapter="file_listing",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.8,
        subject_kinds=["file"],
    ),
    "system.file_read": _spec(
        version="1.0.0",
        description="Read bounded text content from a file. Establishes the file's content at read time.",
        produces=[EvidenceType.FILE_CONTENT],
        observes=[EvidenceType.FILE_CONTENT],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["files.read"],
        verification_adapter="file_content",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.15,
        subject_kinds=["file"],
        entity_argument="path",
    ),
    "system.file_write": _spec(
        version="1.0.0",
        description="Write or append UTF-8 text to a file and verify the file exists on disk.",
        produces=[EvidenceType.FILE_WRITTEN, EvidenceType.FILE_CONTENT],
        changes=["file_content", "file_existence"],
        effect_class=EffectClass.REVERSIBLE_WRITE,
        permission_scope=["files.write"],
        verification_adapter="file_written",
        compensation="restore_snapshot",
        retry_class=RetryClass.IDEMPOTENT,
        cost_estimate=0.2,
        subject_kinds=["file"],
        entity_argument="path",
    ),
    "system.file_copy": _spec(
        version="1.0.0",
        description="Copy a file to a new destination and verify it exists.",
        produces=[EvidenceType.FILE_WRITTEN],
        requires=[EvidenceType.FILE_CONTENT],
        changes=["file_existence"],
        effect_class=EffectClass.REVERSIBLE_WRITE,
        permission_scope=["files.write", "files.read"],
        verification_adapter="file_written",
        retry_class=RetryClass.IDEMPOTENT,
        cost_estimate=0.3,
        subject_kinds=["file"],
    ),
    "system.file_move": _spec(
        version="1.0.0",
        description="Move or rename a file.",
        produces=[EvidenceType.FILE_WRITTEN],
        requires=[EvidenceType.FILE_CONTENT],
        changes=["file_existence", "file_location"],
        effect_class=EffectClass.REVERSIBLE_WRITE,
        permission_scope=["files.write"],
        verification_adapter="file_written",
        compensation="restore_snapshot",
        retry_class=RetryClass.NONE,
        cost_estimate=0.3,
        subject_kinds=["file"],
    ),
    "system.file_delete": _spec(
        version="1.0.0",
        description="Delete a file or folder after explicit approval.",
        changes=["file_existence"],
        requires=[EvidenceType.FILE_LISTING],
        effect_class=EffectClass.IRREVERSIBLE_WRITE,
        permission_scope=["files.delete"],
        verification_adapter="path_absent",
        compensation="restore_snapshot",
        retry_class=RetryClass.NONE,
        cost_estimate=0.3,
        subject_kinds=["file", "directory"],
    ),
    "system.mkdir": _spec(
        version="1.0.0",
        description="Create a directory and verify it exists.",
        produces=[EvidenceType.DIRECTORY_EXISTS],
        changes=["directory_existence"],
        effect_class=EffectClass.REVERSIBLE_WRITE,
        permission_scope=["files.write"],
        verification_adapter="directory_exists",
        retry_class=RetryClass.IDEMPOTENT,
        cost_estimate=0.1,
        subject_kinds=["directory"],
        entity_argument="path",
    ),
    "system.shell": _spec(
        version="1.0.0",
        description="Run an argv command such as PowerShell or Python without shell injection. Arbitrary command execution; effect must be verified by a separate observer.",
        changes=["arbitrary"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["code.execute", "system.shell"],
        verification_adapter=None,
        retry_class=RetryClass.NONE,
        cost_estimate=2.0,
    ),
    "exec_python": _spec(
        version="1.0.0",
        description="Execute Python code in the persistent warm worker. Arbitrary code execution; effect must be verified by a separate observer.",
        changes=["arbitrary"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["code.execute"],
        verification_adapter=None,
        retry_class=RetryClass.NONE,
        cost_estimate=1.0,
    ),
    # ── UI automation / vision / research ───────────────────────────────────
    "automation.list_windows": _spec(
        version="1.0.0",
        description="List open top-level windows with titles and PIDs.",
        produces=[EvidenceType.RUNNING_WINDOW_LIST],
        observes=[EvidenceType.RUNNING_WINDOW_LIST],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["ui.inspect", "system.read"],
        verification_adapter="window_state",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.3,
        subject_kinds=["application_window"],
    ),
    "automation.screenshot": _spec(
        version="1.0.0",
        description="Capture a screenshot of the desktop.",
        produces=[EvidenceType.SCREENSHOT_CAPTURE],
        observes=[EvidenceType.SCREENSHOT_CAPTURE],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["ui.inspect"],
        verification_adapter="screenshot",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=1.0,
    ),
    "automation.ui_tree": _spec(
        version="1.0.0",
        description="Inspect the UI Automation tree of a window or the desktop.",
        observes=[EvidenceType.GENERIC_TOOL_RESULT],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["ui.inspect"],
        verification_adapter="ui_tree",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.8,
    ),
    "automation.ui_action": _spec(
        version="1.0.0",
        description="Perform a UI Automation action (click, type, focus) and re-inspect.",
        changes=["ui_state"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["ui.control"],
        verification_adapter="ui_action_result",
        retry_class=RetryClass.NONE,
        cost_estimate=1.0,
    ),
    "automation.ui_batch": _spec(
        version="1.0.0",
        description=(
            "Execute up to 5 reversible UI Automation actions as a validated batch, "
            "re-inspecting window handle, control presence and modal state before every step. "
            "Halts at commitment boundaries."
        ),
        requires=[EvidenceType.RUNNING_WINDOW_LIST],
        changes=["ui_state"],
        effect_class=EffectClass.CONTROL,
        permission_scope=["ui.control"],
        verification_adapter="ui_action_result",
        retry_class=RetryClass.NONE,
        cost_estimate=1.4,
    ),
    "research.deep_run": _spec(
        version="1.0.0",
        description="Run live web research and return sources with claim mappings. Establishes retrieved sources, not automatic truth of claims.",
        produces=[EvidenceType.RESEARCH_SOURCES],
        observes=[EvidenceType.RESEARCH_SOURCES],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["network.read"],
        verification_adapter="research_sources",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=8.0,
    ),
    # ── communication & scheduling ──────────────────────────────────────────
    "whatsapp.send": _spec(
        version="1.0.0",
        description="Submit a message to WhatsApp via the bridge. Produces a submission receipt or uncertain submission; delivery is reported only when acknowledged by the provider.",
        produces=[EvidenceType.MESSAGE_SUBMISSION_RECEIPT],
        changes=["external_message"],
        effect_class=EffectClass.EXTERNAL,
        permission_scope=["communication.send"],
        verification_adapter="message_submission",
        compensation=None,
        retry_class=RetryClass.IDEMPOTENT,
        cost_estimate=2.0,
        subject_kinds=["message", "contact"],
        entity_argument="to",
    ),
    "schedules.add": _spec(
        version="1.0.0",
        description="Persist a scheduled job or reminder with trigger conditions.",
        produces=[EvidenceType.SCHEDULE_PERSISTED],
        changes=["schedule_state"],
        effect_class=EffectClass.SCHEDULE,
        permission_scope=["schedule.write"],
        verification_adapter="schedule_persisted",
        retry_class=RetryClass.IDEMPOTENT,
        cost_estimate=0.4,
        subject_kinds=["schedule"],
    ),
    # ── memory & agents ─────────────────────────────────────────────────────
    "memory.recall": _spec(
        version="1.0.0",
        description="Search long-term memory, session history and learned facts.",
        observes=["memory_recall"],
        effect_class=EffectClass.OBSERVE,
        permission_scope=["memory.read"],
        verification_adapter="memory_recall",
        retry_class=RetryClass.TRANSIENT,
        cost_estimate=0.3,
    ),
    "memory.remember": _spec(
        version="1.0.0",
        description="Store a fact or preference in long-term memory.",
        changes=["memory_state"],
        effect_class=EffectClass.REVERSIBLE_WRITE,
        permission_scope=["memory.write"],
        verification_adapter="memory_remember",
        retry_class=RetryClass.IDEMPOTENT,
        cost_estimate=0.2,
        subject_kinds=["fact", "preference"],
    ),
}


@dataclass
class CapabilityRecord:
    capability_id: str
    spec: CapabilitySpec
    description: str = ""
    safety: str = "safe"
    category: str = "general"
    available: bool = True
    availability_reason: str = ""
    admission: str = ADMISSION_BUILTIN
    source: str = "builtin"

    @property
    def unsupported_reason(self) -> Optional[str]:
        """Visible reason when the capability cannot prove an effect it advertises."""
        if not self.available:
            return self.availability_reason or "capability unavailable"
        if self.spec.verification_adapter:
            return None
        if self.spec.effect_class is not EffectClass.OBSERVE:
            return "no_declared_verification_adapter"
        if not (self.spec.produces or self.spec.observes):
            return "no_declared_evidence"
        return None

    @property
    def declared(self) -> bool:
        return self.admission in {ADMISSION_DECLARED, ADMISSION_BUILTIN}

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "version": self.spec.version,
            "description": self.description or self.spec.description,
            "effect_class": self.spec.effect_class.value,
            "produces": list(self.spec.produces),
            "observes": list(self.spec.observes),
            "requires": list(self.spec.requires),
            "changes": list(self.spec.changes),
            "permission_scope": list(self.spec.permission_scope),
            "verification_adapter": self.spec.verification_adapter,
            "supported_platforms": list(self.spec.supported_platforms),
            "available": self.available,
            "availability_reason": self.availability_reason,
            "admission": self.admission,
            "safety": self.safety,
            "category": self.category,
            "supported": self.unsupported_reason is None,
            "unsupported_reason": self.unsupported_reason,
        }


@dataclass
class EvidenceChain:
    required: list[str] = field(default_factory=list)
    resolved: dict[str, str] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    gaps: list[CapabilityGap] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)

    @property
    def covered(self) -> bool:
        return not self.unresolved

    def covers(self, evidence_types: Iterable[str]) -> bool:
        return all(ev in self.resolved for ev in evidence_types)

    def to_dict(self) -> dict[str, Any]:
        return {
            "required": list(self.required),
            "resolved": dict(self.resolved),
            "order": list(self.order),
            "unresolved": list(self.unresolved),
            "gaps": [gap.model_dump(mode="json") for gap in self.gaps],
        }


class CapabilityRegistry:
    """Inverted index over capability descriptors with evidence-chain planning."""

    def __init__(
        self,
        *,
        platform: Optional[str] = None,
        router: Optional[SemanticRouter] = None,
    ) -> None:
        self.platform = platform or current_platform()
        self.router = router or SemanticRouter()
        self._records: dict[str, CapabilityRecord] = {}
        self._by_evidence: dict[str, set[str]] = {}
        self._revision: str = ""

    # ── sync ────────────────────────────────────────────────────────────────
    def sync_from_catalog(
        self,
        catalog_entries: Sequence[Mapping[str, Any]],
        tool_specs: Optional[Mapping[str, Any]] = None,
    ) -> str:
        """(Re)build the registry from the orchestrator tool catalog."""
        specs = dict(tool_specs or {})
        records: dict[str, CapabilityRecord] = {}
        for entry in catalog_entries:
            if not isinstance(entry, Mapping):
                continue
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            description = str(entry.get("description") or "")
            safety = str(entry.get("safety") or "safe")
            category = str(entry.get("category") or "general")
            params = entry.get("parameters") if isinstance(entry.get("parameters"), Mapping) else {}
            explicit = None
            tool_spec = specs.get(name)
            raw_descriptor = getattr(tool_spec, "capability", None) if tool_spec is not None else None
            if raw_descriptor is not None:
                if isinstance(raw_descriptor, CapabilitySpec):
                    explicit = raw_descriptor
                elif isinstance(raw_descriptor, Mapping):
                    try:
                        explicit = CapabilitySpec.model_validate(dict(raw_descriptor))
                    except Exception:  # noqa: BLE001 - fall through to builtins
                        explicit = None
            if explicit is not None:
                spec = explicit.model_copy(
                    update={
                        "description": explicit.description or description[:500],
                        "input_schema": explicit.input_schema or dict(params),
                    }
                )
                admission = ADMISSION_DECLARED
            elif name in BUILTIN_CAPABILITY_DESCRIPTORS:
                builtin = dict(BUILTIN_CAPABILITY_DESCRIPTORS[name])
                builtin["description"] = description[:500] or builtin.get("description", "")
                builtin["input_schema"] = builtin.get("input_schema") or dict(params)
                spec = CapabilitySpec.model_validate(builtin)
                admission = ADMISSION_BUILTIN
            else:
                spec, admission = self._legacy_adapter(name, description, safety, params)
            available = bool(entry.get("available", True))
            reason = str(entry.get("availability_reason") or entry.get("reason") or "")
            supported = self._platform_supported(spec)
            if not supported:
                available = False
                reason = reason or f"unsupported platform: {self.platform}"
            records[name] = CapabilityRecord(
                capability_id=name,
                spec=spec,
                description=description,
                safety=safety,
                category=category,
                available=available,
                availability_reason=reason,
                admission=admission,
                source=str(entry.get("source") or "plugin"),
            )
        self._records = records
        self._rebuild_index()
        self.router = SemanticRouter(embed_fn=getattr(self.router, "_embed_fn", None))
        for rec in records.values():
            text = f"{rec.description} {rec.spec.description}".strip()
            self.router.register(
                RouteEntry(
                    name=rec.capability_id,
                    description=text[:400],
                    kind="capability",
                    category=rec.category,
                    metadata={
                        "capability_id": rec.capability_id,
                        "effect_class": rec.spec.effect_class.value,
                        "safety": rec.safety,
                        "admission": rec.admission,
                        "version": rec.spec.version,
                    },
                )
            )
        digest = hashlib.sha256(
            "\n".join(
                f"{r.capability_id}@{r.spec.version}:{r.spec.effect_class.value}:"
                f"{','.join(r.spec.produces)}:{','.join(r.spec.observes)}"
                for r in sorted(records.values(), key=lambda x: x.capability_id)
            ).encode("utf-8")
        ).hexdigest()[:16]
        self._revision = digest
        return digest

    def _legacy_adapter(
        self, name: str, description: str, safety: str, params: Mapping[str, Any]
    ) -> tuple[CapabilitySpec, str]:
        """Explicitly classify an old tool during migration (never silently trusted)."""
        if safety == "dangerous":
            effect = EffectClass.IRREVERSIBLE_WRITE
        elif safety == "caution":
            effect = EffectClass.REVERSIBLE_WRITE
        else:
            effect = EffectClass.OBSERVE
        spec = CapabilitySpec(
            version="0.1.0-legacy",
            description=(description or name)[:500],
            input_schema=dict(params),
            produces=[],
            observes=[],
            effect_class=effect,
            permission_scope=[],
            verification_adapter=None,
            retry_class=RetryClass.NONE,
            cost_estimate=1.0,
        )
        return spec, ADMISSION_LEGACY

    def _platform_supported(self, spec: CapabilitySpec) -> bool:
        platforms = [p.lower() for p in (spec.supported_platforms or ["*"])]
        return "*" in platforms or self.platform in platforms

    def _rebuild_index(self) -> None:
        index: dict[str, set[str]] = {}
        for rec in self._records.values():
            for ev in (*rec.spec.produces, *rec.spec.observes):
                index.setdefault(ev, set()).add(rec.capability_id)
        self._by_evidence = index

    # ── introspection ───────────────────────────────────────────────────────
    @property
    def revision(self) -> str:
        return self._revision

    def __len__(self) -> int:
        return len(self._records)

    def all(self) -> list[CapabilityRecord]:
        return sorted(self._records.values(), key=lambda r: r.capability_id)

    def get(self, capability_id: str) -> Optional[CapabilityRecord]:
        return self._records.get(capability_id)

    def public_catalog(self) -> dict[str, Any]:
        rows = [rec.to_dict() for rec in self.all()]
        return {
            "schema_version": 1,
            "revision": self.revision,
            "platform": self.platform,
            "count": len(rows),
            "capabilities": rows,
        }

    def set_availability(self, capability_id: str, available: bool, reason: str = "") -> None:
        rec = self._records.get(capability_id)
        if rec is None:
            return
        rec.available = bool(available)
        rec.availability_reason = str(reason or "")

    def set_runtime_plugin_status(self, failures: Mapping[str, str]) -> None:
        """Mark capabilities owned by failed plugins as unavailable when known."""
        for name, rec in self._records.items():
            if rec.source == "plugin" and name in failures:
                rec.available = False
                rec.availability_reason = str(failures.get(name) or "plugin unavailable")

    # ── semantic retrieval ──────────────────────────────────────────────────
    def relevant(
        self,
        query: str,
        *,
        limit: int = 10,
        eligible: Optional[Iterable[str]] = None,
        forbid_dangerous: bool = False,
    ) -> list[dict[str, Any]]:
        eligible_set = set(eligible) if eligible is not None else None
        routed = self.router.route(query, top_k=max(limit * 3, 12), kind="capability")
        matches: list[dict[str, Any]] = []
        for item in routed.get("matches") or []:
            cid = str(item.get("name") or "")
            rec = self._records.get(cid)
            if rec is None or not rec.available:
                continue
            if eligible_set is not None and cid not in eligible_set:
                continue
            if forbid_dangerous and rec.safety == "dangerous":
                continue
            entry = dict(item)
            entry["metadata"] = {**rec.to_dict(), "score": item.get("score")}
            matches.append(entry)
            if len(matches) >= limit:
                break
        return matches

    # ── inverted index & evidence chains ────────────────────────────────────
    def producers_of(self, evidence_type: str, *, _seen: Optional[set[str]] = None) -> list[CapabilityRecord]:
        seen = set(_seen or ())
        if evidence_type in seen:
            return []
        seen.add(evidence_type)
        ids = set(self._by_evidence.get(evidence_type, set()))
        for base in EVIDENCE_DERIVATIONS.get(evidence_type, ()):
            if base != evidence_type:
                ids.update(rec.capability_id for rec in self.producers_of(base, _seen=seen))
        return [self._records[cid] for cid in sorted(ids) if cid in self._records]

    def describe_gap(
        self,
        evidence_type: str,
        *,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Optional[Iterable[str]] = None,
    ) -> CapabilityGap:
        candidates = self.producers_of(evidence_type)
        eligible_set = set(eligible) if eligible is not None else None
        forbidden_set = set(forbidden or ())
        if not candidates:
            return CapabilityGap(
                evidence_type=evidence_type,
                kind="missing_capability",
                detail=f"no registered capability can produce evidence '{evidence_type}'",
            )
        usable = [
            c for c in candidates
            if c.available
            and (eligible_set is None or c.capability_id in eligible_set)
            and c.capability_id not in forbidden_set
        ]
        if not usable:
            unavailable = [c for c in candidates if not c.available]
            denied = [
                c for c in candidates
                if c.capability_id in forbidden_set
                or (eligible_set is not None and c.capability_id not in eligible_set)
            ]
            if denied and len(denied) == len(candidates):
                return CapabilityGap(
                    evidence_type=evidence_type,
                    kind="permission_denied",
                    detail="required capability is not permitted in this channel",
                    candidates=[c.capability_id for c in candidates],
                )
            if unavailable:
                return CapabilityGap(
                    evidence_type=evidence_type,
                    kind="capability_unavailable",
                    detail="; ".join(
                        f"{c.capability_id}: {c.availability_reason or 'unavailable'}" for c in unavailable[:4]
                    ),
                    candidates=[c.capability_id for c in candidates],
                )
            return CapabilityGap(
                evidence_type=evidence_type,
                kind="permission_denied",
                detail="no eligible capability is permitted for this evidence",
                candidates=[c.capability_id for c in candidates],
            )
        return CapabilityGap(
            evidence_type=evidence_type,
            kind="unverified_capability",
            detail="capability cannot independently verify the requested effect",
            candidates=[c.capability_id for c in usable],
        )

    def resolve_evidence_chain(
        self,
        required_evidence: Sequence[str],
        *,
        eligible: Optional[Iterable[str]] = None,
        forbidden: Optional[Iterable[str]] = None,
        forbid_dangerous: bool = False,
    ) -> EvidenceChain:
        """Resolve producers backwards from each required evidence type."""
        chain = EvidenceChain(required=list(dict.fromkeys(required_evidence)))
        eligible_set = set(eligible) if eligible is not None else None
        forbidden_set = set(forbidden or ())
        visiting: set[str] = set()
        added: set[str] = set()

        def usable(rec: CapabilityRecord) -> bool:
            if not rec.available:
                return False
            if forbid_dangerous and rec.safety == "dangerous":
                return False
            if rec.capability_id in forbidden_set:
                return False
            if eligible_set is not None and rec.capability_id not in eligible_set:
                return False
            return True

        def resolve(evidence_type: str) -> Optional[str]:
            if evidence_type in chain.resolved:
                return chain.resolved[evidence_type]
            if evidence_type in visiting:
                return None
            visiting.add(evidence_type)
            try:
                direct_ids = set(self._by_evidence.get(evidence_type, set()))
                direct_candidates = [self._records[cid] for cid in sorted(direct_ids) if cid in self._records]
                direct_ok = [c for c in direct_candidates if usable(c)]
                if direct_ok:
                    pool = [c for c in direct_ok if c.declared] or direct_ok
                else:
                    candidates = self.producers_of(evidence_type)
                    ok = [c for c in candidates if usable(c)]
                    pool = [c for c in ok if c.declared] or ok
                chosen: Optional[CapabilityRecord] = None
                if pool:
                    # Prefer declared over legacy, observers over effectors only within the same tier, then cheapest.
                    pool.sort(
                        key=lambda c: (
                            0 if c.spec.effect_class is EffectClass.OBSERVE else 1,
                            0 if c.admission != ADMISSION_LEGACY else 1,
                            float(c.spec.cost_estimate),
                            c.capability_id,
                        )
                    )
                    chosen = pool[0]
                if chosen is None:
                    gap = self.describe_gap(evidence_type, eligible=eligible, forbidden=forbidden_set)
                    if forbid_dangerous:
                        gap = self._apply_forbid_dangerous(evidence_type, gap, eligible, forbidden_set)
                    chain.gaps.append(gap)
                    chain.unresolved.append(evidence_type)
                    return None
                # Resolve prerequisites first (e.g. close_app requires a running window list).
                for req in chosen.spec.requires:
                    if req != evidence_type:
                        resolve(req)
                chain.resolved[evidence_type] = chosen.capability_id
                if chosen.capability_id not in added:
                    added.add(chosen.capability_id)
                    chain.order.append(chosen.capability_id)
                return chosen.capability_id
            finally:
                visiting.discard(evidence_type)

        for ev in chain.required:
            resolve(ev)
        return chain

    def _apply_forbid_dangerous(
        self,
        evidence_type: str,
        gap: CapabilityGap,
        eligible: Optional[Iterable[str]],
        forbidden: set[str],
    ) -> CapabilityGap:
        candidates = self.producers_of(evidence_type)
        if gap.kind == "missing_capability" or not candidates:
            return gap
        return CapabilityGap(
            evidence_type=evidence_type,
            kind="permission_denied",
            detail="only a dangerous capability can produce this evidence and dangerous tools are disabled in this channel",
            candidates=[c.capability_id for c in candidates],
        )


# ── Process-wide default registry for lightweight consumers ─────────────────

_DEFAULT_REGISTRY: Optional[CapabilityRegistry] = None


def default_registry() -> CapabilityRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = CapabilityRegistry()
        _DEFAULT_REGISTRY.sync_from_catalog(
            [
                {
                    "name": name,
                    "description": desc.get("description", ""),
                    "safety": "safe" if desc.get("effect_class") == EffectClass.OBSERVE.value else "caution",
                    "category": "builtin",
                    "parameters": desc.get("input_schema") or {},
                    "source": "builtin",
                }
                for name, desc in BUILTIN_CAPABILITY_DESCRIPTORS.items()
            ]
        )
    return _DEFAULT_REGISTRY
