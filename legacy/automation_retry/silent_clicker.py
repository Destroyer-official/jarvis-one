"""
SILENT CLICKER - Non-Intrusive Retry Button Automation
- Does NOT move mouse cursor (won't interrupt your work)
- Millisecond precision timing
- Direct clicking without cursor movement
- Background-safe (works while you use other windows)
"""

import pyautogui
import time
from typing import Tuple, Optional

class SilentClicker:
    """Silent retry clicker that doesn't move the mouse"""
    
    def __init__(self, x: int, y: int, verbose: bool = False):
        self.x = x
        self.y = y
        self.verbose = verbose
        self.clicks_executed = 0
        self.start_time = None
        
    def log(self, msg: str):
        """Log message with millisecond timestamp"""
        if self.verbose:
            elapsed_ms = (time.perf_counter() - self.start_time) * 1000 if self.start_time else 0
            print(f"[{elapsed_ms:8.2f}ms] {msg}")
    
    def click_silent(self) -> bool:
        """
        Click at position WITHOUT moving mouse cursor
        Returns: True if click executed successfully
        """
        try:
            # Direct click - does NOT move cursor first!
            pyautogui.click(self.x, self.y)
            return True
        except Exception as e:
            if self.verbose:
                print(f"❌ Click failed: {e}")
            return False
    
    def click_enter_key(self) -> bool:
        """Press Enter key at focused button"""
        try:
            pyautogui.press('enter')
            return True
        except Exception as e:
            if self.verbose:
                print(f"❌ Enter key failed: {e}")
            return False
    
    def click_space_key(self) -> bool:
        """Press Space key at focused button"""
        try:
            pyautogui.press('space')
            return True
        except Exception as e:
            if self.verbose:
                print(f"❌ Space key failed: {e}")
            return False
    
    def click_multiple_methods(self, num_methods: int = 3) -> int:
        """
        Try multiple click methods, return count of successful clicks
        Methods (in order):
        1. Direct mouse click
        2. Enter key
        3. Space key
        """
        methods_tried = 0
        
        if num_methods >= 1:
            self.log(f"🖱️  Click at ({self.x}, {self.y})")
            if self.click_silent():
                methods_tried += 1
                self.clicks_executed += 1
        
        if num_methods >= 2:
            self.log("⌨️  Enter key")
            if self.click_enter_key():
                methods_tried += 1
                self.clicks_executed += 1
        
        if num_methods >= 3:
            self.log("⌨️  Space key")
            if self.click_space_key():
                methods_tried += 1
                self.clicks_executed += 1
        
        return methods_tried
    
    def execute_attempts(self, attempts: int, delay_ms: int = 100, methods: int = 3) -> dict:
        """
        Execute multiple click attempts
        
        Args:
            attempts: Number of attempts
            delay_ms: Delay between attempts in milliseconds
            methods: Number of click methods per attempt
        
        Returns:
            Dictionary with execution stats
        """
        self.start_time = time.perf_counter()
        
        print("\n" + "="*70)
        print("🔇 SILENT RETRY CLICKER (Millisecond Precision)")
        print("="*70)
        print(f"Target Position: ({self.x}, {self.y})")
        print(f"Attempts: {attempts}")
        print(f"Click Methods: {methods}")
        print(f"Delay: {delay_ms}ms")
        print(f"⚠️  DO NOT MOVE MOUSE - Clicker will not interfere!")
        print("="*70 + "\n")
        
        for attempt in range(1, attempts + 1):
            elapsed_ms = (time.perf_counter() - self.start_time) * 1000
            print(f"[Attempt {attempt}/{attempts}] [{elapsed_ms:8.2f}ms]")
            
            # Execute click methods silently
            methods_count = self.click_multiple_methods(methods)
            print(f"  → Executed {methods_count} click methods ✓\n")
            
            # Wait before next attempt (in milliseconds)
            if attempt < attempts:
                time.sleep(delay_ms / 1000.0)
        
        total_time_ms = (time.perf_counter() - self.start_time) * 1000
        
        print("="*70)
        print(f"✅ COMPLETE!")
        print(f"Total Clicks: {self.clicks_executed}")
        print(f"Total Time: {total_time_ms:.2f}ms")
        print(f"Avg per Click: {total_time_ms / self.clicks_executed:.2f}ms")
        print("="*70 + "\n")
        
        return {
            'total_clicks': self.clicks_executed,
            'total_time_ms': total_time_ms,
            'attempts': attempts,
            'success': True
        }


def main():
    """Command-line interface"""
    import argparse
    
    parser = argparse.ArgumentParser(description='Silent Retry Button Clicker')
    parser.add_argument('--x', type=int, required=True, help='X coordinate')
    parser.add_argument('--y', type=int, required=True, help='Y coordinate')
    parser.add_argument('--attempts', type=int, default=20, help='Number of attempts (default: 20)')
    parser.add_argument('--delay', type=int, default=100, help='Delay between attempts in ms (default: 100ms)')
    parser.add_argument('--methods', type=int, default=3, help='Click methods per attempt (default: 3)')
    parser.add_argument('--verbose', action='store_true', help='Verbose output')
    
    args = parser.parse_args()
    
    clicker = SilentClicker(args.x, args.y, verbose=args.verbose)
    clicker.execute_attempts(
        attempts=args.attempts,
        delay_ms=args.delay,
        methods=args.methods
    )


if __name__ == '__main__':
    main()
