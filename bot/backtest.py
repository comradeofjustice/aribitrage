"""回测：直接读持久化数据库（prices 表）里积累的真实行情，按 4 个旋钮复算盈亏。

与线上 bot 用的是同一套定义：
  垫子 = 过去 LOOKBACK 秒 币安走幅 − HiBT 指数走幅（bp）
  分数 = 垫子 ÷ σ（σ 固定或滚动，由 FIXED_SIGMA_BP 决定）
  |分数| ≥ THRESHOLD 且过冷却就同向下注；延迟后按 HiBT 指数开仓，HOLD_S 后按指数结算。

用法
----
  python backtest.py              # 用 config.py 当前参数跑一遍
  python backtest.py --scan       # 扫 垫子门槛 × 冷却，找最赚组合
  python backtest.py --delay 1.3  # 指定下单延迟秒数（默认用 config.ORDER_DELAY_S）
"""
import argparse
import sqlite3
from math import sqrt

import numpy as np

import config as C

STEP_MS = 100                     # 回测时间网格（毫秒）= 线上采样 TICK
GAP_S = 3                          # 相邻样本超过这么久就算断档，切成两段分别回测（避免跨空档前向填充污染）
PAYOUT = C.PAYOUT
BE = 1 / (1 + PAYOUT)             # 盈亏平衡胜率


def load_segments(db_path):
    """从 prices 表取行情，按断档切成多个连续段，各自重采样到均匀 100ms 网格。
    返回 [(grid, b_bp, idx_bp), ...] 和 总小时数。"""
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT ts_ms,binance,hibt FROM prices "
                        "WHERE binance>0 AND hibt>0 ORDER BY ts_ms").fetchall()
    conn.close()
    if len(rows) < 100:
        raise SystemExit(f"数据库 {db_path} 里行情样本太少（{len(rows)} 行），先让采集器/bot 跑一会儿。")
    t = np.array([r[0] for r in rows], float)
    bn = np.array([r[1] for r in rows], float)
    hb = np.array([r[2] for r in rows], float)
    # 按 >GAP_S 的间隔切段
    cuts = np.where(np.diff(t) > GAP_S * 1000)[0] + 1
    bounds = np.concatenate([[0], cuts, [len(t)]])
    segs = []; total_ms = 0
    for a, z in zip(bounds[:-1], bounds[1:]):
        if z - a < 50:                      # 太短的碎段跳过
            continue
        tt, bb, hh = t[a:z], bn[a:z], hb[a:z]
        grid = np.arange(tt[0], tt[-1], STEP_MS)
        g = np.clip(np.searchsorted(tt, grid, side="right") - 1, 0, None)
        segs.append((grid, np.log(bb[g]) * 1e4, np.log(hh[g]) * 1e4))
        total_ms += tt[-1] - tt[0]
    if not segs:
        raise SystemExit("没有足够长的连续行情段可回测。")
    return segs, total_ms / 3600e3


def backtest(b, idx, cutoff_bp, cooldown_s, delay_s, use_rolling, vol_window_s, hold_s):
    """返回 (胜负数组, 注数)。cutoff_bp=垫子门槛(bp)。"""
    n = len(b)
    k = int(hold_s * 1000 / STEP_MS)
    L = int(C.LOOKBACK_S * 1000 / STEP_MS)
    d = int(delay_s * 1000 / STEP_MS)
    cush = np.zeros(n)
    cush[L:] = (b[L:] - b[:-L]) - (idx[L:] - idx[:-L])

    if use_rolling:                                   # 滚动 σ：过去 vol_window 每秒波动 → 3 分钟波动
        persec = 10                                   # 100ms 网格里 1 秒 = 10 步
        r1 = np.zeros(n); r1[persec:] = b[persec:] - b[:-persec]
        c = np.concatenate([[0], np.cumsum(r1 ** 2)])
        w = int(vol_window_s * 1000 / STEP_MS)
        sig = np.full(n, np.nan)
        sig[w:] = np.sqrt((c[w:n] - c[:n - w]) / w) * sqrt(hold_s)
        warm = w
        with np.errstate(divide="ignore", invalid="ignore"):
            score = np.where(np.isfinite(sig) & (sig > 0), cush / sig, 0)
        thr = cutoff_bp                               # 滚动模式：cutoff 当作 z 阈值
        trigger = np.abs(score) >= thr
    else:                                             # 固定 σ：门槛就是 cutoff_bp（绝对垫子）
        warm = L
        trigger = np.abs(cush) >= cutoff_bp
        score = cush

    wins = []; last = -10 ** 9; gap = cooldown_s * 1000 // STEP_MS
    for i in np.where(trigger)[0]:
        e = i + d; x = e + k
        if i - last < gap or x >= n or i < warm:
            continue
        last = i
        s = np.sign(score[i] if use_rolling else cush[i])
        o = s * (idx[x] - idx[e])
        wins.append(1.0 if o > 0 else (0.5 if o == 0 else 0.0))
    return np.array(wins), len(wins)


def run_all(segs, cutoff_bp, cooldown_s, delay_s, use_rolling, vol_window_s, hold_s):
    """在所有连续段上回测，合并胜负。"""
    all_wins = []
    for grid, b, idx in segs:
        wins, _ = backtest(b, idx, cutoff_bp, cooldown_s, delay_s, use_rolling,
                           vol_window_s, hold_s)
        all_wins.append(wins)
    return np.concatenate(all_wins) if all_wins else np.array([])


def report(name, wins, stake, hours):
    if len(wins) < 4:
        print(f"{name:40} 样本不足（{len(wins)} 单）")
        return
    p = wins.mean(); se = sqrt(p * (1 - p) / len(wins))
    ev = p * PAYOUT - (1 - p)
    tot = ev * stake * len(wins)
    perday = tot / hours * 24 if hours else 0
    print(f"{name:40}{len(wins):4d}单  胜率{p*100:5.1f}%±{se*100:3.1f}  "
          f"每注期望{ev*100:+6.1f}%  总{tot:+7.1f}U  约{perday:+6.0f}U/天")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", action="store_true", help="扫垫子门槛×冷却")
    ap.add_argument("--delay", type=float, default=C.ORDER_DELAY_S, help="下单延迟(秒)")
    ap.add_argument("--db", default=C.DB_PATH)
    args = ap.parse_args()

    segs, hours = load_segments(args.db)
    use_rolling = not getattr(C, "FIXED_SIGMA_BP", 0)
    # 全样本 3 分钟 σ（参考，按段算，不跨断档）
    kk = C.HOLD_S * 1000 // STEP_MS
    mvs = [np.abs(b[kk:] - b[:-kk])[::50] for _, b, _ in segs if len(b) > kk]
    mv = np.concatenate(mvs) if mvs else np.array([])
    sig3 = sqrt(np.mean(mv ** 2)) if len(mv) else float("nan")
    print(f"数据库 {args.db}｜{len(segs)} 个连续段共 {hours:.1f} 小时｜全样本3分钟σ={sig3:.1f}bp｜"
          f"盈亏平衡 {BE*100:.1f}%｜σ模式={'滚动' if use_rolling else f'固定{C.FIXED_SIGMA_BP}bp'}\n")

    if not args.scan:
        cutoff = C.THRESHOLD if use_rolling else C.THRESHOLD * C.FIXED_SIGMA_BP
        tag = f"z≥{C.THRESHOLD}" if use_rolling else f"垫子≥{cutoff:.1f}bp(阈{C.THRESHOLD}×σ{C.FIXED_SIGMA_BP})"
        wins = run_all(segs, cutoff, C.COOLDOWN_S, args.delay, use_rolling, C.VOL_WINDOW_S, C.HOLD_S)
        print(f"当前 config 参数（延迟 {args.delay}s）：")
        report(f"  {tag} 冷却{C.COOLDOWN_S}s 每注{C.STAKE}U", wins, C.STAKE, hours)
        return

    print(f"扫描（延迟 {args.delay}s，每注 {C.STAKE}U）：")
    if use_rolling:
        grid_cut = [0.2, 0.3, 0.4, 0.5, 0.6, 0.75, 1.0]
        label = lambda c: f"z≥{c:.2f}"
    else:
        grid_cut = [1.5, 2.0, 2.9, 4.0, 4.85, 6.0]
        label = lambda c: f"垫子≥{c:.1f}bp"
    best = None
    for cut in grid_cut:
        for cd in (30, 60, 90, 120):
            wins = run_all(segs, cut, cd, args.delay, use_rolling, C.VOL_WINDOW_S, C.HOLD_S)
            if len(wins) < 4:
                continue
            p = wins.mean(); ev = p * PAYOUT - (1 - p); tot = ev * C.STAKE * len(wins)
            report(f"  {label(cut)} 冷却{cd}s", wins, C.STAKE, hours)
            if best is None or tot > best[0]:
                best = (tot, label(cut), cd, p * 100, len(wins))
    if best:
        print(f"\n最赚：{best[1]} 冷却{best[2]}s → 胜率{best[3]:.1f}% {best[4]}单 总{best[0]:+.1f}U")


if __name__ == "__main__":
    main()
