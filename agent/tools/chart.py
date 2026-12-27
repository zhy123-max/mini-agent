# -*- coding: utf-8 -*-
"""chart: 折线图/曲线图的像素级读数辅助工具

视觉模型逐点读折线图时容易错位(把第 1 个数据点当成刻度 0 等)。
本模块直接分析图像像素: 识别彩色曲线、推断等间距数据点、逐点比较高低,
并检测 x 轴刻度线位置, 输出结构化的"读数与比较表"。
坐标标签/图例文字仍由视觉模型读取后与本表对应。

只依赖 Pillow, 不依赖 numpy/cv2, 便于打包。
"""
import io
import math
import re

from PIL import Image

_HUE_NAMES = [(15, "红"), (40, "橙"), (70, "黄"), (160, "绿"),
              (200, "青"), (260, "蓝"), (320, "紫"), (361, "品红")]


def _hue(r: int, g: int, b: int):
    mx, mn = max(r, g, b), min(r, g, b)
    if mx == mn:
        return None
    d = mx - mn
    if mx == r:
        h = (60 * ((g - b) / d)) % 360
    elif mx == g:
        h = 60 * ((b - r) / d) + 120
    else:
        h = 60 * ((r - g) / d) + 240
    return h


def _hue_name(h: float) -> str:
    for lim, name in _HUE_NAMES:
        if h < lim:
            return name
    return "彩"


def _pick_series(im: Image.Image):
    """返回 [(颜色均值(r,g,b), 色相, {x: y}), ...] (按像素数降序, 最多 3 条)"""
    w, h = im.size
    px = im.load()
    pts = []
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            mx, mn = max(r, g, b), min(r, g, b)
            if mx - mn >= 60 and mx >= 80:      # 高饱和彩色像素
                pts.append((x, y, r, g, b))
    buckets: dict[int, list] = {}
    for x, y, r, g, b in pts:
        hd = _hue(r, g, b)
        if hd is None:
            continue
        buckets.setdefault(int(hd // 20) % 18, []).append((x, y, r, g, b))
    groups = sorted(((len(v), k * 20, v) for k, v in buckets.items() if len(v) >= 40),
                    reverse=True)
    out = []
    used = []
    for n, hue, v in groups:
        # 与已选色相太近的桶合并跳过(同一色系不同深浅)
        if any(min(abs(hue - u), 360 - abs(hue - u)) < 40 for u in used):
            continue
        used.append(hue)
        mr = sum(p[2] for p in v) / n
        mg = sum(p[3] for p in v) / n
        mb = sum(p[4] for p in v) / n
        cols: dict[int, list[int]] = {}
        for x, y, r, g, b in v:
            cols.setdefault(x, []).append(y)
        runs: dict[int, list[tuple[float, int]]] = {}
        for x, ys in cols.items():
            ys.sort()
            rr = []
            start = prev = ys[0]
            cnt = 1
            for yy in ys[1:]:
                if yy - prev <= 2:
                    prev = yy
                    cnt += 1
                else:
                    rr.append(((start + prev) / 2, cnt))
                    start = prev = yy
                    cnt = 1
            rr.append(((start + prev) / 2, cnt))
            runs[x] = rr
        xs = sorted(runs)
        if not xs:
            continue
        # 逐列跟踪曲线: 从左端出发, 每列取离上一列最近的 y 段, 断开(重叠遮挡)允许跳过
        best_cov: dict[int, float] = {}
        best_thk: list[int] = []
        for seed in runs[xs[0]]:
            cur = seed[0]
            cov: dict[int, float] = {xs[0]: cur}
            thk = [seed[1]]
            lastx = xs[0]
            for x in xs[1:]:
                if x - lastx > 25:
                    break
                cand = min(runs[x], key=lambda rc: abs(rc[0] - cur))
                if abs(cand[0] - cur) <= 14:
                    cur = cand[0]
                    cov[x] = cur
                    thk.append(cand[1])
                    lastx = x
            if len(cov) > len(best_cov):
                best_cov, best_thk = cov, thk
        if len(best_cov) < 10:
            continue
        thick = sorted(best_thk)[len(best_thk) // 2] if best_thk else 0
        # 线性插值补齐内部缺列(遮挡/交叉处)
        kx = sorted(best_cov)
        full = dict(best_cov)
        for a, b2 in zip(kx, kx[1:]):
            if b2 - a > 1:
                for x in range(a + 1, b2):
                    full[x] = best_cov[a] + (best_cov[b2] - best_cov[a]) * (x - a) / (b2 - a)
        out.append((tuple(round(c) for c in (mr, mg, mb)), hue, full, thick))
        if len(out) >= 3:
            break
    return out


def _curvature_periods(ymap: dict[int, float], top: int = 10):
    """用曲率在候选间距上的傅里叶幅度估计数据点间距(px)"""
    c = {}
    for x, y in ymap.items():
        a, b = ymap.get(x - 1), ymap.get(x + 1)
        if a is not None and b is not None:
            c[x] = abs(a - 2 * y + b)
    if not c:
        return []
    total = sum(c.values()) or 1.0
    peaks = []
    for s10 in range(40, 1000, 2):          # 4.0 .. 100 px
        s = s10 / 10.0
        re_ = im_ = 0.0
        for x, v in c.items():
            ang = 2 * math.pi * x / s
            re_ += v * math.cos(ang)
            im_ += v * math.sin(ang)
        peaks.append((math.hypot(re_, im_) / total, s))
    peaks.sort(reverse=True)
    return peaks[:top]


def _grid_error(ymap: dict[int, float], x0: float, x1: float, n: int) -> float:
    """以 n 个等间距节点对曲线做折线拟合的平均误差(px)"""
    if n < 2:
        return 1e9
    step = (x1 - x0) / (n - 1)
    xs = sorted(ymap)

    def yat(x):
        lo = int(math.floor(x))
        a = ymap.get(lo)
        b = ymap.get(lo + 1)
        if a is None and b is None:
            best = min(xs, key=lambda q: abs(q - x))
            return ymap[best]
        if a is None:
            return b
        if b is None:
            return a
        return a + (b - a) * (x - lo)

    knots = [yat(x0 + k * step) for k in range(n)]
    err = 0.0
    for x in xs:
        x = min(max(x, x0), x1)
        t = (x - x0) / step
        i = min(n - 2, max(0, int(t)))
        f = t - i
        pred = knots[i] * (1 - f) + knots[i + 1] * f
        err += abs(pred - ymap[x])
    return err / max(1, len(xs))


def _detect_ticks(im: Image.Image, x_lo: int, x_hi: int, y_bottom: int):
    """在彩色区域下方找 x 轴轴线与刻度线, 返回刻度线 x 像素位置列表(升序)"""
    w, h = im.size
    px = im.load()
    lo, hi = max(0, x_lo - 30), min(w - 1, x_hi + 30)
    y_from = min(h - 1, y_bottom + 1)
    best_row, best_cnt = None, 0
    for y in range(y_from, min(h, y_from + int(0.25 * h) + 8)):
        cnt = sum(1 for x in range(lo, hi + 1)
                  if max(px[x, y]) < 110)
        if cnt > best_cnt:
            best_row, best_cnt = y, cnt
    if best_row is None or best_cnt < 0.4 * (hi - lo):
        return []
    ticks = {}
    for y in range(best_row + 1, min(h, best_row + 7)):
        for x in range(lo, hi + 1):
            if max(px[x, y]) < 120:
                ticks.setdefault(x, 0)
                ticks[x] += 1
    cols = sorted(x for x, c in ticks.items() if c >= 2)
    groups = []
    for x in cols:
        if groups and x - groups[-1][-1] <= 2:
            groups[-1].append(x)
        else:
            groups.append([x])
    centers = [sum(g) / len(g) for g in groups if len(g) <= 8]
    return centers


def analyze_bytes(raw: bytes) -> str:
    """分析折线图像素, 返回结构化文本报告"""
    try:
        im = Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception as e:
        return f"chart_read 失败: 无法解码图片 ({type(e).__name__}: {e})"
    w, h = im.size
    series = _pick_series(im)
    if len(series) < 2:
        return (f"[图表像素分析] 图片 {w}x{h}, 仅检测到 {len(series)} 条高饱和彩色曲线, "
                "无法做曲线间比较(可能是柱状图/单曲线/灰度图)。")
    # ---- 统一 x 跨度与节点间距 ----
    x0 = min(min(ym) for _, _, ym, _ in series)
    x1 = max(max(ym) for _, _, ym, _ in series)
    cands = []
    for _, _, ym, _ in series:
        cands.extend(_curvature_periods(ym, top=8))
    cand_s = []
    for _, s in sorted(cands, reverse=True):
        if all(abs(s - c) > 0.3 for c in cand_s):
            cand_s.append(s)
    chosen = None
    for s in cand_s:
        n = int(round((x1 - x0) / s)) + 1
        if not (3 <= n <= 200):
            continue
        errs = [_grid_error(ym, x0, x1, n) for _, _, ym, _ in series]
        if max(errs) <= 1.6:      # 折线在节点处精确, 误差应接近线宽
            if chosen is None or s > chosen[1]:
                chosen = (n, s, errs)
    if chosen is None:
        # 兜底: 取拟合误差最小的节点数(从候选里挑)
        best = None
        for s in cand_s:
            n = int(round((x1 - x0) / s)) + 1
            if not (3 <= n <= 200):
                continue
            err = max(_grid_error(ym, x0, x1, n) for _, _, ym, _ in series)
            if best is None or err < best[0]:
                best = (err, n, s)
        if best is None:
            return "[图表像素分析] 未能确定数据点网格, 请直接看图读数。"
        chosen = (best[1], best[2], [best[0]])
    n, step, _ = chosen
    step = (x1 - x0) / (n - 1)
    step_val = step if step > 0 else 1.0

    # ---- 刻度线 ----
    y_bottom = max(max(max(ym.values()), 0) for _, _, ym, _ in series)
    ticks = _detect_ticks(im, x0, x1, int(y_bottom))
    tick0 = tick_step = None
    tick_note = "未检测到 x 轴刻度线, 只能用相对位置"
    if len(ticks) >= 2:
        # 检测可能漏掉个别刻度线: 用"最小间隔当单位"做序号回归, 求更稳的起点与间距
        t0 = ticks[0]
        diffs = [ticks[i + 1] - ticks[i] for i in range(len(ticks) - 1)]
        unit = min(diffs) if diffs else 0
        if unit > 0:
            idx = [round((t - t0) / unit) for t in ticks]
            mx = sum(idx) / len(idx)
            mt = sum(ticks) / len(ticks)
            den = sum((i - mx) ** 2 for i in idx)
            if den > 0:
                step_est = sum((i - mx) * (t - mt) for i, t in zip(idx, ticks)) / den
                tick0 = mt - step_est * mx
            else:
                tick0 = ticks[0]
            tick_step = step_est if den > 0 and step_est > 0 else unit
        n_ticks_full = int(round((ticks[-1] - tick0) / tick_step)) + 1 if tick_step else 0
        tick_note = (f"x 轴检测到 {len(ticks)} 条刻度线(按等间距拟合, 共约 {n_ticks_full} 个刻度): "
                     f"最左刻度 x≈{tick0:.1f}px, 相邻刻度间距≈{tick_step:.1f}px")

    def sample(ym, x):
        lo, hi = int(math.floor(x)), int(math.ceil(x))
        vals = [ym[k] for k in (lo, hi) if k in ym]
        if vals:
            return sum(vals) / len(vals), True
        # 边缘处某条曲线尚未出现(被另一条遮挡/起点略晚): 取最近的已知列, 标记为外推
        nearest = min(ym, key=lambda q: abs(q - x))
        return ym[nearest], abs(nearest - x) <= 3

    names = "ABCDEF"
    lines = [f"[图表像素分析] 图片 {w}x{h}, 检测到 {len(series)} 条彩色曲线:"]
    for i, (col, hue, ym, thk) in enumerate(series):
        hexc = "#%02X%02X%02X" % col
        lines.append(f"  曲线{names[i]}: {_hue_name(hue)}色系 {hexc} RGB{col}, "
                     f"x 像素范围 {min(ym)}..{max(ym)}, 线宽约 {thk}px")
    lines.append(f"推断数据点: 共 {n} 个等间距节点, x 范围 {x0}..{x1}px, 节点间距 {step:.2f}px")
    lines.append(f"{tick_note}")
    lines.append("逐点读数表(y 为像素纵坐标, 越小代表数值越高):")
    lines.append("k | 相对刻度位置 | " +
                 " | ".join(f"曲线{names[i]} y" for i in range(len(series))) +
                 " | 比较")
    higher: list[str] = []
    rows = []
    for k in range(n):
        x = x0 + k * step
        sampled = [sample(ym, x) for _, _, ym, _ in series]
        vals = [v for v, _ in sampled]
        exact = [e for _, e in sampled]
        f = (x - tick0) / tick_step if tick0 is not None and tick_step else None
        fstr = f"{f:.2f}" if f is not None else f"{k + 1}"
        # 比较前两条曲线
        if not (exact[0] and exact[1]):
            cmp_txt = "该处曲线被遮挡/未覆盖, 不可比"
            rows.append(f"{k + 1} | {fstr} | " +
                        " | ".join(f"{v:.1f}" for v in vals) + f" | {cmp_txt}")
            continue
        d = vals[0] - vals[1]
        if abs(d) <= 1.5:
            cmp_txt = "近似相等"
        elif d < 0:
            cmp_txt = f"曲线A较高(+{abs(d):.1f}px)"
            higher.append(k + 1)
        else:
            cmp_txt = f"曲线B较高(+{d:.1f}px)"
        rows.append(f"{k + 1} | {fstr} | " +
                    " | ".join(f"{v:.1f}" for v in vals) + f" | {cmp_txt}")
    # 结论摘要放在表格之前: 表格 30 行较长, 先给结论避免模型漏读末尾的汇总行
    if higher:
        head_sum = [f">>> 像素级结论: 曲线A 高于 曲线B 的节点序号 k = {higher} (节点序号 k 从 1 开始, "
                    f"与下表首列一致; 换算到横轴刻度请用相对刻度位置 × 刻度间隔)"]
    else:
        head_sum = [">>> 像素级结论: 曲线A 在所有节点上都不高于 曲线B"]
    idx_tbl = next((i for i, l in enumerate(lines) if l.startswith("逐点读数表")), len(lines))
    lines[idx_tbl:idx_tbl] = head_sum
    lines.extend(rows)
    if higher:
        lines.append(f"曲线A 高于 曲线B 的节点序号 k: {higher}")
    else:
        lines.append("曲线A 在所有节点上都不高于 曲线B")
    if tick0 is not None and tick_step:
        lines.append("刻度换算: 节点 k 的横轴值 = 最左刻度标签值 + 相对刻度位置 × 刻度间隔值"
                     "(刻度标签请从图上读取; 例如最左刻度为0、间隔为5时, 相对刻度 0.40 即横轴值 2)。")
    return "\n".join(lines)


def chart_hint(raw: bytes) -> str:
    """若图片明显是折线图(细线条、2~3 条曲线、能拟合等间距节点), 返回分析报告; 否则返回空串
    用于在看图工具里自动附带像素级读数, 避免只靠视觉估算折线高低"""
    try:
        text = analyze_bytes(raw)
    except Exception:
        return ""
    if "推断数据点: 共" not in text or "无法" in text:
        return ""
    thk = [int(t) for t in re.findall(r"线宽约 (\d+)px", text)]
    if not thk or len(thk) < 2 or max(thk) > 8:
        return ""
    if "x 轴检测到" not in text:
        return ""
    return text
