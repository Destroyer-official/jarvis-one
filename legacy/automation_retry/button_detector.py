"""
PROPER BUTTON DETECTOR - Finds retry button on screen
Uses image recognition to detect button presence
"""

import pyautogui
from PIL import Image
import time
from typing import Optional, Tuple


class ButtonDetector:
    """Detects retry button on screen using color/pattern recognition"""
    
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.button_region = None
        self.last_detected = None
        
    def log(self, msg: str):
        if self.verbose:
            print(f"[DETECT] {msg}")
    
    def scan_screen(self) -> Optional[Tuple[int, int]]:
        """
        Scan screen for retry button
        Returns: (x, y) if found, None otherwise
        """
        try:
            # Get screen dimensions
            screen_width, screen_height = pyautogui.size()
            
            # Focus on bottom-right quadrant (typical retry button location)
            # Bottom 1/4 height, Right 1/3 width
            scan_x = int(screen_width * 0.6)
            scan_y = int(screen_height * 0.7)
            scan_width = int(screen_width * 0.4)
            scan_height = int(screen_height * 0.3)
            
            self.log(f"Scanning region: ({scan_x}, {scan_y}) to ({scan_x+scan_width}, {scan_y+scan_height})")
            
            # Capture only the relevant region
            screenshot = pyautogui.screenshot(
                region=(scan_x, scan_y, scan_width, scan_height)
            )
            
            # Convert to RGB if needed
            if screenshot.mode != 'RGB':
                screenshot = screenshot.convert('RGB')
            
            # Look for button-like colors (blue/gray buttons are common)
            button_pos = self._find_button_color(screenshot)
            
            if button_pos:
                # Adjust coordinates back to full screen
                abs_x = scan_x + button_pos[0]
                abs_y = scan_y + button_pos[1]
                self.last_detected = (abs_x, abs_y)
                self.log(f"✅ BUTTON FOUND at ({abs_x}, {abs_y})")
                return (abs_x, abs_y)
            else:
                self.log("❌ No button detected")
                return None
                
        except Exception as e:
            self.log(f"❌ Scan error: {e}")
            return None
    
    def _find_button_color(self, img: Image.Image) -> Optional[Tuple[int, int]]:
        """
        Find button by looking for common button colors
        Typical retry buttons are: blue (0, 120, 215), gray (200, 200, 200)
        """
        pixels = img.load()
        width, height = img.size
        
        # Target colors (RGB) - common button colors
        target_colors = [
            (0, 120, 215),      # Windows blue
            (200, 200, 200),    # Gray
            (70, 130, 180),     # Steel blue
            (45, 45, 48),       # Dark gray
        ]
        
        # Scan for pixels matching target colors (with tolerance)
        tolerance = 30
        
        for y in range(height):
            for x in range(width):
                pixel = pixels[x, y]
                
                # Check if pixel matches any target color
                for target in target_colors:
                    if self._color_match(pixel, target, tolerance):
                        # Found a pixel matching button color
                        # Return center of potential button
                        return (x, y)
        
        return None
    
    def _color_match(self, color1: Tuple, color2: Tuple, tolerance: int) -> bool:
        """Check if two colors are similar within tolerance"""
        return all(abs(c1 - c2) <= tolerance for c1, c2 in zip(color1, color2))
    
    def is_button_visible(self) -> bool:
        """Quick check if button is currently visible"""
        return self.scan_screen() is not None
    
    def wait_for_button(self, timeout_seconds: int = 60) -> Optional[Tuple[int, int]]:
        """
        Wait for retry button to appear
        Returns: (x, y) when found, None if timeout
        """
        self.log(f"⏳ Waiting for button (timeout: {timeout_seconds}s)...")
        start_time = time.time()
        
        while time.time() - start_time < timeout_seconds:
            pos = self.scan_screen()
            if pos:
                self.log(f"🎯 Button appeared after {time.time() - start_time:.1f}s")
                return pos
            
            time.sleep(0.2)  # Check every 200ms for button
        
        self.log(f"⏱️  Timeout waiting for button")
        return None
