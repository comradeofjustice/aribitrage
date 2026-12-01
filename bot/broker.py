"""下单接口。bot 只调用 broker.bet()，换下单方式不用改其他文件。

  PaperBroker  模拟记账：按当时的 HiBT 指数记开仓价，到期按指数结算，不碰真实账户
  AlertBroker  只提醒：响铃并打印方向，由你在 HiBT 网页上手动下单；同时照常模拟记账

没有"自动真实下单"：HiBT 的下单接口每次都要带极验验证码的校验结果，
脚本拿不到这个结果，绕过它既违反平台条款也不在本项目范围内。
"""
import asyncio, csv, os, subprocess, time

import config as C

FIELDS = ["时间", "方向", "分数", "垫子bp", "金额", "开仓价", "结算价", "结果", "盈亏"]


class PaperBroker:
    def __init__(self, market):
        self.market = market
        self.open_count = 0      # 当前未结算的注数
        self.wins = self.losses = self.ties = 0
        self.pnl = 0.0           # 本次运行累计盈亏（USDT）
        if not os.path.exists(C.TRADES_CSV):
            with open(C.TRADES_CSV, "w", newline="") as f:
                csv.writer(f).writerow(FIELDS)

    def bet(self, direction, score, cushion):
        """direction: +1 买涨 / -1 买跌。立即返回，结算在后台完成。"""
        self.open_count += 1
        asyncio.create_task(self._lifecycle(direction, score, cushion))

    async def _lifecycle(self, direction, score, cushion):
        opened = time.strftime("%Y-%m-%d %H:%M:%S")
        await asyncio.sleep(C.ORDER_DELAY_S)             # 模拟下单延迟
        strike = self.market.index                        # 开仓价 = 成交那一刻的 HiBT 指数
        await asyncio.sleep(C.HOLD_S)
        settle = self.market.index                        # 结算价 = 到期时的 HiBT 指数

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
        with open(C.TRADES_CSV, "a", newline="") as f:
            csv.writer(f).writerow([opened, side, f"{score:+.2f}", f"{cushion:+.1f}", C.STAKE,
                                    strike, settle, result, f"{pnl:+.2f}"])
        print(f"[结算] {opened[11:]} 买{side} {strike} → {settle} {result} {pnl:+.2f}U ｜ {self.summary()}")

    def summary(self):
        n = self.wins + self.losses
        rate = f"{self.wins / n * 100:.0f}%" if n else "–"
        return f"{self.wins}赢{self.losses}输{self.ties}平 胜率{rate} 累计{self.pnl:+.2f}U"


class AlertBroker(PaperBroker):
    """只提醒不下单：由你手动在 HiBT 网页点；同时模拟记账，方便事后对照。"""

    def bet(self, direction, score, cushion):
        side = "买涨 ▲" if direction > 0 else "买跌 ▼"
        subprocess.Popen(["say", "-r", "400", "涨" if direction > 0 else "跌"])   # 语音播报，比看屏幕快
        print(f"\a\n>>>>>> 现在 {side}  {C.HIBT_SYMBOL} {C.HOLD_S // 60} 分钟  分数 {score:+.2f} <<<<<<\n")
        super().bet(direction, score, cushion)


def make(market):
    return {"paper": PaperBroker, "alert": AlertBroker}[C.MODE](market)
