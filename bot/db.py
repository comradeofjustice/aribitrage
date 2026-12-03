"""持久化数据库（系统核心）。一个永不自动删除的 SQLite 文件，监控层写价格/信号，
执行层写纸面单和真实单。以后所有回测都读这里。

四张表
------
prices       每 0.1 秒一行：币安中间价 + HiBT 指数（都带毫秒时间戳）
signals      每个监控时刻的信号内容：垫子、σ、分数、方向、是否过阈值、被哪条风控挡下
paper_orders bot“以为自己下的单” + 模拟结算（开仓价/结算价/胜负/盈亏）
real_orders  真正提交到交易所的单 + 平台返回/结算结果；paper_id 关联到对应的 paper_orders

设计
----
- 只增不删：没有任何 DELETE/DROP。换策略、重启 bot 都往同一个库里追加。
- prices 10Hz 写入会很频繁，用后台批量提交（默认攒够或每 2 秒 flush 一次），开 WAL。
- 单进程单连接（asyncio 单线程），sqlite3 同步写几行是亚毫秒级，不阻塞事件循环。
"""
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    ts_ms   INTEGER PRIMARY KEY,   -- 采样时刻（毫秒）
    binance REAL,                  -- 币安 CL 中间价
    hibt    REAL                   -- HiBT CL 指数（事件合约开仓/结算用它）
);
CREATE TABLE IF NOT EXISTS signals (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms     INTEGER,
    binance   REAL,
    hibt      REAL,
    cushion_bp REAL,               -- 垫子：币安走幅 − HiBT 走幅（bp）
    sigma_bp  REAL,                -- 当时用的 3 分钟波动（bp，滚动或固定）
    score     REAL,                -- 分数 = 垫子 ÷ σ
    direction INTEGER,             -- 分数符号：+1 看涨 / -1 看跌
    passed    INTEGER,             -- 1=过阈值，0=没过
    filtered  TEXT                 -- 风控结论：NULL/'放行' 或被挡原因
);
CREATE TABLE IF NOT EXISTS paper_orders (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_signal_ms INTEGER,          -- 信号出现时刻
    ts_open_ms   INTEGER,          -- 模拟成交时刻
    direction INTEGER,
    score     REAL,
    cushion_bp REAL,
    sigma_bp  REAL,
    stake     REAL,
    strike    REAL,                -- 开仓价（HiBT 指数）
    settle    REAL,                -- 结算价（180s 后 HiBT 指数）
    result    TEXT,                -- '赢'/'输'/'平'/NULL(未结算)
    pnl       REAL
);
CREATE TABLE IF NOT EXISTS real_orders (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms     INTEGER,             -- 提交时刻
    paper_id  INTEGER,             -- 关联 paper_orders.id
    direction INTEGER,
    stake     REAL,
    submitted INTEGER,             -- 1=确认已提交 / 0=未确认 / -1=失败
    platform_msg TEXT,             -- 平台弹窗/结果文案
    avail_before REAL,
    avail_after  REAL,
    strike    REAL,                -- 对账回填：真实开仓价
    settle    REAL,                -- 对账回填：真实结算价
    result    TEXT,                -- 对账回填：平台真实胜负
    pnl       REAL
);
CREATE INDEX IF NOT EXISTS ix_prices_ts  ON prices(ts_ms);
CREATE INDEX IF NOT EXISTS ix_signals_ts ON signals(ts_ms);
CREATE INDEX IF NOT EXISTS ix_paper_ts   ON paper_orders(ts_signal_ms);
CREATE INDEX IF NOT EXISTS ix_real_ts    ON real_orders(ts_ms);
"""


def now_ms():
    return int(time.time() * 1000)


class DB:
    def __init__(self, path, flush_every_s=2.0):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, timeout=5.0)
        self.conn.execute("PRAGMA journal_mode=WAL")       # 允许采集器写、bot 同时读
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=5000")      # 两进程同时写时排队等待，不直接报错
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._price_buf = []
        self._flush_every = flush_every_s
        self._last_flush = time.time()

    # ── 价格（高频，批量写） ──────────────────────────────
    def add_price(self, ts_ms, binance, hibt):
        self._price_buf.append((ts_ms, binance, hibt))
        if time.time() - self._last_flush >= self._flush_every:
            self.flush_prices()

    def flush_prices(self):
        if self._price_buf:
            self.conn.executemany(
                "INSERT OR REPLACE INTO prices(ts_ms,binance,hibt) VALUES(?,?,?)",
                self._price_buf)
            self.conn.commit()
            self._price_buf.clear()
        self._last_flush = time.time()

    # ── 信号（每个监控时刻一行） ──────────────────────────
    def add_signal(self, ts_ms, binance, hibt, cushion_bp, sigma_bp, score,
                   direction, passed, filtered):
        self.conn.execute(
            "INSERT INTO signals(ts_ms,binance,hibt,cushion_bp,sigma_bp,score,"
            "direction,passed,filtered) VALUES(?,?,?,?,?,?,?,?,?)",
            (ts_ms, binance, hibt, cushion_bp, sigma_bp, score,
             direction, int(passed), filtered))
        self.conn.commit()

    # ── 纸面单：下单时插桩，结算时回填 ───────────────────
    def open_paper(self, ts_signal_ms, direction, score, cushion_bp, sigma_bp, stake):
        cur = self.conn.execute(
            "INSERT INTO paper_orders(ts_signal_ms,direction,score,cushion_bp,"
            "sigma_bp,stake) VALUES(?,?,?,?,?,?)",
            (ts_signal_ms, direction, score, cushion_bp, sigma_bp, stake))
        self.conn.commit()
        return cur.lastrowid

    def settle_paper(self, paper_id, ts_open_ms, strike, settle, result, pnl):
        self.conn.execute(
            "UPDATE paper_orders SET ts_open_ms=?,strike=?,settle=?,result=?,pnl=? "
            "WHERE id=?", (ts_open_ms, strike, settle, result, pnl, paper_id))
        self.conn.commit()

    # ── 真实单：提交后写入 ───────────────────────────────
    def add_real(self, ts_ms, paper_id, direction, stake, submitted,
                 platform_msg, avail_before, avail_after):
        cur = self.conn.execute(
            "INSERT INTO real_orders(ts_ms,paper_id,direction,stake,submitted,"
            "platform_msg,avail_before,avail_after) VALUES(?,?,?,?,?,?,?,?)",
            (ts_ms, paper_id, direction, stake, submitted, platform_msg,
             avail_before, avail_after))
        self.conn.commit()
        return cur.lastrowid

    # ── 读取（bot 从采集器写的库里取行情） ────────────────
    def latest_ts(self):
        """最新一条价格的时间戳（毫秒）；空库返回 None。"""
        row = self.conn.execute("SELECT MAX(ts_ms) FROM prices").fetchone()
        return row[0] if row else None

    def prices_since(self, ts_ms):
        """取 ts_ms 之后的所有价格行 [(ts,binance,hibt), ...]，按时间升序。"""
        return self.conn.execute(
            "SELECT ts_ms,binance,hibt FROM prices WHERE ts_ms>? "
            "ORDER BY ts_ms", (ts_ms,)).fetchall()

    def prices_tail(self, seconds):
        """取最近 seconds 秒的价格行（供 bot 启动预热）。"""
        cut = now_ms() - int(seconds * 1000)
        return self.conn.execute(
            "SELECT ts_ms,binance,hibt FROM prices WHERE ts_ms>=? "
            "ORDER BY ts_ms", (cut,)).fetchall()

    def close(self):
        try:
            self.flush_prices()
            self.conn.close()
        except Exception:
            pass


_DB = None


def get(path=None):
    """进程内单例。首次调用时用 config.DB_PATH（或传入 path）创建。"""
    global _DB
    if _DB is None:
        if path is None:
            import config as C
            path = getattr(C, "DB_PATH", "data/hibt.db")
        _DB = DB(path)
    return _DB
