import asyncio
import contextlib
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from config import Config, LOGGER
from database.database import db
from Plugins.commands_menu import commands_router, sync_bot_commands
from Plugins.commands_menu import commands_router, sync_bot_commands
from Plugins.commands_menu import commands_router, sync_bot_commands
from Plugins.menus import router as menus_router
from Plugins.scheduler import start_background_engines, stop_background_engines

log = LOGGER("Bot")


# ============================================================
# ◆ LIGHTWEIGHT HEALTH-CHECK SERVER (RENDER KEEP-ALIVE)
# ============================================================
async def _health_handler(_request: web.Request) -> web.Response:
    return web.Response(text="OK — Rei Posting Bot is running.", status=200)


async def _start_web_server() -> web.AppRunner:
    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=Config.PORT)
    await site.start()
    log.info(f"Health server listening on 0.0.0.0:{Config.PORT}")
    return runner


# ============================================================
# ◆ MAIN ASYNC ENTRY POINT
# ============================================================
async def main() -> None:
    Config.validate()

    bot = Bot(
        token=Config.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(commands_router)
    dp.include_router(menus_router)

    web_runner = await _start_web_server()

    try:
        # 1. Database indexes & 0ms RAM cache warmup
        await db.create_indexes()
        await db.warm_cache()

        # 2. Sync role-based Telegram command menus (Users vs Admins)
        with contextlib.suppress(Exception):
            await sync_bot_commands(bot)

        # 3. Drop stale updates & start all 3 autopilot background engines
        await bot.delete_webhook(drop_pending_updates=True)
        me = await bot.get_me()
        main_ch = await db.get_main_channel()
        db_ch = await db.get_db_channel()
        log.info(
            f"Started @{me.username} | DB: {Config.DB_NAME} | "
            f"Main: {main_ch or 'NOT SET'} | Private DB: {db_ch or 'NOT SET'}"
        )

        start_background_engines(bot)

        # Notify owner on startup / restart
        with contextlib.suppress(Exception):
            await bot.send_message(
                chat_id=Config.OWNER_ID,
                text="<b>›› ʜᴇʏ sᴇɴᴘᴀɪ!!\n ɪ'ᴍ ᴀʟɪᴠᴇ ɴᴏᴡ 🍃...</b>",
            )

        # 4. Start polling
        await dp.start_polling(
            bot,
            allowed_updates=dp.resolve_used_update_types(),
        )
    finally:
        log.info("Shutting down Rei Posting Bot...")
        stop_background_engines()
        await web_runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Bot stopped.")
