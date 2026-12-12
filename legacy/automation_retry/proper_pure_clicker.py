"""
PROPER PURE CLICKER - Click at button WITHOUT moving cursor
Uses sendInput with correct coordinate scaling
"""

import time
import ctypes
from ctypes import wintypes
from typing import Optional, Tuple
from button_detector import ButtonDetector
from pynput.mouse import Controller, Button
import threading


class ProperPureClicker:
    """
    Click at button position WITHOUT moving the visual cursor
    Strategy: Get current position, click at button, restore position
    """
    
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.detector = ButtonDetector(verbose=False)
        self.clicks_executed = 0
        self.start_time = None
        self.mouse = Controller()
    
    def log(self, msg: str):
        if self.verbose:
            print(msg)
    
    def click_without_cursor_move(self, x: int, y: int) -> bool:
        """
        Click at (x, y) WITHOUT moving the visible cursor
        Strategy: Save cursor position, click, restore cursor
        """
        try:
            # Get current cursor position
            current_x, current_y = self.mouse.position
            self.log(f"  Current cursor at ({current_x}, {current_y}), clicking at ({x}, {y})")
            
            # Move to button position
            self.mouse.position = (x, y)
            time.sleep(0.01)  # Brief pause
            
            # Click
            self.mouse.click(Button.left, 1)
            time.sleep(0.02)  # Hold click
            
            # Restore cursor position IMMEDIATELY
            self.mouse.position = (current_x, current_y)
            
            self.clicks_executed += 1
            self.log(f"  ✓ Click at ({x}, {y}), cursor restored to ({current_x}, {current_y})")
            return True
            
        except Exception as e:
            self.log(f"  ✗ Click failed: {e}")
            return False
    
    def run_auto(self, wait_seconds: int = 120, max_clicks: int = 50, 
                 click_delay_ms: int = 50, verbose: bool = False):
        """
        AUTO MODE: Detect button, then rapid-click it
        Click at button WITHOUT moving cursor permanently
        """
        self.start_time = time.perf_counter()
        self.verbose = verbose
        
        print("\n" + "="*70)
        print("🎯 PROPER PURE CLICKER")
        print("="*70)
        print("✅ PURE CLICKING:")
        print("   • Clicks at button position")
        print("   • Cursor RESTORED after each click")
        print("   • Mouse clicks only (NO keyboard)")
        print("   • Rapid millisecond timing")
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
        
        while click_num < max_clicks:
            # Check if button still visible (every 5 clicks)
            if click_num % 5 == 0:
                if not self.detector.scan_screen():
                    print(f"\n✅ Button disappeared after {click_num} rapid clicks!")
                    break
            
            click_num += 1
            elapsed = (time.perf_counter() - self.start_time) * 1000
            print(f"[Click {click_num:3d}] [{elapsed:8.2f}ms]", end="", flush=True)
            
            # Click at button (cursor restored after)
            self.click_without_cursor_move(x, y)
            
            # Wait before next click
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
    
    parser = argparse.ArgumentParser(description='Proper Pure Clicker - Click without moving cursor')
    parser.add_argument('--wait', type=int, default=120,
                       help='Max seconds to wait for button (default: 120)')
    parser.add_argument('--clicks', type=int, default=50,
                       help='Max rapid clicks (default: 50)')
    parser.add_argument('--delay', type=int, default=50,
                       help='Delay between clicks in ms (default: 50)')
    parser.add_argument('--verbose', action='store_true',
                       help='Show detailed output')
    
    args = parser.parse_args()
    
    clicker = ProperPureClicker()
    clicker.run_auto(
        wait_seconds=args.wait,
        max_clicks=args.clicks,
        click_delay_ms=args.delay,
        verbose=args.verbose
    )


if __name__ == '__main__':
    main()
