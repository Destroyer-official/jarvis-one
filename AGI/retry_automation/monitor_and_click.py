"""
Monitor and Click - ONLY clicks when button is visible
Continuously monitors the screen and clicks ONLY when Retry button appears
"""
import time
from pynput.mouse import Controller, Button
from PIL import ImageGrab
import argparse


class MonitorAndClick:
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
        self.background_rgb = (240, 240, 240)  # Light gray typical background
        
    def is_button_visible(self):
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
            
            return button_detected
            
        except Exception as e:
            return False
    
    def click_button(self):
        """Click the button at target position"""
        try:
            current_x, current_y = self.mouse.position
            self.mouse.position = (self.target_x, self.target_y)
            time.sleep(0.02)
            self.mouse.click(Button.left, 1)
            time.sleep(0.02)
            self.mouse.position = (current_x, current_y)
            return True
        except Exception as e:
            print(f"❌ Click error: {e}")
            return False
    
    def monitor_and_click(self, max_clicks=50, check_interval=0.5, verbose=False):
        """
        Monitor screen and click ONLY when button appears
        check_interval: how often to check (in seconds)
        """
        click_count = 0
        check_count = 0
        
        print(f"\n{'='*70}")
        print(f"🔍 MONITOR & CLICK MODE - Waiting for button to appear")
        print(f"{'='*70}")
        print(f"📍 Target Position: ({self.target_x}, {self.target_y})")
        print(f"⏱️  Check Interval: {check_interval}s")
        print(f"🔄 Max Clicks: {max_clicks}")
        print(f"\n⏳ Monitoring... Press Ctrl+C to stop\n")
        
        start_time = time.time()
        
        try:
            while click_count < max_clicks:
                check_count += 1
                
                # Check if button is visible
                if self.is_button_visible():
                    # Button found! Click it
                    click_count += 1
                    elapsed = (time.time() - start_time) * 1000
                    
                    if self.click_button():
                        print(f"✅ [Click {click_count:2d}] [{elapsed:10.2f}ms] 🎯 Button found and clicked!")
                    else:
                        print(f"❌ [Click {click_count:2d}] [{elapsed:10.2f}ms] Failed to click")
                    
                    time.sleep(check_interval)
                else:
                    # Button not visible - keep monitoring
                    if verbose and check_count % 10 == 0:
                        print(f"⏳ Checking... (Check #{check_count}, {click_count}/{max_clicks} clicks done)")
                    
                    time.sleep(check_interval)
        
        except KeyboardInterrupt:
            print(f"\n\n🛑 Stopped by user")
        
        total_time = (time.time() - start_time) * 1000
        
        print(f"\n{'='*70}")
        print(f"✅ COMPLETE!")
        print(f"Buttons Clicked: {click_count}/{max_clicks}")
        print(f"Total Time: {total_time:.2f}ms ({total_time/1000:.2f}s)")
        if click_count > 0:
            print(f"Avg Time Between Clicks: {total_time / click_count:.2f}ms")
        print(f"{'='*70}\n")
        
        return click_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Monitor screen and click ONLY when button appears")
    parser.add_argument("--x", type=int, default=1874, help="Button X position (default: 1874)")
    parser.add_argument("--y", type=int, default=862, help="Button Y position (default: 862)")
    parser.add_argument("--clicks", type=int, default=50, help="Max number of clicks (default: 50)")
    parser.add_argument("--interval", type=float, default=0.5, help="Check interval in seconds (default: 0.5s)")
    parser.add_argument("--verbose", action="store_true", help="Show detailed monitoring output")
    
    args = parser.parse_args()
    
    monitor = MonitorAndClick(target_x=args.x, target_y=args.y)
    monitor.monitor_and_click(
        max_clicks=args.clicks,
        check_interval=args.interval,
        verbose=args.verbose
    )
