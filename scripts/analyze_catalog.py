import os
import json
from collections import defaultdict
import numpy as np

with open(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data", "catalog.json")), encoding="utf-8") as f:
    cat = json.load(f)

print("=== ALL 4x3 AND 3x4 ITEMS ===")
for x in cat:
    if x["shape"] in ("4x3", "3x4"):
        print(f"  {x['shape']} | {x['rarity']} | {x['category']} | {x['price']:>9,} | vpt={x['value_per_tile']:>8,.0f}")

print("\n=== ALL 3x3 ITEMS ===")
for x in cat:
    if x["shape"] == "3x3":
        print(f"  {x['shape']} | {x['rarity']} | {x['category']} | {x['price']:>9,} | vpt={x['value_per_tile']:>8,.0f}")

print("\n=== CHEAPEST 15 Z-RANK ITEMS (Z-RANK ASSASSINS!) ===")
zs = sorted([x for x in cat if x["rarity"] == "Z"], key=lambda x: x["price"])
for x in zs[:15]:
    print(f"  {x['shape']} | {x['rarity']} | {x['category']} | {x['price']:>9,} | vpt={x['value_per_tile']:>8,.0f}")

print("\n=== MOST EXPENSIVE 15 S-RANK ITEMS ===")
ss = sorted([x for x in cat if x["rarity"] == "S"], key=lambda x: -x["price"])
for x in ss[:15]:
    print(f"  {x['shape']} | {x['rarity']} | {x['category']} | {x['price']:>9,} | vpt={x['value_per_tile']:>8,.0f}")

print("\n=== MOST EXPENSIVE 10 A-RANK ITEMS ===")
aa = sorted([x for x in cat if x["rarity"] == "A"], key=lambda x: -x["price"])
for x in aa[:10]:
    print(f"  {x['shape']} | {x['rarity']} | {x['category']} | {x['price']:>9,} | vpt={x['value_per_tile']:>8,.0f}")

print("\n=== CATEGORY x RARITY COUNTS ===")
cats = sorted(set(x["category"] for x in cat))
for c in cats:
    row = [sum(1 for x in cat if x["category"] == c and x["rarity"] == r) for r in "ZSABC"]
    print(f"  {c}: Z={row[0]:2d} S={row[1]:2d} A={row[2]:2d} B={row[3]:2d} C={row[4]:2d} (tot={sum(row):2d})")

print("\n=== DETERMINISM OF (Category, Rarity, Shape) ===")
g = defaultdict(list)
for x in cat:
    g[(x["category"], x["rarity"], x["shape"])].append(x["price"])
exact_1 = sum(1 for v in g.values() if len(set(v)) == 1)
narrow = sum(1 for v in g.values() if max(v) - min(v) <= 0.15 * np.mean(v))
print(f"  Total distinct (Cat,Rar,Shape) buckets: {len(g)}")
print(f"  Exact single-price buckets: {exact_1}/{len(g)} ({100*exact_1/len(g):.1f}%)")
print(f"  Within +-15% price buckets: {narrow}/{len(g)} ({100*narrow/len(g):.1f}%)")

print("\n=== DETERMINISM OF (Rarity, Shape) ALONE ===")
g2 = defaultdict(list)
for x in cat:
    g2[(x["rarity"], x["shape"])].append(x["price"])
for (r, s), ps in sorted(g2.items(), key=lambda kv: ("ZSABC".index(kv[0][0]), kv[0][1])):
    print(f"  {r} {s}: n={len(ps):2d} min={min(ps):>9,} med={int(np.median(ps)):>9,} max={max(ps):>9,}")
