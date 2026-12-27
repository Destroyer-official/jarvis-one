# Challange 14: Hyperdrive GUI Control & PreAct 0-LLM Replay

- **Difficulty:** Hard (14/20)
- **Models / Systems:** HyperdriveStreamExecutor (gguf-local SSE) + Win32 UIA + PreAct FSM
- **Task:** Drive Notepad to type CH14_MULTI_STEP_OK, verify via independent subprocess UIA readback; drive Calculator to compute 123 * 45 = 5535 (compile FSM), close it, then replay with 0 LLM calls.

Run `python challanges/run_all.py 14` from the repo root.
