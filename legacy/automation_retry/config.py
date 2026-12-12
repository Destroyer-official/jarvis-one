"""
=== RETRY AUTOMATION CONFIGURATION ===

NEW WORKFLOW (PROPER WAY):
1. Button Detector automatically SCANS for Retry button
2. When button appears, it DETECTS exact position
3. Clicker uses WINDOWS API to click (NO cursor movement)
4. Process stops when button disappears

You DON'T need to hardcode button position anymore!
The detector finds it automatically.
"""

# ===== DETECTION SETTINGS =====
# Max seconds to wait for button to appear
WAIT_FOR_BUTTON_SECONDS = 120

# Scan region (bottom-right where buttons typically appear)
# If 60: scan right 40% of screen, below 70% of height
SCAN_FOCUS_HORIZONTAL = 0.6  # Start from 60% width
SCAN_FOCUS_VERTICAL = 0.7    # Start from 70% height

# ===== CLICKING SETTINGS =====
# Max number of click attempts
MAX_CLICK_ATTEMPTS = 20

# Delay between click attempts (milliseconds)
DELAY_BETWEEN_CLICKS_MS = 100

# Number of click methods per attempt
# 1 = API click only
# 2 = API click + Enter key
# 3 = API click + Enter + Space key
METHODS_PER_ATTEMPT = 3

# ===== DEBUG SETTINGS =====
VERBOSE = False  # Show detailed logs

# ===== OLD SETTINGS (DEPRECATED) =====
# No longer needed - button position is auto-detected!
# RETRY_BUTTON_X = 1883
# RETRY_BUTTON_Y = 867

