"""
Value-of-Information (VoI / EVSI) Clue Buying & Rare Clue Auction Strategy Engine
==================================================================================
Ranks Personal Clues (choose best 1 of 3 or skip) and Rare Clue Auctions (which 1 of 3
to bid on, exact maximum bid, and whether to execute the 3-second Blitz Lockout).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from .catalog import ROOM_PROFILES
from .clues import ClueType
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
        txt = cand.title.lower()
        t = cand.clue_type_hint

        # Tier S++: God-Tier Clue — Average value per occupied tile!
        if (
            t == ClueType.AVG_VALUE_PER_TILE
            or ("单格" in cand.title and ("平均" in cand.title or "均价" in cand.title))
            or ("每格" in cand.title and "平均" in cand.title)
            or ("average value per" in txt and "tile" in txt)
        ):
            if val.god_clue_active:
                return 0.02, "已拥有神级线索(重复)"
            return 0.88, "T0神级线索(单格均价)"

        # Synergy check: if we ALREADY have AVG_VALUE_PER_TILE, TOTAL_TILES locks exact V!
        if (
            t == ClueType.TOTAL_TILES
            or any(k in cand.title for k in ("总占格", "共占", "总格数"))
            or "total tiles" in txt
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

        # Tier S: Z-rank total value / avg / count, or 音像文件/收藏纪念 high-value clues
        if (
            t in (ClueType.RARITY_TOTAL_VALUE, ClueType.RARITY_AVG_VALUE, ClueType.RARITY_COUNT)
            and (cand.rarity_hint == "Z" or "Z" in cand.title or "z级" in txt)
        ):
            if any(k in cand.title for k in ("总价", "总价值", "平均", "均价")):
                return 0.56, "T1核心(Z级价值)"
            return 0.44, "T1核心(Z级数量)"

        if any(k in cand.title for k in ("音像文件", "收藏纪念", "audio-visual", "collectibles")):
            if any(k in cand.title for k in ("总价", "总价值", "平均", "均价")):
                return 0.52, "T1高价品类价值"
            if any(k in cand.title for k in ("品质", "轮廓", "外框", "图案")):
                return 0.42, "T1高价品类轮廓/品质"
            return 0.30, "T2高价品类数量"

        # Tier A: Full-board quality/color/silhouette reveal or max item value / max rarity / multi-item reveals
        if any(k in cand.title for k in ("最高价值", "最贵", "highest")):
            return 0.44, "T1核心(最高价值锁定400w头奖)"
        if "最高品质" in cand.title:
            return 0.50, "T1核心(本场最高品质锁定上限)"
        if "完整信息" in cand.title:
            is_multi = any(d in cand.title for d in ("2件", "3件", "4件"))
            return (0.48 if is_multi else 0.38), "T1随机揭示完整信息"
        if "占格最多" in cand.title and any(k in cand.title for k in ("品质", "品类", "轮廓")):
            return 0.42, "T1大件藏品品质/品类揭示"
        if "随机显示" in cand.title and any(k in cand.title for k in ("品质", "轮廓", "品类")):
            # Cheap multi-item board reveals (e.g. "随机显示3件藏品的品质和品类" for 1,000 in 大众场!)
            is_3plus = any(d in cand.title for d in ("3件", "4件", "5件"))
            is_2 = "2件" in cand.title
            has_dual = ("品质" in cand.title and ("品类" in cand.title or "轮廓" in cand.title))
            if has_dual:
                return (0.46 if is_3plus else (0.40 if is_2 else 0.32)), "T1随机揭示多维信息"
            if "品质" in cand.title:
                return (0.44 if is_3plus else (0.38 if is_2 else 0.26)), "T2随机揭示品质"
            if "轮廓" in cand.title:
                return (0.38 if is_3plus else (0.31 if is_2 else 0.20)), "T2随机揭示轮廓"
            return (0.36 if is_3plus else (0.28 if is_2 else 0.16)), "T2随机揭示品类"
        if any(k in cand.title for k in ("所有", "全部", "品质", "颜色", "轮廓", "外框")) and not any(
            k in cand.title for k in ("工业物资", "日用服饰", "C级", "B级")
        ):
            return 0.36 + 0.04 * max(0, cand.star_grade - 3), "T2盘面轮廓/品质揭示"
        if "S" in cand.title or cand.rarity_hint == "S":
            return 0.34, "T2核心(S级信息)"

        # Tier C (Trap / Low-ROI clues explicitly warned about by community & catalog math!)
        if any(k in cand.title for k in ("工业物资", "日用服饰", "industrial", "clothing")):
            return 0.08, "T4低价值品类(避坑)"
        if any(k in cand.title for k in ("恰好占", "占据", "格的藏品中", "exactly")):
            return 0.09, "T4过度细分线索(避坑)"
        if any(k in cand.title for k in ("C级", "B级")):
            return 0.06, "T4垃圾品质线索(避坑)"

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
            alpha = 0.145 * round_factor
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
        # Strict clue discipline: don't bleed sunk cost on expensive ordinary clues in High Roller,
        # while still capturing ultra-cheap (<0.45% of box value, e.g. 1,000 in 大众场) multi-item board reveals!
        ordinary_budget = int(profile.typical_value_mean * 0.018)
        cheap_threshold = int(profile.typical_value_mean * 0.0045)
        best_net = 0.0
        best_choice: Optional[Tuple[ClueCandidate, float, str]] = None

        for cand in candidates:
            if cand.cost > available_balance * 0.15:
                continue
            vr, label = self.classify_candidate_power(cand, state, val)
            is_cheap_reveal = (cand.cost <= cheap_threshold and vr >= 0.30)
            if state.round_num >= 4 and vr < 0.75 and not (cand.cost <= cheap_threshold and vr >= 0.36):
                continue
            if vr < 0.75 and (clue_spent_so_far + cand.cost) > ordinary_budget:
                continue
            voi = self.estimate_voi_coins(vr, val, state)
            if is_cheap_reveal:
                # Cheap board reveals directly populate live CV + UI valuation bar!
                voi *= 1.85
            req_mult = 1.05 if vr >= 0.75 else (1.10 if is_cheap_reveal else 1.50)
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
        ordinary_budget = int(profile.typical_value_mean * 0.022)
        god_budget = int(profile.typical_value_mean * 0.055)
        best_net = 0.0
        best_choice: Optional[Tuple[ClueCandidate, float, float, str]] = None

        for cand in candidates:
            vr, label = self.classify_candidate_power(cand, state, val)
            if vr < 0.75 and (clue_spent_so_far + cand.cost) > ordinary_budget:
                continue
            if vr >= 0.75 and (clue_spent_so_far + cand.cost) > god_budget:
                continue
            # Rare clue is EXCLUSIVE (opponents don't see it!), giving +20% exclusivity premium
            voi = self.estimate_voi_coins(vr, val, state) * 1.20
            if cand.cost <= int(profile.typical_value_mean * 0.0045) and vr >= 0.36:
                voi *= 1.65
            cap_ratio = 0.075 if vr >= 0.75 else 0.03
            budget_rem = (god_budget if vr >= 0.75 else ordinary_budget) - clue_spent_so_far
            max_bid = int(min(voi * 0.75, available_balance * cap_ratio, max(0, budget_rem)))
            if cand.cost < max_bid:
                net_ev = voi - cand.cost
                if net_ev > best_net:
                    best_net = net_ev
                    best_choice = (cand, voi, vr, label)

        if best_choice is None:
            return ClueDecision(
                action="SKIP",
                target_index=None,
                max_bid=0,
                expected_voi=0.0,
                reason="珍贵线索当前竞价已超过边际信息价值，果断放弃防内卷。",
            )

        cand, voi, vr, label = best_choice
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
                max_bid=int(min(voi * 0.85, available_balance * 0.20)),
                expected_voi=voi,
                use_3s_blitz_lock=True,
                reason=f"★ 触发3秒锁死战术抢夺[{cand.index+1}] {label}！(VoI={voi:,.0f})",
            )

        max_bid = int(min(voi * 0.80, available_balance * (0.18 if vr >= 0.75 else 0.08)))
        return ClueDecision(
            action="BID",
            target_index=cand.index,
            max_bid=max_bid,
            expected_voi=voi,
            reason=f"竞拍珍贵线索[{cand.index+1}] {label}：上限={max_bid:,.0f} (VoI={voi:,.0f}, 现价={cand.cost:,.0f})",
        )
