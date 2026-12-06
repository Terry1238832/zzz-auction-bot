import os
import json
import math
from collections import defaultdict
import numpy as np
from PIL import Image
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.drawing.image import Image as XLImage
from openpyxl.utils import get_column_letter

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
RAW_DIR = os.path.join(ROOT, "data", "raw_catalog")
DBG_DIR = os.path.join(ROOT, "data", "extract_debug")
ICON_DIR = os.path.join(ROOT, "data", "icons")
OUT_DIR = os.path.join(ROOT, "output")
os.makedirs(ICON_DIR, exist_ok=True)
os.makedirs(OUT_DIR, exist_ok=True)

IM1 = np.array(Image.open(os.path.join(RAW_DIR, "wechat_longscreenshot_2026-12-06_004313_680.png")).convert("RGB"))
IM2 = np.array(Image.open(os.path.join(RAW_DIR, "wechat_longscreenshot_2026-12-06_004429_821.png")).convert("RGB"))
IMGS = {"img1": IM1, "img2": IM2}

RARITY_ORDER = {"Z": 0, "S": 1, "A": 2, "B": 3, "C": 4}
RARITY_FILLS = {
    "Z": "F8CBAD",  # soft red/salmon
    "S": "FFE699",  # soft gold
    "A": "E4C9F5",  # soft purple
    "B": "BDD7EE",  # soft blue
    "C": "C6E0B4",  # soft green
}
RARITY_FONTS = {
    "Z": "9C0006",
    "S": "7F6000",
    "A": "5B2C6F",
    "B": "1F4E78",
    "C": "274E13",
}


def get_icon_small(c):
    arr = IMGS[c["src"]]
    ry0, cx = c["ry0"], c["cx"]
    crop = arr[ry0 + 26 : ry0 + 132, cx + 30 : cx + 136]
    return np.array(Image.fromarray(crop).resize((48, 48), Image.BILINEAR)).astype(np.float32)


def get_icon_full(c):
    arr = IMGS[c["src"]]
    ry0, cx = c["ry0"], c["cx"]
    crop = arr[ry0 + 16 : ry0 + 148, cx + 22 : cx + 154]
    return Image.fromarray(crop)


def icon_dist(a, b):
    best = 999.0
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            a1 = a[max(0, dy):min(48, 48+dy), max(0, dx):min(48, 48+dx)]
            b1 = b[max(0, -dy):min(48, 48-dy), max(0, -dx):min(48, 48-dx)]
            d = float(np.abs(a1 - b1).mean())
            if d < best:
                best = d
    return best


def check_horizontal_splice(c):
    """Detect if WeChat spliced two different icons horizontally inside the icon frame."""
    arr = IMGS[c["src"]]
    ry0, cx = c["ry0"], c["cx"]
    # Check left and right inner vertical border of icon box (x=cx+25..28 and cx+142..145):
    # A pure background column has smooth vertical gradient; a splice creates a big RGB jump across the entire width!
    box = arr[ry0 + 24 : ry0 + 138, cx + 28 : cx + 142].astype(float)
    # Row-to-row difference along the outer left & right 6px margin (mostly background)
    margin = np.concatenate([box[:, :6, :], box[:, -6:, :]], axis=1)
    dy = np.abs(np.diff(margin, axis=0)).mean(axis=(1, 2))
    # Also check across the gray card area right next to the icon (x=cx+158..195, solid gray!)
    card_gray = arr[ry0 + 20 : ry0 + 145, cx + 160 : cx + 195].astype(float)
    dy_gray = np.abs(np.diff(card_gray, axis=0)).mean(axis=(1, 2))
    return float(dy.max()), float(dy_gray.max())


def build_clean_catalog():
    with open(os.path.join(DBG_DIR, "decoded_cards.json"), encoding="utf-8") as f:
        cards = json.load(f)

    # Fix known verified digits on img1 row 72
    for c in cards:
        if c["src"] == "img1" and c["row"] == 72 and c["col"] == 0:
            c["price"] = 155000
            c["price_str"] = "155,000"
        elif c["src"] == "img1" and c["row"] == 72 and c["col"] == 1:
            c["price"] = 150000
            c["price_str"] = "150,000"

    # Drop verified WeChat splice corruptions:
    # - img1 row 111 col 0 & 1 (spliced mid-icon; clean full items are in img2 rows 17-18)
    # - img2 row 0 col 0 & 1 (top header clipped; clean full items are in img1 row 94)
    # - img2 row 8 col 1 (L-shaped stitch glitch; clean full item is in img1 row 102 col 1)
    drop_keys = {
        ("img1", 111, 0),
        ("img1", 111, 1),
        ("img2", 0, 0),
        ("img2", 0, 1),
        ("img2", 8, 1),
    }

    kept_raw = [c for c in cards if (c["src"], c["row"], c["col"]) not in drop_keys]
    icons = [get_icon_small(c) for c in kept_raw]

    # Deduplicate img2 items that already appear in img1
    img1_list = [(i, c) for i, c in enumerate(kept_raw) if c["src"] == "img1"]
    img2_list = [(i, c) for i, c in enumerate(kept_raw) if c["src"] == "img2"]

    matched_img2 = set()
    for i, c1 in img1_list:
        if c1["price"] > 75000:
            continue
        best_j, best_d = -1, 999.0
        for j, c2 in img2_list:
            if j in matched_img2:
                continue
            if c1["price"] != c2["price"] or c1["rarity_v2"] != c2["rarity_v2"]:
                continue
            d = icon_dist(icons[i], icons[j])
            if d < best_d:
                best_d = d
                best_j = j
        if best_d < 16.0:
            matched_img2.add(best_j)

    unique_raw = []
    for i, c in enumerate(kept_raw):
        if c["src"] == "img2" and i in matched_img2:
            continue
        unique_raw.append(c)

    # Sort descending by price, then rarity order, then category, then tiles desc
    unique_raw.sort(
        key=lambda c: (
            -c["price"],
            RARITY_ORDER.get(c["rarity_v2"], 9),
            c["category"] or "",
            -(c["w"] * c["h"]),
            c["src"],
            c["row"],
            c["col"],
        )
    )

    # Check if any card in unique_raw has unexpected splice artifacts
    splice_warns = []
    catalog = []
    for idx, c in enumerate(unique_raw, start=1):
        w, h = int(c["w"]), int(c["h"])
        tiles = w * h
        price = int(c["price"])
        vpt = round(price / tiles, 2)
        icon_file = f"item_{idx:03d}.png"
        icon_path = os.path.join(ICON_DIR, icon_file)
        icon_img = get_icon_full(c)
        icon_img.save(icon_path)

        m_jump, g_jump = check_horizontal_splice(c)
        if g_jump > 18:
            splice_warns.append((idx, c["src"], c["row"], c["col"], c["category"], c["rarity_v2"], f"{w}x{h}", price, round(m_jump,1), round(g_jump,1)))

        catalog.append({
            "id": idx,
            "category": c["category"],
            "rarity": c["rarity_v2"],
            "width": w,
            "height": h,
            "shape": f"{w}x{h}",
            "tiles": tiles,
            "price": price,
            "value_per_tile": vpt,
            "icon_file": icon_file,
            "source": f"{c['src']}_r{c['row']}_c{c['col']}",
        })

    print(f"Built clean catalog: {len(catalog)} unique items")
    print(f"Splice warnings (gray_jump > 18): {len(splice_warns)}")
    for sw in splice_warns:
        print(" ", sw)

    # Save JSON & CSV
    json_path = os.path.join(ROOT, "data", "catalog.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False, indent=2)

    csv_path = os.path.join(ROOT, "data", "catalog.csv")
    with open(csv_path, "w", encoding="utf-8-sig") as f:
        f.write("编号,品类,品质,宽(W),高(H),占格形状,占格数,藏品价值,单格价值,图标文件,来源位置\n")
        for it in catalog:
            f.write(f"{it['id']},{it['category']},{it['rarity']},{it['width']},{it['height']},{it['shape']},{it['tiles']},{it['price']},{it['value_per_tile']},{it['icon_file']},{it['source']}\n")

    return catalog


def style_header(ws, row_idx, n_cols):
    fill = PatternFill("solid", fgColor="1F2937")
    font = Font(name="Microsoft YaHei", bold=True, color="FFFFFF", size=11)
    align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin = Side(style="thin", color="D1D5DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    ws.row_dimensions[row_idx].height = 28
    for c in range(1, n_cols + 1):
        cell = ws.cell(row=row_idx, column=c)
        cell.fill = fill
        cell.font = font
        cell.alignment = align
        cell.border = border


def export_excel(catalog):
    wb = openpyxl.Workbook()
    thin = Side(style="thin", color="D1D5DB")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    base_font = Font(name="Microsoft YaHei", size=10)
    num_font = Font(name="Consolas", size=10)

    # ================= Sheet 1: 全部藏品图鉴 =================
    ws1 = wb.active
    ws1.title = "全部藏品图鉴"
    headers1 = ["编号", "图标", "品类", "品质", "宽(W)", "高(H)", "占格形状", "占格数", "藏品价值", "单格价值", "来源位置"]
    ws1.append(headers1)
    style_header(ws1, 1, len(headers1))

    # Prepare 44x44 thumbnail cache for Excel embedding
    thumb_dir = os.path.join(DBG_DIR, "xl_thumbs")
    os.makedirs(thumb_dir, exist_ok=True)

    for r_i, it in enumerate(catalog, start=2):
        ws1.append([
            it["id"],
            "",
            it["category"],
            it["rarity"],
            it["width"],
            it["height"],
            it["shape"],
            it["tiles"],
            it["price"],
            it["value_per_tile"],
            it["source"],
        ])
        ws1.row_dimensions[r_i].height = 38

        # Embed crisp 44x44 thumbnail
        tpath = os.path.join(thumb_dir, it["icon_file"])
        Image.open(os.path.join(ICON_DIR, it["icon_file"])).resize((44, 44), Image.LANCZOS).save(tpath)
        xl_img = XLImage(tpath)
        xl_img.width = 44
        xl_img.height = 44
        ws1.add_image(xl_img, f"B{r_i}")

        rar = it["rarity"]
        r_fill = PatternFill("solid", fgColor=RARITY_FILLS[rar])
        r_font = Font(name="Microsoft YaHei", bold=True, color=RARITY_FONTS[rar], size=10)

        for c in range(1, len(headers1) + 1):
            cell = ws1.cell(row=r_i, column=c)
            cell.border = border
            if c == 4:
                cell.fill = r_fill
                cell.font = r_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c in (9, 10):
                cell.font = num_font
                cell.alignment = Alignment(horizontal="right", vertical="center")
                cell.number_format = "#,##0" if c == 9 else "#,##0.0"
            elif c in (1, 5, 6, 7, 8):
                cell.font = base_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.font = base_font
                cell.alignment = Alignment(horizontal="center", vertical="center")

    widths1 = [8, 9, 14, 8, 8, 8, 11, 9, 15, 14, 15]
    for idx, w in enumerate(widths1, 1):
        ws1.column_dimensions[get_column_letter(idx)].width = w
    ws1.freeze_panes = "A2"
    ws1.auto_filter.ref = f"A1:K{len(catalog)+1}"

    # ================= Sheet 2: 按品质统计 =================
    ws2 = wb.create_sheet("按品质统计")
    h2 = ["品质", "藏品数量", "占比", "最低价值", "中位价值", "平均价值", "最高价值", "平均占格", "最低单格价值", "平均单格价值", "最高单格价值"]
    ws2.append(h2)
    style_header(ws2, 1, len(h2))
    total_n = len(catalog)
    for r_i, rar in enumerate(["Z", "S", "A", "B", "C"], start=2):
        sub = [x for x in catalog if x["rarity"] == rar]
        prices = [x["price"] for x in sub]
        vpts = [x["value_per_tile"] for x in sub]
        tiles = [x["tiles"] for x in sub]
        ws2.append([
            rar, len(sub), len(sub) / total_n,
            min(prices), float(np.median(prices)), round(float(np.mean(prices)), 1), max(prices),
            round(float(np.mean(tiles)), 2),
            round(min(vpts), 1), round(float(np.mean(vpts)), 1), round(max(vpts), 1),
        ])
        ws2.row_dimensions[r_i].height = 24
        for c in range(1, len(h2) + 1):
            cell = ws2.cell(row=r_i, column=c)
            cell.border = border
            cell.font = num_font if c >= 2 else Font(name="Microsoft YaHei", bold=True, color=RARITY_FONTS[rar], size=10)
            if c == 1:
                cell.fill = PatternFill("solid", fgColor=RARITY_FILLS[rar])
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c == 3:
                cell.number_format = "0.0%"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif c in (4, 5, 6, 7, 9, 10, 11):
                cell.number_format = "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="center", vertical="center")
    for idx, w in enumerate([10, 11, 10, 14, 14, 14, 14, 11, 15, 15, 15], 1):
        ws2.column_dimensions[get_column_letter(idx)].width = w
    ws2.freeze_panes = "A2"

    # ================= Sheet 3: 按品类统计 =================
    ws3 = wb.create_sheet("按品类统计")
    h3 = ["品类", "总数量", "Z级数", "S级数", "A级数", "B级数", "C级数", "最低价值", "中位价值", "平均价值", "最高价值", "平均单格价值"]
    ws3.append(h3)
    style_header(ws3, 1, len(h3))
    cats = sorted(set(x["category"] for x in catalog), key=lambda k: -np.mean([x["price"] for x in catalog if x["category"] == k]))
    for r_i, cat in enumerate(cats, start=2):
        sub = [x for x in catalog if x["category"] == cat]
        prices = [x["price"] for x in sub]
        vpts = [x["value_per_tile"] for x in sub]
        rc = {r: sum(1 for x in sub if x["rarity"] == r) for r in ["Z", "S", "A", "B", "C"]}
        ws3.append([
            cat, len(sub), rc["Z"], rc["S"], rc["A"], rc["B"], rc["C"],
            min(prices), float(np.median(prices)), round(float(np.mean(prices)), 1), max(prices),
            round(float(np.mean(vpts)), 1),
        ])
        ws3.row_dimensions[r_i].height = 24
        for c in range(1, len(h3) + 1):
            cell = ws3.cell(row=r_i, column=c)
            cell.border = border
            cell.font = base_font if c == 1 else num_font
            cell.alignment = Alignment(horizontal="center" if c <= 7 else "right", vertical="center")
            if c >= 8:
                cell.number_format = "#,##0"
    for idx, w in enumerate([14, 10, 9, 9, 9, 9, 9, 13, 13, 14, 14, 15], 1):
        ws3.column_dimensions[get_column_letter(idx)].width = w
    ws3.freeze_panes = "A2"

    # ================= Sheet 4: 品类×品质×形状 精准推演速查表 =================
    ws4 = wb.create_sheet("精准推演速查表(品类×品质×形状)")
    h4 = ["品类", "品质", "占格形状", "占格数", "候选数", "最低价值", "最高价值", "平均价值", "单格均价", "全部可能价值"]
    ws4.append(h4)
    style_header(ws4, 1, len(h4))
    groups = defaultdict(list)
    for it in catalog:
        groups[(it["category"], it["rarity"], it["shape"], it["tiles"])].append(it["price"])
    sorted_keys = sorted(
        groups.keys(),
        key=lambda k: (RARITY_ORDER[k[1]], -np.mean(groups[k]), k[0], -k[3]),
    )
    for r_i, k in enumerate(sorted_keys, start=2):
        cat, rar, shape, tiles = k
        ps = sorted(groups[k], reverse=True)
        uniq_ps = sorted(set(ps), reverse=True)
        # Format price list with multiplicity if repeated
        counts_str = ", ".join(f"{p:,}" + (f"×{ps.count(p)}" if ps.count(p) > 1 else "") for p in uniq_ps)
        ws4.append([
            cat, rar, shape, tiles, len(ps),
            min(ps), max(ps), round(float(np.mean(ps)), 1), round(float(np.mean(ps)) / tiles, 1),
            counts_str,
        ])
        ws4.row_dimensions[r_i].height = 22
        for c in range(1, len(h4) + 1):
            cell = ws4.cell(row=r_i, column=c)
            cell.border = border
            if c == 2:
                cell.fill = PatternFill("solid", fgColor=RARITY_FILLS[rar])
                cell.font = Font(name="Microsoft YaHei", bold=True, color=RARITY_FONTS[rar], size=10)
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c in (6, 7, 8, 9):
                cell.font = num_font
                cell.number_format = "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif c == 10:
                cell.font = num_font
                cell.alignment = Alignment(horizontal="left", vertical="center")
            else:
                cell.font = base_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
    for idx, w in enumerate([13, 8, 11, 9, 9, 13, 13, 13, 13, 48], 1):
        ws4.column_dimensions[get_column_letter(idx)].width = w
    ws4.freeze_panes = "A2"
    ws4.auto_filter.ref = f"A1:J{len(sorted_keys)+1}"

    # ================= Sheet 5: 按占格形状统计 =================
    ws5 = wb.create_sheet("按占格形状统计")
    h5 = ["占格形状", "占格数", "藏品数量", "Z级数", "S级数", "A级数", "B级数", "C级数", "最低价值", "平均价值", "最高价值", "平均单格价值"]
    ws5.append(h5)
    style_header(ws5, 1, len(h5))
    sh_groups = defaultdict(list)
    for it in catalog:
        sh_groups[(it["shape"], it["tiles"])].append(it)
    for r_i, (shape, tiles) in enumerate(sorted(sh_groups.keys(), key=lambda x: (-x[1], x[0])), start=2):
        sub = sh_groups[(shape, tiles)]
        ps = [x["price"] for x in sub]
        rc = {r: sum(1 for x in sub if x["rarity"] == r) for r in ["Z", "S", "A", "B", "C"]}
        ws5.append([
            shape, tiles, len(sub), rc["Z"], rc["S"], rc["A"], rc["B"], rc["C"],
            min(ps), round(float(np.mean(ps)), 1), max(ps), round(float(np.mean(ps)) / tiles, 1),
        ])
        ws5.row_dimensions[r_i].height = 22
        for c in range(1, len(h5) + 1):
            cell = ws5.cell(row=r_i, column=c)
            cell.border = border
            cell.font = base_font if c == 1 else num_font
            cell.alignment = Alignment(horizontal="center" if c <= 8 else "right", vertical="center")
            if c >= 9:
                cell.number_format = "#,##0"
    for idx, w in enumerate([12, 9, 10, 8, 8, 8, 8, 8, 13, 14, 14, 15], 1):
        ws5.column_dimensions[get_column_letter(idx)].width = w
    ws5.freeze_panes = "A2"

    xlsx_path = os.path.join(OUT_DIR, "绝区零_拍卖大亨_藏品图鉴.xlsx")
    wb.save(xlsx_path)
    print(f"Saved Excel workbook: {xlsx_path}")


if __name__ == "__main__":
    cat = build_clean_catalog()
    export_excel(cat)
    # Print rich summary statistics!
    print("\n=== CATALOG STATISTICS ===")
    print(f"Total unique items: {len(cat)}")
    for rar in ["Z", "S", "A", "B", "C"]:
        sub = [x for x in cat if x["rarity"] == rar]
        ps = [x["price"] for x in sub]
        print(f"  {rar}: n={len(sub):3d}, min={min(ps):>9,}, med={int(np.median(ps)):>9,}, mean={int(np.mean(ps)):>9,}, max={max(ps):>9,}")
    print("\nBy Category:")
    for cat_name in sorted(set(x["category"] for x in cat)):
        sub = [x for x in cat if x["category"] == cat_name]
        ps = [x["price"] for x in sub]
        vpts = [x["value_per_tile"] for x in sub]
        print(f"  {cat_name}: n={len(sub):3d}, mean={int(np.mean(ps)):>9,}, max={max(ps):>9,}, mean_vpt={int(np.mean(vpts)):>8,}")
    print("\nShapes:")
    shs = defaultdict(int)
    for x in cat:
        shs[x["shape"]] += 1
    print(" ", dict(sorted(shs.items())))
