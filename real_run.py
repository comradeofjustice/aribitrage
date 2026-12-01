"""在全部真实录制数据上跑垫子策略 (真实 HiBT 指数 + 币安报价)。

垫子 = 过去 3 秒 币安走过的幅度 − HiBT 指数走过的幅度; z = 垫子 ÷ 当时预计的 3 分钟波动。
用法: python real_run.py real_2h.jsonl multi_ticks.jsonl
"""
import json, sys, collections
from math import sqrt
import numpy as np

HOLD, STEP, LOOK = 180, 100, 3.0
PAY = {"CL": 0.828, "XAU": 0.808, "XAG": 0.808, "BTC": 0.808, "ETH": 0.800}
ZS = (0.2, 0.3, 0.5, 0.75, 1.0); DS = (0.3, 1.3)
pool = collections.defaultdict(list); hours = collections.Counter(); vol = collections.defaultdict(list)

for path in sys.argv[1:]:
    raw = collections.defaultdict(list)
    for line in open(path):
        try: r = json.loads(line)
        except Exception: continue
        if r[2] in PAY and r[1] == "bn" and r[3] == "q": raw[(r[2], "b")].append((r[0], (r[4] + r[5]) / 2))
        elif r[2] in PAY and r[1] == "hb" and r[3] == "i": raw[(r[2], "i")].append((r[0], r[4]))
    for k in PAY:
        bq, hi = raw.get((k, "b")), raw.get((k, "i"))
        if not bq or not hi or len(hi) < 200: continue
        grid = np.arange(max(bq[0][0], hi[0][0]) + 1000, min(bq[-1][0], hi[-1][0]), STEP); n = len(grid)
        pick = lambda pts: np.array([p[1] for p in pts])[np.clip(np.searchsorted(np.array([p[0] for p in pts]), grid, side="right") - 1, 0, None)]
        b = np.log(pick(bq)) * 1e4; idx = np.log(pick(hi)) * 1e4
        hours[k] += n * STEP / 3600e3
        r1 = np.concatenate([np.zeros(10), b[10:] - b[:-10]]); c = np.concatenate([[0], np.cumsum(r1 ** 2)]); w = 3000
        sigT = np.full(n, np.nan); sigT[w:] = np.sqrt((c[w:n] - c[: n - w]) / w) * sqrt(HOLD)
        vol[k].append(np.nanmedian(sigT))
        L = int(LOOK * 10); cush = np.zeros(n); cush[L:] = (b[L:] - b[:-L]) - (idx[L:] - idx[:-L])
        with np.errstate(divide="ignore", invalid="ignore"):
            z = np.where(np.isfinite(sigT) & (sigT > 0), cush / sigT, 0)
        kH = HOLD * 10
        for zt in ZS:
            for d in DS:
                last = -10 ** 9
                for i in np.where(np.abs(z) >= zt)[0]:
                    e = i + int(d * 10); x = e + kH
                    if i - last < 600 or x >= n: continue
                    last = i; s = np.sign(z[i]); o = s * (idx[x] - idx[e])
                    pool[(k, zt, d)].append((1.0 if o > 0 else (0.5 if o == 0 else 0.0), abs(cush[i]), s * (b[i] - idx[e]) - s * (b[i - L] - idx[i - L])))

print("真实数据时长(小时): " + ", ".join(f"{k} {v:.2f}" for k, v in hours.items()))
print("币安 3 分钟波动中位数(bp): " + ", ".join(f"{k} {np.mean(v):.1f}" for k, v in vol.items()))
def line(name, rows, pay):
    if len(rows) < 8: return
    w = np.array([r[0] for r in rows]); p = w.mean(); se = sqrt(p * (1 - p) / len(w))
    print(f"  {name:22s}{len(w):5d}注  胜率 {p*100:5.1f}% ±{se*100:4.1f}  下单时垫子 {np.mean([r[1] for r in rows]):4.1f}bp → 开仓时剩 {np.mean([r[2] for r in rows]):4.1f}bp  每注期望 {(p*pay-(1-p))*100:+6.1f}%  (平衡线 {100/(1+pay):.1f}%)")
for k in PAY:
    if not hours[k]: continue
    print(f"\n{k}:")
    for d in DS:
        for zt in ZS: line(f"延迟{d}s z>={zt}", pool[(k, zt, d)], PAY[k])
for grp, ks in (("慢指数品种合计 (CL+XAU+XAG)", ("CL", "XAU", "XAG")), ("加密合计 (BTC+ETH)", ("BTC", "ETH"))):
    print(f"\n{grp}:")
    for d in DS:
        for zt in ZS: line(f"延迟{d}s z>={zt}", sum((pool[(k, zt, d)] for k in ks), []), 0.808)
