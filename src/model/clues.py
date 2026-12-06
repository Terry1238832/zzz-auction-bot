"""
Structured Clue Schema & Chinese/English NLP Regex Parser for ZZZ Auction Tycoon.
Handles OCR outputs and manual quick-entry shorthand cleanly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

from .catalog import CATEGORIES, CATEGORY_ALIASES, RARITIES


class ClueType(str, Enum):
    AVG_VALUE_PER_TILE = "avg_value_per_tile"       # God-Tier 6* clue!
    TOTAL_TILES = "total_tiles"                     # Total occupied tiles on board
    TOTAL_ITEMS = "total_items"                     # Total number of items in box
    RARITY_COUNT = "rarity_count"                   # e.g. Z级藏品数量 = 2 (Kafka R1!)
    RARITY_TILES = "rarity_tiles"                   # e.g. 所有S级藏品的总占格数为27格!
    RARITY_TOTAL_VALUE = "rarity_total_value"       # Total value of all S/Z/etc. items
    RARITY_AVG_VALUE = "rarity_avg_value"           # Average value of rarity R items
    CATEGORY_COUNT = "category_count"               # Count of items in category C
    CATEGORY_TOTAL_VALUE = "category_total_value"   # Total value of category C
    CATEGORY_AVG_VALUE = "category_avg_value"       # Average value of category C
    CATEGORY_TILES = "category_tiles"               # Total tiles occupied by category C
    SHAPE_COUNT = "shape_count"                     # Count of items of shape WxH
    TILE_SIZE_COUNT = "tile_size_count"             # Count of items occupying exactly K tiles
    TILE_SIZE_AVG_VALUE = "tile_size_avg_value"     # Avg value of items occupying K tiles
    MAX_ITEM_VALUE = "max_item_value"               # Most expensive item value
    MIN_ITEM_VALUE = "min_item_value"               # Least expensive item value
    MAX_RARITY = "max_rarity"                       # e.g. 本场藏品的最高品质为A级 -> 0 Z & 0 S!
    TOTAL_VALUE_BOUND = "total_value_bound"         # Direct [min, max] bound (e.g. UI valuation bar)
    UNKNOWN = "unknown"


@dataclass
class Clue:
    clue_type: ClueType
    value: Optional[float] = None
    value_max: Optional[float] = None
    rarity: Optional[str] = None
    category: Optional[str] = None
    shape: Optional[str] = None
    tile_size: Optional[int] = None
    tolerance: float = 0.03        # Relative tolerance for rounded averages/totals
    raw_text: str = ""
    source: str = "manual"         # personal / public / rare / skill / ui / manual
    meta: Dict[str, object] = field(default_factory=dict)


def _parse_number(s: str) -> Optional[float]:
    """Parse Chinese/English numbers including commas and 万/w/k/m suffixes."""
    s = s.strip().replace(",", "").replace("，", "").replace(" ", "")
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([万wWkKmM])?$", s)
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit in ("万", "w"):
        num *= 10_000
    elif unit == "k":
        num *= 1_000
    elif unit == "m":
        num *= 1_000_000
    return num


def _extract_numbers(text: str) -> List[float]:
    cleaned = re.sub(r"([0-9])\s*[,，]\s*([0-9])", r"\1,\2", text)
    matches = re.findall(r"[0-9][0-9,\.]*\s*[万wWkKmM]?", cleaned)
    out = []
    for m in matches:
        v = _parse_number(m)
        if v is not None:
            out.append(v)
    return out


def _detect_category(text: str) -> Optional[str]:
    low = text.lower()
    for alias, canon in sorted(CATEGORY_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias.lower() in low:
            return canon
    return None


def _detect_rarity(text: str) -> Optional[str]:
    # Look for explicit Z/S/A/B/C rank markers
    m = re.search(r"(?<![A-Za-z])([ZSABC])\s*(?:级|品|品质|阶|-?rank|rank)?(?![A-Za-z])", text, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    return None


def parse_clue_text(text: str, source: str = "ocr") -> Optional[Clue]:
    """
    Parse a Chinese or English clue sentence (or shorthand like '单格均价 38500', 'Z=2', '音像均价 150w')
    into a structured Clue object.
    """
    clean = text.strip()
    if not clean:
        return None
    low = clean.lower()

    # 1. God-Tier Clue: Average value per occupied tile of all items
    if (
        ("单格" in clean and ("平均" in clean or "均价" in clean or "价值" in clean))
        or ("每格" in clean and ("平均" in clean or "价值" in clean))
        or ("average value per" in low and "tile" in low)
        or ("avg" in low and "tile" in low)
    ):
        nums = _extract_numbers(clean)
        if nums:
            return Clue(
                clue_type=ClueType.AVG_VALUE_PER_TILE,
                value=nums[-1],
                tolerance=0.015,
                raw_text=clean,
                source=source,
            )

    # 2. Valuation range hint: e.g. "估值 280w-620w" or "2,800,000 ~ 6,200,000"
    m_range = re.search(
        r"([0-9][0-9,\.]*\s*[万wWkKmM]?)\s*[-~～至到]\s*([0-9][0-9,\.]*\s*[万wWkKmM]?)",
        clean,
    )
    if m_range and ("估值" in clean or "区间" in clean or "range" in low or source == "ui"):
        lo = _parse_number(m_range.group(1))
        hi = _parse_number(m_range.group(2))
        if lo is not None and hi is not None and hi >= lo:
            return Clue(
                clue_type=ClueType.TOTAL_VALUE_BOUND,
                value=lo,
                value_max=hi,
                raw_text=clean,
                source=source,
            )

    # 3. Shape count: e.g. "3x4 数量 2" or "2x3有1个"
    m_shape = re.search(r"([1-4])\s*[xX×\*]\s*([1-4])", clean)
    if m_shape:
        w, h = int(m_shape.group(1)), int(m_shape.group(2))
        shape = f"{w}x{h}"
        rest = clean[m_shape.end():]
        nums = _extract_numbers(rest) or _extract_numbers(clean[:m_shape.start()])
        if nums:
            return Clue(
                clue_type=ClueType.SHAPE_COUNT,
                shape=shape,
                value=float(int(nums[-1])),
                raw_text=clean,
                source=source,
            )

    cat = _detect_category(clean)
    rar = _detect_rarity(clean)

    # 3b. Max rarity in box: e.g. "本场藏品的最高品质为A级。" (exclude template question with '?' or '？')
    if rar is not None and "最高品质" in clean and "?" not in clean and "？" not in clean:
        return Clue(
            clue_type=ClueType.MAX_RARITY,
            value=1.0,
            rarity=rar,
            raw_text=clean,
            source=source,
        )

    # Guard against clipped OCR trailing comma like "平均单件价值为3，"
    truncated_comma = clean.rstrip("。.").endswith((",", "，"))

    # 4. Category clues
    if cat is not None:
        nums = _extract_numbers(clean)
        if nums:
            val = nums[-1]
            if any(k in clean for k in ("平均", "均价")) or "average" in low or "avg" in low:
                if not truncated_comma and val >= 100:
                    return Clue(ClueType.CATEGORY_AVG_VALUE, value=val, category=cat, tolerance=0.03, raw_text=clean, source=source)
                return None
            if any(k in clean for k in ("总价", "总价值", "价值之和", "合计")) or "total value" in low:
                if not truncated_comma and val >= 100:
                    return Clue(ClueType.CATEGORY_TOTAL_VALUE, value=val, category=cat, tolerance=0.02, raw_text=clean, source=source)
                return None
            if any(k in clean for k in ("占格", "格子", "格数")) or "tile" in low:
                return Clue(ClueType.CATEGORY_TILES, value=float(int(val)), category=cat, raw_text=clean, source=source)
            if any(k in clean for k in ("数量", "件", "个", "=")) or "count" in low or val <= 40:
                return Clue(ClueType.CATEGORY_COUNT, value=float(int(val)), category=cat, raw_text=clean, source=source)

    # 5. Rarity clues (e.g. "Z级藏品数量为2", "所有S级藏品的总占格数为27格", "S级总价值 240w")
    if rar is not None:
        nums = _extract_numbers(clean)
        if nums:
            val = nums[-1]
            if any(k in clean for k in ("平均", "均价")) or "average" in low or "avg" in low:
                if not truncated_comma and val >= 100:
                    return Clue(ClueType.RARITY_AVG_VALUE, value=val, rarity=rar, tolerance=0.03, raw_text=clean, source=source)
                return None
            if any(k in clean for k in ("总价", "总价值", "合计")) or "total value" in low:
                if not truncated_comma and val >= 100:
                    return Clue(ClueType.RARITY_TOTAL_VALUE, value=val, rarity=rar, tolerance=0.02, raw_text=clean, source=source)
                return None
            if any(k in clean for k in ("占格", "格子", "格数")) or "tile" in low:
                return Clue(ClueType.RARITY_TILES, value=float(int(val)), rarity=rar, raw_text=clean, source=source)
            if val <= 40:
                return Clue(ClueType.RARITY_COUNT, value=float(int(val)), rarity=rar, raw_text=clean, source=source)

    # 6. Exact tile-size clues: e.g. "占据4格的藏品数量为3" / "占6格平均价值"
    m_ts = re.search(r"(?:占(?:据)?|恰好)\s*([0-9]+)\s*格", clean)
    if m_ts:
        ts = int(m_ts.group(1))
        rest_nums = _extract_numbers(clean[m_ts.end():])
        if rest_nums:
            if any(k in clean for k in ("平均", "均价")):
                return Clue(ClueType.TILE_SIZE_AVG_VALUE, value=rest_nums[-1], tile_size=ts, tolerance=0.03, raw_text=clean, source=source)
            return Clue(ClueType.TILE_SIZE_COUNT, value=float(int(rest_nums[-1])), tile_size=ts, raw_text=clean, source=source)

    # 7. Total occupied tiles / Total items / Max / Min item value
    nums = _extract_numbers(clean)
    if nums:
        val = nums[-1]
        if any(k in clean for k in ("总占格", "共占", "总格数", "占据格")) or "total tiles" in low:
            return Clue(ClueType.TOTAL_TILES, value=float(int(val)), raw_text=clean, source=source)
        if any(k in clean for k in ("总数量", "藏品总数", "共有", "总件数")) or "total items" in low:
            return Clue(ClueType.TOTAL_ITEMS, value=float(int(val)), raw_text=clean, source=source)
        if any(k in clean for k in ("最高价值", "最贵", "最大价值")) or "highest" in low or "max" in low:
            return Clue(ClueType.MAX_ITEM_VALUE, value=val, raw_text=clean, source=source)
        if any(k in clean for k in ("最低价值", "最便宜", "最小价值")) or "lowest" in low or "min" in low:
            return Clue(ClueType.MIN_ITEM_VALUE, value=val, raw_text=clean, source=source)

    return None
