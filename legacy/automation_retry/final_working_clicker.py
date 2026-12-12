"""
FINAL WORKING CLICKER - Uses CORRECT button position
Clicks at (1874, 862) - the position you found!
"""

import time
from pynput.mouse import Controller, Button


class FinalWorkingClicker:
    """
    Final working solution using the CORRECT button position (1874, 862)
    """
    
    def __init__(self):
        self.mouse = Controller()
        self.clicks_executed = 0
        self.start_time = None
        # CORRECT POSITION
        self.button_x = 1874
        self.button_y = 862
    
    def click_at_button(self):
        """Click at the correct button position"""
        try:
            # Get current cursor position
            current_x, current_y = self.mouse.position
            
            # Move to button
            self.mouse.position = (self.button_x, self.button_y)
            time.sleep(0.02)  # Brief pause
            
            # Click
            self.mouse.click(Button.left, 1)
            time.sleep(0.02)  # Hold click
            
            # Restore cursor position
            self.mouse.position = (current_x, current_y)
            
            self.clicks_executed += 1
            return True
            
        except Exception as e:
            print(f"Click failed: {e}")
            return False
    
    def run(self, num_clicks=50, delay_ms=100):
        """
        Execute rapid clicks at correct button position
        """
        self.start_time = time.perf_counter()
        
        print("\n" + "="*70)
        print("🎯 FINAL WORKING CLICKER")
        print("="*70)
        print(f"Button Position: ({self.button_x}, {self.button_y})")
        print(f"Clicks: {num_clicks}")
        print(f"Delay: {delay_ms}ms between clicks")
        print("="*70 + "\n")
        
        print(f"🖱️  CLICKING at ({self.button_x}, {self.button_y})...\n")
        
        for click_num in range(1, num_clicks + 1):
            elapsed = (time.perf_counter() - self.start_time) * 1000
            print(f"[Click {click_num:3d}] [{elapsed:8.2f}ms] ", end="", flush=True)
            
            if self.click_at_button():
                print("✓")
            else:
                print("✗")
            
            if click_num < num_clicks:
                time.sleep(delay_ms / 1000.0)
        
        total_time = (time.perf_counter() - self.start_time) * 1000
        
        print("\n" + "="*70)
        print(f"✅ COMPLETE!")
        print(f"Total Clicks: {self.clicks_executed}")
        print(f"Total Time: {total_time:.2f}ms")
        print(f"Avg Click Speed: {total_time/self.clicks_executed:.2f}ms per click")
        print("="*70 + "\n")


def main():
    import argparse
    
    parser = argparse.ArgumentParser(description='Final Working Clicker at (1874, 862)')
    parser.add_argument('--clicks', type=int, default=50, help='Number of clicks (default: 50)')
    parser.add_argument('--delay', type=int, default=100, help='Delay between clicks in ms (default: 100)')
    
    args = parser.parse_args()
    
    clicker = FinalWorkingClicker()
    clicker.run(num_clicks=args.clicks, delay_ms=args.delay)


if __name__ == '__main__':
    main()
