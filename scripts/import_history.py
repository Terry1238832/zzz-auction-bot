"""
Import & merge Windows PHAETHON match history (`match_results.jsonl`) into this Mac.

Supports three sources (with automatic deduplication and chronological sorting):
  1. Live Windows LAN monitor URL:
       python scripts/import_history.py --url http://10.0.0.206:8765
  2. Copied `match_results.jsonl` (or saved `/api/status` `.json`):
       python scripts/import_history.py --file ~/Downloads/match_results.jsonl
  3. Exported CSV from HUD 「战绩统计 -> 导出 CSV」:
       python scripts/import_history.py --file ~/Downloads/拍卖大亨_战绩记录.csv
"""
from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import sys
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_OUT = os.path.join(ROOT, "data", "match_results.jsonl")


def _opt_int(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    try:
        return int(round(float(str(val).replace(",", "").strip())))
    except (ValueError, TypeError):
        return None


def _opt_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def _from_api_payload(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw_list = payload.get("all_matches") or payload.get("recent_matches") or []
    rows: List[Dict[str, Any]] = []
    # `/api/status` returns newest-first; restore chronological order.
    for m in reversed(raw_list):
        if not isinstance(m, dict):
            continue
        rows.append({
            "ts": _opt_float(m.get("ts")),
            "room": str(m.get("room") or "大众场"),
            "won": bool(m.get("won")),
            "box_value": _opt_int(m.get("box_value")),
            "winner_cost": _opt_int(m.get("winner_cost")),
            "my_net_profit": int(_opt_int(m.get("profit") if "profit" in m else m.get("my_net_profit")) or 0),
            "sunk_cost": int(_opt_int(m.get("sunk_cost")) or 0),
            "model_v_mean": _opt_float(m.get("model_v_mean")),
            "balance_after": _opt_int(m.get("balance_after")),
            "source": "imported_from_lan_api",
        })
    return rows


def _load_jsonl(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not os.path.exists(path):
        return rows
    with open(path, "r", encoding="utf-8-sig") as f:
        text = f.read().strip()
    if not text:
        return rows
    # Also tolerate a full `/api/status` JSON object file
    if text.startswith("{") and '"all_matches"' in text:
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and ("all_matches" in obj or "recent_matches" in obj):
                return _from_api_payload(obj)
        except json.JSONDecodeError:
            pass
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    return rows


def _load_csv(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            t_str = (r.get("时间") or "").strip()
            ts_val: Optional[float] = None
            if t_str:
                try:
                    ts_val = datetime.datetime.strptime(t_str, "%Y-%m-%d %H:%M:%S").timestamp()
                except ValueError:
                    ts_val = None
            rows.append({
                "ts": ts_val,
                "room": (r.get("场次") or "大众场").strip(),
                "won": (r.get("是否获拍") or "").strip() in ("获拍", "True", "true", "1", "是"),
                "box_value": _opt_int(r.get("盲盒真值")),
                "winner_cost": _opt_int(r.get("获拍花费")),
                "my_net_profit": int(_opt_int(r.get("我方净收益")) or 0),
                "sunk_cost": 0,
                "model_v_mean": _opt_float(r.get("模型估价")),
                "balance_after": _opt_int(r.get("局后余额")),
                "source": "imported_from_csv",
            })
    return rows


def _dedup_key(r: Dict[str, Any]) -> Tuple[Any, ...]:
    ts = _opt_float(r.get("ts"))
    ts_bucket = round(ts, 1) if ts is not None else None
    return (
        ts_bucket,
        str(r.get("room") or ""),
        bool(r.get("won")),
        _opt_int(r.get("my_net_profit")),
        _opt_int(r.get("box_value")),
        _opt_int(r.get("winner_cost")),
        _opt_int(r.get("balance_after")),
    )


def merge_results(existing: List[Dict[str, Any]], incoming: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    merged: List[Dict[str, Any]] = []
    seen = set()
    for r in existing:
        k = _dedup_key(r)
        if k not in seen:
            seen.add(k)
            merged.append(r)
    added = 0
    for r in incoming:
        k = _dedup_key(r)
        if k not in seen:
            seen.add(k)
            merged.append(r)
            added += 1
    merged.sort(key=lambda r: float(r.get("ts") or 0.0))
    return merged, added


def main() -> None:
    parser = argparse.ArgumentParser(description="Import & merge PHAETHON match_results history")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--url", help="Windows LAN monitor base URL, e.g. http://10.0.0.206:8765")
    group.add_argument("--file", help="Path to match_results.jsonl, status.json, or exported .csv")
    parser.add_argument("--out", default=DEFAULT_OUT, help="Destination jsonl path")
    parser.add_argument("--timeout", type=float, default=5.0, help="HTTP timeout in seconds")
    args = parser.parse_args()

    if args.url:
        base = args.url.strip().rstrip("/")
        api_url = base if base.endswith("/api/status") else f"{base}/api/status"
        req = urllib.request.Request(api_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=args.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        incoming = _from_api_payload(payload)
    else:
        src = os.path.expanduser(args.file)
        if not os.path.exists(src):
            print(f"[ERROR] File not found: {src}", file=sys.stderr)
            sys.exit(1)
        if src.lower().endswith(".csv"):
            incoming = _load_csv(src)
        else:
            incoming = _load_jsonl(src)

    existing = _load_jsonl(args.out)
    merged, added = merge_results(existing, incoming)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    tmp = f"{args.out}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in merged:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, args.out)
    total_profit = sum(int(r.get("my_net_profit") or 0) for r in merged)
    print(f"[OK] Imported {added} new matches (fetched={len(incoming)}, total={len(merged)}, net_profit={total_profit:+,}) -> {args.out}")


if __name__ == "__main__":
    main()
