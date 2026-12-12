"""
Direct Retry Button Finder & Clicker - Uses text detection to find "Retry" button
"""

import pyautogui
import time
from PIL import Image
import logging
from typing import Optional, Tuple

logging.basicConfig(level=logging.INFO, format='%(message)s')
logger = logging.getLogger(__name__)

# Try to import pytesseract for OCR
try:
    import pytesseract
    PYTESSERACT_AVAILABLE = True
except ImportError:
    PYTESSERACT_AVAILABLE = False
    logger.warning("pytesseract not available, will use basic color detection")


def find_retry_by_ocr() -> Optional[Tuple[int, int]]:
    """Find Retry button using OCR text detection."""
    
    if not PYTESSERACT_AVAILABLE:
        logger.warning("pytesseract not installed, skipping OCR method")
        return None
    
    try:
        logger.info("🔍 Scanning screen for 'Retry' text using OCR...")
        
        screenshot = pyautogui.screenshot()
        
        # Try pytesseract
        try:
            data = pytesseract.image_to_data(screenshot, output_type=pytesseract.Output.DICT)
            
            for i, text in enumerate(data['text']):
                if 'retry' in text.lower():
                    x = data['left'][i] + data['width'][i] // 2
                    y = data['top'][i] + data['height'][i] // 2
                    logger.info(f"✓ Found 'Retry' text at ({x}, {y})")
                    return (x, y)
        except Exception as e:
            logger.debug(f"OCR error: {e}")
            return None
            
    except Exception as e:
        logger.debug(f"OCR scan failed: {e}")
    
    return None


def find_retry_by_button_color() -> Optional[Tuple[int, int]]:
    """Find retry button by scanning for button-colored pixels."""
    
    logger.info("🔍 Scanning screen for button colors...")
    
    screenshot = pyautogui.screenshot()
    pixels = screenshot.load()
    width, height = screenshot.size
    
    # Scan common button colors systematically
    button_colors = []
    
    # Priority regions
    regions = [
        ("bottom-right", (int(width*0.8), int(height*0.7), width, height)),
        ("bottom-center", (int(width*0.35), int(height*0.8), int(width*0.65), height)),
        ("top-right", (int(width*0.8), 0, width, int(height*0.15))),
    ]
    
    for region_name, (x1, y1, x2, y2) in regions:
        logger.info(f"   Scanning {region_name}...")
        
        for y in range(y1, y2, 2):
            for x in range(x1, x2, 2):
                try:
                    pixel = pixels[x, y]
                    if len(pixel) >= 3:
                        r, g, b = pixel[0], pixel[1], pixel[2]
                        
                        # Button detection: Look for blue, white, or contrasting colors
                        is_button_like = (
                            (b > 100 and b > r and b > g) or  # Blue button
                            (r > 150 and g > 150 and b > 150) or  # Light button
                            (50 < r < 200 and 50 < g < 200 and 50 < b < 200)  # Mid-tone button
                        )
                        
                        if is_button_like:
                            button_colors.append((x, y))
                except:
                    pass
    
    if button_colors:
        # Find the most common cluster
        avg_x = sum(x for x, y in button_colors) // len(button_colors)
        avg_y = sum(y for x, y in button_colors) // len(button_colors)
        logger.info(f"✓ Found button area at ({avg_x}, {avg_y})")
        return (avg_x, avg_y)
    
    return None


def find_retry_by_edge_detection() -> Optional[Tuple[int, int]]:
    """Find button by edge detection (button boundaries)."""
    
    logger.info("🔍 Scanning for button boundaries...")
    
    try:
        import numpy as np
        
        screenshot = pyautogui.screenshot()
        img_array = np.array(screenshot)
        
        # Focus on bottom-right area
        height, width = img_array.shape[:2]
        bottom_right = img_array[int(height*0.6):, int(width*0.7):]
        
        # Detect edges
        edges = np.abs(np.diff(bottom_right, axis=0)) + np.abs(np.diff(bottom_right, axis=1))
        edge_strength = np.mean(edges, axis=2)
        
        if edge_strength.max() > 30:
            y_idx, x_idx = np.unravel_index(edge_strength.argmax(), edge_strength.shape)
            actual_x = int(width*0.7) + x_idx
            actual_y = int(height*0.6) + y_idx
            logger.info(f"✓ Found button edges at ({actual_x}, {actual_y})")
            return (actual_x, actual_y)
    except ImportError:
        logger.debug("NumPy not available for edge detection")
    except Exception as e:
        logger.debug(f"Edge detection error: {e}")
    
    return None


def click_all_methods(x: int, y: int) -> int:
    """Try all click methods at location."""
    
    methods = [
        ("Click", lambda: pyautogui.click(x, y)),
        ("Move+Click", lambda: (pyautogui.moveTo(x, y, 0.3), time.sleep(0.1), pyautogui.click())),
        ("Double Click", lambda: pyautogui.doubleClick(x, y)),
        ("MouseDown/Up", lambda: (pyautogui.moveTo(x, y), time.sleep(0.1), pyautogui.mouseDown(), time.sleep(0.05), pyautogui.mouseUp())),
        ("Space Key", lambda: (pyautogui.moveTo(x, y), time.sleep(0.1), pyautogui.press('space'))),
        ("Enter Key", lambda: (pyautogui.moveTo(x, y), time.sleep(0.1), pyautogui.press('return'))),
    ]
    
    success = 0
    for name, method in methods:
        try:
            method()
            logger.info(f"   ✓ {name}")
            success += 1
            time.sleep(0.3)
        except Exception as e:
            logger.debug(f"   ✗ {name}: {e}")
    
    return success


def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Find and click Retry button")
    parser.add_argument("--count", type=int, default=5, help="Number of click attempts")
    parser.add_argument("--delay", type=float, default=1.5, help="Delay between attempts")
    parser.add_argument("--x", type=int, help="Manual X coordinate")
    parser.add_argument("--y", type=int, help="Manual Y coordinate")
    
    args = parser.parse_args()
    
    logger.info("\n" + "="*70)
    logger.info("🎯 RETRY BUTTON FINDER & CLICKER")
    logger.info("="*70)
    
    target = None
    
    if args.x and args.y:
        logger.info(f"\n📍 Using manual coordinates: ({args.x}, {args.y})")
        target = (args.x, args.y)
    else:
        logger.info("\n🔎 Searching for Retry button...")
        
        # Try methods in order
        methods_to_try = [
            ("OCR/Text Detection", find_retry_by_ocr),
            ("Color Detection", find_retry_by_button_color),
            ("Edge Detection", find_retry_by_edge_detection),
        ]
        
        for method_name, method_func in methods_to_try:
            logger.info(f"\n📌 Method: {method_name}")
            result = method_func()
            if result:
                target = result
                logger.info(f"✓ Success! Found at ({result[0]}, {result[1]})")
                break
            time.sleep(0.5)
    
    if not target:
        logger.error("\n✗ Could not find Retry button automatically")
        logger.info("🆘 Please specify coordinates manually:")
        logger.info("   python find_retry_final.py --x 1850 --y 950 --count 10")
        return
    
    logger.info("\n" + "-"*70)
    logger.info(f"🎯 CLICKING at ({target[0]}, {target[1]})")
    logger.info("-"*70)
    
    time.sleep(2)  # User preparation
    
    total_clicks = 0
    for attempt in range(args.count):
        logger.info(f"\n[Attempt {attempt+1}/{args.count}]")
        clicks = click_all_methods(target[0], target[1])
        total_clicks += clicks
        
        if attempt < args.count - 1:
            logger.info(f"⏱️  Waiting {args.delay}s...")
            time.sleep(args.delay)
    
    logger.info("\n" + "="*70)
    logger.info(f"✅ COMPLETE: {total_clicks} successful method calls")
    logger.info("="*70 + "\n")


if __name__ == "__main__":
    main()
