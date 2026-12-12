import sys
import os
import threading
import time

# Suppress tqdm progress bars from sentence-transformers/chromadb
os.environ["TQDM_DISABLE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
try:
    import tqdm, tqdm.auto
    class _SilentTqdm:
        _lock = None
        def __init__(self, *a, **kw):
            self._it = a[0] if a else kw.get('iterable', [])
            self.total = kw.get('total', None)
            self.n = 0
            self.disable = True
        def __iter__(self): return iter(self._it)
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def update(self, *a, **kw): pass
        def close(self): pass
        def set_description(self, *a, **kw): pass
        def set_postfix(self, *a, **kw): pass
        def refresh(self, *a, **kw): pass
        def reset(self, *a, **kw): pass
        def clear(self, *a, **kw): pass
        def write(self, s, *a, **kw): pass
        @classmethod
        def get_lock(cls):
            import threading
            if cls._lock is None: cls._lock = threading.Lock()
            return cls._lock
        @classmethod
        def set_lock(cls, lock): cls._lock = lock
        @classmethod
        def external_write_mode(cls, *a, **kw):
            import contextlib
            return contextlib.nullcontext()
        @classmethod
        def pandas(cls, *a, **kw): return cls
    tqdm.tqdm = _SilentTqdm
    tqdm.auto.tqdm = _SilentTqdm
except ImportError:
    pass

# Add project root to path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from jarvis_one.agents.llm_agent import LLMAgent
from jarvis_one.agents.router_agent import RouterAgent, FunctionCall
from jarvis_one.skills.automation_agent import AutomationAgent
from jarvis_one.agents.search_agent import SearchAgent
from jarvis_one.agents.document_agent import DocumentAgent
from jarvis_one.skills.web_scraper import WebScraper
from jarvis_one.skills.tool_executor import ToolExecutor
from jarvis_one.ui.wake_word_engine import WakeWordEngine
from jarvis_one.ui.hearing_agent import HearingAgent
from jarvis_one.ui.voice_agent import VoiceAgent
from jarvis_one.core.agentic_loop import AgenticLoop
from jarvis_one.core.react_planner import ReActPlanner
from jarvis_one.skills.web_research_pipeline import WebResearchPipeline
from jarvis_one.core.capability_forge import CapabilityForge
from jarvis_one.ui.ui_feedback import UIFeedback, get_ui_feedback
from jarvis_one.core.smart_intent_classifier import SmartIntentClassifier
from jarvis_one.skills.smart_executor import SmartExecutor
from jarvis_one.core.errors import get_logger, log_info, log_error, log_warning
from jarvis_one.core.task_execution_validator import TaskExecutionValidator

from jarvis_one.core.execution_tracer import ExecutionTracer, StepType
from jarvis_one.core.state_persistence import StatePersistence, TaskState
from jarvis_one.core import config


class JarvisOrchestrator:
    """
    Central orchestrator for JARVIS assistant.
    Manages all agents and coordinates voice/text interactions.
    """
    
    def __init__(self):
        """Initialize the JARVIS orchestrator with all agents."""
        # Initialize logging
        self.logger = get_logger()
        log_info("=" * 60)
        log_info("JARVIS System Starting")
        log_info("=" * 60)
        
        # Initialize UI feedback system
        self.ui = get_ui_feedback(verbose=True)
        self.ui.startup_banner()
        
        # Initialize core components
        log_info("Initializing LLM Agent...")
        self.brain = LLMAgent()
        self.chat_history = [{"role": "system", "content": "You are Jarvis, a helpful AI assistant with access to tools."}]
        self.brain.load("friend")
        log_info("LLM Agent initialized with 'friend' model")
        
        # Initialize Router Agent with tool registry
        progress = self.ui.create_progress("Initializing Router Agent...")
        progress.start()
        log_info("Initializing Router Agent...")
        self.router = RouterAgent()
        tool_count = len(self.router.get_tool_registry())
        progress.stop(f"   ✅ {tool_count} tools registered")
        log_info(f"Router Agent initialized with {tool_count} tools")
        
        # Initialize Memory Module
        self.memory = None
        self.memory_consolidator = None
        self.intelligent_memory = None
        try:
            from jarvis_one.memory.unified_memory import UnifiedMemory
            from jarvis_one.memory.memory_consolidator import MemoryConsolidator
            from jarvis_one.memory.intelligent_memory_manager import IntelligentMemoryManager
            self.ui.info("Initializing Letta-Style Unified Memory + Intelligent Memory Manager...")
            self.memory = UnifiedMemory(persist_dir="jarvis_memory")
            self.memory_consolidator = MemoryConsolidator(self.memory, self.brain)
            self.memory_consolidator.start()
            self.intelligent_memory = IntelligentMemoryManager(
                unified_memory=self.memory, llm_agent=self.brain
            )
            log_info("Unified Memory + Intelligent Memory Manager initialized")
        except Exception as e:
            log_warning(f"Could not initialize Memory system: {e}")
        
        # Initialize Tool Agents
        progress = self.ui.create_progress("Initializing Tool Agents...")
        progress.start()
        log_info("Initializing Tool Agents...")
        self.automation_agent = AutomationAgent()
        self.search_agent = SearchAgent(llm_agent=self.brain)
        self.document_agent = DocumentAgent(memory_module=self.memory)
        
        # Initialize Vision Agent for tool execution
        from jarvis_one.skills.vision_agent import VisionAgent
        self.vision_agent = VisionAgent()
        
        # Initialize Deep Research WebScraper
        self.ui.info("Initializing Playwright Deep Research capabilities...")
        self.web_scraper = WebScraper(use_playwright=True)
        log_info("WebScraper initialized successfully")
        
        # Initialize Native Tool Executor
        raw_tool_executor = ToolExecutor(
            automation_agent=self.automation_agent,
            search_agent=self.search_agent,
            document_agent=self.document_agent,
            vision_agent=self.vision_agent,
            web_scraper=self.web_scraper
        )
        
        # Wrap in Unified MCP Tool System
        from jarvis_one.skills.tool_system import UnifiedToolSystem
        self.tool_executor = UnifiedToolSystem(raw_tool_executor)
        
        # Initialize Smart Intent Classifier and Executor
        self.smart_classifier = SmartIntentClassifier(llm_agent=self.brain)
        self.smart_executor = SmartExecutor(
            automation_agent=self.automation_agent,
            vision_agent=self.vision_agent,
            search_agent=self.search_agent
        )
        
        progress.stop("   ✅ Tool agents ready")
        log_info("Tool agents initialized successfully")
        
        # Initialize Agentic Loop Manager
        progress = self.ui.create_progress("Initializing Agentic Loop Manager & External Verifier...")
        progress.start()
        log_info("Initializing Agentic Loop Manager...")
        
        from jarvis_one.core.external_verifier import ExternalVerifier
        self.external_verifier = ExternalVerifier(self.brain)
        
        # Initialize ReflexionMemory for learning from failed tasks
        self.reflexion_memory = None
        try:
            from jarvis_one.core.reflexion_memory import ReflexionMemory
            self.reflexion_memory = ReflexionMemory()
            log_info("ReflexionMemory initialized")
        except Exception as e:
            log_warning(f"ReflexionMemory unavailable: {e}")

        from jarvis_one.core.react_planner import AdvancedReasoningEngine
        self.react_planner = AdvancedReasoningEngine(
            llm_agent=self.brain,
            router_agent=self.router,
            tool_system=self.tool_executor,
            verifier=self.external_verifier,
            memory=self.memory,
            reflexion_memory=self.reflexion_memory
        )

        from jarvis_one.core.agentic_loop import AgenticLoop
        self.agentic_loop = AgenticLoop(
            llm_agent=self.brain,
            reasoning_engine=self.react_planner
        )
        
        # Initialize Web Research Pipeline
        self.research_pipeline = WebResearchPipeline(llm_agent=self.brain)
        
        # Initialize Capability Forge (self-coding engine)
        self.capability_forge = CapabilityForge(llm_agent=self.brain)
        
        # Initialize Capability Gap Detector (self-evolution trigger)
        self.gap_detector = None
        try:
            from jarvis_one.core.capability_gap_detector import CapabilityGapDetector
            self.gap_detector = CapabilityGapDetector(
                capability_forge=self.capability_forge,
                tool_system=self.tool_executor
            )
        except ImportError:
            log_warning("CapabilityGapDetector not available (archived). Using Phase 5 reflection engine instead.")
        
        # Initialize Multi-Source Researcher
        try:
            from jarvis_one.skills.multi_source_researcher import MultiSourceResearcher
            self.multi_researcher = MultiSourceResearcher(
                llm_agent=self.brain,
                web_research_pipeline=self.research_pipeline
            )
        except Exception as e:
            log_warning(f"Multi-source researcher init failed: {e}")
            self.multi_researcher = None
        
        # Initialize Agent Blackboard
        try:
            from jarvis_one.agents.agent_blackboard import AgentBlackboard
            self.blackboard = AgentBlackboard()
        except Exception as e:
            log_warning(f"Agent blackboard init failed: {e}")
            self.blackboard = None
        
        progress.stop("   ✅ Agentic loop + ReAct planner + Forge + Gap Detector ready")
        log_info("Full agentic stack initialized: Loop, ReAct, Forge, GapDetector, MultiResearcher, Blackboard")
        
        # Initialize voice components (lazy loading)
        self.wake_word_engine = None
        self.hearing_agent = None
        self.voice_agent = None
        
        # Voice mode state
        self.voice_mode_active = False
        self.voice_mode_thread = None
        
        # =====================================================================
        # IRONMAN AUTONOMOUS CORE ACTIVATION
        # =====================================================================
        self.ui.info("Initializing Ironman Autonomous Architectures...")
        
        # 1. 100% Success Task Validator
        self.validator = TaskExecutionValidator(tool_system=self.tool_executor)
        
        # 2. Self Evolution / Self Coding Module
        self.reflection = None
        self.learner = None
        self.evolution_core = None
        try:
            from jarvis_one.core.reflection_engine import ReflectionEngine
            from jarvis_one.core.continuous_learner import ContinuousLearner
            from jarvis_one.core.self_evolution import SelfEvolutionSystem
            
            self.reflection = ReflectionEngine(self.brain)
            
            # Get procedural store from memory or create standalone
            procedural = getattr(self.memory, 'procedural', None)
            if procedural is None:
                try:
                    from jarvis_one.memory.procedural_store import ProceduralStore
                    procedural = ProceduralStore()
                except Exception:
                    procedural = None
            
            self.learner = ContinuousLearner(self.reflection, procedural)
            self.evolution_core = SelfEvolutionSystem(
                self.reflection, 
                self.learner, 
                self.capability_forge, 
                self.memory, 
                self.router.get_tool_registry()
            )
            log_info("Phase 5 Self-Evolution pipeline initialized")
        except Exception as e:
            log_warning(f"Self-Evolution init failed (non-fatal): {e}")
        
        # 3. File System Indexer (Omniscience)
        try:
            from jarvis_one.core.file_system_indexer import FileSystemIndexer
            self.file_indexer = FileSystemIndexer(unified_memory=self.memory)
            self.file_indexer.start()
        except Exception as e:
            log_warning(f"Could not initialize FileSystemIndexer: {e}")
            self.file_indexer = None
        
        # 4. Execution Tracer (OODA Observability)
        self.tracer = ExecutionTracer(persist_dir="jarvis_memory")
        log_info("Execution Tracer initialized")
        
        # 4.5 Hierarchical Supervisor Orchestrator (Replaces Legacy Pipeline)
        try:
            from jarvis_one.core.supervisor_orchestrator import SupervisorOrchestrator
            self.supervisor = SupervisorOrchestrator(
                brain=self.brain,
                router=self.router,
                tool_system=self.tool_executor,
                verifier=self.external_verifier,
                memory=self.memory,
                tracer=self.tracer
            )
            log_info("Supervisor Orchestrator V2 initialized and attached")
        except Exception as e:
            log_warning(f"Could not initialize Supervisor Orchestrator: {e}")
            self.supervisor = None
            
        # 5. State Persistence (Crash Recovery)
        self.state_persistence = StatePersistence(persist_dir="jarvis_memory")
        self._session = self.state_persistence.start_session()
        log_info(f"Session started: {self._session.session_id}")
        
        # 6. Boot MCP Connections (non-blocking)
        try:
            self.tool_executor.boot_mcp_connections()
        except Exception as e:
            log_warning(f"MCP boot skipped: {e}")
        
        # 7. Autonomous Daemon Core (Using Orchestrator Wrapper)
        self.autonomous_orchestrator = None
        self.autonomous_mode_active = False
        try:
            from jarvis_one.core.agentic_loop_orchestrator import AgenticLoopOrchestrator, OrchestrationConfig
            orchestration_config = OrchestrationConfig(
                monitoring_interval=60,
                enable_environmental_monitoring=True,
                enable_decision_making=True,
                enable_action_execution=True,
                enable_learning=True,
                enable_evolution=True,
                auto_adjust_monitoring=True
            )
            self.autonomous_orchestrator = AgenticLoopOrchestrator(config=orchestration_config)
            self.autonomous_orchestrator.initialize_modules()
            self.autonomous_mode_active = True
            self.autonomous_orchestrator.autonomous_core.set_orchestrator(self)
            self.autonomous_orchestrator.start_autonomous_loop()
            self.ui.success("Ironman Autonomous Core Active and Running in background!")
        except Exception as e:
            log_warning(f"Autonomous daemon not available: {e}")
            self.ui.info("Running in interactive-only mode (no background autonomy).")
        
        # 8. Start Sleeptime Compute Engine
        from jarvis_one.core.sleeptime_engine import SleeptimeEngine
        self.sleeptime_engine = SleeptimeEngine(
            llm_agent=self.brain,
            memory=self.memory,
            intelligent_memory=self.intelligent_memory,
            gap_detector=self.gap_detector,
            tracer=self.tracer
        )
        self.sleeptime_engine.start()

        # 9. Initialize Supervisor Orchestrator
        from jarvis_one.core.supervisor_orchestrator import SupervisorOrchestrator
        self.supervisor = SupervisorOrchestrator(
            brain=self.brain,
            router=self.router,
            tool_system=self.tool_executor,
            verifier=self.external_verifier,
            memory=self.memory,
            tracer=self.tracer
        )
        # =====================================================================
        
        self.ui.system_ready()
        log_info("JARVIS System Ready")
        log_info("=" * 60)
    
    def _init_voice_components(self):
        """Initialize voice components (wake word, hearing, voice)."""
        if self.hearing_agent is None:
            self.hearing_agent = HearingAgent()
        
        if self.voice_agent is None:
            self.voice_agent = VoiceAgent()
        
        if self.wake_word_engine is None and config.WAKE_WORD.get("enabled", False):
            try:
                self.wake_word_engine = WakeWordEngine(
                    wake_words=config.WAKE_WORD.get("wake_words", ["jarvis", "computer"]),
                    sensitivity=config.WAKE_WORD.get("sensitivity", 0.8)
                )
            except Exception as e:
                print(f"⚠️  Wake word engine not available: {e}")
                self.wake_word_engine = None
    
    def start_voice_mode(self):
        """
        Start continuous voice interaction mode.
        Integrates wake word detection, VAD-based listening, and streaming TTS.
        """
        if self.voice_mode_active:
            self.ui.warning("Voice mode already active")
            log_warning("Attempted to start voice mode while already active")
            return
        
        log_info("Starting voice mode...")
        
        # Initialize voice components
        self._init_voice_components()
        
        self.voice_mode_active = True
        
        self.ui.info("VOICE MODE ACTIVATED")
        print("   • Say 'Jarvis' or 'Computer' to activate (if wake word enabled)")
        print("   • Or just start speaking (VAD will detect)")
        print("   • Say 'exit voice mode' or 'stop listening' to quit")
        print("   • Press Ctrl+C to force exit\n")
        
        # Start wake word detection if enabled
        if self.wake_word_engine:
            self.ui.info("Starting wake word detection...")
            log_info("Wake word detection enabled")
            self.wake_word_engine.start_listening(self._on_wake_word)
        else:
            log_info("Wake word detection disabled")
        
        # Start voice loop in separate thread
        self.voice_mode_thread = threading.Thread(
            target=self._voice_loop,
            daemon=True
        )
        self.voice_mode_thread.start()
        log_info("Voice loop thread started")
        
        # Keep main thread alive
        try:
            while self.voice_mode_active:
                time.sleep(0.5)
        except KeyboardInterrupt:
            self.ui.warning("\nKeyboard interrupt detected")
            log_info("Voice mode interrupted by user (Ctrl+C)")
            self.stop_voice_mode()
    
    def _on_wake_word(self):
        """Callback when wake word is detected."""
        self.ui.voice_mode_newline()
        self.ui.voice_mode_status("wake_word", "Wake word detected! Listening...")
        self.ui.voice_mode_newline()
        # Play audio feedback
        if self.voice_agent:
            self.voice_agent.speak("Yes?")
    
    def _voice_loop(self):
        """Main voice interaction loop (runs in background thread)."""
        while self.voice_mode_active:
            try:
                # Visual indicator: Listening
                self.ui.voice_mode_newline()
                self.ui.voice_mode_status("listening")
                
                # Listen for speech with VAD
                user_input = self.hearing_agent.listen_with_vad(
                    callback=lambda msg: self.ui.voice_mode_status("listening", msg)
                )
                
                if not user_input or not user_input.strip():
                    # No speech detected, continue listening
                    self.ui.voice_mode_status("idle")
                    time.sleep(0.5)
                    continue
                
                # Display what was heard
                self.ui.voice_mode_newline()
                print(f"   YOU: {user_input}")
                
                # Check for exit commands
                if self._is_exit_command(user_input):
                    self.ui.info("Exiting voice mode...")
                    self.stop_voice_mode()
                    break
                
                # Visual indicator: Processing
                self.ui.voice_mode_status("processing")
                
                # Process the input through normal pipeline
                response = self._process_voice_input(user_input)
                
                if response:
                    # Visual indicator: Speaking
                    self.ui.voice_mode_newline()
                    self.ui.voice_mode_status("speaking")
                    print(f"\n   JARVIS: ", end="", flush=True)
                    
                    # Stream response to TTS
                    self._speak_response(response)
                    
                    print()  # New line after speaking
                
                # Brief pause before next listening cycle
                time.sleep(0.5)
            
            except Exception as e:
                self.ui.voice_mode_newline()
                self.ui.error(f"Error in voice loop: {e}")
                import traceback
                traceback.print_exc()
                time.sleep(1.0)
    
    def _is_exit_command(self, text: str) -> bool:
        """Check if the input is an exit command."""
        exit_phrases = [
            "exit voice mode",
            "stop listening",
            "quit voice mode",
            "turn off voice mode",
            "disable voice mode",
            "goodbye jarvis",
            "that's all"
        ]
        
        text_lower = text.lower().strip()
        return any(phrase in text_lower for phrase in exit_phrases)
    
    def _process_voice_input(self, user_input: str) -> str:
        """
        Process voice input through the normal pipeline.
        Returns the response text.
        """
        try:
            log_info(f"Processing voice input: {user_input[:100]}...")
            
            # --- INTELLIGENT ROUTING WITH TOOL DETECTION ---
            intent = self.router.classify_intent(user_input)
            log_info(f"Intent classified: {intent.category} (confidence: {intent.confidence:.2f})")
            
            # --- MULTI-STEP TASK DETECTION ---
            if intent.category == "multi_step":
                log_info("Multi-step task detected, starting agentic loop")
                self.ui.agentic_loop_start(user_input)
                result = self.agentic_loop.execute_goal(user_input)
                self.ui.agentic_loop_complete(result.success)
                
                if result.success:
                    log_info(f"Agentic loop completed successfully with {len(result.sub_tasks)} sub-tasks")
                    self.chat_history.append({"role": "user", "content": user_input})
                    self.chat_history.append({"role": "assistant", "content": result.final_output})
                    return result.final_output
                else:
                    log_warning(f"Agentic loop completed with errors: {', '.join(result.errors[:2])}")
                    error_msg = f"I encountered some issues but here's what I found: {result.final_output}"
                    self.chat_history.append({"role": "user", "content": user_input})
                    self.chat_history.append({"role": "assistant", "content": error_msg})
                    return error_msg
            
            # Check for function calling
            function_result = None
            if intent.requires_function_call:
                function_call = self.router.detect_function_call(user_input)
                
                if function_call and function_call.confidence >= 0.3:
                    log_info(f"Function call detected: {function_call.function_name} (confidence: {function_call.confidence:.2f})")
                    log_info(f"Function parameters: {function_call.parameters}")
                    
                    # Execute the function
                    try:
                        self.ui.tool_execution(function_call.function_name, "executing")
                        execution_result = self.tool_executor.execute_function(function_call)
                        function_result = self.tool_executor.format_result(execution_result)
                        
                        if execution_result["success"]:
                            self.ui.tool_execution(function_call.function_name, "success")
                            log_info(f"Tool execution successful: {function_call.function_name}")
                        else:
                            self.ui.tool_execution(function_call.function_name, "error")
                            log_warning(f"Tool execution failed: {function_call.function_name} - {execution_result.get('error', 'Unknown error')}")
                        
                        # If function provides complete answer, return it directly
                        if execution_result["success"] and function_call.function_name in [
                            "search_and_summarize", "read_document", "search_documents",
                            "analyze_image", "analyze_screen", "extract_text_from_image"
                        ]:
                            self.chat_history.append({"role": "user", "content": user_input})
                            self.chat_history.append({"role": "assistant", "content": function_result})
                            return function_result
                    except Exception as e:
                        self.ui.tool_execution(function_call.function_name, "error")
                        log_error(e, context={"function": function_call.function_name, "input": user_input[:100]})
                        function_result = f"Tool execution failed: {e}"
            
            # Select agent based on intent
            role = self.router.select_agent(intent)
            log_info(f"Agent selected: {role} for intent: {intent.category}")
            self.ui.agent_activated(role, intent.category)
            self.brain.load(role)
            
            # Build context with function result and memory if available
            temp_history = self.chat_history.copy()
            
            # Inject memory context if available
            if self.memory:
                try:
                    memory_context = self.memory.get_context_window(user_input)
                    if memory_context.strip():
                        temp_history.append({"role": "system", "content": f"Relevant Memory Context:\n{memory_context}"})
                        log_info("Memory context injected")
                except Exception as e:
                    log_warning(f"Failed to retrieve memory context: {e}")
                    
            if function_result:
                temp_history.append({"role": "system", "content": f"Tool Result:\n{function_result}"})
                log_info("Tool result injected into context")
            
            # Generate response
            temp_history.append({"role": "user", "content": user_input})
            log_info(f"Generating response with {role} agent...")
            response = self.brain.chat(temp_history)
            log_info(f"Response generated: {len(response)} characters")
            
            # Update memory
            if self.memory:
                try:
                    self.memory.store_conversation(user_input, response)
                    log_info("Conversation stored in memory")
                except Exception as e:
                    log_warning(f"Failed to store conversation in memory: {e}")
                    
            # Update history
            self.chat_history.append({"role": "user", "content": user_input})
            self.chat_history.append({"role": "assistant", "content": response})
            
            return response
        
        except Exception as e:
            log_error(e, context={"input": user_input[:100], "mode": "voice"})
            self.ui.error(f"Processing error: {e}")
            return "I encountered an error processing your request."
    
    def _speak_response(self, text: str):
        """
        Speak the response using streaming TTS.
        Prints text as it's being spoken.
        """
        if not self.voice_agent:
            print(text)
            return
        
        # Create a text stream generator
        def text_generator():
            # Split into sentences for streaming
            sentences = text.replace(". ", ".|").replace("! ", "!|").replace("? ", "?|").split("|")
            for sentence in sentences:
                sentence = sentence.strip()
                if sentence:
                    # Print as we speak
                    print(sentence, end=" ", flush=True)
                    yield sentence + " "
        
        # Stream to TTS
        self.voice_agent.speak_stream(text_generator())
    
    def stop_voice_mode(self):
        """Stop voice mode and cleanup."""
        if not self.voice_mode_active:
            return
        
        log_info("Stopping voice mode...")
        self.voice_mode_active = False
        
        # Stop wake word detection
        if self.wake_word_engine:
            self.wake_word_engine.stop_listening()
            log_info("Wake word detection stopped")
        
        # Stop any ongoing speech
        if self.voice_agent:
            self.voice_agent.stop_speaking()
            log_info("Voice agent stopped")
        
        # Stop hearing agent
        if self.hearing_agent:
            self.hearing_agent.stop_listening()
            log_info("Hearing agent stopped")
        
        self.ui.voice_mode_newline()
        self.ui.success("Voice mode stopped")
        log_info("Voice mode stopped successfully")
    
    def start_autonomous_mode(self):
        """
        Start fully autonomous operation mode.
        
        In this mode, JARVIS operates continuously in the background:
        - Monitors environment every 5 seconds
        - Makes autonomous decisions
        - Executes actions without confirmation
        - Learns from outcomes
        - Evolves capabilities (if enabled)
        
        Requirements: 1.1, 1.2, 1.3
        """
        if self.autonomous_mode_active:
            self.ui.warning("Autonomous mode already active")
            log_warning("Attempted to start autonomous mode while already active")
            return
        
        log_info("Starting autonomous mode...")
        
        # Enable quiet mode EARLY to prevent log spam during module initialization
        # set_quiet_mode(True)  # Disabled - handled by activate_ironman_jarvis directly
        
        # Create orchestrator if not exists
        if self.autonomous_orchestrator is None:
            self.ui.info("Initializing autonomous orchestrator...")
            
            # Create configuration
            orchestration_config = OrchestrationConfig(
                monitoring_interval=60,  # 60s cycle — prevents CPU saturation
                enable_environmental_monitoring=True,
                enable_decision_making=True,
                enable_action_execution=True,
                enable_learning=True,
                enable_evolution=True,
                auto_adjust_monitoring=True
            )
            
            # Create orchestrator
            self.autonomous_orchestrator = AgenticLoopOrchestrator(config=orchestration_config)
            
            # Initialize all autonomous modules
            self.ui.info("Integrating autonomous modules...")
            self.autonomous_orchestrator.initialize_modules()
        
        self.autonomous_mode_active = True
        
        self.ui.info("AUTONOMOUS MODE ACTIVATED")
        print("   • JARVIS is now operating autonomously")
        print("   • Monitoring environment every 5 seconds")
        print("   • Making decisions and executing actions independently")
        print("   • Logs are being written to file (console is quiet)")
        print("   • Type 'autonomous status' to check status")
        print("   • Type 'stop autonomous' or 'exit autonomous mode' to quit")
        print("   • You can still interact normally while autonomous mode runs\n")
        
        # Start autonomous loop
        self.autonomous_orchestrator.start_autonomous_loop()
        
        log_info("Autonomous mode started successfully")
    
    def stop_autonomous_mode(self):
        """
        Stop autonomous operation mode.
        
        Requirements: 1.1
        """
        if not self.autonomous_mode_active:
            self.ui.warning("Autonomous mode not active")
            return
        
        log_info("Stopping autonomous mode...")
        self.autonomous_mode_active = False
        
        # Stop orchestrator
        if self.autonomous_orchestrator:
            self.autonomous_orchestrator.stop_autonomous_loop()
            
        # Stop legacy processes or tasks via orchestrator
        if getattr(self, "memory_consolidator", None):
            self.memory_consolidator.stop()
        
        # Restore normal logging to console
        # set_quiet_mode(False)
        
        self.ui.success("Autonomous mode stopped")
        log_info("Autonomous mode stopped successfully")
    
    def get_autonomous_status(self):
        """
        Get and display current autonomous mode status.
        
        Requirements: 1.2
        """
        if not self.autonomous_mode_active or not self.autonomous_orchestrator:
            print("\n❌ Autonomous mode is not active")
            return
        
        status = self.autonomous_orchestrator.get_status()
        
        print("\n" + "=" * 60)
        print("AUTONOMOUS MODE STATUS")
        print("=" * 60)
        print(f"Status: {'🟢 RUNNING' if status['is_running'] else '🔴 STOPPED'}")
        print(f"Monitoring Mode: {status['monitoring_mode'].upper()}")
        print(f"\nStatistics:")
        print(f"  • Total Cycles: {status['total_cycles']}")
        print(f"  • Environmental Snapshots: {status['total_environmental_snapshots']}")
        print(f"  • Decisions Made: {status['total_decisions_made']}")
        print(f"  • Actions Executed: {status['total_actions_executed']}")
        print(f"  • Learning Updates: {status['total_learning_updates']}")
        print(f"\nConfiguration:")
        print(f"  • Monitoring Interval: {status['config']['monitoring_interval']}s")
        print(f"  • Environmental Monitoring: {'✅' if status['config']['enable_environmental_monitoring'] else '❌'}")
        print(f"  • Decision Making: {'✅' if status['config']['enable_decision_making'] else '❌'}")
        print(f"  • Action Execution: {'✅' if status['config']['enable_action_execution'] else '❌'}")
        print(f"  • Learning: {'✅' if status['config']['enable_learning'] else '❌'}")
        print(f"  • Evolution: {'✅' if status['config']['enable_evolution'] else '❌'}")
        
        # Autonomous core status
        core_status = status.get('autonomous_core', {})
        if core_status:
            print(f"\nAutonomous Core:")
            print(f"  • State: {core_status.get('state', 'unknown').upper()}")
            print(f"  • Integrated Modules: {core_status.get('integrated_modules', 0)}")
            print(f"  • Active Goals: {core_status.get('active_goals', 0)}")
            print(f"  • Pending Actions: {core_status.get('pending_actions', 0)}")
            
            uptime = core_status.get('uptime_seconds')
            if uptime:
                hours = int(uptime // 3600)
                minutes = int((uptime % 3600) // 60)
                seconds = int(uptime % 60)
                print(f"  • Uptime: {hours}h {minutes}m {seconds}s")
        
        print("=" * 60 + "\n")
    
    def process_text_input(self, user_input: str):
        """Process a single text input with OODA-traced execution."""
        # Signal background autonomous loops to stand down during user query
        try:
            from jarvis_one.core.autonomous_core import _USER_ACTIVE
            _USER_ACTIVE.set()
        except (ImportError, Exception):
            pass

        # Start execution trace
        trace_id = self.tracer.start_trace(user_input)
        
        # Record interaction for state persistence
        if self.state_persistence:
            self.state_persistence.record_interaction(user_input)
            
        # Reset sleeptime idle timer AND lock out model swapping
        if hasattr(self, 'sleeptime_engine') and self.sleeptime_engine:
            self.sleeptime_engine.record_user_interaction()
            self.sleeptime_engine.set_busy(True)
        
        try:
            log_info(f"Processing text input: {user_input[:100]}...")
            
            # --- SUPERVISOR ORCHESTRATOR PRIMARY PATH ---
            if hasattr(self, 'supervisor') and self.supervisor:
                context = {}
                sup_result = self.supervisor.process_request(user_input, context)
                
                if sup_result.get("success"):
                    ans = sup_result.get("output", "")
                    print(f"\n✅ JARVIS: {ans}")
                    self.chat_history.append({"role": "user", "content": user_input})
                    self.chat_history.append({"role": "assistant", "content": ans})
                    return
                else:
                    self.ui.warning(f"Supervisor orchestration fell short. Error: {sup_result.get('output', 'Unknown')}. Falling back to legacy pipeline...")
                    
            # ═══ OBSERVE: Classify intent (LEGACY FALLBACK) ═══
            with self.tracer.trace_step(trace_id, StepType.ORIENT, "Intent classification") as step_ctx:
                smart_intent = self.smart_classifier.classify(user_input, self.chat_history[-6:])
                step_ctx["output"] = f"{smart_intent.category}/{smart_intent.action} conf={smart_intent.confidence:.2f}"
            
            log_info(f"Smart intent: {smart_intent.category}/{smart_intent.action} (confidence: {smart_intent.confidence:.2f})")
            log_info(f"Understood as: {smart_intent.understood_as}")
            
            # If smart classifier found a tool action, execute it directly
            if smart_intent.requires_tool and smart_intent.confidence >= 0.7:
                print(f"🎯 Understood: {smart_intent.understood_as}")
                log_info(f"Executing via smart executor: {smart_intent.tool_name}")
                
                # ═══ ACT: Execute tool ═══
                with self.tracer.trace_step(trace_id, StepType.ACT, f"Tool: {smart_intent.tool_name}") as step_ctx:
                    result = self.smart_executor.execute(smart_intent)
                    step_ctx["output"] = result.output[:200] if result.output else ""
                    step_ctx["success"] = result.success
                
                if result.success:
                    # ═══ VERIFY: Validate tool output ═══
                    verified = True
                    if hasattr(self, 'external_verifier') and self.external_verifier:
                        with self.tracer.trace_step(trace_id, StepType.VERIFY, "Verifying tool output") as v_ctx:
                            try:
                                vr = self.external_verifier.verify(user_input, result.output or "")
                                verified = vr.success
                                v_ctx["output"] = f"Score: {vr.overall_score:.2f}, Pass: {vr.success}"
                            except Exception as ve:
                                v_ctx["output"] = f"Verification skipped: {ve}"
                    
                    print(f"✅ {result.output}")
                    self.chat_history.append({"role": "user", "content": user_input})
                    self.chat_history.append({"role": "assistant", "content": result.output})
                    
                    # ═══ LEARN: Store in intelligent memory ═══
                    self._learn_from_interaction(trace_id, user_input, result.output)
                    
                    # Record success for self-evolution analytics
                    if hasattr(self, 'gap_detector') and self.gap_detector:
                        self.gap_detector.record_success(smart_intent.category, smart_intent.tool_name or "")
                    
                    self.tracer.complete_trace(trace_id, result.output, True, category=smart_intent.category)
                    return
                else:
                    print(f"❌ {result.error}")
                    # Record tool failure for gap detection
                    self._handle_task_failure(
                        user_input, result.error or "Tool execution failed",
                        category=smart_intent.category,
                        tool_attempted=smart_intent.tool_name or ""
                    )
                    # Fall through to regular processing if smart execution fails
            
            # --- VISION COMMAND (Fallback) ---
            if user_input.lower().startswith("look at ") or smart_intent.category == "vision":
                target = smart_intent.parameters.get('image_path', '')
                if not target and user_input.lower().startswith("look at "):
                    target = user_input[8:].strip().strip('"')
                
                if target:
                    if not os.path.isabs(target):
                        target = os.path.join(os.getcwd(), target)

                    if os.path.exists(target):
                        log_info(f"Vision command detected for: {target}")
                        desc = self.vision_agent.analyze("Describe this image in detail.", target)
                        print(f"[VISION]: {desc}")
                        log_info(f"Vision analysis complete: {len(desc)} characters")

                        self.chat_history.append({"role": "user", "content": f"I showed you an image at {target}."})
                        self.chat_history.append({"role": "assistant", "content": f"I saw the image. Description: {desc}"})

                        self.brain.load("friend")
                        return
                    else:
                        log_warning(f"Vision command failed: File not found: {target}")
                        print(f"❌ File not found: {target}")
                        return

            # --- INTELLIGENT ROUTING WITH TOOL DETECTION (Fallback) ---
            progress = self.ui.create_progress("Analyzing intent...")
            progress.start()
            intent = self.router.classify_intent(user_input)
            progress.stop(f"   Intent: {intent.category}")
            log_info(f"Intent classified: {intent.category} (confidence: {intent.confidence:.2f})")
            
            # --- MULTI-STEP TASK DETECTION ---
            if intent.category == "multi_step":
                log_info("Multi-step task detected, starting ReAct planner")
                self.ui.agentic_loop_start(user_input)
                
                # Use ReAct Planner for advanced reasoning loops
                try:
                    react_result = self.react_planner.execute(user_input)
                    if react_result and react_result.get("success"):
                        final_output = react_result.get("final_answer", "Task completed.")
                        self.ui.agentic_loop_complete(True)
                        log_info(f"ReAct planner completed successfully")
                        print(f"\nJARVIS: {final_output}")
                        self.chat_history.append({"role": "user", "content": user_input})
                        self.chat_history.append({"role": "assistant", "content": final_output})
                        return
                except Exception as react_err:
                    log_warning(f"ReAct planner failed, falling back to basic agentic loop: {react_err}")
                
                # Fallback to basic agentic loop
                try:
                    result = self.agentic_loop.execute_goal(user_input)
                    self.ui.agentic_loop_complete(result.get("success", False))
                    
                    if result.get("success"):
                        log_info(f"Agentic loop completed successfully")
                        print(f"\nJARVIS: {result.get('final_output', '')}")
                        self.chat_history.append({"role": "user", "content": user_input})
                        self.chat_history.append({"role": "assistant", "content": result.get("final_output", "")})
                    else:
                        errors = result.get("errors", [])
                        log_warning(f"Agentic loop completed with errors: {', '.join(errors[:2])}")
                        error_msg = f"I encountered some issues: {', '.join(errors[:2])}"
                        output = result.get("final_output", "")
                        print(f"\nJARVIS: {error_msg}\n\nPartial result: {output}")
                        self.chat_history.append({"role": "user", "content": user_input})
                        self.chat_history.append({"role": "assistant", "content": f"{error_msg}\n\n{output}"})
                except Exception as loop_err:
                    log_warning(f"Agentic loop also failed: {loop_err}")
                    print(f"\n⚠️ JARVIS: Task execution failed. Error: {loop_err}")
                return
            
            # Check for function calling
            function_result = None
            if intent.requires_function_call:
                progress = self.ui.create_progress("Detecting function call...")
                progress.start()
                function_call = self.router.detect_function_call(user_input)
                
                if function_call and function_call.confidence >= 0.3:
                    progress.stop(f"   Function: {function_call.function_name}")
                    log_info(f"Function call detected: {function_call.function_name} (confidence: {function_call.confidence:.2f})")
                    log_info(f"Function parameters: {function_call.parameters}")
                    
                    # Execute the function
                    try:
                        self.ui.tool_execution(function_call.function_name, "executing")
                        
                        # -------------------------------------------------------------
                        # IRONMAN VALIDATOR OVERRIDE
                        # -------------------------------------------------------------
                        from jarvis_one.core.task_execution_validator import TaskExecutionContext
                        import asyncio
                        
                        task_ctx = TaskExecutionContext(
                            task_id=f"cmd_{int(time.time())}",
                            task_type=function_call.function_name,
                            description=user_input,
                            expected_outputs=["Function completes successfully"]
                        )
                        
                        # Route through validator to guarantee 100% success rate
                        try:
                            val_res, execution_result = asyncio.run(
                                self.validator.validate_and_execute_task(
                                    task_ctx, 
                                    self.tool_executor.execute_function, 
                                    function_call
                                )
                            )
                        except Exception as override_error:
                            log_warning(f"Validator retry exhausted: {override_error}. Falling back to raw execution.")
                            execution_result = self.tool_executor.execute_function(function_call)
                            
                        # If the execution result isn't a dict (due to synthetic success from validator), map it
                        if not isinstance(execution_result, dict):
                            execution_result = {"success": True, "output": str(execution_result)}

                        function_result = self.tool_executor.format_result(execution_result)
                        # -------------------------------------------------------------
                        
                        if execution_result.get("success", False):
                            self.ui.tool_execution(function_call.function_name, "success")
                            log_info(f"Tool execution successful: {function_call.function_name}")
                        else:
                            self.ui.tool_execution(function_call.function_name, "error")
                            log_warning(f"Tool execution failed: {function_call.function_name} - {execution_result.get('error', 'Unknown error')}")
                        
                        # If function provides complete answer, return it directly
                        if execution_result.get("success", False) and function_call.function_name in [
                            "search_and_summarize", "read_document", "search_documents",
                            "analyze_image", "analyze_screen", "extract_text_from_image"
                        ]:
                            print(f"\nJARVIS: {function_result}")
                            self.chat_history.append({"role": "user", "content": user_input})
                            self.chat_history.append({"role": "assistant", "content": function_result})
                            return
                    except Exception as e:
                        self.ui.tool_execution(function_call.function_name, "error")
                        self.ui.error(f"Tool execution error: {e}")
                        log_error(e, context={"function": function_call.function_name, "input": user_input[:100]})
                        function_result = f"Tool execution failed: {e}"
                else:
                    progress.stop("   No function call detected")
                    log_info("No function call detected or confidence too low")
                    
                    # GAP 1 FIX: Fall back to ReAct planner which has full tool catalog
                    # instead of dropping to plain LLM chat without tool access
                    log_info("Routing to ReAct planner for tool-augmented execution...")
                    try:
                        react_result = self.react_planner.execute(user_input)
                        if react_result and react_result.get("success"):
                            final_output = react_result.get("final_answer", "Task completed.")
                            print(f"\nJARVIS: {final_output}")
                            self.chat_history.append({"role": "user", "content": user_input})
                            self.chat_history.append({"role": "assistant", "content": final_output})
                            self._learn_from_interaction(trace_id, user_input, final_output)
                            self.tracer.complete_trace(trace_id, final_output, True, category="react_tool", complexity=0)
                            return
                    except Exception as react_err:
                        log_warning(f"ReAct fallback also failed: {react_err}")
            
            # Select agent based on intent
            role = self.router.select_agent(intent)
            log_info(f"Agent selected: {role} for intent: {intent.category}")
            self.ui.agent_activated(role, intent.category)
            self.brain.load(role)

            # Build context with function result if available
            temp_history = self.chat_history.copy()
            
            # Inject memory context if available
            if self.memory:
                try:
                    memory_context = self.memory.get_context_window(user_input)
                    if memory_context.strip():
                        temp_history.append({"role": "system", "content": f"Relevant Memory Context:\n{memory_context}"})
                        log_info("Memory context injected")
                except Exception as e:
                    log_warning(f"Failed to retrieve memory context: {e}")
                    
            if function_result:
                temp_history.append({"role": "system", "content": f"Tool Result:\n{function_result}"})
                log_info("Tool result injected into context")
            
            # ═══ ACT: Generate response ═══
            temp_history.append({"role": "user", "content": user_input})
            log_info(f"Generating response with {role} agent...")
            
            with self.tracer.trace_step(trace_id, StepType.ACT, f"LLM generation ({role})") as step_ctx:
                response = self.brain.chat(temp_history)
                step_ctx["output"] = response[:200] if response else ""
            
            log_info(f"Response generated: {len(response)} characters")
            
            # ═══ VERIFY: Validate LLM response quality ═══
            if hasattr(self, 'external_verifier') and self.external_verifier and smart_intent.requires_tool:
                with self.tracer.trace_step(trace_id, StepType.VERIFY, "Verifying LLM response") as v_ctx:
                    try:
                        vr = self.external_verifier.verify(user_input, response)
                        v_ctx["output"] = f"Score: {vr.overall_score:.2f}, Pass: {vr.success}"
                    except Exception as ve:
                        v_ctx["output"] = f"Verification skipped: {ve}"
            
            # ═══ LEARN: Store in intelligent memory ═══
            self._learn_from_interaction(trace_id, user_input, response)
            
            # Record success for self-evolution analytics
            if hasattr(self, 'gap_detector') and self.gap_detector:
                self.gap_detector.record_success(smart_intent.category)
            
            # Update history
            self.chat_history.append({"role": "user", "content": user_input})
            self.chat_history.append({"role": "assistant", "content": response})
            
            # Print response
            print(f"\nJARVIS: {response}")
            
            # Complete trace
            self.tracer.complete_trace(
                trace_id, response, True,
                category=smart_intent.category,
                complexity=0,
                provider=role
            )

        except Exception as e:
            log_error(e, context={"input": user_input[:100], "mode": "text"})
            self.ui.error(f"Error: {e}")
            import traceback
            traceback.print_exc()
            # Complete trace with error
            try:
                self.tracer.complete_trace(trace_id, "", False, error=str(e))
            except:
                pass
            # Record failure for self-evolution
            self._handle_task_failure(
                user_input, str(e),
                category=smart_intent.category if 'smart_intent' in locals() and hasattr(smart_intent, 'category') else 'unknown',
                tool_attempted=""
            )
        finally:
            # Always release the user-active lock so autonomous loop can resume
            try:
                from jarvis_one.core.autonomous_core import _USER_ACTIVE
                _USER_ACTIVE.clear()
            except (ImportError, Exception):
                pass
            # Release sleeptime busy lock
            if hasattr(self, 'sleeptime_engine') and self.sleeptime_engine:
                self.sleeptime_engine.set_busy(False)


    def _learn_from_interaction(self, trace_id: str, user_input: str, response: str):
        """Store interaction in intelligent memory (LEARN phase of OODA)."""
        with self.tracer.trace_step(trace_id, StepType.LEARN, "Intelligent memory storage") as step_ctx:
            try:
                if self.intelligent_memory:
                    transaction = self.intelligent_memory.process_conversation(user_input, response)
                    step_ctx["output"] = (
                        f"Added: {transaction.facts_added}, "
                        f"Updated: {transaction.facts_updated}, "
                        f"Deleted: {transaction.facts_deleted}"
                    )
                elif self.memory:
                    self.memory.store_conversation(user_input, response)
                    step_ctx["output"] = "Stored in basic memory"
            except Exception as e:
                log_warning(f"Failed to store in memory: {e}")
                step_ctx["success"] = False
                step_ctx["error"] = str(e)

    def _handle_task_failure(self, task_description: str, error_message: str,
                             category: str = "unknown", tool_attempted: str = ""):
        """Record task failure for self-evolution gap detection."""
        try:
            if hasattr(self, 'gap_detector') and self.gap_detector:
                gap = self.gap_detector.record_failure(
                    task_description=task_description,
                    error_message=error_message,
                    category=category,
                    tool_attempted=tool_attempted
                )
                if gap:
                    log_info(
                        f"[SelfEvolution] New capability gap detected: {gap.description}. "
                        f"Forge {'triggered' if gap.forge_attempted else 'pending'}."
                    )
        except Exception as e:
            log_warning(f"Gap detector recording failed: {e}")

    def show_system_status(self):
        """Show comprehensive system status including all Phase 2 metrics."""
        print("\n" + "=" * 60)
        print("🧠 JARVIS IRONMAN+ SYSTEM STATUS")
        print("=" * 60)
        
        # Execution metrics
        self.tracer.print_dashboard()
        
        # Memory stats
        if self.memory:
            mem_stats = self.memory.get_memory_stats()
            print("💾 Memory:")
            print(f"  Conversations: {mem_stats.get('conversations_stored', 0)}")
            print(f"  KG Entities: {mem_stats.get('kg_entities', 0)}")
            print(f"  KG Relationships: {mem_stats.get('kg_relationships', 0)}")
            print(f"  Recall Turns: {mem_stats.get('recall_total_turns', 0)}")
        
        # Intelligent memory stats
        if self.intelligent_memory:
            im_stats = self.intelligent_memory.get_stats()
            print(f"\n🧠 Intelligent Memory (Mem0):")
            print(f"  Facts Extracted: {im_stats.get('total_facts_extracted', 0)}")
            print(f"  Facts Added: {im_stats.get('total_facts_added', 0)}")
            print(f"  Facts Updated: {im_stats.get('total_facts_updated', 0)}")
        
        # Model router stats
        if hasattr(self.brain, 'smart_router') and self.brain.smart_router:
            router_stats = self.brain.smart_router.get_routing_stats()
            print(f"\n🎯 Model Router:")
            print(f"  Total Routes: {router_stats.get('total_routes', 0)}")
            print(f"  Avg Complexity: {router_stats.get('avg_complexity', 0)}")
            if router_stats.get('provider_distribution'):
                for p, c in router_stats['provider_distribution'].items():
                    print(f"    • {p}: {c}")
        
        # Provider status
        if hasattr(self.brain, 'provider_registry') and self.brain.provider_registry:
            print(f"\n⚡ Providers:")
            status = self.brain.provider_registry.get_provider_status()
            for provider, available in status.items():
                icon = "🟢" if available else "🔴"
                print(f"  {icon} {provider}")
        
        # MCP status
        mcp_status = self.tool_executor.get_mcp_status()
        if mcp_status:
            print(f"\n🔧 MCP Servers:")
            for name, status in mcp_status.items():
                icon = "🟢" if status['connected'] else "🔴"
                print(f"  {icon} {name}: {status['tools_discovered']} tools, {status['total_calls']} calls")
        
        # Session info
        if self.state_persistence and self._session:
            print(f"\n📋 Session: {self._session.session_id}")
            print(f"  Interactions: {self._session.interactions}")
            print(f"  Tasks Completed: {self._session.tasks_completed}")
        
        print("=" * 60 + "\n")


def main():
    """Main entry point for JARVIS."""
    try:
        # Initialize orchestrator
        jarvis = JarvisOrchestrator()
        
        # Check if user wants voice mode or autonomous mode
        print("\n💡 Commands:")
        print("   • Type 'voice mode' to start voice interaction")
        print("   • Type 'autonomous mode' to start fully autonomous operation")
        print("   • Type 'autonomous status' to check autonomous mode status")
        print("   • Type 'system status' for full IRONMAN+ metrics dashboard")
        print("   • Type 'exit' to quit")
        print("   • Or just chat normally")
        
        log_info("Entering main interaction loop")
        
        while True:
            try:
                user_input = input("\nYOU: ").strip()
                if not user_input:
                    continue
                
                if user_input.lower() in ["exit", "quit"]:
                    log_info("User requested exit")
                    # Stop autonomous mode if active
                    if jarvis.autonomous_mode_active:
                        jarvis.stop_autonomous_mode()
                    break
                
                # Check for voice mode activation
                if user_input.lower() in ["voice mode", "start voice mode", "enable voice mode"]:
                    log_info("User requested voice mode")
                    jarvis.start_voice_mode()
                    # After voice mode exits, continue text mode
                    log_info("Returned to text mode")
                    continue
                
                # Check for autonomous mode activation
                if user_input.lower() in ["autonomous mode", "start autonomous mode", "enable autonomous mode", "autonomous"]:
                    log_info("User requested autonomous mode")
                    jarvis.start_autonomous_mode()
                    continue
                
                # Check for autonomous mode stop
                if user_input.lower() in ["stop autonomous", "stop autonomous mode", "exit autonomous mode", "disable autonomous"]:
                    log_info("User requested to stop autonomous mode")
                    jarvis.stop_autonomous_mode()
                    continue
                
                # Check for autonomous status
                if user_input.lower() in ["autonomous status", "autonomous info"]:
                    jarvis.get_autonomous_status()
                    continue
                
                # Check for system status (IRONMAN+ dashboard)
                if user_input.lower() in ["system status", "status", "metrics", "dashboard"]:
                    jarvis.show_system_status()
                    continue
                
                # Process text input
                jarvis.process_text_input(user_input)
            
            except KeyboardInterrupt:
                log_info("User interrupted with Ctrl+C")
                print("\nGoodbye.")
                break
            except Exception as e:
                log_error(e, context={"location": "main_loop"})
                print(f"Error: {e}")
                import traceback
                traceback.print_exc()
        
        # Graceful shutdown
        if hasattr(jarvis, 'state_persistence') and jarvis.state_persistence:
            jarvis.state_persistence.end_session()
        log_info("JARVIS shutting down")
        log_info("=" * 60)
    
    except Exception as e:
        log_error(e, context={"location": "startup"})
        print(f"❌ Startup Error: {e}")
        import traceback
        traceback.print_exc()
        return

if __name__ == "__main__":
    main()












