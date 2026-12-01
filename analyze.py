"""分析 collect.py 录下的行情：HiBT 相对 Binance/Bybit 的滞后、价差、以及扣费后能不能赚。

用法: python analyze.py cl_ticks.jsonl
"""
import json, sys

import numpy as np

PATH = sys.argv[1] if len(sys.argv) > 1 else "cl_ticks.jsonl"
STEP = 100  # ms 网格
HIBT_TAKER = 0.0005  # HiBT 合约规格里的 taker 费率

series = {k: [] for k in ("bn_bid", "bn_ask", "by_bid", "by_ask", "hb_bid", "hb_ask", "hb_idx", "bn_idx")}
hb_trades, hb_deep_ts, feed_lag = [], [], {"binance": [], "bybit": [], "hibt": []}

for line in open(PATH):
    t, src, kind, m = json.loads(line)
    if src == "binance" and kind.endswith("bookTicker"):
        d = m["data"]
        series["bn_bid"].append((t, float(d["b"]))); series["bn_ask"].append((t, float(d["a"])))
        feed_lag["binance"].append(t - d["E"])
    elif src == "binance" and "markPrice" in kind:
        series["bn_idx"].append((t, float(m["data"]["i"])))
    elif src == "bybit" and kind.startswith("orderbook"):
        d = m["data"]
        if d["b"] and float(d["b"][0][1]) > 0: series["by_bid"].append((t, float(d["b"][0][0])))
        if d["a"] and float(d["a"][0][1]) > 0: series["by_ask"].append((t, float(d["a"][0][0])))
        feed_lag["bybit"].append(t - m["ts"])
    elif src == "hibt" and kind.endswith(".deep"):
        d = m["data"]
        if d.get("bids") and d.get("asks"):
            series["hb_bid"].append((t, float(d["bids"][0]))); series["hb_ask"].append((t, float(d["asks"][0])))
            hb_deep_ts.append(t); feed_lag["hibt"].append(t - m["ts"])
    elif src == "hibt" and kind.endswith(".index"):
        series["hb_idx"].append((t, float(m["data"][0])))
    elif src == "hibt" and kind.endswith(".trade"):
        d = m["data"]
        rows = d if d and isinstance(d[0], list) else [d]
        for r in rows:
            hb_trades.append((t, float(r[0]), float(r[2])))

t0 = max(v[0][0] for v in series.values() if v) + 1000
t1 = min(v[-1][0] for v in series.values() if v)
grid = np.arange(t0, t1, STEP)


def on_grid(pts):
    ts = np.array([p[0] for p in pts]); vs = np.array([p[1] for p in pts])
    return vs[np.searchsorted(ts, grid, side="right") - 1]


g = {k: on_grid(v) for k, v in series.items() if v}
mid = {"bn": (g["bn_bid"] + g["bn_ask"]) / 2, "by": (g["by_bid"] + g["by_ask"]) / 2,
       "hb": (g["hb_bid"] + g["hb_ask"]) / 2, "hb_idx": g["hb_idx"]}

print(f"样本时长 {(t1 - t0) / 1000:.0f}s, 网格 {STEP}ms")
print("\n== 推送频率 / 传输延迟(本机时间-交易所时间戳, 含时钟误差) ==")
for k, v in feed_lag.items():
    v = np.array(v); print(f"{k:8s} 盘口推送 {len(v) / ((t1 - t0) / 1000):6.1f} 次/秒, 时间戳差 中位 {np.median(v):6.0f}ms")
print(f"HiBT 盘口推送间隔 中位 {np.median(np.diff(hb_deep_ts)):.0f}ms, p95 {np.percentile(np.diff(hb_deep_ts), 95):.0f}ms")

print("\n== 价位 / 价差 ==")
for a in ("bn", "by", "hb"):
    key = {"bn": "bn", "by": "by", "hb": "hb"}[a]
    sp = g[f"{key}_ask"] - g[f"{key}_bid"]
    print(f"{a} mid 均值 {mid[a].mean():.4f}  买卖价差 中位 {np.median(sp):.3f} ({np.median(sp) / mid[a].mean() * 1e4:.1f}bp)")
basis = mid["hb"] - mid["bn"]
print(f"HiBT-Binance 基差: 均值 {basis.mean():+.4f} std {basis.std():.4f} min {basis.min():+.3f} max {basis.max():+.3f}")
print(f"HiBT指数-Binance mid: 均值 {(mid['hb_idx'] - mid['bn']).mean():+.4f}   HiBT盘口mid-HiBT指数: 均值 {(mid['hb'] - mid['hb_idx']).mean():+.4f}   Bybit-Binance mid: 均值 {(mid['by'] - mid['bn']).mean():+.4f}")


def best_lag(lead, follow, horizon_ms=1000, max_lag_ms=6000):
    """follow(t+lag) 的变化 对 lead(t) 的变化 的相关性，找最大处。lag>0 表示 follow 落后。"""
    h = horizon_ms // STEP
    dl = lead[h:] - lead[:-h]; df = follow[h:] - follow[:-h]
    out = []
    for lag in range(-max_lag_ms // STEP, max_lag_ms // STEP + 1, 1):
        if lag >= 0: a, b = dl[: len(dl) - lag], df[lag:]
        else: a, b = dl[-lag:], df[: len(df) + lag]
        out.append((lag * STEP, np.corrcoef(a, b)[0, 1]))
    return out


print("\n== 领先/滞后 (1秒收益率互相关, 正数=后者落后) ==")
for name, lead, follow in (("Binance → HiBT 盘口mid", mid["bn"], mid["hb"]),
                           ("Binance → HiBT 指数", mid["bn"], mid["hb_idx"]),
                           ("HiBT指数 → HiBT 盘口mid", mid["hb_idx"], mid["hb"]),
                           ("Binance → Bybit", mid["bn"], mid["by"])):
    cc = best_lag(lead, follow)
    lag, c = max(cc, key=lambda x: x[1]); zero = dict(cc)[0]
    print(f"{name:26s} 峰值滞后 {lag:+5d}ms  相关 {c:.3f}  (0滞后时 {zero:.3f})")

print("\n== 事件研究: Binance 2秒内跳动 >= X 后, HiBT 的反应 ==")
k2 = 2000 // STEP
for thr in (0.03, 0.05, 0.08):
    mv = mid["bn"][k2:] - mid["bn"][:-k2]
    idx = np.where(np.abs(mv) >= thr)[0] + k2
    ev, last = [], -10 ** 9
    for i in idx:  # 去重: 事件之间至少隔 5 秒
        if i - last >= 5000 // STEP and i + 10000 // STEP < len(grid): ev.append(i); last = i
    if not ev: print(f"阈值 {thr}: 无事件"); continue
    sgn = np.sign(mid["bn"][ev] - mid["bn"][np.array(ev) - k2])
    row = []
    for dt in (0, 500, 1000, 2000, 3000, 5000, 10000):
        j = np.array(ev) + dt // STEP
        # HiBT 相对事件起点(2秒前)已经跟了多少
        row.append(f"{dt / 1000:g}s:{np.mean(sgn * (mid['hb'][j] - mid['hb'][np.array(ev) - k2])):+.3f}")
    bnmove = np.mean(sgn * (mid["bn"][ev] - mid["bn"][np.array(ev) - k2]))
    print(f"阈值 {thr}: {len(ev)} 次, Binance 平均动 {bnmove:+.3f}; HiBT mid 累计跟随 → " + "  ".join(row))

print("\n== 模拟: 看到 Binance 跳动就在 HiBT 吃单, 持有 N 秒后吃单平仓 (扣双边 taker 费) ==")
fee = 2 * HIBT_TAKER * mid["hb"].mean()
print(f"HiBT 双边手续费 ≈ {fee:.3f} 美元/桶 ({2 * HIBT_TAKER * 1e4:.0f}bp), 另加买卖价差")
for look in (500, 1000, 2000):
    kk = look // STEP
    for thr in (0.03, 0.05, 0.08):
        for delay in (0, 300):  # 下单到成交的延迟
            for hold in (2000, 5000, 10000):
                mv = mid["bn"][kk:] - mid["bn"][:-kk]
                idx = np.where(np.abs(mv) >= thr)[0] + kk
                pnl, last = [], -10 ** 9
                for i in idx:
                    e = i + delay // STEP; x = e + hold // STEP
                    if i < last or x >= len(grid): continue
                    last = x
                    if mv[i - kk] > 0: pnl.append(g["hb_bid"][x] - g["hb_ask"][e])
                    else: pnl.append(g["hb_bid"][e] - g["hb_ask"][x])
                if len(pnl) >= 5:
                    p = np.array(pnl)
                    print(f"回看{look:4d}ms 阈值{thr:.2f} 延迟{delay:3d}ms 持有{hold / 1000:2.0f}s: {len(p):3d}笔 "
                          f"毛利均值 {p.mean():+.4f} 扣费后 {p.mean() - fee:+.4f} 扣费后胜率 {np.mean(p > fee) * 100:3.0f}%")

if hb_trades:
    sz = np.array([x[2] for x in hb_trades]); px = np.array([x[1] for x in hb_trades])
    print(f"\n== HiBT 成交 ==\n{len(sz)} 笔, {len(sz) / ((t1 - t0) / 60000):.1f} 笔/分钟, 单笔张数 中位 {np.median(sz):.0f} 最大 {sz.max():.0f}, "
          f"总名义额 ≈ {np.sum(sz * px):,.0f} (若1张=1桶)")
