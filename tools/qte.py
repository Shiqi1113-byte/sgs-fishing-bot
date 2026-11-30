"""
qte.py — 读取顶部 QTE 提示条序列，并映射到对应按键坐标

【本次修改】只改「怎么找字符」，坐标一个没动。
旧版用「整行灰度反相 Otsu + 垂直投影」切字符块：亮色地图里圆钮是暗块、
背景亮，投影能把 4 个圆钮切开；暗色地图里背景比圆钮还暗，整行反相后
几乎全白，投影连一个块都切不出来 —— 这就是「亮色能识别、暗色识别不到」
的根因。它本质上是按明暗（颜色）在找字符。

现在改成只认形状：
  1) 霍夫圆检测在顶部搜索带里找那一排圆形按钮。圆的轮廓是几何形状，
     和地图是白天还是夜晚、背景是亮是暗、圆钮是灰/金/青都无关。
  2) 在每个圆心裁一小块，用二值字形 + 8 个字形模板做 CCOEFF 匹配。
     模板只有形状，不比颜色。
  3) 霍夫偶尔漏检时，回退到原来那组固定坐标 BAR_X / BAR_Y 直接分类。
     坐标保持原值，不参与任何校准或修改。

按键坐标 PAD_PT、提示条基准 BAR_X / BAR_Y 全部沿用原值。
霍夫检测到的圆心只用来裁字形图，绝不用于点击。

提示条几何：4 个圆钮，y=173，x=620/740/859/980（间距 120，内圈半径 27）
"""
import os

import cv2
import numpy as np

# ---------- 坐标：原值，一个都不改 ----------
BAR_Y = 173
BAR_X = (620, 740, 859, 980)
HALF = 32
THR = 0.55

KEYS = ["左", "右", "上", "下", "风", "火", "电", "雷"]

PAD_PT = {
    "上": (297, 545), "下": (297, 775), "左": (183, 661), "右": (410, 661),
    "风": (1304, 547), "火": (1190, 661), "电": (1417, 662), "雷": (1305, 773),
}

# ---------- 形状定位参数（不涉及坐标，只是搜索范围） ----------
BAND_Y0, BAND_Y1 = 60, 280       # 提示条可能出现的高度范围
BAND_X0, BAND_X1 = 400, 1400     # 横向搜索范围
R_MIN, R_MAX = 38, 62            # 圆钮半径（实测 49~57）
SPACING = (95, 145)              # 相邻圆钮中心距（实测 120）
HOUGH_PARAM2 = 25                #  accumulator 阈值，25 时背景假圆已被滤掉
ALIGN = (-6, 0, 6)              # 圆心微调范围，抵消霍夫定位的几像素偏差
REFINE_BELOW = 0.75             # 首轮得分低于此值才做微调，省时间

_TPL = None


def _tpl_dir():
    from mumu import tpl_root
    return tpl_root()


def _templates():
    global _TPL
    if _TPL is None:
        _TPL = np.load(os.path.join(_tpl_dir(), "glyph", "all.npy")).astype(np.float32)
    return _TPL


def _glyphs(patch):
    """返回多种二值化方式下的字形候选（只取形状，不取颜色）。

    圆钮有灰/金/青三态，地图有亮/暗两套背景，单一 Otsu 阈值会算歪。
    这里把常见极性都产出，交给 classify 取最高分。
    """
    if patch.size == 0:
        return []
    v = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)[:, :, 2]
    v = cv2.GaussianBlur(v, (3, 3), 0)
    masks = []
    for flag in (cv2.THRESH_BINARY + cv2.THRESH_OTSU,
                 cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU):
        _, m = cv2.threshold(v, 0, 255, flag)
        masks.append(m)
    for t in (90, 120, 150):
        _, m = cv2.threshold(v, t, 255, cv2.THRESH_BINARY)
        masks.append(m)
        _, m = cv2.threshold(v, t, 255, cv2.THRESH_BINARY_INV)
        masks.append(m)
    out = []
    for m in masks:
        ys, xs = np.where(m > 0)
        if len(ys) < 50:
            continue
        g = m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        if g.shape[0] < 8 or g.shape[1] < 8:
            continue
        out.append(cv2.resize(g, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32))
    return out


def classify(frame, cx, cy=BAR_Y):
    """在 (cx, cy) 裁一块，和 8 个字形模板比形状，返回 (字符, 得分)。"""
    patch = frame[cy - HALF:cy + HALF, cx - HALF:cx + HALF]
    gs = _glyphs(patch)
    if not gs:
        return None, 0.0
    tpls = _templates()
    best, score = None, 0.0
    for g in gs:
        for i, k in enumerate(KEYS):
            r = float(cv2.matchTemplate(g, tpls[i], cv2.TM_CCOEFF_NORMED).max())
            if r > score:
                best, score = k, r
    return best, score


def classify_at(frame, cx, cy):
    """霍夫圆心可能偏几像素；得分够高就不微调，低分才在 ±6px 内找最高分。"""
    k, s = classify(frame, cx, cy)
    if s >= REFINE_BELOW:
        return k, s
    for dx in ALIGN:
        for dy in ALIGN:
            if dx == 0 and dy == 0:
                continue
            _k, _s = classify(frame, cx + dx, cy + dy)
            if _s > s:
                k, s = _k, _s
    return k, s


def button_groups(frame, debug=False):
    """形状定位：霍夫圆找提示条上那一排圆钮。

    只认圆的轮廓，不看圆钮/背景的明暗，也不看颜色 —— 这是修掉
    「暗色地图识别不到」的关键。返回的圆心仅用于裁字形图。
    """
    band = frame[BAND_Y0:BAND_Y1, BAND_X0:BAND_X1]
    if band.size == 0:
        return []
    g = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    g = cv2.GaussianBlur(g, (5, 5), 1.2)
    cs = cv2.HoughCircles(g, cv2.HOUGH_GRADIENT, dp=1.2, minDist=95,
                          param1=90, param2=HOUGH_PARAM2,
                          minRadius=R_MIN, maxRadius=R_MAX)
    if cs is None:
        return []
    cand = sorted([(int(round(x)) + BAND_X0, int(round(y)) + BAND_Y0, int(round(r)))
                   for x, y, r in cs[0]], key=lambda c: c[0])
    if debug:
        print("  hough:", cand)
    groups, seen = [], set()
    for i, c in enumerate(cand):
        grp = [c]
        for d in cand[i + 1:]:
            # 同一行、等间距 → 属于同一条提示序列
            if abs(d[1] - grp[-1][1]) <= 10 and SPACING[0] <= d[0] - grp[-1][0] <= SPACING[1]:
                grp.append(d)
        if len(grp) >= 4:
            key = (grp[0][0], grp[-1][0], len(grp))
            if key not in seen:
                seen.add(key)
                groups.append(grp)
    return groups


def _best_run(items, debug=False):
    """取连续通过阈值的最长一段；个别误检圆钮不会毁掉整条序列。"""
    if debug:
        print("  scores:", [(k, round(s, 2)) for k, s in items])
    runs, cur = [], []
    for it in items:
        if it[0] is not None and it[1] >= THR:
            cur.append(it)
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    seq, lo = [], 0.0
    for run in runs:
        if len(run) >= 4:
            m = min(s for _, s in run)
            if m > lo:
                seq, lo = [k for k, _ in run], m
    return seq, lo


def read_sequence(frame, debug=False):
    """返回 (seq, min_score)。seq 为空表示这一帧没有提示条。

    主路径：霍夫圆（形状）定位。兜底：原固定坐标 BAR_X / BAR_Y。
    两条路径都只比字形形状，坐标值保持原样不参与调整。
    """
    best_seq, best_lo = [], 0.0
    for grp in button_groups(frame, debug=debug):
        items = [classify_at(frame, cx, cy) for cx, cy, _r in grp[:8]]
        seq, lo = _best_run(items, debug=debug)
        if lo > best_lo:
            best_seq, best_lo = seq, lo
    if not best_seq:
        # 霍夫漏检（特效遮挡 / 圆钮边缘糊）时，回到原来那组固定坐标
        items = [classify_at(frame, cx, BAR_Y) for cx in BAR_X]
        seq, lo = _best_run(items, debug=debug)
        if lo > best_lo:
            best_seq, best_lo = seq, lo
    return best_seq, best_lo


def solve(frame, debug=False):
    """读序列 -> (点击坐标列表, 序列, 最低分)"""
    seq, lo = read_sequence(frame, debug=debug)
    return [PAD_PT[k] for k in seq], seq, lo


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            img = cv2.imread(p)
        if img is None:
            continue
        pts, seq, lo = solve(img, debug=True)
        print(f"{os.path.basename(p)}: {seq}  (最低分 {lo:.2f})  -> {pts}")
