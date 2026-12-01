"""下载币安合约逐笔成交(aggTrades)到本地缓存。

用法: python fetch_hist.py CLUSDT 10     # 最近 10 天
输出: hist_<SYM>.npz  (T 毫秒时间, P 价格, Q 数量, M 是否卖方主动)
"""
import json, sys, time, urllib.request

import numpy as np

SYM = sys.argv[1]; DAYS = float(sys.argv[2]) if len(sys.argv) > 2 else 10


def get(u):
    for i in range(6):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=20))
        except Exception:
            time.sleep(2 + 2 * i)
    raise SystemExit("网络失败: " + u)


end = int(time.time() * 1000) - 60000
s = end - int(DAYS * 86400e3)
T, P, Q, M = [], [], [], []
n = 0
while s < end:
    r = get(f"https://fapi.binance.com/fapi/v1/aggTrades?symbol={SYM}&startTime={s}&endTime={min(s + 3600000, end)}&limit=1000")
    n += 1
    if r:
        T += [x["T"] for x in r]; P += [float(x["p"]) for x in r]; Q += [float(x["q"]) for x in r]; M += [x["m"] for x in r]
    s = r[-1]["T"] + 1 if len(r) == 1000 else min(s + 3600000, end)
    time.sleep(0.35)
    if n % 100 == 0:
        print(n, "请求,", len(T), "笔", flush=True)
np.savez_compressed(f"hist_{SYM}.npz", T=np.array(T), P=np.array(P), Q=np.array(Q), M=np.array(M))
print("完成", SYM, len(T), "笔,", n, "次请求")
