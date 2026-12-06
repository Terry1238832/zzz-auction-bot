"""Passively archives distinct UI phase screenshots from latest_frame.png for exact calibration."""
import json
import os
import shutil
import time
from PIL import Image

DBG_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "live_debug"))
ARCH_DIR = os.path.join(DBG_DIR, "phases")
os.makedirs(ARCH_DIR, exist_ok=True)

seen_keys = set()
t0 = time.time()
idx = 0
last_save_ts = 0.0

while time.time() - t0 < 85.0:
    try:
        with open(os.path.join(DBG_DIR, "latest_ocr.json"), encoding="utf-8") as f:
            meta = json.load(f)
        banner = " ".join(meta.get("raw_ocr", {}).get("phase_banner", []))
        # Strip digits from banner so countdown ticks don't spam duplicates
        key = "".join(ch for ch in banner if not ch.isdigit()).strip()
        need = (key and key not in seen_keys) or (time.time() - last_save_ts >= 10.0)
        if need:
            dst = os.path.join(ARCH_DIR, f"frame_{idx:02d}.png")
            shutil.copy2(os.path.join(DBG_DIR, "latest_frame.png"), dst)
            Image.open(dst).verify()
            with open(os.path.join(ARCH_DIR, f"frame_{idx:02d}.json"), "w", encoding="utf-8") as mf:
                json.dump(meta, mf, ensure_ascii=False, indent=2)
            print(f"Saved frame_{idx:02d}: banner={banner!r}", flush=True)
            if key:
                seen_keys.add(key)
            idx += 1
            last_save_ts = time.time()
    except Exception:
        pass
    time.sleep(1.5)
print("Done recording phases:", idx)
