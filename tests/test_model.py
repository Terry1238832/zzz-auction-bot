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
    ValuationEngine,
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
