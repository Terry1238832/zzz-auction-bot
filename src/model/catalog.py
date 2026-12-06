"""
Catalog Knowledge Base, Room Priors, Bidder Profiles, and Visual Icon Index
for Zenless Zone Zero 3.4 "Auction Tycoon" (拍卖大亨).
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np
from PIL import Image

CATEGORIES: Tuple[str, ...] = (
    "音像文件",
    "收藏纪念",
    "战术装备",
    "珠宝饰品",
    "日用服饰",
    "工业物资",
)

CATEGORY_ALIASES: Dict[str, str] = {
    "音像文件": "音像文件",
    "音衡文件": "音像文件",
    "音像": "音像文件",
    "影音": "音像文件",
    "audio-visual": "音像文件",
    "audio-visual files": "音像文件",
    "收藏纪念": "收藏纪念",
    "收藏": "收藏纪念",
    "纪念": "收藏纪念",
    "collectibles": "收藏纪念",
    "战术装备": "战术装备",
    "战术": "战术装备",
    "装备": "战术装备",
    "tactical": "战术装备",
    "tactical equipment": "战术装备",
    "珠宝饰品": "珠宝饰品",
    "珠宝": "珠宝饰品",
    "饰品": "珠宝饰品",
    "jewelry": "珠宝饰品",
    "日用服饰": "日用服饰",
    "服饰日用": "日用服饰",
    "服饰目用": "日用服饰",
    "日用": "日用服饰",
    "服饰": "日用服饰",
    "clothing": "日用服饰",
    "clothing & daily goods": "日用服饰",
    "工业物资": "工业物资",
    "工业": "工业物资",
    "industrial": "工业物资",
    "industrial supplies": "工业物资",
}

RARITIES: Tuple[str, ...] = ("Z", "S", "A", "B", "C")
VALID_SHAPES: Tuple[Tuple[int, int], ...] = (
    (1, 1), (1, 2), (2, 1), (2, 2),
    (2, 3), (3, 2), (3, 3), (3, 4), (4, 3),
)


@dataclass(frozen=True)
class RoomProfile:
    name: str
    en_name: str
    grid_rows: int
    grid_cols: int
    entry_fee: int
    starting_bid: int
    min_increment: int
    early_bid_fees: Dict[int, int]  # round -> blitz/early auction fee
    # Prior sampling weights over rarities for an unrevealed slot
    rarity_weights: Dict[str, float]
    # Typical total value anchor (empirical prior before strong clues override)
    typical_value_mean: float
    typical_value_std: float
    typical_filled_tiles: Tuple[int, int]  # (min_tiles, max_tiles)
    # Soft price-tier cap for room item pool (None = unconstrained High Roller pool;
    # in 大众场, high-room price outliers within EVERY rarity — including 16.8k C, 55k B,
    # 156k-600k A, and 300k-1.8M S — are smoothly down-weighted via rarity_price_caps!)
    item_price_soft_cap: Optional[float] = None
    item_price_decay_scale: float = 100_000.0
    rarity_price_caps: Optional[Dict[str, Tuple[float, float]]] = None


ROOM_PROFILES: Dict[str, RoomProfile] = {
    "大众场": RoomProfile(
        name="大众场",
        en_name="Public",
        grid_rows=10,
        grid_cols=12,
        entry_fee=0,
        starting_bid=80_000,
        min_increment=20_000,
        early_bid_fees={2: 30_000, 3: 20_000, 4: 10_000},
        # Calibrated from 95 live server public clues + 9 exact wins (avg 273.8k):
        # Ground-truth 大众场 per-box averages: C≈18.0 items (total 19.6k -> ~1.09k/item),
        # B≈11.8 items (total 72.0k -> ~6.1k/item, incl. 17.75k-55k tactical B!),
        # A≈4.3 items (~31k-35k/item), S≈0.28 items (75% boxes have max_rarity=A), Z≈0.
        rarity_weights={"Z": 0.0001, "S": 0.0079, "A": 0.1240, "B": 0.3400, "C": 0.5280},
        typical_value_mean=272_000.0,
        typical_value_std=68_000.0,
        typical_filled_tiles=(92, 110),
        item_price_soft_cap=110_000.0,
        item_price_decay_scale=75_000.0,
        rarity_price_caps={
            "C": (2_200.0, 8_500.0),
            "B": (12_000.0, 32_000.0),
            "A": (35_000.0, 26_000.0),
            "S": (85_000.0, 45_000.0),
            "Z": (250_000.0, 150_000.0),
        },
    ),
    "新贵场": RoomProfile(
        name="新贵场",
        en_name="Rising Stars",
        grid_rows=10,
        grid_cols=12,
        entry_fee=50_000,
        starting_bid=500_000,
        min_increment=250_000,
        early_bid_fees={2: 150_000, 3: 100_000, 4: 50_000},
        # Calibrated from live ZZZ 3.4 新贵场 ground truth (entry=50k, start=500k, step=250k, boxes ~1.5M-2.4M)
        rarity_weights={"Z": 0.005, "S": 0.072, "A": 0.22, "B": 0.43, "C": 0.273},
        typical_value_mean=1_850_000.0,
        typical_value_std=520_000.0,
        typical_filled_tiles=(94, 114),
        item_price_soft_cap=580_000.0,
        item_price_decay_scale=400_000.0,
    ),
    "富豪场": RoomProfile(
        name="富豪场",
        en_name="High Roller",
        grid_rows=10,
        grid_cols=12,
        entry_fee=200_000,
        starting_bid=500_000,
        min_increment=100_000,
        early_bid_fees={2: 300_000, 3: 180_000, 4: 90_000},
        # Aligned so 36-item expectation (~8.85M) and packed board mean (~8.54M) match
        # typical_value_mean (8.6M) cleanly (entry_fee 200k = 2.3%, consistent with 新贵场 2.7%).
        rarity_weights={"Z": 0.080, "S": 0.240, "A": 0.295, "B": 0.235, "C": 0.150},
        typical_value_mean=8_600_000.0,
        typical_value_std=2_400_000.0,
        typical_filled_tiles=(96, 116),
        item_price_soft_cap=None,
    ),
}


@dataclass(frozen=True)
class BidderProfile:
    name: str
    en_name: str
    peak_round: int           # Round when their skill reaches full value
    aggression_bias: float    # Community empirical aggression multiplier (>1 = tends to overbid)
    info_strength: float      # Private information advantage scale [0..1]
    skill_summary: str
    counter_strategy: str


BIDDER_PROFILES: Dict[str, BidderProfile] = {
    "卡芙卡": BidderProfile(
        name="卡芙卡",
        en_name="Kafka",
        peak_round=1,
        aggression_bias=1.22,
        info_strength=0.65,
        skill_summary="第1回合直接获知Z级藏品数量",
        counter_strategy="警惕其前期上头/诈骗抬价，且可能误踩20w Z级刺客；若溢价果断收手吃25%返还。",
    ),
    "星见雅": BidderProfile(
        name="星见雅",
        en_name="Miyabi",
        peak_round=3,
        aggression_bias=0.98,
        info_strength=0.82,
        skill_summary="第1/2/3回合依次揭示C/B/A级藏品轮廓，第3回合未标出者必为S或Z",
        counter_strategy="第3回合起其对S/Z数量判断极准，避免与她拼盲猜；利用精确单格均价线索压制。",
    ),
    "叶瞬光": BidderProfile(
        name="叶瞬光",
        en_name="Shunguang",
        peak_round=3,
        aggression_bias=1.08,
        info_strength=0.88,
        skill_summary="前三回合持续透出藏品品类与轮廓，第3回合信息爆发常发起提前竞拍",
        counter_strategy="极强的全图鉴贝叶斯适配角色！自身推荐使用；若为对手需防第3回合爆灯。",
    ),
    "蕾米尔": BidderProfile(
        name="蕾米尔",
        en_name="Remielle",
        peak_round=4,
        aggression_bias=0.95,
        info_strength=0.92,
        skill_summary="第4回合发力揭示大量品质颜色，后期估值极准",
        counter_strategy="若我方第3回合已拿到神级线索且估值明确，可果断提前竞拍打断其第4回合爆发。",
    ),
    "菲欧妮": BidderProfile(
        name="菲欧妮",
        en_name="Fione",
        peak_round=3,
        aggression_bias=1.02,
        info_strength=0.80,
        skill_summary="每回合可额外购买个人线索，靠私密信息量压制",
        counter_strategy="珍贵线索拍卖不必与她死磕普通线索，专抢单格均价/Z级核心线索。",
    ),
    "菲尼克斯": BidderProfile(
        name="菲尼克斯",
        en_name="Phoenix",
        peak_round=2,
        aggression_bias=1.18,
        info_strength=0.72,
        skill_summary="高波动抢拍/爆灯狙击型",
        counter_strategy="防其早期爆灯与末秒抬价；留足后手出价次数并在溢价时果断弃标吃分红。",
    ),
    "妮可": BidderProfile(
        name="妮可",
        en_name="Nicole",
        peak_round=4,
        aggression_bias=0.92,
        info_strength=0.70,
        skill_summary="偏稳健资金管理与控本流派",
        counter_strategy="对手出价通常偏保守理性，若她持续跟高价说明底价大概率安全。",
    ),
    "通用": BidderProfile(
        name="通用",
        en_name="Generic",
        peak_round=3,
        aggression_bias=1.05,
        info_strength=0.60,
        skill_summary="标准竞拍人配置",
        counter_strategy="严格遵守1.25倍非对称超价返还最优出价阈值。",
    ),
}


@dataclass(frozen=True)
class CatalogItem:
    id: int
    category: str
    rarity: str
    width: int
    height: int
    shape: str
    tiles: int
    price: int
    value_per_tile: float
    icon_file: str
    source: str


class CatalogDB:
    """In-memory indexed database of all 341 verified Auction Tycoon items."""

    def __init__(self, catalog_json_path: Optional[str] = None, icons_dir: Optional[str] = None):
        if catalog_json_path is None:
            base = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            catalog_json_path = os.path.join(base, "data", "catalog.json")
        if icons_dir is None:
            icons_dir = os.path.join(os.path.dirname(catalog_json_path), "icons")

        self.catalog_path = catalog_json_path
        self.icons_dir = icons_dir

        with open(catalog_json_path, "r", encoding="utf-8") as f:
            raw = json.load(f)

        self.items: List[CatalogItem] = [CatalogItem(**r) for r in raw]
        self.by_id: Dict[int, CatalogItem] = {it.id: it for it in self.items}

        # Precompute lookup indices for microsecond constraint filtering
        self.by_rarity: Dict[str, List[CatalogItem]] = defaultdict(list)
        self.by_category: Dict[str, List[CatalogItem]] = defaultdict(list)
        self.by_shape: Dict[str, List[CatalogItem]] = defaultdict(list)
        self.by_tiles: Dict[int, List[CatalogItem]] = defaultdict(list)
        self.by_crs: Dict[Tuple[str, str, str], List[CatalogItem]] = defaultdict(list)

        for it in self.items:
            self.by_rarity[it.rarity].append(it)
            self.by_category[it.category].append(it)
            self.by_shape[it.shape].append(it)
            self.by_tiles[it.tiles].append(it)
            self.by_crs[(it.category, it.rarity, it.shape)].append(it)

        # Lazy icon embedding cache for CV template matching
        self._icon_matrix: Optional[np.ndarray] = None
        self._icon_ids: Optional[List[int]] = None
        # Precompute per-room per-rarity price-decay denominators so item_weights runs in microseconds
        self._room_rarity_denom: Dict[str, Dict[str, float]] = {}
        for rname, prof in ROOM_PROFILES.items():
            denoms: Dict[str, float] = {}
            for r in RARITIES:
                pool = self.by_rarity[r]
                if not pool:
                    denoms[r] = 1.0
                    continue
                denoms[r] = float(
                    sum(self._price_tier_mult(prof, it) for it in pool)
                ) or 1.0
            self._room_rarity_denom[rname] = denoms

    @staticmethod
    def _price_tier_mult(profile: RoomProfile, it: CatalogItem) -> float:
        if profile.rarity_price_caps and it.rarity in profile.rarity_price_caps:
            cap, scale = profile.rarity_price_caps[it.rarity]
            if it.price > cap:
                return float(np.exp(-(it.price - cap) / max(1.0, scale)))
            return 1.0
        cap = profile.item_price_soft_cap
        if cap is not None and it.price > cap:
            return float(np.exp(-(it.price - cap) / max(1.0, profile.item_price_decay_scale)))
        return 1.0

    def filter_items(
        self,
        categories: Optional[Iterable[str]] = None,
        rarities: Optional[Iterable[str]] = None,
        shapes: Optional[Iterable[str]] = None,
        tiles: Optional[Iterable[int]] = None,
        min_price: Optional[int] = None,
        max_price: Optional[int] = None,
        exact_id: Optional[int] = None,
    ) -> List[CatalogItem]:
        """Return all catalog items satisfying every specified constraint."""
        if exact_id is not None and exact_id in self.by_id:
            return [self.by_id[exact_id]]

        cat_set: Optional[Set[str]] = set(categories) if categories is not None else None
        rar_set: Optional[Set[str]] = set(rarities) if rarities is not None else None
        shp_set: Optional[Set[str]] = set(shapes) if shapes is not None else None
        til_set: Optional[Set[int]] = set(tiles) if tiles is not None else None

        res: List[CatalogItem] = []
        for it in self.items:
            if cat_set is not None and it.category not in cat_set:
                continue
            if rar_set is not None and it.rarity not in rar_set:
                continue
            if shp_set is not None and it.shape not in shp_set:
                continue
            if til_set is not None and it.tiles not in til_set:
                continue
            if min_price is not None and it.price < min_price:
                continue
            if max_price is not None and it.price > max_price:
                continue
            res.append(it)
        return res

    def item_weights(self, candidates: Sequence[CatalogItem], room_name: str = "富豪场") -> np.ndarray:
        """
        Compute normalized prior probability over candidate items conditioned on room tier.
        Preserves exact per-rarity marginal weights while smoothly down-weighting High-Roller-only
        price outliers (e.g. 600k A-rank / 1.4M+ S-rank items) inside lower-tier rooms like 大众场!
        """
        profile = ROOM_PROFILES.get(room_name, ROOM_PROFILES["富豪场"])
        denoms = self._room_rarity_denom.get(profile.name)
        w = np.empty(len(candidates), dtype=np.float64)
        for i, it in enumerate(candidates):
            rw = profile.rarity_weights.get(it.rarity, 0.1)
            denom = denoms.get(it.rarity, max(1.0, float(len(self.by_rarity[it.rarity])))) if denoms else max(1.0, float(len(self.by_rarity[it.rarity])))
            tier_mult = self._price_tier_mult(profile, it)
            w[i] = (rw / denom) * tier_mult
        s = w.sum()
        if s <= 0:
            return np.ones(len(candidates), dtype=np.float64) / max(1, len(candidates))
        return w / s

    def load_icon_index(self) -> None:
        """Load 32x32 normalized RGB vectors for all 341 item icons for fast visual matching."""
        if self._icon_matrix is not None:
            return
        vecs = []
        ids = []
        for it in self.items:
            p = os.path.join(self.icons_dir, it.icon_file)
            if not os.path.exists(p):
                continue
            im = Image.open(p).convert("RGB")
            # Crop central 75% to ignore border frame/badge differences on board
            w, h = im.size
            crop = im.crop((int(w * 0.12), int(h * 0.12), int(w * 0.88), int(h * 0.82)))
            arr = np.array(crop.resize((32, 32), Image.BILINEAR), dtype=np.float32).reshape(-1)
            arr = (arr - arr.mean()) / (arr.std() + 1e-5)
            vecs.append(arr)
            ids.append(it.id)
        self._icon_matrix = np.vstack(vecs) if vecs else np.zeros((0, 32 * 32 * 3), dtype=np.float32)
        self._icon_ids = ids

    def match_icon(
        self,
        rgb_patch: np.ndarray,
        rarity: Optional[str] = None,
        shape: Optional[str] = None,
        category: Optional[str] = None,
        top_k: int = 3,
    ) -> List[Tuple[CatalogItem, float]]:
        """Match a cropped board item icon against the 341 catalog templates via NCC."""
        self.load_icon_index()
        if self._icon_matrix is None or len(self._icon_ids) == 0:
            return []
        im = Image.fromarray(rgb_patch.astype(np.uint8)).convert("RGB")
        arr = np.array(im.resize((32, 32), Image.BILINEAR), dtype=np.float32).reshape(-1)
        arr = (arr - arr.mean()) / (arr.std() + 1e-5)
        scores = (self._icon_matrix @ arr) / len(arr)

        allowed = {
            it.id
            for it in self.filter_items(
                categories=[category] if category else None,
                rarities=[rarity] if rarity else None,
                shapes=[shape] if shape else None,
            )
        }
        ranked = []
        for idx, item_id in enumerate(self._icon_ids):
            if item_id in allowed:
                ranked.append((self.by_id[item_id], float(scores[idx])))
        ranked.sort(key=lambda x: -x[1])
        return ranked[:top_k]

    def summary_stats(self) -> Dict[str, object]:
        return {
            "total_items": len(self.items),
            "by_rarity": {r: len(self.by_rarity[r]) for r in RARITIES},
            "by_category": {c: len(self.by_category[c]) for c in CATEGORIES},
            "shapes": sorted(self.by_shape.keys()),
            "min_price": min(it.price for it in self.items),
            "max_price": max(it.price for it in self.items),
        }
