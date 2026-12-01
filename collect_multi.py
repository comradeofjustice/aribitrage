"""多品种版：同时录 Binance(基准) / Bybit(外汇基准) 与 HiBT 的买一卖一和 HiBT 指数。

用法: python collect_multi.py <秒数> <输出.jsonl>
每行: [本机接收ms, 来源, 品种key, 类型(q=盘口/i=指数), 买一或指数, 卖一, 交易所时间戳ms]
只读公开行情，不需要账号。
"""
import asyncio, json, sys, time

import websockets

# key: (HiBT 代码, 基准交易所, 基准代码, 品类)
PAIRS = {
    "BTC": ("btc_usdt", "binance", "BTCUSDT", "加密"),
    "ETH": ("eth_usdt", "binance", "ETHUSDT", "加密"),
    "SOL": ("sol_usdt", "binance", "SOLUSDT", "加密"),
    "XRP": ("xrp_usdt", "binance", "XRPUSDT", "加密"),
    "DOGE": ("doge_usdt", "binance", "DOGEUSDT", "加密"),
    "XAU": ("xau_usdt", "binance", "XAUUSDT", "贵金属"),
    "XAG": ("xag_usdt", "binance", "XAGUSDT", "贵金属"),
    "XPT": ("xpt_usdt", "binance", "XPTUSDT", "贵金属"),
    "CL": ("cl_usdt", "binance", "CLUSDT", "能源"),
    "NG": ("ng_usdt", "binance", "NATGASUSDT", "能源"),
    "SPX": ("spx500_usdt", "binance", "SPYUSDT", "指数"),
    "NAS": ("nas100_usdt", "binance", "QQQUSDT", "指数"),
    "MU": ("mu_usdt", "binance", "MUUSDT", "股票"),
    "SPCX": ("spcx_usdt", "binance", "SPCXUSDT", "股票"),
    "SKHYNIX": ("skhynix_usdt", "binance", "SKHYNIXUSDT", "股票"),
    "EURUSD": ("eurusd_usdt", "bybit", "EURUSDUSDT", "外汇"),
}
if len(sys.argv) > 3:  # 可选: 只录指定 key
    PAIRS = {k: v for k, v in PAIRS.items() if k in sys.argv[3].split(",")}

DUR = float(sys.argv[1]) if len(sys.argv) > 1 else 900
OUT = sys.argv[2] if len(sys.argv) > 2 else "multi_ticks.jsonl"
END = time.time() + DUR
fh = open(OUT, "a", buffering=1 << 16)
H2K = {v[0]: k for k, v in PAIRS.items()}
BN2K = {v[2]: k for k, v in PAIRS.items() if v[1] == "binance"}
BY2K = {v[2]: k for k, v in PAIRS.items() if v[1] == "bybit"}


_last = {}


def rec(*row):
    # 只在价格变化时落盘(数量变化不记), 避免文件过大
    if row[2] in ("q", "i"):
        key = row[:3]
        if _last.get(key) == row[3:5]:
            return
        _last[key] = row[3:5]
    fh.write(json.dumps([round(time.time() * 1000, 1), *row]) + "\n")


async def loop(name, url, on_open, handle, ping=None):
    while time.time() < END:
        try:
            async with websockets.connect(url, ping_interval=20, max_size=None, open_timeout=30) as ws:
                await on_open(ws)
                last = time.time()
                while time.time() < END:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=5)
                    except asyncio.TimeoutError:
                        raw = None
                    if ping and time.time() - last > 10:
                        await ws.send(ping); last = time.time()
                    if raw is None:
                        continue
                    try:
                        handle(json.loads(raw))
                    except Exception:
                        pass
        except Exception as e:
            rec(name, "-", "err", repr(e)[:120], 0, 0)
            await asyncio.sleep(1)


def on_binance(m):
    d = m.get("data", m)
    k = BN2K.get(d.get("s"))
    if k and "b" in d:
        rec("bn", k, "q", float(d["b"]), float(d["a"]), d.get("E", 0))


by_book = {}


def on_bybit(m):
    t = m.get("topic", "")
    if not t.startswith("orderbook.1."):
        return
    k = BY2K.get(t.split(".")[-1]); d = m["data"]
    if not k:
        return
    st = by_book.setdefault(k, [None, None])
    if d["b"] and float(d["b"][0][1]) > 0: st[0] = float(d["b"][0][0])
    if d["a"] and float(d["a"][0][1]) > 0: st[1] = float(d["a"][0][0])
    if st[0] and st[1]:
        rec("by", k, "q", st[0], st[1], m.get("ts", 0))


def on_hibt(m):
    t = str(m.get("type", ""))
    sym, _, ch = t.rpartition(".")
    k = H2K.get(sym)
    if not k:
        return
    d = m["data"]
    if ch == "deep" and d.get("bids") and d.get("asks"):
        rec("hb", k, "q", float(d["bids"][0]), float(d["asks"][0]), m.get("ts", 0))
    elif ch == "index":
        rec("hb", k, "i", float(d[0]), 0, int(d[1]))


async def noop(ws):
    pass


async def bybit_open(ws):
    if BY2K:
        await ws.send(json.dumps({"op": "subscribe", "args": [f"orderbook.1.{s}" for s in BY2K]}))


async def hibt_open(ws):
    for sym in H2K:
        for ch in ("deep", "index"):
            await ws.send(json.dumps({"event": "subscribe", "channel": f"{sym}.{ch}"}))


async def main():
    streams = "/".join(f"{s.lower()}@bookTicker" for s in BN2K)
    tasks = [
        loop("bn", f"wss://fstream.binance.com/stream?streams={streams}", noop, on_binance),
        loop("hb", "wss://api.hibt0.com/ws/future/wi", hibt_open, on_hibt, ping=json.dumps({"event": "PING", "E": 99999})),
    ]
    if BY2K:
        tasks.append(loop("by", "wss://stream.bybit.com/v5/public/linear", bybit_open, on_bybit, ping=json.dumps({"op": "ping"})))
    await asyncio.gather(*tasks)
    fh.flush()


asyncio.run(main())
