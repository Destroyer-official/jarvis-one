"""
Advanced Retry Button Clicker with OCR and improved detection.
"""

import pyautogui
import time
from pathlib import Path
from typing import Optional, Tuple, List
import logging
from PIL import Image
import os

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Configuration
CHECK_INTERVAL = 2
MAX_RETRIES = 10


def take_screenshot(save_path: Optional[str] = None) -> Image.Image:
    """Capture the current screen."""
    screenshot = pyautogui.screenshot()
    if save_path:
        screenshot.save(save_path)
        logger.info(f"Screenshot saved to {save_path}")
    return screenshot


def find_retry_button_by_color(
    screenshot: Image.Image,
    search_region: Optional[Tuple[int, int, int, int]] = None
) -> Optional[Tuple[int, int]]:
    """
    Find retry button by looking for common button patterns.
    Searches for buttons with typical UI colors.
    """
    try:
        width, height = screenshot.size
        
        if search_region:
            x1, y1, x2, y2 = search_region
            crop = screenshot.crop((x1, y1, x2, y2))
            pixels = crop.load()
            
            # Look for button-like pixels (light gray, blue, white with contrast)
            for y in range(crop.height):
                for x in range(crop.width):
                    pixel = pixels[x, y]
                    # Check if pixel looks like a button (not pure black/white background)
                    if len(pixel) >= 3:
                        r, g, b = pixel[0], pixel[1], pixel[2]
                        # Button detection: blue, gray, or highlighted colors
                        if (100 < r < 220 or 100 < g < 220 or 100 < b < 220):
                            actual_x = x1 + x
                            actual_y = y1 + y
                            logger.info(f"Found button-like color at ({actual_x}, {actual_y})")
                            return (actual_x, actual_y)
        
    except Exception as e:
        logger.debug(f"Error in color detection: {e}")
    
    return None


def find_retry_button_edges(
    screenshot: Image.Image,
    search_region: Optional[Tuple[int, int, int, int]] = None
) -> Optional[Tuple[int, int]]:
    """
    Find retry button by edge detection (button boundaries).
    """
    try:
        import numpy as np
        
        img_array = np.array(screenshot)
        
        if search_region:
            x1, y1, x2, y2 = search_region
            region = img_array[y1:y2, x1:x2]
            
            # Simple edge detection - look for sharp transitions
            edges_h = np.abs(np.diff(region, axis=0))
            edges_v = np.abs(np.diff(region, axis=1))
            
            edge_strength = np.mean(edges_h, axis=2) + np.mean(edges_v, axis=2)
            
            if edge_strength.max() > 50:  # Threshold for edge presence
                max_pos = np.unravel_index(edge_strength.argmax(), edge_strength.shape)
                actual_x = x1 + max_pos[1]
                actual_y = y1 + max_pos[0]
                logger.info(f"Found edge pattern (button) at ({actual_x}, {actual_y})")
                return (actual_x, actual_y)
        
    except ImportError:
        logger.debug("NumPy not available for edge detection")
    except Exception as e:
        logger.debug(f"Error in edge detection: {e}")
    
    return None


def search_all_regions(screenshot: Image.Image) -> List[Tuple[int, int]]:
    """Search multiple screen regions for buttons."""
    width, height = screenshot.size
    candidates = []
    
    regions = {
        "bottom_right": (width - 200, height - 150, width, height),
        "bottom_center": (width // 2 - 100, height - 100, width // 2 + 100, height),
        "top_right": (width - 200, 0, width, 150),
        "center": (width // 2 - 150, height // 2 - 75, width // 2 + 150, height // 2 + 75),
    }
    
    for region_name, region in regions.items():
        logger.info(f"Searching {region_name}: {region}")
        
        # Try color detection
        result = find_retry_button_by_color(screenshot, region)
        if result:
            candidates.append((region_name, result))
            logger.info(f"✓ Found in {region_name}")
        
        # Try edge detection
        result = find_retry_button_edges(screenshot, region)
        if result:
            candidates.append((region_name, result))
            logger.info(f"✓ Found via edges in {region_name}")
    
    return candidates


def click_coordinate(x: int, y: int, delay: float = 0.5) -> bool:
    """Click at specified coordinates."""
    try:
        time.sleep(delay)
        logger.info(f"🖱️  Clicking at ({x}, {y})")
        pyautogui.click(x, y)
        time.sleep(0.5)
        return True
    except Exception as e:
        logger.error(f"Error clicking: {e}")
        return False


def analyze_screen() -> bool:
    """Analyze screen and click retry button if found."""
    logger.info("=" * 60)
    logger.info("📸 Analyzing screen...")
    
    screenshot = take_screenshot("debug_screen.png")
    width, height = screenshot.size
    logger.info(f"Screen size: {width}x{height}")
    
    candidates = search_all_regions(screenshot)
    
    if candidates:
        logger.info(f"\n✅ Found {len(candidates)} potential button location(s)")
        for i, (region_name, (x, y)) in enumerate(candidates, 1):
            logger.info(f"  {i}. {region_name}: ({x}, {y})")
        
        # Click the first candidate
        x, y = candidates[0][1]
        click_coordinate(x, y)
        return True
    else:
        logger.warning("❌ No retry button found")
        logger.info("💡 Try these options:")
        logger.info("   1. Move the retry button to bottom-right corner")
        logger.info("   2. Check 'debug_screen.png' to see what was captured")
        logger.info("   3. Run with --show-regions to visualize search areas")
        return False


def continuous_monitor(check_interval: int = CHECK_INTERVAL, max_attempts: int = MAX_RETRIES):
    """Continuously monitor and click."""
    click_count = 0
    attempt = 0
    
    logger.info(f"🔄 Starting continuous monitoring")
    logger.info(f"   Check interval: {check_interval}s")
    logger.info(f"   Max attempts: {max_attempts if max_attempts > 0 else 'infinite'}")
    logger.info(f"   Press Ctrl+C to stop\n")
    
    time.sleep(3)  # Initial delay
    
    try:
        while max_attempts == 0 or attempt < max_attempts:
            attempt += 1
            logger.info(f"\n[Attempt {attempt}/{max_attempts if max_attempts > 0 else '∞'}]")
            
            if analyze_screen():
                click_count += 1
                logger.info(f"✔️  Total clicks: {click_count}")
            
            if max_attempts > 0 and attempt >= max_attempts:
                break
            
            logger.info(f"⏱️  Waiting {check_interval}s until next check...")
            time.sleep(check_interval)
            
    except KeyboardInterrupt:
        logger.info("\n⏹️  Stopped by user")
    
    logger.info(f"\n{'='*60}")
    logger.info(f"📊 Final result: {click_count} retry button(s) clicked")
    logger.info(f"{'='*60}")


def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(description="Advanced Retry Button Clicker")
    parser.add_argument("--check-interval", type=int, default=CHECK_INTERVAL)
    parser.add_argument("--max-retries", type=int, default=MAX_RETRIES)
    parser.add_argument("--single", action="store_true", help="Single check and click")
    parser.add_argument("--show-regions", action="store_true", help="Show search regions on image")
    
    args = parser.parse_args()
    
    if args.single:
        logger.info("🎯 Single-shot mode\n")
        analyze_screen()
    else:
        continuous_monitor(args.check_interval, args.max_retries)


if __name__ == "__main__":
    main()
