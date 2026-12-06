"""
LAN Mobile Live Monitor & Pure-Python QR Code Generator for PHAETHON v2.0
=========================================================================
Provides:
  1. Zero-dependency ISO/IEC 18004 QR Code encoder (Versions 1..6, Byte mode,
     EC Level M, GF(256) Reed-Solomon, 8-mask penalty evaluation).
  2. Smart Windows LAN IPv4 detector (prioritizes default-gateway Wi-Fi/Ethernet
     adapter over VMware/WSL/VPN virtual interfaces).
  3. Lightweight read-only ThreadingHTTPServer serving a sleek mobile-first
     dark ZZZ tactical progress dashboard (live KPIs, valuation gauge, SVG
     equity curve, recent matches, action log, and live screen preview).
"""
from __future__ import annotations

import io
import json
import os
import re
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw


# ============================================================================
# 1. Pure-Python QR Code Encoder (Versions 1..6, Byte Mode, EC Level M)
# ============================================================================
# GF(256) with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_gen_poly(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        g = _GF_EXP[i]
        for j, c in enumerate(poly):
            nxt[j] ^= c
            nxt[j + 1] ^= _gf_mul(c, g)
        poly = nxt
    return poly


def _rs_encode(data: List[int], ec_len: int) -> List[int]:
    gen = _rs_gen_poly(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return rem[len(data) :]


# Version tables for Error Correction Level M (ISO/IEC 18004 Table 9):
# version: (total_data_cw, ec_cw_per_block, blocks_spec [(count, data_cw)], align_centers)
_QR_SPEC_M: Dict[int, Tuple[int, int, List[Tuple[int, int]], List[int]]] = {
    1: (16, 10, [(1, 16)], []),
    2: (28, 16, [(1, 28)], [6, 18]),
    3: (44, 26, [(1, 44)], [6, 22]),
    4: (64, 18, [(2, 32)], [6, 26]),
    5: (86, 24, [(2, 43)], [6, 30]),
    6: (108, 16, [(4, 27)], [6, 34]),
}


def _bch_format_bits(ec_bits: int, mask: int) -> int:
    data = ((ec_bits & 0x3) << 3) | (mask & 0x7)
    d = data << 10
    gen = 0x537
    for i in range(14, 9, -1):
        if d & (1 << i):
            d ^= gen << (i - 10)
    return ((data << 10) | d) ^ 0x5412


def encode_qr_matrix(text: str) -> List[List[bool]]:
    """Encode UTF-8 text (up to 106 bytes) into an ISO/IEC 18004 QR boolean matrix."""
    payload = text.encode("utf-8")
    ver = None
    for v in sorted(_QR_SPEC_M.keys()):
        cap_bytes = _QR_SPEC_M[v][0] - 2  # 4-bit mode + 8-bit len + 4-bit term <= 2 bytes
        if len(payload) <= cap_bytes:
            ver = v
            break
    if ver is None:
        raise ValueError(f"QR payload too long ({len(payload)} bytes; max 106 bytes)")

    total_data_cw, ec_per_blk, blocks_spec, align_coords = _QR_SPEC_M[ver]

    # Build bit stream: Mode 0100 (Byte) + 8-bit length + bytes + terminator + padding
    bits: List[int] = []

    def push(val: int, width: int) -> None:
        for b in range(width - 1, -1, -1):
            bits.append((val >> b) & 1)

    push(0b0100, 4)
    push(len(payload), 8)
    for byte in payload:
        push(byte, 8)
    cap_bits = total_data_cw * 8
    term = min(4, cap_bits - len(bits))
    push(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)
    codewords = [
        int("".join(str(b) for b in bits[i : i + 8]), 2)
        for i in range(0, len(bits), 8)
    ]
    pad_bytes = [0xEC, 0x11]
    pi = 0
    while len(codewords) < total_data_cw:
        codewords.append(pad_bytes[pi % 2])
        pi += 1

    # Split into RS blocks & interleave
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    pos = 0
    for cnt, dcw in blocks_spec:
        for _ in range(cnt):
            blk = codewords[pos : pos + dcw]
            pos += dcw
            data_blocks.append(blk)
            ec_blocks.append(_rs_encode(blk, ec_per_blk))

    final_cw: List[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                final_cw.append(blk[i])
    for i in range(ec_per_blk):
        for ec in ec_blocks:
            final_cw.append(ec[i])

    stream: List[int] = []
    for cw in final_cw:
        for b in range(7, -1, -1):
            stream.append((cw >> b) & 1)

    size = 17 + 4 * ver
    grid: List[List[Optional[bool]]] = [[None] * size for _ in range(size)]
    is_func: List[List[bool]] = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            is_func[r][c] = True

    # Finder patterns + separators
    def place_finder(r0: int, c0: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_core = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_func(r, c, in_outer and (on_border or in_core))

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Alignment patterns
    for ar in align_coords:
        for ac in align_coords:
            if (ar == 6 and ac == 6) or (ar == 6 and ac == size - 7) or (ar == size - 7 and ac == 6):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = max(abs(dr), abs(dc)) != 1
                    set_func(ar + dr, ac + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        if not is_func[6][i]:
            set_func(6, i, i % 2 == 0)
        if not is_func[i][6]:
            set_func(i, 6, i % 2 == 0)

    # Dark module + reserve format info areas
    set_func(size - 8, 8, True)
    for i in range(9):
        if not is_func[8][i]:
            set_func(8, i, False)
        if not is_func[i][8]:
            set_func(i, 8, False)
    for i in range(8):
        set_func(8, size - 1 - i, False)
        set_func(size - 1 - i, 8, False)

    # Place data bits in upward/downward 2-column zig-zag
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    b = stream[bit_idx] if bit_idx < len(stream) else 0
                    bit_idx += 1
                    grid[r][c] = bool(b)
        col -= 2
        upward = not upward

    # Evaluate all 8 standard masks and pick lowest penalty
    mask_fns = [
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: (r // 2 + c // 3) % 2 == 0,
        lambda r, c: ((r * c) % 2) + ((r * c) % 3) == 0,
        lambda r, c: (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
        lambda r, c: (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
    ]

    def apply_mask(m_idx: int) -> List[List[bool]]:
        fn = mask_fns[m_idx]
        mat = [
            [bool(grid[r][c]) ^ (fn(r, c) if not is_func[r][c] else False) for c in range(size)]
            for r in range(size)
        ]
        # Format bits for EC Level M (00) + mask
        fmt = _bch_format_bits(0b00, m_idx)
        # Bit 14 = MSB, Bit 0 = LSB
        for i in range(6):
            mat[8][i] = bool((fmt >> (14 - i)) & 1)
        mat[8][7] = bool((fmt >> 8) & 1)
        mat[8][8] = bool((fmt >> 7) & 1)
        mat[7][8] = bool((fmt >> 6) & 1)
        for i in range(6):
            mat[5 - i][8] = bool((fmt >> (5 - i)) & 1)
        for i in range(7):
            mat[size - 1 - i][8] = bool((fmt >> (14 - i)) & 1)
        for i in range(8):
            mat[8][size - 8 + i] = bool((fmt >> (7 - i)) & 1)
        return mat

    def penalty(mat: List[List[bool]]) -> int:
        score = 0
        for r in range(size):
            run = 1
            for c in range(1, size):
                if mat[r][c] == mat[r][c - 1]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        for c in range(size):
            run = 1
            for r in range(1, size):
                if mat[r][c] == mat[r - 1][c]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        for r in range(size - 1):
            for c in range(size - 1):
                v = mat[r][c]
                if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                    score += 3
        dark = sum(1 for r in range(size) for c in range(size) if mat[r][c])
        pct = dark * 100.0 / (size * size)
        score += int(abs(pct - 50.0) / 5.0) * 10
        return score

    best_mat = min((apply_mask(m) for m in range(8)), key=penalty)
    return best_mat


def render_qr_pil(
    text: str,
    target_px: int = 160,
    quiet_modules: int = 4,
    fg_rgb: Tuple[int, int, int] = (11, 14, 20),
    bg_rgb: Tuple[int, int, int] = (255, 255, 255),
) -> Image.Image:
    """Render a crisp, pixel-sharp QR code PIL Image with standard white quiet zone."""
    mat = encode_qr_matrix(text)
    n = len(mat)
    total_mods = n + 2 * quiet_modules
    scale = max(2, target_px // total_mods)
    img_sz = total_mods * scale
    im = Image.new("RGB", (img_sz, img_sz), bg_rgb)
    draw = ImageDraw.Draw(im)
    for r in range(n):
        for c in range(n):
            if mat[r][c]:
                x0 = (c + quiet_modules) * scale
                y0 = (r + quiet_modules) * scale
                draw.rectangle([x0, y0, x0 + scale - 1, y0 + scale - 1], fill=fg_rgb)
    return im


# ============================================================================
# 2. Smart Windows LAN IPv4 Detection (Skip Virtual/VMware/WSL/VPN Adapters)
# ============================================================================
def _is_rfc1918(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        a, b = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    return a == 10 or (a == 192 and b == 168) or (a == 172 and 16 <= b <= 31)


def detect_lan_ipv4_candidates() -> List[str]:
    """
    Return local LAN IPv4 candidates ordered with the active Wi-Fi/Ethernet
    default-gateway IP first (avoiding VMware/WSL .1 bridges and VPN/Clash TUNs).
    """
    ranked: List[Tuple[int, str]] = []
    seen: set[str] = set()

    def add(ip: str, prio: int) -> None:
        ip = ip.strip()
        if not ip or ip in seen or ip.startswith("127.") or ip.startswith("169.254.") or ip.startswith("198.18."):
            return
        seen.add(ip)
        ranked.append((prio, ip))

    # Method 1: Parse `ipconfig` to identify adapters that actually have an IPv4 Default Gateway!
    try:
        out = subprocess.check_output(
            ["ipconfig"],
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=2.5,
        )
        text = out.decode("gbk", errors="ignore")
        blocks = re.split(r"\r?\n(?=\S)", text)
        for blk in blocks:
            blk_l = blk.lower()
            is_virtual = any(k in blk_l for k in ("vmware", "virtualbox", "vethernet", "wsl", "radmin", "tap-", "tun", "clash", "mihomo", "wireguard", "tailscale", "zerotier"))
            ips = re.findall(r"IPv4[^:\n]*:\s*([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)", blk)
            has_gw = bool(re.search(r"(?:默认网关|Default Gateway)[^:\n]*:\s*[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", blk))
            for ip in ips:
                if has_gw and not is_virtual and _is_rfc1918(ip):
                    add(ip, 10)
                elif has_gw and _is_rfc1918(ip):
                    add(ip, 25)
                elif not is_virtual and _is_rfc1918(ip) and not ip.endswith(".1"):
                    add(ip, 40)
                elif _is_rfc1918(ip) and not ip.endswith(".1"):
                    add(ip, 70)
                elif _is_rfc1918(ip):
                    add(ip, 90)
    except Exception:
        pass

    # Method 2: UDP route probe (does not transmit any packet)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("223.5.5.5", 80))
            ip = s.getsockname()[0]
            if _is_rfc1918(ip) and not ip.endswith(".1"):
                add(ip, 15)
            else:
                add(ip, 60)
        finally:
            s.close()
    except Exception:
        pass

    # Method 3: Hostname IPv4 enumeration fallback
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if _is_rfc1918(ip) and not ip.endswith(".1"):
                add(ip, 45)
            elif _is_rfc1918(ip):
                add(ip, 95)
    except Exception:
        pass

    ranked.sort(key=lambda t: (t[0], t[1]))
    ips_out = [ip for _, ip in ranked]
    return ips_out if ips_out else ["127.0.0.1"]


# ============================================================================
# 3. Mobile-First Read-Only ZZZ Tactical Web Dashboard HTML
# ============================================================================
MOBILE_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,viewport-fit=cover" />
<title>PHAETHON // 拍卖大亨实时监控</title>
<style>
  :root {
    --bg: #0B0E14; --surf: #121722; --alt: #171E2E; --bd: #253047;
    --lime: #D4FF00; --lime-bg: #1D2408; --cyan: #38BDF8; --green: #22C55E;
    --red: #F43F5E; --amber: #F59E0B; --fg: #F1F5F9; --sub: #94A3B8; --dim: #64748B;
  }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body {
    margin: 0; padding: 12px 12px 28px; background: var(--bg); color: var(--fg);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    line-height: 1.4;
  }
  .wrap { max-width: 680px; margin: 0 auto; }
  .hdr {
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    padding: 12px 14px; background: #07090D; border: 1px solid var(--bd); border-radius: 14px;
    margin-bottom: 10px;
  }
  .brand { display: flex; align-items: center; gap: 8px; }
  .tag {
    background: var(--lime); color: #0B0E14; font-weight: 800; font-size: 11px;
    padding: 2px 7px; border-radius: 5px; letter-spacing: 0.5px; font-family: ui-monospace, monospace;
  }
  .title { font-weight: 700; font-size: 15px; }
  .sub { font-size: 11px; color: var(--sub); margin-top: 2px; }
  .pill {
    font-size: 11px; font-weight: 700; padding: 4px 10px; border-radius: 999px;
    background: #0E291B; color: var(--green); border: 1px solid #1E4D32; white-space: nowrap;
  }
  .pill.warn { background: #2E210C; color: var(--amber); border-color: #5C4217; }
  .pill.err { background: #2E121B; color: var(--red); border-color: #5E2235; }
  .wallet-bar {
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;
    background: var(--surf); border: 1px solid var(--bd); border-radius: 14px; padding: 12px 14px;
    margin-bottom: 10px;
  }
  .wallet-num { font-size: 24px; font-weight: 800; color: var(--lime); font-family: ui-monospace, monospace; }
  .room-badge {
    font-size: 12px; font-weight: 700; padding: 4px 10px; border-radius: 8px;
    background: var(--alt); color: var(--cyan); border: 1px solid var(--bd);
  }
  .prog-wrap { width: 100%; margin-top: 4px; }
  .prog-lbl { display: flex; justify-content: space-between; font-size: 11px; color: var(--sub); margin-bottom: 4px; }
  .prog-track { width: 100%; height: 7px; background: #080B10; border-radius: 99px; overflow: hidden; }
  .prog-fill { height: 100%; background: linear-gradient(90deg, var(--cyan), var(--lime)); border-radius: 99px; transition: width 0.4s; }
  .grid4 { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 10px; }
  .kpi {
    background: var(--surf); border: 1px solid var(--bd); border-radius: 12px; padding: 10px 12px;
  }
  .kpi-t { font-size: 11px; color: var(--sub); }
  .kpi-v { font-size: 18px; font-weight: 800; font-family: ui-monospace, monospace; margin: 3px 0 2px; }
  .kpi-s { font-size: 11px; color: var(--dim); }
  .card {
    background: var(--surf); border: 1px solid var(--bd); border-radius: 14px;
    padding: 12px 14px; margin-bottom: 10px;
  }
  .card-h { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
  .card-t { font-size: 13px; font-weight: 700; display: flex; align-items: center; gap: 7px; }
  .card-t::before { content: ""; width: 3px; height: 13px; background: var(--lime); border-radius: 2px; }
  .card-sub { font-size: 11px; color: var(--dim); }
  .hero {
    border-left: 4px solid var(--lime); padding-left: 10px;
  }
  .hero-act { font-size: 16px; font-weight: 800; margin: 3px 0; }
  .hero-rsn { font-size: 12px; color: var(--sub); }
  .gauge-meta { display: flex; justify-content: space-between; font-size: 11px; font-family: ui-monospace, monospace; color: var(--sub); margin: 8px 0 4px; flex-wrap: wrap; gap: 6px; }
  .gauge-track { position: relative; height: 12px; background: #080B10; border-radius: 99px; overflow: hidden; border: 1px solid var(--bd); }
  .gauge-fill { position: absolute; top: 0; bottom: 0; background: rgba(56,189,248,0.28); border-radius: 99px; }
  .gauge-pin { position: absolute; top: -1px; bottom: -1px; width: 3px; border-radius: 2px; }
  .screen-box { position: relative; background: #080B10; border-radius: 10px; overflow: hidden; border: 1px solid var(--bd); }
  .screen-box img { width: 100%; display: block; object-fit: contain; }
  .btn-sm {
    background: var(--alt); color: var(--fg); border: 1px solid var(--bd); border-radius: 7px;
    padding: 4px 10px; font-size: 11px; font-weight: 600; cursor: pointer;
  }
  .btn-sm.on { background: var(--lime-bg); color: var(--lime); border-color: var(--lime); }
  .seg-row { display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
  .seg-group { display: inline-flex; gap: 4px; flex-wrap: wrap; }
  .seg-btn {
    background: #0D121B; color: var(--sub); border: 1px solid var(--bd); border-radius: 7px;
    padding: 3px 9px; font-size: 11px; font-weight: 600; cursor: pointer; white-space: nowrap;
  }
  .seg-btn.active { background: var(--lime-bg); color: var(--lime); border-color: var(--lime); }
  .seg-btn.cyan.active { background: #10253A; color: var(--cyan); border-color: var(--cyan); }
  .chart-stats {
    display: flex; justify-content: space-between; gap: 6px; flex-wrap: wrap;
    font-size: 11px; color: var(--sub); font-family: ui-monospace, monospace;
    margin-bottom: 6px; padding: 5px 8px; background: #0B1019; border-radius: 8px; border: 1px solid rgba(37,48,71,0.6);
  }
  .tbl-wrap {
    max-height: 520px; overflow-y: auto; -webkit-overflow-scrolling: touch;
    border-radius: 10px; border: 1px solid rgba(37,48,71,0.65); background: #0C111B;
  }
  .tbl-wrap.expanded { max-height: none; }
  table { width: 100%; border-collapse: collapse; font-size: 12px; }
  th {
    position: sticky; top: 0; z-index: 2; background: #121A28;
    text-align: left; color: var(--dim); font-weight: 600; padding: 7px 6px;
    border-bottom: 1px solid var(--bd); font-size: 11px;
  }
  td { padding: 7px 6px; border-bottom: 1px solid rgba(37,48,71,0.45); font-family: ui-monospace, monospace; vertical-align: top; }
  td.cn { font-family: inherit; }
  .sub-cell { font-size: 10px; color: var(--dim); margin-top: 2px; font-family: ui-monospace, monospace; }
  .hist-foot { display: flex; justify-content: center; gap: 8px; margin-top: 8px; }
  .pos { color: var(--green); font-weight: 700; }
  .lime { color: var(--lime); font-weight: 700; }
  .neg { color: var(--red); font-weight: 700; }
  .muted { color: var(--sub); }
  .log-list { max-height: 190px; overflow-y: auto; font-size: 11px; font-family: ui-monospace, monospace; }
  .log-row { padding: 4px 0; border-bottom: 1px solid rgba(37,48,71,0.35); color: #CBD5E1; }
  .log-ts { color: var(--dim); margin-right: 6px; }
  .foot { text-align: center; font-size: 11px; color: var(--dim); margin-top: 8px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="hdr">
    <div>
      <div class="brand"><span class="tag">PHAETHON</span><span class="title">拍卖大亨 · 局域网实时监控</span></div>
      <div class="sub" id="hdrSub">正在连接电脑端...</div>
    </div>
    <span class="pill" id="livePill">● 连接中</span>
  </div>

  <div class="wallet-bar">
    <div>
      <div class="kpi-t">当前竞拍硬币余额</div>
      <div class="wallet-num" id="walletVal">--</div>
    </div>
    <div style="text-align:right">
      <div class="room-badge" id="roomBadge">--</div>
      <div class="sub" id="phaseBadge" style="margin-top:4px">--</div>
    </div>
    <div class="prog-wrap" id="progWrap" style="display:none">
      <div class="prog-lbl"><span id="progLeft">升场进度</span><span id="progRight">--</span></div>
      <div class="prog-track"><div class="prog-fill" id="progFill" style="width:0%"></div></div>
    </div>
  </div>

  <div class="grid4">
    <div class="kpi"><div class="kpi-t">累计净收益</div><div class="kpi-v" id="kNet">--</div><div class="kpi-s" id="kNetSub">--</div></div>
    <div class="kpi"><div class="kpi-t">获拍 / 弃标</div><div class="kpi-v" id="kWL" style="color:var(--lime)">--</div><div class="kpi-s" id="kWLSub">--</div></div>
    <div class="kpi"><div class="kpi-t">场均净收益</div><div class="kpi-v" id="kAvg" style="color:var(--cyan)">--</div><div class="kpi-s" id="kAvgSub">--</div></div>
    <div class="kpi"><div class="kpi-t">当前阶段</div><div class="kpi-v" id="kStage" style="font-size:15px">--</div><div class="kpi-s" id="kStageSub">--</div></div>
  </div>

  <div class="card">
    <div class="card-h"><span class="card-t">当前模型决策与估值</span><span class="card-sub" id="valTag">--</span></div>
    <div class="hero" id="heroBox">
      <div class="hero-act" id="heroTitle">等待进入对局...</div>
      <div class="hero-rsn" id="heroReason">只读监控模式，每 2 秒自动同步电脑端状态</div>
    </div>
    <div class="gauge-meta" id="gaugeMeta"></div>
    <div class="gauge-track" id="gaugeTrack" style="display:none">
      <div class="gauge-fill" id="gFill"></div>
      <div class="gauge-pin" id="gMean" style="background:var(--cyan)"></div>
      <div class="gauge-pin" id="gBstar" style="background:var(--lime)"></div>
      <div class="gauge-pin" id="gCurr" style="background:var(--red)"></div>
    </div>
  </div>

  <div class="card">
    <div class="card-h">
      <span class="card-t" id="eqTitle">累计净收益曲线</span>
      <div class="seg-group">
        <button class="seg-btn cyan active" id="mCum" onclick="setChartMode('cum')">累计收益</button>
        <button class="seg-btn cyan" id="mBal" onclick="setChartMode('bal')">余额走势</button>
      </div>
    </div>
    <div class="seg-row">
      <div class="seg-group">
        <button class="seg-btn active" id="rAll" onclick="setChartRange('all')">全部</button>
        <button class="seg-btn" id="r100" onclick="setChartRange('100')">近 100 局</button>
        <button class="seg-btn" id="r30" onclick="setChartRange('30')">近 30 局</button>
      </div>
      <span class="card-sub" id="eqSub">全部 0 局</span>
    </div>
    <div class="chart-stats" id="eqStats">等待加载历史曲线...</div>
    <svg id="eqSvg" viewBox="0 0 600 175" style="width:100%;height:165px;display:block;background:#080B10;border-radius:10px;border:1px solid var(--bd)"></svg>
  </div>

  <div class="card">
    <div class="card-h">
      <span class="card-t">实时游戏画面预览</span>
      <button class="btn-sm on" id="btnScreen" onclick="toggleScreen()">实时刷新: 开</button>
    </div>
    <div class="screen-box" id="screenBox">
      <img id="screenImg" alt="游戏实时画面" />
    </div>
  </div>

  <div class="card">
    <div class="card-h">
      <span class="card-t">全部历史对局记录</span>
      <span class="card-sub" id="histCount">--</span>
    </div>
    <div class="seg-row">
      <div class="seg-group">
        <button class="seg-btn active" id="fAll" onclick="setHistFilter('all')">全部</button>
        <button class="seg-btn" id="fWon" onclick="setHistFilter('won')">获拍</button>
        <button class="seg-btn" id="fBig" onclick="setHistFilter('big')">大额≥3万</button>
        <button class="seg-btn" id="fLoss" onclick="setHistFilter('loss')">亏损</button>
      </div>
      <button class="seg-btn" id="btnExpandBox" onclick="toggleHistExpand()">展开全页</button>
    </div>
    <div class="tbl-wrap" id="histWrap">
      <table>
        <thead><tr><th style="width:42px">#</th><th style="width:62px">时间</th><th>场次 / 战果</th><th style="text-align:right">净收益 / 余额</th></tr></thead>
        <tbody id="histBody"><tr><td colspan="4" class="muted">暂无对局记录</td></tr></tbody>
      </table>
    </div>
    <div class="hist-foot" id="histFoot" style="display:none"></div>
  </div>

  <div class="card">
    <div class="card-h"><span class="card-t">最近执行日志</span><span class="card-sub">最新 15 条</span></div>
    <div class="log-list" id="logList"></div>
  </div>

  <div class="foot">PHAETHON 局域网只读监控 · 仅限同 Wi-Fi 查看进度 · <span id="lastSync">--</span></div>
</div>

<script>
let screenOn = true;
let chartRange = 'all';   // 'all' | '100' | '30'
let chartMode = 'cum';    // 'cum' | 'bal'
let histFilter = 'all';   // 'all' | 'won' | 'big' | 'loss'
let histShowAll = false;
let histExpandedBox = false;
let lastData = null;
let lastHistSig = '';

function fmt(n) { return (n === null || n === undefined) ? '--' : Number(n).toLocaleString('en-US'); }
function fmtSigned(n) {
  if (n === null || n === undefined) return '--';
  n = Math.round(Number(n));
  return (n > 0 ? '+' : '') + n.toLocaleString('en-US');
}
function fmtWan(n, signed) {
  if (n === null || n === undefined) return '--';
  const v = Number(n);
  const abs = Math.abs(v);
  const sign = signed ? (v > 0 ? '+' : (v < 0 ? '-' : '')) : (v < 0 ? '-' : '');
  if (abs >= 1000000) return sign + (abs / 10000).toFixed(1) + '万';
  if (abs >= 10000) return sign + (abs / 10000).toFixed(1) + '万';
  if (abs >= 1000) return sign + (abs / 1000).toFixed(1) + 'k';
  return sign + Math.round(abs);
}
function fmtTime(ts) {
  if (!ts) return '--';
  const d = new Date(ts * 1000);
  return d.toTimeString().slice(0, 8);
}
function fmtMatchTime(ts, refDayKey) {
  if (!ts) return '--';
  const d = new Date(ts * 1000);
  const hm = String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0');
  const dayKey = `${d.getMonth()+1}/${d.getDate()}`;
  if (refDayKey && dayKey !== refDayKey) {
    return `${String(d.getMonth()+1).padStart(2,'0')}/${String(d.getDate()).padStart(2,'0')} ${hm}`;
  }
  return hm;
}

function toggleScreen() {
  screenOn = !screenOn;
  const b = document.getElementById('btnScreen');
  b.textContent = '实时刷新: ' + (screenOn ? '开' : '暂停');
  b.className = 'btn-sm' + (screenOn ? ' on' : '');
  document.getElementById('screenBox').style.opacity = screenOn ? '1' : '0.45';
  if (screenOn) refreshFrame();
}

function refreshFrame() {
  if (!screenOn) return;
  document.getElementById('screenImg').src = '/api/frame.jpg?t=' + Date.now();
}

function setChartRange(r) {
  chartRange = r;
  document.getElementById('rAll').className = 'seg-btn' + (r === 'all' ? ' active' : '');
  document.getElementById('r100').className = 'seg-btn' + (r === '100' ? ' active' : '');
  document.getElementById('r30').className = 'seg-btn' + (r === '30' ? ' active' : '');
  if (lastData) drawEquity(lastData.profits || [], lastData.balances || []);
}

function setChartMode(m) {
  chartMode = m;
  document.getElementById('mCum').className = 'seg-btn cyan' + (m === 'cum' ? ' active' : '');
  document.getElementById('mBal').className = 'seg-btn cyan' + (m === 'bal' ? ' active' : '');
  document.getElementById('eqTitle').textContent = (m === 'cum') ? '累计净收益曲线' : '账户实际余额曲线';
  if (lastData) drawEquity(lastData.profits || [], lastData.balances || []);
}

function setHistFilter(f) {
  histFilter = f;
  histShowAll = false;
  ['all','won','big','loss'].forEach(k => {
    const id = 'f' + k.charAt(0).toUpperCase() + k.slice(1);
    document.getElementById(id).className = 'seg-btn' + (f === k ? ' active' : '');
  });
  lastHistSig = '';
  if (lastData) renderHistoryTable(lastData, true);
}

function toggleHistExpand() {
  histExpandedBox = !histExpandedBox;
  const wrap = document.getElementById('histWrap');
  const btn = document.getElementById('btnExpandBox');
  wrap.className = 'tbl-wrap' + (histExpandedBox ? ' expanded' : '');
  btn.textContent = histExpandedBox ? '折叠滚屏' : '展开全页';
  btn.className = 'seg-btn' + (histExpandedBox ? ' active' : '');
}

function showAllHistRows() {
  histShowAll = true;
  lastHistSig = '';
  if (lastData) renderHistoryTable(lastData, true);
}

function drawEquity(profits, balances) {
  const svg = document.getElementById('eqSvg');
  const statsEl = document.getElementById('eqStats');
  const subEl = document.getElementById('eqSub');
  if (!profits || profits.length === 0) {
    svg.innerHTML = '<text x="300" y="92" fill="#64748B" font-size="13" text-anchor="middle">等待对局结算后生成收益曲线...</text>';
    statsEl.textContent = '暂无历史对局数据';
    subEl.textContent = '共 0 局';
    return;
  }

  const totalN = profits.length;
  const limitN = chartRange === '30' ? 30 : (chartRange === '100' ? 100 : totalN);
  const startIdx = Math.max(0, totalN - limitN);
  const W = 600, H = 175, padL = 58, padR = 14, padT = 16, padB = 22;

  if (chartMode === 'bal') {
    const ptsRaw = [];
    for (let i = startIdx; i < totalN; i++) {
      const b = balances && balances[i];
      if (b !== null && b !== undefined && Number(b) > 0) {
        ptsRaw.push({ seq: i + 1, val: Number(b) });
      }
    }
    if (ptsRaw.length === 0) {
      svg.innerHTML = '<text x="300" y="92" fill="#64748B" font-size="13" text-anchor="middle">暂无余额历史记录</text>';
      statsEl.textContent = '暂无余额数据';
      return;
    }
    const vals = ptsRaw.map(p => p.val);
    const minRaw = Math.min(...vals), maxRaw = Math.max(...vals);
    const spanRaw = Math.max(10000, maxRaw - minRaw);
    const minV = Math.max(0, minRaw - spanRaw * 0.12);
    const maxV = maxRaw + spanRaw * 0.12;
    const span = Math.max(1, maxV - minV);
    const yOf = v => padT + (maxV - v) / span * (H - padT - padB);
    const n = ptsRaw.length;
    const xOf = i => n === 1 ? (padL + W - padR) / 2 : padL + i * (W - padL - padR) / (n - 1);

    const deltaBal = vals[vals.length - 1] - vals[0];
    const deltaCol = deltaBal >= 0 ? 'var(--green)' : 'var(--red)';
    subEl.textContent = `#${ptsRaw[0].seq} ~ #${ptsRaw[n - 1].seq} (${n} 局)`;
    statsEl.innerHTML =
      `<span>区间变化 <b style="color:${deltaCol}">${fmtSigned(deltaBal)}</b></span>` +
      `<span>最高 <b>${fmtWan(maxRaw, false)}</b></span>` +
      `<span>最低 <b>${fmtWan(minRaw, false)}</b></span>`;

    let html = `<defs><linearGradient id="balGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#38BDF8" stop-opacity="0.32"/><stop offset="100%" stop-color="#38BDF8" stop-opacity="0.02"/></linearGradient></defs>`;
    [0, 0.5, 1].forEach(frac => {
      const gv = minV + frac * (maxV - minV);
      const gy = yOf(gv);
      html += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W-padR}" y2="${gy.toFixed(1)}" stroke="#1E293B" stroke-dasharray="3 4"/>`;
      html += `<text x="${padL - 6}" y="${(gy + 3.5).toFixed(1)}" fill="#64748B" font-size="10" text-anchor="end">${fmtWan(gv, false)}</text>`;
    });
    const linePts = ptsRaw.map((p, i) => `${xOf(i).toFixed(1)},${yOf(p.val).toFixed(1)}`).join(' ');
    const baseY = (H - padB).toFixed(1);
    const areaPts = `${xOf(0).toFixed(1)},${baseY} ${linePts} ${xOf(n - 1).toFixed(1)},${baseY}`;
    html += `<polygon points="${areaPts}" fill="url(#balGrad)"/>`;
    html += `<polyline fill="none" stroke="#38BDF8" stroke-width="2.4" stroke-linejoin="round" points="${linePts}"/>`;
    const lastX = xOf(n - 1), lastY = yOf(vals[n - 1]);
    html += `<circle cx="${lastX.toFixed(1)}" cy="${lastY.toFixed(1)}" r="4" fill="#D4FF00" stroke="#080B10" stroke-width="1.5"/>`;
    // X-axis sequence ticks
    const midIdx = Math.floor((n - 1) / 2);
    html += `<text x="${padL}" y="${H - 5}" fill="#64748B" font-size="10" text-anchor="start">#${ptsRaw[0].seq}</text>`;
    if (n > 2) html += `<text x="${xOf(midIdx).toFixed(1)}" y="${H - 5}" fill="#64748B" font-size="10" text-anchor="middle">#${ptsRaw[midIdx].seq}</text>`;
    html += `<text x="${W - padR}" y="${H - 5}" fill="#64748B" font-size="10" text-anchor="end">#${ptsRaw[n - 1].seq}</text>`;
    svg.innerHTML = html;
    return;
  }

  // Cumulative P&L mode (true running sum from match #1!)
  const allCum = [];
  let running = 0;
  for (const p of profits) { running += p; allCum.push(running); }
  const sliceProf = profits.slice(startIdx);
  const sliceCum = allCum.slice(startIdx);
  const n = sliceCum.length;
  const baseBefore = startIdx > 0 ? allCum[startIdx - 1] : 0;
  const periodDelta = sliceCum[n - 1] - baseBefore;
  const maxCum = Math.max(...sliceCum);
  const minCum = Math.min(...sliceCum);

  const deltaCol = periodDelta >= 0 ? 'var(--green)' : 'var(--red)';
  subEl.textContent = (chartRange === 'all') ? `全部 #1 ~ #${totalN} (${totalN} 局)` : `#${startIdx + 1} ~ #${totalN} (近 ${n} 局)`;
  statsEl.innerHTML =
    `<span>区间净赚 <b style="color:${deltaCol}">${fmtSigned(periodDelta)}</b></span>` +
    `<span>累计峰值 <b style="color:var(--green)">${fmtWan(maxCum, true)}</b></span>` +
    `<span>累计低谷 <b style="color:${minCum < 0 ? 'var(--red)' : 'var(--fg)'}">${fmtWan(minCum, true)}</b></span>`;

  const allVals = [0, ...sliceCum, ...sliceProf];
  const minRaw = Math.min(...allVals), maxRaw = Math.max(...allVals);
  const spanRaw = Math.max(10000, maxRaw - minRaw);
  const minV = minRaw - spanRaw * 0.08;
  const maxV = maxRaw + spanRaw * 0.10;
  const span = Math.max(1, maxV - minV);
  const yOf = v => padT + (maxV - v) / span * (H - padT - padB);
  const y0 = yOf(0);
  const xOf = i => n === 1 ? (padL + W - padR) / 2 : padL + i * (W - padL - padR) / (n - 1);
  const bw = Math.max(2, Math.min(12, (W - padL - padR) / Math.max(1, n) * 0.45));

  let html = '';
  [minV, 0, maxV].forEach((gv, idx) => {
    const gy = yOf(gv);
    if (idx === 1) {
      html += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W-padR}" y2="${gy.toFixed(1)}" stroke="#334155" stroke-dasharray="4 4"/>`;
      html += `<text x="${padL - 6}" y="${(gy + 3.5).toFixed(1)}" fill="#94A3B8" font-size="10" text-anchor="end">0</text>`;
    } else {
      html += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${W-padR}" y2="${gy.toFixed(1)}" stroke="#1E293B" stroke-dasharray="2 4"/>`;
      if (Math.abs(gy - y0) >= 13) {
        html += `<text x="${padL - 6}" y="${(gy + 3.5).toFixed(1)}" fill="#64748B" font-size="10" text-anchor="end">${fmtWan(gv, true)}</text>`;
      }
    }
  });

  sliceProf.forEach((p, i) => {
    const x = xOf(i), y = yOf(p);
    const top = Math.min(y, y0), h = Math.max(1.5, Math.abs(y - y0));
    const col = p >= 0 ? 'rgba(34,197,94,0.42)' : 'rgba(244,63,94,0.50)';
    html += `<rect x="${(x - bw/2).toFixed(1)}" y="${top.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" fill="${col}" rx="1.5"/>`;
  });

  const pts = sliceCum.map((v, i) => `${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');
  const lineCol = sliceCum[n - 1] >= 0 ? '#D4FF00' : '#F43F5E';
  html += `<polyline fill="none" stroke="${lineCol}" stroke-width="2.4" stroke-linejoin="round" points="${pts}"/>`;
  const lastX = xOf(n - 1), lastY = yOf(sliceCum[n - 1]);
  html += `<circle cx="${lastX.toFixed(1)}" cy="${lastY.toFixed(1)}" r="4" fill="${lineCol}" stroke="#080B10" stroke-width="1.5"/>`;

  // X-axis sequence ticks
  const midIdx = Math.floor((n - 1) / 2);
  html += `<text x="${padL}" y="${H - 5}" fill="#64748B" font-size="10" text-anchor="start">#${startIdx + 1}</text>`;
  if (n > 2) html += `<text x="${xOf(midIdx).toFixed(1)}" y="${H - 5}" fill="#64748B" font-size="10" text-anchor="middle">#${startIdx + 1 + midIdx}</text>`;
  html += `<text x="${W - padR}" y="${H - 5}" fill="#64748B" font-size="10" text-anchor="end">#${totalN}</text>`;
  svg.innerHTML = html;
}

function renderHistoryTable(d, force) {
  const allRows = d.all_matches || d.recent_matches || [];
  const st = d.stats || {};
  const total = st.total || allRows.length;
  const firstSeq = allRows.length ? allRows[0].seq : 0;
  const sig = `${total}|${firstSeq}|${histFilter}|${histShowAll}`;
  if (!force && sig === lastHistSig) return;
  lastHistSig = sig;

  let filtered = allRows;
  if (histFilter === 'won') filtered = allRows.filter(r => r.won);
  else if (histFilter === 'big') filtered = allRows.filter(r => Math.abs(r.profit || 0) >= 30000);
  else if (histFilter === 'loss') filtered = allRows.filter(r => (r.profit || 0) < 0);

  const labelMap = { all: '全部', won: '获拍', big: '大额≥3万', loss: '亏损' };
  document.getElementById('histCount').textContent =
    histFilter === 'all' ? `共 ${total} 局 (已显示全部)` : `${labelMap[histFilter]} ${filtered.length} / 共 ${total} 局`;

  const tbody = document.getElementById('histBody');
  const foot = document.getElementById('histFoot');
  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="4" class="muted" style="text-align:center;padding:16px">当前筛选条件下无对局记录</td></tr>';
    foot.style.display = 'none';
    return;
  }

  let refDayKey = null;
  if (allRows[0] && allRows[0].ts) {
    const rd = new Date(allRows[0].ts * 1000);
    refDayKey = `${rd.getMonth()+1}/${rd.getDate()}`;
  }

  const maxInitial = 250;
  const displayRows = (!histShowAll && filtered.length > maxInitial) ? filtered.slice(0, maxInitial) : filtered;
  tbody.innerHTML = displayRows.map(r => {
    const cls = r.profit > 0 ? (r.won ? 'lime' : 'pos') : (r.profit < 0 ? 'neg' : 'muted');
    const metaParts = [r.room || '大众场'];
    if (r.model_v_mean) metaParts.push('估 ' + fmtWan(r.model_v_mean, false));
    if (r.box_value) metaParts.push('真 ' + fmtWan(r.box_value, false));
    const balLine = (r.balance_after !== null && r.balance_after !== undefined)
      ? `<div class="sub-cell">余 ${fmtWan(r.balance_after, false)}</div>` : '';
    return `<tr>` +
      `<td class="muted">#${r.seq}</td>` +
      `<td class="muted">${fmtMatchTime(r.ts, refDayKey)}</td>` +
      `<td class="cn"><div class="${cls}">${r.outcome}</div><div class="sub-cell">${metaParts.join(' · ')}</div></td>` +
      `<td style="text-align:right"><div class="${cls}">${fmtSigned(r.profit)}</div>${balLine}</td>` +
      `</tr>`;
  }).join('');

  if (!histShowAll && filtered.length > maxInitial) {
    foot.style.display = 'flex';
    foot.innerHTML = `<button class="btn-sm" onclick="showAllHistRows()">展开剩余 ${filtered.length - maxInitial} 局 (共 ${filtered.length} 局)</button>`;
  } else {
    foot.style.display = 'none';
  }
}

async function poll() {
  try {
    const res = await fetch('/api/status', { cache: 'no-store' });
    const d = await res.json();
    lastData = d;
    const age = d.heartbeat_age_sec;
    const pill = document.getElementById('livePill');
    if (d.running && age !== null && age < 20) {
      pill.textContent = d.auto_click ? '● 全自动运行中' : '● 辅助监控中';
      pill.className = 'pill';
    } else if (d.running) {
      pill.textContent = '● 心跳延迟 ' + Math.round(age || 0) + 's';
      pill.className = 'pill warn';
    } else {
      pill.textContent = '● 已暂停待机';
      pill.className = 'pill warn';
    }

    document.getElementById('hdrSub').textContent =
      `已运行 ${d.uptime_text || '--'} · 窗口 ${d.window_title || '未锁定'} · 止损 ${fmt(d.bid_cap)}`;
    document.getElementById('walletVal').textContent = d.balance ? fmt(d.balance) : '--';
    document.getElementById('roomBadge').textContent =
      `${d.room || '大众场'}${d.auto_room_switch ? ' · 自动换场开' : ''}`;
    document.getElementById('phaseBadge').textContent =
      `${d.phase_cn || '--'} ${d.seconds_left > 0 && d.in_round ? Math.round(d.seconds_left)+'s' : ''}`;

    // Room upgrade progress bar
    const pw = document.getElementById('progWrap');
    if (d.auto_room_switch && d.next_upgrade_target && d.balance) {
      pw.style.display = 'block';
      const pct = Math.max(0, Math.min(100, d.balance / d.next_upgrade_target * 100));
      document.getElementById('progLeft').textContent = `距自动升入「${d.next_upgrade_room}」进度`;
      document.getElementById('progRight').textContent = `${fmt(d.balance)} / ${fmt(d.next_upgrade_target)} (${pct.toFixed(1)}%)`;
      document.getElementById('progFill').style.width = pct.toFixed(1) + '%';
    } else {
      pw.style.display = 'none';
    }

    // KPIs
    const st = d.stats || {};
    const kNet = document.getElementById('kNet');
    kNet.textContent = fmtSigned(st.net_sum || 0);
    kNet.style.color = (st.net_sum || 0) >= 0 ? 'var(--green)' : 'var(--red)';
    document.getElementById('kNetSub').textContent = `盈 ${st.pos_cnt||0} / 亏 ${st.neg_cnt||0} · 共 ${st.total||0} 局`;
    document.getElementById('kWL').textContent = `${st.won_cnt||0} 赢 / ${st.lost_cnt||0} 让`;
    document.getElementById('kWLSub').textContent = `正收益占比 ${(st.pos_rate||0).toFixed(0)}%`;
    document.getElementById('kAvg').textContent = fmtSigned(st.avg_profit || 0);
    document.getElementById('kAvgSub').textContent = `佳 ${fmtWan(st.best_profit || 0, true)} · 差 ${fmtWan(st.worst_profit || 0, true)}`;
    document.getElementById('kStage').textContent = d.phase_cn || '--';
    document.getElementById('kStageSub').textContent = `R${d.round_num||1} · 剩 ${Math.max(0,5-(d.my_bids_used||0))}/5 次 · 投入 ${fmt(d.sunk_cost||0)}`;

    // Decision & Valuation
    document.getElementById('heroTitle').textContent = d.hero_title || '等待对局状态...';
    document.getElementById('heroReason').textContent = d.hero_reason || '';
    const v = d.valuation;
    const gt = document.getElementById('gaugeTrack');
    const gm = document.getElementById('gaugeMeta');
    if (v && v.v_mean) {
      document.getElementById('valTag').textContent = v.god_clue ? '★ 神级线索生效' : `σ/μ ${(v.uncertainty*100).toFixed(0)}%`;
      gm.innerHTML = `<span>P10 ${fmt(v.p10)}</span><span style="color:var(--cyan)">E[V] ${fmt(v.v_mean)}</span><span style="color:var(--lime)">B* ${fmt(v.b_star)}</span><span>现价 ${fmt(d.curr_bid||0)}</span>`;
      const lo = Math.min(v.p10, d.curr_bid || v.p10) * 0.85;
      const hi = Math.max(v.p90, v.b_star || 0, d.curr_bid || 0) * 1.1;
      const sp = Math.max(1, hi - lo);
      const pctOf = x => Math.max(0, Math.min(100, (x - lo) / sp * 100));
      document.getElementById('gFill').style.left = pctOf(v.p10) + '%';
      document.getElementById('gFill').style.width = Math.max(2, pctOf(v.p90) - pctOf(v.p10)) + '%';
      document.getElementById('gMean').style.left = pctOf(v.v_mean) + '%';
      document.getElementById('gBstar').style.left = pctOf(v.b_star || v.v_mean) + '%';
      document.getElementById('gCurr').style.display = d.curr_bid > 0 ? 'block' : 'none';
      document.getElementById('gCurr').style.left = pctOf(d.curr_bid || 0) + '%';
      gt.style.display = 'block';
    } else {
      document.getElementById('valTag').textContent = d.room || '--';
      gm.innerHTML = '';
      gt.style.display = 'none';
    }

    drawEquity(d.profits || [], d.balances || []);
    renderHistoryTable(d, false);

    // Recent actions
    const logs = d.recent_events || [];
    document.getElementById('logList').innerHTML = logs.length
      ? logs.map(e => `<div class="log-row"><span class="log-ts">${fmtTime(e.ts)}</span>${e.text}</div>`).join('')
      : '<div class="log-row muted">暂无动作日志</div>';

    document.getElementById('lastSync').textContent = '更新于 ' + fmtTime(Date.now() / 1000);
  } catch (err) {
    const pill = document.getElementById('livePill');
    pill.textContent = '● 连接断开';
    pill.className = 'pill err';
  }
}

poll();
refreshFrame();
setInterval(poll, 2000);
setInterval(refreshFrame, 3000);
</script>
</body>
</html>
"""


# ============================================================================
# 4. Threaded Read-Only LAN HTTP Monitor Server
# ============================================================================
class LANMonitorServer:
    """Background daemon HTTP server serving live read-only progress over LAN."""

    def __init__(
        self,
        status_provider: Callable[[], Dict[str, Any]],
        frame_path: str,
        preferred_port: int = 8765,
    ):
        self.status_provider = status_provider
        self.frame_path = frame_path
        self.preferred_port = preferred_port
        self.port: int = preferred_port
        self.ip_candidates: List[str] = detect_lan_ipv4_candidates()
        self.selected_ip: str = self.ip_candidates[0]
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        return f"http://{self.selected_ip}:{self.port}"

    def set_ip(self, ip: str) -> str:
        self.selected_ip = ip
        return self.url

    def refresh_ips(self) -> List[str]:
        self.ip_candidates = detect_lan_ipv4_candidates()
        if self.selected_ip not in self.ip_candidates:
            self.selected_ip = self.ip_candidates[0]
        return self.ip_candidates

    def _encode_latest_frame_jpeg(self) -> Optional[bytes]:
        if not os.path.exists(self.frame_path):
            return None
        try:
            with Image.open(self.frame_path) as im:
                rgb = im.convert("RGB")
                if rgb.width > 960:
                    h = int(round(rgb.height * 960.0 / rgb.width))
                    rgb = rgb.resize((960, h), Image.BILINEAR)
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=72, optimize=True)
                return buf.getvalue()
        except Exception:
            return None

    def start(self) -> bool:
        if self._httpd is not None:
            return True

        monitor = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return  # Keep console clean

            def _send(self, code: int, ctype: str, body: bytes) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    self._send(200, "text/html; charset=utf-8", MOBILE_DASHBOARD_HTML.encode("utf-8"))
                elif path == "/api/status":
                    try:
                        payload = monitor.status_provider()
                        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                        self._send(200, "application/json; charset=utf-8", data)
                    except Exception as exc:
                        data = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                        self._send(500, "application/json; charset=utf-8", data)
                elif path == "/api/frame.jpg":
                    jpg = monitor._encode_latest_frame_jpeg()
                    if jpg:
                        self._send(200, "image/jpeg", jpg)
                    else:
                        self._send(404, "text/plain; charset=utf-8", b"no frame yet")
                else:
                    self._send(404, "text/plain; charset=utf-8", b"not found")

        for p in range(self.preferred_port, self.preferred_port + 15):
            try:
                httpd = ThreadingHTTPServer(("0.0.0.0", p), Handler)
                httpd.daemon_threads = True
                self.port = p
                self._httpd = httpd
                self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                self._thread.start()
                return True
            except OSError:
                continue
        return False

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
            self._thread = None
