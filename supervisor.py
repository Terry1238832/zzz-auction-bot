"""
Overnight Crash-Recovery & Zero-UAC Hot-Reload Supervisor for ZZZ 3.4 Auction Bot
=================================================================================
Runs `main.py --auto-start` inside the user's already-elevated WinSta0\\Default session:
  - Exit code 0  : Clean manual close by user -> exit supervisor.
  - Exit code 42 : Hot-reload triggered via `data/restart.flag` -> restart in 1.5s with new code!
  - Other codes  : Unexpected crash -> log to `data/supervisor.log` and auto-recover with backoff.
"""
from __future__ import annotations

import datetime
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(ROOT, "data", "supervisor.log")
RESTART_FLAG = os.path.join(ROOT, "data", "restart.flag")
HOT_RELOAD_CODE = 42


def _log(msg: str) -> None:
    line = f"[{datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def main() -> None:
    # Clear stale flag on initial startup
    if os.path.exists(RESTART_FLAG):
        try:
            os.remove(RESTART_FLAG)
        except OSError:
            pass

    crash_times: list[float] = []
    run_idx = 0

    while True:
        run_idx += 1
        cmd = [sys.executable, os.path.join(ROOT, "main.py"), "--auto-start"]
        _log(f"Launching bot instance #{run_idx}: {' '.join(cmd)}")
        t0 = time.time()
        proc = subprocess.Popen(cmd, cwd=ROOT)
        code = proc.wait()
        elapsed = time.time() - t0

        if code == 0:
            _log(f"Bot exited cleanly (code=0 after {elapsed:.1f}s). Supervisor stopping.")
            break

        if code == HOT_RELOAD_CODE:
            _log(f"Hot-reload requested (code=42 after {elapsed:.1f}s). Restarting with updated code in 1.5s...")
            time.sleep(1.5)
            continue

        # Unexpected crash -> track rolling 60s window for safety backoff
        now = time.time()
        crash_times = [t for t in crash_times if now - t < 60.0]
        crash_times.append(now)
        wait_s = min(30.0, 3.0 * len(crash_times))
        _log(f"Bot crashed unexpectedly (code={code} after {elapsed:.1f}s). Auto-restarting in {wait_s:.0f}s...")
        time.sleep(wait_s)


if __name__ == "__main__":
    main()
