"""
UI Feedback Module for JARVIS
Provides enhanced console output with colors, icons, and progress indicators.
"""

import sys
import time
import threading
from typing import Optional, Callable
from dataclasses import dataclass


# ANSI Color Codes (work on Windows 10+ and Unix)
class Colors:
    """ANSI color codes for terminal output."""
    RESET = '\033[0m'
    BOLD = '\033[1m'
    DIM = '\033[2m'
    
    # Foreground colors
    BLACK = '\033[30m'
    RED = '\033[31m'
    GREEN = '\033[32m'
    YELLOW = '\033[33m'
    BLUE = '\033[34m'
    MAGENTA = '\033[35m'
    CYAN = '\033[36m'
    WHITE = '\033[37m'
    
    # Bright foreground colors
    BRIGHT_BLACK = '\033[90m'
    BRIGHT_RED = '\033[91m'
    BRIGHT_GREEN = '\033[92m'
    BRIGHT_YELLOW = '\033[93m'
    BRIGHT_BLUE = '\033[94m'
    BRIGHT_MAGENTA = '\033[95m'
    BRIGHT_CYAN = '\033[96m'
    BRIGHT_WHITE = '\033[97m'


# Icons for different operations
class Icons:
    """Unicode icons for visual feedback."""
    # Status icons
    SUCCESS = "✅"
    ERROR = "❌"
    WARNING = "⚠️"
    INFO = "ℹ️"
    
    # Agent icons
    BRAIN = "🧠"
    ROBOT = "🤖"
    SEARCH = "🔍"
    DOCUMENT = "📄"
    CODE = "💻"
    VISION = "👁️"
    VOICE = "🔊"
    HEARING = "👂"
    
    # Activity icons
    THINKING = "💭"
    PROCESSING = "⚙️"
    LOADING = "⏳"
    ROCKET = "🚀"
    COMPASS = "🧭"
    TOOLS = "🔧"
    LOOP = "🔄"
    
    # Voice mode icons
    MICROPHONE = "🎤"
    SPEAKER = "🔊"
    WAKE_WORD = "👂"
    
    # Memory icons
    MEMORY = "💾"
    GRAPH = "🕸️"
    
    # Automation icons
    SCREEN = "🖥️"
    MOUSE = "🖱️"
    KEYBOARD = "⌨️"


@dataclass
class ProgressIndicator:
    """Progress indicator for long-running operations."""
    message: str
    spinner_chars: str = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    _stop_event: Optional[threading.Event] = None
    _thread: Optional[threading.Thread] = None
    _current_idx: int = 0
    
    def start(self):
        """Start the progress indicator."""
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
    
    def stop(self, final_message: Optional[str] = None):
        """Stop the progress indicator."""
        if self._stop_event:
            self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=0.5)
        
        # Clear the line
        sys.stdout.write('\r' + ' ' * (len(self.message) + 10) + '\r')
        sys.stdout.flush()
        
        if final_message:
            print(final_message)
    
    def _spin(self):
        """Internal spinner animation."""
        while not self._stop_event.is_set():
            char = self.spinner_chars[self._current_idx % len(self.spinner_chars)]
            sys.stdout.write(f'\r{Colors.CYAN}{char}{Colors.RESET} {self.message}')
            sys.stdout.flush()
            self._current_idx += 1
            time.sleep(0.1)


class UIFeedback:
    """Enhanced UI feedback system for JARVIS."""
    
    def __init__(self, verbose: bool = True):
        """
        Initialize UI feedback system.
        
        Args:
            verbose: If True, show detailed feedback. If False, minimal output.
        """
        self.verbose = verbose
        self._enable_ansi_colors()
    
    def _enable_ansi_colors(self):
        """Enable ANSI color support on Windows."""
        if sys.platform == "win32":
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
            except Exception:
                pass  # Colors may not work, but won't crash
    
    # Agent activation notifications
    def agent_activated(self, agent_name: str, reason: Optional[str] = None):
        """Display agent activation notification."""
        icon_map = {
            "coder": Icons.CODE,
            "thinker": Icons.THINKING,
            "friend": Icons.ROBOT,
            "vision": Icons.VISION,
            "voice": Icons.VOICE,
            "hearing": Icons.HEARING,
            "router": Icons.COMPASS,
            "search": Icons.SEARCH,
            "document": Icons.DOCUMENT,
            "automation": Icons.TOOLS,
        }
        
        icon = icon_map.get(agent_name.lower(), Icons.BRAIN)
        color = Colors.BRIGHT_CYAN
        
        msg = f"{icon} {color}[{agent_name.upper()} AGENT]{Colors.RESET}"
        if reason and self.verbose:
            msg += f" {Colors.DIM}({reason}){Colors.RESET}"
        
        print(f"   {msg}")
    
    # Memory operations
    def memory_retrieval(self, count: int, query: Optional[str] = None):
        """Display memory retrieval information (log-only, not printed to console)."""
        # Emit to log only — this is routine background activity, not user-facing
        try:
            from jarvis_one.core.errors import log_info
            q = f" for: '{query}'" if query and len(query) < 50 else ""
            log_info(f"Memory retrieval: {count} memories{q}")
        except Exception:
            pass
    
    # Web search feedback
    def web_search(self, query: str, result_count: int):
        """Display web search information."""
        color = Colors.BRIGHT_GREEN if result_count > 0 else Colors.YELLOW
        print(f"   {Icons.SEARCH} {color}Searching: '{query}'{Colors.RESET}")
        
        if result_count > 0:
            print(f"   {Icons.SUCCESS} {Colors.GREEN}Found {result_count} results{Colors.RESET}")
        else:
            print(f"   {Icons.WARNING} {Colors.YELLOW}No results found{Colors.RESET}")
    
    # Voice mode status
    def voice_mode_status(self, status: str, details: Optional[str] = None):
        """Display voice mode status indicator."""
        status_map = {
            "listening": (Icons.MICROPHONE, Colors.BRIGHT_CYAN, "Listening..."),
            "processing": (Icons.PROCESSING, Colors.BRIGHT_YELLOW, "Processing..."),
            "speaking": (Icons.SPEAKER, Colors.BRIGHT_GREEN, "Speaking..."),
            "wake_word": (Icons.WAKE_WORD, Colors.BRIGHT_MAGENTA, "Wake word detected"),
            "idle": (Icons.MICROPHONE, Colors.DIM, "Idle"),
        }
        
        icon, color, default_msg = status_map.get(status, (Icons.INFO, Colors.WHITE, status))
        msg = details if details else default_msg
        
        # Use carriage return for dynamic updates
        sys.stdout.write(f'\r{icon} {color}{msg}{Colors.RESET}' + ' ' * 20)
        sys.stdout.flush()
    
    def voice_mode_newline(self):
        """Print newline after voice mode status update."""
        print()
    
    # Progress indicators
    def create_progress(self, message: str) -> ProgressIndicator:
        """
        Create a progress indicator for long-running operations.
        
        Args:
            message: Message to display during progress
            
        Returns:
            ProgressIndicator instance
        """
        return ProgressIndicator(message)
    
    def show_progress(self, message: str, callback: Callable, *args, **kwargs):
        """
        Show progress indicator while executing a callback.
        
        Args:
            message: Progress message
            callback: Function to execute
            *args, **kwargs: Arguments for callback
            
        Returns:
            Result of callback
        """
        progress = self.create_progress(message)
        progress.start()
        
        try:
            result = callback(*args, **kwargs)
            progress.stop()
            return result
        except Exception as e:
            progress.stop(f"{Icons.ERROR} {Colors.RED}Error: {e}{Colors.RESET}")
            raise
    
    # Tool execution feedback
    def tool_execution(self, tool_name: str, status: str = "executing"):
        """Display tool execution feedback."""
        if status == "executing":
            icon = Icons.PROCESSING
            color = Colors.BRIGHT_YELLOW
            msg = f"Executing {tool_name}..."
        elif status == "success":
            icon = Icons.SUCCESS
            color = Colors.GREEN
            msg = f"{tool_name} completed"
        elif status == "error":
            icon = Icons.ERROR
            color = Colors.RED
            msg = f"{tool_name} failed"
        else:
            icon = Icons.INFO
            color = Colors.WHITE
            msg = f"{tool_name}: {status}"
        
        print(f"   {icon} {color}{msg}{Colors.RESET}")
    
    # General status messages
    def success(self, message: str):
        """Display success message."""
        print(f"{Icons.SUCCESS} {Colors.GREEN}{message}{Colors.RESET}")
    
    def error(self, message: str):
        """Display error message."""
        print(f"{Icons.ERROR} {Colors.RED}{message}{Colors.RESET}")
    
    def warning(self, message: str):
        """Display warning message."""
        print(f"{Icons.WARNING} {Colors.YELLOW}{message}{Colors.RESET}")
    
    def info(self, message: str):
        """Display info message."""
        print(f"{Icons.INFO} {Colors.CYAN}{message}{Colors.RESET}")
    
    # System startup
    def startup_banner(self):
        """Display enhanced startup banner."""
        print(f"\n{Icons.ROCKET} {Colors.BOLD}{Colors.BRIGHT_CYAN}STARTING JARVIS [ENHANCED BUILD]{Colors.RESET}")
        print(f"   {Colors.DIM}• Hardware: Ryzen 3 + Vega 8 (Optimized){Colors.RESET}")
        print(f"   {Colors.DIM}• Features: Memory + Tools + Voice Loop{Colors.RESET}")
    
    def system_ready(self):
        """Display system ready message."""
        print(f"\n{Icons.SUCCESS} {Colors.BOLD}{Colors.BRIGHT_GREEN}System Online{Colors.RESET}\n")
    
    # Agentic loop feedback
    def agentic_loop_start(self, goal: str):
        """Display agentic loop start."""
        print(f"\n{Icons.LOOP} {Colors.BRIGHT_MAGENTA}Multi-step task detected{Colors.RESET}")
        if self.verbose and len(goal) < 80:
            print(f"   {Colors.DIM}Goal: {goal}{Colors.RESET}")
    
    def agentic_loop_step(self, step_num: int, total_steps: int, description: str):
        """Display agentic loop step progress."""
        if self.verbose:
            print(f"   {Colors.CYAN}[{step_num}/{total_steps}]{Colors.RESET} {description}")
    
    def agentic_loop_complete(self, success: bool):
        """Display agentic loop completion."""
        if success:
            print(f"   {Icons.SUCCESS} {Colors.GREEN}All steps completed{Colors.RESET}\n")
        else:
            print(f"   {Icons.WARNING} {Colors.YELLOW}Completed with issues{Colors.RESET}\n")


# Global instance for easy access
_ui_feedback_instance: Optional[UIFeedback] = None


def get_ui_feedback(verbose: bool = True) -> UIFeedback:
    """
    Get or create the global UI feedback instance.
    
    Args:
        verbose: Verbosity level (only used on first call)
        
    Returns:
        UIFeedback instance
    """
    global _ui_feedback_instance
    if _ui_feedback_instance is None:
        _ui_feedback_instance = UIFeedback(verbose=verbose)
    return _ui_feedback_instance


# Convenience functions
def agent_activated(agent_name: str, reason: Optional[str] = None):
    """Convenience function for agent activation notification."""
    get_ui_feedback().agent_activated(agent_name, reason)


def memory_retrieval(count: int, query: Optional[str] = None):
    """Convenience function for memory retrieval notification."""
    get_ui_feedback().memory_retrieval(count, query)


def web_search(query: str, result_count: int):
    """Convenience function for web search notification."""
    get_ui_feedback().web_search(query, result_count)


def voice_mode_status(status: str, details: Optional[str] = None):
    """Convenience function for voice mode status."""
    get_ui_feedback().voice_mode_status(status, details)


def tool_execution(tool_name: str, status: str = "executing"):
    """Convenience function for tool execution notification."""
    get_ui_feedback().tool_execution(tool_name, status)
