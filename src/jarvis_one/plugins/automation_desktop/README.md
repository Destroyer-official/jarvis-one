# automation_desktop

**Purpose:** desktop and computer-use automation (screen capture, clicks,
typing, window management, bounded action plans).
**Status:** implemented in Phase 8 on top of
`skills/desktop_control.DesktopControlModule`.
**Dependencies:** `pyautogui`, `mss`, `Pillow`, `pywin32` (optional).
**Interface:** `automation.status`, `automation.arm`, `automation.disarm`,
`automation.screenshot`, `automation.act`, `automation.run_plan`,
`automation.list_windows`.

Safety:
- disabled by default; `safe_mode: true` simulates actions until disabled;
- `automation.arm` needs `approved=true` and resets a hard step budget;
- `automation.disarm` is the kill switch, checked between plan steps;
- every action is audited; typed text is stored as a length, never the content;
- no autonomous loop: `run_plan` executes an explicit, bounded step list.

Never enable autonomous desktop control without an explicit user start action.
