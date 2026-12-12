"""
TEST SINGLE CLICK - Click once at exact position
Test to verify cursor moves to correct position and clicks
"""

import argparse
import time
from pynput.mouse import Controller, Button

def test_click(x, y, verbose=True):
    """Click at exact position once"""
    mouse = Controller()
    
    print("\n" + "="*70)
    print("🖱️  TEST SINGLE CLICK")
    print("="*70)
    
    # Get current position
    current_x, current_y = mouse.position
    print(f"\nCurrent cursor: ({current_x}, {current_y})")
    print(f"Will click at: ({x}, {y})")
    
    print("\n⏳ Waiting 2 seconds before clicking...")
    print("   (Position your Retry button so you can see the click!)\n")
    
    time.sleep(2)
    
    print(f"🖱️  Moving to ({x}, {y})...")
    mouse.position = (x, y)
    
    time.sleep(0.5)
    print(f"   Position confirmed: {mouse.position}")
    
    print(f"\n🖱️  CLICKING NOW!")
    mouse.click(Button.left, 1)
    
    time.sleep(0.3)
    
    # Get final position
    final_x, final_y = mouse.position
    print(f"\nFinal cursor position: ({final_x}, {final_y})")
    
    print("="*70)
    print("✅ CLICK EXECUTED!")
    print("="*70)
    print("\n❓ Did the Retry button get clicked?")
    print("   - If YES: Use position ({}, {}) for final automation".format(x, y))
    print("   - If NO: Run find_position.py again and get correct coordinates\n")


def main():
    parser = argparse.ArgumentParser(description='Test single click at position')
    parser.add_argument('--x', type=int, required=True, help='X coordinate')
    parser.add_argument('--y', type=int, required=True, help='Y coordinate')
    parser.add_argument('--verbose', action='store_true', help='Verbose output')
    
    args = parser.parse_args()
    test_click(args.x, args.y, args.verbose)


if __name__ == '__main__':
    main()
