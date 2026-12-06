import os
import json
import numpy as np
from PIL import Image

RAW_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "raw_catalog"))
DBG_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "extract_debug"))

IM1 = np.array(Image.open(os.path.join(RAW_DIR, "wechat_longscreenshot_2026-12-06_004313_680.png")).convert("RGB"))
IM2 = np.array(Image.open(os.path.join(RAW_DIR, "wechat_longscreenshot_2026-12-06_004429_821.png")).convert("RGB"))
IMGS = {"img1": IM1, "img2": IM2}


def get_icon(c):
    arr = IMGS[c["src"]]
    ry0, cx = c["ry0"], c["cx"]
    # 110x110 interior icon crop (excluding outer border & badge corner slightly)
    crop = arr[ry0 + 26 : ry0 + 132, cx + 30 : cx + 136]
    # Downsample to 48x48 for fast shift-invariant matching
    small = np.array(Image.fromarray(crop).resize((48, 48), Image.BILINEAR)).astype(np.float32)
    return small


def icon_dist(a, b):
    # Allow +/-2px shift at 48x48 scale
    best = 999.0
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            a1 = a[max(0, dy):min(48, 48+dy), max(0, dx):min(48, 48+dx)]
            b1 = b[max(0, -dy):min(48, 48-dy), max(0, -dx):min(48, 48-dx)]
            d = float(np.abs(a1 - b1).mean())
            if d < best:
                best = d
    return best


def main():
    with open(os.path.join(DBG_DIR, "decoded_cards.json"), encoding="utf-8") as f:
        cards = json.load(f)

    # Fix the two known stitch digits on img1 row 72
    for c in cards:
        if c["src"] == "img1" and c["row"] == 72 and c["col"] == 0:
            c["price"] = 155000
            c["price_str"] = "155,000"
        elif c["src"] == "img1" and c["row"] == 72 and c["col"] == 1:
            c["price"] = 150000
            c["price_str"] = "150,000"

    icons = [get_icon(c) for c in cards]

    # 1. Check within-image duplicates (same price & very close icon)
    print("=== WITHIN-IMAGE NEAR DUPLICATES (same price, icon_dist < 18) ===")
    for i in range(len(cards)):
        for j in range(i + 1, len(cards)):
            if cards[i]["src"] == cards[j]["src"] and cards[i]["price"] == cards[j]["price"]:
                d = icon_dist(icons[i], icons[j])
                if d < 18:
                    ci, cj = cards[i], cards[j]
                    print(f"  DUP? {ci['src']} r{ci['row']}c{ci['col']}({ci['category']},{ci['rarity_v2']},{ci['w']}x{ci['h']},{ci['price']}) vs r{cj['row']}c{cj['col']}({cj['category']},{cj['rarity_v2']},{cj['w']}x{cj['h']},{cj['price']}) dist={d:.2f}")

    # 2. Check cross-image matches (img1 vs img2, same price, icon_dist < 22)
    print("\n=== CROSS-IMAGE MATCHES (img1 vs img2) ===")
    img1_idxs = [i for i, c in enumerate(cards) if c["src"] == "img1"]
    img2_idxs = [i for i, c in enumerate(cards) if c["src"] == "img2"]

    matched_2 = set()
    conflicts = []
    matches = []
    for i in img1_idxs:
        ci = cards[i]
        if ci["price"] > 75000:
            continue
        best_j, best_d = -1, 999.0
        for j in img2_idxs:
            if j in matched_2:
                continue
            cj = cards[j]
            if abs(ci["price"] - cj["price"]) > 0:
                continue
            d = icon_dist(icons[i], icons[j])
            if d < best_d:
                best_d = d
                best_j = j
        if best_d < 16.0:
            cj = cards[best_j]
            matched_2.add(best_j)
            same_meta = (ci["category"] == cj["category"] and ci["rarity_v2"] == cj["rarity_v2"] and ci["w"] == cj["w"] and ci["h"] == cj["h"])
            matches.append((i, best_j, best_d, same_meta))
            if not same_meta:
                conflicts.append((i, best_j, best_d))
                print(f"  CONFLICT dist={best_d:.2f}: img1 r{ci['row']}c{ci['col']}({ci['category']},{ci['rarity_v2']},{ci['w']}x{ci['h']},{ci['grid_status']},{ci['price']}) vs img2 r{cj['row']}c{cj['col']}({cj['category']},{cj['rarity_v2']},{cj['w']}x{cj['h']},{cj['grid_status']},{cj['price']})")
        else:
            print(f"  IMG1-ONLY (<=75k): img1 r{ci['row']}c{ci['col']}({ci['category']},{ci['rarity_v2']},{ci['w']}x{ci['h']},{ci['price']}) best_d={best_d:.2f}")

    print(f"\nMatched cross-image pairs: {len(matches)}, conflicts: {len(conflicts)}")
    print("\n=== IMG2-ONLY CARDS WITH PRICE >= 29,000 ===")
    for j in img2_idxs:
        cj = cards[j]
        if j not in matched_2 and cj["price"] >= 29000:
            print(f"  IMG2-ONLY (>=29k): img2 r{cj['row']}c{cj['col']}({cj['category']},{cj['rarity_v2']},{cj['w']}x{cj['h']},{cj['price']})")

    # Count total unique
    total_unique = len(img1_idxs) + len(img2_idxs) - len(matches)
    print(f"\nEstimated unique cards (before within-dup check): {total_unique}")


if __name__ == "__main__":
    main()
