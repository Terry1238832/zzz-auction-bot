import os
import json
import numpy as np
from PIL import Image

RAW_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "raw_catalog"))
OUT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "extract_debug"))
os.makedirs(OUT_DIR, exist_ok=True)

FILES = [
    ("img1", "wechat_longscreenshot_2026-12-06_004313_680.png", [14, 442]),
    ("img2", "wechat_longscreenshot_2026-12-06_004429_821.png", [20, 448]),
]


def find_card_rows(arr, col_x):
    row_mean = arr[:, col_x + 30 : col_x + 380, :].mean(axis=(1, 2))
    dark = row_mean < 45
    in_c = False
    rows = []
    st = 0
    for y in range(len(row_mean)):
        if not dark[y] and not in_c:
            in_c = True
            st = y
        elif dark[y] and in_c:
            in_c = False
            if y - st > 130:
                rows.append((st, y))
    if in_c and len(row_mean) - st > 130:
        rows.append((st, len(row_mean)))
    return rows


def detect_grid_5x5_aligned(arr, col_x, ry0):
    if ry0 - 85 < 0:
        return None, None, False, "header_clipped", None
    # Locate the 5x5 dot grid top-left bright dot (always at (0,0)!)
    # Search in expected region of dot (0,0): y in ry0-85 + [30..50], x in col_x+290 + [22..42]
    y_search0 = max(0, ry0 - 85 + 24)
    y_search1 = ry0 - 85 + 54
    x_search0 = col_x + 290 + 20
    x_search1 = col_x + 290 + 44
    sub00 = arr[y_search0:y_search1, x_search0:x_search1].mean(axis=2)
    mask00 = sub00 > 150
    if not mask00.any():
        return 0, 0, False, "no_dot00", None
    # Find the top-left connected blob of dot (0,0)
    ys, xs = np.where(mask00)
    # Dot (0,0) is roughly 10x10; restrict to within 11px of min y and min x
    y_min, x_min = ys.min(), xs.min()
    dot_y = ys[(ys <= y_min + 11) & (xs <= x_min + 11)].mean() + y_search0
    dot_x = xs[(ys <= y_min + 11) & (xs <= x_min + 11)].mean() + x_search0

    grid = np.zeros((5, 5), dtype=int)
    vals = np.zeros((5, 5), dtype=float)
    for r in range(5):
        cy = int(round(dot_y + r * 14.67))
        for c in range(5):
            cx = int(round(dot_x + c * 14.67))
            patch = arr[cy - 3 : cy + 4, cx - 3 : cx + 4, :]
            v = float(patch.mean())
            vals[r, c] = v
            grid[r, c] = 1 if v > 135 else 0
    ys, xs = np.where(grid == 1)
    if len(ys) == 0:
        return 0, 0, False, "empty_grid", grid.tolist()
    h = int(ys.max()) + 1
    w = int(xs.max()) + 1
    expected = np.zeros((5, 5), dtype=int)
    expected[:h, :w] = 1
    is_rect = bool(np.array_equal(grid, expected))
    ambig = bool(((vals > 85) & (vals < 155)).any())
    status = "ok" if (is_rect and not ambig) else ("non_rect" if not is_rect else "ambig_dot")
    return w, h, is_rect, status, grid.tolist()


def detect_rarity(arr, col_x, ry0):
    # Sample icon background interior corners & edges (far better: histogram of pixels in icon box!)
    # Icon box is x: col_x+24..152, y: ry0+18..146
    box = arr[ry0 + 22 : ry0 + 142, col_x + 28 : col_x + 146]
    # Take outer 8px ring of the icon box (mostly pure background color!)
    ring = np.concatenate([
        box[:8, :].reshape(-1, 3),
        box[-8:, :80].reshape(-1, 3),  # exclude bottom-right badge
        box[:, :8].reshape(-1, 3),
        box[:80, -8:].reshape(-1, 3),
    ], axis=0).astype(float)
    refs = {
        "Z": np.array([216, 40, 38]),
        "S": np.array([218, 186, 70]),
        "A": np.array([162, 82, 206]),
        "B": np.array([62, 118, 188]),
        "C": np.array([92, 144, 112]),
    }
    scores = {k: float((np.linalg.norm(ring - ref, axis=1) < 55).mean()) for k, ref in refs.items()}
    best = max(scores, key=scores.get)
    return best, round(scores[best], 3)


def segment_price_glyphs(arr, col_x, ry0):
    # Price pill horizontal region: x = col_x+160..405, y = ry0+82..136
    sub = arr[ry0 + 84 : ry0 + 134, col_x + 160 : col_x + 405]
    # Find blue coin icon: B - R > 45 and B > 120
    blue_mask = (sub[:, :, 2].astype(int) - sub[:, :, 0].astype(int) > 40) & (sub[:, :, 2] > 120)
    bxs = np.where(blue_mask.any(axis=0))[0]
    if len(bxs) == 0:
        return [], "no_coin"
    coin_right = int(bxs.max()) + 4  # start cleanly after coin icon!
    digits_roi = sub[:, coin_right:]
    gray = digits_roi.mean(axis=2)
    sat = digits_roi.max(axis=2).astype(float) - digits_roi.min(axis=2).astype(float)
    # High threshold to cleanly separate adjacent bold digits!
    mask = (gray > 195) & (sat < 45)

    # First find contiguous column runs
    col_sum = mask.sum(axis=0)
    col_has = col_sum > 0
    runs = []
    in_g = False
    st = 0
    for x in range(len(col_has)):
        if col_has[x] and not in_g:
            in_g = True
            st = x
        elif not col_has[x] and in_g:
            in_g = False
            if x - st >= 3:
                runs.append((st, x))
    if in_g and len(col_has) - st >= 3:
        runs.append((st, len(col_has)))

    # Split any wide run (e.g. touching 00 or 000!) at vertical-projection valleys
    final_glyphs = []
    for st, en in runs:
        g = mask[:, st:en]
        ys = np.where(g.any(axis=1))[0]
        if len(ys) == 0:
            continue
        gh = int(ys.max()) - int(ys.min()) + 1
        gw = en - st
        # A single digit has aspect ratio gw/gh <= 0.90 (0 is ~0.75)
        if gw > gh * 0.98 and gh >= 18:
            # Split into k parts where k = round(gw / (gh * 0.74))
            k = max(2, int(round(gw / (gh * 0.74))))
            # Find valley cut near each expected boundary
            cs = col_sum[st:en]
            cuts = [0]
            for i in range(1, k):
                target = int(round(i * gw / k))
                lo = max(cuts[-1] + 5, target - 5)
                hi = min(gw - 5, target + 6)
                if lo < hi:
                    best_c = lo + int(np.argmin(cs[lo:hi]))
                else:
                    best_c = target
                cuts.append(best_c)
            cuts.append(gw)
            for a, b in zip(cuts[:-1], cuts[1:]):
                sub_g = mask[:, st + a : st + b]
                ys2 = np.where(sub_g.any(axis=1))[0]
                if len(ys2) > 0:
                    final_glyphs.append((int(ys2.min()), int(ys2.max()) + 1, sub_g[ys2.min() : ys2.max() + 1, :]))
        else:
            final_glyphs.append((int(ys.min()), int(ys.max()) + 1, g[ys.min() : ys.max() + 1, :]))
    return final_glyphs, "ok"


def norm_glyph(y0, y1, gmask):
    gh, gw = gmask.shape
    # Comma is tiny and near bottom (gh <= 13)
    if gh <= 13 and gw <= 10:
        return "COMMA", None
    # Resize binary glyph to fixed 20x28 so both normal & 7-digit scaled fonts match!
    pil = Image.fromarray((gmask.astype(np.uint8) * 255))
    # Preserve aspect slightly: narrow '1' has gw/gh < 0.55!
    # Put into 24x28 centered canvas after scaling height to 28!
    scale = 28.0 / max(1, gh)
    nw = max(4, min(24, int(round(gw * scale))))
    resized = np.array(pil.resize((nw, 28), Image.BILINEAR)) > 127
    canvas = np.zeros((28, 24), dtype=np.uint8)
    ox = (24 - nw) // 2
    canvas[:, ox : ox + nw] = resized.astype(np.uint8)
    return "DIGIT", canvas


def main():
    # Build 6 clean category templates from known img1 rows
    im1 = np.array(Image.open(os.path.join(RAW_DIR, FILES[0][1])).convert("RGB"))
    r1 = find_card_rows(im1, 14)
    cat_seeds = {
        "音像文件": (r1[0][0], 14),
        "收藏纪念": (r1[3][0], 14),
        "珠宝饰品": (r1[8][0], 14),
        "战术装备": (r1[14][0], 14),
        "日用服饰": (r1[18][0], 14),
        "工业物资": (r1[36][0], 14),
    }
    cat_templates = {}
    for name, (ry0, cx) in cat_seeds.items():
        sub = im1[ry0 - 60 : ry0 - 24, cx + 14 : cx + 215]
        cat_templates[name] = (sub.mean(axis=2) > 160).astype(np.uint8)

    digit_clusters = []  # list of [sum_canvas, count, sample_info]
    all_cards = []

    for tag, fn, col_xs in FILES:
        arr = np.array(Image.open(os.path.join(RAW_DIR, fn)).convert("RGB"))
        rows = find_card_rows(arr, col_xs[0])
        for r_idx, (ry0, ry1) in enumerate(rows):
            for c_idx, cx in enumerate(col_xs):
                if arr[ry0 + 20 : ry1 - 20, cx + 30 : cx + 380].mean() < 45:
                    continue
                w, h, is_rect, g_status, grid = detect_grid_5x5_aligned(arr, cx, ry0)
                rarity, r_conf = detect_rarity(arr, cx, ry0)
                # Match category with vertical shift tolerance -8..+8
                cat_name, cat_err = None, 999.0
                if ry0 - 68 >= 0:
                    for cname, tmpl in cat_templates.items():
                        for dy in range(-8, 9):
                            sub = arr[ry0 - 60 + dy : ry0 - 24 + dy, cx + 14 : cx + 215]
                            if sub.shape[:2] != tmpl.shape:
                                continue
                            m = (sub.mean(axis=2) > 160).astype(np.uint8)
                            d = float(np.abs(m.astype(float) - tmpl.astype(float)).mean())
                            if d < cat_err:
                                cat_err = d
                                cat_name = cname
                glyphs, p_status = segment_price_glyphs(arr, cx, ry0)
                g_tokens = []
                for gi, (gy0, gy1, gmask) in enumerate(glyphs):
                    kind, canvas = norm_glyph(gy0, gy1, gmask)
                    if kind == "COMMA":
                        g_tokens.append(",")
                    else:
                        # Cluster canvas
                        best_k, best_d = -1, 999.0
                        for k, (sc, cnt, _) in enumerate(digit_clusters):
                            rep = (sc / cnt) > 0.5
                            d = float(np.abs(rep.astype(float) - canvas.astype(float)).mean())
                            if d < best_d:
                                best_d = d
                                best_k = k
                        if best_d < 0.095:
                            digit_clusters[best_k][0] += canvas
                            digit_clusters[best_k][1] += 1
                            g_tokens.append(best_k)
                        else:
                            digit_clusters.append([canvas.astype(float), 1, (tag, r_idx, c_idx, gi)])
                            g_tokens.append(len(digit_clusters) - 1)
                all_cards.append({
                    "src": tag, "row": r_idx, "col": c_idx, "cx": cx, "ry0": ry0, "ry1": ry1,
                    "category": cat_name, "cat_err": round(cat_err, 4),
                    "rarity": rarity, "rarity_conf": r_conf,
                    "w": w, "h": h, "grid_status": g_status,
                    "p_status": p_status, "tokens": g_tokens,
                })

    print(f"Total cards: {len(all_cards)}")
    print("Grid anomalies:", [c for c in all_cards if c["grid_status"] != "ok"])
    print("Low rarity conf (<0.6):", len([c for c in all_cards if c["rarity_conf"] < 0.6]))
    print("High cat_err (>0.05):", [(c["src"], c["row"], c["col"], c["category"], c["cat_err"]) for c in all_cards if c["cat_err"] > 0.05])
    print(f"Digit clusters: {len(digit_clusters)}")
    for k, (sc, cnt, info) in enumerate(digit_clusters):
        print(f"  Cluster {k:2d}: count={cnt:4d}, first={info}")

    # Render digit cluster templates labeled with cluster ID!
    cols_g = min(16, max(1, len(digit_clusters)))
    rows_g = (len(digit_clusters) + cols_g - 1) // cols_g
    cell_w, cell_h = 44, 48
    sheet = Image.new("RGB", (cols_g * cell_w, rows_g * cell_h), (25, 25, 25))
    for k, (sc, cnt, _) in enumerate(digit_clusters):
        mean_img = np.clip((sc / cnt) * 255, 0, 255).astype(np.uint8)
        rgb = np.stack([mean_img] * 3, axis=2)
        ox = (k % cols_g) * cell_w + 10
        oy = (k // cols_g) * cell_h + 10
        sheet.paste(Image.fromarray(rgb), (ox, oy))
    sheet.save(os.path.join(OUT_DIR, "digit_templates.png"))

    with open(os.path.join(OUT_DIR, "raw_cards_probe.json"), "w", encoding="utf-8") as f:
        json.dump(all_cards, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
