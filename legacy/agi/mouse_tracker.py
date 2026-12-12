"""
Real-time mouse coordinate tracker - Move mouse over retry button to find exact coordinates.
"""

import pyautogui
import time
import logging

logging.basicConfig(level=logging.INFO, format='%(message)s')
logger = logging.getLogger(__name__)


def track_mouse(duration=30):
    """Track mouse position in real-time."""
    
    logger.info("\n" + "="*70)
    logger.info("🖱️  MOUSE COORDINATE TRACKER")
    logger.info("="*70)
    logger.info(f"\n⏱️  Tracking for {duration} seconds...")
    logger.info("Move your mouse OVER the RETRY button")
    logger.info("Watch the coordinates below\n")
    logger.info("Press Ctrl+C to stop\n")
    logger.info("-"*70)
    
    start_time = time.time()
    last_logged = None
    retry_button_positions = []
    
    try:
        while (time.time() - start_time) < duration:
            x, y = pyautogui.position()
            current = (x, y)
            
            # Only log if position changed (avoid spam)
            if current != last_logged:
                last_logged = current
                
                # Check if in bottom-right area (likely retry button area)
                is_bottom_right = x > 1600 and y > 800
                marker = "👈 [RETRY AREA]" if is_bottom_right else ""
                
                logger.info(f"X: {x:4d}  Y: {y:4d}  {marker}")
                
                if is_bottom_right:
                    retry_button_positions.append((x, y))
            
            time.sleep(0.01)  # Check 100x per second
            
    except KeyboardInterrupt:
        logger.info("\n\n" + "="*70)
        logger.info("✋ STOPPED")
        logger.info("="*70)
    
    if retry_button_positions:
        logger.info(f"\n📌 Retry button area coordinates captured: {len(retry_button_positions)} samples")
        
        # Find average
        avg_x = sum(x for x, y in retry_button_positions) // len(retry_button_positions)
        avg_y = sum(y for x, y in retry_button_positions) // len(retry_button_positions)
        
        logger.info(f"\n✓ Average position: X={avg_x}, Y={avg_y}")
        logger.info(f"✓ Use this command to click there:")
        logger.info(f"\n  python retry_button_clicker_aggressive.py --x {avg_x} --y {avg_y} --count 5\n")


if __name__ == "__main__":
    import sys
    
    duration = 30
    if len(sys.argv) > 1:
        try:
            duration = int(sys.argv[1])
        except:
            pass
    
    track_mouse(duration)
