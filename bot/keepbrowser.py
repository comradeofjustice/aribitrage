"""常开浏览器：登录一次、长期保持开启，bot 来连它复用登录态。

为什么要它
--------
bot 自己开的浏览器会随 bot 关闭而关闭，下次重启又要重新登录。
把浏览器独立常开、bot 只"连接"它（见 config.WEB_CONNECT_CDP），
就能：登录一次 → 随便中断/重启 bot 多少次都复用同一个已登录浏览器，不再重登。

用法
----
1. 终端 A：  python keepbrowser.py        # 开着别关，在弹出的窗口里登录 HiBT 一次
2. 终端 B：  python bot.py --force up --max-trades 1 --stake 3 --live   # 连上来下单
   —— 中断/重启 bot 不影响这个浏览器，也不用重登。
3. 全部结束后，回终端 A 按 Ctrl+C 关闭浏览器。

浏览器开在 CDP 端口 9222（和 config.WEB_CONNECT_CDP 对应）。窗口可最小化/丢到另一个桌面。
"""
import asyncio

import config as C

CDP_PORT = 9222


async def main():
    from playwright.async_api import async_playwright
    pw = await async_playwright().start()
    ctx = await pw.chromium.launch_persistent_context(
        user_data_dir=C.WEB_PROFILE_DIR,
        headless=False,                       # 必须有头，否则被 HiBT 反爬拦
        viewport={"width": 1280, "height": 860},
        args=[f"--remote-debugging-port={CDP_PORT}", "--disable-blink-features=AutomationControlled"],
    )
    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
    await page.goto(C.WEB_URL, wait_until="domcontentloaded")
    print("=" * 60)
    print(f"常开浏览器已启动（CDP 端口 {CDP_PORT}）。")
    print("➤ 请在弹出的窗口里登录 HiBT（登录一次即可，登录态存入 .hibt_profile）。")
    print("➤ 登录后【保持本程序运行】，窗口可最小化。另开终端跑 bot.py，它会连到这里。")
    print("➤ 中断/重启 bot 不影响本浏览器、也不用重登。全部结束后在此按 Ctrl+C 关闭。")
    print("=" * 60)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await ctx.close()
        await pw.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n常开浏览器已关闭")
