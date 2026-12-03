"""行情与信号（bot 专用，直连行情以求低延迟）。

为什么 bot 自己连行情
--------------------
采集器（collector.py）7×24 写库是为了历史/回测；但 bot 下单要的是**零延迟**的实时信号。
若让 bot 去读库，会受落盘+轮询延迟拖累。所以 bot 自己直连币安+HiBT websocket 出信号，
与采集器各连各的（都是公开行情，互不影响）。bot **不写 prices**——那是采集器的活，避免重复。

启动预热
--------
滚动 σ 需要 VOL_WINDOW_S 秒的历史。bot 启动时先从数据库预载最近几分钟（采集器一直在写），
立刻具备算信号的窗口，不用干等 300 秒；之后由直连行情实时续上。
"""
import asyncio, json, math, time
from collections import deque

import numpy as np
import websockets

import config as C
import db

TICK = 0.1
N = int((C.VOL_WINDOW_S + C.LOOKBACK_S + 5) / TICK)
NEED = (int(C.LOOKBACK_S / TICK) + 1) if getattr(C, "FIXED_SIGMA_BP", 0) else N


class Market:
    def __init__(self):
        self.binance = None
        self.index = None
        self.binance_at = 0.0
        self.index_at = 0.0
        self._b = deque(maxlen=N)
        self._i = deque(maxlen=N)
        self._preload()

    def _preload(self):
        """从采集器写的库里预载最近窗口，缩短预热。库空/采集器没跑也没关系，改为实时预热。"""
        try:
            rows = db.get().prices_tail(C.VOL_WINDOW_S + C.LOOKBACK_S + 5)
            for ts, bn, idx in rows:
                if bn and idx and bn > 0 and idx > 0:
                    self._b.append(math.log(bn) * 1e4)
                    self._i.append(math.log(idx) * 1e4)
            if rows:
                print(f"[行情] 从库预载 {len(rows)} 条，预热 {self.warmup_left():.0f}s（之后走直连实时）", flush=True)
        except Exception as e:
            print(f"[行情] 预载跳过：{e!r}", flush=True)

    # ── 行情接入（直连，低延迟） ────────────────────────
    async def _listen(self, url, on_open, on_msg, ping=None):
        while True:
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
            if "b" in m and "a" in m:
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
                self._b.append(math.log(self.binance) * 1e4)   # 仅内存，供算信号；prices 由采集器写
                self._i.append(math.log(self.index) * 1e4)
            await asyncio.sleep(TICK)

    def start(self):
        return [asyncio.create_task(t) for t in (self._binance(), self._hibt(), self._sample())]

    # ── 状态 ──────────────────────────────────────────
    def fresh(self):
        now = time.time()
        return (self.binance and self.index
                and now - self.binance_at < C.STALE_S and now - self.index_at < C.STALE_S)

    def warmup_left(self):
        return max(0, (NEED - len(self._b)) * TICK)

    # ── 信号 ──────────────────────────────────────────
    def signal(self):
        """返回 (分数, 垫子bp, 预计3分钟波动bp)；数据不够或行情过期时返回 None。"""
        if len(self._b) < NEED or not self.fresh():
            return None
        b, i = np.array(self._b), np.array(self._i)
        k = int(C.LOOKBACK_S / TICK)
        cushion = (b[-1] - b[-1 - k]) - (i[-1] - i[-1 - k])

        fixed = getattr(C, "FIXED_SIGMA_BP", 0)
        if fixed:
            vol_hold = float(fixed)
        else:
            per_sec = int(1 / TICK)
            returns_1s = b[per_sec:] - b[:-per_sec]
            vol_hold = math.sqrt(np.mean(returns_1s ** 2) * C.HOLD_S)
        if vol_hold <= 0:
            return None
        return cushion / vol_hold, cushion, vol_hold
