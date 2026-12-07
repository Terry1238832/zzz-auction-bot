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
    """Parse Chinese/English numbers including commas, OCR comma->dot glitches (3,840.000), and 万/w/k/m suffixes."""
    raw = s.strip().replace("，", ",").replace(" ", "")
    m_unit = re.match(r"^([0-9,\.]+)\s*([万wWkKmM])?$", raw)
    if not m_unit:
        return None
    num_part = m_unit.group(1)
    unit = (m_unit.group(2) or "").lower()
    if not unit and re.match(r"^\d{1,3}(?:[,.]\d{3})+$", num_part):
        # ZZZ displays integer coin values with 3-digit comma groups; CloudGame compression
        # often blurs ',' into '.' (e.g. '3,840.000' -> 3,840,000, '48.500' -> 48,500)!
        num_part = num_part.replace(",", "").replace(".", "")
    else:
        num_part = num_part.replace(",", "")
    if not re.match(r"^[0-9]+(?:\.[0-9]+)?$", num_part):
        return None
    num = float(num_part)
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
        v = _parse_number(m.rstrip("."))
        if v is not None:
            out.append(v)
    return out


def _detect_category(text: str) -> Optional[str]:
    low = text.lower()
    for alias, canon in sorted(CATEGORY_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias.lower() in low:
            return canon
    return None


def normalize_clue_ocr_text(text: str) -> str:
    """
    Clean common CloudGame/RapidOCR artifacts on ZZZ clue cards:
      - Trailing card-edge ornament noise ('  血', '  —', '  一', '  二', '  -')
      - Stylized font typos ('乙级' -> 'Z级', '减品'/'善品'/'藏晶' -> '藏品', '轮廊'/'轮那' -> '轮廓')
    """
    s = (text or "").strip()
    if not s:
        return ""
    # Strip trailing isolated UI border glyphs after punctuation or spaces
    s = re.sub(r"(?:(?<=[。？?！!])|\s+)[一二三—\-–_血|｜]+$", "", s).strip()
    s = re.sub(r"([？?])\s*[？?]+", "？", s)
    # RapidOCR reads ZZZ's stylized 'Z' as Chinese '乙' (e.g. '所有乙级藏品的总数量为2件')!
    s = re.sub(r"乙\s*(?:级|极|品)", "Z级", s)
    s = re.sub(r"(最高品质为)\s*乙", r"\1Z", s)
    for bad, good in (
        ("减品", "藏品"),
        ("善品", "藏品"),
        ("藏晶", "藏品"),
        ("轮廊", "轮廓"),
        ("轮那", "轮廓"),
        ("殊宝", "珠宝"),
        ("量高品展", "最高品质"),
        ("能利", "轮廓"),
        ("服饰目用", "服饰日用"),
        ("音衡文件", "音像文件"),
        ("音象文件", "音像文件"),
    ):
        if bad in s:
            s = s.replace(bad, good)
    return s


def _detect_rarity(text: str) -> Optional[str]:
    norm = normalize_clue_ocr_text(text)
    # Look for explicit Z/S/A/B/C rank markers (also tolerate RapidOCR '极' typo for '级')
    m = re.search(r"(?<![A-Za-z])([ZSABC])\s*(?:级|极|品|品质|阶|-?rank|rank)?(?![A-Za-z])", norm, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    return None


def is_avg_value_per_tile_text(text: str) -> bool:
    """
    Detect the God-Tier whole-board average-value-per-tile clue in all live ZZZ 3.4 phrasings
    and common RapidOCR typos (e.g. '所有藏品占每格的均价为?', '所有藏品占每隔的均价为52,400',
    '所有藏品每格平均价值为?', '单格均价 52400', 'Average value per tile').
    """
    clean = text.strip()
    if not clean:
        return False
    low = clean.lower()
    if ("average value per" in low and "tile" in low) or ("avg" in low and "tile" in low):
        return True
    has_per_tile = any(k in clean for k in ("单格", "每格", "每隔", "每各"))
    has_avg_price = any(k in clean for k in ("均价", "平均", "价值"))
    if has_per_tile and has_avg_price:
        return True
    # Also handle OCR dropping '每' in '所有藏品占格的均价为?' (distinct from '占据4格的藏品均价')
    if ("占格" in clean and "均价" in clean) and not re.search(r"[0-9]+\s*格", clean):
        return True
    return False


def classify_clue_question(text: str) -> tuple[Optional[ClueType], Optional[str], Optional[str]]:
    """
    Classify an unrevealed clue card / question template (containing '?'/'？' instead of numbers)
    into (clue_type_hint, category_hint, rarity_hint) for ClueStrategyEngine VoI ranking.
    """
    clean = normalize_clue_ocr_text(text)
    if not clean:
        return None, None, None
    low = clean.lower()
    cat = _detect_category(clean)
    rar = _detect_rarity(clean)

    if is_avg_value_per_tile_text(clean) and cat is None and rar is None:
        return ClueType.AVG_VALUE_PER_TILE, None, None
    if any(k in clean for k in ("显示", "揭示", "轮廓", "完整信息")):
        return None, cat, rar
    if "最高品质" in clean and "占格" not in clean and "随机" not in clean:
        return ClueType.MAX_RARITY, None, rar
    if "随机" in clean and "占格" in clean:
        return ClueType.UNKNOWN, cat, rar
    if cat is not None:
        if any(k in clean for k in ("平均", "均价")) or "average" in low or "avg" in low:
            return ClueType.CATEGORY_AVG_VALUE, cat, None
        if any(k in clean for k in ("总价", "总价值", "价值之和", "合计")) or "total value" in low:
            return ClueType.CATEGORY_TOTAL_VALUE, cat, None
        if any(k in clean for k in ("占格", "格子", "格数")) or "tile" in low:
            return ClueType.CATEGORY_TILES, cat, None
        if any(k in clean for k in ("数量", "件", "个")) or "count" in low:
            return ClueType.CATEGORY_COUNT, cat, None
    if rar is not None:
        if any(k in clean for k in ("平均", "均价")) or "average" in low or "avg" in low:
            return ClueType.RARITY_AVG_VALUE, None, rar
        if any(k in clean for k in ("总价", "总价值", "合计")) or "total value" in low:
            return ClueType.RARITY_TOTAL_VALUE, None, rar
        if any(k in clean for k in ("占格", "格子", "格数")) or "tile" in low:
            return ClueType.RARITY_TILES, None, rar
        if any(k in clean for k in ("数量", "件", "个")) or "count" in low:
            return ClueType.RARITY_COUNT, None, rar
    if any(k in clean for k in ("总占格", "共占", "总格数")):
        return ClueType.TOTAL_TILES, None, None
    if any(k in clean for k in ("总数量", "藏品总数", "总件数")):
        return ClueType.TOTAL_ITEMS, None, None
    if any(k in clean for k in ("最高价值", "最贵", "最大价值")):
        return ClueType.MAX_ITEM_VALUE, None, None
    if any(k in clean for k in ("最低价值", "最便宜", "最小价值")):
        return ClueType.MIN_ITEM_VALUE, None, None
    return None, cat, rar


def parse_clue_text(text: str, source: str = "ocr") -> Optional[Clue]:
    """
    Parse a Chinese or English clue sentence (or shorthand like '单格均价 38500', 'Z=2', '音像均价 150w')
    into a structured Clue object.
    Strictly rejects visual-reveal notices ('随机显示1件最高价值藏品的品类。') and unrevealed '?' questions
    so they can NEVER corrupt Bayesian valuation with bogus numeric constraints like MAX_ITEM_VALUE=1!
    """
    clean = normalize_clue_ocr_text(text)
    if not clean:
        return None
    low = clean.lower()

    # Reject visual board-reveal notifications & unrevealed question templates!
    if any(k in clean for k in ("显示", "揭示", "轮廓", "完整信息")):
        return None
    if "?" in clean or "？" in clean:
        return None
    if "随机" in clean and any(k in clean for k in ("占格", "格数", "件")):
        return None

    # Guard against clipped OCR trailing comma like "平均单件价值为3，"
    truncated_comma = clean.rstrip("。.").endswith((",", "，"))

    # 1. God-Tier Clue: Average value per occupied tile of all items
    if is_avg_value_per_tile_text(clean) and _detect_category(clean) is None and _detect_rarity(clean) is None:
        nums = _extract_numbers(clean)
        if nums and not truncated_comma and nums[-1] >= 100:
            return Clue(
                clue_type=ClueType.AVG_VALUE_PER_TILE,
                value=nums[-1],
                tolerance=0.015,
                raw_text=clean,
                source=source,
            )
        return None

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

    # 3b. Max rarity in box: e.g. "本场藏品的最高品质为A级。" (exclude single-item tile clues)
    if rar is not None and "最高品质" in clean and "占格" not in clean and "随机" not in clean:
        return Clue(
            clue_type=ClueType.MAX_RARITY,
            value=1.0,
            rarity=rar,
            raw_text=clean,
            source=source,
        )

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
                if not truncated_comma and rest_nums[-1] >= 100:
                    return Clue(ClueType.TILE_SIZE_AVG_VALUE, value=rest_nums[-1], tile_size=ts, tolerance=0.03, raw_text=clean, source=source)
                return None
            return Clue(ClueType.TILE_SIZE_COUNT, value=float(int(rest_nums[-1])), tile_size=ts, raw_text=clean, source=source)

    # 7. Total occupied tiles / Total items / Max / Min item value
    # Guard against garbled rarity/category clues (e.g. "所有A级藏品的总数量为13件" OCR'd as "所有我藏品的总数量为13件"!)
    is_garbled_subset_all = bool(re.search(r"(?:所有|全部)[^藏减品物\s]{1,5}(?:藏品|减品|物品)", clean))
    nums = _extract_numbers(clean)
    if nums:
        val = nums[-1]
        if any(k in clean for k in ("总占格", "共占", "总格数", "占据格")) or "total tiles" in low:
            if not is_garbled_subset_all and 60 <= val <= 120:
                return Clue(ClueType.TOTAL_TILES, value=float(int(val)), raw_text=clean, source=source)
            return None
        if any(k in clean for k in ("总数量", "藏品总数", "共有", "总件数")) or "total items" in low:
            if not is_garbled_subset_all and 18 <= val <= 80:
                return Clue(ClueType.TOTAL_ITEMS, value=float(int(val)), raw_text=clean, source=source)
            return None
        if any(k in clean for k in ("最高价值", "最贵", "最大价值")) or "highest" in low or "max" in low:
            if not truncated_comma and val >= 300:
                return Clue(ClueType.MAX_ITEM_VALUE, value=val, raw_text=clean, source=source)
            return None
        if any(k in clean for k in ("最低价值", "最便宜", "最小价值")) or "lowest" in low or "min" in low:
            if not truncated_comma and val >= 100:
                return Clue(ClueType.MIN_ITEM_VALUE, value=val, raw_text=clean, source=source)
            return None

    return None
