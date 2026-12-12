"""
Enhanced Retry Button Clicker with multiple click methods and visual feedback.
"""

import pyautogui
import time
from typing import Optional, Tuple
import logging
from PIL import Image, ImageDraw
import subprocess
import os

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Disable pyautogui fail-safe
pyautogui.FAILSAFE = False


def take_screenshot(save_path: Optional[str] = None) -> Image.Image:
    """Capture the current screen."""
    screenshot = pyautogui.screenshot()
    if save_path:
        screenshot.save(save_path)
        logger.info(f"📸 Screenshot saved to {save_path}")
    return screenshot


def draw_crosshair(image: Image.Image, x: int, y: int, filename: str = "target.png"):
    """Draw a crosshair on the image to show where we're clicking."""
    draw = ImageDraw.Draw(image)
    radius = 30
    color = (255, 0, 0)  # Red
    
    # Vertical line
    draw.line([(x, y - radius), (x, y + radius)], fill=color, width=3)
    # Horizontal line
    draw.line([(x - radius, y), (x + radius, y)], fill=color, width=3)
    # Circle
    draw.ellipse([(x - 20, y - 20), (x + 20, y + 20)], outline=color, width=3)
    
    image.save(filename)
    logger.info(f"🎯 Target marked on {filename}")


def click_method_1_basic(x: int, y: int) -> bool:
    """Method 1: Basic pyautogui click."""
    try:
        pyautogui.click(x, y)
        logger.info(f"   ✓ Method 1 (basic click): ({x}, {y})")
        return True
    except Exception as e:
        logger.error(f"   ✗ Method 1 failed: {e}")
        return False


def click_method_2_with_move(x: int, y: int) -> bool:
    """Method 2: Move mouse first, then click."""
    try:
        pyautogui.moveTo(x, y, duration=0.5)
        time.sleep(0.2)
        pyautogui.click()
        logger.info(f"   ✓ Method 2 (move + click): ({x}, {y})")
        return True
    except Exception as e:
        logger.error(f"   ✗ Method 2 failed: {e}")
        return False


def click_method_3_double_click(x: int, y: int) -> bool:
    """Method 3: Double click."""
    try:
        pyautogui.doubleClick(x, y, interval=0.1)
        logger.info(f"   ✓ Method 3 (double click): ({x}, {y})")
        return True
    except Exception as e:
        logger.error(f"   ✗ Method 3 failed: {e}")
        return False


def click_method_4_mousedown_up(x: int, y: int) -> bool:
    """Method 4: Mouse down + mouse up."""
    try:
        pyautogui.moveTo(x, y)
        time.sleep(0.1)
        pyautogui.mouseDown()
        time.sleep(0.05)
        pyautogui.mouseUp()
        time.sleep(0.1)
        logger.info(f"   ✓ Method 4 (mouseDown + mouseUp): ({x}, {y})")
        return True
    except Exception as e:
        logger.error(f"   ✗ Method 4 failed: {e}")
        return False


def click_method_5_right_click(x: int, y: int) -> bool:
    """Method 5: Right click (for context menu)."""
    try:
        pyautogui.rightClick(x, y)
        logger.info(f"   ✓ Method 5 (right click): ({x}, {y})")
        return True
    except Exception as e:
        logger.error(f"   ✗ Method 5 failed: {e}")
        return False


def click_method_6_keyboard(x: int, y: int) -> bool:
    """Method 6: Move to button then press Enter/Space."""
    try:
        pyautogui.moveTo(x, y, duration=0.3)
        time.sleep(0.2)
        pyautogui.press('return')
        logger.info(f"   ✓ Method 6 (move + keyboard Enter): ({x}, {y})")
        return True
    except Exception as e:
        logger.error(f"   ✗ Method 6 failed: {e}")
        return False


def click_method_7_powershell(x: int, y: int) -> bool:
    """Method 7: Use PowerShell to click."""
    try:
        script = f"""
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point({x}, {y})
        $mouse = New-Object System.Windows.Forms.SendKeys
        [System.Windows.Forms.SendKeys]::SendWait('{{ENTER}}')
        """
        subprocess.run(['powershell', '-Command', script], capture_output=True, timeout=2)
        logger.info(f"   ✓ Method 7 (PowerShell): ({x}, {y})")
        return True
    except Exception as e:
        logger.debug(f"   ✗ Method 7 failed: {e}")
        return False


def aggressive_click(x: int, y: int) -> int:
    """Try all click methods. Returns number of successful clicks."""
    success_count = 0
    
    logger.info(f"\n🔥 AGGRESSIVE CLICK at ({x}, {y})")
    logger.info("Trying multiple click methods...")
    
    methods = [
        ("Basic Click", lambda: click_method_1_basic(x, y)),
        ("Move + Click", lambda: click_method_2_with_move(x, y)),
        ("Double Click", lambda: click_method_3_double_click(x, y)),
        ("MouseDown/Up", lambda: click_method_4_mousedown_up(x, y)),
        ("Move + Enter", lambda: click_method_6_keyboard(x, y)),
    ]
    
    for name, method in methods:
        time.sleep(0.3)
        if method():
            success_count += 1
    
    logger.info(f"✅ Total successful clicks: {success_count}/5")
    return success_count


def find_buttons_on_screen() -> list:
    """Find potential button locations."""
    screenshot = take_screenshot("screen_analysis.png")
    width, height = screenshot.size
    
    logger.info(f"📐 Screen: {width}x{height}")
    
    candidates = []
    
    # Search regions
    regions = {
        "bottom_right": (width - 200, height - 150, width, height),
        "bottom_center": (width // 2 - 100, height - 100, width // 2 + 100, height),
        "center": (width // 2 - 100, height // 2 - 50, width // 2 + 100, height // 2 + 50),
    }
    
    pixels = screenshot.load()
    
    for region_name, (x1, y1, x2, y2) in regions.items():
        logger.info(f"   Scanning {region_name}...")
        
        for y in range(y1, y2, 5):
            for x in range(x1, x2, 5):
                pixel = pixels[x, y]
                if len(pixel) >= 3:
                    r, g, b = pixel[0], pixel[1], pixel[2]
                    # Look for button-like colors
                    if (50 < r < 230 or 50 < g < 230 or 50 < b < 230):
                        candidates.append({
                            'region': region_name,
                            'x': x,
                            'y': y,
                            'pixel': (r, g, b)
                        })
    
    # Remove duplicates (cluster nearby points)
    if candidates:
        logger.info(f"✓ Found {len(candidates)} potential click points")
        return candidates[:5]  # Return top 5
    
    return candidates


def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Aggressive Retry Button Clicker")
    parser.add_argument("--x", type=int, help="X coordinate to click")
    parser.add_argument("--y", type=int, help="Y coordinate to click")
    parser.add_argument("--auto", action="store_true", help="Auto-detect button location")
    parser.add_argument("--count", type=int, default=5, help="Number of clicks")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay between clicks")
    
    args = parser.parse_args()
    
    logger.info("\n" + "="*60)
    logger.info("🎯 AGGRESSIVE RETRY BUTTON CLICKER")
    logger.info("="*60)
    
    if args.auto:
        logger.info("\n🔍 Auto-detecting button location...")
        candidates = find_buttons_on_screen()
        
        if candidates:
            target = candidates[0]
            x, y = target['x'], target['y']
            logger.info(f"✓ Target detected at ({x}, {y}) in {target['region']}")
        else:
            logger.error("✗ No button found!")
            return
    elif args.x and args.y:
        x, y = args.x, args.y
        logger.info(f"\n📍 Using specified coordinates: ({x}, {y})")
    else:
        # Default to bottom-right
        x, y = 1919, 930
        logger.info(f"\n📍 Using default coordinates: ({x}, {y})")
    
    # Draw crosshair on screenshot
    screenshot = take_screenshot("before_click.png")
    draw_crosshair(screenshot, x, y, "click_target.png")
    
    logger.info(f"\n🔄 Clicking {args.count} times with {args.delay}s delay...")
    logger.info("-" * 60)
    
    time.sleep(2)  # User preparation time
    
    total_clicks = 0
    for i in range(args.count):
        logger.info(f"\n[Click {i+1}/{args.count}]")
        clicks = aggressive_click(x, y)
        total_clicks += clicks
        
        if i < args.count - 1:
            logger.info(f"⏱️  Waiting {args.delay}s...")
            time.sleep(args.delay)
    
    logger.info("\n" + "="*60)
    logger.info(f"✅ COMPLETED: {total_clicks} successful clicks")
    logger.info("="*60)
    logger.info("\n📁 Output files:")
    logger.info("   - before_click.png (screenshot)")
    logger.info("   - click_target.png (target marked)")
    logger.info("   - screen_analysis.png (analysis)")


if __name__ == "__main__":
    main()
