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
    # Gray body detection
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


def detect_grid_5x5(arr, col_x, ry0):
    # Check bounds
    if ry0 - 85 < 0:
        return None, None, False, "header_clipped"
    grid = np.zeros((5, 5), dtype=int)
    vals = np.zeros((5, 5), dtype=float)
    for r in range(5):
        cy = int(round(ry0 - 85 + 39.0 + r * 14.67))
        for c in range(5):
            cx = int(round(col_x + 290 + 31.0 + c * 14.67))
            patch = arr[cy - 3 : cy + 4, cx - 3 : cx + 4, :]
            v = float(patch.mean())
            vals[r, c] = v
            grid[r, c] = 1 if v > 135 else 0
    # Verify solid top-left rectangle
    ys, xs = np.where(grid == 1)
    if len(ys) == 0:
        return 0, 0, False, "empty_grid"
    h = int(ys.max()) + 1
    w = int(xs.max()) + 1
    expected = np.zeros((5, 5), dtype=int)
    expected[:h, :w] = 1
    is_rect = bool(np.array_equal(grid, expected))
    # Also check ambiguity (values between 90 and 150)
    ambig = bool(((vals > 85) & (vals < 155)).any())
    status = "ok" if (is_rect and not ambig) else ("non_rect" if not is_rect else "ambig_dot")
    return w, h, is_rect, status


def detect_rarity(arr, col_x, ry0):
    # Sample icon box border color: left edge inside icon frame & top edge inside icon frame
    # Icon frame is roughly x: col_x+22..152, y: ry0+16..146
    # Actually sample the solid background corners of the icon box (avoiding artwork)
    # Better: sample ALL pixels in the icon box border strip just inside the black outline:
    # top strip y=ry0+20..24, x=col_x+28..140; left strip y=ry0+26..135, x=col_x+26..30;
    # bottom-right badge ring around ry0+115..148, x=col_x+125..158
    pts = np.concatenate([
        arr[ry0 + 21 : ry0 + 25, col_x + 30 : col_x + 140].reshape(-1, 3),
        arr[ry0 + 25 : ry0 + 135, col_x + 27 : col_x + 31].reshape(-1, 3),
    ], axis=0)
    # Convert to HSV-like or match against known rarity background colors:
    # Z: Red ~(210, 45, 45)
    # S: Gold/Yellow ~(215, 185, 65)
    # A: Purple ~(165, 90, 210)
    # B: Blue ~(65, 120, 195)
    # C: Green ~(95, 145, 115)
    refs = {
        "Z": np.array([210, 45, 45]),
        "S": np.array([210, 185, 70]),
        "A": np.array([165, 90, 205]),
        "B": np.array([65, 120, 195]),
        "C": np.array([95, 145, 115]),
    }
    # For each reference, count how many border pixels are within distance 55
    scores = {}
    for k, ref in refs.items():
        d = np.linalg.norm(pts.astype(float) - ref, axis=1)
        scores[k] = float((d < 65).mean())
    best = max(scores, key=scores.get)
    return best, scores[best], scores


def extract_price_glyphs(arr, col_x, ry0):
    # Price pill dark area: x = col_x+222..400, y = ry0+82..135
    # Wait: let's inspect exact y/x of digits!
    sub = arr[ry0 + 86 : ry0 + 132, col_x + 225 : col_x + 402]
    gray = sub.mean(axis=2)
    # White digits have high brightness and low saturation
    sat = sub.max(axis=2).astype(float) - sub.min(axis=2).astype(float)
    mask = (gray > 155) & (sat < 45)
    # Connected columns
    col_has = mask.any(axis=0)
    glyphs = []
    in_g = False
    st = 0
    for x in range(len(col_has)):
        if col_has[x] and not in_g:
            in_g = True
            st = x
        elif not col_has[x] and in_g:
            in_g = False
            if x - st >= 3:
                g = mask[:, st:x]
                ys = np.where(g.any(axis=1))[0]
                if len(ys) > 0:
                    glyphs.append((st, x, int(ys.min()), int(ys.max()) + 1, g[ys.min():ys.max()+1, :]))
    if in_g and len(col_has) - st >= 3:
        g = mask[:, st:]
        ys = np.where(g.any(axis=1))[0]
        if len(ys) > 0:
            glyphs.append((st, len(col_has), int(ys.min()), int(ys.max()) + 1, g[ys.min():ys.max()+1, :]))
    return glyphs


def main():
    all_cards = []
    cat_patches = []
    all_glyphs = []

    for tag, fn, col_xs in FILES:
        arr = np.array(Image.open(os.path.join(RAW_DIR, fn)).convert("RGB"))
        rows = find_card_rows(arr, col_xs[0])
        print(f"=== {tag}: {len(rows)} rows ===")
        for r_idx, (ry0, ry1) in enumerate(rows):
            for c_idx, cx in enumerate(col_xs):
                # Check if card exists on right column (e.g., last row of img2 has only left card)
                body_mean = arr[ry0 + 20 : ry1 - 20, cx + 30 : cx + 380].mean()
                if body_mean < 45:
                    continue
                w, h, is_rect, g_status = detect_grid_5x5(arr, cx, ry0)
                rarity, r_conf, _ = detect_rarity(arr, cx, ry0)
                glyphs = extract_price_glyphs(arr, cx, ry0)
                cat_patch = None
                if ry0 - 65 >= 0:
                    sub = arr[ry0 - 62 : ry0 - 22, cx + 14 : cx + 220]
                    cat_patch = (sub.mean(axis=2) > 160).astype(np.uint8)
                card = {
                    "src": tag,
                    "row": r_idx,
                    "col": c_idx,
                    "cx": cx,
                    "ry0": ry0,
                    "ry1": ry1,
                    "w": w,
                    "h": h,
                    "is_rect": is_rect,
                    "grid_status": g_status,
                    "rarity": rarity,
                    "rarity_conf": round(r_conf, 3),
                    "n_glyphs": len(glyphs),
                }
                all_cards.append(card)
                if cat_patch is not None:
                    cat_patches.append((len(all_cards) - 1, cat_patch))
                for gi, (_, _, y0g, y1g, gmask) in enumerate(glyphs):
                    all_glyphs.append((len(all_cards) - 1, gi, y0g, y1g, gmask))

    print(f"Total card instances extracted: {len(all_cards)}")
    bad_grid = [c for c in all_cards if c["grid_status"] != "ok"]
    print(f"Grid anomalies ({len(bad_grid)}):")
    for c in bad_grid:
        print(" ", c)
    low_rar = [c for c in all_cards if c["rarity_conf"] < 0.5]
    print(f"Low rarity confidence ({len(low_rar)}):")
    for c in low_rar[:10]:
        print(" ", c)

    # Cluster category patches
    cat_reps = []  # list of (template, member_indices)
    for card_idx, patch in cat_patches:
        best_k = -1
        best_d = 999.0
        for k, (rep, _) in enumerate(cat_reps):
            # Allow tiny +/-2px vertical & horizontal shift
            dmin = 999.0
            for dy in (-2, -1, 0, 1, 2):
                for dx in (-2, -1, 0, 1, 2):
                    p1 = rep[max(0, dy):min(rep.shape[0], rep.shape[0]+dy), max(0, dx):min(rep.shape[1], rep.shape[1]+dx)]
                    p2 = patch[max(0, -dy):min(patch.shape[0], patch.shape[0]-dy), max(0, -dx):min(patch.shape[1], patch.shape[1]-dx)]
                    d = float(np.abs(p1.astype(float) - p2.astype(float)).mean())
                    if d < dmin:
                        dmin = d
            if dmin < best_d:
                best_d = dmin
                best_k = k
        if best_d < 0.04:
            cat_reps[best_k][1].append(card_idx)
        else:
            cat_reps.append((patch, [card_idx]))

    print(f"\nCategory clusters: {len(cat_reps)}")
    # Save composite image of category cluster representatives
    canvas_cat = Image.new("RGB", (260, max(1, len(cat_reps)) * 46), (20, 20, 20))
    for k, (rep, members) in enumerate(cat_reps):
        print(f"  Cat cluster {k}: {len(members)} cards (e.g. {all_cards[members[0]]['src']} r{all_cards[members[0]]['row']} c{all_cards[members[0]]['col']})")
        rgb = np.stack([rep * 255] * 3, axis=2).astype(np.uint8)
        canvas_cat.paste(Image.fromarray(rgb), (4, k * 46 + 3))
    canvas_cat.save(os.path.join(OUT_DIR, "cat_clusters.png"))

    # Cluster price glyphs (normalize to 32x32 centered canvas, keeping aspect/height info!)
    glyph_reps = []  # (norm_img, h, w, y0g, members)
    for card_idx, gi, y0g, y1g, gmask in all_glyphs:
        gh, gw = gmask.shape
        # Pad into fixed 36x28 box aligned at top-left (actually center horizontally, keep y0g!)
        box = np.zeros((46, 28), dtype=np.uint8)
        ox = max(0, (28 - gw) // 2)
        h_cp = min(gh, 46 - y0g)
        w_cp = min(gw, 28 - ox)
        box[y0g : y0g + h_cp, ox : ox + w_cp] = gmask[:h_cp, :w_cp]
        best_k = -1
        best_d = 999.0
        for k, (rep, rh, rw, _) in enumerate(glyph_reps):
            if abs(gh - rh) > 4 or abs(gw - rw) > 4:
                continue
            # Tiny shift tolerance +/-1px
            dmin = 999.0
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    p1 = rep[max(0, dy):min(46, 46+dy), max(0, dx):min(28, 28+dx)]
                    p2 = box[max(0, -dy):min(46, 46-dy), max(0, -dx):min(28, 28-dx)]
                    d = float(np.abs(p1.astype(float) - p2.astype(float)).mean())
                    if d < dmin:
                        dmin = d
            if dmin < best_d:
                best_d = dmin
                best_k = k
        if best_d < 0.045:
            glyph_reps[best_k][3].append((card_idx, gi))
        else:
            glyph_reps.append((box, gh, gw, [(card_idx, gi)]))

    # Sort glyph clusters by count descending
    glyph_reps.sort(key=lambda x: -len(x[3]))
    print(f"\nGlyph clusters: {len(glyph_reps)}")
    cols_g = min(20, max(1, len(glyph_reps)))
    rows_g = (len(glyph_reps) + cols_g - 1) // cols_g
    canvas_g = Image.new("RGB", (cols_g * 36, rows_g * 56), (30, 30, 30))
    for k, (rep, gh, gw, members) in enumerate(glyph_reps):
        print(f"  Glyph {k:2d}: count={len(members):4d}, size=({gw}x{gh})")
        rgb = np.stack([rep * 255] * 3, axis=2).astype(np.uint8)
        cx_g = (k % cols_g) * 36 + 4
        cy_g = (k // cols_g) * 56 + 4
        canvas_g.paste(Image.fromarray(rgb), (cx_g, cy_g))
    canvas_g.save(os.path.join(OUT_DIR, "glyph_clusters.png"))


if __name__ == "__main__":
    main()
