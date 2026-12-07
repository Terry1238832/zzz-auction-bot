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
        self._diamond_tpl: Optional[np.ndarray] = None
        self.reload()

    def reload(self) -> None:
        self._z45.clear()
        self._owned_refs.clear()
        self._missing_refs.clear()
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

        for s in self.data.get("slots") or []:
            fp = os.path.join(self.ref_dir, s["file"])
            if not os.path.exists(fp):
                continue
            arr = np.array(Image.open(fp).convert("RGB"))
            if s.get("owned"):
                self._owned_refs.append((s["slot"], _to48(arr)))
            else:
                self._missing_refs.append((s["slot"], _to48(arr)))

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

        # 2. Match against 35 full-color owned Tab-1 collection reference tiles
        best_own_sc, best_own_slot = (0.0, "")
        if self._owned_refs:
            best_own_sc, best_own_slot = max(
                ((_slide_ncc_rgb(q48, o48), sl) for sl, o48 in self._owned_refs),
                key=lambda x: x[0],
            )
        if best_own_sc >= 0.64:
            return MatchVerdict("owned", round(best_own_sc, 3), "owned_ref", f"已收录 {best_own_slot}", slot=best_own_slot)

        # 3. Match against 52 grayscale missing Tab-1 tiles (only when clearly not matching any owned tile!)
        best_miss_sc, best_miss_slot = (0.0, "")
        if self._missing_refs:
            best_miss_sc, best_miss_slot = max(
                ((_slide_ncc_gray(q48, m48), sl) for sl, m48 in self._missing_refs),
                key=lambda x: x[0],
            )
        if best_miss_sc >= 0.60 and best_own_sc < 0.54:
            return MatchVerdict("missing", round(best_miss_sc, 3), "missing_ref", f"未收录珍品 {best_miss_slot}", slot=best_miss_slot)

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
            slots = self.data.get("slots") or []
            self.data["owned_count"] = sum(1 for s in slots if s.get("owned"))
            self.data["missing_count"] = sum(1 for s in slots if not s.get("owned"))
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
        slots = self.data.get("slots") or []
        self.data["owned_count"] = sum(1 for s in slots if s.get("owned"))
        self.data["missing_count"] = sum(1 for s in slots if not s.get("owned"))
        self._persist()
        self.reload()
        return {"ok": True, "slot": slot, "owned": bool(owned), "summary": self.summary()}

    def _persist(self) -> None:
        tmp = self.db_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.db_path)

    def summary(self) -> Dict[str, Any]:
        hist = self.data.get("auto_collected_history") or []
        return {
            "total": int(self.data.get("total_slots") or 0),
            "owned": int(self.data.get("owned_count") or 0),
            "missing": int(self.data.get("missing_count") or 0),
            "verified_catalog": len(self.data.get("verified_catalog_tab1") or {}),
            "auto_collected": len(hist),
            "latest_kept": hist[-1] if hist else None,
        }

    def export_for_ui(self, catalog_by_id: Optional[Dict[int, Any]] = None) -> Dict[str, Any]:
        """Full 87-slot Tab-1 red collectible payload for lazy-loaded Web Console gallery + 341 catalog badges."""
        vcat = self.data.get("verified_catalog_tab1") or {}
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

        slots_out: List[Dict[str, Any]] = []
        for s in self.data.get("slots") or []:
            sl = str(s.get("slot") or "")
            linked = by_slot.get(sl)
            slots_out.append({
                "slot": sl,
                "row": int(s.get("row", 0)),
                "col": int(s.get("col", 0)),
                "owned": bool(s.get("owned")),
                "file": str(s.get("file") or ""),
                "catalog_id": linked["catalog_id"] if linked else None,
                "name": linked["name"] if linked else (s.get("auto_collected_label") or ""),
                "price": linked["price"] if linked else None,
                "shape": linked["shape"] if linked else None,
                "auto_collected_ts": s.get("auto_collected_ts"),
            })
        hist = list(reversed(self.data.get("auto_collected_history") or []))
        return {
            "tab": self.data.get("tab") or "收藏品(Tab1)",
            "total": int(self.data.get("total_slots") or len(slots_out)),
            "owned": sum(1 for x in slots_out if x["owned"]),
            "missing": sum(1 for x in slots_out if not x["owned"]),
            "auto_collected_count": len(hist),
            "auto_collected_history": hist[:40],
            "slots": slots_out,
            "catalog_status": catalog_status,
        }
