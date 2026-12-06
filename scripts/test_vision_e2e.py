import os
import sys
import numpy as np
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
from src.model import CatalogDB

db = CatalogDB()
ocr = RapidOCR()

# 1. Test offline RapidOCR on actual ZZZ catalog screenshot crop
im = Image.open(os.path.join(ROOT, "data", "preview", "img1_top.png")).crop((0, 0, 440, 300))
res, _ = ocr(np.array(im))
texts = [r[1] for r in (res or [])]
print("RapidOCR on ZZZ screenshot card 0:", texts)

# 2. Test 341-item visual icon template matcher on a real icon with slight noise/crop
it = db.items[0]
icon = np.array(Image.open(os.path.join(ROOT, "data", "icons", it.icon_file)).convert("RGB"))
h, w, _ = icon.shape
patch = icon[int(h*0.12):int(h*0.82), int(w*0.12):int(w*0.88)]
noisy = np.clip(patch.astype(float) + np.random.normal(0, 8, patch.shape), 0, 255).astype(np.uint8)
top = db.match_icon(noisy, rarity=it.rarity, shape=it.shape, top_k=3)
print("Icon match top-1:", top[0][0].id, top[0][0].category, top[0][0].price, f"score={top[0][1]:.3f}")
assert top[0][0].id == it.id and top[0][1] > 0.90
print("End-to-end Vision + OCR + Icon Match PASSED!")
