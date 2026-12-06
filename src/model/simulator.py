"""
Realistic 4-Player Zenless Zone Zero Auction Tycoon Simulator & Backtester
==========================================================================
Generates genuine 12x10 zero-gap top-to-bottom, left-to-right packed boards
from the verified 341-item catalog, simulates 4 clue rounds + rare clue auctions +
5-bid final auction + 25% overbid refund settlement, and benchmarks our Bayesian
model against realistic opponent archetypes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from .bidding_policy import AuctionContext, BiddingPolicyEngine
from .catalog import CATEGORIES, RARITIES, CatalogDB, CatalogItem, ROOM_PROFILES
from .clue_strategy import ClueCandidate, ClueStrategyEngine
from .clues import Clue, ClueType
from .valuation import BoardItem, BoardState, ValuationEngine


@dataclass
class PackedBoard:
    room: str
    items: List[Tuple[int, int, CatalogItem]]   # (row, col, item)
    total_value: int
    total_tiles: int
    avg_vpt: float


def generate_packed_board(
    catalog: CatalogDB,
    room: str = "富豪场",
    rng: Optional[np.random.Generator] = None,
) -> PackedBoard:
    """
    Pack a 12x10 board from top-to-bottom, left-to-right with zero internal gaps
    by placing items from the real 341-item catalog weighted by room rarity priors.
    """
    if rng is None:
        rng = np.random.default_rng()
    profile = ROOM_PROFILES[room]
    R, C = profile.grid_rows, profile.grid_cols
    grid = np.zeros((R, C), dtype=bool)
    placed: List[Tuple[int, int, CatalogItem]] = []

    all_w = catalog.item_weights(catalog.items, room)
    target_fill = int(rng.integers(profile.typical_filled_tiles[0], profile.typical_filled_tiles[1] + 1))

    # Scan strictly left-to-right, top-to-bottom (row-major) for zero internal gaps
    occupied = 0
    for r in range(R):
        for c in range(C):
            if occupied >= target_fill:
                break
            if grid[r, c]:
                continue
            # Find all catalog items that fit at (r, c) without collision and within remaining target
            max_w = 0
            while c + max_w < C and not grid[r, c + max_w]:
                max_w += 1
            max_h = R - r
            rem = target_fill - occupied

            # Filter feasible shapes quickly
            feas_idx = []
            for idx, it in enumerate(catalog.items):
                if it.width <= max_w and it.height <= max_h and it.tiles <= rem + 4:
                    # Check rectangle empty
                    if not grid[r : r + it.height, c : c + it.width].any():
                        feas_idx.append(idx)
            if not feas_idx:
                continue
            pw = all_w[feas_idx]
            pw /= pw.sum()
            chosen = catalog.items[int(rng.choice(feas_idx, p=pw))]
            grid[r : r + chosen.height, c : c + chosen.width] = True
            placed.append((r, c, chosen))
            occupied += chosen.tiles
        if occupied >= target_fill:
            break

    tot_v = sum(it.price for _, _, it in placed)
    tot_t = sum(it.tiles for _, _, it in placed)
    return PackedBoard(
        room=room,
        items=placed,
        total_value=tot_v,
        total_tiles=tot_t,
        avg_vpt=tot_v / max(1, tot_t),
    )


def make_clue_from_board(board: PackedBoard, clue_type: ClueType, rng: np.random.Generator) -> Tuple[Clue, str, int]:
    """Generate a truthful clue from the ground-truth packed board. Returns (Clue, title, star_grade)."""
    items = [it for _, _, it in board.items]
    if clue_type == ClueType.AVG_VALUE_PER_TILE:
        v = round(board.avg_vpt)
        return (
            Clue(ClueType.AVG_VALUE_PER_TILE, value=float(v), tolerance=0.015, raw_text=f"所有藏品单格平均价值 {v:,}"),
            "所有藏品占据单格的平均价值",
            6,
        )
    if clue_type == ClueType.RARITY_COUNT:
        rar = str(rng.choice(["Z", "S", "A"], p=[0.45, 0.40, 0.15]))
        cnt = sum(1 for it in items if it.rarity == rar)
        return (
            Clue(ClueType.RARITY_COUNT, value=float(cnt), rarity=rar, raw_text=f"{rar}级藏品数量为{cnt}"),
            f"{rar}级藏品的总数量",
            5 if rar == "Z" else 4,
        )
    if clue_type == ClueType.RARITY_TOTAL_VALUE:
        rar = str(rng.choice(["Z", "S"], p=[0.5, 0.5]))
        tot = sum(it.price for it in items if it.rarity == rar)
        return (
            Clue(ClueType.RARITY_TOTAL_VALUE, value=float(tot), rarity=rar, raw_text=f"{rar}级藏品总价值 {tot:,}"),
            f"{rar}级藏品的总价值",
            5,
        )
    if clue_type == ClueType.CATEGORY_AVG_VALUE:
        present = sorted(set(it.category for it in items))
        cat = str(rng.choice(present))
        sub = [it.price for it in items if it.category == cat]
        avg = round(sum(sub) / len(sub))
        return (
            Clue(ClueType.CATEGORY_AVG_VALUE, value=float(avg), category=cat, raw_text=f"{cat}平均价值 {avg:,}"),
            f"{cat}的平均价值",
            4 if cat in ("音像文件", "收藏纪念") else 2,
        )
    if clue_type == ClueType.CATEGORY_TOTAL_VALUE:
        present = sorted(set(it.category for it in items))
        cat = str(rng.choice(present))
        tot = sum(it.price for it in items if it.category == cat)
        return (
            Clue(ClueType.CATEGORY_TOTAL_VALUE, value=float(tot), category=cat, raw_text=f"{cat}总价值 {tot:,}"),
            f"{cat}的总价值",
            5 if cat in ("音像文件", "收藏纪念") else 3,
        )
    if clue_type == ClueType.MAX_ITEM_VALUE:
        mx = max(it.price for it in items)
        return (
            Clue(ClueType.MAX_ITEM_VALUE, value=float(mx), raw_text=f"最高价值藏品 {mx:,}"),
            "箱内最高价值藏品的价值",
            5,
        )
    # TOTAL_TILES fallback
    return (
        Clue(ClueType.TOTAL_TILES, value=float(board.total_tiles), raw_text=f"全部藏品总占格 {board.total_tiles}"),
        "所有藏品总共占据的格子数",
        3,
    )


def simulate_tournament(
    catalog: CatalogDB,
    n_matches: int = 80,
    room: str = "富豪场",
    seed: int = 42,
) -> Dict[str, Dict[str, float]]:
    """
    Run n_matches full 4-player Auction Tycoon games comparing:
      - P0: Our BayesianOptimalModel (full catalog inference + VoI clues + 1.25x refund optimal bid)
      - P1: AggressiveGambler (Kafka-style hot-headed bidder, bids up to 1.12x noisy estimate)
      - P2: NaiveEVBidder (bids up to 0.96x noisy estimate, ignores 25% refund asymmetry & catalog laws)
      - P3: ConservativeAFKBum (buys 0 clues, only bids ultra-low floor or sits back to harvest 25% refunds)
    """
    rng = np.random.default_rng(seed)
    profile = ROOM_PROFILES[room]
    val_engine = ValuationEngine(catalog, n_particles=1200, seed=seed + 1)
    clue_engine = ClueStrategyEngine()
    bid_engine = BiddingPolicyEngine(target_roi_margin=0.06)

    names = ["BayesianOptimal(模型)", "GamblerKafka(激进赌狗)", "NaiveEV(普通均值流)", "ConservativeAFK(稳健躺平)"]
    stats = {
        nm: {
            "total_profit": 0.0,
            "wins": 0,
            "profitable_wins": 0,
            "overbid_losses": 0,
            "refund_income": 0.0,
            "clue_spent": 0.0,
        }
        for nm in names
    }

    personal_pool = [
        ClueType.RARITY_COUNT,
        ClueType.CATEGORY_AVG_VALUE,
        ClueType.CATEGORY_TOTAL_VALUE,
        ClueType.TOTAL_TILES,
        ClueType.MAX_ITEM_VALUE,
    ]
    rare_pool = [
        ClueType.AVG_VALUE_PER_TILE,
        ClueType.RARITY_TOTAL_VALUE,
        ClueType.CATEGORY_TOTAL_VALUE,
        ClueType.MAX_ITEM_VALUE,
        ClueType.RARITY_COUNT,
    ]

    for m in range(n_matches):
        board = generate_packed_board(catalog, room=room, rng=rng)
        n_items = len(board.items)
        # Base revealed board: shapes known for all items (packed silhouettes), rarities/categories revealed progressively
        revealed_rar = set()
        revealed_cat = set()
        my_clues: List[Clue] = []
        sunk = [float(profile.entry_fee)] * 4

        # Simulate 4 clue rounds
        for rnd in range(1, 5):
            # Progressive reveal (e.g. Shunguang reveals 1 category per round + public silhouette/rarity)
            cat_reveal = CATEGORIES[(m + rnd) % len(CATEGORIES)]
            for idx, (_, _, it) in enumerate(board.items):
                if it.category == cat_reveal and rnd <= 3:
                    revealed_cat.add(idx)
                if rng.random() < 0.14:
                    revealed_rar.add(idx)

            # Build current BoardState for P0
            b_items = [
                BoardItem(
                    slot_id=i,
                    row=r,
                    col=c,
                    shape=it.shape,
                    rarity=it.rarity if i in revealed_rar else None,
                    category=it.category if i in revealed_cat else None,
                )
                for i, (r, c, it) in enumerate(board.items)
            ]
            state = BoardState(
                room=room,
                round_num=rnd,
                my_bidder="叶瞬光",
                opponent_bidders=["卡芙卡", "通用", "妮可"],
                items=b_items,
                clues=list(my_clues),
                board_fully_segmented=True,
            )
            val_res = val_engine.evaluate(state)

            # Phase 1: Personal clue (3 options)
            p_cost = int(profile.starting_bid * 0.12)
            p_opts = []
            p_truths = []
            for k in range(3):
                ct = personal_pool[int(rng.integers(0, len(personal_pool)))]
                cl, title, sg = make_clue_from_board(board, ct, rng)
                p_opts.append(ClueCandidate(k, title, p_cost, sg, ct, cl.category, cl.rarity))
                p_truths.append(cl)
            p_dec = clue_engine.choose_personal_clue(
                p_opts, state, val_res, available_balance=10_000_000, clue_spent_so_far=int(sunk[0] - profile.entry_fee)
            )
            if p_dec.action == "BUY" and p_dec.target_index is not None:
                my_clues.append(p_truths[p_dec.target_index])
                sunk[0] += p_cost
                stats[names[0]]["clue_spent"] += p_cost

            # Opponents P1, P2 buy personal clues too
            sunk[1] += p_cost
            stats[names[1]]["clue_spent"] += p_cost
            if rng.random() < 0.6:
                sunk[2] += p_cost
                stats[names[2]]["clue_spent"] += p_cost

            # Phase 2: Public clue (free to all)
            pub_ct = personal_pool[int(rng.integers(0, len(personal_pool)))]
            pub_cl, _, _ = make_clue_from_board(board, pub_ct, rng)
            my_clues.append(pub_cl)

            # Phase 3: Rare clue auction (3 options; 35% chance God-Tier clue appears!)
            r_opts = []
            r_truths = []
            for k in range(3):
                if k == 0 and rng.random() < 0.35:
                    ct = ClueType.AVG_VALUE_PER_TILE
                else:
                    ct = rare_pool[int(rng.integers(1, len(rare_pool)))]
                cl, title, sg = make_clue_from_board(board, ct, rng)
                opp_clue_bid = int(rng.integers(int(profile.starting_bid * 0.12), int(profile.starting_bid * 0.42)))
                r_opts.append(ClueCandidate(k, title, opp_clue_bid, sg, ct, cl.category, cl.rarity))
                r_truths.append(cl)

            state.clues = list(my_clues)
            val_res = val_engine.evaluate(state)
            r_dec = clue_engine.decide_rare_clue_auction(
                r_opts, state, val_res, available_balance=10_000_000, clue_spent_so_far=int(sunk[0] - profile.entry_fee)
            )
            if r_dec.action in ("BID", "WAIT_BLITZ_3S") and r_dec.target_index is not None:
                win_price = min(r_dec.max_bid, r_opts[r_dec.target_index].cost + 20_000)
                my_clues.append(r_truths[r_dec.target_index])
                sunk[0] += win_price
                stats[names[0]]["clue_spent"] += win_price
            else:
                # An opponent wins a rare clue
                sunk[1] += r_opts[0].cost
                stats[names[1]]["clue_spent"] += r_opts[0].cost

        # Final Auction valuation for P0
        b_items = [
            BoardItem(
                slot_id=i, row=r, col=c, shape=it.shape,
                rarity=it.rarity if i in revealed_rar else None,
                category=it.category if i in revealed_cat else None,
            )
            for i, (r, c, it) in enumerate(board.items)
        ]
        final_state = BoardState(
            room=room, round_num=4, my_bidder="叶瞬光",
            opponent_bidders=["卡芙卡", "通用", "妮可"],
            items=b_items, clues=my_clues, board_fully_segmented=True,
        )
        final_val = val_engine.evaluate(final_state)

        # Realistic human opponents' noisy estimates & max willingness to pay
        # (Manual players reading clues by eye typically have ~25-32% estimation error!)
        true_v = float(board.total_value)
        opp_max = [
            0,  # P0 controlled dynamically by BiddingPolicyEngine
            int(max(profile.starting_bid, true_v * rng.normal(1.06, 0.30))),  # P1 Gambler (overbids!)
            int(max(profile.starting_bid, true_v * rng.normal(0.92, 0.25))),  # P2 NaiveEV
            int(max(profile.starting_bid, true_v * rng.normal(0.62, 0.16))),  # P3 AFK/Ultra-safe
        ]

        # Simulate dynamic ascending 5-bid-cap final auction over 15 time ticks
        curr_bid = 0
        curr_winner = -1
        bids_used = [0, 0, 0, 0]
        opp_history: List[Tuple[str, int]] = []
        inc = profile.min_increment

        for tick in range(15):
            secs_left = max(0.5, 30.0 - tick * 2.0)
            # Players act in randomized order each tick
            order = list(rng.permutation(4))
            any_bid = False
            for p in order:
                if p == curr_winner or bids_used[p] >= 5:
                    continue
                min_next = profile.starting_bid if curr_bid == 0 else curr_bid + inc
                if p == 0:
                    ctx = AuctionContext(
                        current_highest_bid=curr_bid,
                        am_i_highest_bidder=(curr_winner == 0),
                        my_balance=20_000_000,
                        my_bids_used=bids_used[0],
                        sunk_cost=int(sunk[0]),
                        seconds_left=secs_left,
                        opponent_bid_history=opp_history,
                    )
                    dec = bid_engine.decide_final_bid(final_val, final_state, ctx)
                    if dec.action in ("BID", "BAIT") and dec.recommended_bid >= min_next:
                        curr_bid = dec.recommended_bid
                        curr_winner = 0
                        bids_used[0] += 1
                        any_bid = True
                else:
                    if min_next <= opp_max[p]:
                        # Realistic human opponent: uses custom bid jumps toward their target
                        # (starting around 55-75% of target, then closing 40-80% of remaining gap per bid!)
                        if curr_bid == 0:
                            frac = rng.uniform(0.55, 0.78) if p == 1 else rng.uniform(0.45, 0.68)
                            prop = max(min_next, int(opp_max[p] * frac))
                        else:
                            gap = opp_max[p] - curr_bid
                            frac = rng.uniform(0.45, 0.85) if (bids_used[p] >= 3 or secs_left <= 8.0) else rng.uniform(0.25, 0.55)
                            prop = max(min_next, int(curr_bid + max(inc, gap * frac)))
                        prop = min(opp_max[p], max(min_next, (prop // inc) * inc))
                        if prop <= opp_max[p] and prop >= min_next:
                            curr_bid = prop
                            curr_winner = p
                            bids_used[p] += 1
                            opp_history.append((["叶瞬光", "卡芙卡", "通用", "妮可"][p], prop))
                            any_bid = True
            if not any_bid and secs_left <= 4.0:
                break

        # Exact Settlement with 25% Overbid Refund!
        for p in range(4):
            nm = names[p]
            if curr_winner == -1:
                # Unsold: everyone loses sunk cost
                stats[nm]["total_profit"] -= sunk[p]
            elif p == curr_winner:
                net = true_v - curr_bid - sunk[p]
                stats[nm]["total_profit"] += net
                stats[nm]["wins"] += 1
                if true_v >= curr_bid:
                    stats[nm]["profitable_wins"] += 1
                else:
                    stats[nm]["overbid_losses"] += 1
            else:
                refund = 0.25 * max(0.0, curr_bid - true_v)
                stats[nm]["refund_income"] += refund
                stats[nm]["total_profit"] += refund - sunk[p]

    # Summarize per-match averages
    summary = {}
    for nm, d in stats.items():
        summary[nm] = {
            "matches": n_matches,
            "avg_profit_per_match": round(d["total_profit"] / n_matches, 1),
            "total_profit": round(d["total_profit"], 1),
            "wins": d["wins"],
            "win_rate": round(d["wins"] / n_matches, 3),
            "win_profit_accuracy": round(d["profitable_wins"] / max(1, d["wins"]), 3),
            "overbid_losses": d["overbid_losses"],
            "avg_refund_per_match": round(d["refund_income"] / n_matches, 1),
            "avg_clue_cost": round(d["clue_spent"] / n_matches, 1),
        }
    return summary


if __name__ == "__main__":
    db = CatalogDB()
    for room in ("大众场", "新贵场", "富豪场"):
        print(f"\n================ BACKTEST: {room} (80 Matches) ================")
        res = simulate_tournament(db, n_matches=80, room=room, seed=2026)
        for nm, s in res.items():
            print(
                f"  {nm:<24s} | 场均净利: {s['avg_profit_per_match']:>+10,.0f} | "
                f"中标: {s['wins']:2d} ({s['win_rate']:4.0%}) | "
                f"中标胜率: {s['win_profit_accuracy']:4.0%} | 溢价翻车: {s['overbid_losses']:2d} | "
                f"场均吃返还: +{s['avg_refund_per_match']:>8,.0f} | 线索费: -{s['avg_clue_cost']:>7,.0f}"
            )
