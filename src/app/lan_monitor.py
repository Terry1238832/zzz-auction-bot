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
import secrets
import hmac
import hashlib
import gzip
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import csv
import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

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

    # Method 1a (macOS): Parse `route` + `ifconfig` so real Wi-Fi/Ethernet (`en0`..) beat VPN/Clash `utun*`!
    if sys.platform == "darwin":
        default_iface = ""
        try:
            r_out = subprocess.check_output(
                ["route", "-n", "get", "default"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.0,
            )
            m_if = re.search(r"interface:\s*(\S+)", r_out)
            if m_if:
                default_iface = m_if.group(1).strip()
        except Exception:
            pass

        try:
            if_out = subprocess.check_output(
                ["ifconfig"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2.5,
            )
            blocks = re.split(r"\n(?=[a-zA-Z0-9]+:)", if_out)
            virt_prefixes = (
                "lo", "utun", "awdl", "llw", "anpi", "ap", "bridge",
                "vmnet", "vmenet", "feth", "gif", "stf", "ppp", "ipsec", "tun", "tap",
            )
            for blk in blocks:
                m_hdr = re.match(r"^([a-zA-Z0-9]+):\s+flags=\d+<([^>]*)>", blk)
                if not m_hdr:
                    continue
                iface, flags = m_hdr.group(1), m_hdr.group(2)
                if "UP" not in flags or "RUNNING" not in flags:
                    continue
                is_virtual = iface.startswith(virt_prefixes)
                is_en = bool(re.match(r"^en\d+$", iface))
                ips = re.findall(r"^\s+inet\s+([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)\b", blk, flags=re.M)
                for ip in ips:
                    if not _is_rfc1918(ip):
                        continue
                    if is_en and iface == default_iface:
                        add(ip, 5)
                    elif iface == "en0":
                        add(ip, 10)
                    elif is_en and not ip.endswith(".1"):
                        add(ip, 14)
                    elif not is_virtual and not ip.endswith(".1"):
                        add(ip, 30)
                    elif not is_virtual:
                        add(ip, 65)
                    else:
                        add(ip, 85)
        except Exception:
            pass
    elif sys.platform == "win32":
        # Method 1b (Windows): Parse `ipconfig` to identify adapters with an IPv4 Default Gateway!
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
# 3. Mobile Console Asset Loader & Admin PIN Auth (Public-Site Safe)
# ============================================================================
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.abspath(os.path.join(_APP_DIR, "..", ".."))
_CONSOLE_HTML_PATH = os.path.join(_APP_DIR, "mobile_console.html")
_APP_ICON_PATH = os.path.join(_ROOT_DIR, "assets", "AppIcon.png")
_ICONS_DIR = os.path.join(_ROOT_DIR, "data", "icons")
_AUTH_PATH = os.path.join(_ROOT_DIR, "data", ".web_admin.json")

_HTML_CACHE: Tuple[float, bytes, bytes] = (0.0, b"", b"")  # (mtime, raw, gzipped)


def _load_mobile_console_bytes() -> Tuple[bytes, bytes]:
    global _HTML_CACHE
    try:
        mt = os.path.getmtime(_CONSOLE_HTML_PATH)
        if _HTML_CACHE[1] and _HTML_CACHE[0] == mt:
            return _HTML_CACHE[1], _HTML_CACHE[2]
        with open(_CONSOLE_HTML_PATH, "rb") as f:
            data = f.read()
        gz = gzip.compress(data, compresslevel=6)
        _HTML_CACHE = (mt, data, gz)
        return data, gz
    except OSError:
        raw = b"<!doctype html><meta charset=utf-8><body style=\"background:#080a0f;color:#f1f5f9;font-family:sans-serif;padding:24px\">PHAETHON mobile_console.html missing.</body>"
        return raw, gzip.compress(raw)


def _load_or_init_auth_secret() -> Dict[str, str]:
    """Load or generate per-host Admin PIN & HMAC signing key for external web control."""
    env_pin = os.environ.get("PHAETHON_ADMIN_PIN", "").strip()
    if os.path.exists(_AUTH_PATH):
        try:
            with open(_AUTH_PATH, "r", encoding="utf-8") as f:
                obj = json.load(f)
            if isinstance(obj, dict) and obj.get("secret") and (env_pin or obj.get("pin")):
                return {
                    "pin": env_pin or str(obj["pin"]),
                    "secret": str(obj["secret"]),
                }
        except Exception:
            pass
    pin = env_pin or f"{secrets.randbelow(900000) + 100000}"
    secret = secrets.token_hex(32)
    try:
        os.makedirs(os.path.dirname(_AUTH_PATH), exist_ok=True)
        fd = os.open(_AUTH_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pin": pin, "secret": secret}, f, indent=2)
    except OSError:
        pass
    return {"pin": pin, "secret": secret}


def _sign_session(secret: str, ttl_sec: int = 86400 * 7) -> str:
    exp = int(time.time()) + ttl_sec
    nonce = secrets.token_hex(8)
    msg = f"{exp}.{nonce}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]
    return f"{exp}.{nonce}.{sig}"


def _verify_session(secret: str, token: str) -> bool:
    if not token or token.count(".") != 2:
        return False
    exp_s, nonce, sig = token.split(".", 2)
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    msg = f"{exp_s}.{nonce}".encode("ascii")
    expected = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(sig, expected)


def _parse_cookie(header_val: str, name: str) -> str:
    for part in (header_val or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() == name:
                return v.strip()
    return ""


def _is_lan_client(ip: str) -> bool:
    ip = (ip or "").strip()
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    if ip in ("127.0.0.1", "::1", "localhost"):
        return True
    if ip.startswith("127.") or ip.startswith("169.254.") or ip.startswith("fe80:"):
        return True
    return _is_rfc1918(ip)


def _read_jsonl_tail(path: str, limit: int = 120) -> List[Dict[str, Any]]:
    if not path or not os.path.exists(path):
        return []
    limit = max(1, min(500, int(limit)))
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            chunk = min(size, 262144)
            f.seek(max(0, size - chunk))
            raw = f.read().decode("utf-8", errors="ignore")
        lines = raw.splitlines()
        if size > chunk and lines:
            lines = lines[1:]
        out: List[Dict[str, Any]] = []
        for line in reversed(lines):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
                    if len(out) >= limit:
                        break
            except Exception:
                continue
        return out
    except OSError:
        return []


def _format_matches_csv(rows: List[Dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["序号", "时间", "场次", "是否获拍", "盲盒真值", "模型估价", "模型上限B*", "获拍者", "获拍花费", "获拍者收益", "我方净收益", "入场费", "线索费", "局后余额", "4人明细", "来源"])
    for i, r in enumerate(rows, 1):
        ts = r.get("ts")
        t_str = datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S") if ts else ""
        rm_name = str(r.get("room", ""))
        ef_map = {"大众场": 0, "新贵场": 50000, "富豪场": 100000}
        ef_val = ef_map.get(rm_name, 0)
        sk_val = int(r.get("sunk_cost") or 0)
        cl_val = max(0, sk_val - ef_val)
        players_txt = ""
        if isinstance(r.get("players"), list):
            parts = []
            for p_it in r["players"]:
                tag = p_it.get("player") or ("获拍者" if p_it.get("role") == "winner" else "?")
                nm = f"({p_it['name']})" if p_it.get("name") else ("(我)" if p_it.get("is_self") else "")
                bid_s = f"出价{p_it['bid']}" if p_it.get("bid") is not None else ""
                pr_s = f"盈亏{p_it['profit']:+d}" if isinstance(p_it.get("profit"), (int, float)) else ""
                parts.append(f"{tag}{nm}:{bid_s}/{pr_s}")
            players_txt = " | ".join(parts)
        w.writerow([
            i,
            t_str,
            rm_name,
            "获拍" if r.get("won") else "未拍",
            "" if r.get("box_value") is None else r.get("box_value"),
            "" if r.get("model_v_mean") is None else round(float(r.get("model_v_mean")), 1),
            "" if r.get("model_b_star") is None else r.get("model_b_star"),
            r.get("winner_name") or "",
            "" if r.get("winner_cost") is None else r.get("winner_cost"),
            "" if r.get("winner_profit") is None else r.get("winner_profit"),
            r.get("my_net_profit", r.get("profit", 0)),
            ef_val,
            cl_val,
            "" if r.get("balance_after") is None else r.get("balance_after"),
            players_txt,
            r.get("source", ""),
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


_MANIFEST_BYTES = json.dumps({
    "name": "PHAETHON 拍卖大亨战况",
    "short_name": "PHAETHON",
    "description": "绝区零 3.4 拍卖大亨实时战况与远程控制台",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#080A0F",
    "theme_color": "#080A0F",
    "icons": [
        {"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}, ensure_ascii=False).encode("utf-8")


# ============================================================================
# 4. Threaded LAN & Public-Relay HTTP Server (Lazy APIs + Gzip + PIN Auth)
# ============================================================================
class LANMonitorServer:
    """Background daemon HTTP server serving lazy-loaded telemetry & optional PIN-protected control."""

    def __init__(
        self,
        status_provider: Callable[[], Dict[str, Any]],
        frame_path: str,
        preferred_port: int = 8765,
        summary_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        live_detail_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        history_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        control_state_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        ui_events_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        control_handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        catalog_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        red_collection_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        calc_handler: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
        history_log_path: Optional[str] = None,
        results_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        live_frame_provider: Optional[Callable[[], Optional[Image.Image]]] = None,
        cached_frame_provider: Optional[Callable[[], Optional[Image.Image]]] = None,
    ):
        self.status_provider = status_provider
        self.summary_provider = summary_provider
        self.live_detail_provider = live_detail_provider
        self.history_provider = history_provider
        self.control_state_provider = control_state_provider
        self.ui_events_provider = ui_events_provider
        self.frame_path = frame_path
        self.preferred_port = preferred_port
        self.control_handler = control_handler
        self.catalog_provider = catalog_provider
        self.red_collection_provider = red_collection_provider
        self.calc_handler = calc_handler
        self.history_log_path = history_log_path or os.path.join(_ROOT_DIR, "data", "match_history.jsonl")
        self.results_provider = results_provider
        self.live_frame_provider = live_frame_provider
        self.cached_frame_provider = cached_frame_provider
        self.port: int = preferred_port
        self.ip_candidates: List[str] = detect_lan_ipv4_candidates()
        self.selected_ip: str = self.ip_candidates[0]
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._catalog_cache: Optional[Tuple[bytes, bytes]] = None
        self._history_cache: Tuple[str, bytes, bytes] = ("", b"", b"")
        self._icon_cache: Optional[bytes] = None
        self._frame_cache: Dict[Tuple[bool, bool], Tuple[float, bytes]] = {}
        self._auth = _load_or_init_auth_secret()
        self._login_fails: Dict[str, List[float]] = {}
        self._login_lock = threading.Lock()

    @property
    def admin_pin(self) -> str:
        return self._auth["pin"]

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

    def _encode_latest_frame_jpeg(
        self,
        hd: bool = False,
        force_live: bool = False,
        mask_uid: bool = False,
    ) -> Optional[bytes]:
        now = time.time()
        ckey = (hd, mask_uid)
        if not force_live and ckey in self._frame_cache:
            cts, cbytes = self._frame_cache[ckey]
            if now - cts < 0.65:
                return cbytes

        max_w = 1440 if hd else 920
        quality = 82 if hd else 68
        img_rgb: Optional[Image.Image] = None

        # Fast path: serve fresh frame directly from BotController's RAM cache (zero disk I/O!)
        if not force_live and self.cached_frame_provider is not None:
            try:
                cached_im = self.cached_frame_provider()
                if cached_im is not None:
                    img_rgb = cached_im.convert("RGB")
            except Exception:
                img_rgb = None

        use_live = force_live
        if img_rgb is None and not use_live:
            if not os.path.exists(self.frame_path):
                use_live = True
            else:
                try:
                    if now - os.path.getmtime(self.frame_path) > 4.0:
                        use_live = True
                except OSError:
                    use_live = True

        if img_rgb is None and use_live and self.live_frame_provider is not None:
            try:
                live_im = self.live_frame_provider()
                if live_im is not None:
                    img_rgb = live_im.convert("RGB")
            except Exception:
                img_rgb = None

        if img_rgb is None and os.path.exists(self.frame_path):
            try:
                with Image.open(self.frame_path) as im:
                    img_rgb = im.convert("RGB")
            except Exception:
                return None

        if img_rgb is None:
            return None

        try:
            if img_rgb.width > max_w:
                h = int(round(img_rgb.height * max_w / float(img_rgb.width)))
                img_rgb = img_rgb.resize((max_w, h), Image.BILINEAR)
            if mask_uid:
                # Hide bottom-right UID strip for unauthenticated public viewers
                w, h = img_rgb.size
                draw = ImageDraw.Draw(img_rgb)
                draw.rectangle([int(w * 0.87), int(h * 0.955), w, h], fill=(8, 10, 15))
            buf = io.BytesIO()
            img_rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            self._frame_cache[ckey] = (now, data)
            return data
        except Exception:
            return None

    def start(self) -> bool:
        if self._httpd is not None:
            return True

        monitor = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _accepts_gzip(self) -> bool:
                return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

            def _client_key(self) -> str:
                cf = (self.headers.get("CF-Connecting-IP") or "").strip()
                if cf:
                    return cf
                xff = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
                if xff:
                    return xff
                return self.client_address[0] if self.client_address else "unknown"

            def _is_local_lan(self) -> bool:
                # Proxied traffic (k50 relay / Cloudflare Tunnel) is treated as public/external
                if self.headers.get("X-Phaethon-Proxy") or self.headers.get("CF-Connecting-IP"):
                    return False
                xff = (self.headers.get("X-Forwarded-For") or "").strip()
                if xff:
                    first_ip = xff.split(",")[0].strip()
                    if not _is_lan_client(first_ip):
                        return False
                peer = self.client_address[0] if self.client_address else ""
                return _is_lan_client(peer)

            def _is_unlocked(self) -> bool:
                tok = _parse_cookie(self.headers.get("Cookie") or "", "phaethon_sess")
                if tok and _verify_session(monitor._auth["secret"], tok):
                    return True
                auth_h = (self.headers.get("Authorization") or "").strip()
                if auth_h.startswith("Bearer "):
                    pin_try = auth_h[7:].strip()
                    if pin_try and hmac.compare_digest(pin_try, monitor._auth["pin"]):
                        return True
                return False

            def _can_control(self) -> bool:
                if monitor.control_handler is None:
                    return False
                return self._is_local_lan() or self._is_unlocked()

            def _access_meta(self) -> Dict[str, Any]:
                is_local = self._is_local_lan()
                unlocked = self._is_unlocked()
                can_ctrl = (monitor.control_handler is not None) and (is_local or unlocked)
                return {
                    "is_local": is_local,
                    "unlocked": unlocked,
                    "auth_required": (not is_local) and (not unlocked),
                    "can_control": can_ctrl,
                    "source": "live",
                }

            def _send(
                self,
                code: int,
                ctype: str,
                body: bytes,
                cache: str = "no-store, no-cache, must-revalidate",
                extra_headers: Optional[Dict[str, str]] = None,
                pre_gz: Optional[bytes] = None,
                allow_gzip: bool = True,
            ) -> None:
                try:
                    use_gz = False
                    out = body
                    if allow_gzip and self._accepts_gzip():
                        if pre_gz is not None:
                            out = pre_gz
                            use_gz = True
                        elif len(body) >= 1024 and (
                            ctype.startswith("application/json")
                            or ctype.startswith("text/")
                            or ctype.startswith("application/manifest")
                        ):
                            out = gzip.compress(body, compresslevel=5)
                            use_gz = True
                    self.send_response(code)
                    if code != 304:
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(out)))
                    self.send_header("Cache-Control", cache)
                    self.send_header("X-Content-Type-Options", "nosniff")
                    if use_gz and code != 304:
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("Vary", "Accept-Encoding")
                    if extra_headers:
                        for hk, hv in extra_headers.items():
                            self.send_header(hk, hv)
                    self.end_headers()
                    if code != 304:
                        self.wfile.write(out)
                except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                    pass

            def _send_json(
                self,
                code: int,
                obj: Any,
                cache: str = "no-store, no-cache, must-revalidate",
                extra_headers: Optional[Dict[str, str]] = None,
            ) -> None:
                data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self._send(code, "application/json; charset=utf-8", data, cache=cache, extra_headers=extra_headers)

            def _read_json_body(self, max_bytes: int = 262144) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
                try:
                    clen = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return None, "invalid Content-Length"
                if clen <= 0 or clen > max_bytes:
                    return None, "body empty or too large"
                raw = self.rfile.read(clen)
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except Exception:
                    return None, "invalid JSON"
                if not isinstance(obj, dict):
                    return None, "JSON root must be an object"
                return obj, None

            def _check_csrf(self) -> bool:
                if self.headers.get("X-Phaethon-Control") != "1":
                    self._send_json(403, {"ok": False, "error": "缺少安全请求头 X-Phaethon-Control"})
                    return False
                return True

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                qs = parse_qs(parsed.query)

                if path in ("/", "/index.html"):
                    raw, gz = _load_mobile_console_bytes()
                    etag = f"\"html-{hashlib.md5(raw).hexdigest()[:12]}\""
                    if self.headers.get("If-None-Match") == etag:
                        self._send(304, "text/html; charset=utf-8", b"", cache="no-cache", extra_headers={"ETag": etag}, allow_gzip=False)
                        return
                    self._send(200, "text/html; charset=utf-8", raw, cache="no-cache", extra_headers={"ETag": etag}, pre_gz=gz)
                    return

                if path == "/manifest.webmanifest":
                    self._send(200, "application/manifest+json; charset=utf-8", _MANIFEST_BYTES, cache="public, max-age=3600")
                    return

                if path in ("/icon.png", "/apple-touch-icon.png"):
                    if monitor._icon_cache is None and os.path.exists(_APP_ICON_PATH):
                        try:
                            with open(_APP_ICON_PATH, "rb") as f:
                                monitor._icon_cache = f.read()
                        except OSError:
                            monitor._icon_cache = b""
                    if monitor._icon_cache:
                        self._send(200, "image/png", monitor._icon_cache, cache="public, max-age=86400", allow_gzip=False)
                    else:
                        self._send(404, "text/plain; charset=utf-8", b"no icon")
                    return

                if path == "/api/summary":
                    try:
                        if monitor.summary_provider is not None:
                            payload = monitor.summary_provider()
                        else:
                            full = monitor.status_provider()
                            payload = {k: full.get(k) for k in (
                                "running", "auto_click", "auto_room_switch", "room", "bid_cap",
                                "window_title", "uptime_text", "heartbeat_age_sec", "balance",
                                "next_upgrade_room", "next_upgrade_target", "phase", "phase_cn",
                                "in_round", "round_num", "seconds_left", "my_bids_used", "sunk_cost",
                                "curr_bid", "hero_title", "hero_reason", "stats",
                            )}
                            profs = full.get("profits") or []
                            payload["spark20"] = profs[-20:]
                            payload["latest3"] = (full.get("all_matches") or [])[:3]
                            payload["results_ver"] = f"{len(profs)}:{sum(profs)}"
                        acc = self._access_meta()
                        payload["access"] = acc
                        payload["controls_enabled"] = acc["can_control"]
                        if not acc["can_control"]:
                            # Mask exact desktop window string slightly for external public viewers
                            payload["window_title"] = "云·绝区零" if payload.get("window_title") not in (None, "", "未锁定") else "未锁定"
                        self._send_json(200, payload)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if path == "/api/live_detail":
                    try:
                        if monitor.live_detail_provider is not None:
                            payload = monitor.live_detail_provider()
                        else:
                            full = monitor.status_provider()
                            payload = {
                                "valuation": full.get("valuation"),
                                "bid_decision": full.get("bid_decision"),
                                "clues": full.get("clues"),
                                "board": full.get("board"),
                                "live": full.get("live"),
                                "calibration_regions": full.get("calibration_regions"),
                            }
                        self._send_json(200, payload)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if path == "/api/history":
                    try:
                        if monitor.history_provider is not None:
                            hobj = monitor.history_provider()
                        else:
                            full = monitor.status_provider()
                            profs = full.get("profits") or []
                            hobj = {
                                "results_ver": f"{len(profs)}:{sum(profs)}",
                                "stats": full.get("stats") or {},
                                "profits": profs,
                                "balances": full.get("balances") or [],
                                "all_matches": full.get("all_matches") or [],
                            }
                        ver = str(hobj.get("results_ver") or "")
                        etag = f"\"hist-{ver}\""
                        req_ver = (qs.get("ver", [""])[0] or "").strip()
                        if ver and (self.headers.get("If-None-Match") == etag or req_ver == ver):
                            self._send(304, "application/json; charset=utf-8", b"", cache="no-cache", extra_headers={"ETag": etag}, allow_gzip=False)
                            return
                        if ver and monitor._history_cache[0] == ver and monitor._history_cache[1]:
                            raw, gz = monitor._history_cache[1], monitor._history_cache[2]
                        else:
                            raw = json.dumps(hobj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                            gz = gzip.compress(raw, compresslevel=5)
                            if ver:
                                monitor._history_cache = (ver, raw, gz)
                        self._send(200, "application/json; charset=utf-8", raw, cache="no-cache", extra_headers={"ETag": etag}, pre_gz=gz)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if path == "/api/control_state":
                    if not self._can_control():
                        self._send_json(401, {"ok": False, "locked": True, "error": "公网访问为只读模式，请输入管理员 PIN 解锁远程操控"})
                        return
                    try:
                        if monitor.control_state_provider is not None:
                            payload = monitor.control_state_provider()
                        else:
                            full = monitor.status_provider()
                            payload = {
                                "running": full.get("running"),
                                "config": full.get("config"),
                                "options": full.get("options"),
                                "windows": full.get("windows"),
                                "system": full.get("system"),
                            }
                        payload["ok"] = True
                        payload["locked"] = False
                        self._send_json(200, payload)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if path == "/api/status":
                    try:
                        payload = monitor.status_provider()
                        if isinstance(payload, dict):
                            acc = self._access_meta()
                            payload["access"] = acc
                            payload["controls_enabled"] = acc["can_control"]
                            if not acc["can_control"]:
                                payload = dict(payload)
                                payload.pop("windows", None)
                                payload.pop("system", None)
                        self._send_json(200, payload)
                    except Exception as exc:
                        self._send_json(500, {"error": str(exc)})
                    return

                if path.startswith("/api/settlement_shot/") and path.endswith(".jpg"):
                    fname = os.path.basename(path)
                    if re.fullmatch(r"match_\d+\.jpg", fname):
                        shots_dir = os.path.join(os.path.dirname(os.path.abspath(monitor.history_log_path)), "settlement_shots")
                        fpath = os.path.join(shots_dir, fname)
                        if os.path.isfile(fpath):
                            try:
                                with open(fpath, "rb") as sf:
                                    self._send(200, "image/jpeg", sf.read(), cache="public, max-age=604800, immutable", allow_gzip=False)
                                return
                            except OSError:
                                pass
                    self._send(404, "text/plain; charset=utf-8", b"no settlement shot")
                    return

                if path == "/api/frame.jpg":
                    hd = (qs.get("q", ["sd"])[0] == "hd")
                    live = (qs.get("live", ["0"])[0] == "1") and self._can_control()
                    mask_uid = not self._can_control()
                    jpg = monitor._encode_latest_frame_jpeg(hd=hd, force_live=live, mask_uid=mask_uid)
                    if jpg:
                        self._send(200, "image/jpeg", jpg, allow_gzip=False)
                    else:
                        self._send(404, "text/plain; charset=utf-8", b"no frame yet")
                    return

                if path == "/api/events":
                    if not self._can_control():
                        self._send_json(401, {"ok": False, "locked": True, "error": "诊断日志含窗口与坐标信息，公网需输入 PIN 解锁"})
                        return
                    try:
                        lim = int(qs.get("limit", ["120"])[0])
                    except ValueError:
                        lim = 120
                    events = _read_jsonl_tail(monitor.history_log_path, limit=lim)
                    ui_evs = monitor.ui_events_provider() if monitor.ui_events_provider else []
                    self._send_json(200, {"ok": True, "count": len(events), "events": events, "ui_events": ui_evs})
                    return

                if path == "/api/red_collection":
                    if monitor.red_collection_provider is None:
                        self._send_json(404, {"ok": False, "error": "red collection unavailable"})
                        return
                    try:
                        self._send_json(200, monitor.red_collection_provider())
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return

                if path.startswith("/api/red_ref/") and path.endswith(".png"):
                    fname = os.path.basename(path)
                    if re.fullmatch(r"r\d{2}_c\d_(?:owned|missing)\.png", fname):
                        ref_dir = os.path.join(os.path.dirname(os.path.abspath(monitor.history_log_path)), "collection_red_refs")
                        fpath = os.path.join(ref_dir, fname)
                        if os.path.isfile(fpath):
                            try:
                                with open(fpath, "rb") as rf:
                                    self._send(200, "image/png", rf.read(), cache="public, max-age=86400", allow_gzip=False)
                                return
                            except OSError:
                                pass
                    self._send(404, "text/plain; charset=utf-8", b"red ref not found")
                    return

                if path == "/api/catalog":
                    if monitor.catalog_provider is None:
                        self._send_json(404, {"ok": False, "error": "catalog unavailable"})
                        return
                    try:
                        if monitor._catalog_cache is None:
                            raw = json.dumps(monitor.catalog_provider(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                            monitor._catalog_cache = (raw, gzip.compress(raw, compresslevel=6))
                        raw, gz = monitor._catalog_cache
                        etag = "\"cat-341-v1\""
                        if self.headers.get("If-None-Match") == etag:
                            self._send(304, "application/json; charset=utf-8", b"", cache="public, max-age=86400", extra_headers={"ETag": etag}, allow_gzip=False)
                            return
                        self._send(200, "application/json; charset=utf-8", raw, cache="public, max-age=86400", extra_headers={"ETag": etag}, pre_gz=gz)
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return

                if path.startswith("/api/icon/") and path.endswith(".png"):
                    fname = os.path.basename(path)
                    if re.fullmatch(r"item_\d{3}\.png", fname):
                        full = os.path.join(_ICONS_DIR, fname)
                        if os.path.exists(full):
                            try:
                                with open(full, "rb") as f:
                                    self._send(200, "image/png", f.read(), cache="public, max-age=604800", allow_gzip=False)
                                return
                            except OSError:
                                pass
                    self._send(404, "text/plain; charset=utf-8", b"icon not found")
                    return

                if path == "/api/export.csv":
                    try:
                        if monitor.results_provider is not None:
                            rows = monitor.results_provider()
                        else:
                            st = monitor.status_provider()
                            rows = list(reversed(st.get("all_matches") or []))
                        csv_bytes = _format_matches_csv(rows)
                        ts_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M")
                        self._send(
                            200,
                            "text/csv; charset=utf-8",
                            csv_bytes,
                            extra_headers={
                                "Content-Disposition": f"attachment; filename=\"phaethon_matches_{ts_tag}.csv\""
                            },
                        )
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return

                self._send(404, "text/plain; charset=utf-8", b"not found")

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                if not self._check_csrf():
                    return

                if path == "/api/auth/logout":
                    is_https = (self.headers.get("X-Forwarded-Proto") == "https")
                    sec_attr = "; Secure" if is_https else ""
                    self._send_json(
                        200,
                        {"ok": True, "message": "已退出管理员操控模式"},
                        extra_headers={"Set-Cookie": f"phaethon_sess=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0{sec_attr}"},
                    )
                    return

                max_len = 8 * 1024 * 1024 if path == "/api/control" else 262144
                body, err = self._read_json_body(max_bytes=max_len)
                if err is not None or body is None:
                    self._send_json(400, {"ok": False, "error": err or "bad request"})
                    return

                if path == "/api/auth/login":
                    ck = self._client_key()
                    now = time.time()
                    with monitor._login_lock:
                        hist = [t for t in monitor._login_fails.get(ck, []) if now - t < 300.0]
                        if len(hist) >= 8:
                            monitor._login_fails[ck] = hist
                            self._send_json(429, {"ok": False, "error": "尝试次数过多，请 5 分钟后再试"})
                            return
                    pin_try = str(body.get("pin") or "").strip()
                    if pin_try and hmac.compare_digest(pin_try, monitor._auth["pin"]):
                        with monitor._login_lock:
                            monitor._login_fails.pop(ck, None)
                        tok = _sign_session(monitor._auth["secret"])
                        is_https = (self.headers.get("X-Forwarded-Proto") == "https")
                        sec_attr = "; Secure" if is_https else ""
                        cookie = f"phaethon_sess={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800{sec_attr}"
                        self._send_json(200, {"ok": True, "message": "管理员操控已解锁（7 天有效）"}, extra_headers={"Set-Cookie": cookie})
                    else:
                        with monitor._login_lock:
                            hist = [t for t in monitor._login_fails.get(ck, []) if now - t < 300.0]
                            hist.append(now)
                            monitor._login_fails[ck] = hist
                        self._send_json(401, {"ok": False, "error": "PIN 不正确"})
                    return

                if path == "/api/control":
                    if monitor.control_handler is None:
                        self._send_json(403, {"ok": False, "error": "当前服务端未启用远程操控"})
                        return
                    if not self._can_control():
                        self._send_json(401, {"ok": False, "locked": True, "error": "公网访问为只读模式，请先输入 PIN 解锁操控"})
                        return
                    try:
                        res = monitor.control_handler(body)
                        code = 200 if res.get("ok", True) else 400
                        self._send_json(code, res)
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/calc":
                    if monitor.calc_handler is None:
                        self._send_json(404, {"ok": False, "error": "推演计算接口未启用"})
                        return
                    try:
                        res = monitor.calc_handler(body)
                        code = 200 if res.get("ok", True) else 400
                        self._send_json(code, res)
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return

                self._send_json(404, {"ok": False, "error": "unknown endpoint"})

        class _QuietThreadingHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

            def process_request_thread(self, request: Any, client_address: Any) -> None:
                try:
                    request.settimeout(30.0)
                except OSError:
                    pass
                super().process_request_thread(request, client_address)

            def handle_error(self, request: Any, client_address: Any) -> None:
                exc = sys.exc_info()[1]
                if isinstance(exc, (ConnectionResetError, BrokenPipeError, TimeoutError, socket.timeout)):
                    return
                super().handle_error(request, client_address)

        for p in range(self.preferred_port, self.preferred_port + 15):
            try:
                httpd = _QuietThreadingHTTPServer(("0.0.0.0", p), Handler)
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
