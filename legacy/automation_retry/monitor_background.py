"""
Background Retry Monitor
Non-intrusive background service using config.py
Runs silently without interrupting your work
"""

from silent_clicker import SilentClicker
from config import *
import argparse


def monitor_with_config():
    """Run using configuration from config.py"""
    print("\n🔇 Using configuration from config.py:")
    print(f"   Position: ({RETRY_BUTTON_X}, {RETRY_BUTTON_Y})")
    print(f"   Attempts: {ATTEMPTS}")
    print(f"   Delay: {DELAY_MS}ms")
    print(f"   Methods: {METHODS_PER_ATTEMPT}")
    
    clicker = SilentClicker(RETRY_BUTTON_X, RETRY_BUTTON_Y, verbose=VERBOSE)
    return clicker.execute_attempts(
        attempts=ATTEMPTS,
        delay_ms=DELAY_MS,
        methods=METHODS_PER_ATTEMPT
    )


def main():
    parser = argparse.ArgumentParser(description='Background Retry Monitor')
    parser.add_argument('--config', action='store_true', help='Use config.py settings')
    parser.add_argument('--x', type=int, help='Override X coordinate')
    parser.add_argument('--y', type=int, help='Override Y coordinate')
    parser.add_argument('--attempts', type=int, help='Override attempts')
    parser.add_argument('--delay', type=int, help='Override delay (ms)')
    parser.add_argument('--methods', type=int, help='Override methods count')
    
    args = parser.parse_args()
    
    # Use config by default, or override with command-line args
    x = args.x if args.x else RETRY_BUTTON_X
    y = args.y if args.y else RETRY_BUTTON_Y
    attempts = args.attempts if args.attempts else ATTEMPTS
    delay = args.delay if args.delay else DELAY_MS
    methods = args.methods if args.methods else METHODS_PER_ATTEMPT
    
    clicker = SilentClicker(x, y, verbose=VERBOSE)
    clicker.execute_attempts(
        attempts=attempts,
        delay_ms=delay,
        methods=methods
    )


if __name__ == '__main__':
    main()
