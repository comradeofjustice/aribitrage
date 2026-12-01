"""事件合约信号优化：动量 + 滤波 + 订单流，逻辑回归，按时间先后做样本外检验。

假设: HiBT 指数 = 币安中间价延后 LAG 秒、每秒更新一次(实测 CL 约 1.5s)。
开仓价 = 决策后 d 秒的 HiBT 指数；结算 = 再过 HOLD 秒的 HiBT 指数。
用法: python event_model.py hist_CLUSDT.npz 1.5 0.828 0.01
       (文件, 指数滞后秒, 赔付率, 最小报价单位)
"""
import sys

import numpy as np

PATH = sys.argv[1]; LAG = float(sys.argv[2]); PAYOUT = float(sys.argv[3]); TICK = float(sys.argv[4])
HOLD = 180; STEP = 100; BE = 1 / (1 + PAYOUT)
z = np.load(PATH); T, P, Q, M = z["T"], z["P"], z["Q"], z["M"]
order = np.argsort(T, kind="stable"); T, P, Q, M = T[order], P[order], Q[order], M[order]
mid = P + np.where(M, TICK / 2, -TICK / 2)        # 卖方主动成交在买一 → 中间价在上方半个 tick, 消除买卖价跳动
sgn = np.where(M, -1.0, 1.0) * Q                   # 主动买为正

grid = np.arange(T[0] + 1000, T[-1], STEP)
pos = np.searchsorted(T, grid, side="right") - 1
b = np.log(mid[pos])
age = (grid - T[pos]) / 1000.0                      # 距上一笔成交多久(秒), 用来剔除休市
cq = np.concatenate([[0], np.cumsum(Q)]); cs = np.concatenate([[0], np.cumsum(sgn)])
cumq = cq[pos + 1]; cums = cs[pos + 1]


def ema(x, half_s):
    a = 1 - 0.5 ** (STEP / 1000 / half_s); out = np.empty_like(x); acc = x[0]
    for i in range(len(x)):
        acc += a * (x[i] - acc); out[i] = acc
    return out


f = ema(b, 0.3)                                     # 快滤波: 当前公允价估计
sec = (grid // 1000) * 1000                          # HiBT 指数每秒更新一次
src = np.searchsorted(grid, sec - LAG * 1000, side="right") - 1
idx = f[np.clip(src, 0, None)]                      # 模拟的 HiBT 指数


def _peak(lead, follow):
    dl = lead[10:] - lead[:-10]; df = follow[10:] - follow[:-10]; best = (0, -9)
    for lg in range(0, 61):
        c = np.corrcoef(dl[: len(dl) - lg], df[lg:])[0, 1] if lg else np.corrcoef(dl, df)[0, 1]
        if c > best[1]: best = (lg * STEP, c)
    return best


_pk = _peak(b, idx)
print(f"校准: 模拟指数相对币安的互相关峰值滞后 {_pk[0]}ms (实测目标约 1500ms), 相关 {_pk[1]:.2f}")


def lagv(x, s):
    k = int(s * 1000 / STEP); return np.concatenate([np.full(k, x[0]), x[:-k]])


r1 = np.concatenate([np.zeros(10), f[10:] - f[:-10]])            # 1 秒收益
c1 = np.concatenate([[0], np.cumsum(r1 ** 2)])
k300 = 3000
var = (c1[k300:] - c1[:-k300]) / k300 * 10                         # 过去 5 分钟的每秒方差(100ms 采样的 1s 收益, 重叠校正)
sig = np.sqrt(np.concatenate([np.full(k300 - 1, np.nan), var]) / 10)
sigT = sig * np.sqrt(HOLD)

names, cols = [], []
names.append("可见缺口(公允价-当前指数)"); cols.append((f - idx) / sigT)
for h in (0.5, 1, 2, 5, 10, 30, 60, 300):
    names.append(f"动量{h}s"); cols.append((f - lagv(f, h)) / (sig * np.sqrt(h)))
for h in (2, 10, 60):
    dq = cumq - lagv(cumq, h); ds = cums - lagv(cums, h)
    names.append(f"订单流{h}s"); cols.append(np.where(dq > 0, ds / np.maximum(dq, 1e-12), 0))
names.append("成交放量(2s对60s)"); burst = (cumq - lagv(cumq, 2)) / np.maximum((cumq - lagv(cumq, 60)) / 30, 1e-12)
X = np.column_stack(cols)
Xb = np.column_stack([X, X[:, 0] * np.log1p(burst), X[:, 3] * np.log1p(burst)])
names = names[:-1] + ["缺口×放量", "动量2s×放量"]

dec = np.arange(k300 + 100, len(grid) - (HOLD + 3) * 1000 // STEP, 5)   # 每 0.5 秒一个决策点
ok = (age[dec] < 20) & np.isfinite(sigT[dec]) & (sig[dec] > 1e-6)
dec = dec[ok]
split_t = grid[0] + 0.65 * (grid[-1] - grid[0])
tr = grid[dec] < split_t; te = ~tr
print(f"数据 {(T[-1]-T[0])/86400e3:.1f} 天, {len(T)} 笔; 决策点 训练 {tr.sum()} / 测试 {te.sum()}; 盈亏平衡胜率 {BE*100:.1f}%")


def fit(Xt, y, l2=1.0):
    w = np.zeros(Xt.shape[1])
    for _ in range(25):
        p = 1 / (1 + np.exp(-Xt @ w)); g = Xt.T @ (p - y) + l2 * w
        H = (Xt * (p * (1 - p))[:, None]).T @ Xt + l2 * np.eye(len(w))
        w -= np.linalg.solve(H, g)
    return w


def evaluate(score, d_idx, e, x, thr, gap_s=60):
    """score>0 买涨; |score|>=thr 才下注; 两注至少隔 gap_s 秒. 返回 (注数, 胜率)"""
    cand = np.where(np.abs(score) >= thr)[0]; wins = []; last = -1e18
    for j in cand:
        t = grid[d_idx[j]]
        if t - last < gap_s * 1000: continue
        last = t; dlt = np.sign(score[j]) * (idx[x[j]] - idx[e[j]])
        wins.append(1.0 if dlt > 0 else (0.5 if dlt == 0 else 0.0))
    return len(wins), (np.mean(wins) if wins else np.nan)


days_te = (grid[-1] - split_t) / 86400e3
for d in (0.3, 1.3):
    e = dec + int(d * 1000 / STEP); x = e + HOLD * 1000 // STEP
    yraw = idx[x] - idx[e]; lab = yraw != 0
    mu, sd = Xb[dec][tr].mean(0), Xb[dec][tr].std(0) + 1e-12
    Z = np.clip(Xb[dec] / sd, -8, 8)                                 # 不减均值, 保持涨跌对称
    w = fit(Z[tr & lab], (yraw[tr & lab] > 0).astype(float), l2=10.0)
    print(f"\n===== 下单延迟 {d}s =====")
    print("特征权重(标准化后, 正=顺向): " + ", ".join(f"{n}:{v:+.3f}" for n, v in zip(names, w)))
    sc_model = Z @ w
    base = (f[dec] - lagv(f, 2)[dec]) * 1e4                           # 基线: 只看 2 秒涨跌(bp)
    gap_only = Z[:, 0]
    print(f"{'方法':26s}{'注/天':>7s}{'胜率':>8s}{'±':>5s}{'每注期望':>9s}{'日期望(每注100U)':>16s}")
    for label, sc, thrs in (("基线: 2秒涨跌>=X bp", base, (3, 5, 8)),
                            ("仅缺口 z>=X", gap_only, None),
                            ("模型(动量+滤波+订单流)", sc_model, None)):
        if thrs is None:                                              # 阈值只在训练集上定: 取训练集 |score| 的分位数
            a = np.abs(sc[tr]); thrs = [np.quantile(a, q) for q in (0.99, 0.997, 0.999, 0.9997)]
        for th in thrs:
            n, p = evaluate(sc[te], dec[te], e[te], x[te], th)
            if n < 20: continue
            se = (p * (1 - p) / n) ** .5; ev = p * PAYOUT - (1 - p)
            print(f"{label:22s} 阈{th:6.2f}{n/days_te:7.1f}{p*100:7.1f}%{se*100:5.1f}{ev*100:+8.1f}%{ev*100*n/days_te:+13.0f} U")
