# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import logging
from typing import Iterable, Optional

from pyrogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

logger = logging.getLogger(__name__)

# Minimal default scope (bot is strictly admin-only)
PUBLIC_COMMANDS = [
    BotCommand("start", "Open Rei Auto-Posting Engine"),
]

# Core-only autopilot controls scoped strictly to Owner + Admins
ADMIN_COMMANDS = [
    BotCommand("start", "Open Rei Auto-Posting Panel"),
    BotCommand("add", "Bulk add manhwa URLs to queue"),
    BotCommand("queue", "View or clear 30-day post queue"),
    BotCommand("settime", "Set 12-hour AM/PM IST post slots"),
    BotCommand("pause", "Pause IST autopilot scheduler"),
    BotCommand("resume", "Resume IST autopilot scheduler"),
    BotCommand("status", "Live worker, queue & ongoing status"),
    BotCommand("rescrape", "Force re-scrape from Ch 1 or range"),
    BotCommand("stop", "Stop active scrape & flush queue"),
    BotCommand("users", "View database user stats"),
    BotCommand("broadcast", "Broadcast message to users"),
]


async def setup_bot_commands(
    app,
    owner_id: Optional[int] = None,
    admin_ids: Optional[Iterable[int]] = None,
) -> tuple[bool, int]:
    """
    Clears stale Telegram '/' commands and registers the clean autopilot menu
    for default and admin scopes. Safe and idempotent on every startup.
    """
    default_ok = False
    try:
        try:
            await app.delete_bot_commands(scope=BotCommandScopeDefault())
        except Exception:
            pass
        await app.set_bot_commands(PUBLIC_COMMANDS, scope=BotCommandScopeDefault())
        default_ok = True
        logger.info(f"Command menu: set {len(PUBLIC_COMMANDS)} default command(s)")
    except Exception as e:
        logger.error(f"Command menu: failed to set default commands: {e}")

    targets = {int(uid) for uid in (admin_ids or []) if uid}
    if owner_id:
        targets.add(int(owner_id))

    synced_admins = 0
    for uid in targets:
        scope = BotCommandScopeChat(chat_id=uid)
        try:
            try:
                await app.delete_bot_commands(scope=scope)
            except Exception:
                pass
            await app.set_bot_commands(ADMIN_COMMANDS, scope=scope)
            synced_admins += 1
        except Exception as e:
            logger.warning(f"Command menu: could not set admin commands for {uid}: {e}")

    logger.info(
        f"Command menu: set {len(ADMIN_COMMANDS)} admin commands for {synced_admins}/{len(targets)} admin(s)"
    )
    return default_ok, synced_admins