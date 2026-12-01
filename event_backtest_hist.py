"""事件合约回测 B：用币安 24 小时历史逐笔成交做大样本估算。

假设 HiBT 指数 = 币安价格延后 L 秒(L 取自实测)。信号 = 币安 2 秒内涨跌 >= 阈值，同向下注；
开仓价 = 下单延迟 d 后的 HiBT 指数；结算 = 再过 N 秒的 HiBT 指数。
用法: python event_backtest_hist.py CLUSDT 1.5 [小时数]
"""
import json, sys, time, urllib.request
import numpy as np

SYM = sys.argv[1]; LAG = float(sys.argv[2]); HOURS = float(sys.argv[3]) if len(sys.argv) > 3 else 24
PAYOUT = float(sys.argv[4]) if len(sys.argv) > 4 else 0.808

def get(u):
    for i in range(5):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=20))
        except Exception:
            time.sleep(1 + i)
    raise SystemExit("网络失败: " + u)

end = int(time.time() * 1000) - 60000; s = end - int(HOURS * 3600e3)
T, P = [], []
while s < end:
    r = get(f"https://fapi.binance.com/fapi/v1/aggTrades?symbol={SYM}&startTime={s}&endTime={min(s + 3600000, end)}&limit=1000")
    if not r:
        s += 3600000; continue
    T += [x["T"] for x in r]; P += [float(x["p"]) for x in r]
    s = r[-1]["T"] + 1 if len(r) == 1000 else min(s + 3600000, end)
    time.sleep(0.5)
T = np.array(T); P = np.array(P)
STEP = 100
grid = np.arange(T[0] + 1000, T[-1], STEP)
b = np.log(P[np.searchsorted(T, grid, side="right") - 1])
sh = int(LAG * 1000 / STEP)
idx = np.concatenate([np.full(sh, b[0]), b[:-sh]]) if sh else b      # HiBT 指数 ≈ 币安延后 LAG
L = 20; mv = (b[L:] - b[:-L]) * 1e4
sig1 = np.std((b[10:] - b[:-10]) * 1e4)
print(f"{SYM}: {len(T)} 笔成交, {(T[-1]-T[0])/3600e3:.1f} 小时, 1秒波动 {sig1:.2f}bp, 假设指数滞后 {LAG}s, 赔付 {PAYOUT*100:.1f}% (盈亏平衡胜率 {100/(1+PAYOUT):.1f}%)")
for hold in (60, 180):
    for d in (0.3, 1.3):
        for thr in (3, 5, 8, 12):
            last = -10 ** 9; w = []; 
            for i in np.where(np.abs(mv) >= thr)[0] + L:
                e = i + int(d * 1000 / STEP); x = e + hold * 1000 // STEP
                if i - last < 300 or x >= len(grid): continue      # 同一波行情 30 秒内只下一注
                last = i; z = np.sign(mv[i - L]) * (idx[x] - idx[e])
                w.append(1 if z > 0 else (0.5 if z == 0 else 0))
            if len(w) < 30: continue
            p = np.mean(w); n = len(w); se = (p * (1 - p) / n) ** .5
            print(f"  持有{hold:3d}s 下单延迟{d}s 阈值{thr:2d}bp: {n:5d}注 胜率 {p*100:5.1f}% ±{se*100:.1f}  每注期望 {(p*PAYOUT-(1-p))*100:+5.1f}%")
