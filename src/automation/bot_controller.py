"""
Real-Time Auction Tycoon Full-Auto Controller & Assist Engine
==============================================================
Drives EVERY live phase of ZZZ 3.4 Cloud / Native Auction Tycoon cleanly via
pure mouse clicks on pixel-verified UI buttons (ZERO flaky keyboard input!):
  - LOBBY: optional auto-select room (大众场/新贵场/富豪场) & click 匹配
  - PERSONAL_CLUE (线索购买): VoI buys best clue -> auto-clicks 继续
  - PUBLIC_CLUE (公共线索): records public clue -> Early Auction check -> auto-clicks 继续
  - RARE_CLUE_AUCTION (线索拍卖): VoI contests high-value/God-Tier clues up to max_bid
  - FINAL_AUCTION (最终拍卖): clicks 最低出价 -> +big_step -> +small_step -> 确认出价!
  - SETTLEMENT (结算): logs ground-truth box value & clicks 下一步!
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from ..model import (
    AuctionContext,
    BidDecision,
    BiddingPolicyEngine,
    BoardState,
    CatalogDB,
    Clue,
    ClueDecision,
    ClueStrategyEngine,
    ROOM_PROFILES,
    ValuationEngine,
    ValuationResult,
)
from .calibration import CalibrationConfig
from .vision import FrameObservation, GamePhase, ScreenVision
from .win32_driver import VK_F8, VK_F9, VK_F10, VK_RETURN, VK_SPACE, Win32Driver, WindowInfo, is_key_pressed


ROOM_DEFAULT_BID_CAPS = {
    "大众场": 800_000,
    "新贵场": 4_500_000,
    "富豪场": 12_000_000,
}


@dataclass
class BotConfig:
    room: str = "大众场"
    my_bidder: str = "叶瞬光"
    opponent_bidders: List[str] = field(default_factory=lambda: ["通用", "通用", "通用"])
    risk_mode: str = "balanced"            # conservative | balanced | aggressive
    auto_click_enabled: bool = False       # False = Assist HUD only; True = Full-Auto!
    auto_requeue: bool = False             # Auto-click room + 匹配 after settlement
    auto_room_switch: bool = True          # Auto promote/demote room tier in LOBBY by live balance
    rising_upgrade_balance: int = 3_200_000    # >= 320w -> upgrade 大众场 -> 新贵场
    rising_downgrade_balance: int = 2_200_000  # < 220w  -> downgrade 新贵场 -> 大众场
    high_upgrade_balance: int = 9_000_000      # >= 900w -> upgrade 新贵场 -> 富豪场
    high_downgrade_balance: int = 6_500_000    # < 650w  -> downgrade 富豪场 -> 新贵场
    hard_max_bid_cap: int = 800_000        # Absolute safety ceiling (auto-scales when room switches!)
    default_balance: int = 1_400_000
    poll_interval_sec: float = 0.35
    action_cooldown_sec: float = 1.40
    cloud_mode: bool = True
    cloud_latency_ms: int = 160
    preferred_hwnd: Optional[int] = None


@dataclass
class BotSnapshot:
    timestamp: float
    window_found: bool
    window_title: str
    phase: GamePhase
    round_num: int
    seconds_left: float
    observation: Optional[FrameObservation]
    valuation: Optional[ValuationResult]
    bid_decision: Optional[BidDecision]
    clue_decision: Optional[ClueDecision]
    status_message: str
    action_executed: str = ""
    total_clues_accumulated: int = 0
    accumulated_clue_texts: List[str] = field(default_factory=list)
    my_bids_used: int = 0
    sunk_cost: int = 0
    latest_balance: Optional[int] = None
    match_results_version: int = 0
    active_room: str = "大众场"
    active_bid_cap: int = 800_000


class AuctionBotController:
    """Thread-safe real-time perception, Bayesian reasoning, and pure-click execution loop."""

    def __init__(
        self,
        catalog: CatalogDB,
        calibration: CalibrationConfig,
        bot_config: Optional[BotConfig] = None,
        on_update: Optional[Callable[[BotSnapshot], None]] = None,
    ):
        self.catalog = catalog
        self.calibration = calibration
        self.cfg = bot_config or BotConfig()
        self.on_update = on_update

        self.driver = Win32Driver(cloud_mode=self.cfg.cloud_mode, cloud_latency_ms=self.cfg.cloud_latency_ms)
        self.vision = ScreenVision(catalog, calibration)
        self.val_engine = ValuationEngine(catalog, n_particles=1200)
        self.clue_engine = ClueStrategyEngine()
        self.bid_engine = BiddingPolicyEngine(target_roi_margin=0.06)

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

        self.accumulated_clues: List[Clue] = []
        self._seen_clue_keys: set[str] = set()
        self.sunk_cost: int = 0
        self.my_bids_used: int = 0
        self.opponent_history: List[tuple[str, int]] = []
        self._last_highest_bid: int = 0
        self._auction_highest_bid: int = 0
        self._last_action_ts: float = 0.0
        self._last_ready_click_ts: float = 0.0
        self._last_alert_click_ts: float = 0.0
        self._ready_retry_count: int = 0
        self._in_match: bool = False
        self._personal_buy_attempts: dict[int, int] = {}
        self._personal_cost_counted_rounds: set[int] = set()
        self._rare_bid_max_by_round: dict[int, int] = {}
        self._max_round_seen: int = 1
        self._early_used: bool = False
        self._settlement_logged_val: Optional[int] = None
        self._last_settlement_box_value: Optional[int] = None
        self._prev_settlement_box_sample: Optional[int] = None
        self._last_settlement_winner_cost: Optional[int] = None
        self._last_settlement_won: Optional[bool] = None
        self._match_start_balance: Optional[int] = None
        self._latest_balance: Optional[int] = None
        self._last_v_mean: Optional[int] = None
        self._match_result_saved: bool = False
        self._saw_warehouse_modal: bool = False
        self._results_version: int = 0
        self._room_select_attempts: int = 0
        self._room_upgrade_backoff_until: float = 0.0
        self._start_ts: float = time.time()

        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        self.log_path = os.path.join(root, "data", "match_history.jsonl")
        self.results_path = os.path.join(root, "data", "match_results.jsonl")

    def compute_target_room(self, balance: int, now: Optional[float] = None) -> str:
        """
        Bankroll-aware automatic room tier selector with hysteresis (prevents flip-flopping).
          - 大众场 -> 新贵场 when balance >= rising_upgrade_balance (default 3.2M)
          - 新贵场 -> 富豪场 when balance >= high_upgrade_balance   (default 9.0M)
          - 富豪场 -> 新贵场 when balance <  high_downgrade_balance (default 6.5M)
          - 新贵场 -> 大众场 when balance <  rising_downgrade_balance (default 2.2M)
        """
        cur = self.cfg.room
        t = time.time() if now is None else now
        can_upgrade = (t >= self._room_upgrade_backoff_until)

        if cur == "大众场":
            if can_upgrade and balance >= self.cfg.high_upgrade_balance:
                return "富豪场"
            if can_upgrade and balance >= self.cfg.rising_upgrade_balance:
                return "新贵场"
            return "大众场"
        if cur == "新贵场":
            if balance < self.cfg.rising_downgrade_balance:
                return "大众场"
            if can_upgrade and balance >= self.cfg.high_upgrade_balance:
                return "富豪场"
            return "新贵场"
        # cur == "富豪场"
        if balance < self.cfg.rising_downgrade_balance:
            return "大众场"
        if balance < self.cfg.high_downgrade_balance:
            return "新贵场"
        return "富豪场"

    def load_match_results(self) -> List[dict]:
        rows: List[dict] = []
        if not os.path.exists(self.results_path):
            return rows
        try:
            with open(self.results_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        pass
        except Exception:
            pass
        return rows

    def append_match_result(self, rec: dict) -> None:
        try:
            os.makedirs(os.path.dirname(self.results_path), exist_ok=True)
            with open(self.results_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._results_version += 1
        except Exception:
            pass

    def clear_match_results(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.results_path), exist_ok=True)
            with open(self.results_path, "w", encoding="utf-8") as f:
                f.write("")
            self._results_version += 1
        except Exception:
            pass

    def reset_match(self) -> None:
        with self._lock:
            self.accumulated_clues.clear()
            self._seen_clue_keys.clear()
            self.sunk_cost = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"]).entry_fee
            self.my_bids_used = 0
            self.opponent_history.clear()
            self._last_highest_bid = 0
            self._auction_highest_bid = 0
            self._in_match = False
            self._personal_buy_attempts.clear()
            self._personal_cost_counted_rounds.clear()
            self._rare_bid_max_by_round.clear()
            self._max_round_seen = 1
            self._early_used = False
            self._settlement_logged_val = None
            self._last_settlement_box_value = None
            self._prev_settlement_box_sample = None
            self._last_settlement_winner_cost = None
            self._last_settlement_won = None
            self._last_v_mean = None
            self._match_result_saved = False
            self._saw_warehouse_modal = False
            if self._latest_balance is not None:
                self._match_start_balance = self._latest_balance

    def add_manual_clue(self, clue: Clue) -> None:
        with self._lock:
            key = f"{clue.clue_type.value}:{clue.category}:{clue.rarity}:{clue.value}:{clue.value_max}"
            if key not in self._seen_clue_keys:
                self._seen_clue_keys.add(key)
                self.accumulated_clues.append(clue)

    def _log_event(self, payload: dict) -> None:
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _save_debug_atomic(self, img, win: WindowInfo, obs: FrameObservation, now: float, action_executed: str = "") -> None:
        try:
            dbg_dir = os.path.join(os.path.dirname(self.log_path), "live_debug")
            os.makedirs(dbg_dir, exist_ok=True)
            tmp_png = os.path.join(dbg_dir, "latest_frame.tmp.png")
            dst_png = os.path.join(dbg_dir, "latest_frame.png")
            img.save(tmp_png)
            os.replace(tmp_png, dst_png)

            tmp_json = os.path.join(dbg_dir, "latest_ocr.tmp.json")
            dst_json = os.path.join(dbg_dir, "latest_ocr.json")
            with open(tmp_json, "w", encoding="utf-8") as df:
                json.dump({
                    "ts": now,
                    "bot_pid": os.getpid(),
                    "uptime_sec": round(now - self._start_ts, 1),
                    "last_action_ts": self._last_action_ts,
                    "room": self.cfg.room,
                    "auto_room_switch": self.cfg.auto_room_switch,
                    "hard_max_bid_cap": self.cfg.hard_max_bid_cap,
                    "auto_click_enabled": self.cfg.auto_click_enabled,
                    "window": {"title": win.title, "process": win.process_name, "w": win.width, "h": win.height},
                    "phase": obs.phase.value,
                    "round": obs.round_num,
                    "seconds_left": obs.seconds_left,
                    "ui_val": [obs.ui_min_value, obs.ui_max_value],
                    "curr_bid": obs.current_highest_bid,
                    "staged_bid": obs.staged_my_bid,
                    "steps": [obs.small_bid_step, obs.big_bid_step],
                    "am_highest": obs.am_i_highest_bidder,
                    "balance": obs.my_balance,
                    "bids_used": obs.my_bids_used,
                    "bids_used_known": obs.my_bids_used_known,
                    "my_ready_checked": obs.my_ready_checked,
                    "personal_bought": obs.personal_bought_this_round,
                    "leading_rare_idx": obs.leading_rare_clue_index,
                    "lobby_selected_room": obs.lobby_selected_room,
                    "settlement_animating": obs.settlement_animating,
                    "raw_ocr": obs.raw_ocr_lines,
                    "parsed_clues": [c.raw_text for c in obs.parsed_clues],
                    "board_items_count": len(obs.board_items),
                    "revealed_tiles": obs.revealed_tiles_count,
                    "settlement_box_value": obs.settlement_box_value,
                    "action_executed": action_executed,
                }, df, ensure_ascii=False, indent=2)
            os.replace(tmp_json, dst_json)
        except Exception:
            pass

    def _execute_button_bid(
        self,
        win: WindowInfo,
        obs: FrameObservation,
        target_bid: int,
        hard_ceiling: int,
    ) -> Tuple[str, bool, int]:
        """
        100% Troll-Spike-Proof Limit-Order Final Auction Controller!
        CRITICAL LIVE DISCOVERY (Match 66 -1.28M incident):
          「最低出价」 is an UNBOUNDED MARKET ORDER that blindly submits `server_1st + step`
          at the instant the click lands. If a troll spikes 1st from 140k -> 1.48M during
          the 0.4s WebRTC/wake window, clicking 「最低出价」 instantly pays 1.50M for a 217k box!
        SAFETY RULE:
          NEVER click 「最低出价」 (`bid_min_btn`) under any circumstances!
          ALWAYS adjust 「我的出价」 via +big / +small / -small, verify BOTH 「我的出价」 and
          「1st」 via live OCR against `hard_ceiling`, and submit ONLY via 「确认出价」
          (strict limit order: if a troll spikes during flight, the server rejects with
          「出价过低」 or disables the button to 「请提高出价」 -> ZERO loss!).
        """
        profile = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"])
        small_step = max(1_000, obs.small_bid_step or profile.min_increment)
        big_step = max(small_step, obs.big_bid_step or (small_step * 5))
        min_valid = profile.starting_bid if obs.current_highest_bid <= 0 else (obs.current_highest_bid + small_step)

        desired_bid = max(min_valid, int(target_bid))
        # Snap desired_bid to legal step grid without exceeding hard_ceiling
        if desired_bid > hard_ceiling:
            return f"⚠ 熔断撤回！目标出价 {desired_bid:,} > 上限 {hard_ceiling:,}", False, desired_bid

        wx, wy = self.calibration.center_norm("neutral_wake_pt")
        self.driver.ensure_target_exposed(win, wx, wy)
        self.driver.click_norm(win, wx, wy)
        time.sleep(0.18)

        from .vision import _parse_int_tokens

        def _click_steps(diff: int) -> None:
            if diff > 0:
                n_big = min(15, diff // big_step)
                rem = diff - n_big * big_step
                n_small = min(4, rem // small_step)
                if n_big > 0:
                    bx, by = self.calibration.center_norm("bid_plus_big_btn")
                    for _ in range(n_big):
                        self.driver.click_norm(win, bx, by)
                        time.sleep(0.14)
                if n_small > 0:
                    sx, sy = self.calibration.center_norm("bid_plus_small_btn")
                    for _ in range(n_small):
                        self.driver.click_norm(win, sx, sy)
                        time.sleep(0.14)
            elif diff < 0:
                n_minus = min(15, (-diff) // small_step)
                if n_minus > 0:
                    dx, dy = self.calibration.center_norm("bid_minus_btn")
                    for _ in range(n_minus):
                        self.driver.click_norm(win, dx, dy)
                        time.sleep(0.14)

        def _read_live_bid_state(prev_1st: int, expect_change_from: Optional[int] = None) -> Tuple[Optional[int], int]:
            cur_1st = prev_1st
            cur_stg: Optional[int] = None
            for _retry in range(2):
                chk_img = self.vision.capture_window(win)
                stg_txt = self.vision.ocr_line(chk_img, "bid_staged_area")
                r1_txt = self.vision.ocr_line(chk_img, "bid_1st_row")
                r1_nums = [n for n in _parse_int_tokens(r1_txt) if n >= 1000]
                if r1_nums and r1_nums[0] % small_step == 0 and r1_nums[0] > cur_1st:
                    cur_1st = r1_nums[0]
                stg_nums = [n for n in _parse_int_tokens(stg_txt) if n >= 1000]
                if stg_nums and stg_nums[0] % small_step == 0:
                    cur_stg = stg_nums[0]
                    # If we just clicked step buttons and digits haven't rolled yet, wait 1 short retry!
                    if expect_change_from is not None and cur_stg == expect_change_from and _retry == 0:
                        time.sleep(0.20)
                        continue
                    break
                if _retry == 0:
                    time.sleep(0.20)
            return cur_stg, cur_1st

        # Re-read live staged bid & 1st right after wake so step delta is exact!
        pre_img = self.vision.capture_window(win)
        pre_staged_txt = self.vision.ocr_line(pre_img, "bid_staged_area")
        pre_r1_txt = self.vision.ocr_line(pre_img, "bid_1st_row")
        pre_r1_nums = [n for n in _parse_int_tokens(pre_r1_txt) if n >= 1000]
        live_1st = obs.current_highest_bid
        if pre_r1_nums and pre_r1_nums[0] % small_step == 0 and pre_r1_nums[0] > live_1st:
            live_1st = pre_r1_nums[0]
        if live_1st > 0 and (live_1st + small_step) > hard_ceiling:
            return f"⚠ 竞价前检测到对手已抬至 {live_1st:,}（超上限 {hard_ceiling:,}），安全放弃！", False, live_1st

        pre_staged_nums = [n for n in _parse_int_tokens(pre_staged_txt) if n >= 1000]
        if pre_staged_nums and pre_staged_nums[0] % small_step == 0:
            curr_staged = pre_staged_nums[0]
        elif obs.staged_my_bid > 0 and obs.staged_my_bid % small_step == 0:
            curr_staged = obs.staged_my_bid
        elif live_1st <= 0:
            curr_staged = profile.starting_bid
        else:
            return f"⚠ 无法确认当前「我的出价」({pre_staged_txt})，安全撤回避免误出价！", False, 0

        # Update desired_bid if opponent raised modestly (still <= hard_ceiling) during wake
        live_min_valid = profile.starting_bid if live_1st <= 0 else (live_1st + small_step)
        desired_bid = max(desired_bid, live_min_valid)
        if desired_bid > hard_ceiling:
            return f"⚠ 现价升至 {live_1st:,}，跟价 {desired_bid:,} > 上限 {hard_ceiling:,}，安全放弃！", False, desired_bid

        delta = desired_bid - curr_staged
        if delta != 0:
            _click_steps(delta)
            time.sleep(0.24)

        live_staged, live_1st = _read_live_bid_state(live_1st, expect_change_from=(curr_staged if delta != 0 else None))

        # Fast in-place +step recovery (canvas is ALREADY awake!):
        # If an opponent raised normally during stepping AND (live_1st + small_step) is still <= hard_ceiling,
        # bump in-place once and re-run ALL 4 hard OCR safety checks before clicking 「确认出价」!
        if (
            live_staged is not None
            and live_staged <= live_1st
            and (live_1st + small_step) <= hard_ceiling
        ):
            bump_target = live_1st + small_step
            bump_delta = bump_target - live_staged
            if bump_delta > 0:
                _click_steps(bump_delta)
                time.sleep(0.24)
                desired_bid = bump_target
                live_staged, live_1st = _read_live_bid_state(live_1st, expect_change_from=live_staged)

        if live_staged is None:
            return "⚠ 确认前 OCR 未读清「我的出价」，触发硬熔断撤回！", False, 0
        if live_staged > hard_ceiling:
            return f"⚠ 防钓鱼硬熔断！面板出价 {live_staged:,} > 上限 {hard_ceiling:,}，绝不点确认！", False, live_staged
        if live_staged > desired_bid + small_step:
            return f"⚠ 防超调熔断！面板出价 {live_staged:,} 超出目标价 {desired_bid:,}，撤回本轮！", False, live_staged
        if live_staged <= live_1st:
            # Opponent raised again (or past ceiling) -> NEVER touch 「最低出价」!
            return f"⚠ 调价期间对手已抬至 {live_1st:,}（>= 面板 {live_staged:,}），安全放弃本拍防钓鱼！", False, live_staged

        cx, cy = self.calibration.center_norm("confirm_bid_btn")
        self.driver.click_norm(win, cx, cy)
        return f"★ 限价「确认出价」{live_staged:,} (防钓鱼安全单次出价)!", True, live_staged

    def step_once(self) -> BotSnapshot:
        """Execute one Sense -> Think -> (optional Act) cycle."""
        now = time.time()
        self.driver.cloud_mode = self.cfg.cloud_mode
        self.driver.cloud_latency_ms = self.cfg.cloud_latency_ms
        win: Optional[WindowInfo] = self.driver.find_zzz_window(preferred_hwnd=self.cfg.preferred_hwnd)
        if win is None:
            snap = BotSnapshot(
                timestamp=now,
                window_found=False,
                window_title="未检测到云绝区零/绝区零窗口",
                phase=GamePhase.UNKNOWN,
                round_num=1,
                seconds_left=0.0,
                observation=None,
                valuation=None,
                bid_decision=None,
                clue_decision=None,
                status_message="未检测到「云·绝区零 / Zenless Zone Zero Cloud」可见窗口。请勿最小化或在上方下拉框选中。",
                total_clues_accumulated=len(self.accumulated_clues),
            )
            if self.on_update:
                self.on_update(snap)
            return snap

        obs, img = self.vision.observe(win)

        # Track live balance & whether we have entered an active match.
        # CRITICAL: Only capture `_match_start_balance` in LOBBY (before entry fees like 50k/200k are deducted!).
        if obs.my_balance is not None and obs.my_balance > 0:
            self._latest_balance = obs.my_balance
            if obs.phase == GamePhase.LOBBY and not self._in_match:
                self._match_start_balance = obs.my_balance

        if obs.phase in (
            GamePhase.PERSONAL_CLUE,
            GamePhase.PUBLIC_CLUE,
            GamePhase.RARE_CLUE_AUCTION,
            GamePhase.FINAL_AUCTION,
            GamePhase.BID_ALERT_MODAL,
            GamePhase.SETTLEMENT,
            GamePhase.WAREHOUSE_MODAL,
        ):
            if not self._in_match and self._match_start_balance is None and self._latest_balance is not None:
                self._match_start_balance = self._latest_balance
            self._in_match = True

        # Track true highest round reached in this match!
        # CRITICAL FIX: 「最终拍卖」 banner does NOT contain "第X回合", so obs.round_num defaults to 1.
        # Carrying forward `_max_round_seen` prevents normal 4-round matches from triggering Round 1 Early-Blitz P35 clamps!
        if obs.phase in (GamePhase.PERSONAL_CLUE, GamePhase.PUBLIC_CLUE, GamePhase.RARE_CLUE_AUCTION):
            self._max_round_seen = max(self._max_round_seen, obs.round_num)
        elif obs.phase == GamePhase.FINAL_AUCTION:
            obs.round_num = max(self._max_round_seen, 4 if obs.revealed_tiles_count >= 55 else self._max_round_seen)

        # Accumulate clues
        for cl in obs.parsed_clues:
            self.add_manual_clue(cl)

        # Track opponent raises & enforce monotonic Final Auction highest-bid floor!
        curr_bid_ocr_glitch = False
        if obs.phase == GamePhase.FINAL_AUCTION:
            step_unit = max(1_000, obs.small_bid_step or ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"]).min_increment)
            raw_bid = obs.current_highest_bid
            if raw_bid > 0 and (raw_bid % step_unit != 0):
                # Mid-roll / garbled OCR digit (not a legal multiple of small_step) -> never act on it!
                curr_bid_ocr_glitch = True
                obs.current_highest_bid = self._auction_highest_bid
            elif raw_bid < self._auction_highest_bid:
                # Transient OCR drop (e.g. reading 0 when 1st is already 320,000!) -> preserve floor & skip bidding!
                curr_bid_ocr_glitch = True
                obs.current_highest_bid = self._auction_highest_bid
            elif raw_bid > self._auction_highest_bid:
                self._auction_highest_bid = raw_bid

        if obs.current_highest_bid > self._last_highest_bid and not obs.am_i_highest_bidder:
            self.opponent_history.append(("通用", obs.current_highest_bid))
            self._last_highest_bid = obs.current_highest_bid

        # CRITICAL: Always trust live OCR 「可出价次数」 directly instead of drifting local counters!
        if obs.my_bids_used_known:
            self.my_bids_used = obs.my_bids_used

        # Returning to LOBBY from a match: log exact wallet_delta enriched with captured settlement box_value/winner_cost!
        if obs.phase == GamePhase.LOBBY and self._in_match:
            if not self._match_result_saved and self._match_start_balance is not None and obs.my_balance is not None:
                delta = obs.my_balance - self._match_start_balance
                won_flag = bool(self._saw_warehouse_modal or self._last_settlement_won)
                has_gt = self._last_settlement_box_value is not None
                self.append_match_result({
                    "ts": now,
                    "room": self.cfg.room,
                    "won": won_flag,
                    "box_value": self._last_settlement_box_value,
                    "winner_cost": self._last_settlement_winner_cost,
                    "my_net_profit": delta,
                    "sunk_cost": self.sunk_cost,
                    "model_v_mean": self._last_v_mean,
                    "balance_after": obs.my_balance,
                    "source": "wallet_delta+settlement_ocr" if has_gt else "wallet_delta",
                })
                self._match_result_saved = True
            self.reset_match()

        # Run Bayesian Valuation
        val_res: Optional[ValuationResult] = None
        if obs.phase in (
            GamePhase.PERSONAL_CLUE,
            GamePhase.PUBLIC_CLUE,
            GamePhase.RARE_CLUE_AUCTION,
            GamePhase.FINAL_AUCTION,
        ):
            state = BoardState(
                room=self.cfg.room,
                round_num=obs.round_num,
                my_bidder=self.cfg.my_bidder,
                opponent_bidders=list(self.cfg.opponent_bidders),
                items=obs.board_items,
                clues=list(self.accumulated_clues),
                ui_min_value=obs.ui_min_value,
                ui_max_value=obs.ui_max_value,
                bottom_most_row_exclusive=obs.bottom_most_row_exclusive,
                board_fully_segmented=False,
            )
            val_res = self.val_engine.evaluate(state)
            self._last_v_mean = int(round(val_res.v_mean))
        else:
            state = BoardState(room=self.cfg.room, round_num=obs.round_num, my_bidder=self.cfg.my_bidder)

        balance = obs.my_balance if obs.my_balance is not None else self.cfg.default_balance
        bid_dec: Optional[BidDecision] = None
        clue_dec: Optional[ClueDecision] = None
        action_executed = ""
        can_act = self.cfg.auto_click_enabled and (now - self._last_action_ts >= self.cfg.action_cooldown_sec)

        # ---------------- PHASE 0: MATCH CONFIRM (匹配成功 -> 秒点准备!) ----------------
        if obs.phase == GamePhase.MATCH_CONFIRM:
            if self.cfg.auto_click_enabled and (now - self._last_ready_click_ts >= 1.2):
                px, py = self.calibration.center_norm("match_confirm_ready_btn")
                sx, sy = self.driver.click_cloud_button(win, px, py, idempotent=True, gap_sec=0.28)
                self._ready_retry_count += 1
                self._last_ready_click_ts = time.time()
                self._last_action_ts = time.time()
                action_executed = f"匹配成功！已双击确认「准备」({sx},{sy})"
                self._log_event({
                    "ts": now, "event": "click_ready", "attempt": self._ready_retry_count,
                    "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                })

        # ---------------- PHASE 0.5: BID ALERT MODAL (出价过低/次数上限弹窗 -> 秒点「✓ 确定」!) ----------------
        elif obs.phase == GamePhase.BID_ALERT_MODAL:
            raw_alert = " ".join(obs.raw_ocr_lines.get("phase_banner", []))
            if "次数已达上限" in raw_alert or "上限" in raw_alert:
                self.my_bids_used = 5
            if self.cfg.auto_click_enabled and (now - self._last_alert_click_ts >= 0.55):
                ax, ay = self.calibration.center_norm("bid_alert_confirm_btn")
                sx, sy = self.driver.click_cloud_button(win, ax, ay, idempotent=True, gap_sec=0.22)
                self._last_alert_click_ts = time.time()
                self._last_action_ts = time.time() - 0.85  # Resume Final Auction fast after dismissing!
                action_executed = f"检测到「出价过低」提示弹窗，已自动点击「确定」({sx},{sy})！"
                self._log_event({
                    "ts": now, "event": "bid_alert_confirm",
                    "raw": obs.raw_ocr_lines.get("phase_banner", []),
                    "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                })

        # ---------------- PHASE 1: LOBBY (按余额自动换场 + 确认黄框已切到目标场次 -> 再点匹配!) ----------------
        elif obs.phase == GamePhase.LOBBY:
            self._ready_retry_count = 0
            # Bankroll-based automatic room promotion / demotion (strictly in LOBBY between matches!)
            if self.cfg.auto_room_switch and obs.my_balance is not None and obs.my_balance > 0:
                desired_room = self.compute_target_room(obs.my_balance, now=now)
                if desired_room != self.cfg.room:
                    prev_room = self.cfg.room
                    self.cfg.room = desired_room
                    self.cfg.hard_max_bid_cap = ROOM_DEFAULT_BID_CAPS.get(desired_room, self.cfg.hard_max_bid_cap)
                    self._room_select_attempts = 0
                    action_executed = (
                        f"💰 余额 {obs.my_balance:,} 达标！自动换场：{prev_room} → {desired_room} "
                        f"(止损红线自动调整至 {self.cfg.hard_max_bid_cap:,})"
                    )
                    self._log_event({
                        "ts": now, "event": "auto_room_switch",
                        "prev_room": prev_room, "new_room": desired_room,
                        "balance": obs.my_balance, "new_bid_cap": self.cfg.hard_max_bid_cap,
                    })

            if can_act and self.cfg.auto_requeue:
                room_key = {"大众场": "lobby_public_btn", "新贵场": "lobby_rising_btn", "富豪场": "lobby_high_btn"}.get(
                    self.cfg.room, "lobby_public_btn"
                )
                rx, ry = self.calibration.center_norm(room_key)
                if obs.lobby_selected_room != self.cfg.room:
                    self._room_select_attempts += 1
                    # Safety guard: if higher-tier room fails to select 4 times (e.g. locked or insufficient entry),
                    # step down 1 tier with 30-min backoff so overnight auto-farming NEVER gets stuck!
                    if self._room_select_attempts >= 4 and self.cfg.auto_room_switch and self.cfg.room != "大众场":
                        failed_room = self.cfg.room
                        fallback_room = "新贵场" if failed_room == "富豪场" else "大众场"
                        self.cfg.room = fallback_room
                        self.cfg.hard_max_bid_cap = ROOM_DEFAULT_BID_CAPS.get(fallback_room, 800_000)
                        self._room_select_attempts = 0
                        self._room_upgrade_backoff_until = now + 1800.0
                        action_executed = f"⚠ 无法选中「{failed_room}」(可能未解锁/余额门槛不足)，已回退至「{fallback_room}」(30分钟后再试)"
                        self._log_event({
                            "ts": now, "event": "auto_room_fallback",
                            "failed_room": failed_room, "fallback_room": fallback_room,
                            "balance": obs.my_balance,
                        })
                        self._last_action_ts = time.time() - 0.5
                    else:
                        # Target room is NOT yet highlighted yellow -> double-tap target room card FIRST!
                        self.driver.click_cloud_button(win, rx, ry, idempotent=True, gap_sec=0.26)
                        self._last_action_ts = time.time() - 0.6
                        action_executed = f"大厅检测到当前选中「{obs.lobby_selected_room or '未知'}」，先切换至「{self.cfg.room}」..."
                        self._log_event({
                            "ts": now, "event": "click_lobby_select_room",
                            "prev_room": obs.lobby_selected_room, "target_room": self.cfg.room,
                            "attempt": self._room_select_attempts,
                            "diag": self.driver.last_click_diag,
                        })
                else:
                    self._room_select_attempts = 0
                    mx, my = self.calibration.center_norm("match_ready_btn")
                    # Confirmed yellow border on target room! Wake on room card -> 0.35s -> single tap 匹配!
                    self.driver.click_cloud_button(win, mx, my, idempotent=False, wake_norm=(rx, ry), gap_sec=0.35)
                    self.reset_match()
                    self._last_action_ts = time.time() + 4.5
                    action_executed = f"大厅已确认选中「{self.cfg.room}」并点击匹配！"
                    self._log_event({
                        "ts": now, "event": "click_lobby_match", "room": self.cfg.room,
                        "selected_room": obs.lobby_selected_room, "diag": self.driver.last_click_diag,
                    })

        # ---------------- PHASE 2: PERSONAL CLUE (线索购买 -> 买完/跳过并确保点出「继续」绿勾!) ----------------
        elif obs.phase == GamePhase.PERSONAL_CLUE and val_res is not None:
            if obs.clue_candidates:
                clue_dec = self.clue_engine.choose_personal_clue(
                    obs.clue_candidates, state, val_res, balance, clue_spent_so_far=self.sunk_cost
                )
            if can_act and not obs.my_ready_checked:
                buy_tries = self._personal_buy_attempts.get(obs.round_num, 0)
                if (
                    not obs.personal_bought_this_round
                    and clue_dec
                    and clue_dec.action == "BUY"
                    and clue_dec.target_index is not None
                    and buy_tries < 2
                ):
                    btn_key = f"clue_btn_{clue_dec.target_index + 1}"
                    bx, by = self.calibration.center_norm(btn_key)
                    self.driver.click_cloud_button(win, bx, by, idempotent=True, gap_sec=0.26)
                    self._personal_buy_attempts[obs.round_num] = buy_tries + 1
                    if obs.round_num not in self._personal_cost_counted_rounds:
                        self.sunk_cost += clue_dec.max_bid
                        self._personal_cost_counted_rounds.add(obs.round_num)
                    # Wait for revealed answer text, capture any numeric clue we just paid for, then tap 「继续」!
                    time.sleep(0.50)
                    revealed_clue_txt = ""
                    try:
                        from ..model.clues import parse_clue_text
                        after_img = self.vision.capture_window(win)
                        card_after = self.vision.ocr_line(after_img, f"clue_card_{clue_dec.target_index + 1}")
                        panel_after = self.vision.ocr_line(after_img, "clue_log_panel")
                        for cand_txt in (card_after, panel_after):
                            cl_rev = parse_clue_text(cand_txt, source="personal")
                            if cl_rev:
                                self.add_manual_clue(cl_rev)
                                revealed_clue_txt = cl_rev.raw_text
                    except Exception:
                        pass
                    cx, cy = self.calibration.center_norm("confirm_bid_btn")
                    self.driver.click_norm(win, cx, cy)
                    self._last_action_ts = time.time()
                    action_executed = (
                        f"第{obs.round_num}回合：已买线索[{clue_dec.target_index+1}]并读取「{revealed_clue_txt}」！"
                        if revealed_clue_txt
                        else f"第{obs.round_num}回合：已自动购买线索[{clue_dec.target_index+1}]并点击继续！"
                    )
                    self._log_event({
                        "ts": now, "event": "personal_buy", "round": obs.round_num,
                        "idx": clue_dec.target_index, "cost": clue_dec.max_bid,
                        "voi": round(clue_dec.expected_voi), "attempt": buy_tries + 1,
                        "revealed_clue": revealed_clue_txt,
                        "diag": self.driver.last_click_diag,
                    })
                elif obs.personal_bought_this_round or (clue_dec and clue_dec.action == "SKIP") or buy_tries >= 2:
                    # Either already bought (1/1) or skipping -> reliably double-tap 「继续」 until 1P gets green check!
                    cx, cy = self.calibration.center_norm("confirm_bid_btn")
                    self.driver.click_cloud_button(win, cx, cy, idempotent=True, gap_sec=0.26)
                    self._last_action_ts = time.time()
                    action_executed = (
                        f"第{obs.round_num}回合：已购线索，自动点击「继续」！"
                        if obs.personal_bought_this_round
                        else f"第{obs.round_num}回合：个人线索不划算，自动跳过并点击「继续」！"
                    )
                    self._log_event({
                        "ts": now, "event": "personal_continue", "round": obs.round_num,
                        "bought": obs.personal_bought_this_round, "diag": self.driver.last_click_diag,
                    })

        # ---------------- PHASE 3: PUBLIC CLUE (公共线索 -> 解析 + 爆灯判断 + 确保点出「继续」绿勾!) ----------------
        elif obs.phase == GamePhase.PUBLIC_CLUE and val_res is not None:
            ctx = AuctionContext(
                current_highest_bid=0,
                am_i_highest_bidder=False,
                my_balance=balance,
                my_bids_used=self.my_bids_used,
                sunk_cost=self.sunk_cost,
                seconds_left=obs.seconds_left,
                early_bid_already_used=self._early_used,
                is_final_auction=False,
                risk_mode=self.cfg.risk_mode,
            )
            bid_dec = self.bid_engine.decide_early_auction(val_res, state, ctx)
            if can_act and not obs.my_ready_checked:
                if bid_dec.action == "TRIGGER_EARLY_AUCTION" and not self._early_used:
                    ex, ey = self.calibration.center_norm("early_auction_btn")
                    self.driver.click_cloud_button(win, ex, ey, idempotent=True, gap_sec=0.26)
                    self._early_used = True
                    self.sunk_cost += bid_dec.recommended_bid
                    action_executed = "★ 已自动触发提前竞拍(爆灯)！"
                    self._log_event({
                        "ts": now, "event": "early_auction", "round": obs.round_num,
                        "fee": bid_dec.recommended_bid, "diag": self.driver.last_click_diag,
                    })
                else:
                    cx, cy = self.calibration.center_norm("confirm_bid_btn")
                    self.driver.click_cloud_button(win, cx, cy, idempotent=True, gap_sec=0.26)
                    action_executed = f"第{obs.round_num}回合公共线索已读取，自动点击「继续」！"
                    self._log_event({
                        "ts": now, "event": "public_continue", "round": obs.round_num,
                        "clues": [c.raw_text for c in obs.parsed_clues], "diag": self.driver.last_click_diag,
                    })
                self._last_action_ts = time.time()

        # ---------------- PHASE 4: RARE CLUE AUCTION (线索拍卖 -> 唤醒面板+精准单点「竞价」不连点!) ----------------
        elif obs.phase == GamePhase.RARE_CLUE_AUCTION and val_res is not None and obs.clue_candidates:
            clue_dec = self.clue_engine.decide_rare_clue_auction(
                obs.clue_candidates,
                state,
                val_res,
                balance,
                seconds_left=obs.seconds_left,
                currently_leading_index=obs.leading_rare_clue_index,
                clue_spent_so_far=self.sunk_cost,
            )
            if can_act and clue_dec.action in ("BID", "WAIT_BLITZ_3S") and clue_dec.target_index is not None:
                # Always bid on the target rare clue button (NEVER click early_auction_btn during rare clue auction!)
                btn_key = f"clue_btn_{clue_dec.target_index + 1}"
                bx, by = self.calibration.center_norm(btn_key)
                wx, wy = self.calibration.center_norm("neutral_wake_pt")
                # Wake WebRTC on harmless dark header, then send EXACTLY ONE click on 「竞价」!
                self.driver.click_cloud_button(win, bx, by, idempotent=False, wake_norm=(wx, wy), gap_sec=0.26)
                cand_cost = 0
                for c in obs.clue_candidates:
                    if c.index == clue_dec.target_index:
                        cand_cost = int(c.cost)
                        break
                prev_round_rare = self._rare_bid_max_by_round.get(obs.round_num, 0)
                if cand_cost > prev_round_rare:
                    self.sunk_cost += (cand_cost - prev_round_rare)
                    self._rare_bid_max_by_round[obs.round_num] = cand_cost
                action_executed = f"已自动竞价珍贵线索[{clue_dec.target_index+1}] (现价 {cand_cost:,} / 上限 {clue_dec.max_bid:,})"
                self._log_event({
                    "ts": now, "event": "rare_bid", "round": obs.round_num,
                    "idx": clue_dec.target_index, "cost": cand_cost, "max_bid": clue_dec.max_bid,
                    "leading_idx": obs.leading_rare_clue_index,
                    "cands": [(c.title, c.cost) for c in obs.clue_candidates],
                    "diag": self.driver.last_click_diag,
                })
                self._last_action_ts = time.time() + 0.4

        # ---------------- PHASE 5: FINAL AUCTION (最终拍卖 -> 同步真实可出价次数 + 按钮双点保稳出价!) ----------------
        elif obs.phase == GamePhase.FINAL_AUCTION and val_res is not None:
            ctx = AuctionContext(
                current_highest_bid=obs.current_highest_bid,
                am_i_highest_bidder=obs.am_i_highest_bidder,
                my_balance=balance,
                my_bids_used=self.my_bids_used,
                sunk_cost=self.sunk_cost,
                seconds_left=obs.seconds_left,
                min_increment=obs.small_bid_step,
                opponent_bid_history=list(self.opponent_history),
                early_bid_already_used=self._early_used,
                is_final_auction=True,
                risk_mode=self.cfg.risk_mode,
            )
            bid_dec = self.bid_engine.decide_final_bid(val_res, state, ctx)
            safe_ceiling = min(self.cfg.hard_max_bid_cap, bid_dec.max_optimal_bid)
            safe_bid = min(bid_dec.recommended_bid, safe_ceiling)
            if can_act and not curr_bid_ocr_glitch and obs.seconds_left >= 1.2 and bid_dec.action in ("BID", "BAIT") and safe_bid > obs.current_highest_bid:
                action_executed, submitted, sent_amount = self._execute_button_bid(win, obs, safe_bid, hard_ceiling=safe_ceiling)
                if submitted and not obs.my_bids_used_known:
                    self.my_bids_used += 1
                if submitted:
                    self._last_highest_bid = max(self._last_highest_bid, sent_amount)
                    self._auction_highest_bid = max(self._auction_highest_bid, sent_amount)
                    self._last_action_ts = time.time()
                else:
                    # Short retry cooldown on safe abort so normal raises still respond fast!
                    self._last_action_ts = time.time() - self.cfg.action_cooldown_sec * 0.65
                self._log_event({
                    "ts": now, "event": "auto_bid" if submitted else "auto_bid_aborted",
                    "room": self.cfg.room, "bid": sent_amount, "target_bid": safe_bid,
                    "curr_bid": obs.current_highest_bid, "staged_bid": obs.staged_my_bid,
                    "bids_used": self.my_bids_used, "secs": obs.seconds_left,
                    "v_mean": round(val_res.v_mean), "b_star": bid_dec.max_optimal_bid,
                    "god_clue": val_res.god_clue_active, "diag": self.driver.last_click_diag,
                })

        # ---------------- PHASE 6: SETTLEMENT (结算 -> 缓存盒内真值与成交价 + 回大厅用精确余额差落盘!) ----------------
        elif obs.phase == GamePhase.SETTLEMENT:
            prof_cur = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"])
            min_sane_box = int(prof_cur.typical_value_mean * 0.25)
            sane_box_val = (
                obs.settlement_box_value
                if (obs.settlement_box_value is not None and obs.settlement_box_value >= min_sane_box)
                else None
            )
            box_still_counting = False
            if sane_box_val is not None:
                if self._prev_settlement_box_sample != sane_box_val:
                    # Wait 1 poll (~0.35s) for count-up animation (e.g. 156,000 -> 399,950) to settle!
                    box_still_counting = True
                    self._prev_settlement_box_sample = sane_box_val
                self._last_settlement_box_value = max(self._last_settlement_box_value or 0, sane_box_val)
                if obs.settlement_winner_cost is not None:
                    self._last_settlement_winner_cost = obs.settlement_winner_cost
                if obs.settlement_won is not None:
                    self._last_settlement_won = bool(obs.settlement_won)
                if not box_still_counting and self._settlement_logged_val != self._last_settlement_box_value:
                    self._log_event({
                        "ts": now, "event": "settlement", "room": self.cfg.room,
                        "won": obs.settlement_won, "actual_box_value": self._last_settlement_box_value,
                        "winner_cost": obs.settlement_winner_cost, "my_profit": obs.settlement_my_profit,
                        "sunk_cost": self.sunk_cost,
                    })
                    self._settlement_logged_val = self._last_settlement_box_value
            if can_act and not box_still_counting:
                if obs.settlement_animating or (sane_box_val is None and obs.settlement_winner_cost is None):
                    # Single tap (wake on header -> skip hint) so we fast-forward animation WITHOUT skipping the result!
                    sx, sy = self.calibration.center_norm("settlement_skip_hint")
                    self.driver.click_cloud_button(win, sx, sy, idempotent=False, wake_norm=(0.25, 0.25), gap_sec=0.22)
                    action_executed = "结算开盒动画中，已自动跳过动画并等待读取完整收益..."
                    self._log_event({
                        "ts": now, "event": "settlement_skip_anim",
                        "diag": self.driver.last_click_diag,
                    })
                    self._last_action_ts = time.time() - 0.5
                else:
                    nx, ny = self.calibration.center_norm("settlement_next_btn")
                    self.driver.click_cloud_button(win, nx, ny, idempotent=True, gap_sec=0.28)
                    tag = "🏆 获拍" if obs.settlement_won else "未拍"
                    action_executed = f"结算完成 ({tag} | 盲盒 {obs.settlement_box_value or 0:,})，已点「下一步」！"
                    self._log_event({
                        "ts": now, "event": "settlement_next",
                        "won": obs.settlement_won, "box_val": obs.settlement_box_value,
                        "wcost": obs.settlement_winner_cost,
                        "my_profit": obs.settlement_my_profit, "diag": self.driver.last_click_diag,
                    })
                    self._last_action_ts = time.time()

        # ---------------- PHASE 7: WAREHOUSE MODAL (获拍后「放入研究站仓库」弹窗 -> 双点「下一步」转化硬币!) ----------------
        elif obs.phase == GamePhase.WAREHOUSE_MODAL:
            self._saw_warehouse_modal = True
            if can_act:
                wx, wy = self.calibration.center_norm("warehouse_next_btn")
                self.driver.click_cloud_button(win, wx, wy, idempotent=True, gap_sec=0.28)
                action_executed = "🏆 获拍后「研究站仓库转化」弹窗，已自动点击「下一步」回大厅！"
                self._log_event({
                    "ts": now, "event": "warehouse_next",
                    "diag": self.driver.last_click_diag,
                })
                self._last_action_ts = time.time()

        self._save_debug_atomic(img, win, obs, now, action_executed=action_executed)

        msg = (
            f"已锁定 {win.title} ({win.width}×{win.height}) | 阶段: {obs.phase.value} R{obs.round_num} ({obs.seconds_left:.0f}s) | "
            f"{'🤖 全自动操控中' if self.cfg.auto_click_enabled else '👁 仅辅助建议'}"
        )
        snap = BotSnapshot(
            timestamp=now,
            window_found=True,
            window_title=f"{win.title} ({win.width}×{win.height})",
            phase=obs.phase,
            round_num=obs.round_num,
            seconds_left=obs.seconds_left,
            observation=obs,
            valuation=val_res,
            bid_decision=bid_dec,
            clue_decision=clue_dec,
            status_message=msg,
            action_executed=action_executed,
            total_clues_accumulated=len(self.accumulated_clues),
            accumulated_clue_texts=[c.raw_text for c in self.accumulated_clues],
            my_bids_used=self.my_bids_used,
            sunk_cost=self.sunk_cost,
            latest_balance=self._latest_balance,
            match_results_version=self._results_version,
            active_room=self.cfg.room,
            active_bid_cap=self.cfg.hard_max_bid_cap,
        )
        if self.on_update:
            self.on_update(snap)
        return snap

    def _loop(self) -> None:
        last_f8 = False
        last_f9 = False
        while self._running:
            if is_key_pressed(VK_F10):
                self.cfg.auto_click_enabled = False
                self._running = False
                break
            f8 = is_key_pressed(VK_F8)
            if f8 and not last_f8:
                self.cfg.auto_click_enabled = not self.cfg.auto_click_enabled
            last_f8 = f8
            f9 = is_key_pressed(VK_F9)
            if f9 and not last_f9:
                self.cfg.auto_click_enabled = not self.cfg.auto_click_enabled
            last_f9 = f9

            try:
                self.step_once()
            except Exception as e:
                if self.on_update:
                    self.on_update(
                        BotSnapshot(
                            timestamp=time.time(),
                            window_found=False,
                            window_title="运行异常",
                            phase=GamePhase.UNKNOWN,
                            round_num=1,
                            seconds_left=0.0,
                            observation=None,
                            valuation=None,
                            bid_decision=None,
                            clue_decision=None,
                            status_message=f"循环捕获异常: {e}",
                        )
                    )
            time.sleep(self.cfg.poll_interval_sec)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
