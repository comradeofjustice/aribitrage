"""CL 事件合约(3 分钟)回测：先统计币安 3 分钟波动，再按波动选垫子厚度。

垫子 = 过去 3 秒里 币安走过的幅度 − HiBT 指数走过的幅度 (即 HiBT 还没跟上的部分)。
垫子 >= 阈值就同向下注；开仓价 = 下单延迟后的 HiBT 指数；结算 = 180 秒后的 HiBT 指数。

用法:
  python cl_backtest.py sim  hist_CLUSDT.npz      # 币安 2 天历史 + 模拟的 HiBT 指数
  python cl_backtest.py real real_2h.jsonl CL     # 实录的币安报价 + 真实 HiBT 指数
"""
import json, sys
from math import sqrt

import numpy as np

MODE, PATH = sys.argv[1], sys.argv[2]
HOLD, STEP, PAYOUT, LOOK = 180, 100, 0.828, 3.0
BE = 1 / (1 + PAYOUT)

if MODE == "sim":
    z = np.load(PATH); T, P, M = z["T"], z["P"], z["M"]
    o = np.argsort(T, kind="stable"); T, P, M = T[o], P[o], M[o]
    mid = P + np.where(M, 0.005, -0.005)                       # 还原中间价
    grid = np.arange(T[0] + 1000, T[-1], STEP)
    pos = np.searchsorted(T, grid, side="right") - 1
    b = np.log(mid[pos]) * 1e4; age = (grid - T[pos]) / 1000
    f = np.empty_like(b); acc = b[0]; a = 1 - 0.5 ** (STEP / 1000 / 0.3)
    for i in range(len(b)):
        acc += a * (b[i] - acc); f[i] = acc
    sec = (grid // 1000) * 1000                                 # 模拟指数: 延后并每秒更新, 已校准到整体慢 1.5 秒
    idx = f[np.clip(np.searchsorted(grid, sec - 600, side="right") - 1, 0, None)]
    b = f
else:
    KEY = sys.argv[3]; bq, hi = [], []
    for line in open(PATH):
        try: r = json.loads(line)
        except Exception: continue
        if r[2] != KEY: continue
        if r[1] == "bn" and r[3] == "q": bq.append((r[0], (r[4] + r[5]) / 2))
        elif r[1] == "hb" and r[3] == "i": hi.append((r[0], r[4]))
    grid = np.arange(max(bq[0][0], hi[0][0]) + 1000, min(bq[-1][0], hi[-1][0]), STEP)
    pick = lambda pts: np.array([p[1] for p in pts])[np.clip(np.searchsorted(np.array([p[0] for p in pts]), grid, side="right") - 1, 0, None)]
    b = np.log(pick(bq)) * 1e4; idx = np.log(pick(hi)) * 1e4; age = np.zeros(len(grid))

n = len(grid); days = n * STEP / 86400e3
live = age < 20
print(f"数据: {days*24:.1f} 小时 ({'模拟指数' if MODE == 'sim' else '真实 HiBT 指数'})")

# ---------- 1. 币安 3 分钟涨跌幅统计 ----------
k = HOLD * 1000 // STEP
mv = np.abs(b[k:] - b[:-k])[live[k:]][::50]                       # 每 5 秒取一个 3 分钟窗口
print("\n== 1. 币安 CL 的 3 分钟涨跌幅 (单位 bp, 1bp=0.01%) ==")
print(f"平均绝对涨跌 {mv.mean():.1f}  中位数 {np.median(mv):.1f}  标准差(σ) {sqrt(np.mean(mv**2)):.1f}")
print("分位数: " + "  ".join(f"{q}%:{np.percentile(mv, q):.1f}" for q in (25, 50, 75, 90, 95, 99)))
sig3 = sqrt(np.mean(mv ** 2))
if MODE == "sim":
    hrs = ((grid[k:][live[k:]][::50] // 3600000) % 24).astype(int)
    print("按小时(UTC)的 3 分钟 σ: " + " ".join(f"{h:02d}h:{sqrt(np.mean(mv[hrs == h]**2)):.0f}" for h in range(24) if (hrs == h).sum() > 50))

# 滚动波动: 过去 10 分钟的每秒波动 → 预计 3 分钟波动
r1 = np.concatenate([np.zeros(10), b[10:] - b[:-10]]); c = np.concatenate([[0], np.cumsum(r1 ** 2)]); w = 6000
sigT = np.full(n, np.nan); sigT[w:] = np.sqrt((c[w:n] - c[: n - w]) / w) * sqrt(HOLD)

# ---------- 2. 垫子与回测 ----------
L = int(LOOK * 1000 / STEP)
cush = np.zeros(n); cush[L:] = (b[L:] - b[:-L]) - (idx[L:] - idx[:-L])


def run(score, thr, d, gap_s=60):
    wins, left, last = [], [], -10 ** 9
    for i in np.where((np.abs(score) >= thr) & live)[0]:
        e = i + int(d * 1000 / STEP); x = e + k
        if i - last < gap_s * 1000 // STEP or x >= n or i < w: continue
        last = i; s = np.sign(score[i]); o = s * (idx[x] - idx[e])
        wins.append(1.0 if o > 0 else (0.5 if o == 0 else 0.0))
        left.append(s * (b[i] - idx[e]) - s * (b[i - L] - idx[i - L]))    # 开仓那一刻还剩多少垫子
    return np.array(wins), np.array(left)


def show(title, score, thrs, fmt):
    print(f"\n{title}")
    print(f"{'阈值':>14s}{'延迟':>6s}{'注数':>6s}{'注/天':>7s}{'胜率':>8s}{'±':>5s}{'开仓时剩余垫子':>10s}{'每注期望':>9s}{'每天(每注500U)':>14s}")
    for th in thrs:
        for d in (0.3, 1.3):
            wv, lf = run(score, th, d)
            if len(wv) < 10: continue
            p = wv.mean(); se = sqrt(p * (1 - p) / len(wv)); ev = p * PAYOUT - (1 - p)
            print(f"{fmt(th):>14s}{d:5.1f}s{len(wv):6d}{len(wv)/days:7.0f}{p*100:7.1f}%{se*100:5.1f}{lf.mean():9.1f}bp{ev*100:+8.1f}%{ev*500*len(wv)/days:+12.0f} U")


print(f"\n== 2. 回测 (3 分钟档, 赔付 {PAYOUT*100:.1f}%, 盈亏平衡 {BE*100:.1f}%, 两注至少隔 60 秒) ==")
show("A. 固定垫子厚度 (按全样本 3 分钟 σ=%.1fbp 的比例)" % sig3, cush,
     [sig3 * x for x in (0.2, 0.3, 0.4, 0.5, 0.75, 1.0)], lambda t: f"{t:.1f}bp({t/sig3:.2f}σ)")
with np.errstate(divide="ignore", invalid="ignore"):
    zs = np.where(np.isfinite(sigT) & (sigT > 0), cush / sigT, 0)
show("B. 自适应垫子 (垫子 ÷ 当时的预计 3 分钟波动)", zs, [0.2, 0.3, 0.4, 0.5, 0.75, 1.0], lambda t: f"z>={t:.2f}")
