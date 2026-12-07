"""
Research Station Red (Z-tier) Collectible Tracker & Warehouse Modal Scanner
===========================================================================
Tracks owned vs missing red (Z-rarity) Tab-1 collectibles from the player's
in-game screenshots (`data/red_collection.json` + `data/collection_red_refs/`),
and scans the post-win 「选择物品，放入研究站仓库」 (`WAREHOUSE_MODAL`) 2×7 grid
to automatically select uncollected red Tab-1 items before clicking 「下一步」.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image


# Masked 38x38 sliding template inside 48x48 query: ignores top-left category badge,
# top-right yellow checkbox ring (warehouse cards), and bottom-right 'Z' badge (catalog icons).
_TPL_MASK = np.ones((38, 38), dtype=np.uint8)
_TPL_MASK[:9, :9] = 0
_TPL_MASK[:12, 23:] = 0
_TPL_MASK[25:, 25:] = 0

_EDGE_MASK = np.ones((36, 36), dtype=np.uint8)
_EDGE_MASK[:11, :11] = 0  # ignore top-left diamond badge inside 48x48 Sobel map


def _tile_edge_feat(rgb: np.ndarray) -> np.ndarray:
    """Color-invariant 48x48 Sobel gradient magnitude map for matching owned vs missing tiles."""
    g = cv2.resize(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), (48, 48), interpolation=cv2.INTER_AREA).astype(np.float32)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.sqrt(gx * gx + gy * gy)
    p95 = float(np.percentile(mag[6:42, 6:42], 95))
    return np.clip(mag / p95, 0.0, 1.5) if p95 > 1e-3 else mag


def _edge_ncc(q48_mag: np.ndarray, t48_mag: np.ndarray) -> float:
    return float(cv2.matchTemplate(q48_mag, t48_mag[6:42, 6:42], cv2.TM_CCOEFF_NORMED, mask=_EDGE_MASK).max())


def _is_red_owned_tile(crop_rgb: np.ndarray) -> bool:
    """Check whether a Tab-1 collection slot tile has a vivid red (owned Z-tier) card backdrop."""
    th, tw = crop_rgb.shape[:2]
    if th < 12 or tw < 12:
        return False
    inn = crop_rgb[int(th * 0.10) : int(th * 0.90), int(tw * 0.10) : int(tw * 0.90)].astype(np.float32)
    if inn.size == 0:
        return False
    r, g, b = inn[:, :, 0], inn[:, :, 1], inn[:, :, 2]
    red_ratio = float(((r > 130.0) & (r - g > 50.0) & (r - b > 50.0)).mean())
    return red_ratio >= 0.14


def _fit_row_gutter_phase(row_prof: np.ndarray, ph: int, py_try: float, gut_half: int) -> Tuple[float, float]:
    best_c, best_p = 1e18, 0.0
    if py_try < 18.0:
        return best_c, best_p
    for phase in np.arange(0.0, py_try, 0.5):
        ys = np.arange(phase, ph, py_try)
        inner_ys = [y for y in ys if 5.0 <= y <= ph - 5.0]
        if len(inner_ys) < 3:
            continue
        vals = [
            float(row_prof[max(0, int(round(y)) - gut_half) : min(ph, int(round(y)) + gut_half + 1)].mean())
            for y in inner_ys
        ]
        c = float(np.max(vals) * 0.4 + np.mean(vals) * 0.6)
        if c < best_c:
            best_c, best_p = c, float(phase)
    return best_c, best_p


def _extract_8col_rows_from_region(
    rgb_orig: np.ndarray,
    work_gray: np.ndarray,
    work_sat: np.ndarray,
    rx0: int,
    ry0: int,
    rx1: int,
    ry1: int,
    inv_scale: float,
) -> List[List[np.ndarray]]:
    H0, W0 = rgb_orig.shape[:2]
    sub_g = work_gray[ry0:ry1, rx0:rx1]
    sub_s = work_sat[ry0:ry1, rx0:rx1]
    sh, sw = sub_g.shape
    if sh < 60 or sw < 160:
        return []

    # Trim outer solid bezel frame bars (continuous across 75%+ width/height)
    row_p25 = np.percentile(sub_g[:, int(sw * 0.10) : int(sw * 0.90)], 25, axis=1)
    top_bars = np.where(row_p25[: int(sh * 0.18)] > 50.0)[0]
    py0 = int(top_bars[-1]) + 1 if len(top_bars) > 0 else 0
    bot_bars = np.where(row_p25[int(sh * 0.80) :] > 50.0)[0]
    py1 = int(sh * 0.80) + int(bot_bars[0]) if len(bot_bars) > 0 else sh

    col_band_y0 = min(sh - 2, py0 + 6)
    col_band_y1 = max(col_band_y0 + 8, min(sh, py1 - 6))
    col_p25 = np.percentile(sub_g[col_band_y0:col_band_y1, :], 25, axis=0)
    l_bars = np.where(col_p25[: int(sw * 0.10)] > 45.0)[0]
    px0 = int(l_bars[-1]) + 1 if len(l_bars) > 0 else 0
    r_bars = np.where(col_p25[int(sw * 0.92) :] > 35.0)[0]
    px1 = int(sw * 0.92) + int(r_bars[0]) if len(r_bars) > 0 else sw

    sig = np.maximum(sub_g[py0:py1, px0:px1], sub_s[py0:py1, px0:px1])
    ph, pw = sig.shape
    if ph < 60 or pw < 160:
        return []

    col_hi = np.percentile(sig, 88, axis=0)
    in_c = col_hi > 24.0
    sx: List[Tuple[int, int]] = []
    flag = False
    st = 0
    for x in range(pw):
        if in_c[x] and not flag:
            st = x
            flag = True
        elif not in_c[x] and flag:
            if x - st >= pw * 0.065:
                sx.append((st, x))
            flag = False
    if flag and pw - st >= pw * 0.065:
        sx.append((st, pw))

    if len(sx) >= 8:
        sx = sx[:8]
    elif len(sx) >= 2 and (sx[-1][1] - sx[0][0]) > pw * 0.78:
        xl, xr = sx[0][0], sx[-1][1]
        pitch = (xr - xl) / 7.88
        cw_e = pitch * 0.88
        sx = [(int(round(xl + c * pitch)), int(round(xl + c * pitch + cw_e))) for c in range(8)]
    if len(sx) != 8:
        return []

    centers_x = [0.5 * (a + b) for a, b in sx]
    pitch_x = float(np.median(np.diff(centers_x)))
    if pitch_x < 18.0:
        return []
    cw = max(pitch_x * 0.84, min(pitch_x * 0.93, float(np.median([b - a for a, b in sx]))))
    sx = [(max(0, int(round(cx - cw * 0.5))), min(pw, int(round(cx + cw * 0.5)))) for cx in centers_x]

    row_prof = np.percentile(sig[:, sx[0][0] : sx[-1][1]], 88, axis=1)
    gut_half = max(1, int(round((pitch_x - cw) * 0.35)))
    sq_cost, best_phase = _fit_row_gutter_phase(row_prof, ph, pitch_x, gut_half)
    best_cost = sq_cost
    best_py = pitch_x
    # Only search non-square aspect ratios if native square gutter fit clearly failed (stretched capture)
    if sq_cost > 34.0:
        for ratio in np.linspace(0.84, 1.16, 33):
            py_try = pitch_x * float(ratio)
            c_try, p_try = _fit_row_gutter_phase(row_prof, ph, py_try, max(1, int(round(py_try * 0.035))))
            pen = c_try + abs(ratio - 1.0) * 18.0
            if pen < best_cost:
                best_cost, best_phase, best_py = pen, p_try, py_try

    ch = best_py * (cw / pitch_x)
    ox, oy = rx0 + px0, ry0 + py0
    clip_tol = max(4.0, ch * 0.11)
    rows_out: List[List[np.ndarray]] = []
    k = -1
    while True:
        cy = best_phase + (k + 0.5) * best_py
        ya, yb = cy - ch * 0.5, cy + ch * 0.5
        k += 1
        if yb <= 0:
            continue
        if ya >= ph:
            break
        if ya >= -clip_tol and yb <= ph + clip_tol:
            ya_c = max(0, int(round(ya)))
            yb_c = min(ph, int(round(yb)))
            if yb_c - ya_c >= ch * 0.82:
                y0_o = max(0, int(round((oy + ya_c) * inv_scale)))
                y1_o = min(H0, int(round((oy + yb_c) * inv_scale)))
                tiles = [
                    rgb_orig[
                        y0_o:y1_o,
                        max(0, int(round((ox + xa) * inv_scale))) : min(W0, int(round((ox + xb) * inv_scale))),
                    ]
                    for xa, xb in sx
                ]
                if all(t.size > 0 and t.shape[0] >= 12 and t.shape[1] >= 12 for t in tiles):
                    rows_out.append(tiles)
    return rows_out


def extract_collection_card_rows(img: Image.Image, tight_crop: bool = False) -> List[List[np.ndarray]]:
    """Extract all complete 8-column card rows from a ZZZ Research Station Tab-1 screenshot."""
    rgb_orig = np.array(img.convert("RGB"))
    H0, W0 = rgb_orig.shape[:2]
    if H0 < 120 or W0 < 240:
        return []
    scale = (1280.0 / W0) if W0 > 1360 else 1.0
    work = (
        cv2.resize(rgb_orig, (int(round(W0 * scale)), int(round(H0 * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else rgb_orig
    )
    H, W = work.shape[:2]
    gray = cv2.cvtColor(work, cv2.COLOR_RGB2GRAY).astype(np.float32)
    sat = (work.max(axis=2) - work.min(axis=2)).astype(np.float32)

    # Strip optional macOS/Windows bright window titlebar at top
    y_top_win = 0
    for y in range(min(int(H * 0.12), 140)):
        if float(gray[y].mean()) > 170.0 and float(sat[y].mean()) < 22.0:
            y_top_win = y + 1
        elif y > y_top_win + 6:
            break
    vh = H - y_top_win
    inv_scale = 1.0 / scale

    if tight_crop:
        return _extract_8col_rows_from_region(rgb_orig, gray, sat, 0, y_top_win, W, H, inv_scale)
    return _extract_8col_rows_from_region(
        rgb_orig, gray, sat,
        int(W * 0.045), int(y_top_win + vh * 0.195),
        int(W * 0.720), int(y_top_win + vh * 0.775),
        inv_scale,
    )


def _to48(rgb: np.ndarray) -> np.ndarray:
    return cv2.resize(rgb, (48, 48), interpolation=cv2.INTER_AREA).astype(np.float32)


def _slide_ncc_rgb(q48: np.ndarray, t48: np.ndarray) -> float:
    t38 = t48[5:43, 5:43]
    s = 0.0
    for k in range(3):
        res = cv2.matchTemplate(q48[:, :, k], t38[:, :, k], cv2.TM_CCOEFF_NORMED, mask=_TPL_MASK)
        s += float(res.max())
    return s / 3.0


def _slide_ncc_gray(q48: np.ndarray, t48: np.ndarray) -> float:
    qg = cv2.cvtColor(q48.astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)
    tg = cv2.cvtColor(t48.astype(np.uint8), cv2.COLOR_RGB2GRAY).astype(np.float32)[5:43, 5:43]
    res = cv2.matchTemplate(qg, tg, cv2.TM_CCOEFF_NORMED, mask=_TPL_MASK)
    return float(res.max())


@dataclass
class MatchVerdict:
    status: str          # "missing" | "owned" | "non_tab1" | "unknown"
    confidence: float
    source: str          # "catalog" | "owned_ref" | "missing_ref" | "none"
    label: str
    slot: Optional[str] = None
    catalog_id: Optional[int] = None
    est_price: int = 1_500_000


@dataclass
class WarehousePick:
    row: int
    col: int
    cx_norm: float
    cy_norm: float
    verdict: MatchVerdict
    crop_rgb: np.ndarray
    diamond_score: float


class RedCollectionDB:
    """Loads & queries the user's red (Z-rarity) Research Station collection state."""

    # Calibrated from live 2262x1272 WAREHOUSE_MODAL screenshot (2 rows x 7 cols)
    WH_X0 = 0.2700
    WH_DX = 0.0683
    WH_W = 0.0500
    WH_Y0 = 0.4150
    WH_DY = 0.1364
    WH_H = 0.0850

    def __init__(self, root_dir: Optional[str] = None) -> None:
        self.root_dir = root_dir or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        self.db_path = os.path.join(self.root_dir, "data", "red_collection.json")
        self.ref_dir = os.path.join(self.root_dir, "data", "collection_red_refs")
        self.icons_dir = os.path.join(self.root_dir, "data", "icons")
        self.catalog_path = os.path.join(self.root_dir, "data", "catalog.json")
        self.data: Dict[str, Any] = {}
        self._z45: List[Tuple[int, int, str, np.ndarray]] = []
        self._owned_refs: List[Tuple[str, np.ndarray]] = []
        self._missing_refs: List[Tuple[str, np.ndarray]] = []
        self._slot_info: Dict[str, Dict[str, Any]] = {}
        self._diamond_tpl: Optional[np.ndarray] = None
        self.reload()

    @staticmethod
    def _is_auction_slot(s: Dict[str, Any]) -> bool:
        return bool(s.get("in_auction", True))

    def _sync_counts(self) -> None:
        slots = self.data.get("slots") or []
        auc = [s for s in slots if self._is_auction_slot(s)]
        self.data["total_slots"] = len(slots)
        self.data["owned_count"] = sum(1 for s in slots if s.get("owned"))
        self.data["missing_count"] = sum(1 for s in slots if not s.get("owned"))
        self.data["auction_slots_count"] = len(auc)
        self.data["auction_owned_count"] = sum(1 for s in auc if s.get("owned"))
        self.data["auction_missing_count"] = sum(1 for s in auc if not s.get("owned"))
        self.data["excluded_non_auction_count"] = len(slots) - len(auc)

    def reload(self) -> None:
        self._z45.clear()
        self._owned_refs.clear()
        self._missing_refs.clear()
        self._slot_info.clear()
        self._diamond_tpl = None

        dp = os.path.join(self.ref_dir, "badge_tab1_diamond.png")
        if os.path.exists(dp):
            self._diamond_tpl = np.array(Image.open(dp).convert("L")).astype(np.float32)

        if not os.path.exists(self.db_path):
            self.data = {}
            return
        with open(self.db_path, "r", encoding="utf-8") as f:
            self.data = json.load(f)

        if os.path.exists(self.catalog_path):
            raw_cat = json.load(open(self.catalog_path, "r", encoding="utf-8"))
            items = raw_cat["items"] if isinstance(raw_cat, dict) else raw_cat
            for it in items:
                if it.get("rarity") != "Z":
                    continue
                ip = os.path.join(self.icons_dir, it["icon_file"])
                if not os.path.exists(ip):
                    continue
                arr = np.array(Image.open(ip).convert("RGB"))
                self._z45.append((int(it["id"]), int(it.get("price") or 1_500_000), str(it.get("category") or ""), _to48(arr)))

        vcat = self.data.get("verified_catalog_tab1") or {}
        vcat_by_slot: Dict[str, Tuple[int, Dict[str, Any]]] = {}
        for cid_s, info in vcat.items():
            sl_k = info.get("slot")
            if sl_k and str(cid_s).isdigit():
                vcat_by_slot[str(sl_k)] = (int(cid_s), info)

        for s in self.data.get("slots") or []:
            sl = str(s.get("slot") or "")
            self._slot_info[sl] = dict(s)
            if sl in vcat_by_slot:
                cid_i, vinfo = vcat_by_slot[sl]
                self._slot_info[sl].setdefault("name", vinfo.get("name") or "")
                self._slot_info[sl]["catalog_id"] = cid_i
            # Strictly match auction-droppable Tab-1 red items only (excludes non-auction exploration-only slots)
            if not self._is_auction_slot(s):
                continue
            fp = os.path.join(self.ref_dir, s["file"])
            if not os.path.exists(fp):
                continue
            arr = np.array(Image.open(fp).convert("RGB"))
            if s.get("owned"):
                self._owned_refs.append((sl, _to48(arr)))
            else:
                self._missing_refs.append((sl, _to48(arr)))

    def classify_red_card(self, crop_rgb: np.ndarray) -> MatchVerdict:
        """Classify a full-color red (Z-rarity) card as missing / owned / non_tab1 / unknown."""
        if not self.data or crop_rgb.size == 0:
            return MatchVerdict("unknown", 0.0, "none", "收藏库未加载")
        q48 = _to48(crop_rgb)
        verified = self.data.get("verified_catalog_tab1") or {}

        # 1. Match all 45 full-color Z catalog sprites (distinguishes same-shape color variants cleanly!)
        if self._z45:
            best_sc, cid, price, cat_name = max(
                ((_slide_ncc_rgb(q48, t48), i, pr, cn) for i, pr, cn, t48 in self._z45),
                key=lambda x: x[0],
            )
            if best_sc >= 0.60:
                info = verified.get(str(cid))
                if info is None:
                    return MatchVerdict(
                        status="non_tab1",
                        confidence=round(best_sc, 3),
                        source="catalog",
                        label=f"#{cid} {cat_name} (非珍品页)",
                        catalog_id=cid,
                        est_price=price,
                    )
                return MatchVerdict(
                    status="owned" if info.get("owned") else "missing",
                    confidence=round(best_sc, 3),
                    source="catalog",
                    label=f"#{cid} {info.get('name', cat_name)}".strip(),
                    slot=info.get("slot"),
                    catalog_id=cid,
                    est_price=price,
                )

        # 2. Match against full-color owned auction-droppable Tab-1 reference tiles (includes r03_c5 / r03_c6!)
        best_own_sc, best_own_slot = (0.0, "")
        if self._owned_refs:
            best_own_sc, best_own_slot = max(
                ((_slide_ncc_rgb(q48, o48), sl) for sl, o48 in self._owned_refs),
                key=lambda x: x[0],
            )
        if best_own_sc >= 0.62:
            meta = self._slot_info.get(best_own_slot) or {}
            nm = meta.get("name") or best_own_slot
            cid_m = meta.get("catalog_id")
            lbl = f"#{cid_m} {nm}" if cid_m else nm
            return MatchVerdict(
                "owned",
                round(best_own_sc, 3),
                "owned_ref",
                f"已收录 {lbl}",
                slot=best_own_slot,
                catalog_id=cid_m,
                est_price=meta.get("est_price"),
            )

        # 3. Match against grayscale missing auction-droppable Tab-1 tiles (only when clearly not matching any owned tile!)
        best_miss_sc, best_miss_slot = (0.0, "")
        if self._missing_refs:
            best_miss_sc, best_miss_slot = max(
                ((_slide_ncc_gray(q48, m48), sl) for sl, m48 in self._missing_refs),
                key=lambda x: x[0],
            )
        if best_miss_sc >= 0.58 and best_own_sc < 0.54:
            meta = self._slot_info.get(best_miss_slot) or {}
            nm = meta.get("name") or best_miss_slot
            cid_m = meta.get("catalog_id")
            lbl = f"#{cid_m} {nm}" if cid_m else f"未收录珍品 {nm}"
            return MatchVerdict(
                "missing",
                round(best_miss_sc, 3),
                "missing_ref",
                lbl,
                slot=best_miss_slot,
                catalog_id=cid_m,
                est_price=meta.get("est_price"),
            )

        return MatchVerdict("unknown", round(max(best_own_sc, best_miss_sc), 3), "none", f"待确认 (own={best_own_sc:.2f}, miss={best_miss_sc:.2f})")

    def _diamond_badge_score(self, arr: np.ndarray, row: int, col: int) -> float:
        if self._diamond_tpl is None:
            return 1.0
        H, W = arr.shape[:2]
        x0 = self.WH_X0 + col * self.WH_DX
        y0 = self.WH_Y0 + row * self.WH_DY
        y_a, y_b = max(0, int((y0 - 0.008) * H)), min(H, int((y0 + 0.022) * H))
        x_a, x_b = max(0, int((x0 - 0.006) * W)), min(W, int((x0 + 0.014) * W))
        if y_b - y_a < 8 or x_b - x_a < 8:
            return 0.0
        b = cv2.resize(cv2.cvtColor(arr[y_a:y_b, x_a:x_b], cv2.COLOR_RGB2GRAY), (24, 24), interpolation=cv2.INTER_AREA).astype(np.float32)
        return float(cv2.matchTemplate(b, self._diamond_tpl, cv2.TM_CCOEFF_NORMED)[0, 0])

    def scan_warehouse_modal(self, img: Image.Image) -> List[WarehousePick]:
        """Scan 2×7 WAREHOUSE_MODAL grid and return uncollected Tab-1 red items to select."""
        if not self.data:
            return []
        arr = np.array(img.convert("RGB"))
        H, W = arr.shape[:2]
        picks: List[WarehousePick] = []
        for row in range(2):
            y0 = self.WH_Y0 + row * self.WH_DY
            y1 = y0 + self.WH_H
            for col in range(7):
                x0 = self.WH_X0 + col * self.WH_DX
                x1 = x0 + self.WH_W
                crop = arr[int(y0 * H) : int(y1 * H), int(x0 * W) : int(x1 * W)]
                if crop.size == 0:
                    continue
                r, g, b = crop[:, :, 0].astype(np.float32), crop[:, :, 1].astype(np.float32), crop[:, :, 2].astype(np.float32)
                red_ratio = float(((r > 135) & (r - g > 55) & (r - b > 55)).mean())
                if red_ratio < 0.14:
                    continue
                d_sc = self._diamond_badge_score(arr, row, col)
                if d_sc < 0.78:
                    # Strictly Tab-1 💎 collectibles only (ignores Tab 2–5 gear/tactical red items)
                    continue
                verdict = self.classify_red_card(crop)
                if verdict.status == "missing":
                    picks.append(
                        WarehousePick(
                            row=row,
                            col=col,
                            cx_norm=round(x0 + self.WH_W * 0.5, 4),
                            cy_norm=round(y0 + self.WH_H * 0.5, 4),
                            verdict=verdict,
                            crop_rgb=crop.copy(),
                            diamond_score=round(d_sc, 3),
                        )
                    )
        return picks

    def mark_collected(
        self,
        slot: Optional[str] = None,
        catalog_id: Optional[int] = None,
        color_crop: Optional[np.ndarray] = None,
        label: str = "",
        est_price: Optional[int] = None,
        room: Optional[str] = None,
    ) -> None:
        """Persist a newly sent-to-warehouse red collectible as owned so we never duplicate it."""
        if not self.data:
            return
        now_ts = round(time.time(), 1)
        changed = False
        if catalog_id is not None and str(catalog_id) in (self.data.get("verified_catalog_tab1") or {}):
            self.data["verified_catalog_tab1"][str(catalog_id)]["owned"] = True
            slot = slot or self.data["verified_catalog_tab1"][str(catalog_id)].get("slot")
            changed = True
        if slot:
            for s in self.data.get("slots") or []:
                if s["slot"] == slot:
                    s["owned"] = True
                    s["auto_collected_ts"] = now_ts
                    if label:
                        s["auto_collected_label"] = label
                    if color_crop is not None:
                        new_f = f"{slot}_owned.png"
                        Image.fromarray(color_crop).save(os.path.join(self.ref_dir, new_f))
                        s["file"] = new_f
                    changed = True
        if changed:
            self._sync_counts()
            self.data.setdefault("auto_collected_history", []).append({
                "ts": now_ts,
                "slot": slot,
                "catalog_id": catalog_id,
                "label": label,
                "est_price": int(est_price) if est_price is not None else None,
                "room": room,
            })
            self._persist()
            self.reload()

    def set_slot_owned(self, slot: str, owned: bool) -> Dict[str, Any]:
        """Manual override from Web Console so user can mark/unmark any of the 87 Tab-1 red slots."""
        if not self.data:
            return {"ok": False, "error": "红品图谱数据未加载"}
        found = False
        for s in self.data.get("slots") or []:
            if s.get("slot") == slot:
                s["owned"] = bool(owned)
                if not owned:
                    s.pop("auto_collected_ts", None)
                    s.pop("auto_collected_label", None)
                found = True
                break
        if not found:
            return {"ok": False, "error": f"未找到槽位 {slot}"}
        for _cid, info in (self.data.get("verified_catalog_tab1") or {}).items():
            if info.get("slot") == slot:
                info["owned"] = bool(owned)
        self._sync_counts()
        self._persist()
        self.reload()
        return {"ok": True, "slot": slot, "owned": bool(owned), "summary": self.summary()}

    def import_from_screenshots(
        self,
        images: List[Image.Image],
        save_new_crops: bool = True,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """
        Scan 1..N screenshots of the in-game 「研究站 · 💎 收藏品（第 1 页）」 gallery,
        align each complete 8-column row against canonical rows r00..r10 using color-invariant
        Sobel edge-gradient NCC, detect owned (vivid red backdrop) vs missing (grayscale) for
        every visible slot, and update `data/red_collection.json` + reference thumbnails.
        """
        if not self.data or not (self.data.get("slots") or []):
            return {"ok": False, "error": "红品图谱基准库未加载，无法对齐截图"}
        if not images:
            return {"ok": False, "error": "请至少选择 1 张图鉴截图"}

        # Build canonical edge-gradient row templates (r00..r10)
        ref_rows: Dict[int, Dict[int, np.ndarray]] = {}
        slot_meta: Dict[str, Dict[str, Any]] = {}
        for s in self.data.get("slots") or []:
            sl = str(s.get("slot") or "")
            fp = os.path.join(self.ref_dir, str(s.get("file") or ""))
            if not sl or not os.path.isfile(fp):
                continue
            try:
                arr = np.array(Image.open(fp).convert("RGB"))
                ref_rows.setdefault(int(s["row"]), {})[int(s["col"])] = _tile_edge_feat(arr)
                slot_meta[sl] = s
            except Exception:
                continue
        if len(ref_rows) < 11:
            return {"ok": False, "error": f"基准参考图不完整（仅 {len(ref_rows)}/11 行）"}

        # Row-level best match across all uploaded screenshots (deduplicates overlapping scrolls!)
        best_by_row: Dict[int, Tuple[float, int, List[bool], List[np.ndarray]]] = {}
        per_image_rows: List[Dict[str, Any]] = []
        for img_idx, im in enumerate(images):
            hit_rows: List[int] = []
            extracted_cnt = 0
            # Try standard full-window layout first; if 0 canonical rows match, retry as tight cropped card panel!
            for is_tight in (False, True):
                try:
                    card_rows = extract_collection_card_rows(im, tight_crop=is_tight)
                except Exception:
                    card_rows = []
                extracted_cnt = max(extracted_cnt, len(card_rows))
                mode_hits: List[int] = []
                for tiles in card_rows:
                    feats = [_tile_edge_feat(t) for t in tiles]
                    scored = sorted(
                        (
                            (
                                float(np.mean([_edge_ncc(feats[c], ref_rows[rr][c]) for c in ref_rows[rr]])),
                                rr,
                            )
                            for rr in ref_rows
                        ),
                        reverse=True,
                    )
                    top_sc, top_r = scored[0]
                    sec_sc = scored[1][0] if len(scored) > 1 else 0.0
                    if top_sc >= 0.34 and (top_sc - sec_sc) >= 0.075:
                        owned_flags = [_is_red_owned_tile(t) for t in tiles]
                        mode_hits.append(top_r)
                        prev = best_by_row.get(top_r)
                        if prev is None or top_sc > prev[0]:
                            best_by_row[top_r] = (round(top_sc, 3), img_idx, owned_flags, tiles)
                if mode_hits:
                    hit_rows = mode_hits
                    break
            per_image_rows.append({
                "index": img_idx,
                "extracted_rows": extracted_cnt,
                "matched_rows": sorted(set(hit_rows)),
            })

        if not best_by_row:
            return {
                "ok": False,
                "error": "未能从截图中识别出「💎 收藏品（第 1 页）」红品行，请确认截取的是第 1 页图鉴且包含完整 8 列。",
                "per_image": per_image_rows,
            }

        vcat = self.data.get("verified_catalog_tab1") or {}
        name_by_slot: Dict[str, str] = {}
        for cid_s, info in vcat.items():
            sl = info.get("slot")
            if sl:
                nm = info.get("name") or f"#{cid_s}"
                name_by_slot[sl] = f"#{cid_s} {nm}" if not str(nm).startswith("#") else str(nm)

        newly_owned: List[Dict[str, Any]] = []
        newly_missing: List[Dict[str, Any]] = []
        detected_owned = 0
        detected_missing = 0
        unchanged = 0
        now_ts = round(time.time(), 1)

        for rr in sorted(best_by_row.keys()):
            sc_val, _img_i, owned_flags, tiles = best_by_row[rr]
            cols_valid = sorted(ref_rows[rr].keys())
            for c in cols_valid:
                sl = f"r{rr:02d}_c{c}"
                s = slot_meta.get(sl)
                if s is None:
                    continue
                new_own = bool(owned_flags[c])
                old_own = bool(s.get("owned"))
                if new_own:
                    detected_owned += 1
                else:
                    detected_missing += 1
                if new_own != old_own:
                    entry = {"slot": sl, "name": name_by_slot.get(sl) or sl, "confidence": sc_val}
                    if new_own:
                        newly_owned.append(entry)
                    else:
                        newly_missing.append(entry)
                    if not dry_run:
                        s["owned"] = new_own
                        if not new_own:
                            s.pop("auto_collected_ts", None)
                            s.pop("auto_collected_label", None)
                        elif save_new_crops and tiles[c].size > 0:
                            # Upgrade reference thumbnail to full-color crop when newly unlocked!
                            new_f = f"{sl}_owned.png"
                            try:
                                crop_pil = Image.fromarray(tiles[c]).resize((96, 96), Image.LANCZOS)
                                crop_pil.save(os.path.join(self.ref_dir, new_f))
                                s["file"] = new_f
                            except Exception:
                                pass
                else:
                    unchanged += 1

        if not dry_run:
            # Sync verified_catalog_tab1 owned flags with slots
            slot_owned_map = {str(x.get("slot")): bool(x.get("owned")) for x in (self.data.get("slots") or [])}
            for _cid, info in vcat.items():
                sl = info.get("slot")
                if sl in slot_owned_map:
                    info["owned"] = slot_owned_map[sl]
            self._sync_counts()
            self.data["last_import_ts"] = now_ts
            self._persist()
            self.reload()

        matched_rows = sorted(best_by_row.keys())
        unseen_rows = [r for r in sorted(ref_rows.keys()) if r not in best_by_row]
        detected_total = detected_owned + detected_missing
        summ_after = self.summary()
        msg = (
            f"已识别 {len(images)} 张截图 · {len(matched_rows)}/11 行（{detected_total} 格）；"
            f"拍卖可出红品：{summ_after['owned']}/{summ_after['total']}（还差 {summ_after['missing']} 件）"
        )
        if newly_owned or newly_missing:
            msg += f"；新增已收录 {len(newly_owned)} 件，改回未收录 {len(newly_missing)} 件"
        else:
            msg += "；与当前图谱完全一致"
        if unseen_rows:
            msg += f"（第 {','.join(str(r + 1) for r in unseen_rows)} 行未在截图中出现，保持原状态）"

        return {
            "ok": True,
            "message": msg,
            "images_count": len(images),
            "matched_rows": [r + 1 for r in matched_rows],
            "unseen_rows": [r + 1 for r in unseen_rows],
            "detected_slots": detected_total,
            "detected_owned": detected_owned,
            "detected_missing": detected_missing,
            "newly_owned": newly_owned,
            "newly_missing": newly_missing,
            "unchanged": unchanged,
            "per_image": per_image_rows,
            "summary": self.summary(),
        }

    def _persist(self) -> None:
        tmp = self.db_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.db_path)

    def summary(self) -> Dict[str, Any]:
        hist = self.data.get("auto_collected_history") or []
        slots = self.data.get("slots") or []
        auc = [s for s in slots if self._is_auction_slot(s)]
        auc_owned = sum(1 for s in auc if s.get("owned"))
        return {
            "total": len(auc),
            "owned": auc_owned,
            "missing": len(auc) - auc_owned,
            "all_tab1_total": len(slots),
            "all_tab1_owned": sum(1 for s in slots if s.get("owned")),
            "excluded_non_auction": len(slots) - len(auc),
            "verified_catalog": len(self.data.get("verified_catalog_tab1") or {}),
            "extra_auction": len(self.data.get("extra_auction_tab1") or {}),
            "auto_collected": len(hist),
            "latest_kept": hist[-1] if hist else None,
        }

    def export_for_ui(self, catalog_by_id: Optional[Dict[int, Any]] = None) -> Dict[str, Any]:
        """Auction-droppable Tab-1 red collectible payload for lazy-loaded Web Console gallery + 341 catalog badges."""
        vcat = self.data.get("verified_catalog_tab1") or {}
        extra_auc = self.data.get("extra_auction_tab1") or {}
        by_slot: Dict[str, Dict[str, Any]] = {}
        catalog_status: Dict[str, Dict[str, Any]] = {}
        for cid_s, info in vcat.items():
            sl = info.get("slot")
            cid_i = int(cid_s) if str(cid_s).isdigit() else None
            cat_item = (catalog_by_id or {}).get(cid_i) if cid_i is not None else None
            price_v = int(cat_item.price) if cat_item is not None else None
            shape_v = str(cat_item.shape) if cat_item is not None else None
            icon_v = str(cat_item.icon_file) if cat_item is not None else None
            rec = {
                "catalog_id": cid_i,
                "name": info.get("name") or "",
                "slot": sl,
                "owned": bool(info.get("owned")),
                "price": price_v,
                "shape": shape_v,
                "icon_file": icon_v,
            }
            catalog_status[str(cid_s)] = rec
            if sl:
                by_slot[sl] = rec

        all_slots = self.data.get("slots") or []
        slots_out: List[Dict[str, Any]] = []
        for s in all_slots:
            if not self._is_auction_slot(s):
                continue
            sl = str(s.get("slot") or "")
            linked = by_slot.get(sl)
            ex = extra_auc.get(sl) or {}
            slots_out.append({
                "slot": sl,
                "row": int(s.get("row", 0)),
                "col": int(s.get("col", 0)),
                "owned": bool(s.get("owned")),
                "in_auction": True,
                "file": str(s.get("file") or ""),
                "catalog_id": linked["catalog_id"] if linked else None,
                "name": (linked["name"] if linked else "") or s.get("name") or ex.get("name") or s.get("auto_collected_label") or "",
                "price": (linked["price"] if linked else None) or s.get("est_price") or ex.get("est_price"),
                "shape": (linked["shape"] if linked else None) or s.get("shape") or ex.get("shape"),
                "verified_source": s.get("verified_source") or ex.get("verified_source") or ("catalog" if linked else ""),
                "auto_collected_ts": s.get("auto_collected_ts"),
            })
        hist = list(reversed(self.data.get("auto_collected_history") or []))
        return {
            "tab": "拍卖可出收藏品 (第1页)",
            "auction_only": True,
            "total": len(slots_out),
            "owned": sum(1 for x in slots_out if x["owned"]),
            "missing": sum(1 for x in slots_out if not x["owned"]),
            "all_tab1_total": len(all_slots),
            "all_tab1_owned": sum(1 for x in all_slots if x.get("owned")),
            "excluded_non_auction": len(all_slots) - len(slots_out),
            "verified_catalog": len(vcat),
            "extra_auction": len(extra_auc),
            "auto_collected_count": len(hist),
            "auto_collected_history": hist[:40],
            "slots": slots_out,
            "catalog_status": catalog_status,
        }
