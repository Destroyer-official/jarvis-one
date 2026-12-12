"""
Quick Start Script - MONITOR & CLICK
ONLY clicks when button appears - Continuously monitors and waits
Uses the CORRECT button position you found: (1874, 862)
"""

import os
import sys

# Add current directory to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from monitor_and_click import MonitorAndClick

if __name__ == '__main__':
    print("\n" + "🎯 "*20)
    print("MONITOR & CLICK - WAITS FOR BUTTON TO APPEAR")
    print("🎯 "*20)
    print("\n✅ HOW IT WORKS:")
    print("   • 👀 Continuously monitors screen")
    print("   • ⏳ WAITS for button to appear")
    print("   • ✅ ONLY clicks when button IS VISIBLE")
    print("   • 🔄 Repeats up to 50 times")
    print("   • 🌐 Position: (1874, 862)")
    print("   • 🖱️  Cursor restored after each click")
    print("   • ⏸️  Press Ctrl+C to stop\n")
    
    monitor = MonitorAndClick(target_x=1874, target_y=862)
    monitor.monitor_and_click(max_clicks=50, check_interval=0.5)
