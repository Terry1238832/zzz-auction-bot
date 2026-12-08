"""
macOS Native Window Detection, CoreGraphics Input Driver, Retina Capture & Global Hotkeys
=========================================================================================
Drop-in macOS replacement for `win32_driver.py`, tailored for Apple Silicon Macs running:
  - 云·绝区零 iOS/iPadOS App (`CloudGame.app`, `com.miHoYo.cloudgames.Nap`)
  - Zenless Zone Zero Cloud International (`com.hoyoverse.cloudgames.nap`)
  - Browser-based cloud streaming (`cg.mihoyo.com` / `cloud.hoyoverse.com`)
  - PlayCover / native ZZZ windows

Key macOS design choices:
  1. Uses CoreGraphics (`CGWindowListCopyWindowInfo` / `CGDisplayBounds`) for thread-safe
     window tracking in logical screen points (top-left origin matching `CGEvent`).
  2. Strips the native macOS window titlebar (`32 pt` on macOS 26+/Tahoe iPad windows,
     `28 pt` on earlier macOS, `0 pt` in full-screen) with automatic edge verification
     so normalized `[0..1]` ROIs and clicks align with the actual game viewport.
  3. Uses `CGWindowListCreateImage` for single-window full-Retina (`2x`) capture (~25 ms,
     immune to HUD occlusion!) with automatic fallback to `screencapture -x -l -o`.
  4. Uses `CGEventPost(kCGHIDEventTap, ...)` with smooth cubic cursor motion, relative
     `deltaX/deltaY` micro-nudges, and `clickState=1` so UIKitMacHelper (`CloudGame.app`)
     and WebRTC canvases reliably accept clicks without swallowing.
  5. Uses `AXIsProcessTrusted` and `CGPreflightScreenCaptureAccess` for accurate macOS
     TCC permission reporting (never requires `sudo`/root).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import random
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import AppKit
import Quartz
from PIL import Image

# Keep Windows VK_* numeric constants identical so callers stay platform-agnostic.
VK_F6 = 0x75
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79
VK_BACK = 0x08
VK_RETURN = 0x0D
VK_SPACE = 0x20
VK_CONTROL = 0x11
VK_A = 0x41

# Windows VK -> macOS HIToolbox virtual keycode (kVK_*)
_VK_TO_MAC_KEYCODE: Dict[int, int] = {
    VK_F6: 97,       # kVK_F6 (0x61)
    VK_F8: 100,      # kVK_F8 (0x64)
    VK_F9: 101,      # kVK_F9 (0x65)
    VK_F10: 109,     # kVK_F10 (0x6D)
    VK_BACK: 51,     # kVK_Delete (0x33)
    VK_RETURN: 36,   # kVK_Return (0x24)
    VK_SPACE: 49,    # kVK_Space (0x31)
    VK_CONTROL: 59,  # kVK_Control (0x3B)
    VK_A: 0,         # kVK_ANSI_A (0x00)
    ord("0"): 29,
    ord("1"): 18,
    ord("2"): 19,
    ord("3"): 20,
    ord("4"): 21,
    ord("5"): 23,
    ord("6"): 22,
    ord("7"): 26,
    ord("8"): 28,
    ord("9"): 25,
}
_MAC_KVK_COMMAND = 55

# Cache ctypes handle to ApplicationServices for AXIsProcessTrusted
_APP_SERVICES = None
_CF_LIB = None


def _get_app_services():
    global _APP_SERVICES
    if _APP_SERVICES is None:
        lib = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        lib.AXIsProcessTrusted.argtypes = []
        lib.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
        lib.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
        _APP_SERVICES = lib
    return _APP_SERVICES


def _macos_major_version() -> int:
    try:
        ver = platform.mac_ver()[0]
        return int(ver.split(".")[0]) if ver else 15
    except Exception:
        return 15


_DEFAULT_IOS_TITLEBAR_PT = 32 if _macos_major_version() >= 26 else 28
_DEFAULT_STD_TITLEBAR_PT = 28


@dataclass
class WindowInfo:
    hwnd: int
    pid: int
    process_name: str
    title: str
    left: int
    top: int
    width: int
    height: int
    bundle_id: str = ""
    outer_left: Optional[int] = None
    outer_top: Optional[int] = None
    outer_width: Optional[int] = None
    outer_height: Optional[int] = None
    titlebar_inset: int = 0

    @property
    def rect(self) -> Tuple[int, int, int, int]:
        return (self.left, self.top, self.left + self.width, self.top + self.height)

    @property
    def area(self) -> int:
        return max(0, self.width) * max(0, self.height)

    @property
    def aspect_ratio(self) -> float:
        return float(self.width) / float(max(1, self.height))

    @property
    def is_cloud(self) -> bool:
        b = self.bundle_id.lower()
        p = self.process_name.lower()
        t = self.title.lower()
        if any(ex in t for ex in ("phaethon", "拍卖大亨", "拍卖助手", "zzz-auction-bot")):
            return False
        if "cloudgames.nap" in b or "mihoyo.cloudgames" in b or "hoyoverse.cloudgames" in b:
            return True
        if p in ("cloudgame", "zenless zone zero cloud", "zenlesszonezerocloud"):
            return True
        return any(
            k in t
            for k in (
                "云·绝区零",
                "云绝区零",
                "zenless zone zero cloud",
                "米哈游云游戏",
                "cg.mihoyo.com",
                "cloud.hoyoverse.com",
            )
        )

    def display_label(self) -> str:
        tag = "[云绝区零]" if self.is_cloud else f"[{self.process_name or 'Window'}]"
        return f"{tag} {self.title} ({self.width}×{self.height}) #{self.hwnd}"


def enable_dpi_awareness() -> None:
    """No-op on macOS: CoreGraphics operates in logical points & Retina backing automatically."""
    return None


def has_accessibility_permission() -> bool:
    """Return True if this process has macOS Accessibility permission (required for CGEvent clicks)."""
    try:
        return bool(_get_app_services().AXIsProcessTrusted())
    except Exception:
        return False


def request_accessibility_permission() -> bool:
    """Trigger the native macOS Accessibility permission prompt dialog."""
    try:
        import objc
        from Foundation import NSDictionary

        opts = NSDictionary.dictionaryWithObject_forKey_(True, "AXTrustedCheckOptionPrompt")
        ptr = objc.pyobjc_id(opts)
        return bool(_get_app_services().AXIsProcessTrustedWithOptions(ctypes.c_void_p(ptr)))
    except Exception:
        open_privacy_settings("accessibility")
        return has_accessibility_permission()


def has_screen_capture_permission() -> bool:
    """Return True if this process has macOS Screen Recording permission."""
    try:
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:
        return True


def request_screen_capture_permission() -> bool:
    """Trigger the native macOS Screen Recording permission prompt."""
    try:
        return bool(Quartz.CGRequestScreenCaptureAccess())
    except Exception:
        open_privacy_settings("screen_capture")
        return has_screen_capture_permission()


def open_privacy_settings(pane: str = "accessibility") -> None:
    """Open System Settings directly to Accessibility or Screen Recording."""
    url_map = {
        "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
        "screen_capture": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
        "input_monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    }
    target = url_map.get(pane, url_map["accessibility"])
    try:
        subprocess.Popen(["open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def get_permission_status() -> Dict[str, bool]:
    ax = has_accessibility_permission()
    sc = has_screen_capture_permission()
    return {
        "accessibility": ax,
        "screen_capture": sc,
        "ready": ax and sc,
    }


def is_admin() -> bool:
    """
    On macOS, `CGEvent` automation requires Accessibility permission rather than root/UAC.
    Returns `has_accessibility_permission()` for cross-platform compatibility with callers.
    """
    return has_accessibility_permission()


def is_key_pressed(vk_code: int) -> bool:
    """Poll global key state via CoreGraphics (maps Windows VK_* codes to macOS kVK_*)."""
    mac_kc = _VK_TO_MAC_KEYCODE.get(vk_code)
    if mac_kc is None:
        return False
    try:
        return bool(
            Quartz.CGEventSourceKeyState(
                Quartz.kCGEventSourceStateCombinedSessionState,
                mac_kc,
            )
        )
    except Exception:
        return False


def apply_macos_dark_titlebar(win) -> None:
    """Apply native macOS Dark Aqua appearance (`NSAppearanceNameDarkAqua`) to Tk windows."""
    try:
        win.update_idletasks()
        dark = AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
        app = AppKit.NSApplication.sharedApplication()
        if dark is not None and app is not None:
            app.setAppearance_(dark)
            bg_col = AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(
                7.0 / 255.0, 9.0 / 255.0, 13.0 / 255.0, 1.0
            )
            for ns_win in app.windows():
                try:
                    ns_win.setAppearance_(dark)
                    ns_win.setBackgroundColor_(bg_col)
                except Exception:
                    pass
            # Apply custom PHAETHON icon in Dock / Cmd+Tab if present
            root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            for rel in ("assets/AppIcon.png", "assets/AppIcon.icns"):
                icon_path = os.path.join(root_dir, rel)
                if os.path.exists(icon_path):
                    ns_icon = AppKit.NSImage.alloc().initWithContentsOfFile_(icon_path)
                    if ns_icon is not None:
                        app.setApplicationIconImage_(ns_icon)
                    break
    except Exception:
        pass


def _cgimage_to_pil_rgb(cg_img) -> Optional[Image.Image]:
    """Convert a Quartz `CGImage` directly into a PIL RGB image respecting row stride & byte order."""
    if cg_img is None:
        return None
    w = int(Quartz.CGImageGetWidth(cg_img))
    h = int(Quartz.CGImageGetHeight(cg_img))
    if w <= 0 or h <= 0:
        return None
    bpr = int(Quartz.CGImageGetBytesPerRow(cg_img))
    bpp = int(Quartz.CGImageGetBitsPerPixel(cg_img))
    binfo = int(Quartz.CGImageGetBitmapInfo(cg_img))
    provider = Quartz.CGImageGetDataProvider(cg_img)
    if provider is None:
        return None
    raw_data = Quartz.CGDataProviderCopyData(provider)
    if raw_data is None:
        return None
    buf = bytes(raw_data)

    if bpp == 32:
        byte_order = binfo & Quartz.kCGBitmapByteOrderMask
        alpha_info = binfo & Quartz.kCGBitmapAlphaInfoMask
        first_alpha = alpha_info in (
            Quartz.kCGImageAlphaPremultipliedFirst,
            Quartz.kCGImageAlphaFirst,
            Quartz.kCGImageAlphaNoneSkipFirst,
        )
        if byte_order == Quartz.kCGBitmapByteOrder32Little:
            raw_mode = "BGRX" if first_alpha else "XBGR"
        else:
            raw_mode = "XRGB" if first_alpha else "RGBX"
        return Image.frombuffer("RGB", (w, h), buf, "raw", raw_mode, bpr, 1).copy()

    if bpp == 24:
        return Image.frombuffer("RGB", (w, h), buf, "raw", "RGB", bpr, 1).copy()

    return None


def _crop_to_client_rect(img: Image.Image, win: WindowInfo) -> Image.Image:
    """Crop a full-window Retina capture down to `win`'s client (game viewport) rect."""
    ow = win.outer_width if win.outer_width is not None else win.width
    oh = win.outer_height if win.outer_height is not None else win.height
    ol = win.outer_left if win.outer_left is not None else win.left
    ot = win.outer_top if win.outer_top is not None else win.top
    if ow <= 0 or oh <= 0:
        return img
    if ol == win.left and ot == win.top and ow == win.width and oh == win.height:
        return img

    sx = img.width / float(ow)
    sy = img.height / float(oh)
    x1 = max(0, int(round((win.left - ol) * sx)))
    y1 = max(0, int(round((win.top - ot) * sy)))
    x2 = min(img.width, max(x1 + 1, int(round((win.left - ol + win.width) * sx))))
    y2 = min(img.height, max(y1 + 1, int(round((win.top - ot + win.height) * sy))))
    if x1 == 0 and y1 == 0 and x2 == img.width and y2 == img.height:
        return img
    return img.crop((x1, y1, x2, y2))


def capture_window_macos(win: WindowInfo) -> Optional[Image.Image]:
    """
    Capture ONLY `win` at full Retina resolution (2x on MacBook displays), immune to
    overlapping HUD windows!
      1. Fast path (~25ms): `Quartz.CGWindowListCreateImage`
      2. Fallback (~80ms): `screencapture -x -l <wid> -o -t bmp`
    """
    if win.hwnd > 0:
        try:
            cg = Quartz.CGWindowListCreateImage(
                Quartz.CGRectNull,
                Quartz.kCGWindowListOptionIncludingWindow,
                int(win.hwnd),
                Quartz.kCGWindowImageBoundsIgnoreFraming,
            )
            im = _cgimage_to_pil_rgb(cg)
            if im is not None and im.width >= 100 and im.height >= 100:
                return _crop_to_client_rect(im, win)
        except Exception:
            pass

        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(prefix="zzz_cap_", suffix=".bmp")
            os.close(fd)
            res = subprocess.run(
                ["screencapture", "-x", "-l", str(int(win.hwnd)), "-o", "-t", "bmp", tmp_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
            )
            if res.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
                with Image.open(tmp_path) as opened:
                    im = opened.convert("RGB")
                if im.width >= 100 and im.height >= 100:
                    return _crop_to_client_rect(im, win)
        except Exception:
            pass
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
    return None


def _get_display_rects() -> List[Tuple[float, float, float, float]]:
    """Return active display bounds `(x, y, w, h)` in Quartz top-left logical points."""
    rects: List[Tuple[float, float, float, float]] = []
    try:
        err, displays, count = Quartz.CGGetActiveDisplayList(16, None, None)
        if err == 0 and displays:
            for did in displays[:count]:
                b = Quartz.CGDisplayBounds(did)
                rects.append((float(b.origin.x), float(b.origin.y), float(b.size.width), float(b.size.height)))
    except Exception:
        pass
    return rects


def _is_fullscreen_rect(x: float, y: float, w: float, h: float, displays: List[Tuple[float, float, float, float]]) -> bool:
    for dx, dy, dw, dh in displays:
        if abs(x - dx) <= 4.0 and abs(y - dy) <= 4.0 and w >= dw - 4.0 and h >= dh - 4.0:
            return True
    return False


def _detect_titlebar_pt_from_image(wid: int, outer_w: int, outer_h: int, default_pt: int) -> int:
    """
    Probe a single-window capture once (cached by caller) to verify exact macOS titlebar height
    in logical points (handles Light/Dark mode and macOS 15 28pt vs macOS 26/27 32pt).
    """
    if not has_screen_capture_permission():
        return default_pt
    try:
        import numpy as np

        cg = Quartz.CGWindowListCreateImage(
            Quartz.CGRectNull,
            Quartz.kCGWindowListOptionIncludingWindow,
            int(wid),
            Quartz.kCGWindowImageBoundsIgnoreFraming,
        )
        im = _cgimage_to_pil_rgb(cg)
        if im is None or outer_h <= 0 or im.height < 120:
            return default_pt
        scale = im.height / float(outer_h)
        max_y = min(im.height - 2, int(round(48 * scale)))
        min_y = max(4, int(round(20 * scale)))
        # Sample middle horizontal band (avoids traffic lights on left and title text in center)
        x_a = int(im.width * 0.14)
        x_b = int(im.width * 0.32)
        if x_b - x_a < 16:
            return default_pt
        strip = np.asarray(im.crop((x_a, 0, x_b, max_y)), dtype=np.float32)
        top_ref = np.median(strip[max(1, int(round(4 * scale))) : max(2, int(round(12 * scale)))], axis=(0, 1))
        # Verify the top strip really looks like a uniform macOS titlebar (not full-bleed game art)
        top_std = float(strip[max(1, int(round(4 * scale))) : max(2, int(round(12 * scale)))].std())
        if top_std > 6.0:
            return default_pt
        row_diff = np.abs(strip - top_ref).mean(axis=(1, 2))
        for py in range(min_y, max_y):
            if row_diff[py] > 18.0:
                pt = int(round(py / scale))
                if 20 <= pt <= 44:
                    return pt
    except Exception:
        pass
    return default_pt


class MacDriver:
    """Native macOS CoreGraphics window tracker & Cloud ZZZ click driver (API-compatible with Win32Driver)."""

    BUNDLE_ID_PRIORITY = (
        "com.mihoyo.cloudgames.nap",
        "com.hoyoverse.cloudgames.nap",
        "com.mihoyo.nap",
        "com.hoyoverse.nap",
    )
    PROCESS_PRIORITY_KEYWORDS = (
        "zenless zone zero cloud",
        "zenlesszonezerocloud",
        "zenlesszonezero",
    )
    TITLE_KEYWORDS = (
        "云·绝区零",
        "云绝区零",
        "zenless zone zero cloud",
        "绝区零",
        "zenlesszonezero",
        "zenless zone zero",
        "米哈游云游戏",
        "cg.mihoyo.com",
        "cloud.hoyoverse.com",
    )
    EXCLUDE_TITLE_KEYWORDS = (
        "phaethon",
        "拍卖大亨",
        "拍卖助手",
        "zzz-auction-bot",
    )
    BROWSER_BUNDLE_IDS = (
        "com.google.chrome",
        "com.microsoft.edgemac",
        "com.apple.safari",
        "company.thebrowser.browser",
        "org.mozilla.firefox",
        "com.brave.browser",
    )

    def __init__(
        self,
        jitter_px: int = 2,
        cloud_mode: bool = True,
        cloud_latency_ms: int = 160,
        background_click_mode: bool = True,
    ):
        enable_dpi_awareness()
        self.jitter_px = jitter_px
        self.cloud_mode = cloud_mode
        self.cloud_latency_ms = cloud_latency_ms
        self.background_click_mode = background_click_mode
        self._last_click_time = 0.0
        self._bg_event_num = int(time.time() * 1000) & 0x7FFF
        self._own_pid = os.getpid()
        self._bundle_cache: Dict[int, str] = {}
        self._is_ios_app_cache: Dict[int, bool] = {}
        self._titlebar_cache: Dict[Tuple[int, int, int], int] = {}
        self._lower_self_cb: Optional[Callable[[], None]] = None
        self.last_click_diag: Dict[str, object] = {}

    def set_lower_self_callback(self, cb: Optional[Callable[[], None]]) -> None:
        """Optional main-thread callback allowing the driver to lower our Tk HUD window."""
        self._lower_self_cb = cb

    def _app_meta(self, pid: int) -> Tuple[str, bool]:
        """Return `(bundle_id, is_ios_wrapped_bundle)` for a running PID (cached)."""
        if pid in self._bundle_cache:
            return self._bundle_cache[pid], self._is_ios_app_cache.get(pid, False)
        bid = ""
        is_ios = False
        try:
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is not None:
                bid = str(app.bundleIdentifier() or "")
                burl = app.bundleURL()
                if burl is not None:
                    bpath = str(burl.path() or "")
                    if "/Wrapper/" in bpath or os.path.exists(os.path.join(bpath, "WrappedBundle")):
                        is_ios = True
        except Exception:
            pass
        if len(self._bundle_cache) > 256:
            self._bundle_cache.clear()
            self._is_ios_app_cache.clear()
        self._bundle_cache[pid] = bid
        self._is_ios_app_cache[pid] = is_ios
        return bid, is_ios

    def _compute_titlebar_inset(
        self,
        wid: int,
        bid: str,
        is_ios: bool,
        outer_x: int,
        outer_y: int,
        outer_w: int,
        outer_h: int,
        displays: List[Tuple[float, float, float, float]],
    ) -> int:
        if _is_fullscreen_rect(outer_x, outer_y, outer_w, outer_h, displays):
            return 0
        bl = bid.lower()
        # CloudGame.app (iOS/iPadOS wrapped bundle) or PlayCover ZZZ: exact probed titlebar height
        if is_ios or any(k in bl for k in self.BUNDLE_ID_PRIORITY) or "playcover" in bl:
            cache_key = (wid, outer_w, outer_h)
            if cache_key not in self._titlebar_cache:
                inset = _detect_titlebar_pt_from_image(wid, outer_w, outer_h, _DEFAULT_IOS_TITLEBAR_PT)
                if len(self._titlebar_cache) > 64:
                    self._titlebar_cache.clear()
                self._titlebar_cache[cache_key] = inset
            return self._titlebar_cache[cache_key]
        # Browsers in windowed mode have variable tab/bookmark bars; don't over-guess, user can fullscreen or calibrate.
        if bl in self.BROWSER_BUNDLE_IDS:
            return 0
        return _DEFAULT_STD_TITLEBAR_PT

    def list_visible_windows(self, exclude_self: bool = True) -> List[WindowInfo]:
        results: List[WindowInfo] = []
        displays = _get_display_rects()
        opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        raw_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID)
        if not raw_list:
            return results

        for w in raw_list:
            try:
                layer = int(w.get(Quartz.kCGWindowLayer, 0))
                if layer != 0:
                    continue
                alpha = float(w.get(Quartz.kCGWindowAlpha, 1.0))
                if alpha <= 0.01:
                    continue
                pid = int(w.get(Quartz.kCGWindowOwnerPID, 0))
                if exclude_self and pid == self._own_pid:
                    continue
                wid = int(w.get(Quartz.kCGWindowNumber, 0))
                owner = str(w.get(Quartz.kCGWindowOwnerName, "") or "")
                title = str(w.get(Quartz.kCGWindowName, "") or "")
                bounds = w.get(Quartz.kCGWindowBounds) or {}
                ox = int(round(float(bounds.get("X", 0))))
                oy = int(round(float(bounds.get("Y", 0))))
                ow = int(round(float(bounds.get("Width", 0))))
                oh = int(round(float(bounds.get("Height", 0))))
                if ow < 320 or oh < 200:
                    continue
                # On macOS without Screen Recording permission, kCGWindowName may be empty;
                # fall back to owner name so CloudGame is still discoverable via Bundle ID!
                bid, is_ios = self._app_meta(pid)
                display_title = title if title else owner
                if not display_title:
                    continue

                inset = self._compute_titlebar_inset(wid, bid, is_ios, ox, oy, ow, oh, displays)
                cx, cy, cw, ch = ox, oy + inset, ow, max(1, oh - inset)
                # CloudGame.app (iPad-on-Mac) streams ZZZ inside a centered 16:9 canvas with dark top/bottom
                # (or left/right) safe-area padding when the window aspect ratio isn't 16:9.
                bl = bid.lower()
                if is_ios or "cloudgames.nap" in bl:
                    target_ar = 16.0 / 9.0
                    cur_ar = cw / float(max(1, ch))
                    if cur_ar < target_ar - 0.03:
                        fit_h = max(1, int(round(cw / target_ar)))
                        cy += (ch - fit_h) // 2
                        ch = fit_h
                    elif cur_ar > target_ar + 0.03:
                        fit_w = max(1, int(round(ch * target_ar)))
                        cx += (cw - fit_w) // 2
                        cw = fit_w
                results.append(
                    WindowInfo(
                        hwnd=wid,
                        pid=pid,
                        process_name=owner,
                        title=display_title,
                        left=cx,
                        top=cy,
                        width=cw,
                        height=ch,
                        bundle_id=bid,
                        outer_left=ox,
                        outer_top=oy,
                        outer_width=ow,
                        outer_height=oh,
                        titlebar_inset=inset,
                    )
                )
            except Exception:
                continue

        results.sort(key=lambda win: (0 if win.is_cloud else 1, -win.area))
        return results

    def find_zzz_window(self, preferred_hwnd: Optional[int] = None) -> Optional[WindowInfo]:
        wins = self.list_visible_windows(exclude_self=True)
        if preferred_hwnd is not None:
            for w in wins:
                if w.hwnd == preferred_hwnd:
                    return w

        # 1. Exact Bundle ID match (most reliable on macOS — works even before Screen Recording unlocks titles!)
        bundle_matches = [
            w for w in wins
            if any(k in w.bundle_id.lower() for k in self.BUNDLE_ID_PRIORITY)
        ]
        if bundle_matches:
            bundle_matches.sort(key=lambda w: (0 if w.is_cloud else 1, -w.area))
            return bundle_matches[0]

        # 2. Process name match
        proc_matches = [
            w for w in wins
            if any(k in w.process_name.lower() for k in self.PROCESS_PRIORITY_KEYWORDS)
            or w.process_name.lower() == "cloudgame"
        ]
        if proc_matches:
            proc_matches.sort(key=lambda w: (0 if w.is_cloud else 1, -w.area))
            return proc_matches[0]

        # 3. Title keyword match (excluding bot dashboard / project windows)
        title_matches = [
            w for w in wins
            if any(k in w.title.lower() for k in self.TITLE_KEYWORDS)
            and not any(ex in w.title.lower() for ex in self.EXCLUDE_TITLE_KEYWORDS)
        ]
        if title_matches:
            title_matches.sort(key=lambda w: (0 if w.is_cloud else 1, -w.area))
            return title_matches[0]

        return None

    def _frontmost_pid(self) -> int:
        try:
            fm = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            return int(fm.processIdentifier()) if fm is not None else 0
        except Exception:
            return 0

    def _window_at_point(self, x: int, y: int) -> Tuple[int, int, str]:
        """Return `(window_number, pid, owner_name)` currently topmost normal window at `(x, y)`."""
        opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        raw_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID)
        if not raw_list:
            return 0, 0, ""
        skip_bids = ("com.apple.dock", "com.apple.WindowManager", "com.apple.controlcenter")
        skip_owners = ("Window Server", "Dock", "程序坞")
        for w in raw_list:
            try:
                layer = int(w.get(Quartz.kCGWindowLayer, 0))
                if layer != 0:
                    continue
                alpha = float(w.get(Quartz.kCGWindowAlpha, 1.0))
                if alpha <= 0.01:
                    continue
                bounds = w.get(Quartz.kCGWindowBounds) or {}
                bx = float(bounds.get("X", 0))
                by = float(bounds.get("Y", 0))
                bw = float(bounds.get("Width", 0))
                bh = float(bounds.get("Height", 0))
                if bw <= 1 or bh <= 1:
                    continue
                if bx <= x < bx + bw and by <= y < by + bh:
                    owner = str(w.get(Quartz.kCGWindowOwnerName, "") or "")
                    pid = int(w.get(Quartz.kCGWindowOwnerPID, 0))
                    if owner in skip_owners:
                        continue
                    bid, _ = self._app_meta(pid)
                    if bid in skip_bids:
                        continue
                    return (
                        int(w.get(Quartz.kCGWindowNumber, 0)),
                        pid,
                        owner,
                    )
            except Exception:
                continue
        return 0, 0, ""

    def _pid_for_window(self, hwnd: int) -> int:
        opts = Quartz.kCGWindowListOptionIncludingWindow
        raw_list = Quartz.CGWindowListCopyWindowInfo(opts, int(hwnd))
        if raw_list:
            try:
                return int(raw_list[0].get(Quartz.kCGWindowOwnerPID, 0))
            except Exception:
                pass
        return 0

    def _ensure_not_occluded_by_self(self, x: int, y: int) -> None:
        """If our own Tk HUD window covers `(x, y)`, request lowering it on the UI thread."""
        _, pid, _ = self._window_at_point(x, y)
        if pid == self._own_pid and self._lower_self_cb is not None:
            try:
                self._lower_self_cb()
                time.sleep(0.06)
            except Exception:
                pass

    def focus_window(self, hwnd: int, pid: Optional[int] = None) -> bool:
        """
        Activate target application ONLY if its PID is not already frontmost.
        Avoids disrupting inner WebRTC / UIKitMacHelper pointer capture on Cloud ZZZ!
        """
        try:
            tgt_pid = pid if pid else self._pid_for_window(hwnd)
            if not tgt_pid:
                return False
            if self._frontmost_pid() == tgt_pid:
                return True
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(tgt_pid)
            if app is None:
                return False
            try:
                if app.isHidden():
                    app.unhide()
            except Exception:
                pass
            flags = (
                AppKit.NSApplicationActivateIgnoringOtherApps
                | AppKit.NSApplicationActivateAllWindows
            )
            ok = bool(app.activateWithOptions_(flags))
            time.sleep(0.08)
            if self._frontmost_pid() != tgt_pid:
                # macOS 14+ ignores NSApplicationActivateIgnoringOtherApps for background callers;
                # use LaunchServices (`open -b`) which reliably raises the target app.
                bid, _ = self._app_meta(tgt_pid)
                if bid:
                    try:
                        subprocess.run(
                            ["open", "-b", bid],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=2.0,
                        )
                        time.sleep(0.14 if self.cloud_mode else 0.08)
                        ok = self._frontmost_pid() == tgt_pid
                    except Exception:
                        pass
            elif self.cloud_mode:
                time.sleep(0.05)
            return ok
        except Exception:
            return False

    def ensure_target_exposed(self, win: WindowInfo, nx: float, ny: float) -> bool:
        """
        Ensure `win` is uncovered at `(nx, ny)` and active before clicking.
        In `background_click_mode` (`CGEventPostToPid`), skip focusing/raising so the user's
        foreground app and mouse cursor are never disturbed!
        """
        if self.background_click_mode and win.pid > 0:
            return True
        px = int(round(win.left + nx * win.width))
        py = int(round(win.top + ny * win.height))
        self._ensure_not_occluded_by_self(px, py)
        _, under_pid, _ = self._window_at_point(px, py)
        fg_pid = self._frontmost_pid()
        if under_pid == win.pid and fg_pid == win.pid:
            return True
        ok = self.focus_window(win.hwnd, pid=win.pid)
        # Double-check after activating
        _, under_after, _ = self._window_at_point(px, py)
        if under_after == self._own_pid and self._lower_self_cb is not None:
            try:
                self._lower_self_cb()
                time.sleep(0.06)
            except Exception:
                pass
        return ok

    def get_cursor_pos(self) -> Tuple[int, int]:
        try:
            evt = Quartz.CGEventCreate(None)
            loc = Quartz.CGEventGetLocation(evt)
            return int(round(loc.x)), int(round(loc.y))
        except Exception:
            return 0, 0

    def _post_mouse_event(
        self,
        event_type: int,
        x: float,
        y: float,
        button: int = Quartz.kCGMouseButtonLeft,
        click_state: Optional[int] = None,
        dx: int = 0,
        dy: int = 0,
    ) -> int:
        try:
            evt = Quartz.CGEventCreateMouseEvent(None, event_type, (float(x), float(y)), button)
            if evt is None:
                return 0
            if click_state is not None:
                Quartz.CGEventSetIntegerValueField(evt, Quartz.kCGMouseEventClickState, int(click_state))
            if dx or dy:
                Quartz.CGEventSetIntegerValueField(evt, Quartz.kCGMouseEventDeltaX, int(dx))
                Quartz.CGEventSetIntegerValueField(evt, Quartz.kCGMouseEventDeltaY, int(dy))
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, evt)
            return 1
        except Exception:
            return 0

    def move_smooth(self, x: int, y: int, duration: float = 0.10) -> Tuple[int, int]:
        """
        Smooth cubic pointer movement with relative deltaX/deltaY micro-nudges at landing
        so UIKitMacHelper (`CloudGame.app`) and WebRTC hover states react like a real mouse.
        """
        sx, sy = self.get_cursor_pos()
        tx = int(x + random.randint(-self.jitter_px, self.jitter_px))
        ty = int(y + random.randint(-self.jitter_px, self.jitter_px))
        steps = max(5, int(duration / 0.015))
        prev_x, prev_y = sx, sy
        for i in range(1, steps + 1):
            t = i / steps
            u = 3 * t * t - 2 * t * t * t
            cx = int(round(sx + (tx - sx) * u))
            cy = int(round(sy + (ty - sy) * u))
            self._post_mouse_event(Quartz.kCGEventMouseMoved, cx, cy, dx=cx - prev_x, dy=cy - prev_y)
            prev_x, prev_y = cx, cy
            time.sleep(duration / steps)

        # Micro-approach with relative deltas to reliably wake cloud-stream hover/pointer capture
        self._post_mouse_event(Quartz.kCGEventMouseMoved, tx - 6, ty - 4, dx=(tx - 6) - prev_x, dy=(ty - 4) - prev_y)
        time.sleep(0.022)
        self._post_mouse_event(Quartz.kCGEventMouseMoved, tx - 3, ty - 2, dx=3, dy=2)
        time.sleep(0.018)
        self._post_mouse_event(Quartz.kCGEventMouseMoved, tx, ty, dx=3, dy=2)
        time.sleep(0.018)
        try:
            Quartz.CGAssociateMouseAndMouseCursorPosition(True)
        except Exception:
            pass
        return tx, ty

    def click_screen(
        self,
        x: int,
        y: int,
        min_cooldown: float = 0.22,
        use_mouse_event: bool = False,
        expected_pid: Optional[int] = None,
    ) -> Dict[str, object]:
        now = time.time()
        if now - self._last_click_time < min_cooldown:
            time.sleep(min_cooldown - (now - self._last_click_time))

        ax_ok = has_accessibility_permission()
        if not ax_ok:
            cur_x, cur_y = self.get_cursor_pos()
            _, under_pid, under_proc = self._window_at_point(x, y)
            diag = {
                "target": [x, y],
                "cursor": [cur_x, cur_y],
                "sendinput_ret": [0, 0],
                "under_proc": under_proc,
                "under_pid": under_pid,
                "fg_hwnd": 0,
                "fg_pid": self._frontmost_pid(),
                "is_admin": False,
                "accessibility_ok": False,
                "screen_capture_ok": has_screen_capture_permission(),
                "method": "blocked_no_accessibility",
            }
            self.last_click_diag = diag
            self._last_click_time = time.time()
            return diag

        self._ensure_not_occluded_by_self(x, y)
        if expected_pid is not None:
            _, pre_pid, pre_proc = self._window_at_point(x, y)
            if pre_pid and pre_pid != expected_pid:
                diag = {
                    "target": [x, y],
                    "cursor": list(self.get_cursor_pos()),
                    "sendinput_ret": [0, 0],
                    "under_proc": pre_proc,
                    "under_pid": pre_pid,
                    "fg_hwnd": 0,
                    "fg_pid": self._frontmost_pid(),
                    "is_admin": True,
                    "accessibility_ok": True,
                    "screen_capture_ok": has_screen_capture_permission(),
                    "method": "blocked_occluded",
                }
                self.last_click_diag = diag
                self._last_click_time = time.time()
                return diag

        tx, ty = self.move_smooth(x, y, duration=0.10)
        if self.cloud_mode:
            time.sleep(0.085)

        cur_x, cur_y = self.get_cursor_pos()
        _, under_pid, under_proc = self._window_at_point(tx, ty)

        hold = random.uniform(0.110, 0.160) if self.cloud_mode else random.uniform(0.055, 0.090)
        ret_down = self._post_mouse_event(
            Quartz.kCGEventLeftMouseDown, tx, ty, click_state=1
        )
        time.sleep(hold)
        ret_up = self._post_mouse_event(
            Quartz.kCGEventLeftMouseUp, tx, ty, click_state=1
        )

        if self.cloud_mode:
            time.sleep(max(0.08, self.cloud_latency_ms / 1000.0))
        self._last_click_time = time.time()

        fg_pid = self._frontmost_pid()
        diag = {
            "target": [x, y],
            "cursor": [cur_x, cur_y],
            "sendinput_ret": [ret_down, ret_up],
            "under_proc": under_proc,
            "under_pid": under_pid,
            "fg_hwnd": 0,
            "fg_pid": fg_pid,
            "is_admin": ax_ok,
            "accessibility_ok": ax_ok,
            "screen_capture_ok": has_screen_capture_permission(),
            "method": "cgevent_hid" if not use_mouse_event else "cgevent_hid_alt",
        }
        self.last_click_diag = diag
        return diag

    def click_norm(self, win: WindowInfo, nx: float, ny: float, use_mouse_event: bool = False) -> Tuple[int, int]:
        px = int(round(win.left + nx * win.width))
        py = int(round(win.top + ny * win.height))
        if self.background_click_mode and win.pid > 0:
            self.click_pid_background(win, nx, ny, stamp_window=True, wake_tap=False)
            return px, py
        self.click_screen(px, py, use_mouse_event=use_mouse_event, expected_pid=win.pid)
        self.last_click_diag["win_hwnd"] = win.hwnd
        return px, py

    def click_pid_background(
        self,
        win: WindowInfo,
        nx: float,
        ny: float,
        stamp_window: bool = True,
        wake_tap: bool = False,
        min_cooldown: float = 0.18,
    ) -> Dict[str, object]:
        """
        Send a mouse click directly to `win.pid` via `CGEventPostToPid` WITHOUT moving the
        real system cursor or activating/focusing `win` (verified live on CloudGame.app!).
        """
        now = time.time()
        if now - self._last_click_time < min_cooldown:
            time.sleep(min_cooldown - (now - self._last_click_time))

        ax_ok = has_accessibility_permission()
        px_base = int(round(win.left + nx * win.width))
        py_base = int(round(win.top + ny * win.height))
        before_cursor = self.get_cursor_pos()
        before_fg = self._frontmost_pid()
        if not ax_ok:
            diag_na: Dict[str, object] = {
                "target": [px_base, py_base],
                "cursor": list(before_cursor),
                "sendinput_ret": [0, 0],
                "under_proc": win.process_name,
                "under_pid": int(win.pid),
                "fg_hwnd": 0,
                "fg_pid": before_fg,
                "win_hwnd": int(win.hwnd),
                "is_admin": False,
                "accessibility_ok": False,
                "screen_capture_ok": has_screen_capture_permission(),
                "method": "blocked_no_accessibility",
            }
            self.last_click_diag = diag_na
            self._last_click_time = time.time()
            return diag_na

        tx = float(px_base + random.randint(-self.jitter_px, self.jitter_px))
        ty = float(py_base + random.randint(-self.jitter_px, self.jitter_px))
        src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)
        hold = random.uniform(0.095, 0.135) if self.cloud_mode else random.uniform(0.050, 0.080)

        def _next_ev_num() -> int:
            self._bg_event_num = (self._bg_event_num + 1) & 0x7FFF
            return self._bg_event_num

        ev_num = _next_ev_num()

        def _send(etype: int, x: float, y: float, cstate: Optional[int] = None, dx: int = 0, dy: int = 0) -> int:
            try:
                ev = Quartz.CGEventCreateMouseEvent(src, etype, (x, y), Quartz.kCGMouseButtonLeft)
                if ev is None:
                    return 0
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventTargetUnixProcessID, int(win.pid))
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventNumber, ev_num)
                if stamp_window and win.hwnd > 0:
                    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventWindowUnderMousePointer, int(win.hwnd))
                    Quartz.CGEventSetIntegerValueField(
                        ev, Quartz.kCGMouseEventWindowUnderMousePointerThatCanHandleThisEvent, int(win.hwnd)
                    )
                if cstate is not None:
                    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, int(cstate))
                if dx or dy:
                    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventDeltaX, int(dx))
                    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventDeltaY, int(dy))
                Quartz.CGEventPostToPid(int(win.pid), ev)
                return 1
            except Exception:
                return 0

        _send(Quartz.kCGEventMouseMoved, tx - 4.0, ty - 2.0, dx=0, dy=0)
        time.sleep(0.020)
        _send(Quartz.kCGEventMouseMoved, tx, ty, dx=4, dy=2)
        time.sleep(0.040 if self.cloud_mode else 0.020)
        if wake_tap:
            _send(Quartz.kCGEventLeftMouseDown, tx, ty, cstate=1)
            time.sleep(hold)
            _send(Quartz.kCGEventLeftMouseUp, tx, ty, cstate=1)
            time.sleep(0.18)
            ev_num = _next_ev_num()
        r_dn = _send(Quartz.kCGEventLeftMouseDown, tx, ty, cstate=1)
        time.sleep(hold)
        r_up = _send(Quartz.kCGEventLeftMouseUp, tx, ty, cstate=1)
        if self.cloud_mode:
            time.sleep(max(0.08, self.cloud_latency_ms / 1000.0))
        self._last_click_time = time.time()

        after_cursor = self.get_cursor_pos()
        after_fg = self._frontmost_pid()
        diag: Dict[str, object] = {
            "target": [px_base, py_base],
            "cursor": list(after_cursor),
            "cursor_moved": before_cursor != after_cursor,
            "sendinput_ret": [r_dn, r_up],
            "under_proc": win.process_name,
            "under_pid": int(win.pid),
            "win_hwnd": int(win.hwnd),
            "fg_hwnd": 0,
            "fg_pid": after_fg,
            "focus_stolen": before_fg != after_fg,
            "is_admin": True,
            "accessibility_ok": True,
            "screen_capture_ok": has_screen_capture_permission(),
            "method": "cgevent_post_to_pid",
        }
        self.last_click_diag = diag
        return diag

    def click_cloud_button(
        self,
        win: WindowInfo,
        nx: float,
        ny: float,
        idempotent: bool = True,
        wake_norm: Optional[Tuple[float, float]] = None,
        gap_sec: float = 0.28,
    ) -> Tuple[int, int]:
        """
        Cloud ZZZ (云·绝区零) anti-swallow click cadence on macOS:
          - Ensures window is visible & frontmost only when needed.
          - idempotent=True: double-tap with `gap_sec`.
          - idempotent=False: optional neutral wake click -> `gap_sec` -> single target click.
        """
        self.ensure_target_exposed(win, nx, ny)
        if not self.cloud_mode:
            return self.click_norm(win, nx, ny)
        if idempotent:
            self.click_norm(win, nx, ny)
            time.sleep(gap_sec)
            px, py = self.click_norm(win, nx, ny)
            self.last_click_diag["cloud_mode_clicks"] = "double_tap"
            return px, py
        if wake_norm is not None:
            self.click_norm(win, wake_norm[0], wake_norm[1])
            time.sleep(gap_sec)
        px, py = self.click_norm(win, nx, ny)
        self.last_click_diag["cloud_mode_clicks"] = "wake_then_single" if wake_norm else "single_after_awake"
        return px, py

    def _post_key(self, mac_kc: int, key_down: bool, flags: int = 0) -> None:
        if not has_accessibility_permission():
            return
        try:
            evt = Quartz.CGEventCreateKeyboardEvent(None, int(mac_kc), bool(key_down))
            if evt is not None:
                if flags:
                    Quartz.CGEventSetFlags(evt, flags)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, evt)
        except Exception:
            pass

    def press_scancode_key(self, vk: int, hold: float = 0.08) -> None:
        """Send a CoreGraphics virtual keypress matching the given Windows VK_* code."""
        mac_kc = _VK_TO_MAC_KEYCODE.get(vk)
        if mac_kc is None:
            return
        self._post_key(mac_kc, True)
        time.sleep(hold)
        self._post_key(mac_kc, False)

    def type_number_and_enter(self, value: int, press_enter: bool = False) -> None:
        key_hold = 0.048 if self.cloud_mode else 0.030
        key_gap = 0.055 if self.cloud_mode else 0.025
        # Select all via Cmd+A (macOS/iPadOS apps)
        self._post_key(_MAC_KVK_COMMAND, True)
        time.sleep(0.025)
        self._post_key(_VK_TO_MAC_KEYCODE[VK_A], True, flags=Quartz.kCGEventFlagMaskCommand)
        time.sleep(key_hold)
        self._post_key(_VK_TO_MAC_KEYCODE[VK_A], False, flags=Quartz.kCGEventFlagMaskCommand)
        self._post_key(_MAC_KVK_COMMAND, False)
        time.sleep(key_gap)
        self.press_scancode_key(VK_BACK, hold=key_hold)
        time.sleep(key_gap)
        for ch in str(int(value)):
            self.press_scancode_key(ord(ch), hold=key_hold)
            time.sleep(key_gap)
        if press_enter:
            self.press_scancode_key(VK_RETURN, hold=key_hold)
