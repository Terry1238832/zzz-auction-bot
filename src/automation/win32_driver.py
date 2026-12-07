"""
DPI-Aware Windows Win32 Window Detection, Bulletproof Input Driver, & Global Hotkeys
====================================================================================
Fixes EVERY common Windows auto-click failure mode on Cloud ZZZ (云·绝区零):
  1. Auto-detects if our own HUD window covers target (px, py) via WindowFromPoint
     and drops our HUD behind ZZZ before clicking — NEVER clicks our own HUD!
  2. Uses AttachThreadInput + SetForegroundWindow so background worker threads
     reliably activate Cloud ZZZ.
  3. Uses SetCursorPos + SendInput (with exact 64-bit argtypes & primary-screen
     absolute mapping) + logs exact cursor landing, target HWND under cursor, and
     SendInput return code for instant diagnostics.
"""
from __future__ import annotations

import sys

if sys.platform == "darwin":
    from .mac_driver import (
        MacDriver as Win32Driver,
        VK_A,
        VK_BACK,
        VK_CONTROL,
        VK_F6,
        VK_F8,
        VK_F9,
        VK_F10,
        VK_RETURN,
        VK_SPACE,
        WindowInfo,
        apply_macos_dark_titlebar,
        capture_window_macos,
        enable_dpi_awareness,
        get_permission_status,
        has_accessibility_permission,
        has_screen_capture_permission,
        is_admin,
        is_key_pressed,
        open_privacy_settings,
        request_accessibility_permission,
        request_screen_capture_permission,
    )
else:
    import ctypes
    import ctypes.wintypes as wt
    import os
    import random
    import time
    from dataclasses import dataclass
    from typing import Dict, List, Optional, Tuple

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    shell32 = ctypes.windll.shell32

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_ABSOLUTE = 0x8000
    MOUSEEVENTF_VIRTUALDESK = 0x4000
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_SCANCODE = 0x0008

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    HWND_BOTTOM = wt.HWND(1)
    SWP_NOSIZE = 0x0001
    SWP_NOMOVE = 0x0002
    SWP_NOACTIVATE = 0x0010

    VK_F6 = 0x75
    VK_F8 = 0x77
    VK_F9 = 0x78
    VK_F10 = 0x79
    VK_BACK = 0x08
    VK_RETURN = 0x0D
    VK_SPACE = 0x20
    VK_CONTROL = 0x11
    VK_A = 0x41

    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]


    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]


    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


    class INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]


    class POINT(ctypes.Structure):
        _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


    # Explicit Win32 signatures so 64-bit handles/pointers never truncate!
    user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wt.UINT
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wt.BOOL
    user32.WindowFromPoint.argtypes = [POINT]
    user32.WindowFromPoint.restype = wt.HWND
    user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
    user32.GetAncestor.restype = wt.HWND
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.SetWindowPos.restype = wt.BOOL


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

        @property
        def rect(self) -> Tuple[int, int, int, int]:
            return (self.left, self.top, self.left + self.width, self.top + self.height)

        @property
        def area(self) -> int:
            return max(0, self.width) * max(0, self.height)

        @property
        def is_cloud(self) -> bool:
            p = self.process_name.lower()
            t = self.title.lower()
            return ("cloud" in p) or ("云" in t) or ("cloud" in t) or ("cg.mihoyo" in t)

        def display_label(self) -> str:
            tag = "[云绝区零]" if self.is_cloud else f"[{self.process_name or 'Window'}]"
            return f"{tag} {self.title} ({self.width}×{self.height}) #{self.hwnd}"


    def enable_dpi_awareness() -> None:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                user32.SetProcessDPIAware()
            except Exception:
                pass


    def is_admin() -> bool:
        try:
            return bool(shell32.IsUserAnAdmin())
        except Exception:
            return False


    def is_key_pressed(vk_code: int) -> bool:
        return bool(user32.GetAsyncKeyState(vk_code) & 0x8000)


    def _get_process_basename(pid: int) -> str:
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not hproc:
            return ""
        try:
            size = wt.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
            return ""
        finally:
            kernel32.CloseHandle(hproc)


    class Win32Driver:
        """Bulletproof Cloud ZZZ & Native ZZZ window tracker and click driver."""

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
        )

        def __init__(self, jitter_px: int = 2, cloud_mode: bool = True, cloud_latency_ms: int = 160):
            enable_dpi_awareness()
            self.jitter_px = jitter_px
            self.cloud_mode = cloud_mode
            self.cloud_latency_ms = cloud_latency_ms
            self._last_click_time = 0.0
            self._own_pid = os.getpid()
            self.last_click_diag: Dict[str, object] = {}

        def list_visible_windows(self, exclude_self: bool = True) -> List[WindowInfo]:
            EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
            results: List[WindowInfo] = []

            def callback(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                pid = wt.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if exclude_self and int(pid.value) == self._own_pid:
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                title = ""
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buf, length + 1)
                    title = buf.value

                crect = wt.RECT()
                if user32.GetClientRect(hwnd, ctypes.byref(crect)):
                    pt_tl = POINT(crect.left, crect.top)
                    pt_br = POINT(crect.right, crect.bottom)
                    user32.ClientToScreen(hwnd, ctypes.byref(pt_tl))
                    user32.ClientToScreen(hwnd, ctypes.byref(pt_br))
                    w = pt_br.x - pt_tl.x
                    h = pt_br.y - pt_tl.y
                    if w >= 320 and h >= 200 and title:
                        pname = _get_process_basename(int(pid.value))
                        results.append(WindowInfo(int(hwnd), int(pid.value), pname, title, pt_tl.x, pt_tl.y, w, h))
                return True

            user32.EnumWindows(EnumWindowsProc(callback), 0)
            results.sort(key=lambda w: -w.area)
            return results

        def find_zzz_window(self, preferred_hwnd: Optional[int] = None) -> Optional[WindowInfo]:
            wins = self.list_visible_windows(exclude_self=True)
            if preferred_hwnd is not None:
                for w in wins:
                    if w.hwnd == preferred_hwnd:
                        return w

            proc_matches = [
                w for w in wins
                if any(k in w.process_name.lower() for k in self.PROCESS_PRIORITY_KEYWORDS)
            ]
            if proc_matches:
                proc_matches.sort(key=lambda w: (0 if w.is_cloud else 1, -w.area))
                return proc_matches[0]

            title_matches = [
                w for w in wins
                if any(k in w.title.lower() for k in self.TITLE_KEYWORDS)
            ]
            if title_matches:
                title_matches.sort(key=lambda w: (0 if w.is_cloud else 1, -w.area))
                return title_matches[0]

            return None

        def _window_at_point(self, x: int, y: int) -> Tuple[int, int, str]:
            """Return (root_hwnd, pid, process_name) currently topmost at screen pixel (x, y)."""
            h = user32.WindowFromPoint(POINT(int(x), int(y)))
            if not h:
                return 0, 0, ""
            root = user32.GetAncestor(h, 2) or h  # GA_ROOT = 2
            pid = wt.DWORD()
            user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
            return int(root), int(pid.value), _get_process_basename(int(pid.value))

        def _ensure_not_occluded_by_self(self, x: int, y: int) -> None:
            """If our own Tkinter HUD window is covering target (x, y), push it behind ZZZ immediately!"""
            root_h, pid, _ = self._window_at_point(x, y)
            if root_h and pid == self._own_pid:
                # Drop our own HUD out of TOPMOST and to bottom of Z-order so click hits ZZZ cleanly!
                user32.SetWindowPos(wt.HWND(root_h), HWND_BOTTOM, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                time.sleep(0.05)

        def focus_window(self, hwnd: int) -> bool:
            """
            Bring target window to foreground ONLY if its PROCESS is not already foreground!
            CRITICAL for Chromium/WebView2/Cloud ZZZ:
              1. Cloud ZZZ can have multiple HWNDs under the same PID, so checking `fg == hwnd`
                 falsely triggers SetForegroundWindow even when Cloud ZZZ IS already active!
              2. Calling SetForegroundWindow/AttachThreadInput on Cloud ZZZ's outer HWND strips
                 pointer capture from its inner WebRTC <canvas>, causing the next click to be swallowed!
            """
            try:
                fg = user32.GetForegroundWindow()
                if fg and not user32.IsIconic(hwnd):
                    fg_pid = wt.DWORD()
                    tgt_pid = wt.DWORD()
                    user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(tgt_pid))
                    if fg == hwnd or (fg_pid.value and fg_pid.value == tgt_pid.value):
                        return True
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, 9)
                cur_tid = kernel32.GetCurrentThreadId()
                fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
                attached_fg = False
                attached_tgt = False
                if fg_tid and fg_tid != cur_tid:
                    attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
                    attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
                try:
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                finally:
                    if attached_tgt:
                        user32.AttachThreadInput(cur_tid, tgt_tid, False)
                    if attached_fg:
                        user32.AttachThreadInput(cur_tid, fg_tid, False)
                time.sleep(0.10 if self.cloud_mode else 0.06)
                return True
            except Exception:
                return False

        def ensure_target_exposed(self, win: WindowInfo, nx: float, ny: float) -> bool:
            """
            ONLY focus/raise `win` if minimized or occluded by another window at (nx, ny).
            When Cloud ZZZ is ALREADY directly exposed under (nx, ny), NEVER call SetForegroundWindow
            on the outer HWND — let the real SendInput click hit the inner WebRTC canvas directly!
            """
            px = int(win.left + nx * win.width)
            py = int(win.top + ny * win.height)
            if user32.IsIconic(win.hwnd):
                user32.ShowWindow(win.hwnd, 9)
                time.sleep(0.15)
            self._ensure_not_occluded_by_self(px, py)
            _, under_pid, _ = self._window_at_point(px, py)
            if under_pid == win.pid:
                return True
            return self.focus_window(win.hwnd)

        def get_cursor_pos(self) -> Tuple[int, int]:
            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            return pt.x, pt.y

        def _to_abs_coords(self, x: int, y: int) -> Tuple[int, int, int]:
            vx = user32.GetSystemMetrics(76)
            vy = user32.GetSystemMetrics(77)
            vw = max(1, user32.GetSystemMetrics(78))
            vh = max(1, user32.GetSystemMetrics(79))
            sw = max(1, user32.GetSystemMetrics(0))
            sh = max(1, user32.GetSystemMetrics(1))
            if vx == 0 and vy == 0 and vw == sw and vh == sh:
                ax = int(round(x * 65535.0 / max(1, sw - 1)))
                ay = int(round(y * 65535.0 / max(1, sh - 1)))
                return ax, ay, MOUSEEVENTF_ABSOLUTE
            ax = int(round((x - vx) * 65535.0 / max(1, vw - 1)))
            ay = int(round((y - vy) * 65535.0 / max(1, vh - 1)))
            return ax, ay, MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK

        def _send_mouse(self, flags: int, x: int = 0, y: int = 0) -> int:
            inp = INPUT(type=INPUT_MOUSE)
            if flags & MOUSEEVENTF_ABSOLUTE:
                ax, ay, abs_flag = self._to_abs_coords(x, y)
                inp.union.mi = MOUSEINPUT(dx=ax, dy=ay, mouseData=0, dwFlags=flags | abs_flag, time=0, dwExtraInfo=0)
            else:
                inp.union.mi = MOUSEINPUT(dx=x, dy=y, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
            return int(user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)))

        def move_smooth(self, x: int, y: int, duration: float = 0.10) -> Tuple[int, int]:
            """
            Cloud-gaming-safe pointer move:
            Avoids MOUSEEVENTF_ABSOLUTE|VIRTUALDESK (which mis-maps on mixed-DPI dual monitors!).
            Uses SetCursorPos to approach, then pure RELATIVE SendInput(MOUSEEVENTF_MOVE) micro-steps
            so WebRTC / RawInput / Unity hover states trigger identically to a physical USB mouse!
            """
            sx, sy = self.get_cursor_pos()
            tx = x + random.randint(-self.jitter_px, self.jitter_px)
            ty = y + random.randint(-self.jitter_px, self.jitter_px)
            steps = max(5, int(duration / 0.015))
            for i in range(1, steps + 1):
                t = i / steps
                u = 3 * t * t - 2 * t * t * t
                cx = int(sx + (tx - sx) * u)
                cy = int(sy + (ty - sy) * u)
                user32.SetCursorPos(cx, cy)
                time.sleep(duration / steps)
            # Land 6px off target then nudge onto exact target with PURE RELATIVE hardware mouse move!
            user32.SetCursorPos(tx - 6, ty - 4)
            time.sleep(0.025)
            self._send_mouse(MOUSEEVENTF_MOVE, 3, 2)
            time.sleep(0.020)
            self._send_mouse(MOUSEEVENTF_MOVE, 3, 2)
            time.sleep(0.020)
            user32.SetCursorPos(tx, ty)
            return tx, ty

        def click_screen(self, x: int, y: int, min_cooldown: float = 0.22, use_mouse_event: bool = False) -> Dict[str, object]:
            now = time.time()
            if now - self._last_click_time < min_cooldown:
                time.sleep(min_cooldown - (now - self._last_click_time))

            self._ensure_not_occluded_by_self(x, y)

            tx, ty = self.move_smooth(x, y, duration=0.10)
            if self.cloud_mode:
                time.sleep(0.085)

            cur_x, cur_y = self.get_cursor_pos()
            under_hwnd, under_pid, under_proc = self._window_at_point(cur_x, cur_y)

            hold = random.uniform(0.110, 0.160) if self.cloud_mode else random.uniform(0.055, 0.090)
            if use_mouse_event:
                user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                time.sleep(hold)
                user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                ret_down, ret_up = 2, 2
            else:
                # Pure LEFTDOWN / LEFTUP (NO ABSOLUTE / NO VIRTUALDESK / NO MOVE!)
                ret_down = self._send_mouse(MOUSEEVENTF_LEFTDOWN, 0, 0)
                time.sleep(hold)
                ret_up = self._send_mouse(MOUSEEVENTF_LEFTUP, 0, 0)

            if self.cloud_mode:
                time.sleep(max(0.08, self.cloud_latency_ms / 1000.0))
            self._last_click_time = time.time()

            fg_h = int(user32.GetForegroundWindow() or 0)
            fg_pid_dw = wt.DWORD()
            if fg_h:
                user32.GetWindowThreadProcessId(fg_h, ctypes.byref(fg_pid_dw))
            diag = {
                "target": [x, y],
                "cursor": [cur_x, cur_y],
                "sendinput_ret": [ret_down, ret_up],
                "under_proc": under_proc,
                "under_pid": under_pid,
                "fg_hwnd": fg_h,
                "fg_pid": int(fg_pid_dw.value),
                "is_admin": is_admin(),
                "method": "mouse_event" if use_mouse_event else "sendinput_pure",
            }
            self.last_click_diag = diag
            return diag

        def click_norm(self, win: WindowInfo, nx: float, ny: float, use_mouse_event: bool = False) -> Tuple[int, int]:
            px = int(win.left + nx * win.width)
            py = int(win.top + ny * win.height)
            self.click_screen(px, py, use_mouse_event=use_mouse_event)
            self.last_click_diag["win_hwnd"] = win.hwnd
            return px, py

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
            Bulletproof Cloud ZZZ (云·绝区零) button click!
            NEVER calls SetForegroundWindow when Cloud ZZZ is already visible at target (prevents
            stripping inner WebRTC canvas focus between clicks!).
              - idempotent=True (准备 / 购买 / 继续 / 最低出价 / 确认出价 / 下一步):
                  Click target -> gap_sec -> Click target (zero re-focus between clicks!).
              - idempotent=False (匹配 / 竞价 / +20k / +100k):
                  If wake_norm given, Click wake_norm -> gap_sec -> Click target ONCE (exact 2-click
                  cadence proven 100% on Lobby 大众场 -> 匹配!).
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

        def press_scancode_key(self, vk: int, hold: float = 0.08) -> None:
            """Send hardware scan-code keypress (DirectInput/Unity compatible)."""
            scan = int(user32.MapVirtualKeyW(vk, 0))
            inp_down = INPUT(type=INPUT_KEYBOARD)
            inp_down.union.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=KEYEVENTF_SCANCODE, time=0, dwExtraInfo=0)
            user32.SendInput(1, ctypes.byref(inp_down), ctypes.sizeof(INPUT))
            time.sleep(hold)
            inp_up = INPUT(type=INPUT_KEYBOARD)
            inp_up.union.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
            user32.SendInput(1, ctypes.byref(inp_up), ctypes.sizeof(INPUT))

        def _send_vk(self, vk: int, key_up: bool = False) -> None:
            inp = INPUT(type=INPUT_KEYBOARD)
            flags = KEYEVENTF_KEYUP if key_up else 0
            inp.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

        def type_number_and_enter(self, value: int, press_enter: bool = False) -> None:
            key_hold = 0.048 if self.cloud_mode else 0.030
            key_gap = 0.055 if self.cloud_mode else 0.025
            self._send_vk(VK_CONTROL, False)
            time.sleep(0.025)
            self._send_vk(VK_A, False)
            time.sleep(key_hold)
            self._send_vk(VK_A, True)
            self._send_vk(VK_CONTROL, True)
            time.sleep(key_gap)
            self._send_vk(VK_BACK, False)
            time.sleep(key_hold)
            self._send_vk(VK_BACK, True)
            time.sleep(key_gap)
            for ch in str(int(value)):
                vk = ord(ch)
                self._send_vk(vk, False)
                time.sleep(key_hold)
                self._send_vk(vk, True)
                time.sleep(key_gap)
            if press_enter:
                self._send_vk(VK_RETURN, False)
                time.sleep(key_hold)
                self._send_vk(VK_RETURN, True)

    def has_accessibility_permission() -> bool:
        return is_admin()

    def has_screen_capture_permission() -> bool:
        return True

    def request_accessibility_permission() -> bool:
        return is_admin()

    def request_screen_capture_permission() -> bool:
        return True

    def open_privacy_settings(pane: str = "accessibility") -> None:
        return None

    def get_permission_status() -> Dict[str, bool]:
        adm = is_admin()
        return {"accessibility": adm, "screen_capture": True, "ready": adm}
