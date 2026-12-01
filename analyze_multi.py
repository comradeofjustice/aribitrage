"""逐品种分析 collect_multi.py 的录制结果：HiBT 相对基准交易所慢多少。

用法: python analyze_multi.py multi_ticks.jsonl
"""
import json, sys, collections

import numpy as np

import ast, os, re

_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'collect_multi.py')).read()
PAIRS = ast.literal_eval(re.search(r'PAIRS = (\{.*?\n\})', _src, re.S).group(1))

PATH = sys.argv[1] if len(sys.argv) > 1 else "multi_ticks.jsonl"
STEP = 100
FEE_BP = 10.0  # HiBT 双边 taker 0.05% x2

raw = collections.defaultdict(list)  # (src,key,kind) -> [(t,bid,ask)]
for line in open(PATH):
    r = json.loads(line)
    if r[3] in ("q", "i"):
        raw[(r[1] if r[1] != "by" else "bn", r[2], r[3])].append((r[0], r[4], r[5]))


def grid_of(pts, grid, col):
    ts = np.array([p[0] for p in pts]); vs = np.array([p[col] for p in pts])
    return vs[np.clip(np.searchsorted(ts, grid, side="right") - 1, 0, None)]


def xcorr(lead, follow, h=10, lo=-3000, hi=10000):
    dl = lead[h:] - lead[:-h]; df = follow[h:] - follow[:-h]
    if dl.std() == 0 or df.std() == 0:
        return None, None, None
    best = (None, -9); zero = None
    for lag in range(lo // STEP, hi // STEP + 1):
        a, b = (dl[: len(dl) - lag], df[lag:]) if lag >= 0 else (dl[-lag:], df[: len(df) + lag])
        c = np.corrcoef(a, b)[0, 1]
        if lag == 0: zero = c
        if c > best[1]: best = (lag * STEP, c)
    return best[0], best[1], zero


rows = []
for k, (hsym, bex, bsym, cat) in PAIRS.items():
    bq, hq, hi_ = raw.get(("bn", k, "q")), raw.get(("hb", k, "q")), raw.get(("hb", k, "i"))
    if not bq or not hq or len(bq) < 50 or len(hq) < 50:
        rows.append((cat, k, f"数据不足 (基准 {len(bq or [])} 条, HiBT {len(hq or [])} 条)")); continue
    t0 = max(bq[0][0], hq[0][0]) + 1000; t1 = min(bq[-1][0], hq[-1][0])
    grid = np.arange(t0, t1, STEP)
    bb, ba = grid_of(bq, grid, 1), grid_of(bq, grid, 2)
    hb, ha = grid_of(hq, grid, 1), grid_of(hq, grid, 2)
    bm, hm = np.log((bb + ba) / 2), np.log((hb + ha) / 2)
    lag, c, z = xcorr(bm, hm)
    ilag = ic = None
    if hi_ and len(hi_) > 50:
        ilag, ic, _ = xcorr(bm, np.log(grid_of(hi_, grid, 1)))
    # 事件研究: 基准 2 秒内动 >= 3bp, 看 HiBT 何时跟上一半
    k2 = 20; mv = (bm[k2:] - bm[:-k2]) * 1e4
    thr = max(3.0, np.percentile(np.abs(mv), 99))
    ev, last = [], -10 ** 9
    for i in np.where(np.abs(mv) >= thr)[0] + k2:
        if i - last >= 50 and i + 100 < len(grid): ev.append(i); last = i
    follow = ""; pnl = ""
    if len(ev) >= 5:
        ev = np.array(ev); sg = np.sign(bm[ev] - bm[ev - k2]); mvb = np.mean(sg * (bm[ev] - bm[ev - k2])) * 1e4
        f = {dt: np.mean(sg * (hm[ev + dt // STEP] - hm[ev - k2])) * 1e4 for dt in (0, 1000, 2000, 3000, 5000, 10000)}
        follow = f"{len(ev)}次 基准动{mvb:.1f}bp → HiBT已跟 0s:{f[0]:.1f} 1s:{f[1000]:.1f} 2s:{f[2000]:.1f} 3s:{f[3000]:.1f} 5s:{f[5000]:.1f} 10s:{f[10000]:.1f}"
        # 吃单进, 5 秒后吃单出
        x = ev + 50
        g = np.where(sg > 0, np.log(hb[x]) - np.log(ha[ev]), np.log(hb[ev]) - np.log(ha[x])) * 1e4
        pnl = f"毛利 {g.mean():+.1f}bp, 扣费后 {g.mean() - FEE_BP:+.1f}bp, 扣费后胜率 {np.mean(g > FEE_BP) * 100:.0f}%"
    dt_h = np.diff([p[0] for p in hq])
    rows.append((cat, k, dict(
        n=f"{(t1 - t0) / 1000:.0f}s", lag=lag, c=c, z=z, ilag=ilag, ic=ic,
        basis=f"{np.mean(hm - bm) * 1e4:+.1f}±{np.std(hm - bm) * 1e4:.1f}bp",
        sp=f"基准{np.median(ba - bb) / np.median(ba) * 1e4:.1f}/HiBT{np.median(ha - hb) / np.median(ha) * 1e4:.1f}bp",
        hz=f"{np.median(dt_h):.0f}ms", vol=f"{np.std(bm[10:] - bm[:-10]) * 1e4:.2f}bp/s", follow=follow, pnl=pnl, bench=f"{bex}:{bsym}")))

print(f"{'品类':6s}{'品种':9s}{'基准':20s}{'盘口滞后':>9s}{'相关':>6s}{'0滞后相关':>8s}{'指数滞后':>9s}{'相关':>6s}  {'基差(HiBT-基准)':18s}{'价差':22s}{'HiBT刷新':>8s} {'基准波动':>10s}")
for cat, k, d in rows:
    if isinstance(d, str):
        print(f"{cat:6s}{k:9s}{d}"); continue
    f = lambda v, s="{:+.0f}ms": s.format(v) if v is not None else "-"
    print(f"{cat:6s}{k:9s}{d['bench']:20s}{f(d['lag']):>9s}{f(d['c'], '{:.2f}'):>6s}{f(d['z'], '{:.2f}'):>8s}{f(d['ilag']):>9s}{f(d['ic'], '{:.2f}'):>6s}  {d['basis']:18s}{d['sp']:22s}{d['hz']:>8s} {d['vol']:>10s}")
print("\n== 事件研究(基准 2 秒内大幅跳动后 HiBT 的跟随) 与 模拟(HiBT 吃单进、5 秒后吃单出) ==")
for cat, k, d in rows:
    if isinstance(d, dict) and d["follow"]:
        print(f"{k:8s} {d['follow']}\n{'':8s} {d['pnl']}")
