"""
Resolution-Independent UI Calibration & Interactive Drag-to-Calibrate Wizard
============================================================================
All ROIs and click targets are stored as normalized [0.0..1.0] coordinates relative
to the ZZZ game client rectangle, supporting 16:10 (2560x1600), 16:9 (1920x1080 /
2560x1440), and arbitrary windowed modes cleanly.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import tkinter as tk
from PIL import Image, ImageTk

_IS_MACOS = sys.platform == "darwin"
_CAL_FONT_UI = "PingFang SC" if _IS_MACOS else "Microsoft YaHei"
_CAL_FONT_MONO = "Menlo" if _IS_MACOS else "Consolas"


# Pixel-exact calibrated layout measured directly from live ZZZ 3.4 Cloud (2124x1188, 16:9)!
# All coordinates are normalized [0.0..1.0] so they scale seamlessly across 1080p/1440p/4K/windowed.
DEFAULT_REGIONS: Dict[str, Tuple[float, float, float, float]] = {
    # Top & Global HUD (single-line crisp ROIs for 50ms rec-only OCR!)
    "phase_banner":           (0.350, 0.022, 0.648, 0.088),  # 第X回合 14 线索购买 / 最终拍卖 22 出价阶段
    "balance_bar":            (0.810, 0.024, 0.892, 0.072),  # 右上角余额数字 01433170
    "ui_valuation_bar":       (0.240, 0.150, 0.525, 0.196),  # 参考估值数字行(加宽适配8位数上限如 1,014,500 ~ 16,658,000)
    "board_grid":             (0.1379, 0.2178, 0.5623, 0.8491),  # 精确 12列 × 10行 格子区(含外框自动对齐)

    # Right panel: 3 vertical clue cards (tight single-line text + single-line price + click button!)
    "clue_card_1":            (0.698, 0.236, 0.948, 0.280),  # 线索1 描述文字行(加宽至0.948防长句尾部数字截断!)
    "clue_card_2":            (0.698, 0.434, 0.948, 0.478),  # 线索2 描述文字行
    "clue_card_3":            (0.698, 0.632, 0.948, 0.676),  # 线索3 描述文字行
    "clue_lead_1":            (0.696, 0.318, 0.734, 0.358),  # 线索拍卖1 领先玩家徽标(纯红=1P自己)
    "clue_lead_2":            (0.696, 0.516, 0.734, 0.556),  # 线索拍卖2 领先玩家徽标(纯红=1P自己)
    "clue_lead_3":            (0.696, 0.714, 0.734, 0.754),  # 线索拍卖3 领先玩家徽标(纯红=1P自己)
    "clue_price_1":           (0.762, 0.356, 0.818, 0.402),  # 线索1 价格数字(完美避开硬币图标!)
    "clue_price_2":           (0.762, 0.554, 0.818, 0.600),  # 线索2 价格数字(完美避开硬币图标!)
    "clue_price_3":           (0.762, 0.752, 0.818, 0.798),  # 线索3 价格数字(完美避开硬币图标!)
    "clue_btn_1":             (0.818, 0.355, 0.930, 0.402),  # 线索1 购买/竞价按钮
    "clue_btn_2":             (0.818, 0.552, 0.930, 0.600),  # 线索2 购买/竞价按钮
    "clue_btn_3":             (0.818, 0.750, 0.930, 0.798),  # 线索3 购买/竞价按钮
    "clue_log_panel":         (0.698, 0.234, 0.948, 0.280),  # 公共线索展示单行文字(加宽至0.948防截断!)
    "player1_ready_badge":    (0.088, 0.145, 0.118, 0.197),  # 左侧1P头像右上角气泡(绿勾=已点继续!)
    "neutral_wake_pt":        (0.655, 0.155, 0.695, 0.185),  # 右侧面板顶部空白金属条(唤醒WebRTC零副作用!)

    # Right panel: Final Auction (最终拍卖 出价阶段)
    "bid_1st_row":            (0.785, 0.244, 0.896, 0.296),  # 第1名当前最高价数字(加宽适配富豪场8位数)
    "bid_1st_badge":          (0.896, 0.244, 0.928, 0.296),  # 第1名右侧角色标识(红色=自己!)
    "bid_2nd_row":            (0.785, 0.343, 0.896, 0.395),  # 第2名出价数字
    "bid_2nd_badge":          (0.896, 0.343, 0.928, 0.395),  # 第2名右侧角色标识
    "bid_3rd_row":            (0.785, 0.442, 0.896, 0.494),  # 第3名出价数字
    "bid_3rd_badge":          (0.896, 0.442, 0.928, 0.494),  # 第3名右侧角色标识
    "bid_4th_row":            (0.785, 0.541, 0.896, 0.593),  # 第4名出价数字
    "bid_4th_badge":          (0.896, 0.541, 0.928, 0.593),  # 第4名右侧角色标识
    "bid_staged_area":        (0.665, 0.622, 0.875, 0.668),  # 「我的出价: 80,000」
    "bid_minus_btn":          (0.605, 0.680, 0.715, 0.810),  # -20,000 按钮
    "bid_plus_small_btn":     (0.720, 0.698, 0.822, 0.752),  # +20,000 文字+点击区
    "bid_plus_big_btn":       (0.830, 0.698, 0.932, 0.752),  # +100,000 文字+点击区
    "bid_status_area":        (0.680, 0.828, 0.865, 0.876),  # 「可出价次数: 5」/「本轮已购0/1」
    "bid_min_btn":            (0.605, 0.885, 0.768, 0.962),  # 「最低出价」按钮
    "confirm_bid_btn":        (0.774, 0.885, 0.938, 0.962),  # 「确认出价」/「继续」按钮

    # Bottom bar, Settlement & Lobby
    "early_auction_btn":      (0.292, 0.900, 0.572, 0.972),  # 提前竞拍按钮+费用
    "settlement_header":      (0.415, 0.145, 0.585, 0.200),  # 结算弹窗顶部「BID LOST / WON」
    "settlement_winner_name": (0.215, 0.275, 0.370, 0.328),  # 结算弹窗左上获拍者昵称
    "settlement_box_val":     (0.220, 0.443, 0.320, 0.482),  # 结算弹窗「盲盒价值」数字行
    "settlement_winner_cost": (0.335, 0.443, 0.432, 0.482),  # 结算弹窗「获拍者花费」数字行
    "settlement_winner_prof": (0.255, 0.534, 0.400, 0.574),  # 结算弹窗「获拍者收益」红/绿数字行
    "settlement_p1_badge":    (0.228, 0.590, 0.256, 0.638),  # 结算弹窗左下第1格自身红人像标
    "settlement_p2_badge":    (0.298, 0.590, 0.326, 0.638),  # 结算弹窗左下第2格自身红人像标
    "settlement_p3_badge":    (0.369, 0.590, 0.397, 0.638),  # 结算弹窗左下第3格自身红人像标
    "settlement_p1_pill":     (0.228, 0.672, 0.284, 0.704),  # 结算弹窗左下第1格 1P/2P/3P/4P 色条
    "settlement_p2_pill":     (0.298, 0.672, 0.354, 0.704),  # 结算弹窗左下第2格 1P/2P/3P/4P 色条
    "settlement_p3_pill":     (0.369, 0.672, 0.425, 0.704),  # 结算弹窗左下第3格 1P/2P/3P/4P 色条
    "settlement_1p_profit":   (0.218, 0.702, 0.292, 0.742),  # 结算弹窗左下第1格玩家收益数字
    "settlement_2p_profit":   (0.289, 0.702, 0.363, 0.742),  # 结算弹窗左下第2格玩家收益数字
    "settlement_3p_profit":   (0.360, 0.702, 0.434, 0.742),  # 结算弹窗左下第3格玩家收益数字
    "settlement_next_btn":    (0.440, 0.790, 0.562, 0.845),  # 结算弹窗「下一步」按钮
    "settlement_skip_hint":   (0.445, 0.900, 0.555, 0.942),  # 结算动画底部「点击空白处继续」
    "warehouse_next_btn":     (0.506, 0.738, 0.650, 0.796),  # 获拍后「放入研究站仓库」弹窗右下「下一步」按钮
    "bid_alert_text":         (0.350, 0.455, 0.650, 0.515),  # 出价过低/提示弹窗中央文字「出价过低，请按最新价格重新出价」
    "bid_alert_confirm_btn":  (0.428, 0.556, 0.572, 0.604),  # 出价过低弹窗居中「✓ 确定」按钮
    "reward_modal_title":     (0.420, 0.360, 0.580, 0.422),  # 「获得」奖励弹窗顶部标题
    "reward_modal_confirm_btn":(0.428, 0.648, 0.572, 0.703), # 「获得」奖励弹窗居中「✓ 确认」按钮
    "lobby_task_btn":         (0.260, 0.928, 0.402, 0.980),  # 大厅底部「拍卖任务」(每周/赛季奖励)按钮
    "lobby_task_badge":       (0.282, 0.912, 0.308, 0.941),  # 「拍卖任务」图标右上角红色三角提示点(实测 x=0.288..0.301 y=0.916..0.937)
    "task_modal_title":       (0.238, 0.200, 0.340, 0.252),  # 「任务清单」弹窗左上标题
    "task_modal_row1_btn":    (0.670, 0.330, 0.746, 0.378),  # 「任务清单」第1行状态/领取按钮
    "task_modal_claim_all":   (0.640, 0.725, 0.752, 0.782),  # 「任务清单」右下「一键领取」按钮
    "task_modal_close_btn":   (0.706, 0.212, 0.753, 0.264),  # 「任务清单」右上「×」关闭按钮
    "lobby_public_btn":       (0.155, 0.300, 0.355, 0.780),  # 大厅「大众场」卡片
    "lobby_rising_btn":       (0.395, 0.300, 0.600, 0.780),  # 大厅「新贵场」卡片
    "lobby_high_btn":         (0.640, 0.300, 0.845, 0.780),  # 大厅「富豪场」卡片
    "match_ready_btn":        (0.848, 0.922, 0.962, 0.974),  # 大厅右下角「匹配」按钮
    "match_confirm_banner":   (0.410, 0.285, 0.590, 0.365),  # 「匹配成功」文字行
    "match_confirm_ready_btn":(0.508, 0.704, 0.648, 0.762),  # 匹配成功弹窗「准备」按钮
}

REGION_LABELS: Dict[str, str] = {
    "phase_banner":       "1. 顶部回合/阶段/倒计时条",
    "balance_bar":        "2. 右上角硬币余额",
    "ui_valuation_bar":   "3. 顶部「参考估值」条",
    "board_grid":         "4. 中央 12×10 盲盒藏品格子区",
    "clue_card_1":        "5. 右侧线索卡片 1（上）",
    "clue_card_2":        "6. 右侧线索卡片 2（中）",
    "clue_card_3":        "7. 右侧线索卡片 3（下）",
    "bid_1st_row":        "8. 最终拍卖第1名最高价行",
    "bid_plus_small_btn": "9. 小额加价按钮 (+20,000)",
    "bid_plus_big_btn":   "10. 大额加价按钮 (+100,000)",
    "bid_min_btn":        "11. 「最低出价」按钮",
    "confirm_bid_btn":    "12. 「确认出价 / 继续」按钮",
}


@dataclass
class CalibrationConfig:
    regions: Dict[str, Tuple[float, float, float, float]] = field(
        default_factory=lambda: dict(DEFAULT_REGIONS)
    )
    calibrated: bool = False
    screen_note: str = "default_preset"

    @classmethod
    def default_path(cls) -> str:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        return os.path.join(root, "data", "calibration.json")

    @classmethod
    def load(cls, path: Optional[str] = None) -> "CalibrationConfig":
        p = path or cls.default_path()
        if not os.path.exists(p):
            return cls()
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
        regs = dict(DEFAULT_REGIONS)
        for k, v in raw.get("regions", {}).items():
            if len(v) == 4:
                regs[k] = (float(v[0]), float(v[1]), float(v[2]), float(v[3]))
        return cls(
            regions=regs,
            calibrated=bool(raw.get("calibrated", False)),
            screen_note=str(raw.get("screen_note", "loaded")),
        )

    def save(self, path: Optional[str] = None) -> str:
        p = path or self.default_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, ensure_ascii=False, indent=2)
        return p

    def region_pixels(self, key: str, width: int, height: int) -> Tuple[int, int, int, int]:
        x1, y1, x2, y2 = self.regions[key]
        return (
            max(0, int(round(x1 * width))),
            max(0, int(round(y1 * height))),
            min(width, int(round(x2 * width))),
            min(height, int(round(y2 * height))),
        )

    def center_norm(self, key: str) -> Tuple[float, float]:
        x1, y1, x2, y2 = self.regions[key]
        return (0.5 * (x1 + x2), 0.5 * (y1 + y2))


class CalibrationWizard:
    """
    Interactive visual drag-to-calibrate tool.
    Displays a captured ZZZ game frame in a scaled window and lets the user drag boxes
    over any subset of UI regions, saving exact normalized coordinates to calibration.json.
    """

    def __init__(
        self,
        parent: tk.Misc,
        screenshot: Image.Image,
        config: CalibrationConfig,
        on_saved: Optional[Callable[[CalibrationConfig], None]] = None,
    ):
        self.parent = parent
        self.config = config
        self.on_saved = on_saved
        self.orig_w, self.orig_h = screenshot.size

        # Scale screenshot nicely to fit screen while keeping crisp accuracy
        max_w = min(1150.0, max(640.0, float(parent.winfo_screenwidth()) - 120.0))
        max_h = min(720.0, max(420.0, float(parent.winfo_screenheight()) - 160.0))
        self.scale = min(max_w / max(1, self.orig_w), max_h / max(1, self.orig_h), 1.0)
        self.disp_w = int(round(self.orig_w * self.scale))
        self.disp_h = int(round(self.orig_h * self.scale))
        self.disp_img = screenshot.resize((self.disp_w, self.disp_h), Image.LANCZOS)

        self.keys = list(REGION_LABELS.keys())
        self.current_idx = 0
        self.drag_start: Optional[Tuple[int, int]] = None
        self.temp_rect_id: Optional[int] = None

        self.win = tk.Toplevel(parent)
        self.win.title("绝区零 拍卖大亨 — 可视化 UI 框选校准")
        self.win.configure(bg="#111827")
        self.win.attributes("-topmost", True)
        if _IS_MACOS:
            try:
                from .mac_driver import apply_macos_dark_titlebar
                apply_macos_dark_titlebar(self.win)
            except Exception:
                pass

        top_bar = tk.Frame(self.win, bg="#1F2937", padx=10, pady=8)
        top_bar.pack(fill="x")
        self.prompt_var = tk.StringVar()
        tk.Label(
            top_bar, textvariable=self.prompt_var, fg="#FBBF24", bg="#1F2937",
            font=(_CAL_FONT_UI, 12 if _IS_MACOS else 11, "bold"),
        ).pack(side="left")

        btn_frame = tk.Frame(top_bar, bg="#1F2937")
        btn_frame.pack(side="right")

        def _make_flat_btn(label: str, cmd: Callable[[], None], bg: str, hover: str) -> tk.Label:
            # Native tk.Button ignores bg/fg on macOS Aqua; Label provides consistent dark styling.
            b = tk.Label(
                btn_frame, text=label, bg=bg, fg="#FFFFFF",
                font=(_CAL_FONT_UI, 11 if _IS_MACOS else 9, "bold"),
                padx=12, pady=5, cursor="hand2",
            )
            b.bind("<Button-1>", lambda _e: cmd())
            b.bind("<Enter>", lambda _e: b.configure(bg=hover))
            b.bind("<Leave>", lambda _e: b.configure(bg=bg))
            return b

        _make_flat_btn("跳过此项", self._skip, "#374151", "#4B5563").pack(side="left", padx=4)
        _make_flat_btn("保存并完成", self._save_and_close, "#10B981", "#059669").pack(side="left", padx=4)

        self.canvas = tk.Canvas(self.win, width=self.disp_w, height=self.disp_h, highlightthickness=0, cursor="cross")
        self.canvas.pack(padx=8, pady=8)
        self._tk_img = ImageTk.PhotoImage(self.disp_img)
        self.canvas.create_image(0, 0, anchor="nw", image=self._tk_img)

        self.canvas.bind("<ButtonPress-1>", self._on_down)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_up)

        self._redraw_boxes()
        self._update_prompt()

    def _update_prompt(self) -> None:
        if self.current_idx < len(self.keys):
            k = self.keys[self.current_idx]
            self.prompt_var.set(f"请用鼠标拖拽框选：{REGION_LABELS[k]}  ({self.current_idx+1}/{len(self.keys)})")
        else:
            self.prompt_var.set("全部 12 项校准完毕！点击右侧「保存并完成」生效。")

    def _redraw_boxes(self) -> None:
        self.canvas.delete("saved_box")
        for idx, k in enumerate(self.keys):
            x1, y1, x2, y2 = self.config.regions[k]
            color = "#FBBF24" if idx == self.current_idx else "#34D399"
            self.canvas.create_rectangle(
                x1 * self.disp_w, y1 * self.disp_h, x2 * self.disp_w, y2 * self.disp_h,
                outline=color, width=2, tags="saved_box",
            )
            self.canvas.create_text(
                x1 * self.disp_w + 4, y1 * self.disp_h + 4,
                text=str(idx + 1), anchor="nw", fill=color, font=(_CAL_FONT_MONO, 11 if _IS_MACOS else 10, "bold"), tags="saved_box",
            )

    def _on_down(self, ev) -> None:
        if self.current_idx >= len(self.keys):
            return
        self.drag_start = (ev.x, ev.y)
        if self.temp_rect_id:
            self.canvas.delete(self.temp_rect_id)
        self.temp_rect_id = self.canvas.create_rectangle(ev.x, ev.y, ev.x, ev.y, outline="#EF4444", width=2)

    def _on_drag(self, ev) -> None:
        if self.drag_start and self.temp_rect_id:
            self.canvas.coords(self.temp_rect_id, self.drag_start[0], self.drag_start[1], ev.x, ev.y)

    def _on_up(self, ev) -> None:
        if not self.drag_start or self.current_idx >= len(self.keys):
            return
        x0, y0 = self.drag_start
        x1, x2 = sorted([max(0, min(self.disp_w, x0)), max(0, min(self.disp_w, ev.x))])
        y1, y2 = sorted([max(0, min(self.disp_h, y0)), max(0, min(self.disp_h, ev.y))])
        if (x2 - x1) >= 8 and (y2 - y1) >= 8:
            key = self.keys[self.current_idx]
            self.config.regions[key] = (
                round(x1 / self.disp_w, 4),
                round(y1 / self.disp_h, 4),
                round(x2 / self.disp_w, 4),
                round(y2 / self.disp_h, 4),
            )
            self.config.calibrated = True
            self.config.screen_note = f"{self.orig_w}x{self.orig_h}"
            self.current_idx += 1
        if self.temp_rect_id:
            self.canvas.delete(self.temp_rect_id)
            self.temp_rect_id = None
        self.drag_start = None
        self._redraw_boxes()
        self._update_prompt()

    def _skip(self) -> None:
        if self.current_idx < len(self.keys):
            self.current_idx += 1
            self._redraw_boxes()
            self._update_prompt()

    def _save_and_close(self) -> None:
        self.config.save()
        if self.on_saved:
            self.on_saved(self.config)
        self.win.destroy()
