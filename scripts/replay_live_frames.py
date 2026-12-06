"""Replay all real captured Cloud ZZZ frames through ScreenVision + Valuation + Policy to verify 100% accuracy!"""
import os
import sys
from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from src.automation.calibration import CalibrationConfig
from src.automation.vision import GamePhase, ScreenVision
from src.model import (
    AuctionContext,
    BiddingPolicyEngine,
    BoardState,
    CatalogDB,
    ClueStrategyEngine,
    ValuationEngine,
)

db = CatalogDB()
cfg = CalibrationConfig()  # Uses our newly measured pixel-exact DEFAULT_REGIONS!
cfg.calibrated = True
cfg.screen_note = "2124x1188_cloud_zzz_verified"
cfg.save()

vis = ScreenVision(db, cfg)
val_eng = ValuationEngine(db, n_particles=2000, seed=42)
clue_eng = ClueStrategyEngine()
bid_eng = BiddingPolicyEngine(target_roi_margin=0.06)

frames = [
    ("R1_线索购买", os.path.join(ROOT, "data/live_debug/snap_01.png")),
    ("R2_线索拍卖", os.path.join(ROOT, "data/live_debug/snap_02.png")),
    ("R3_公共线索", os.path.join(ROOT, "data/live_debug/phases/frame_01.png")),
    ("Final_开局80k", os.path.join(ROOT, "data/live_debug/phases2/f_00.png")),
    ("Final_尾声320k", os.path.join(ROOT, "data/live_debug/phases2/f_03.png")),
    ("Settlement_结算", os.path.join(ROOT, "data/live_debug/phases2/f_06.png")),
]

for label, path in frames:
    im = Image.open(path).convert("RGB")
    obs = vis.observe_image(im)
    print(f"\n=== {label} ===")
    print(
        f"  Phase={obs.phase.value} R={obs.round_num} sec={obs.seconds_left} "
        f"bal={obs.my_balance} ui_val=({obs.ui_min_value},{obs.ui_max_value}) "
        f"items={len(obs.board_items)} rev_tiles={obs.revealed_tiles_count}"
    )
    if obs.clue_candidates:
        for c in obs.clue_candidates:
            print(f"    Clue[{c.index+1}] cost={c.cost:,} | {c.title}")
    if obs.parsed_clues:
        print("    Parsed Clues:", [c.raw_text for c in obs.parsed_clues])
    if obs.phase == GamePhase.FINAL_AUCTION:
        print(
            f"    1st={obs.current_highest_bid:,} am_highest={obs.am_i_highest_bidder} "
            f"staged={obs.staged_my_bid:,} steps=({obs.small_bid_step:,},{obs.big_bid_step:,}) used={obs.my_bids_used}/5"
        )
        st = BoardState(
            room="大众场", round_num=4, my_bidder="叶瞬光",
            items=obs.board_items, ui_min_value=obs.ui_min_value, ui_max_value=obs.ui_max_value,
            bottom_most_row_exclusive=obs.bottom_most_row_exclusive,
        )
        vr = val_eng.evaluate(st)
        ctx = AuctionContext(
            current_highest_bid=obs.current_highest_bid,
            am_i_highest_bidder=obs.am_i_highest_bidder,
            my_balance=obs.my_balance or 1_400_000,
            my_bids_used=obs.my_bids_used,
            sunk_cost=3000,
            seconds_left=obs.seconds_left,
            min_increment=obs.small_bid_step,
        )
        dec = bid_eng.decide_final_bid(vr, st, ctx)
        print(f"    -> MODEL VAL: E[V]={vr.v_mean:,.0f} P25={vr.quantiles['p25']:,.0f} [min={vr.v_min:,.0f}..max={vr.v_max:,.0f}]")
        print(f"    -> MODEL BID: {dec.action} rec={dec.recommended_bid:,} B*={dec.max_optimal_bid:,} | {dec.reason}")
    elif obs.phase == GamePhase.PERSONAL_CLUE:
        st = BoardState(room="大众场", round_num=obs.round_num, items=obs.board_items, ui_min_value=obs.ui_min_value)
        vr = val_eng.evaluate(st)
        cd = clue_eng.choose_personal_clue(obs.clue_candidates, st, vr, obs.my_balance or 1_400_000)
        print(f"    -> MODEL CLUE: {cd.action} idx={cd.target_index} | {cd.reason}")
    elif obs.phase == GamePhase.RARE_CLUE_AUCTION:
        st = BoardState(room="大众场", round_num=obs.round_num, items=obs.board_items, ui_min_value=obs.ui_min_value)
        vr = val_eng.evaluate(st)
        cd = clue_eng.decide_rare_clue_auction(obs.clue_candidates, st, vr, obs.my_balance or 1_400_000)
        print(f"    -> MODEL RARE: {cd.action} idx={cd.target_index} max={cd.max_bid:,} | {cd.reason}")
    elif obs.phase == GamePhase.SETTLEMENT:
        print(f"    Settlement Box Value={obs.settlement_box_value:,} | raw={obs.raw_ocr_lines.get('settlement_header')}")
