# PHAETHON // 绝区零 3.4「迷宫诡域：拍卖大亨」贝叶斯决策模型 & 全自动战术终端

> 基于 **341 件完整图鉴数据库**、**贝叶斯约束粒子估值**、**1.25× 超价返还非对称博弈策略** 与 **亚秒级离线 OCR + 云·绝区零防吞点击驱动** 打造的智能辅助与全自动托管桌面终端。

![实时战况终端预览](docs/assets/ui_live_cockpit.png)

![历史战绩与收益曲线预览](docs/assets/ui_match_history.png)

---

## 核心特性

### 1. 完整的 341 件图鉴知识库与隐藏规律
- 收录全部 **341 件藏品**（品类、品质 `Z/S/A/B/C`、占格 `1×1` ~ `4×3`、价格、单格价值、裁剪图标模板）：
  - 结构化数据：`data/catalog.json` / `data/catalog.csv` / `data/icons/item_001.png` ~ `item_341.png`
  - 多维 Excel 图鉴：`output/绝区零_拍卖大亨_藏品图鉴.xlsx`（含嵌入缩略图与 5 张推演速查表）
  - 规则与隐藏机制手册：`docs/auction_tycoon_rules_and_hidden_mechanics.md`
- 内置全图鉴结构铁律（`3×4 / 4×3` 必为 Z/S、`3×3` 与工业物资零 Z 级、音像文件独揽 400 万头奖、精准识别 20 万「Z 级刺客」）。

### 2. 贝叶斯粒子估值 & 博弈最优出价引擎 (`src/model/`)
- **向量化粒子估值 (`valuation.py`)**：融合盘面 12×10 颜色/轮廓/虚线排除与全部中文线索（神级线索「单格均价」、品质总占格/总数/总价值、品类均值/总价、本场最高品质上限等），15ms 产出完整后验分布、P10/P50/P90 分位数、400w 头奖概率与 Z 刺客风险。
- **精确 1.25× 非对称超价返还模型 (`bidding_policy.py`)**：严格求解 $\mathbb{E}[V - B] - 0.25\,\mathbb{E}[\max(0, B - V)] \ge M$ 得出最优止损上限 $B^*$，自动决定跟价、钓鱼试探、保留 5 次出价弹药末秒压哨，或在对手溢价时果断弃标吃 25% 分红。
- **信息价值 (VoI) 线索策略 (`clue_strategy.py`)**：自动选购高性价比个人线索，严格遵守「线索拍卖 3 选 1 领先规则」，被顶价自动重估续拍或切标，坚决避开低价值陷阱线索。
- **100 局四人策略回测 (`simulator.py`)**：在大众场 / 新贵场 / 富豪场三个场次均稳居第一且为正期望收益。

### 3. 极速视觉识别 & 云·绝区零全流程自动托管 (`src/automation/`)
- **亚秒级识图 (`vision.py`)**：`0.7ms` 像素快检识别「匹配成功 / 准备」、「BID WON / BID LOST 结算」、「获拍后研究站仓库转化弹窗」、「大厅黄框场次」、「1P 绿勾准备态」与「1P 红色领先徽标」；搭配 `RapidOCR` 单行 `rec-only` 引擎（50ms/行），整帧延迟 < 350ms。
- **云游戏防吞点击驱动 (`win32_driver.py`)**：纯 `ctypes` 64 位 Win32 `SendInput`，针对 **云·绝区零 (`Zenless Zone Zero Cloud.exe`)** WebRTC 画布与混合 DPI 双屏做专项适配（进程 PID 级焦点判断防打断画布 + 幂等双点 / 非幂等先唤醒再单点）。
- **全流程自动闭环 (`bot_controller.py`)**：大厅自动确认目标场次 → 匹配 → 秒点准备 → 线索购买/继续 → 公共线索解析/继续 → 线索拍卖动态竞价 → 最终拍卖精准单次出价（含 45ms 出价前熔断保护）→ 跳过开盒动画 + 战绩入库 → 仓库转化自动点「下一步」→ 自动续局。

### 4. PHAETHON v2.0 暗黑战术终端 (`src/app/hud_app.py`)
- 新艾利都暗黑曜石 + 荧光酸绿视觉主题，支持原生 Windows 11 暗色标题栏。
- **实时战况**：4 张核心 KPI 卡片、7 阶段流程进度条、可视化贝叶斯估值分布条 & 风险雷达、迷你累计收益曲线。
- **战绩统计**：累计收益曲线 + 单局盈亏柱状图、彩色对局明细战报（获拍盈利 / 弃标吃返还 / 盲盒真值 / 模型估价误差）、一键导出 CSV。
- **手动推演 & 341 图鉴**：无需挂机也可随时输入中文简写线索 20ms 推演，或筛选 341 全图鉴并一键运行 40 局回测。

---

## 快速开始

### 环境要求
- Windows 10 / 11 **或** macOS（Apple Silicon / Intel，支持 App Store 版 **云·绝区零 `CloudGame.app`**、PlayCover 与浏览器云游戏）
- Python 3.10+（推荐 Python 3.11，含 `tkinter`）
- 支持 **云·绝区零 (`Zenless Zone Zero Cloud.exe` / `CloudGame.app`)** 及本地绝区零 PC 端（默认 16:9 归一化坐标自适应缩放；macOS iPad 版如为 16:10 可直接使用内置 `UI 校准`）

### macOS 一键安装与启动
```bash
git clone https://github.com/Terry1238832/zzz-auction-bot.git
cd zzz-auction-bot
chmod +x scripts/install_macos_app.sh start_bot_mac.command start_bot_supervisor_mac.command
./scripts/install_macos_app.sh
```
- 安装完成后可直接从 `/Applications/ZZZ Auction Bot.app`（显示名：**绝区零拍卖助手**）或 Spotlight 启动，也可双击 `start_bot_mac.command`（挂机守护：`start_bot_supervisor_mac.command`）。
- 首次全自动托管需在 macOS「系统设置 → 隐私与安全性」中授予 **屏幕录制**（用于离线 OCR 识图）与 **辅助功能**（用于 `CGEvent` 防吞点击），可在终端右上角直接点击状态徽标一键跳转授权。
- 笔记本默认媒体键模式下可使用 `Fn+F8` / `Fn+F9` 暂停恢复、`Fn+F10` 急停。
- 环境自检：`.venv/bin/python main.py --check`

### Windows 安装与启动
#### 1. 安装依赖
```powershell
git clone https://github.com/Terry1238832/zzz-auction-bot.git
cd zzz-auction-bot
pip install -r requirements.txt
```

### 2. 启动终端
- **全自动托管（推荐）**：右键以管理员身份运行 `start_bot_admin.bat`（或直接双击触发 UAC 提权）。
- **仅看辅助 / 手动计算器**：直接运行 `start_bot.bat` 或 `python main.py`。

### 3. 快捷键
- `F8` / `F9`：随时暂停 / 恢复自动键鼠操控
- `F10`：紧急停止托管循环

### 4. 命令行回测 & 单元测试
```powershell
# 运行三场次四人完整回测
python main.py --backtest --matches 80

# 运行全部单元测试
python -m pytest tests/test_model.py -v --rootdir=. -p no:hypothesis -p no:typeguard
```

---

## 项目结构

```text
zzz-auction-bot/
├── main.py                              # 程序入口（GUI / 回测 / 自检）
├── start_bot.bat                        # 普通模式一键启动
├── start_bot_admin.bat                  # 管理员模式一键启动（推荐）
├── requirements.txt                     # Python 依赖列表
├── data/
│   ├── catalog.json / catalog.csv       # 341 件藏品完整数据库
│   ├── calibration.json                 # 16:9 像素级归一化 UI 坐标配置
│   └── icons/                           # 341 张藏品图标模板
├── docs/
│   ├── auction_tycoon_rules_and_hidden_mechanics.md  # 规则与隐藏机制完全手册
│   └── assets/                          # 终端预览截图
├── output/
│   └── 绝区零_拍卖大亨_藏品图鉴.xlsx      # 含缩略图的多维图鉴 Excel
├── src/
│   ├── model/                           # 贝叶斯估值、博弈出价、线索 VoI、回测仿真
│   ├── automation/                      # Win32 驱动、极速 OCR 视觉、全自动状态机
│   └── app/hud_app.py                   # PHAETHON v2.0 战术终端界面
└── tests/test_model.py                  # 核心模型单元测试（7/7）
```

---

## 免责声明

本项目仅供《绝区零》小游戏「拍卖大亨」的数学建模、博弈论研究与个人学习交流使用，未修改任何游戏内存或网络封包，所有交互均基于标准屏幕截图与 Windows 输入接口。请合理使用并遵守游戏用户协议。
