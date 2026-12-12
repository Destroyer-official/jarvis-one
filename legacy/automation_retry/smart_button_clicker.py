"""
Smart Button Clicker - ONLY clicks when button is actually visible
Verifies button presence before each click to prevent random clicking
"""
import pyautogui
import time
from pynput.mouse import Controller, Button
from PIL import ImageGrab
import argparse


class SmartButtonClicker:
    def __init__(self, target_x=1874, target_y=862, button_width=80, button_height=30):
        """
        target_x, target_y: center of button location (1874, 862)
        button_width, button_height: approximate button dimensions for color checking
        """
        self.mouse = Controller()
        self.target_x = target_x
        self.target_y = target_y
        self.button_width = button_width
        self.button_height = button_height
        
        # Button color properties (Retry buttons are typically blue/accent colored)
        # We'll check for non-background colors
        self.background_rgb = (240, 240, 240)  # Light gray typical background
        self.min_saturation = 20  # Button should have some color saturation
        
    def is_button_visible(self, verbose=False):
        """
        Check if button is visible at the target position by analyzing colors
        Returns: True if button detected, False if not
        """
        try:
            # Get region around button for color analysis
            left = max(0, self.target_x - self.button_width // 2)
            top = max(0, self.target_y - self.button_height // 2)
            right = self.target_x + self.button_width // 2
            bottom = self.target_y + self.button_height // 2
            
            screenshot = ImageGrab.grab(bbox=(left, top, right, bottom))
            pixels = screenshot.load()
            
            button_detected = False
            colored_pixels = 0
            
            # Check pixels for button-like colors (not background)
            for x in range(screenshot.width):
                for y in range(screenshot.height):
                    r, g, b = pixels[x, y][:3]  # Get RGB
                    
                    # Check if this pixel is different from background (indicates button)
                    if not (abs(r - self.background_rgb[0]) < 30 and 
                            abs(g - self.background_rgb[1]) < 30 and 
                            abs(b - self.background_rgb[2]) < 30):
                        colored_pixels += 1
            
            # If enough colored pixels detected, button is visible
            button_detected = colored_pixels > (screenshot.width * screenshot.height * 0.3)
            
            if verbose:
                print(f"🔍 Button Check: Colored pixels={colored_pixels}, "
                      f"Total pixels={screenshot.width * screenshot.height}, "
                      f"Visible={'YES' if button_detected else 'NO'}")
            
            return button_detected
            
        except Exception as e:
            print(f"❌ Error checking button visibility: {e}")
            return False
    
    def smart_click(self, delay=100, max_clicks=50, verbose=False):
        """
        Smart clicking with button verification
        Only clicks when button is visible, stops if button disappears
        """
        click_count = 0
        clicks_executed = 0
        consecutive_no_button = 0
        max_no_button_streak = 5  # Stop after 5 consecutive clicks with no button
        
        print(f"\n🎯 Smart Button Clicker Started")
        print(f"📍 Target Position: ({self.target_x}, {self.target_y})")
        print(f"⏱️  Delay: {delay}ms")
        print(f"🔄 Max Clicks: {max_clicks}")
        print(f"🔍 Checking button visibility before each click...\n")
        
        start_time = time.time()
        
        while click_count < max_clicks:
            # Check if button is visible
            if not self.is_button_visible(verbose=verbose):
                consecutive_no_button += 1
                
                if verbose or consecutive_no_button % 5 == 1:
                    print(f"⚠️  [Click {click_count + 1}] Button NOT visible (streak: {consecutive_no_button}/5)")
                
                # Stop if button hasn't appeared for too long
                if consecutive_no_button >= max_no_button_streak:
                    print(f"\n🛑 STOPPED: Button missing for {max_no_button_streak} checks")
                    print(f"✅ Total clicks executed: {clicks_executed}")
                    break
                else:
                    time.sleep(delay / 1000)
                    click_count += 1
                    continue
            
            # Button is visible - execute click
            consecutive_no_button = 0  # Reset streak
            
            try:
                # Save current position, move to button, click, restore
                current_x, current_y = self.mouse.position
                
                self.mouse.position = (self.target_x, self.target_y)
                time.sleep(0.02)
                self.mouse.click(Button.left, 1)
                time.sleep(0.02)
                self.mouse.position = (current_x, current_y)
                
                clicks_executed += 1
                elapsed = (time.time() - start_time) * 1000
                
                print(f"✅ [Click {clicks_executed:3d}] [{elapsed:10.2f}ms] Button clicked at ({self.target_x}, {self.target_y})")
                
            except Exception as e:
                print(f"❌ [Click {click_count + 1}] Error: {e}")
            
            time.sleep(delay / 1000)
            click_count += 1
        
        total_time = (time.time() - start_time) * 1000
        
        print(f"\n{'='*70}")
        print(f"✅ COMPLETE!")
        print(f"Total Clicks Executed: {clicks_executed}")
        print(f"Total Time: {total_time:.2f}ms")
        if clicks_executed > 0:
            print(f"Avg Click Speed: {total_time / clicks_executed:.2f}ms per click")
        print(f"{'='*70}\n")
        
        return clicks_executed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Smart Button Clicker - Only clicks when button is visible")
    parser.add_argument("--x", type=int, default=1874, help="Button X position (default: 1874)")
    parser.add_argument("--y", type=int, default=862, help="Button Y position (default: 862)")
    parser.add_argument("--clicks", type=int, default=50, help="Max number of clicks (default: 50)")
    parser.add_argument("--delay", type=int, default=100, help="Delay between clicks in ms (default: 100)")
    parser.add_argument("--verbose", action="store_true", help="Show detailed output for each click")
    
    args = parser.parse_args()
    
    clicker = SmartButtonClicker(target_x=args.x, target_y=args.y)
    clicker.smart_click(
        delay=args.delay,
        max_clicks=args.clicks,
        verbose=args.verbose
    )
