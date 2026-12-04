"""校准延迟：直接用平台记的真实开仓时间和开仓价，不做任何推算。只读数据库。

先跑 `python sync_history.py` 把平台历史单同步进库，再跑本脚本。

平台的规则（由数据核对得出）
--------------------------
订单被平台接下之后，开仓时间记成【下一个整秒】，开仓价就是那一秒的指数（保留 3 位小数）。
所以“信号 → 开仓那一秒”= 落地时间 c + 等整秒（0–1 秒，平均 0.5 秒）。
  落地时间 c：信号发出 → 平台接下订单 = 本机下单动作 + 网络 + 平台处理。能优化的只有它。
  等整秒：订单落地时离下一个整秒还有多远，纯看运气，平均 0.5 秒。

c 怎么量：平台只给整秒，单看一单只知道 c 在 (开仓时间−信号−1秒, 开仓时间−信号] 里；
很多单放一起，最快的那批（落地刚好赶在整秒前）和最慢的那批减 1 秒，把 c 夹在中间。

用法
----
  python calibrate.py                 # 全部已配对的真实单
  python calibrate.py --last 100      # 最近 100 单
  python calibrate.py --since-id 254  # paper_id ≥ 254 的单（改过下单链路之后用这个）
"""
import argparse

import numpy as np

import config as C
import db

BE = 1 / (1 + C.PAYOUT)


def squeeze(delay_ms):
    """由一批“整秒开仓时间 − 起点”夹出落地时间：返回 (估计值, 抖动) 毫秒。"""
    hi = np.percentile(delay_ms, 5)             # 最快的 5%：落地后几乎不用等整秒
    lo = np.percentile(delay_ms, 95) - 1000     # 最慢的 5%：刚错过整秒，等了快 1 秒
    return (lo + hi) / 2, abs(lo - hi) / 2


def main():
    ap = argparse.ArgumentParser(description="用平台真实开仓时间校准延迟")
    ap.add_argument("--last", type=int, default=0, help="只用最近 N 单")
    ap.add_argument("--since-id", type=int, default=0, help="只用 paper_id ≥ 此值的单")
    args = ap.parse_args()

    cur = db.get()._cursor()
    try:
        cur.execute(
            "SELECT p.id, p.ts_signal_ms, r.ts_ms, r.avail_before IS NULL, o.open_ms, o.open_price, "
            "o.result, o.payout - o.amount, p.result "
            "FROM platform_orders o JOIN paper_orders p ON p.id = o.paper_id "
            "JOIN real_orders r ON r.paper_id = p.id WHERE p.id >= %s ORDER BY p.id", (args.since_id,))
    except Exception:
        raise SystemExit("库里还没有 platform_orders 表，先跑：python sync_history.py")
    rows = cur.fetchall()
    if args.last:
        rows = rows[-args.last:]
    if len(rows) < 20:
        raise SystemExit(f"已配对的真实单只有 {len(rows)} 单，至少 20 单再校准（先 python sync_history.py）。")
    pid = np.array([r[0] for r in rows])
    sig = np.array([r[1] for r in rows], float)
    click = np.array([r[2] for r in rows], float)
    click_exact = np.array([bool(r[3]) for r in rows])       # True = 点击后立刻记的时间（新下单链路）
    open_ms = np.array([r[4] for r in rows], float)
    open_px = np.array([r[5] for r in rows], float)
    res = np.array([r[6] for r in rows])
    pnl = np.array([r[7] for r in rows], float)
    paper = np.array([{"赢": 1, "输": -1, "平": 0}.get(r[8], 9) for r in rows])

    # ── 真实战绩 ──
    w, l, t = int((res == 1).sum()), int((res == -1).sum()), int((res == 0).sum())
    p = w / (w + l); se = np.sqrt(p * (1 - p) / (w + l))
    print(f"已配对真实单 {len(rows)} 单（paper_id {pid[0]}–{pid[-1]}）：{w} 赢 {l} 输 {t} 平")
    print(f"真实胜率 {p * 100:.1f}% ±{se * 100:.1f}（盈亏平衡 {BE * 100:.1f}%），真实净盈亏 {pnl.sum():+.2f}U")
    both = paper != 9
    if both.any():
        print(f"纸面记账与真实结果一致的：{int((paper[both] == res[both]).sum())}/{int(both.sum())} 单")

    # ── 延迟 ──
    d = open_ms - sig
    q = np.percentile(d, [5, 50, 95])
    c, jit = squeeze(d)
    print(f"\n信号 → 平台开仓那一秒：最快 {q[0] / 1000:.2f}s｜中位 {q[1] / 1000:.2f}s｜最慢 {q[2] / 1000:.2f}s（各去掉 5% 极端）")
    print(f"  = 落地时间 c ≈ {c / 1000:.2f}s（信号 → 平台接单，抖动约 ±{jit / 1000:.2f}s）")
    print(f"  + 等整秒 0–1s（平均 0.5s，压不掉）")
    if click_exact.sum() >= 20:
        lag = click[click_exact] - sig[click_exact]
        c2, j2 = squeeze(open_ms[click_exact] - click[click_exact])
        print(f"  其中 {int(click_exact.sum())} 单记了点击完成时刻：")
        print(f"    信号 → 点击完成（本机）：中位 {np.median(lag):.0f} ms，95% 在 {np.percentile(lag, 95):.0f} ms 内")
        print(f"    点击完成 → 平台接单（网络 + 平台）：≈ {c2 / 1000:.2f}s（±{j2 / 1000:.2f}s）")
    else:
        print("  本机占多少、平台占多少：这批单没记点击时刻，拆不开。"
              "新下单链路跑起来（real_orders.avail_before 为空的单）攒够 20 单后这里会自动拆。")

    # ── 用采集器录的指数核对开仓价，并给纸面/回测选参数 ──
    cur.execute("SELECT ts_ms, hibt FROM prices WHERE ts_ms >= %s AND hibt > 0 ORDER BY ts_ms", (int(sig[0]) - 10_000,))
    pr = cur.fetchall()
    cur.close()
    pt = np.array([r[0] for r in pr], float); ph = np.array([r[1] for r in pr], float)

    def idx_at(tms):
        k = np.clip(np.searchsorted(pt, tms, side="right") - 1, 0, None)
        ok = (tms >= pt[0]) & (tms <= pt[-1]) & (tms - pt[k] < 3000)
        return np.where(ok, ph[k], np.nan)

    tick = idx_at(open_ms + 600)                 # 那一秒的指数（库里晚 0.1–0.2 秒才出现，往后取 0.6 秒保险）
    ok = ~np.isnan(tick)
    print(f"\n开仓价核对：与“开仓那一秒的指数”相差不超过 0.001 的占 "
          f"{(np.abs(tick[ok] - open_px[ok]) <= 0.00101).mean() * 100:.0f}%（{int(ok.sum())} 单有录到指数）")
    ds = np.arange(1000, 4001, 100)
    hit = np.array([(idx_at(sig[ok] + x) == tick[ok]).mean() for x in ds])
    best = ds[hit >= hit.max() - 1e-9]
    best_d = (best[0] + best[-1]) / 2000
    print(f"纸面/回测模型（开仓价 = 信号后 d 秒时的指数）：d = {best_d:.2f}s 时取到的最常就是平台那一格（{hit.max() * 100:.0f}%）")
    print(f"→ config.py 的 ORDER_DELAY_S 现在是 {C.ORDER_DELAY_S}，按这批单应取 {best_d:.1f}"
          f"（回测：python backtest.py --delay {best_d:.1f}）")
    print("  这个 d 比“信号→开仓那一秒”大，是因为它问的是“那一刻在场的指数”，而一格指数要在场整整 1 秒。")


if __name__ == "__main__":
    main()
