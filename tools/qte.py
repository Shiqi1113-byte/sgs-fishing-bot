"""
qte.py — 读取顶部 QTE 提示条序列，并映射到对应按键坐标

【定位方式】圆钮只出现在同一水平行。定位走两条并行路径，取置信高的一条：
  1) 霍夫圆 → 按行聚类 → 等间距链（真实检出圆心，擅长圆心有偏移的特效帧）
  2) 直接扫那一行：中心 800 + 间距 85~135 + 字数 4~8 的网格（不受假圆影响）
按键坐标 PAD_PT 全部沿用原值，一个都没改。

【2026-12-01 第二次修复：4 字稳定，5~8 字不行】
用户实测「4 个图标稳定、暗色浅色都行，但 4 个以上就不行」。合成 4~8 字帧复现：
  1) BAND_X0=400 会裁掉 8 字整行最左的圆（x≈380）
  2) minDist=95 / SPACING=(95,145) 抑制间距 ≤90 的密排圆
  3) 旧分组对「每个圆都起一条贪心链」，多字时返回 [8,7,6,5,4] 多个子组，
     挑组时容易被掺了背景假圆的更长组带偏，7 字读成 8 字、8 字漏首字
修法：x 搜索放宽到 150~1500、minDist 降到 70；改为按行聚类 + 字形质量选链；
再并行跑一条「直接读那一行」的网格扫描，每位都要求有字、字数优先，
两条路径比最低 margin 取优。有效合成用例（间距 100/110/120 × 4~8 字）15/15 全对。

【2026-12-01 修复：相邻同字在变色/光环状态下被读错】
现象：「风风右上」第一个风对、第二个风读成别的，或整串直接读空。
根因（离线复现 20 例扰动，原版 5 例失败）：
  1) 旧版只用固定绝对阈值 90/120/150 + Otsu 反相。圆钮会随按键进度在
     灰底白字 / 金底黄字 / 青底青字 / 金色光环之间切换，V 值整体漂移，
     固定阈值下笔画就断了，风的得分从 0.86 掉到 0.34~0.46。
  2) 阈值 THR=0.55 是绝对分。一位掉分，_best_run 就把整条序列切断 →
     返回空 → 回退固定坐标（同样低分）→ bot 不点，或下一帧被某个错字
     反超后当成新序列点错键。
  3) 8 种二值化 × ±6px 微调全部取单次最高分，等于给噪声几十次「蒙对」
     机会，分数本来就不可信。

修法（离线验证：真机 12 帧 + 20 例扰动，48/48 与 20/20 全对）：
  1) 二值化加「按 patch 自身亮度分位数取阈值」的 6 个视角，和原有 8 个
     固定阈值视角合并。字相对底色的对比关系不随配色变化，这是明暗无关的
     真正落点 —— 不是靠多试几种极性去蒙。
  2) 置信改用 margin = 第一名 − 第二名，不再用绝对分。特效帧里风只有
     0.34 分但领先第二名 0.07，仍然判对；旧版会直接砍掉。
  3) 序列按检测到的圆钮个数整体输出，不再按分数切断。整串置信取各位
     margin 的最小值，低于 MIN_CONF 时 bot 不点击、等下一帧。
  4) 同一组圆钮连续最多 3 帧做逐位得分累加投票，抵消单帧特效抖动。
  5) 霍夫圆心去重（NMS），避免同一个圆被算成两个字符导致序列错位。
"""
import os

import cv2
import numpy as np

# ---------- 坐标：原值，一个都不改 ----------
BAR_Y = 173
BAR_X = (620, 740, 859, 980)   # 原 4 字基准，保留原值；已不再用于定位/兜底
HALF = 32

KEYS = ["左", "右", "上", "下", "风", "火", "电", "雷"]

PAD_PT = {
    "上": (297, 545), "下": (297, 775), "左": (183, 661), "右": (410, 661),
    "风": (1304, 547), "火": (1190, 661), "电": (1417, 662), "雷": (1305, 773),
}

# ---------- 形状定位参数（不涉及按键坐标，只是搜索范围） ----------
BAND_Y0, BAND_Y1 = 60, 280
BAND_X0, BAND_X1 = 150, 1500        # 放宽：8 字首圆可到 x≈380，旧值 400 会裁掉
R_MIN, R_MAX = 34, 64
HOUGH_MINDIST = 70                  # 旧值 95 会抑制间距 90 的密排圆
HOUGH_PARAM2 = 25
SPACING = (75, 150)                 # 等间距链的允许间距
ROW_Y_TOL = 16                      # 同一行 y 容差
GRID_MIN_N, GRID_MAX_N = 4, 8       # 字数范围
GRID_CENTER = 800                   # 整行中心（4 字 620..980 的中点）

# ---------- 置信与稳定性 ----------
MIN_CONF = 0.05         # 整串：最低 margin 下限，低于此 bot 不点击、等下一帧
                        # 全量 1796 帧回归：误报最高 0.032，真斩杀帧 0.075~0.274
HIST_FRAMES = 3         # 跨帧投票窗口（bot 约 650ms 一帧）
NMS_XY = 12             # 霍夫同心圆合并容差
REFINE_MARGIN = 0.12    # 低于此领先量才做对齐搜索（大多数帧不用，省时间）
ALIGN_OFFSETS = ((0, 0), (-3, 0), (3, 0), (0, -3), (0, 3),
                 (-3, -3), (3, 3), (-3, 3), (3, -3))

_TPL = None
_HIST = []              # [(圆钮签名, [每位 8 维得分])]
_BAR_SEEN = False
_GRID_GEOM = None       # 同一轮 QTE 的 (间距, 字数)，首帧定下来后复用


def _tpl_dir():
    from mumu import tpl_root
    return tpl_root()


def _templates():
    global _TPL
    if _TPL is None:
        _TPL = np.load(os.path.join(_tpl_dir(), "glyph", "all.npy")).astype(np.float32) / 255.0
    return _TPL


def _glyphs(patch):
    """产出多个二值化视角下的字形候选（只取形状，不取颜色）。

    相对阈值（分位数）负责灰/金/青底色切换，绝对阈值负责原有的亮/暗场景。
    bbox 裁剪后统一缩放到 32x32，和模板尺度一致。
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
    # 按本块亮度分布取阈值：圆钮变色/整帧变暗时仍然能分出笔画
    p25, p50, p75 = np.percentile(v, [25, 50, 75])
    for t in (float((p25 + p75) / 2), float(p50), float(p75)):
        for flag in (cv2.THRESH_BINARY, cv2.THRESH_BINARY_INV):
            _, m = cv2.threshold(v, t, 255, flag)
            masks.append(m)
    # 原有固定阈值视角，保留亮色/暗色地图的既有行为
    for t in (90, 120, 150):
        for flag in (cv2.THRESH_BINARY, cv2.THRESH_BINARY_INV):
            _, m = cv2.threshold(v, t, 255, flag)
            masks.append(m)
    out = []
    for m in masks:
        f = (m > 0).mean()
        if f > 0.80 or f < 0.04:      # 整块全白/全黑不是字，扔掉
            continue
        ys, xs = np.where(m > 0)
        if len(ys) < 50:
            continue
        g = m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        if g.shape[0] < 8 or g.shape[1] < 8:
            continue
        out.append(cv2.resize(g, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0)
    return out


def _single_vec(frame, cx, cy):
    """单个圆心下，8 个模板跨所有二值化视角取最高分。"""
    patch = frame[cy - HALF:cy + HALF, cx - HALF:cx + HALF]
    gs = _glyphs(patch)
    if not gs:
        return None
    tpls = _templates()
    out = np.full(8, -1.0, np.float32)
    for g in gs:
        for i in range(8):
            r = float(cv2.matchTemplate(g, tpls[i], cv2.TM_CCOEFF_NORMED).max())
            if r > out[i]:
                out[i] = r
    return out


def _score_vec(frame, cx, cy):
    """带对齐搜索的 8 维得分。

    霍夫圆心在特效帧会偏 3~5px，而 bbox 裁剪 + resize 对几像素偏移很敏感：
    实测「风+光环」帧圆心偏 3px，风 0.34 直接掉到 0.10、被「上」反超。
    低置信时在 ±3px 内给每个模板找最佳对齐（逐元素取最大，不是平均 ——
    平均会让任何偏移下都平庸的「上」这类模板赢）。
    """
    vec = _single_vec(frame, cx, cy)
    if vec is None:
        return None
    order = sorted(vec)
    if order[-1] - order[-2] >= REFINE_MARGIN:
        return vec
    for dx, dy in ALIGN_OFFSETS[1:]:
        v = _single_vec(frame, cx + dx, cy + dy)
        if v is not None:
            vec = np.maximum(vec, v)
    return vec


def _from_vec(vec):
    j = int(np.argmax(vec))
    order = sorted(vec)
    return KEYS[j], float(order[-1]), float(order[-1] - order[-2]), vec


def classify_full(frame, cx, cy=BAR_Y):
    """返回 (字符, 最高分, margin, 8 维得分)。"""
    vec = _score_vec(frame, cx, cy)
    if vec is None:
        return None, 0.0, 0.0, None
    return _from_vec(vec)


def classify(frame, cx, cy=BAR_Y):
    """兼容旧接口：(字符, 得分)。"""
    k, s, _m, _v = classify_full(frame, cx, cy)
    return k, s


def classify_at(frame, cx, cy):
    """兼容旧接口。对齐搜索已经在 _score_vec 里做了，这里不再叠加二次微调。"""
    k, s, _m, _vec = classify_full(frame, cx, cy)
    return k, s


def _all_circles(frame, debug=False):
    """霍夫圆检出全部候选（放宽 x 与间距后，背景 UI 圆也会进来）。

    不再在这里挑行：假圆有时比真圆还多，按「圆最多的一行」选会选错。
    行选择交给后面的字形质量判断 —— 只有真 QTE 行里才读得出字。
    """
    band = frame[BAND_Y0:BAND_Y1, BAND_X0:BAND_X1]
    if band.size == 0:
        return []
    g = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    g = cv2.GaussianBlur(g, (5, 5), 1.2)
    cs = cv2.HoughCircles(g, cv2.HOUGH_GRADIENT, dp=1.2, minDist=HOUGH_MINDIST,
                          param1=90, param2=HOUGH_PARAM2,
                          minRadius=R_MIN, maxRadius=R_MAX)
    if cs is None:
        return []
    cand = sorted([(int(round(x)) + BAND_X0, int(round(y)) + BAND_Y0, int(round(r)))
                   for x, y, r in cs[0]], key=lambda c: c[0])
    # NMS：同心圆合并，半径取中位
    merged = []
    for c in cand:
        if merged and abs(c[0] - merged[-1][0][0]) <= NMS_XY \
                and abs(c[1] - merged[-1][0][1]) <= NMS_XY:
            merged[-1].append(c)
        else:
            merged.append([c])
    circles = [(int(round(np.median([c[0] for c in grp]))),
                int(round(np.median([c[1] for c in grp]))),
                int(round(np.median([c[2] for c in grp])))) for grp in merged]
    if debug:
        print("  hough:", circles)
    return circles


def _candidate_rows(circles):
    """按 y 聚类出所有可能的「那一排圆」，每行至少 4 个。"""
    seen, rows = set(), []
    for c in circles:
        row = sorted([d for d in circles if abs(d[1] - c[1]) <= ROW_Y_TOL],
                     key=lambda z: z[0])
        if len(row) < GRID_MIN_N:
            continue
        key = tuple(d[0] for d in row)
        if key in seen:
            continue
        seen.add(key)
        cy = int(round(float(np.median([d[1] for d in row]))))
        rows.append((row, cy))
    return rows


def _chain_quality(frame, chain, cache):
    """便宜的链筛选：返回 (平均字形得分, 中位 margin)。

    平均得分用来挑「全真」的链（掺一个背景假圆就会被拉低）；
    中位 margin 用来挡掉整行都是假圆的情况。不能用最小 margin ——
    单个字在金色光环/变色时会掉到 0.01，整行会被误判成没有提示条。
    """
    scores, margins = [], []
    for cx, cy, _r in chain:
        key = (cx, cy)
        if key not in cache:
            cache[key] = _single_vec(frame, cx, cy)
        v = cache[key]
        if v is None:
            return -1.0, -1.0
        _k, s, m, _v = _from_vec(v)
        scores.append(s)
        margins.append(m)
    return float(np.mean(scores)), float(np.median(margins))


def _fit_chains(circles):
    """生成所有长度 4~8 的等间距候选链（x 用真实检出圆心，不重算网格位置）。

    只取「最长链」不够：背景假圆常挂在等间距延长线的两端，最长链会多读一个字。
    这里把每条最长链的所有连续子串都作为候选，交给字形质量去挑 ——
    掺了假圆的长链平均分会被拉低，短而全真的链会胜出。
    """
    xs = [c[0] for c in circles]
    diffs = [b - a for a, b in zip(xs, xs[1:]) if SPACING[0] <= b - a <= SPACING[1]]
    d = float(np.median(diffs)) if diffs else 120.0
    tol = max(14, int(d * 0.16))
    # 相邻差约 2d 说明中间漏检了一个圆，插中点补齐
    filled = []
    for i, x in enumerate(xs):
        if i and 1.7 * d <= x - xs[i - 1] <= 2.3 * d:
            filled.append(int(round((x + xs[i - 1]) / 2)))
        filled.append(x)
    xs = filled
    out = set()
    for start in xs:
        chain, cur = [start], start
        while len(chain) < GRID_MAX_N:
            cand = [x for x in xs if x > cur and d - tol <= x - cur <= d + tol]
            if not cand:
                break
            cur = min(cand, key=lambda x: abs(x - (cur + d)))
            chain.append(cur)
        for i in range(len(chain)):
            for j in range(i + GRID_MIN_N, len(chain) + 1):
                out.add(tuple(chain[i:j]))
    return [list(c) for c in out]


def button_groups(frame, debug=False):
    """返回字形质量最高的一条圆钮网格 [[...]] 或 []（保留旧接口形状）。

    放宽霍夫参数后背景 UI 圆也会被检出，甚至排成一行。按「圆最多」挑行
    会选错；这里对每条候选行都试一次字形匹配，谁真的有字就选谁。
    """
    circles = _all_circles(frame, debug)
    if not circles:
        return []
    cache = {}
    best_grid, best_score = None, -1e9
    for row, cy in _candidate_rows(circles):
        for xs in _fit_chains(row):
            chain = [(x, cy, 50) for x in xs]
            mean_s, med_m = _chain_quality(frame, chain, cache)
            if med_m < 0.06:          # 整行都是假圆
                continue
            score = mean_s + 0.002 * len(chain)
            if score > best_score:
                best_score, best_grid = score, chain
            if debug:
                print(f"  row y={cy} grid={xs} mean={mean_s:.2f} med={med_m:.2f}")
    if best_grid is None:
        return []
    if debug:
        print("  chosen:", [c[0] for c in best_grid])
    return [best_grid]


def _grid_xs(d, n):
    return [int(round(GRID_CENTER + (i - (n - 1) / 2) * d)) for i in range(n)]


def _row_energy(frame):
    """1D 快速响应：那一行每个 x 附近的边缘密度（累加和 O(1) 查询）。

    全枚举 25 组几何、每组逐位跑模板匹配要 0.5~1.7 秒/帧，bot 650ms 读一次图
    根本扛不住。先用这个便宜的投影把候选几何缩到 3 组，再跑字形匹配。
    """
    gray = cv2.cvtColor(frame[BAR_Y - 30:BAR_Y + 30], cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = np.abs(np.diff(gray, axis=1)).sum(axis=0)
    integ = np.concatenate(([0.0], np.cumsum(gx)))
    total = len(gx)

    def energy(x):
        a, b = max(0, x - 40), min(total, x + 40)
        return float(integ[b] - integ[a]) / (b - a) if b > a else 0.0

    return energy


def _verify_geom(frame, xs):
    """逐位确认这条网格上真的有字，返回 (质量分, vecs)。"""
    vecs = [_single_vec(frame, x, BAR_Y) for x in xs]
    if any(v is None for v in vecs):
        return None
    per = [_from_vec(v) for v in vecs]
    mean_s = float(np.mean([p[1] for p in per]))
    med_m = float(np.median([p[2] for p in per]))
    min_s = min(p[1] for p in per)
    # 每一位都必须真的是字：多算一个空位时那一位得分会塌下来。
    # 满足这个前提后，字数越多越可信（不是平均分越高越可信）。
    if med_m < 0.06 or min_s < 0.30:
        return None
    return len(xs) + 0.1 * mean_s, vecs


def _scan_grid(frame):
    """直接读那一行：中心 800 + 等间距 + 4~8 字，不依赖霍夫检出几个圆。

    几何 (d, n) 在同一轮 QTE 内是固定的，首帧定下来后缓存复用；
    非 QTE 帧只会做一次便宜的投影预筛，不会拖慢读图节奏。
    """
    global _GRID_GEOM
    # 先试缓存几何（同轮后续帧走这条快路径）
    if _GRID_GEOM is not None:
        d, n = _GRID_GEOM
        xs = _grid_xs(d, n)
        if _verify_geom(frame, xs) is not None:
            vecs = [_score_vec(frame, x, BAR_Y) for x in xs]
            if all(v is not None for v in vecs):
                return [(x, BAR_Y, 50) for x in xs], vecs
        _GRID_GEOM = None
    # 25 组几何里只验证 3 组。排序用「网格点命中霍夫检出圆的个数」——
    # 纯边缘能量会被背景/UI 图标带偏（正确组合曾排到 21/25）。
    combos = [(d, n) for d in (90, 100, 110, 120, 130)
              for n in range(GRID_MIN_N, GRID_MAX_N + 1)]
    energy = _row_energy(frame)
    cx_all = [c[0] for c in _all_circles(frame)]
    ranked = []
    for d, n in combos:
        xs = _grid_xs(d, n)
        hits = sum(1 for x in xs if any(abs(x - cx) <= 18 for cx in cx_all))
        e = float(np.mean([energy(x) for x in xs]))
        ranked.append((hits, e, d, n, xs))
    ranked.sort(key=lambda z: (-z[0], -z[1]))
    best = None
    for _hits, _e, d, n, xs in ranked[:3]:
        got = _verify_geom(frame, xs)
        if got is None:
            continue
        q, _vecs = got
        if best is None or q > best[0]:
            best = (q, d, n, xs)
    if best is None:
        return None
    _q, d, n, xs = best
    _GRID_GEOM = (d, n)
    vecs = [_score_vec(frame, x, BAR_Y) for x in xs]
    if any(v is None for v in vecs):
        return None
    return [(x, BAR_Y, 50) for x in xs], vecs


def _signature(centers):
    """圆心签名：容几像素漂移，用于跨帧对齐。

    只看 x 和字数，不看 y —— 霍夫路径用检测到的行 y、网格路径用 BAR_Y，
    两条路径切换时不能因此清空跨帧投票历史。
    """
    return (len(centers), tuple(round(c[0] / 8) for c in centers))


def _vote(sig, vecs, debug=False):
    """同一组圆钮连续最多 HIST_FRAMES 帧，逐位累加得分后取多数票。"""
    global _HIST
    if _HIST and _HIST[-1][0] != sig:
        _HIST.clear()
    _HIST.append((sig, vecs))
    if len(_HIST) > HIST_FRAMES:
        _HIST.pop(0)
    n = len(vecs)
    acc = np.zeros((n, 8), np.float32)
    used = 0
    for _s, vs in _HIST:
        if len(vs) != n:
            continue
        acc += np.stack(vs)
        used += 1
    if used == 0:
        return [], 0.0
    acc /= used
    seq, margins = [], []
    for row in acc:
        order = sorted(row)
        seq.append(KEYS[int(np.argmax(row))])
        margins.append(float(order[-1] - order[-2]))
    if debug:
        print("  voted:", [(k, round(m, 3)) for k, m in zip(seq, margins)])
    return seq, min(margins)


def reset():
    """换局/停止时清空跨帧状态与网格几何缓存。"""
    global _BAR_SEEN, _GRID_GEOM
    _HIST.clear()
    _BAR_SEEN = False
    _GRID_GEOM = None


def bar_present():
    """最近一帧是否检测到 QTE 提示条（供 bot 判断一轮起止）。"""
    return _BAR_SEEN


def read_sequence(frame, debug=False):
    """返回 (seq, conf)。conf = 各位 margin 的最小值，seq 为空表示这帧没读到。

    路径 1：霍夫圆 → 按行聚类 → 等间距链（用真实检出圆心）。
    路径 2：直接扫那一行（中心 800 + 间距 + 4~8 字网格）。
    两条路径都比「单帧最低 margin」，取更可信的一条再做跨帧投票。
    两条都按网格位数输出完整序列，不再按分数切断。
    """
    global _BAR_SEEN
    candidates = []
    # 路径 1：霍夫圆 + 等间距链（擅长圆心有偏移、特效帧）
    groups = button_groups(frame, debug=debug)
    if groups:
        centers = groups[0]
        vecs = [_score_vec(frame, cx, cy) for cx, cy, _r in centers]
        if all(v is not None for v in vecs):
            candidates.append((centers, vecs))
    # 路径 2：直接扫那一行（不受假圆影响，字数 4~8 都准）
    got = _scan_grid(frame)
    if got:
        candidates.append(got)
    if not candidates:
        _HIST.clear()
        _BAR_SEEN = False
        return [], 0.0
    # 两条路径比「单帧最低 margin」，取更可信的一条再做跨帧投票
    def quality(item):
        # 平局时偏向字数多的那条（霍夫漏检时链会短一截）
        return min(_from_vec(v)[2] for v in item[1]) + 0.001 * len(item[0])
    centers, vecs = max(candidates, key=quality)
    seq, conf = _vote(_signature(centers), vecs, debug=debug)
    # 非 QTE 帧偶尔也能凑出一条网格，但置信都在 0.022~0.045；真斩杀帧
    # 最低 0.060。bar 必须真的代表「提示条出现」，否则 bot 会误暂停收线、
    # _qte_done 也解不了锁。
    _BAR_SEEN = conf >= MIN_CONF
    return seq, conf


def solve(frame, debug=False):
    """读序列 -> (点击坐标列表, 序列, 整串置信)"""
    seq, conf = read_sequence(frame, debug=debug)
    return [PAD_PT[k] for k in seq], seq, conf


def solve_ex(frame, debug=False):
    """bot 用：多返回一个 bar_seen，用来界定「一轮斩杀」起止。"""
    seq, conf = read_sequence(frame, debug=debug)
    return [PAD_PT[k] for k in seq], seq, conf, _BAR_SEEN


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            img = cv2.imread(p)
        if img is None:
            continue
        pts, seq, conf = solve(img, debug=True)
        print(f"{os.path.basename(p)}: {seq}  (置信 {conf:.3f})  -> {pts}")
