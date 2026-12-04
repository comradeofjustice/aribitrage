"""从 MySQL 生成 README 用的静态图（SVG，GitHub 能直接显示）。只读库。

  python research/report_charts.py        # 写到 docs/img/*.svg，并打印 README 里用到的数字

图：
  win_by_hour.svg     按钟点（GMT）合并的胜率，柱子从保本线 54.7% 出发
  pnl_by_hour.svg     按钟点合并的盈亏
  cum_pnl.svg         累计盈亏（逐单）
  open_delay.svg      信号 → 平台开仓的时间分布（时间来源）
  timeline.svg        一单的时间线示意
  a_hist.svg          a 的分布：全部配对单 vs 反转单
  flip_by_a.svg       按 a 分档的反转率
  prob_curve.svg      胜率 = Φ(m/σ) 曲线：开仓后领先 m 与胜率
"""
import bisect
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "bot"))
import config as C  # noqa: E402
import db  # noqa: E402

OUT = os.path.join(HERE, "..", "docs", "img")
BE = 1 / (1 + C.PAYOUT) * 100          # 保本胜率 54.7%

# ── 画图工具（手写 SVG，不依赖 matplotlib）────────────────
BLUE, RED, TXT, TXT2, GRID = "#257de0", "#ec4647", "#191919", "#666666", "#e8e8e8"
FONT = "-apple-system,'PingFang SC','Microsoft YaHei','Noto Sans CJK SC',sans-serif"


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Svg:
    def __init__(self, w, h, title, sub=""):
        self.w, self.h, self.parts = w, h, []
        self.text(16, 26, title, size=16, weight=600, color=TXT)
        if sub:
            self.text(16, 46, sub, size=12, color=TXT2)

    def text(self, x, y, s, size=11, color=TXT2, anchor="start", weight=400):
        self.parts.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{color}" '
                          f'text-anchor="{anchor}" font-weight="{weight}">{esc(s)}</text>')

    def line(self, x1, y1, x2, y2, color=GRID, width=1, dash=None):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                          f'stroke="{color}" stroke-width="{width}"{d}/>')

    def bar(self, x, y0, y1, w, color, opacity=1.0):
        """从 y0（基线）画到 y1，数据端 4px 圆角。"""
        h = abs(y1 - y0)
        if h < 1:
            y1 = y0 - 1 if y1 <= y0 else y0 + 1
            h = 1
        q = min(4, h, w / 2)
        x0 = x - w / 2
        if y1 < y0:   # 向上
            d = (f"M{x0:.1f},{y0:.1f}V{y1 + q:.1f}Q{x0:.1f},{y1:.1f} {x0 + q:.1f},{y1:.1f}"
                 f"H{x0 + w - q:.1f}Q{x0 + w:.1f},{y1:.1f} {x0 + w:.1f},{y1 + q:.1f}V{y0:.1f}Z")
        else:         # 向下
            d = (f"M{x0:.1f},{y0:.1f}V{y1 - q:.1f}Q{x0:.1f},{y1:.1f} {x0 + q:.1f},{y1:.1f}"
                 f"H{x0 + w - q:.1f}Q{x0 + w:.1f},{y1:.1f} {x0 + w:.1f},{y1 - q:.1f}V{y0:.1f}Z")
        self.parts.append(f'<path d="{d}" fill="{color}" fill-opacity="{opacity}"/>')

    def path(self, pts, color=BLUE, width=2):
        d = "".join(("M" if i == 0 or p is None or pts[i - 1] is None else "L") + f"{p[0]:.1f},{p[1]:.1f}"
                    for i, p in enumerate(pts) if p is not None)
        self.parts.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" '
                          f'stroke-linejoin="round" stroke-linecap="round"/>')

    def dot(self, x, y, color=BLUE, r=4.5):
        self.parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}" stroke="#fff" stroke-width="2"/>')

    def rect(self, x, y, w, h, color, opacity=1.0, rx=4):
        self.parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" '
                          f'fill="{color}" fill-opacity="{opacity}"/>')

    def save(self, name):
        body = "\n".join(self.parts)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" width="{self.w}" '
               f'height="{self.h}" font-family="{FONT}">\n<rect width="100%" height="100%" fill="#ffffff"/>\n'
               f'{body}\n</svg>\n')
        with open(os.path.join(OUT, name), "w") as f:
            f.write(svg)
        print("  写好 docs/img/" + name)


def axis_y(svg, L, R, y, ticks, fmt):
    for t in ticks:
        svg.line(L, y(t), R, y(t))
        svg.text(L - 6, y(t) + 4, fmt(t), anchor="end")


def legend(svg, x, y, items):
    for color, label, op in items:
        svg.rect(x, y - 9, 10, 10, color, op, rx=2)
        svg.text(x + 15, y, label)
        x += 15 + 12 * len(label) + 18


# ── 取数 ──────────────────────────────────────────────
def gmt(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def load():
    cur = db.get()._cursor()
    cur.execute("SELECT open_ms, amount, result, payout FROM platform_orders WHERE symbol=%s ORDER BY open_ms",
                (C.HIBT_SYMBOL,))
    plat = [(int(o), float(a), int(r), float(p)) for o, a, r, p in cur.fetchall()]
    cur.execute("""SELECT p.id, p.ts_signal_ms, p.direction, r.strike, r.settle, r.result, r.pnl, q.open_ms
                   FROM paper_orders p JOIN real_orders r ON r.paper_id=p.id
                   JOIN platform_orders q ON q.paper_id=p.id
                   WHERE r.strike IS NOT NULL ORDER BY p.ts_signal_ms""")
    paired = cur.fetchall()
    t0 = min(x[1] for x in paired) - 10_000
    t1 = max(x[1] for x in paired) + 200_000
    cur.execute("SELECT ts_ms, hibt FROM prices WHERE ts_ms BETWEEN %s AND %s AND hibt>0 ORDER BY ts_ms", (t0, t1))
    pr = cur.fetchall()
    cur.close()
    return plat, paired, [int(r[0]) for r in pr], [float(r[1]) for r in pr]


def main():
    os.makedirs(OUT, exist_ok=True)
    plat, paired, PT, PI = load()

    def idx_at(t):   # 本机 t 时刻“在场”的 HiBT 指数（3 秒内没更新算缺数据）
        j = bisect.bisect_right(PT, t) - 1
        return PI[j] if j >= 0 and t - PT[j] <= 3000 else None

    # ── 1. 平台全部单：按钟点、按天×时段、累计 ──
    by_h = defaultdict(lambda: [0, 0, 0, 0.0])   # n, win, lose, pnl
    band = defaultdict(lambda: [0, 0, 0, 0.0])
    cum, run = [], 0.0
    for o, a, r, p in plat:
        g = gmt(o)
        pnl = p - a
        for key, dct in ((g.hour, by_h),
                         ((g.strftime("%m-%d"), "02–07" if 2 <= g.hour <= 7 else "08–13" if 8 <= g.hour <= 13 else "其它"), band)):
            x = dct[key]
            x[0] += 1; x[1] += r == 1; x[2] += r == -1; x[3] += pnl
        run += pnl
        cum.append((o, run))
    n_all = len(plat); w_all = sum(r == 1 for _, _, r, _ in plat); l_all = sum(r == -1 for _, _, r, _ in plat)
    print(f"平台单 {n_all}：{w_all} 赢 {l_all} 输 {n_all - w_all - l_all} 平，胜率 {w_all / (w_all + l_all) * 100:.1f}%，"
          f"净 {run:+.2f}U，{gmt(plat[0][0]):%m-%d %H:%M} → {gmt(plat[-1][0]):%m-%d %H:%M} GMT")
    hours = sorted(by_h)
    for h in hours:
        n, w, l, p = by_h[h]
        print(f"  {h:02d}时 {n:4d} 单 胜率 {w / max(1, w + l) * 100:5.1f}% 盈亏 {p:+.2f}")
    print("按天×时段：")
    for k in sorted(band):
        n, w, l, p = band[k]
        print(f"  {k[0]} {k[1]:6s} {n:4d} 单 胜率 {w / max(1, w + l) * 100:5.1f}%±{50 / math.sqrt(max(1, w + l)):.1f} 盈亏 {p:+.2f}")
    for nm, hs in (("02–07", range(2, 8)), ("08–13", range(8, 14))):
        n = sum(by_h[h][0] for h in hs); w = sum(by_h[h][1] for h in hs); l = sum(by_h[h][2] for h in hs); p = sum(by_h[h][3] for h in hs)
        print(f"  合计 {nm}：{n} 单 胜率 {w / (w + l) * 100:.1f}%±{50 / math.sqrt(w + l):.1f} 盈亏 {p:+.2f}")

    # 图：按钟点胜率
    W, H, L, R, T, B = 900, 330, 52, 884, 78, 300
    s = Svg(W, H, "按钟点（GMT）合并的真实胜率", f"平台全部 {n_all} 单。柱子从保本线 {BE:.1f}% 出发；柱端数字是单数；颜色变淡 = 不足 20 单")
    lo, hi = 20, 100
    y = lambda v: T + (B - T) * (1 - (v - lo) / (hi - lo))
    axis_y(s, L, R, y, [20, 40, 80, 100], lambda v: f"{v}%")
    slot = (R - L) / 24
    for h in range(24):
        x = L + slot * (h + .5)
        s.text(x, B + 16, f"{h:02d}", anchor="middle")
        if h not in by_h:
            continue
        n, w, l, _ = by_h[h]
        wr = w / max(1, w + l) * 100
        up = wr >= BE
        s.bar(x, y(BE), y(wr), min(24, slot - 6), BLUE if up else RED, 1 if n >= 20 else .35)
        s.text(x, y(wr) - 5 if up else y(wr) + 13, n, anchor="middle")
    s.line(L, y(BE), R, y(BE), TXT2)
    s.text(L - 6, y(BE) + 4, f"{BE:.1f}%", anchor="end", color=TXT, weight=600)
    legend(s, 16, 66, [(BLUE, "高于保本", 1), (RED, "低于保本", 1)])
    s.save("win_by_hour.svg")

    # 图：按钟点盈亏
    s = Svg(W, 300, "按钟点（GMT）合并的真实盈亏（U）", "每注 3–5U；三天里同一个钟点的单加在一起")
    T2, B2 = 60, 270
    vals = [by_h[h][3] for h in hours]
    lo, hi = min(-100, math.floor(min(vals) / 20) * 20), max(60, math.ceil(max(vals) / 20) * 20)
    y = lambda v: T2 + (B2 - T2) * (1 - (v - lo) / (hi - lo))
    axis_y(s, L, R, y, list(range(int(lo), int(hi) + 1, 50 if hi - lo > 150 else 20)), lambda v: f"{v:+d}" if v else "0")
    for h in range(24):
        x = L + slot * (h + .5)
        s.text(x, B2 + 16, f"{h:02d}", anchor="middle")
        if h in by_h:
            v = by_h[h][3]
            s.bar(x, y(0), y(v), min(24, slot - 6), BLUE if v >= 0 else RED, 1 if by_h[h][0] >= 20 else .35)
    s.line(L, y(0), R, y(0), TXT2)
    s.save("pnl_by_hour.svg")

    # 图：累计盈亏
    s = Svg(W, 320, "累计盈亏（U，逐单）", f"{gmt(plat[0][0]):%m-%d %H:%M} → {gmt(plat[-1][0]):%m-%d %H:%M} GMT；竖线是每天 0 点")
    T3, B3 = 60, 285
    cv = [c for _, c in cum]
    lo, hi = math.floor(min(cv + [0]) / 25) * 25 - 10, math.ceil(max(cv + [0]) / 25) * 25 + 10
    y = lambda v: T3 + (B3 - T3) * (1 - (v - lo) / (hi - lo))
    ta, tb = cum[0][0], cum[-1][0]
    x = lambda t: L + (R - L) * (t - ta) / (tb - ta)
    axis_y(s, L, R, y, [v for v in range(-100, 101, 50) if lo <= v <= hi], lambda v: f"{v:+d}" if v else "0")
    day = datetime.fromtimestamp(ta / 1000, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    while True:
        day = day.fromtimestamp(day.timestamp() + 86400, timezone.utc)
        dm = day.timestamp() * 1000
        if dm > tb:
            break
        s.line(x(dm), T3, x(dm), B3, TXT2, dash="3 3")
        s.text(x(dm) + 4, T3 + 10, f"{day:%m-%d}")
    for hh in range(0, 200, 6):
        pass
    s.line(L, y(0), R, y(0), TXT2)
    pts = []
    for i, (t, c) in enumerate(cum):    # 断档超过 20 分钟就断开线
        if i and t - cum[i - 1][0] > 20 * 60_000:
            pts.append(None)
        pts.append((x(t), y(c)))
    s.path(pts)
    imax = max(range(len(cum)), key=lambda i: cum[i][1])
    s.dot(x(cum[imax][0]), y(cum[imax][1]))
    s.text(x(cum[imax][0]) + 8, y(cum[imax][1]) - 8, f"最高 {cum[imax][1]:+.2f}U（{gmt(cum[imax][0]):%m-%d %H:%M}）", color=TXT)
    s.dot(x(cum[-1][0]), y(cum[-1][1]))
    s.text(x(cum[-1][0]) - 8, y(cum[-1][1]) + 18, f"最后 {cum[-1][1]:+.2f}U", color=TXT, anchor="end")
    for frac, anc in ((0, "start"), (.25, "middle"), (.5, "middle"), (.75, "middle"), (1, "end")):
        t = ta + (tb - ta) * frac
        s.text(x(t), B3 + 16, f"{gmt(t):%m-%d %H:%M}", anchor=anc)
    s.save("cum_pnl.svg")

    # ── 2. 配对单：a、反转、开仓延迟 ──
    rows = []
    for pid, ts, d, P2, P4, rres, rpnl, om in paired:
        P1, P3 = idx_at(ts + 1300), idx_at(ts + 181_300)
        if P1 is None or P3 is None:
            continue
        P2, P4 = float(P2), float(P4)
        a = d * math.log(P2 / P1) * 1e4
        p1, p3 = round(P1, 3), round(P3, 3)
        pw = 1 if d * (p3 - p1) > 0 else (0 if p3 == p1 else -1)
        rw = {"赢": 1, "平": 0, "输": -1}[rres]
        rows.append(dict(a=a, pw=pw, rw=rw, pnl=float(rpnl), delay=(om - ts) / 1000,
                         Mp=d * math.log(P3 / P1) * 1e4, Mr=d * math.log(P4 / P2) * 1e4, b=d * math.log(P4 / P3) * 1e4))
    flips = [r for r in rows if r["pw"] == 1 and r["rw"] < 1]
    back = [r for r in rows if r["pw"] < 1 and r["rw"] == 1]

    def stats(v):
        v = sorted(v)
        m = sum(v) / len(v)
        sd = math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))
        return m, v[len(v) // 2], sd, sum(x > 0 for x in v) / len(v) * 100
    for nm, v in (("全部 a", [r["a"] for r in rows]), ("反转单 a", [r["a"] for r in flips]),
                  ("Mp", [r["Mp"] for r in rows]), ("Mr", [r["Mr"] for r in rows]), ("b", [r["b"] for r in rows])):
        m, med, sd, pos = stats(v)
        print(f"{nm}: n={len(v)} 均值 {m:+.2f}±{sd / math.sqrt(len(v)):.2f} 中位 {med:+.2f} 标准差 {sd:.2f} 为正 {pos:.0f}%")
    print(f"配对单 {len(rows)}，反转（纸面赢→实际输/平）{len(flips)}，反向（纸面没赢→实际赢）{len(back)}")
    pw_ = sum(r["pw"] == 1 for r in rows); rw_ = sum(r["rw"] == 1 for r in rows)
    print(f"纸面（1.3 秒口径）赢 {pw_}，实际赢 {rw_}")
    dl = sorted(r["delay"] for r in rows)
    print(f"信号→开仓：最小 {dl[0]:.2f}s 中位 {dl[len(dl) // 2]:.2f}s 95% {dl[int(len(dl) * .95)]:.2f}s 最大 {dl[-1]:.2f}s")

    # 图：a 分布（两面板，同一横轴）
    bw = 0.5
    edges = [-3 + bw * i for i in range(20)]   # -3 … 6.5
    def binize(v):
        c = [0] * len(edges)
        for x in v:
            i = int((min(max(x, -3), 6.99) + 3) // bw)
            c[i] += 1
        return c
    ca, cf = binize([r["a"] for r in rows]), binize([r["a"] for r in flips])
    s = Svg(W, 520, "a 的分布：全部配对单 vs 反转单",
            f"a = 纸面开仓（信号后 1.3 秒）到真实开仓之间，指数顺着下注方向又走的 bp。每根柱宽 0.5bp，两头的柱含更远的单")
    slot = (R - L) / len(edges)
    for (top, bot, cnt, color, ttl, ticks) in ((86, 260, ca, BLUE, f"全部 {len(rows)} 单", [50, 100, 150]),
                                                (330, 470, cf, RED, f"反转单 {len(flips)} 单（纸面赢、实际输或平）", [2, 4, 6])):
        mx = ticks[-1] * 1.12
        y = lambda v, top=top, bot=bot, mx=mx: bot - (bot - top) * v / mx
        axis_y(s, L, R, y, ticks, str)
        s.text(L, top - 10, ttl, color=TXT, weight=600)
        for i, c in enumerate(cnt):
            xc = L + slot * (i + .5)
            if c:
                s.bar(xc, y(0), y(c), slot - 4, color)
                if c >= (3 if color == RED else 20) or color == RED:
                    s.text(xc, y(c) - 4, c, anchor="middle")
        s.line(L, y(0), R, y(0), TXT2)
        zx = L + slot * 6
        s.line(zx, top - 4, zx, bot, TXT2, dash="3 3")
        for i, e in enumerate(edges):
            if float(e).is_integer():
                s.text(L + slot * i, bot + 15, f"{e:+.0f}" if e else "0", anchor="middle")
    s.text(R, 505, "a（bp）→ 越往右，真实开仓价被追掉得越多", anchor="end")
    s.save("a_hist.svg")

    # 图：按 a 分档的反转率
    cuts = [(-99, -0.25, "a < −0.25"), (-0.25, 0.25, "−0.25~0.25"), (0.25, 0.75, "0.25~0.75"), (0.75, 1.5, "0.75~1.5"),
            (1.5, 2.5, "1.5~2.5"), (2.5, 4, "2.5~4"), (4, 99, "a ≥ 4")]
    s = Svg(W, 330, "按 a 分档：反转率与真实胜率", "反转率 = 这一档里纸面赢、实际输或平的比例；柱下写真实胜率")
    T4, B4 = 70, 270
    y = lambda v: B4 - (B4 - T4) * v / 35
    axis_y(s, L, R, y, [10, 20, 30], lambda v: f"{v}%")
    slot = (R - L) / len(cuts)
    print("按 a 分档：")
    for i, (lo_, hi_, lab) in enumerate(cuts):
        g = [r for r in rows if lo_ <= r["a"] < hi_]
        f = sum(r["pw"] == 1 and r["rw"] < 1 for r in g)
        w = sum(r["rw"] == 1 for r in g); l = sum(r["rw"] == -1 for r in g)
        rate = f / len(g) * 100
        xc = L + slot * (i + .5)
        s.bar(xc, y(0), y(rate), 28, RED)
        s.text(xc, y(rate) - 5, f"{f} / {len(g)}", anchor="middle", color=TXT)
        s.text(xc, B4 + 16, lab, anchor="middle")
        s.text(xc, B4 + 32, f"真实胜率 {w / (w + l) * 100:.1f}%", anchor="middle")
        print(f"  {lab:12s} {len(g):4d} 单 反转 {f:2d}（{rate:4.1f}%） 真实胜率 {w / (w + l) * 100:.1f}% 盈亏 {sum(r['pnl'] for r in g):+.2f}")
    s.line(L, y(0), R, y(0), TXT2)
    s.save("flip_by_a.svg")

    # 图：信号 → 开仓延迟分布
    s = Svg(W, 300, "时间来源：信号 → 平台开仓", f"{len(rows)} 笔真实单。平台把开仓记在订单落地后的下一个整秒，所以延迟分布是“落地 1.15–1.3 秒 + 等整秒 0–1 秒”")
    T5, B5 = 60, 250
    bins = [1.0 + 0.1 * i for i in range(16)]   # 1.0–2.5
    cnt = [0] * len(bins)
    for v in dl:
        cnt[min(int((min(max(v, 1.0), 2.59) - 1.0) / 0.1), len(bins) - 1)] += 1
    mx = max(cnt) * 1.15
    y = lambda v: B5 - (B5 - T5) * v / mx
    axis_y(s, L, R, y, [20, 40, 60], str)
    slot = (R - L) / len(bins)
    for i, c in enumerate(cnt):
        xc = L + slot * (i + .5)
        if c:
            s.bar(xc, y(0), y(c), slot - 6, BLUE)
            s.text(xc, y(c) - 4, c, anchor="middle")
        s.text(L + slot * i, B5 + 16, f"{bins[i]:.1f}s", anchor="middle")
    s.line(L, y(0), R, y(0), TXT2)
    s.text(R, B5 + 34, f"中位 {dl[len(dl) // 2]:.2f}s；最后一根含 ≥2.5s 的少数单", anchor="end")
    s.save("open_delay.svg")

    # 图：一单的时间线
    s = Svg(W, 270, "一单的时间线（时间都从哪里来）", "上排是时刻（间距不按比例），下排是这一刻的数字从哪来")
    y0 = 118
    pts = [("信号 T", "bot 本机时钟", "paper_orders.ts_signal_ms", BLUE),
           ("订单落地 ≈T+1.15~1.3 秒", "平台接单", "之后等到下一个整秒", BLUE),
           ("T + 1.3 秒", "旧纸面开仓价 P1", "= 那一刻在场的指数", RED),
           ("开仓整秒 S（中位 T+1.77 秒）", "平台 open_ms，开仓价 P2", "= 第 S 秒的指数（3 位小数）", BLUE),
           ("S + 180 秒", "结算价 P4", "= 第 S+180 秒的指数", BLUE)]
    X = lambda i: 95 + i * 180
    s.line(X(0), y0, X(4), y0, TXT2, 2)
    for i, (top, l1, l2, col) in enumerate(pts):
        s.dot(X(i), y0, col)
        s.text(X(i), y0 - 16, top, anchor="middle", color=TXT, weight=600)
        s.text(X(i), y0 + 26, l1, anchor="middle", color=TXT)
        s.text(X(i), y0 + 42, l2, anchor="middle")
    s.text(16, 205, "· a = P1 → P2 之间指数顺着下注方向又走了多少。新 bot（12-03 20:35 起）纸面开仓价改取 T+2.4 秒在场的指数，约等于 P2。")
    s.text(16, 225, "· 第 S 秒的指数大约在 S+0.25 秒到达本机，写进 prices 表（本机收到时刻）。")
    s.text(16, 245, "· 所有“钟点/时段”都按 GMT（本机时钟 UTC+0）；北京时间 = GMT + 8 小时。")
    s.save("timeline.svg")

    # 图：胜率 = Φ(m/σ)
    s = Svg(W, 330, "胜率由什么决定：开仓后的领先 m", "到期涨跌 = 开仓后 10 秒内的领先 m + 之后 170 秒的随机噪声（σ≈10bp）；胜率 ≈ Φ(m/σ)")
    T6, B6 = 66, 280
    sig = 10.0
    phi = lambda z: 0.5 * (1 + math.erf(z / math.sqrt(2)))
    xm = lambda m: L + (R - L) * (m + 1) / 6
    y = lambda p: B6 - (B6 - T6) * (p - 45) / 25
    axis_y(s, L, R, y, [50, 55, 60, 65, 70], lambda v: f"{v}%")
    s.path([(xm(m / 10), y(phi(m / 10 / sig) * 100)) for m in range(-10, 51)])
    s.line(L, y(BE), R, y(BE), RED, 1, "4 3")
    s.text(R, y(BE) - 6, f"保本 {BE:.1f}%", anchor="end", color=TXT)
    mstar = sig * math.sqrt(2) * _erfinv(2 * BE / 100 - 1)
    s.dot(xm(1.2), y(phi(1.2 / sig) * 100), RED)
    s.text(xm(1.2) + 10, y(phi(1.2 / sig) * 100) + 18, f"保本需要 {mstar:.2f}bp；实测开仓后领先 ≈1.2bp", color=TXT)
    s.dot(xm(3.0), y(phi(0.3) * 100))
    s.text(xm(3.0) + 8, y(phi(0.3) * 100) - 8, f"3bp → {phi(0.3) * 100:.1f}%", color=TXT)
    for m in range(-1, 6):
        s.text(xm(m), B6 + 16, f"{m:+d}bp" if m else "0", anchor="middle")
    s.save("prob_curve.svg")
    print(f"保本领先 m* = {mstar:.3f}bp；1.2bp → {phi(1.2 / sig) * 100:.1f}%；3bp → {phi(3 / sig) * 100:.1f}%")


def _erfinv(y):
    """反误差函数（二分即可，够用）。"""
    lo, hi = -5.0, 5.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if math.erf(mid) < y:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


if __name__ == "__main__":
    main()
