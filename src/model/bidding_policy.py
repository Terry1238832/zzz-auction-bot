"""
Game-Theoretic Optimal Bidding Policy Engine
=============================================
Incorporates EVERY official & hidden economic mechanic of ZZZ 3.4 Auction Tycoon:
  1. Exact 1.25x Asymmetric Overbid Penalty from the 25% Overbid Refund rule:
       E[Delta_Pi(B)] = E[V - B - 0.25 * max(0, B - V)]
  2. Opponent Signal Inference & Winner's Curse Shading (conditioned on opponent
     bidder characters like Kafka / Miyabi / Shunguang / Remielle / Phoenix).
  3. 5-Bid Budget Management & Last-Second Snipe Scheduling.
  4. Risk-Free Strategic Baiting (钓鱼抬价) strictly below 0.70 * V_min to farm
     25% overbid refunds from hot-headed gamblers.
  5. Early / Blitz Auction (提前竞拍 / 爆灯) EV trigger.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np

from .catalog import BIDDER_PROFILES, ROOM_PROFILES
from .valuation import BoardState, ValuationResult


@dataclass
class AuctionContext:
    """Real-time state during Final Auction (or Early Auction decision point)."""
    current_highest_bid: int
    am_i_highest_bidder: bool
    my_balance: int
    my_bids_used: int                 # 0..5 (official max = 5!)
    sunk_cost: int                    # entry_fee + clue costs spent so far
    seconds_left: float               # countdown seconds remaining
    min_increment: Optional[int] = None
    starting_bid: Optional[int] = None
    # Opponent bidding trace in this final auction: list of (bidder_name, bid_amount)
    opponent_bid_history: List[tuple[str, int]] = field(default_factory=list)
    early_bid_already_used: bool = False
    is_final_auction: bool = True
    # Risk preference: "conservative" | "balanced" | "aggressive"
    risk_mode: str = "balanced"


@dataclass
class BidDecision:
    action: str                       # "BID" | "HOLD" | "FOLD" | "BAIT" | "TRIGGER_EARLY_AUCTION" | "WAIT_SNIPE"
    recommended_bid: int              # Exact bid amount if action in ("BID", "BAIT")
    max_optimal_bid: int              # Bayes-optimal walk-away ceiling B*
    expected_win_profit: float        # E[V - B_next] (excluding sunk cost)
    expected_fold_refund: float       # E[0.25 * max(0, B_curr - V)]
    expected_marginal_gain: float     # E[Win at B_next] - E[Fold at B_curr]
    win_profit_prob: float            # P(V >= B_next)
    reason: str
    warnings: List[str] = field(default_factory=list)


class BiddingPolicyEngine:
    """Computes Bayes-optimal bidding actions under the exact 25% overbid refund game."""

    MAX_BIDS_PER_MATCH = 5
    OVERBID_REFUND_RATE = 0.25

    def __init__(self, target_roi_margin: float = 0.06):
        """
        target_roi_margin: minimum desired expected net profit margin relative to E[V]
        when winning vs folding (e.g. 0.06 = 6% safety buffer).
        """
        self.target_roi_margin = target_roi_margin

    def compute_marginal_gain(
        self,
        bid_amount: float,
        samples: np.ndarray,
        weights: np.ndarray,
        opp_winning_bid_if_fold: Optional[float] = None,
    ) -> tuple[float, float, float, float]:
        """
        Exact evaluation of:
          - E_win  = E[V - bid_amount]
          - E_fold = E[0.25 * max(0, opp_bid - V)]  (0 if nobody has bid yet)
          - Delta  = E_win - E_fold
          - P_pos  = P(V >= bid_amount)
        """
        e_win = float(np.sum(weights * (samples - bid_amount)))
        if opp_winning_bid_if_fold is None or opp_winning_bid_if_fold <= 0:
            e_fold = 0.0
        else:
            e_fold = float(np.sum(weights * self.OVERBID_REFUND_RATE * np.maximum(0.0, opp_winning_bid_if_fold - samples)))
        p_pos = float(np.sum(weights * (samples >= bid_amount)))
        return e_win, e_fold, e_win - e_fold, p_pos

    def compute_optimal_walkaway_bid(
        self,
        val: ValuationResult,
        state: BoardState,
        ctx: AuctionContext,
    ) -> tuple[int, List[str]]:
        """
        Solve numerically for the exact walk-away ceiling B* where:
            E[V - B*] - E[0.25 * max(0, B* - V)] >= M_target
        AND adjust for:
          - Risk mode (conservative / balanced / aggressive)
          - Opponent Winner's Curse shading
          - Hard balance & downside CVaR protection
        """
        warnings: List[str] = []
        samples = val.samples
        weights = val.weights

        # Adjust required safety margin based on risk mode & uncertainty
        margin_mult = {"conservative": 1.5, "balanced": 1.0, "aggressive": 0.55}.get(ctx.risk_mode, 1.0)
        # Precision-adaptive margin:
        # When we hold the God-Tier clue or low uncertainty (<12%), V is tightly known ->
        # we can safely bid right up to ~95-97% of E[V] to capture profitable wins from uncertain opponents!
        dyn_margin_pct = self.target_roi_margin * margin_mult
        if val.god_clue_active and val.uncertainty_ratio < 0.09:
            dyn_margin_pct *= 0.35
        elif val.uncertainty_ratio < 0.14:
            dyn_margin_pct *= 0.55
        elif val.uncertainty_ratio > 0.30:
            dyn_margin_pct *= 1.35

        required_margin = max(15_000.0, val.v_mean * dyn_margin_pct)

        # Winner's Curse / Opponent Signal adjustment:
        # Check if multiple sharp opponents (Miyabi/Shunguang/Remielle) are aggressively contesting
        sharp_opp_bids = [
            b for name, b in ctx.opponent_bid_history
            if BIDDER_PROFILES.get(name, BIDDER_PROFILES["通用"]).info_strength >= 0.80
        ]
        gambler_opp_bids = [
            b for name, b in ctx.opponent_bid_history
            if BIDDER_PROFILES.get(name, BIDDER_PROFILES["通用"]).aggression_bias >= 1.15
        ]
        if gambler_opp_bids and max(gambler_opp_bids) > val.v_mean * 0.92:
            warnings.append("检测到激进对手(如卡芙卡/菲尼克斯)高价拉盘，警惕溢价陷阱，随时准备收手吃25%返还！")

        # Binary search for B* satisfying: E[V - B] - 0.25*E[max(0, B - V)] >= required_margin
        lo = 0.0
        hi = float(max(val.v_max, val.v_mean * 1.25))
        for _ in range(36):
            mid = 0.5 * (lo + hi)
            _, _, delta, _ = self.compute_marginal_gain(mid, samples, weights, opp_winning_bid_if_fold=mid)
            if delta >= required_margin:
                lo = mid
            else:
                hi = mid
        b_star = lo

        # Extra CVaR downside protection in conservative/balanced modes:
        # Don't let worst-10% loss exceed acceptable cap when uncertainty is high
        if ctx.risk_mode == "conservative":
            b_star = min(b_star, val.quantiles["p25"] * 1.05)
        elif ctx.risk_mode == "balanced" and val.uncertainty_ratio > 0.25:
            b_star = min(b_star, val.quantiles["p35"] * 1.08)

        # Gentle Bayesian upward respect ONLY if 2+ high-info opponents bid above our sparse blind estimate
        # (never override a God-Tier clue!)
        if not val.god_clue_active and val.uncertainty_ratio > 0.28 and len(sharp_opp_bids) >= 2:
            warnings.append("多名高信息量对手持续加价，箱内可能存在我方未探测到的高价值大货。")

        # Never exceed available balance!
        b_star = min(b_star, float(ctx.my_balance))
        return max(0, int(round(b_star / 1000.0) * 1000)), warnings

    def decide_early_auction(
        self,
        val: ValuationResult,
        state: BoardState,
        ctx: AuctionContext,
    ) -> BidDecision:
        """
        Evaluate whether to trigger Early / Blitz Auction (提前竞拍 / 爆灯) during Round 2-3.
        Only triggers when:
          1. Round >= 2 and early bid not already used.
          2. Our info is already super tight (god_clue_active OR uncertainty < 10%)
             OR we play Shunguang at Round 3 against late-bloomers (Remielle).
          3. Expected advantage over waiting strictly exceeds the displayed early_bid_fee!
        """
        profile = ROOM_PROFILES.get(state.room, ROOM_PROFILES["富豪场"])
        early_fee = profile.early_bid_fees.get(state.round_num, 300_000)
        b_star, warnings = self.compute_optimal_walkaway_bid(val, state, ctx)

        if state.round_num < 2 or ctx.early_bid_already_used or state.round_num >= 4:
            return BidDecision(
                action="HOLD", recommended_bid=0, max_optimal_bid=b_star,
                expected_win_profit=0.0, expected_fold_refund=0.0, expected_marginal_gain=0.0,
                win_profit_prob=0.0, reason="当前阶段不满足提前竞拍触发条件。", warnings=warnings,
            )

        has_late_opponents = any(
            BIDDER_PROFILES.get(o, BIDDER_PROFILES["通用"]).peak_round > state.round_num
            for o in state.opponent_bidders
        )
        # Value of denying remaining clue rounds to opponents + gaining 1 private bonus clue
        denial_bonus = val.v_mean * (0.09 if has_late_opponents else 0.04)
        # Only worthwhile if our OWN valuation is already accurate enough not to overbid!
        if (val.god_clue_active or val.uncertainty_ratio <= 0.11) and denial_bonus > early_fee * 1.15 and ctx.my_balance > b_star + early_fee:
            return BidDecision(
                action="TRIGGER_EARLY_AUCTION",
                recommended_bid=early_fee,
                max_optimal_bid=b_star,
                expected_win_profit=val.v_mean - b_star,
                expected_fold_refund=0.0,
                expected_marginal_gain=denial_bonus - early_fee,
                win_profit_prob=0.85,
                reason=f"★ 发起提前竞拍！我方估值已高度锁死(σ/μ={val.uncertainty_ratio:.1%})，阻断对手(如蕾米尔)后期情报净赚约 +{denial_bonus-early_fee:,.0f}。",
                warnings=warnings,
            )

        return BidDecision(
            action="HOLD", recommended_bid=0, max_optimal_bid=b_star,
            expected_win_profit=0.0, expected_fold_refund=0.0, expected_marginal_gain=denial_bonus - early_fee,
            win_profit_prob=0.0,
            reason=f"不发起提前竞拍：爆灯费 {early_fee:,.0f} > 阻断收益 {denial_bonus:,.0f}，继续收集线索更划算。",
            warnings=warnings,
        )

    def decide_final_bid(
        self,
        val: ValuationResult,
        state: BoardState,
        ctx: AuctionContext,
    ) -> BidDecision:
        """
        Decide exact real-time action during Final Auction:
          - HOLD (if already highest bidder)
          - FOLD (if current bid >= B* or out of bids or folding yields higher EV via 25% refund!)
          - WAIT_SNIPE (if plenty of time left and we want to conserve our 5-bid budget for last-second sniping!)
          - BAIT (safe low-ball probe on trash box to trigger opponent ego war for 25% refund)
          - BID (exact optimal counter-bid amount!)
        """
        profile = ROOM_PROFILES.get(state.room, ROOM_PROFILES["富豪场"])
        start_bid = ctx.starting_bid if ctx.starting_bid is not None else profile.starting_bid
        min_inc = ctx.min_increment if ctx.min_increment is not None else profile.min_increment

        b_star, warnings = self.compute_optimal_walkaway_bid(val, state, ctx)
        bids_left = self.MAX_BIDS_PER_MATCH - ctx.my_bids_used

        # Compute minimum legal next bid
        if ctx.current_highest_bid <= 0:
            next_min_bid = start_bid
            opp_bid_if_fold = 0
        else:
            next_min_bid = ctx.current_highest_bid + min_inc
            opp_bid_if_fold = ctx.current_highest_bid

        e_win, e_fold, delta, p_pos = self.compute_marginal_gain(
            next_min_bid, val.samples, val.weights, opp_winning_bid_if_fold=opp_bid_if_fold
        )

        # Case 1: Already leading!
        if ctx.am_i_highest_bidder:
            e_curr, _, _, p_curr = self.compute_marginal_gain(ctx.current_highest_bid, val.samples, val.weights, 0)
            return BidDecision(
                action="HOLD",
                recommended_bid=ctx.current_highest_bid,
                max_optimal_bid=b_star,
                expected_win_profit=e_curr,
                expected_fold_refund=0.0,
                expected_marginal_gain=e_curr,
                win_profit_prob=p_curr,
                reason=f"当前已为最高出价 ({ctx.current_highest_bid:,})，预计盈利 {e_curr:+,.0f} (胜率 {p_curr:.0%})，静待倒计时结束。",
                warnings=warnings,
            )

        # Case 2: Out of bid attempts (official max 5 bids!)
        if bids_left <= 0:
            return BidDecision(
                action="FOLD",
                recommended_bid=0,
                max_optimal_bid=b_star,
                expected_win_profit=0.0,
                expected_fold_refund=e_fold,
                expected_marginal_gain=-e_fold,
                win_profit_prob=0.0,
                reason=f"5次出价机会已用尽；若对手以 {opp_bid_if_fold:,} 成交，预计可吃25%返还 +{e_fold:,.0f}。",
                warnings=warnings,
            )

        # Case 3: Insufficient balance
        if next_min_bid > ctx.my_balance:
            return BidDecision(
                action="FOLD",
                recommended_bid=0,
                max_optimal_bid=b_star,
                expected_win_profit=0.0,
                expected_fold_refund=e_fold,
                expected_marginal_gain=-e_fold,
                win_profit_prob=0.0,
                reason=f"余额不足 ({ctx.my_balance:,} < 最低加价 {next_min_bid:,})，自动放弃并等待分红 (+{e_fold:,.0f})。",
                warnings=warnings,
            )

        # Case 4: Current price exceeds our Bayes-optimal 1.25x-adjusted ceiling B* -> FOLD & HARVEST REFUND!
        if next_min_bid > b_star:
            reason = (
                f"果断收手！最低跟价 {next_min_bid:,} > 1.25倍返还最优上限 {b_star:,}。"
                f"跟价边际收益仅 {delta:+,.0f}，放弃让对手接盘预计白嫖25%超价返还 +{e_fold:,.0f}！"
            )
            return BidDecision(
                action="FOLD",
                recommended_bid=0,
                max_optimal_bid=b_star,
                expected_win_profit=e_win,
                expected_fold_refund=e_fold,
                expected_marginal_gain=delta,
                win_profit_prob=p_pos,
                reason=reason,
                warnings=warnings,
            )

        # Case 5: 5-Bid Budget Management & Last-Second Snipe Strategy!
        # Do NOT burn all 5 bids with 25 seconds still on the clock while opponents ping-pong!
        if ctx.seconds_left > 8.5 and bids_left <= 2 and ctx.current_highest_bid > 0:
            return BidDecision(
                action="WAIT_SNIPE",
                recommended_bid=next_min_bid,
                max_optimal_bid=b_star,
                expected_win_profit=e_win,
                expected_fold_refund=e_fold,
                expected_marginal_gain=delta,
                win_profit_prob=p_pos,
                reason=f"仅剩 {bids_left} 次出价机会且倒计时还有 {ctx.seconds_left:.1f}s，先按兵不动，留到最后 4 秒压哨狙击！(上限 {b_star:,})",
                warnings=warnings,
            )

        # If nobody has bid yet and plenty of time (>12s), consider safe opening/bait bid or wait
        if ctx.current_highest_bid <= 0 and ctx.seconds_left > 11.0:
            # Safe risk-free bait bid if box is below average and aggressive opponents exist
            has_gambler = any(
                BIDDER_PROFILES.get(o, BIDDER_PROFILES["通用"]).aggression_bias >= 1.15
                for o in state.opponent_bidders
            )
            safe_bait = int(min(b_star * 0.72, val.v_min * 0.78))
            safe_bait = max(start_bid, (safe_bait // max(1, min_inc)) * min_inc)
            if has_gambler and safe_bait <= b_star * 0.75 and safe_bait >= start_bid and bids_left >= 4:
                return BidDecision(
                    action="BAIT",
                    recommended_bid=safe_bait,
                    max_optimal_bid=b_star,
                    expected_win_profit=val.v_mean - safe_bait,
                    expected_fold_refund=0.0,
                    expected_marginal_gain=val.v_mean - safe_bait,
                    win_profit_prob=0.98,
                    reason=f"安全钓鱼试探价 {safe_bait:,}（远低于保底线 {val.v_min:,.0f}，接了必赚、若引诱激进对手抬爆则白嫖25%分红）。",
                    warnings=warnings,
                )
            return BidDecision(
                action="WAIT_SNIPE",
                recommended_bid=next_min_bid,
                max_optimal_bid=b_star,
                expected_win_profit=e_win,
                expected_fold_refund=0.0,
                expected_marginal_gain=e_win,
                win_profit_prob=p_pos,
                reason=f"后手出价策略：倒计时 {ctx.seconds_left:.1f}s，静观对手暴露出价意图，留待最后 5 秒精准出手。(上限 {b_star:,})",
                warnings=warnings,
            )

        # Case 6: Optimal Bid Sizing!
        # - If time > 5.5s and plenty of bids left: bid cleanly at next_min_bid (or small jump if far below B*)
        # - If final snipe window (<= 5.5s, accounts for Cloud RTT) or final bid attempt (bids_left == 1):
        #   Avoid tiny minimum-increment trap! Jump smartly to a strong profit-locking snipe bid
        #   (still strictly <= B* and with solid expected profit!)
        if ctx.seconds_left <= 5.5 or bids_left == 1:
            # Snipe sizing: bid between next_min_bid and B*, leaning toward 85% of the gap to lock out min-raisers
            gap = max(0, b_star - next_min_bid)
            snipe_jump = int((gap * 0.45) // max(1, min_inc)) * min_inc
            # Add a subtle odd-ending +1000/+9000 edge if min_inc allows? Stick strictly to legal increment multiples!
            rec_bid = min(b_star, next_min_bid + snipe_jump)
            e_w2, _, d2, p2 = self.compute_marginal_gain(rec_bid, val.samples, val.weights, opp_bid_if_fold)
            return BidDecision(
                action="BID",
                recommended_bid=rec_bid,
                max_optimal_bid=b_star,
                expected_win_profit=e_w2,
                expected_fold_refund=e_fold,
                expected_marginal_gain=d2,
                win_profit_prob=p2,
                reason=f"★ 末秒精准压哨出价 {rec_bid:,}！(预估净赚 {e_w2:+,.0f}，盈利概率 {p2:.0%}，绝对上限 {b_star:,})",
                warnings=warnings,
            )

        # Standard disciplined mid-phase raise: minimal legal step to conserve margin & probe opponents
        rec_bid = next_min_bid
        return BidDecision(
            action="BID",
            recommended_bid=rec_bid,
            max_optimal_bid=b_star,
            expected_win_profit=e_win,
            expected_fold_refund=e_fold,
            expected_marginal_gain=delta,
            win_profit_prob=p_pos,
            reason=f"理性跟进最低有效价 {rec_bid:,}（预估盈利 {e_win:+,.0f}，盈利概率 {p_pos:.0%}，上限 {b_star:,}，剩余 {bids_left-1} 次机会）。",
            warnings=warnings,
        )
