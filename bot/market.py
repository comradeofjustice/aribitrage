"""行情与信号：接币安报价和 HiBT 指数，算出"垫子分数"。只读公开行情，不需要账号。"""
import asyncio, json, math, time
from collections import deque

import numpy as np
import websockets

import config as C

TICK = 0.1                                             # 采样间隔（秒）
N = int((C.VOL_WINDOW_S + C.LOOKBACK_S + 5) / TICK)    # 需要保留的采样点数


class Market:
    def __init__(self):
        self.binance = None      # 币安买一卖一中间价
        self.index = None        # HiBT 指数（事件合约的开仓价、结算价都用它）
        self.binance_at = 0.0    # 最近一次收到的时间
        self.index_at = 0.0
        self._b = deque(maxlen=N)    # 每 0.1 秒采一次：币安价的对数（单位 bp）
        self._i = deque(maxlen=N)    # 同上：HiBT 指数

    # ── 行情接入 ──────────────────────────────────────
    async def _listen(self, url, on_open, on_msg, ping=None):
        while True:                                    # 断线自动重连
            try:
                async with websockets.connect(url, open_timeout=30) as ws:
                    await on_open(ws)
                    last_ping = time.time()
                    while True:
                        try:
                            on_msg(json.loads(await asyncio.wait_for(ws.recv(), 5)))
                        except asyncio.TimeoutError:
                            pass
                        if ping and time.time() - last_ping > 10:
                            await ws.send(ping); last_ping = time.time()
            except Exception as e:
                print(f"[行情] {url.split('/')[2]} 断开：{e!r}，1 秒后重连")
                await asyncio.sleep(1)

    async def _binance(self):
        async def on_open(ws): pass

        def on_msg(m):
            self.binance = (float(m["b"]) + float(m["a"])) / 2
            self.binance_at = time.time()

        await self._listen(f"wss://fstream.binance.com/ws/{C.BINANCE_SYMBOL}@bookTicker", on_open, on_msg)

    async def _hibt(self):
        channel = f"{C.HIBT_SYMBOL}.index"

        async def on_open(ws):
            await ws.send(json.dumps({"event": "subscribe", "channel": channel}))

        def on_msg(m):
            if m.get("type") == channel:
                self.index = float(m["data"][0])
                self.index_at = time.time()

        await self._listen("wss://api.hibt0.com/ws/future/wi", on_open, on_msg,
                           ping=json.dumps({"event": "PING", "E": 99999}))

    async def _sample(self):
        while True:
            if self.fresh():
                self._b.append(math.log(self.binance) * 1e4)
                self._i.append(math.log(self.index) * 1e4)
            await asyncio.sleep(TICK)

    def start(self):
        return [asyncio.create_task(t) for t in (self._binance(), self._hibt(), self._sample())]

    # ── 状态 ──────────────────────────────────────────
    def fresh(self):
        """两边行情都在最近几秒内更新过"""
        now = time.time()
        return (self.binance and self.index
                and now - self.binance_at < C.STALE_S and now - self.index_at < C.STALE_S)

    def warmup_left(self):
        """还要预热多少秒才能出信号"""
        return max(0, (N - len(self._b)) * TICK)

    # ── 信号 ──────────────────────────────────────────
    def signal(self):
        """返回 (分数, 垫子bp, 预计3分钟波动bp)；数据不够或行情过期时返回 None。

        垫子 = 过去 LOOKBACK 秒里 币安走的幅度 − HiBT 指数走的幅度（HiBT 还没跟上的部分）
        分数 = 垫子 ÷ 预计 3 分钟波动；为正看涨，为负看跌
        """
        if len(self._b) < N or not self.fresh():
            return None
        b, i = np.array(self._b), np.array(self._i)
        k = int(C.LOOKBACK_S / TICK)
        cushion = (b[-1] - b[-1 - k]) - (i[-1] - i[-1 - k])

        per_sec = int(1 / TICK)
        returns_1s = b[per_sec:] - b[:-per_sec]              # 每秒涨跌
        vol_hold = math.sqrt(np.mean(returns_1s ** 2) * C.HOLD_S)
        if vol_hold <= 0:
            return None
        return cushion / vol_hold, cushion, vol_hold
