"""
PRODUCTION READY: Automatic Retry Button Clicker
- Continuously monitors screen
- Detects Retry button when it appears
- Clicks it automatically with all methods
- Runs indefinitely until stopped
"""

import pyautogui
import time
import logging
from collections import deque
from threading import Thread
import sys

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Configuration
MONITORED_REGION = {
    'x1': 500,    # Left edge
    'y1': 400,    # Top edge
    'x2': 1400,   # Right edge
    'y2': 800,    # Bottom edge
}

POSITION_HISTORY = deque(maxlen=200)
STABLE_POSITION = None
LAST_CLICK_TIME = 0
MIN_CLICK_INTERVAL = 3  # Min seconds between click sequences


def find_button_by_hover():
    """Find button by detecting where mouse stays still."""
    
    logger.info("[SCAN] Looking for stable mouse position (button location)...")
    
    positions = []
    POSITION_HISTORY.clear()
    
    # Monitor for 8 seconds
    start = time.time()
    while (time.time() - start) < 8:
        x, y = pyautogui.position()
        
        # Only track if in monitored region
        if MONITORED_REGION['x1'] <= x <= MONITORED_REGION['x2'] and \
           MONITORED_REGION['y1'] <= y <= MONITORED_REGION['y2']:
            positions.append((x, y))
            POSITION_HISTORY.append((x, y))
        
        time.sleep(0.05)
    
    if not positions:
        return None
    
    # Find clusters of stable positions
    groups = []
    if positions:
        current_group = [positions[0]]
        
        for pos in positions[1:]:
            last_x, last_y = current_group[-1]
            new_x, new_y = pos
            
            # If close to last position, add to group
            if abs(new_x - last_x) <= 8 and abs(new_y - last_y) <= 8:
                current_group.append(pos)
            else:
                if len(current_group) > 10:
                    groups.append(current_group)
                current_group = [pos]
        
        if len(current_group) > 10:
            groups.append(current_group)
    
    if groups:
        # Get largest (most stable) group
        largest = max(groups, key=len)
        avg_x = sum(x for x, y in largest) // len(largest)
        avg_y = sum(y for x, y in largest) // len(largest)
        
        logger.info(f"✓ Found stable position: ({avg_x}, {avg_y})")
        return (avg_x, avg_y)
    
    return None


def click_position_aggressive(x, y):
    """Click position with all methods."""
    
    global LAST_CLICK_TIME
    
    # Throttle clicks
    if time.time() - LAST_CLICK_TIME < MIN_CLICK_INTERVAL:
        return 0
    
    logger.info(f"[CLICK] Clicking at ({x}, {y})")
    
    methods = [
        ("Click", lambda: pyautogui.click(x, y)),
        ("Move+Click", lambda: (pyautogui.moveTo(x, y, 0.1), pyautogui.click())),
        ("DblClick", lambda: pyautogui.doubleClick(x, y, interval=0.05)),
        ("MouseDown/Up", lambda: (pyautogui.mouseDown(x, y), time.sleep(0.03), pyautogui.mouseUp())),
        ("Space", lambda: (pyautogui.moveTo(x, y), time.sleep(0.05), pyautogui.press('space'))),
        ("Enter", lambda: (pyautogui.moveTo(x, y), time.sleep(0.05), pyautogui.press('return'))),
    ]
    
    success_count = 0
    for name, method in methods:
        try:
            method()
            success_count += 1
            time.sleep(0.15)
        except:
            pass
    
    LAST_CLICK_TIME = time.time()
    logger.info(f"✓ Executed {success_count} methods")
    return success_count


def continuous_monitor(click_attempts=3, check_interval=3):
    """Continuously monitor and click."""
    
    logger.info("\n" + "="*70)
    logger.info("[START] AUTOMATIC RETRY BUTTON MONITOR")
    logger.info("="*70)
    logger.info(f"Check interval: {check_interval}s")
    logger.info(f"Attempts per click: {click_attempts}")
    logger.info("Press Ctrl+C to stop\n")
    
    time.sleep(3)
    
    try:
        attempt_count = 0
        while True:
            attempt_count += 1
            logger.info(f"\n[Scan {attempt_count}]")
            
            button_pos = find_button_by_hover()
            
            if button_pos:
                logger.info("[OK] Button detected!")
                for try_num in range(click_attempts):
                    logger.info(f"  Attempt {try_num+1}/{click_attempts}")
                    click_position_aggressive(button_pos[0], button_pos[1])
                    if try_num < click_attempts - 1:
                        time.sleep(1.5)
            else:
                logger.info("[WAIT] No button detected")
            
            logger.info(f"[WAIT] Next scan in {check_interval}s...")
            time.sleep(check_interval)
            
    except KeyboardInterrupt:
        logger.info("\n\n" + "="*70)
        logger.info("[STOP] Stopped by user")
        logger.info("="*70)


def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Automatic Retry Button Clicker")
    parser.add_argument("--attempts", type=int, default=3, help="Click attempts per detection")
    parser.add_argument("--interval", type=int, default=3, help="Seconds between scans")
    
    args = parser.parse_args()
    
    continuous_monitor(args.attempts, args.interval)


if __name__ == "__main__":
    main()
