import logging
from pyrogram.types import BotCommand, BotCommandScopeDefault, BotCommandScopeChat

logger = logging.getLogger(__name__)

# Shown to every user who opens the bot ("/" menu)
PUBLIC_COMMANDS = [
    BotCommand("start", "🏠 open main menu"),
    BotCommand("search", "🔍 search & download manga"),
    BotCommand("help", "❔ commands & usage guide"),
]

# Shown ONLY to the owner + admins (core operational controls)
ADMIN_COMMANDS = PUBLIC_COMMANDS + [
    BotCommand("rescrape", "🔄 re-scrape from ch 1 (or range)"),
    BotCommand("stop", "🛑 stop active scrape & flush queue"),
    BotCommand("status", "📊 live worker & queue status"),
]


async def setup_bot_commands(app, owner_id=None, admin_ids=None):
    """
    Registers the Telegram '/' command menu.
    Idempotent and safe to call on every startup.
    """
    try:
        await app.set_bot_commands(PUBLIC_COMMANDS, scope=BotCommandScopeDefault())
        logger.info(f"Command menu: set {len(PUBLIC_COMMANDS)} public commands (default scope)")
    except Exception as e:
        logger.error(f"Command menu: failed to set public commands: {e}")

    targets = set(admin_ids or [])
    if owner_id:
        targets.add(owner_id)

    for uid in targets:
        try:
            await app.set_bot_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=uid))
        except Exception as e:
            logger.warning(f"Command menu: could not set admin commands for {uid}: {e}")

    logger.info(f"Command menu: set {len(ADMIN_COMMANDS)} admin commands for {len(targets)} admin(s)")