"""CL 真实数据: 扫描阈值 0.30–0.50, 看每个阈值的注数和胜率。
用法: python cl_scan.py real_2h.jsonl multi_ticks.jsonl
"""
import json, sys
from math import sqrt
import numpy as np

HOLD, STEP, LOOK, PAY = 180, 100, 3.0, 0.828
segs = []
for path in sys.argv[1:]:
    bq, hi = [], []
    for line in open(path):
        try: r = json.loads(line)
        except Exception: continue
        if r[2] != "CL": continue
        if r[1] == "bn" and r[3] == "q": bq.append((r[0], (r[4] + r[5]) / 2))
        elif r[1] == "hb" and r[3] == "i": hi.append((r[0], r[4]))
    grid = np.arange(max(bq[0][0], hi[0][0]) + 1000, min(bq[-1][0], hi[-1][0]), STEP); n = len(grid)
    pick = lambda pts: np.array([p[1] for p in pts])[np.clip(np.searchsorted(np.array([p[0] for p in pts]), grid, side="right") - 1, 0, None)]
    b = np.log(pick(bq)) * 1e4; idx = np.log(pick(hi)) * 1e4
    r1 = np.concatenate([np.zeros(10), b[10:] - b[:-10]]); c = np.concatenate([[0], np.cumsum(r1 ** 2)]); w = 3000
    sigT = np.full(n, np.nan); sigT[w:] = np.sqrt((c[w:n] - c[: n - w]) / w) * sqrt(HOLD)
    L = int(LOOK * 10); cush = np.zeros(n); cush[L:] = (b[L:] - b[:-L]) - (idx[L:] - idx[:-L])
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(np.isfinite(sigT) & (sigT > 0), cush / sigT, 0)
    segs.append((grid, idx, z, cush, sigT))
hours = sum(len(s[0]) for s in segs) * STEP / 3600e3
print(f"CL 真实数据 {hours:.2f} 小时; 盈亏平衡 {100/(1+PAY):.1f}%")

def run(zt, d, gap_s):
    out = []
    for grid, idx, z, cush, sigT in segs:
        last = -10 ** 9; n = len(grid)
        for i in np.where(np.abs(z) >= zt)[0]:
            e = i + int(d * 10); x = e + HOLD * 10
            if i - last < gap_s * 10 or x >= n: continue
            last = i; o = np.sign(z[i]) * (idx[x] - idx[e])
            out.append((grid[i], 1.0 if o > 0 else (0.5 if o == 0 else 0.0), abs(cush[i]), sigT[i]))
    return out

for gap_s in (60, 180):
    print(f"\n两注至少间隔 {gap_s} 秒{' (互不重叠, 样本独立)' if gap_s == 180 else ''}:")
    print(f"{'阈值':>6s}{'注数':>6s}{'注/小时':>8s}{'延迟0.3s胜率':>13s}{'延迟1.3s胜率':>13s}{'±':>6s}{'平均垫子':>9s}")
    for zt in np.arange(0.30, 0.501, 0.02):
        a, b2 = run(zt, 0.3, gap_s), run(zt, 1.3, gap_s)
        if not a: continue
        p1, p2 = np.mean([r[1] for r in a]), np.mean([r[1] for r in b2]); m = len(a)
        print(f"{zt:6.2f}{m:6d}{m/hours:8.1f}{p1*100:12.1f}%{p2*100:12.1f}%{sqrt(p2*(1-p2)/len(b2))*100:6.1f}{np.mean([r[2] for r in a]):8.1f}bp")
print("\n逐注明细 (阈值 0.30, 间隔 60 秒, 延迟 1.3s): 时间(UTC) 结果 垫子bp 当时3分钟波动bp")
import time
for t, wv, cu, sg in run(0.30, 1.3, 60):
    print(f"  {time.strftime('%H:%M:%S', time.gmtime(t/1000))} {'赢' if wv == 1 else ('平' if wv == .5 else '输')} {cu:5.1f} {sg:5.1f}  z={cu/sg:.2f}")
