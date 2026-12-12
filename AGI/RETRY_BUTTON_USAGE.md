# Retry Button Clicker - Usage Guide

## Overview
This Python program automatically detects and clicks the "Retry" button in the bottom-right corner of your screen whenever it appears.

## Installation

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Required packages:**
   - `pyautogui` - Screen capture and mouse control
   - `Pillow` - Image processing

## Quick Start

### Continuous Monitoring Mode (Default)
Runs continuously until stopped (Ctrl+C):
```bash
python retry_button_clicker.py
```

### Single Click Mode
Takes one screenshot, clicks retry if found, then exits:
```bash
python retry_button_clicker.py --single-click
```

## Command Line Options

| Option | Description | Default |
|--------|-------------|---------|
| `--check-interval` | Seconds between screen checks | 2 |
| `--max-retries` | Max clicks (0 = infinite) | 10 |
| `--screenshot` | Save screenshots for debugging | False |
| `--single-click` | One-shot mode: check once and click | False |

## Examples

### Monitor with 5-second intervals, max 20 clicks:
```bash
python retry_button_clicker.py --check-interval 5 --max-retries 20
```

### Run indefinitely with screenshots saved:
```bash
python retry_button_clicker.py --max-retries 0 --screenshot
```

### Quick test (one check and click):
```bash
python retry_button_clicker.py --single-click
```

## How It Works

1. **Screen Capture**: Takes a screenshot of your current display
2. **Button Detection**: Searches for the "Retry" button in the bottom-right corner region
3. **Click Action**: Automatically clicks the button when found
4. **Loop**: Waits and repeats based on your settings

## Search Region

- **Default area**: Last 200px from right edge × last 150px from bottom edge
- Fully customizable in the code

## Safety Features

- 2-second startup delay to let you prepare
- Configurable intervals between clicks
- Respects Ctrl+C (KeyboardInterrupt) for clean exit
- Comprehensive logging for debugging
- Optional screenshot saving

## Troubleshooting

### Button not detected:
1. Try `--screenshot` to see what the program sees
2. Adjust the search area in the code if needed
3. Ensure button is in bottom-right corner

### Program won't stop:
- Press `Ctrl+C` in the terminal

### Takes too long between checks:
- Use `--check-interval 1` for faster response

### Clicking wrong location:
- Enable screenshots with `--screenshot` to verify
- Check log output for coordinates

## Advanced Usage

You can also import and use the functions directly in your own Python code:

```python
from retry_button_clicker import monitor_and_click_retry, take_screenshot

# Take a screenshot
screenshot = take_screenshot("current_screen.png")

# Start monitoring
monitor_and_click_retry(check_interval=2, max_attempts=0)
```

## Notes

- Program runs with your current user permissions
- Requires display/screen access
- Works on Windows, Mac, and Linux (with display server)
- Mouse cursor will actually move to click location
