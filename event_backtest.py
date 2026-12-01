"""事件合约回测 A：用实录数据。信号=币安短时跳动，开仓价=HiBT 指数(下单延迟后)，结算=N 分钟后的 HiBT 指数。

用法: python event_backtest.py multi_ticks.jsonl
"""
import ast, json, os, re, sys, collections
import numpy as np

_src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "collect_multi.py")).read()
PAIRS = ast.literal_eval(re.search(r"PAIRS = (\{.*?\n\})", _src, re.S).group(1))
STEP = 100
raw = collections.defaultdict(list)
for line in open(sys.argv[1] if len(sys.argv) > 1 else "multi_ticks.jsonl"):
    r = json.loads(line)
    if r[3] in ("q", "i"):
        raw[(r[1], r[2], r[3])].append((r[0], r[4], r[5]))

def g(pts, grid, col):
    ts = np.array([p[0] for p in pts]); vs = np.array([p[col] for p in pts])
    return vs[np.clip(np.searchsorted(ts, grid, side="right") - 1, 0, None)]

def run(hold_s, delay_ms, look_ms, thr_mult, keys):
    res = []
    for k in keys:
        bq, hi = raw.get(("bn", k, "q")), raw.get(("hb", k, "i"))
        if not bq or not hi or len(hi) < 100: continue
        grid = np.arange(max(bq[0][0], hi[0][0]) + 1000, min(bq[-1][0], hi[-1][0]), STEP)
        bm = np.log((g(bq, grid, 1) + g(bq, grid, 2)) / 2); idx = g(hi, grid, 1)
        L = look_ms // STEP; mv = bm[L:] - bm[:-L]
        thr = thr_mult * np.std(mv)
        last = -10 ** 9
        for i in np.where(np.abs(mv) >= thr)[0] + L:
            e = i + delay_ms // STEP; x = e + hold_s * 1000 // STEP
            if i - last < 100 or x >= len(grid): continue   # 同品种信号至少隔 10 秒
            last = i; s = np.sign(mv[i - L]); d = idx[x] - idx[e]
            res.append((k, 1 if s * d > 0 else (0 if s * d < 0 else 0.5), abs(mv[i - L]) * 1e4, s * (np.log(idx[e]) - np.log(idx[i - L])) * 1e4))
    return res

keys = [k for k in PAIRS if k != "EURUSD"]
print("信号: 币安在回看窗口内的涨跌 >= k 倍标准差, 同向下注; 开仓价=信号后 delay 的 HiBT 指数; 平局算半胜")
print("盈亏平衡胜率: 赔付 80.8% → 55.3%, 82.8% → 54.7%\n")
for hold in (60, 180):
    for delay in (300, 1300):
        for look in (1000, 2000):
            for mult in (3, 5):
                r = run(hold, delay, look, mult, keys)
                if len(r) < 20: continue
                w = np.mean([x[1] for x in r]); n = len(r); se = (w * (1 - w) / n) ** .5
                ev = w * 0.808 - (1 - w)
                print(f"持有{hold:3d}s 下单延迟{delay:4d}ms 回看{look}ms 阈值{mult}σ: {n:4d}笔 胜率 {w*100:5.1f}% ±{se*100:.1f}  信号均幅 {np.mean([x[2] for x in r]):.1f}bp  开仓时指数已跟 {np.mean([x[3] for x in r]):.1f}bp  每注期望 {ev*100:+.1f}%")
print("\n按品类 (持有180s, 回看2000ms, 3σ):")
cats = collections.defaultdict(list)
for k, v in PAIRS.items(): cats[v[3]].append(k)
for delay in (300, 1300):
    for c, ks in cats.items():
        r = run(180, delay, 2000, 3, ks)
        if r: print(f"  延迟{delay}ms {c}: {len(r)}笔 胜率 {np.mean([x[1] for x in r])*100:.0f}%  开仓时已跟 {np.mean([x[3] for x in r]):.1f}/{np.mean([x[2] for x in r]):.1f}bp")
