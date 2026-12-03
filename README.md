# HiBT CL 事件合约 价差 bot

猜 HiBT 上 CL 原油 3 分钟事件合约的涨跌。思路：币安 CL 先动、HiBT 指数滞后，用这段“垫子”顺势下注。

## 三进程架构（两个常驻容器 + 一个手动 bot）

```
┌─────────────────────────┐     ┌──────────────────┐     ┌──────────────────────┐
│ 容器1 采集器 collector   │     │ 容器2 浏览器      │     │ bot（你终端手动启停） │
│ 7×24 常驻                │     │ keepbrowser 常驻  │     │ 直连行情算信号→下单   │
│ 连币安+HiBT，0.1s 采样   │     │ 登录一次长期保持  │ ←   │ 策略 4 旋钮           │
│ 写 prices 表（历史/回测）│     │ CDP :9222        │     │ 写 signals/订单      │
└───────────┬─────────────┘     └──────────────────┘     └──────────┬───────────┘
            │                              币安+HiBT 直连 ──────────► │（低延迟出信号）
            └──────────────►  MySQL 服务 localhost:3306/hibt（核心）◄─┘
```

- **容器1 采集器 `data_collector_hibt`（`collector.py`）**：监控层，7×24 常驻，一直把币安价+HiBT 指数写进 MySQL 的 `prices` 表。**bot 开不开都在收**，用于历史积累与回测，也供 bot 启动预热。**跑在 Docker 里**（无界面，纯 Python 连公开行情写库）。
- **容器2 浏览器 `keepbrowser.py`**：常开已登录浏览器（CDP 端口 9222）。登录一次长期保留，bot 连它点单，重启 bot 不用重登。**留原生**（要弹窗登录、反爬），用 `./ctl.sh` 管。
- **bot `bot.py`**：只有它由你在终端启停，方便调试。为求**低延迟**，bot **自己直连**币安+HiBT 行情出信号（与采集器各连各的公开行情，互不影响），启动时从库预载最近几分钟做滚动σ预热、不用干等 300 秒；过阈值+风控就连浏览器下单，把信号/纸面单/真实单写回数据库。**留原生。**

**哪些在 Docker：** 两个“没界面”的东西——**MySQL**（容器名 `mysql`）和**采集器**（容器名 `data_collector_hibt`）——放 Docker，用 `docker compose` 管、开机自启、断了自动重起。浏览器和 bot 留原生。容器内采集器通过服务名 `mysql` 连库；宿主上的 bot/回测/Navicat 连映射出来的 `127.0.0.1:3306`。

## 数据库：MySQL 服务 `localhost:3306/hibt`（系统核心）

用 **Navicat / DBeaver** 等工具连 `localhost:3306`，账号见下方「Navicat 连接」。四张表：

| 表 | 谁写 | 内容 |
|---|---|---|
| `prices` | 采集器 7×24 | 时间戳 · 币安中间价 · HiBT 指数 |
| `signals` | bot | 每个监控时刻：垫子 · σ · 分数 · 方向 · 是否过阈值 · 被哪条风控挡 |
| `paper_orders` | bot | bot 自以为下的单 + 模拟结算（开仓/结算价/胜负/盈亏） |
| `real_orders` | bot | 真正提交交易所的单 + 平台返回；`paper_id` 关联到纸面单 |

**以后所有回测都读这个库**（`backtest.py`）。连接参数在 `config.py`（`DB_HOST/PORT/USER/PASSWORD/NAME`），可用 `HIBT_DB_*` 环境变量覆盖。

### Navicat 连接
- 连接类型：**MySQL**
- 主机 `127.0.0.1`　端口 `3306`（Docker 映射出来的）
- 用户 `hibt`　密码 `hibt_local`　数据库 `hibt`
- 服务是 Docker 容器 `mysql`，`docker compose up -d` 启动、`unless-stopped` 开机自启；数据在 volume `hibt_mysql_data` 里，容器删了也不丢。

## 策略 4 旋钮（都在 `config.py`）

| | 参数 | 当前值（赌注档） |
|---|---|---|
| ① | `STAKE` 每注金额 | **5** U |
| ② | `THRESHOLD` 分数阈值 | **0.5** |
| ③ | `COOLDOWN_S` 冷却 | **60** s |
| ④ | `FIXED_SIGMA_BP` 波动σ | **0 = 滚动自适应** |

分数 = 垫子(bp) ÷ σ；`|分数| ≥ THRESHOLD` 且过冷却/持仓/亏损风控就同向下注。
σ 填数字（如 9.7）= 固定分母；填 0 = 用过去 `VOL_WINDOW_S` 秒滚动估。

## 日常使用

```bash
cd bot
conda activate eventcontract            # 或用 HIBT_PY 指定其它 python
```

1. 起 Docker 两个容器（MySQL + 采集器，第一次会 build 采集器镜像）：
```bash
docker compose up -d
```
2. 起浏览器（第一次会弹窗，去里面登录 HiBT 一次，登录态存 `.hibt_profile` 长期保留）：
```bash
./ctl.sh start
```
3. 看状态 / 跟日志：
```bash
./ctl.sh status                 # 浏览器 + Docker 容器 + prices 行数，一屏看全
docker compose logs -f data_collector_hibt   # 采集器日志
```
4. 跑 bot（你自己启停；`config.py` 当前是真金 5U 真单，想先验证执行层加 `--dry`）：
```bash
python bot.py
```
5. 回测（读数据库，按连续段切开避免跨断档）：
```bash
python backtest.py              # 当前 config 参数
python backtest.py --scan       # 扫 阈值×冷却 找最赚组合
```
6. 停：
```bash
./ctl.sh stop                   # 停浏览器
docker compose down             # 停 MySQL + 采集器（数据在 volume 里不丢）
```

让 Mac 不休眠跑一整天：
```bash
caffeinate -dimsu -t 28800 &    # 8 小时
```

## 其它脚本
- `test_exec.py` 执行层自测（DRY，开浏览器→查登录→填金额→定位按钮，不真点）。

## ⚠️ 风险
赌注档是**真金 5U 真单、滚动σ+阈0.5**，回测 70%+ 但样本仍小、且实盘有延迟/滑点/时段衰减，之前实盘实测已跌破盈亏平衡。真金下注前自行判断，bot 由你亲手启动。
