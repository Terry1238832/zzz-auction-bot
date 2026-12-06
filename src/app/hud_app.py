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

import csv
import ctypes
import datetime
import json
import os
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import ImageTk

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
    is_admin,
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

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"

PHASE_LABELS = {
    GamePhase.UNKNOWN: "等待识别画面",
    GamePhase.LOBBY: "大厅待机",
    GamePhase.MATCH_CONFIRM: "匹配成功 · 准备",
    GamePhase.BIDDER_SELECT: "选择竞拍人",
    GamePhase.PERSONAL_CLUE: "线索购买",
    GamePhase.PUBLIC_CLUE: "公共线索",
    GamePhase.RARE_CLUE_AUCTION: "线索拍卖",
    GamePhase.FINAL_AUCTION: "最终拍卖",
    GamePhase.BID_ALERT_MODAL: "出价过低弹窗",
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


def _apply_win11_dark_titlebar(win: tk.Tk) -> None:
    """Enable native Windows 10/11 immersive dark titlebar via DWM API."""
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
        elif phase == GamePhase.BID_ALERT_MODAL:
            self._phase = GamePhase.FINAL_AUCTION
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
        self.bot_cfg = BotConfig()
        self.controller = AuctionBotController(
            self.catalog, self.calibration, self.bot_cfg, on_update=self._on_bot_snapshot
        )
        self.manual_val_engine = ValuationEngine(self.catalog, n_particles=3500)
        self.manual_bid_engine = BiddingPolicyEngine(target_roi_margin=0.06)

        self.root = tk.Tk()
        self.root.title("PHAETHON // 绝区零 3.4 拍卖大亨智能终端 v2.0")
        self.root.geometry("1260x900+20+12")
        self.root.minsize(1080, 780)
        self.root.configure(bg=PAL["bg"])
        self.root.attributes("-topmost", False)
        _apply_win11_dark_titlebar(self.root)

        self._auto_start = auto_start
        self._exit_code = 0
        self._restart_flag_path = os.path.join(os.path.dirname(self.controller.log_path), "restart.flag")
        self._latest_snap: Optional[BotSnapshot] = None
        self._recent_events: List[Dict[str, Any]] = []
        self._lan_lock = threading.Lock()
        self._qr_mini_photo: Optional[ImageTk.PhotoImage] = None
        self._qr_modal_photo: Optional[ImageTk.PhotoImage] = None

        frame_path = os.path.join(os.path.dirname(self.controller.log_path), "live_debug", "latest_frame.png")
        self.lan_monitor = LANMonitorServer(
            status_provider=self._build_lan_status,
            frame_path=frame_path,
            preferred_port=8765,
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
        self.root.after(2000, self._poll_hot_reload)
        if self._auto_start:
            self.root.after(1200, self._auto_start_if_idle)

    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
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
        self.var_hero_right = tk.StringVar(value="F8/F9 暂停托管 · F10 急停")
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

        self.var_auto = tk.BooleanVar(value=True)
        self.var_requeue = tk.BooleanVar(value=True)
        self.var_auto_room = tk.BooleanVar(value=True)
        self.var_cloud = tk.BooleanVar(value=True)
        self.var_topmost = tk.BooleanVar(value=False)

        ToggleRow(ctrl_card.body, "全自动键鼠操控 (F8/F9 切换)", self.var_auto, on_color=PAL["green"], command=self._sync_cfg).pack(fill="x")
        ToggleRow(ctrl_card.body, "赛后自动续局匹配", self.var_requeue, on_color=PAL["green"], command=self._sync_cfg).pack(fill="x")
        ToggleRow(ctrl_card.body, "自动换场 (≥320w新贵 / ≥900w富豪)", self.var_auto_room, on_color=PAL["lime"], command=self._sync_cfg).pack(fill="x")
        ToggleRow(ctrl_card.body, "云·绝区零防吞点击模式", self.var_cloud, on_color=PAL["cyan"], command=self._sync_cfg).pack(fill="x")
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
        PillButton(bar, "🧪 运行40局策略回测", self._run_backtest_async, bg=PAL["amber_bg"], hover_bg="#423012", fg=PAL["amber"], border=PAL["amber"], width=155, height=30, radius=8, font=(FONT_UI, 9, "bold")).pack(side="right")

        self.var_cat_summary = tk.StringVar(value="")
        tk.Label(bar_card.body, textvariable=self.var_cat_summary, bg=PAL["surface"], fg=PAL["lime"], font=(FONT_UI, 9, "bold"), anchor="w").pack(fill="x", pady=(8, 0))

        tbl_card = self._card(root, pad=8)
        tbl_card.pack(fill="both", expand=True)
        cols = ("id", "cat", "rar", "shape", "tiles", "price", "vpt")
        self.tree = ttk.Treeview(tbl_card.body, columns=cols, show="headings", style="Dark.Treeview")
        for cid, cname, cw in [
            ("id", "编号", 65), ("cat", "品类", 120), ("rar", "品质", 65),
            ("shape", "占格", 80), ("tiles", "格数", 65), ("price", "藏品价值", 145), ("vpt", "单格价值", 135),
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
        self.bot_cfg.preferred_hwnd = self._window_map.get(self.var_target_win.get(), None)
        try:
            self.bot_cfg.cloud_latency_ms = max(40, min(1000, int(self.var_rtt.get().strip())))
        except ValueError:
            pass
        try:
            self.bot_cfg.hard_max_bid_cap = int(self.var_cap.get().replace(",", "").strip())
        except ValueError:
            pass

    def _toggle_bot(self) -> None:
        self._sync_cfg()
        if not self.controller._running:
            if self.bot_cfg.auto_click_enabled:
                self.var_topmost.set(False)
                self.root.attributes("-topmost", False)
            self.controller.start()
            self.btn_start.set_style(text="⏹  停止实时托管 (F10)", bg=PAL["red"], hover_bg="#FB7185", fg="#FFFFFF", border=PAL["red"])
            self._append_log("已启动全自动实时托管（已自动关闭置顶防遮挡 · F8/F9 切换点击 · F10 急停）", "ok")
        else:
            self.controller.stop()
            self.btn_start.set_style(text="▶  启动实时托管", bg=PAL["lime"], hover_bg="#E2FF4D", fg="#0B0E14", border=PAL["lime"])
            self._append_log("已停止实时托管。", "warn")

    def _scan_once(self) -> None:
        self._sync_cfg()
        threading.Thread(target=self.controller.step_once, daemon=True).start()

    def _reset_live_match(self) -> None:
        self.controller.reset_match()
        self._append_log("已重置本局累计线索、出价次数与投入统计。", "info")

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
            self._recent_events.insert(0, {"ts": time.time(), "text": msg})
            if len(self._recent_events) > 30:
                self._recent_events = self._recent_events[:30]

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

        tk.Label(body, text="PHAETHON · 局域网实时监控网页", bg=PAL["surface"], fg=PAL["lime"], font=(FONT_UI, 12, "bold")).pack()
        tk.Label(body, text="手机连接同一 Wi-Fi，扫码即可随时看收益、阶段与实时画面（只读安全）", bg=PAL["surface"], fg=PAL["fg_sub"], font=(FONT_UI, 8)).pack(pady=(3, 12))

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

    def _build_lan_status(self) -> Dict[str, Any]:
        with self._lan_lock:
            snap = self._latest_snap
            mem_events = list(self._recent_events[:15])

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
                outcome = "➖ 弃标(线索费)"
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
            val_obj = {
                "p10": round(v.quantiles["p10"]),
                "v_mean": round(v.v_mean),
                "p90": round(v.quantiles["p90"]),
                "b_star": int(b_star),
                "uncertainty": round(v.uncertainty_ratio, 3),
                "god_clue": bool(v.god_clue_active),
            }
        if snap and snap.bid_decision:
            bd = snap.bid_decision
            lbl = ACTION_LABELS.get(bd.action, (bd.action, "", ""))[0]
            hero_title = (
                f"{lbl} · {bd.recommended_bid:,} (上限 {bd.max_optimal_bid:,})"
                if bd.action in ("BID", "BAIT")
                else f"{lbl} (上限 {bd.max_optimal_bid:,})"
            )
            hero_reason = bd.reason
        elif snap and snap.clue_decision:
            cd = snap.clue_decision
            lbl = ACTION_LABELS.get(cd.action, (cd.action, "", ""))[0]
            hero_title = f"线索决策：{lbl}"
            hero_reason = cd.reason

        return {
            "running": bool(self.controller._running),
            "auto_click": bool(self.bot_cfg.auto_click_enabled),
            "auto_room_switch": bool(self.bot_cfg.auto_room_switch),
            "room": room,
            "bid_cap": int(self.bot_cfg.hard_max_bid_cap),
            "window_title": snap.window_title if (snap and snap.window_found) else "未锁定",
            "uptime_text": uptime_text,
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
            "curr_bid": snap.observation.current_highest_bid if (snap and snap.observation) else 0,
            "hero_title": hero_title,
            "hero_reason": hero_reason,
            "valuation": val_obj,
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
                outcome, tag = "➖ 弃标(线索费)", "loss"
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
        if items:
            ps = [x.price for x in items]
            self.var_cat_summary.set(f"命中 {len(items)} 件藏品  |  最低: {min(ps):,}  |  平均: {int(sum(ps)/len(ps)):,}  |  最高: {max(ps):,}")
        else:
            self.var_cat_summary.set("该组合在全图鉴中不存在（0件）！可直接排除不可能假设。")
        for it in items:
            self.tree.insert("", "end", values=(it.id, it.category, it.rarity, it.shape, it.tiles, f"{it.price:,}", f"{it.value_per_tile:,.0f}"))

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
