import asyncio
import html
import math
import os

import psutil
from datetime import datetime, timezone
from typing import Optional

from aiogram import Bot, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    InlineKeyboardMarkup,
    Message,
)

from config import Config, LOGGER
from database.database import db
from Plugins.menus import BotStates, _arm_timeout, _cancel_timeout
from Plugins.scheduler import run_scout_discovery
from Plugins.ui_helper import (
    kb_cancel,
    kb_home,
    kb_ongoing_list,
    kb_queue_list,
    kb_scheduler,
    kb_settings,
    send_anchor_menu,
    spawn_bg_task,
    styled_btn,
)

log = LOGGER(__name__)
commands_router = Router(name="commands_router")

BOT_START_TIME = datetime.now(timezone.utc)


# ============================================================
# ◆ OFFICIAL ROLE-BASED TELEGRAM COMMAND MENU (SMALL CAPS)
# ============================================================
USER_BOT_COMMANDS = [
    BotCommand(command="start", description="↻ sᴛᴀʀᴛ ᴛʜᴇ ʙᴏᴛ"),
]

ADMIN_BOT_COMMANDS = [
    BotCommand(command="start", description="↻ ᴏᴘᴇɴ ᴄᴏɴᴛʀᴏʟ ᴘᴀɴᴇʟ"),
    BotCommand(command="add", description="＋ ᴀᴅᴅ ᴍᴀɴʜᴡᴀ ᴛᴏ ǫᴜᴇᴜᴇ"),
    BotCommand(command="queue", description="◈ ᴠɪᴇᴡ ᴘᴏsᴛ ǫᴜᴇᴜᴇ"),
    BotCommand(command="scheduler", description="↻ 30-ᴅᴀʏ sᴄʜᴇᴅᴜʟᴇʀ"),
    BotCommand(command="ongoing", description="↻ ᴏɴɢᴏɪɴɢ ᴛʀᴀᴄᴋᴇʀ"),
    BotCommand(command="scout", description="✦ sᴍᴀʀᴛ sᴄᴏᴜᴛ ᴅɪsᴄᴏᴠᴇʀʏ"),
    BotCommand(command="banner", description="◈ ᴘʀᴇᴠɪᴇᴡ ʜᴅ ʙᴀɴɴᴇʀ"),
    BotCommand(command="track", description="＋ ᴛʀᴀᴄᴋ ᴏɴɢᴏɪɴɢ ʙʏ ɪᴅ"),
    BotCommand(command="rescrape", description="↻ ʀᴇsᴄʀᴀᴘᴇ ʜᴅ ᴘᴅғs"),
    BotCommand(command="backup", description="✦ ᴍᴀɴᴜᴀʟ ᴅʙ ʙᴀᴄᴋᴜᴘ"),
    BotCommand(command="rebuild_channel", description="↻ ʀᴇʙᴜɪʟᴅ ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ"),
    BotCommand(command="settings", description="✦ ʙᴏᴛ & ᴄʜᴀɴɴᴇʟ sᴇᴛᴛɪɴɢs"),
    BotCommand(command="stats", description="✦ ᴘɪᴘᴇʟɪɴᴇ & ǫᴜᴇᴜᴇ sᴛᴀᴛs"),
    BotCommand(command="sysinfo", description="✦ sʏsᴛᴇᴍ & ʀᴇsᴏᴜʀᴄᴇ ᴜsᴀɢᴇ"),
    BotCommand(command="users", description="✦ ᴛᴏᴛᴀʟ ʙᴏᴛ ᴜsᴇʀs & ᴀᴅᴍɪɴs"),
    BotCommand(command="addadmin", description="＋ ᴀᴅᴅ ᴀᴅᴍɪɴ ʙʏ ɪᴅ"),
    BotCommand(command="deladmin", description="✕ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴ ʙʏ ɪᴅ"),
    BotCommand(command="setcmds", description="↻ ʀᴇғʀᴇsʜ ᴄᴏᴍᴍᴀɴᴅ ᴍᴇɴᴜ"),
]


async def sync_bot_commands(
    bot: Bot, target_user_id: Optional[int] = None
) -> tuple[bool, int]:
    """
    Force-refreshes Telegram menu commands.
    - If target_user_id is provided -> syncs only that user/admin chat scope.
    - Otherwise -> syncs default scope + all admin chat scopes globally.
    """
    if target_user_id is not None:
        scope = BotCommandScopeChat(chat_id=target_user_id)
        try:
            await bot.delete_my_commands(scope=scope)
            if db.is_admin(target_user_id):
                await bot.set_my_commands(ADMIN_BOT_COMMANDS, scope=scope)
            else:
                await bot.set_my_commands(USER_BOT_COMMANDS, scope=scope)
            return True, 1
        except Exception as e:
            log.warning(f"Failed to sync commands for {target_user_id}: {e}")
            return False, 0

    default_ok = False
    try:
        await bot.delete_my_commands(scope=BotCommandScopeDefault())
        await bot.set_my_commands(USER_BOT_COMMANDS, scope=BotCommandScopeDefault())
        default_ok = True
    except Exception as e:
        log.warning(f"Failed to sync default commands: {e}")

    synced_admins = 0
    for admin_id in db.get_admins():
        scope = BotCommandScopeChat(chat_id=admin_id)
        try:
            await bot.delete_my_commands(scope=scope)
            await bot.set_my_commands(ADMIN_BOT_COMMANDS, scope=scope)
            synced_admins += 1
        except Exception as e:
            log.warning(f"Failed to sync admin commands for {admin_id}: {e}")

    log.info(
        f"Bot menu commands synced | Default: {default_ok} | Admins: {synced_admins}"
    )
    return default_ok, synced_admins


def _format_uptime() -> str:
    delta = datetime.now(timezone.utc) - BOT_START_TIME
    total_sec = int(delta.total_seconds())
    days, rem = divmod(total_sec, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m {secs}s")
    return " ".join(parts)


def _kb_back_home() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[styled_btn("◂ ʙᴀᴄᴋ ᴛᴏ ʜᴏᴍᴇ", callback_data="home", style="danger")]]
    )


async def _require_admin(message: Message) -> bool:
    if not message.from_user or not db.is_admin(message.from_user.id):
        await message.answer(Config.MESSAGES["PRIVATE_LOCK"])
        return False
    return True


# ============================================================
# ◆ /USERS — LIVE USER & ADMIN DATA
# ============================================================
@commands_router.message(Command("users"))
async def cmd_users(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    total_users = await db.users_col.count_documents({})
    admins = db.get_admins()
    admin_lines = "\n".join(
        f"  • <code>{aid}</code>" + (" (ᴏᴡɴᴇʀ)" if aid == Config.OWNER_ID else "")
        for aid in admins
    )

    text = (
        f"<b>✦ ʙᴏᴛ ᴜsᴇʀs &amp; ᴀᴅᴍɪɴs</b>\n\n"
        f"<blockquote>"
        f"▸ ᴛᴏᴛᴀʟ ʀᴇᴄᴏʀᴅᴇᴅ ᴜsᴇʀs : <code>{total_users}</code>\n"
        f"▸ ᴛᴏᴛᴀʟ ᴀᴅᴍɪɴs : <code>{len(admins)}</code>\n"
        f"▸ ᴀᴄᴄᴇss ᴍᴏᴅᴇ : <code>STRICT ADMIN-ONLY</code>"
        f"</blockquote>\n\n"
        f"<b>◈ ᴀᴜᴛʜᴏʀɪᴢᴇᴅ ᴀᴅᴍɪɴ ɪᴅs</b>\n"
        f"<blockquote>{admin_lines}</blockquote>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=message.chat.id,
        text=text,
        reply_markup=_kb_back_home(),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
    )


# ============================================================
# ◆ /STATS — LIVE SYSTEM & PIPELINE METRICS
# ============================================================
@commands_router.message(Command("stats"))
async def cmd_stats(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    (
        total_users,
        q_total,
        q_ready,
        q_pending,
        ongoing_count,
        mapped_chapters,
        slots,
        paused,
    ) = await asyncio.gather(
        db.users_col.count_documents({}),
        db.post_queue.count_documents({}),
        db.post_queue.count_documents({"ready_to_post": True}),
        db.post_queue.count_documents({"ready_to_post": False}),
        db.get_ongoing_count(),
        db.manga_chapters.count_documents({}),
        db.get_post_times(),
        db.is_scheduler_paused(),
    )

    counts = db.get_pool_counts()
    days_left = math.ceil(q_total / max(1, len(slots))) if q_total else 0
    sched_state = "✕ ᴘᴀᴜsᴇᴅ" if paused else "✓ ᴀᴄᴛɪᴠᴇ"

    text = (
        f"<b>✦ sʏsᴛᴇᴍ &amp; ᴘɪᴘᴇʟɪɴᴇ sᴛᴀᴛs</b>\n\n"
        f"<blockquote>"
        f"▸ ᴜᴘᴛɪᴍᴇ : <code>{_format_uptime()}</code>\n"
        f"▸ sᴄʜᴇᴅᴜʟᴇʀ : <code>{sched_state}</code> ({len(slots)} slots/day)\n"
        f"▸ ǫᴜᴇᴜᴇ sᴛᴏᴄᴋ : <code>{q_total}</code> (~{days_left} days)\n"
        f"  • ʀᴇᴀᴅʏ : <code>{q_ready}</code> | ᴅᴜᴍᴘɪɴɢ : <code>{q_pending}</code>\n"
        f"▸ ᴏɴɢᴏɪɴɢ ᴛʀᴀᴄᴋᴇᴅ : <code>{ongoing_count}</code>\n"
        f"▸ ᴍᴀᴘᴘᴇᴅ ᴄʜᴀᴘᴛᴇʀs : <code>{mapped_chapters}</code>\n"
        f"▸ ᴜsᴇʀs / ᴀᴅᴍɪɴs : <code>{total_users}</code> / <code>{len(db.get_admins())}</code>\n"
        f"▸ ᴘʜᴏᴛᴏ ᴘᴏᴏʟs : <code>S:{counts['START']} | Q:{counts['QUEUE']} | A:{counts['SETTINGS']}</code>"
        f"</blockquote>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=message.chat.id,
        text=text,
        reply_markup=_kb_back_home(),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
    )


def _collect_sysinfo_sync() -> dict:
    """Runs blocking psutil probes in a worker thread so the event loop never stalls."""
    disk = psutil.disk_usage("/")
    ram = psutil.virtual_memory()
    swap = psutil.swap_memory()
    cpu_pct = psutil.cpu_percent(interval=0.5)
    net = psutil.net_io_counters()
    proc = psutil.Process(os.getpid())
    bot_cpu = proc.cpu_percent(interval=0.1)
    bot_mem_mb = proc.memory_info().rss / (1024 ** 2)

    gb = 1024 ** 3
    mb = 1024 ** 2
    return {
        "disk_total": disk.total / gb,
        "disk_used": disk.used / gb,
        "disk_free": disk.free / gb,
        "disk_pct": disk.percent,
        "ram_total": ram.total / gb,
        "ram_used": ram.used / gb,
        "ram_free": ram.available / gb,
        "ram_pct": ram.percent,
        "swap_total": swap.total / gb,
        "swap_used": swap.used / gb,
        "swap_free": swap.free / gb,
        "swap_pct": swap.percent,
        "cpu_pct": cpu_pct,
        "net_ok": net is not None,
        "net_up_mb": (net.bytes_sent / mb) if net else 0.0,
        "net_down_mb": (net.bytes_recv / mb) if net else 0.0,
        "bot_cpu": bot_cpu,
        "bot_mem_mb": bot_mem_mb,
    }


@commands_router.message(Command("sysinfo"))
async def cmd_sysinfo(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    total_users, sys_data = await asyncio.gather(
        db.users_col.count_documents({}),
        asyncio.to_thread(_collect_sysinfo_sync),
    )

    delta = datetime.now(timezone.utc) - BOT_START_TIME
    total_sec = int(delta.total_seconds())
    days, rem = divmod(total_sec, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    uptime_str = f"{days}ᴅ {hours}ʜ {minutes}ᴍ"

    disk_status = "✗ ʜɪɢʜ" if sys_data["disk_pct"] >= 80 else "✓ ɴᴏʀᴍᴀʟ"
    ram_status = "✗ ʜɪɢʜ" if sys_data["ram_pct"] >= 80 else "✓ ɴᴏʀᴍᴀʟ"
    cpu_status = "✗ ʜɪɢʜ" if sys_data["cpu_pct"] >= 80 else "✓ ɴᴏʀᴍᴀʟ"
    net_status = "✓ ᴀᴠᴀɪʟᴀʙʟᴇ" if sys_data["net_ok"] else "✗ ᴏғғʟɪɴᴇ"

    text = (
        f"<b>✦ sʏsᴛᴇᴍ ᴜsᴀɢᴇ sᴛᴀᴛs</b>\n\n"
        f"<blockquote>"
        f"<b>≡ ʙᴏᴛ sᴛᴀᴛɪsᴛɪᴄs:</b>\n"
        f"›› ᴛᴏᴛᴀʟ ᴜsᴇʀs: <code>{total_users}</code>\n"
        f"›› ʙᴏᴛ sᴛᴀᴛᴜs: <code>✓ ʀᴜɴɴɪɴɢ</code>\n"
        f"›› ᴜᴘᴛɪᴍᴇ: <code>{uptime_str}</code>\n"
        f"›› ᴀᴅᴍɪɴs: <code>{len(db.get_admins())}</code>\n\n"
        f"<b>≡ ᴅɪsᴋ ᴜsᴀɢᴇ:</b>\n"
        f"›› ᴛᴏᴛᴀʟ: <code>{sys_data['disk_total']:.2f} ɢʙ</code>\n"
        f"›› ᴜsᴇᴅ: <code>{sys_data['disk_used']:.2f} ɢʙ ({sys_data['disk_pct']:.1f}%)</code>\n"
        f"›› ꜰʀᴇᴇ: <code>{sys_data['disk_free']:.2f} ɢʙ</code>\n"
        f"›› sᴛᴀᴛᴜs: <code>{disk_status}</code>\n\n"
        f"<b>≡ ʀᴀᴍ ᴜsᴀɢᴇ:</b>\n"
        f"›› ᴛᴏᴛᴀʟ: <code>{sys_data['ram_total']:.2f} ɢʙ</code>\n"
        f"›› ᴜsᴇᴅ: <code>{sys_data['ram_used']:.2f} ɢʙ ({sys_data['ram_pct']:.1f}%)</code>\n"
        f"›› ꜰʀᴇᴇ: <code>{sys_data['ram_free']:.2f} ɢʙ</code>\n"
        f"›› sᴛᴀᴛᴜs: <code>{ram_status}</code>\n\n"
        f"<b>≡ sᴡᴀᴘ ᴜsᴀɢᴇ:</b>\n"
        f"›› ᴛᴏᴛᴀʟ: <code>{sys_data['swap_total']:.2f} ɢʙ</code>\n"
        f"›› ᴜsᴇᴅ: <code>{sys_data['swap_used']:.2f} ɢʙ ({sys_data['swap_pct']:.1f}%)</code>\n"
        f"›› ꜰʀᴇᴇ: <code>{sys_data['swap_free']:.2f} ɢʙ</code>\n\n"
        f"<b>≡ ᴄᴘᴜ &amp; ɴᴇᴛᴡᴏʀᴋ:</b>\n"
        f"›› ᴄᴘᴜ ᴜsᴀɢᴇ: <code>{sys_data['cpu_pct']:.2f}% {cpu_status}</code>\n"
        f"›› ɴᴇᴛᴡᴏʀᴋ: <code>{net_status}</code>\n"
        f"›› ᴜᴘʟᴏᴀᴅᴇᴅ: <code>{sys_data['net_up_mb']:.2f} ᴍʙ</code>\n"
        f"›› ᴅᴏᴡɴʟᴏᴀᴅᴇᴅ: <code>{sys_data['net_down_mb']:.2f} ᴍʙ</code>\n\n"
        f"<b>≡ ʙᴏᴛ ʀᴇsᴏᴜʀᴄᴇ ᴜsᴀɢᴇ:</b>\n"
        f"›› ᴄᴘᴜ: <code>{sys_data['bot_cpu']:.2f}%</code>\n"
        f"›› ᴍᴇᴍᴏʀʏ: <code>{sys_data['bot_mem_mb']:.2f} ᴍʙ</code>"
        f"</blockquote>\n\n"
        f"<i>• ᴜsᴇ ᴛʜɪs ɪɴꜰᴏʀᴍᴀᴛɪᴏɴ ᴛᴏ ᴍᴏɴɪᴛᴏʀ ʏᴏᴜʀ ʙᴏᴛ's ᴘᴇʀꜰᴏʀᴍᴀɴᴄᴇ!</i>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=message.chat.id,
        text=text,
        reply_markup=_kb_back_home(),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
    )


# ============================================================
# ◆ SHORTCUT COMMANDS (/ADD, /QUEUE, /SCHEDULER, /ONGOING, /SETTINGS)
# ============================================================
@commands_router.message(Command("add"))
async def cmd_add(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    _cancel_timeout(uid)
    await state.clear()

    if not await db.get_db_channel():
        paused = await db.is_scheduler_paused()
        await send_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ᴅʙ ᴄʜᴀɴɴᴇʟ ɴᴏᴛ sᴇᴛ</b>\n\n"
                "<blockquote>▸ Configure your Private DB Channel in ✦ sᴇᴛᴛɪɴɢs first.</blockquote>"
            ),
            reply_markup=kb_home(scheduler_paused=paused),
            user_msg_id=message.message_id,
            photo=db.pick_random_photo("SETTINGS"),
        )
        return

    await state.set_state(BotStates.waiting_manhwa_urls)
    _arm_timeout(bot, uid, chat_id, state)

    text = (
        f"<b>＋ ᴀᴅᴅ ᴍᴀɴʜᴡᴀ (ʙᴜʟᴋ)</b>\n\n"
        f"<blockquote>▸ Send 1 or up to 30 Manhwa URLs (one per line).\n"
        f"▸ Supported: hentai20, hentai18, manhwa18.\n"
        f"▸ Duplicates are skipped automatically and PDFs dump in the background.</blockquote>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_cancel("home"),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("START"),
    )


@commands_router.message(Command("queue"))
async def cmd_queue(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    items, total = await db.get_queue_page(page=0, per_page=8)
    text = (
        f"<b>◈ ᴘᴏsᴛ ǫᴜᴇᴜᴇ ({total})</b>\n\n"
        f"<blockquote>▸ Manage your 30-day Manhwa stock.\n"
        f"▸ ✓ = Ready | ↻ = Dumping PDFs | ✦ = Custom Banner Set.\n"
        f"▸ Tap any title to set a custom banner, preview, or post now.</blockquote>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_queue_list(items, page=0, total=total),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("QUEUE"),
    )


@commands_router.message(Command("scheduler"))
async def cmd_scheduler(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    paused = await db.is_scheduler_paused()
    slots = await db.get_post_times()
    q_count = await db.get_queue_count()
    days_left = math.ceil(q_count / max(1, len(slots))) if q_count else 0
    status_txt = "✕ ᴘᴀᴜsᴇᴅ" if paused else "✓ ᴀᴄᴛɪᴠᴇ"
    slots_txt = ", ".join(slots) if slots else "None"

    text = (
        f"<b>↻ 30-ᴅᴀʏ sᴄʜᴇᴅᴜʟᴇʀ (ɪsᴛ)</b>\n\n"
        f"<blockquote>"
        f"▸ sᴛᴀᴛᴜs : <code>{status_txt}</code>\n"
        f"▸ ǫᴜᴇᴜᴇ sᴛᴏᴄᴋ : <code>{q_count} Manhwas (~{days_left} Days)</code>\n"
        f"▸ ᴀᴄᴛɪᴠᴇ sʟᴏᴛs : <code>{html.escape(slots_txt)}</code>"
        f"</blockquote>\n\n"
        f"<i>Configure daily 12-hour AM/PM IST posting slots below.</i>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_scheduler(is_paused=paused),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("START"),
    )


@commands_router.message(Command("ongoing"))
async def cmd_ongoing(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    items = await db.get_all_ongoing()
    text = (
        f"<b>↻ ᴏɴɢᴏɪɴɢ ᴛʀᴀᴄᴋᴇʀ ({len(items)})</b>\n\n"
        f"<blockquote>▸ Auto-checks every {Config.ONGOING_CHECK_INTERVAL_HOURS} hours for new chapters.\n"
        f"▸ Tap any title to force-check, mark completed, or remove.</blockquote>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_ongoing_list(items),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("START"),
    )


@commands_router.message(Command("settings"))
async def cmd_settings(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    main_ch = await db.get_main_channel()
    upd_ch = await db.get_updates_channel()
    db_ch = await db.get_db_channel()
    log_ch = await db.get_log_channel()
    redir = await db.get_redirect_base_url()

    text = (
        f"<b>✦ sᴇᴛᴛɪɴɢs &amp; ᴄʜᴀɴɴᴇʟs</b>\n\n"
        f"<blockquote>"
        f"▸ ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ : <code>{main_ch or 'NOT SET'}</code>\n"
        f"▸ ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ : <code>{upd_ch or 'NOT SET'}</code>\n"
        f"▸ ᴘʀɪᴠᴀᴛᴇ ᴅʙ ᴄʜᴀɴɴᴇʟ : <code>{db_ch or 'NOT SET'}</code>\n"
        f"▸ ʟᴏɢ ᴄʜᴀɴɴᴇʟ : <code>{log_ch or 'OWNER DM'}</code>\n"
        f"▸ ʀᴇᴅɪʀᴇᴄᴛ ᴜʀʟ : <code>{html.escape(redir or 'DIRECT FILESTORE')}</code>"
        f"</blockquote>\n\n"
        f"<i>Tap any button below to update channels, redirector, or photo pools.</i>"
    )
    await send_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_settings(),
        user_msg_id=message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
    )


# ============================================================
# ◆ /SCOUT — SMART MULTI-SOURCE DISCOVERY COMMAND
# ============================================================
@commands_router.message(Command("scout"))
async def cmd_scout(message: Message, state: FSMContext, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    uid = message.from_user.id
    _cancel_timeout(uid)
    await state.clear()

    parts = (message.text or "").split()[1:]
    mode = "trending"
    default_limit = int(getattr(Config, "SCOUT_DEFAULT_LIMIT", 10))
    max_limit = int(getattr(Config, "SCOUT_MAX_LIMIT", 15))
    limit = default_limit

    for arg in parts:
        token = arg.strip().lower()
        if token in ("trending", "completed"):
            mode = token
        elif token.isdigit():
            limit = max(1, min(int(token), max_limit))

    spawn_bg_task(run_scout_discovery(bot, mode=mode, limit=limit, trigger="manual"))
    await message.answer(
        f"<b>✦ ʀᴇɪ — sᴄᴏᴜᴛ sᴄᴀɴ ɪɴɪᴛɪᴀᴛᴇᴅ</b>\n"
        f"<blockquote>▸ On it, Boss. Scanning all active sources for top <code>{limit}</code> "
        f"lightweight <code>{mode}</code> titles.\n"
        f"▸ Validated results will appear as a single paginated deck in your Log Channel shortly.</blockquote>",
        parse_mode="HTML",
    )


# ============================================================
# ◆ OWNER ADMIN MANAGEMENT & MENU SYNC (/ADDADMIN, /DELADMIN, /SETCMDS)
# ============================================================
@commands_router.message(Command("addadmin"))
async def cmd_addadmin(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != Config.OWNER_ID:
        await message.answer("<b>✕ OWNER ONLY COMMAND.</b>")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer(
            "<b>✕ ɪɴᴠᴀʟɪᴅ ᴜsᴀɢᴇ</b>\n<blockquote>▸ Usage: <code>/addadmin 123456789</code></blockquote>"
        )
        return

    target_id = int(parts[1].strip())
    await db.add_admin(target_id)
    await sync_bot_commands(bot, target_user_id=target_id)
    await message.answer(
        f"<b>✓ ᴀᴅᴍɪɴ ᴀᴅᴅᴇᴅ</b>\n<blockquote>▸ User <code>{target_id}</code> now has admin access.</blockquote>"
    )


@commands_router.message(Command("deladmin"))
async def cmd_deladmin(message: Message, bot: Bot) -> None:
    if not message.from_user or message.from_user.id != Config.OWNER_ID:
        await message.answer("<b>✕ OWNER ONLY COMMAND.</b>")
        return

    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.answer(
            "<b>✕ ɪɴᴠᴀʟɪᴅ ᴜsᴀɢᴇ</b>\n<blockquote>▸ Usage: <code>/deladmin 123456789</code></blockquote>"
        )
        return

    target_id = int(parts[1].strip())
    if target_id == Config.OWNER_ID:
        await message.answer("<b>✕ ᴄᴀɴɴᴏᴛ ʀᴇᴍᴏᴠᴇ ᴏᴡɴᴇʀ.</b>")
        return

    removed = await db.remove_admin(target_id)
    await sync_bot_commands(bot, target_user_id=target_id)
    if removed:
        await message.answer(
            f"<b>✓ ᴀᴅᴍɪɴ ʀᴇᴍᴏᴠᴇᴅ</b>\n<blockquote>▸ User <code>{target_id}</code> removed from admins.</blockquote>"
        )
    else:
        await message.answer(
            f"<b>◈ ɴᴏᴛ ғᴏᴜɴᴅ</b>\n<blockquote>▸ User <code>{target_id}</code> is not an admin.</blockquote>"
        )


@commands_router.message(Command("setcmds"))
async def cmd_setcmds(message: Message, bot: Bot) -> None:
    if not await _require_admin(message):
        return

    default_ok, synced_admins = await sync_bot_commands(bot)
    await message.answer(
        f"<b>✓ ᴄᴏᴍᴍᴀɴᴅ ᴍᴇɴᴜ ʀᴇғʀᴇsʜᴇᴅ</b>\n"
        f"<blockquote>▸ Default Scope: <code>{'OK' if default_ok else 'FAILED'}</code>\n"
        f"▸ Admins Synced: <code>{synced_admins}</code></blockquote>"
    )
