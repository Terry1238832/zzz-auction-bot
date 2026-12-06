import os
import json
import numpy as np
from PIL import Image

RAW_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "raw_catalog"))
DBG_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "extract_debug"))

CLUSTER_MAP = {
    0: "4", 1: "0", 2: "0", 3: "1", 4: "8", 5: "7", 6: "5", 7: "6",
    8: "5", 9: "4", 10: "3", 11: "2", 12: "9", 13: "8", 14: "0", 15: "6",
    16: "3", 17: "8", 18: "0", 19: "5", 20: "0", 21: "?", 22: "0",
}

IM1 = np.array(Image.open(os.path.join(RAW_DIR, "wechat_longscreenshot_2026-12-06_004313_680.png")).convert("RGB"))
IM2 = np.array(Image.open(os.path.join(RAW_DIR, "wechat_longscreenshot_2026-12-06_004429_821.png")).convert("RGB"))
IMGS = {"img1": IM1, "img2": IM2}


def classify_rarity_exact(arr, cx, ry0):
    # Sample top-left & top-right & bottom-left interior pixels of icon background
    # Use median over 3 small pure-background strips avoiding artwork (outer 5px just inside border)
    tl = arr[ry0 + 24 : ry0 + 30, cx + 29 : cx + 36].reshape(-1, 3)
    tr = arr[ry0 + 24 : ry0 + 30, cx + 132 : cx + 140].reshape(-1, 3)
    bl = arr[ry0 + 126 : ry0 + 134, cx + 29 : cx + 36].reshape(-1, 3)
    # Reference pairs (top_rgb, bot_rgb)
    top_refs = {
        "Z": np.array([185, 50, 40]),
        "S": np.array([169, 118, 33]),
        "A": np.array([99, 59, 145]),
        "B": np.array([52, 68, 128]),
        "C": np.array([49, 80, 71]),
    }
    bot_refs = {
        "Z": np.array([235, 130, 110]),
        "S": np.array([229, 206, 84]),
        "A": np.array([175, 108, 208]),
        "B": np.array([81, 126, 192]),
        "C": np.array([87, 137, 105]),
    }
    # Score each rarity by min distance across tl, tr, bl (artwork rarely covers all 3 corners!)
    scores = {}
    for k in top_refs:
        d_tl = np.linalg.norm(tl.astype(float) - top_refs[k], axis=1).min()
        d_tr = np.linalg.norm(tr.astype(float) - top_refs[k], axis=1).min()
        d_bl = np.linalg.norm(bl.astype(float) - bot_refs[k], axis=1).min()
        # Use best 2 of 3 corners to be immune to an icon protruding into 1 corner
        ds = sorted([d_tl, d_tr, d_bl])
        scores[k] = float((ds[0] + ds[1]) / 2.0)
    ordered = sorted(scores.items(), key=lambda kv: kv[1])
    best_k, best_d = ordered[0]
    second_d = ordered[1][1]
    return best_k, round(best_d, 1), round(second_d - best_d, 1)


def decode_tokens(tokens):
    s = "".join("," if t == "," else CLUSTER_MAP[t] for t in tokens)
    return s


def main():
    with open(os.path.join(DBG_DIR, "raw_cards_probe.json"), encoding="utf-8") as f:
        cards = json.load(f)

    # Decode rarity & price for all 381 cards
    anomalies = []
    for idx, c in enumerate(cards):
        arr = IMGS[c["src"]]
        rar, d_best, margin = classify_rarity_exact(arr, c["cx"], c["ry0"])
        c["rarity_v2"] = rar
        c["rarity_d"] = d_best
        c["rarity_margin"] = margin
        pstr = decode_tokens(c["tokens"])
        c["price_str"] = pstr
        clean = pstr.replace(",", "")
        c["price"] = int(clean) if clean.isdigit() else None
        # Validate formatting: commas should match f"{price:,}"
        c["price_fmt_ok"] = (c["price"] is not None and f"{c['price']:,}" == pstr)
        if not c["price_fmt_ok"] or c["grid_status"] != "ok" or margin < 25 or d_best > 35:
            anomalies.append((idx, c))

    print(f"Total decoded cards: {len(cards)}")
    print(f"Cards with ANY anomaly (price_fmt / grid / rarity margin<25 / d>35): {len(anomalies)}")
    for idx, c in anomalies:
        print(f"  [{idx}] {c['src']} r{c['row']} c{c['col']} cat={c['category']} rar={c['rarity_v2']}(d={c['rarity_d']},m={c['rarity_margin']}) {c['w']}x{c['h']}({c['grid_status']}) price={c['price_str']} (ok={c['price_fmt_ok']})")

    # Check monotonicity within img1 and img2
    for src in ["img1", "img2"]:
        sub = [c for c in cards if c["src"] == src]
        prev = 10**12
        viols = []
        for c in sub:
            if c["price"] is not None:
                if c["price"] > prev:
                    viols.append((c["row"], c["col"], prev, c["price"], c["price_str"]))
                prev = c["price"]
        print(f"{src} monotonicity violations ({len(viols)}):", viols)

    # Check pitch anomalies (card height or row spacing)
    for src in ["img1", "img2"]:
        rows = sorted(set((c["row"], c["ry0"], c["ry1"]) for c in cards if c["src"] == src))
        odd_h = [r for r in rows if abs((r[2] - r[1]) - 167) > 3]
        odd_p = []
        for a, b in zip(rows[:-1], rows[1:]):
            dp = b[1] - a[1]
            if abs(dp - 261.3) > 4:
                odd_p.append((a[0], b[0], dp))
        print(f"{src} odd body heights:", odd_h)
        print(f"{src} odd row pitches:", odd_p)

    # Crop all anomalous cards + row 72 + any odd_h / odd_p rows into a visual audit sheet!
    inspect_rows = set()
    for _, c in anomalies:
        inspect_rows.add((c["src"], c["row"]))
    # Also add img1 row 71, 72, 73
    inspect_rows.update([("img1", 71), ("img1", 72), ("img1", 73)])
    inspect_list = sorted(inspect_rows)
    if inspect_list:
        h_each = 265
        audit = Image.new("RGB", (950, len(inspect_list) * h_each), (0, 0, 0))
        for k, (src, r) in enumerate(inspect_list):
            c = [x for x in cards if x["src"] == src and x["row"] == r][0]
            arr = IMGS[src]
            y0 = max(0, c["ry0"] - 88)
            y1 = min(arr.shape[0], c["ry1"] + 10)
            crop = Image.fromarray(arr[y0:y1, :])
            audit.paste(crop, (0, k * h_each))
            print(f"Audit slot {k}: {src} row {r} (y={y0}..{y1})")
        audit.save(os.path.join(DBG_DIR, "anomaly_audit.png"))

    # Save decoded probe
    with open(os.path.join(DBG_DIR, "decoded_cards.json"), "w", encoding="utf-8") as f:
        json.dump(cards, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
