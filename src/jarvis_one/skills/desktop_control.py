"""
Desktop Control Module for JARVIS
Comprehensive desktop control with mouse, keyboard, application, and window management.

Requirements: 10.1, 10.2, 10.4
"""

import sys
import logging
import subprocess
from typing import Optional, Tuple, List, Any
from dataclasses import dataclass

# Mouse and keyboard control
try:
    import pyautogui
    PYAUTOGUI_AVAILABLE = True
except Exception:  # noqa: BLE001 - headless Linux has no DISPLAY (KeyError, not ImportError)
    PYAUTOGUI_AVAILABLE = False
    logging.warning("pyautogui not available - mouse/keyboard control disabled")

# Windows-specific imports for window management
if sys.platform == 'win32':
    try:
        import win32gui
        import win32con
        import win32process
        import win32api
        WIN32_AVAILABLE = True
    except ImportError:
        WIN32_AVAILABLE = False
        logging.warning("pywin32 not available - window management limited")
else:
    WIN32_AVAILABLE = False


@dataclass
class WindowInfo:
    """Information about a window."""
    hwnd: int
    title: str
    class_name: str
    pid: int
    is_visible: bool
    is_minimized: bool
    is_maximized: bool
    rect: Tuple[int, int, int, int]  # (left, top, right, bottom)


class DesktopControlModule:
    """
    Comprehensive desktop control module.
    
    Provides:
    - Mouse control (move, click, drag)
    - Keyboard control (type, hotkeys)
    - Application launch/termination
    - Window management (focus, minimize, maximize, resize, move)
    
    Safe Mode:
    - When enabled, all operations are logged but not executed
    - Useful for testing and validation without affecting the system
    """
    
    def __init__(self, safe_mode: bool = False):
        """
        Initialize the Desktop Control Module.
        
        Args:
            safe_mode: If True, operations are logged but not executed (default: False)
        """
        self.logger = logging.getLogger(__name__)
        self.safe_mode = safe_mode
        
        if self.safe_mode:
            self.logger.info("Desktop Control Module initialized in SAFE MODE - operations will be simulated")
        
        # Check availability
        if not PYAUTOGUI_AVAILABLE:
            self.logger.error("PyAutoGUI not available - desktop control disabled")
            raise ImportError("PyAutoGUI is required for desktop control")
        
        # Configure PyAutoGUI
        pyautogui.FAILSAFE = False  # Disable failsafe for unrestricted control
        pyautogui.PAUSE = 0  # No delay between actions
        
        # Get screen dimensions
        self.screen_width, self.screen_height = pyautogui.size()
        
        self.logger.info(f"Desktop Control Module initialized (Screen: {self.screen_width}x{self.screen_height})")
    
    # ==================== Mouse Control ====================
    
    def move_mouse(self, x: int, y: int, duration: float = 0.0) -> bool:
        """
        Move mouse to coordinates.
        
        Args:
            x: X coordinate
            y: Y coordinate
            duration: Duration of movement in seconds (0 for instant)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would move mouse to ({x}, {y}) with duration {duration}s")
                return True
            
            pyautogui.moveTo(x, y, duration=duration)
            self.logger.info(f"Mouse moved to ({x}, {y})")
            return True
        except Exception as e:
            self.logger.error(f"Mouse move failed: {e}")
            return False
    
    def click(self, x: Optional[int] = None, y: Optional[int] = None,
             button: str = "left", clicks: int = 1, interval: float = 0.0) -> bool:
        """
        Click mouse at coordinates or current position.
        
        Args:
            x: X coordinate (None for current position)
            y: Y coordinate (None for current position)
            button: Mouse button ('left', 'right', 'middle')
            clicks: Number of clicks
            interval: Interval between clicks in seconds
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                pos_str = f"({x}, {y})" if x is not None and y is not None else "current position"
                self.logger.info(f"[SAFE MODE] Would click {button} button at {pos_str} {clicks} time(s)")
                return True
            
            if x is not None and y is not None:
                pyautogui.click(x, y, clicks=clicks, interval=interval, button=button)
                self.logger.info(f"Clicked {button} button at ({x}, {y})")
            else:
                pyautogui.click(clicks=clicks, interval=interval, button=button)
                pos = pyautogui.position()
                self.logger.info(f"Clicked {button} button at current position {pos}")
            return True
        except Exception as e:
            self.logger.error(f"Click failed: {e}")
            return False
    
    def drag(self, start_x: int, start_y: int, end_x: int, end_y: int,
            duration: float = 0.5, button: str = "left") -> bool:
        """
        Drag mouse from start to end coordinates.
        
        Args:
            start_x: Starting X coordinate
            start_y: Starting Y coordinate
            end_x: Ending X coordinate
            end_y: Ending Y coordinate
            duration: Duration of drag in seconds
            button: Mouse button to use for dragging
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would drag from ({start_x}, {start_y}) to ({end_x}, {end_y})")
                return True
            
            pyautogui.moveTo(start_x, start_y)
            pyautogui.drag(end_x - start_x, end_y - start_y, duration=duration, button=button)
            self.logger.info(f"Dragged from ({start_x}, {start_y}) to ({end_x}, {end_y})")
            return True
        except Exception as e:
            self.logger.error(f"Drag failed: {e}")
            return False
    
    def scroll(self, clicks: int, x: Optional[int] = None, y: Optional[int] = None) -> bool:
        """
        Scroll mouse wheel.
        
        Args:
            clicks: Number of clicks to scroll (positive=up, negative=down)
            x: X coordinate to scroll at (None for current position)
            y: Y coordinate to scroll at (None for current position)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                pos_str = f"at ({x}, {y})" if x is not None and y is not None else "at current position"
                self.logger.info(f"[SAFE MODE] Would scroll {clicks} clicks {pos_str}")
                return True
            
            if x is not None and y is not None:
                pyautogui.scroll(clicks, x=x, y=y)
            else:
                pyautogui.scroll(clicks)
            self.logger.info(f"Scrolled {clicks} clicks")
            return True
        except Exception as e:
            self.logger.error(f"Scroll failed: {e}")
            return False
    
    def get_mouse_position(self) -> Tuple[int, int]:
        """
        Get current mouse position.
        
        Returns:
            Tuple of (x, y) coordinates
        """
        return pyautogui.position()
    
    # ==================== Keyboard Control ====================
    
    def type_text(self, text: str, interval: float = 0.0) -> bool:
        """
        Type text using keyboard.
        
        Args:
            text: Text to type
            interval: Interval between keystrokes in seconds
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would type text: {text[:50]}{'...' if len(text) > 50 else ''}")
                return True
            
            pyautogui.write(text, interval=interval)
            self.logger.info(f"Typed text: {text[:50]}{'...' if len(text) > 50 else ''}")
            return True
        except Exception as e:
            self.logger.error(f"Type text failed: {e}")
            return False
    
    def press_key(self, key: str, presses: int = 1, interval: float = 0.0) -> bool:
        """
        Press a keyboard key.
        
        Args:
            key: Key to press (e.g., 'enter', 'tab', 'esc', 'a')
            presses: Number of times to press
            interval: Interval between presses in seconds
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would press key '{key}' {presses} time(s)")
                return True
            
            pyautogui.press(key, presses=presses, interval=interval)
            self.logger.info(f"Pressed key '{key}' {presses} time(s)")
            return True
        except Exception as e:
            self.logger.error(f"Key press failed: {e}")
            return False
    
    def hotkey(self, *keys: str) -> bool:
        """
        Press a hotkey combination.
        
        Args:
            *keys: Keys to press together (e.g., 'ctrl', 'c')
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would press hotkey: {'+'.join(keys)}")
                return True
            
            pyautogui.hotkey(*keys)
            self.logger.info(f"Pressed hotkey: {'+'.join(keys)}")
            return True
        except Exception as e:
            self.logger.error(f"Hotkey failed: {e}")
            return False
    
    # ==================== Application Control ====================
    
    def launch_application(self, app_path: str, args: List[str] = None) -> bool:
        """
        Launch an application.
        
        Args:
            app_path: Path to application executable
            args: Optional command-line arguments
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                args_str = f" with args {args}" if args else ""
                self.logger.info(f"[SAFE MODE] Would launch application: {app_path}{args_str}")
                return True
            
            cmd = [app_path]
            if args:
                cmd.extend(args)
            
            subprocess.Popen(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
            
            self.logger.info(f"Launched application: {app_path}")
            return True
        except Exception as e:
            self.logger.error(f"Application launch failed: {e}")
            return False
    
    def terminate_process(self, process_name: str, force: bool = True) -> bool:
        """
        Terminate a process by name.
        
        Args:
            process_name: Name of process to terminate
            force: Whether to force termination
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.safe_mode:
                force_str = "forcefully" if force else "gracefully"
                self.logger.info(f"[SAFE MODE] Would terminate process {force_str}: {process_name}")
                return True
            
            if sys.platform == 'win32':
                force_flag = '/F' if force else ''
                result = subprocess.run(
                    f'taskkill {force_flag} /IM "{process_name}" /T',
                    shell=True,
                    capture_output=True,
                    text=True
                )
                success = result.returncode == 0
                if success:
                    self.logger.info(f"Terminated process: {process_name}")
                else:
                    self.logger.error(f"Failed to terminate process: {result.stderr}")
                return success
            else:
                # Unix-like systems
                subprocess.run(['pkill', process_name])
                self.logger.info(f"Terminated process: {process_name}")
                return True
        except Exception as e:
            self.logger.error(f"Process termination failed: {e}")
            return False
    
    # ==================== Window Management ====================
    
    def get_all_windows(self) -> List[WindowInfo]:
        """
        Get information about all windows.
        
        Returns:
            List of WindowInfo objects
        """
        if not WIN32_AVAILABLE:
            self.logger.warning("Window management not available (pywin32 required)")
            return []
        
        windows = []
        
        def enum_callback(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if title:  # Only include windows with titles
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        class_name = win32gui.GetClassName(hwnd)
                        rect = win32gui.GetWindowRect(hwnd)
                        
                        placement = win32gui.GetWindowPlacement(hwnd)
                        is_minimized = placement[1] == win32con.SW_SHOWMINIMIZED
                        is_maximized = placement[1] == win32con.SW_SHOWMAXIMIZED
                        
                        windows.append(WindowInfo(
                            hwnd=hwnd,
                            title=title,
                            class_name=class_name,
                            pid=pid,
                            is_visible=True,
                            is_minimized=is_minimized,
                            is_maximized=is_maximized,
                            rect=rect
                        ))
                    except Exception as e:
                        self.logger.debug(f"Error getting window info for {hwnd}: {e}")
            return True
        
        try:
            win32gui.EnumWindows(enum_callback, None)
            self.logger.info(f"Found {len(windows)} windows")
        except Exception as e:
            self.logger.error(f"Failed to enumerate windows: {e}")
        
        return windows
    
    def find_window(self, title: str = None, class_name: str = None) -> Optional[WindowInfo]:
        """
        Find a window by title or class name.
        
        Args:
            title: Window title (partial match)
            class_name: Window class name (exact match)
            
        Returns:
            WindowInfo object or None if not found
        """
        windows = self.get_all_windows()
        
        for window in windows:
            if title and title.lower() in window.title.lower():
                return window
            if class_name and class_name == window.class_name:
                return window
        
        return None
    
    def focus_window(self, window: WindowInfo) -> bool:
        """
        Bring a window to the foreground and focus it.
        
        Args:
            window: WindowInfo object
            
        Returns:
            True if successful, False otherwise
        """
        if not WIN32_AVAILABLE:
            if getattr(self, "safe_mode", False):
                self.logger.info(f"[SAFE MODE] Would focus window: {window.title}")
                return True
            self.logger.warning("Window management not available (pywin32 required)")
            return False
        
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would focus window: {window.title}")
                return True

            # Restore if minimized
            if window.is_minimized:
                win32gui.ShowWindow(window.hwnd, win32con.SW_RESTORE)

            # Windows blocks background processes from stealing focus. Attach to
            # the foreground/target input queues for the duration of the call.
            foreground = win32gui.GetForegroundWindow()
            current_thread = win32api.GetCurrentThreadId()
            attached: list[int] = []
            for candidate in (window.hwnd, foreground):
                if not candidate:
                    continue
                thread_id, _ = win32process.GetWindowThreadProcessId(candidate)
                if thread_id and thread_id != current_thread and thread_id not in attached:
                    try:
                        win32process.AttachThreadInput(current_thread, thread_id, True)
                        attached.append(thread_id)
                    except Exception:  # noqa: BLE001
                        pass
            try:
                win32gui.BringWindowToTop(window.hwnd)
                win32gui.SetForegroundWindow(window.hwnd)
            finally:
                for thread_id in attached:
                    try:
                        win32process.AttachThreadInput(current_thread, thread_id, False)
                    except Exception:  # noqa: BLE001
                        pass

            if win32gui.GetForegroundWindow() != window.hwnd:
                # SetForegroundWindow is often denied to background processes.
                # UI Automation's set_focus works in that case.
                try:
                    from pywinauto import Application  # noqa: PLC0415

                    app = Application(backend="uia").connect(handle=window.hwnd)
                    app.window(handle=window.hwnd).set_focus()
                except Exception as exc:  # noqa: BLE001
                    self.logger.debug(f"UI Automation focus failed: {exc}")

            if win32gui.GetForegroundWindow() != window.hwnd:
                self.logger.warning(f"Focus did not take effect for: {window.title}")
                return False
            self.logger.info(f"Focused window: {window.title}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to focus window: {e}")
            return False
    
    def minimize_window(self, window: WindowInfo) -> bool:
        """
        Minimize a window.
        
        Args:
            window: WindowInfo object
            
        Returns:
            True if successful, False otherwise
        """
        if not WIN32_AVAILABLE:
            if getattr(self, "safe_mode", False):
                self.logger.info(f"[SAFE MODE] Would minimize window: {window.title}")
                return True
            self.logger.warning("Window management not available (pywin32 required)")
            return False
        
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would minimize window: {window.title}")
                return True
            
            win32gui.ShowWindow(window.hwnd, win32con.SW_MINIMIZE)
            self.logger.info(f"Minimized window: {window.title}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to minimize window: {e}")
            return False
    
    def maximize_window(self, window: WindowInfo) -> bool:
        """
        Maximize a window.
        
        Args:
            window: WindowInfo object
            
        Returns:
            True if successful, False otherwise
        """
        if not WIN32_AVAILABLE:
            if getattr(self, "safe_mode", False):
                self.logger.info(f"[SAFE MODE] Would maximize window: {window.title}")
                return True
            self.logger.warning("Window management not available (pywin32 required)")
            return False
        
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would maximize window: {window.title}")
                return True
            
            win32gui.ShowWindow(window.hwnd, win32con.SW_MAXIMIZE)
            self.logger.info(f"Maximized window: {window.title}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to maximize window: {e}")
            return False
    
    def restore_window(self, window: WindowInfo) -> bool:
        """
        Restore a window to normal size.
        
        Args:
            window: WindowInfo object
            
        Returns:
            True if successful, False otherwise
        """
        if not WIN32_AVAILABLE:
            if getattr(self, "safe_mode", False):
                self.logger.info(f"[SAFE MODE] Would restore window: {window.title}")
                return True
            self.logger.warning("Window management not available (pywin32 required)")
            return False
        
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would restore window: {window.title}")
                return True
            
            win32gui.ShowWindow(window.hwnd, win32con.SW_RESTORE)
            self.logger.info(f"Restored window: {window.title}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to restore window: {e}")
            return False
    
    def close_window(self, window: WindowInfo) -> bool:
        """
        Close a window.
        
        Args:
            window: WindowInfo object
            
        Returns:
            True if successful, False otherwise
        """
        if not WIN32_AVAILABLE:
            if getattr(self, "safe_mode", False):
                self.logger.info(f"[SAFE MODE] Would close window: {window.title}")
                return True
            self.logger.warning("Window management not available (pywin32 required)")
            return False
        
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would close window: {window.title}")
                return True
            
            win32gui.PostMessage(window.hwnd, win32con.WM_CLOSE, 0, 0)
            self.logger.info(f"Closed window: {window.title}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to close window: {e}")
            return False
    
    def move_window(self, window: WindowInfo, x: int, y: int) -> bool:
        """
        Move a window to new position.
        
        Args:
            window: WindowInfo object
            x: New X coordinate
            y: New Y coordinate
            
        Returns:
            True if successful, False otherwise
        """
        if not WIN32_AVAILABLE:
            if getattr(self, "safe_mode", False):
                self.logger.info(f"[SAFE MODE] Would move window '{window.title}' to ({x}, {y})")
                return True
            self.logger.warning("Window management not available (pywin32 required)")
            return False
        
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would move window '{window.title}' to ({x}, {y})")
                return True
            
            left, top, right, bottom = window.rect
            width = right - left
            height = bottom - top
            
            win32gui.MoveWindow(window.hwnd, x, y, width, height, True)
            self.logger.info(f"Moved window '{window.title}' to ({x}, {y})")
            return True
        except Exception as e:
            self.logger.error(f"Failed to move window: {e}")
            return False
    
    def resize_window(self, window: WindowInfo, width: int, height: int) -> bool:
        """
        Resize a window.
        
        Args:
            window: WindowInfo object
            width: New width
            height: New height
            
        Returns:
            True if successful, False otherwise
        """
        if not WIN32_AVAILABLE:
            if getattr(self, "safe_mode", False):
                self.logger.info(f"[SAFE MODE] Would resize window '{window.title}' to {width}x{height}")
                return True
            self.logger.warning("Window management not available (pywin32 required)")
            return False
        
        try:
            if self.safe_mode:
                self.logger.info(f"[SAFE MODE] Would resize window '{window.title}' to {width}x{height}")
                return True
            
            left, top, _, _ = window.rect
            
            win32gui.MoveWindow(window.hwnd, left, top, width, height, True)
            self.logger.info(f"Resized window '{window.title}' to {width}x{height}")
            return True
        except Exception as e:
            self.logger.error(f"Failed to resize window: {e}")
            return False
    
    def get_active_window(self) -> Optional[WindowInfo]:
        """
        Get the currently active (focused) window.
        
        Returns:
            WindowInfo object or None if not available
        """
        if not WIN32_AVAILABLE:
            self.logger.warning("Window management not available (pywin32 required)")
            return None
        
        try:
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                title = win32gui.GetWindowText(hwnd)
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                class_name = win32gui.GetClassName(hwnd)
                rect = win32gui.GetWindowRect(hwnd)
                
                placement = win32gui.GetWindowPlacement(hwnd)
                is_minimized = placement[1] == win32con.SW_SHOWMINIMIZED
                is_maximized = placement[1] == win32con.SW_SHOWMAXIMIZED
                
                return WindowInfo(
                    hwnd=hwnd,
                    title=title,
                    class_name=class_name,
                    pid=pid,
                    is_visible=True,
                    is_minimized=is_minimized,
                    is_maximized=is_maximized,
                    rect=rect
                )
        except Exception as e:
            self.logger.error(f"Failed to get active window: {e}")
        
        return None

    def take_screenshot(self, region: tuple = None, save_path: str = None) -> Optional[Any]:
        """
        Take a screenshot of the screen or a region.
        
        Args:
            region: Optional tuple (x, y, width, height) for region capture
            save_path: Optional path to save the screenshot
            
        Returns:
            PIL Image object or None if failed
        """
        screenshot = None
        last_err: Optional[Exception] = None
        try:
            screenshot = pyautogui.screenshot(region=region) if region else pyautogui.screenshot()
        except Exception as e:
            last_err = e
            self.logger.warning(f"pyautogui screenshot failed ({e}); trying mss/ImageGrab fallback")

        if screenshot is None:
            try:
                import mss  # noqa: PLC0415
                from PIL import Image  # noqa: PLC0415

                with mss.mss() as sct:
                    if region and len(region) == 4:
                        monitor = {
                            "left": int(region[0]),
                            "top": int(region[1]),
                            "width": int(region[2]),
                            "height": int(region[3]),
                        }
                    else:
                        monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                    raw = sct.grab(monitor)
                    screenshot = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            except Exception as e:
                last_err = e
                self.logger.warning(f"mss screenshot fallback failed ({e})")

        if screenshot is None:
            try:
                from PIL import ImageGrab  # noqa: PLC0415

                bbox = None
                if region and len(region) == 4:
                    x, y, w, h = (int(v) for v in region)
                    bbox = (x, y, x + w, y + h)
                screenshot = ImageGrab.grab(bbox=bbox)
            except Exception as e:
                last_err = e

        if screenshot is None:
            self.logger.error(f"Screenshot failed: {last_err}")
            return None

        if save_path:
            screenshot.save(save_path)
            self.logger.info(f"Screenshot saved to: {save_path}")
        return screenshot

    def get_screen_size(self) -> tuple:
        """
        Get the screen size.
        
        Returns:
            Tuple of (width, height)
        """
        return (self.screen_width, self.screen_height)
    
    def capture_screen(self, monitor_number: int = 0) -> Optional[Any]:
        """
        Capture full screen screenshot.
        
        Args:
            monitor_number: Monitor number to capture (0 for primary)
            
        Returns:
            PIL Image object or None if failed
        """
        try:
            # For now, capture the entire screen (pyautogui doesn't support multi-monitor selection directly)
            return self.take_screenshot()
        except Exception as e:
            self.logger.error(f"Screen capture failed: {e}")
            return None
    
    def capture_region(self, x: int, y: int, width: int, height: int) -> Optional[Any]:
        """
        Capture a specific region of the screen.
        
        Args:
            x: X coordinate of top-left corner
            y: Y coordinate of top-left corner
            width: Width of region
            height: Height of region
            
        Returns:
            PIL Image object or None if failed
        """
        try:
            return self.take_screenshot(region=(x, y, width, height))
        except Exception as e:
            self.logger.error(f"Region capture failed: {e}")
            return None
    
    def capture_window(self, window_title: str) -> Optional[Any]:
        """
        Capture screenshot of a specific window.
        
        Args:
            window_title: Title of window to capture
            
        Returns:
            PIL Image object or None if failed
        """
        try:
            window = self.find_window(title=window_title)
            if not window:
                self.logger.error(f"Window not found: {window_title}")
                return None
            
            # Get window position and size
            left, top, right, bottom = window.rect
            width = right - left
            height = bottom - top
            
            # Capture the window region
            return self.capture_region(left, top, width, height)
        except Exception as e:
            self.logger.error(f"Window capture failed: {e}")
            return None

    def get_status(self) -> dict:
        """
        Get desktop control module status.
        
        Returns:
            Status dictionary
        """
        return {
            "safe_mode": self.safe_mode,
            "screen_width": self.screen_width,
            "screen_height": self.screen_height,
            "win32_available": WIN32_AVAILABLE,
            "pyautogui_available": PYAUTOGUI_AVAILABLE,
            "mouse_position": self.get_mouse_position(),
            "active_window": self.get_active_window().title if self.get_active_window() else None
        }


# Convenience function for creating a desktop control instance
def create_desktop_control() -> DesktopControlModule:
    """
    Create and return a DesktopControlModule instance.
    
    Returns:
        DesktopControlModule instance
    """
    return DesktopControlModule()


if __name__ == "__main__":
    # Example usage
    logging.basicConfig(level=logging.INFO)
    
    desktop = DesktopControlModule()
    
    print(f"\nScreen size: {desktop.screen_width}x{desktop.screen_height}")
    print(f"Mouse position: {desktop.get_mouse_position()}")
    
    # List all windows
    windows = desktop.get_all_windows()
    print(f"\nFound {len(windows)} windows:")
    for i, window in enumerate(windows[:5], 1):
        print(f"{i}. {window.title} ({window.class_name})")
    
    # Get active window
    active = desktop.get_active_window()
    if active:
        print(f"\nActive window: {active.title}")
