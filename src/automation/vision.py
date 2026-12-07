"""
Blazing-Fast Real-Time Vision & Rec-Only OCR Engine for ZZZ 3.4 Auction Tycoon
==============================================================================
Uses 0.7ms pixel signatures + 50ms RapidOCR recognition-only (`use_det=False,
use_cls=False, intra_op_num_threads=4`) on calibrated single-line UI ROIs —
40x faster than full detection OCR (entire frame < 350ms; MATCH_CONFIRM = 0.7ms!).
"""
from __future__ import annotations

import colorsys
import os
import re
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

import cv2
import mss
import numpy as np
from PIL import Image

from ..model.catalog import CatalogDB
from ..model.clue_strategy import ClueCandidate
from ..model.clues import (
    Clue,
    ClueType,
    classify_clue_question,
    is_avg_value_per_tile_text,
    normalize_clue_ocr_text,
    parse_clue_text,
)
from ..model.valuation import BoardItem
from .calibration import CalibrationConfig
from .win32_driver import WindowInfo


class GamePhase(str, Enum):
    UNKNOWN = "UNKNOWN"
    LOBBY = "LOBBY"
    MATCH_CONFIRM = "MATCH_CONFIRM"
    BIDDER_SELECT = "BIDDER_SELECT"
    PERSONAL_CLUE = "PERSONAL_CLUE"
    PUBLIC_CLUE = "PUBLIC_CLUE"
    RARE_CLUE_AUCTION = "RARE_CLUE_AUCTION"
    BLITZ_WAIT = "BLITZ_WAIT"
    FINAL_AUCTION = "FINAL_AUCTION"
    BID_ALERT_MODAL = "BID_ALERT_MODAL"
    ITEM_DRAWER_MODAL = "ITEM_DRAWER_MODAL"
    REWARD_MODAL = "REWARD_MODAL"
    TASK_MODAL = "TASK_MODAL"
    SETTLEMENT = "SETTLEMENT"
    WAREHOUSE_MODAL = "WAREHOUSE_MODAL"


@dataclass
class FrameObservation:
    phase: GamePhase = GamePhase.UNKNOWN
    round_num: int = 1
    seconds_left: float = 20.0
    ui_min_value: Optional[float] = None
    ui_max_value: Optional[float] = None
    current_highest_bid: int = 0
    staged_my_bid: int = 0
    small_bid_step: int = 0   # 0 = not read by OCR yet -> controller uses ROOM_PROFILES[room].min_increment
    big_bid_step: int = 0
    am_i_highest_bidder: bool = False
    my_balance: Optional[int] = None
    my_bids_used: int = 0
    my_bids_used_known: bool = False
    personal_bought_this_round: bool = False
    my_ready_checked: bool = False
    leading_rare_clue_index: Optional[int] = None
    lobby_selected_room: Optional[str] = None
    lobby_task_badge: bool = False
    task_modal_has_claimable: bool = False
    settlement_animating: bool = False
    settlement_complete: bool = False
    clue_candidates: List[ClueCandidate] = field(default_factory=list)
    parsed_clues: List[Clue] = field(default_factory=list)
    board_items: List[BoardItem] = field(default_factory=list)
    revealed_tiles_count: int = 0
    bottom_most_row_exclusive: Optional[int] = None
    settlement_won: Optional[bool] = None
    settlement_winner_name: Optional[str] = None
    settlement_box_value: Optional[int] = None
    settlement_winner_cost: Optional[int] = None
    settlement_winner_profit: Optional[int] = None
    settlement_my_profit: Optional[int] = None
    settlement_others: List[Dict[str, Any]] = field(default_factory=list)
    final_bid_board: List[Dict[str, Any]] = field(default_factory=list)
    raw_ocr_lines: Dict[str, List[str]] = field(default_factory=dict)


# Calibrated directly from live 2124x1188 ZZZ 3.4 board tile interiors!
RARITY_RGB_REFS: Dict[str, np.ndarray] = {
    "Z": np.array([175.0, 44.0, 44.0]),
    "S": np.array([172.0, 138.0, 46.0]),
    "A": np.array([102.0, 38.0, 148.0]),
    "B": np.array([36.0, 70.0, 120.0]),
    "C": np.array([52.0, 101.0, 68.0]),
}


def _parse_int_tokens(text: str) -> List[int]:
    # Collapse spaces around commas (e.g. OCR reading "254, 150" -> "254,150")!
    cleaned = re.sub(r"([0-9])\s*[,，]\s*([0-9])", r"\1,\2", text)
    out = []
    for tok in re.findall(r"[0-9][0-9,]{1,}", cleaned):
        try:
            out.append(int(tok.replace(",", "")))
        except ValueError:
            pass
    return out


def _parse_signed_int(text: str) -> Optional[int]:
    cleaned = re.sub(r"([0-9])\s*[,，]\s*([0-9])", r"\1,\2", text)
    m = re.search(r"([+\-−]?)\s*([0-9][0-9,]*)", cleaned)
    if not m:
        return None
    sign = -1 if m.group(1) in ("-", "−") else 1
    try:
        return sign * int(m.group(2).replace(",", ""))
    except ValueError:
        return None


class ScreenVision:
    """Blazing-fast (<350ms active / 0.7ms match-confirm) perception pipeline."""

    def __init__(self, catalog: CatalogDB, config: CalibrationConfig):
        self.catalog = catalog
        self.config = config
        self._ocr = None
        self._cat_icon_templates: Optional[Dict[str, np.ndarray]] = None

    def _get_cat_icon_templates(self) -> Dict[str, np.ndarray]:
        if self._cat_icon_templates is None:
            self._cat_icon_templates = {}
            tpl_path = os.path.join(os.path.dirname(self.catalog.catalog_path), "category_icon_templates.npz")
            if os.path.exists(tpl_path):
                try:
                    data = np.load(tpl_path)
                    for k in data.files:
                        self._cat_icon_templates[str(k)] = np.asarray(data[k], dtype=np.float32)
                except Exception:
                    pass
        return self._cat_icon_templates

    def _classify_item_patch(
        self,
        patch: np.ndarray,
        rarity: Optional[str],
        shape: Optional[str],
        cell_px: float = 0.0,
    ) -> Tuple[Optional[str], Optional[int]]:
        """
        Classify the centered vector category icon (or full-art Z/S/A item sprite) inside a board tile patch.
        Uses per-cell 15% inset so bright white/neon outer borders on 1x1 / grey silhouettes never pollute the mask!
        Returns (category_or_None, exact_item_id_or_None).
        """
        ph, pw, _ = patch.shape
        if ph < 18 or pw < 18:
            return None, None
        cp = cell_px if cell_px > 0.0 else float(min(ph, pw))
        pad_y = min(ph // 4, max(4, int(round(cp * 0.15))))
        pad_x = min(pw // 4, max(4, int(round(cp * 0.15))))
        inner = patch[pad_y : max(pad_y + 4, ph - pad_y), pad_x : max(pad_x + 4, pw - pad_x)]
        bg = np.median(inner.reshape(-1, 3), axis=0)
        lum = inner.mean(axis=2)
        bg_lum = float(bg.mean())
        diff = np.linalg.norm(inner - bg, axis=2)
        sat = inner.max(axis=2) - inner.min(axis=2)

        # 1. Try monochrome white/light vector category icon template match
        tpls = self._get_cat_icon_templates()
        mask = (diff > 28.0) & (lum > bg_lum + 14.0) & (sat < 55.0)
        ys, xs = np.where(mask)
        if tpls and len(xs) >= 12:
            y0, y1i = int(ys.min()), int(ys.max()) + 1
            x0, x1i = int(xs.min()), int(xs.max()) + 1
            ih, iw = y1i - y0, x1i - x0
            if ih >= 8 and iw >= 8:
                sub = mask[y0:y1i, x0:x1i].astype(np.float32)
                side = max(ih, iw)
                sq = np.zeros((side, side), dtype=np.float32)
                sq[(side - ih) // 2 : (side - ih) // 2 + ih, (side - iw) // 2 : (side - iw) // 2 + iw] = sub
                vec = np.array(
                    Image.fromarray((sq * 255).astype(np.uint8)).resize((20, 20), Image.BILINEAR),
                    dtype=np.float32,
                ) / 255.0
                std = float(vec.std())
                if std > 1e-4:
                    vec = (vec - vec.mean()) / (std + 1e-5)
                    scored = sorted(
                        ((k, float((vec * tv).mean())) for k, tv in tpls.items()),
                        key=lambda kv: -kv[1],
                    )
                    best_k, best_sc = scored[0]
                    second_sc = scored[1][1] if len(scored) > 1 else 0.0
                    if best_sc >= 0.72 and (best_sc - second_sc) >= 0.14:
                        # 3D cube icon verified 25/25 on live boards & warehouse badges = 工业物资!
                        cat_out = "工业物资" if best_k == "UNKNOWN_CUBE" else best_k
                        # Universal catalog consistency guard: never emit an impossible (category, rarity, shape)!
                        if rarity is not None or shape is not None:
                            valid = self.catalog.filter_items(
                                categories=[cat_out],
                                rarities=[rarity] if rarity else None,
                                shapes=[shape] if shape else None,
                            )
                            if not valid:
                                return None, None
                        return cat_out, None

        # 2. If Z/S/A item shows a full-art sprite (NOT a monochrome vector icon), run sprite-cropped icon lookup!
        if rarity in ("Z", "S", "A") and shape is not None:
            fg_mask = (diff > 45.0) | (lum < 40.0)
            non_bg_frac = float(fg_mask.mean())
            if non_bg_frac >= 0.12:
                fg_sat_p75 = float(np.percentile(sat[fg_mask], 75))
                fg_dark_frac = float((lum[fg_mask] < 55.0).mean())
                if fg_sat_p75 >= 48.0 or fg_dark_frac >= 0.08:
                    try:
                        matches = self.catalog.match_icon(
                            patch, rarity=rarity, shape=shape, top_k=2, cell_px=cp,
                        )
                        if matches:
                            top_item, top_sc = matches[0]
                            sec_sc = matches[1][1] if len(matches) > 1 else 0.0
                            min_sc = 0.54 if rarity in ("Z", "S") else 0.62
                            min_gap = 0.06 if rarity in ("Z", "S") else 0.08
                            if top_sc >= min_sc and (top_sc - sec_sc) >= min_gap:
                                return top_item.category, top_item.id
                    except Exception:
                        pass
        return None, None

    def _get_ocr(self):
        if self._ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            self._ocr = RapidOCR(intra_op_num_threads=4, inter_op_num_threads=1)
        return self._ocr

    def capture_window(self, win: WindowInfo) -> Image.Image:
        if sys.platform == "darwin":
            from .mac_driver import capture_window_macos

            im = capture_window_macos(win)
            if im is not None:
                return im
        mss_cls = getattr(mss, "MSS", mss.mss)
        with mss_cls() as sct:
            mon = {"left": win.left, "top": win.top, "width": win.width, "height": win.height}
            raw = sct.grab(mon)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    def ocr_line(self, img: Image.Image, region_key: str) -> str:
        """
        50ms single-line recognition-only OCR (`use_det=False, use_cls=False`)!
        40x faster than full DBNet detection while giving ~0.95+ confidence on UI lines.
        """
        if region_key not in self.config.regions:
            return ""
        x1, y1, x2, y2 = self.config.region_pixels(region_key, img.width, img.height)
        if x2 - x1 < 8 or y2 - y1 < 8:
            return ""
        crop = np.array(img.crop((x1, y1, x2, y2)))
        try:
            ocr = self._get_ocr()
            res, _ = ocr(crop, use_det=False, use_cls=False, use_rec=True)
            if not res:
                return ""
            # RapidOCR rec-only returns list of [text, score]
            first = res[0]
            if isinstance(first, (list, tuple)) and len(first) >= 1:
                return str(first[0]).strip()
            return str(first).strip()
        except Exception:
            return ""

    def ocr_colored_signed_int(self, img: Image.Image, region_key: str) -> Tuple[Optional[int], str]:
        """
        Read colored signed profit/loss text (green '+xxx', red '-xxx', gray '0') on dark UI cards.
        Uses max-RGB luminance boost for sharp OCR AND verifies sign from red/green pixel dominance!
        """
        if region_key not in self.config.regions:
            return None, ""
        x1, y1, x2, y2 = self.config.region_pixels(region_key, img.width, img.height)
        if x2 - x1 < 8 or y2 - y1 < 8:
            return None, ""
        arr = np.array(img.crop((x1, y1, x2, y2)))
        if arr.size == 0:
            return None, ""
        af = arr.astype(np.float32)
        r_ch, g_ch, b_ch = af[:, :, 0], af[:, :, 1], af[:, :, 2]
        red_cnt = int(((r_ch > 135) & ((r_ch - g_ch) > 35) & ((r_ch - b_ch) > 35)).sum())
        grn_cnt = int(((g_ch > 130) & ((g_ch - r_ch) > 18) & ((g_ch - b_ch) > 12)).sum())
        color_sign: Optional[int] = None
        if red_cnt >= 10 and red_cnt > grn_cnt * 1.8:
            color_sign = -1
        elif grn_cnt >= 10 and grn_cnt > red_cnt * 1.8:
            color_sign = 1

        lum = np.clip((np.max(af, axis=2) - 55.0) * 2.2, 0.0, 255.0).astype(np.uint8)
        rgb_boost = np.stack([lum, lum, lum], axis=2)
        txt = ""
        try:
            ocr = self._get_ocr()
            res, _ = ocr(rgb_boost, use_det=False, use_cls=False, use_rec=True)
            if res:
                first = res[0]
                txt = str(first[0]).strip() if isinstance(first, (list, tuple)) and first else str(first).strip()
            if _parse_signed_int(txt) is None:
                res2, _ = ocr(arr, use_det=False, use_cls=False, use_rec=True)
                if res2:
                    first2 = res2[0]
                    t2 = str(first2[0]).strip() if isinstance(first2, (list, tuple)) and first2 else str(first2).strip()
                    if _parse_signed_int(t2) is not None:
                        txt = t2
        except Exception:
            return None, ""

        val = _parse_signed_int(txt)
        if val is not None and val != 0 and color_sign is not None:
            # ZZZ strictly renders profit green (+) and loss red (-) -> color sign resolves OCR sign drops!
            if color_sign < 0 and val > 0:
                val = -val
            elif color_sign > 0 and val < 0 and "-" not in txt and "−" not in txt:
                val = abs(val)
        return val, txt

    def _classify_player_color(self, img: Image.Image, region_key: str) -> Optional[str]:
        """Classify 1P (red) / 2P (orange-yellow) / 3P (purple-pink) / 4P (blue) from badge or pill color."""
        if region_key not in self.config.regions:
            return None
        x1, y1, x2, y2 = self.config.region_pixels(region_key, img.width, img.height)
        if x2 - x1 < 4 or y2 - y1 < 4:
            return None
        arr = np.array(img.crop((x1, y1, x2, y2))).astype(np.float32)
        if arr.size == 0:
            return None
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        scores = {
            "1P": float(((r > 155) & (g < 88) & (b < 88) & ((r - g) > 85)).mean()),
            "2P": float(((r > 175) & (g > 110) & (g < 215) & (b < 85) & ((r - b) > 105)).mean()),
            "3P": float(((r > 135) & (g < 115) & (b > 135) & ((b - g) > 35)).mean()),
            "4P": float(((b > 160) & (r < 95) & ((b - r) > 75)).mean()),
        }
        best_p, best_s = max(scores.items(), key=lambda kv: kv[1])
        return best_p if best_s >= 0.04 else None

    def _is_red_self_badge(self, img: Image.Image, region_key: str, min_ratio: float = 0.045) -> bool:
        """
        True-red detector for 1P self badge (red circle + white person icon).
        Calibrated on live f_03.png:
          - 1P (RED SELF):  0.099 ~ 0.124
          - 2P (ORANGE):    0.000 (strictly excluded via G < 85 & R - G > 95!)
          - 3P (PURPLE):    0.000
          - 4P (BLUE):      0.000
        """
        if region_key not in self.config.regions:
            return False
        x1, y1, x2, y2 = self.config.region_pixels(region_key, img.width, img.height)
        arr = np.array(img.crop((x1, y1, x2, y2))).astype(np.float32)
        if arr.size == 0:
            return False
        red_mask = (
            (arr[:, :, 0] > 155)
            & (arr[:, :, 1] < 85)
            & (arr[:, :, 2] < 85)
            & (arr[:, :, 0] - arr[:, :, 1] > 95)
        )
        return float(red_mask.mean()) > min_ratio

    def _detect_lobby_selected_room(self, img: Image.Image) -> Optional[str]:
        """0.3ms detector for which Lobby room card currently has the bright neon-yellow selection outline."""
        W, H = img.size
        strips = [
            ("大众场", (0.155, 0.264, 0.355, 0.288)),
            ("新贵场", (0.398, 0.264, 0.598, 0.288)),
            ("富豪场", (0.642, 0.264, 0.842, 0.288)),
        ]
        best_room: Optional[str] = None
        best_score = 0.08
        for rname, (x1, y1, x2, y2) in strips:
            arr = np.array(img.crop((int(x1 * W), int(y1 * H), int(x2 * W), int(y2 * H)))).astype(np.float32)
            if arr.size == 0:
                continue
            yellow = (arr[:, :, 0] > 185) & (arr[:, :, 1] > 175) & (arr[:, :, 2] < 85)
            ratio = float(yellow.mean())
            if ratio > best_score:
                best_score = ratio
                best_room = rname
        return best_room

    def _is_player1_ready_checked(self, img: Image.Image) -> bool:
        """0.3ms detector for green checkmark on 1P avatar (proves 「继续」 was registered!)."""
        if "player1_ready_badge" not in self.config.regions:
            return False
        x1, y1, x2, y2 = self.config.region_pixels("player1_ready_badge", img.width, img.height)
        arr = np.array(img.crop((x1, y1, x2, y2))).astype(np.float32)
        if arr.size == 0:
            return False
        green_mask = (arr[:, :, 1] > 140) & (arr[:, :, 1] - arr[:, :, 0] > 45) & (arr[:, :, 1] - arr[:, :, 2] > 45)
        return float(green_mask.mean()) > 0.030

    def _fast_check_match_confirm(self, img: Image.Image) -> bool:
        """0.7ms pixel detector for 「匹配成功 / 准备」 modal."""
        W, H = img.size
        band = np.array(img.crop((int(0.06 * W), int(0.30 * H), int(0.30 * W), int(0.43 * H)))).astype(np.float32)
        gold_ratio = float(((band[:, :, 0] > 185) & (band[:, :, 1] > 155) & (band[:, :, 0] - band[:, :, 2] > 55)).mean())
        if gold_ratio < 0.55:
            return False
        gbox = np.array(img.crop((int(0.508 * W), int(0.706 * H), int(0.542 * W), int(0.758 * H)))).astype(np.float32)
        green_ratio = float(((gbox[:, :, 1] > 145) & (gbox[:, :, 1] - gbox[:, :, 0] > 45) & (gbox[:, :, 1] - gbox[:, :, 2] > 45)).mean())
        rbox = np.array(img.crop((int(0.350 * W), int(0.706 * H), int(0.386 * W), int(0.758 * H)))).astype(np.float32)
        red_ratio = float(((rbox[:, :, 0] > 145) & (rbox[:, :, 0] - rbox[:, :, 1] > 55)).mean())
        return green_ratio > 0.08 or red_ratio > 0.08

    def _fast_check_bid_alert_modal(self, img: Image.Image) -> bool:
        """
        0.5ms pixel pre-filter for centered black-band in-game alert popup:
        「出价过低，请按最新价格重新出价」 -> [ ✓ 确定 ]
        Calibrated directly from live screenshot (media_1796547840154_bd815963.jpg):
          - Full-width pitch-black band at y=0.422..0.568 (left & right wings mean < 28)
          - Dimmed background above (y=0.34..0.39, mean < 72)
          - Bright green checkmark circle on left of centered 「确定」 pill (x=0.430..0.458, y=0.560..0.600)
        """
        W, H = img.size
        left_band = np.array(img.crop((int(0.04 * W), int(0.425 * H), int(0.24 * W), int(0.565 * H)))).astype(np.float32)
        right_band = np.array(img.crop((int(0.76 * W), int(0.425 * H), int(0.96 * W), int(0.565 * H)))).astype(np.float32)
        if float(left_band.mean()) > 28.0 or float(right_band.mean()) > 28.0:
            return False
        top_dim = np.array(img.crop((int(0.05 * W), int(0.34 * H), int(0.25 * W), int(0.395 * H)))).astype(np.float32)
        if float(top_dim.mean()) > 75.0:
            return False
        gchk = np.array(img.crop((int(0.430 * W), int(0.560 * H), int(0.458 * W), int(0.600 * H)))).astype(np.float32)
        green_ratio = float(((gchk[:, :, 1] > 135) & (gchk[:, :, 1] - gchk[:, :, 0] > 40) & (gchk[:, :, 1] - gchk[:, :, 2] > 40)).mean())
        return green_ratio > 0.08

    def _fast_check_reward_modal(self, img: Image.Image) -> bool:
        """
        0.5ms pixel pre-filter for centered black-band 「获得」 reward popup:
        「获得」 -> [item icon + amount] -> [ ✓ 确认 ] (y=0.648..0.703).
        """
        W, H = img.size
        left_band = np.array(img.crop((int(0.04 * W), int(0.35 * H), int(0.24 * W), int(0.64 * H)))).astype(np.float32)
        right_band = np.array(img.crop((int(0.76 * W), int(0.35 * H), int(0.96 * W), int(0.64 * H)))).astype(np.float32)
        if float(left_band.mean()) > 34.0 or float(right_band.mean()) > 34.0:
            return False
        top_dim = np.array(img.crop((int(0.05 * W), int(0.10 * H), int(0.25 * W), int(0.24 * H)))).astype(np.float32)
        if float(top_dim.mean()) > 65.0:
            return False
        gchk = np.array(img.crop((int(0.426 * W), int(0.648 * H), int(0.462 * W), int(0.702 * H)))).astype(np.float32)
        green_ratio = float(((gchk[:, :, 1] > 135) & (gchk[:, :, 1] - gchk[:, :, 0] > 40) & (gchk[:, :, 1] - gchk[:, :, 2] > 40)).mean())
        return green_ratio > 0.06

    def _fast_check_task_modal(self, img: Image.Image) -> bool:
        """
        0.5ms pixel pre-filter for 「任务清单」 (weekly/season auction tasks) modal:
          - Dimmed outer left/right wings (mean < 58; calibrated ~36.4 / 37.4)
          - Warm bronze/beige close pill '×' top-right (x=0.710..0.748, y=0.218..0.258)
          - Brighter silver task-row interior vs dimmed outer backdrop
        """
        W, H = img.size
        outer_l = np.array(img.crop((int(0.02 * W), int(0.25 * H), int(0.14 * W), int(0.75 * H)))).astype(np.float32)
        outer_r = np.array(img.crop((int(0.86 * W), int(0.25 * H), int(0.98 * W), int(0.75 * H)))).astype(np.float32)
        ol_m, or_m = float(outer_l.mean()), float(outer_r.mean())
        if ol_m > 58.0 or or_m > 58.0:
            return False
        close_pill = np.array(img.crop((int(0.710 * W), int(0.218 * H), int(0.748 * W), int(0.258 * H)))).astype(np.float32)
        cm = close_pill.mean(axis=(0, 1))
        if float(cm[0]) < 62.0 or float(cm[0] - cm[2]) < 10.0:
            return False
        row_mid = np.array(img.crop((int(0.42 * W), int(0.335 * H), int(0.56 * W), int(0.375 * H)))).astype(np.float32)
        return float(row_mid.mean()) > max(ol_m, or_m) + 35.0

    def _detect_lobby_task_badge(self, img: Image.Image) -> bool:
        """Detect red/orange notification badge on top-right of lobby 「拍卖任务」 button."""
        if "lobby_task_badge" not in self.config.regions:
            return False
        x1, y1, x2, y2 = self.config.region_pixels("lobby_task_badge", img.width, img.height)
        if x2 - x1 < 4 or y2 - y1 < 4:
            return False
        crop = np.array(img.crop((x1, y1, x2, y2))).astype(np.float32)
        # Real ZZZ red triangle badge on 拍卖任务 icon: x=0.288..0.301, y=0.916..0.937, max_rgb=[254,96,97]
        r, g, b = crop[:, :, 0], crop[:, :, 1], crop[:, :, 2]
        dot_mask = (r > 160) & (r - g > 60) & (r - b > 60)
        return float(dot_mask.mean()) > 0.025

    def _detect_task_modal_claimable(self, img: Image.Image) -> bool:
        """Return True if 「一键领取」 is lit/enabled or top task row shows 「领取」."""
        if "task_modal_claim_all" in self.config.regions:
            x1, y1, x2, y2 = self.config.region_pixels("task_modal_claim_all", img.width, img.height)
            if x2 - x1 >= 8 and y2 - y1 >= 8:
                btn = np.array(img.crop((x1, y1, x2, y2))).astype(np.float32)
                # Disabled baseline: mean=[33.9,33.5,34.1], max=[126,124,121], bright_px(>160)=0.0000
                bright_px = float((btn.mean(axis=2) > 160.0).mean())
                r, g, b = btn[:, :, 0], btn[:, :, 1], btn[:, :, 2]
                lit_accent = float((((r > 165) & (g > 165) & (g - b > 45)) | ((g > 155) & (g - r > 35))).mean())
                if bright_px > 0.015 or lit_accent > 0.025 or float(btn.mean()) > 60.0:
                    return True
        row1 = self.ocr_line(img, "task_modal_row1_btn")
        return "领取" in row1 and "已领" not in row1

    def _fast_check_settlement_modal(self, img: Image.Image) -> bool:
        """
        0.5ms pixel pre-filter for BOTH Settlement modals:
          - BID LOST (silver header, plate_sat ~ 2, plate_mean ~ 68)
          - BID WON  (gold header,   plate_sat ~ 53, plate_mean ~ 84)
        Both dim the left & right outer edges (< 50) while lighting the top center header plate (> 45).
        """
        W, H = img.size
        dim_l = np.array(img.crop((int(0.02 * W), int(0.12 * H), int(0.10 * W), int(0.22 * H)))).astype(np.float32)
        dim_r = np.array(img.crop((int(0.90 * W), int(0.12 * H), int(0.98 * W), int(0.22 * H)))).astype(np.float32)
        plate = np.array(img.crop((int(0.41 * W), int(0.145 * H), int(0.59 * W), int(0.200 * H)))).astype(np.float32)
        return float(dim_l.mean()) < 50.0 and float(dim_r.mean()) < 55.0 and float(plate.mean()) > 45.0

    def _fast_check_warehouse_modal(self, img: Image.Image) -> bool:
        """
        0.5ms pixel pre-filter for Post-Win Research Station Warehouse modal:
        「非研究站所需物品已转化为竞拍硬币 / 选择物品，放入研究站仓库」 -> [前往仓库] [✓ 下一步].
        """
        W, H = img.size
        dim_top = np.array(img.crop((int(0.05 * W), int(0.10 * H), int(0.25 * W), int(0.20 * H)))).astype(np.float32)
        if float(dim_top.mean()) > 45.0:
            return False
        band = np.array(img.crop((int(0.05 * W), int(0.30 * H), int(0.22 * W), int(0.55 * H)))).astype(np.float32)
        warm_ratio = float(((band[:, :, 0] > 110) & (band[:, :, 1] > 85) & (band[:, :, 0] - band[:, :, 2] > 30)).mean())
        if warm_ratio < 0.50:
            return False
        gchk = np.array(img.crop((int(0.508 * W), int(0.742 * H), int(0.538 * W), int(0.794 * H)))).astype(np.float32)
        green_ratio = float(((gchk[:, :, 1] > 140) & (gchk[:, :, 1] - gchk[:, :, 0] > 40) & (gchk[:, :, 1] - gchk[:, :, 2] > 40)).mean())
        return green_ratio > 0.08

    def _fast_check_item_drawer(self, img: Image.Image) -> bool:
        """
        0.4ms pixel pre-filter for the accidental right-side 「可能为以下藏品：」 / 「图鉴」 drawer
        (opened if a click hits a board tile or 「图鉴」 button, covering phase_banner & bid controls).
        Signature: neutral grey header at x=0.58..0.88 + orange-red close pill [x] at x=0.905..0.958, y=0.030..0.095.
        """
        W, H = img.size
        xbtn = np.array(img.crop((int(0.905 * W), int(0.030 * H), int(0.958 * W), int(0.095 * H)))).astype(np.float32)
        warm = (xbtn[:, :, 0] - xbtn[:, :, 2] > 60.0) & (xbtn[:, :, 0] > 130.0) & (xbtn[:, :, 1] < 140.0)
        if float(warm.mean()) < 0.22:
            return False
        hdr = np.array(img.crop((int(0.58 * W), int(0.01 * H), int(0.88 * W), int(0.11 * H)))).astype(np.float32)
        hmean = hdr.mean(axis=(0, 1))
        chroma = float(hmean.max() - hmean.min())
        luma = float(hmean.mean())
        return chroma < 14.0 and 80.0 <= luma <= 185.0

    def _ocr_crop_line(self, img: Image.Image, x1n: float, y1n: float, x2n: float, y2n: float) -> str:
        W, H = img.size
        crop = np.array(img.crop((int(x1n * W), int(y1n * H), int(x2n * W), int(y2n * H))))
        if crop.shape[0] < 8 or crop.shape[1] < 8:
            return ""
        try:
            res, _ = self._get_ocr()(crop, use_det=False, use_cls=False, use_rec=True)
            if not res:
                return ""
            first = res[0]
            return str(first[0] if isinstance(first, (list, tuple)) and first else first).strip()
        except Exception:
            return ""

    def detect_phase(self, img: Image.Image) -> Tuple[GamePhase, int, float, List[str]]:
        # 1. Instant 0.7ms pixel check for 「匹配成功 / 准备」!
        if self._fast_check_match_confirm(img):
            return GamePhase.MATCH_CONFIRM, 1, 0.0, ["匹配成功(0.7ms秒检)"]

        # 2. Instant 0.5ms pre-filter + 35ms OCR for 「出价过低，请按最新价格重新出价 -> 确定」 modal!
        if self._fast_check_bid_alert_modal(img):
            alert_txt = self.ocr_line(img, "bid_alert_text")
            btn_txt = self.ocr_line(img, "bid_alert_confirm_btn")
            if (
                "确定" in btn_txt
                or any(k in alert_txt for k in ("出价过低", "重新出价", "最新价格", "价格", "确定"))
            ):
                return GamePhase.BID_ALERT_MODAL, 1, 0.0, [alert_txt, btn_txt]

        # 2.2 Instant 0.4ms check for accidental right-side 「可能为以下藏品：」 / 「图鉴」 drawer!
        if self._fast_check_item_drawer(img):
            dtitle = self._ocr_crop_line(img, 0.575, 0.025, 0.775, 0.095)
            if any(k in dtitle for k in ("可能为", "以下藏品", "藏品", "图鉴", "详情")):
                return GamePhase.ITEM_DRAWER_MODAL, 1, 0.0, [dtitle, "×"]

        # 2.5 Instant 0.5ms pre-filter + OCR for 「获得」 reward/grant modal -> [ ✓ 确认 ]!
        if self._fast_check_reward_modal(img):
            title_txt = self.ocr_line(img, "reward_modal_title")
            btn_txt = self.ocr_line(img, "reward_modal_confirm_btn")
            if ("确认" in btn_txt or "确定" in btn_txt) and any(
                k in title_txt for k in ("获得", "奖励", "恭喜", "提示", "解锁", "完成", "仓库", "放入", "入库")
            ):
                return GamePhase.REWARD_MODAL, 1, 0.0, [title_txt, btn_txt]

        # 2.6 Instant 0.5ms pre-filter + OCR for 「任务清单」 (weekly/season auction tasks)!
        if self._fast_check_task_modal(img):
            ttitle = self.ocr_line(img, "task_modal_title")
            tclaim = self.ocr_line(img, "task_modal_claim_all")
            if "任务清单" in ttitle or "一键领取" in tclaim:
                return GamePhase.TASK_MODAL, 1, 0.0, [ttitle, tclaim]

        # 3. Instant 0.5ms check for Post-Win 「放入研究站仓库 -> 下一步 / 放入仓库」 modal!
        # Note: after ticking >=1 item checkbox, the right green button changes text from 「下一步」 -> 「放入仓库」!
        if self._fast_check_warehouse_modal(img):
            wbtn = self.ocr_line(img, "warehouse_next_btn")
            if any(k in wbtn for k in ("下一步", "放入", "仓库", "入库", "继续", "确认", "确定")):
                return GamePhase.WAREHOUSE_MODAL, 1, 0.0, ["研究站仓库转化弹窗", wbtn]

        # 3. Instant 0.5ms pre-filter + 35ms rec-only check for Settlement modal (BID WON & BID LOST)!
        if self._fast_check_settlement_modal(img):
            nxt = self.ocr_line(img, "settlement_next_btn")
            hdr = self.ocr_line(img, "settlement_header")
            if "下一步" in nxt or any(k in hdr.upper() for k in ("BID", "LOST", "IOST", "WON")):
                return GamePhase.SETTLEMENT, 1, 0.0, [hdr, nxt]

        # 3. Single 50ms rec-only call on top phase_banner!
        banner = self.ocr_line(img, "phase_banner")
        round_num = 1
        m_rnd = re.search(r"第\s*([1-4])\s*回合|Round\s*([1-4])", banner, re.IGNORECASE)
        if m_rnd:
            round_num = int(m_rnd.group(1) or m_rnd.group(2))

        # Extract 1-2 digit countdown sandwiched between round/最终拍卖 and phase name!
        secs = 20.0
        # Remove "第X回合" first so we don't confuse round digit with countdown
        b_no_rnd = re.sub(r"第\s*[1-4]\s*回合", "", banner)
        m_sec = re.search(r"(\d{1,2})", b_no_rnd)
        if m_sec:
            secs = float(int(m_sec.group(1)))

        if any(k in banner for k in ("最终拍卖", "出价阶段", "Final")):
            return GamePhase.FINAL_AUCTION, round_num, secs, [banner]
        if any(k in banner for k in ("抢拍阶段", "抢拍", "提前竞拍")):
            return GamePhase.BLITZ_WAIT, round_num, secs, [banner]
        if any(k in banner for k in ("线索拍卖", "珍贵线索", "Rare")):
            return GamePhase.RARE_CLUE_AUCTION, round_num, secs, [banner]
        if any(k in banner for k in ("线索购买", "个人线索", "私人线索")):
            return GamePhase.PERSONAL_CLUE, round_num, secs, [banner]
        if any(k in banner for k in ("公共线索", "共享线索", "分享线索", "线索公示")):
            return GamePhase.PUBLIC_CLUE, round_num, secs, [banner]

        # 4. Single 35ms rec-only call on bottom-right 「匹配」 button!
        ready_txt = self.ocr_line(img, "match_ready_btn")
        if any(k in ready_txt for k in ("取消", "匹配中", "等待")):
            return GamePhase.UNKNOWN, 1, 0.0, [ready_txt]
        if "匹配" in ready_txt:
            return GamePhase.LOBBY, 1, 0.0, [ready_txt]

        return GamePhase.UNKNOWN, round_num, secs, [banner, ready_txt]

    def parse_ui_valuation(self, line: str) -> Tuple[Optional[float], Optional[float]]:
        nums = _parse_int_tokens(line)
        if len(nums) >= 2:
            return float(min(nums[0], nums[1])), float(max(nums[0], nums[1]))
        return None, None

    def _ocr_clue_card_text(self, img: Image.Image, region_key: str) -> str:
        """Read a clue text line and auto-append wrapped line 2 only when line 1 looks truncated (>=17 chars)."""
        line1 = normalize_clue_ocr_text(self.ocr_line(img, region_key))
        if not line1:
            return ""
        if len(line1) >= 17 and not line1.endswith(("。", "？", "?", "！", "!")) and region_key in self.config.regions:
            rx1, ry1, rx2, ry2 = self.config.regions[region_key]
            lh = ry2 - ry1
            px1, py1 = int(rx1 * img.width), int(min(0.98, ry2 - lh * 0.08) * img.height)
            px2, py2 = int(rx2 * img.width), int(min(0.99, ry2 + lh * 0.92) * img.height)
            if px2 - px1 >= 24 and py2 - py1 >= 10:
                crop2 = np.array(img.crop((px1, py1, px2, py2)))
                # Only spend ~35ms OCR on line 2 if there are actually bright text pixels in it!
                if float((crop2.mean(axis=2) > 145).mean()) >= 0.015:
                    try:
                        res2, _ = self._get_ocr()(crop2, use_det=False, use_cls=False, use_rec=True)
                        if res2:
                            first2 = res2[0]
                            t2 = str(first2[0]).strip() if isinstance(first2, (list, tuple)) and first2 else str(first2).strip()
                            t2 = normalize_clue_ocr_text(t2)
                            if t2 and len(t2) >= 2:
                                return line1 + t2
                    except Exception:
                        pass
        return line1

    def parse_clue_cards(self, img: Image.Image, check_lead_badges: bool = False) -> Tuple[List[ClueCandidate], Optional[int]]:
        """Read all 3 right-side clue cards using fast 40ms rec-only calls (auto-reads line 2 if wrapped)."""
        cands: List[ClueCandidate] = []
        leading_idx: Optional[int] = None

        for idx in range(3):
            text = self._ocr_clue_card_text(img, f"clue_card_{idx + 1}")
            price_txt = self.ocr_line(img, f"clue_price_{idx + 1}")
            btn_txt = self.ocr_line(img, f"clue_btn_{idx + 1}")
            if not text:
                continue
            if any(k in btn_txt for k in ("已购", "领先", "已出价")):
                leading_idx = idx
            if check_lead_badges and self._is_red_self_badge(img, f"clue_lead_{idx + 1}", min_ratio=0.045):
                leading_idx = idx
            nums = [n for n in _parse_int_tokens(price_txt) if n >= 100]
            # Never fabricate a fake 1,000 cost during phase-transition/animation frames when price OCR is empty!
            if not nums or len(text.strip()) < 4:
                continue
            cost = nums[-1]
            ctype_h, cat_h, rar_h = classify_clue_question(text)
            star_g = 6 if (ctype_h == ClueType.AVG_VALUE_PER_TILE or is_avg_value_per_tile_text(text)) else 3
            if ctype_h == ClueType.MAX_RARITY or rar_h == "Z":
                star_g = max(star_g, 5)
            cands.append(
                ClueCandidate(
                    index=idx,
                    title=text,
                    cost=cost,
                    star_grade=star_g,
                    clue_type_hint=ctype_h,
                    category_hint=cat_h,
                    rarity_hint=rar_h,
                )
            )
        return cands, leading_idx

    @staticmethod
    def _classify_rgb_rarity(rgb: np.ndarray) -> str:
        """Hue/saturation rarity classifier invariant to silhouette vs bright full-art gradients."""
        r, g, b = float(rgb[0]), float(rgb[1]), float(rgb[2])
        mx, mn = max(r, g, b), min(r, g, b)
        sat_abs = mx - mn
        sat_rel = sat_abs / max(1.0, mx)
        if sat_abs < 20.0 or sat_rel < 0.17:
            return "D"
        h, _, _ = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        h_deg = h * 360.0
        if h_deg < 24.0 or h_deg >= 332.0:
            return "Z"
        if 24.0 <= h_deg < 78.0:
            return "S"
        if 78.0 <= h_deg < 175.0:
            return "C"
        if 175.0 <= h_deg < 248.0:
            return "B"
        return "A"

    @staticmethod
    def _snap_board_subgrid(
        sub: np.ndarray, x1: int, y1: int, x2: int, y2: int
    ) -> Tuple[int, int, int, int]:
        """Auto-snap nominal board_grid inside padded crop to exact outer black board frame."""
        sh, sw, _ = sub.shape
        lum = sub.mean(axis=2)
        ym0, ym1 = max(0, int(y1 + (y2 - y1) * 0.12)), min(sh, int(y2 - (y2 - y1) * 0.12))
        xm0, xm1 = max(0, int(x1 + (x2 - x1) * 0.12)), min(sw, int(x2 - (x2 - x1) * 0.12))
        if ym1 - ym0 < 40 or xm1 - xm0 < 40:
            return x1, y1, x2, y2

        def find_inward_edge(prof: np.ndarray, base: int, from_end: bool, fallback: int) -> int:
            n = len(prof)
            if not from_end:
                for i in range(0, n - 4):
                    if prof[i] > 55.0:
                        win = prof[i + 1 : min(n, i + 9)]
                        if len(win) >= 2 and float(win.min()) < 22.0:
                            k = int(np.argmin(win))
                            if prof[i + 1] < prof[i] - 12.0 or k <= 3:
                                return base + i + 1 + k
            else:
                for i in range(n - 1, 3, -1):
                    if prof[i] > 55.0:
                        lo = max(0, i - 8)
                        win = prof[lo:i]
                        if len(win) >= 2 and float(win.min()) < 22.0:
                            k = int(np.argmin(win))
                            if prof[i - 1] < prof[i] - 12.0 or (i - 1 - (lo + k)) <= 3:
                                return base + lo + k
            return fallback

        mx = min(x1, sw - x2)
        my = min(y1, sh - y2)
        lx0, lx1 = max(0, x1 - mx), min(sw, x1 + mx)
        rx0, rx1 = max(0, x2 - mx), min(sw, x2 + mx)
        ty0, ty1 = max(0, y1 - my), min(sh, y1 + my)
        by0, by1 = max(0, y2 - my), min(sh, y2 + my)

        nx1 = find_inward_edge(lum[ym0:ym1, lx0:lx1].mean(axis=0), lx0, False, x1)
        nx2 = find_inward_edge(lum[ym0:ym1, rx0:rx1].mean(axis=0), rx0, True, x2)
        ny1 = find_inward_edge(lum[ty0:ty1, xm0:xm1].mean(axis=1), ty0, False, y1)
        ny2 = find_inward_edge(lum[by0:by1, xm0:xm1].mean(axis=1), by0, True, y2)

        nw, nh = nx2 - nx1, ny2 - ny1
        ow, oh = x2 - x1, y2 - y1
        if (
            0.90 * ow <= nw <= 1.10 * ow
            and 0.90 * oh <= nh <= 1.10 * oh
            and 1.12 <= nw / max(1, nh) <= 1.28
        ):
            return nx1, ny1, nx2, ny2
        return x1, y1, x2, y2

    @staticmethod
    def _is_dashed_single_cell(cell: np.ndarray) -> bool:
        """Detect dashed 1x1 partial-hint borders (regular notch oscillations on all 4 edges)."""
        hc, wc, _ = cell.shape
        if hc < 16 or wc < 16:
            return False
        d0y, d1y = max(2, int(round(hc * 0.025))), max(6, int(round(hc * 0.095)))
        d0x, d1x = max(2, int(round(wc * 0.025))), max(6, int(round(wc * 0.095)))
        m0x, m1x = int(round(wc * 0.18)), int(round(wc * 0.82))
        m0y, m1y = int(round(hc * 0.18)), int(round(hc * 0.82))
        edges = [
            cell[d0y:d1y, m0x:m1x].max(axis=2).max(axis=0),
            cell[hc - d1y : hc - d0y, m0x:m1x].max(axis=2).max(axis=0),
            cell[m0y:m1y, d0x:d1x].max(axis=2).max(axis=1),
            cell[m0y:m1y, wc - d1x : wc - d0x].max(axis=2).max(axis=1),
        ]
        trans = 0
        ratios = []
        for e in edges:
            if e.size < 8:
                continue
            p90 = float(np.percentile(e, 90))
            if p90 < 80.0:
                continue
            hi = e >= (p90 * 0.74)
            trans += int(np.abs(np.diff(hi.astype(np.int32))).sum())
            ratios.append(float(np.percentile(e, 15)) / p90)
        return trans >= 10 and bool(ratios) and float(np.mean(ratios)) < 0.78

    def analyze_board_grid(self, img: Image.Image, rows: int = 10, cols: int = 12) -> Tuple[List[BoardItem], int, Optional[int]]:
        x1, y1, x2, y2 = self.config.region_pixels("board_grid", img.width, img.height)
        if x2 - x1 < 120 or y2 - y1 < 100:
            return [], 0, None

        # Step 1: Pad-crop and auto-snap to exact outer black border of the 12x10 grid!
        pad_x = max(20, int(round(img.width * 0.022)))
        pad_y = max(20, int(round(img.height * 0.022)))
        ox1, oy1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
        ox2, oy2 = min(img.width, x2 + pad_x), min(img.height, y2 + pad_y)
        sub = np.array(img.crop((ox1, oy1, ox2, oy2))).astype(np.float32)
        sx1, sy1, sx2, sy2 = self._snap_board_subgrid(sub, x1 - ox1, y1 - oy1, x2 - ox1, y2 - oy1)
        arr = sub[sy1:sy2, sx1:sx2]
        H, W, _ = arr.shape
        if H < 100 or W < 120:
            return [], 0, None
        ch = H / rows
        cw = W / cols

        # Step 2: Revealed-cell mask (unrevealed dark charcoal cells have mean ~21, p85 ~25).
        revealed = np.zeros((rows, cols), dtype=bool)
        occupied_rows: List[int] = []
        for r in range(rows):
            ry0, ry1 = int(round(r * ch)), int(round((r + 1) * ch))
            for c in range(cols):
                cx0, cx1 = int(round(c * cw)), int(round((c + 1) * cw))
                cell = arr[ry0:ry1, cx0:cx1]
                hc, wc, _ = cell.shape
                if hc < 8 or wc < 8:
                    continue
                inner = cell[int(hc * 0.10) : int(hc * 0.90), int(wc * 0.10) : int(wc * 0.90)]
                lum_in = inner.mean(axis=2)
                if float(lum_in.mean()) < 36.0 and float(np.percentile(lum_in, 85)) < 48.0:
                    continue
                revealed[r, c] = True
                occupied_rows.append(r)

        revealed_tiles = int(revealed.sum())
        if revealed_tiles == 0:
            return [], 0, None

        # Step 3: Geometry-first border connectivity (immune to full-art sprites & color gradients!).
        # External borders have a continuous black gutter along 0.14..0.86 (min col/row p75 <= 18);
        # Internal borders stay bright (>= 52) even when a cartoon sprite crosses the middle!
        half_x = max(4, int(round(cw * 0.11)))
        half_y = max(4, int(round(ch * 0.11)))

        def border_score(r1: int, c1: int, r2: int, c2: int) -> float:
            if r1 == r2:
                bx = int(round(max(c1, c2) * cw))
                by0, by1 = int(round((r1 + 0.14) * ch)), int(round((r1 + 0.86) * ch))
                strip = arr[by0:by1, max(0, bx - half_x) : min(W, bx + half_x + 1)]
                if strip.size == 0:
                    return 0.0
                return float(np.percentile(strip.mean(axis=2), 75, axis=0).min())
            else:
                by = int(round(max(r1, r2) * ch))
                bx0, bx1 = int(round((c1 + 0.14) * cw)), int(round((c1 + 0.86) * cw))
                strip = arr[max(0, by - half_y) : min(H, by + half_y + 1), bx0:bx1]
                if strip.size == 0:
                    return 0.0
                return float(np.percentile(strip.mean(axis=2), 75, axis=1).min())

        edge_scores: Dict[Tuple[Tuple[int, int], Tuple[int, int]], float] = {}
        adj: Dict[Tuple[int, int], set] = {
            (r, c): set() for r in range(rows) for c in range(cols) if revealed[r, c]
        }
        for r in range(rows):
            for c in range(cols):
                if not revealed[r, c]:
                    continue
                for dr, dc in ((0, 1), (1, 0)):
                    nr, nc = r + dr, c + dc
                    if 0 <= nr < rows and 0 <= nc < cols and revealed[nr, nc]:
                        sc = border_score(r, c, nr, nc)
                        edge_scores[((r, c), (nr, nc))] = sc
                        if sc > 36.0:
                            adj[(r, c)].add((nr, nc))
                            adj[(nr, nc)].add((r, c))

        catalog_shapes = {"1x1", "1x2", "2x1", "2x2", "2x3", "3x2", "3x3", "3x4", "4x3"}

        def get_components(nodes_set: set) -> List[List[Tuple[int, int]]]:
            vis: set = set()
            comps: List[List[Tuple[int, int]]] = []
            for nd in sorted(nodes_set):
                if nd in vis:
                    continue
                stack = [nd]
                vis.add(nd)
                comp: List[Tuple[int, int]] = []
                while stack:
                    u = stack.pop()
                    comp.append(u)
                    for v in adj[u]:
                        if v in nodes_set and v not in vis:
                            vis.add(v)
                            stack.append(v)
                comps.append(comp)
            return comps

        def split_until_rect(comp: List[Tuple[int, int]]) -> List[List[Tuple[int, int]]]:
            rs = [p[0] for p in comp]
            cs = [p[1] for p in comp]
            h = max(rs) - min(rs) + 1
            w = max(cs) - min(cs) + 1
            is_filled_rect = (len(comp) == w * h)
            if is_filled_rect and f"{w}x{h}" in catalog_shapes:
                return [comp]
            comp_set = set(comp)
            internal_edges = []
            for u in comp:
                for v in adj[u]:
                    if v in comp_set and u < v:
                        sc = edge_scores.get((u, v), edge_scores.get((v, u), 999.0))
                        internal_edges.append((sc, u, v))
            if not internal_edges:
                return [[p] for p in comp]
            internal_edges.sort(key=lambda x: x[0])
            weakest_sc, u, v = internal_edges[0]
            # If truly rectangular (non-catalog shape) with every internal border rock-solid, preserve it intact!
            if is_filled_rect and weakest_sc >= 52.0:
                return [comp]
            adj[u].discard(v)
            adj[v].discard(u)
            out: List[List[Tuple[int, int]]] = []
            for sub_c in get_components(comp_set):
                out.extend(split_until_rect(sub_c))
            return out

        final_comps: List[List[Tuple[int, int]]] = []
        for raw_c in get_components(set(adj.keys())):
            final_comps.extend(split_until_rect(raw_c))

        # Step 4: Classify each rectangular item's rarity from its whole outer neon rim + 4 outer corners!
        items: List[BoardItem] = []
        sid = 1
        final_comps.sort(key=lambda cs: (min(p[0] for p in cs), min(p[1] for p in cs)))
        for comp in final_comps:
            rs = [p[0] for p in comp]
            cs = [p[1] for p in comp]
            r0, r1p = min(rs), max(rs) + 1
            c0, c1p = min(cs), max(cs) + 1
            h = r1p - r0
            w = c1p - c0
            patch = arr[
                int(round(r0 * ch)) : int(round(r1p * ch)),
                int(round(c0 * cw)) : int(round(c1p * cw)),
            ]
            ph_p, pw_p, _ = patch.shape
            if ph_p < 8 or pw_p < 8:
                continue

            is_dashed = (w == 1 and h == 1 and self._is_dashed_single_cell(patch))

            rx_in, rx_out = max(2, int(round(cw * 0.05))), max(4, int(round(cw * 0.11)))
            ry_in, ry_out = max(2, int(round(ch * 0.05))), max(4, int(round(ch * 0.11)))
            mx_e = max(2, int(round(cw * 0.18)))
            my_e = max(2, int(round(ch * 0.18)))

            rim_parts = [
                patch[ry_in:ry_out, mx_e : max(mx_e + 1, pw_p - mx_e)].reshape(-1, 3),
                patch[max(0, ph_p - ry_out) : max(1, ph_p - ry_in), mx_e : max(mx_e + 1, pw_p - mx_e)].reshape(-1, 3),
                patch[my_e : max(my_e + 1, ph_p - my_e), rx_in:rx_out].reshape(-1, 3),
                patch[my_e : max(my_e + 1, ph_p - my_e), max(0, pw_p - rx_out) : max(1, pw_p - rx_in)].reshape(-1, 3),
            ]
            rim_all = np.concatenate([p for p in rim_parts if p.size > 0], axis=0)

            off_y, c_sz_y = max(4, int(round(ch * 0.11))), max(4, int(round(ch * 0.14)))
            off_x, c_sz_x = max(4, int(round(cw * 0.11))), max(4, int(round(cw * 0.14)))
            outer_corners = np.concatenate([
                patch[off_y : off_y + c_sz_y, off_x : off_x + c_sz_x].reshape(-1, 3),
                patch[off_y : off_y + c_sz_y, max(0, pw_p - off_x - c_sz_x) : max(1, pw_p - off_x)].reshape(-1, 3),
                patch[max(0, ph_p - off_y - c_sz_y) : max(1, ph_p - off_y), off_x : off_x + c_sz_x].reshape(-1, 3),
                patch[max(0, ph_p - off_y - c_sz_y) : max(1, ph_p - off_y), max(0, pw_p - off_x - c_sz_x) : max(1, pw_p - off_x)].reshape(-1, 3),
            ], axis=0)

            rim_lit = rim_all[rim_all.mean(axis=1) > 45.0] if rim_all.size > 0 else np.empty((0, 3), dtype=np.float32)
            if len(rim_lit) >= 20:
                rim_sat = rim_lit.max(axis=1) - rim_lit.min(axis=1)
                p50_sat = float(np.percentile(rim_sat, 50))
                if p50_sat < 20.0:
                    st = "D"
                else:
                    st = self._classify_rgb_rarity(np.median(rim_lit[rim_sat >= p50_sat], axis=0))
            else:
                st = self._classify_rgb_rarity(np.median(outer_corners, axis=0))

            if st == "D" and outer_corners.size > 0:
                c_rar = self._classify_rgb_rarity(np.median(outer_corners, axis=0))
                if c_rar != "D":
                    st = c_rar

            rarity_out: Optional[str] = None if st == "D" else st
            shp: Optional[str] = None if is_dashed else f"{w}x{h}"
            cat_hint, exact_id = self._classify_item_patch(patch, rarity_out, shp, cell_px=min(ch, cw))
            items.append(
                BoardItem(
                    slot_id=sid,
                    row=r0,
                    col=c0,
                    shape=shp,
                    rarity=rarity_out,
                    category=cat_hint,
                    exact_item_id=exact_id,
                    is_dashed=is_dashed,
                )
            )
            sid += 1

        bottom_row_excl = (max(occupied_rows) + 1) if occupied_rows else None
        return items, revealed_tiles, bottom_row_excl

    def observe_image(self, img: Image.Image) -> FrameObservation:
        obs = FrameObservation()
        obs.phase, obs.round_num, obs.seconds_left, det_lines = self.detect_phase(img)
        obs.raw_ocr_lines["phase_banner"] = det_lines

        if obs.phase == GamePhase.LOBBY:
            obs.lobby_selected_room = self._detect_lobby_selected_room(img)
            obs.lobby_task_badge = self._detect_lobby_task_badge(img)
            bal_line = self.ocr_line(img, "balance_bar")
            obs.raw_ocr_lines["balance_bar"] = [bal_line]
            bal_nums = _parse_int_tokens(bal_line)
            if bal_nums:
                obs.my_balance = bal_nums[0]
            return obs

        if obs.phase == GamePhase.TASK_MODAL:
            obs.task_modal_has_claimable = self._detect_task_modal_claimable(img)
            return obs

        if obs.phase in (GamePhase.MATCH_CONFIRM, GamePhase.BID_ALERT_MODAL, GamePhase.ITEM_DRAWER_MODAL, GamePhase.REWARD_MODAL, GamePhase.WAREHOUSE_MODAL, GamePhase.BLITZ_WAIT, GamePhase.UNKNOWN):
            return obs

        if obs.phase == GamePhase.SETTLEMENT:
            hdr_txt = det_lines[0].upper() if det_lines else ""
            nxt_txt = det_lines[1] if len(det_lines) > 1 else ""
            obs.settlement_won = ("WON" in hdr_txt)
            wname_line = self.ocr_line(img, "settlement_winner_name")
            bval_line = self.ocr_line(img, "settlement_box_val")
            wcost_line = self.ocr_line(img, "settlement_winner_cost")
            wprof_val, wprof_line = self.ocr_colored_signed_int(img, "settlement_winner_prof")
            skip_line = self.ocr_line(img, "settlement_skip_hint")
            obs.raw_ocr_lines["settlement_winner_name"] = [wname_line]
            obs.raw_ocr_lines["settlement_box_val"] = [bval_line]
            obs.raw_ocr_lines["settlement_winner_cost"] = [wcost_line]
            obs.raw_ocr_lines["settlement_winner_prof"] = [wprof_line]
            obs.raw_ocr_lines["settlement_skip_hint"] = [skip_line]

            obs.settlement_winner_name = wname_line.strip() or None
            # Require >= 20,000 so mid-roll count-up digits (like '1,713' on BID WON) are never captured as box_value!
            nums = [n for n in _parse_int_tokens(bval_line) if n >= 20_000]
            obs.settlement_box_value = nums[0] if nums else None
            c_nums = [n for n in _parse_int_tokens(wcost_line) if n >= 1000]
            obs.settlement_winner_cost = c_nums[0] if c_nums else None
            obs.settlement_winner_profit = wprof_val

            # Read all 3 non-winner players at bottom-left (slot 1..3: player tag, self badge, profit/loss)
            others: List[Dict[str, Any]] = []
            parsed_others_cnt = 0
            my_other_profit: Optional[int] = None
            for slot_idx in (1, 2, 3):
                p_key = f"settlement_{slot_idx}p_profit"
                pill_key = f"settlement_p{slot_idx}_pill"
                badge_key = f"settlement_p{slot_idx}_badge"
                p_val, p_raw = self.ocr_colored_signed_int(img, p_key)
                obs.raw_ocr_lines[p_key] = [p_raw]
                p_tag = self._classify_player_color(img, pill_key)
                if not p_tag:
                    pill_txt = self.ocr_line(img, pill_key).upper()
                    m_p = re.search(r"([1-4])\s*P", pill_txt)
                    p_tag = f"{m_p.group(1)}P" if m_p else f"{slot_idx}P"
                is_self = (not obs.settlement_won) and self._is_red_self_badge(img, badge_key, min_ratio=0.035)
                if p_val is not None:
                    parsed_others_cnt += 1
                    if is_self:
                        my_other_profit = p_val
                others.append({
                    "slot": slot_idx,
                    "player": p_tag,
                    "is_self": is_self,
                    "profit": p_val,
                    "raw": p_raw,
                })
            obs.settlement_others = others

            # Cross-check whether unboxing animation has 100% completed:
            # During item-by-item reveal, bottom 3 player profits are BLANK and box_value is still climbing!
            # Once finished, box_value - winner_cost ≈ winner_profit AND >=2 of the 3 bottom players show numbers!
            winner_math_ok = (
                obs.settlement_box_value is not None
                and obs.settlement_winner_cost is not None
                and (
                    obs.settlement_winner_profit is None
                    or abs((obs.settlement_box_value - obs.settlement_winner_cost) - obs.settlement_winner_profit)
                    <= max(5_000, int(obs.settlement_box_value * 0.02))
                )
            )
            has_next_btn = ("下一步" in nxt_txt) or ("下" in nxt_txt and "步" in nxt_txt)
            obs.settlement_complete = bool(
                has_next_btn
                and obs.settlement_box_value is not None
                and obs.settlement_winner_cost is not None
                and winner_math_ok
                and parsed_others_cnt >= 2
            )
            obs.settlement_animating = not obs.settlement_complete

            if obs.settlement_won and obs.settlement_box_value is not None and obs.settlement_winner_cost is not None:
                obs.settlement_my_profit = (
                    obs.settlement_winner_profit
                    if obs.settlement_winner_profit is not None
                    else (obs.settlement_box_value - obs.settlement_winner_cost)
                )
            elif not obs.settlement_won:
                if my_other_profit is not None:
                    obs.settlement_my_profit = my_other_profit
                elif others and others[0]["profit"] is not None:
                    obs.settlement_my_profit = others[0]["profit"]
            return obs

        # Active round: fast single-line rec-only reads (~40ms each!)
        bal_line = self.ocr_line(img, "balance_bar")
        val_line = self.ocr_line(img, "ui_valuation_bar")
        obs.raw_ocr_lines["balance_bar"] = [bal_line]
        obs.raw_ocr_lines["ui_valuation_bar"] = [val_line]

        bal_nums = _parse_int_tokens(bal_line)
        if bal_nums:
            obs.my_balance = bal_nums[0]
        obs.ui_min_value, obs.ui_max_value = self.parse_ui_valuation(val_line)
        obs.board_items, obs.revealed_tiles_count, obs.bottom_most_row_exclusive = self.analyze_board_grid(img)
        obs.my_ready_checked = self._is_player1_ready_checked(img)

        if obs.phase == GamePhase.PERSONAL_CLUE:
            obs.clue_candidates, bought = self.parse_clue_cards(img, check_lead_badges=False)
            obs.personal_bought_this_round = bought is not None
            st_line = self.ocr_line(img, "bid_status_area")
            obs.raw_ocr_lines["bid_status_area"] = [st_line]
            if "1/1" in st_line:
                obs.personal_bought_this_round = True
            # Capture any numeric personal clue that has already flipped from '?' to its revealed answer
            # (read raw card slots too in case '已购' hides the price token!).
            seen_card_txt = set()
            for c in obs.clue_candidates:
                seen_card_txt.add(c.title)
                cl = parse_clue_text(c.title, source="personal")
                if cl:
                    obs.parsed_clues.append(cl)
            if obs.personal_bought_this_round:
                for idx in range(3):
                    raw_t = self._ocr_clue_card_text(img, f"clue_card_{idx + 1}")
                    if raw_t and raw_t not in seen_card_txt:
                        cl = parse_clue_text(raw_t, source="personal")
                        if cl:
                            obs.parsed_clues.append(cl)

        elif obs.phase == GamePhase.PUBLIC_CLUE:
            pub_line = self._ocr_clue_card_text(img, "clue_log_panel")
            obs.raw_ocr_lines["clue_log_panel"] = [pub_line]
            cl = parse_clue_text(pub_line, source="public")
            if cl:
                obs.parsed_clues.append(cl)

        elif obs.phase == GamePhase.RARE_CLUE_AUCTION:
            obs.clue_candidates, obs.leading_rare_clue_index = self.parse_clue_cards(img, check_lead_badges=True)
            seen_rare_txt = set()
            for c in obs.clue_candidates:
                seen_rare_txt.add(c.title)
                cl = parse_clue_text(c.title, source="rare")
                if cl:
                    obs.parsed_clues.append(cl)
            # When auction timer expires and won clue flips in-place (price disappears), still capture answer!
            if obs.seconds_left <= 2.0 and len(obs.clue_candidates) < 3:
                for idx in range(3):
                    raw_t = self._ocr_clue_card_text(img, f"clue_card_{idx + 1}")
                    if raw_t and raw_t not in seen_rare_txt:
                        cl = parse_clue_text(raw_t, source="rare")
                        if cl:
                            obs.parsed_clues.append(cl)

        elif obs.phase == GamePhase.FINAL_AUCTION:
            row1_line = self.ocr_line(img, "bid_1st_row")
            staged_line = self.ocr_line(img, "bid_staged_area")
            small_line = self.ocr_line(img, "bid_plus_small_btn")
            big_line = self.ocr_line(img, "bid_plus_big_btn")
            st_line = self.ocr_line(img, "bid_status_area")
            obs.raw_ocr_lines.update({
                "bid_1st_row": [row1_line],
                "bid_staged_area": [staged_line],
                "bid_steps": [small_line, big_line],
                "bid_status_area": [st_line],
            })

            row1_nums = [n for n in _parse_int_tokens(row1_line) if n >= 1000]
            if row1_nums:
                obs.current_highest_bid = row1_nums[0]
            obs.am_i_highest_bidder = (
                obs.current_highest_bid > 0
                and self._is_red_self_badge(img, "bid_1st_badge", min_ratio=0.045)
            )

            # Capture full 4-player bid leaderboard (1st..4th) without adding latency to 5s clutch counter-bids!
            if obs.current_highest_bid > 0:
                p1_tag = self._classify_player_color(img, "bid_1st_badge") or ("1P" if obs.am_i_highest_bidder else None)
                board_rows: List[Dict[str, Any]] = [{
                    "rank": 1,
                    "player": p1_tag,
                    "is_self": obs.am_i_highest_bidder,
                    "bid": obs.current_highest_bid,
                }]
                if obs.seconds_left > 6.5 or obs.am_i_highest_bidder or obs.seconds_left <= 2.5:
                    for rank_idx, r_name in ((2, "2nd"), (3, "3rd"), (4, "4th")):
                        rk_row = f"bid_{r_name}_row"
                        rk_badge = f"bid_{r_name}_badge"
                        r_txt = self.ocr_line(img, rk_row)
                        r_nums = [n for n in _parse_int_tokens(r_txt) if n >= 1000]
                        if r_nums:
                            is_me = self._is_red_self_badge(img, rk_badge, min_ratio=0.045)
                            ptag = self._classify_player_color(img, rk_badge) or ("1P" if is_me else None)
                            board_rows.append({
                                "rank": rank_idx,
                                "player": ptag,
                                "is_self": is_me,
                                "bid": r_nums[0],
                            })
                obs.final_bid_board = board_rows

            staged_nums = [n for n in _parse_int_tokens(staged_line) if n >= 1000]
            if staged_nums:
                obs.staged_my_bid = staged_nums[0]

            s_nums = [n for n in _parse_int_tokens(small_line) if n >= 10_000]
            b_nums = [n for n in _parse_int_tokens(big_line) if n >= 10_000]
            if s_nums:
                obs.small_bid_step = s_nums[0]
            if b_nums and (not s_nums or b_nums[0] >= s_nums[0]):
                obs.big_bid_step = b_nums[0]

            m_rem = re.search(r"([0-5])", st_line)
            if m_rem:
                obs.my_bids_used = max(0, min(5, 5 - int(m_rem.group(1))))
                obs.my_bids_used_known = True

        return obs

    def observe(self, win: WindowInfo) -> Tuple[FrameObservation, Image.Image]:
        img = self.capture_window(win)
        return self.observe_image(img), img
