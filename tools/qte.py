"""
qte.py — 读取顶部 QTE 提示条序列，并映射到对应按键坐标

为什么不用颜色：图标有三态
  灰(未按) / 金(已按) / 青(当前) —— 颜色会变，字形不变。
所以统一用 Otsu 二值化取字形，再和 8 个字形模板做 CCOEFF 匹配。
实测：序列帧得分 0.84~0.98，非序列帧 ≤0.24，阈值 0.55 分离干净。

提示条几何：4 个圆钮，y=173，x=620/740/859/980（间距 120，内圈半径 27）
"""
import os

import cv2
import numpy as np

BAR_Y = 173                       # 实测位置
BAR_YS = (173,) + tuple(range(80, 290, 10))  # 173 是实测基准，其余每 10px 扫一遍
BAR_X = (620, 740, 859, 980)
HALF = 32
THR = 0.55
SCAN_X0, SCAN_X1 = 400, 1300      # 整行扫描范围
SEG_MIN_W, SEG_MAX_W = 80, 130     # 单字符块宽度约束（实测 104~113，噪点 26/45 会被滤掉）

KEYS = ["左", "右", "上", "下", "风", "火", "电", "雷"]

# 按键坐标（设备坐标 1600x900，霍夫圆检测得出）
PAD_PT = {
    "上": (297, 545), "下": (297, 775), "左": (183, 661), "右": (410, 661),
    "风": (1304, 547), "火": (1190, 661), "电": (1417, 662), "雷": (1305, 773),
}

_TPL = None
def _tpl_dir():
    from mumu import tpl_root
    return tpl_root()


def _templates():
    global _TPL
    if _TPL is None:
        _TPL = np.load(os.path.join(_tpl_dir(), "glyph", "all.npy")).astype(np.float32)
    return _TPL


def _glyph(patch):
    if patch.size == 0:
        return None
    v = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)[:, :, 2]
    v = cv2.GaussianBlur(v, (3, 3), 0)
    _, m = cv2.threshold(v, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    ys, xs = np.where(m > 0)
    if len(ys) < 50:
        return None
    g = m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    return cv2.resize(g, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)


def classify(frame, cx, cy=BAR_Y):
    g = _glyph(frame[cy - HALF:cy + HALF, cx - HALF:cx + HALF])
    if g is None:
        return None, 0.0
    best, score = None, 0.0
    tpls = _templates()
    for i, k in enumerate(KEYS):
        r = float(cv2.matchTemplate(g, tpls[i], cv2.TM_CCOEFF_NORMED).max())
        if r > score:
            best, score = k, r
    return best, score


def read_sequence(frame):
    """读顶部提示条的字符序列。

    关键：字符数量不固定（最少 4 个，可能 5~8 个），不能硬编码 4 个位置。
    做法：先垂直投影把整行切成一个个字符块，再逐块识别。
    另外未点击的字符是灰黑色、已点击的会变黄，所以用 BINARY_INV 取暗色，
    只比形状不比颜色。
    """
    best_seq, best_lo = [], 0.0
    for y in BAR_YS:
        band = frame[max(0, y - 35):y + 35, SCAN_X0:SCAN_X1]
        if band.size == 0:
            continue
        gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
        _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        col = mask.sum(axis=0) / 255.0

        # 垂直投影切块
        segs, inside, st = [], False, 0
        for i, v in enumerate(col):
            if v > 3 and not inside:
                st, inside = i, True
            elif v <= 3 and inside:
                if SEG_MIN_W <= i - st <= SEG_MAX_W:
                    segs.append(((st + i) // 2 + SCAN_X0, i - st))
                inside = False
        if inside and SEG_MIN_W <= len(col) - st <= SEG_MAX_W:
            segs.append(((st + len(col)) // 2 + SCAN_X0, len(col) - st))

        if not segs:
            continue

        # 逐块识别，允许 4~8 个
        seq, lo, ok = [], 1.0, True
        for cx, _w in segs[:8]:
            # 投影中心会有几像素偏差，在 ±12px 内滑动取最高分
            k, sc = None, 0.0
            for dx in (-12, -8, -4, 0, 4, 8, 12):
                _k, _s = classify(frame, cx + dx, y)
                if _s > sc:
                    k, sc = _k, _s
            if k is None or sc < THR:
                ok = False
                break
            seq.append(k)
            lo = min(lo, sc)
        if ok and len(seq) >= 4 and lo > best_lo:
            best_seq, best_lo = seq, lo
    return best_seq, best_lo


def solve(frame):
    """读序列 -> (点击坐标列表, 序列, 最低分)"""
    seq, lo = read_sequence(frame)
    return [PAD_PT[k] for k in seq], seq, lo


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        img = cv2.imread(p)
        if img is None:
            continue
        pts, seq, lo = solve(img)
        print(f"{os.path.basename(p)}: {seq}  (最低分 {lo:.2f})  -> {pts}")
