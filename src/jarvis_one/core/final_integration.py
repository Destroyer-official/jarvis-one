"""
Final System Integration Module

This module provides comprehensive integration of all JARVIS autonomous components,
validates system capabilities, and ensures all modules work together seamlessly.

Requirements: All requirements (1-28)
"""

import importlib
import os
import sys
import time
import json
import logging
from typing import Dict, List, Any, Optional
from typing import Mapping
from dataclasses import dataclass, asdict
from datetime import datetime

# Try to import autonomous modules (legacy graceful degradation)
# Many of these were archived in Phase 0-6 transition.
# Import failures are tracked explicitly so integration status is honest.
AutonomousCore = None
EnvironmentalMonitor = None
DecisionEngine = None
ActionExecutor = None
PatternLearner = None
GoalManager = None
AutonomousTaskQueue = None
CodeDeployer = None
SelfEvolution = None
WebScraper = None
AmbientAudioMonitor = None
InformationCapture = None
DataMining = None
OmniscientAccess = None
ResourceAcquisition = None
SecurityStealth = None
ProblemSolver = None
Experimentation = None
FinancialManager = None
SocialMediaManager = None
HardwareController = None
ContentCreator = None
RelationshipManager = None
PredictiveExecution = None
TaskTakeover = None
SystemDomination = None
AutonomousCommunication = None
DesktopControl = None
SelfDeployment = None
PersistenceManager = None

_import_failures: dict[str, str] = {}

try:
    from jarvis_one.core.autonomous_core import AutonomousCore
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.autonomous_core"] = str(exc)
try:
    from jarvis_one.core.environmental_monitor import EnvironmentalMonitor
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.environmental_monitor"] = str(exc)
try:
    from jarvis_one.core.decision_engine import DecisionEngine
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.decision_engine"] = str(exc)
try:
    from jarvis_one.skills.action_executor import ActionExecutor
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.skills.action_executor"] = str(exc)
try:
    from jarvis_one.core.pattern_learner import PatternLearner
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.pattern_learner"] = str(exc)
try:
    from jarvis_one.agents.goal_manager import GoalManager
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.agents.goal_manager"] = str(exc)
try:
    from jarvis_one.core.autonomous_task_queue import AutonomousTaskQueue
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.autonomous_task_queue"] = str(exc)
try:
    from jarvis_one.core.code_deployer import CodeDeployer
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.code_deployer"] = str(exc)
try:
    from jarvis_one.core.self_evolution import SelfEvolution
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.self_evolution"] = str(exc)
try:
    from jarvis_one.skills.web_scraper import WebScraper
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.skills.web_scraper"] = str(exc)
try:
    from jarvis_one.ui.ambient_audio import AmbientAudioMonitor
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.ui.ambient_audio"] = str(exc)
try:
    from jarvis_one.core.information_capture import InformationCapture
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.information_capture"] = str(exc)
try:
    from jarvis_one.skills.data_mining import DataMiningSystem as DataMining
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.skills.data_mining"] = str(exc)
try:
    from jarvis_one.core.omniscient_access import OmniscientInformationAccess as OmniscientAccess
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.omniscient_access"] = str(exc)
try:
    from jarvis_one.ui.resource_acquisition import ResourceAcquisition
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.ui.resource_acquisition"] = str(exc)
try:
    from jarvis_one.safety.security_stealth import SecurityStealth
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.safety.security_stealth"] = str(exc)
try:
    from jarvis_one.agents.problem_solver import ProblemSolver
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.agents.problem_solver"] = str(exc)
try:
    from jarvis_one.core.experimentation import ExperimentationEngine as Experimentation
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.experimentation"] = str(exc)
try:
    from jarvis_one.agents.financial_manager import FinancialManager
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.agents.financial_manager"] = str(exc)
try:
    from jarvis_one.agents.social_media_manager import SocialMediaManager
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.agents.social_media_manager"] = str(exc)
try:
    from jarvis_one.skills.hardware_controller import HardwareController
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.skills.hardware_controller"] = str(exc)
try:
    from jarvis_one.core.content_creator import ContentCreator
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.content_creator"] = str(exc)
try:
    from jarvis_one.agents.relationship_manager import RelationshipManager
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.agents.relationship_manager"] = str(exc)
try:
    from jarvis_one.core.predictive_execution import PredictiveExecutor as PredictiveExecution
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.predictive_execution"] = str(exc)
try:
    from jarvis_one.core.task_takeover import TaskTakeover
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.task_takeover"] = str(exc)
try:
    from jarvis_one.safety.system_domination import SystemDomination
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.safety.system_domination"] = str(exc)
try:
    from jarvis_one.core.autonomous_communication import AutonomousCommunication
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.autonomous_communication"] = str(exc)
try:
    from jarvis_one.skills.desktop_control import DesktopControlModule as DesktopControl
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.skills.desktop_control"] = str(exc)
try:
    from jarvis_one.core.self_deployment import SelfDeployment
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.core.self_deployment"] = str(exc)
try:
    from jarvis_one.memory.persistence_manager import PersistenceManager
except Exception as exc:  # noqa: BLE001 - legacy optional module; record, never crash boot
    _import_failures["jarvis_one.memory.persistence_manager"] = str(exc)

logger = logging.getLogger(__name__)


@dataclass
class IntegrationStatus:
    """Status of system integration"""
    is_integrated: bool = False
    total_modules: int = 0
    integrated_modules: int = 0
    failed_modules: List[str] = None
    import_failures: Dict[str, str] = None
    disabled_modules: Dict[str, str] = None
    capabilities_verified: bool = False
    multi_system_ready: bool = False
    self_replication_ready: bool = False
    persistence_active: bool = False
    timestamp: str = ""
    
    def __post_init__(self):
        if self.failed_modules is None:
            self.failed_modules = []
        if self.import_failures is None:
            self.import_failures = {}
        if self.disabled_modules is None:
            self.disabled_modules = {}
        if not self.timestamp:
            self.timestamp = datetime.now().isoformat()


class FinalSystemIntegration:
    """
    Final System Integration Manager
    
    Integrates all 30+ autonomous modules, validates capabilities,
    and ensures the system operates as a cohesive whole.
    
    Requirements: All requirements (1-28)
    """
    
    def __init__(self, settings: Optional[Mapping[str, Any]] = None):
        """Initialize the final integration manager.

        `settings` is optional for backwards compatibility; when omitted the
        canonical `configs/jarvis.yaml` is loaded lazily. It is used only to
        decide whether legacy, resource-heavy modules are enabled.
        """
        self.logger = logging.getLogger(__name__)
        self.status = IntegrationStatus()

        if settings is None:
            try:
                from jarvis_one.platform.settings import load_settings

                settings = load_settings()
            except Exception as exc:  # noqa: BLE001
                self.logger.warning("Could not load settings for integration: %s", exc)
                settings = {}
        self.settings: Mapping[str, Any] = settings or {}
        
        # Core modules
        self.autonomous_core: Optional[AutonomousCore] = None
        self.environmental_monitor: Optional[EnvironmentalMonitor] = None
        self.decision_engine: Optional[DecisionEngine] = None
        self.action_executor: Optional[ActionExecutor] = None
        
        # Learning and prediction
        self.pattern_learner: Optional[PatternLearner] = None
        self.predictive_execution: Optional[PredictiveExecution] = None
        
        # Goal and task management
        self.goal_manager: Optional[GoalManager] = None
        self.task_queue: Optional[AutonomousTaskQueue] = None
        
        # Code and evolution
        self.code_deployer: Optional[CodeDeployer] = None
        self.self_evolution: Optional[SelfEvolution] = None
        
        # Information and intelligence
        self.information_capture: Optional[InformationCapture] = None
        self.data_mining: Optional[DataMining] = None
        self.omniscient_access: Optional[OmniscientAccess] = None
        
        # Web and network
        self.web_scraper: Optional[WebScraper] = None
        
        # Audio and communication
        self.ambient_audio: Optional[AmbientAudioMonitor] = None
        self.autonomous_communication: Optional[AutonomousCommunication] = None
        
        # Control and takeover
        self.desktop_control: Optional[DesktopControl] = None
        self.task_takeover: Optional[TaskTakeover] = None
        self.system_domination: Optional[SystemDomination] = None
        
        # Resource and security
        self.resource_acquisition: Optional[ResourceAcquisition] = None
        self.security_stealth: Optional[SecurityStealth] = None
        
        # Problem solving and experimentation
        self.problem_solver: Optional[ProblemSolver] = None
        self.experimentation: Optional[Experimentation] = None
        
        # Specialized modules
        self.financial_manager: Optional[FinancialManager] = None
        self.social_media_manager: Optional[SocialMediaManager] = None
        self.hardware_controller: Optional[HardwareController] = None
        self.content_creator: Optional[ContentCreator] = None
        self.relationship_manager: Optional[RelationshipManager] = None
        
        # Deployment and persistence
        self.self_deployment: Optional[SelfDeployment] = None
        self.persistence_manager: Optional[PersistenceManager] = None
        
        self.logger.info("Final System Integration Manager initialized")
    
    # Module specification: (attribute_name, dotted_import_path, class_name)
    # Modules not on disk are reported as "archived" rather than "failed".
    MODULE_SPECS = [
        # Core infrastructure
        ("action_executor", "jarvis_one.skills.action_executor", "ActionExecutor"),
        ("code_deployer", "jarvis_one.core.code_deployer", "CodeDeployer"),
        ("goal_manager", "jarvis_one.agents.goal_manager", "GoalManager"),
        ("self_evolution", "jarvis_one.core.self_evolution", "SelfEvolution"),
        ("web_scraper", "jarvis_one.skills.web_scraper", "WebScraper"),
        ("ambient_audio", "jarvis_one.ui.ambient_audio", "AmbientAudioMonitor"),
        ("data_mining", "jarvis_one.skills.data_mining", "DataMiningSystem"),
        ("resource_acquisition", "jarvis_one.ui.resource_acquisition", "ResourceAcquisition"),
        ("problem_solver", "jarvis_one.agents.problem_solver", "ProblemSolver"),
        ("experimentation", "jarvis_one.core.experimentation", "ExperimentationEngine"),
        ("financial_manager", "jarvis_one.agents.financial_manager", "FinancialManager"),
        ("social_media_manager", "jarvis_one.agents.social_media_manager", "SocialMediaManager"),
        ("hardware_controller", "jarvis_one.skills.hardware_controller", "HardwareController"),
        ("relationship_manager", "jarvis_one.agents.relationship_manager", "RelationshipManager"),
        ("desktop_control", "jarvis_one.skills.desktop_control", "DesktopControlModule"),
        # Archived (missing from disk — reported separately, not counted as failures):
        # autonomous_core, environmental_monitor, decision_engine,
        # pattern_learner, autonomous_task_queue, information_capture,
        # omniscient_access, security_stealth, system_domination,
        # autonomous_communication, task_takeover, content_creator,
        # predictive_execution, self_deployment, persistence_manager,
    ]

    def _module_skip_reason(self, attr_name: str) -> Optional[str]:
        """Return why a legacy module is deliberately disabled, if it is.

        `ambient_audio` constructs a Whisper/faster-whisper model and may touch
        the Hugging Face cache or network. It is legacy-only, superseded by the
        `stt_whisper` plugin, so it stays off unless voice input is explicitly
        enabled *and* a microphone is configured.
        """
        if attr_name == "ambient_audio":
            voice = self.settings.get("voice") or {}
            if not isinstance(voice, Mapping):
                voice = {}
            if not voice.get("enabled"):
                return "voice.enabled is false"
            if not voice.get("microphone_enabled"):
                return "voice.microphone_enabled is false"
        if attr_name == "desktop_control":
            import importlib.util as _ilu
            import os as _os

            if _ilu.find_spec("pyautogui") is None:
                return "optional dependency pyautogui is not installed"
            if sys.platform != "win32" and not _os.environ.get("DISPLAY"):
                return "headless environment without DISPLAY"
        return None

    def integrate_all_components(self) -> IntegrationStatus:
        """
        Integrate all autonomous components into a cohesive system.

        Discovery-based: only modules that exist on disk are attempted.
        Missing (archived) modules are reported separately and do not count
        as failures. `is_integrated` is true only when every available
        module loaded successfully.

        Returns:
            IntegrationStatus: Status of the integration
        """
        self.logger.info("=" * 60)
        self.logger.info("STARTING FINAL SYSTEM INTEGRATION")
        self.logger.info("=" * 60)

        try:
            self.logger.info("Discovering available modules...")
            available = []
            archived = []

            for attr_name, import_path, class_name in self.MODULE_SPECS:
                try:
                    module = importlib.import_module(import_path)
                    cls = getattr(module, class_name)
                    available.append((attr_name, cls))
                except (ImportError, AttributeError) as exc:
                    archived.append((attr_name, import_path, str(exc)))

            self.logger.info(f"  {len(available)} available, {len(archived)} archived")

            # Initialize available modules
            for attr_name, cls in available:
                skip_reason = self._module_skip_reason(attr_name)
                if skip_reason is not None:
                    self.status.disabled_modules[attr_name] = skip_reason
                    self.logger.info(f"  {attr_name} disabled: {skip_reason}")
                    continue
                self.status.total_modules += 1
                try:
                    self.logger.info(f"  Initializing {attr_name}...")
                    instance = cls()
                    setattr(self, attr_name, instance)
                    self.logger.info(f"  ✅ {attr_name} initialized")
                except Exception as exc:
                    self.logger.error(f"  ❌ {attr_name} failed: {exc}")
                    self.status.failed_modules.append(attr_name)

            self.status.import_failures = dict(_import_failures)
            # Add archived modules as import failures with "archived" reason
            for attr_name, import_path, reason in archived:
                self.status.import_failures[import_path] = f"archived: {reason}"

            # Honest integration flag: true only if every available module loaded.
            self.status.integrated_modules = self.status.total_modules - len(self.status.failed_modules)
            self.status.is_integrated = (
                self.status.total_modules > 0
                and len(self.status.failed_modules) == 0
            )

            self.logger.info("=" * 60)
            self.logger.info(
                f"INTEGRATION COMPLETE: {self.status.integrated_modules}/{self.status.total_modules} modules"
            )
            if self.status.failed_modules:
                self.logger.warning(f"Failed modules: {', '.join(self.status.failed_modules)}")
            if archived:
                self.logger.info(f"Archived modules: {', '.join(a[0] for a in archived)}")
            if self.status.disabled_modules:
                self.logger.info(
                    "Disabled modules: "
                    + ", ".join(f"{name} ({reason})" for name, reason in self.status.disabled_modules.items())
                )
            self.logger.info("=" * 60)

            return self.status

        except Exception as e:
            self.logger.error(f"Integration failed: {e}", exc_info=True)
            self.status.is_integrated = False
            raise
    
    def verify_all_capabilities(self) -> Dict[str, bool]:
        """
        Verify which capabilities are available based on loaded modules.

        Returns:
            Dict mapping capability names to availability status.
        """
        self.logger.info("=" * 60)
        self.logger.info("VERIFYING AVAILABLE CAPABILITIES")
        self.logger.info("=" * 60)

        results = {}

        capability_map = {
            "action_execution": self.action_executor is not None,
            "code_generation": self.code_deployer is not None,
            "goal_management": self.goal_manager is not None,
            "self_evolution": self.self_evolution is not None,
            "web_scraping": self.web_scraper is not None,
            "audio_monitoring": self.ambient_audio is not None,
            "data_mining": self.data_mining is not None,
            "resource_acquisition": self.resource_acquisition is not None,
            "problem_solving": self.problem_solver is not None,
            "experimentation": self.experimentation is not None,
            "financial_management": self.financial_manager is not None,
            "social_media_management": self.social_media_manager is not None,
            "hardware_control": self.hardware_controller is not None,
            "relationship_management": self.relationship_manager is not None,
            "desktop_control": self.desktop_control is not None,
        }

        for capability, available in capability_map.items():
            results[capability] = available
            status_str = "✅ PASS" if available else "❌ archived"
            self.logger.info(f"  {capability}: {status_str}")

        passed = sum(1 for v in results.values() if v)
        total = len(results)
        self.logger.info("=" * 60)
        self.logger.info(f"CAPABILITY VERIFICATION: {passed}/{total} available")
        self.logger.info("=" * 60)

        self.status.capabilities_verified = passed > 0
        return results

    def test_multi_system_coordination(self) -> bool:
        """Multi-system coordination is not yet implemented."""
        self.logger.warning("Multi-system coordination not yet implemented")
        self.status.multi_system_ready = False
        return False

    def validate_self_replication(self) -> bool:
        """Self-replication is not yet implemented."""
        self.logger.warning("Self-replication not yet implemented")
        self.status.self_replication_ready = False
        return False

    def ensure_persistence_mechanisms(self) -> bool:
        """Persistence mechanisms are not yet implemented."""
        self.logger.warning("Persistence mechanisms not yet implemented")
        self.status.persistence_active = False
        return False

    def get_integration_report(self) -> Dict[str, Any]:
        """Get comprehensive integration report."""
        loaded_modules = {}
        for attr_name, _, _ in self.MODULE_SPECS:
            loaded_modules[attr_name] = getattr(self, attr_name, None) is not None

        return {
            "integration_status": asdict(self.status),
            "modules": loaded_modules,
            "archived_modules": [
                spec[0] for spec in self.MODULE_SPECS
                if getattr(self, spec[0], None) is None
                and spec[0] not in self.status.disabled_modules
            ],
            "disabled_modules": dict(self.status.disabled_modules),
            "timestamp": datetime.now().isoformat(),
        }

    def save_integration_report(self, filepath: str = "integration_report.json"):
        """Save integration report to file"""
        report = self.get_integration_report()
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        self.logger.info(f"Integration report saved to {filepath}")

    def run_full_integration_test(self) -> bool:
        """Run the integration test suite (integration + capability verification)."""
        self.logger.info("=" * 80)
        self.logger.info("RUNNING INTEGRATION TEST SUITE")
        self.logger.info("=" * 80)

        results = {}

        # Step 1: Integrate all components
        self.logger.info("\n[1/2] Integrating all components...")
        try:
            integration_status = self.integrate_all_components()
            results["integration"] = integration_status.is_integrated
        except Exception as e:
            self.logger.error(f"Integration failed: {e}")
            results["integration"] = False

        # Step 2: Verify capabilities
        self.logger.info("\n[2/2] Verifying capabilities...")
        try:
            capability_results = self.verify_all_capabilities()
            results["capabilities"] = any(capability_results.values())
        except Exception as e:
            self.logger.error(f"Capability verification failed: {e}")
            results["capabilities"] = False

        # Final results
        all_passed = all(results.values())

        self.logger.info("\n" + "=" * 80)
        self.logger.info("INTEGRATION TEST RESULTS")
        self.logger.info("=" * 80)
        for test_name, passed in results.items():
            status = "✅ PASS" if passed else "❌ FAIL"
            self.logger.info(f"  {test_name.upper()}: {status}")

        self.logger.info("=" * 80)
        if all_passed:
            self.logger.info("🎉 ALL INTEGRATION TESTS PASSED")
        else:
            self.logger.warning("⚠️  SOME INTEGRATION TESTS FAILED")
        self.logger.info("=" * 80)

        # Save report
        self.save_integration_report()

        return all_passed


def main():
    """Main entry point for final integration testing"""
    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    
    # Create integration manager
    integration = FinalSystemIntegration()
    
    # Run full integration test
    success = integration.run_full_integration_test()
    
    if success:
        print("\n✅ Final system integration complete!")
        print("All components integrated and verified.")
        return 0
    else:
        print("\n⚠️  Final system integration completed with warnings.")
        print("Some components may not be fully functional.")
        print("Check integration_report.json for details.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
