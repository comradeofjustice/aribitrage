"""下单接口。bot 只调用 broker.bet()，换下单方式不用改其他文件。

  PaperBroker  模拟记账：按当时的 HiBT 指数记开仓价，到期按指数结算，不碰真实账户
  AlertBroker  只提醒：响铃并打印方向，由你在 HiBT 网页上手动下单；同时照常模拟记账

没有"自动真实下单"：HiBT 的下单接口每次都要带极验验证码的校验结果，
脚本拿不到这个结果，绕过它既违反平台条款也不在本项目范围内。
"""
import asyncio, subprocess, time

import config as C
import db


class PaperBroker:
    def __init__(self, market):
        self.market = market
        self.db = db.get()
        self.open_count = 0      # 当前未结算的注数
        self.placed = 0          # 本次运行累计下单数（受 MAX_TRADES 上限约束）
        self.wins = self.losses = self.ties = 0
        self.pnl = 0.0           # 本次运行累计盈亏（USDT）

    def bet(self, direction, score, cushion, sigma=0.0):
        """direction: +1 买涨 / -1 买跌。立即返回，结算在后台完成。返回 paper_id（真实单用来关联）。"""
        self.open_count += 1
        self.placed += 1
        paper_id = self.db.open_paper(db.now_ms(), direction, score, cushion, sigma, C.STAKE)
        asyncio.create_task(self._lifecycle(paper_id, direction, score, cushion))
        return paper_id

    async def _lifecycle(self, paper_id, direction, score, cushion):
        opened = time.strftime("%Y-%m-%d %H:%M:%S")
        ts_open = db.now_ms()
        await asyncio.sleep(C.ORDER_DELAY_S)             # 模拟下单延迟
        strike = self.market.index                        # 开仓价 = 成交那一刻的 HiBT 指数
        await asyncio.sleep(C.HOLD_S)
        settle = self.market.index                        # 结算价 = 到期时的 HiBT 指数

        if strike is None or settle is None:              # 行情没就绪（如 --force 未预热）：跳过模拟结算
            self.open_count -= 1
            print(f"[结算跳过] {opened[11:]} 行情未就绪，不做模拟结算（真实结果看平台）")
            return

        move = (settle - strike) * direction
        if move > 0:
            result, pnl = "赢", C.STAKE * C.PAYOUT; self.wins += 1
        elif move < 0:
            result, pnl = "输", -C.STAKE; self.losses += 1
        else:
            result, pnl = "平", 0.0; self.ties += 1       # 平局规则未核实，暂按退本金
        self.pnl += pnl
        self.open_count -= 1

        side = "涨" if direction > 0 else "跌"
        self.db.settle_paper(paper_id, ts_open, strike, settle, result, pnl)
        print(f"[结算] {opened[11:]} 买{side} {strike} → {settle} {result} {pnl:+.2f}U ｜ {self.summary()}")

    def summary(self):
        n = self.wins + self.losses
        rate = f"{self.wins / n * 100:.0f}%" if n else "–"
        cap = "∞" if not C.MAX_TRADES else C.MAX_TRADES
        return f"已下{self.placed}/{cap}单 {self.wins}赢{self.losses}输{self.ties}平 胜率{rate} 累计{self.pnl:+.2f}U"


class AlertBroker(PaperBroker):
    """只提醒不下单：由你手动在 HiBT 网页点；同时模拟记账，方便事后对照。"""

    def bet(self, direction, score, cushion, sigma=0.0):
        side = "买涨 ▲" if direction > 0 else "买跌 ▼"
        subprocess.Popen(["say", "-r", "400", "涨" if direction > 0 else "跌"])   # 语音播报，比看屏幕快
        print(f"\a\n>>>>>> 现在 {side}  {C.HIBT_SYMBOL} {C.HOLD_S // 60} 分钟  分数 {score:+.2f} <<<<<<\n")
        return super().bet(direction, score, cushion, sigma)


def make(market):
    if C.MODE == "web":
        from web_broker import WebClickBroker          # 延迟导入，避免循环引用
        return WebClickBroker(market)
    return {"paper": PaperBroker, "alert": AlertBroker}[C.MODE](market)
