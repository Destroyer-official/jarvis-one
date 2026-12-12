"""
MOUSE TRACKER - Find exact cursor position
Move your cursor to the Retry button and this will show you the exact coordinates
"""

import pyautogui
import time
from PIL import Image, ImageDraw

print("\n" + "="*70)
print("🖱️  MOUSE POSITION TRACKER")
print("="*70)
print("\n📍 INSTRUCTIONS:")
print("   1. Move your mouse to the RETRY button")
print("   2. When positioned correctly, press Ctrl+C to stop")
print("   3. The script will show you the EXACT coordinates")
print("\n⏱️  Starting tracker (press Ctrl+C when ready)...")
print("\n" + "="*70)

try:
    while True:
        x, y = pyautogui.position()
        print(f"\r📍 Cursor Position: X={x:4d}, Y={y:4d}          ", end="", flush=True)
        time.sleep(0.1)

except KeyboardInterrupt:
    x, y = pyautogui.position()
    print(f"\n\n" + "="*70)
    print(f"✅ FINAL POSITION:")
    print(f"   X = {x}")
    print(f"   Y = {y}")
    print("="*70)
    print(f"\n🎯 Use this command to click there:")
    print(f"\n   python test_single_click.py --x {x} --y {y}\n")
    print("="*70)
