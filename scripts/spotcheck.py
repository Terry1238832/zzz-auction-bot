import json
import os
from PIL import Image

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
im1 = Image.open(os.path.join(ROOT, "data/raw_catalog/wechat_longscreenshot_2026-12-06_004313_680.png")).convert("RGB")
im2 = Image.open(os.path.join(ROOT, "data/raw_catalog/wechat_longscreenshot_2026-12-06_004429_821.png")).convert("RGB")
with open(os.path.join(ROOT, "data/catalog.json"), encoding="utf-8") as f:
    cat = json.load(f)
with open(os.path.join(ROOT, "data/extract_debug/decoded_cards.json"), encoding="utf-8") as f:
    raw = {(c["src"] + "_r" + str(c["row"]) + "_c" + str(c["col"])): c for c in json.load(f)}

picks = [cat[0], cat[30], cat[60], cat[109], cat[110], cat[150], cat[200], cat[240], cat[275], cat[305], cat[330], cat[-1]]
sheet = Image.new("RGB", (412 * 2 + 20, 265 * 6), (15, 15, 15))
for k, it in enumerate(picks):
    c = raw[it["source"]]
    im = im1 if c["src"] == "img1" else im2
    crop = im.crop((c["cx"], max(0, c["ry0"] - 85), c["cx"] + 412, c["ry1"] + 5))
    sheet.paste(crop, ((k % 2) * 422, (k // 2) * 265))
    print(f"Spot {k:2d} (id={it['id']:3d}): {it['category']} | {it['rarity']} | {it['shape']} | {it['price']:>9,} | src={it['source']}")
sheet.save(os.path.join(ROOT, "data/extract_debug/spotcheck_12.png"))
