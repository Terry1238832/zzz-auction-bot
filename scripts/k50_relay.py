#!/usr/bin/env python3
"""
PHAETHON 24/7 Public Relay & Offline Cache Server (for Redmi K50 Linux chroot)
==============================================================================
- Listens on 127.0.0.1:8766 (behind Cloudflare Tunnel -> https://zzz.unicenter.top).
- Proxies live API traffic to Mac over SSH reverse tunnel (127.0.0.1:18765) and
  ALWAYS injects `X-Phaethon-Proxy: public` so Mac enforces read-only + UID mask
  unless the client presents a valid HMAC-signed Admin PIN session cookie.
- Serves static HTML / AppIcon / 341 item sprites directly from local disk to keep
  TTFB low and save reverse-tunnel bandwidth.
- Opportunistically snapshots summary / history / catalog to disk (flash-friendly
  write throttling) so the site stays online 24/7 even when the Mac is asleep.
"""
from __future__ import annotations

import csv
import datetime
import gzip
import hashlib
import http.client
import io
import json
import os
import re
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("ZZZ_RELAY_HOST", "127.0.0.1")
PORT = int(os.environ.get("ZZZ_RELAY_PORT", "8766"))
UPSTREAM_HOST = os.environ.get("ZZZ_UPSTREAM_HOST", "127.0.0.1")
UPSTREAM_PORT = int(os.environ.get("ZZZ_UPSTREAM_PORT", "18765"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HTML_PATH = os.path.join(BASE_DIR, "mobile_console.html")
ICON_PATH = os.path.join(BASE_DIR, "AppIcon.png")
ICONS_DIR = os.path.join(BASE_DIR, "icons")
RED_REFS_DIR = os.path.join(BASE_DIR, "red_refs")
CACHE_DIR = os.path.join(BASE_DIR, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

_MANIFEST_BYTES = json.dumps({
    "name": "PHAETHON 拍卖大亨战况",
    "short_name": "PHAETHON",
    "description": "绝区零 3.4 拍卖大亨 24h 实时战况与远程控制台",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#080A0F",
    "theme_color": "#080A0F",
    "icons": [
        {"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}, ensure_ascii=False).encode("utf-8")

_html_cache: Tuple[float, str, bytes, bytes] = (0.0, "", b"", b"")
_app_icon_bytes: Optional[bytes] = None
_cache_lock = threading.Lock()
_last_sum_write_ts = 0.0
_last_sum_ver = ""
_last_hist_ver = ""
_last_cat_saved = False
_upstream_down_until = 0.0
_mem_cache: Dict[str, Tuple[float, bytes]] = {}  # key -> (ts, raw_json_bytes)


def _load_disk_cache(name: str) -> Optional[Tuple[float, bytes]]:
    with _cache_lock:
        if name in _mem_cache:
            return _mem_cache[name]
    p = os.path.join(CACHE_DIR, f"{name}.json")
    if not os.path.exists(p):
        return None
    try:
        mt = os.path.getmtime(p)
        with open(p, "rb") as f:
            raw = f.read()
        if raw:
            with _cache_lock:
                _mem_cache[name] = (mt, raw)
            return mt, raw
    except OSError:
        pass
    return None


def _save_disk_cache(name: str, raw: bytes) -> None:
    now = time.time()
    with _cache_lock:
        _mem_cache[name] = (now, raw)
    p = os.path.join(CACHE_DIR, f"{name}.json")
    tmp = p + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
        os.replace(tmp, p)
    except OSError:
        pass


def _maybe_snapshot(path: str, raw_body: bytes, encoding: str) -> None:
    global _last_sum_write_ts, _last_sum_ver, _last_hist_ver, _last_cat_saved
    try:
        raw = gzip.decompress(raw_body) if "gzip" in (encoding or "").lower() else raw_body
        if not raw or raw[:1] != b"{":
            return
        now = time.time()
        if path == "/api/summary":
            obj = json.loads(raw.decode("utf-8"))
            ver = str(obj.get("results_ver") or "")
            with _cache_lock:
                _mem_cache["summary"] = (now, raw)
                should_write = (ver != _last_sum_ver) or (now - _last_sum_write_ts >= 30.0)
                if should_write:
                    _last_sum_ver = ver
                    _last_sum_write_ts = now
            if should_write:
                _save_disk_cache("summary", raw)
        elif path == "/api/history":
            obj = json.loads(raw.decode("utf-8"))
            ver = str(obj.get("results_ver") or "")
            with _cache_lock:
                should_write = (ver != _last_hist_ver) or not os.path.exists(os.path.join(CACHE_DIR, "history.json"))
                if should_write:
                    _last_hist_ver = ver
            if should_write:
                _save_disk_cache("history", raw)
        elif path == "/api/catalog":
            if not _last_cat_saved or not os.path.exists(os.path.join(CACHE_DIR, "catalog.json")):
                _last_cat_saved = True
                _save_disk_cache("catalog", raw)
        elif path == "/api/red_collection":
            _save_disk_cache("red_collection", raw)
    except Exception:
        pass


def _load_html() -> Tuple[str, bytes, bytes]:
    global _html_cache
    try:
        mt = os.path.getmtime(HTML_PATH)
        if _html_cache[2] and _html_cache[0] == mt:
            return _html_cache[1], _html_cache[2], _html_cache[3]
        with open(HTML_PATH, "rb") as f:
            raw = f.read()
        gz = gzip.compress(raw, compresslevel=6)
        etag = f'"k50-html-{hashlib.md5(raw).hexdigest()[:12]}"'
        _html_cache = (mt, etag, raw, gz)
        return etag, raw, gz
    except OSError:
        raw = b"<!doctype html><meta charset=utf-8><body style='background:#080a0f;color:#f1f5f9;font-family:sans-serif;padding:24px'>PHAETHON static asset missing.</body>"
        return '"missing"', raw, gzip.compress(raw)


def _load_app_icon() -> bytes:
    global _app_icon_bytes
    if _app_icon_bytes is None:
        try:
            with open(ICON_PATH, "rb") as f:
                _app_icon_bytes = f.read()
        except OSError:
            _app_icon_bytes = b""
    return _app_icon_bytes


def _proxy_upstream(
    method: str,
    target_path: str,
    in_headers: Any,
    body: Optional[bytes],
    timeout: float,
) -> Optional[Tuple[int, List[Tuple[str, str]], bytes]]:
    global _upstream_down_until
    now = time.time()
    if method == "GET" and target_path.startswith("/api/summary") and now < _upstream_down_until:
        return None
    fwd_headers: Dict[str, str] = {
        "Host": f"{UPSTREAM_HOST}:{UPSTREAM_PORT}",
        "X-Phaethon-Proxy": "public",
        "Connection": "close",
    }
    passthrough = (
        "Cookie", "Authorization", "X-Phaethon-Control", "Content-Type",
        "Accept-Encoding", "If-None-Match", "CF-Connecting-IP", "X-Forwarded-For",
    )
    for k in passthrough:
        v = in_headers.get(k)
        if v:
            fwd_headers[k] = v
    proto = in_headers.get("X-Forwarded-Proto")
    if not proto and in_headers.get("CF-Visitor") and "https" in in_headers.get("CF-Visitor", ""):
        proto = "https"
    fwd_headers["X-Forwarded-Proto"] = proto or "https"
    if body is not None:
        fwd_headers["Content-Length"] = str(len(body))

    conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=timeout)
    try:
        conn.request(method, target_path, body=body, headers=fwd_headers)
        resp = conn.getresponse()
        rbody = resp.read()
        rheaders = list(resp.getheaders())
        _upstream_down_until = 0.0
        return resp.status, rheaders, rbody
    except (OSError, http.client.HTTPException, socket.timeout):
        _upstream_down_until = time.time() + 2.5
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _csv_from_history(raw_hist: bytes) -> bytes:
    obj = json.loads(raw_hist.decode("utf-8"))
    rows = list(reversed(obj.get("all_matches") or []))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["序号", "时间", "场次", "是否获拍", "盲盒真值", "获拍花费", "我方净收益", "线索沉没", "模型估价", "局后余额", "来源"])
    for i, r in enumerate(rows, 1):
        ts = r.get("ts")
        t_str = datetime.datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S") if ts else ""
        w.writerow([
            i, t_str, r.get("room", ""), "获拍" if r.get("won") else "未拍",
            "" if r.get("box_value") is None else r.get("box_value"),
            "" if r.get("winner_cost") is None else r.get("winner_cost"),
            r.get("profit", 0), r.get("sunk_cost", 0),
            "" if r.get("model_v_mean") is None else round(float(r.get("model_v_mean")), 1),
            "" if r.get("balance_after") is None else r.get("balance_after"),
            r.get("source", ""),
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


class RelayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send(
        self,
        code: int,
        ctype: str,
        body: bytes,
        cache: str = "no-store, no-cache, must-revalidate",
        extra: Optional[List[Tuple[str, str]]] = None,
        pre_gz: Optional[bytes] = None,
        allow_gzip: bool = True,
        head_only: bool = False,
    ) -> None:
        try:
            out = body
            use_gz = False
            if code != 304 and allow_gzip and self._accepts_gzip():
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
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            if use_gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            if extra:
                for hk, hv in extra:
                    self.send_header(hk, hv)
            self.end_headers()
            if code != 304 and not head_only:
                self.wfile.write(out)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

    def _send_json(self, code: int, obj: Any, cache: str = "no-store, no-cache, must-revalidate", extra: Optional[List[Tuple[str, str]]] = None) -> None:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(code, "application/json; charset=utf-8", raw, cache=cache, extra=extra)

    def _send_upstream_resp(self, code: int, headers: List[Tuple[str, str]], body: bytes, head_only: bool = False) -> None:
        keep = {
            "content-type", "cache-control", "etag", "set-cookie",
            "content-disposition", "content-encoding", "vary",
        }
        try:
            self.send_response(code)
            for hk, hv in headers:
                if hk.lower() in keep:
                    self.send_header(hk, hv)
            if code != 304:
                self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.end_headers()
            if code != 304 and not head_only:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass

    def do_HEAD(self) -> None:
        self._handle_get(head_only=True)

    def do_GET(self) -> None:
        self._handle_get(head_only=False)

    def _handle_get(self, head_only: bool = False) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/healthz":
            cached = _load_disk_cache("history")
            cnt = 0
            if cached:
                try:
                    cnt = len(json.loads(cached[1].decode("utf-8")).get("all_matches") or [])
                except Exception:
                    pass
            up = time.time() >= _upstream_down_until
            self._send_json(200, {"ok": True, "upstream_port": UPSTREAM_PORT, "upstream_likely_up": up, "cached_matches": cnt})
            return

        if path in ("/", "/index.html"):
            etag, raw, gz = _load_html()
            if self.headers.get("If-None-Match") == etag:
                self._send(304, "text/html; charset=utf-8", b"", cache="no-cache", extra=[("ETag", etag)], allow_gzip=False, head_only=head_only)
                return
            self._send(200, "text/html; charset=utf-8", raw, cache="no-cache", extra=[("ETag", etag)], pre_gz=gz, head_only=head_only)
            return

        if path == "/manifest.webmanifest":
            self._send(200, "application/manifest+json; charset=utf-8", _MANIFEST_BYTES, cache="public, max-age=3600", head_only=head_only)
            return

        if path in ("/icon.png", "/apple-touch-icon.png", "/favicon.ico"):
            ic = _load_app_icon()
            if ic:
                self._send(200, "image/png", ic, cache="public, max-age=86400", allow_gzip=False, head_only=head_only)
            else:
                self._send(404, "text/plain; charset=utf-8", b"no icon", head_only=head_only)
            return

        if path.startswith("/api/icon/") and path.endswith(".png"):
            fname = os.path.basename(path)
            if re.fullmatch(r"item_\d{3}\.png", fname):
                local = os.path.join(ICONS_DIR, fname)
                if os.path.exists(local):
                    try:
                        with open(local, "rb") as f:
                            self._send(200, "image/png", f.read(), cache="public, max-age=604800", allow_gzip=False, head_only=head_only)
                        return
                    except OSError:
                        pass

        if path.startswith("/api/settlement_shot/") and path.endswith(".jpg"):
            fname = os.path.basename(path)
            if not re.fullmatch(r"match_\d+\.jpg", fname):
                self._send(404, "text/plain; charset=utf-8", b"bad shot", head_only=head_only)
                return
            shots_cache_dir = os.path.join(CACHE_DIR, "shots")
            local_shot = os.path.join(shots_cache_dir, fname)
            if os.path.isfile(local_shot):
                try:
                    with open(local_shot, "rb") as sf:
                        self._send(200, "image/jpeg", sf.read(), cache="public, max-age=604800, immutable", allow_gzip=False, head_only=head_only)
                    return
                except OSError:
                    pass
            proxied_shot = _proxy_upstream("GET", self.path, self.headers, None, timeout=5.0)
            if proxied_shot is not None and proxied_shot[0] == 200 and proxied_shot[2]:
                try:
                    os.makedirs(shots_cache_dir, exist_ok=True)
                    tmp_s = local_shot + ".tmp"
                    with open(tmp_s, "wb") as sf:
                        sf.write(proxied_shot[2])
                    os.replace(tmp_s, local_shot)
                    # Keep latest 80 cached shots on k50
                    files = sorted(
                        (f for f in os.listdir(shots_cache_dir) if f.startswith("match_") and f.endswith(".jpg")),
                        key=lambda fn: int(fn[6:-4]) if fn[6:-4].isdigit() else 0,
                    )
                    for old_fn in files[:-80]:
                        try:
                            os.remove(os.path.join(shots_cache_dir, old_fn))
                        except OSError:
                            pass
                except OSError:
                    pass
                self._send(200, "image/jpeg", proxied_shot[2], cache="public, max-age=604800, immutable", allow_gzip=False, head_only=head_only)
                return
            self._send(404, "text/plain; charset=utf-8", b"no settlement shot", head_only=head_only)
            return

        if path.startswith("/api/red_ref/") and path.endswith(".png"):
            fname = os.path.basename(path)
            if not re.fullmatch(r"r\d{2}_c\d_(?:owned|missing)\.png", fname):
                self._send(404, "text/plain; charset=utf-8", b"bad red ref", head_only=head_only)
                return
            local_ref = os.path.join(RED_REFS_DIR, fname)
            if os.path.isfile(local_ref):
                try:
                    with open(local_ref, "rb") as rf:
                        self._send(200, "image/png", rf.read(), cache="public, max-age=86400", allow_gzip=False, head_only=head_only)
                    return
                except OSError:
                    pass
            proxied_ref = _proxy_upstream("GET", self.path, self.headers, None, timeout=4.0)
            if proxied_ref is not None and proxied_ref[0] == 200 and proxied_ref[2]:
                try:
                    os.makedirs(RED_REFS_DIR, exist_ok=True)
                    tmp_r = local_ref + ".tmp"
                    with open(tmp_r, "wb") as rf:
                        rf.write(proxied_ref[2])
                    os.replace(tmp_r, local_ref)
                except OSError:
                    pass
                self._send(200, "image/png", proxied_ref[2], cache="public, max-age=86400", allow_gzip=False, head_only=head_only)
                return
            self._send(404, "text/plain; charset=utf-8", b"red ref not found", head_only=head_only)
            return

        # Allow-list API paths
        allowed_get = (
            "/api/summary", "/api/live_detail", "/api/history", "/api/control_state",
            "/api/status", "/api/frame.jpg", "/api/events", "/api/catalog", "/api/red_collection", "/api/export.csv",
        )
        if not (path in allowed_get or path.startswith("/api/icon/") or path.startswith("/api/settlement_shot/") or path.startswith("/api/red_ref/")):
            self._send(404, "text/plain; charset=utf-8", b"not found", head_only=head_only)
            return

        timeout = 2.5 if path == "/api/summary" else (6.5 if path == "/api/frame.jpg" else 4.0)
        proxied = _proxy_upstream("GET", self.path, self.headers, None, timeout=timeout)
        if proxied is not None:
            code, rheaders, rbody = proxied
            if code == 200 and path in ("/api/summary", "/api/history", "/api/catalog", "/api/red_collection"):
                enc = ""
                for hk, hv in rheaders:
                    if hk.lower() == "content-encoding":
                        enc = hv
                        break
                _maybe_snapshot(path, rbody, enc)
            self._send_upstream_resp(code, rheaders, rbody, head_only=head_only)
            return

        # ==================== Offline Fallback (Mac asleep / unreachable) ====================
        if path == "/api/summary":
            cached = _load_disk_cache("summary")
            if cached:
                mt, raw = cached
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except Exception:
                    obj = {}
                obj.update({
                    "running": False,
                    "phase": "OFFLINE",
                    "phase_cn": "Mac 已离线",
                    "in_round": False,
                    "seconds_left": 0.0,
                    "hero_action": "",
                    "hero_label": "已离线",
                    "hero_title": "Mac 主机当前离线",
                    "hero_reason": "正在展示 k50 最近同步的缓存战绩",
                    "cached_at": round(obj.get("ts") or mt, 1),
                    "controls_enabled": False,
                    "window_title": "已离线",
                    "access": {
                        "is_local": False,
                        "unlocked": False,
                        "auth_required": False,
                        "can_control": False,
                        "source": "cache",
                    },
                })
                self._send_json(200, obj)
                return
            self._send_json(200, {
                "running": False, "phase": "OFFLINE", "phase_cn": "Mac 已离线", "in_round": False,
                "room": "大众场", "balance": None, "stats": {}, "spark20": [], "latest3": [],
                "hero_title": "等待首次同步", "hero_reason": "Mac 上线后将自动同步实时战况",
                "controls_enabled": False,
                "access": {"is_local": False, "unlocked": False, "auth_required": False, "can_control": False, "source": "cache"},
            })
            return

        if path == "/api/history":
            cached = _load_disk_cache("history")
            if cached:
                _, raw = cached
                ver = ""
                try:
                    ver = str(json.loads(raw.decode("utf-8")).get("results_ver") or "")
                except Exception:
                    pass
                etag = f'"hist-{ver}"' if ver else '"hist-cache"'
                req_ver = (qs.get("ver", [""])[0] or "").strip()
                if ver and (self.headers.get("If-None-Match") == etag or req_ver == ver):
                    self._send(304, "application/json; charset=utf-8", b"", cache="no-cache", extra=[("ETag", etag)], allow_gzip=False)
                    return
                self._send(200, "application/json; charset=utf-8", raw, cache="no-cache", extra=[("ETag", etag)])
                return

        if path == "/api/red_collection":
            cached = _load_disk_cache("red_collection")
            if cached:
                _, raw = cached
                self._send(200, "application/json; charset=utf-8", raw, cache="no-cache", head_only=head_only)
                return

        if path == "/api/catalog":
            cached = _load_disk_cache("catalog")
            if cached:
                _, raw = cached
                etag = '"cat-341-v1"'
                if self.headers.get("If-None-Match") == etag:
                    self._send(304, "application/json; charset=utf-8", b"", cache="public, max-age=86400", extra=[("ETag", etag)], allow_gzip=False)
                    return
                self._send(200, "application/json; charset=utf-8", raw, cache="public, max-age=86400", extra=[("ETag", etag)])
                return

        if path == "/api/export.csv":
            cached = _load_disk_cache("history")
            if cached:
                try:
                    cb = _csv_from_history(cached[1])
                    tag = datetime.datetime.now().strftime("%Y%m%d_%H%M")
                    self._send(200, "text/csv; charset=utf-8", cb, extra=[("Content-Disposition", f'attachment; filename="phaethon_cached_{tag}.csv"')])
                    return
                except Exception:
                    pass

        if path == "/api/frame.jpg":
            self._send(503, "text/plain; charset=utf-8", b"mac offline", allow_gzip=False)
            return

        self._send_json(503, {"ok": False, "offline": True, "error": "Mac 主机当前离线，仅支持查看缓存战绩与图鉴"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path not in ("/api/auth/login", "/api/auth/logout", "/api/control", "/api/calc"):
            self._send_json(404, {"ok": False, "error": "unknown endpoint"})
            return
        try:
            clen = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"ok": False, "error": "invalid Content-Length"})
            return
        max_len = 8 * 1024 * 1024 if parsed.path == "/api/control" else 262144
        if clen < 0 or clen > max_len:
            self._send_json(400, {"ok": False, "error": "body too large"})
            return
        body = self.rfile.read(clen) if clen > 0 else b""
        if parsed.path == "/api/control" and len(body) > 65536:
            timeout = 28.0
        elif parsed.path == "/api/calc":
            timeout = 12.0
        else:
            timeout = 5.0
        proxied = _proxy_upstream("POST", self.path, self.headers, body, timeout=timeout)
        if proxied is None:
            self._send_json(503, {"ok": False, "offline": True, "error": "Mac 主机当前离线，暂无法执行远程操作"})
            return
        self._send_upstream_resp(*proxied)


class QuietThreadingHTTPServer(ThreadingHTTPServer):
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


def _bg_snapshot_loop() -> None:
    """Keep offline cache fresh within ~60s even when nobody visits the public site."""
    global _last_hist_ver
    time.sleep(2.0)
    while True:
        try:
            r = _proxy_upstream("GET", "/api/summary", {"Accept-Encoding": "gzip"}, None, timeout=3.0)
            if r and r[0] == 200:
                enc = next((hv for hk, hv in r[1] if hk.lower() == "content-encoding"), "")
                _maybe_snapshot("/api/summary", r[2], enc)
                raw = gzip.decompress(r[2]) if "gzip" in enc.lower() else r[2]
                ver = str(json.loads(raw.decode("utf-8")).get("results_ver") or "")
                hist_exists = os.path.exists(os.path.join(CACHE_DIR, "history.json"))
                if (ver and ver != _last_hist_ver) or not hist_exists:
                    rh = _proxy_upstream("GET", "/api/history", {"Accept-Encoding": "gzip"}, None, timeout=5.0)
                    if rh and rh[0] == 200:
                        henc = next((hv for hk, hv in rh[1] if hk.lower() == "content-encoding"), "")
                        _maybe_snapshot("/api/history", rh[2], henc)
                if not os.path.exists(os.path.join(CACHE_DIR, "catalog.json")):
                    rc = _proxy_upstream("GET", "/api/catalog", {"Accept-Encoding": "gzip"}, None, timeout=6.0)
                    if rc and rc[0] == 200:
                        cenc = next((hv for hk, hv in rc[1] if hk.lower() == "content-encoding"), "")
                        _maybe_snapshot("/api/catalog", rc[2], cenc)
        except Exception:
            pass
        time.sleep(60.0)


def main() -> None:
    # Prime last known versions from existing disk cache
    global _last_hist_ver
    ch = _load_disk_cache("history")
    if ch:
        try:
            _last_hist_ver = str(json.loads(ch[1].decode("utf-8")).get("results_ver") or "")
        except Exception:
            pass
    threading.Thread(target=_bg_snapshot_loop, daemon=True).start()
    httpd = QuietThreadingHTTPServer((HOST, PORT), RelayHandler)
    print(f"[zzz-relay] listening on http://{HOST}:{PORT} -> upstream {UPSTREAM_HOST}:{UPSTREAM_PORT}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
