import os
import sys
import warnings

# Suppress annoying deprecated package warnings from PyTorch/libraries
warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", category=UserWarning)

# Kill tqdm progress bars and tokenizer warnings
os.environ["TQDM_DISABLE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"

# NUCLEAR tqdm kill: sentence-transformers ignores TQDM_DISABLE and passes
# show_progress_bar=True explicitly. Monkeypatch tqdm at the class level
# BEFORE any library imports it. This is the only reliable way.
import tqdm
import tqdm.auto
class _SilentTqdm:
    """A drop-in tqdm replacement that produces zero output."""
    _lock = None
    def __init__(self, *args, **kwargs):
        self._iterable = args[0] if args else kwargs.get('iterable', [])
        self.total = kwargs.get('total', None)
        self.n = 0
        self.disable = True
    def __iter__(self):
        return iter(self._iterable)
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def update(self, *args, **kwargs):
        pass
    def close(self):
        pass
    def set_description(self, *args, **kwargs):
        pass
    def set_postfix(self, *args, **kwargs):
        pass
    def refresh(self, *args, **kwargs):
        pass
    def reset(self, *args, **kwargs):
        pass
    def clear(self, *args, **kwargs):
        pass
    @classmethod
    def get_lock(cls):
        import threading
        if cls._lock is None:
            cls._lock = threading.Lock()
        return cls._lock
    @classmethod
    def set_lock(cls, lock):
        cls._lock = lock
    @classmethod
    def external_write_mode(cls, *args, **kwargs):
        import contextlib
        return contextlib.nullcontext()
    def write(self, s, *args, **kwargs):
        pass
    @classmethod
    def pandas(cls, *args, **kwargs):
        return cls
    @staticmethod
    def text_generator(*args, **kwargs):
        return iter([])

tqdm.tqdm = _SilentTqdm
tqdm.auto.tqdm = _SilentTqdm
sys.modules['tqdm'].tqdm = _SilentTqdm
sys.modules['tqdm.auto'].tqdm = _SilentTqdm

# Force pure UTF-8 for clean logging without Windows fallback errors
os.environ["PYTHONIOENCODING"] = "utf-8"
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

import time
import logging
from pathlib import Path

# Setup Path: allow `python -m jarvis_one` from a source checkout.
SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

# Import required components
from jarvis_one.core.final_integration import FinalSystemIntegration
from jarvis_one.core.errors import get_logger

def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def print_banner():
    ascii_art = """
          ██╗ █████╗ ██████╗ ██╗   ██╗██╗███████╗
          ██║██╔══██╗██╔══██╗██║   ██║██║██╔════╝
          ██║███████║██████╔╝██║   ██║██║███████╗ 
    ██    ██║██╔══██║██╔══██╗╚██╗ ██╔╝██║╚════██║
    ████████║██║  ██║██║  ██║ ╚████╔╝ ██║███████║
          ╚═╝╚═╝  ╚═╝╚═╝  ╚═╝  ╚═══╝  ╚═╝╚══════╝
    =========================================
     IRONMAN+ AUTONOMOUS AGENTIC AI v3.0
    =========================================
    """
    print(ascii_art)

def main():
    clear_screen()
    
    # Target all logs to a background file instead of the console
    logging.basicConfig(
        level=logging.INFO, 
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        filename='jarvis_daemon.log',
        filemode='a',
        encoding='utf-8'
    )
    
    # Suppress console log spam from submodules
    class _NoConsoleFilter(logging.Filter):
        """Blocks all log records from reaching stream (console) handlers."""
        def filter(self, record):
            return False
    
    _console_block = _NoConsoleFilter()
    root_logger = logging.getLogger()
    # Remove existing stream handlers
    for h in list(root_logger.handlers):
        if not hasattr(h, 'baseFilename'):
            root_logger.removeHandler(h)
    # Guard: block any stream handler added later by submodules
    _original_addHandler = logging.Logger.addHandler
    def _guarded_addHandler(self_logger, handler):
        if isinstance(handler, logging.StreamHandler) and not hasattr(handler, 'baseFilename'):
            handler.addFilter(_console_block)
        _original_addHandler(self_logger, handler)
    logging.Logger.addHandler = _guarded_addHandler
            
    logger = get_logger()
    
    print_banner()
    print("Initializing JARVIS IRONMAN+ Autonomous System...\n")
    
    # Phase 1: Background Integration (non-blocking)
    print("[1/3] Integrating Background Sub-Systems...")
    integration = FinalSystemIntegration()
    status = integration.integrate_all_components()
    
    if not status.is_integrated:
        print("⚠ Warning: Some sub-systems failed to integrate. Continuing with available modules.")
        logger.warning("Partial system integration.")
    else:
        print("      ✓ Sub-systems fully integrated and operational.\n")
    
    # Phase 2: Evolution Activation (optional, graceful)
    print("[2/3] Activating Evolution Engine...")
    try:
        from jarvis_one.core.autonomous_evolution_activator import AutonomousEvolutionActivator
        activator = AutonomousEvolutionActivator()
        if activator.initialize_systems():
            print("      ✓ Evolution and self-improvement protocols active.\n")
        else:
            print("      ⚠ Evolution engine partially initialized.\n")
    except Exception as e:
        print(f"      ⚠ Evolution engine unavailable: {e}\n")
        logger.warning(f"Evolution activator failed: {e}")

    # Phase 3: Boot Core Orchestrator (THE MAIN EVENT)
    print("[3/3] Booting IRONMAN+ Core Orchestrator...\n")
    
    core = integration.autonomous_core
    jarvis_core = None
    
    try:
        from jarvis_one.core.jarvis import JarvisOrchestrator
        
        print("[ Booting Full IRONMAN+ Autonomous AI Core... ]")
        try:
            jarvis_core = JarvisOrchestrator()
            print("[ Neural Orchestration Engine Online. ]\n")
        except Exception as e:
            print(f"[ Core boot failed: {e} ]")
            logger.error(f"JarvisOrchestrator boot failed: {e}")
            import traceback
            traceback.print_exc()
    except Exception as e:
        print(f"[ Failed to import JarvisOrchestrator: {e} ]")
        logger.error(f"Import failed: {e}")

    print("=======================================================")
    print(" JARVIS IRONMAN+ AUTONOMOUS SYSTEM ONLINE")
    print("=======================================================\n")
    
    # Interactive Foreground Chat UI
    print("[ JARVIS INTERACTIVE TERMINAL ONLINE ]")
    print("  Commands:")
    print("    • 'voice mode'        — Start voice interaction")
    print("    • 'autonomous mode'   — Start fully autonomous operation")
    print("    • 'autonomous status' — Check autonomous mode status")
    print("    • 'system status'     — Full IRONMAN+ metrics dashboard")
    print("    • 'deep research <topic>' — Multi-source arXiv+GitHub+Web research")
    print("    • 'exit'              — Shutdown")
    print("    • Or just chat normally\n")
    
    try:
        while True:
            try:
                cmd = input("\nYOU> ")
            except EOFError:
                break
                
            if not cmd.strip():
                continue
            
            cmd_lower = cmd.lower().strip()
            
            # ── EXIT ──
            if cmd_lower in ['exit', 'quit', 'stop']:
                print("JARVIS> Initiating graceful shutdown sequence...")
                _shutdown(jarvis_core, core)
                sys.exit(0)
            
            # ── SYSTEM STATUS ──
            if cmd_lower in ['system status', 'status', 'metrics', 'dashboard']:
                if jarvis_core:
                    jarvis_core.show_system_status()
                else:
                    print("JARVIS> Core offline. Cannot show status.")
                continue
            
            # ── AUTONOMOUS STATUS ──
            if cmd_lower in ['autonomous status', 'autonomous info']:
                if jarvis_core:
                    jarvis_core.get_autonomous_status()
                else:
                    print("JARVIS> Core offline.")
                continue
            
            # ── VOICE MODE ──
            if cmd_lower == 'voice mode':
                if jarvis_core:
                    jarvis_core.start_voice_mode()
                else:
                    print("JARVIS> Core offline. Voice mode unavailable.")
                continue
            
            # ── AUTONOMOUS MODE ──
            if cmd_lower == 'autonomous mode':
                if jarvis_core:
                    jarvis_core.start_autonomous_mode()
                else:
                    print("JARVIS> Core offline. Autonomous mode unavailable.")
                continue
            
            # ── DEEP RESEARCH ──
            if cmd_lower.startswith('deep research '):
                topic = cmd[len('deep research '):].strip()
                if jarvis_core and hasattr(jarvis_core, 'multi_researcher') and jarvis_core.multi_researcher:
                    print(f"\n🔬 Initiating multi-source deep research on: {topic}")
                    print("   Searching arXiv papers + GitHub repos + Web...\n")
                    try:
                        report = jarvis_core.multi_researcher.research(topic)
                        print(f"📊 Research Report: {report.total_sources} sources found in {report.research_time_seconds:.1f}s")
                        if report.synthesis:
                            print(f"\n📝 Synthesis:\n{report.synthesis}\n")
                        if report.key_findings:
                            print("🔑 Key Findings:")
                            for i, finding in enumerate(report.key_findings, 1):
                                print(f"  {i}. {finding}")
                        if report.sources:
                            print(f"\n📚 Sources:")
                            for src in report.sources[:8]:
                                icon = "📄" if src.source_type == "arxiv" else ("💻" if src.source_type == "github" else "🌐")
                                print(f"  {icon} [{src.source_type.upper()}] {src.title}")
                                if src.url:
                                    print(f"     {src.url}")
                        print()
                    except Exception as e:
                        print(f"JARVIS> Research error: {e}")
                else:
                    # Fall through to process_text_input which will handle it via LLM
                    if jarvis_core:
                        jarvis_core.process_text_input(cmd)
                    else:
                        print("JARVIS> Core offline. Cannot process.")
                continue
            
            # ── NORMAL INPUT → JARVIS ──
            if jarvis_core:
                try:
                    jarvis_core.process_text_input(cmd)
                except Exception as e:
                    print(f"JARVIS> Processing error: {e}")
                    logger.error(f"process_text_input error: {e}")
            else:
                print("JARVIS> Core offline. Cannot process.")
                
    except KeyboardInterrupt:
        print("\n\nShutdown requested. Cleaning up...")
        _shutdown(jarvis_core, core)
        sys.exit(0)
    except Exception as e:
        logger.error(f"Fatal error in terminal loop: {e}")
        print(f"CRITICAL ERROR: {e}")
        _shutdown(jarvis_core, core)
        sys.exit(1)


def _shutdown(jarvis_core, core):
    """Graceful shutdown of all systems."""
    if jarvis_core:
        try:
            jarvis_core.stop_autonomous_mode()
        except Exception:
            pass
        # End state persistence session
        try:
            if hasattr(jarvis_core, 'state_persistence') and jarvis_core.state_persistence:
                jarvis_core.state_persistence.end_session()
        except Exception:
            pass
    if core:
        try:
            core.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    main()
