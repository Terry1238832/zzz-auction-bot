import os
import sys
import numpy as np
import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.model import (
    AuctionContext,
    BiddingPolicyEngine,
    BoardItem,
    BoardState,
    CatalogDB,
    Clue,
    ClueCandidate,
    ClueStrategyEngine,
    ClueType,
    DashedSlot,
    GridPackingSolver,
    ROOM_PROFILES,
    ValuationEngine,
    classify_clue_question,
    parse_clue_text,
)
from src.model.grid_packing import PlacedRect
from src.model.simulator import generate_packed_board, simulate_tournament


@pytest.fixture(scope="module")
def catalog():
    return CatalogDB()


def test_catalog_integrity_and_hidden_laws(catalog: CatalogDB):
    assert len(catalog.items) == 341
    # Hidden Law 1: 4x3 and 3x4 are 100% Z or S (zero A/B/C!)
    big_12 = catalog.filter_items(shapes=["4x3", "3x4"])
    assert len(big_12) == 9
    assert all(it.rarity in ("Z", "S") for it in big_12)
    assert all(it.price >= 980_000 for it in catalog.filter_items(shapes=["3x4"]))

    # Hidden Law 2: 3x3 has ZERO Z-rank items
    assert len(catalog.filter_items(shapes=["3x3"], rarities=["Z"])) == 0

    # Hidden Law 3: 工业物资 has ZERO Z-rank; 收藏纪念 has ZERO B/C-rank
    assert len(catalog.filter_items(categories=["工业物资"], rarities=["Z"])) == 0
    assert len(catalog.filter_items(categories=["收藏纪念"], rarities=["B", "C"])) == 0

    # Hidden Law 4: Only two 200k Z-rank assassins (2x1 & 1x2 战术装备)
    z_assassins = [it for it in catalog.by_rarity["Z"] if it.price < 850_000]
    assert len(z_assassins) == 2
    assert all(it.category == "战术装备" and it.price == 200_000 for it in z_assassins)


def test_clue_parser_chinese_and_english():
    c1 = parse_clue_text("所有藏品占据单格的平均价值为 38,500")
    assert c1 is not None and c1.clue_type == ClueType.AVG_VALUE_PER_TILE and c1.value == 38500.0

    c2 = parse_clue_text("The average value per occupied tile of all items is 28,339")
    assert c2 is not None and c2.clue_type == ClueType.AVG_VALUE_PER_TILE and c2.value == 28339.0

    c3 = parse_clue_text("Z=2")
    assert c3 is not None and c3.clue_type == ClueType.RARITY_COUNT and c3.rarity == "Z" and c3.value == 2.0

    c4 = parse_clue_text("音像文件平均价值 150w")
    assert c4 is not None and c4.clue_type == ClueType.CATEGORY_AVG_VALUE and c4.category == "音像文件" and c4.value == 1_500_000.0

    c5 = parse_clue_text("估值区间 280w-620w")
    assert c5 is not None and c5.clue_type == ClueType.TOTAL_VALUE_BOUND and c5.value == 2_800_000.0 and c5.value_max == 6_200_000.0


def test_dashed_border_packing_deduction():
    solver = GridPackingSolver(rows=12, cols=10)
    # Dashed anchor at col=9 (right wall!) -> width MUST be 1!
    shapes = solver.deduce_dashed_shapes(DashedSlot(row=0, col=9))
    assert set(shapes) == {"1x1", "1x2"}

    # Dashed anchor at (0, 2) blocked on right by known rect at (0, 3) -> width MUST be 1!
    shapes2 = solver.deduce_dashed_shapes(
        DashedSlot(row=0, col=2),
        known_rects=[PlacedRect(row=0, col=3, w=2, h=2)],
    )
    assert set(shapes2) == {"1x1", "1x2"}


def test_god_tier_clue_valuation_precision(catalog: CatalogDB):
    rng = np.random.default_rng(7)
    board = generate_packed_board(catalog, room="富豪场", rng=rng)
    b_items = [BoardItem(slot_id=i, row=r, col=c, shape=it.shape) for i, (r, c, it) in enumerate(board.items)]

    # Without God-Tier clue
    eng = ValuationEngine(catalog, n_particles=2500, seed=11)
    res_blind = eng.evaluate(BoardState(room="富豪场", items=b_items, board_fully_segmented=True))

    # With God-Tier avg value per tile clue
    god_clue = Clue(ClueType.AVG_VALUE_PER_TILE, value=board.avg_vpt, tolerance=0.015)
    res_god = eng.evaluate(BoardState(room="富豪场", items=b_items, clues=[god_clue], board_fully_segmented=True))

    err_pct = abs(res_god.v_mean - board.total_value) / board.total_value
    assert err_pct < 0.08, f"God-tier valuation error too high: {err_pct:.2%}"
    assert res_god.v_std < res_blind.v_std * 0.50


def test_125x_asymmetric_overbid_refund_shading(catalog: CatalogDB):
    # With symmetric normal distribution N(4M, 800k^2), 25% refund rule forces optimal B* well below mean!
    rng = np.random.default_rng(123)
    samples = rng.normal(4_000_000, 800_000, size=5000)
    weights = np.ones(5000) / 5000.0
    pol = BiddingPolicyEngine(target_roi_margin=0.05)

    e_win, e_fold, delta, _ = pol.compute_marginal_gain(4_000_000, samples, weights, opp_winning_bid_if_fold=4_000_000)
    # At B = E[V], E_win ≈ 0, but E_fold > 0, so Delta MUST be strictly negative!
    assert abs(e_win) < 40_000
    assert e_fold > 60_000
    assert delta < -60_000


def test_clue_voi_ranks_god_tier_first(catalog: CatalogDB):
    eng_v = ValuationEngine(catalog, n_particles=1000, seed=5)
    st = BoardState(room="富豪场", round_num=2)
    val = eng_v.evaluate(st)
    cs = ClueStrategyEngine()
    cands = [
        ClueCandidate(0, "工业物资的数量", 80_000, star_grade=2),
        ClueCandidate(1, "所有藏品占据单格的平均价值", 120_000, star_grade=6, clue_type_hint=ClueType.AVG_VALUE_PER_TILE),
        ClueCandidate(2, "占据4格的藏品数量", 90_000, star_grade=3),
    ]
    dec = cs.decide_rare_clue_auction(cands, st, val, available_balance=5_000_000)
    assert dec.target_index == 1
    assert dec.action in ("BID", "WAIT_BLITZ_3S")


def test_simulator_model_beats_opponents(catalog: CatalogDB):
    res = simulate_tournament(catalog, n_matches=80, room="富豪场", seed=2026)
    model_avg = res["BayesianOptimal(模型)"]["avg_profit_per_match"]
    gambler_avg = res["GamblerKafka(激进赌狗)"]["avg_profit_per_match"]
    naive_avg = res["NaiveEV(普通均值流)"]["avg_profit_per_match"]
    afk_avg = res["ConservativeAFK(稳健躺平)"]["avg_profit_per_match"]
    assert model_avg > gambler_avg
    assert model_avg > naive_avg
    assert model_avg > afk_avg
    assert model_avg > 0


def test_clue_parser_rejects_visual_reveals_and_classifies_questions():
    # Regression for live bug: visual reveal with '最高价值' + '1件' MUST NOT parse as MAX_ITEM_VALUE=1!
    assert parse_clue_text("随机显示1件最高价值藏品的品类。") is None
    assert parse_clue_text("随机显示2件A级藏品的轮廓。") is None
    assert parse_clue_text("随机显示3件音像文件类藏品的品质。") is None
    assert parse_clue_text("随机1件最高品质藏品的占格数为6格。") is None
    assert parse_clue_text("本场藏品的最高品质为？") is None
    assert parse_clue_text("所有C级藏品的总数量为?件。") is None

    # OCR typo '极' -> '级' still parses cleanly
    c_ocr = parse_clue_text("所有A极藏品的平均单件价值为25,625。")
    assert c_ocr is not None and c_ocr.clue_type == ClueType.RARITY_AVG_VALUE and c_ocr.rarity == "A" and c_ocr.value == 25625.0

    # CloudGame OCR comma->dot glitch ('3,840.000' -> 3,840,000, '1.250,000' -> 1,250,000, '48.500' -> 48,500)
    c_dot1 = parse_clue_text("收纪念类藏品的总价值为3,840.000。")
    assert c_dot1 is not None and c_dot1.clue_type == ClueType.CATEGORY_TOTAL_VALUE and c_dot1.category == "收藏纪念" and c_dot1.value == 3_840_000.0
    c_dot2 = parse_clue_text("所有S级藏品的总价值为1.250,000。")
    assert c_dot2 is not None and c_dot2.clue_type == ClueType.RARITY_TOTAL_VALUE and c_dot2.rarity == "S" and c_dot2.value == 1_250_000.0
    c_dot3 = parse_clue_text("所有藏品占据单格的平均价值为48.500。")
    assert c_dot3 is not None and c_dot3.clue_type == ClueType.AVG_VALUE_PER_TILE and c_dot3.value == 48_500.0

    # Regression for live #192 bug: "所有A级藏品的总数量为13件" OCR-mangled as "所有我藏品的总数量为13件"
    # MUST NOT parse as TOTAL_ITEMS=13 (which crushed a 7.3M box down to 2.06M)!
    assert parse_clue_text("所有我藏品的总数量为13件。") is None
    assert parse_clue_text("所有我藏品的总占格数为27格。") is None

    # Question classifier extracts exact hints from '?' templates
    t1, cat1, rar1 = classify_clue_question("所有Z级藏品的总价值为？")
    assert t1 == ClueType.RARITY_TOTAL_VALUE and rar1 == "Z" and cat1 is None
    t2, cat2, rar2 = classify_clue_question("本场藏品的最高品质为？")
    assert t2 == ClueType.MAX_RARITY and rar2 is None
    t3, cat3, rar3 = classify_clue_question("随机1件最高品质藏品的占格数为?格。")
    assert t3 == ClueType.UNKNOWN


def test_clue_strategy_avoids_single_item_tile_trap_and_caps_budget(catalog: CatalogDB):
    eng_v = ValuationEngine(catalog, n_particles=1000, seed=5)
    st = BoardState(room="大众场", round_num=2)
    val = eng_v.evaluate(st)
    cs = ClueStrategyEngine()

    trap_cand = ClueCandidate(0, "随机1件最高品质藏品的占格数为?格。", 700)
    vr_trap, _ = cs.classify_candidate_power(trap_cand, st, val)
    assert vr_trap <= 0.10, f"Single-item tile trivia should be low value, got {vr_trap}"

    z_cand = ClueCandidate(1, "所有Z级藏品的总价值为？", 50_000, rarity_hint="Z")
    vr_z, _ = cs.classify_candidate_power(z_cand, BoardState(room="富豪场", round_num=2), val)
    assert vr_z >= 0.50

    dec = cs.decide_rare_clue_auction(
        [ClueCandidate(0, "本场藏品的最高品质为？", 600, clue_type_hint=ClueType.MAX_RARITY)],
        st, val, available_balance=1_500_000, clue_spent_so_far=2_000,
    )
    ordinary_budget = int(ROOM_PROFILES["大众场"].typical_value_mean * 0.014)
    assert dec.max_bid <= max(0, ordinary_budget - 2_000)


def test_partial_board_bottom_row_never_caps_total_tiles():
    solver = GridPackingSolver(rows=10, cols=12)
    # Only 2 items revealed in rows 0..3 -> must NOT cap t_max at 48!
    t_min, t_max, t_hat = solver.estimate_occupied_tiles(
        known_rects=[PlacedRect(0, 0, 2, 2), PlacedRect(2, 1, 2, 2)],
        bottom_most_row_exclusive=4,
        room_default_range=(92, 110),
        board_fully_segmented=False,
    )
    assert t_min >= 92 and t_max >= 110 and t_hat >= 100.0


def test_room_priors_aligned_and_god_clue_preserves_ess(catalog: CatalogDB):
    for rname, lo, hi in [("大众场", 240_000, 295_000), ("新贵场", 1_650_000, 2_100_000), ("富豪场", 5_100_000, 6_300_000)]:
        prof = ROOM_PROFILES[rname]
        exp_item = 0.0
        for r, rw in prof.rarity_weights.items():
            pool = catalog.by_rarity[r]
            w = catalog.item_weights(pool, rname)
            exp_item += rw * float(np.sum(w * np.array([it.price for it in pool])))
        est_36 = 36.0 * exp_item
        assert lo <= est_36 <= hi, f"{rname} 36-item expectation {est_36:,.0f} outside [{lo:,}, {hi:,}]"

    # God-Tier clue on partial board should NOT suffer ESS collapse from unrelated clues
    eng = ValuationEngine(catalog, n_particles=1200, seed=19)
    st = BoardState(
        room="大众场",
        round_num=4,
        clues=[
            Clue(ClueType.AVG_VALUE_PER_TILE, value=2800.0, tolerance=0.015),
            Clue(ClueType.RARITY_TOTAL_VALUE, value=75000.0, rarity="B"),
        ],
        board_fully_segmented=False,
    )
    res = eng.evaluate(st)
    assert res.god_clue_active and res.effective_sample_size > 800.0


def test_zero_bid_leader_and_round4_vs_early_blitz(catalog: CatalogDB):
    eng = ValuationEngine(catalog, n_particles=1500, seed=7)
    pol = BiddingPolicyEngine(target_roi_margin=0.06)
    items = (
        [BoardItem(slot_id=i, shape="2x2", rarity="A") for i in range(1, 5)]
        + [BoardItem(slot_id=i, shape="2x1", rarity="B") for i in range(5, 17)]
        + [BoardItem(slot_id=i, shape="1x2", rarity="C") for i in range(17, 33)]
    )
    st_r1 = BoardState(room="大众场", round_num=1, items=items)
    st_r4 = BoardState(room="大众场", round_num=4, items=items)
    val = eng.evaluate(st_r4)

    # Zero-bid am_i_highest_bidder must NOT HOLD at 0
    dec0 = pol.decide_final_bid(
        val, st_r4,
        AuctionContext(current_highest_bid=0, am_i_highest_bidder=True, my_balance=1_500_000, my_bids_used=0, sunk_cost=0, seconds_left=25.0),
    )
    assert dec0.action != "HOLD"

    # Normal Round 4 B* must be strictly higher than Round 1 Early-Blitz shaded B*
    b1, _ = pol.compute_optimal_walkaway_bid(
        val, st_r1,
        AuctionContext(current_highest_bid=200_000, am_i_highest_bidder=False, my_balance=1_500_000, my_bids_used=0, sunk_cost=0, seconds_left=8.0, min_increment=20_000),
    )
    b4, _ = pol.compute_optimal_walkaway_bid(
        val, st_r4,
        AuctionContext(current_highest_bid=200_000, am_i_highest_bidder=False, my_balance=1_500_000, my_bids_used=0, sunk_cost=0, seconds_left=8.0, min_increment=20_000),
    )
    assert b4 > b1, f"Round 4 B* ({b4}) should exceed Round 1 early-blitz B* ({b1})"


def test_god_clue_per_tile_junjia_and_fuhao_rare_bid(catalog: CatalogDB):
    # Live ZZZ 3.4 phrasing & common OCR typos for God Clue ("所有藏品占每格的均价为?")
    for q in (
        "所有藏品占每格的均价为?",
        "所有藏品占每格的均价为？",
        "所有藏品占每隔的均价为?",
        "所有藏品每格均价为?",
        "所有藏品占格的均价为?",
    ):
        ct, cat, rar = classify_clue_question(q)
        assert ct == ClueType.AVG_VALUE_PER_TILE and cat is None and rar is None, f"Failed on {q}: {(ct, cat, rar)}"

    cl = parse_clue_text("所有藏品占每格的均价为62,500。")
    assert cl is not None and cl.clue_type == ClueType.AVG_VALUE_PER_TILE and cl.value == 62500.0
    cl_typo = parse_clue_text("所有藏品占每隔的均价为58.400。")
    assert cl_typo is not None and cl_typo.clue_type == ClueType.AVG_VALUE_PER_TILE and cl_typo.value == 58400.0

    # Must NOT misfire on rarity/category-specific per-item average
    ct_cat, cat_c, _ = classify_clue_question("收藏纪念类藏品的平均单件价值为？")
    assert ct_cat == ClueType.CATEGORY_AVG_VALUE and cat_c == "收藏纪念"

    # In 富豪场, ClueStrategyEngine MUST aggressively bid on God Clue up to >=200k when clue_spent_so_far=0
    eng_v = ValuationEngine(catalog, n_particles=1000, seed=11)
    st = BoardState(room="富豪场", round_num=2)
    val = eng_v.evaluate(st)
    cs = ClueStrategyEngine()
    cands = [
        ClueCandidate(0, "所有B级藏品的总数量为?件。", 20_000),
        ClueCandidate(1, "所有藏品占每格的均价为？", 80_000, clue_type_hint=ClueType.AVG_VALUE_PER_TILE),
        ClueCandidate(2, "随机显示1件藏品的轮廓。", 20_000),
    ]
    dec = cs.decide_rare_clue_auction(cands, st, val, available_balance=15_000_000, seconds_left=12.0, clue_spent_so_far=0)
    assert dec.action == "BID" and dec.target_index == 1 and dec.max_bid >= 150_000, f"Unexpected rare dec: {dec}"

    # Cheap 5-item full-info personal reveal (6,000 in 富豪场) MUST be bought in ALL rounds R1..R4!
    c5 = ClueCandidate(0, "随机显示5件藏品的完整信息。", 6_000)
    for rn in (1, 2, 3, 4):
        st_r = BoardState(room="富豪场", round_num=rn)
        vr5, _ = cs.classify_candidate_power(c5, st_r, val)
        assert vr5 >= 0.60, f"5-item full info should score >= 0.60, got {vr5}"
        dp = cs.choose_personal_clue([c5], st_r, val, available_balance=15_000_000, clue_spent_so_far=30_000)
        assert dp.action == "BUY" and dp.target_index == 0, f"R{rn} skipped 6k 5-item full info: {dp}"


def test_ocr_typos_yi_as_z_and_clue_rule_ordering(catalog: CatalogDB):
    # RapidOCR reads stylized 'Z' as '乙' and appends card-edge garbage ('血', '—', '一')
    ct_z, _, rar_z = classify_clue_question("所有乙级藏品的总占格数为?格。  —")
    assert ct_z == ClueType.RARITY_TILES and rar_z == "Z"
    cl_z = parse_clue_text("所有乙级减品的总数量为2件。  血")
    assert cl_z is not None and cl_z.clue_type == ClueType.RARITY_COUNT and cl_z.rarity == "Z" and cl_z.value == 2.0
    cl_mz = parse_clue_text("本场藏品的最高品质为乙。")
    assert cl_mz is not None and cl_mz.clue_type == ClueType.MAX_RARITY and cl_mz.rarity == "Z"

    ev = ValuationEngine(catalog, n_particles=600, seed=3)
    st = BoardState(room="富豪场", round_num=2)
    val = ev.evaluate(st)
    cs = ClueStrategyEngine()

    def vr_of(text: str) -> float:
        ct, cat, rar = classify_clue_question(text)
        return cs.classify_candidate_power(ClueCandidate(0, text, 6000, clue_type_hint=ct, category_hint=cat, rarity_hint=rar), st, val)[0]

    assert vr_of("所有乙级藏品的总占格数为?格。 —") >= 0.45
    assert vr_of("显示所有乙级藏品的轮廓。") >= 0.55
    assert vr_of("所有S级藏品的总价值为？") >= 0.48
    assert vr_of("所有S级藏品的总占格数为?格。  血") >= 0.35
    assert vr_of("服饰日用类藏品的平均单件价值为？") <= 0.10
    assert vr_of("所有占格恰好为4格的藏品，其平均单件价值") <= 0.10
    assert vr_of("随机显示1件最高品质藏品的轮廓。") <= 0.16
    assert vr_of("随机显示1件占格最多藏品的品类。") <= 0.25


def test_runtime_image_storage_quota_and_jsonl_trim(tmp_path):
    """prune_runtime_image_storage evicts oldest debug captures first, then oldest settlement shots, never static files."""
    import os
    from src.automation.bot_controller import prune_runtime_image_storage, trim_jsonl_if_oversized

    dbg = tmp_path / "live_debug"
    shots = tmp_path / "settlement_shots"
    icons = tmp_path / "icons"
    dbg.mkdir()
    shots.mkdir()
    icons.mkdir()

    def mk(p, nbytes, mtime):
        p.write_bytes(b"x" * nbytes)
        os.utime(p, (mtime, mtime))

    # Protected static asset & ledger
    icon_f = icons / "item_1.png"
    mk(icon_f, 5000, 100)
    results_f = tmp_path / "match_results.jsonl"
    results_f.write_text('{"seq":1}\n', encoding="utf-8")

    # Archived debug captures (tier 0: evicted first, oldest first)
    wh_old = dbg / "warehouse_100.png"
    wh_new = dbg / "warehouse_200.jpg"
    mk(wh_old, 4000, 100)
    mk(wh_new, 4000, 200)
    # Current rolling latest frames (tier 2: kept unless quota is tiny)
    lat = dbg / "latest_frame.png"
    mk(lat, 2000, 500)
    # Settlement shots (tier 1: evicted after archived debug captures, lowest seq first)
    s1 = shots / "match_1.jpg"
    s2 = shots / "match_2.jpg"
    s10 = shots / "match_10.jpg"
    mk(s1, 3000, 300)
    mk(s2, 3000, 310)
    mk(s10, 3000, 320)
    # Stale temp file (>30s old) cleaned automatically
    stale_tmp = dbg / "latest_frame.tmp.png"
    mk(stale_tmp, 1000, 10)

    # Total runtime images = 4000+4000+2000+3000+3000+3000 = 19000 bytes; cap at 9000
    deleted, rem = prune_runtime_image_storage(str(tmp_path), max_bytes=9000)
    assert not stale_tmp.exists()
    assert not wh_old.exists() and not wh_new.exists()
    assert not s1.exists()          # evicted after both warehouse files (remaining = 2000+3000+3000 = 8000 <= 9000)
    assert s2.exists() and s10.exists() and lat.exists()
    assert icon_f.exists() and results_f.exists()
    assert rem == 8000 and deleted == 4

    # Tiny quota even evicts rolling debug frame cleanly
    deleted2, rem2 = prune_runtime_image_storage(str(tmp_path), max_bytes=1000)
    assert rem2 == 0 and deleted2 == 3
    assert icon_f.exists() and results_f.exists()

    # JSONL trimming preserves newline alignment and newest tail
    log_f = tmp_path / "match_history.jsonl"
    log_f.write_text("".join(f'{{"i":{i},"pad":"aaaaaaaaaa"}}\n' for i in range(200)), encoding="utf-8")
    assert trim_jsonl_if_oversized(str(log_f), max_bytes=1000, keep_bytes=400)
    lines = log_f.read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 5
    assert lines[0].startswith('{"i":') and lines[-1].startswith('{"i":199,')


def test_balance_ocr_dropped_digit_guard():
    from src.automation.bot_controller import is_plausible_balance_ocr

    # Real match #304 glitch: 28,888,998 dropped one '8' -> 2,888,998
    assert not is_plausible_balance_ocr(2_888_998, 28_998_998, "富豪场")
    # Real mid-size 1-digit drop: 9,888,000 -> 988,000
    assert not is_plausible_balance_ocr(988_000, 9_888_000, "富豪场")
    # Extra digit x10 glitch
    assert not is_plausible_balance_ocr(288_889_980, 28_998_998, "富豪场")
    # Legitimate big 富豪场 swings & delayed warehouse payout
    assert is_plausible_balance_ocr(28_888_998, 28_998_998, "富豪场")
    assert is_plausible_balance_ocr(16_207_748, 22_985_548, "富豪场")
    assert is_plausible_balance_ocr(28_998_998, 16_207_748, "富豪场")
    assert is_plausible_balance_ocr(35_000_000, 28_998_998, "富豪场")
    # Small account bootstrapping always allowed
    assert is_plausible_balance_ocr(150_000, 500_000, "大众场")
    assert is_plausible_balance_ocr(1_200_000, None, "大众场")


def test_red_collection_auction_only_28_slots():
    from src.automation.red_collection import RedCollectionDB

    db = RedCollectionDB()
    summ = db.summary()
    ui = db.export_for_ui()
    assert summ["total"] == 28
    assert summ["excluded_non_auction"] == 59
    assert summ["all_tab1_total"] == 87
    assert len(ui["slots"]) == 28
    assert len(db.data["slots"]) == 87  # full 11x8 lattice retained internally for screenshot import
    slot_map = {s["slot"]: s for s in ui["slots"]}
    # Both live-discovered auction Tab-1 items are included with Chinese names & est prices
    assert slot_map["r03_c5"]["name"] == "橙色32闹钟邦布"
    assert slot_map["r03_c6"]["name"] == "黑色贩卖机邦布"
    # Non-auction exploration-only slots are excluded from UI & scanner refs
    assert "r00_c0" not in slot_map
    assert "r09_c4" not in slot_map
    assert "r10_c3" not in slot_map
    ref_slots = {sl for sl, _ in db._owned_refs} | {sl for sl, _ in db._missing_refs}
    assert len(ref_slots) == 28
    assert "r00_c0" not in ref_slots and "r03_c5" in ref_slots and "r03_c6" in ref_slots
