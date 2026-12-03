"""执行层自测（DRY，不下真单）。

把网页下单的整条链路跑一遍：开浏览器 → 检查登录 → 填 3U → 定位 Call(多单) 按钮 → 报告命中，
**不点真实下单按钮**。用来验证执行层，不用等预热和真信号。

运行：  cd bot && ./.venv/bin/python test_exec.py
首次会弹出浏览器，请在其中登录 HiBT 一次（登录态存入 .hibt_profile/，之后长期保留）。
"""
import asyncio

import config as C

TEST_AMOUNT = 3          # 本次测试填的金额（U）
SEL_AMOUNT = ".order-row.amount-row input.el-input__inner"
SEL_CALL = "button.btn-trade-success"
SEL_PUT = "button.btn-trade-danger"


async def main():
    from playwright.async_api import async_playwright
    pw = await async_playwright().start()
    ctx = await pw.chromium.launch_persistent_context(
        user_data_dir=C.WEB_PROFILE_DIR, headless=False,
        viewport={"width": 1280, "height": 860},
        args=["--disable-blink-features=AutomationControlled"],
    )
    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
    print(f"[1/5] 打开 {C.WEB_URL}")
    await page.goto(C.WEB_URL, wait_until="domcontentloaded")

    print("[2/5] 检查登录…")
    while True:
        try:
            txt = await page.locator(SEL_CALL).first.inner_text(timeout=5000)
        except Exception:
            txt = "Log In"
        if "Log In" not in txt and "登录" not in txt:
            print(f"      已登录（按钮文字：{txt!r}）")
            break
        print("      \a未登录，请在弹出的窗口里登录 HiBT…（每 3 秒重试）")
        await asyncio.sleep(3)

    print(f"[3/5] 填金额 {TEST_AMOUNT}U")
    box = page.locator(SEL_AMOUNT).first
    await box.fill(str(TEST_AMOUNT), timeout=3000)
    filled = await box.input_value()
    print(f"      金额框现在值 = {filled!r}")

    print("[4/5] 定位 Call(多单) 按钮")
    call = page.locator(SEL_CALL).first
    visible = await call.is_visible()
    enabled = await call.is_enabled()
    ctext = (await call.inner_text()).replace("\n", " ")
    print(f"      Call 按钮 可见={visible} 可点={enabled} 文字={ctext!r}")

    print("[5/5] DRY：到此为止，不点真实下单按钮。")
    print("      —— 执行层验证通过的话，上面应显示 已登录 / 金额=3 / Call 可见=可点=True。")
    print("      真实下单请你自己做：把 config.py 的 WEB_DRY_RUN 改 False 再跑 bot.py，或在此窗口手动点。")

    await asyncio.sleep(3)
    await ctx.close()
    await pw.stop()


if __name__ == "__main__":
    asyncio.run(main())
