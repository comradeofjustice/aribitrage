# HiBT 报价滞后研究

研究 HiBT 的合约指数相对币安的滞后，以及能否用在 HiBT 的 3 分钟事件合约上。
只使用公开行情，不含任何账号、密钥或自动下单功能。

## 结论摘要（截至 2026-12-01）

- HiBT 的报价确实比币安慢：CL、黄金、白银的指数慢约 1.5 秒，BTC、ETH 约 0.5 秒。
- 永续合约上扣掉 0.10% 的双边手续费后无利可图。
- 事件合约（猜对赔 80–83%，盈亏平衡胜率约 55%）上，只有 CL 在"垫子"够厚时有苗头：
  阈值 0.5 时真实数据 25 注胜率 72%，模拟机器人前向测试 27 注胜率 67%。样本仍然很小。
- 未验证：真实下单时开仓价取哪一刻的指数、平台执行延迟、平局规则。

## 核心概念

- **垫子** = 过去 3 秒币安走过的幅度 − HiBT 指数走过的幅度（HiBT 还没跟上的部分）
- **分数** = 垫子 ÷ 预计 3 分钟波动；超过阈值就同向下注

## 目录

| 路径 | 作用 |
|---|---|
| `bot/` | 模拟机器人：`config.py` 参数，`market.py` 行情与信号，`broker.py` 模拟记账/提醒，`bot.py` 主循环 |
| `collect.py` `collect_multi.py` | 录制币安、Bybit、HiBT 的实时行情 |
| `analyze.py` `analyze_multi.py` | 计算各品种的滞后和永续合约上的模拟盈亏 |
| `real_run.py` `real_test.py` `cl_scan.py` | 在真实 HiBT 指数上检验垫子策略、扫描阈值 |
| `cl_backtest.py` `event_backtest*.py` | 用币安历史数据加模拟指数做回测 |
| `event_model.py` `kalman_test.py` | 动量、订单流、卡尔曼趋势的检验（结论：趋势项无预测力） |
| `fetch_hist.py` | 下载币安逐笔成交（接口只允许最近 2 天） |

## 运行模拟机器人

```bash
cd bot
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
./.venv/bin/python bot.py
```

启动后预热约 5 分钟。`config.py` 里 `MODE = "paper"` 为模拟记账，`"alert"` 为语音提醒后手动下单。
每一注写入 `trades.csv`。

## 注意

HiBT 无公开的事件合约下单接口，网页下单需通过验证码；本项目不做自动真实下单。
