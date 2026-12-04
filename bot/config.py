"""所有可调参数都在这里。改完重启 bot 即生效。"""

# ── 品种 ──────────────────────────────────────────────
BINANCE_SYMBOL = "clusdt"      # 币安：信号来源
HIBT_SYMBOL = "cl_usdt"        # HiBT：事件合约标的
HOLD_S = 180                   # 事件合约周期（秒），CL 最短 3 分钟
PAYOUT = 0.828                 # 猜对的赔付率

# ── 信号（4 个策略旋钮之 ②③④）────────────────────────
THRESHOLD = 0.5                # ② 分数阈值：|垫子 ÷ σ| ≥ 此值才下单。赌注档=0.5（5U 幽灵原始参数）
LOOKBACK_S = 3                 # 垫子回看窗口（秒）
FIXED_SIGMA_BP = 0             # ④ 波动 σ：0/None=滚动自适应（用 VOL_WINDOW_S 估，赌注档用这个）；填数字（如 9.7）=固定分母
VOL_WINDOW_S = 300             # 滚动估算波动率用的窗口（秒），也是滚动模式下启动后的预热时间
STALE_S = 3                    # 任一边行情超过这么久没更新，就不出信号

# ── 下单与风控 ────────────────────────────────────────
MODE = "web"                   # "paper" 模拟记账 / "alert" 提醒手动下单 / "web" 网页自动点击
STAKE = 5                      # ① 每注金额（USDT），平台最低 3。赌注档=5（5U 幽灵原始参数）
COOLDOWN_S = 60                # ③ 两注之间至少间隔（秒）
MAX_OPEN = 5                   # 同时最多持仓数
MAX_TRADES = 0                 # 本次运行最多下多少单；0（或 None）= 不限（无穷大，默认）。想只下一单测试就临时设 1 或加 --max-trades 1
DAILY_LOSS_LIMIT = 50          # 当日累计亏损达到这个数就停手（USDT）
ORDER_DELAY_S = 2.4            # 纸面单/回测的延迟参数（秒）：开仓价取“信号后这么久时在场的指数”。2026-12-03 用 253 笔真单的平台开仓时间校准（sync_history.py + calibrate.py）：真实是信号后 1.25–2.3s（中位 1.73s）的那个整秒；换算成本参数 2.3–2.4 最准。只对当时那套下单链路成立——链路一改就 `python calibrate.py --since-id N` 重校

# ── 网页自动下单（MODE="web"）────────────────────────
WEB_URL = "https://www.hibt.com/options/CL-USDT"   # 事件合约页（CL 原油）
WEB_PROFILE_DIR = ".hibt_profile"  # Playwright 持久化登录目录（相对 bot/；cookies/session 存这里）
WEB_HEADLESS = False           # 必须 False：HiBT 反爬会挡无头浏览器（"security verification"墙）。有头已自动复用 .hibt_profile 登录态，无需重登；想不碍事就把窗口最小化/丢到另一个桌面
WEB_CONNECT_CDP = "http://localhost:9222"  # bot 连接 keepbrowser.py 起的常开浏览器，登录一次、重启 bot 不用重登；设 "" 则 bot 自开自关
WEB_DRY_RUN = False            # False=真实点击下单！True=只定位+填金额、不真点按钮

# ── 数据库（MySQL 常驻服务，监听 3306；Navicat 直接连）──
# 价格/信号/纸面单/真实单都写这里，回测也读这里。可用 HIBT_DB_* 环境变量覆盖。
DB_HOST = "127.0.0.1"
DB_PORT = 3306
DB_USER = "hibt"
DB_PASSWORD = "hibt_local"     # 本机 localhost 专用开发口令（服务只监听本地，不对外）
DB_NAME = "hibt"
COLLECTOR_FLUSH_S = 0.3        # 采集器多久把价格批量写库一次（越小 bot 读到越新；0.3s 近实时又不费库）
MONITOR_EVERY_S = 1.0          # 实时监控每隔多久打一行决策依据+写一条 signals（秒）；想每个采样点都记就设 0.1
