"""网页自动下单后端：用 Playwright 开一个独立的持久化 Chrome，
出信号时自动在 HiBT 事件合约页填金额 + 点 Call/Put，并处理二次确认框。

设计要点
--------
- 独立持久化 profile（WEB_PROFILE_DIR），登录一次长期保留；窗口常开也顺带防闲置掉线。
- 继承 PaperBroker：真实点击之外，照常做一份模拟记账，方便和平台实际结果对照。
- 事件合约没有官方下单 API，只能点网页。极验风控在低频（<十几单/小时）下基本不触发。
- 默认 C.WEB_DRY_RUN=True：只定位、只填金额、**不真点按钮**。验证无误、账户有余额后，
  把 config.py 里的 WEB_DRY_RUN 改成 False 才会下真单。

稳定选择器（2026-12 验证）
  金额框   .order-row.amount-row input.el-input__inner
  Call(涨) button.btn-trade-success
  Put (跌) button.btn-trade-danger
"""
import asyncio
import re
import subprocess
import time

import config as C
import db
from broker import PaperBroker

SEL_AMOUNT = ".order-row.amount-row input.el-input__inner"
SEL_CALL = "button.btn-trade-success"
SEL_PUT = "button.btn-trade-danger"
# 二次确认框里"确认下单"按钮的候选文案（中英都列上，命中其一即可）
CONFIRM_TEXTS = ["确认", "确定", "Confirm", "Call", "Put", "Buy", "OK", "Place Order", "Submit"]


class WebClickBroker(PaperBroker):
    def __init__(self, market):
        super().__init__(market)
        self._pw = None
        self._ctx = None
        self._browser = None
        self._connected = False   # True=连接到常开浏览器（关 bot 时只断开、不关浏览器）
        self.page = None
        self._ready = False

    # ── 启动：开/连浏览器、确保登录、预填金额 ─────────────────────
    async def start(self):
        from playwright.async_api import async_playwright
        self._pw = await async_playwright().start()
        cdp = getattr(C, "WEB_CONNECT_CDP", "")
        if cdp:
            # 连接到独立常开的浏览器（keepbrowser.py 起的），复用它的登录态
            try:
                self._browser = await self._pw.chromium.connect_over_cdp(cdp)
            except Exception as e:
                raise RuntimeError(
                    f"连不上常开浏览器 {cdp}：{e!r}。请先在另一个终端运行 `python keepbrowser.py` "
                    "并在其中登录 HiBT，再启动 bot。（或把 config 的 WEB_CONNECT_CDP 设为空字符串改回自开浏览器）")
            self._ctx = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context()
            self._connected = True
        else:
            # 自己开浏览器（关 bot 时一起关）
            self._ctx = await self._pw.chromium.launch_persistent_context(
                user_data_dir=C.WEB_PROFILE_DIR,      # cookies/session 持久化在这里，登录一次长期复用
                headless=C.WEB_HEADLESS,
                viewport={"width": 1280, "height": 860},
                args=["--disable-blink-features=AutomationControlled"],
            )
        self.page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        if "options" not in (self.page.url or ""):
            await self.page.goto(C.WEB_URL, wait_until="domcontentloaded")
        await self._ensure_login()
        await self._fill_amount()
        self._ready = True
        how = "已连接常开浏览器" if self._connected else "已自开浏览器"
        mode = "试运行(DRY_RUN，不真点)" if C.WEB_DRY_RUN else "真实下单"
        print(f"[网页] {how}，{mode}｜页面 {C.WEB_URL}")

    async def _logged_in(self):
        try:
            txt = await self.page.locator(SEL_CALL).first.inner_text(timeout=5000)
        except Exception:
            return False
        return "Log In" not in txt and "登录" not in txt

    async def _ensure_login(self):
        """按钮文字是 'Log In' 说明没登录。
        有头：提醒在窗口里手动登录，等到登上为止（cookies 会存进 .hibt_profile 供以后无头复用）。
        无头：看不见窗口、没法手动登，直接报错让你先用有头跑一次登录。"""
        if await self._logged_in():
            return
        if C.WEB_HEADLESS:
            raise RuntimeError(
                "无头模式下未检测到登录态（.hibt_profile 里的 session 可能过期或从未登录）。"
                "请先把 config.py 的 WEB_HEADLESS 改成 False 跑一次、在窗口里登录 HiBT，再改回 True 无头运行。")
        warned = False
        while not await self._logged_in():
            if not warned:
                print("\a[网页] ⚠ 未登录。请在刚弹出的浏览器窗口里登录 HiBT 并回到 CL 事件合约页。")
                try:
                    subprocess.Popen(["say", "请登录 HiBT"])
                except Exception:
                    pass
                warned = True
            await asyncio.sleep(3)

    async def _fill_amount(self):
        try:
            box = self.page.locator(SEL_AMOUNT).first
            await box.fill(str(C.STAKE), timeout=3000)
        except Exception as e:
            print(f"[网页] 填金额失败：{e!r}")

    # ── 下注：先模拟记账，再真实点击 ───────────────────────────
    def bet(self, direction, score, cushion, sigma=0.0):
        paper_id = super().bet(direction, score, cushion, sigma)   # 照常模拟记账，拿到 paper_id
        asyncio.create_task(self._click(paper_id, direction, score, cushion))
        return paper_id

    async def _click(self, paper_id, direction, score, cushion):
        side = "涨/Call" if direction > 0 else "跌/Put"
        sel = SEL_CALL if direction > 0 else SEL_PUT
        if not self._ready or self.page is None:
            print(f"[网页] 浏览器未就绪，跳过真实点击（{side}）")
            self.db.add_real(db.now_ms(), paper_id, direction, C.STAKE, 0,
                             "浏览器未就绪，跳过", None, None)
            return
        try:
            if C.WEB_DRY_RUN:
                await self._fill_amount()
                visible = await self.page.locator(sel).first.is_visible()
                print(f"[网页][DRY] 本应点击 {side}，金额 {C.STAKE}U（按钮可见={visible}，未真实下单）")
                self.db.add_real(db.now_ms(), paper_id, direction, C.STAKE, 0,
                                 f"DRY未真点(按钮可见={visible})", None, None)
                return
            # ── 低延迟路径：信号一到直接点，点之前不填金额、不读余额、不等二次确认框 ──
            # 金额在 start() 时已填好；所有记录性质的读取都放到点击之后。
            t0 = time.perf_counter()
            await self.page.locator(sel).first.click(timeout=3000)
            click_ms = (time.perf_counter() - t0) * 1000
            ts_click = db.now_ms()
            # ── 点击之后：只做记录，不影响这一单的开仓时刻 ──
            result = await self._read_result(None)        # 等平台 toast（成功/失败原因）
            avail_after = await self._read_available()    # 点击后的可用余额（已扣本金）
            ok = any(k in result for k in ("✅", "成功")) or "success" in result.lower()
            self.db.add_real(ts_click, paper_id, direction, C.STAKE, 1 if ok else 0,
                             result, None, avail_after)
            print(f"[网页下单] 已点击 {side}，金额 {C.STAKE}U（点击耗时 {click_ms:.0f}ms）｜ 结果：{result}")
            await self._fill_amount()                     # 为下一单重填金额，防被清空（不占本单延迟）
        except Exception as e:
            self.db.add_real(db.now_ms(), paper_id, direction, C.STAKE, -1,
                             f"异常：{e!r}", None, None)
            print(f"[网页下单失败] {side}：{e!r}")

    async def _read_available(self):
        """读订单面板的可用余额(USDT)；读不到返回 None。"""
        try:
            body = await self.page.locator("body").inner_text(timeout=3000)
            m = re.search(r"Available\s*([\d,]+(?:\.\d+)?)", body)
            return float(m.group(1).replace(",", "")) if m else None
        except Exception:
            return None

    async def _read_result(self, avail_before):
        """判断下单是否成功：轮询 toast / 可用余额是否下降（下单会扣本金）。"""
        try:
            for _ in range(6):                            # 最多轮询约 3 秒
                await self.page.wait_for_timeout(500)
                # ① 抓平台弹窗（成功或失败原因）
                for sel in [".el-message", ".el-notification", ".el-message-box__message",
                            "[class*='toast']", "[class*='Toast']"]:
                    loc = self.page.locator(sel)
                    for i in range(await loc.count()):
                        el = loc.nth(i)
                        try:
                            if await el.is_visible():
                                t = (await el.inner_text()).strip().replace("\n", " ")
                                if t:
                                    return f"平台提示「{t}」"
                        except Exception:
                            pass
                # ② 硬信号：可用余额下降 => 本金已扣，下单成功
                avail_now = await self._read_available()
                if avail_before is not None and avail_now is not None and avail_now < avail_before - 1e-9:
                    return f"✅ 下单成功（可用 {avail_before}→{avail_now}，扣/锁 {round(avail_before - avail_now, 4)}U）"
            return f"⚠ 未确认（可用余额 {avail_before}→{await self._read_available()} 无变化）。请看页面持仓区；有倒计时即已成交"
        except Exception as e:
            return f"读取结果异常：{e!r}"

    async def _confirm_if_needed(self):
        """若点击后弹出二次确认框，点掉它的确认按钮。没弹框就直接返回。"""
        try:
            await self.page.wait_for_timeout(250)
            dialog = self.page.locator(".el-dialog, .el-message-box, [class*='confirm']").last
            if not await dialog.is_visible():
                return
            for t in CONFIRM_TEXTS:
                btn = dialog.get_by_role("button", name=t, exact=False)
                if await btn.count() and await btn.first.is_visible():
                    await btn.first.click(timeout=2000)
                    print(f"[网页] 已点二次确认（{t}）")
                    return
            # 兜底：点对话框里的主按钮
            primary = dialog.locator(".el-button--primary").last
            if await primary.count():
                await primary.click(timeout=2000)
                print("[网页] 已点二次确认（主按钮）")
        except Exception as e:
            print(f"[网页] 二次确认处理异常（可能本就无需确认）：{e!r}")

    async def aclose(self):
        try:
            if self._connected:
                # 连接模式：只断开，保留常开浏览器（及其登录态），下次 bot 直接复用
                if self._browser:
                    await self._browser.close()
                print("[网页] 已断开连接，常开浏览器保持开启（登录态保留）")
            elif self._ctx:
                await self._ctx.close()
            if self._pw:
                await self._pw.stop()
        except Exception:
            pass
