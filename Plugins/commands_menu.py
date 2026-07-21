import logging
from pyrogram.types import BotCommand, BotCommandScopeDefault, BotCommandScopeChat

logger = logging.getLogger(__name__)

# Shown to every user who opens the bot ("/" menu)
PUBLIC_COMMANDS = [
    BotCommand("start", "🏠 start / open main menu"),
    BotCommand("search", "🔍 search for a manga to download"),
]

# Shown ONLY to the owner + admins (extra commands on top of the public ones)
ADMIN_COMMANDS = PUBLIC_COMMANDS + [
    BotCommand("add_admin", "➕ add a new bot admin"),
    BotCommand("deladmin", "➖ remove a bot admin"),
    BotCommand("admins", "👮 list current admins"),
    BotCommand("set_watermark", "💧 set pdf watermark"),
    BotCommand("view_watermark", "👁 view current watermark"),
    BotCommand("rem_watermark", "🗑 remove watermark"),
    BotCommand("broadcast", "📢 broadcast a message to all users"),
    BotCommand("fsub_mode", "🔐 toggle force-subscribe mode"),
    BotCommand("add_fsub_chnl", "➕ add force-sub channel"),
    BotCommand("rem_fsub_chnl", "➖ remove force-sub channel"),
    BotCommand("fsub_chnls", "📋 list force-sub channels"),
]


async def setup_bot_commands(app, owner_id=None, admin_ids=None):
    """
    Registers the Telegram '/' command menu.
    Purely additive: does not create/modify any message handler,
    just tells Telegram which commands to suggest to which users.
    Safe to call every startup - it's idempotent.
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
            # Non-fatal - e.g. admin hasn't started a private chat with the bot yet
            logger.warning(f"Command menu: could not set admin commands for {uid}: {e}")

    logger.info(f"Command menu: set {len(ADMIN_COMMANDS)} admin commands for {len(targets)} admin(s)")