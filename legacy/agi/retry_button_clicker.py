"""
Screen automation tool: Detects and clicks the Retry button in the bottom-right corner.
Supports both image template matching and text-based detection.
"""

import pyautogui
import time
from pathlib import Path
from typing import Optional, Tuple
import logging

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Configuration
RETRY_BUTTON_IMAGE = None  # Set this to path of retry button image if available
CHECK_INTERVAL = 2  # seconds between checks
MAX_RETRIES = 10


def take_screenshot(save_path: Optional[str] = None) -> pyautogui.screenshot:
    """
    Capture the current screen.
    
    Args:
        save_path: Optional path to save the screenshot
        
    Returns:
        Screenshot image object
    """
    screenshot = pyautogui.screenshot()
    if save_path:
        screenshot.save(save_path)
        logger.info(f"Screenshot saved to {save_path}")
    return screenshot


def find_retry_button_by_image(
    template_path: str,
    confidence: float = 0.8
) -> Optional[Tuple[int, int]]:
    """
    Find retry button by image template matching.
    
    Args:
        template_path: Path to retry button image template
        confidence: Confidence threshold for matching
        
    Returns:
        (x, y) coordinates if found, None otherwise
    """
    try:
        # Locate button on screen
        button_pos = pyautogui.locateOnScreen(template_path, confidence=confidence)
        if button_pos:
            center = pyautogui.center(button_pos)
            logger.info(f"Retry button found at {center}")
            return center
    except Exception as e:
        logger.error(f"Error finding button by image: {e}")
    return None


def find_retry_button_bottom_right(
    screen_width: Optional[int] = None,
    screen_height: Optional[int] = None,
    search_area_width: int = 200,
    search_area_height: int = 150
) -> Optional[Tuple[int, int]]:
    """
    Search for "Retry" button in bottom-right corner by region.
    
    Args:
        screen_width: Screen width (auto-detected if None)
        screen_height: Screen height (auto-detected if None)
        search_area_width: Width of search area from right edge
        search_area_height: Height of search area from bottom edge
        
    Returns:
        (x, y) coordinates to click if button found, None otherwise
    """
    if screen_width is None:
        screen_width = pyautogui.size().width
    if screen_height is None:
        screen_height = pyautogui.size().height
    
    # Define bottom-right search region
    left = screen_width - search_area_width
    top = screen_height - search_area_height
    right = screen_width
    bottom = screen_height
    
    logger.info(f"Screen size: {screen_width}x{screen_height}")
    logger.info(f"Searching bottom-right region: ({left}, {top}) to ({right}, {bottom})")
    
    region = (left, top, right - left, bottom - top)
    
    try:
        # Try to find "Retry" button in bottom-right region
        button_pos = pyautogui.locateOnScreen(
            'retry',  # This will look for the text/image named 'retry'
            region=region
        )
        if button_pos:
            center = pyautogui.center(button_pos)
            logger.info(f"Retry button found in bottom-right at {center}")
            return center
    except Exception as e:
        logger.debug(f"Could not find button by text in region: {e}")
    
    return None


def click_retry_button(x: int, y: int, delay: float = 0.5) -> bool:
    """
    Click the retry button at specified coordinates.
    
    Args:
        x: X coordinate
        y: Y coordinate
        delay: Delay before clicking (seconds)
        
    Returns:
        True if click was executed, False otherwise
    """
    try:
        time.sleep(delay)
        pyautogui.click(x, y)
        logger.info(f"Clicked retry button at ({x}, {y})")
        return True
    except Exception as e:
        logger.error(f"Error clicking button: {e}")
        return False


def monitor_and_click_retry(
    check_interval: int = CHECK_INTERVAL,
    max_attempts: int = MAX_RETRIES,
    enable_screenshot: bool = False
) -> int:
    """
    Continuously monitor screen and click retry button when found.
    
    Args:
        check_interval: Seconds between checks
        max_attempts: Maximum number of attempts (0 = infinite)
        enable_screenshot: Save screenshots for debugging
        
    Returns:
        Number of times retry button was clicked
    """
    click_count = 0
    attempt = 0
    
    logger.info(f"Starting monitor (max attempts: {max_attempts if max_attempts > 0 else 'infinite'})")
    
    try:
        while max_attempts == 0 or attempt < max_attempts:
            attempt += 1
            
            if enable_screenshot:
                screenshot_path = f"screenshot_{attempt}.png"
                take_screenshot(screenshot_path)
            
            # Try to find retry button
            button_coords = find_retry_button_bottom_right()
            
            if button_coords:
                if click_retry_button(button_coords[0], button_coords[1]):
                    click_count += 1
                    logger.info(f"Retry clicked {click_count} times")
                    time.sleep(check_interval)
            else:
                logger.debug(f"Attempt {attempt}: Retry button not found")
                time.sleep(check_interval)
                
    except KeyboardInterrupt:
        logger.info("Monitoring stopped by user")
    except Exception as e:
        logger.error(f"Error during monitoring: {e}")
    
    logger.info(f"Monitoring completed. Total clicks: {click_count}")
    return click_count


def main():
    """Main entry point."""
    import argparse
    
    parser = argparse.ArgumentParser(
        description="Automated retry button clicker for bottom-right corner"
    )
    parser.add_argument(
        "--check-interval",
        type=int,
        default=CHECK_INTERVAL,
        help=f"Seconds between checks (default: {CHECK_INTERVAL})"
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=MAX_RETRIES,
        help=f"Maximum number of clicks (0 = infinite, default: {MAX_RETRIES})"
    )
    parser.add_argument(
        "--screenshot",
        action="store_true",
        help="Save screenshots for debugging"
    )
    parser.add_argument(
        "--single-click",
        action="store_true",
        help="Take one screenshot and click once if button found"
    )
    
    args = parser.parse_args()
    
    logger.info("=== Retry Button Clicker ===")
    logger.info("Press Ctrl+C to stop")
    logger.info(f"Check interval: {args.check_interval}s")
    logger.info(f"Max retries: {args.max_retries if args.max_retries > 0 else 'infinite'}")
    
    time.sleep(2)  # Give user time to prepare
    
    if args.single_click:
        # Single-shot mode
        take_screenshot("screen_check.png")
        button_coords = find_retry_button_bottom_right()
        if button_coords:
            click_retry_button(button_coords[0], button_coords[1])
            logger.info("Single click completed")
        else:
            logger.info("Retry button not found in this screen")
    else:
        # Continuous monitoring mode
        monitor_and_click_retry(
            check_interval=args.check_interval,
            max_attempts=args.max_retries,
            enable_screenshot=args.screenshot
        )


if __name__ == "__main__":
    main()
