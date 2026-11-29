"""
bot.py — 阿超钓鱼自动脚本 v4（纯时序驱动）

设计原则（按用户要求）：
    动作全部由固定节拍驱动，不每帧读图。
    读图只出现在三个点：
        1) 缓慢点击阶段的定时微调（默认每 1000ms 一次）
        2) 斩杀 QTE（只在微调那次读图里顺带判断）
        3) 结算 / 待机 / 鱼饵耗尽（每轮首尾各一次）

对外暴露的四个时序参数（见 DEFAULT_TIMING，可用 -c config.json 或命令行覆盖）：
    cast_to_lift_ms   抛竿后多少毫秒点提竿
    lift_to_hold_ms   提竿后多少毫秒开始长按收线
    hold_ms           长按收线多少毫秒（把力度条顶到阈值线）
    click_per_sec     到竖线后每秒点击几次（缓慢点击）
    adjust_every_ms   缓慢点击阶段每隔多少毫秒读一次图微调

实测数据（2026-11-28 真机）：
    抛竿（上滑）后约 5.7s 出现提竿窗口（竖条 + 提竿钮），窗口约 4s
    提竿钮 / 收线钮 同在右下，约 (1320,722) / (1356,700)
    力度条 x458-1102，阈值竖线 x≈970（上方 ▼），满到 1102 = 拖线
    按住 motionevent 约 +220px/s，松手约 -123px/s
"""
import json
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mumu import MuMu, AdbError, tpl_root
import license


# ---------- 配置加载（exe 同目录 config.json，用户可编辑） ----------
def config_path():
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(sys.executable), "config.json")
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json")


_DEFAULT_JSON = r"""
{
    "timing": {
        "cast_to_lift_ms": 6200,
        "lift_to_hold_ms": 800,
        "hold_ms": 2750,
        "adjust_every_ms": 650,
        "cast_verify_ms": 1200,
        "settle_timeout_s": 30
    },
    "freq": {
        "swing_period_ms": 300,
        "click_per_sec": 5.0,
        "cps_fast": 8.0,
        "cps_slow": 1.5,
        "click_ms": 80,
        "swing_ms": 80,
        "swing_dx": 150,
        "reel_swipe_ms": 300
    },
    "comp": {
        "gap_s": 0.13,
        "px_per_click": 41,
        "settle_s": 0.4,
        "aim_offset": 60,
        "band_lo": 20,
        "band_hi": 35,
        "enabled": true
    },
    "taps": {
        "lift": [
            1320,
            722
        ],
        "reel": [
            1356,
            700
        ],
        "again": [
            1130,
            754
        ],
        "cast_tap": [
            1350,
            679
        ],
        "bait_icon": [
            1103,
            740
        ],
        "swing_center": [
            297,
            661
        ]
    },
    "swipes": {
        "cast": [
            1344,
            760,
            1344,
            360,
            260
        ],
        "reel_big": [
            1356,
            760,
            1356,
            400,
            260
        ],
        "reel": [
            1356,
            720,
            1356,
            650,
            50
        ]
    },
    "bar": {
        "thr_line": 970,
        "x0": 458,
        "x1": 1102,
        "y0": 70,
        "y1": 104,
        "mid0": 78,
        "mid1": 98,
        "safe_max": 1085,
        "grow": 264
    },
    "thr": {
        "tpl": 0.72,
        "arrow": 0.7,
        "panel_cream": 0.18
    },
    "input_mode": "adb"
}
"""


def default_config():
    """打包进 exe 的默认参数。直接内嵌 config.json 的内容，
    避免出现「代码里一份、配置文件一份」导致打包后参数不对。"""
    import copy
    return copy.deepcopy(json.loads(_DEFAULT_JSON))


def load_config(path=None):
    """深度合并：文件里缺的键用默认值补齐，坏值不炸。"""
    cfg = default_config()
    p = path or config_path()
    if p and os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                user = json.load(f)
            for sec, val in user.items():
                if sec.startswith("_"):
                    continue
                if isinstance(val, dict) and isinstance(cfg.get(sec), dict):
                    cfg[sec].update(val)
                else:
                    cfg[sec] = val          # 顶层标量键（如 input_mode）也要收
        except Exception:
            pass
    return cfg


def apply_config(cfg):
    """把配置写进模块级常量，供所有方法使用。"""
    g = globals()
    t, f, c = cfg["timing"], cfg["freq"], cfg["comp"]
    taps, sw, bar, thr = cfg["taps"], cfg["swipes"], cfg["bar"], cfg["thr"]

    g["DEFAULT_TIMING"] = {
        "cast_to_lift_ms": int(t["cast_to_lift_ms"]),
        "lift_to_hold_ms": int(t["lift_to_hold_ms"]),
        "hold_ms": int(t["hold_ms"]),
        "adjust_every_ms": int(t["adjust_every_ms"]),
    }
    g["CAST_VERIFY_S"] = float(t["cast_verify_ms"]) / 1000.0
    g["SETTLE_TIMEOUT"] = float(t["settle_timeout_s"])

    g["SWING_PERIOD_MS"] = int(f["swing_period_ms"])
    g["REEL_SWIPE_MS"] = int(f.get("reel_swipe_ms", 100))
    g["CLICK_CPS"] = float(f["click_per_sec"])
    g["CPS_FAST"] = float(f["cps_fast"])
    g["CPS_SLOW"] = float(f["cps_slow"])
    g["CLICK_MS"] = int(f["click_ms"])
    g["SWING_MS"] = int(f["swing_ms"])
    g["SWING_DX"] = int(f["swing_dx"])

    g["COMP_ENABLED"] = bool(c.get("enabled", True))
    g["COMP_GAP_S"] = float(c["gap_s"])
    g["PX_PER_CLICK"] = float(c["px_per_click"])
    g["CATCHUP_SETTLE_S"] = float(c["settle_s"])
    g["AIM_OFFSET"] = int(c["aim_offset"])
    g["BAND_LO_OFF"] = int(c["band_lo"])
    g["BAND_HI_OFF"] = int(c["band_hi"])

    g["PT_LIFT"] = tuple(taps["lift"])
    g["PT_REEL"] = tuple(taps["reel"])
    g["PT_AGAIN"] = tuple(taps["again"])
    g["PT_CAST_TAP"] = tuple(taps["cast_tap"])
    g["BAIT_ICON"] = tuple(taps["bait_icon"])
    g["SWING_CENTER"] = tuple(taps["swing_center"])

    g["SWIPE_CAST"] = tuple(sw["cast"])
    g["SWIPE_REEL"] = tuple(sw.get("reel", [1356, 720, 1356, 560, 200]))
    g["SWIPE_REEL_BIG"] = tuple(sw["reel_big"])

    g["THR_LINE"] = int(bar["thr_line"])
    g["SAFE_MAX"] = int(bar["safe_max"])
    g["GROW"] = float(bar["grow"])

    g["TPL_THR"] = float(thr["tpl"])
    g["ARROW_THR"] = float(thr["arrow"])
    g["PANEL_CREAM_THR"] = float(thr["panel_cream"])


# ---------- 对外暴露的时序参数 ----------
DEFAULT_TIMING = {
    "cast_to_lift_ms": 6200,    # 抛竿后多久点提竿
    "lift_to_hold_ms": 800,     # 提竿后多久开始长按收线
    "hold_ms": 1500,            # 长按收线时长（顶到竖线）
    "click_per_sec": 6.0,       # 竖线处每秒点击次数（基准频率）
    "adjust_every_ms": 650,    # 收线阶段读图间隔（只用于调频率/检斩杀/检箭头）
}

# ---------- 坐标（设备 1600x900） ----------
SWIPE_CAST = (1344, 760, 1344, 360, 260)   # 抛竿 = 上滑
PT_LIFT = (1320, 722)                      # 提竿
PT_REEL = (1356, 700)                      # 收线（长按/点击同点）
PT_AGAIN = (1130, 754)                     # 结算「再钓一次」
PT_CAST_TAP = (1328, 691)                  # 「开始钓鱼」按钮中心（点击式）
BAIT_ICON = (1103, 740)                    # 待机时鱼饵大图标（点它开鱼饵面板）

# 摆杆（收线过程中左下角方向盘）：左滑 / 右滑 一直交替，不设间隔、不读图
SWING_CENTER = (297, 661)
SWING_DX = 150                             # 从中心向左/右滑出距离
SWING_MS = 80                              # 单次滑动时长（再快会触发 adb 注入限流）

# 收线阶段总时长（纯时序，到点就进等结算）
REEL_TOTAL_MS = 110000  # 收线上限 110 秒（游戏单场上限）

# 收线 = 上滑（上滑本身就覆盖了「爆发」进阶，不再需要读图判断箭头）
SWIPE_REEL = (1356, 720, 1356, 650, 50)    # 收线上滑：极短极快，为了上高频
SWIPE_REEL_BIG = (1356, 760, 1356, 400, 260)   # 备用的更长上滑

# 鱼饵面板「使用」按钮：固定点第一行。
# 关键机制：用光的鱼饵会被游戏整行移除，能用的永远排在最上面。
PANEL_USE = [(983, 235)]

# ---------- 内部实现常量 ----------
LIFT_TAPS = 3            # 到点后连点几次提竿（跨越约 0.4s，抵掉加载抖动）
LIFT_TAP_GAP = 0.18
CLICK_MS = 80            # 「缓慢点击」每次按住时长
MAX_REEL_MS = 60000      # 收线阶段最长时长，超过就放弃等结算
SETTLE_TIMEOUT = 45.0    # 等结算超时

BAR_X0, BAR_X1 = 458, 1102
BAR_Y0, BAR_Y1 = 70, 104
BAR_MID0, BAR_MID1 = 78, 98
THR_LINE = 970           # 阈值竖线
SAFE_MAX = 1085
GROW = 264.0             # px/s（实测：443ms 长按涨 99px）
ARMBAR_LO = 620          # 条跌破这里才算异常
SWING_PERIOD_MS = 200    # 摆杆间隔（独立节奏，一直摆）
REEL_SWIPE_MS = 100      # 收线上滑间隔（独立节奏，小幅补充）
CLICK_BURST = 1          # 单发即可（press 仅 57ms），批量会让频率设置失效
LOW_CPS = 0.35           # 降速后的保底点击：0.8/s×43px=34px/s 仍压不住，降到 0.35 (≈15px/s)
CLICK_CPS = 3.0          # 点击频率（独立节奏，与摆杆无关）
CPS_FAST = 5.0           # 条偏低 → 点击加密
CPS_SLOW = 2.0           # 条偏高 → 放疏
CATCHUP_SETTLE_S = 1.2   # 补偿后冷却：0.75s 时条还未稳定，会连补两次直接爆条
COMP_ENABLED = True      # 是否启用掉线补偿（关掉=纯对抗衰减）
COMP_GAP_S = 0.13        # 补偿点击间隔
CPS_MIN = 0.6            # 频率下限（条偏高时减到这里）

TPL_THR = 0.72
ARROW_THR = 0.70         # 爆发箭头模板阈值
SCREEN = (1600, 900)
PX_PER_CLICK = 41.0      # 一次点按涨多少 px（补偿用）
AIM_OFFSET = 40          # 补偿目标 = 竖线 + 这个值
BAND_LO_OFF = 20         # 条 < 竖线-此值 → 触发补偿（950 就补）
BAND_HI_OFF = 80         # 条 > 竖线+此值 → 判定过高
BAND_HI_ON = 35          # 条 > 竖线+此值(1005) 就降速：爆线约 1045，惯性要吃 40px
START_OVER = 12          # 开局目标 = 竖线+此值（稍微过一点，落在小格内）
SHOT_DELAY_LOSS = 20     # 截图 179ms 期间衰减的量，读到的值要加回这个才是峰值
CAST_VERIFY_S = 1.2      # 抛竿后多久校验是否生效


def catchup_clicks(fill, target, px_per_click=None, decay_per_s=123.0, delay_s=1.0):
    """掉出竖线后要补几次【上滑】。
    要补的量 = 离目标的距离 + 读图延迟期间条自己掉掉的部分。
    条每秒自掉约 123px（实测）；一次点按约涨 41px（实测）。
    补偿与主频率点按叠加运行，幅度要收着，否则叠加过补爆条。
    """
    px = px_per_click if px_per_click else PX_PER_CLICK
    deficit = (target - fill) + decay_per_s * delay_s
    return int(max(1, min(12, round(deficit / max(1.0, px)))))


def find_use_button(img):
    """在鱼饵面板里找第一个真正可点的「使用」按钮。
    关键：第一行往往是「使用中」（当前已选中），它只有文字没有金色填充块
          —— 面积约 2300、宽约 95；真「使用」按钮是整块金色，面积约 10400、宽 170。
    所以按面积 + 宽度过滤，跳过「使用中」。
    """
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (8, 110, 140), (38, 255, 255))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    n, lab, st, ct = cv2.connectedComponentsWithStats(m, 8)
    cands = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a > 5000 and 140 < w < 250 and 40 < h < 100 and 950 < ct[i][0] < 1250:
            cands.append((int(ct[i][1]), int(ct[i][0])))
    cands.sort()                      # 按 y 从小到大 = 从上到下
    return (cands[0][1], cands[0][0]) if cands else None


# ============================================================
# VisionWorker — 后台线程持续截图+识别
#
# 主线程不再自己 shot() 然后干等 200ms，而是从这里取最新结果。
# 截图期间主线程可以继续排点击命令，逻辑上不被阻塞。
# 注意：adb 是单通道，截图仍占用通道带宽，这里解决的是"主线程空等"。
# ============================================================
import threading


class VisionWorker(threading.Thread):
    def __init__(self, bot, interval_ms=650):
        super().__init__(daemon=True)
        self.bot = bot
        self.interval = max(0.15, interval_ms / 1000.0)
        self.latest = None
        self.running = True
        self.count = 0

    def run(self):
        while self.running:
            try:
                img = self.bot.shot()
                fill = bar_state(img)
                self.latest = (fill, img, time.perf_counter())
                self.count += 1
            except Exception:
                pass
            time.sleep(self.interval)

    def stop(self):
        self.running = False


def cream_ratio(img):
    """鱼饵面板是米色大矩形，用它的占比判断面板开/关。
    实测：待机 0.085~0.099，面板打开 0.232。"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (15, 15, 140), (40, 95, 255))
    m[:80, :] = 0
    return m.mean() / 255.0


PANEL_CREAM_THR = 0.18   # 米色占比超过这个值 = 鱼饵面板打开（战斗帧实测 ≤0.159）


def bar_state(img):
    """读顶部收线力度条填充右边缘 x。没有条返回 None。"""
    # 鱼饵面板打开时画面被米色覆盖，会被误判成力度条 → 直接排除
    if cream_ratio(img) > PANEL_CREAM_THR:
        return None
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    V = hsv[:, :, 2].astype(int)
    S = hsv[:, :, 1].astype(int)
    core = V[BAR_Y0:BAR_Y1, BAR_X0:BAR_X1]
    if (core < 145).mean() < 0.20:
        return None
    rv = np.median(V[BAR_MID0:BAR_MID1, BAR_X0:BAR_X1], axis=0)
    rs = np.median(S[BAR_MID0:BAR_MID1, BAR_X0:BAR_X1], axis=0)
    idx = np.where((rv > 150) & (rs > 85))[0]
    return int(idx.max() + BAR_X0) if len(idx) >= 10 else BAR_X0


class StopBot(Exception):
    pass


class FishingBot:
    def __init__(self, logger=print, dry=False, timing=None, config=None):
        cfg_in = config if config else load_config()
        apply_config(cfg_in)
        self.m = MuMu()
        self.log = logger
        self.dry = dry
        self.t = dict(DEFAULT_TIMING)
        if timing:
            self.t.update(timing)
        self.tpl = {}
        for name in ("cast", "start2", "start3", "again"):
            p = os.path.join(tpl_root(), f"{name}.png")
            img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
            if img is None:
                raise FileNotFoundError(f"缺模板 {p}")
            self.tpl[name] = img
        self.cycles = 0
        self.actions = 0
        self.max_cycles = 10
        self.running = True
        self._last_bgr = None
        # 爆发「向上箭头」模板：只有它出现才上滑（实测上滑不加力，只能当进阶触发）
        self.arrow_tpl = None
        ap = os.path.join(tpl_root(), "arrow.png")
        if os.path.exists(ap):
            a = cv2.imread(ap, cv2.IMREAD_GRAYSCALE)
            if a is not None:
                self.arrow_tpl = a
        self.m.wake()

    # ---------- 基础动作 ----------
    def shot(self):
        img = self.m.shot()
        h, w = img.shape[:2]
        if (w, h) != SCREEN:
            raise StopBot(f"画面 {w}x{h} ≠ 1600x900，坐标体系已变（可能切到竖屏界面）")
        self._last_bgr = img
        return img

    def tap(self, pt, ms=50):
        self.actions += 1
        if self.dry:
            return
        self.m.press(pt[0], pt[1], int(ms))

    def hold(self, ms):
        """按住收线 ms。必须走 motionevent（input swipe 原地按住游戏不认）。"""
        self.actions += 1
        if self.dry:
            return
        self.m.press(PT_REEL[0], PT_REEL[1], int(ms))

    def cast(self):
        self.actions += 1
        if self.dry:
            return
        self.m.swipe(*SWIPE_CAST)

    def score(self, gray, name):
        t = self.tpl[name]
        if gray.shape[0] < t.shape[0] or gray.shape[1] < t.shape[1]:
            return 0.0
        return float(cv2.matchTemplate(gray, t, cv2.TM_CCOEFF_NORMED).max())

    def is_settle(self, img):
        return self.score(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), "again") >= TPL_THR

    def is_idle(self, img):
        """待机：两个钓点各有不同按钮 —— 老钓点「抛竿」，孟渚泽「开始钓鱼」"""
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return max(self.score(g, "cast"), self.score(g, "start2"),
                   self.score(g, "start3")) >= TPL_THR

    def close_panel(self):
        """关闭鱼饵面板。实测：点鱼饵大图标、BACK 键都关不掉，
        唯一入口是点一个能用的「使用」按钮（读图定位，跳过「使用中」）。"""
        img = self.shot()
        pt = find_use_button(img)
        if pt is not None:
            self.tap(pt, 60)
            time.sleep(1.5)
            if cream_ratio(self.shot()) < PANEL_CREAM_THR:
                return True
        # 没有可用「使用」按钮（鱼饵耗尽）时，点面板外的空白也能关掉
        for blank in ((150, 450), (1500, 450), (800, 860)):
            self.log(f"    → 点面板外空白 {blank} 关闭")
            self.tap(blank, 50)
            time.sleep(1.0)
            if cream_ratio(self.shot()) < PANEL_CREAM_THR:
                return True
        return False

    # ---------- 换鱼饵 ----------
    def change_bait(self):
        """鱼饵耗尽时换饵：点鱼饵大图标开面板 → 从第 1 行起试「使用」。
        用光的那一行会被游戏整行移除，所以按行序试、用“面板是否关闭”做结果校验。"""
        self.log("    → 打开鱼饵面板")
        self.tap(BAIT_ICON, 60)
        time.sleep(1.4)
        img = self.shot()
        if cream_ratio(img) < 0.18:
            self.log("    ! 面板未打开，再点一次")
            self.tap(BAIT_ICON, 60)
            time.sleep(1.5)
            img = self.shot()
            if cream_ratio(img) < 0.18:
                self.log("    ✗ 鱼饵面板打不开")
                return False

        img = self.shot()
        pt = find_use_button(img)
        if pt is None:
            self.log("    ✗ 面板里找不到可用的「使用」按钮 → 真的没有鱼饵了")
            return False
        self.log(f"    → 点「使用」{pt}（读图定位，已跳过「使用中」）")
        self.tap(pt, 60)
        time.sleep(1.6)
        img = self.shot()
        if cream_ratio(img) < PANEL_CREAM_THR:
            self.log("    ✓ 换饵成功")
            return True
        # 再试一次
        pt2 = find_use_button(img)
        if pt2 and pt2 != pt:
            self.log(f"    → 再点「使用」{pt2}")
            self.tap(pt2, 60)
            time.sleep(1.6)
            if cream_ratio(self.shot()) < PANEL_CREAM_THR:
                self.log("    ✓ 换饵成功（第二次）")
                return True
        self.log("    ✗ 换饵失败，面板关不掉")
        return False

    # ---------- 单轮：纯时序 ----------
    def one_cycle(self):
        t = self.t
        t0 = time.perf_counter()

        # --- 1. 抛竿：先上滑，无效再点击（两种钓点按钮操作不同）---
        casted = False
        t_cast = time.perf_counter()
        for kind in ("上滑", "点击", "上滑"):
            t_cast = time.perf_counter()
            self.log(f"  ↑ 抛竿（{kind}）")
            if kind == "上滑":
                self.cast()
            else:
                self.tap(PT_CAST_TAP, 60)
            time.sleep(CAST_VERIFY_S)
            img = self.shot()
            if cream_ratio(img) > PANEL_CREAM_THR:
                # 点到了鱼饵图标，面板被打开 → 先关掉再重来
                self.log("  ! 误触开了鱼饵面板 → 关掉重试")
                self.close_panel()
                continue
            if not self.is_idle(img):
                casted = True
                self.log(f"  ✓ {kind}生效")
                break
            self.log(f"  ! {kind}无效（按钮还在）")

        if not casted:
            self.log("  ! 上滑和点击都无效 → 判定鱼饵耗尽")
            if self.change_bait():
                t_cast = time.perf_counter()
                self.cast()
                time.sleep(CAST_VERIFY_S)
                if not self.is_idle(self.shot()):
                    casted = True
                    self.log("  ✓ 换饵后上滑生效")
        if not casted:
            raise StopBot("抛竿失败：上滑/点击都无效，换饵也没解决")

        # --- 2. 等提竿窗口（从抛竿时刻起算，扣掉上面校验已用掉的时间）---
        elapsed = time.perf_counter() - t_cast
        wait = max(0.0, t["cast_to_lift_ms"] / 1000.0 - elapsed)
        time.sleep(wait)
        self.log(f"  ✋ 提竿（抛竿后 {t['cast_to_lift_ms']}ms，连点 {LIFT_TAPS} 下）")
        for i in range(LIFT_TAPS):
            self.tap(PT_LIFT)
            if i < LIFT_TAPS - 1:
                time.sleep(LIFT_TAP_GAP)

        # --- 3. 等战斗界面，确认进了战斗再长按收线 ---
        time.sleep(t["lift_to_hold_ms"] / 1000.0)
        img = self.shot()
        if cream_ratio(img) > PANEL_CREAM_THR:
            self.log("  ! 面板开着（误触）→ 关掉并跳过收线")
            self.close_panel()
            return self.wait_settle(t0)
        if bar_state(img) is None:
            self.log("  ! 没进入战斗（提竿失效）→ 跳过收线，等结算")
            return self.wait_settle(t0)
        # 开局收线：边按边读图，到"竖线稍微过一点"就停。
        # 固定时长不可靠（2200ms 可能到 920 也可能到 1090），
        # 而点击/长按在鱼挣扎期加力会被抵消（实测 14 次点击条反掉 222px），
        # 所以只能小段长按 + 读图反馈，一段一段往上顶。
        target_start = THR_LINE + START_OVER
        fill0 = bar_state(self.shot())
        self.log(f"  ⟳ 长按收线 {t['hold_ms']}ms 一次到位（当前条 {fill0}）")
        self.hold(t["hold_ms"])
        # 截图本身要 179ms，这期间条按 112px/s 掉了约 20px，
        # 读到的数永远比峰值低 —— 必须加回来，否则会误判"没到目标"然后越调越长
        raw = bar_state(self.shot())
        fill0 = raw + SHOT_DELAY_LOSS if raw is not None else None
        if fill0 is not None:
            self.log(f"  · 开局落点 {fill0}（读数 {raw}+延迟补偿{SHOT_DELAY_LOSS}，目标 {target_start}）")

        over = fill0 is not None and fill0 >= SAFE_MAX - 5
        if not over and fill0 is not None:
            self.log(f"  · 进入维持，条{fill0}")

        # --- 4. 缓慢点击 + 定时微调 ---
        self.reel_phase(over=over)

        # --- 5. 等结算 ---
        return self.wait_settle(t0)

    def _try_qte(self, img):
        """斩杀：黄条位置出现 上/下/左/右/风/火/电/雷 的有序序列。
        只读这一串字符；按键坐标固定，不用读图。"""
        try:
            import qte
            pts, seq, lo = qte.solve(img)
        except Exception:
            return False
        if not seq:
            return False
        self.log(f"    ✦ 斩杀 {' '.join(seq)}（{lo:.2f}）→ 按序点击")
        for pt, k in zip(pts, seq):
            self.tap(pt, 70)
            time.sleep(0.18)
        return True

    def swipe_reel(self):
        """收线上滑（每 reel_swipe_ms 一次的小幅补充）"""
        self.actions += 1
        if self.dry:
            return
        self.m.swipe(*SWIPE_REEL)

    def click_reel(self, n=1):
        """收线点击（主力，也是补偿动作）。
        n>1 时把 n 次点击塞进一条 adb shell，省掉 n-1 次进程启动开销，
        这是提高真实频率的唯一有效办法（单发 input 约 150ms/次，封顶 6.7/s）。"""
        self.actions += n
        if self.dry:
            return
        x, y = PT_REEL
        if n <= 1:
            self.m.press(x, y, CLICK_MS)
            return
        seg = f"input motionevent DOWN {x} {y}; sleep {CLICK_MS/1000:.3f}; input motionevent UP {x} {y}"
        self.m._run(["shell", "; ".join([seg] * n)], timeout=30)

    def swing(self, right):
        """摆杆：向左/右滑，一直摆，不设间隔。"""
        cx, cy = SWING_CENTER
        dx = SWING_DX if right else -SWING_DX
        self.actions += 1
        if self.dry:
            return
        self.m.swipe(cx, cy, cx + dx, cy, SWING_MS)

    def reel_phase(self, over=False):
        """收线阶段：两条【完全独立】的节奏
             摆杆  ：一直左摆右摆，按 swing_period_ms 自己走，与点击无关
             点击  ：按 click_per_sec 自己走，与摆杆无关
             读图  ：每 adjust_every_ms 一次，只用来【调点击频率】+ 检斩杀 + 检爆发箭头
             掉出竖线时做一次补偿（补固定次数，间隔 comp.gap_s）
        """
        t = self.t
        self._battle_t0 = time.perf_counter()
        adj_gap = max(200, t["adjust_every_ms"]) / 1000.0
        swing_gap = max(60, SWING_PERIOD_MS) / 1000.0
        cps = CLICK_CPS
        end = time.perf_counter() + REEL_TOTAL_MS / 1000.0

        swing_right = False
        clicks = swings = adj_n = in_band = arrows = swipes = 0
        pending = 0            # 待补的补偿次数（叠加到主节奏里，不单独阻塞）
        none_hits = 0          # 连续读不到条的次数（防特效遮挡误判掉光）
        vision = VisionWorker(self, t["adjust_every_ms"])
        vision.start()
        last_ts = 0.0
        next_swipe = time.perf_counter()
        next_swing = time.perf_counter()      # 立刻开始摆
        next_click = time.perf_counter()
        next_adj = time.perf_counter() + adj_gap
        allow_click = not over    # 上滑是否允许（超阈值停上滑）
        target_cps = CLICK_CPS if not over else LOW_CPS
        last_note = ""

        while time.perf_counter() < end:
            # --- 节奏 1：摆杆（独立，一直摆）---
            if time.perf_counter() >= next_swing:
                self.swing(swing_right)
                swing_right = not swing_right
                swings += 1
                next_swing = time.perf_counter() + swing_gap

            # --- 节奏 2：点击收线 ---
            #     带内 → 正常频率；超出竖线 → 不归零，降到保底频率，
            #     否则停手期间条按 112px/s 纯衰减自由下落（实测 1 秒掉 111px）
            if time.perf_counter() >= next_click:
                cur_cps = target_cps
                self.click_reel(CLICK_BURST)
                clicks += CLICK_BURST
                # 补偿叠加：在原有对抗之上多补一下，不打断主节奏
                # 关键：条一旦超过降速线就必须停补，否则 3 次补偿 = +129px 直接爆线
                if pending > 0:
                    if allow_click:
                        self.click_reel(CLICK_BURST)
                        clicks += CLICK_BURST
                        pending -= 1
                    else:
                        pending = 0          # 条太高，放弃剩余补偿，防止一下顶爆
                next_click = time.perf_counter() + 1.0 / max(0.2, cur_cps)

            # --- 节奏 2b：上滑（每 reel_swipe_ms 一次）。
            #     条超阈值时必须和点击一起停：单次上滑加力很小，但 10/s 累积起来
            #     照样把条往上推（实测停手 7 秒反而从 1028 涨到 1100）。
            if time.perf_counter() >= next_swipe:
                if allow_click:
                    self.swipe_reel()
                    swipes += 1
                next_swipe = time.perf_counter() + REEL_SWIPE_MS / 1000.0

            # --- 节奏 3：读图（调频率 / 斩杀 / 爆发）---
            if time.perf_counter() >= next_adj:
                next_adj = time.perf_counter() + adj_gap
                v = vision.latest
                if v is None or v[2] <= last_ts:
                    continue                  # 还没有新帧
                fill, img, last_ts = v
                adj_n += 1
                if fill is not None:
                    self._last_fill = fill

                # 黄条消失可能不是结束，而是进了斩杀（黄条位置换成字符）
                if self._try_qte(img):
                    next_swing = time.perf_counter() + swing_gap   # 斩杀期间不摆杆
                    continue

                if fill is None:
                    # 抗误判：条区域被特效遮挡时也会返回 None，最多再确认两次
                    for _k in range(2):
                        time.sleep(0.15)
                        fill2 = bar_state(self.shot())
                        if fill2 is not None:
                            fill = fill2      # 瞬时遮挡，继续正常流程
                            break
                if fill is None:
                    # 条消失 → 可能是斩杀/掉光/结算。先无条件存一帧供离线分析，
                    # 这样即使识别失败也能拿到斩杀现场（限流 1.5s 一张）
                    if time.time() - getattr(self, "_last_dump", 0) > 1.5:
                        self._last_dump = time.time()
                        try:
                            d = os.path.join(os.path.dirname(os.path.dirname(
                                os.path.abspath(__file__))), "shots", "qte_live")
                            os.makedirs(d, exist_ok=True)
                            cv2.imwrite(os.path.join(d, f"q_{int(time.time())}.png"), img)
                        except Exception:
                            pass
                    none_hits += 1
                    # 条消失有三种可能：① 结算 ② 真掉光 ③ 特效遮挡
                    # 连续 3 次读不到才认为真掉光，单次是遮挡
                    if none_hits < 3:
                        continue
                    none_hits = 0
                    if self.is_settle(img):
                        self.log(f"    · 战斗结束（摆杆{swings} 点击{clicks} 上滑{swipes} 微调{adj_n} 爆发{arrows}）")
                        return
                    # ② 条掉光 → 重新长按顶回竖线后面，再继续按频率操作
                    self.log(f"    ! 条掉光 → 重新长按 {t['hold_ms']}ms 恢复")
                    self.hold(t["hold_ms"])
                    allow_click = False
                    next_adj = time.perf_counter() + CATCHUP_SETTLE_S
                    continue

                # 爆发箭头 → 上滑（进阶）
                if self.arrow_tpl is not None:
                    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                    sc = float(cv2.matchTemplate(g, self.arrow_tpl,
                                                 cv2.TM_CCOEFF_NORMED).max())
                    if sc >= ARROW_THR:
                        arrows += 1
                        self.log(f"    ⇧ 爆发箭头（{sc:.2f}）→ 上滑")
                        self.actions += 1
                        if not self.dry:
                            self.m.swipe(*SWIPE_REEL_BIG)
                        continue

                # 读图本身要 ~200ms，这期间没点击，条会掉约 22px。
                # 读完立刻补一下，抹平这个锯齿，避免"莫名掉一截"。
                self.click_reel(1)
                clicks += 1

                # 力度条控制：目标是让小格（竖线~安全线）中间，约 1000
                # 高于竖线不再硬停，改成按超出量线性降频 —— 条越高点得越慢，
                # 自然收敛回小格中间；硬停会导致条按 112px/s 自由下落。
                allow_click = fill <= THR_LINE + BAND_HI_ON
                target_cps = CLICK_CPS if allow_click else LOW_CPS

                if fill < THR_LINE - BAND_LO_OFF:
                    # 低于竖线：这是"掉出"，不能算小格内
                    if COMP_ENABLED:
                        # 不用长按：鱼挣扎时 570ms 只涨 13px，等它突然生效就过冲到 1045 爆条。
                        # 排队点击温和得多，且不会一口气顶爆。
                        n = min(3, catchup_clicks(fill, THR_LINE + AIM_OFFSET,
                                                  delay_s=max(200, t["adjust_every_ms"]) / 1000.0))
                        pending = min(40, pending + n)
                        cps = CPS_FAST
                        target_cps = CPS_FAST
                        note = f"低于竖线→排 {n} 次补偿+加速"
                    else:
                        cps = CPS_FAST
                        target_cps = CPS_FAST
                        note = "掉出竖线→加速"
                else:
                    cps = CLICK_CPS
                    target_cps = CLICK_CPS
                    in_band += 1
                    note = "小格内→基准"
                if not allow_click:
                    note = "超出竖线→停手"
                if note != last_note or adj_n % 4 == 0:
                    state = "点击中" if allow_click else "停手等回落"
                    self.log(f"    · 条{fill}（竖线{THR_LINE}）{note}"
                             f"  {state} {cps:.1f}/s  小格内 {in_band}/{adj_n}")
                    last_note = note

        vision.stop()
        self.log(f"    · 收线到时（摆杆{swings} 点击{clicks} 上滑{swipes} 微调{adj_n} 爆发{arrows}）"
                 f"  小格内 {in_band}/{adj_n}")

    def wait_settle(self, t0):
        """轮询等结算弹窗（0.5s 一次），到了就点「再钓一次」。"""
        deadline = time.perf_counter() + SETTLE_TIMEOUT
        while time.perf_counter() < deadline:
            img = self.shot()
            if self.is_settle(img):
                return True
            if self.is_idle(img):
                self.log("    ! 回到待机，本轮未钓到（脱钩/超时）")
                return False
            time.sleep(0.5)
        self.log("    ! 等结算超时")
        return False

    # ---------- 主循环 ----------
    def run(self, max_cycles=10, duration=None):
        self.max_cycles = max_cycles
        t0 = time.time()
        self.log("启动 %s  时序 %s" % (self.m.serial,
                 " ".join(f"{k}={v}" for k, v in self.t.items())))
        self.log(f"授权: {license.status_text()}")
        if not license.allowed():
            raise StopBot(f"使用次数已达上限 {license.LIMIT} 次，需要解锁")
        try:
            # 启动对齐：确保停在待机（不是结算页）
            img = self.shot()
            if self.is_settle(img):
                self.log("启动时停在结算页 → 点掉，不计轮")
                self.tap(PT_AGAIN)
                time.sleep(1.8)
                img = self.shot()
            if not self.is_idle(img):
                self.log("! 当前不在待机界面（没有抛竿按钮），仍按时序执行")

            while self.running and self.cycles < self.max_cycles:
                if duration and time.time() - t0 > duration:
                    self.log("✓ 到时")
                    break
                if self.m.foreground() not in ("com.bf.sgs.hdexp.m4399", ""):
                    raise StopBot("前台不是游戏")
                got = self.one_cycle()
                if got:
                    self.cycles += 1
                    used_n = license.add(1)
                    if not license.is_unlocked() and used_n >= license.LIMIT:
                        self.log(f"  ! 使用次数已达上限 {license.LIMIT} 次")
                        raise StopBot("使用次数已达上限，需要解锁")
                    dur = time.perf_counter() - getattr(self, "_battle_t0", time.perf_counter())
                    last_f = getattr(self, "_last_fill", 0) or 0
                    burst = last_f >= THR_LINE + 90
                    if burst or dur < 8.0:
                        self.log(f"  [{self.cycles}/{self.max_cycles}] ⚠ 疑似爆线失败"
                                 f"（战斗 {dur:.1f}s，结束前条 {last_f}）")
                    else:
                        self.log(f"  [{self.cycles}/{self.max_cycles}] ★ 钓到鱼"
                                 f"（战斗 {dur:.1f}s，结束前条 {last_f}）  {license.status_text()}")
                else:
                    self.log("  [--] 本轮失败")
                # 回到待机：点「再钓一次」
                if self.is_settle(self.shot()):
                    self.tap(PT_AGAIN)
                    time.sleep(1.6)
        except StopBot as e:
            self.log(f"■ 停止: {e}")
        except AdbError as e:
            self.log(f"✗ adb: {e}")
        finally:
            self.log(f"结束: {self.cycles} 轮, {self.actions} 次操作")


def load_timing(path):
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return {k: v for k, v in d.items() if k in DEFAULT_TIMING}
    return {}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", "--cycles", type=int, default=3)
    ap.add_argument("-d", "--duration", type=float, default=0)
    ap.add_argument("-c", "--config", default="", help="配置文件 json（默认用同目录 config.json）")
    ap.add_argument("--cast-to-lift", type=int, default=None, help="抛竿后多少ms提竿")
    ap.add_argument("--lift-to-hold", type=int, default=None, help="提竿后多少ms长按")
    ap.add_argument("--hold", type=int, default=None, help="开局长按多少ms")
    ap.add_argument("--adjust", type=int, default=None, help="读图微调间隔ms")
    ap.add_argument("--dry", action="store_true", help="空跑不点击")
    a = ap.parse_args()

    cfg = load_config(a.config or None)
    if a.cast_to_lift is not None:
        cfg["timing"]["cast_to_lift_ms"] = a.cast_to_lift
    if a.lift_to_hold is not None:
        cfg["timing"]["lift_to_hold_ms"] = a.lift_to_hold
    if a.hold is not None:
        cfg["timing"]["hold_ms"] = a.hold
    if a.adjust is not None:
        cfg["timing"]["adjust_every_ms"] = a.adjust

    FishingBot(logger=lambda m: print(time.strftime("%H:%M:%S"), m, flush=True),
               dry=a.dry, config=cfg).run(max_cycles=a.cycles, duration=a.duration or None)
