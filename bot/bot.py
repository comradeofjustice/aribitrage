"""主程序：盯行情 → 算分数 → 过阈值且风控允许就下注。

运行:  python bot.py        按 Ctrl+C 停止
参数都在 config.py。
"""
import argparse, asyncio, time

import broker as B
import config as C
import db
from market import Market


def parse_args():
    p = argparse.ArgumentParser(description="HiBT 事件合约 bot（命令行参数会覆盖 config.py 的默认值）")
    p.add_argument("--max-trades", type=int, metavar="N",
                   help="本次最多下多少单；0=不限。覆盖 config 的 MAX_TRADES")
    p.add_argument("--stake", type=float, metavar="U", help="每注金额(USDT)。覆盖 STAKE")
    p.add_argument("--threshold", type=float, metavar="X", help="下注分数阈值。覆盖 THRESHOLD")
    p.add_argument("--cooldown", type=float, metavar="S", help="两注最小间隔(秒)。覆盖 COOLDOWN_S")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--dry", action="store_true", help="强制 DRY（只定位不真点），覆盖 WEB_DRY_RUN")
    g.add_argument("--live", action="store_true", help="强制真单（真实点击），覆盖 WEB_DRY_RUN")
    p.add_argument("--force", choices=["up", "down"], metavar="{up,down}",
                   help="调试执行层：忽略分数/垫子/预热，启动后立即下一笔 up=买涨 / down=买跌")
    return p.parse_args()


def apply_overrides(args):
    """把命令行参数覆盖到 config 上（只覆盖显式传了的）"""
    if args.max_trades is not None: C.MAX_TRADES = args.max_trades
    if args.stake is not None: C.STAKE = args.stake
    if args.threshold is not None: C.THRESHOLD = args.threshold
    if args.cooldown is not None: C.COOLDOWN_S = args.cooldown
    if args.dry: C.WEB_DRY_RUN = True
    if args.live: C.WEB_DRY_RUN = False


def may_bet(broker, last_bet_at):
    """风控：返回不能下注的原因；可以下注时返回 None"""
    if C.MAX_TRADES and broker.placed >= C.MAX_TRADES:
        return f"已达下单上限 {C.MAX_TRADES}"
    if time.time() - last_bet_at < C.COOLDOWN_S:
        return "冷却中"
    if broker.open_count >= C.MAX_OPEN:
        return "持仓已满"
    if broker.pnl <= -C.DAILY_LOSS_LIMIT:
        return "已达亏损上限"
    return None


async def main(args):
    apply_overrides(args)
    market = Market()                     # bot 直连行情（低延迟）；启动时从库预载做预热
    market.start()
    broker = B.make(market)
    if hasattr(broker, "start"):          # 网页模式：先开浏览器并确保登录
        await broker.start()
    store = db.get()
    last_bet_at = last_status_at = 0.0
    cap_announced = False
    cap_txt = "∞（不限单数）" if not C.MAX_TRADES else f"{C.MAX_TRADES} 单（下满即停、只监控）"
    dry_txt = "DRY不真点" if getattr(C, "WEB_DRY_RUN", True) and C.MODE == "web" else ("真单" if C.MODE == "web" else C.MODE)
    sig_txt = f"固定σ {C.FIXED_SIGMA_BP}bp" if getattr(C, "FIXED_SIGMA_BP", 0) else "滚动σ(自适应)"
    warm_txt = f"{market.warmup_left():.0f}s"
    print(f"启动：模式 {C.MODE}({dry_txt})｜阈值 {C.THRESHOLD}｜{sig_txt}｜每注 {C.STAKE}U｜冷却 {C.COOLDOWN_S}s｜同时持仓上限 {C.MAX_OPEN}")
    print(f"      本次最多执行订单数：{cap_txt}｜预热约 {warm_txt}｜MySQL {C.DB_HOST}:{C.DB_PORT}/{C.DB_NAME}")

    try:
      # ── 调试执行层：忽略分数/垫子/预热，立即下一笔 ──
      if args.force:
          d = 1 if args.force == "up" else -1
          print(f"[强制下单] 忽略分数/垫子，立即下一笔 买{'涨' if d > 0 else '跌'}（执行层调试）")
          broker.bet(d, 0.0, 0.0)
          last_bet_at = time.time()

      while True:
        try:                                  # 来新行情立刻醒；没行情也每 0.1 秒醒一次（打监控行、查行情中断）
            await asyncio.wait_for(market.tick.wait(), 0.1)
        except asyncio.TimeoutError:
            pass
        market.tick.clear()
        sig = market.signal()
        now = time.time()

        if now - last_status_at >= C.MONITOR_EVERY_S:                # 实时监控：每行都带决策依据+三个判定
            last_status_at = now
            if sig:
                score, cushion, vol = sig
                passed = abs(score) >= C.THRESHOLD                   # ① 有无满足条件（过阈值）
                reason = may_bet(broker, last_bet_at) if passed else None
                cond = "✓" if passed else "✗"
                filt = "—" if not passed else ("放行" if reason is None else f"✗{reason}")  # ② 有无被风控过滤
                placed = "✓" if (passed and reason is None) else "✗" # ③ 本次有无下单
                store.add_signal(db.now_ms(), market.binance, market.index, cushion, vol,  # 信号落库
                                 score, 1 if score > 0 else -1, passed,
                                 None if not passed else ("放行" if reason is None else reason))
                print(f"[{time.strftime('%H:%M:%S')}] bn {market.binance:.3f} idx {market.index:.3f} "
                      f"｜分数 {score:+.2f}(阈{C.THRESHOLD}) ΔBN−ΔHiBT {cushion:+.1f}bp σ3m {vol:.1f}bp "
                      f"｜满足 {cond} 风控 {filt} 下单 {placed} ｜持仓 {broker.open_count} {broker.summary()}")
            elif market.warmup_left() > 0:
                print(f"[{time.strftime('%H:%M:%S')}] 预热中，还需 {market.warmup_left():.0f}s")
            else:
                print(f"[{time.strftime('%H:%M:%S')}] 行情中断，等待恢复")

        if not sig or abs(sig[0]) < C.THRESHOLD:
            continue
        reason = may_bet(broker, last_bet_at)
        if reason:
            if reason.startswith("已达下单上限") and not cap_announced:
                print(f"[停止下单] {reason}，之后只监控、不再下单（Ctrl+C 退出）")
                cap_announced = True
            continue

        score, cushion, vol = sig
        direction = 1 if score > 0 else -1
        lat = market.latency()
        broker.bet(direction, score, cushion, vol)   # 先下注再打印，打印不占这一单的时间
        last_bet_at = now
        net =f"{lat['bn_net']:.0f}" if lat["bn_net"] is not None else "–"
        idx_age = f"{lat['idx_age']:.0f}" if lat["idx_age"] is not None else "–"
        print(f"[下注] {time.strftime('%H:%M:%S')} 买{'涨' if direction > 0 else '跌'} "
              f"分数 {score:+.2f} ΔBN−ΔHiBT {cushion:+.1f}bp σ3m {vol:.1f}bp "
              f"｜行情延迟：币安→本机 {net}ms，到手后 {lat['bn_age']:.0f}ms 用上，指数这格已出 {idx_age}ms")
    finally:
        if hasattr(broker, "aclose"):
            await broker.aclose()
        store.close()


if __name__ == "__main__":
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        print("\n已停止")
