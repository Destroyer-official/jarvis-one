"""
Automation Agent for JARVIS
Handles screen capture, desktop control, system control, and file management.
"""

import mss
import mss.tools
from PIL import Image
from datetime import datetime
import os
import shutil
import glob
from jarvis_one.core import config
from typing import Optional, Tuple, List, Dict, Any
import traceback
import pyautogui
import time
import subprocess

# Import error handling
from jarvis_one.core.errors import (
    ScreenCaptureError, ControlError, SystemCommandError, FileOperationError,
    log_error, log_warning, log_info, handle_errors
)

# ─── HEADLESS MODE ─────────────────────────────────────────────
# When True, all confirmation prompts are auto-approved.
# Set by: test harness, autonomous mode, ReAct loop.
# Usage: automation_agent.HEADLESS_MODE = True
HEADLESS_MODE = False


class ScreenCapture:
    """Handles screen capture operations using MSS library."""
    
    def __init__(self, screenshot_dir: str = None):
        """
        Initialize ScreenCapture module.
        
        Args:
            screenshot_dir: Directory to save screenshots. Defaults to config.AUTOMATION["screenshot_dir"]
        """
        automation_config = getattr(config, "AUTOMATION", {}) or {}
        self.screenshot_dir = screenshot_dir or automation_config.get("screenshot_dir", "./screenshots")
        self._ensure_screenshot_dir()
    
    def _ensure_screenshot_dir(self):
        """Create screenshot directory if it doesn't exist."""
        if not os.path.exists(self.screenshot_dir):
            os.makedirs(self.screenshot_dir)
            print(f"📁 Created screenshot directory: {self.screenshot_dir}")
    
    def _generate_filename(self, prefix: str = "screenshot") -> str:
        """
        Generate timestamped filename for screenshot.
        
        Args:
            prefix: Prefix for the filename
            
        Returns:
            Full path to the screenshot file
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{prefix}_{timestamp}.png"
        return os.path.join(self.screenshot_dir, filename)
    
    def capture_screen(self, monitor_number: int = 1, save: bool = True) -> Optional[str]:
        """
        Capture the entire screen.
        
        Args:
            monitor_number: Monitor to capture (1 = primary, 0 = all monitors)
            save: Whether to save the screenshot to disk
            
        Returns:
            Path to saved screenshot file, or None if failed
        """
        try:
            with mss.mss() as sct:
                # Get monitor info
                if monitor_number == 0:
                    # Capture all monitors
                    monitor = sct.monitors[0]
                    print(f"📸 Capturing all monitors...")
                else:
                    # Capture specific monitor
                    if monitor_number > len(sct.monitors) - 1:
                        print(f"❌ Monitor {monitor_number} not found. Using primary monitor.")
                        monitor_number = 1
                    monitor = sct.monitors[monitor_number]
                    print(f"📸 Capturing monitor {monitor_number}...")
                
                # Capture screenshot
                screenshot = sct.grab(monitor)
                
                if save:
                    # Save to file
                    filepath = self._generate_filename("screen")
                    mss.tools.to_png(screenshot.rgb, screenshot.size, output=filepath)
                    print(f"✅ Screenshot saved: {filepath}")
                    return filepath
                else:
                    # Return PIL Image without saving
                    img = Image.frombytes("RGB", screenshot.size, screenshot.rgb)
                    return img
                    
        except Exception as e:
            print(f"❌ Screen capture failed: {e}")
            traceback.print_exc()
            return None
    
    def capture_region(self, x: int, y: int, width: int, height: int, save: bool = True) -> Optional[str]:
        """
        Capture a specific region of the screen.
        
        Args:
            x: X coordinate of top-left corner
            y: Y coordinate of top-left corner
            width: Width of the region
            height: Height of the region
            save: Whether to save the screenshot to disk
            
        Returns:
            Path to saved screenshot file, or None if failed
        """
        try:
            with mss.mss() as sct:
                # Validate coordinates
                primary_monitor = sct.monitors[1]
                if x < 0 or y < 0:
                    print(f"❌ Invalid coordinates: x={x}, y={y}. Must be non-negative.")
                    return None
                
                if x + width > primary_monitor["width"] or y + height > primary_monitor["height"]:
                    print(f"⚠️ Region extends beyond screen bounds. Adjusting...")
                    width = min(width, primary_monitor["width"] - x)
                    height = min(height, primary_monitor["height"] - y)
                
                print(f"📸 Capturing region: ({x}, {y}) {width}x{height}...")
                
                # Define region
                region = {"top": y, "left": x, "width": width, "height": height}
                
                # Capture screenshot
                screenshot = sct.grab(region)
                
                if save:
                    # Save to file
                    filepath = self._generate_filename("region")
                    mss.tools.to_png(screenshot.rgb, screenshot.size, output=filepath)
                    print(f"✅ Region screenshot saved: {filepath}")
                    return filepath
                else:
                    # Return PIL Image without saving
                    img = Image.frombytes("RGB", screenshot.size, screenshot.rgb)
                    return img
                    
        except Exception as e:
            print(f"❌ Region capture failed: {e}")
            traceback.print_exc()
            return None
    
    def capture_window(self, window_title: str, save: bool = True) -> Optional[str]:
        """
        Capture a specific application window.
        
        Note: MSS doesn't have built-in window detection. This method captures
        the full screen and requires manual window positioning or integration
        with pywin32 for window detection.
        
        Args:
            window_title: Title of the window to capture
            save: Whether to save the screenshot to disk
            
        Returns:
            Path to saved screenshot file, or None if failed
        """
        try:
            # For now, capture full screen with a note
            # Full window detection would require pywin32 integration
            print(f"📸 Capturing window: '{window_title}'")
            print("⚠️ Note: Window-specific capture requires window coordinates.")
            print("   Capturing full screen instead. Use capture_region() for specific areas.")
            
            filepath = self.capture_screen(monitor_number=1, save=save)
            
            if filepath and save:
                # Rename to indicate window capture attempt
                new_filepath = self._generate_filename(f"window_{window_title.replace(' ', '_')}")
                os.rename(filepath, new_filepath)
                print(f"✅ Window screenshot saved: {new_filepath}")
                return new_filepath
            
            return filepath
            
        except Exception as e:
            print(f"❌ Window capture failed: {e}")
            traceback.print_exc()
            return None


class DesktopControl:
    """Handles desktop control operations using PyAutoGUI."""
    
    def __init__(self, require_confirmation: bool = None, safety_mode: bool = None):
        """
        Initialize DesktopControl module.
        
        Args:
            require_confirmation: Whether to require user confirmation for actions. 
                                 Defaults to config.AUTOMATION["require_confirmation"]
            safety_mode: Whether to enable safety checks. 
                        Defaults to config.AUTOMATION["safety_mode"]
        """
        automation_config = getattr(config, "AUTOMATION", {}) or {}
        self.require_confirmation = require_confirmation if require_confirmation is not None else automation_config.get("require_confirmation", True)
        self.safety_mode = safety_mode if safety_mode is not None else automation_config.get("safety_mode", True)
        
        # Get screen size for coordinate validation
        self.screen_width, self.screen_height = pyautogui.size()
        
        # Configure PyAutoGUI
        pyautogui.FAILSAFE = True  # Move mouse to corner to abort
        pyautogui.PAUSE = 0.1  # Small pause between actions
        
        print(f"🖱️ Desktop Control initialized (Screen: {self.screen_width}x{self.screen_height})")
        if self.safety_mode:
            print("🛡️ Safety mode enabled - coordinate validation active")
        if self.require_confirmation:
            print("⚠️ Confirmation mode enabled - destructive actions require approval")
    
    def _validate_coordinates(self, x: int, y: int) -> bool:
        """
        Validate that coordinates are within screen bounds.
        
        Args:
            x: X coordinate
            y: Y coordinate
            
        Returns:
            True if coordinates are valid, False otherwise
        """
        if x < 0 or y < 0:
            print(f"❌ Invalid coordinates: ({x}, {y}). Coordinates must be non-negative.")
            return False
        
        if x >= self.screen_width or y >= self.screen_height:
            print(f"❌ Coordinates ({x}, {y}) are outside screen bounds ({self.screen_width}x{self.screen_height}).")
            return False
        
        return True
    
    def _confirm_action(self, action_description: str) -> bool:
        """
        Request user confirmation for an action.
        
        Args:
            action_description: Description of the action to confirm
            
        Returns:
            True if user confirms, False otherwise
        """
        if not self.require_confirmation or HEADLESS_MODE:
            return True
        
        print(f"⚠️ Confirmation required: {action_description}")
        try:
            response = input("Proceed? (y/n): ").strip().lower()
        except (EOFError, OSError):
            # Non-interactive environment (e.g., automated test, daemon)
            log_info(f"Auto-approved (non-interactive): {action_description}")
            return True
        return response in ['y', 'yes']
    
    def _is_destructive_action(self, action_type: str) -> bool:
        """
        Determine if an action is potentially destructive.
        
        Args:
            action_type: Type of action (e.g., "click", "type", "hotkey")
            
        Returns:
            True if action is potentially destructive
        """
        # Define destructive actions that require confirmation
        destructive_actions = ["hotkey", "press_key"]
        destructive_keys = ["delete", "backspace", "enter", "return"]
        
        return action_type in destructive_actions
    
    def move_mouse(self, x: int, y: int, duration: float = 0.5) -> bool:
        """
        Move mouse cursor to specified coordinates.
        
        Args:
            x: X coordinate
            y: Y coordinate
            duration: Time in seconds to move the mouse (0 for instant)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            # Validate coordinates if safety mode is enabled
            if self.safety_mode and not self._validate_coordinates(x, y):
                return False
            
            print(f"🖱️ Moving mouse to ({x}, {y})...")
            pyautogui.moveTo(x, y, duration=duration)
            print(f"✅ Mouse moved to ({x}, {y})")
            return True
            
        except Exception as e:
            print(f"❌ Mouse move failed: {e}")
            traceback.print_exc()
            return False
    
    def click(self, x: int = None, y: int = None, button: str = "left", clicks: int = 1, interval: float = 0.0) -> bool:
        """
        Click at specified coordinates or current position.
        
        Args:
            x: X coordinate (None to click at current position)
            y: Y coordinate (None to click at current position)
            button: Mouse button to click ("left", "right", "middle")
            clicks: Number of clicks (1 for single, 2 for double)
            interval: Interval between clicks in seconds
            
        Returns:
            True if successful, False otherwise
        """
        try:
            # Validate coordinates if provided
            if x is not None and y is not None:
                if self.safety_mode and not self._validate_coordinates(x, y):
                    return False
                
                # Request confirmation for clicks at specific coordinates
                if self.require_confirmation:
                    if not self._confirm_action(f"Click {button} button at ({x}, {y})"):
                        print("❌ Action cancelled by user")
                        return False
                
                print(f"🖱️ Clicking {button} button at ({x}, {y})...")
                pyautogui.click(x, y, clicks=clicks, interval=interval, button=button)
            else:
                # Click at current position
                current_x, current_y = pyautogui.position()
                print(f"🖱️ Clicking {button} button at current position ({current_x}, {current_y})...")
                pyautogui.click(clicks=clicks, interval=interval, button=button)
            
            print(f"✅ Click completed")
            return True
            
        except Exception as e:
            print(f"❌ Click failed: {e}")
            traceback.print_exc()
            return False
    
    def type_text(self, text: str, interval: float = 0.05) -> bool:
        """
        Type text using keyboard with configurable typing speed.
        
        Args:
            text: Text to type
            interval: Interval between keystrokes in seconds (0.05 = 20 chars/sec)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if not text:
                print("⚠️ No text provided to type")
                return False
            
            # Request confirmation for typing
            if self.require_confirmation:
                preview = text[:50] + "..." if len(text) > 50 else text
                if not self._confirm_action(f"Type text: '{preview}'"):
                    print("❌ Action cancelled by user")
                    return False
            
            print(f"⌨️ Typing text ({len(text)} characters)...")
            pyautogui.write(text, interval=interval)
            print(f"✅ Text typed successfully")
            return True
            
        except Exception as e:
            print(f"❌ Type text failed: {e}")
            traceback.print_exc()
            return False
    
    def press_key(self, key: str, presses: int = 1, interval: float = 0.0) -> bool:
        """
        Press a keyboard key one or more times.
        
        Args:
            key: Key to press (e.g., "enter", "tab", "esc", "a", "f1")
            presses: Number of times to press the key
            interval: Interval between presses in seconds
            
        Returns:
            True if successful, False otherwise
        """
        try:
            # Request confirmation for potentially destructive keys
            if self._is_destructive_action("press_key"):
                if not self._confirm_action(f"Press key '{key}' {presses} time(s)"):
                    print("❌ Action cancelled by user")
                    return False
            
            print(f"⌨️ Pressing key '{key}' {presses} time(s)...")
            pyautogui.press(key, presses=presses, interval=interval)
            print(f"✅ Key press completed")
            return True
            
        except Exception as e:
            print(f"❌ Key press failed: {e}")
            traceback.print_exc()
            return False
    
    def hotkey(self, *keys: str) -> bool:
        """
        Press a combination of keys simultaneously (hotkey/shortcut).
        
        Args:
            *keys: Keys to press together (e.g., "ctrl", "c" for copy)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if not keys:
                print("⚠️ No keys provided for hotkey")
                return False
            
            # Request confirmation for hotkeys (potentially destructive)
            if self._is_destructive_action("hotkey"):
                keys_str = " + ".join(keys)
                if not self._confirm_action(f"Execute hotkey: {keys_str}"):
                    print("❌ Action cancelled by user")
                    return False
            
            keys_str = " + ".join(keys)
            print(f"⌨️ Executing hotkey: {keys_str}...")
            pyautogui.hotkey(*keys)
            print(f"✅ Hotkey executed successfully")
            return True
            
        except Exception as e:
            print(f"❌ Hotkey failed: {e}")
            traceback.print_exc()
            return False
    
    def get_mouse_position(self) -> Tuple[int, int]:
        """
        Get current mouse cursor position.
        
        Returns:
            Tuple of (x, y) coordinates
        """
        x, y = pyautogui.position()
        print(f"🖱️ Current mouse position: ({x}, {y})")
        return x, y
    
    def scroll(self, clicks: int, x: int = None, y: int = None) -> bool:
        """
        Scroll the mouse wheel.
        
        Args:
            clicks: Number of "clicks" to scroll (positive = up, negative = down)
            x: X coordinate to scroll at (None for current position)
            y: Y coordinate to scroll at (None for current position)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if x is not None and y is not None:
                if self.safety_mode and not self._validate_coordinates(x, y):
                    return False
                print(f"🖱️ Scrolling {clicks} clicks at ({x}, {y})...")
                pyautogui.scroll(clicks, x=x, y=y)
            else:
                print(f"🖱️ Scrolling {clicks} clicks at current position...")
                pyautogui.scroll(clicks)
            
            print(f"✅ Scroll completed")
            return True
            
        except Exception as e:
            print(f"❌ Scroll failed: {e}")
            traceback.print_exc()
            return False


class SystemControl:
    """Handles Windows system control operations using PowerShell and system APIs."""
    
    # Command whitelist for allowed PowerShell operations
    ALLOWED_COMMANDS = {
        "volume": ["Get-AudioDevice", "Set-AudioDevice"],
        "brightness": ["Get-WmiObject", "Set-Brightness"],
        "launch_app": ["Start-Process"],
        "close_app": ["Stop-Process", "Get-Process"],
        "dark_mode": ["Set-ItemProperty"],
        "bluetooth": ["Get-PnpDevice", "Enable-PnpDevice", "Disable-PnpDevice"],
        "wifi": ["netsh"],
        "system_info": ["Get-ComputerInfo", "Get-WmiObject"],
    }
    
    def __init__(self, require_confirmation: bool = None, allowed_commands: List[str] = None):
        """
        Initialize SystemControl module.
        
        Args:
            require_confirmation: Whether to require user confirmation for system commands.
                                 Defaults to config.AUTOMATION["require_confirmation"]
            allowed_commands: List of allowed command categories.
                            Defaults to config.AUTOMATION["allowed_commands"]
        """
        automation_config = getattr(config, "AUTOMATION", {}) or {}
        self.require_confirmation = require_confirmation if require_confirmation is not None else automation_config.get("require_confirmation", True)
        self.allowed_commands = allowed_commands or automation_config.get("allowed_commands", list(self.ALLOWED_COMMANDS.keys()))
        
        print(f"⚙️ System Control initialized")
        if self.require_confirmation:
            print("⚠️ Confirmation mode enabled - system commands require approval")
        print(f"✅ Allowed commands: {', '.join(self.allowed_commands)}")
    
    def _confirm_action(self, action_description: str) -> bool:
        """
        Request user confirmation for a system action.
        
        Args:
            action_description: Description of the action to confirm
            
        Returns:
            True if user confirms, False otherwise
        """
        if not self.require_confirmation or HEADLESS_MODE:
            return True
        
        print(f"⚠️ System action confirmation required: {action_description}")
        try:
            response = input("Proceed? (y/n): ").strip().lower()
        except (EOFError, OSError):
            log_info(f"Auto-approved (non-interactive): {action_description}")
            return True
        return response in ['y', 'yes']
    
    def _is_command_allowed(self, command_category: str) -> bool:
        """
        Check if a command category is in the allowed list.
        
        Args:
            command_category: Category of command (e.g., "volume", "brightness")
            
        Returns:
            True if command is allowed, False otherwise
        """
        if command_category not in self.allowed_commands:
            print(f"❌ Command category '{command_category}' is not in allowed list")
            print(f"   Allowed: {', '.join(self.allowed_commands)}")
            return False
        return True
    
    def run_powershell(self, command: str, command_category: str = "system_info", timeout: int = 30) -> Optional[str]:
        """
        Execute a PowerShell command safely with whitelist validation.
        
        Args:
            command: PowerShell command to execute
            command_category: Category of command for whitelist checking
            timeout: Timeout in seconds for command execution
            
        Returns:
            Command output as string, or None if failed
        """
        try:
            # Check if command category is allowed
            if not self._is_command_allowed(command_category):
                return None
            
            # Validate command against whitelist
            if command_category in self.ALLOWED_COMMANDS:
                allowed_patterns = self.ALLOWED_COMMANDS[command_category]
                is_valid = any(pattern in command for pattern in allowed_patterns)
                
                if not is_valid:
                    print(f"❌ Command not in whitelist for category '{command_category}'")
                    print(f"   Allowed patterns: {', '.join(allowed_patterns)}")
                    return None
            
            # Request confirmation
            if not self._confirm_action(f"Execute PowerShell: {command}"):
                print("❌ Action cancelled by user")
                return None
            
            print(f"⚙️ Executing PowerShell command...")
            
            # Execute command using subprocess
            import subprocess
            result = subprocess.run(
                ["powershell", "-Command", command],
                capture_output=True,
                text=True,
                timeout=timeout
            )
            
            if result.returncode == 0:
                output = result.stdout.strip()
                print(f"✅ Command executed successfully")
                if output:
                    print(f"📄 Output: {output[:200]}{'...' if len(output) > 200 else ''}")
                return output
            else:
                error = result.stderr.strip()
                print(f"❌ Command failed with error: {error}")
                return None
                
        except subprocess.TimeoutExpired:
            print(f"❌ Command timed out after {timeout} seconds")
            return None
        except Exception as e:
            print(f"❌ PowerShell execution failed: {e}")
            traceback.print_exc()
            return None
    
    def launch_app(self, app_name: str, args: str = "") -> bool:
        """
        Launch a Windows application.
        
        Args:
            app_name: Name or path of the application to launch
            args: Optional command-line arguments
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if not self._is_command_allowed("launch_app"):
                return False
            
            # Request confirmation
            if not self._confirm_action(f"Launch application: {app_name}"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"🚀 Launching application: {app_name}...")
            
            # Build PowerShell command
            if args:
                command = f"Start-Process '{app_name}' -ArgumentList '{args}'"
            else:
                command = f"Start-Process '{app_name}'"
            
            result = self.run_powershell(command, command_category="launch_app")
            
            if result is not None:
                print(f"✅ Application launched: {app_name}")
                return True
            else:
                return False
                
        except Exception as e:
            print(f"❌ Failed to launch application: {e}")
            traceback.print_exc()
            return False
    
    def close_app(self, app_name: str, force: bool = False) -> bool:
        """
        Close a running Windows application.
        
        Args:
            app_name: Name of the application process to close
            force: Whether to force close the application
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if not self._is_command_allowed("close_app"):
                return False
            
            # Request confirmation
            action_desc = f"Close application: {app_name}" + (" (forced)" if force else "")
            if not self._confirm_action(action_desc):
                print("❌ Action cancelled by user")
                return False
            
            print(f"🛑 Closing application: {app_name}...")
            
            # Build PowerShell command
            if force:
                command = f"Stop-Process -Name '{app_name}' -Force -ErrorAction SilentlyContinue"
            else:
                command = f"Stop-Process -Name '{app_name}' -ErrorAction SilentlyContinue"
            
            result = self.run_powershell(command, command_category="close_app")
            
            # Check if process still exists
            check_command = f"Get-Process -Name '{app_name}' -ErrorAction SilentlyContinue"
            check_result = self.run_powershell(check_command, command_category="close_app")
            
            if not check_result:
                print(f"✅ Application closed: {app_name}")
                return True
            else:
                print(f"⚠️ Application may still be running: {app_name}")
                return False
                
        except Exception as e:
            print(f"❌ Failed to close application: {e}")
            traceback.print_exc()
            return False
    
    def set_volume(self, level: int) -> bool:
        """
        Set system volume level.
        
        Args:
            level: Volume level (0-100)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if not self._is_command_allowed("volume"):
                return False
            
            # Validate level
            if not 0 <= level <= 100:
                print(f"❌ Invalid volume level: {level}. Must be between 0 and 100.")
                return False
            
            # Request confirmation
            if not self._confirm_action(f"Set volume to {level}%"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"🔊 Setting volume to {level}%...")
            
            # Use PowerShell to set volume
            # Convert percentage to 0.0-1.0 range
            volume_decimal = level / 100.0
            
            # PowerShell command to set volume using COM object
            command = f"""
$obj = New-Object -ComObject WScript.Shell
$obj.SendKeys([char]173)
Start-Sleep -Milliseconds 100
$wshShell = New-Object -ComObject wscript.shell
$wshShell.SendKeys([char]174)
Start-Sleep -Milliseconds 100
Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {{
    int NotImpl1(); int NotImpl2();
    int GetMasterVolumeLevelScalar(out float pfLevel);
    int SetMasterVolumeLevelScalar(float fLevel, System.Guid pguidEventContext);
}}
[Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumeratorComObject {{ }}
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {{
    int NotImpl1();
    int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppDevice);
}}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice {{
    int Activate(ref Guid iid, int dwClsCtx, int pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
}}
public class Audio {{
    public static void SetVolume(float level) {{
        var enumerator = new MMDeviceEnumeratorComObject() as IMMDeviceEnumerator;
        IMMDevice dev = null;
        enumerator.GetDefaultAudioEndpoint(0, 1, out dev);
        var iidIAudioEndpointVolume = typeof(IAudioEndpointVolume).GUID;
        object obj = null;
        dev.Activate(ref iidIAudioEndpointVolume, 0, 0, out obj);
        var aepv = obj as IAudioEndpointVolume;
        aepv.SetMasterVolumeLevelScalar(level, Guid.Empty);
    }}
}}
'@
[Audio]::SetVolume({volume_decimal})
"""
            
            result = self.run_powershell(command, command_category="volume")
            
            if result is not None:
                print(f"✅ Volume set to {level}%")
                return True
            else:
                print(f"⚠️ Volume command executed but result unclear")
                return False
                
        except Exception as e:
            print(f"❌ Failed to set volume: {e}")
            traceback.print_exc()
            return False
    
    def set_brightness(self, level: int) -> bool:
        """
        Set screen brightness level.
        
        Args:
            level: Brightness level (0-100)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            if not self._is_command_allowed("brightness"):
                return False
            
            # Validate level
            if not 0 <= level <= 100:
                print(f"❌ Invalid brightness level: {level}. Must be between 0 and 100.")
                return False
            
            # Request confirmation
            if not self._confirm_action(f"Set brightness to {level}%"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"💡 Setting brightness to {level}%...")
            
            # Use WMI to set brightness
            command = f"""
$brightness = Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods
$brightness.WmiSetBrightness(1, {level})
"""
            
            result = self.run_powershell(command, command_category="brightness")
            
            if result is not None:
                print(f"✅ Brightness set to {level}%")
                return True
            else:
                print(f"⚠️ Brightness adjustment may not be supported on this device")
                return False
                
        except Exception as e:
            print(f"❌ Failed to set brightness: {e}")
            traceback.print_exc()
            return False
    
    def toggle_setting(self, setting: str, state: Optional[bool] = None) -> bool:
        """
        Toggle or set Windows system settings.
        
        Args:
            setting: Setting to toggle ("dark_mode", "bluetooth", "wifi")
            state: Optional explicit state (True=on, False=off, None=toggle)
            
        Returns:
            True if successful, False otherwise
        """
        try:
            setting = setting.lower()
            
            if setting == "dark_mode":
                return self._toggle_dark_mode(state)
            elif setting == "bluetooth":
                return self._toggle_bluetooth(state)
            elif setting == "wifi":
                return self._toggle_wifi(state)
            else:
                print(f"❌ Unknown setting: {setting}")
                print(f"   Supported: dark_mode, bluetooth, wifi")
                return False
                
        except Exception as e:
            print(f"❌ Failed to toggle setting: {e}")
            traceback.print_exc()
            return False
    
    def _toggle_dark_mode(self, state: Optional[bool] = None) -> bool:
        """Toggle Windows dark mode."""
        try:
            if not self._is_command_allowed("dark_mode"):
                return False
            
            # Determine target state
            if state is None:
                # Get current state and toggle
                get_command = "Get-ItemProperty -Path HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize -Name AppsUseLightTheme"
                current = self.run_powershell(get_command, command_category="dark_mode")
                
                if current is None:
                    print("⚠️ Could not determine current dark mode state")
                    state = True  # Default to enabling dark mode
                else:
                    # AppsUseLightTheme: 1 = light mode, 0 = dark mode
                    current_is_light = "1" in current
                    state = current_is_light  # If currently light, enable dark mode
            
            action = "Enable" if state else "Disable"
            if not self._confirm_action(f"{action} dark mode"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"🌙 {action}ing dark mode...")
            
            # Set registry values for dark mode
            # 0 = dark mode, 1 = light mode
            value = 0 if state else 1
            
            command = f"""
Set-ItemProperty -Path HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize -Name AppsUseLightTheme -Value {value}
Set-ItemProperty -Path HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize -Name SystemUsesLightTheme -Value {value}
"""
            
            result = self.run_powershell(command, command_category="dark_mode")
            
            if result is not None:
                print(f"✅ Dark mode {'enabled' if state else 'disabled'}")
                return True
            else:
                return False
                
        except Exception as e:
            print(f"❌ Failed to toggle dark mode: {e}")
            traceback.print_exc()
            return False
    
    def _toggle_bluetooth(self, state: Optional[bool] = None) -> bool:
        """Toggle Bluetooth on/off."""
        try:
            if not self._is_command_allowed("bluetooth"):
                return False
            
            action = "Enable" if state else "Disable" if state is not None else "Toggle"
            if not self._confirm_action(f"{action} Bluetooth"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"📡 {action}ing Bluetooth...")
            
            if state is None:
                # Toggle - get current state first
                get_command = "Get-PnpDevice | Where-Object {$_.Class -eq 'Bluetooth' -and $_.FriendlyName -like '*Bluetooth*'} | Select-Object -First 1 Status"
                current = self.run_powershell(get_command, command_category="bluetooth")
                
                if current and "OK" in current:
                    state = False  # Currently enabled, so disable
                else:
                    state = True  # Currently disabled, so enable
            
            if state:
                command = "Get-PnpDevice | Where-Object {$_.Class -eq 'Bluetooth'} | Enable-PnpDevice -Confirm:$false"
            else:
                command = "Get-PnpDevice | Where-Object {$_.Class -eq 'Bluetooth'} | Disable-PnpDevice -Confirm:$false"
            
            result = self.run_powershell(command, command_category="bluetooth")
            
            if result is not None:
                print(f"✅ Bluetooth {'enabled' if state else 'disabled'}")
                return True
            else:
                print(f"⚠️ Bluetooth control may not be supported on this device")
                return False
                
        except Exception as e:
            print(f"❌ Failed to toggle Bluetooth: {e}")
            traceback.print_exc()
            return False
    
    def _toggle_wifi(self, state: Optional[bool] = None) -> bool:
        """Toggle Wi-Fi on/off."""
        try:
            if not self._is_command_allowed("wifi"):
                return False
            
            action = "Enable" if state else "Disable" if state is not None else "Toggle"
            if not self._confirm_action(f"{action} Wi-Fi"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"📶 {action}ing Wi-Fi...")
            
            # Get Wi-Fi interface name
            get_interface = "netsh wlan show interfaces | Select-String 'Name' | Select-Object -First 1"
            interface_result = self.run_powershell(get_interface, command_category="wifi")
            
            if not interface_result:
                print("❌ Could not find Wi-Fi interface")
                return False
            
            # Extract interface name
            interface_name = interface_result.split(":")[-1].strip() if ":" in interface_result else "Wi-Fi"
            
            if state is None:
                # Toggle - get current state
                get_state = f"netsh interface show interface '{interface_name}'"
                current = self.run_powershell(get_state, command_category="wifi")
                
                if current and "Connected" in current:
                    state = False  # Currently enabled, so disable
                else:
                    state = True  # Currently disabled, so enable
            
            if state:
                command = f"netsh interface set interface '{interface_name}' enabled"
            else:
                command = f"netsh interface set interface '{interface_name}' disabled"
            
            result = self.run_powershell(command, command_category="wifi")
            
            if result is not None:
                print(f"✅ Wi-Fi {'enabled' if state else 'disabled'}")
                return True
            else:
                return False
                
        except Exception as e:
            print(f"❌ Failed to toggle Wi-Fi: {e}")
            traceback.print_exc()
            return False


class FileManager:
    """Handles file management operations with safety checks."""
    
    # System directories that should never be modified
    PROTECTED_PATHS = [
        "C:\\Windows",
        "C:\\Program Files",
        "C:\\Program Files (x86)",
        "C:\\ProgramData",
        "C:\\System Volume Information",
        "C:\\$Recycle.Bin",
    ]
    
    def __init__(self, require_confirmation: bool = None):
        """
        Initialize FileManager module.
        
        Args:
            require_confirmation: Whether to require user confirmation for file operations.
                                 Defaults to config.AUTOMATION["require_confirmation"]
        """
        automation_config = getattr(config, "AUTOMATION", {}) or {}
        self.require_confirmation = require_confirmation if require_confirmation is not None else automation_config.get("require_confirmation", True)
        
        print(f"📁 File Manager initialized")
        if self.require_confirmation:
            print("⚠️ Confirmation mode enabled - file operations require approval")
    
    def _confirm_action(self, action_description: str) -> bool:
        """
        Request user confirmation for a file operation.
        
        Args:
            action_description: Description of the action to confirm
            
        Returns:
            True if user confirms, False otherwise
        """
        if not self.require_confirmation or HEADLESS_MODE:
            return True
        
        print(f"⚠️ Confirmation required: {action_description}")
        try:
            response = input("Proceed? (y/n): ").strip().lower()
        except (EOFError, OSError):
            log_info(f"Auto-approved (non-interactive): {action_description}")
            return True
        return response in ['y', 'yes']
    
    def _is_protected_path(self, path: str) -> bool:
        """
        Check if a path is in a protected system directory.
        
        Args:
            path: Path to check
            
        Returns:
            True if path is protected, False otherwise
        """
        abs_path = os.path.abspath(path)
        
        for protected in self.PROTECTED_PATHS:
            if abs_path.startswith(protected):
                print(f"🛡️ Protected path detected: {abs_path}")
                print(f"   This path is in a system directory and cannot be modified.")
                return True
        
        return False
    
    def create_folder(self, path: str, exist_ok: bool = True) -> bool:
        """
        Create a new folder at the specified path.
        
        Args:
            path: Path where the folder should be created
            exist_ok: If True, don't raise error if folder already exists
            
        Returns:
            True if successful, False otherwise
        """
        try:
            # Safety check
            if self._is_protected_path(path):
                return False
            
            # Request confirmation
            if not self._confirm_action(f"Create folder: {path}"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"📁 Creating folder: {path}...")
            
            # Create folder
            os.makedirs(path, exist_ok=exist_ok)
            
            print(f"✅ Folder created: {path}")
            return True
            
        except FileExistsError:
            print(f"⚠️ Folder already exists: {path}")
            return False
        except PermissionError:
            print(f"❌ Permission denied: Cannot create folder at {path}")
            return False
        except Exception as e:
            print(f"❌ Failed to create folder: {e}")
            traceback.print_exc()
            return False
    
    def move_file(self, source: str, destination: str) -> bool:
        """
        Move a file from source to destination.
        
        Args:
            source: Source file path
            destination: Destination file path or directory
            
        Returns:
            True if successful, False otherwise
        """
        try:
            import shutil
            
            # Validate source exists
            if not os.path.exists(source):
                print(f"❌ Source file not found: {source}")
                return False
            
            # Safety checks
            if self._is_protected_path(source):
                return False
            
            if self._is_protected_path(destination):
                return False
            
            # Request confirmation
            if not self._confirm_action(f"Move file: {source} → {destination}"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"📦 Moving file: {source} → {destination}...")
            
            # Move file
            result = shutil.move(source, destination)
            
            print(f"✅ File moved to: {result}")
            return True
            
        except PermissionError:
            print(f"❌ Permission denied: Cannot move file")
            return False
        except Exception as e:
            print(f"❌ Failed to move file: {e}")
            traceback.print_exc()
            return False
    
    def copy_file(self, source: str, destination: str) -> bool:
        """
        Copy a file from source to destination.
        
        Args:
            source: Source file path
            destination: Destination file path or directory
            
        Returns:
            True if successful, False otherwise
        """
        try:
            import shutil
            
            # Validate source exists
            if not os.path.exists(source):
                print(f"❌ Source file not found: {source}")
                return False
            
            # Safety checks
            if self._is_protected_path(source):
                return False
            
            if self._is_protected_path(destination):
                return False
            
            # Request confirmation
            if not self._confirm_action(f"Copy file: {source} → {destination}"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"📋 Copying file: {source} → {destination}...")
            
            # If destination is a directory, copy into it
            if os.path.isdir(destination):
                result = shutil.copy2(source, destination)
            else:
                # Ensure destination directory exists
                dest_dir = os.path.dirname(destination)
                if dest_dir and not os.path.exists(dest_dir):
                    os.makedirs(dest_dir, exist_ok=True)
                result = shutil.copy2(source, destination)
            
            print(f"✅ File copied to: {result}")
            return True
            
        except PermissionError:
            print(f"❌ Permission denied: Cannot copy file")
            return False
        except Exception as e:
            print(f"❌ Failed to copy file: {e}")
            traceback.print_exc()
            return False
    
    def delete_file(self, path: str, permanent: bool = False) -> bool:
        """
        Delete a file or move it to recycle bin.
        
        Args:
            path: Path to the file to delete
            permanent: If True, permanently delete. If False, move to recycle bin.
            
        Returns:
            True if successful, False otherwise
        """
        try:
            # Validate file exists
            if not os.path.exists(path):
                print(f"❌ File not found: {path}")
                return False
            
            # Safety checks
            if self._is_protected_path(path):
                return False
            
            # Request confirmation
            action = "Permanently delete" if permanent else "Delete (to recycle bin)"
            if not self._confirm_action(f"{action}: {path}"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"🗑️ Deleting file: {path}...")
            
            if permanent:
                # Permanently delete
                if os.path.isdir(path):
                    import shutil
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                print(f"✅ File permanently deleted: {path}")
            else:
                # Try to move to recycle bin using send2trash if available
                try:
                    from send2trash import send2trash
                    send2trash(path)
                    print(f"✅ File moved to recycle bin: {path}")
                except ImportError:
                    # Fallback to permanent delete if send2trash not available
                    print("⚠️ send2trash not available, permanently deleting...")
                    if os.path.isdir(path):
                        import shutil
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
                    print(f"✅ File permanently deleted: {path}")
            
            return True
            
        except PermissionError:
            print(f"❌ Permission denied: Cannot delete file")
            return False
        except Exception as e:
            print(f"❌ Failed to delete file: {e}")
            traceback.print_exc()
            return False
    
    def organize_files(self, directory: str, strategy: str = "type") -> bool:
        """
        Organize files in a directory according to a strategy.
        
        Args:
            directory: Directory containing files to organize
            strategy: Organization strategy ("type", "date", "name")
                     - "type": Organize by file extension
                     - "date": Organize by modification date (year/month)
                     - "name": Organize by first letter of filename
            
        Returns:
            True if successful, False otherwise
        """
        try:
            import shutil
            from datetime import datetime
            
            # Validate directory exists
            if not os.path.exists(directory):
                print(f"❌ Directory not found: {directory}")
                return False
            
            if not os.path.isdir(directory):
                print(f"❌ Path is not a directory: {directory}")
                return False
            
            # Safety check
            if self._is_protected_path(directory):
                return False
            
            # Request confirmation
            if not self._confirm_action(f"Organize files in {directory} by {strategy}"):
                print("❌ Action cancelled by user")
                return False
            
            print(f"📂 Organizing files in: {directory}")
            print(f"   Strategy: {strategy}")
            
            # Get all files in directory (not subdirectories)
            files = [f for f in os.listdir(directory) if os.path.isfile(os.path.join(directory, f))]
            
            if not files:
                print("⚠️ No files found to organize")
                return True
            
            print(f"   Found {len(files)} files to organize")
            
            moved_count = 0
            
            for filename in files:
                source_path = os.path.join(directory, filename)
                
                # Determine target folder based on strategy
                if strategy == "type":
                    # Organize by file extension
                    ext = os.path.splitext(filename)[1].lower()
                    if ext:
                        folder_name = ext[1:]  # Remove the dot
                    else:
                        folder_name = "no_extension"
                    
                elif strategy == "date":
                    # Organize by modification date (year/month)
                    mod_time = os.path.getmtime(source_path)
                    date = datetime.fromtimestamp(mod_time)
                    folder_name = f"{date.year}/{date.strftime('%m_%B')}"
                    
                elif strategy == "name":
                    # Organize by first letter
                    first_char = filename[0].upper()
                    if first_char.isalpha():
                        folder_name = first_char
                    elif first_char.isdigit():
                        folder_name = "0-9"
                    else:
                        folder_name = "Other"
                    
                else:
                    print(f"❌ Unknown strategy: {strategy}")
                    print(f"   Supported: type, date, name")
                    return False
                
                # Create target folder
                target_folder = os.path.join(directory, folder_name)
                os.makedirs(target_folder, exist_ok=True)
                
                # Move file
                target_path = os.path.join(target_folder, filename)
                
                # Handle duplicate filenames
                if os.path.exists(target_path):
                    base, ext = os.path.splitext(filename)
                    counter = 1
                    while os.path.exists(target_path):
                        new_filename = f"{base}_{counter}{ext}"
                        target_path = os.path.join(target_folder, new_filename)
                        counter += 1
                
                shutil.move(source_path, target_path)
                moved_count += 1
            
            print(f"✅ Organized {moved_count} files successfully")
            return True
            
        except PermissionError:
            print(f"❌ Permission denied: Cannot organize files")
            return False
        except Exception as e:
            print(f"❌ Failed to organize files: {e}")
            traceback.print_exc()
            return False
    
    def search_files(self, pattern: str, directory: str = ".", recursive: bool = True) -> List[str]:
        """
        Search for files matching a glob pattern.
        
        Args:
            pattern: Glob pattern to match (e.g., "*.txt", "**/*.py")
            directory: Directory to search in (default: current directory)
            recursive: Whether to search recursively in subdirectories
            
        Returns:
            List of matching file paths
        """
        try:
            import glob
            
            # Validate directory exists
            if not os.path.exists(directory):
                print(f"❌ Directory not found: {directory}")
                return []
            
            print(f"🔍 Searching for files matching: {pattern}")
            print(f"   Directory: {directory}")
            print(f"   Recursive: {recursive}")
            
            # Build search pattern
            if recursive and not pattern.startswith("**"):
                search_pattern = os.path.join(directory, "**", pattern)
            else:
                search_pattern = os.path.join(directory, pattern)
            
            # Search for files
            matches = glob.glob(search_pattern, recursive=recursive)
            
            # Filter out directories, keep only files
            file_matches = [f for f in matches if os.path.isfile(f)]
            
            print(f"✅ Found {len(file_matches)} matching files")
            
            # Print first 10 matches as preview
            if file_matches:
                print("   Preview:")
                for i, match in enumerate(file_matches[:10]):
                    print(f"   {i+1}. {match}")
                if len(file_matches) > 10:
                    print(f"   ... and {len(file_matches) - 10} more")
            
            return file_matches
            
        except Exception as e:
            print(f"❌ File search failed: {e}")
            traceback.print_exc()
            return []


class AutomationAgent:
    """
    Main Automation Agent class that coordinates all automation capabilities.
    Implements screen capture, desktop control, system control, and file management with automatic Vision agent integration.
    """
    
    def __init__(self, vision_agent=None):
        """
        Initialize Automation Agent.
        
        Args:
            vision_agent: Optional VisionAgent instance for automatic image analysis
        """
        self.screen_capture = ScreenCapture()
        self.desktop_control = DesktopControl()
        self.system_control = SystemControl()
        self.file_manager = FileManager()
        self.vision_agent = vision_agent
        print("🤖 Automation Agent initialized")
    
    def capture_and_analyze(self, 
                           capture_type: str = "screen",
                           analysis_prompt: str = "What do you see in this image?",
                           **capture_kwargs) -> Tuple[Optional[str], Optional[str]]:
        """
        Capture screenshot and automatically analyze with Vision agent.
        
        Args:
            capture_type: Type of capture ("screen", "region", "window")
            analysis_prompt: Prompt for Vision agent analysis
            **capture_kwargs: Additional arguments for capture method
            
        Returns:
            Tuple of (screenshot_path, analysis_result)
        """
        # Capture screenshot
        screenshot_path = None
        
        if capture_type == "screen":
            screenshot_path = self.screen_capture.capture_screen(**capture_kwargs)
        elif capture_type == "region":
            screenshot_path = self.screen_capture.capture_region(**capture_kwargs)
        elif capture_type == "window":
            screenshot_path = self.screen_capture.capture_window(**capture_kwargs)
        else:
            print(f"❌ Unknown capture type: {capture_type}")
            return None, None
        
        if not screenshot_path:
            return None, None
        
        # Analyze with Vision agent if available
        analysis_result = None
        if self.vision_agent:
            print(f"👁️ Analyzing screenshot with Vision agent...")
            analysis_result = self.vision_agent.analyze(analysis_prompt, screenshot_path)
        else:
            print("⚠️ Vision agent not available. Skipping analysis.")
        
        return screenshot_path, analysis_result
    
    def set_vision_agent(self, vision_agent):
        """
        Set or update the Vision agent for automatic analysis.
        
        Args:
            vision_agent: VisionAgent instance
        """
        self.vision_agent = vision_agent
        print("✅ Vision agent connected to Automation Agent")
    
    def organize_images(self, directory: str, strategy: str = "content", dry_run: bool = False) -> bool:
        """
        Organize images in a directory using Vision agent for content-based naming.
        
        Args:
            directory: Directory containing images to organize
            strategy: Organization strategy:
                     - "content": Rename based on image content analysis (requires Vision agent)
                     - "type": Organize by file type (uses FileManager)
                     - "date": Organize by date (uses FileManager)
            dry_run: If True, show what would be done without actually renaming files
            
        Returns:
            True if successful, False otherwise
        """
        try:
            import shutil
            from datetime import datetime
            
            # Validate directory exists
            if not os.path.exists(directory):
                print(f"❌ Directory not found: {directory}")
                return False
            
            if not os.path.isdir(directory):
                print(f"❌ Path is not a directory: {directory}")
                return False
            
            # For non-content strategies, delegate to FileManager
            if strategy in ["type", "date"]:
                print(f"📂 Using FileManager for '{strategy}' organization...")
                return self.file_manager.organize_files(directory, strategy)
            
            # Content-based organization requires Vision agent
            if strategy == "content":
                if not self.vision_agent:
                    print("❌ Vision agent required for content-based organization")
                    print("   Use strategy='type' or 'date' for organization without Vision")
                    return False
                
                # Request confirmation
                if self.file_manager.require_confirmation and not dry_run and not HEADLESS_MODE:
                    print(f"⚠️ Confirmation required: Organize images in {directory} using content analysis")
                    try:
                        response = input("Proceed? (y/n): ").strip().lower()
                    except (EOFError, OSError):
                        response = 'y'
                    if response not in ['y', 'yes']:
                        print("❌ Action cancelled by user")
                        return False
                
                print(f"🖼️ Organizing images in: {directory}")
                print(f"   Strategy: content-based naming with Vision analysis")
                if dry_run:
                    print(f"   DRY RUN MODE - No files will be modified")
                
                # Supported image extensions
                image_extensions = ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff']
                
                # Get all image files in directory
                image_files = []
                for filename in os.listdir(directory):
                    file_path = os.path.join(directory, filename)
                    if os.path.isfile(file_path):
                        ext = os.path.splitext(filename)[1].lower()
                        if ext in image_extensions:
                            image_files.append(filename)
                
                if not image_files:
                    print("⚠️ No image files found to organize")
                    return True
                
                print(f"   Found {len(image_files)} image files to process")
                
                renamed_count = 0
                skipped_count = 0
                
                for i, filename in enumerate(image_files, 1):
                    source_path = os.path.join(directory, filename)
                    ext = os.path.splitext(filename)[1].lower()
                    
                    print(f"\n[{i}/{len(image_files)}] Processing: {filename}")
                    
                    try:
                        # Generate content-based filename using Vision agent
                        new_name = self.vision_agent.generate_filename_from_content(source_path)
                        
                        # Add extension
                        new_filename = f"{new_name}{ext}"
                        new_path = os.path.join(directory, new_filename)
                        
                        # Handle duplicate filenames
                        if os.path.exists(new_path) and new_path != source_path:
                            counter = 1
                            while os.path.exists(new_path):
                                new_filename = f"{new_name}_{counter}{ext}"
                                new_path = os.path.join(directory, new_filename)
                                counter += 1
                        
                        # Skip if filename would be the same
                        if new_path == source_path:
                            print(f"   ⏭️ Skipping (filename unchanged)")
                            skipped_count += 1
                            continue
                        
                        if dry_run:
                            print(f"   Would rename to: {new_filename}")
                            renamed_count += 1
                        else:
                            # Rename the file
                            os.rename(source_path, new_path)
                            print(f"   ✅ Renamed to: {new_filename}")
                            renamed_count += 1
                    
                    except Exception as e:
                        print(f"   ❌ Failed to process: {e}")
                        skipped_count += 1
                        continue
                
                print(f"\n{'[DRY RUN] ' if dry_run else ''}✅ Organization complete:")
                print(f"   Renamed: {renamed_count}")
                print(f"   Skipped: {skipped_count}")
                
                return True
            
            else:
                print(f"❌ Unknown strategy: {strategy}")
                print(f"   Supported: content, type, date")
                return False
        
        except Exception as e:
            print(f"❌ Failed to organize images: {e}")
            traceback.print_exc()
            return False
    
    def execute_command(self, command: str, shell: str = "powershell") -> Dict[str, Any]:
        """Execute a command in the specified shell."""
        if shell.lower() == "powershell":
            return self.execute_powershell(command)
        else:
            return {
                "success": False,
                "error": f"Unsupported shell: {shell}",
                "output": ""
            }
    
    def run_powershell(self, command: str) -> Dict[str, Any]:
        """Run a PowerShell command (alias for execute_powershell)."""
        return self.execute_powershell(command)
    
    def execute_powershell(self, command: str) -> Dict[str, Any]:
        """Execute a PowerShell command."""
        try:
            result = subprocess.run(
                ["powershell", "-Command", command],
                capture_output=True,
                text=True,
                timeout=30
            )
            return {
                "success": result.returncode == 0,
                "output": result.stdout,
                "error": result.stderr
            }
        except Exception as e:
            return {
                "success": False,
                "output": "",
                "error": str(e)
            }
    
    def take_screenshot(self, save_path: str = None) -> str:
        """Take a screenshot (alias for capture_screen)."""
        return self.screen_capture.capture_screen(save_path=save_path)

    # ==================== Additional Methods for Test Compatibility ====================
    
    def execute_command(self, command: str, shell: str = "powershell") -> Dict[str, Any]:
        """
        Run system command.
        
        Args:
            command: Command to execute
            shell: Shell to use (powershell, cmd, bash)
        
        Returns:
            Execution result dictionary
        """
        try:
            if shell.lower() == "powershell":
                return self.execute_powershell(command)
            else:
                # Fallback to powershell
                return self.execute_powershell(command)
        except Exception as e:
            log_error(e, context={"method": "execute_command"})
            return {"success": False, "error": str(e)}
    
    def run_powershell(self, script: str) -> Dict[str, Any]:
        """
        Execute PowerShell script (alias for execute_powershell).
        
        Args:
            script: PowerShell script to run
        
        Returns:
            Execution result
        """
        return self.execute_powershell(script)
    
    def take_screenshot(self, save_path: str = None) -> str:
        """
        Capture screen screenshot.
        
        Args:
            save_path: Optional path to save screenshot
        
        Returns:
            Path to saved screenshot
        """
        try:
            import pyautogui
            from datetime import datetime
            
            if not save_path:
                save_path = f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
            
            screenshot = pyautogui.screenshot()
            screenshot.save(save_path)
            log_info(f"Screenshot saved to: {save_path}")
            return save_path
        except Exception as e:
            log_error(e, context={"method": "take_screenshot"})
            return ""
    
    def get_status(self) -> Dict[str, Any]:
        """
        Get automation agent status.
        
        Returns:
            Dictionary with status information
        """
        return {
            "screen_capture": "available",
            "desktop_control": "available",
            "system_control": "available",
            "file_manager": "available",
            "vision_integration": "available" if self.vision_agent else "not_connected"
        }
