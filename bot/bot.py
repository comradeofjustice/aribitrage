"""主程序：盯行情 → 算分数 → 过阈值且风控允许就下注。

运行:  python bot.py        按 Ctrl+C 停止
参数都在 config.py。
"""
import asyncio, time

import broker as B
import config as C
from market import Market


def may_bet(broker, last_bet_at):
    """风控：返回不能下注的原因；可以下注时返回 None"""
    if time.time() - last_bet_at < C.COOLDOWN_S:
        return "冷却中"
    if broker.open_count >= C.MAX_OPEN:
        return "持仓已满"
    if broker.pnl <= -C.DAILY_LOSS_LIMIT:
        return "已达亏损上限"
    return None


async def main():
    market = Market()
    market.start()
    broker = B.make(market)
    last_bet_at = last_status_at = 0.0
    print(f"启动：模式 {C.MODE}｜阈值 {C.THRESHOLD}｜每注 {C.STAKE}U｜预热约 {C.VOL_WINDOW_S}s")

    while True:
        await asyncio.sleep(0.1)
        sig = market.signal()
        now = time.time()

        if now - last_status_at >= C.STATUS_EVERY_S:                 # 定时打印状态
            last_status_at = now
            if sig:
                score, cushion, vol = sig
                print(f"[{time.strftime('%H:%M:%S')}] 币安 {market.binance:.3f} 指数 {market.index:.3f} "
                      f"分数 {score:+.2f} 垫子 {cushion:+.1f}bp 波动 {vol:.1f}bp ｜持仓 {broker.open_count} ｜{broker.summary()}")
            elif market.warmup_left() > 0:
                print(f"[{time.strftime('%H:%M:%S')}] 预热中，还需 {market.warmup_left():.0f}s")
            else:
                print(f"[{time.strftime('%H:%M:%S')}] 行情中断，等待恢复")

        if not sig or abs(sig[0]) < C.THRESHOLD:
            continue
        if may_bet(broker, last_bet_at):
            continue

        score, cushion, vol = sig
        direction = 1 if score > 0 else -1
        print(f"[下注] {time.strftime('%H:%M:%S')} 买{'涨' if direction > 0 else '跌'} "
              f"分数 {score:+.2f} 垫子 {cushion:+.1f}bp 波动 {vol:.1f}bp")
        broker.bet(direction, score, cushion)
        last_bet_at = now


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n已停止")
