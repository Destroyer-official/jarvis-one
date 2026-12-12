"""
SMART RETRY AUTOMATION - Detect THEN Click (PROPER way)

Flow:
1. WAIT for retry button to appear on screen
2. DETECT exact position of button
3. CLICK using Windows API (no cursor movement)
4. STOP when button disappears or after success
"""

import time
import sys
from button_detector import ButtonDetector
from true_silent_clicker import TrueSilentClicker
import argparse


class SmartRetryAutomation:
    """Smart retry: detect first, then click"""
    
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.detector = ButtonDetector(verbose=verbose)
        self.clicker = TrueSilentClicker(verbose=verbose)
        self.start_time = None
    
    def log(self, msg: str):
        if self.verbose:
            print(msg)
    
    def run(self, max_wait_seconds: int = 120, max_attempts: int = 20, 
            delay_between_clicks_ms: int = 100):
        """
        Main automation loop
        
        1. Wait for button (up to max_wait_seconds)
        2. Click it (up to max_attempts times)
        3. Stop when button disappears
        """
        self.start_time = time.time()
        
        print("\n" + "="*70)
        print("🎯 SMART RETRY AUTOMATION")
        print("="*70)
        print("WORKFLOW:")
        print("  1. Wait for Retry button to appear")
        print("  2. Detect button position automatically")
        print("  3. Click using Windows API (NO mouse movement!)")
        print("  4. Stop when button disappears")
        print("="*70 + "\n")
        
        print(f"⏳ STEP 1: Waiting for retry button... (timeout: {max_wait_seconds}s)\n")
        
        # Step 1: Wait for button to appear
        button_pos = self.detector.wait_for_button(timeout_seconds=max_wait_seconds)
        
        if not button_pos:
            print("❌ Timeout! No retry button appeared.")
            return {
                'success': False,
                'reason': 'button_not_found',
                'elapsed_seconds': time.time() - self.start_time
            }
        
        x, y = button_pos
        print(f"\n✅ BUTTON FOUND at ({x}, {y})")
        print(f"   (This is the ACTUAL button position, not guessed!)\n")
        
        print(f"🖱️  STEP 2: Clicking button with Windows API...\n")
        
        # Step 2: Click the button
        attempt = 0
        last_button_pos = button_pos
        
        while attempt < max_attempts:
            attempt += 1
            
            # Check if button still exists
            current_pos = self.detector.scan_screen()
            
            if not current_pos:
                print(f"\n✅ Button disappeared! (Success or handled)")
                return {
                    'success': True,
                    'reason': 'button_disappeared',
                    'attempts': attempt,
                    'elapsed_seconds': time.time() - self.start_time
                }
            
            last_button_pos = current_pos
            elapsed = time.time() - self.start_time
            
            print(f"[Click {attempt}/{max_attempts}] [{elapsed:.2f}s]")
            
            # Execute click sequence
            click_count = self.clicker.execute_click_sequence(x, y, methods=3)
            print(f"  → Executed {click_count} click methods ✓\n")
            
            # Wait before next attempt
            if attempt < max_attempts:
                time.sleep(delay_between_clicks_ms / 1000.0)
        
        print(f"\n⚠️  Completed {max_attempts} attempts. Stopping.")
        
        return {
            'success': True,
            'reason': 'max_attempts_reached',
            'attempts': attempt,
            'elapsed_seconds': time.time() - self.start_time
        }


def main():
    parser = argparse.ArgumentParser(
        description='Smart Retry Automation - Detects then clicks'
    )
    parser.add_argument('--wait', type=int, default=120,
                       help='Max seconds to wait for button (default: 120)')
    parser.add_argument('--attempts', type=int, default=20,
                       help='Max click attempts (default: 20)')
    parser.add_argument('--delay', type=int, default=100,
                       help='Delay between clicks in ms (default: 100)')
    parser.add_argument('--verbose', action='store_true',
                       help='Verbose output')
    
    args = parser.parse_args()
    
    automation = SmartRetryAutomation(verbose=args.verbose)
    result = automation.run(
        max_wait_seconds=args.wait,
        max_attempts=args.attempts,
        delay_between_clicks_ms=args.delay
    )
    
    print("="*70)
    print("📊 RESULT:")
    print("="*70)
    print(f"Success: {result['success']}")
    print(f"Reason: {result['reason']}")
    print(f"Attempts: {result.get('attempts', 'N/A')}")
    print(f"Total Time: {result['elapsed_seconds']:.2f}s")
    print("="*70 + "\n")
    
    sys.exit(0 if result['success'] else 1)


if __name__ == '__main__':
    main()
