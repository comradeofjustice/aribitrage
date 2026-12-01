"""用卡尔曼滤波(局部线性趋势: 水平+斜率)回答两件事:
  1) 3 分钟方向本身能不能被趋势预测 (不靠延迟优势)
  2) 延迟优势(缺口) + 趋势, 合起来的胜率与 z 分数的对应关系

用法: python kalman_test.py hist_CLUSDT.npz 0.6 0.01
"""
import sys
from math import erf, sqrt

import numpy as np

PATH = sys.argv[1]; LAG = float(sys.argv[2]); TICK = float(sys.argv[3]); HOLD = 180
z = np.load(PATH); T, P, Q, M = z["T"], z["P"], z["Q"], z["M"]
o = np.argsort(T, kind="stable"); T, P, M = T[o], P[o], M[o]
mid = P + np.where(M, TICK / 2, -TICK / 2)
STEP = 100
grid = np.arange(T[0] + 1000, T[-1], STEP)
pos = np.searchsorted(T, grid, side="right") - 1
b = np.log(mid[pos]) * 1e4                       # 单位 bp
age = (grid - T[pos]) / 1000
s1 = b[::10]; g1 = grid[::10]; a1 = age[::10]     # 1 秒序列
r = np.diff(s1); live = a1[1:] < 20

print("== 1. 价格序列的基本统计 (1 秒采样, 仅交易活跃时段) ==")
rl = r[live]
print(f"1秒收益标准差 {rl.std():.3f}bp; 3分钟波动(随机游走推算) {rl.std()*sqrt(HOLD):.1f}bp")
for k in (1, 2, 5, 10):
    print(f"  自相关 lag{k}s: {np.corrcoef(r[:-k], r[k:])[0,1]:+.4f}", end="")
print()
for k in (2, 10, 60, 180, 600):
    rk = s1[k:] - s1[:-k]
    print(f"  方差比 VR({k}s) = {rk.var() / (k * r.var()):.3f}", end="")
print("   (1=随机游走, >1 有趋势, <1 均值回归)")
print("  过去 h 秒收益 与 未来 180 秒收益 的相关:", end="")
for h in (2, 10, 30, 60, 180, 600):
    past = s1[h:-HOLD] - s1[:-HOLD - h]; fut = s1[h + HOLD:] - s1[h:-HOLD]
    print(f"  h={h}:{np.corrcoef(past, fut)[0,1]:+.3f}", end="")
print()


def kalman_llt(y, q_lvl, q_slp, r_obs):
    """局部线性趋势卡尔曼滤波, 返回每步的 水平、斜率 估计"""
    n = len(y); lv = np.empty(n); sl = np.empty(n)
    x0, x1 = y[0], 0.0; p00, p01, p11 = 1.0, 0.0, 1e-4
    for i in range(n):
        x0 = x0 + x1                                           # 预测
        p00, p01, p11 = p00 + 2 * p01 + p11 + q_lvl, p01 + p11, p11 + q_slp
        s = p00 + r_obs; k0, k1 = p00 / s, p01 / s; e = y[i] - x0   # 更新
        x0 += k0 * e; x1 += k1 * e
        p00, p01, p11 = (1 - k0) * p00, (1 - k0) * p01, p11 - k1 * p01
        lv[i] = x0; sl[i] = x1
    return lv, sl


sig2 = rl.var(); n = len(s1); cut = int(n * 0.65)
fut = np.full(n, np.nan); fut[:-HOLD] = s1[HOLD:] - s1[:-HOLD]
okf = np.isfinite(fut) & (a1 < 20)
print("\n== 2. 卡尔曼趋势(斜率)对未来 180 秒的预测力, 样本外 ==")
print(f"{'斜率过程噪声/价格噪声':>22s}{'训练相关':>10s}{'测试相关':>10s}{'测试: 斜率最强10%时方向命中率':>28s}")
best = None
for ratio in (1e-7, 1e-6, 1e-5, 1e-4, 1e-3):
    lv, sl = kalman_llt(s1, sig2, sig2 * ratio, 0.05)
    tr = okf & (np.arange(n) < cut) & (np.arange(n) > 600); te = okf & (np.arange(n) >= cut)
    ctr = np.corrcoef(sl[tr], fut[tr])[0, 1]; cte = np.corrcoef(sl[te], fut[te])[0, 1]
    th = np.quantile(np.abs(sl[tr]), 0.9); pick = te & (np.abs(sl) >= th)
    hit = np.mean(np.sign(sl[pick]) == np.sign(fut[pick]))
    print(f"{ratio:22.0e}{ctr:+10.3f}{cte:+10.3f}{hit*100:20.1f}%  (n={pick.sum()}, 重叠样本)")
    if best is None or abs(ctr) > abs(best[1]): best = (ratio, ctr, lv, sl)
ratio, ctr, lv, sl = best
beta = np.polyfit(sl[(np.arange(n) < cut) & okf], fut[(np.arange(n) < cut) & okf], 1)[0]
print(f"训练集上最强的是 ratio={ratio:.0e}; 回归系数 beta={beta:+.1f} (若趋势能完全延续应为 +{HOLD})")

print("\n== 3. 合起来: 胜率 与 z 分数 的对应 (样本外, 模拟指数) ==")
f = np.empty_like(b); acc = b[0]; a = 1 - 0.5 ** (STEP / 1000 / 0.3)
for i in range(len(b)):
    acc += a * (b[i] - acc); f[i] = acc
sec = (grid // 1000) * 1000
idx = f[np.clip(np.searchsorted(grid, sec - LAG * 1000, side="right") - 1, 0, None)]
c1 = np.concatenate([[0], np.cumsum(r ** 2)]); w = 300
sig = np.full(n, np.nan); sig[w:] = np.sqrt((c1[w:] - c1[:-w])[: n - w] / w)   # 过去 5 分钟的每秒波动
Phi = lambda x: 0.5 * (1 + erf(x / sqrt(2)))
ii = np.arange(n) * 10                                                          # 1 秒点在 100ms 网格上的位置
for d in (0.3, 1.3):
    e = ii + int(d * 10); x = e + HOLD * 10; ok = (x < len(grid)) & np.isfinite(sig) & (sig > 1e-6) & (a1 < 20) & (np.arange(n) >= cut)
    e, x = np.clip(e, 0, len(grid) - 1), np.clip(x, 0, len(grid) - 1)
    out = idx[x] - idx[e]; gap = f[ii] - idx[ii]; sT = sig * sqrt(HOLD)
    for name, num in (("只用缺口", gap), ("缺口+卡尔曼趋势", gap + beta * sl)):
        zz = num / sT
        print(f"下单延迟 {d}s, {name}:")
        for lo, hi in ((0.1, 0.2), (0.2, 0.3), (0.3, 0.5), (0.5, 0.8), (0.8, 9)):
            m = ok & (np.abs(zz) >= lo) & (np.abs(zz) < hi) & (out != 0)
            if m.sum() < 50: continue
            win = np.mean(np.sign(zz[m]) == np.sign(out[m]))
            print(f"   |z| {lo:.1f}–{hi if hi < 9 else '∞'}: 实际胜率 {win*100:5.1f}%  理论 Φ(z) {Phi(np.mean(np.abs(zz[m])))*100:5.1f}%  占全部时间 {m.sum()/ok.sum()*100:5.2f}%")
