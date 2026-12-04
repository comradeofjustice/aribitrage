"""持久化数据库（系统核心）——MySQL 版。

数据库是一个常驻的 MySQL 服务（监听 3306），采集器往里写价格，bot 往里写信号和两种订单，
回测从里读。可以用 Navicat 等工具连 localhost:3306 直接看。

四张表
------
prices       每 0.1 秒一行：币安中间价 + HiBT 指数（都带毫秒时间戳）
signals      每个监控时刻的信号内容：垫子、σ、分数、方向、是否过阈值、被哪条风控挡
paper_orders bot“以为自己下的单” + 模拟结算
real_orders  真正提交到交易所的单 + 平台结果；paper_id 关联 paper_orders

连接参数见 config.py（DB_HOST/PORT/USER/PASSWORD/NAME），可用 HIBT_DB_* 环境变量覆盖。
"""
import time

import pymysql

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS prices (
        ts_ms   BIGINT PRIMARY KEY,
        binance DOUBLE,
        hibt    DOUBLE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS signals (
        id        BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts_ms     BIGINT,
        binance   DOUBLE,
        hibt      DOUBLE,
        cushion_bp DOUBLE,
        sigma_bp  DOUBLE,
        score     DOUBLE,
        direction INT,
        passed    TINYINT,
        filtered  VARCHAR(64),
        INDEX ix_signals_ts (ts_ms)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS paper_orders (
        id        BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts_signal_ms BIGINT,
        ts_open_ms   BIGINT,
        direction INT,
        score     DOUBLE,
        cushion_bp DOUBLE,
        sigma_bp  DOUBLE,
        stake     DOUBLE,
        strike    DOUBLE,
        settle    DOUBLE,
        result    VARCHAR(8),
        pnl       DOUBLE,
        INDEX ix_paper_ts (ts_signal_ms)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS real_orders (
        id        BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts_ms     BIGINT,
        paper_id  BIGINT,
        direction INT,
        stake     DOUBLE,
        submitted INT,
        platform_msg TEXT,
        avail_before DOUBLE,
        avail_after  DOUBLE,
        strike    DOUBLE,
        settle    DOUBLE,
        result    VARCHAR(8),
        pnl       DOUBLE,
        INDEX ix_real_ts (ts_ms),
        CONSTRAINT fk_real_paper FOREIGN KEY (paper_id) REFERENCES paper_orders(id)
    ) ENGINE=InnoDB""",
    # 纸面单 ↔ 真实单 并排对照（real_orders.paper_id → paper_orders.id）
    """CREATE OR REPLACE VIEW v_orders AS
    SELECT p.id AS paper_id, r.id AS real_id,
           FROM_UNIXTIME(p.ts_signal_ms/1000) AS signal_time_utc,
           FROM_UNIXTIME(r.ts_ms/1000) AS real_time_utc,
           p.direction, p.score, p.cushion_bp, p.sigma_bp, p.stake,
           p.strike AS paper_strike, p.settle AS paper_settle, p.result AS paper_result, p.pnl AS paper_pnl,
           r.submitted, r.platform_msg, r.avail_before, r.avail_after,
           r.strike AS real_strike, r.settle AS real_settle, r.result AS real_result, r.pnl AS real_pnl
    FROM paper_orders p LEFT JOIN real_orders r ON r.paper_id = p.id""",
]


def now_ms():
    return int(time.time() * 1000)


class DB:
    def __init__(self, cfg, flush_every_s=2.0):
        self.cfg = cfg
        self.conn = None
        self._connect()
        self._init_schema()
        self._price_buf = []
        self._flush_every = flush_every_s
        self._last_flush = time.time()

    # ── 连接（带断线重连，供 7×24 采集器用） ───────────────
    def _connect(self):
        self.conn = pymysql.connect(
            host=self.cfg["host"], port=self.cfg["port"],
            user=self.cfg["user"], password=self.cfg["password"],
            database=self.cfg["name"], autocommit=True,
            charset="utf8mb4", connect_timeout=10)

    def _cursor(self):
        try:
            self.conn.ping(reconnect=True)
        except Exception:
            self._connect()
        return self.conn.cursor()

    def _init_schema(self):
        cur = self._cursor()
        for stmt in SCHEMA:
            cur.execute(stmt)
        cur.close()

    # ── 价格（高频，批量写） ──────────────────────────────
    def add_price(self, ts_ms, binance, hibt):
        self._price_buf.append((ts_ms, binance, hibt))
        if time.time() - self._last_flush >= self._flush_every:
            self.flush_prices()

    def flush_prices(self):
        if self._price_buf:
            cur = self._cursor()
            cur.executemany(
                "REPLACE INTO prices(ts_ms,binance,hibt) VALUES(%s,%s,%s)",
                self._price_buf)
            cur.close()
            self._price_buf.clear()
        self._last_flush = time.time()

    # ── 信号 ─────────────────────────────────────────────
    def add_signal(self, ts_ms, binance, hibt, cushion_bp, sigma_bp, score,
                   direction, passed, filtered):
        cur = self._cursor()
        cur.execute(
            "INSERT INTO signals(ts_ms,binance,hibt,cushion_bp,sigma_bp,score,"
            "direction,passed,filtered) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (ts_ms, binance, hibt, cushion_bp, sigma_bp, score,
             direction, int(passed), filtered))
        cur.close()

    # ── 纸面单：下单时插桩，结算时回填 ───────────────────
    def open_paper(self, ts_signal_ms, direction, score, cushion_bp, sigma_bp, stake):
        cur = self._cursor()
        cur.execute(
            "INSERT INTO paper_orders(ts_signal_ms,direction,score,cushion_bp,"
            "sigma_bp,stake) VALUES(%s,%s,%s,%s,%s,%s)",
            (ts_signal_ms, direction, score, cushion_bp, sigma_bp, stake))
        rid = cur.lastrowid
        cur.close()
        return rid

    def settle_paper(self, paper_id, ts_open_ms, strike, settle, result, pnl):
        cur = self._cursor()
        cur.execute(
            "UPDATE paper_orders SET ts_open_ms=%s,strike=%s,settle=%s,result=%s,pnl=%s "
            "WHERE id=%s", (ts_open_ms, strike, settle, result, pnl, paper_id))
        cur.close()

    # ── 真实单 ───────────────────────────────────────────
    def add_real(self, ts_ms, paper_id, direction, stake, submitted,
                 platform_msg, avail_before, avail_after):
        cur = self._cursor()
        cur.execute(
            "INSERT INTO real_orders(ts_ms,paper_id,direction,stake,submitted,"
            "platform_msg,avail_before,avail_after) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
            (ts_ms, paper_id, direction, stake, submitted, platform_msg,
             avail_before, avail_after))
        rid = cur.lastrowid
        cur.close()
        return rid

    # ── 读取（bot 预热、回测用） ──────────────────────────
    def latest_ts(self):
        cur = self._cursor()
        cur.execute("SELECT MAX(ts_ms) FROM prices")
        row = cur.fetchone(); cur.close()
        return row[0] if row else None

    def prices_since(self, ts_ms):
        cur = self._cursor()
        cur.execute("SELECT ts_ms,binance,hibt FROM prices WHERE ts_ms>%s ORDER BY ts_ms", (ts_ms,))
        rows = cur.fetchall(); cur.close()
        return rows

    def prices_tail(self, seconds):
        cut = now_ms() - int(seconds * 1000)
        cur = self._cursor()
        cur.execute("SELECT ts_ms,binance,hibt FROM prices WHERE ts_ms>=%s ORDER BY ts_ms", (cut,))
        rows = cur.fetchall(); cur.close()
        return rows

    def close(self):
        try:
            self.flush_prices()
            self.conn.close()
        except Exception:
            pass


_DB = None


def db_config():
    """从 config.py 读连接参数，HIBT_DB_* 环境变量可覆盖。"""
    import os
    import config as C
    return {
        "host": os.environ.get("HIBT_DB_HOST", getattr(C, "DB_HOST", "127.0.0.1")),
        "port": int(os.environ.get("HIBT_DB_PORT", getattr(C, "DB_PORT", 3306))),
        "user": os.environ.get("HIBT_DB_USER", getattr(C, "DB_USER", "hibt")),
        "password": os.environ.get("HIBT_DB_PASSWORD", getattr(C, "DB_PASSWORD", "hibt_local")),
        "name": os.environ.get("HIBT_DB_NAME", getattr(C, "DB_NAME", "hibt")),
    }


def get(cfg=None):
    """进程内单例。"""
    global _DB
    if _DB is None:
        _DB = DB(cfg or db_config())
    return _DB
