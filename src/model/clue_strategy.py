"""
Value-of-Information (VoI / EVSI) Clue Buying & Rare Clue Auction Strategy Engine
==================================================================================
Ranks Personal Clues (choose best 1 of 3 or skip) and Rare Clue Auctions (which 1 of 3
to bid on, exact maximum bid, and whether to execute the 3-second Blitz Lockout).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .catalog import ROOM_PROFILES
from .clues import ClueType, is_avg_value_per_tile_text, normalize_clue_ocr_text
from .valuation import BoardState, ValuationResult


@dataclass
class ClueCandidate:
    index: int                     # 0, 1, or 2
    title: str                     # Displayed Chinese/English clue type/title
    cost: int                      # Purchase price (personal) or current bid (rare auction)
    star_grade: int = 3            # 1..6 if visible
    clue_type_hint: Optional[ClueType] = None
    category_hint: Optional[str] = None
    rarity_hint: Optional[str] = None


@dataclass
class ClueDecision:
    action: str                    # "BUY" / "BID" / "SKIP" / "WAIT_BLITZ_3S"
    target_index: Optional[int]    # 0, 1, 2 or None
    max_bid: int                   # Maximum profitable bid for rare clue auction
    expected_voi: float            # Estimated Value of Information in Bid Coins
    use_3s_blitz_lock: bool = False
    reason: str = ""


class ClueStrategyEngine:
    """
    Computes marginal Expected Value of Sample Information (EVSI) for every candidate clue
    given the current posterior uncertainty `ValuationResult.v_std`.
    """

    def classify_candidate_power(
        self,
        cand: ClueCandidate,
        state: BoardState,
        val: ValuationResult,
    ) -> Tuple[float, str]:
        """
        Return (variance_reduction_fraction [0..0.95], tier_label).
        Grounded directly in the hidden mechanics + 341-item catalog analysis.
        """
        title = normalize_clue_ocr_text(cand.title)
        txt = title.lower()
        t = cand.clue_type_hint
        has_rar = cand.rarity_hint is not None or bool(re.search(r"(?<![A-Za-z])[ZSABC]\s*级", title, re.IGNORECASE))
        has_cat = cand.category_hint is not None or any(
            k in title for k in ("音像文件", "收藏纪念", "战术装备", "珠宝饰品", "日用服饰", "服饰日用", "工业物资")
        )

        # Tier S++: God-Tier Clue — Average value per occupied tile!
        if t == ClueType.AVG_VALUE_PER_TILE or (is_avg_value_per_tile_text(title) and not has_rar and not has_cat):
            if val.god_clue_active:
                return 0.02, "已拥有神级线索(重复)"
            return 0.88, "T0神级线索(单格均价)"

        # Synergy check: WHOLE-BOARD TOTAL_TILES only (NEVER swallow Z/S/A/B/C rarity or category tile clues!)
        if (
            t == ClueType.TOTAL_TILES
            or (not has_rar and not has_cat and (any(k in title for k in ("总占格", "共占", "总格数")) or "total tiles" in txt))
        ):
            if val.god_clue_active:
                t_min, t_max, _ = val.estimated_tiles
                if t_max - t_min >= 4:
                    return 0.78, "T0组合技(单格均价×总格数=精确锁死!)"
                return 0.05, "总格数已基本明确"
            return 0.10, "低优先级(无单格均价配合)"

        # If we already have God-Tier clue with super-low uncertainty (<6%), almost all other clues have low VoI!
        if val.god_clue_active and val.uncertainty_ratio < 0.065:
            return 0.04, "估值已高度收敛(省钱不买)"

        # Tier S: Z-rank clues (including OCR '乙级' already normalized -> 'Z级'!)
        if cand.rarity_hint == "Z" or "Z级" in title or "z级" in txt:
            if any(k in title for k in ("显示", "揭示", "轮廓", "外框")):
                return 0.58, "T1核心(揭示全部Z级轮廓)"
            if any(k in title for k in ("总价", "总价值", "平均", "均价")):
                return 0.56, "T1核心(Z级价值)"
            if any(k in title for k in ("占格", "格数")) or t == ClueType.RARITY_TILES:
                return 0.48, "T1核心(Z级占格)"
            if any(k in title for k in ("数量", "件", "个")) or t == ClueType.RARITY_COUNT:
                return 0.46, "T1核心(Z级数量)"

        if any(k in title for k in ("音像文件", "收藏纪念", "audio-visual", "collectibles")):
            if any(k in title for k in ("总价", "总价值", "平均", "均价")):
                return 0.52, "T1高价品类价值"
            if any(k in title for k in ("品质", "轮廓", "外框", "图案")):
                return 0.42, "T1高价品类轮廓/品质"
            return 0.30, "T2高价品类数量"

        # Tier C traps BEFORE generic '所有' catch-all!
        if any(k in title for k in ("工业物资", "日用服饰", "服饰日用", "industrial", "clothing")):
            return 0.08, "T4低价值品类(避坑)"
        if any(k in title for k in ("C级", "B级")):
            return 0.06, "T4垃圾品质线索(避坑)"
        if any(k in title for k in ("恰好占", "占格恰好", "占据", "格的藏品", "exactly")) and re.search(r"[0-9]+\s*格", title):
            return 0.09, "T4过度细分线索(避坑)"

        # Single-item tile-size trivia ("随机1件最高品质藏品的占格数为?格") is LOW value — catch before 最高品质!
        if "随机" in title and "占格" in title and "最多" not in title:
            return 0.08, "T4单件占格线索(避坑)"

        # S-rank clues BEFORE generic '所有' catch-all!
        if cand.rarity_hint == "S" or "S级" in title or "s级" in txt:
            if any(k in title for k in ("总价", "总价值", "平均", "均价")):
                return 0.50, "T1核心(S级价值)"
            if any(k in title for k in ("显示", "揭示", "轮廓", "外框")):
                return 0.42, "T1核心(揭示全部S级轮廓)"
            if any(k in title for k in ("数量", "件", "个")) or t == ClueType.RARITY_COUNT:
                return 0.40, "T2核心(S级数量)"
            if any(k in title for k in ("占格", "格数")) or t == ClueType.RARITY_TILES:
                return 0.38, "T2核心(S级占格)"

        # Tier A: Full-board quality/color/silhouette reveal or max item value / max rarity / multi-item reveals
        if any(k in title for k in ("最高价值", "最贵", "highest")) and "显示" not in title:
            return 0.44, "T1核心(最高价值锁定头奖)"
        if "最高品质" in title and "占格" not in title and "随机" not in title and "显示" not in title:
            return 0.50, "T1核心(本场最高品质锁定上限)"
        if "完整信息" in title:
            m_cnt = re.search(r"([0-9]+)\s*(?:件|个)", title)
            n_items = int(m_cnt.group(1)) if m_cnt else 1
            if n_items >= 5:
                return 0.64, f"T1超值揭示{n_items}件完整信息"
            if n_items >= 3:
                return 0.56, f"T1随机揭示{n_items}件完整信息"
            if n_items == 2:
                return 0.48, "T1随机揭示2件完整信息"
            return 0.38, "T1随机揭示完整信息"
        if "占格最多" in title and any(k in title for k in ("品质", "品类", "轮廓")):
            if "品质" in title:
                return 0.42, "T1大件藏品品质揭示"
            return 0.22, "T3单件大件品类/轮廓"
        if "随机选择" in title and "品类" in title:
            return (0.46 if "2种" in title else 0.36), "T1随机全品类揭示"
        if "随机显示" in title:
            # Strip adjective '最高品质' so '随机显示1件最高品质藏品的轮廓' doesn't fake has_dual ('品质'+'轮廓')!
            rev_body = title.replace("最高品质", "").replace("最低品质", "")
            if any(k in rev_body for k in ("品质", "轮廓", "品类")):
                m_cnt = re.search(r"([0-9]+)\s*(?:件|个)", title)
                n_items = int(m_cnt.group(1)) if m_cnt else 1
                is_5plus = n_items >= 5
                is_3plus = n_items >= 3
                is_2 = n_items == 2
                has_dual = ("品质" in rev_body and ("品类" in rev_body or "轮廓" in rev_body))
                if has_dual:
                    return (0.52 if is_5plus else (0.46 if is_3plus else (0.38 if is_2 else 0.28))), "T1随机揭示多维信息"
                if "品质" in rev_body:
                    return (0.48 if is_5plus else (0.42 if is_3plus else (0.32 if is_2 else 0.20))), "T2随机揭示品质"
                if "轮廓" in rev_body:
                    return (0.28 if is_5plus else (0.24 if is_3plus else (0.18 if is_2 else 0.14))), "T3随机揭示轮廓"
                return (0.26 if is_5plus else (0.22 if is_3plus else (0.16 if is_2 else 0.10))), "T3随机揭示品类"
        if any(k in title for k in ("所有", "全部", "品质", "颜色", "轮廓", "外框")):
            return 0.34 + 0.04 * max(0, cand.star_grade - 3), "T2盘面轮廓/品质揭示"

        # Generic fallback scaled by star grade
        base = {1: 0.10, 2: 0.16, 3: 0.24, 4: 0.34, 5: 0.46, 6: 0.62}.get(cand.star_grade, 0.22)
        return base, f"T3常规{cand.star_grade}星线索"

    def estimate_voi_coins(
        self,
        var_reduction: float,
        val: ValuationResult,
        state: BoardState,
    ) -> float:
        """
        Convert variance reduction into exact 4-player Bid Coin EV gain.
        CRITICAL INSIGHT (confirmed by 4-player game theory & Monte Carlo backtesting):
        In a 4-player competitive lobby with 25% overbid refunds, you only win ~15-30%
        of boxes; on the other 70-85% of boxes you fold and collect the EXACT SAME 25%
        refund regardless of clue spend! Therefore ordinary clues have low marginal ROI
        (alpha ≈ 0.055), while ONLY the God-Tier 'avg value per tile' clue (vr >= 0.75)
        justifies significant bidding (alpha ≈ 0.15) because it unlocks safe high-precision
        snipes right up to 94-97% of true value.
        """
        sigma_before = val.v_std
        sigma_after = sigma_before * ((1.0 - min(0.95, max(0.0, var_reduction))) ** 0.5)
        sigma_saved = sigma_before - sigma_after

        round_factor = {1: 0.90, 2: 1.00, 3: 0.92, 4: 0.72}.get(state.round_num, 0.85)
        if var_reduction >= 0.75:
            # God-tier clue (or God-tier + total_tiles synergy)
            alpha = 0.155 * round_factor
        elif var_reduction >= 0.45:
            alpha = 0.068 * round_factor
        else:
            alpha = 0.032 * round_factor
        return float(alpha * sigma_saved)

    def choose_personal_clue(
        self,
        candidates: List[ClueCandidate],
        state: BoardState,
        val: ValuationResult,
        available_balance: int,
        clue_spent_so_far: int = 0,
    ) -> ClueDecision:
        """Pick the highest net-EV personal clue, or SKIP if all have negative net EV or exceed clue budget."""
        profile = ROOM_PROFILES.get(state.room, ROOM_PROFILES["富豪场"])
        # Strict clue discipline: keep total ordinary clue spend <= 1.0% of typical box value
        # (~2,950 in 大众场, ~28k in 新贵场, ~56k in 富豪场) so sunk costs don't bleed folds!
        ordinary_budget = int(profile.typical_value_mean * 0.011)
        cheap_threshold = int(profile.typical_value_mean * 0.0040)
        r4_bargain_cap = int(profile.typical_value_mean * 0.0028)
        best_net = 0.0
        best_choice: Optional[Tuple[ClueCandidate, float, str]] = None

        for cand in candidates:
            if cand.cost > available_balance * 0.15:
                continue
            vr, label = self.classify_candidate_power(cand, state, val)
            is_r4_bargain = (state.round_num >= 4 and cand.cost <= r4_bargain_cap and vr >= 0.44)
            is_cheap_reveal = (cand.cost <= cheap_threshold and vr >= 0.40 and (state.round_num <= 3 or is_r4_bargain))
            if state.round_num >= 4 and vr < 0.75 and not is_r4_bargain:
                continue
            if vr < 0.75 and (clue_spent_so_far + cand.cost) > ordinary_budget and not (is_r4_bargain and vr >= 0.56):
                continue
            voi = self.estimate_voi_coins(vr, val, state)
            if is_cheap_reveal:
                # High-impact cheap board reveals (3+ rarities / full info) directly update live CV + UI bar!
                voi *= 1.40
            req_mult = 1.05 if vr >= 0.75 else (1.15 if is_cheap_reveal else 1.55)
            req_cost = cand.cost * req_mult
            net_ev = voi - req_cost
            if net_ev > best_net:
                best_net = net_ev
                best_choice = (cand, voi, label)

        if best_choice is None:
            return ClueDecision(
                action="SKIP",
                target_index=None,
                max_bid=0,
                expected_voi=0.0,
                reason="全部个人线索投入产出比不足（避免线索沉没成本侵蚀利润），果断跳过省钱。",
            )

        cand, voi, label = best_choice
        return ClueDecision(
            action="BUY",
            target_index=cand.index,
            max_bid=cand.cost,
            expected_voi=voi,
            reason=f"选购[{cand.index+1}] {label}：预估信息价值 {voi:,.0f} > 成本 {cand.cost:,.0f} (净赚 +{voi-cand.cost:,.0f})",
        )

    def decide_rare_clue_auction(
        self,
        candidates: List[ClueCandidate],
        state: BoardState,
        val: ValuationResult,
        available_balance: int,
        seconds_left: float = 15.0,
        currently_leading_index: Optional[int] = None,
        clue_spent_so_far: int = 0,
    ) -> ClueDecision:
        """
        Decide which Rare Clue to bid on, exact maximum profitable bid,
        and whether to exploit the 3-second Blitz Lockout on a God-Tier clue.
        """
        if currently_leading_index is not None:
            return ClueDecision(
                action="SKIP",
                target_index=currently_leading_index,
                max_bid=0,
                expected_voi=0.0,
                reason=f"当前已领先珍贵线索[{currently_leading_index+1}]，按规则保持领先等待结算。",
            )

        profile = ROOM_PROFILES.get(state.room, ROOM_PROFILES["富豪场"])
        ordinary_budget = int(profile.typical_value_mean * 0.014)
        god_budget = int(profile.typical_value_mean * 0.060)
        best_net = 0.0
        best_choice: Optional[Tuple[ClueCandidate, float, float, str, int]] = None

        for cand in candidates:
            vr, label = self.classify_candidate_power(cand, state, val)
            is_r4_bargain = (state.round_num >= 4 and cand.cost <= int(profile.typical_value_mean * 0.0028) and vr >= 0.48)
            if state.round_num >= 4 and vr < 0.75 and not is_r4_bargain:
                continue
            if vr < 0.75 and (clue_spent_so_far + cand.cost) > ordinary_budget:
                continue
            if vr >= 0.75 and (clue_spent_so_far + cand.cost) > god_budget:
                continue
            # Rare clue is EXCLUSIVE (opponents don't see it!), giving +20% exclusivity premium
            voi = self.estimate_voi_coins(vr, val, state) * 1.20
            if cand.cost <= int(profile.typical_value_mean * 0.0040) and vr >= 0.42:
                voi *= 1.35
            cap_ratio = 0.075 if vr >= 0.75 else 0.03
            budget_rem = (god_budget if vr >= 0.75 else ordinary_budget) - clue_spent_so_far
            max_bid = int(min(voi * 0.75, available_balance * cap_ratio, max(0, budget_rem)))
            if cand.cost < max_bid:
                net_ev = voi - cand.cost
                if net_ev > best_net:
                    best_net = net_ev
                    best_choice = (cand, voi, vr, label, max_bid)

        if best_choice is None:
            return ClueDecision(
                action="SKIP",
                target_index=None,
                max_bid=0,
                expected_voi=0.0,
                reason="珍贵线索当前竞价已超过边际信息价值，果断放弃防内卷。",
            )

        cand, voi, vr, label, max_bid_capped = best_choice
        # Hidden rule: 3-second Blitz Lockout on fiercely contested God-Tier clues!
        early_fee = profile.early_bid_fees.get(state.round_num, 300_000)
        can_blitz = (
            vr >= 0.78
            and state.round_num >= 2
            and seconds_left <= 3.5
            and cand.cost >= early_fee * 0.65
            and voi > early_fee * 1.15
        )
        if can_blitz:
            return ClueDecision(
                action="WAIT_BLITZ_3S",
                target_index=cand.index,
                max_bid=max_bid_capped,
                expected_voi=voi,
                use_3s_blitz_lock=True,
                reason=f"★ 触发3秒锁死战术抢夺[{cand.index+1}] {label}！(VoI={voi:,.0f})",
            )

        return ClueDecision(
            action="BID",
            target_index=cand.index,
            max_bid=max_bid_capped,
            expected_voi=voi,
            reason=f"竞拍珍贵线索[{cand.index+1}] {label}：上限={max_bid_capped:,.0f} (VoI={voi:,.0f}, 现价={cand.cost:,.0f})",
        )
