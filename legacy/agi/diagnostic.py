"""
Screenshot Diagnostic - Shows where we're clicking vs where button actually is
"""

import pyautogui
from PIL import Image, ImageDraw, ImageFont
import logging

logging.basicConfig(level=logging.INFO, format='%(message)s')
logger = logging.getLogger(__name__)


def create_diagnostic_screenshot():
    """Create screenshot with clickable regions marked."""
    
    logger.info("\nTaking diagnostic screenshot...")
    
    # Take screenshot
    screenshot = pyautogui.screenshot()
    screenshot.save("diagnostic_original.png")
    logger.info("✓ Saved: diagnostic_original.png")
    
    # Create marked version
    marked = screenshot.copy()
    draw = ImageDraw.Draw(marked)
    
    width, height = screenshot.size
    
    # Mark common areas where we've been clicking
    areas_clicked = [
        ("Clicked: 1919, 930", 1919, 930, (255, 0, 0)),      # First attempt
        ("Clicked: 1910, 935", 1910, 935, (0, 255, 0)),      # Second attempt  
        ("Clicked: 1425, 657", 1425, 657, (0, 0, 255)),      # Third attempt
        ("Detected: 825, 593", 825, 593, (255, 255, 0)),     # Latest detection
    ]
    
    for label, x, y, color in areas_clicked:
        radius = 40
        draw.ellipse([(x-radius, y-radius), (x+radius, y+radius)], outline=color, width=4)
        draw.line([(x-50, y), (x+50, y)], fill=color, width=2)
        draw.line([(x, y-50), (x, y+50)], fill=color, width=2)
        
        try:
            font = ImageFont.truetype("arial.ttf", 14)
        except:
            font = ImageFont.load_default()
        
        draw.text((x+60, y-20), label, fill=color, font=font)
    
    marked.save("diagnostic_marked.png")
    logger.info("✓ Saved: diagnostic_marked.png (with click positions marked)")
    
    logger.info("\n" + "="*70)
    logger.info("VISUAL ANALYSIS")
    logger.info("="*70)
    logger.info(f"Screen size: {width}x{height}")
    logger.info("\n[RED Circle]:     X=1919, Y=930   (first click attempt)")
    logger.info("[GREEN Circle]:   X=1910, Y=935   (second click attempt)")
    logger.info("[BLUE Circle]:    X=1425, Y=657   (third click attempt)")
    logger.info("[YELLOW Circle]:  X=825,  Y=593   (latest detection)")
    logger.info("\nOpen 'diagnostic_marked.png' to see marked positions!")
    logger.info("\n" + "="*70)
    logger.info("QUESTIONS FOR YOU:")
    logger.info("="*70)
    logger.info("\n1. Which circle is CLOSEST to the actual Retry button?")
    logger.info("   - RED (1919, 930)?")
    logger.info("   - GREEN (1910, 935)?")
    logger.info("   - BLUE (1425, 657)?")
    logger.info("   - YELLOW (825, 593)?")
    logger.info("   - NONE - it's somewhere else?")
    logger.info("\n2. What direction is the real Retry button from the nearest circle?")
    logger.info("   - Up?")
    logger.info("   - Down?")
    logger.info("   - Left?")
    logger.info("   - Right?")
    logger.info("\n3. Approximately how far away?")
    logger.info("   - A few pixels?")
    logger.info("   - 50-100 pixels?")
    logger.info("   - More than 100 pixels?")
    logger.info("\n" + "="*70)


def show_mouse_ready():
    """Wait for user to position mouse over button."""
    
    logger.info("\n" + "="*70)
    logger.info("MOUSE POSITION HELPER")
    logger.info("="*70)
    logger.info("\nMove your mouse DIRECTLY OVER the Retry button")
    logger.info("Wait 3 seconds, then press Enter\n")
    
    input("📍 Move mouse to button, then press Enter: ")
    
    x, y = pyautogui.position()
    logger.info(f"\n✓ Mouse was at: X={x}, Y={y}")
    logger.info(f"\nTry clicking with: python retry_final.py --x {x} --y {y} --attempts 20")
    
    return (x, y)


if __name__ == "__main__":
    import sys
    
    if "--mouse" in sys.argv:
        show_mouse_ready()
    else:
        create_diagnostic_screenshot()
