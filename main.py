"""
Unified Entry Point for Zenless Zone Zero 3.4 Auction Tycoon Model & Auto-Pilot.
Usage:
  python main.py             # Launch Interactive HUD & Live Auto-Pilot GUI
  python main.py --backtest  # Run 80-match 4-player benchmark across all 3 rooms
  python main.py --check     # Check ZZZ window detection, DPI, admin & catalog DB
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def main() -> None:
    parser = argparse.ArgumentParser(description="ZZZ 3.4 Auction Tycoon Bayesian Model & Auto-Pilot")
    parser.add_argument("--backtest", action="store_true", help="Run 4-player simulator benchmark across all rooms")
    parser.add_argument("--matches", type=int, default=80, help="Number of matches per room for --backtest")
    parser.add_argument("--check", action="store_true", help="Verify environment, catalog DB, permissions, and ZZZ window")
    parser.add_argument("--auto-start", action="store_true", help="Automatically start live hosting on launch")
    parser.add_argument("--request-permissions", action="store_true", help="(macOS) Prompt Screen Recording & Accessibility permissions")
    args = parser.parse_args()

    if args.request_permissions:
        from src.automation import (
            get_permission_status,
            request_accessibility_permission,
            request_screen_capture_permission,
        )

        if sys.platform == "darwin":
            if not get_permission_status()["screen_capture"]:
                request_screen_capture_permission()
            if not get_permission_status()["accessibility"]:
                request_accessibility_permission()
        print("Permissions:", get_permission_status())
        return

    if args.check:
        import platform
        from src.app.lan_monitor import detect_lan_ipv4_candidates
        from src.automation import Win32Driver, get_permission_status, is_admin
        from src.model import CatalogDB

        db = CatalogDB()
        drv = Win32Driver()
        win = drv.find_zzz_window()
        print("Platform:", f"{platform.system()} {platform.mac_ver()[0] if sys.platform == 'darwin' else platform.release()} ({platform.machine()})")
        print("Python:", sys.version.split()[0], sys.executable)
        print("Catalog DB:", db.summary_stats())
        if sys.platform == "darwin":
            perms = get_permission_status()
            print("Screen Recording:", "OK" if perms["screen_capture"] else "MISSING (System Settings -> Privacy & Security -> Screen Recording)")
            print("Accessibility:", "OK" if perms["accessibility"] else "MISSING (System Settings -> Privacy & Security -> Accessibility)")
        else:
            print("Admin privilege:", is_admin())
        print("LAN IPv4 candidates:", detect_lan_ipv4_candidates())
        if win:
            print("ZZZ Window:", win)
            ratio = win.width / max(1, win.height)
            if abs(ratio - 16.0 / 9.0) > 0.08:
                print(f"Note: window viewport ratio is {ratio:.3f} (default calibration preset is 16:9 = 1.778). Use 'UI 校准' if needed.")
        else:
            print("ZZZ Window: Not detected in current desktop session")
        return

    if args.backtest:
        from src.model import CatalogDB
        from src.model.simulator import simulate_tournament

        db = CatalogDB()
        for room in ("大众场", "新贵场", "富豪场"):
            print(f"\n================ BACKTEST: {room} ({args.matches} Matches) ================")
            res = simulate_tournament(db, n_matches=args.matches, room=room, seed=2026)
            for nm, s in res.items():
                print(
                    f"  {nm:<24s} | 场均净利: {s['avg_profit_per_match']:>+10,.0f} | "
                    f"中标: {s['wins']:2d} ({s['win_rate']:4.0%}) | "
                    f"中标胜率: {s['win_profit_accuracy']:4.0%} | 溢价翻车: {s['overbid_losses']:2d} | "
                    f"场均返还: +{s['avg_refund_per_match']:>8,.0f} | 线索费: -{s['avg_clue_cost']:>7,.0f}"
                )
        return

    from src.app.hud_app import AuctionHUDApp

    app = AuctionHUDApp(auto_start=args.auto_start)
    sys.exit(app.run())


if __name__ == "__main__":
    main()
