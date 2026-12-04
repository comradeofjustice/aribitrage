"""把 MySQL 里的行情（prices 表）导出成一个压缩文件，供 Colab 训练用。只读库。

  python research/export_prices.py            # 写到 research/data/prices.npz

文件内容：ts_ms（本机收到时刻，毫秒）、binance（币安中间价）、hibt（HiBT 指数）。
数据越攒越多，想用新数据重训就重跑一次，再把文件传到 Drive 覆盖旧的。
"""
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "bot"))
import db  # noqa: E402

OUT = os.path.join(HERE, "data", "prices.npz")


def main():
    cur = db.get()._cursor()
    cur.execute("SELECT ts_ms, binance, hibt FROM prices WHERE binance > 0 AND hibt > 0 ORDER BY ts_ms")
    rows = cur.fetchall()
    cur.close()
    ts = np.array([r[0] for r in rows], np.int64)
    bn = np.array([r[1] for r in rows], np.float64)
    hb = np.array([r[2] for r in rows], np.float64)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    np.savez_compressed(OUT, ts_ms=ts, binance=bn, hibt=hb)
    hours = (ts[-1] - ts[0]) / 3.6e6
    print(f"导出 {len(ts)} 行，跨度 {hours:.1f} 小时 → {OUT}（{os.path.getsize(OUT) / 1e6:.1f} MB）")


if __name__ == "__main__":
    main()
