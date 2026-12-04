"""把平台上已结算的历史单（页面 Closed 那张表）同步进数据库。只读，不下单。

平台自己记着每一单的开仓时间、开仓价、结算价、输赢——这是真账，比任何推算都准。
本脚本把它拿下来存进 platform_orders 表，并回填 real_orders 的 strike/settle/result/pnl，
这样 v_orders 视图里纸面单和真实单就能并排对照，calibrate.py 也直接用它算延迟。

怎么拿
------
连到常开浏览器（keepbrowser.py，CDP 9222），开一个【后台】标签页打开事件合约页，
点 Closed 页签、一页页翻，收下页面自己取回的数据。全程不碰 bot 正在用的那个标签页，
只点“Closed”和“下一页”，不点 Call/Put。

用法
----
  python sync_history.py          # 增量：翻到已经存过的单就停
  python sync_history.py --full   # 全量重拉

和 bot 同时跑
-------------
本脚本和 bot 连的是同一个浏览器，各用各的标签页。2026-12-03 在 bot 运行中跑过几次，没有影响 bot 下单。
（那天 bot 两次报 TargetClosedError，查实是电脑进入睡眠造成的——17:23:44 和 19:01:15 各睡了一次，
睡眠后 bot 和浏览器的连接失效，要重启 bot——和本脚本无关。）
"""
import argparse
import asyncio
import re
from urllib.parse import urlparse

import config as C
import db

SCHEMA = """CREATE TABLE IF NOT EXISTS platform_orders (
    order_id    VARCHAR(40) PRIMARY KEY,
    symbol      VARCHAR(20),
    direction   INT,
    amount      DOUBLE,
    open_ms     BIGINT,          -- 平台记的开仓时间（整秒）
    open_price  DOUBLE,
    close_ms    BIGINT,
    close_price DOUBLE,
    result      INT,             -- 1 赢 / -1 输 / 0 平
    payout      DOUBLE,          -- 到账金额：赢=本金+盈利，平=本金，输=0
    paper_id    BIGINT NULL,     -- 配上的 bot 单（paper_orders.id）；手动下的单为空
    INDEX ix_platform_open (open_ms),
    INDEX ix_platform_paper (paper_id)
) ENGINE=InnoDB"""
RESULT_TXT = {1: "赢", -1: "输", 0: "平"}
PAIR_WINDOW_MS = (-500, 8000)    # 平台开仓时间落在信号后这个范围内、方向相同，才算同一单


async def fetch(known, full):
    """翻 Closed 表，返回 {order_id: 记录}。known=库里已有的 order_id。"""
    from playwright.async_api import async_playwright
    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(C.WEB_CONNECT_CDP)
    except Exception as e:
        await pw.stop()
        raise SystemExit(f"连不上常开浏览器 {C.WEB_CONNECT_CDP}（先 ./ctl.sh start）：{e!r}")
    ctx = browser.contexts[0]
    before = set(ctx.pages)
    cdp = await browser.new_browser_cdp_session()
    await cdp.send("Target.createTarget", {"url": "about:blank", "background": True})   # 后台开，不抢焦点
    page = None
    for _ in range(50):
        fresh = [p for p in ctx.pages if p not in before]
        if fresh:
            page = fresh[0]; break
        await asyncio.sleep(0.1)
    if page is None:
        await pw.stop()
        raise SystemExit("没能开出后台标签页")

    recs = {}
    state = {"page": 0, "pages": None, "new_on_page": 0}

    async def on_response(r):
        try:
            if not urlparse(r.url).path.endswith("/event/event-order/list"):
                return
            d = (await r.json()).get("data") or {}
            rows = [x for x in d.get("records", []) if x.get("status") == 2]      # 2 = 已结算
            if not rows:
                return
            state["new_on_page"] = sum(1 for x in rows if x["orderId"] not in known)   # 页面会把同一页取两遍，只跟库里比
            for x in rows:
                recs[x["orderId"]] = x
            state["pages"] = d.get("pages")
            state["page"] = d.get("current")
        except Exception:
            pass

    page.on("response", lambda r: asyncio.create_task(on_response(r)))
    try:
        await page.goto(C.WEB_URL, wait_until="domcontentloaded")
        tab = page.get_by_text(re.compile(r"^Closed\s*\(\d+\)"))
        try:
            await tab.first.click(timeout=20000)
        except Exception:
            raise SystemExit("没找到 Closed 页签：可能没登录，或页面被安全验证拦住了。"
                             "请在浏览器窗口里手动处理好再重跑。")
        for _ in range(100):
            if state["page"]:
                break
            await page.wait_for_timeout(100)
        nxt = page.locator(".el-pagination .btn-next").first
        while state["pages"] and state["page"] < state["pages"]:
            if not full and state["new_on_page"] == 0:           # 这一页全是存过的，后面更旧，不用翻了
                break
            cur = state["page"]
            await nxt.click(timeout=5000)
            for _ in range(50):
                if state["page"] != cur:
                    break
                await page.wait_for_timeout(100)
            else:
                print(f"翻到第 {cur} 页后没等到下一页，先停在这里")
                break
            await page.wait_for_timeout(300)                     # 慢慢翻，别给平台添负担
    finally:
        await page.close()
        await pw.stop()
    return recs


def save(recs):
    cur = db.get()._cursor()
    cur.executemany(
        "INSERT INTO platform_orders(order_id,symbol,direction,amount,open_ms,open_price,close_ms,"
        "close_price,result,payout) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE close_price=VALUES(close_price),result=VALUES(result),payout=VALUES(payout)",
        [(x["orderId"], x["symbol"], x["direction"], float(x["amount"]), x["openTime"], float(x["openPrice"]),
          x["closeTime"], float(x["closePrice"]), x["orderResult"], float(x["bonusPayAmount"]))
         for x in recs.values()])
    cur.close()


def pair():
    """把平台单和 bot 单对上：信号后几秒内、同方向的第一张平台单。回填 real_orders。"""
    cur = db.get()._cursor()
    cur.execute("SELECT p.id,p.ts_signal_ms,p.direction,r.id FROM paper_orders p "
                "JOIN real_orders r ON r.paper_id=p.id WHERE r.submitted>=0 ORDER BY p.ts_signal_ms")
    bot_orders = cur.fetchall()
    cur.execute("SELECT order_id,open_ms,direction,amount,open_price,close_price,result,payout "
                "FROM platform_orders WHERE symbol=%s ORDER BY open_ms", (C.HIBT_SYMBOL,))
    plat = cur.fetchall()
    used = set(); links = []; fills = []
    j0 = 0
    for paper_id, ts, direction, real_id in bot_orders:
        while j0 < len(plat) and plat[j0][1] < ts + PAIR_WINDOW_MS[0]:
            j0 += 1
        for j in range(j0, len(plat)):
            oid, open_ms, d, amount, op, cp, res, payout = plat[j]
            if open_ms > ts + PAIR_WINDOW_MS[1]:
                break
            if j not in used and d == direction:
                used.add(j)
                links.append((paper_id, oid))
                fills.append((op, cp, RESULT_TXT.get(res), payout - amount, real_id))
                break
    cur.executemany("UPDATE platform_orders SET paper_id=%s WHERE order_id=%s", links)
    cur.executemany("UPDATE real_orders SET strike=%s,settle=%s,result=%s,pnl=%s WHERE id=%s", fills)
    cur.close()
    return len(bot_orders), len(links), len(plat)


def main():
    ap = argparse.ArgumentParser(description="同步平台已结算历史单到数据库（只读）")
    ap.add_argument("--full", action="store_true", help="全量重拉（默认增量）")
    args = ap.parse_args()
    cur = db.get()._cursor()
    cur.execute(SCHEMA)
    cur.execute("SELECT order_id FROM platform_orders")
    known = {r[0] for r in cur.fetchall()}
    cur.close()
    recs = asyncio.run(fetch(known, args.full))
    save(recs)
    n_bot, n_link, n_plat = pair()
    print(f"本次从页面读到 {len(recs)} 单（其中新的 {len(set(recs) - known)} 单）；库里平台单共 {n_plat} 单")
    print(f"bot 真实单 {n_bot} 单，配上平台单 {n_link} 单；real_orders 的开仓价/结算价/输赢/盈亏已回填")
    if n_link < n_bot:
        print(f"  还有 {n_bot - n_link} 单没配上：多半是还没到期（3 分钟后再同步），或当时没真的下出去")


if __name__ == "__main__":
    main()
