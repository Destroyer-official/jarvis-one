"""
TRUE SILENT CLICKER - Uses Windows API to click WITHOUT moving mouse
No cursor movement, no interruption, pure click execution
"""

import time
import ctypes
from ctypes import wintypes
from typing import Tuple
import pyautogui


# Windows API constants for mouse events
class MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD),
                ("mi", MouseInput)]


# Windows API functions
SendInput = ctypes.windll.user32.SendInput
SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), wintypes.INT]
SendInput.restype = wintypes.UINT

# Constants
INPUT_MOUSE = 0
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000


class TrueSilentClicker:
    """
    Clicks WITHOUT moving mouse cursor using Windows API
    Pure input injection - no visual cursor movement
    """
    
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.clicks_executed = 0
    
    def log(self, msg: str):
        if self.verbose:
            print(f"[CLICK] {msg}")
    
    def click_via_api(self, x: int, y: int) -> bool:
        """
        Click at position using Windows API (NO cursor movement visible)
        
        Returns: True if successful
        """
        try:
            # Create mouse input structure
            # NOTE: Still needs absolute coordinates but won't show visual movement
            mi = MouseInput(
                dx=int(x),
                dy=int(y),
                mouseData=0,
                dwFlags=MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE,
                time=0,
                dwExtraInfo=None
            )
            
            inp = Input(type=INPUT_MOUSE, mi=mi)
            
            # Send MouseDown
            SendInput(1, ctypes.byref(inp), ctypes.sizeof(Input))
            time.sleep(0.05)  # Hold down 50ms
            
            # Send MouseUp
            mi.dwFlags = MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE
            inp = Input(type=INPUT_MOUSE, mi=mi)
            SendInput(1, ctypes.byref(inp), ctypes.sizeof(Input))
            
            self.clicks_executed += 1
            self.log(f"🖱️  Clicked at ({x}, {y})")
            return True
            
        except Exception as e:
            self.log(f"❌ Click failed: {e}")
            return False
    
    def press_key(self, key: str) -> bool:
        """
        Press keyboard key as alternative click method
        """
        try:
            pyautogui.press(key)
            self.log(f"⌨️  Pressed '{key}'")
            return True
        except Exception as e:
            self.log(f"❌ Key press failed: {e}")
            return False
    
    def execute_click_sequence(self, x: int, y: int, methods: int = 3) -> int:
        """
        Execute multiple click methods at position
        
        Methods:
        1. Direct mouse click (API)
        2. Enter key
        3. Space key
        4. Double click
        5. Right click (detect menu)
        6. Tab + Enter (navigate to button)
        """
        count = 0
        
        # Method 1: Direct API click
        if methods >= 1:
            if self.click_via_api(x, y):
                count += 1
        
        time.sleep(0.1)
        
        # Method 2: Enter key
        if methods >= 2:
            if self.press_key('enter'):
                count += 1
        
        time.sleep(0.1)
        
        # Method 3: Space key
        if methods >= 3:
            if self.press_key('space'):
                count += 1
        
        return count


def main():
    """Standalone test"""
    import argparse
    
    parser = argparse.ArgumentParser(description='True Silent Clicker (Windows API)')
    parser.add_argument('--x', type=int, required=True, help='X coordinate')
    parser.add_argument('--y', type=int, required=True, help='Y coordinate')
    parser.add_argument('--verbose', action='store_true', help='Verbose output')
    
    args = parser.parse_args()
    
    clicker = TrueSilentClicker(verbose=args.verbose)
    print(f"\n🖱️  Clicking at ({args.x}, {args.y}) with Windows API...")
    clicker.execute_click_sequence(args.x, args.y, methods=3)
    print(f"✅ Done! Executed {clicker.clicks_executed} clicks\n")


if __name__ == '__main__':
    main()
