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
from .red_collection import RedCollectionDB
from .vision import FrameObservation, GamePhase, ScreenVision
from .win32_driver import VK_F8, VK_F9, VK_F10, VK_RETURN, VK_SPACE, Win32Driver, WindowInfo, is_key_pressed


ROOM_DEFAULT_BID_CAPS = {
    "大众场": 800_000,
    "新贵场": 4_500_000,
    "富豪场": 9_500_000,  # Live 富豪场 boxes hit 10M+ (#171 actual 10,006,800); B* still caps small boxes dynamically
}


def _is_valid_bid_grid(val: int, start_bid: int, step: int) -> bool:
    """
    Validate OCR bid number against exact ZZZ 3.4 server price grid: `start_bid + k * step`.
    Critical for 富豪场 where start_bid=600,000 and step=500,000 (legal bids 600k, 1.1M, ..., 3.6M
    are congruent to 100k mod 500k and NEVER divisible by 500k!).
    """
    if val <= 0 or step <= 0:
        return False
    if start_bid > 0 and val >= start_bid and ((val - start_bid) % step == 0):
        return True
    if start_bid <= 0 and val >= step and (val % step == 0):
        return True
    return False


_MAX_SINGLE_JUMP_BY_ROOM = {
    "大众场": 3_500_000,
    "新贵场": 8_500_000,
    "富豪场": 16_000_000,
}


def is_plausible_balance_ocr(new_bal: int, ref_bal: Optional[int], room_name: str = "富豪场") -> bool:
    """
    Reject single-frame RapidOCR dropped/extra-digit wallet glitches (e.g. `28,888,998` -> `2,888,998`,
    missing one `'8'`, which would poison ledger profits with -26.1M and trigger a false room downgrade).
    """
    if new_bal <= 0:
        return False
    if ref_bal is None or ref_bal < 1_000_000:
        return True
    max_jump = _MAX_SINGLE_JUMP_BY_ROOM.get(room_name, 16_000_000)
    diff = abs(new_bal - ref_bal)
    if diff > max_jump:
        return False
    # Catch 1-digit drop on mid-size balances even if diff <= max_jump (e.g. 9,888,000 -> 988,000)
    if ref_bal >= 4_000_000 and new_bal < int(ref_bal * 0.22):
        return False
    # Catch extra appended digit (x8~x12 spike)
    if new_bal > int(ref_bal * 4.5) and diff > 3_000_000:
        return False
    return True


_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
_LATEST_DEBUG_PRIORITY = {
    "last_warehouse_modal.png": 0,
    "last_warehouse_modal.jpg": 0,
    "last_settlement.png": 1,
    "last_settlement.jpg": 1,
    "latest_frame.png": 2,
    "latest_frame.jpg": 2,
}


def prune_runtime_image_storage(
    data_dir: str,
    max_bytes: int,
    stale_tmp_sec: float = 30.0,
) -> Tuple[int, int]:
    """
    Enforce a strict total-byte ceiling across runtime screenshot folders
    (`data/live_debug` and `data/settlement_shots`) while NEVER touching static assets
    (`icons/`, `collection_red_refs/`, `catalog.*`, `red_collection.json`, `match_results.jsonl`).

    Eviction order (oldest first within each tier):
      0. Archived debug captures in `live_debug` (e.g. `warehouse_*.png` / `warehouse_*.jpg`).
      1. Oldest match settlement thumbnails in `settlement_shots` (`match_<seq>.jpg`).
      2. Current rolling debug frames (`last_warehouse_modal` -> `last_settlement` -> `latest_frame`),
         only if the quota is smaller than those 3 files combined.

    Returns `(deleted_count, remaining_bytes)`.
    """
    budget = max(0, int(max_bytes))
    now = time.time()
    live_debug_dir = os.path.join(data_dir, "live_debug")
    shots_dir = os.path.join(data_dir, "settlement_shots")
    # entries: (tier, sort_key, size_bytes, full_path)
    entries: List[Tuple[int, Tuple, int, str]] = []
    deleted = 0

    for folder, is_shots in ((live_debug_dir, False), (shots_dir, True)):
        if not os.path.isdir(folder):
            continue
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for fn in names:
            fp = os.path.join(folder, fn)
            low = fn.lower()
            try:
                st = os.stat(fp)
            except OSError:
                continue
            if not os.path.isfile(fp):
                continue
            # Clean stale crashed atomic-write temp files first
            if low.endswith(".tmp") or ".tmp." in low:
                if now - st.st_mtime >= stale_tmp_sec:
                    try:
                        os.remove(fp)
                        deleted += 1
                    except OSError:
                        pass
                continue
            if not low.endswith(_IMAGE_EXTS):
                continue
            if is_shots:
                if low.startswith("match_") and low.endswith(".jpg") and low[6:-4].isdigit():
                    sort_key: Tuple = (0, int(low[6:-4]), st.st_mtime, fn)
                else:
                    sort_key = (1, 0, st.st_mtime, fn)
                entries.append((1, sort_key, st.st_size, fp))
            elif low in _LATEST_DEBUG_PRIORITY:
                entries.append((2, (_LATEST_DEBUG_PRIORITY[low], st.st_mtime, fn), st.st_size, fp))
            else:
                entries.append((0, (st.st_mtime, fn), st.st_size, fp))

    total = sum(e[2] for e in entries)
    if total <= budget:
        return deleted, total

    entries.sort(key=lambda e: (e[0], e[1]))
    for _tier, _skey, size, fp in entries:
        if total <= budget:
            break
        try:
            os.remove(fp)
            total -= size
            deleted += 1
        except OSError:
            pass
    return deleted, max(0, total)


def trim_jsonl_if_oversized(
    path: str,
    max_bytes: int = 20 * 1024 * 1024,
    keep_bytes: int = 10 * 1024 * 1024,
) -> bool:
    """Keep the newest newline-aligned `keep_bytes` of an append-only JSONL log if it exceeds `max_bytes`."""
    try:
        if not os.path.isfile(path):
            return False
        sz = os.path.getsize(path)
        if sz <= max_bytes or keep_bytes <= 0:
            return False
        start = max(0, sz - keep_bytes)
        tmp = path + ".trim.tmp"
        with open(path, "rb") as rf:
            rf.seek(start)
            if start > 0:
                rf.readline()  # discard partial first line
            with open(tmp, "wb") as wf:
                while True:
                    chunk = rf.read(256 * 1024)
                    if not chunk:
                        break
                    wf.write(chunk)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


@dataclass
class BotConfig:
    room: str = "大众场"
    my_bidder: str = "叶瞬光"
    opponent_bidders: List[str] = field(default_factory=lambda: ["通用", "通用", "通用"])
    risk_mode: str = "balanced"            # conservative | balanced | aggressive
    auto_click_enabled: bool = False       # False = Assist HUD only; True = Full-Auto!
    auto_requeue: bool = False             # Auto-click room + 匹配 after settlement
    auto_room_switch: bool = True          # Auto promote/demote room tier in LOBBY by live balance
    auto_claim_rewards: bool = True        # Auto-claim weekly/season tasks in LOBBY (拍卖任务 -> 一键领取)
    auto_keep_red_collection: bool = True  # Auto-select uncollected Tab-1 red items in WAREHOUSE_MODAL when balance safe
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
    background_click_mode: bool = True           # macOS: send clicks via CGEventPostToPid without stealing mouse/focus
    max_image_storage_mb: int = 50               # Hard cap for data/live_debug + data/settlement_shots
    debug_frame_disk_interval_sec: float = 300.0 # Write latest_frame.png to disk at most once per N sec (0=RAM only)
    preferred_hwnd: Optional[int] = None

    _PERSIST_FIELDS = (
        "room", "my_bidder", "risk_mode", "auto_click_enabled", "auto_requeue",
        "auto_room_switch", "auto_claim_rewards", "auto_keep_red_collection",
        "rising_upgrade_balance", "rising_downgrade_balance",
        "high_upgrade_balance", "high_downgrade_balance",
        "hard_max_bid_cap", "poll_interval_sec", "action_cooldown_sec",
        "cloud_mode", "cloud_latency_ms", "background_click_mode",
        "max_image_storage_mb", "debug_frame_disk_interval_sec",
    )

    @classmethod
    def default_config_path(cls) -> str:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        return os.path.join(root, "data", "user_config.json")

    @classmethod
    def load_user_config(cls, path: Optional[str] = None) -> "BotConfig":
        cfg = cls()
        fp = path or cls.default_config_path()
        if not os.path.isfile(fp):
            return cfg
        try:
            with open(fp, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return cfg
            for k in cls._PERSIST_FIELDS:
                if k not in raw:
                    continue
                val = raw[k]
                if k == "room" and val not in ROOM_PROFILES:
                    continue
                if k == "risk_mode" and val not in ("conservative", "balanced", "aggressive"):
                    continue
                if k == "max_image_storage_mb":
                    try:
                        val = max(10, min(2048, int(val)))
                    except (TypeError, ValueError):
                        continue
                if k == "debug_frame_disk_interval_sec":
                    try:
                        val = max(0.0, min(86400.0, float(val)))
                    except (TypeError, ValueError):
                        continue
                if val is not None:
                    setattr(cfg, k, val)
        except Exception:
            pass
        return cfg

    def save_user_config(self, path: Optional[str] = None) -> None:
        fp = path or self.default_config_path()
        try:
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            data = {k: getattr(self, k) for k in self._PERSIST_FIELDS}
            tmp = fp + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, fp)
        except Exception:
            pass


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
        self.red_collection = RedCollectionDB()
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
        self._last_settlement_winner_name: Optional[str] = None
        self._last_settlement_winner_cost: Optional[int] = None
        self._last_settlement_winner_profit: Optional[int] = None
        self._last_settlement_my_profit: Optional[int] = None
        self._last_settlement_won: Optional[bool] = None
        self._last_settlement_others: List[Dict[str, Any]] = []
        self._settlement_first_seen_ts: Optional[float] = None
        self._settlement_skip_clicked: bool = False
        self._settlement_stable_polls: int = 0
        self._settlement_complete_captured: bool = False
        self._pending_settlement_img: Optional[Any] = None
        self._match_start_balance: Optional[int] = None
        self._latest_balance: Optional[int] = None
        self._lobby_match_clicked: bool = False
        self._last_saved_balance_after: Optional[int] = None
        self._last_v_mean: Optional[int] = None
        self._last_v_median: Optional[int] = None
        self._last_b_star: Optional[int] = None
        self._last_uncertainty: Optional[float] = None
        self._last_god_clue: bool = False
        self._last_ui_min: Optional[int] = None
        self._last_ui_max: Optional[int] = None
        self._my_bid_history: List[int] = []
        self._final_bid_board_best: Dict[str, Dict[str, Any]] = {}
        self._match_result_saved: bool = False
        self._saw_warehouse_modal: bool = False
        self._warehouse_red_checked: bool = False
        self._kept_red_items: List[Dict[str, Any]] = []
        self._pending_warehouse_mark_picks: List[Any] = []
        self._bal_outlier_val: Optional[int] = None
        self._bal_outlier_streak: int = 0
        self._lobby_wait_bal_ticks: int = 0
        self._saved_settlement_shot: bool = False
        self._observed_start_bid: Optional[int] = None
        self._fa_val_cache: Tuple[Any, Optional[ValuationResult]] = (None, None)
        self._results_version: int = 0
        self._room_select_attempts: int = 0
        self._room_upgrade_backoff_until: float = 0.0
        self._last_task_check_ts: float = time.time()
        self._task_check_cooldown_until: float = 0.0
        self._matches_since_task_check: int = 2  # Sweep once after 1st match post-launch, then every 3 matches or on badge
        self._task_open_attempts: int = 0
        self._task_claim_clicks: int = 0
        self._start_ts: float = time.time()
        self._latest_frame_lock = threading.Lock()
        self._latest_frame_img = None
        self._latest_frame_ts: float = 0.0
        self._last_debug_frame_disk_ts: float = 0.0
        self._last_debug_json_disk_ts: float = 0.0
        self._last_debug_json_phase: Optional[GamePhase] = None
        self._last_storage_prune_ts: float = 0.0
        self._last_image_storage_bytes: int = 0

        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        self.log_path = os.path.join(root, "data", "match_history.jsonl")
        self.results_path = os.path.join(root, "data", "match_results.jsonl")
        self.settlement_shots_dir = os.path.join(root, "data", "settlement_shots")
        try:
            prev_rows = self.load_match_results()
            if prev_rows and prev_rows[-1].get("balance_after"):
                self._last_saved_balance_after = int(prev_rows[-1]["balance_after"])
        except Exception:
            pass
        self.prune_storage(force=True)

    def get_latest_frame(self, max_age_sec: float = 4.0):
        """Return a thread-safe copy of the newest in-memory captured frame (zero disk I/O)."""
        with self._latest_frame_lock:
            im = self._latest_frame_img
            ts = self._latest_frame_ts
            if im is None or (max_age_sec > 0 and (time.time() - ts) > max_age_sec):
                return None
            return im.copy()

    def prune_storage(self, force: bool = False) -> Tuple[int, int]:
        """Enforce `max_image_storage_mb` on runtime screenshots and trim oversized event log."""
        now = time.time()
        if not force and (now - self._last_storage_prune_ts) < 300.0:
            return 0, self._last_image_storage_bytes
        self._last_storage_prune_ts = now
        try:
            data_dir = os.path.dirname(os.path.abspath(self.log_path))
            cap_mb = max(10, min(2048, int(getattr(self.cfg, "max_image_storage_mb", 50))))
            deleted, remaining = prune_runtime_image_storage(data_dir, cap_mb * 1024 * 1024)
            self._last_image_storage_bytes = remaining
            trim_jsonl_if_oversized(self.log_path, max_bytes=20 * 1024 * 1024, keep_bytes=10 * 1024 * 1024)
            return deleted, remaining
        except Exception:
            return 0, self._last_image_storage_bytes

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

    def _save_cropped_settlement_jpg(self, img, seq: int) -> Optional[str]:
        """Save a tight, UID-free JPEG of the settlement modal (x=0.18..0.84, y=0.125..0.865) ~45-60KB."""
        try:
            os.makedirs(self.settlement_shots_dir, exist_ok=True)
            W, H = img.size
            crop = img.crop((int(W * 0.180), int(H * 0.125), int(W * 0.840), int(H * 0.865))).convert("RGB")
            if crop.width > 960:
                nh = max(1, int(round(crop.height * (960.0 / crop.width))))
                crop = crop.resize((960, nh), resample=1)
            fname = f"match_{seq}.jpg"
            out_path = os.path.join(self.settlement_shots_dir, fname)
            tmp_path = out_path + ".tmp"
            crop.save(tmp_path, format="JPEG", quality=80, optimize=True)
            os.replace(tmp_path, out_path)
            # Soft file cap (300) + strict global byte quota (`max_image_storage_mb`)
            try:
                files = sorted(
                    (f for f in os.listdir(self.settlement_shots_dir) if f.startswith("match_") and f.endswith(".jpg")),
                    key=lambda fn: int(fn[6:-4]) if fn[6:-4].isdigit() else 0,
                )
                for old_fn in files[:-300]:
                    os.remove(os.path.join(self.settlement_shots_dir, old_fn))
            except Exception:
                pass
            self.prune_storage(force=True)
            return fname
        except Exception:
            return None

    def append_match_result(self, rec: dict) -> None:
        try:
            os.makedirs(os.path.dirname(self.results_path), exist_ok=True)
            seq = 1
            if os.path.exists(self.results_path):
                with open(self.results_path, "r", encoding="utf-8") as rf:
                    seq = sum(1 for ln in rf if ln.strip()) + 1
            if self._pending_settlement_img is not None and not rec.get("settlement_shot"):
                shot_fn = self._save_cropped_settlement_jpg(self._pending_settlement_img, seq)
                if shot_fn:
                    rec["settlement_shot"] = shot_fn
                self._pending_settlement_img = None
            with open(self.results_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if rec.get("balance_after") and int(rec["balance_after"]) > 0:
                self._last_saved_balance_after = int(rec["balance_after"])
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
            self._last_settlement_winner_name = None
            self._last_settlement_winner_cost = None
            self._last_settlement_winner_profit = None
            self._last_settlement_my_profit = None
            self._last_settlement_won = None
            self._last_settlement_others = []
            self._settlement_first_seen_ts = None
            self._settlement_skip_clicked = False
            self._settlement_stable_polls = 0
            self._settlement_complete_captured = False
            self._pending_settlement_img = None
            self._last_v_mean = None
            self._last_v_median = None
            self._last_b_star = None
            self._last_uncertainty = None
            self._last_god_clue = False
            self._last_ui_min = None
            self._last_ui_max = None
            self._my_bid_history = []
            self._final_bid_board_best = {}
            self._match_result_saved = False
            self._saw_warehouse_modal = False
            self._warehouse_red_checked = False
            self._kept_red_items = []
            self._pending_warehouse_mark_picks = []
            self._lobby_wait_bal_ticks = 0
            self._saved_settlement_shot = False
            self._observed_start_bid = None
            self._fa_val_cache = (None, None)
            self._lobby_match_clicked = False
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
        # Always publish latest frame to RAM cache (zero SSD write, zero PNG encoding CPU!)
        with self._latest_frame_lock:
            self._latest_frame_img = img
            self._latest_frame_ts = now
        try:
            dbg_dir = os.path.join(os.path.dirname(self.log_path), "live_debug")
            frame_interval = float(getattr(self.cfg, "debug_frame_disk_interval_sec", 300.0))
            should_write_png = (
                frame_interval > 0.0
                and (self._last_debug_frame_disk_ts <= 0.0 or (now - self._last_debug_frame_disk_ts) >= frame_interval)
            )
            should_write_json = (
                bool(action_executed)
                or obs.phase != self._last_debug_json_phase
                or (now - self._last_debug_json_disk_ts) >= 5.0
            )
            if not should_write_png and not should_write_json:
                self.prune_storage(force=False)
                return

            os.makedirs(dbg_dir, exist_ok=True)
            if should_write_png:
                tmp_png = os.path.join(dbg_dir, "latest_frame.tmp.png")
                dst_png = os.path.join(dbg_dir, "latest_frame.png")
                img.save(tmp_png)
                os.replace(tmp_png, dst_png)
                self._last_debug_frame_disk_ts = now

            if should_write_json:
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
                self._last_debug_json_disk_ts = now
                self._last_debug_json_phase = obs.phase

            self.prune_storage(force=should_write_png)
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
        small_step = max(1_000, obs.small_bid_step if obs.small_bid_step >= 10_000 else profile.min_increment)
        big_step = max(small_step, obs.big_bid_step if obs.big_bid_step >= small_step else (small_step * 4))
        start_bid = self._observed_start_bid or profile.starting_bid
        min_valid = start_bid if obs.current_highest_bid <= 0 else (obs.current_highest_bid + small_step)

        desired_bid = max(min_valid, int(target_bid))
        # Snap desired_bid strictly onto legal server grid `start_bid + k * small_step`
        if desired_bid > start_bid:
            k_snap = (desired_bid - start_bid) // small_step
            snapped = start_bid + k_snap * small_step
            if snapped < min_valid:
                snapped += small_step
            desired_bid = snapped
        if desired_bid > hard_ceiling:
            return f"⚠ 熔断撤回！目标出价 {desired_bid:,} > 上限 {hard_ceiling:,}", False, desired_bid

        now_ts = time.time()
        clutch = obs.seconds_left <= 6.5
        canvas_warm = (now_ts - self._last_action_ts) < 5.5

        # ULTRA-FAST LIMIT-ORDER PATH (<80ms!):
        # When the panel's 「我的出价」 on the fresh frame (captured <100ms ago) ALREADY equals desired_bid
        # (ZZZ auto-advances 「我的出价」 to 1st+step whenever an opponent bids!), AND passes ALL 4 safety checks,
        # submit 「确认出价」 immediately without wasting 1.5s on wake + redundant OCR!
        if (
            obs.staged_my_bid > 0
            and _is_valid_bid_grid(obs.staged_my_bid, start_bid, small_step)
            and obs.staged_my_bid == desired_bid
            and obs.staged_my_bid > obs.current_highest_bid
            and obs.staged_my_bid <= hard_ceiling
            and (canvas_warm or clutch)
        ):
            cx, cy = self.calibration.center_norm("confirm_bid_btn")
            self.driver.ensure_target_exposed(win, cx, cy)
            self.driver.click_norm(win, cx, cy)
            return f"⚡ 极速限价「确认出价」{obs.staged_my_bid:,} (免调价秒确认)!", True, obs.staged_my_bid

        if not canvas_warm:
            wx, wy = self.calibration.center_norm("neutral_wake_pt")
            self.driver.ensure_target_exposed(win, wx, wy)
            self.driver.click_norm(win, wx, wy)
            time.sleep(0.10 if clutch else 0.16)
        else:
            cx0, cy0 = self.calibration.center_norm("confirm_bid_btn")
            self.driver.ensure_target_exposed(win, cx0, cy0)

        from .vision import _parse_int_tokens
        step_gap = (0.10 if clutch else 0.14) if self.cfg.cloud_mode else 0.09
        settle_wait = (0.15 if clutch else 0.22) if self.cfg.cloud_mode else 0.12

        def _click_steps(diff: int) -> None:
            if diff > 0:
                n_big = min(15, diff // big_step)
                rem = diff - n_big * big_step
                n_small = min(8, rem // small_step)
                if n_big > 0:
                    bx, by = self.calibration.center_norm("bid_plus_big_btn")
                    for _ in range(n_big):
                        self.driver.click_norm(win, bx, by)
                        time.sleep(step_gap)
                if n_small > 0:
                    sx, sy = self.calibration.center_norm("bid_plus_small_btn")
                    for _ in range(n_small):
                        self.driver.click_norm(win, sx, sy)
                        time.sleep(step_gap)
            elif diff < 0:
                n_minus = min(15, (-diff) // small_step)
                if n_minus > 0:
                    dx, dy = self.calibration.center_norm("bid_minus_btn")
                    for _ in range(n_minus):
                        self.driver.click_norm(win, dx, dy)
                        time.sleep(step_gap)

        def _read_live_bid_state(prev_1st: int, expect_change_from: Optional[int] = None) -> Tuple[Optional[int], int]:
            cur_1st = prev_1st
            cur_stg: Optional[int] = None
            max_tries = 4 if self.cfg.cloud_mode else 2
            retry_gap = 0.13 if clutch else 0.16
            for _retry in range(max_tries):
                chk_img = self.vision.capture_window(win)
                stg_txt = self.vision.ocr_line(chk_img, "bid_staged_area")
                r1_txt = self.vision.ocr_line(chk_img, "bid_1st_row")
                r1_nums = [n for n in _parse_int_tokens(r1_txt) if n >= 1000]
                if r1_nums and _is_valid_bid_grid(r1_nums[0], start_bid, small_step) and r1_nums[0] > cur_1st:
                    cur_1st = r1_nums[0]
                stg_nums = [n for n in _parse_int_tokens(stg_txt) if n >= 1000]
                if stg_nums and _is_valid_bid_grid(stg_nums[0], start_bid, small_step):
                    cur_stg = stg_nums[0]
                    # Poll rapidly and submit the instant CloudGame paints the updated price!
                    if expect_change_from is not None and cur_stg == expect_change_from and _retry < max_tries - 1:
                        time.sleep(retry_gap)
                        continue
                    break
                if _retry < max_tries - 1:
                    time.sleep(retry_gap)
            return cur_stg, cur_1st

        # Re-read live staged bid & 1st right after wake so step delta is exact!
        pre_img = self.vision.capture_window(win)
        pre_staged_txt = self.vision.ocr_line(pre_img, "bid_staged_area")
        pre_r1_txt = self.vision.ocr_line(pre_img, "bid_1st_row")
        pre_r1_nums = [n for n in _parse_int_tokens(pre_r1_txt) if n >= 1000]
        live_1st = obs.current_highest_bid
        if pre_r1_nums and _is_valid_bid_grid(pre_r1_nums[0], start_bid, small_step) and pre_r1_nums[0] > live_1st:
            live_1st = pre_r1_nums[0]
        if live_1st > 0 and (live_1st + small_step) > hard_ceiling:
            return f"⚠ 竞价前检测到对手已抬至 {live_1st:,}（超上限 {hard_ceiling:,}），安全放弃！", False, live_1st

        pre_staged_nums = [n for n in _parse_int_tokens(pre_staged_txt) if n >= 1000]
        pre_ocr_fresh = False
        if pre_staged_nums and _is_valid_bid_grid(pre_staged_nums[0], start_bid, small_step):
            curr_staged = pre_staged_nums[0]
            pre_ocr_fresh = True
        elif obs.staged_my_bid > 0 and _is_valid_bid_grid(obs.staged_my_bid, start_bid, small_step):
            curr_staged = obs.staged_my_bid
        elif live_1st <= 0:
            curr_staged = start_bid
        else:
            return f"⚠ 无法确认当前「我的出价」({pre_staged_txt})，安全撤回避免误出价！", False, 0

        # Update desired_bid if opponent raised modestly (still <= hard_ceiling) during wake
        live_min_valid = start_bid if live_1st <= 0 else (live_1st + small_step)
        desired_bid = max(desired_bid, live_min_valid)
        if desired_bid > hard_ceiling:
            return f"⚠ 现价升至 {live_1st:,}，跟价 {desired_bid:,} > 上限 {hard_ceiling:,}，安全放弃！", False, desired_bid

        delta = desired_bid - curr_staged
        if delta != 0:
            _click_steps(delta)
            time.sleep(settle_wait)
            live_staged, live_1st = _read_live_bid_state(live_1st, expect_change_from=curr_staged)
        elif pre_ocr_fresh:
            # Zero stepping needed and pre_img JUST verified staged & 1st -> skip redundant second OCR!
            live_staged = curr_staged
        else:
            live_staged, live_1st = _read_live_bid_state(live_1st, expect_change_from=None)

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
                time.sleep(settle_wait)
                desired_bid = bump_target
                live_staged, live_1st = _read_live_bid_state(live_1st, expect_change_from=live_staged)

        if live_staged is None:
            return "⚠ 确认前 OCR 未读清「我的出价」，触发硬熔断撤回！", False, 0
        if live_staged > hard_ceiling:
            return f"⚠ 防钓鱼硬熔断！面板出价 {live_staged:,} > 上限 {hard_ceiling:,}，绝不点确认！", False, live_staged
        # Allow legitimate opponent rallies where ZZZ auto-advances staged_bid to (live_1st + small_step),
        # while still strictly capped by `hard_ceiling` above and rejecting accidental multi-step overshoots!
        max_expected = max(desired_bid, (live_1st + small_step) if live_1st > 0 else desired_bid) + small_step
        if live_staged > max_expected:
            return f"⚠ 防超调熔断！面板出价 {live_staged:,} 超出目标价 {max_expected - small_step:,}，撤回本轮！", False, live_staged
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
        self.driver.background_click_mode = bool(self.cfg.background_click_mode)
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
        # CRITICAL: ZZZ deducts room entry fees (50k 新贵场 / 100k 富豪场) as soon as matchmaking locks in
        # (while LOBBY is still visible or flashing after 「准备」). Never let that entry-fee deduction
        # overwrite our pre-match `_match_start_balance`, or every match's net profit is overstated by +entry_fee!
        known_entry_fees = {p.entry_fee for p in ROOM_PROFILES.values() if p.entry_fee > 0}
        if obs.phase == GamePhase.MATCH_CONFIRM:
            self._lobby_match_clicked = True
        elif obs.phase in (GamePhase.TASK_MODAL, GamePhase.REWARD_MODAL):
            self._lobby_match_clicked = False

        if obs.my_balance is not None and obs.my_balance > 0:
            ref_bal = self._latest_balance or self._last_saved_balance_after
            if not is_plausible_balance_ocr(obs.my_balance, ref_bal, self.cfg.room):
                # Require 3 consecutive matching outlier readings before accepting a massive jump
                if (
                    self._bal_outlier_val is not None
                    and abs(obs.my_balance - self._bal_outlier_val) <= max(50_000, int(self._bal_outlier_val * 0.02))
                ):
                    self._bal_outlier_streak += 1
                else:
                    self._bal_outlier_val = obs.my_balance
                    self._bal_outlier_streak = 1
                if self._bal_outlier_streak < 3:
                    obs.my_balance = None
                else:
                    self._bal_outlier_val = None
                    self._bal_outlier_streak = 0
            else:
                self._bal_outlier_val = None
                self._bal_outlier_streak = 0

        if obs.my_balance is not None and obs.my_balance > 0:
            self._latest_balance = obs.my_balance
            if obs.phase == GamePhase.LOBBY and not self._in_match:
                if self._match_start_balance is None:
                    self._match_start_balance = obs.my_balance
                elif obs.my_balance > self._match_start_balance:
                    # Coins rose in LOBBY (e.g. weekly/season task rewards claimed) -> always rebase!
                    self._match_start_balance = obs.my_balance
                elif obs.my_balance < self._match_start_balance:
                    drop = self._match_start_balance - obs.my_balance
                    if drop not in known_entry_fees and not self._lobby_match_clicked:
                        self._match_start_balance = obs.my_balance

        if obs.phase in (
            GamePhase.PERSONAL_CLUE,
            GamePhase.PUBLIC_CLUE,
            GamePhase.RARE_CLUE_AUCTION,
            GamePhase.BLITZ_WAIT,
            GamePhase.FINAL_AUCTION,
            GamePhase.BID_ALERT_MODAL,
            GamePhase.ITEM_DRAWER_MODAL,
            GamePhase.SETTLEMENT,
            GamePhase.WAREHOUSE_MODAL,
        ):
            if not self._in_match and self._match_start_balance is None and self._latest_balance is not None:
                prof_cur = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"])
                if (
                    self._last_saved_balance_after is not None
                    and 0 <= (self._last_saved_balance_after - self._latest_balance) <= prof_cur.entry_fee + 250_000
                ):
                    self._match_start_balance = self._last_saved_balance_after
                else:
                    self._match_start_balance = self._latest_balance + prof_cur.entry_fee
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
            prof_fa = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"])
            step_unit = max(1_000, obs.small_bid_step if obs.small_bid_step >= 10_000 else prof_fa.min_increment)
            # Self-adapt starting bid if first frame shows clean staged bid (e.g. 600k in 富豪场) while 1st == 0
            if (
                self._observed_start_bid is None
                and self._auction_highest_bid == 0
                and obs.current_highest_bid == 0
                and obs.staged_my_bid >= 20_000
                and obs.staged_my_bid % 10_000 == 0
                and obs.staged_my_bid <= prof_fa.starting_bid * 2
            ):
                self._observed_start_bid = obs.staged_my_bid
            eff_start = self._observed_start_bid or prof_fa.starting_bid
            raw_bid = obs.current_highest_bid
            if raw_bid > 0 and not _is_valid_bid_grid(raw_bid, eff_start, step_unit):
                # Mid-roll / garbled OCR digit (not on `start_bid + k * step_unit` grid) -> never act on it!
                curr_bid_ocr_glitch = True
                obs.current_highest_bid = self._auction_highest_bid
            elif raw_bid < self._auction_highest_bid:
                # Transient OCR drop (e.g. reading 0 when 1st is already 320,000!) -> preserve floor & skip bidding!
                curr_bid_ocr_glitch = True
                obs.current_highest_bid = self._auction_highest_bid
            elif raw_bid > self._auction_highest_bid:
                self._auction_highest_bid = raw_bid

            # Merge 4-player bid leaderboard rows (strictly validated on legal server bid grid!)
            for br in obs.final_bid_board:
                b_amt = int(br.get("bid") or 0)
                ptag = br.get("player")
                if not ptag or b_amt <= 0 or not _is_valid_bid_grid(b_amt, eff_start, step_unit):
                    continue
                prev_entry = self._final_bid_board_best.get(ptag)
                if prev_entry is None or b_amt > int(prev_entry.get("bid") or 0):
                    self._final_bid_board_best[ptag] = {
                        "player": ptag,
                        "is_self": bool(br.get("is_self")),
                        "bid": b_amt,
                    }

        if obs.current_highest_bid > self._last_highest_bid and not obs.am_i_highest_bidder:
            self.opponent_history.append(("通用", obs.current_highest_bid))
            self._last_highest_bid = obs.current_highest_bid

        # CRITICAL: Always trust live OCR 「可出价次数」 directly instead of drifting local counters!
        if obs.my_bids_used_known:
            self.my_bids_used = obs.my_bids_used

        # Returning to LOBBY from a match: log exact wallet_delta enriched with FULL settlement & 4-player telemetry!
        if obs.phase == GamePhase.LOBBY and self._in_match:
            if obs.my_balance is None and self._lobby_wait_bal_ticks < 4:
                # Wait up to 4 polls if a single-frame balance OCR glitch was dropped on the 1st lobby frame
                self._lobby_wait_bal_ticks += 1
            else:
                self._lobby_wait_bal_ticks = 0
                if not self._match_result_saved and self._match_start_balance is not None and (
                    obs.my_balance is not None or self._last_settlement_my_profit is not None
                ):
                    won_flag = bool(self._saw_warehouse_modal or self._last_settlement_won)
                    has_gt = self._last_settlement_box_value is not None
                    settle_p = self._last_settlement_my_profit
                    reconciled_from_settlement = False
                    if obs.my_balance is None:
                        eff_profit = int(settle_p)
                        eff_bal_after = self._match_start_balance + eff_profit
                        reconciled_from_settlement = True
                    else:
                        eff_profit = obs.my_balance - self._match_start_balance
                        eff_bal_after = obs.my_balance
                        # Reconcile delayed warehouse payout after disconnect or OCR drift when no red item was submitted
                        if settle_p is not None and (not won_flag or not self._kept_red_items):
                            settle_pi = int(settle_p)
                            expected_bal = self._match_start_balance + settle_pi
                            if (
                                self._last_saved_balance_after is not None
                                and abs(obs.my_balance - (self._last_saved_balance_after + settle_pi)) <= 250_000
                            ):
                                expected_bal = obs.my_balance
                            if abs(obs.my_balance - expected_bal) > 500_000 or (
                                expected_bal == obs.my_balance and abs(eff_profit - settle_pi) > 500_000
                            ):
                                eff_profit = settle_pi
                                eff_bal_after = expected_bal
                                reconciled_from_settlement = True

                    # Build sorted 4-player final bid leaderboard + unified players settlement breakdown
                    final_bids = sorted(
                        self._final_bid_board_best.values(),
                        key=lambda x: int(x.get("bid") or 0),
                        reverse=True,
                    )
                    for idx_fb, fb in enumerate(final_bids, 1):
                        fb["rank"] = idx_fb
                    bid_by_player = {fb["player"]: int(fb["bid"]) for fb in final_bids if fb.get("player")}

                    others_tags = {o.get("player") for o in self._last_settlement_others if o.get("player")}
                    missing_tags = [p for p in ("1P", "2P", "3P", "4P") if p not in others_tags]
                    if won_flag:
                        winner_tag = "1P"
                    elif len(missing_tags) == 1:
                        winner_tag = missing_tags[0]
                    elif final_bids:
                        winner_tag = final_bids[0].get("player")
                    else:
                        winner_tag = None

                    winner_bid = bid_by_player.get(winner_tag) if winner_tag else (
                        self._auction_highest_bid if self._auction_highest_bid > 0 else None
                    )
                    winner_profit = self._last_settlement_winner_profit
                    if (
                        winner_profit is None
                        and self._last_settlement_box_value is not None
                        and self._last_settlement_winner_cost is not None
                    ):
                        winner_profit = self._last_settlement_box_value - self._last_settlement_winner_cost

                    players_summary: List[Dict[str, Any]] = []
                    if has_gt or self._last_settlement_winner_cost is not None or self._last_settlement_winner_name:
                        players_summary.append({
                            "role": "winner",
                            "player": winner_tag,
                            "name": self._last_settlement_winner_name,
                            "is_self": won_flag,
                            "bid": winner_bid,
                            "cost": self._last_settlement_winner_cost,
                            "profit": winner_profit,
                        })
                    for o in self._last_settlement_others:
                        pt = o.get("player")
                        players_summary.append({
                            "role": "other",
                            "player": pt,
                            "is_self": bool(o.get("is_self")),
                            "bid": bid_by_player.get(pt, 0 if final_bids else None),
                            "profit": o.get("profit"),
                        })

                    src_tag = (
                        "settlement_reconciled"
                        if reconciled_from_settlement
                        else (
                            "wallet_delta+settlement_full"
                            if self._settlement_complete_captured
                            else ("wallet_delta+settlement_ocr" if has_gt else "wallet_delta")
                        )
                    )
                    self.append_match_result({
                        "ts": now,
                        "room": self.cfg.room,
                        "won": won_flag,
                        "box_value": self._last_settlement_box_value,
                        "winner_name": self._last_settlement_winner_name,
                        "winner_cost": self._last_settlement_winner_cost,
                        "winner_profit": winner_profit,
                        "my_net_profit": eff_profit,
                        "settlement_my_profit": self._last_settlement_my_profit,
                        "sunk_cost": self.sunk_cost,
                        "model_v_mean": self._last_v_mean,
                        "model_v_median": self._last_v_median,
                        "model_b_star": self._last_b_star,
                        "model_uncertainty": self._last_uncertainty,
                        "model_god_clue": self._last_god_clue,
                        "ui_min_value": self._last_ui_min,
                        "ui_max_value": self._last_ui_max,
                        "clues": [c.raw_text for c in self.accumulated_clues if c.raw_text],
                        "my_bids": list(self._my_bid_history),
                        "final_bids": final_bids,
                        "players": players_summary,
                        "kept_red_items": list(self._kept_red_items),
                        "balance_after": eff_bal_after,
                        "source": src_tag,
                    })
                    self._match_result_saved = True
                self._matches_since_task_check += 1
                self.reset_match()

        # Run Bayesian Valuation
        val_res: Optional[ValuationResult] = None
        if obs.phase in (
            GamePhase.PERSONAL_CLUE,
            GamePhase.PUBLIC_CLUE,
            GamePhase.RARE_CLUE_AUCTION,
            GamePhase.FINAL_AUCTION,
        ):
            # Guard against garbled single-frame OCR on ui_valuation_bar (e.g. '350 ~ 653' in 富豪场!)
            prof_ui = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"])
            min_sane_ui_max = max(4_000, int(prof_ui.typical_value_mean * 0.015))
            ui_min_use = obs.ui_min_value
            ui_max_use = obs.ui_max_value
            if ui_max_use is not None:
                is_tiny_glitch = ui_max_use < min_sane_ui_max
                is_collapse_glitch = (
                    self._last_ui_max is not None
                    and self._last_ui_max >= min_sane_ui_max
                    and ui_max_use < self._last_ui_max * 0.15
                )
                if is_tiny_glitch or is_collapse_glitch:
                    ui_min_use = float(self._last_ui_min) if self._last_ui_min is not None else None
                    ui_max_use = float(self._last_ui_max) if self._last_ui_max is not None else None
            elif self._last_ui_max is not None:
                ui_min_use = float(self._last_ui_min) if self._last_ui_min is not None else None
                ui_max_use = float(self._last_ui_max)

            state = BoardState(
                room=self.cfg.room,
                round_num=obs.round_num,
                my_bidder=self.cfg.my_bidder,
                opponent_bidders=list(self.cfg.opponent_bidders),
                items=obs.board_items,
                clues=list(self.accumulated_clues),
                ui_min_value=ui_min_use,
                ui_max_value=ui_max_use,
                bottom_most_row_exclusive=obs.bottom_most_row_exclusive,
                board_fully_segmented=False,
            )
            if obs.phase == GamePhase.FINAL_AUCTION:
                # Board & clues are frozen during FINAL_AUCTION -> cache posterior to save ~200ms per 5s clutch tick!
                fa_key = (
                    self.cfg.room, obs.round_num, ui_min_use, ui_max_use,
                    len(self.accumulated_clues), len(obs.board_items), obs.revealed_tiles_count,
                )
                if self._fa_val_cache[0] == fa_key and self._fa_val_cache[1] is not None:
                    val_res = self._fa_val_cache[1]
                else:
                    val_res = self.val_engine.evaluate(state)
                    self._fa_val_cache = (fa_key, val_res)
            else:
                val_res = self.val_engine.evaluate(state)
            self._last_v_mean = int(round(val_res.v_mean))
            self._last_v_median = int(round(val_res.v_median))
            self._last_uncertainty = round(float(val_res.uncertainty_ratio), 4)
            self._last_god_clue = bool(val_res.god_clue_active)
            if ui_min_use is not None:
                self._last_ui_min = int(round(ui_min_use))
            if ui_max_use is not None:
                self._last_ui_max = int(round(ui_max_use))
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
                # Single crisp tap (avoid double-tap where tap 2 clicks through onto a board tile opening the item drawer!)
                sx, sy = self.driver.click_cloud_button(win, ax, ay, idempotent=False, gap_sec=0.22)
                self._last_alert_click_ts = time.time()
                self._last_action_ts = time.time() - 0.85  # Resume Final Auction fast after dismissing!
                action_executed = f"检测到「出价过低」提示弹窗，已自动点击「确定」({sx},{sy})！"
                self._log_event({
                    "ts": now, "event": "bid_alert_confirm",
                    "raw": obs.raw_ocr_lines.get("phase_banner", []),
                    "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                })

        # ---------------- PHASE 0.55: ITEM DRAWER (误触棋盘弹出的右侧「可能为以下藏品：」抽屉 -> 秒点右上「×」关闭!) ----------------
        elif obs.phase == GamePhase.ITEM_DRAWER_MODAL:
            if self.cfg.auto_click_enabled and (now - self._last_alert_click_ts >= 0.65):
                sx, sy = self.driver.click_cloud_button(win, 0.933, 0.060, idempotent=False, gap_sec=0.20)
                self._last_alert_click_ts = time.time()
                self._last_action_ts = time.time() - 0.85
                action_executed = f"检测到误触打开的右侧藏品抽屉，已自动点击「×」关闭 ({sx},{sy})！"
                self._log_event({
                    "ts": now, "event": "item_drawer_close",
                    "raw": obs.raw_ocr_lines.get("phase_banner", []),
                    "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                })

        # ---------------- PHASE 0.6: REWARD MODAL (「获得」奖励/硬币弹窗 -> 自动点「✓ 确认」!) ----------------
        elif obs.phase == GamePhase.REWARD_MODAL:
            if self.cfg.auto_click_enabled and (now - self._last_alert_click_ts >= 1.0):
                rx, ry = self.calibration.center_norm("reward_modal_confirm_btn")
                sx, sy = self.driver.click_cloud_button(win, rx, ry, idempotent=True, gap_sec=0.25)
                self._last_alert_click_ts = time.time()
                self._last_action_ts = time.time()
                action_executed = f"🎁 检测到「获得」奖励弹窗，已自动点击「确认」({sx},{sy})！"
                self._log_event({
                    "ts": now, "event": "reward_modal_confirm",
                    "raw": obs.raw_ocr_lines.get("phase_banner", []),
                    "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                })

        # ---------------- PHASE 0.7: TASK MODAL (「任务清单」每周/赛季奖励 -> 一键领取 -> 关闭回大厅!) ----------------
        elif obs.phase == GamePhase.TASK_MODAL:
            self._task_open_attempts = 0
            if can_act and self.cfg.auto_claim_rewards:
                if obs.task_modal_has_claimable and self._task_claim_clicks < 8:
                    # Prefer 一键领取; if 2 clicks didn't clear row 1, tap row 1 「领取」 directly as fallback
                    target_key = "task_modal_row1_btn" if self._task_claim_clicks in (3, 6) else "task_modal_claim_all"
                    tx, ty = self.calibration.center_norm(target_key)
                    sx, sy = self.driver.click_cloud_button(win, tx, ty, idempotent=False, gap_sec=0.25)
                    self._task_claim_clicks += 1
                    self._last_action_ts = time.time() + 0.35
                    lbl = "第1行「领取」" if target_key == "task_modal_row1_btn" else "「一键领取」"
                    action_executed = f"🎁 检测到可领每周/赛季任务奖励，已点击{lbl} ({sx},{sy})！"
                    self._log_event({
                        "ts": now, "event": "task_modal_claim", "key": target_key,
                        "attempt": self._task_claim_clicks, "px": sx, "py": sy,
                        "diag": self.driver.last_click_diag,
                    })
                else:
                    cx, cy = self.calibration.center_norm("task_modal_close_btn")
                    sx, sy = self.driver.click_cloud_button(win, cx, cy, idempotent=True, gap_sec=0.24)
                    claimed_any = self._task_claim_clicks > 0
                    self._task_claim_clicks = 0
                    self._matches_since_task_check = 0
                    self._last_task_check_ts = now
                    self._task_check_cooldown_until = now + (25.0 if claimed_any else 120.0)
                    self._last_action_ts = time.time()
                    action_executed = (
                        f"🎁 每周/赛季奖励已领取完毕，关闭「任务清单」返回大厅 ({sx},{sy})"
                        if claimed_any
                        else f"「任务清单」暂无可领奖励，已关闭返回大厅 ({sx},{sy})"
                    )
                    self._log_event({
                        "ts": now, "event": "task_modal_close", "claimed_any": claimed_any,
                        "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                    })

        # ---------------- PHASE 1: LOBBY (按余额自动换场 + 自动巡检每周奖励 + 确认黄框 -> 再点匹配!) ----------------
        elif obs.phase == GamePhase.LOBBY:
            self._ready_retry_count = 0
            # Bankroll-based automatic room promotion / demotion (strictly in LOBBY between matches!)
            if self.cfg.auto_room_switch and obs.my_balance is not None and obs.my_balance > 0:
                desired_room = self.compute_target_room(obs.my_balance, now=now)
                if desired_room != self.cfg.room:
                    prev_room = self.cfg.room
                    self.cfg.room = desired_room
                    self.cfg.hard_max_bid_cap = ROOM_DEFAULT_BID_CAPS.get(desired_room, self.cfg.hard_max_bid_cap)
                    self.cfg.save_user_config()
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

            # Strictly trigger 「拍卖任务」 ONLY when the calibrated red triangle badge is visible (0.00% vs 18.23%)!
            task_badge_hit = bool(obs.lobby_task_badge and now >= self._task_check_cooldown_until)
            if can_act and self.cfg.auto_claim_rewards and task_badge_hit:
                tx, ty = self.calibration.center_norm("lobby_task_btn")
                # Single crisp tap (avoid double-tap where tap 2 clicks outside the modal and dismisses it!)
                sx, sy = self.driver.click_cloud_button(win, tx, ty, idempotent=False, gap_sec=0.25)
                self._task_claim_clicks = 0
                self._task_open_attempts += 1
                self._last_task_check_ts = now
                if self._task_open_attempts >= 2:
                    self._task_check_cooldown_until = now + 90.0
                    self._task_open_attempts = 0
                self._last_action_ts = time.time() + 0.65
                action_executed = f"🎁 检测到「拍卖任务」红点，自动打开领取每周奖励 ({sx},{sy})"
                self._log_event({
                    "ts": now, "event": "open_lobby_tasks",
                    "reason": "badge",
                    "attempt": self._task_open_attempts,
                    "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                })
            elif can_act and self.cfg.auto_requeue:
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
                        self.cfg.save_user_config()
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
                    live_lobby_bal = obs.my_balance
                    prev_start_bal = self._match_start_balance
                    self.reset_match()
                    self._lobby_match_clicked = True
                    if prev_start_bal is not None and live_lobby_bal is not None and live_lobby_bal < prev_start_bal:
                        drop = prev_start_bal - live_lobby_bal
                        if drop in known_entry_fees:
                            # Entry fee already deducted before second match click -> keep true pre-fee balance!
                            self._match_start_balance = prev_start_bal
                        else:
                            self._match_start_balance = live_lobby_bal
                    elif live_lobby_bal is not None and live_lobby_bal > 0:
                        self._match_start_balance = live_lobby_bal
                    self._last_action_ts = time.time() + 4.5
                    action_executed = f"大厅已确认选中「{self.cfg.room}」并点击匹配！"
                    self._log_event({
                        "ts": now, "event": "click_lobby_match", "room": self.cfg.room,
                        "selected_room": obs.lobby_selected_room, "diag": self.driver.last_click_diag,
                    })

        # ---------------- PHASE 2: PERSONAL CLUE (线索购买 -> 买完/跳过并确保点出「继续」绿勾!) ----------------
        elif obs.phase == GamePhase.PERSONAL_CLUE and val_res is not None:
            room_ef = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"]).entry_fee
            clue_spent_only = max(0, self.sunk_cost - room_ef)
            # Prefer real wallet drop minus entry fee so refunded outbid rare-clue bids never eat clue budget!
            if self._match_start_balance is not None and obs.my_balance is not None and self._match_start_balance >= obs.my_balance:
                wallet_drop = max(0, (self._match_start_balance - obs.my_balance) - room_ef)
                if wallet_drop <= clue_spent_only + 100_000:
                    clue_spent_only = min(clue_spent_only, wallet_drop)
            if obs.clue_candidates:
                clue_dec = self.clue_engine.choose_personal_clue(
                    obs.clue_candidates, state, val_res, balance, clue_spent_so_far=clue_spent_only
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
                    # Wait for revealed answer text (poll up to 2x for numeric '?' clues over CloudGame latency!)
                    bought_title = next((c.title for c in obs.clue_candidates if c.index == clue_dec.target_index), "")
                    expect_numeric = ("?" in bought_title or "？" in bought_title)
                    revealed_clue_txt = ""
                    try:
                        from ..model.clues import parse_clue_text
                        waits = (0.45, 0.35) if expect_numeric else (0.35,)
                        for w_sec in waits:
                            time.sleep(w_sec)
                            after_img = self.vision.capture_window(win)
                            card_after = self.vision._ocr_clue_card_text(after_img, f"clue_card_{clue_dec.target_index + 1}")
                            panel_after = self.vision._ocr_clue_card_text(after_img, "clue_log_panel")
                            for cand_txt in (card_after, panel_after):
                                cl_rev = parse_clue_text(cand_txt, source="personal")
                                if cl_rev:
                                    self.add_manual_clue(cl_rev)
                                    revealed_clue_txt = cl_rev.raw_text
                            if revealed_clue_txt or not expect_numeric:
                                break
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
            room_ef = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"]).entry_fee
            clue_spent_only = max(0, self.sunk_cost - room_ef)
            if self._match_start_balance is not None and obs.my_balance is not None and self._match_start_balance >= obs.my_balance:
                wallet_drop = max(0, (self._match_start_balance - obs.my_balance) - room_ef)
                if wallet_drop <= clue_spent_only + 100_000:
                    clue_spent_only = min(clue_spent_only, wallet_drop)
            clue_dec = self.clue_engine.decide_rare_clue_auction(
                obs.clue_candidates,
                state,
                val_res,
                balance,
                seconds_left=obs.seconds_left,
                currently_leading_index=obs.leading_rare_clue_index,
                clue_spent_so_far=clue_spent_only,
            )
            rare_cd = 0.65 if obs.seconds_left <= 5.5 else self.cfg.action_cooldown_sec
            rare_can_act = self.cfg.auto_click_enabled and (now - self._last_action_ts >= rare_cd)
            if rare_can_act and clue_dec.action in ("BID", "WAIT_BLITZ_3S") and clue_dec.target_index is not None:
                # Always bid on the target rare clue button (NEVER click early_auction_btn during rare clue auction!)
                btn_key = f"clue_btn_{clue_dec.target_index + 1}"
                bx, by = self.calibration.center_norm(btn_key)
                wx, wy = self.calibration.center_norm("neutral_wake_pt")
                # Wake WebRTC on harmless dark header, then send EXACTLY ONE click on 「竞价」!
                self.driver.click_cloud_button(win, bx, by, idempotent=False, wake_norm=(wx, wy), gap_sec=0.22)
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
                self._last_action_ts = time.time() if obs.seconds_left <= 5.5 else (time.time() + 0.3)

        # ---------------- PHASE 5: FINAL AUCTION (最终拍卖 -> 同步真实可出价次数 + 按钮限价安全出价!) ----------------
        elif obs.phase == GamePhase.FINAL_AUCTION and val_res is not None:
            prof_bid = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"])
            eff_inc = obs.small_bid_step if obs.small_bid_step >= 10_000 else prof_bid.min_increment
            eff_start_bid = self._observed_start_bid or prof_bid.starting_bid
            ctx = AuctionContext(
                current_highest_bid=obs.current_highest_bid,
                am_i_highest_bidder=obs.am_i_highest_bidder,
                my_balance=balance,
                my_bids_used=self.my_bids_used,
                sunk_cost=self.sunk_cost,
                seconds_left=obs.seconds_left,
                starting_bid=eff_start_bid,
                min_increment=eff_inc,
                opponent_bid_history=list(self.opponent_history),
                early_bid_already_used=self._early_used,
                is_final_auction=True,
                risk_mode=self.cfg.risk_mode,
            )
            bid_dec = self.bid_engine.decide_final_bid(val_res, state, ctx)
            self._last_b_star = int(bid_dec.max_optimal_bid)
            safe_ceiling = min(self.cfg.hard_max_bid_cap, bid_dec.max_optimal_bid)
            safe_bid = min(bid_dec.recommended_bid, safe_ceiling)
            # Clutch fast-response cooldown in FINAL_AUCTION (0.40s in <=8s rally vs 1.40s normal cooldown!)
            fa_cd = 0.40 if (not obs.am_i_highest_bidder and obs.seconds_left <= 8.0) else min(0.75, self.cfg.action_cooldown_sec)
            fa_can_act = self.cfg.auto_click_enabled and (now - self._last_action_ts >= fa_cd)
            if fa_can_act and not curr_bid_ocr_glitch and obs.seconds_left >= 0.8 and bid_dec.action in ("BID", "BAIT"):
                if safe_bid <= obs.current_highest_bid:
                    action_executed = f"⛔ 现价 {obs.current_highest_bid:,} 已逼近止损红线 {self.cfg.hard_max_bid_cap:,}（B*={bid_dec.max_optimal_bid:,}），停止跟价"
                else:
                    action_executed, submitted, sent_amount = self._execute_button_bid(win, obs, safe_bid, hard_ceiling=safe_ceiling)
                    if submitted and not obs.my_bids_used_known:
                        self.my_bids_used += 1
                    if submitted:
                        self._last_highest_bid = max(self._last_highest_bid, sent_amount)
                        self._auction_highest_bid = max(self._auction_highest_bid, sent_amount)
                        self._my_bid_history.append(int(sent_amount))
                        prev_self_fb = self._final_bid_board_best.get("1P")
                        if prev_self_fb is None or sent_amount > int(prev_self_fb.get("bid") or 0):
                            self._final_bid_board_best["1P"] = {
                                "player": "1P",
                                "is_self": True,
                                "bid": int(sent_amount),
                            }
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

        # ---------------- PHASE 6: SETTLEMENT (结算 -> 等完整开盒+4人盈亏全部读齐稳定后，再点「下一步」!) ----------------
        elif obs.phase == GamePhase.SETTLEMENT:
            if self._settlement_first_seen_ts is None:
                self._settlement_first_seen_ts = now
            elapsed_settle = now - self._settlement_first_seen_ts

            prof_cur = ROOM_PROFILES.get(self.cfg.room, ROOM_PROFILES["大众场"])
            min_sane_box = int(prof_cur.typical_value_mean * 0.18)
            sane_box_val = (
                obs.settlement_box_value
                if (obs.settlement_box_value is not None and obs.settlement_box_value >= min_sane_box)
                else None
            )

            # Always accumulate best-known settlement fields
            if obs.settlement_won is not None:
                self._last_settlement_won = bool(obs.settlement_won)
            if obs.settlement_winner_name:
                self._last_settlement_winner_name = obs.settlement_winner_name
            if obs.settlement_winner_cost is not None:
                self._last_settlement_winner_cost = obs.settlement_winner_cost
            if sane_box_val is not None:
                self._last_settlement_box_value = max(self._last_settlement_box_value or 0, sane_box_val)
            if obs.settlement_winner_profit is not None and (sane_box_val is not None or obs.settlement_complete):
                self._last_settlement_winner_profit = obs.settlement_winner_profit
            if obs.settlement_my_profit is not None and obs.settlement_complete:
                self._last_settlement_my_profit = obs.settlement_my_profit
            if obs.settlement_others:
                new_parsed = sum(1 for o in obs.settlement_others if o.get("profit") is not None)
                old_parsed = sum(1 for o in self._last_settlement_others if o.get("profit") is not None)
                if new_parsed >= old_parsed:
                    self._last_settlement_others = list(obs.settlement_others)

            # Check whether full settlement screen (final box_value + winner_profit + 1P/2P/3P profits) is stable!
            if obs.settlement_complete and sane_box_val is not None:
                if self._prev_settlement_box_sample == sane_box_val:
                    self._settlement_stable_polls += 1
                else:
                    self._prev_settlement_box_sample = sane_box_val
                    self._settlement_stable_polls = 0
                if self._settlement_stable_polls >= 1:
                    self._settlement_complete_captured = True
                    if not self._saved_settlement_shot:
                        try:
                            sdir = os.path.join(os.path.dirname(self.log_path), "live_debug")
                            os.makedirs(sdir, exist_ok=True)
                            img.save(os.path.join(sdir, "last_settlement.png"))
                            self._pending_settlement_img = img.copy()
                            self._saved_settlement_shot = True
                            self.prune_storage(force=True)
                        except Exception:
                            pass
                    if self._settlement_logged_val != self._last_settlement_box_value:
                        self._log_event({
                            "ts": now, "event": "settlement", "room": self.cfg.room,
                            "won": self._last_settlement_won,
                            "winner_name": self._last_settlement_winner_name,
                            "actual_box_value": self._last_settlement_box_value,
                            "winner_cost": self._last_settlement_winner_cost,
                            "winner_profit": self._last_settlement_winner_profit,
                            "my_profit": self._last_settlement_my_profit,
                            "others": self._last_settlement_others,
                            "model_v_mean": self._last_v_mean,
                            "model_b_star": self._last_b_star,
                            "sunk_cost": self.sunk_cost,
                        })
                        self._settlement_logged_val = self._last_settlement_box_value

            if can_act:
                if self._settlement_complete_captured:
                    nx, ny = self.calibration.center_norm("settlement_next_btn")
                    self.driver.click_cloud_button(win, nx, ny, idempotent=True, gap_sec=0.28)
                    tag = "🏆 获拍" if self._last_settlement_won else "未拍"
                    action_executed = (
                        f"📊 结算全量信息已采集 ({tag} | 真值 {self._last_settlement_box_value or 0:,} / "
                        f"估价 {self._last_v_mean or 0:,} | 获拍花费 {self._last_settlement_winner_cost or 0:,})，点击「下一步」！"
                    )
                    self._log_event({
                        "ts": now, "event": "settlement_next", "complete": True,
                        "won": self._last_settlement_won, "winner_name": self._last_settlement_winner_name,
                        "box_val": self._last_settlement_box_value,
                        "wcost": self._last_settlement_winner_cost,
                        "wprofit": self._last_settlement_winner_profit,
                        "my_profit": self._last_settlement_my_profit,
                        "others": self._last_settlement_others,
                        "diag": self.driver.last_click_diag,
                    })
                    self._last_action_ts = time.time()
                elif not self._settlement_skip_clicked and elapsed_settle >= 0.65:
                    # Single safe tap INSIDE the modal's unboxing grid (never outside blank space!) to fast-forward
                    # item reveal without any risk of accidentally closing the settlement modal!
                    self.driver.click_norm(win, 0.62, 0.50)
                    self._settlement_skip_clicked = True
                    action_executed = "结算开盒动画中，加速展示并等待读取完整真值与 4 人收益..."
                    self._log_event({
                        "ts": now, "event": "settlement_skip_anim",
                        "diag": self.driver.last_click_diag,
                    })
                    self._last_action_ts = time.time() - 0.65
                elif elapsed_settle >= 10.0:
                    # Safety timeout so overnight farming never stalls on non-standard / OCR-edge lobbies
                    if not self._saved_settlement_shot:
                        try:
                            sdir = os.path.join(os.path.dirname(self.log_path), "live_debug")
                            os.makedirs(sdir, exist_ok=True)
                            img.save(os.path.join(sdir, "last_settlement.png"))
                            self._pending_settlement_img = img.copy()
                            self._saved_settlement_shot = True
                            self.prune_storage(force=True)
                        except Exception:
                            pass
                    nx, ny = self.calibration.center_norm("settlement_next_btn")
                    self.driver.click_cloud_button(win, nx, ny, idempotent=True, gap_sec=0.28)
                    tag = "🏆 获拍" if self._last_settlement_won else "未拍"
                    action_executed = f"结算等待超时兜底 ({tag} | 真值 {self._last_settlement_box_value or 0:,})，已点「下一步」！"
                    self._log_event({
                        "ts": now, "event": "settlement_next", "complete": False, "timeout": True,
                        "won": self._last_settlement_won, "box_val": self._last_settlement_box_value,
                        "wcost": self._last_settlement_winner_cost, "others": self._last_settlement_others,
                        "diag": self.driver.last_click_diag,
                    })
                    self._last_action_ts = time.time()
                else:
                    action_executed = "⏳ 正在等待结算页完整展示（盲盒真值 + 4 人盈亏），读齐后再点「下一步」..."

        # ---------------- PHASE 7: WAREHOUSE MODAL (获拍后「放入研究站仓库」-> 自动勾选未收录红品 + 下一步!) ----------------
        elif obs.phase == GamePhase.WAREHOUSE_MODAL:
            if not self._saw_warehouse_modal:
                try:
                    wdir = os.path.join(os.path.dirname(self.log_path), "live_debug")
                    os.makedirs(wdir, exist_ok=True)
                    wh_dst = os.path.join(wdir, f"warehouse_{int(now)}.jpg")
                    wh_tmp = wh_dst + ".tmp"
                    img.convert("RGB").save(wh_tmp, format="JPEG", quality=85, optimize=True)
                    os.replace(wh_tmp, wh_dst)
                    img.save(os.path.join(wdir, "last_warehouse_modal.png"))
                    # Soft count cap (25) + strict global byte quota (`max_image_storage_mb`)
                    wh_files = sorted(
                        (
                            f for f in os.listdir(wdir)
                            if f.startswith("warehouse_") and f.lower().endswith((".png", ".jpg", ".jpeg"))
                        ),
                        key=lambda fn: os.path.getmtime(os.path.join(wdir, fn)),
                    )
                    for old_f in wh_files[:-25]:
                        try:
                            os.remove(os.path.join(wdir, old_f))
                        except OSError:
                            pass
                    self.prune_storage(force=True)
                except Exception:
                    pass
            self._saw_warehouse_modal = True
            if can_act:
                selected_labels: List[str] = []
                skipped_budget: List[str] = []
                if self.cfg.auto_keep_red_collection and not self._warehouse_red_checked:
                    self._warehouse_red_checked = True
                    try:
                        picks = self.red_collection.scan_warehouse_modal(img)
                    except Exception:
                        picks = []
                    if picks:
                        # Reserve enough coins so keeping the red collectible NEVER drops us out of our current room!
                        reserve_map = {
                            "大众场": 400_000,
                            "新贵场": int(self.cfg.rising_downgrade_balance),
                            "富豪场": int(self.cfg.high_downgrade_balance),
                        }
                        min_reserve = reserve_map.get(self.cfg.room, 400_000)
                        avail = int(self._latest_balance or self.cfg.default_balance)
                        kept_cost = 0
                        # Wake canvas once on the modal's dark header bar (never outside the panel)
                        self.driver.click_norm(win, 0.50, 0.355)
                        time.sleep(0.14)
                        for pk in picks:
                            est_c = int(pk.verdict.est_price or 1_500_000)
                            if avail - kept_cost - est_c >= min_reserve:
                                sx, sy = self.driver.click_norm(win, pk.cx_norm, pk.cy_norm)
                                time.sleep(0.24)
                                kept_cost += est_c
                                selected_labels.append(pk.verdict.label)
                                # Defer both _kept_red_items & mark_collected until 「放入仓库」 is actually clicked!
                                self._pending_warehouse_mark_picks.append((pk, est_c, self.cfg.room))
                                self._log_event({
                                    "ts": now, "event": "warehouse_select_red",
                                    "label": pk.verdict.label, "slot": pk.verdict.slot,
                                    "catalog_id": pk.verdict.catalog_id, "conf": pk.verdict.confidence,
                                    "est_price": est_c, "avail_before": avail, "reserve": min_reserve,
                                    "px": sx, "py": sy, "diag": self.driver.last_click_diag,
                                })
                            else:
                                skipped_budget.append(f"{pk.verdict.label}(需留>{min_reserve//10000}w)")
                    if selected_labels:
                        # Pause 0.4s so selection registers before clicking 「下一步」 on next poll!
                        self._last_action_ts = time.time() - self.cfg.action_cooldown_sec * 0.55
                        action_executed = f"💎 发现未收录红品并已自动勾选发仓：{', '.join(selected_labels)}！"
                        # Do NOT click warehouse_next_btn on the exact same tick; next tick confirms 「下一步」
                        self._save_debug_atomic(img, win, obs, now, action_executed=action_executed)
                        snap = BotSnapshot(
                            timestamp=now, window_found=True,
                            window_title=f"{win.title} ({win.width}×{win.height})",
                            phase=obs.phase, round_num=obs.round_num, seconds_left=obs.seconds_left,
                            observation=obs, status_message=action_executed, action_executed=action_executed,
                            total_clues_accumulated=len(self.accumulated_clues),
                            accumulated_clue_texts=[c.raw_text for c in self.accumulated_clues],
                            my_bids_used=self.my_bids_used, sunk_cost=self.sunk_cost,
                            latest_balance=self._latest_balance,
                            match_results_version=self._results_version,
                            active_room=self.cfg.room,
                            active_bid_cap=self.cfg.hard_max_bid_cap,
                        )
                        if self.on_update:
                            self.on_update(snap)
                        return snap

                wx, wy = self.calibration.center_norm("warehouse_next_btn")
                self.driver.click_cloud_button(win, wx, wy, idempotent=True, gap_sec=0.28)
                submitted_labels: List[str] = []
                if self._pending_warehouse_mark_picks:
                    for pk, est_c, rm in self._pending_warehouse_mark_picks:
                        try:
                            self.red_collection.mark_collected(
                                slot=pk.verdict.slot,
                                catalog_id=pk.verdict.catalog_id,
                                color_crop=pk.crop_rgb,
                                label=pk.verdict.label,
                                est_price=est_c,
                                room=rm,
                            )
                            self._kept_red_items.append({
                                "label": pk.verdict.label,
                                "slot": pk.verdict.slot,
                                "catalog_id": pk.verdict.catalog_id,
                                "est_price": est_c,
                                "ts": round(now, 1),
                            })
                            submitted_labels.append(pk.verdict.label)
                        except Exception:
                            pass
                    self._pending_warehouse_mark_picks = []
                if submitted_labels:
                    action_executed = f"💎 已点击「放入仓库」，提交红品入库：{', '.join(submitted_labels)}！"
                elif skipped_budget:
                    action_executed = f"🏆 仓库弹窗：因余额保留底线跳过红品 {', '.join(skipped_budget)}，已点「下一步」转化硬币！"
                elif self._kept_red_items:
                    action_executed = "💎 获拍后「研究站仓库」弹窗，已重试点击「放入仓库」！"
                else:
                    action_executed = "🏆 获拍后「研究站仓库转化」弹窗，已自动点击「下一步」回大厅！"
                self._log_event({
                    "ts": now, "event": "warehouse_next",
                    "submitted_red": submitted_labels,
                    "skipped_budget": skipped_budget,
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
