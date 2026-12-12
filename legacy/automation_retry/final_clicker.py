"""
FINAL RETRY CLICKER - Click ONLY when button visible
- NO cursor movement (Windows API only)
- NO keyboard (pure mouse clicks)
- Only clicks at exact button position
- Rapid millisecond-level clicking
- STOPS when button disappears
"""

import time
import ctypes
from ctypes import wintypes
from typing import Optional, Tuple
from button_detector import ButtonDetector


# Windows API for mouse clicks (NO cursor movement)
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


SendInput = ctypes.windll.user32.SendInput
SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), wintypes.INT]
SendInput.restype = wintypes.UINT

INPUT_MOUSE = 0
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000


class FinalRetryClicker:
    """
    FINAL SOLUTION: Click ONLY when button visible
    - Windows API clicks (no cursor movement)
    - Pure mouse clicks only (no keyboard)
    - Rapid clicking at exact button position
    - Stops when button not found
    """
    
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.detector = ButtonDetector(verbose=False)
        self.clicks_executed = 0
        self.start_time = None
    
    def log(self, msg: str):
        if self.verbose:
            print(msg)
    
    def click_at_position(self, x: int, y: int) -> bool:
        """
        Click at exact position using Windows API
        NO cursor movement, NO keyboard
        Pure mouse click only
        """
        try:
            # MouseDown at position
            mi = MouseInput(
                dx=int(x),
                dy=int(y),
                mouseData=0,
                dwFlags=MOUSEEVENTF_LEFTDOWN | MOUSEEVENTF_ABSOLUTE,
                time=0,
                dwExtraInfo=None
            )
            inp = Input(type=INPUT_MOUSE, mi=mi)
            SendInput(1, ctypes.byref(inp), ctypes.sizeof(Input))
            
            # Hold for 50ms
            time.sleep(0.05)
            
            # MouseUp at same position
            mi.dwFlags = MOUSEEVENTF_LEFTUP | MOUSEEVENTF_ABSOLUTE
            inp = Input(type=INPUT_MOUSE, mi=mi)
            SendInput(1, ctypes.byref(inp), ctypes.sizeof(Input))
            
            self.clicks_executed += 1
            self.log(f"  ✓ Click at ({x}, {y})")
            return True
            
        except Exception as e:
            self.log(f"  ✗ Click failed: {e}")
            return False
    
    def run_auto(self, wait_seconds: int = 120, max_clicks: int = 50, 
                 click_delay_ms: int = 50, verbose: bool = False):
        """
        AUTO MODE: Detect button, then rapid-click it
        
        Workflow:
        1. Wait for button to appear
        2. Rapid-click at button position (millisecond delays)
        3. Stop when button disappears or max clicks reached
        
        Args:
            wait_seconds: How long to wait for button
            max_clicks: Max number of rapid clicks
            click_delay_ms: Milliseconds between clicks
            verbose: Show detailed output
        """
        self.start_time = time.perf_counter()
        self.verbose = verbose
        
        print("\n" + "="*70)
        print("🎯 FINAL RETRY CLICKER (Auto-Detect Mode)")
        print("="*70)
        print("✅ PURE CLICKING:")
        print("   • Windows API (NO cursor movement)")
        print("   • Mouse clicks only (NO keyboard)")
        print("   • Only when button visible")
        print("   • Millisecond timing")
        print("="*70 + "\n")
        
        print(f"⏳ STEP 1: Waiting for Retry button ({wait_seconds}s timeout)...\n")
        
        # Step 1: Wait for button
        button_pos = None
        wait_start = time.perf_counter()
        
        while time.perf_counter() - wait_start < wait_seconds:
            pos = self.detector.scan_screen()
            if pos:
                button_pos = pos
                break
            time.sleep(0.2)  # Check every 200ms
        
        if not button_pos:
            print("❌ No button found (timeout)\n")
            return False
        
        x, y = button_pos
        wait_time = time.perf_counter() - wait_start
        print(f"✅ BUTTON FOUND at ({x}, {y}) after {wait_time:.2f}s\n")
        
        print(f"🖱️  STEP 2: RAPID CLICKING at ({x}, {y})...\n")
        
        # Step 2: Rapid-click while button visible
        click_num = 0
        last_check = time.perf_counter()
        
        while click_num < max_clicks:
            # Check if button still visible (every 5 clicks)
            if click_num % 5 == 0:
                if not self.detector.scan_screen():
                    print(f"\n✅ Button disappeared after {click_num} rapid clicks!")
                    break
            
            click_num += 1
            elapsed = (time.perf_counter() - self.start_time) * 1000
            print(f"[Click {click_num:3d}] [{elapsed:8.2f}ms]", end="")
            
            # Click at exact button position
            self.click_at_position(x, y)
            
            # Wait before next click (rapid)
            time.sleep(click_delay_ms / 1000.0)
        
        total_time = (time.perf_counter() - self.start_time) * 1000
        
        print("\n" + "="*70)
        print(f"✅ COMPLETE!")
        print(f"Total Clicks: {self.clicks_executed}")
        print(f"Total Time: {total_time:.2f}ms")
        print(f"Avg Click Speed: {total_time/self.clicks_executed:.2f}ms per click")
        print("="*70 + "\n")
        
        return True


def main():
    import argparse
    
    parser = argparse.ArgumentParser(description='Final Retry Clicker - Pure clicking')
    parser.add_argument('--wait', type=int, default=120,
                       help='Max seconds to wait for button (default: 120)')
    parser.add_argument('--clicks', type=int, default=50,
                       help='Max rapid clicks (default: 50)')
    parser.add_argument('--delay', type=int, default=50,
                       help='Delay between clicks in ms (default: 50 = very fast)')
    parser.add_argument('--verbose', action='store_true',
                       help='Show detailed output')
    
    args = parser.parse_args()
    
    clicker = FinalRetryClicker()
    clicker.run_auto(
        wait_seconds=args.wait,
        max_clicks=args.clicks,
        click_delay_ms=args.delay,
        verbose=args.verbose
    )


if __name__ == '__main__':
    main()
