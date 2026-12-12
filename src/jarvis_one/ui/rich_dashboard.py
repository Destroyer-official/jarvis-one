"""
Rich Terminal Dashboard (IRONMAN+ Phase 4)
Provides a beautiful, live-updating terminal UI for JARVIS observability.
Requires: pip install rich
"""
import time
import threading
from typing import Dict, Any

try:
    from rich.live import Live
    from rich.table import Table
    from rich.panel import Panel
    from rich.layout import Layout
    from rich.console import Console
    from rich.text import Text
    from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn
    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False
    print("⚠️ Rich library not available. Install with: pip install rich")

class JarvisDashboard:
    def __init__(self):
        self.status = "Initializing..."
        self.active_model = "None"
        self.cpu_usage = 0.0
        self.ram_usage = 0.0
        self.recent_logs = []
        self._running = False
        self._thread = None
        
        if RICH_AVAILABLE:
            self.console = Console()
            self.layout = self._make_layout()

    def _make_layout(self) -> "Layout":
        layout = Layout()
        layout.split_column(
            Layout(name="header", size=3),
            Layout(name="main", ratio=1),
            Layout(name="footer", size=3)
        )
        layout["main"].split_row(
            Layout(name="left", ratio=2),
            Layout(name="right", ratio=1)
        )
        return layout

    def update_status(self, status: str, model: str = None):
        self.status = status
        if model:
            self.active_model = model

    def log_event(self, message: str):
        self.recent_logs.append(message)
        if len(self.recent_logs) > 15:
            self.recent_logs.pop(0)

    def _generate_dashboard(self):
        if not RICH_AVAILABLE:
            return "Rich not available"
            
        # Header
        header = Panel(
            Text("JARVIS IRONMAN+ AUTONOMOUS CORE", justify="center", style="bold cyan"),
            style="blue"
        )
        self.layout["header"].update(header)
        
        # Left Panel (Logs)
        log_text = "\n".join(self.recent_logs)
        self.layout["left"].update(Panel(log_text, title="Execution Logs", border_style="green"))
        
        # Right Panel (System Stats)
        stats_table = Table.grid(padding=1)
        stats_table.add_column(style="cyan", justify="right")
        stats_table.add_column(style="magenta")
        stats_table.add_row("Status:", self.status)
        stats_table.add_row("Active Model:", self.active_model)
        stats_table.add_row("CPU Load:", f"{self.cpu_usage}%")
        stats_table.add_row("RAM Load:", f"{self.ram_usage}%")
        self.layout["right"].update(Panel(stats_table, title="System Telemetry", border_style="yellow"))
        
        # Footer
        self.layout["footer"].update(Panel(Text("AUTONOMY MODE: UNRESTRICTED", style="bold red blinking"), border_style="red"))
        
        return self.layout

    def start(self):
        if not RICH_AVAILABLE:
            return
            
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join()

    def _run_loop(self):
        try:
            import psutil
            with Live(self._generate_dashboard(), refresh_per_second=2, screen=True):
                while self._running:
                    self.cpu_usage = psutil.cpu_percent()
                    self.ram_usage = psutil.virtual_memory().percent
                    time.sleep(0.5)
        except Exception as e:
            print(f"Dashboard error: {e}")
