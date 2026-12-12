# automation_desktop

**Purpose:** desktop and computer-use automation (screen understanding, clicks,
typing, retry loops).
**Status:** legacy scripts at `legacy/automation_retry/`; adapter is Phase 8.
**Dependencies:** `pyautogui`, `mss`, `pywinauto`, `pynput`.
**Interface:** `automation.*` tools marked `caution`/`dangerous`, with a hard
step limit, approval gate, and kill switch.

Never enable autonomous desktop control without an explicit user start action.
