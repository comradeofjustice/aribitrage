"""监控采集器（容器 1，7×24 常驻）。

职责：连币安 CL 报价 + HiBT CL 指数，每 0.1 秒采样一次，把 (时间, 币安中间价, HiBT指数)
持续写进持久化数据库 prices 表。bot 开不开都在收——数据库永远有最新行情，bot 启动即可预热。

- 只读公开行情，不需要账号。
- 断线自动重连。
- 和 bot 各自独立：停 bot 不影响采集，停采集也不影响已登录的浏览器。

运行（由 ctl.sh 以常驻方式拉起）：
  python collector.py
手动前台调试：
  python collector.py            # Ctrl+C 停止
"""
import asyncio
import json
import time

import config as C
import db

TICK = 0.1                                 # 采样间隔（秒），与回测/bot 的时间网格一致
FLUSH_S = getattr(C, "COLLECTOR_FLUSH_S", 0.3)   # 多久把攒的价格落盘一次（越小 bot 读到越新）
HEARTBEAT_S = 30                           # 多久打一行心跳


class Collector:
    def __init__(self):
        self.binance = None
        self.index = None
        self.binance_at = 0.0
        self.index_at = 0.0
        self.db = db.get()
        self.db._flush_every = FLUSH_S     # 常驻采集：高频落盘，让 bot 读到近实时价格
        self.written = 0

    async def _listen(self, url, on_open, on_msg, ping=None):
        while True:
            try:
                import websockets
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
                print(f"[采集] {url.split('/')[2]} 断开：{e!r}，1 秒后重连", flush=True)
                await asyncio.sleep(1)

    async def _binance(self):
        async def on_open(ws): pass

        def on_msg(m):
            if "b" in m and "a" in m:
                self.binance = (float(m["b"]) + float(m["a"])) / 2
                self.binance_at = time.time()

        await self._listen(f"wss://fstream.binance.com/ws/{C.BINANCE_SYMBOL}@bookTicker",
                           on_open, on_msg)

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

    def fresh(self):
        now = time.time()
        return (self.binance and self.index
                and now - self.binance_at < C.STALE_S and now - self.index_at < C.STALE_S)

    async def _sample(self):
        while True:
            if self.fresh():
                self.db.add_price(db.now_ms(), self.binance, self.index)
                self.written += 1
            await asyncio.sleep(TICK)

    async def _heartbeat(self):
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            self.db.flush_prices()
            cur = self.db._cursor()
            cur.execute("SELECT COUNT(*) FROM prices")
            total = cur.fetchone()[0]
            state = "行情正常" if self.fresh() else "行情中断，等待恢复"
            bn = f"{self.binance:.3f}" if self.binance else "–"
            idx = f"{self.index:.3f}" if self.index else "–"
            print(f"[采集] {time.strftime('%m-%d %H:%M:%S')} {state}｜bn {bn} idx {idx}"
                  f"｜本次已写 {self.written}，库内合计 {total} 行", flush=True)

    async def run(self):
        cfg = self.db.cfg
        print(f"[采集] 启动监控层（容器1，7×24）｜MySQL {cfg['host']}:{cfg['port']}/{cfg['name']}｜采样 {TICK}s 写库 {FLUSH_S}s", flush=True)
        tasks = [asyncio.create_task(t) for t in
                 (self._binance(), self._hibt(), self._sample(), self._heartbeat())]
        try:
            await asyncio.gather(*tasks)
        finally:
            self.db.close()


if __name__ == "__main__":
    try:
        asyncio.run(Collector().run())
    except KeyboardInterrupt:
        print("\n[采集] 已停止", flush=True)
