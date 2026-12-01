"""同时录 Binance / Bybit / HiBT 的 CL 永续实时行情，按本机接收时间打戳。

用法: python collect.py <秒数> <输出文件.jsonl>
每行: [本机接收时间ms, 来源, 类型, 原始消息]
只读公开行情，不需要账号。
"""
import asyncio, json, sys, time

import websockets

DUR = float(sys.argv[1]) if len(sys.argv) > 1 else 600
OUT = sys.argv[2] if len(sys.argv) > 2 else "cl_ticks.jsonl"
END = time.time() + DUR
fh = open(OUT, "a", buffering=1)


def rec(src, kind, msg):
    fh.write(json.dumps([round(time.time() * 1000, 1), src, kind, msg]) + "\n")


async def run(name, url, on_open, kind_of, ping=None):
    while time.time() < END:
        try:
            async with websockets.connect(url, ping_interval=20, max_size=None) as ws:
                await on_open(ws)
                last_ping = time.time()
                while time.time() < END:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=5)
                    except asyncio.TimeoutError:
                        raw = None
                    if ping and time.time() - last_ping > 10:
                        await ws.send(ping)
                        last_ping = time.time()
                    if raw is None:
                        continue
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        msg = {"raw": str(raw)[:200]}
                    rec(name, kind_of(msg), msg)
        except Exception as e:  # 断线重连
            rec(name, "error", {"err": repr(e)})
            await asyncio.sleep(1)


async def binance_open(ws):
    pass


async def bybit_open(ws):
    await ws.send(json.dumps({"op": "subscribe", "args": ["orderbook.1.CLUSDT", "publicTrade.CLUSDT"]}))


async def hibt_open(ws):
    for ch in ("cl_usdt.deep", "cl_usdt.trade", "cl_usdt.index", "cl_usdt.ticker", "cl_usdt.marketIndex"):
        await ws.send(json.dumps({"event": "subscribe", "channel": ch}))


async def main():
    await asyncio.gather(
        run("binance",
            "wss://fstream.binance.com/stream?streams=clusdt@bookTicker/clusdt@aggTrade/clusdt@markPrice@1s",
            binance_open, lambda m: m.get("stream", "?")),
        run("bybit", "wss://stream.bybit.com/v5/public/linear", bybit_open,
            lambda m: m.get("topic", "ctl"), ping=json.dumps({"op": "ping"})),
        run("hibt", "wss://api.hibt0.com/ws/future/wi", hibt_open,
            lambda m: str(m.get("channel") or m.get("event") or m.get("type") or "?"),
            ping=json.dumps({"event": "PING", "E": 99999})),
    )


asyncio.run(main())
