"""用真实 HiBT 指数检验: z = (币安中间价 - HiBT 当前指数) / 3分钟波动, |z| 够大就同向下注。

用法: python real_test.py real_2h.jsonl
"""
import json, sys, collections
from math import sqrt
import numpy as np

HOLD = 180; STEP = 100
PAY = {"BTC": 0.808, "ETH": 0.800, "CL": 0.828, "XAU": 0.808, "XAG": 0.808}
raw = collections.defaultdict(list)
for line in open(sys.argv[1]):
    try: r = json.loads(line)
    except Exception: continue
    if r[3] in ("q", "i"): raw[(r[1], r[2], r[3])].append((r[0], r[4], r[5]))

def g(pts, grid, col):
    ts = np.array([p[0] for p in pts]); vs = np.array([p[col] for p in pts])
    return vs[np.clip(np.searchsorted(ts, grid, side="right") - 1, 0, None)]

tot = collections.defaultdict(list)
for k in PAY:
    bq, hi = raw.get(("bn", k, "q")), raw.get(("hb", k, "i"))
    if not bq or not hi: continue
    grid = np.arange(max(bq[0][0], hi[0][0]) + 1000, min(bq[-1][0], hi[-1][0]), STEP)
    b = np.log((g(bq, grid, 1) + g(bq, grid, 2)) / 2) * 1e4; ix = np.log(g(hi, grid, 1)) * 1e4
    n = len(grid); hours = n * STEP / 3600e3
    basis = b - ix
    # 基差的慢变部分(过去 60 秒中位数近似用均值)要扣掉, 否则固定价差会被当成缺口
    c = np.concatenate([[0], np.cumsum(basis)]); w = 600
    slow = np.full(n, np.nan); slow[w:] = (c[w:n] - c[: n - w]) / w
    gap = basis - slow
    r1 = np.concatenate([np.zeros(10), b[10:] - b[:-10]]); c2 = np.concatenate([[0], np.cumsum(r1 ** 2)]); w2 = 3000
    sig = np.full(n, np.nan); sig[w2:] = np.sqrt((c2[w2:n] - c2[: n - w2]) / w2)
    z = gap / (sig * sqrt(HOLD))
    res_noise = np.nanstd((basis[1800:] - basis[:-1800]))          # 基差 3 分钟漂移
    print(f"\n{k}: {hours:.2f} 小时; 币安3分钟波动 {np.nanmedian(sig)*sqrt(HOLD):.1f}bp; HiBT指数相对币安的3分钟漂移 {res_noise:.1f}bp; 盈亏平衡 {100/(1+PAY[k]):.1f}%")
    for d in (0.3, 1.3):
        for zt in (0.15, 0.25, 0.4):
            last = -10 ** 9; wins = []
            for i in np.where(np.abs(z) >= zt)[0]:
                e = i + int(d * 10); x = e + HOLD * 10
                if i - last < 600 or x >= n or i % 5: continue          # 两注至少隔 60 秒
                last = i; o = np.sign(z[i]) * (ix[x] - ix[e])
                wins.append(1.0 if o > 0 else (0.5 if o == 0 else 0.0))
            if len(wins) >= 8:
                p = np.mean(wins); m = len(wins); se = sqrt(p * (1 - p) / m)
                print(f"   延迟{d}s |z|>={zt}: {m:3d}注 ({m/hours:4.0f}/小时) 胜率 {p*100:5.1f}% ±{se*100:4.1f}  每注期望 {(p*PAY[k]-(1-p))*100:+6.1f}%")
                tot[(d, zt)] += wins
print("\n合计(5 个品种):")
for (d, zt), w in sorted(tot.items()):
    p = np.mean(w); print(f"   延迟{d}s |z|>={zt}: {len(w)}注 胜率 {p*100:.1f}% ±{sqrt(p*(1-p)/len(w))*100:.1f}")
