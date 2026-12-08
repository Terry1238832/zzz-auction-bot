"""
PHAETHON // 绝区零 3.4「拍卖大亨」智能战术终端 v2.0
=====================================================
Modern ZZZ New Eridu dark-industrial tactical dashboard:
  - Native Windows 11 Dark Titlebar (DWM) + custom rounded Canvas cards & sliding toggles
  - Tab 1 (实时战况): 4 KPI stat cards, 7-stage Phase Stepper, Hero Decision Banner,
    Visual Bayesian Valuation Gauge (P10 / E[V] / P90 / B* / Current Bid), Live Clues,
    Live Mini P&L Equity Curve, and modern Control Deck
  - Tab 2 (战绩统计): Full Match History table (Win/Loss/Refund/Box Value/Spend/Net Profit/Error),
    Cumulative Equity Curve + Per-Match Profit Bar Chart, CSV export
  - Tab 3 (手动推演): Fast manual Bayesian calculator in matching dark card UI
  - Tab 4 (341全图鉴): Interactive 341-item catalog lookup & 4-player Monte Carlo backtester
"""
from __future__ import annotations

import base64
import csv
import ctypes
import datetime
import io
import json
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageTk

from .lan_monitor import LANMonitorServer, render_qr_pil

from ..automation import (
    AuctionBotController,
    BotConfig,
    BotSnapshot,
    CalibrationConfig,
    CalibrationWizard,
    GamePhase,
    ROOM_DEFAULT_BID_CAPS,
    enable_dpi_awareness,
    get_permission_status,
    is_admin,
    open_privacy_settings,
    request_accessibility_permission,
    request_screen_capture_permission,
)
from ..model import (
    AuctionContext,
    BIDDER_PROFILES,
    BiddingPolicyEngine,
    BoardItem,
    BoardState,
    CatalogDB,
    Clue,
    ROOM_PROFILES,
    ValuationEngine,
    parse_clue_text,
)
from ..model.catalog import CATEGORIES, RARITIES, VALID_SHAPES
from ..model.simulator import simulate_tournament


# -------------------- ZZZ NEW ERIDU OBSIDIAN PALETTE --------------------
PAL = {
    "bg": "#0B0E14",
    "surface": "#121722",
    "surface_alt": "#171E2E",
    "elevated": "#1E273B",
    "border": "#253047",
    "border_hi": "#344466",
    "lime": "#D4FF00",       # ZZZ signature acid lime
    "lime_dark": "#1D2408",
    "cyan": "#38BDF8",
    "cyan_bg": "#0E2433",
    "green": "#22C55E",
    "green_bg": "#0E291B",
    "red": "#F43F5E",
    "red_bg": "#2E121B",
    "amber": "#F59E0B",
    "amber_bg": "#2E210C",
    "purple": "#A78BFA",
    "fg": "#F1F5F9",
    "fg_sub": "#94A3B8",
    "fg_dim": "#64748B",
}

IS_MACOS = sys.platform == "darwin"
FONT_UI = "PingFang SC" if IS_MACOS else "Microsoft YaHei UI"
FONT_MONO = "Menlo" if IS_MACOS else "Consolas"

PHASE_LABELS = {
    GamePhase.UNKNOWN: "等待识别画面",
    GamePhase.LOBBY: "大厅待机",
    GamePhase.MATCH_CONFIRM: "匹配成功 · 准备",
    GamePhase.BIDDER_SELECT: "选择竞拍人",
    GamePhase.PERSONAL_CLUE: "线索购买",
    GamePhase.PUBLIC_CLUE: "公共线索",
    GamePhase.RARE_CLUE_AUCTION: "线索拍卖",
    GamePhase.BLITZ_WAIT: "抢拍等待",
    GamePhase.FINAL_AUCTION: "最终拍卖",
    GamePhase.BID_ALERT_MODAL: "出价过低弹窗",
    GamePhase.ITEM_DRAWER_MODAL: "藏品抽屉",
    GamePhase.REWARD_MODAL: "奖励弹窗",
    GamePhase.TASK_MODAL: "拍卖任务 · 每周奖励",
    GamePhase.SETTLEMENT: "本局结算",
    GamePhase.WAREHOUSE_MODAL: "仓库转化",
}

ACTION_LABELS = {
    "BID": ("推荐跟进出价", PAL["green"], PAL["green_bg"]),
    "BAIT": ("安全钓鱼试探", PAL["cyan"], PAL["cyan_bg"]),
    "HOLD": ("当前领先 · 静待成交", PAL["cyan"], PAL["cyan_bg"]),
    "FOLD": ("果断弃标 · 坐吃25%返还", PAL["red"], PAL["red_bg"]),
    "WAIT_SNIPE": ("保留弹药 · 蓄力末秒压哨", PAL["amber"], PAL["amber_bg"]),
    "TRIGGER_EARLY_AUCTION": ("★ 建议触发提前竞拍(爆灯)", PAL["lime"], PAL["lime_dark"]),
    "BUY": ("推荐购买高价值线索", PAL["green"], PAL["green_bg"]),
    "SKIP": ("性价比不足 · 跳过省钱", PAL["fg_sub"], PAL["surface_alt"]),
    "WAIT_BLITZ_3S": ("★ 3秒爆灯锁死抢神级线索", PAL["lime"], PAL["lime_dark"]),
}


def _apply_win11_dark_titlebar(win: tk.Misc) -> None:
    """Enable native dark titlebar on Windows 10/11 (DWM) and macOS (Dark Aqua)."""
    if IS_MACOS:
        try:
            from ..automation.mac_driver import apply_macos_dark_titlebar
            apply_macos_dark_titlebar(win)
        except Exception:
            pass
        return
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def _round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float = 10, **kw) -> int:
    r = min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0)
    pts = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kw)


def _fmt_signed(v: Optional[int]) -> str:
    if v is None:
        return "--"
    if v > 0:
        return f"+{v:,}"
    return f"{v:,}"


def _fmt_compact(v: float) -> str:
    av = abs(v)
    sign = "-" if v < 0 else ""
    if av >= 1_000_000:
        return f"{sign}{av/1_000_000:.2f}M"
    if av >= 10_000:
        return f"{sign}{av/10_000:.1f}w"
    return f"{sign}{av:,.0f}"


# -------------------- CUSTOM MODERN VECTOR WIDGETS --------------------
class PillButton(tk.Canvas):
    """Sleek rounded pill button with hover state and zero native Tk borders."""

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        bg: str = PAL["elevated"],
        hover_bg: str = "#2A3650",
        fg: str = PAL["fg"],
        border: str = PAL["border_hi"],
        width: int = 120,
        height: int = 36,
        radius: int = 10,
        font: Tuple = (FONT_UI, 9, "bold"),
        canvas_bg: str = PAL["surface"],
    ):
        super().__init__(parent, width=width, height=height, bg=canvas_bg, highlightthickness=0, cursor="hand2")
        self._text = text
        self._cmd = command
        self._bg = bg
        self._hover_bg = hover_bg
        self._fg = fg
        self._border = border
        self._r = radius
        self._font = font
        self._hovered = False
        self._draw()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)
        self.bind("<Configure>", lambda _e: self._draw())

    def set_style(self, text: Optional[str] = None, bg: Optional[str] = None, hover_bg: Optional[str] = None, fg: Optional[str] = None, border: Optional[str] = None) -> None:
        if text is not None:
            self._text = text
        if bg is not None:
            self._bg = bg
        if hover_bg is not None:
            self._hover_bg = hover_bg
        if fg is not None:
            self._fg = fg
        if border is not None:
            self._border = border
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w = max(self.winfo_width(), int(self["width"]))
        h = max(self.winfo_height(), int(self["height"]))
        fill = self._hover_bg if self._hovered else self._bg
        _round_rect(self, 1, 1, w - 1, h - 1, r=self._r, fill=fill, outline=self._border, width=1)
        self.create_text(w / 2, h / 2, text=self._text, fill=self._fg, font=self._font)

    def _on_enter(self, _e) -> None:
        self._hovered = True
        self._draw()

    def _on_leave(self, _e) -> None:
        self._hovered = False
        self._draw()

    def _on_click(self, _e) -> None:
        if self._cmd:
            self._cmd()


class ToggleRow(tk.Frame):
    """Modern sliding pill toggle switch with crisp Chinese label."""

    def __init__(
        self,
        parent: tk.Misc,
        label: str,
        variable: tk.BooleanVar,
        on_color: str = PAL["green"],
        command: Optional[Callable[[], None]] = None,
        bg: str = PAL["surface"],
    ):
        super().__init__(parent, bg=bg)
        self._var = variable
        self._on_color = on_color
        self._cmd = command

        lbl = tk.Label(self, text=label, bg=bg, fg=PAL["fg"], font=(FONT_UI, 9), cursor="hand2")
        lbl.pack(side="left", pady=1)
        lbl.bind("<ButtonRelease-1>", lambda _e: self._toggle())

        self._cv = tk.Canvas(self, width=42, height=20, bg=bg, highlightthickness=0, cursor="hand2")
        self._cv.pack(side="right", pady=1)
        self._cv.bind("<ButtonRelease-1>", lambda _e: self._toggle())
        self._var.trace_add("write", lambda *_a: self._draw())
        self._draw()

    def _toggle(self) -> None:
        self._var.set(not self._var.get())
        if self._cmd:
            self._cmd()

    def _draw(self) -> None:
        self._cv.delete("all")
        on = bool(self._var.get())
        track = self._on_color if on else "#2A3448"
        _round_rect(self._cv, 1, 2, 41, 20, r=9, fill=track, outline="")
        kx = 31 if on else 11
        self._cv.create_oval(kx - 7, 4, kx + 7, 18, fill="#FFFFFF", outline="")


class PhaseStepperCanvas(tk.Canvas):
    """7-stage horizontal ZZZ round pipeline indicator."""

    STAGES = [
        (GamePhase.LOBBY, "大厅"),
        (GamePhase.MATCH_CONFIRM, "准备"),
        (GamePhase.PERSONAL_CLUE, "购线索"),
        (GamePhase.PUBLIC_CLUE, "公线索"),
        (GamePhase.RARE_CLUE_AUCTION, "线索拍"),
        (GamePhase.FINAL_AUCTION, "最终拍"),
        (GamePhase.SETTLEMENT, "结算"),
    ]

    def __init__(self, parent: tk.Misc, bg: str = PAL["surface"]):
        super().__init__(parent, height=44, bg=bg, highlightthickness=0)
        self._phase = GamePhase.UNKNOWN
        self._round = 1
        self._secs = 0.0
        self.bind("<Configure>", lambda _e: self._draw())

    def set_state(self, phase: GamePhase, round_num: int, secs: float) -> None:
        if phase == GamePhase.WAREHOUSE_MODAL:
            self._phase = GamePhase.SETTLEMENT
        elif phase in (GamePhase.BID_ALERT_MODAL, GamePhase.ITEM_DRAWER_MODAL, GamePhase.BLITZ_WAIT):
            self._phase = GamePhase.FINAL_AUCTION
        elif phase in (GamePhase.REWARD_MODAL, GamePhase.TASK_MODAL):
            self._phase = GamePhase.LOBBY
        else:
            self._phase = phase
        self._round = round_num
        self._secs = secs
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w = max(self.winfo_width(), 520)
        h = 44
        n = len(self.STAGES)
        pad_x = 12
        gap = 6
        pill_w = (w - 2 * pad_x - (n - 1) * gap) / n
        for idx, (ph, label) in enumerate(self.STAGES):
            x1 = pad_x + idx * (pill_w + gap)
            x2 = x1 + pill_w
            active = (ph == self._phase)
            fill = PAL["lime"] if active else PAL["surface_alt"]
            fg = "#0B0E14" if active else PAL["fg_dim"]
            outline = PAL["lime"] if active else PAL["border"]
            _round_rect(self, x1, 7, x2, h - 7, r=8, fill=fill, outline=outline, width=1)
            txt = f"{label}"
            if active and ph in (GamePhase.PERSONAL_CLUE, GamePhase.PUBLIC_CLUE, GamePhase.RARE_CLUE_AUCTION):
                txt = f"{label} R{self._round}"
            elif active and ph == GamePhase.FINAL_AUCTION:
                txt = f"{label} {self._secs:.0f}s"
            self.create_text((x1 + x2) / 2, h / 2, text=txt, fill=fg, font=(FONT_UI, 8, "bold" if active else "normal"))


class ValuationGaugeCanvas(tk.Canvas):
    """Visual horizontal Bayesian value distribution bar: P10 -- E[V] -- P90, B* ceiling, Current Bid."""

    def __init__(self, parent: tk.Misc, bg: str = PAL["surface"]):
        super().__init__(parent, height=92, bg=bg, highlightthickness=0)
        self._data: Optional[dict] = None
        self.bind("<Configure>", lambda _e: self._draw())

    def set_data(self, p10: float, v_mean: float, p90: float, b_star: float, curr_bid: float, god_clue: bool = False) -> None:
        self._data = {"p10": p10, "mean": v_mean, "p90": p90, "b_star": b_star, "curr": curr_bid, "god": god_clue}
        self._draw()

    def clear_data(self) -> None:
        self._data = None
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w = max(self.winfo_width(), 480)
        h = 92
        pad_l, pad_r = 22, 22
        bar_y1, bar_y2 = 38, 56
        track_w = max(80, w - pad_l - pad_r)

        if not self._data:
            _round_rect(self, pad_l, bar_y1, w - pad_r, bar_y2, r=8, fill=PAL["surface_alt"], outline=PAL["border"])
            self.create_text(w / 2, (bar_y1 + bar_y2) / 2, text="进入对局后将实时绘制贝叶斯估值分布区间与最优止损线 B*", fill=PAL["fg_dim"], font=(FONT_UI, 9))
            return

        d = self._data
        lo = max(0.0, min(d["p10"] * 0.72, d["curr"] * 0.85 if d["curr"] > 0 else d["p10"] * 0.72))
        hi = max(d["p90"] * 1.15, d["b_star"] * 1.15, d["curr"] * 1.12, lo + 10_000.0)

        def to_x(val: float) -> float:
            frac = max(0.0, min(1.0, (val - lo) / max(1.0, hi - lo)))
            return pad_l + frac * track_w

        # Base dark track
        bar_y1, bar_y2 = 34, 54
        _round_rect(self, pad_l, bar_y1, w - pad_r, bar_y2, r=8, fill="#0D121C", outline=PAL["border"])

        # P10..P90 confidence band
        x_p10, x_p90 = to_x(d["p10"]), to_x(d["p90"])
        if x_p90 - x_p10 >= 6:
            _round_rect(self, x_p10, bar_y1 + 2, x_p90, bar_y2 - 2, r=6, fill="#1E3A5F", outline=PAL["cyan"], width=1)

        # Safe profit fill up to B*
        x_bs = to_x(d["b_star"])
        if x_bs > pad_l + 6:
            _round_rect(self, pad_l + 2, bar_y1 + 5, min(x_bs, w - pad_r - 2), bar_y2 - 5, r=4, fill="#14532D", outline="")

        # E[V] vertical lime tick + B* red tick
        x_m = to_x(d["mean"])
        self.create_line(x_m, bar_y1 - 4, x_m, bar_y2 + 4, fill=PAL["lime"], width=2)
        self.create_line(x_bs, bar_y1 - 5, x_bs, bar_y2 + 5, fill=PAL["red"], width=2)

        # Top legend row (fixed left / right anchors -> zero overlap ever!)
        tag_god = " ★神级锁定" if d["god"] else ""
        self.create_text(
            w - pad_r, 14, anchor="e",
            text=f"期望估值 E[V]: {_fmt_compact(d['mean'])}{tag_god}",
            fill=PAL["lime"], font=(FONT_UI, 9, "bold"),
        )
        if d["curr"] > 0:
            xc = to_x(d["curr"])
            cy = (bar_y1 + bar_y2) / 2
            col = PAL["red"] if d["curr"] > d["b_star"] else PAL["cyan"]
            self.create_polygon(xc, cy - 8, xc + 7, cy, xc, cy + 8, xc - 7, cy, fill=col, outline="#FFFFFF", width=1)
            status = "溢价危险!" if d["curr"] > d["b_star"] else "安全区间"
            self.create_text(
                pad_l, 14, anchor="w",
                text=f"◆ 当前最高价: {d['curr']:,} ({status})",
                fill=col, font=(FONT_UI, 9, "bold"),
            )
        else:
            self.create_text(pad_l, 14, anchor="w", text="◆ 当前无人出价", fill=PAL["fg_dim"], font=(FONT_UI, 8))

        # Bottom legend row (fixed left / center / right anchors -> zero overlap ever!)
        self.create_text(pad_l, bar_y2 + 19, anchor="w", text=f"保底 P10: {_fmt_compact(d['p10'])}", fill=PAL["fg_dim"], font=(FONT_MONO, 8))
        self.create_text(w / 2, bar_y2 + 19, anchor="center", text=f"▎ 止损上限 B*: {_fmt_compact(d['b_star'])}", fill=PAL["red"], font=(FONT_UI, 8, "bold"))
        self.create_text(w - pad_r, bar_y2 + 19, anchor="e", text=f"上沿 P90: {_fmt_compact(d['p90'])}", fill=PAL["fg_dim"], font=(FONT_MONO, 8))


class EquityCurveCanvas(tk.Canvas):
    """Crisp cumulative net profit line + optional per-match profit bars."""

    def __init__(self, parent: tk.Misc, height: int = 135, show_bars: bool = False, bg: str = PAL["surface"]):
        super().__init__(parent, height=height, bg=bg, highlightthickness=0)
        self._profits: List[int] = []
        self._show_bars = show_bars
        self._h_fixed = height
        self.bind("<Configure>", lambda _e: self._draw())

    def set_profits(self, profits: List[int]) -> None:
        self._profits = list(profits)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w = max(self.winfo_width(), 280)
        h = max(self.winfo_height(), self._h_fixed)
        pad_l, pad_r, pad_t, pad_b = 54, 16, 18, 22

        if not self._profits:
            self.create_text(w / 2, h / 2, text="暂无对局收益记录 — 跑完一局后自动绘制收益曲线", fill=PAL["fg_dim"], font=(FONT_UI, 9))
            return

        cum = [0]
        for p in self._profits:
            cum.append(cum[-1] + p)

        vals_all = list(cum) + (list(self._profits) if self._show_bars else [])
        vmin = min(0, min(vals_all))
        vmax = max(10_000, max(vals_all))
        span = max(1.0, vmax - vmin)
        vmin -= span * 0.10
        vmax += span * 0.12

        def x_at(i: int, n_pts: int) -> float:
            if n_pts <= 1:
                return pad_l
            return pad_l + (w - pad_l - pad_r) * (i / (n_pts - 1))

        def y_at(v: float) -> float:
            return pad_t + (h - pad_t - pad_b) * (1.0 - (v - vmin) / max(1.0, vmax - vmin))

        # Horizontal grid & zero line
        y0 = y_at(0.0)
        for frac in (0.0, 0.5, 1.0):
            gv = vmin + frac * (vmax - vmin)
            gy = y_at(gv)
            self.create_line(pad_l, gy, w - pad_r, gy, fill="#1E293B", dash=(2, 3))
            self.create_text(pad_l - 6, gy, anchor="e", text=_fmt_compact(gv), fill=PAL["fg_dim"], font=(FONT_MONO, 8))
        self.create_line(pad_l, y0, w - pad_r, y0, fill="#334155", width=1)

        # Optional per-match P&L bars
        n_pts = len(cum)
        if self._show_bars and self._profits:
            bw = max(4, min(22, (w - pad_l - pad_r) / max(3, len(self._profits)) * 0.35))
            for idx, p in enumerate(self._profits, start=1):
                bx = x_at(idx, n_pts)
                by = y_at(p)
                bcol = "#166534" if p >= 0 else "#7F1D1D"
                self.create_rectangle(bx - bw / 2, min(y0, by), bx + bw / 2, max(y0, by), fill=bcol, outline="")

        # Area fill + glowing cumulative equity curve
        line_col = PAL["green"] if cum[-1] >= 0 else PAL["red"]
        fill_col = "#0F2F21" if cum[-1] >= 0 else "#2E131D"
        coords = [(x_at(i, n_pts), y_at(v)) for i, v in enumerate(cum)]
        if len(coords) >= 2:
            poly = [coords[0][0], y0]
            for px, py in coords:
                poly.extend([px, py])
            poly.extend([coords[-1][0], y0])
            self.create_polygon(poly, fill=fill_col, outline="", stipple="gray50")
            flat = [c for pt in coords for c in pt]
            self.create_line(flat, fill=line_col, width=2.5, smooth=False)

        for i, (px, py) in enumerate(coords):
            if i == 0:
                continue
            is_last = (i == len(coords) - 1)
            if (not is_last) and len(coords) > 45:
                continue
            p = self._profits[i - 1]
            dcol = PAL["lime"] if is_last else (PAL["green"] if p >= 0 else PAL["red"])
            r = 4 if is_last else 3
            self.create_oval(px - r, py - r, px + r, py + r, fill=dcol, outline=PAL["bg"], width=1)

        # Latest cumulative tag
        lx, ly = coords[-1]
        self.create_text(
            min(w - pad_r - 4, lx), max(10, ly - 10),
            anchor="e", text=f"累计 {_fmt_signed(cum[-1])}",
            fill=line_col, font=(FONT_MONO, 8, "bold"),
        )


# -------------------- MAIN APPLICATION --------------------
class AuctionHUDApp:
    def __init__(self, auto_start: bool = False):
        enable_dpi_awareness()
        self.catalog = CatalogDB()
        self.calibration = CalibrationConfig.load()
        self.bot_cfg = BotConfig.load_user_config()
        if auto_start:
            self.bot_cfg.auto_click_enabled = True
            self.bot_cfg.auto_requeue = True
        self.controller = AuctionBotController(
            self.catalog, self.calibration, self.bot_cfg, on_update=self._on_bot_snapshot
        )
        self.manual_val_engine = ValuationEngine(self.catalog, n_particles=3500)
        self.manual_bid_engine = BiddingPolicyEngine(target_roi_margin=0.06)

        self.root = tk.Tk()
        self.root.title("PHAETHON // 绝区零 3.4 拍卖大亨智能终端 v2.0")
        if IS_MACOS:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            win_w = min(1260, max(1060, sw - 48))
            win_h = min(840, max(720, sh - 96))
            pos_x = max(12, (sw - win_w) // 2)
            pos_y = max(36, (sh - win_h) // 2 - 12)
            self.root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
            self.root.minsize(min(1040, win_w), min(680, win_h))
        else:
            self.root.geometry("1260x900+20+12")
            self.root.minsize(1080, 780)
        self.root.configure(bg=PAL["bg"])
        self.root.attributes("-topmost", False)
        _apply_win11_dark_titlebar(self.root)
        if IS_MACOS and hasattr(self.controller.driver, "set_lower_self_callback"):
            self.controller.driver.set_lower_self_callback(lambda: self.root.after(0, self.root.lower))
        self._lbl_ax_perm: Optional[tk.Label] = None
        self._lbl_sc_perm: Optional[tk.Label] = None
        self._warned_ratio_key: Optional[Tuple[int, int]] = None

        self._auto_start = auto_start
        self._exit_code = 0
        self._restart_flag_path = os.path.join(os.path.dirname(self.controller.log_path), "restart.flag")
        self._latest_snap: Optional[BotSnapshot] = None
        self._recent_events: List[Dict[str, Any]] = []
        self._lan_lock = threading.Lock()
        self._lan_click_lock = threading.Lock()
        self._lan_windows_cache: Tuple[float, List[Dict[str, Any]]] = (0.0, [])
        self._results_cache: Tuple[float, int, Dict[str, Any]] = (0.0, -1, {})
        self._item_by_id = {it.id: it for it in self.catalog.items}
        self._qr_mini_photo: Optional[ImageTk.PhotoImage] = None
        self._qr_modal_photo: Optional[ImageTk.PhotoImage] = None

        frame_path = os.path.join(os.path.dirname(self.controller.log_path), "live_debug", "latest_frame.png")
        self.lan_monitor = LANMonitorServer(
            status_provider=self._build_lan_status,
            summary_provider=self._build_lan_summary,
            live_detail_provider=self._build_lan_live_detail,
            history_provider=self._build_lan_history,
            control_state_provider=self._build_lan_control_state,
            ui_events_provider=self._get_lan_ui_events,
            frame_path=frame_path,
            preferred_port=8765,
            control_handler=self._handle_lan_control,
            catalog_provider=self._build_lan_catalog,
            red_collection_provider=self._build_lan_red_collection,
            calc_handler=self._handle_lan_calc,
            history_log_path=self.controller.log_path,
            results_provider=self.controller.load_match_results,
            live_frame_provider=self._capture_live_frame_for_lan,
            cached_frame_provider=self.controller.get_latest_frame,
        )
        self._lan_ok = self.lan_monitor.start()

        self._last_results_ver = -1
        self._last_logged_action = ""
        self._active_tab = "live"
        self._tab_buttons: dict[str, PillButton] = {}
        self._pages: dict[str, tk.Frame] = {}

        self._setup_styles()
        self._build_shell()
        self._refresh_match_history_views()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        if IS_MACOS:
            try:
                self.root.createcommand("::tk::mac::Quit", self._on_close)
            except Exception:
                pass
            self.root.after(150, lambda: _apply_win11_dark_titlebar(self.root))
            self.root.after(3000, self._poll_macos_permissions)
        self.root.bind("<F8>", lambda _e: self._toggle_auto_click_hotkey())
        self.root.bind("<F9>", lambda _e: self._toggle_auto_click_hotkey())
        self.root.bind("<F10>", lambda _e: self._emergency_stop_hotkey())
        self.root.after(2000, self._poll_hot_reload)
        if self._auto_start:
            self.root.after(1200, self._auto_start_if_idle)

    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        if IS_MACOS:
            self.root.option_add("*TCombobox*Listbox.background", PAL["surface"])
            self.root.option_add("*TCombobox*Listbox.foreground", PAL["fg"])
            self.root.option_add("*TCombobox*Listbox.selectBackground", PAL["elevated"])
            self.root.option_add("*TCombobox*Listbox.selectForeground", PAL["lime"])
            self.root.option_add("*TCombobox*Listbox.font", (FONT_UI, 10))
            self.root.option_add("*TCombobox*font", (FONT_UI, 10))
        style.configure(
            "Dark.TCombobox",
            fieldbackground=PAL["bg"],
            background=PAL["elevated"],
            foreground=PAL["fg"],
            arrowcolor=PAL["lime"],
            bordercolor=PAL["border"],
            lightcolor=PAL["border"],
            darkcolor=PAL["border"],
            padding=4,
            font=(FONT_UI, 10 if IS_MACOS else 9),
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", PAL["bg"])],
            foreground=[("readonly", PAL["fg"])],
            selectbackground=[("readonly", PAL["elevated"])],
            selectforeground=[("readonly", PAL["lime"])],
        )
        style.configure(
            "Dark.Treeview",
            background=PAL["surface"],
            fieldbackground=PAL["surface"],
            foreground=PAL["fg"],
            bordercolor=PAL["border"],
            rowheight=30,
            font=(FONT_UI, 9),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=PAL["elevated"],
            foreground=PAL["fg_sub"],
            bordercolor=PAL["border"],
            relief="flat",
            padding=(6, 6),
            font=(FONT_UI, 9, "bold"),
        )
        style.map("Dark.Treeview", background=[("selected", "#1E3A5F")], foreground=[("selected", "#FFFFFF")])
        style.configure(
            "Dark.Vertical.TScrollbar",
            background=PAL["elevated"],
            troughcolor=PAL["surface"],
            bordercolor=PAL["surface"],
            arrowcolor=PAL["fg_dim"],
        )

    def _card(self, parent: tk.Misc, title: Optional[str] = None, subtitle: Optional[str] = None, pad: int = 12) -> tk.Frame:
        outer = tk.Frame(parent, bg=PAL["border"], padx=1, pady=1)
        inner = tk.Frame(outer, bg=PAL["surface"], padx=pad, pady=pad)
        inner.pack(fill="both", expand=True)
        if title:
            hdr = tk.Frame(inner, bg=PAL["surface"])
            hdr.pack(fill="x", pady=(0, 8))
            tk.Frame(hdr, bg=PAL["lime"], width=3, height=14).pack(side="left", padx=(0, 7))
            tk.Label(hdr, text=title, bg=PAL["surface"], fg=PAL["fg"], font=(FONT_UI, 10, "bold")).pack(side="left")
            if subtitle:
                tk.Label(hdr, text=subtitle, bg=PAL["surface"], fg=PAL["fg_dim"], font=(FONT_UI, 8)).pack(side="right")
        outer.body = inner  # type: ignore[attr-defined]
        return outer

    # -------------------- TOP SHELL & NAVIGATION --------------------
    def _build_shell(self) -> None:
        # Top Brand & Navigation Header (auto-height so 150%/200% DPI never clips subtitle!)
        hdr = tk.Frame(self.root, bg="#07090D", padx=16, pady=10)
        hdr.pack(fill="x")

        # Left Brand Identity
        brand = tk.Frame(hdr, bg="#07090D")
        brand.pack(side="left")
        tk.Frame(brand, bg=PAL["lime"], width=4, height=38).pack(side="left", padx=(0, 10))
        title_box = tk.Frame(brand, bg="#07090D")
        title_box.pack(side="left")
        top_t = tk.Frame(title_box, bg="#07090D")
        top_t.pack(anchor="w")
        tk.Label(top_t, text="PHAETHON", bg=PAL["lime"], fg="#0B0E14", font=(FONT_MONO, 8, "bold"), padx=6, pady=1).pack(side="left", padx=(0, 8))
        tk.Label(top_t, text="拍卖大亨 · 智能托管终端", bg="#07090D", fg=PAL["fg"], font=(FONT_UI, 12, "bold")).pack(side="left")
        self.var_conn_pill = tk.StringVar(value="● 等待连接 云·绝区零 窗口")
        self.lbl_conn = tk.Label(title_box, textvariable=self.var_conn_pill, bg="#07090D", fg=PAL["fg_dim"], font=(FONT_UI, 8))
        self.lbl_conn.pack(anchor="w", pady=(2, 0))

        # Center Segmented Nav Pills
        nav = tk.Frame(hdr, bg="#07090D")
        nav.pack(side="left", padx=(24, 0))
        for key, label in [
            ("live", "实时战况"),
            ("history", "战绩统计"),
            ("calc", "手动推演"),
            ("catalog", "341图鉴"),
        ]:
            btn = PillButton(
                nav, label, command=lambda k=key: self._switch_tab(k),
                width=98, height=34, radius=9, canvas_bg="#07090D",
                font=(FONT_UI, 9, "bold"),
            )
            btn.pack(side="left", padx=4, pady=4)
            self._tab_buttons[key] = btn

        # Right Status Badges (Balance + Admin)
        right = tk.Frame(hdr, bg="#07090D")
        right.pack(side="right")
        self.var_wallet = tk.StringVar(value="硬币 --")
        tk.Label(
            right, textvariable=self.var_wallet,
            bg=PAL["surface_alt"], fg=PAL["lime"], font=(FONT_MONO, 10, "bold"),
            padx=12, pady=5,
        ).pack(side="right", pady=4, padx=(8, 0))

        if IS_MACOS:
            perms = get_permission_status()
            ax_ok = perms["accessibility"]
            sc_ok = perms["screen_capture"]
            self._lbl_ax_perm = tk.Label(
                right,
                text="✓ 辅助功能" if ax_ok else "⚠ 辅助功能",
                bg=PAL["green_bg"] if ax_ok else PAL["amber_bg"],
                fg=PAL["green"] if ax_ok else PAL["amber"],
                font=(FONT_UI, 9, "bold"),
                padx=9, pady=5, cursor="hand2",
            )
            self._lbl_ax_perm.pack(side="right", pady=4, padx=(6, 0))
            self._lbl_ax_perm.bind("<Button-1>", lambda _e: self._prompt_macos_perm("accessibility"))

            self._lbl_sc_perm = tk.Label(
                right,
                text="✓ 屏幕录制" if sc_ok else "⚠ 屏幕录制",
                bg=PAL["green_bg"] if sc_ok else PAL["amber_bg"],
                fg=PAL["green"] if sc_ok else PAL["amber"],
                font=(FONT_UI, 9, "bold"),
                padx=9, pady=5, cursor="hand2",
            )
            self._lbl_sc_perm.pack(side="right", pady=4)
            self._lbl_sc_perm.bind("<Button-1>", lambda _e: self._prompt_macos_perm("screen_capture"))
        else:
            adm_ok = is_admin()
            tk.Label(
                right,
                text="✓ 管理员" if adm_ok else "⚠ 非管理员",
                bg=PAL["green_bg"] if adm_ok else PAL["amber_bg"],
                fg=PAL["green"] if adm_ok else PAL["amber"],
                font=(FONT_UI, 8, "bold"),
                padx=10, pady=5,
            ).pack(side="right", pady=4)

        PillButton(
            right, "📱 手机扫码", command=self._open_qr_modal,
            bg=PAL["cyan_bg"], hover_bg="#163850", fg=PAL["cyan"], border=PAL["cyan"],
            width=96, height=30, radius=8, canvas_bg="#07090D", font=(FONT_UI, 8, "bold"),
        ).pack(side="right", padx=(0, 8), pady=4)

        # Hairline Accent Divider
        tk.Frame(self.root, bg=PAL["border"], height=1).pack(fill="x")

        # Main Page Container
        self.page_host = tk.Frame(self.root, bg=PAL["bg"])
        self.page_host.pack(fill="both", expand=True, padx=14, pady=12)

        self._pages["live"] = tk.Frame(self.page_host, bg=PAL["bg"])
        self._pages["history"] = tk.Frame(self.page_host, bg=PAL["bg"])
        self._pages["calc"] = tk.Frame(self.page_host, bg=PAL["bg"])
        self._pages["catalog"] = tk.Frame(self.page_host, bg=PAL["bg"])

        self._build_live_page(self._pages["live"])
        self._build_history_page(self._pages["history"])
        self._build_calc_page(self._pages["calc"])
        self._build_catalog_page(self._pages["catalog"])

        self._switch_tab("live")

    def _switch_tab(self, key: str) -> None:
        self._active_tab = key
        for k, frame in self._pages.items():
            if k == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for k, btn in self._tab_buttons.items():
            if k == key:
                btn.set_style(bg=PAL["lime"], hover_bg="#E2FF4D", fg="#0B0E14", border=PAL["lime"])
            else:
                btn.set_style(bg=PAL["surface"], hover_bg=PAL["elevated"], fg=PAL["fg_sub"], border=PAL["border"])
        if key == "history":
            self._refresh_match_history_views()

    # -------------------- PAGE 1: LIVE TACTICAL COCKPIT --------------------
    def _build_live_page(self, root: tk.Frame) -> None:
        # Row 1: 4 Live KPI Cards
        kpi_row = tk.Frame(root, bg=PAL["bg"])
        kpi_row.pack(fill="x", pady=(0, 10))
        for i in range(4):
            kpi_row.columnconfigure(i, weight=1, uniform="kpi")

        self.kpi_profit_val, self.kpi_profit_sub = self._make_kpi_card(kpi_row, 0, "累计净收益", "+0", "盈利局 -- | 亏损局 --", PAL["green"])
        self.kpi_wl_val, self.kpi_wl_sub = self._make_kpi_card(kpi_row, 1, "历史战绩 (赢 / 输)", "0 胜 / 0 负", "获拍 -- 局 | 盈利率 --", PAL["lime"])
        self.kpi_avg_val, self.kpi_avg_sub = self._make_kpi_card(kpi_row, 2, "场均净利 / 单局最佳", "+0 / 局", "最佳单局 --", PAL["cyan"])
        self.kpi_stage_val, self.kpi_stage_sub = self._make_kpi_card(kpi_row, 3, "当前对局状态", "待机中", "出价次数 5/5 | 投入 0", PAL["amber"])

        # Row 2: Main 2-Column Cockpit (Left 63% Live View | Right 37% Control Deck)
        body = tk.Frame(root, bg=PAL["bg"])
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=63)
        body.columnconfigure(1, weight=37)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg=PAL["bg"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        right = tk.Frame(body, bg=PAL["bg"])
        right.grid(row=0, column=1, sticky="nsew")

        # --- LEFT 1: 7-Stage Phase Stepper ---
        step_card = self._card(left, pad=6)
        step_card.pack(fill="x", pady=(0, 10))
        self.phase_stepper = PhaseStepperCanvas(step_card.body, bg=PAL["surface"])
        self.phase_stepper.pack(fill="x")

        # --- LEFT 2: Hero Decision Card ---
        hero_outer = tk.Frame(left, bg=PAL["border"], padx=1, pady=1)
        hero_outer.pack(fill="x", pady=(0, 10))
        self.hero_box = tk.Frame(hero_outer, bg=PAL["surface_alt"])
        self.hero_box.pack(fill="both", expand=True)
        self.hero_stripe = tk.Frame(self.hero_box, bg=PAL["cyan"], width=5)
        self.hero_stripe.pack(side="left", fill="y")

        hero_in = tk.Frame(self.hero_box, bg=PAL["surface_alt"], padx=14, pady=12)
        hero_in.pack(side="left", fill="both", expand=True)
        top_h = tk.Frame(hero_in, bg=PAL["surface_alt"])
        top_h.pack(fill="x")
        self.var_hero_badge = tk.StringVar(value="智能待机")
        self.lbl_hero_badge = tk.Label(
            top_h, textvariable=self.var_hero_badge,
            bg=PAL["cyan_bg"], fg=PAL["cyan"], font=(FONT_UI, 9, "bold"), padx=8, pady=2,
        )
        self.lbl_hero_badge.pack(side="left")
        hotkey_hint = "Fn+F8/F9 暂停托管 · Fn+F10 急停" if IS_MACOS else "F8/F9 暂停托管 · F10 急停"
        self.var_hero_right = tk.StringVar(value=hotkey_hint)
        tk.Label(top_h, textvariable=self.var_hero_right, bg=PAL["surface_alt"], fg=PAL["fg_dim"], font=(FONT_UI, 8)).pack(side="right")

        self.var_action_title = tk.StringVar(value="点击右侧「启动全自动托管」即可开始")
        tk.Label(
            hero_in, textvariable=self.var_action_title,
            bg=PAL["surface_alt"], fg=PAL["fg"], font=(FONT_UI, 14, "bold"), anchor="w", justify="left",
        ).pack(fill="x", pady=(6, 3))

        self.var_action_detail = tk.StringVar(value="支持大厅自动切场、自动准备、线索购买/拍卖、精准1次出价与获拍仓库转化全自动闭环。")
        tk.Label(
            hero_in, textvariable=self.var_action_detail,
            bg=PAL["surface_alt"], fg=PAL["fg_sub"], font=(FONT_UI, 9), anchor="w", justify="left", wraplength=590,
        ).pack(fill="x")

        # --- LEFT 3: Visual Valuation Gauge & Board Telemetry ---
        val_card = self._card(left, title="贝叶斯实时估值分布 & 风险雷达", subtitle="1.25× 超价返还最优模型")
        val_card.pack(fill="x", pady=(0, 10))
        self.val_gauge = ValuationGaugeCanvas(val_card.body, bg=PAL["surface"])
        self.val_gauge.pack(fill="x")

        mini_row = tk.Frame(val_card.body, bg=PAL["surface"])
        mini_row.pack(fill="x", pady=(6, 0))
        self.var_m_tiles = tk.StringVar(value="盘面格数: --")
        self.var_m_4m = tk.StringVar(value="400w头奖: --")
        self.var_m_za = tk.StringVar(value="Z级刺客: --")
        self.var_m_clues = tk.StringVar(value="已获线索: 0 条")
        for var, fg in [
            (self.var_m_tiles, PAL["fg_sub"]),
            (self.var_m_4m, PAL["amber"]),
            (self.var_m_za, PAL["red"]),
            (self.var_m_clues, PAL["cyan"]),
        ]:
            tk.Label(mini_row, textvariable=var, bg=PAL["surface_alt"], fg=fg, font=(FONT_UI, 8, "bold"), padx=8, pady=4).pack(side="left", padx=(0, 6))

        self.var_clue_strip = tk.StringVar(value="本局已解析线索：等待获取...")
        tk.Label(
            val_card.body, textvariable=self.var_clue_strip,
            bg=PAL["surface"], fg=PAL["fg_dim"], font=(FONT_UI, 8), anchor="w", justify="left", wraplength=600,
        ).pack(fill="x", pady=(6, 0))

        # --- LEFT 4: Live Action Feed ---
        log_card = self._card(left, title="实时动作与决策记录", subtitle="按时间倒序自动滚动")
        log_card.pack(fill="both", expand=True)
        log_wrap = tk.Frame(log_card.body, bg="#080B10")
        log_wrap.pack(fill="both", expand=True)
        self.txt_live_log = tk.Text(
            log_wrap, bg="#080B10", fg="#CBD5E1", font=(FONT_MONO, 9),
            relief="flat", highlightthickness=0, padx=8, pady=6, height=7,
        )
        sb_log = ttk.Scrollbar(log_wrap, orient="vertical", command=self.txt_live_log.yview, style="Dark.Vertical.TScrollbar")
        self.txt_live_log.configure(yscrollcommand=sb_log.set)
        self.txt_live_log.pack(side="left", fill="both", expand=True)
        sb_log.pack(side="right", fill="y")
        self.txt_live_log.tag_config("ok", foreground=PAL["green"])
        self.txt_live_log.tag_config("warn", foreground=PAL["amber"])
        self.txt_live_log.tag_config("info", foreground=PAL["cyan"])
        self.txt_live_log.tag_config("dim", foreground=PAL["fg_dim"])

        # --- RIGHT 1: Primary Control Deck ---
        ctrl_card = self._card(right, title="托管控制中心", pad=10)
        ctrl_card.pack(fill="x", pady=(0, 8))

        self.btn_start = PillButton(
            ctrl_card.body, "▶  启动实时托管", command=self._toggle_bot,
            bg=PAL["lime"], hover_bg="#E2FF4D", fg="#0B0E14", border=PAL["lime"],
            width=360, height=40, radius=10, font=(FONT_UI, 11, "bold"),
        )
        self.btn_start.pack(fill="x", pady=(0, 7))

        sub_btns = tk.Frame(ctrl_card.body, bg=PAL["surface"])
        sub_btns.pack(fill="x", pady=(0, 8))
        for i in range(3):
            sub_btns.columnconfigure(i, weight=1)
        b1 = PillButton(sub_btns, "📷 单次识图", self._scan_once, width=110, height=30, radius=8, font=(FONT_UI, 8, "bold"))
        b2 = PillButton(sub_btns, "🎯 UI校准", self._open_calibration, width=110, height=30, radius=8, font=(FONT_UI, 8, "bold"))
        b3 = PillButton(sub_btns, "🔄 重置本局", self._reset_live_match, width=110, height=30, radius=8, font=(FONT_UI, 8, "bold"))
        b1.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        b2.grid(row=0, column=1, sticky="ew", padx=2)
        b3.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        self.btn_import_red = PillButton(
            ctrl_card.body, "💎 导入红品图鉴截图 (自动识别已收录/缺少)",
            self._import_red_screenshots_dialog,
            bg=PAL["cyan_bg"], hover_bg="#163850", fg=PAL["cyan"], border=PAL["cyan"],
            height=29, radius=8, font=(FONT_UI, 8, "bold"),
        )
        self.btn_import_red.pack(fill="x", pady=(0, 7))

        self.var_auto = tk.BooleanVar(value=True)
        self.var_requeue = tk.BooleanVar(value=True)
        self.var_auto_room = tk.BooleanVar(value=True)
        self.var_cloud = tk.BooleanVar(value=True)
        self.var_bg_click = tk.BooleanVar(value=bool(self.bot_cfg.background_click_mode))
        self.var_topmost = tk.BooleanVar(value=False)

        ToggleRow(ctrl_card.body, "全自动键鼠操控 (F8/F9 切换)", self.var_auto, on_color=PAL["green"], command=self._sync_cfg).pack(fill="x")
        ToggleRow(ctrl_card.body, "赛后自动续局匹配", self.var_requeue, on_color=PAL["green"], command=self._sync_cfg).pack(fill="x")
        ToggleRow(ctrl_card.body, "自动换场 (≥320w新贵 / ≥900w富豪)", self.var_auto_room, on_color=PAL["lime"], command=self._sync_cfg).pack(fill="x")
        ToggleRow(ctrl_card.body, "云·绝区零防吞点击模式", self.var_cloud, on_color=PAL["cyan"], command=self._sync_cfg).pack(fill="x")
        if IS_MACOS:
            ToggleRow(ctrl_card.body, "后台定向点击 (不抢鼠标/焦点)", self.var_bg_click, on_color=PAL["green"], command=self._sync_cfg).pack(fill="x")
        ToggleRow(
            ctrl_card.body, "窗口置顶 (全自动时建议关)", self.var_topmost, on_color=PAL["amber"],
            command=lambda: self.root.attributes("-topmost", self.var_topmost.get()),
        ).pack(fill="x")

        # --- RIGHT 2: Match Parameters ---
        cfg_card = self._card(right, title="对局参数配置", pad=10)
        cfg_card.pack(fill="x", pady=(0, 8))
        g = tk.Frame(cfg_card.body, bg=PAL["surface"])
        g.pack(fill="x")
        g.columnconfigure(1, weight=1)
        g.columnconfigure(3, weight=1)

        self.var_room = tk.StringVar(value=self.bot_cfg.room)
        self.var_bidder = tk.StringVar(value=self.bot_cfg.my_bidder)
        self._risk_cn_to_en = {"稳健保守": "conservative", "均衡推荐": "balanced", "激进抢拍": "aggressive"}
        self._risk_en_to_cn = {v: k for k, v in self._risk_cn_to_en.items()}
        self.var_risk = tk.StringVar(value=self._risk_en_to_cn.get(self.bot_cfg.risk_mode, "均衡推荐"))
        self.var_cap = tk.StringVar(value=str(self.bot_cfg.hard_max_bid_cap))
        self.var_rtt = tk.StringVar(value=str(self.bot_cfg.cloud_latency_ms))

        tk.Label(g, text="目标场次", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).grid(row=0, column=0, sticky="w", pady=3)
        c_rm = ttk.Combobox(g, textvariable=self.var_room, values=list(ROOM_PROFILES.keys()), state="readonly", style="Dark.TCombobox", width=10)
        c_rm.grid(row=0, column=1, sticky="ew", padx=(6, 10), pady=3)
        c_rm.bind("<<ComboboxSelected>>", lambda _e: self._on_room_changed())

        tk.Label(g, text="竞拍人", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).grid(row=0, column=2, sticky="w", pady=3)
        c_bd = ttk.Combobox(g, textvariable=self.var_bidder, values=list(BIDDER_PROFILES.keys()), state="readonly", style="Dark.TCombobox", width=10)
        c_bd.grid(row=0, column=3, sticky="ew", padx=(6, 0), pady=3)
        c_bd.bind("<<ComboboxSelected>>", lambda _e: self._sync_cfg())

        tk.Label(g, text="策略风格", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).grid(row=1, column=0, sticky="w", pady=3)
        c_rk = ttk.Combobox(g, textvariable=self.var_risk, values=list(self._risk_cn_to_en.keys()), state="readonly", style="Dark.TCombobox", width=10)
        c_rk.grid(row=1, column=1, sticky="ew", padx=(6, 10), pady=3)
        c_rk.bind("<<ComboboxSelected>>", lambda _e: self._sync_cfg())

        tk.Label(g, text="云延迟ms", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).grid(row=1, column=2, sticky="w", pady=3)
        tk.Entry(g, textvariable=self.var_rtt, bg=PAL["bg"], fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9)).grid(row=1, column=3, sticky="ew", padx=(6, 0), pady=3)

        tk.Label(g, text="止损红线", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).grid(row=2, column=0, sticky="w", pady=3)
        tk.Entry(g, textvariable=self.var_cap, bg=PAL["bg"], fg=PAL["lime"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9, "bold")).grid(row=2, column=1, columnspan=3, sticky="ew", padx=(6, 0), pady=3)

        tk.Label(g, text="游戏窗口", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).grid(row=3, column=0, sticky="w", pady=3)
        win_row = tk.Frame(g, bg=PAL["surface"])
        win_row.grid(row=3, column=1, columnspan=3, sticky="ew", padx=(6, 0), pady=3)
        self._window_map: dict[str, Optional[int]] = {"自动检测 (云·绝区零 / 绝区零)": None}
        self.var_target_win = tk.StringVar(value="自动检测 (云·绝区零 / 绝区零)")
        self.cmb_win = ttk.Combobox(win_row, textvariable=self.var_target_win, values=list(self._window_map.keys()), state="readonly", style="Dark.TCombobox")
        self.cmb_win.pack(side="left", fill="x", expand=True)
        self.cmb_win.bind("<<ComboboxSelected>>", lambda _e: self._sync_cfg())
        PillButton(win_row, "刷新", self._refresh_windows, width=56, height=26, radius=6, font=(FONT_UI, 8)).pack(side="right", padx=(6, 0))
        self.root.after(200, self._refresh_windows)

        # --- RIGHT 3: Live Mini P&L Equity Curve + Embedded LAN QR Monitor ---
        eq_card = self._card(right, title="累计收益 & 手机扫码看进度", subtitle="同Wi-Fi扫码直看", pad=10)
        eq_card.pack(fill="both", expand=True)
        bottom_split = tk.Frame(eq_card.body, bg=PAL["surface"])
        bottom_split.pack(fill="both", expand=True)

        self.mini_equity = EquityCurveCanvas(bottom_split, height=138, show_bars=False, bg=PAL["surface"])
        self.mini_equity.pack(side="left", fill="both", expand=True, padx=(0, 8))

        qr_box = tk.Frame(bottom_split, bg=PAL["surface_alt"], padx=7, pady=6, highlightthickness=1, highlightbackground=PAL["border"])
        qr_box.pack(side="right", fill="y")
        self.lbl_qr_mini = tk.Label(qr_box, bg="#FFFFFF", cursor="hand2", bd=0)
        self.lbl_qr_mini.pack()
        self.lbl_qr_mini.bind("<Button-1>", lambda _e: self._open_qr_modal())
        self.var_lan_url = tk.StringVar(value=self.lan_monitor.url if self._lan_ok else "局域网服务未启动")
        lbl_url = tk.Label(
            qr_box, textvariable=self.var_lan_url,
            bg=PAL["surface_alt"], fg=PAL["cyan"], font=(FONT_MONO, 7, "bold"), cursor="hand2",
        )
        lbl_url.pack(pady=(4, 0))
        lbl_url.bind("<Button-1>", lambda _e: self._open_qr_modal())
        tk.Label(
            qr_box, text="点击放大 / 切网卡",
            bg=PAL["surface_alt"], fg=PAL["fg_dim"], font=(FONT_UI, 7),
        ).pack()
        self._update_mini_qr()

    def _make_kpi_card(self, parent: tk.Frame, col: int, title: str, init_val: str, init_sub: str, accent: str) -> Tuple[tk.StringVar, tk.StringVar]:
        outer = tk.Frame(parent, bg=PAL["border"], padx=1, pady=1)
        outer.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 5, 0 if col == 3 else 5))
        card = tk.Frame(outer, bg=PAL["surface"], padx=12, pady=10)
        card.pack(fill="both", expand=True)
        top = tk.Frame(card, bg=PAL["surface"])
        top.pack(fill="x")
        tk.Label(top, text=title, bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).pack(side="left")
        tk.Frame(top, bg=accent, width=8, height=8).pack(side="right", pady=3)
        v_var = tk.StringVar(value=init_val)
        s_var = tk.StringVar(value=init_sub)
        tk.Label(card, textvariable=v_var, bg=PAL["surface"], fg=accent, font=(FONT_MONO, 15, "bold"), anchor="w").pack(fill="x", pady=(4, 2))
        tk.Label(card, textvariable=s_var, bg=PAL["surface"], fg=PAL["fg_dim"], font=(FONT_UI, 8), anchor="w").pack(fill="x")
        return v_var, s_var

    # -------------------- PAGE 2: MATCH HISTORY & P&L ANALYTICS --------------------
    def _build_history_page(self, root: tk.Frame) -> None:
        # Top 5 Summary KPI Cards
        top = tk.Frame(root, bg=PAL["bg"])
        top.pack(fill="x", pady=(0, 10))
        for i in range(5):
            top.columnconfigure(i, weight=1, uniform="hkpi")
        self.h_total, self.h_total_sub = self._make_kpi_card(top, 0, "累计对局数", "0 局", "已持久化保存", PAL["fg"])
        self.h_wl, self.h_wl_sub = self._make_kpi_card(top, 1, "获拍(赢) / 未拍(让)", "0 / 0", "获拍率 --", PAL["lime"])
        self.h_prof_cnt, self.h_prof_sub = self._make_kpi_card(top, 2, "盈利局 / 亏损局", "0 盈 / 0 亏", "正收益局占比 --", PAL["green"])
        self.h_net, self.h_net_sub = self._make_kpi_card(top, 3, "累计净收益", "+0", "含25%超价返还", PAL["green"])
        self.h_avg, self.h_avg_sub = self._make_kpi_card(top, 4, "场均净收益", "+0", "最高 -- | 最低 --", PAL["cyan"])

        # Big Dual Chart Card
        chart_card = self._card(root, title="历史累计净收益曲线 & 单局盈亏柱状图", subtitle="绿柱=单局净赚(含吃25%返还) · 红柱=单局净亏 · 折线=总收益")
        chart_card.pack(fill="x", pady=(0, 10))
        self.big_equity = EquityCurveCanvas(chart_card.body, height=185, show_bars=True, bg=PAL["surface"])
        self.big_equity.pack(fill="x")

        # Match History Table Card
        tbl_card = self._card(root, title="历史对局明细战报")
        tbl_card.pack(fill="both", expand=True)

        bar = tk.Frame(tbl_card.body, bg=PAL["surface"])
        bar.pack(fill="x", pady=(0, 8))
        tk.Label(bar, text="每局结算自动记录：获拍盈利、弃标吃 25% 返还、盲盒真值与模型估价对比一目了然。", bg=PAL["surface"], fg=PAL["fg_dim"], font=(FONT_UI, 8)).pack(side="left")
        PillButton(bar, "🗑 清空记录", self._clear_history, bg=PAL["red_bg"], hover_bg="#451925", fg=PAL["red"], border=PAL["red"], width=108, height=30, radius=7, font=(FONT_UI, 8, "bold")).pack(side="right", padx=(6, 0))
        PillButton(bar, "📤 导出CSV", self._export_history_csv, width=108, height=30, radius=7, font=(FONT_UI, 8, "bold")).pack(side="right", padx=(6, 0))
        PillButton(bar, "🔄 刷新", self._refresh_match_history_views, width=82, height=30, radius=7, font=(FONT_UI, 8, "bold")).pack(side="right")

        wrap = tk.Frame(tbl_card.body, bg=PAL["surface"])
        wrap.pack(fill="both", expand=True)
        cols = ("idx", "time", "room", "outcome", "box_val", "cost", "profit", "model_est", "err")
        self.hist_tree = ttk.Treeview(wrap, columns=cols, show="headings", style="Dark.Treeview")
        for cid, title, width in [
            ("idx", "局次", 52),
            ("time", "时间", 120),
            ("room", "场次", 72),
            ("outcome", "本局战果", 125),
            ("box_val", "盲盒真值", 105),
            ("cost", "获拍花费", 105),
            ("profit", "我方净收益", 115),
            ("model_est", "模型估价", 105),
            ("err", "估价误差", 88),
        ]:
            self.hist_tree.heading(cid, text=title)
            self.hist_tree.column(cid, width=width, anchor="center")
        self.hist_tree.tag_configure("win_pos", foreground=PAL["lime"], background="#132216")
        self.hist_tree.tag_configure("refund_pos", foreground=PAL["green"], background="#101D18")
        self.hist_tree.tag_configure("loss", foreground=PAL["red"], background="#211218")
        self.hist_tree.tag_configure("flat", foreground=PAL["fg_sub"], background=PAL["surface"])

        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.hist_tree.yview, style="Dark.Vertical.TScrollbar")
        self.hist_tree.configure(yscrollcommand=sb.set)
        self.hist_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    # -------------------- PAGE 3: MANUAL BAYESIAN CALCULATOR --------------------
    def _build_calc_page(self, root: tk.Frame) -> None:
        top_card = self._card(root, title="极速手动贝叶斯推演计算器", subtitle="输入线索与盘面轮廓，20ms 计算最优出价")
        top_card.pack(fill="x", pady=(0, 10))
        g = top_card.body

        r1 = tk.Frame(g, bg=PAL["surface"])
        r1.pack(fill="x", pady=3)
        tk.Label(r1, text="场次:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left")
        self.c_room = tk.StringVar(value="大众场")
        ttk.Combobox(r1, textvariable=self.c_room, values=list(ROOM_PROFILES.keys()), width=8, state="readonly", style="Dark.TCombobox").pack(side="left", padx=6)
        tk.Label(r1, text="当前最高价:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left", padx=(10, 0))
        self.c_curr_bid = tk.StringVar(value="200000")
        tk.Entry(r1, textvariable=self.c_curr_bid, width=11, bg=PAL["bg"], fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9)).pack(side="left", padx=5)
        tk.Label(r1, text="已出价次数(0-5):", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left", padx=(10, 0))
        self.c_bids_used = tk.StringVar(value="1")
        tk.Entry(r1, textvariable=self.c_bids_used, width=4, bg=PAL["bg"], fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9)).pack(side="left", padx=5)
        tk.Label(r1, text="剩余秒数:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left", padx=(10, 0))
        self.c_secs = tk.StringVar(value="5")
        tk.Entry(r1, textvariable=self.c_secs, width=5, bg=PAL["bg"], fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9)).pack(side="left", padx=5)
        tk.Label(r1, text="顶部估值区间(选填):", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left", padx=(10, 0))
        self.c_ui_range = tk.StringVar(value="")
        tk.Entry(r1, textvariable=self.c_ui_range, width=16, bg=PAL["bg"], fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9)).pack(side="left", padx=5)
        tk.Label(r1, text="填满行数:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left", padx=(10, 0))
        self.c_rows = tk.StringVar(value="9")
        tk.Entry(r1, textvariable=self.c_rows, width=4, bg=PAL["bg"], fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9)).pack(side="left", padx=5)

        mid = tk.Frame(g, bg=PAL["surface"])
        mid.pack(fill="x", pady=(8, 4))
        mid.columnconfigure(0, weight=1)
        mid.columnconfigure(1, weight=1)

        f_cl = tk.Frame(mid, bg=PAL["surface"])
        f_cl.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        tk.Label(f_cl, text="已获线索（每行一条，如：单格均价 3500 / 所有S级藏品总数量为1件 / 音像文件总价值 30550）:", bg=PAL["surface"], fg=PAL["cyan"], font=(FONT_UI, 8, "bold")).pack(anchor="w")
        self.txt_clues = tk.Text(f_cl, height=5, bg="#080B10", fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9), padx=8, pady=6)
        self.txt_clues.insert("1.0", "所有S级藏品的总数量为1件。\n所有A级藏品的总价值为58,000。\n")
        self.txt_clues.pack(fill="x", pady=(4, 0))

        f_it = tk.Frame(mid, bg=PAL["surface"])
        f_it.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        tk.Label(f_it, text="盘面已看清的大件/轮廓（每行一条：形状 [品质] [品类]，如 3x4 / 2x2 Z 音像文件）:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).pack(anchor="w")
        self.txt_items = tk.Text(f_it, height=5, bg="#080B10", fg=PAL["fg"], insertbackground=PAL["lime"], relief="flat", highlightthickness=1, highlightbackground=PAL["border"], font=(FONT_MONO, 9), padx=8, pady=6)
        self.txt_items.insert("1.0", "2x2 S\n3x2 A\n")
        self.txt_items.pack(fill="x", pady=(4, 0))

        PillButton(g, "⚡  立即执行贝叶斯推演 & 计算最优出价", self._run_manual_calc, bg=PAL["lime"], hover_bg="#E2FF4D", fg="#0B0E14", border=PAL["lime"], width=360, height=38, radius=10, font=(FONT_UI, 10, "bold")).pack(fill="x", pady=(8, 0))

        out_card = self._card(root, title="推演结果报告")
        out_card.pack(fill="both", expand=True)
        self.txt_calc_out = tk.Text(out_card.body, bg="#080B10", fg=PAL["fg"], font=(FONT_MONO, 10), relief="flat", highlightthickness=0, padx=12, pady=10)
        self.txt_calc_out.pack(fill="both", expand=True)

    # -------------------- PAGE 4: 341 CATALOG & BACKTEST --------------------
    def _build_catalog_page(self, root: tk.Frame) -> None:
        bar_card = self._card(root, title="341 全图鉴精准推演速查 & 40局四人策略回测")
        bar_card.pack(fill="x", pady=(0, 10))
        bar = tk.Frame(bar_card.body, bg=PAL["surface"])
        bar.pack(fill="x")

        tk.Label(bar, text="品类:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left")
        self.f_cat = tk.StringVar(value="全部")
        ttk.Combobox(bar, textvariable=self.f_cat, values=["全部"] + list(CATEGORIES), width=10, state="readonly", style="Dark.TCombobox").pack(side="left", padx=5)

        tk.Label(bar, text="品质:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left", padx=(8, 0))
        self.f_rar = tk.StringVar(value="全部")
        ttk.Combobox(bar, textvariable=self.f_rar, values=["全部"] + list(RARITIES), width=6, state="readonly", style="Dark.TCombobox").pack(side="left", padx=5)

        tk.Label(bar, text="占格:", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 9)).pack(side="left", padx=(8, 0))
        self.f_shp = tk.StringVar(value="全部")
        ttk.Combobox(bar, textvariable=self.f_shp, values=["全部"] + [f"{w}x{h}" for w, h in VALID_SHAPES], width=6, state="readonly", style="Dark.TCombobox").pack(side="left", padx=5)

        PillButton(bar, "筛选图鉴", self._refresh_catalog_table, bg=PAL["cyan_bg"], hover_bg="#163850", fg=PAL["cyan"], border=PAL["cyan"], width=92, height=30, radius=8, font=(FONT_UI, 9, "bold")).pack(side="left", padx=10)
        PillButton(bar, "💎 导入图鉴截图", self._import_red_screenshots_dialog, bg=PAL["green_bg"], hover_bg="#143D2B", fg=PAL["green"], border=PAL["green"], width=136, height=30, radius=8, font=(FONT_UI, 9, "bold")).pack(side="left", padx=(0, 6))
        PillButton(bar, "🧪 运行40局策略回测", self._run_backtest_async, bg=PAL["amber_bg"], hover_bg="#423012", fg=PAL["amber"], border=PAL["amber"], width=155, height=30, radius=8, font=(FONT_UI, 9, "bold")).pack(side="right")

        self.var_cat_summary = tk.StringVar(value="")
        tk.Label(bar_card.body, textvariable=self.var_cat_summary, bg=PAL["surface"], fg=PAL["lime"], font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x", pady=(8, 0))

        tbl_card = self._card(root, pad=8)
        tbl_card.pack(fill="both", expand=True)
        cols = ("id", "cat", "rar", "shape", "tiles", "price", "vpt", "owned")
        self.tree = ttk.Treeview(tbl_card.body, columns=cols, show="headings", style="Dark.Treeview")
        for cid, cname, cw in [
            ("id", "编号", 60), ("cat", "品类", 110), ("rar", "品质", 58),
            ("shape", "占格", 70), ("tiles", "格数", 58), ("price", "藏品价值", 132),
            ("vpt", "单格价值", 120), ("owned", "💎收藏状态", 98),
        ]:
            self.tree.heading(cid, text=cname)
            self.tree.column(cid, width=cw, anchor="center")
        sb = ttk.Scrollbar(tbl_card.body, orient="vertical", command=self.tree.yview, style="Dark.Vertical.TScrollbar")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self._refresh_catalog_table()

    # -------------------- HANDLERS & DATA SYNC --------------------
    def _refresh_windows(self) -> None:
        wins = self.controller.driver.list_visible_windows(exclude_self=True)
        self._window_map = {"自动检测 (云·绝区零 / 绝区零)": None}
        auto_pick = "自动检测 (云·绝区零 / 绝区零)"
        for w in wins:
            lbl = w.display_label()
            self._window_map[lbl] = w.hwnd
            if w.is_cloud and auto_pick == "自动检测 (云·绝区零 / 绝区零)":
                auto_pick = lbl
        self.cmb_win["values"] = list(self._window_map.keys())
        if self.var_target_win.get() not in self._window_map:
            self.var_target_win.set(auto_pick)
        elif auto_pick != "自动检测 (云·绝区零 / 绝区零)" and self.var_target_win.get() == "自动检测 (云·绝区零 / 绝区零)":
            self.var_target_win.set(auto_pick)
        self._sync_cfg()
        if IS_MACOS:
            for w in wins:
                if w.is_cloud:
                    ratio = w.width / float(max(1, w.height))
                    key = (w.width, w.height)
                    if abs(ratio - 16.0 / 9.0) > 0.08 and self._warned_ratio_key != key:
                        self._warned_ratio_key = key
                        self._append_log(
                            f"提示：检测到云·绝区零视口 {w.width}×{w.height}（比例 {ratio:.2f}:1，默认预设为 16:9）。进入拍卖画面后如识别偏移，可点「🎯 UI校准」。",
                            "info",
                        )
                    break

    def _on_room_changed(self) -> None:
        rm = self.var_room.get()
        if rm in ROOM_DEFAULT_BID_CAPS:
            self.var_cap.set(str(ROOM_DEFAULT_BID_CAPS[rm]))
        self._sync_cfg()

    def _sync_cfg(self) -> None:
        self.bot_cfg.room = self.var_room.get()
        self.bot_cfg.my_bidder = self.var_bidder.get()
        self.bot_cfg.risk_mode = self._risk_cn_to_en.get(self.var_risk.get(), "balanced")
        self.bot_cfg.auto_click_enabled = self.var_auto.get()
        self.bot_cfg.auto_requeue = self.var_requeue.get()
        self.bot_cfg.auto_room_switch = self.var_auto_room.get()
        self.bot_cfg.cloud_mode = self.var_cloud.get()
        self.bot_cfg.background_click_mode = self.var_bg_click.get()
        self.controller.driver.background_click_mode = bool(self.bot_cfg.background_click_mode)
        self.bot_cfg.preferred_hwnd = self._window_map.get(self.var_target_win.get(), None)
        try:
            self.bot_cfg.cloud_latency_ms = max(40, min(1000, int(self.var_rtt.get().strip())))
        except ValueError:
            pass
        try:
            self.bot_cfg.hard_max_bid_cap = int(self.var_cap.get().replace(",", "").strip())
        except ValueError:
            pass
        self.bot_cfg.save_user_config()

    def _toggle_bot(self) -> None:
        self._sync_cfg()
        if not self.controller._running:
            if IS_MACOS:
                perms = get_permission_status()
                if not perms["screen_capture"]:
                    self._append_log("⚠ 尚未授予「屏幕录制」权限，可能无法识别游戏画面。请点击右上角「⚠ 屏幕录制」授权后重启应用。", "warn")
                if self.bot_cfg.auto_click_enabled and not perms["accessibility"]:
                    self._append_log("⚠ 尚未授予「辅助功能」权限，自动点击将被 macOS 拦截（当前仅识图辅助）。请点击右上角「⚠ 辅助功能」勾选授权。", "warn")
            if self.bot_cfg.auto_click_enabled:
                self.var_topmost.set(False)
                self.root.attributes("-topmost", False)
            self.controller.start()
            self.btn_start.set_style(text="⏹  停止实时托管 (F10)", bg=PAL["red"], hover_bg="#FB7185", fg="#FFFFFF", border=PAL["red"])
            hk = "Fn+F8/F9 切换点击 · Fn+F10 急停" if IS_MACOS else "F8/F9 切换点击 · F10 急停"
            self._append_log(f"已启动全自动实时托管（已自动关闭置顶防遮挡 · {hk}）", "ok")
        else:
            self.controller.stop()
            self.btn_start.set_style(text="▶  启动实时托管", bg=PAL["lime"], hover_bg="#E2FF4D", fg="#0B0E14", border=PAL["lime"])
            self._append_log("已停止实时托管。", "warn")

    def _toggle_auto_click_hotkey(self) -> None:
        new_val = not self.var_auto.get()
        self.var_auto.set(new_val)
        self._sync_cfg()
        self._append_log(
            "快捷键切换：已恢复全自动键鼠操控。" if new_val else "快捷键切换：已暂停自动点击（仅识图辅助）。",
            "ok" if new_val else "warn",
        )

    def _emergency_stop_hotkey(self) -> None:
        if self.controller._running:
            self._toggle_bot()
            self._append_log("🛑 已触发 F10 紧急停止托管！", "warn")

    def _prompt_macos_perm(self, pane: str) -> None:
        if pane == "accessibility":
            ok = request_accessibility_permission()
            if not ok:
                open_privacy_settings("accessibility")
                self._append_log("已打开「系统设置 → 隐私与安全性 → 辅助功能」，请勾选本应用开关（生效后徽标自动变绿）。", "info")
        else:
            ok = request_screen_capture_permission()
            if not ok:
                open_privacy_settings("screen_capture")
                self._append_log("已打开「系统设置 → 隐私与安全性 → 屏幕录制」，请勾选本应用开关并在提示时重启应用。", "info")
        self._refresh_macos_perm_badges()

    def _refresh_macos_perm_badges(self) -> None:
        if not IS_MACOS:
            return
        perms = get_permission_status()
        if self._lbl_ax_perm is not None:
            ax_ok = perms["accessibility"]
            self._lbl_ax_perm.configure(
                text="✓ 辅助功能" if ax_ok else "⚠ 辅助功能",
                bg=PAL["green_bg"] if ax_ok else PAL["amber_bg"],
                fg=PAL["green"] if ax_ok else PAL["amber"],
            )
        if self._lbl_sc_perm is not None:
            sc_ok = perms["screen_capture"]
            self._lbl_sc_perm.configure(
                text="✓ 屏幕录制" if sc_ok else "⚠ 屏幕录制",
                bg=PAL["green_bg"] if sc_ok else PAL["amber_bg"],
                fg=PAL["green"] if sc_ok else PAL["amber"],
            )

    def _poll_macos_permissions(self) -> None:
        try:
            self._refresh_macos_perm_badges()
        except Exception:
            pass
        self.root.after(3000, self._poll_macos_permissions)

    def _scan_once(self) -> None:
        self._sync_cfg()
        threading.Thread(target=self.controller.step_once, daemon=True).start()

    def _reset_live_match(self) -> None:
        self.controller.reset_match()
        self._append_log("已重置本局累计线索、出价次数与投入统计。", "info")

    def _import_red_screenshots_dialog(self) -> None:
        """Select 1..N in-game Tab-1 💎 collection screenshots and auto-detect owned/missing red items."""
        paths = filedialog.askopenfilenames(
            parent=self.root,
            title="选择「研究站 · 💎 收藏品（第1页）」红品图鉴截图（可多选，支持滚动拼接）",
            filetypes=[
                ("图片文件", "*.png *.jpg *.jpeg *.webp *.bmp"),
                ("所有文件", "*.*"),
            ],
        )
        if not paths:
            return
        self._append_log(f"💎 正在识别 {len(paths)} 张红品图鉴截图，请稍候...", "info")

        def worker() -> None:
            imgs: List[Image.Image] = []
            bad_files: List[str] = []
            for p in paths[:16]:
                try:
                    with Image.open(p) as im:
                        imgs.append(im.convert("RGB"))
                except Exception:
                    bad_files.append(os.path.basename(p))
            if not imgs:
                self.root.after(0, lambda: messagebox.showerror("导入失败", "所选文件无法作为图片打开。"))
                return
            res = self.controller.red_collection.import_from_screenshots(imgs, save_new_crops=True)

            def finish() -> None:
                if not res.get("ok"):
                    err = str(res.get("error") or "识别失败")
                    self._append_log(f"⚠ 图鉴截图导入失败：{err}", "warn")
                    messagebox.showwarning("未识别到红品图鉴", err)
                    return
                summ = res.get("summary") or {}
                msg = str(res.get("message") or "导入完成")
                self._append_log(f"💎 图鉴导入成功：{msg}", "ok")
                self._push_lan_event(f"[桌面端] 导入图鉴截图 → 已收录 {summ.get('owned', 0)}/{summ.get('total', 87)}", "ok")
                self._refresh_catalog_table()
                lines = [
                    msg,
                    "",
                    f"当前总进度：已收录 {summ.get('owned', 0)} / {summ.get('total', 87)} 件  |  还差 {summ.get('missing', 0)} 件",
                    f"已识别行：第 {', '.join(str(x) for x in res.get('matched_rows', []))} 行",
                ]
                unseen = res.get("unseen_rows") or []
                if unseen:
                    lines.append(f"未覆盖行：第 {', '.join(str(x) for x in unseen)} 行（保持原状态，可继续补传）")
                new_own = res.get("newly_owned") or []
                new_miss = res.get("newly_missing") or []
                if new_own:
                    lines.append("")
                    lines.append("新增已收录：" + "、".join(x.get("name") or x.get("slot", "") for x in new_own[:20]))
                if new_miss:
                    lines.append("改回未收录：" + "、".join(x.get("name") or x.get("slot", "") for x in new_miss[:20]))
                if bad_files:
                    lines.append(f"\n跳过无法读取的文件：{', '.join(bad_files)}")
                messagebox.showinfo("红品图鉴导入完成", "\n".join(lines))

            self.root.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def _open_calibration(self) -> None:
        self._sync_cfg()
        win = self.controller.driver.find_zzz_window(preferred_hwnd=self.bot_cfg.preferred_hwnd)
        if win is None:
            messagebox.showwarning("未找到窗口", "未检测到「云·绝区零 / 绝区零」可见窗口！\n请先点击「刷新」在下拉框手动选中游戏窗口（不要最小化）后再校准。")
            return
        img = self.controller.vision.capture_window(win)
        CalibrationWizard(
            self.root, img, self.calibration,
            on_saved=lambda cfg: self._append_log(f"UI 校准已保存 ({cfg.screen_note})", "ok"),
        )

    def _append_log(self, msg: str, tag: str = "") -> None:
        ts_str = datetime.datetime.now().strftime("%H:%M:%S")
        self.txt_live_log.insert("end", f"[{ts_str}] ", "dim")
        self.txt_live_log.insert("end", msg + "\n", tag)
        self.txt_live_log.see("end")
        with self._lan_lock:
            self._recent_events.insert(0, {"ts": time.time(), "text": msg, "tag": tag or "info"})
            if len(self._recent_events) > 80:
                self._recent_events = self._recent_events[:80]

    def _update_mini_qr(self) -> None:
        url = self.lan_monitor.url if self._lan_ok else "http://127.0.0.1:8765"
        self.var_lan_url.set(url.replace("http://", ""))
        try:
            im = render_qr_pil(url, target_px=112, quiet_modules=3)
            self._qr_mini_photo = ImageTk.PhotoImage(im)
            self.lbl_qr_mini.configure(image=self._qr_mini_photo)
        except Exception:
            pass

    def _open_qr_modal(self) -> None:
        ips = self.lan_monitor.refresh_ips()
        top = tk.Toplevel(self.root)
        top.title("📱 手机局域网扫码监控")
        top.configure(bg=PAL["bg"])
        top.resizable(False, False)
        top.transient(self.root)
        try:
            _apply_win11_dark_titlebar(top)
        except Exception:
            pass

        body = tk.Frame(top, bg=PAL["surface"], padx=20, pady=18, highlightthickness=1, highlightbackground=PAL["border"])
        body.pack(padx=14, pady=14)

        tk.Label(body, text="PHAETHON · 局域网实时控制台", bg=PAL["surface"], fg=PAL["lime"], font=(FONT_UI, 12, "bold")).pack()
        tk.Label(body, text="手机连接同一 Wi-Fi，扫码即可查看实时盘面、曲线分析并远程操控托管", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).pack(pady=(3, 12))

        qr_lbl = tk.Label(body, bg="#FFFFFF", padx=6, pady=6)
        qr_lbl.pack()

        url_var = tk.StringVar(value=self.lan_monitor.url)
        tk.Label(body, textvariable=url_var, bg=PAL["surface"], fg=PAL["cyan"], font=(FONT_MONO, 11, "bold")).pack(pady=(10, 6))

        ip_row = tk.Frame(body, bg=PAL["surface"])
        ip_row.pack(fill="x", pady=(2, 10))
        tk.Label(ip_row, text="局域网网卡 IP：", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).pack(side="left")
        ip_var = tk.StringVar(value=self.lan_monitor.selected_ip)
        cmb = ttk.Combobox(ip_row, textvariable=ip_var, values=ips, state="readonly", style="Dark.TCombobox", width=18)
        cmb.pack(side="left", padx=(6, 0))

        def redraw_modal_qr(_ev=None) -> None:
            new_url = self.lan_monitor.set_ip(ip_var.get())
            url_var.set(new_url)
            self._update_mini_qr()
            im = render_qr_pil(new_url, target_px=240, quiet_modules=4)
            self._qr_modal_photo = ImageTk.PhotoImage(im)
            qr_lbl.configure(image=self._qr_modal_photo)

        cmb.bind("<<ComboboxSelected>>", redraw_modal_qr)
        redraw_modal_qr()

        btn_row = tk.Frame(body, bg=PAL["surface"])
        btn_row.pack(fill="x")

        def copy_url() -> None:
            self.root.clipboard_clear()
            self.root.clipboard_append(url_var.get())
            self._append_log(f"已复制局域网监控网址：{url_var.get()}", "info")

        PillButton(btn_row, "📋 复制网址", copy_url, bg=PAL["cyan_bg"], hover_bg="#163850", fg=PAL["cyan"], border=PAL["cyan"], width=120, height=32, radius=8, font=(FONT_UI, 9, "bold")).pack(side="left", expand=True, padx=(0, 6))
        PillButton(btn_row, "关闭", top.destroy, width=100, height=32, radius=8, font=(FONT_UI, 9)).pack(side="right", expand=True, padx=(6, 0))

    def _get_cached_results_bundle(self) -> Dict[str, Any]:
        """Cache parsed `match_results.jsonl` by (mtime, size) so `/api/summary` does zero disk parsing."""
        rp = self.controller.results_path
        mt, sz = 0.0, 0
        try:
            st_os = os.stat(rp)
            mt, sz = float(st_os.st_mtime), int(st_os.st_size)
        except OSError:
            pass
        c_mt, c_sz, c_data = self._results_cache
        if c_data and c_mt == mt and c_sz == sz:
            return c_data

        rows = self.controller.load_match_results()
        total = len(rows)
        profits = [int(r.get("my_net_profit") or 0) for r in rows]
        balances = [r.get("balance_after") for r in rows]
        won_cnt = sum(1 for r in rows if r.get("won"))
        pos_cnt = sum(1 for p in profits if p > 0)
        neg_cnt = sum(1 for p in profits if p < 0)
        net_sum = sum(profits)
        avg_p = int(round(net_sum / total)) if total else 0
        best_p = max(profits) if profits else 0
        worst_p = min(profits) if profits else 0
        pos_rate = (pos_cnt / total * 100.0) if total else 0.0

        # Recent hourly estimate (last up to 30 timestamped matches)
        ts_rows = [r for r in rows if r.get("ts")]
        hourly_rate: Optional[int] = None
        mph: Optional[float] = None
        if len(ts_rows) >= 2:
            sub = ts_rows[-min(30, len(ts_rows)):]
            dt_h = (float(sub[-1]["ts"]) - float(sub[0]["ts"])) / 3600.0
            if dt_h >= 0.08:
                hourly_rate = int(round(sum(int(x.get("my_net_profit") or 0) for x in sub) / dt_h))
                mph = round(len(sub) / dt_h, 1)

        all_matches = []
        for idx, r in enumerate(reversed(rows)):
            seq = total - idx
            room_name = str(r.get("room", "大众场"))
            won = bool(r.get("won"))
            prof = int(r.get("my_net_profit") or 0)
            sunk_v = int(r.get("sunk_cost") or 0)
            entry_v = int(ROOM_PROFILES.get(room_name, ROOM_PROFILES["大众场"]).entry_fee)
            clue_v = max(0, sunk_v - entry_v)
            if won and prof >= 0:
                outcome = "获拍盈利"
            elif won and prof < 0:
                outcome = "获拍亏损"
            elif (not won) and prof > 0:
                outcome = "弃标吃返还"
            elif (not won) and prof < 0:
                if entry_v > 0 and clue_v == 0 and abs(prof) <= entry_v:
                    outcome = "入场费亏"
                elif entry_v > 0:
                    outcome = "入场+线索"
                else:
                    outcome = "线索费亏"
            else:
                outcome = "弃标平局"
            m_obj: Dict[str, Any] = {
                "seq": seq,
                "ts": r.get("ts"),
                "room": room_name,
                "won": won,
                "outcome": outcome,
                "profit": prof,
                "balance_after": r.get("balance_after"),
                "model_v_mean": r.get("model_v_mean"),
                "box_value": r.get("box_value"),
                "winner_cost": r.get("winner_cost"),
                "entry_fee": entry_v,
                "clue_cost": clue_v,
                "sunk_cost": sunk_v,
                "source": str(r.get("source") or ""),
            }
            for opt_k in (
                "winner_name", "winner_profit", "settlement_my_profit", "settlement_shot", "kept_red_items",
                "model_v_median", "model_b_star", "model_uncertainty", "model_god_clue",
                "ui_min_value", "ui_max_value", "clues", "my_bids", "final_bids", "players",
            ):
                val = r.get(opt_k)
                if val is not None and val != [] and val != "":
                    m_obj[opt_k] = val
            existing_shot = m_obj.get("settlement_shot")
            if existing_shot:
                if not os.path.exists(os.path.join(self.controller.settlement_shots_dir, str(existing_shot))):
                    m_obj.pop("settlement_shot", None)
            else:
                cand_fn = f"match_{seq}.jpg"
                if os.path.exists(os.path.join(self.controller.settlement_shots_dir, cand_fn)):
                    m_obj["settlement_shot"] = cand_fn
            all_matches.append(m_obj)

        _slim_keys = ("seq", "ts", "room", "won", "outcome", "profit", "balance_after", "model_v_mean", "box_value", "winner_cost", "entry_fee", "clue_cost", "sunk_cost", "source")
        latest3_slim = []
        for m in all_matches[:3]:
            sm = {k: m.get(k) for k in _slim_keys}
            if m.get("kept_red_items"):
                sm["kept_red_items"] = m["kept_red_items"]
            latest3_slim.append(sm)

        last_ts = int(rows[-1]["ts"]) if (rows and rows[-1].get("ts")) else 0
        ver = f"{total}-{last_ts}-{net_sum}"
        bundle = {
            "results_ver": ver,
            "stats": {
                "total": total,
                "won_cnt": won_cnt,
                "lost_cnt": total - won_cnt,
                "pos_cnt": pos_cnt,
                "neg_cnt": neg_cnt,
                "net_sum": net_sum,
                "avg_profit": avg_p,
                "best_profit": best_p,
                "worst_profit": worst_p,
                "pos_rate": pos_rate,
                "hourly_rate": hourly_rate,
                "matches_per_hour": mph,
            },
            "profits": profits,
            "balances": balances,
            "all_matches": all_matches,
            "spark20": profits[-20:],
            "latest3": latest3_slim,
            "last_balance": rows[-1].get("balance_after") if rows else None,
        }
        self._results_cache = (mt, sz, bundle)
        return bundle

    def _get_lan_ui_events(self) -> List[Dict[str, Any]]:
        with self._lan_lock:
            return list(self._recent_events[:60])

    def _build_lan_history(self) -> Dict[str, Any]:
        b = self._get_cached_results_bundle()
        return {
            "results_ver": b["results_ver"],
            "stats": b["stats"],
            "profits": b["profits"],
            "balances": b["balances"],
            "all_matches": b["all_matches"],
        }

    def _build_lan_summary(self) -> Dict[str, Any]:
        """Ultra-compact (~1.2 KB) payload for the minimal Overview page & background heartbeat."""
        with self._lan_lock:
            snap = self._latest_snap
        b = self._get_cached_results_bundle()
        now = time.time()
        up_s = int(max(0.0, now - self.controller._start_ts))
        up_h, rem = divmod(up_s, 3600)
        up_m, up_sec = divmod(rem, 60)
        uptime_text = f"{up_h}h {up_m:02d}m" if up_h else f"{up_m}m {up_sec:02d}s"

        cfg = self.bot_cfg
        room = cfg.room
        next_room, next_target = None, None
        if room == "大众场":
            next_room, next_target = "新贵场", cfg.rising_upgrade_balance
        elif room == "新贵场":
            next_room, next_target = "富豪场", cfg.high_upgrade_balance

        phase = snap.phase if snap else GamePhase.UNKNOWN
        in_round = phase in (
            GamePhase.PERSONAL_CLUE,
            GamePhase.PUBLIC_CLUE,
            GamePhase.RARE_CLUE_AUCTION,
            GamePhase.FINAL_AUCTION,
        )
        obs = snap.observation if snap else None
        hero_action = ""
        hero_label = PHASE_LABELS.get(phase, phase.value)
        hero_title = f"当前：{hero_label}"
        hero_reason = (snap.action_executed or snap.status_message) if snap else "等待机器人启动..."
        if snap and snap.bid_decision:
            bd = snap.bid_decision
            hero_action = bd.action
            hero_label = ACTION_LABELS.get(bd.action, (bd.action, "", ""))[0]
            hero_title = (
                f"{hero_label} · {bd.recommended_bid:,}"
                if bd.action in ("BID", "BAIT")
                else f"{hero_label}（上限 {bd.max_optimal_bid:,}）"
            )
            hero_reason = bd.reason
        elif snap and snap.clue_decision:
            cd = snap.clue_decision
            hero_action = cd.action
            hero_label = ACTION_LABELS.get(cd.action, (cd.action, "", ""))[0]
            hero_title = hero_label
            hero_reason = cd.reason

        val_brief = None
        if snap and snap.valuation:
            v = snap.valuation
            b_star = snap.bid_decision.max_optimal_bid if snap.bid_decision else int(v.v_mean * 0.88)
            val_brief = {
                "v_mean": round(v.v_mean),
                "b_star": int(b_star),
                "uncertainty": round(float(v.uncertainty_ratio), 3),
                "god_clue": bool(v.god_clue_active),
            }

        sess_start = float(self.controller._start_ts)
        sess_cnt = 0
        sess_net = 0
        for m in b["all_matches"]:
            ts_m = m.get("ts")
            if ts_m and float(ts_m) >= sess_start:
                sess_cnt += 1
                sess_net += int(m.get("profit") or 0)
            else:
                break

        bal = (snap.latest_balance if (snap and snap.latest_balance) else self.controller._latest_balance) or b["last_balance"]
        live_entry_fee = int(ROOM_PROFILES.get(room, ROOM_PROFILES["大众场"]).entry_fee)
        live_sunk_cost = int(snap.sunk_cost) if snap else 0
        live_clue_cost = max(0, live_sunk_cost - live_entry_fee) if in_round else 0
        return {
            "ts": round(now, 1),
            "running": bool(self.controller._running),
            "auto_click": bool(cfg.auto_click_enabled),
            "auto_room_switch": bool(cfg.auto_room_switch),
            "room": room,
            "my_bidder": cfg.my_bidder,
            "risk_mode": cfg.risk_mode,
            "bid_cap": int(cfg.hard_max_bid_cap),
            "window_title": snap.window_title if (snap and snap.window_found) else "未锁定",
            "uptime_text": uptime_text,
            "heartbeat_age_sec": round(now - snap.timestamp, 1) if snap else None,
            "balance": bal,
            "session_count": sess_cnt,
            "session_net": sess_net,
            "next_upgrade_room": next_room,
            "next_upgrade_target": next_target,
            "phase": phase.value,
            "phase_cn": PHASE_LABELS.get(phase, phase.value),
            "in_round": in_round,
            "round_num": snap.round_num if snap else 1,
            "seconds_left": round(float(snap.seconds_left), 1) if snap else 0.0,
            "my_bids_used": snap.my_bids_used if snap else 0,
            "entry_fee": live_entry_fee,
            "clue_cost": live_clue_cost,
            "sunk_cost": live_sunk_cost,
            "curr_bid": int(obs.current_highest_bid) if obs else 0,
            "staged_bid": int(obs.staged_my_bid) if obs else 0,
            "am_highest": bool(obs.am_i_highest_bidder) if obs else False,
            "my_ready_checked": bool(obs.my_ready_checked) if obs else False,
            "lobby_selected_room": obs.lobby_selected_room if obs else None,
            "hero_action": hero_action,
            "hero_label": hero_label,
            "hero_title": hero_title,
            "hero_reason": hero_reason,
            "val_brief": val_brief,
            "stats": b["stats"],
            "spark20": b["spark20"],
            "latest3": b["latest3"],
            "red_collection": self.controller.red_collection.summary(),
            "results_ver": b["results_ver"],
        }

    def _build_lan_red_collection(self) -> Dict[str, Any]:
        return self.controller.red_collection.export_for_ui(self._item_by_id)

    def _build_lan_live_detail(self) -> Dict[str, Any]:
        """Heavy live-match payload (28-bin histogram, 12x10 board, clues, OCR) — fetched only on Live tab."""
        with self._lan_lock:
            snap = self._latest_snap
        obs = snap.observation if snap else None

        val_obj = None
        if snap and snap.valuation:
            v = snap.valuation
            b_star = snap.bid_decision.max_optimal_bid if snap.bid_decision else int(v.v_mean * 0.88)
            val_obj = {
                "p10": round(v.quantiles.get("p10", v.v_min)),
                "p25": round(v.quantiles.get("p25", v.v_mean)),
                "p50": round(v.quantiles.get("p50", v.v_median)),
                "p75": round(v.quantiles.get("p75", v.v_mean)),
                "p90": round(v.quantiles.get("p90", v.v_max)),
                "v_min": round(v.v_min),
                "v_max": round(v.v_max),
                "v_mean": round(v.v_mean),
                "v_median": round(v.v_median),
                "v_std": round(v.v_std),
                "b_star": int(b_star),
                "uncertainty": round(v.uncertainty_ratio, 3),
                "god_clue": bool(v.god_clue_active),
                "estimated_tiles": [int(v.estimated_tiles[0]), int(v.estimated_tiles[1])] if v.estimated_tiles else [0, 0],
                "prob_jackpot_4m": round(float(v.prob_jackpot_4m), 4),
                "prob_z_assassin": round(float(v.prob_z_assassin), 4),
                "ess": round(float(v.effective_sample_size), 1),
                "notes": list(v.notes or [])[:6],
                "histogram": self._build_val_histogram(v, n_bins=28),
            }

        bid_dec_obj = None
        clue_dec_obj = None
        if snap and snap.bid_decision:
            bd = snap.bid_decision
            bid_dec_obj = {
                "action": bd.action,
                "label": ACTION_LABELS.get(bd.action, (bd.action, "", ""))[0],
                "recommended_bid": int(bd.recommended_bid),
                "max_optimal_bid": int(bd.max_optimal_bid),
                "expected_win_profit": round(float(bd.expected_win_profit)),
                "expected_fold_refund": round(float(bd.expected_fold_refund)),
                "expected_marginal_gain": round(float(bd.expected_marginal_gain)),
                "win_profit_prob": round(float(bd.win_profit_prob), 4),
                "reason": bd.reason,
                "warnings": list(bd.warnings or []),
            }
        elif snap and snap.clue_decision:
            cd = snap.clue_decision
            clue_dec_obj = {
                "action": cd.action,
                "label": ACTION_LABELS.get(cd.action, (cd.action, "", ""))[0],
                "target_index": cd.target_index,
                "max_bid": int(cd.max_bid),
                "expected_voi": round(float(cd.expected_voi)),
                "use_3s_blitz_lock": bool(cd.use_3s_blitz_lock),
                "reason": cd.reason,
            }

        board_items_out: List[Dict[str, Any]] = []
        rarity_counts: Dict[str, int] = {"Z": 0, "S": 0, "A": 0, "B": 0, "C": 0, "?": 0}
        if obs and obs.board_items:
            for bi in obs.board_items:
                bw, bh = 1, 1
                if bi.shape and "x" in bi.shape.lower():
                    try:
                        p0, p1 = bi.shape.lower().split("x", 1)
                        bw, bh = max(1, int(p0)), max(1, int(p1))
                    except Exception:
                        pass
                rk = bi.rarity if bi.rarity in rarity_counts else "?"
                rarity_counts[rk] += 1
                cat_item = self._item_by_id.get(bi.exact_item_id) if bi.exact_item_id else None
                board_items_out.append({
                    "id": int(bi.slot_id),
                    "row": bi.row,
                    "col": bi.col,
                    "w": bw,
                    "h": bh,
                    "shape": bi.shape or f"{bw}x{bh}",
                    "is_dashed": bool(getattr(bi, "is_dashed", False)),
                    "rarity": bi.rarity or "?",
                    "category": bi.category or (cat_item.category if cat_item else None),
                    "exact_item_id": bi.exact_item_id,
                    "exact_price": bi.exact_price if bi.exact_price is not None else (cat_item.price if cat_item else None),
                    "icon_file": cat_item.icon_file if cat_item else None,
                })

        clue_cands_out: List[Dict[str, Any]] = []
        if obs and obs.clue_candidates:
            for cc in obs.clue_candidates:
                clue_cands_out.append({
                    "index": int(cc.index),
                    "title": str(cc.title or ""),
                    "cost": int(cc.cost or 0),
                    "star_grade": int(cc.star_grade or 0),
                    "is_target": bool(clue_dec_obj and clue_dec_obj.get("target_index") == cc.index),
                    "is_leading": bool(obs.leading_rare_clue_index == cc.index),
                })

        roi_keys = (
            "phase_banner", "balance_bar", "ui_valuation_bar", "board_grid",
            "clue_card_1", "clue_card_2", "clue_card_3",
            "bid_1st_row", "bid_staged_area", "bid_min_btn", "confirm_bid_btn",
            "bid_plus_small_btn", "bid_plus_big_btn", "early_auction_btn",
            "match_ready_btn", "match_confirm_ready_btn", "settlement_next_btn", "warehouse_next_btn",
        )
        # Live current-match bidding snapshot + recent historical auction prices (for Live tab module!)
        with self.controller._lock:
            live_board_map = dict(self.controller._final_bid_board_best)
            live_my_bids = list(self.controller._my_bid_history)
            live_opp_hist = [int(b) for _, b in self.controller.opponent_history[-12:]]
        live_board_sorted = sorted(live_board_map.values(), key=lambda x: int(x.get("bid") or 0), reverse=True)
        for idx_lb, row_lb in enumerate(live_board_sorted, 1):
            row_lb = dict(row_lb)
            row_lb["rank"] = idx_lb
            live_board_sorted[idx_lb - 1] = row_lb

        hist_bundle = self._get_cached_results_bundle()
        recent_bid_history: List[Dict[str, Any]] = []
        for m in hist_bundle["all_matches"][:25]:
            fb = m.get("final_bids") or []
            winner_bid = fb[0].get("bid") if (isinstance(fb, list) and fb) else None
            recent_bid_history.append({
                "seq": m["seq"],
                "ts": m.get("ts"),
                "room": m["room"],
                "won": m["won"],
                "outcome": m["outcome"],
                "profit": m["profit"],
                "box_value": m.get("box_value"),
                "winner_cost": m.get("winner_cost"),
                "winner_bid": winner_bid,
                "winner_name": m.get("winner_name"),
                "winner_profit": m.get("winner_profit"),
                "model_v_mean": m.get("model_v_mean"),
                "model_b_star": m.get("model_b_star"),
                "my_bids": m.get("my_bids") or [],
                "final_bids": fb,
                "players": m.get("players") or [],
                "clues": m.get("clues") or [],
                "entry_fee": m.get("entry_fee"),
                "clue_cost": m.get("clue_cost"),
                "ui_min_value": m.get("ui_min_value"),
                "ui_max_value": m.get("ui_max_value"),
                "settlement_shot": m.get("settlement_shot"),
            })

        return {
            "phase": snap.phase.value if snap else "UNKNOWN",
            "room": self.bot_cfg.room,
            "curr_bid": int(obs.current_highest_bid) if obs else 0,
            "valuation": val_obj,
            "bid_decision": bid_dec_obj,
            "clues": {
                "candidates": clue_cands_out,
                "decision": clue_dec_obj,
                "accumulated": list(snap.accumulated_clue_texts) if snap else [],
            },
            "board": {
                "items": board_items_out,
                "rarity_counts": rarity_counts,
                "revealed_tiles": int(obs.revealed_tiles_count) if obs else 0,
                "total_cells": 120,
            },
            "live": {
                "staged_bid": int(obs.staged_my_bid) if obs else 0,
                "small_step": int(obs.small_bid_step) if obs else 20000,
                "big_step": int(obs.big_bid_step) if obs else 100000,
                "am_highest": bool(obs.am_i_highest_bidder) if obs else False,
                "ui_min": round(obs.ui_min_value) if (obs and obs.ui_min_value is not None) else None,
                "ui_max": round(obs.ui_max_value) if (obs and obs.ui_max_value is not None) else None,
                "revealed_tiles": int(obs.revealed_tiles_count) if obs else 0,
                "bottom_row_excl": obs.bottom_most_row_exclusive if obs else None,
                "raw_ocr": dict(obs.raw_ocr_lines) if (obs and obs.raw_ocr_lines) else {},
            },
            "live_bids": {
                "leaderboard": live_board_sorted,
                "my_bids": live_my_bids,
                "opp_history": live_opp_hist,
            },
            "recent_bid_history": recent_bid_history,
            "calibration_regions": {k: list(self.calibration.regions[k]) for k in roi_keys if k in self.calibration.regions},
        }

    def _build_lan_control_state(self) -> Dict[str, Any]:
        """Config, windows & permissions — fetched only when opening the Control tab (auth-gated externally)."""
        now = time.time()
        cfg = self.bot_cfg
        cached_ts, cached_wins = self._lan_windows_cache
        if now - cached_ts > 4.0:
            cached_wins = self._list_windows_for_lan()
            self._lan_windows_cache = (now, cached_wins)
        with self._lan_lock:
            snap = self._latest_snap
        obs = snap.observation if snap else None
        return {
            "running": bool(self.controller._running),
            "auto_click": bool(cfg.auto_click_enabled),
            "small_step": int(obs.small_bid_step) if obs else 20000,
            "big_step": int(obs.big_bid_step) if obs else 100000,
            "config": {
                "room": cfg.room,
                "my_bidder": cfg.my_bidder,
                "risk_mode": cfg.risk_mode,
                "auto_click": bool(cfg.auto_click_enabled),
                "auto_requeue": bool(cfg.auto_requeue),
                "auto_room_switch": bool(cfg.auto_room_switch),
                "auto_claim_rewards": bool(cfg.auto_claim_rewards),
                "auto_keep_red_collection": bool(cfg.auto_keep_red_collection),
                "cloud_mode": bool(cfg.cloud_mode),
                "background_click_mode": bool(cfg.background_click_mode),
                "cloud_latency_ms": int(cfg.cloud_latency_ms),
                "hard_max_bid_cap": int(cfg.hard_max_bid_cap),
                "poll_interval_sec": round(float(cfg.poll_interval_sec), 2),
                "action_cooldown_sec": round(float(cfg.action_cooldown_sec), 2),
                "rising_upgrade_balance": int(cfg.rising_upgrade_balance),
                "rising_downgrade_balance": int(cfg.rising_downgrade_balance),
                "high_upgrade_balance": int(cfg.high_upgrade_balance),
                "high_downgrade_balance": int(cfg.high_downgrade_balance),
                "preferred_hwnd": cfg.preferred_hwnd,
            },
            "options": {
                "rooms": list(ROOM_PROFILES.keys()),
                "room_default_caps": dict(ROOM_DEFAULT_BID_CAPS),
                "bidders": list(BIDDER_PROFILES.keys()),
                "risk_modes": [
                    {"value": "conservative", "label": "稳健保守"},
                    {"value": "balanced", "label": "均衡推荐"},
                    {"value": "aggressive", "label": "激进抢拍"},
                ],
            },
            "windows": cached_wins,
            "system": {
                "platform": sys.platform,
                "permissions": get_permission_status(),
                "lan_ips": list(self.lan_monitor.ip_candidates),
                "selected_ip": self.lan_monitor.selected_ip,
                "port": int(self.lan_monitor.port),
            },
        }

    def _build_lan_status(self) -> Dict[str, Any]:
        with self._lan_lock:
            snap = self._latest_snap
            mem_events = list(self._recent_events[:50])

        rows = self.controller.load_match_results()
        total = len(rows)
        profits = [int(r.get("my_net_profit") or 0) for r in rows]
        balances = [r.get("balance_after") for r in rows]
        won_cnt = sum(1 for r in rows if r.get("won"))
        pos_cnt = sum(1 for p in profits if p > 0)
        neg_cnt = sum(1 for p in profits if p < 0)
        net_sum = sum(profits)
        avg_p = int(round(net_sum / total)) if total else 0
        best_p = max(profits) if profits else 0
        worst_p = min(profits) if profits else 0
        pos_rate = (pos_cnt / total * 100.0) if total else 0.0

        all_matches = []
        for idx, r in enumerate(reversed(rows)):
            seq = total - idx
            won = bool(r.get("won"))
            prof = int(r.get("my_net_profit") or 0)
            if won and prof >= 0:
                outcome = "🏆 获拍盈利"
            elif won and prof < 0:
                outcome = "📉 获拍亏损"
            elif (not won) and prof > 0:
                outcome = "💰 弃标吃返还"
            elif (not won) and prof < 0:
                rm_ef = int(ROOM_PROFILES.get(str(r.get("room", "大众场")), ROOM_PROFILES["大众场"]).entry_fee)
                cl_c = max(0, int(r.get("sunk_cost") or 0) - rm_ef)
                outcome = "➖ 弃标(入场费)" if (rm_ef > 0 and cl_c == 0 and abs(prof) <= rm_ef) else ("➖ 弃标(入场+线索)" if rm_ef > 0 else "➖ 弃标(线索费)")
            else:
                outcome = "➖ 弃标平局"
            all_matches.append({
                "seq": seq,
                "ts": r.get("ts"),
                "room": str(r.get("room", "大众场")),
                "won": won,
                "outcome": outcome,
                "profit": prof,
                "balance_after": r.get("balance_after"),
                "model_v_mean": r.get("model_v_mean"),
                "box_value": r.get("box_value"),
                "winner_cost": r.get("winner_cost"),
                "sunk_cost": int(r.get("sunk_cost") or 0),
                "source": str(r.get("source") or ""),
            })
        recent_matches = all_matches[:20]

        now = time.time()
        up_s = int(max(0.0, now - self.controller._start_ts))
        up_h, rem = divmod(up_s, 3600)
        up_m, up_sec = divmod(rem, 60)
        uptime_text = f"{up_h}h {up_m:02d}m" if up_h else f"{up_m}m {up_sec:02d}s"

        room = self.bot_cfg.room
        next_room, next_target = None, None
        if room == "大众场":
            next_room, next_target = "新贵场", self.bot_cfg.rising_upgrade_balance
        elif room == "新贵场":
            next_room, next_target = "富豪场", self.bot_cfg.high_upgrade_balance

        phase = snap.phase if snap else GamePhase.UNKNOWN
        in_round = phase in (
            GamePhase.PERSONAL_CLUE,
            GamePhase.PUBLIC_CLUE,
            GamePhase.RARE_CLUE_AUCTION,
            GamePhase.FINAL_AUCTION,
        )
        hero_title = f"当前阶段：{PHASE_LABELS.get(phase, phase.value)}"
        hero_reason = (snap.action_executed or snap.status_message) if snap else "等待机器人启动..."
        val_obj = None
        if snap and snap.valuation:
            v = snap.valuation
            b_star = snap.bid_decision.max_optimal_bid if snap.bid_decision else int(v.v_mean * 0.88)
            hist_obj = self._build_val_histogram(v, n_bins=28)
            val_obj = {
                "p10": round(v.quantiles.get("p10", v.v_min)),
                "p25": round(v.quantiles.get("p25", v.v_mean)),
                "p50": round(v.quantiles.get("p50", v.v_median)),
                "p75": round(v.quantiles.get("p75", v.v_mean)),
                "p90": round(v.quantiles.get("p90", v.v_max)),
                "v_min": round(v.v_min),
                "v_max": round(v.v_max),
                "v_mean": round(v.v_mean),
                "v_median": round(v.v_median),
                "v_std": round(v.v_std),
                "b_star": int(b_star),
                "uncertainty": round(v.uncertainty_ratio, 3),
                "god_clue": bool(v.god_clue_active),
                "estimated_tiles": [int(v.estimated_tiles[0]), int(v.estimated_tiles[1])] if v.estimated_tiles else [0, 0],
                "prob_jackpot_4m": round(float(v.prob_jackpot_4m), 4),
                "prob_z_assassin": round(float(v.prob_z_assassin), 4),
                "ess": round(float(v.effective_sample_size), 1),
                "notes": list(v.notes or [])[:6],
                "histogram": hist_obj,
            }

        bid_dec_obj = None
        clue_dec_obj = None
        if snap and snap.bid_decision:
            bd = snap.bid_decision
            lbl = ACTION_LABELS.get(bd.action, (bd.action, "", ""))[0]
            hero_title = (
                f"{lbl} · {bd.recommended_bid:,} (上限 {bd.max_optimal_bid:,})"
                if bd.action in ("BID", "BAIT")
                else f"{lbl} (上限 {bd.max_optimal_bid:,})"
            )
            hero_reason = bd.reason
            bid_dec_obj = {
                "action": bd.action,
                "label": lbl,
                "recommended_bid": int(bd.recommended_bid),
                "max_optimal_bid": int(bd.max_optimal_bid),
                "expected_win_profit": round(float(bd.expected_win_profit)),
                "expected_fold_refund": round(float(bd.expected_fold_refund)),
                "expected_marginal_gain": round(float(bd.expected_marginal_gain)),
                "win_profit_prob": round(float(bd.win_profit_prob), 4),
                "reason": bd.reason,
                "warnings": list(bd.warnings or []),
            }
        elif snap and snap.clue_decision:
            cd = snap.clue_decision
            lbl = ACTION_LABELS.get(cd.action, (cd.action, "", ""))[0]
            hero_title = f"线索决策：{lbl}"
            hero_reason = cd.reason
            clue_dec_obj = {
                "action": cd.action,
                "label": lbl,
                "target_index": cd.target_index,
                "max_bid": int(cd.max_bid),
                "expected_voi": round(float(cd.expected_voi)),
                "use_3s_blitz_lock": bool(cd.use_3s_blitz_lock),
                "reason": cd.reason,
            }

        obs = snap.observation if snap else None
        board_items_out: List[Dict[str, Any]] = []
        rarity_counts: Dict[str, int] = {"Z": 0, "S": 0, "A": 0, "B": 0, "C": 0, "?": 0}
        if obs and obs.board_items:
            for bi in obs.board_items:
                bw, bh = 1, 1
                if bi.shape and "x" in bi.shape.lower():
                    try:
                        p0, p1 = bi.shape.lower().split("x", 1)
                        bw, bh = max(1, int(p0)), max(1, int(p1))
                    except Exception:
                        pass
                rk = bi.rarity if bi.rarity in rarity_counts else "?"
                rarity_counts[rk] += 1
                cat_item = self._item_by_id.get(bi.exact_item_id) if bi.exact_item_id else None
                board_items_out.append({
                    "id": int(bi.slot_id),
                    "row": bi.row,
                    "col": bi.col,
                    "w": bw,
                    "h": bh,
                    "shape": bi.shape or f"{bw}x{bh}",
                    "is_dashed": bool(getattr(bi, "is_dashed", False)),
                    "rarity": bi.rarity or "?",
                    "category": bi.category or (cat_item.category if cat_item else None),
                    "exact_item_id": bi.exact_item_id,
                    "exact_price": bi.exact_price if bi.exact_price is not None else (cat_item.price if cat_item else None),
                    "icon_file": cat_item.icon_file if cat_item else None,
                })

        clue_cands_out: List[Dict[str, Any]] = []
        if obs and obs.clue_candidates:
            for cc in obs.clue_candidates:
                clue_cands_out.append({
                    "index": int(cc.index),
                    "title": str(cc.title or ""),
                    "cost": int(cc.cost or 0),
                    "star_grade": int(cc.star_grade or 0),
                    "category_hint": cc.category_hint,
                    "rarity_hint": cc.rarity_hint,
                    "is_target": bool(clue_dec_obj and clue_dec_obj.get("target_index") == cc.index),
                    "is_leading": bool(obs.leading_rare_clue_index == cc.index),
                })

        live_obj = {
            "staged_bid": int(obs.staged_my_bid) if obs else 0,
            "small_step": int(obs.small_bid_step) if obs else 20000,
            "big_step": int(obs.big_bid_step) if obs else 100000,
            "am_highest": bool(obs.am_i_highest_bidder) if obs else False,
            "bids_used_known": bool(obs.my_bids_used_known) if obs else False,
            "personal_bought": bool(obs.personal_bought_this_round) if obs else False,
            "my_ready_checked": bool(obs.my_ready_checked) if obs else False,
            "leading_rare_idx": obs.leading_rare_clue_index if obs else None,
            "lobby_selected_room": obs.lobby_selected_room if obs else None,
            "settlement_animating": bool(obs.settlement_animating) if obs else False,
            "ui_min": round(obs.ui_min_value) if (obs and obs.ui_min_value is not None) else None,
            "ui_max": round(obs.ui_max_value) if (obs and obs.ui_max_value is not None) else None,
            "revealed_tiles": int(obs.revealed_tiles_count) if obs else 0,
            "bottom_row_excl": obs.bottom_most_row_exclusive if obs else None,
            "total_clues": int(snap.total_clues_accumulated) if snap else 0,
            "raw_ocr": dict(obs.raw_ocr_lines) if (obs and obs.raw_ocr_lines) else {},
        }

        cfg = self.bot_cfg
        cached_ts, cached_wins = self._lan_windows_cache
        if now - cached_ts > 4.0:
            cached_wins = self._list_windows_for_lan()
            self._lan_windows_cache = (now, cached_wins)

        roi_keys = (
            "phase_banner", "balance_bar", "ui_valuation_bar", "board_grid",
            "clue_card_1", "clue_card_2", "clue_card_3",
            "clue_btn_1", "clue_btn_2", "clue_btn_3",
            "bid_1st_row", "bid_staged_area", "bid_min_btn", "confirm_bid_btn",
            "bid_plus_small_btn", "bid_plus_big_btn", "early_auction_btn",
            "match_ready_btn", "match_confirm_ready_btn", "settlement_next_btn", "warehouse_next_btn",
        )
        cal_rois = {k: list(self.calibration.regions[k]) for k in roi_keys if k in self.calibration.regions}

        return {
            "controls_enabled": True,
            "running": bool(self.controller._running),
            "auto_click": bool(cfg.auto_click_enabled),
            "auto_room_switch": bool(cfg.auto_room_switch),
            "room": room,
            "bid_cap": int(cfg.hard_max_bid_cap),
            "window_title": snap.window_title if (snap and snap.window_found) else "未锁定",
            "uptime_text": uptime_text,
            "session_start_ts": float(self.controller._start_ts),
            "heartbeat_age_sec": round(now - snap.timestamp, 1) if snap else None,
            "balance": snap.latest_balance if (snap and snap.latest_balance) else self.controller._latest_balance,
            "next_upgrade_room": next_room,
            "next_upgrade_target": next_target,
            "phase": phase.value,
            "phase_cn": PHASE_LABELS.get(phase, phase.value),
            "in_round": in_round,
            "round_num": snap.round_num if snap else 1,
            "seconds_left": snap.seconds_left if snap else 0.0,
            "my_bids_used": snap.my_bids_used if snap else 0,
            "sunk_cost": snap.sunk_cost if snap else 0,
            "curr_bid": obs.current_highest_bid if obs else 0,
            "hero_title": hero_title,
            "hero_reason": hero_reason,
            "valuation": val_obj,
            "bid_decision": bid_dec_obj,
            "clues": {
                "candidates": clue_cands_out,
                "decision": clue_dec_obj,
                "accumulated": list(snap.accumulated_clue_texts) if snap else [],
            },
            "board": {
                "items": board_items_out,
                "rarity_counts": rarity_counts,
                "revealed_tiles": live_obj["revealed_tiles"],
                "total_cells": 120,
            },
            "live": live_obj,
            "config": {
                "room": cfg.room,
                "my_bidder": cfg.my_bidder,
                "risk_mode": cfg.risk_mode,
                "auto_click": bool(cfg.auto_click_enabled),
                "auto_requeue": bool(cfg.auto_requeue),
                "auto_room_switch": bool(cfg.auto_room_switch),
                "auto_claim_rewards": bool(cfg.auto_claim_rewards),
                "auto_keep_red_collection": bool(cfg.auto_keep_red_collection),
                "cloud_mode": bool(cfg.cloud_mode),
                "background_click_mode": bool(cfg.background_click_mode),
                "cloud_latency_ms": int(cfg.cloud_latency_ms),
                "hard_max_bid_cap": int(cfg.hard_max_bid_cap),
                "poll_interval_sec": round(float(cfg.poll_interval_sec), 2),
                "action_cooldown_sec": round(float(cfg.action_cooldown_sec), 2),
                "rising_upgrade_balance": int(cfg.rising_upgrade_balance),
                "rising_downgrade_balance": int(cfg.rising_downgrade_balance),
                "high_upgrade_balance": int(cfg.high_upgrade_balance),
                "high_downgrade_balance": int(cfg.high_downgrade_balance),
                "preferred_hwnd": cfg.preferred_hwnd,
            },
            "options": {
                "rooms": list(ROOM_PROFILES.keys()),
                "room_default_caps": dict(ROOM_DEFAULT_BID_CAPS),
                "bidders": list(BIDDER_PROFILES.keys()),
                "risk_modes": [
                    {"value": "conservative", "label": "稳健保守"},
                    {"value": "balanced", "label": "均衡推荐"},
                    {"value": "aggressive", "label": "激进抢拍"},
                ],
            },
            "windows": cached_wins,
            "system": {
                "platform": sys.platform,
                "permissions": get_permission_status(),
                "lan_ips": list(self.lan_monitor.ip_candidates),
                "selected_ip": self.lan_monitor.selected_ip,
                "port": int(self.lan_monitor.port),
            },
            "calibration_regions": cal_rois,
            "stats": {
                "total": total,
                "won_cnt": won_cnt,
                "lost_cnt": total - won_cnt,
                "pos_cnt": pos_cnt,
                "neg_cnt": neg_cnt,
                "net_sum": net_sum,
                "avg_profit": avg_p,
                "best_profit": best_p,
                "worst_profit": worst_p,
                "pos_rate": pos_rate,
            },
            "profits": profits,
            "balances": balances,
            "all_matches": all_matches,
            "recent_matches": recent_matches,
            "recent_events": mem_events,
        }

    @staticmethod
    def _build_val_histogram(v: Any, n_bins: int = 28) -> Optional[Dict[str, Any]]:
        try:
            import numpy as np
            samples = np.asarray(v.samples, dtype=np.float64)
            if samples.size < 10:
                return None
            weights = np.asarray(v.weights, dtype=np.float64) if v.weights is not None else None
            lo = float(np.percentile(samples, 1))
            hi = float(np.percentile(samples, 99))
            if hi <= lo:
                lo = float(samples.min())
                hi = float(samples.max())
            if hi <= lo:
                hi = lo + 10000.0
            counts, _ = np.histogram(samples, bins=n_bins, range=(lo, hi), weights=weights)
            mx = float(counts.max()) if counts.size else 0.0
            norm = [round(float(c / mx), 4) if mx > 0 else 0.0 for c in counts]
            return {"lo": round(lo), "hi": round(hi), "bins": norm}
        except Exception:
            return None

    def _list_windows_for_lan(self) -> List[Dict[str, Any]]:
        try:
            wins = self.controller.driver.list_visible_windows(exclude_self=True)
            return [
                {
                    "hwnd": int(w.hwnd),
                    "title": w.title,
                    "process": w.process_name,
                    "width": int(w.width),
                    "height": int(w.height),
                    "is_cloud": bool(w.is_cloud),
                    "label": w.display_label(),
                }
                for w in wins[:15]
            ]
        except Exception:
            return []

    def _capture_live_frame_for_lan(self):
        try:
            win = self.controller.driver.find_zzz_window(preferred_hwnd=self.bot_cfg.preferred_hwnd)
            if win is None:
                return None
            return self.controller.vision.capture_window(win)
        except Exception:
            return None

    def _build_lan_catalog(self) -> Dict[str, Any]:
        return {
            "summary": self.catalog.summary_stats(),
            "categories": list(CATEGORIES),
            "rarities": list(RARITIES),
            "shapes": [f"{s[0]}x{s[1]}" if isinstance(s, (list, tuple)) and len(s) == 2 else str(s) for s in VALID_SHAPES],
            "items": [
                {
                    "id": int(it.id),
                    "category": it.category,
                    "rarity": it.rarity,
                    "shape": it.shape,
                    "tiles": int(it.tiles),
                    "price": int(it.price),
                    "vpt": round(float(it.value_per_tile), 1),
                    "icon": it.icon_file,
                }
                for it in self.catalog.items
            ],
        }

    def _sync_tk_vars_from_cfg(self) -> None:
        cfg = self.bot_cfg
        self.var_room.set(cfg.room)
        self.var_bidder.set(cfg.my_bidder)
        self.var_risk.set(self._risk_en_to_cn.get(cfg.risk_mode, "均衡推荐"))
        self.var_auto.set(bool(cfg.auto_click_enabled))
        self.var_requeue.set(bool(cfg.auto_requeue))
        self.var_auto_room.set(bool(cfg.auto_room_switch))
        self.var_cloud.set(bool(cfg.cloud_mode))
        self.var_bg_click.set(bool(cfg.background_click_mode))
        self.var_cap.set(str(int(cfg.hard_max_bid_cap)))
        self.var_rtt.set(str(int(cfg.cloud_latency_ms)))
        if cfg.preferred_hwnd is None:
            self.var_target_win.set("自动检测 (云·绝区零 / 绝区零)")
        else:
            for lbl, hw in self._window_map.items():
                if hw == cfg.preferred_hwnd:
                    self.var_target_win.set(lbl)
                    break
        if self.controller._running:
            self.btn_start.set_style(text="⏹  停止实时托管 (F10)", bg=PAL["red"], hover_bg="#FB7185", fg="#FFFFFF", border=PAL["red"])
        else:
            self.btn_start.set_style(text="▶  启动实时托管", bg=PAL["lime"], hover_bg="#E2FF4D", fg="#0B0E14", border=PAL["lime"])

    def _handle_lan_control(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        action = str(payload.get("action") or "").strip()
        if not action:
            return {"ok": False, "error": "缺少 action 参数"}

        def ui_log(msg: str, tag: str = "info") -> None:
            self.root.after(0, lambda m=msg, t=tag: self._append_log(f"[手机远程] {m}", t))

        if action == "start":
            if not self.controller._running:
                if self.bot_cfg.auto_click_enabled:
                    self.root.after(0, lambda: (self.var_topmost.set(False), self.root.attributes("-topmost", False)))
                self.controller.start()
                self.root.after(0, self._sync_tk_vars_from_cfg)
                ui_log("已启动实时托管", "ok")
            return {"ok": True, "message": "已启动实时托管", "running": True}

        if action in ("stop", "emergency_stop"):
            if action == "emergency_stop":
                self.bot_cfg.auto_click_enabled = False
            self.controller.stop()
            self.root.after(0, self._sync_tk_vars_from_cfg)
            label = "已执行紧急停止并关闭自动点击" if action == "emergency_stop" else "已停止实时托管"
            ui_log(label, "warn")
            return {"ok": True, "message": label, "running": False, "auto_click": self.bot_cfg.auto_click_enabled}

        if action == "toggle_run":
            return self._handle_lan_control({"action": "stop" if self.controller._running else "start"})

        if action == "scan_once":
            threading.Thread(target=self.controller.step_once, daemon=True).start()
            ui_log("已触发单次即时识图", "info")
            return {"ok": True, "message": "已触发单次识图"}

        if action == "reset_match":
            self.controller.reset_match()
            ui_log("已重置本局累计线索与投入", "info")
            return {"ok": True, "message": "已重置本局数据"}

        if action == "refresh_windows":
            wins = self._list_windows_for_lan()
            self._lan_windows_cache = (time.time(), wins)
            self.root.after(0, self._refresh_windows)
            return {"ok": True, "message": f"已刷新，检测到 {len(wins)} 个可见窗口", "windows": wins}

        if action == "focus_window":
            win = self.controller.driver.find_zzz_window(preferred_hwnd=self.bot_cfg.preferred_hwnd)
            if win is None:
                return {"ok": False, "error": "未检测到游戏窗口"}
            ok = self.controller.driver.focus_window(win.hwnd)
            ui_log(f"聚焦窗口 {win.title} ({'成功' if ok else '未置前'})", "info")
            return {"ok": True, "message": f"已聚焦 {win.title}"}

        if action == "switch_ip":
            ip = str(payload.get("ip") or "").strip()
            ips = self.lan_monitor.refresh_ips()
            if ip not in ips:
                return {"ok": False, "error": f"无效网卡 IP: {ip}"}
            new_url = self.lan_monitor.set_ip(ip)
            self.root.after(0, self._update_mini_qr)
            return {"ok": True, "message": f"已切换至 {new_url}", "url": new_url}

        if action == "hot_reload":
            try:
                os.makedirs(os.path.dirname(self._restart_flag_path), exist_ok=True)
                with open(self._restart_flag_path, "w", encoding="utf-8") as f:
                    f.write(str(time.time()))
                ui_log("已触发热重载，约 2 秒后自动重启", "warn")
                return {"ok": True, "message": "正在热重载，约 3 秒后自动恢复连接"}
            except OSError as exc:
                return {"ok": False, "error": f"写入 restart.flag 失败: {exc}"}

        if action == "toggle_red_slot":
            slot = str(payload.get("slot") or "").strip()
            owned = bool(payload.get("owned"))
            res = self.controller.red_collection.set_slot_owned(slot, owned)
            if res.get("ok"):
                lbl = "已收录" if owned else "未收录(缺)"
                self._push_lan_event(f"[手机远程] 手动标记收藏品 {slot} → {lbl}", "ok")
                return {"ok": True, "message": f"已标记 {slot} 为「{lbl}」", "summary": res.get("summary")}
            return {"ok": False, "error": res.get("error", "更新失败")}

        if action == "import_red_screenshots":
            raw_imgs = payload.get("images")
            if not isinstance(raw_imgs, list) or not raw_imgs:
                return {"ok": False, "error": "请至少上传 1 张图鉴截图"}
            if len(raw_imgs) > 12:
                return {"ok": False, "error": "单次最多上传 12 张截图，请分批导入"}
            pil_imgs: List[Image.Image] = []
            for item in raw_imgs:
                if not isinstance(item, str) or not item.strip():
                    continue
                b64 = item.split(",", 1)[1] if "," in item[:80] else item
                try:
                    raw_bytes = base64.b64decode(b64, validate=False)
                    if len(raw_bytes) > 6 * 1024 * 1024:
                        continue
                    with Image.open(io.BytesIO(raw_bytes)) as im:
                        pil_imgs.append(im.convert("RGB"))
                except Exception:
                    continue
            if not pil_imgs:
                return {"ok": False, "error": "无法解析上传的图片，请上传 PNG / JPG / WEBP 截图"}
            res = self.controller.red_collection.import_from_screenshots(pil_imgs, save_new_crops=True)
            if not res.get("ok"):
                return {"ok": False, "error": res.get("error", "未能识别到图鉴红品行"), "per_image": res.get("per_image")}
            summ = res.get("summary") or {}
            ui_log(f"导入 {len(pil_imgs)} 张红品图鉴截图 → 已收录 {summ.get('owned', 0)}/{summ.get('total', 87)}", "ok")
            self.root.after(0, self._refresh_catalog_table)
            res["red_collection"] = self.controller.red_collection.export_for_ui(self._item_by_id)
            return res

        if action == "set_config":
            cfg = self.bot_cfg
            changed: List[str] = []
            if "room" in payload:
                rm = str(payload["room"])
                if rm not in ROOM_PROFILES:
                    return {"ok": False, "error": f"不支持的场次: {rm}"}
                cfg.room = rm
                changed.append(f"场次→{rm}")
                if payload.get("sync_cap", False) and rm in ROOM_DEFAULT_BID_CAPS and "hard_max_bid_cap" not in payload:
                    cfg.hard_max_bid_cap = int(ROOM_DEFAULT_BID_CAPS[rm])
                    changed.append(f"止损→{cfg.hard_max_bid_cap:,}")
            if "my_bidder" in payload:
                bd = str(payload["my_bidder"])
                if bd not in BIDDER_PROFILES:
                    return {"ok": False, "error": f"不支持的竞拍人: {bd}"}
                cfg.my_bidder = bd
                changed.append(f"竞拍人→{bd}")
            if "risk_mode" in payload:
                rk = str(payload["risk_mode"])
                if rk not in ("conservative", "balanced", "aggressive"):
                    return {"ok": False, "error": f"不支持的策略风格: {rk}"}
                cfg.risk_mode = rk
                changed.append(f"风格→{self._risk_en_to_cn.get(rk, rk)}")
            for key, attr, cn in (
                ("auto_click", "auto_click_enabled", "自动点击"),
                ("auto_requeue", "auto_requeue", "自动续局"),
                ("auto_room_switch", "auto_room_switch", "自动换场"),
                ("auto_claim_rewards", "auto_claim_rewards", "自动领每周奖励"),
                ("auto_keep_red_collection", "auto_keep_red_collection", "未收录红品自动发仓"),
                ("cloud_mode", "cloud_mode", "防吞点击"),
                ("background_click_mode", "background_click_mode", "后台不抢鼠标"),
            ):
                if key in payload:
                    val_b = bool(payload[key])
                    setattr(cfg, attr, val_b)
                    changed.append(f"{cn}→{'开' if val_b else '关'}")
            int_bounds = (
                ("hard_max_bid_cap", 50_000, 100_000_000, "止损红线"),
                ("cloud_latency_ms", 40, 1000, "云延迟ms"),
                ("rising_upgrade_balance", 500_000, 50_000_000, "新贵升场线"),
                ("rising_downgrade_balance", 100_000, 50_000_000, "新贵降场线"),
                ("high_upgrade_balance", 1_000_000, 100_000_000, "富豪升场线"),
                ("high_downgrade_balance", 500_000, 100_000_000, "富豪降场线"),
            )
            for key, lo, hi, cn in int_bounds:
                if key in payload and payload[key] is not None:
                    try:
                        iv = max(lo, min(hi, int(round(float(payload[key])))))
                    except (ValueError, TypeError):
                        return {"ok": False, "error": f"{cn} 数值无效"}
                    setattr(cfg, key, iv)
                    changed.append(f"{cn}→{iv:,}")
            for key, lo_f, hi_f, cn in (
                ("poll_interval_sec", 0.15, 3.0, "轮询间隔"),
                ("action_cooldown_sec", 0.5, 5.0, "动作冷却"),
            ):
                if key in payload and payload[key] is not None:
                    try:
                        fv = round(max(lo_f, min(hi_f, float(payload[key]))), 2)
                    except (ValueError, TypeError):
                        return {"ok": False, "error": f"{cn} 数值无效"}
                    setattr(cfg, key, fv)
                    changed.append(f"{cn}→{fv}s")
            if "preferred_hwnd" in payload:
                ph = payload["preferred_hwnd"]
                if ph is None or ph == "" or ph == "auto":
                    cfg.preferred_hwnd = None
                    changed.append("窗口→自动")
                else:
                    try:
                        cfg.preferred_hwnd = int(ph)
                        changed.append(f"窗口→#{cfg.preferred_hwnd}")
                    except (ValueError, TypeError):
                        return {"ok": False, "error": "窗口 ID 无效"}

            self.controller.driver.cloud_mode = cfg.cloud_mode
            self.controller.driver.cloud_latency_ms = cfg.cloud_latency_ms
            self.controller.driver.background_click_mode = bool(cfg.background_click_mode)
            if changed:
                cfg.save_user_config()
            self.root.after(0, self._sync_tk_vars_from_cfg)
            summary = "、".join(changed) if changed else "无变更"
            if changed:
                ui_log(f"更新配置：{summary}", "ok")
            return {"ok": True, "message": f"已保存：{summary}"}

        if action in ("tap_screen", "click_region"):
            perms = get_permission_status()
            if IS_MACOS and not perms.get("accessibility", False):
                return {"ok": False, "error": "Mac 尚未授予「辅助功能」权限，无法发送点击"}
            win = self.controller.driver.find_zzz_window(preferred_hwnd=self.bot_cfg.preferred_hwnd)
            if win is None:
                return {"ok": False, "error": "未检测到「云·绝区零」可见窗口"}

            allowed_regions = {
                "match_ready_btn": ("匹配", False),
                "match_confirm_ready_btn": ("准备", True),
                "confirm_bid_btn": ("确认出价/继续", False),
                "bid_min_btn": ("最低出价", True),
                "bid_plus_small_btn": ("+小步加价", False),
                "bid_plus_big_btn": ("+大步加价", False),
                "bid_minus_btn": ("-减价", False),
                "early_auction_btn": ("提前竞拍", False),
                "settlement_next_btn": ("结算下一步", True),
                "settlement_skip_hint": ("跳过结算动画", False),
                "warehouse_next_btn": ("仓库下一步", True),
                "bid_alert_confirm_btn": ("提示弹窗确定", True),
                "reward_modal_confirm_btn": ("奖励弹窗确认", True),
                "lobby_task_btn": ("打开拍卖任务", True),
                "task_modal_claim_all": ("任务一键领取", False),
                "task_modal_close_btn": ("关闭任务清单", True),
                "lobby_public_btn": ("大众场", True),
                "lobby_rising_btn": ("新贵场", True),
                "lobby_high_btn": ("富豪场", True),
                "clue_btn_1": ("线索按钮1", False),
                "clue_btn_2": ("线索按钮2", False),
                "clue_btn_3": ("线索按钮3", False),
            }

            if action == "click_region":
                rk = str(payload.get("region") or "").strip()
                if rk not in allowed_regions or rk not in self.calibration.regions:
                    return {"ok": False, "error": f"不支持的快捷按键: {rk}"}
                label, default_idem = allowed_regions[rk]
                nx, ny = self.calibration.center_norm(rk)
                idem = bool(payload.get("idempotent", default_idem))
            else:
                try:
                    nx = float(payload.get("nx"))
                    ny = float(payload.get("ny"))
                except (ValueError, TypeError):
                    return {"ok": False, "error": "坐标 nx/ny 无效"}
                if not (0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0):
                    return {"ok": False, "error": "坐标超出 [0, 1] 范围"}
                idem = bool(payload.get("double_tap", False))
                label = f"点屏 ({nx*100:.1f}%, {ny*100:.1f}%)"

            if not self._lan_click_lock.acquire(blocking=False):
                return {"ok": False, "error": "上一个远程点击仍在执行，请稍候"}

            def _do_click() -> None:
                try:
                    self.controller.driver.click_cloud_button(win, nx, ny, idempotent=idem, gap_sec=0.22)
                    diag = dict(self.controller.driver.last_click_diag or {})
                    if diag.get("method") == "blocked_occluded":
                        ui_log(f"点击「{label}」被 {diag.get('under_proc')} 遮挡已拦截", "warn")
                    else:
                        ui_log(f"已执行「{label}」({diag.get('target')})", "ok")
                finally:
                    self._lan_click_lock.release()

            threading.Thread(target=_do_click, daemon=True).start()
            return {"ok": True, "message": f"已发送：{label}", "nx": round(nx, 4), "ny": round(ny, 4)}

        return {"ok": False, "error": f"未知指令: {action}"}

    def _handle_lan_calc(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        room = str(payload.get("room") or self.bot_cfg.room)
        if room not in ROOM_PROFILES:
            room = "大众场"
        bidder = str(payload.get("bidder") or self.bot_cfg.my_bidder)
        if bidder not in BIDDER_PROFILES:
            bidder = "通用"
        risk_mode = str(payload.get("risk_mode") or self.bot_cfg.risk_mode)
        if risk_mode not in ("conservative", "balanced", "aggressive"):
            risk_mode = "balanced"
        try:
            curr_bid = max(0, int(round(float(str(payload.get("current_bid") or 0).replace(",", "")))))
            bids_used = max(0, min(5, int(payload.get("bids_used") or 0)))
            secs = max(1.0, min(120.0, float(payload.get("seconds_left") or 12.0)))
            balance = max(0, int(round(float(payload.get("balance") or self.controller._latest_balance or 2_000_000))))
        except (ValueError, TypeError):
            return {"ok": False, "error": "出价/倒计时/余额参数无效"}

        clues: List[Clue] = []
        unparsed: List[str] = []
        for ln in str(payload.get("clues_text") or "").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            cl = parse_clue_text(ln, source="manual")
            if cl:
                clues.append(cl)
            else:
                unparsed.append(ln)

        ui_lo, ui_hi = None, None
        ui_txt = str(payload.get("ui_range") or "").strip()
        if ui_txt:
            cl_ui = parse_clue_text("估值 " + ui_txt, source="ui")
            if cl_ui:
                ui_lo, ui_hi = cl_ui.value, cl_ui.value_max

        items: List[BoardItem] = []
        for sid, ln in enumerate(str(payload.get("items_text") or "").splitlines(), start=1):
            parts = ln.strip().split()
            if not parts:
                continue
            shp = parts[0] if "x" in parts[0].lower() else None
            rar = next((p.upper() for p in parts if p.upper() in RARITIES), None)
            cat = next((p for p in parts if p in CATEGORIES), None)
            if shp or rar or cat:
                items.append(BoardItem(slot_id=sid, shape=shp.lower() if shp else None, rarity=rar, category=cat))

        bottom_row = None
        br_raw = str(payload.get("bottom_row") or "").strip()
        if br_raw.isdigit():
            bottom_row = max(1, min(10, int(br_raw)))

        st = BoardState(
            room=room,
            round_num=4,
            my_bidder=bidder,
            items=items,
            clues=clues,
            ui_min_value=ui_lo,
            ui_max_value=ui_hi,
            bottom_most_row_exclusive=bottom_row,
            board_fully_segmented=False,
        )
        val = self.manual_val_engine.evaluate(st)
        ctx = AuctionContext(
            current_highest_bid=curr_bid,
            am_i_highest_bidder=False,
            my_balance=balance,
            my_bids_used=bids_used,
            sunk_cost=0,
            seconds_left=secs,
            risk_mode=risk_mode,
        )
        dec = self.manual_bid_engine.decide_final_bid(val, st, ctx)
        lbl = ACTION_LABELS.get(dec.action, (dec.action, "", ""))[0]
        return {
            "ok": True,
            "room": room,
            "parsed_clues": [c.raw_text for c in clues],
            "unparsed_clues": unparsed,
            "valuation": {
                "v_mean": round(val.v_mean),
                "v_median": round(val.v_median),
                "v_std": round(val.v_std),
                "v_min": round(val.v_min),
                "v_max": round(val.v_max),
                "p10": round(val.quantiles.get("p10", val.v_min)),
                "p25": round(val.quantiles.get("p25", val.v_mean)),
                "p75": round(val.quantiles.get("p75", val.v_mean)),
                "p90": round(val.quantiles.get("p90", val.v_max)),
                "estimated_tiles": [int(val.estimated_tiles[0]), int(val.estimated_tiles[1])],
                "uncertainty": round(float(val.uncertainty_ratio), 4),
                "god_clue": bool(val.god_clue_active),
                "prob_jackpot_4m": round(float(val.prob_jackpot_4m), 4),
                "prob_z_assassin": round(float(val.prob_z_assassin), 4),
                "notes": list(val.notes or []),
                "histogram": self._build_val_histogram(val, n_bins=28),
            },
            "decision": {
                "action": dec.action,
                "label": lbl,
                "recommended_bid": int(dec.recommended_bid),
                "max_optimal_bid": int(dec.max_optimal_bid),
                "expected_win_profit": round(float(dec.expected_win_profit)),
                "expected_fold_refund": round(float(dec.expected_fold_refund)),
                "win_profit_prob": round(float(dec.win_profit_prob), 4),
                "reason": dec.reason,
                "warnings": list(dec.warnings or []),
            },
        }

    def _refresh_match_history_views(self) -> None:
        rows = self.controller.load_match_results()
        total = len(rows)
        profits = [int(r.get("my_net_profit") or 0) for r in rows]
        won_cnt = sum(1 for r in rows if r.get("won"))
        lost_cnt = total - won_cnt
        pos_cnt = sum(1 for p in profits if p > 0)
        neg_cnt = sum(1 for p in profits if p < 0)
        net_sum = sum(profits)
        avg_p = int(round(net_sum / total)) if total else 0
        best_p = max(profits) if profits else 0
        worst_p = min(profits) if profits else 0
        pos_rate = (pos_cnt / total * 100.0) if total else 0.0
        win_rate = (won_cnt / total * 100.0) if total else 0.0

        # Update Tab 1 KPI cards
        self.kpi_profit_val.set(_fmt_signed(net_sum))
        self.kpi_profit_sub.set(f"盈利 {pos_cnt} 局 · 亏损 {neg_cnt} 局 · 共 {total} 局")
        self.kpi_wl_val.set(f"{won_cnt} 赢 / {lost_cnt} 让")
        self.kpi_wl_sub.set(f"获拍率 {win_rate:.0f}% · 正收益局 {pos_rate:.0f}%")
        self.kpi_avg_val.set(f"{_fmt_signed(avg_p)} / 局")
        self.kpi_avg_sub.set(f"最佳单局 {_fmt_signed(best_p)}")

        # Update Tab 2 KPI cards
        self.h_total.set(f"{total} 局")
        self.h_total_sub.set("自动记录每局真值与盈亏")
        self.h_wl.set(f"{won_cnt} 赢 / {lost_cnt} 让")
        self.h_wl_sub.set(f"获拍占比 {win_rate:.1f}%")
        self.h_prof_cnt.set(f"{pos_cnt} 盈 / {neg_cnt} 亏")
        self.h_prof_sub.set(f"正收益局占比 {pos_rate:.1f}%")
        self.h_net.set(_fmt_signed(net_sum))
        self.h_net_sub.set("含获拍利润与25%超价返还")
        self.h_avg.set(f"{_fmt_signed(avg_p)}")
        self.h_avg_sub.set(f"最佳 {_fmt_signed(best_p)} | 最差 {_fmt_signed(worst_p)}")

        # Update both equity curves
        self.mini_equity.set_profits(profits)
        self.big_equity.set_profits(profits)

        # Update History Table (newest on top!)
        for item in self.hist_tree.get_children():
            self.hist_tree.delete(item)
        for idx, r in enumerate(reversed(rows)):
            seq = total - idx
            ts_v = r.get("ts")
            t_str = datetime.datetime.fromtimestamp(ts_v).strftime("%m-%d %H:%M") if ts_v else "--"
            room = str(r.get("room", "大众场"))
            won = bool(r.get("won"))
            prof = int(r.get("my_net_profit") or 0)
            bval = r.get("box_value")
            wcost = r.get("winner_cost")
            est = r.get("model_v_mean")

            if won and prof >= 0:
                outcome, tag = "🏆 获拍盈利", "win_pos"
            elif won and prof < 0:
                outcome, tag = "📉 获拍亏损", "loss"
            elif (not won) and prof > 0:
                outcome, tag = "💰 弃标吃返还", "refund_pos"
            elif (not won) and prof < 0:
                rm_ef = int(ROOM_PROFILES.get(room, ROOM_PROFILES["大众场"]).entry_fee)
                cl_c = max(0, int(r.get("sunk_cost") or 0) - rm_ef)
                lbl = "➖ 弃标(入场费)" if (rm_ef > 0 and cl_c == 0 and abs(prof) <= rm_ef) else ("➖ 弃标(入场+线索)" if rm_ef > 0 else "➖ 弃标(线索费)")
                outcome, tag = lbl, "loss"
            else:
                outcome, tag = "➖ 弃标平局", "flat"

            err_str = "--"
            if bval and est:
                err_pct = (est - bval) / max(1, bval) * 100.0
                err_str = f"{err_pct:+.1f}%"

            self.hist_tree.insert(
                "", "end",
                values=(
                    f"#{seq}",
                    t_str,
                    room,
                    outcome,
                    f"{int(bval):,}" if bval else "--",
                    f"{int(wcost):,}" if wcost else "--",
                    _fmt_signed(prof),
                    f"{int(est):,}" if est else "--",
                    err_str,
                ),
                tags=(tag,),
            )

    def _clear_history(self) -> None:
        if messagebox.askyesno("确认清空", "确定要清空所有历史战绩统计记录吗？"):
            self.controller.clear_match_results()
            self._refresh_match_history_views()

    def _export_history_csv(self) -> None:
        rows = self.controller.load_match_results()
        if not rows:
            messagebox.showinfo("无数据", "暂无历史对局记录可导出。")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV 文件", "*.csv")], initialfile="拍卖大亨_战绩记录.csv")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["序号", "时间", "场次", "是否获拍", "盲盒真值", "获拍花费", "我方净收益", "模型估价", "局后余额"])
            for i, r in enumerate(rows, 1):
                t_str = datetime.datetime.fromtimestamp(r.get("ts", 0)).strftime("%Y-%m-%d %H:%M:%S") if r.get("ts") else ""
                w.writerow([i, t_str, r.get("room"), "获拍" if r.get("won") else "未拍", r.get("box_value"), r.get("winner_cost"), r.get("my_net_profit"), r.get("model_v_mean"), r.get("balance_after")])
        messagebox.showinfo("导出成功", f"已导出 {len(rows)} 局战绩至:\n{path}")

    def _on_bot_snapshot(self, snap: BotSnapshot) -> None:
        with self._lan_lock:
            self._latest_snap = snap
        self.root.after(0, lambda: self._render_snapshot(snap))

    def _render_snapshot(self, snap: BotSnapshot) -> None:
        if snap.match_results_version != self._last_results_ver:
            self._last_results_ver = snap.match_results_version
            self._refresh_match_history_views()

        if snap.latest_balance is not None:
            self.var_wallet.set(f"硬币 {snap.latest_balance:,}")

        # Keep room & stop-loss cap UI synced when controller auto-switches room tiers!
        if snap.active_room and snap.active_room != self.var_room.get():
            self.var_room.set(snap.active_room)
            self.var_cap.set(str(snap.active_bid_cap))

        if not snap.window_found:
            self.var_conn_pill.set("● 未检测到 云·绝区零 可见窗口")
            self.lbl_conn.configure(fg=PAL["red"])
            self.var_action_title.set("未检测到「云·绝区零」可见窗口")
            self.var_action_detail.set(snap.status_message)
            return

        mode_str = "全自动运行中" if self.bot_cfg.auto_click_enabled else "仅辅助观察"
        self.var_conn_pill.set(f"● 已锁定 {snap.window_title} · {mode_str}")
        self.lbl_conn.configure(fg=PAL["green"] if self.bot_cfg.auto_click_enabled else PAL["amber"])

        # Phase stepper + stage KPI
        self.phase_stepper.set_state(snap.phase, snap.round_num, snap.seconds_left)
        ph_cn = PHASE_LABELS.get(snap.phase, snap.phase.value)
        sec_tag = f" {snap.seconds_left:.0f}s" if snap.phase in (GamePhase.PERSONAL_CLUE, GamePhase.PUBLIC_CLUE, GamePhase.RARE_CLUE_AUCTION, GamePhase.FINAL_AUCTION) else ""
        self.kpi_stage_val.set(f"{ph_cn}{sec_tag}")
        rem_bids = max(0, 5 - snap.my_bids_used)
        self.kpi_stage_sub.set(f"R{snap.round_num} · 剩余出价 {rem_bids}/5 · 投入 {snap.sunk_cost:,}")

        # Valuation Gauge & Board Telemetry
        curr_bid = snap.observation.current_highest_bid if snap.observation else 0
        if snap.valuation:
            v = snap.valuation
            b_star = snap.bid_decision.max_optimal_bid if snap.bid_decision else int(v.v_mean * 0.90)
            self.val_gauge.set_data(v.quantiles["p10"], v.v_mean, v.quantiles["p90"], b_star, curr_bid, god_clue=v.god_clue_active)
            tiles_rev = snap.observation.revealed_tiles_count if snap.observation else 0
            self.var_m_tiles.set(f"已显格数: {tiles_rev} ({v.estimated_tiles[0]}~{v.estimated_tiles[1]})")
            self.var_m_4m.set(f"400w头奖: {v.prob_jackpot_4m:.1%}")
            self.var_m_za.set(f"Z刺客风险: {v.prob_z_assassin:.1%}")
            self.var_m_clues.set(f"累计线索: {snap.total_clues_accumulated} 条")
            if snap.accumulated_clue_texts:
                self.var_clue_strip.set("本局已解析线索：" + "  |  ".join(snap.accumulated_clue_texts[-4:]))
            else:
                self.var_clue_strip.set("本局已解析线索：当前主要依据盘面颜色与占格几何推演")
        elif snap.phase in (GamePhase.LOBBY, GamePhase.SETTLEMENT, GamePhase.WAREHOUSE_MODAL):
            self.val_gauge.clear_data()

        # Hero Decision Banner
        if snap.bid_decision:
            bd = snap.bid_decision
            lbl, fg, bg = ACTION_LABELS.get(bd.action, (bd.action, PAL["cyan"], PAL["cyan_bg"]))
            self.hero_stripe.configure(bg=fg)
            self.lbl_hero_badge.configure(bg=bg, fg=fg)
            self.var_hero_badge.set(lbl)
            if bd.action in ("BID", "BAIT"):
                self.var_action_title.set(f"建议出价 {bd.recommended_bid:,}   (止损上限 B* = {bd.max_optimal_bid:,})")
            elif bd.action == "FOLD":
                self.var_action_title.set(f"果断放弃 · 预期吃 25% 返还 +{bd.expected_fold_refund:,.0f}")
            elif bd.action == "HOLD":
                self.var_action_title.set(f"当前领先 {bd.recommended_bid:,} · 预计盈利 {bd.expected_win_profit:+,.0f}")
            else:
                self.var_action_title.set(f"{lbl} (上限 B* = {bd.max_optimal_bid:,})")
            self.var_action_detail.set(bd.reason)
        elif snap.clue_decision:
            cd = snap.clue_decision
            lbl, fg, bg = ACTION_LABELS.get(cd.action, (cd.action, PAL["cyan"], PAL["cyan_bg"]))
            self.hero_stripe.configure(bg=fg)
            self.lbl_hero_badge.configure(bg=bg, fg=fg)
            self.var_hero_badge.set(lbl)
            self.var_action_title.set(f"线索决策：{lbl}  (预估信息价值 +{cd.expected_voi:,.0f})")
            self.var_action_detail.set(cd.reason)
        else:
            self.hero_stripe.configure(bg=PAL["lime"] if snap.phase != GamePhase.UNKNOWN else PAL["fg_dim"])
            self.lbl_hero_badge.configure(bg=PAL["lime_dark"], fg=PAL["lime"])
            self.var_hero_badge.set(ph_cn)
            self.var_action_title.set(f"当前阶段：{ph_cn}{sec_tag}")
            self.var_action_detail.set(snap.action_executed or snap.status_message)

        if snap.action_executed and snap.action_executed != self._last_logged_action:
            self._last_logged_action = snap.action_executed
            tag = "ok" if any(k in snap.action_executed for k in ("★", "🏆", "出价", "购买", "准备", "匹配")) else ("warn" if "熔断" in snap.action_executed else "info")
            self._append_log(snap.action_executed, tag)

    # -------------------- MANUAL CALC & CATALOG HANDLERS --------------------
    def _run_manual_calc(self) -> None:
        room = self.c_room.get()
        try:
            curr_bid = int(self.c_curr_bid.get().replace(",", "").strip() or "0")
            bids_used = int(self.c_bids_used.get().strip() or "0")
            secs = float(self.c_secs.get().strip() or "10")
        except ValueError:
            messagebox.showerror("输入错误", "请检查当前最高价 / 已出价次数 / 剩余秒数是否为数字。")
            return

        clues: List[Clue] = []
        unparsed = []
        for ln in self.txt_clues.get("1.0", "end").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            cl = parse_clue_text(ln, source="manual")
            if cl:
                clues.append(cl)
            else:
                unparsed.append(ln)

        ui_lo, ui_hi = None, None
        ui_txt = self.c_ui_range.get().strip()
        if ui_txt:
            cl_ui = parse_clue_text("估值 " + ui_txt, source="ui")
            if cl_ui:
                ui_lo, ui_hi = cl_ui.value, cl_ui.value_max

        bottom_row = int(self.c_rows.get().strip()) if self.c_rows.get().strip().isdigit() else None
        items: List[BoardItem] = []
        for sid, ln in enumerate(self.txt_items.get("1.0", "end").splitlines(), start=1):
            parts = ln.strip().split()
            if not parts:
                continue
            shp = parts[0] if "x" in parts[0].lower() else None
            rar = next((p.upper() for p in parts if p.upper() in RARITIES), None)
            cat = next((p for p in parts if p in CATEGORIES), None)
            if shp or rar or cat:
                items.append(BoardItem(slot_id=sid, shape=shp.lower() if shp else None, rarity=rar, category=cat))

        st = BoardState(
            room=room, round_num=4, my_bidder=self.var_bidder.get(),
            items=items, clues=clues, ui_min_value=ui_lo, ui_max_value=ui_hi,
            bottom_most_row_exclusive=bottom_row, board_fully_segmented=False,
        )
        val = self.manual_val_engine.evaluate(st)
        ctx = AuctionContext(
            current_highest_bid=curr_bid, am_i_highest_bidder=False, my_balance=20_000_000,
            my_bids_used=bids_used, sunk_cost=0, seconds_left=secs,
            risk_mode=self._risk_cn_to_en.get(self.var_risk.get(), "balanced"),
        )
        dec = self.manual_bid_engine.decide_final_bid(val, st, ctx)

        out = [
            f"================ 贝叶斯精准推演报告 ({room}) ================",
            f"已解析线索 ({len(clues)} 条): " + (" | ".join(c.raw_text for c in clues) if clues else "无"),
        ]
        if unparsed:
            out.append(f"⚠ 未能解析的行: {', '.join(unparsed)}")
        out.extend([
            "------------------------------------------------------------",
            f"  后验期望价值 E[V] :  {val.v_mean:>12,.0f}  (中位数 {val.v_median:,.0f}, 标准差 {val.v_std:,.0f})",
            f"  99% 置信区间      :  [{val.v_min:,.0f}  ~  {val.v_max:,.0f}]",
            f"  关键分位数        :  P10={val.quantiles['p10']:,.0f} | P25={val.quantiles['p25']:,.0f} | P75={val.quantiles['p75']:,.0f} | P90={val.quantiles['p90']:,.0f}",
            f"  预估占格 / 不确定度:  {val.estimated_tiles[0]}~{val.estimated_tiles[1]} 格  |  σ/μ = {val.uncertainty_ratio:.1%}  |  神级线索={'生效★' if val.god_clue_active else '未获取'}",
            f"  400w 超级头奖概率 :  {val.prob_jackpot_4m:.1%}    |    20w Z级刺客风险: {val.prob_z_assassin:.1%}",
            "============================================================",
            f"  ★ 最优决策动作    :  {dec.action}",
            f"  ★ 推荐出价金额    :  {dec.recommended_bid:>12,}   (1.25倍超价返还最优上限 B* = {dec.max_optimal_bid:,})",
            f"  ★ 若以此价中标预期:  {dec.expected_win_profit:>+12,.0f}   (盈利概率 {dec.win_profit_prob:.1%})",
            f"  ★ 若放弃让对手接盘:  +{dec.expected_fold_refund:>11,.0f}   (25%超价返还期望)",
            f"  ★ 决策理由        :  {dec.reason}",
        ])
        for note in val.notes + dec.warnings:
            out.append(f"  [情报提示] {note}")

        self.txt_calc_out.delete("1.0", "end")
        self.txt_calc_out.insert("1.0", "\n".join(out))

    def _refresh_catalog_table(self) -> None:
        for row in self.tree.get_children():
            self.tree.delete(row)
        cat = None if self.f_cat.get() == "全部" else [self.f_cat.get()]
        rar = None if self.f_rar.get() == "全部" else [self.f_rar.get()]
        shp = None if self.f_shp.get() == "全部" else [self.f_shp.get()]
        items = self.catalog.filter_items(categories=cat, rarities=rar, shapes=shp)
        rc_summ = self.controller.red_collection.summary()
        vcat = (self.controller.red_collection.data or {}).get("verified_catalog_tab1") or {}
        rc_txt = f"  |  💎拍卖红品(第1页): {rc_summ['owned']}/{rc_summ['total']} (缺{rc_summ['missing']})" if rc_summ.get("total") else ""
        if items:
            ps = [x.price for x in items]
            self.var_cat_summary.set(f"命中 {len(items)} 件藏品  |  最低: {min(ps):,}  |  平均: {int(sum(ps)/len(ps)):,}  |  最高: {max(ps):,}{rc_txt}")
        else:
            self.var_cat_summary.set(f"该组合在全图鉴中不存在（0件）！可直接排除不可能假设。{rc_txt}")
        for it in items:
            info = vcat.get(str(it.id)) if it.rarity == "Z" else None
            if info is not None:
                st_txt = "✓ 已收录" if info.get("owned") else "✗ 缺"
            elif it.rarity == "Z":
                st_txt = "非第1页"
            else:
                st_txt = "—"
            self.tree.insert("", "end", values=(it.id, it.category, it.rarity, it.shape, it.tiles, f"{it.price:,}", f"{it.value_per_tile:,.0f}", st_txt))

    def _run_backtest_async(self) -> None:
        self.var_cat_summary.set("正在运行 40 局四人完整拍卖回测，请稍候 3 秒...")

        def worker():
            res = simulate_tournament(self.catalog, n_matches=40, room=self.var_room.get(), seed=2026)
            lines = [f"=== {self.var_room.get()} 40局四人完整拍卖回测结果 ==="]
            for nm, s in res.items():
                lines.append(
                    f"{nm}: 场均净利 {s['avg_profit_per_match']:+,.0f} | 中标 {s['wins']} 局 (盈利准确度 {s['win_profit_accuracy']:.0%}) | 场均吃25%返还 +{s['avg_refund_per_match']:,.0f}"
                )
            self.root.after(0, lambda: messagebox.showinfo("模型回测报告", "\n".join(lines)))
            self.root.after(0, self._refresh_catalog_table)

        threading.Thread(target=worker, daemon=True).start()

    def _auto_start_if_idle(self) -> None:
        if not self.controller._running:
            self._append_log("⚡ 无人值守模式已自动启动实时托管 + 自动续局 + 自动换场！", "ok")
            self._toggle_bot()

    def _poll_hot_reload(self) -> None:
        try:
            if os.path.exists(self._restart_flag_path):
                try:
                    os.remove(self._restart_flag_path)
                except OSError:
                    pass
                self._exit_code = 42
                self.controller.stop()
                self.lan_monitor.stop()
                self.root.destroy()
                return
        except Exception:
            pass
        self.root.after(2000, self._poll_hot_reload)

    def _on_close(self) -> None:
        self._exit_code = 0
        self.controller.stop()
        self.lan_monitor.stop()
        self.root.destroy()

    def run(self) -> int:
        self.root.mainloop()
        return self._exit_code
