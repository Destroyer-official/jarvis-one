"""
Simple Position Finder - Just tell us where to click
"""

import pyautogui
import time

print("\n" + "="*70)
print("SIMPLE POSITION FINDER")
print("="*70)

print("\n📍 INSTRUCTIONS:")
print("   1. Move your mouse DIRECTLY OVER the Retry button")
print("   2. Keep it perfectly still")
print("   3. Wait for this script to detect it")
print("   4. It will show you the coordinates")
print("\n⏱️  Starting in 5 seconds...")
print("   GET MOUSE READY!\n")

time.sleep(5)

positions = []
print("🎯 CAPTURING... Keep mouse still on Retry button!\n")

for i in range(20):
    x, y = pyautogui.position()
    positions.append((x, y))
    print(f"  Sample {i+1}: X={x:4d}, Y={y:4d}")
    time.sleep(0.2)

if positions:
    avg_x = sum(x for x, y in positions) // len(positions)
    avg_y = sum(y for x, y in positions) // len(positions)
    
    print("\n" + "="*70)
    print("✅ DETECTED POSITION:")
    print("="*70)
    print(f"\nX = {avg_x}")
    print(f"Y = {avg_y}")
    print("\n🎯 USE THIS COMMAND:")
    print(f"\npython retry_final.py --x {avg_x} --y {avg_y} --attempts 20\n")
    print("="*70)
