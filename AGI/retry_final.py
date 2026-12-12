"""
FINAL SOLUTION: Interactive Retry Button Clicker
1. User hovers over the Retry button
2. System automatically detects and remembers the position
3. Clicks it repeatedly with all methods
"""

import pyautogui
import time
import logging
from collections import deque

logging.basicConfig(level=logging.INFO, format='%(message)s')
logger = logging.getLogger(__name__)

# Store position history
position_history = deque(maxlen=100)


def capture_hover_position(duration_seconds=15):
    """Capture where user hovers mouse - finds button automatically."""
    
    logger.info("\n" + "="*70)
    logger.info("🎯 HOVER DETECTION MODE")
    logger.info("="*70)
    logger.info(f"\n⏱️  Duration: {duration_seconds} seconds")
    logger.info("\n📌 INSTRUCTIONS:")
    logger.info("   1. Hover your mouse DIRECTLY OVER the Retry button")
    logger.info("   2. Keep it there for 2-3 seconds")
    logger.info("   3. Don't move it away")
    logger.info("   4. Program will auto-detect the position")
    logger.info("\n⏰ Starting in 3 seconds...")
    time.sleep(3)
    
    start_time = time.time()
    positions = []
    
    logger.info("\n👆 HOVERING... (move to Retry button now)\n")
    
    try:
        while (time.time() - start_time) < duration_seconds:
            x, y = pyautogui.position()
            positions.append((x, y))
            
            # Show every 20 updates (less spam)
            if len(positions) % 20 == 0:
                logger.info(f"   Tracking: X={x:4d}, Y={y:4d}  ({len(positions)} samples)")
            
            time.sleep(0.05)
            
    except KeyboardInterrupt:
        logger.info("\n⏹️  Stopped by user")
    
    logger.info(f"\n✓ Captured {len(positions)} position samples")
    
    if positions:
        # Find the position that stayed most stable (least movement)
        # Group consecutive similar positions
        groups = []
        current_group = [positions[0]]
        
        for pos in positions[1:]:
            last_x, last_y = current_group[-1]
            new_x, new_y = pos
            
            # If same position (within 5px), add to group
            if abs(new_x - last_x) <= 5 and abs(new_y - last_y) <= 5:
                current_group.append(pos)
            else:
                if len(current_group) > 5:  # Only keep stable groups
                    groups.append(current_group)
                current_group = [pos]
        
        if len(current_group) > 5:
            groups.append(current_group)
        
        if groups:
            # Find largest stable group
            largest_group = max(groups, key=len)
            avg_x = sum(x for x, y in largest_group) // len(largest_group)
            avg_y = sum(y for x, y in largest_group) // len(largest_group)
            
            logger.info(f"\n✅ DETECTED RETRY BUTTON POSITION:")
            logger.info(f"   X: {avg_x}")
            logger.info(f"   Y: {avg_y}")
            logger.info(f"   Confidence: {len(largest_group)} stable samples")
            
            return (avg_x, avg_y)
    
    logger.warning("\n✗ Could not detect position. Try hovering longer.")
    return None


def click_position(x, y, attempts=5, delay=1.5):
    """Click position with ALL methods multiple times."""
    
    logger.info("\n" + "="*70)
    logger.info(f"🎯 CLICKING POSITION: X={x}, Y={y}")
    logger.info("="*70)
    
    click_methods = [
        ("Mouse Click", lambda: pyautogui.click(x, y)),
        ("Move + Click", lambda: (pyautogui.moveTo(x, y, 0.2), pyautogui.click())),
        ("Double Click", lambda: pyautogui.doubleClick(x, y, interval=0.1)),
        ("Mouse Down/Up", lambda: (pyautogui.mouseDown(x, y), time.sleep(0.05), pyautogui.mouseUp())),
        ("Space Key", lambda: (pyautogui.moveTo(x, y), time.sleep(0.1), pyautogui.press('space'))),
        ("Enter Key", lambda: (pyautogui.moveTo(x, y), time.sleep(0.1), pyautogui.press('return'))),
    ]
    
    total_clicks = 0
    
    time.sleep(2)  # Preparation time
    
    for attempt in range(attempts):
        logger.info(f"\n[ATTEMPT {attempt+1}/{attempts}]")
        
        for method_name, click_func in click_methods:
            try:
                click_func()
                logger.info(f"  ✓ {method_name}")
                total_clicks += 1
                time.sleep(0.2)
            except Exception as e:
                logger.debug(f"  ✗ {method_name}: {e}")
        
        if attempt < attempts - 1:
            logger.info(f"\n⏱️  Waiting {delay}s before next attempt...")
            time.sleep(delay)
    
    logger.info("\n" + "="*70)
    logger.info(f"✅ COMPLETED: {total_clicks} successful clicks with {attempts} attempts")
    logger.info("="*70 + "\n")
    
    return total_clicks


def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Final Retry Button Solution")
    parser.add_argument("--hover", action="store_true", help="Enable hover detection mode")
    parser.add_argument("--x", type=int, help="Manual X coordinate")
    parser.add_argument("--y", type=int, help="Manual Y coordinate")
    parser.add_argument("--attempts", type=int, default=5, help="Number of click attempts")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between attempts")
    
    args = parser.parse_args()
    
    target = None
    
    if args.hover:
        # Interactive hover mode
        target = capture_hover_position(15)
    elif args.x and args.y:
        # Manual coordinates
        logger.info(f"\n📍 Using manual coordinates: ({args.x}, {args.y})")
        target = (args.x, args.y)
    else:
        # Default: show help
        logger.error("❌ Please specify how to find the button:")
        logger.info("\nOption 1 - Hover Detection (RECOMMENDED):")
        logger.info("   python find_retry_final.py --hover --attempts 5")
        logger.info("\nOption 2 - Manual Coordinates:")
        logger.info("   python find_retry_final.py --x 1850 --y 950 --attempts 5")
        return
    
    if target:
        click_position(target[0], target[1], args.attempts, args.delay)
    else:
        logger.error("\n✗ Could not determine click position")


if __name__ == "__main__":
    main()
