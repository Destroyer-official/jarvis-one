# 🎯 Smart Retry Automation - Detects THEN Clicks

**The PROPER way to auto-click Retry button!**

## ✨ What's Different?

| Old Way | New Way |
|---------|---------|
| ❌ Hardcoded coordinates | ✅ Auto-detects button |
| ❌ Always clicking, even when no button | ✅ Only clicks when button appears |
| ❌ Mouse cursor moves (interrupts work) | ✅ Uses Windows API (no cursor movement) |
| ❌ Incorrect clicks | ✅ Finds actual button position |

---

## 🚀 How To Use

### Step 1: Just Run It!

```bash
python retry_automation/run.py
```

That's it! The script will:
1. **Wait** for Retry button to appear
2. **Detect** its exact position automatically
3. **Click** it using Windows API (no mouse movement!)
4. **Stop** when button disappears

### Step 2 (Optional): Customize Settings

Edit `config.py` if needed:

```python
WAIT_FOR_BUTTON_SECONDS = 120     # How long to wait
MAX_CLICK_ATTEMPTS = 20            # Max clicks
DELAY_BETWEEN_CLICKS_MS = 100      # Delay between attempts
METHODS_PER_ATTEMPT = 3            # Try 3 click methods
```

---

## 📁 File Structure

```
retry_automation/
├── run.py                    ← START HERE (just run this!)
├── smart_retry.py            ← Main automation (DETECT + CLICK)
├── button_detector.py        ← Auto-detects button on screen
├── true_silent_clicker.py    ← Clicks using Windows API (no cursor move)
├── config.py                 ← Settings (optional)
└── README.md                 ← This file
```

---

## 🎯 How It Works

### Step 1: Button Detection

```python
from button_detector import ButtonDetector

detector = ButtonDetector()
button_pos = detector.wait_for_button(timeout_seconds=120)
# Returns: (x, y) when button appears
# Or None if timeout
```

**Features:**
- Scans bottom-right area of screen (typical button location)
- Looks for common button colors (blue, gray, dark)
- Returns exact (x, y) position when found
- Only starts clicking AFTER button detected

### Step 2: True Silent Clicking

```python
from true_silent_clicker import TrueSilentClicker

clicker = TrueSilentClicker()
clicker.execute_click_sequence(x, y, methods=3)
# Uses Windows SendInput API
# NO CURSOR MOVEMENT!
```

**Methods:**
1. Direct API click at (x, y)
2. Press Enter key
3. Press Space key

### Step 3: Smart Orchestration

```python
from smart_retry import SmartRetryAutomation

automation = SmartRetryAutomation()
result = automation.run(
    max_wait_seconds=120,
    max_attempts=20,
    delay_between_clicks_ms=100
)
```

**Workflow:**
1. Detect → Wait 120s for button
2. Click → Try up to 20 times
3. Stop → When button disappears

---

## 💻 Command-Line Usage

### Default (Recommended)

```bash
python retry_automation/run.py
```

### Custom Wait Time

```bash
cd retry_automation
python smart_retry.py --wait 60 --attempts 30
```

### With Debug Output

```bash
python smart_retry.py --wait 120 --verbose
```

---

## Example Output

```
======================================================================
🎯 SMART RETRY AUTOMATION
======================================================================
WORKFLOW:
  1. Wait for Retry button to appear
  2. Detect button position automatically
  3. Click using Windows API (NO mouse movement!)
  4. Stop when button disappears
======================================================================

⏳ STEP 1: Waiting for retry button... (timeout: 120s)

[0.20s] Scanning region...
[2.15s] Scanning region...
...
[15.34s] ✅ BUTTON FOUND at (1883, 867)
   (This is the ACTUAL button position, not guessed!)

🖱️  STEP 2: Clicking button with Windows API...

[Click 1/20] [15.45s]
  → Executed 3 click methods ✓

[Click 2/20] [15.55s]
  → Executed 3 click methods ✓

✅ Button disappeared! (Success or handled)

======================================================================
📊 RESULT:
======================================================================
Success: True
Reason: button_disappeared
Attempts: 2
Total Time: 15.65s
======================================================================
```

---

## ⚙️ Configuration Options

### `config.py` Settings

```python
# Wait up to 120 seconds for button to appear
WAIT_FOR_BUTTON_SECONDS = 120

# Try clicking up to 20 times
MAX_CLICK_ATTEMPTS = 20

# Wait 100ms between click attempts
DELAY_BETWEEN_CLICKS_MS = 100

# Try 3 methods: API click + Enter + Space
METHODS_PER_ATTEMPT = 3

# Show detailed logs
VERBOSE = False
```

### `smart_retry.py` Command-Line Args

```bash
--wait SECONDS      Max seconds to wait for button (default: 120)
--attempts NUM      Max click attempts (default: 20)
--delay NUM         Delay between clicks in ms (default: 100)
--verbose           Show detailed logs
```

---

## 🔧 Troubleshooting

### "Button not found after timeout"
- Error dialog didn't appear in time
- Try: `python smart_retry.py --wait 300` (wait 5 minutes)
- Or: Run again when error appears

### "Clicking but button not responding"
- Try different METHODS_PER_ATTEMPT values:
  - `--delay 50` (faster clicks)
  - `--methods 1 or 2` (try different methods)

### "Script found wrong button"
- Button detector might find a different UI element
- This is rare - button_detector targets bottom-right area

---

## 🎨 Compare to Old Version

### Old (`run_final.py`)
```bash
# Had to manually specify coordinates (often wrong!)
python retry_final.py --x 1883 --y 867 --attempts 20

# Moved mouse cursor (interrupted work)
# Clicked even when no button visible
# Only worked if coordinates were perfect
```

### New (`smart_retry.py`)
```bash
# Auto-detects button!
python smart_retry.py

# Uses Windows API (no cursor movement)
# Only clicks when button actually appears
# No coordinate guessing needed
```

---

## 🔍 How Button Detection Works

1. **Scan Region**: Focus on bottom-right 40% width × 30% height
2. **Color Matching**: Look for button colors (blue, gray, dark)
3. **Tolerance**: Allow ±30 tolerance on RGB values
4. **Return**: (x, y) coordinates of detected button

**Typical Colors Detected:**
- Windows Blue: (0, 120, 215)
- Gray: (200, 200, 200)
- Steel Blue: (70, 130, 180)
- Dark Gray: (45, 45, 48)

---

## 🖱️ Why Windows API?

The old `pyautogui.click()` **moves the cursor** to target, which interrupts your work.

The new approach uses **Windows SendInput API**:
- Direct input injection (no visual cursor movement)
- Invisible to the user
- Works while you use other windows
- No interruption!

---

## ✅ Advantages

✓ **Auto-Detection** - No hardcoding coordinates
✓ **No Mouse Movement** - Truly silent clicking
✓ **Smart Waiting** - Only clicks when button appears
✓ **Multiple Methods** - API click + keyboard fallbacks
✓ **Millisecond Timing** - Fast response
✓ **Configurable** - Easy config.py
✓ **Organized** - All in dedicated folder
✓ **Reliable** - Stops when button disappears

---

## 🚀 Getting Started

1. Open terminal
2. Run: `python retry_automation/run.py`
3. Wait for Retry button in your error dialog
4. **Done!** Script auto-clicks when button appears

That's it! No more manual positioning! 🎉

---

**Made with ❤️ for proper, non-intrusive automation**
