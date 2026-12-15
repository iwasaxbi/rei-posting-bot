# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import html
import logging
import re
from typing import Optional

from pyrogram import Client, enums, filters
from pyrogram.types import CallbackQuery, Message

from config import Config
from database.database import Seishiro
from Plugins.helper import (
    WAITING_ADD_ADMIN,
    WAITING_BULK_URLS,
    WAITING_IST_TIMES,
    WAITING_POOL_PHOTOS,
    WAITING_RM_ADMIN,
    edit_or_anchor_menu,
    format_ist_12h,
    kb_admins_panel,
    kb_cancel,
    kb_home,
    kb_photos_panel,
    kb_pool_upload_done,
    kb_queue_panel,
    kb_schedule_panel,
    kb_settings_main,
    kb_status_panel,
    parse_12h_ist_times,
    safe_delete_message,
    send_anchor_menu,
    spawn_bg_task,
    user_data,
    user_states,
)

logger = logging.getLogger(__name__)
logger.info("PLUGIN LOAD: start.py (Cron Bot UI Clone) loaded successfully")

_SEEN_USERS: set[int] = set()
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

_POOL_LABELS = {
    "START": "sᴛᴀʀᴛ ᴘᴏᴏʟ",
    "SETTINGS": "sᴇᴛᴛɪɴɢs ᴘᴏᴏʟ",
}


# ============================================================
# INTERNAL HELPERS (0ms RAM PHOTO POOL + STATE CLEANUP)
# ============================================================
def _start_photo() -> Optional[str]:
    return Seishiro.pick_random_photo("START")


def _settings_photo() -> Optional[str]:
    return Seishiro.pick_random_photo("SETTINGS")


def _should_rotate(category: str = "START") -> bool:
    return len(Seishiro.get_pool_photos(category)) > 1


def _clear_state(user_id: int) -> None:
    user_states.pop(user_id, None)
    user_data.pop(user_id, None)


async def _track_user_bg(client: Client, update) -> None:
    try:
        u = getattr(update, "from_user", None)
        if not u or getattr(u, "is_bot", False):
            return
        uid = int(u.id)
        if uid in _SEEN_USERS:
            return
        _SEEN_USERS.add(uid)
        await Seishiro.add_user(client, update)
    except Exception as e:
        logger.debug(f"Background user track ignored: {e}")


# ============================================================
# STRICT ADMIN-ONLY GLOBAL GUARD (group=-1)
# ============================================================
@Client.on_message(filters.private, group=-1)
async def strict_admin_message_guard(client: Client, message: Message):
    spawn_bg_task(_track_user_bg(client, message))

    u = getattr(message, "from_user", None)
    if not u or getattr(u, "is_bot", False):
        return

    if await Seishiro.is_admin(u.id):
        return

    await message.reply_text(
        Config.MESSAGES["PRIVATE_LOCK"],
        parse_mode=enums.ParseMode.HTML,
    )
    message.stop_propagation()


@Client.on_callback_query(group=-1)
async def strict_admin_callback_guard(client: Client, callback_query: CallbackQuery):
    spawn_bg_task(_track_user_bg(client, callback_query))

    u = getattr(callback_query, "from_user", None)
    if not u or getattr(u, "is_bot", False):
        return

    if await Seishiro.is_admin(u.id):
        return

    await callback_query.answer(
        "✕ Private Bot — Admin access only.",
        show_alert=True,
    )
    callback_query.stop_propagation()


# ============================================================
# CARD TEXT BUILDERS (CRON BOT MONOCHROME AESTHETICS)
# ============================================================
async def _build_home_text(first_name: str) -> str:
    safe_name = html.escape(first_name or "Admin")
    q_count = await Seishiro.get_queue_count()
    paused = await Seishiro.is_scheduler_paused()
    times = await Seishiro.get_post_times()
    sched_badge = "✕ ᴘᴀᴜsᴇᴅ" if paused else "✓ ᴀᴄᴛɪᴠᴇ"

    base = Config.MESSAGES["START"].replace("{first}", safe_name)
    return (
        f"{base}\n\n"
        f"<blockquote>"
        f"▸ ɪsᴛ ᴛɪᴍᴇ : <code>{format_ist_12h()} IST</code>\n"
        f"▸ sᴄʜᴇᴅᴜʟᴇʀ : <code>{sched_badge}</code>\n"
        f"▸ ᴘᴏsᴛ sʟᴏᴛs : <code>{', '.join(times)}</code>\n"
        f"▸ ǫᴜᴇᴜᴇ : <code>{q_count} ᴘᴇɴᴅɪɴɢ</code>"
        f"</blockquote>"
    )


async def _build_queue_text() -> tuple[str, bool]:
    items = await Seishiro.get_queue_list(limit=15)
    total = await Seishiro.get_queue_count()
    if not items:
        text = (
            "<b>›› ◈ ᴘᴏsᴛ ǫᴜᴇᴜᴇ (0)</b>\n\n"
            "<blockquote>▸ ǫᴜᴇᴜᴇ ɪs ᴇᴍᴘᴛʏ.</blockquote>\n"
            "› ᴛᴀᴘ <b>＋ ʙᴜʟᴋ ᴀᴅᴅ ᴜʀʟs</b> ᴏʀ ᴜsᴇ <code>/add</code> ᴛᴏ ǫᴜᴇᴜᴇ ᴍᴀɴʜᴡᴀs."
        )
        return text, False

    lines = []
    for idx, item in enumerate(items, start=1):
        label = item.get("title") or item.get("manga_link", "Unknown")
        if len(label) > 42:
            label = label[:39] + "..."
        badge = "✓" if item.get("ready_to_post") else "◈"
        lines.append(f"{idx}. <code>{badge}</code> {html.escape(label)}")

    extra = f"\n<i>...and {total - len(items)} more in queue.</i>" if total > len(items) else ""
    text = (
        f"<b>›› ◈ ᴘᴏsᴛ ǫᴜᴇᴜᴇ ({total})</b>\n\n"
        f"<blockquote>" + "\n".join(lines) + f"</blockquote>{extra}\n\n"
        f"▸ <code>✓</code> ʀᴇᴀᴅʏ ᴛᴏ ᴘᴏsᴛ  |  <code>◈</code> ᴡᴀɪᴛɪɴɢ ꜰᴏʀ ᴘʀᴏᴄᴇssɪɴɢ"
    )
    return text, True


async def _build_schedule_text() -> tuple[str, bool]:
    paused = await Seishiro.is_scheduler_paused()
    times = await Seishiro.get_post_times()
    last_slot = await Seishiro.get_last_posted_slot() or "ɴᴏɴᴇ"
    state_label = "✕ ᴘᴀᴜsᴇᴅ" if paused else "✓ ʀᴜɴɴɪɴɢ"

    text = (
        "<b>›› ✦ 12-ʜᴏᴜʀ ɪsᴛ sᴄʜᴇᴅᴜʟᴇʀ</b>\n\n"
        f"<blockquote>"
        f"▸ sᴛᴀᴛᴜs : <code>{state_label}</code>\n"
        f"▸ ᴄᴜʀʀᴇɴᴛ ɪsᴛ : <code>{format_ist_12h()} IST</code>\n"
        f"▸ ᴅᴀɪʟʏ sʟᴏᴛs : <code>{', '.join(times)}</code>\n"
        f"▸ ʟᴀsᴛ ᴘᴏsᴛᴇᴅ : <code>{html.escape(last_slot)}</code>"
        f"</blockquote>"
    )
    return text, paused


async def _build_status_text(client: Client) -> str:
    bot_instance = getattr(client, "bot_instance", None)
    is_running = bool(bot_instance and getattr(bot_instance, "processing", False))
    paused = await Seishiro.is_scheduler_paused()
    q_count = await Seishiro.get_queue_count()
    ongoing = await Seishiro.get_all_ongoing_mangas()
    upload_state = await Seishiro.get_upload_state()

    worker_line = "✓ ᴀᴄᴛɪᴠᴇ (sᴄʀᴀᴘɪɴɢ)" if is_running else "◈ ɪᴅʟᴇ"
    sched_line = "✕ ᴘᴀᴜsᴇᴅ" if paused else "✓ ᴏɴ"

    task_line = "ɴᴏɴᴇ"
    if isinstance(upload_state, dict):
        t = html.escape(str(upload_state.get("manga_title", "Working...")))
        task_line = f"{t} ({upload_state.get('processed', 0)}/{upload_state.get('total', 0)})"

    return (
        "<b>›› ↻ ᴇɴɢɪɴᴇ sᴛᴀᴛᴜs</b>\n\n"
        f"<blockquote>"
        f"▸ ɪsᴛ ᴛɪᴍᴇ : <code>{format_ist_12h()} IST</code>\n"
        f"▸ ᴡᴏʀᴋᴇʀ : <code>{worker_line}</code>\n"
        f"▸ sᴄʜᴇᴅᴜʟᴇʀ : <code>{sched_line}</code>\n"
        f"▸ ǫᴜᴇᴜᴇ : <code>{q_count} ᴘᴇɴᴅɪɴɢ</code>\n"
        f"▸ ᴏɴɢᴏɪɴɢ ᴛʀᴀᴄᴋᴇᴅ : <code>{len(ongoing)}</code>\n"
        f"▸ ᴄᴜʀʀᴇɴᴛ ᴛᴀsᴋ : <code>{task_line}</code>"
        f"</blockquote>"
    )


async def _build_settings_text(client: Client) -> str:
    me = await client.get_me()
    bot_username = f"@{me.username}" if me.username else "ʙᴏᴛ"
    counts = Seishiro.get_pool_counts()
    admins = await Seishiro.get_admins()
    redirect_status = "✓ ᴠᴇʀᴄᴇʟ" if Config.REDIRECT_BASE_URL else f"◈ @{Config.FILESTORE_BOT_USERNAME}"

    return (
        f"<blockquote>✦ sᴇᴛᴛɪɴɢs ᴏꜰ {html.escape(bot_username)}</blockquote>\n\n"
        f"›› <b>ᴀᴅᴍɪɴs :</b> <code>{len(admins)}</code>\n"
        f"›› <b>ᴘʜᴏᴛᴏ ᴘᴏᴏʟs :</b> <code>sᴛᴀʀᴛ: {counts['START']} | sᴇᴛᴛɪɴɢs: {counts['SETTINGS']}</code>\n"
        f"›› <b>ʀᴇᴀᴅ ɴᴏᴡ ʀᴏᴜᴛᴇ :</b> <code>{html.escape(redirect_status)}</code>\n"
        f"›› <b>ᴏɴɢᴏɪɴɢ ɪɴᴛᴇʀᴠᴀʟ :</b> <code>{Config.ONGOING_CHECK_INTERVAL_HOURS}ʜ</code>"
    )


def _build_photos_text() -> str:
    counts = Seishiro.get_pool_counts()
    return (
        "<blockquote>✦ ʀᴀɴᴅᴏᴍ ᴘʜᴏᴛᴏs ᴘᴏᴏʟ</blockquote>\n\n"
        f"›› <b>sᴛᴀʀᴛ :</b> <code>{counts['START']}</code>  |  "
        f"<b>sᴇᴛᴛɪɴɢs :</b> <code>{counts['SETTINGS']}</code>\n\n"
        "<i>ᴛᴀᴘ <b>＋ ᴀᴅᴅ</b> ᴛᴏ ᴜᴘʟᴏᴀᴅ ᴍᴜʟᴛɪᴘʟᴇ ᴘʜᴏᴛᴏs ɪɴ ᴀ ʀᴏᴡ, ᴏʀ <b>✕ ᴄʟᴇᴀʀ</b> ᴛᴏ ʀᴇsᴇᴛ.</i>"
    )


async def _build_channels_text() -> str:
    main_ch = await Seishiro.get_default_channel()
    dump_ch = await Seishiro.get_dump_channel()
    upd_ch = await Seishiro.get_updates_channel()
    log_ch = await Seishiro.get_log_channel()

    fmt = lambda v: f"<code>{v}</code>" if v else "<code>✗ ɴᴏᴛ sᴇᴛ</code>"
    return (
        "<blockquote>✦ ᴄʜᴀɴɴᴇʟ ʀᴏᴜᴛɪɴɢ</blockquote>\n\n"
        f"▸ <b>ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ :</b> {fmt(main_ch)}\n"
        f"▸ <b>ᴅʙ / ᴅᴜᴍᴘ ᴄʜᴀɴɴᴇʟ :</b> {fmt(dump_ch)}\n"
        f"▸ <b>ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ :</b> {fmt(upd_ch)}\n"
        f"▸ <b>ʟᴏɢ ᴄʜᴀɴɴᴇʟ :</b> {fmt(log_ch)}\n\n"
        "<i>ᴄᴏɴꜰɪɢᴜʀᴇ ᴠɪᴀ ᴇɴᴠ ᴠᴀʀs ᴏʀ ᴀᴅᴍɪɴ ᴄᴏᴍᴍᴀɴᴅs.</i>"
    )


async def _build_admins_text() -> str:
    admins = await Seishiro.get_admins()
    admin_ids = ", ".join(f"<code>{aid}</code>" for aid in admins)
    return (
        "<blockquote>✦ ᴀᴅᴍɪɴ sᴇᴛᴛɪɴɢs</blockquote>\n\n"
        f"<b>ᴀᴅᴍɪɴ ɪᴅs :</b> {admin_ids}\n\n"
        "<i>ᴜsᴇ ᴛʜᴇ ʙᴜᴛᴛᴏɴs ʙᴇʟᴏᴡ ᴛᴏ ᴀᴅᴅ ᴏʀ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴs.</i>"
    )


# ============================================================
# COMMANDS: /start, /add, /queue, /settime, /pause, /resume, /status
# ============================================================
@Client.on_message(filters.command("start") & filters.private)
async def cmd_start(client: Client, message: Message):
    user = message.from_user
    _clear_state(user.id)
    text = await _build_home_text(user.first_name)
    await send_anchor_menu(
        client=client,
        user_id=user.id,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_home(),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@Client.on_message(filters.command("add") & filters.private)
async def cmd_add(client: Client, message: Message):
    user_id = message.from_user.id
    raw = message.text.split(None, 1)[1].strip() if len(message.command) > 1 else ""

    if raw:
        await _process_bulk_urls(client, user_id, message.chat.id, raw, message.message_id)
        return

    user_states[user_id] = WAITING_BULK_URLS
    await send_anchor_menu(
        client=client,
        user_id=user_id,
        chat_id=message.chat.id,
        text=Config.MESSAGES["ADD_URLS_PROMPT"],
        reply_markup=kb_cancel("rei:home"),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@Client.on_message(filters.command("queue") & filters.private)
async def cmd_queue(client: Client, message: Message):
    _clear_state(message.from_user.id)
    text, has_items = await _build_queue_text()
    await send_anchor_menu(
        client=client,
        user_id=message.from_user.id,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_queue_panel(has_items),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@Client.on_message(filters.command("settime") & filters.private)
async def cmd_settime(client: Client, message: Message):
    user_id = message.from_user.id
    raw = message.text.split(None, 1)[1].strip() if len(message.command) > 1 else ""

    if raw:
        await _process_ist_times(client, user_id, message.chat.id, raw, message.message_id)
        return

    user_states[user_id] = WAITING_IST_TIMES
    await send_anchor_menu(
        client=client,
        user_id=user_id,
        chat_id=message.chat.id,
        text=Config.MESSAGES["SETTIME_PROMPT"],
        reply_markup=kb_cancel("rei:schedule"),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@Client.on_message(filters.command("pause") & filters.private)
async def cmd_pause(client: Client, message: Message):
    await Seishiro.set_scheduler_paused(True)
    text, paused = await _build_schedule_text()
    await send_anchor_menu(
        client=client,
        user_id=message.from_user.id,
        chat_id=message.chat.id,
        text="✕ sᴄʜᴇᴅᴜʟᴇʀ ᴘᴀᴜsᴇᴅ.\n\n" + text,
        reply_markup=kb_schedule_panel(paused),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@Client.on_message(filters.command("resume") & filters.private)
async def cmd_resume(client: Client, message: Message):
    await Seishiro.set_scheduler_paused(False)
    text, paused = await _build_schedule_text()
    await send_anchor_menu(
        client=client,
        user_id=message.from_user.id,
        chat_id=message.chat.id,
        text="✓ sᴄʜᴇᴅᴜʟᴇʀ ʀᴇsᴜᴍᴇᴅ.\n\n" + text,
        reply_markup=kb_schedule_panel(paused),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


@Client.on_message(filters.command("status") & filters.private)
async def cmd_status(client: Client, message: Message):
    _clear_state(message.from_user.id)
    text = await _build_status_text(client)
    await send_anchor_menu(
        client=client,
        user_id=message.from_user.id,
        chat_id=message.chat.id,
        text=text,
        reply_markup=kb_status_panel(),
        user_msg_id=message.message_id,
        photo=_start_photo(),
    )


# ============================================================
# CALLBACK NAVIGATION (ZERO-FLICKER IN-PLACE TRANSITIONS)
# ============================================================
@Client.on_callback_query(filters.regex(r"^rei:"))
async def rei_ui_callbacks(client: Client, callback_query: CallbackQuery):
    user = callback_query.from_user
    user_id = user.id
    chat_id = callback_query.message.chat.id
    msg_id = callback_query.message.id
    data = callback_query.data

    if data == "rei:home":
        await callback_query.answer()
        _clear_state(user_id)
        text = await _build_home_text(user.first_name)
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_home(), msg_id,
            photo=_start_photo(), media_changed=_should_rotate("START"),
        )

    elif data == "rei:add_queue":
        await callback_query.answer()
        user_states[user_id] = WAITING_BULK_URLS
        await edit_or_anchor_menu(
            client, user_id, chat_id, Config.MESSAGES["ADD_URLS_PROMPT"],
            kb_cancel("rei:home"), msg_id, photo=_start_photo(),
        )

    elif data == "rei:queue":
        await callback_query.answer()
        _clear_state(user_id)
        text, has_items = await _build_queue_text()
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_queue_panel(has_items), msg_id,
            photo=_start_photo(), media_changed=_should_rotate("START"),
        )

    elif data == "rei:clear_queue":
        await Seishiro.clear_queue()
        await callback_query.answer("✓ Queue cleared.")
        text, has_items = await _build_queue_text()
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_queue_panel(has_items), msg_id,
            photo=_start_photo(),
        )

    elif data == "rei:schedule":
        await callback_query.answer()
        _clear_state(user_id)
        text, paused = await _build_schedule_text()
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_schedule_panel(paused), msg_id,
            photo=_start_photo(), media_changed=_should_rotate("START"),
        )

    elif data == "rei:set_times":
        await callback_query.answer()
        user_states[user_id] = WAITING_IST_TIMES
        await edit_or_anchor_menu(
            client, user_id, chat_id, Config.MESSAGES["SETTIME_PROMPT"],
            kb_cancel("rei:schedule"), msg_id, photo=_start_photo(),
        )

    elif data == "rei:toggle_pause":
        current = await Seishiro.is_scheduler_paused()
        await Seishiro.set_scheduler_paused(not current)
        await callback_query.answer("✓ Scheduler resumed." if current else "✕ Scheduler paused.")
        text, paused = await _build_schedule_text()
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_schedule_panel(paused), msg_id,
            photo=_start_photo(),
        )

    elif data == "rei:status":
        await callback_query.answer("↻ Refreshed")
        _clear_state(user_id)
        text = await _build_status_text(client)
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_status_panel(), msg_id,
            photo=_start_photo(), media_changed=_should_rotate("START"),
        )

    elif data == "rei:settings":
        await callback_query.answer()
        _clear_state(user_id)
        text = await _build_settings_text(client)
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_settings_main(), msg_id,
            photo=_settings_photo(), media_changed=_should_rotate("SETTINGS"),
        )

    elif data == "rei:channels":
        await callback_query.answer()
        _clear_state(user_id)
        text = await _build_channels_text()
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_cancel("rei:settings"), msg_id,
            photo=_settings_photo(),
        )

    elif data == "rei:photos":
        await callback_query.answer()
        _clear_state(user_id)
        await edit_or_anchor_menu(
            client, user_id, chat_id, _build_photos_text(), kb_photos_panel(), msg_id,
            photo=_settings_photo(), media_changed=_should_rotate("SETTINGS"),
        )

    elif data.startswith("rei:pool_add:"):
        cat = data.split(":")[-1].upper()
        if cat not in _POOL_LABELS:
            await callback_query.answer("✕ Invalid pool.", show_alert=True)
            return
        await callback_query.answer()
        user_states[user_id] = WAITING_POOL_PHOTOS
        user_data[user_id] = {"pool_cat": cat, "added_session": 0}
        total = len(Seishiro.get_pool_photos(cat))
        prompt = (
            f"<blockquote>＋ ᴀᴅᴅ ᴛᴏ {_POOL_LABELS[cat]}</blockquote>\n\n"
            f"›› <b>ᴄᴜʀʀᴇɴᴛ ᴄᴏᴜɴᴛ :</b> <code>{total}</code>\n\n"
            "▸ sᴇɴᴅ ᴏɴᴇ ᴏʀ ᴍᴏʀᴇ ᴘʜᴏᴛᴏs (ᴏʀ ɪᴍᴀɢᴇ ᴜʀʟs) ɪɴ ᴀ ʀᴏᴡ.\n"
            "› ᴛᴀᴘ <b>✓ ᴅᴏɴᴇ</b> ᴡʜᴇɴ ꜰɪɴɪsʜᴇᴅ."
        )
        await edit_or_anchor_menu(
            client, user_id, chat_id, prompt, kb_pool_upload_done(), msg_id,
            photo=_settings_photo(),
        )

    elif data.startswith("rei:pool_clear:"):
        cat = data.split(":")[-1].upper()
        if cat not in _POOL_LABELS:
            await callback_query.answer("✕ Invalid pool.", show_alert=True)
            return
        await Seishiro.clear_pool_photos(cat)
        await callback_query.answer(f"✓ {cat} pool cleared.")
        await edit_or_anchor_menu(
            client, user_id, chat_id, _build_photos_text(), kb_photos_panel(), msg_id,
            photo=_settings_photo(), media_changed=True,
        )

    elif data == "rei:admins":
        if user_id != Config.USER_ID:
            await callback_query.answer("✕ Owner only.", show_alert=True)
            return
        await callback_query.answer()
        _clear_state(user_id)
        text = await _build_admins_text()
        await edit_or_anchor_menu(
            client, user_id, chat_id, text, kb_admins_panel(), msg_id,
            photo=_settings_photo(),
        )

    elif data == "rei:add_admin":
        if user_id != Config.USER_ID:
            await callback_query.answer("✕ Owner only.", show_alert=True)
            return
        await callback_query.answer()
        user_states[user_id] = WAITING_ADD_ADMIN
        prompt = (
            "<blockquote>＋ ᴀᴅᴅ ᴀᴅᴍɪɴ</blockquote>\n\n"
            "▸ sᴇɴᴅ ᴜsᴇʀ ɪᴅ(s) sᴇᴘᴀʀᴀᴛᴇᴅ ʙʏ sᴘᴀᴄᴇ.\n"
            "› ᴇxᴀᴍᴘʟᴇ : <code>123456789 987654321</code>"
        )
        await edit_or_anchor_menu(
            client, user_id, chat_id, prompt, kb_cancel("rei:admins"), msg_id,
            photo=_settings_photo(),
        )

    elif data == "rei:rm_admin":
        if user_id != Config.USER_ID:
            await callback_query.answer("✕ Owner only.", show_alert=True)
            return
        await callback_query.answer()
        user_states[user_id] = WAITING_RM_ADMIN
        prompt = (
            "<blockquote>✕ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴ</blockquote>\n\n"
            "▸ sᴇɴᴅ ᴀᴅᴍɪɴ ᴜsᴇʀ ɪᴅ(s) sᴇᴘᴀʀᴀᴛᴇᴅ ʙʏ sᴘᴀᴄᴇ.\n"
            "› ᴏᴡɴᴇʀ ɪᴅ ᴄᴀɴɴᴏᴛ ʙᴇ ʀᴇᴍᴏᴠᴇᴅ."
        )
        await edit_or_anchor_menu(
            client, user_id, chat_id, prompt, kb_cancel("rei:admins"), msg_id,
            photo=_settings_photo(),
        )


# ============================================================
# STATE INPUT HANDLERS (BULK URLS, 12H IST TIMES, PHOTO POOL, ADMINS)
# ============================================================
async def _process_bulk_urls(
    client: Client, user_id: int, chat_id: int, raw_text: str, user_msg_id: int
):
    urls = _URL_RE.findall(raw_text or "")
    added = 0
    skipped = 0

    for url in urls[:30]:
        if await Seishiro.is_url_in_queue(url):
            skipped += 1
            continue
        ok = await Seishiro.add_to_queue(manga_link=url)
        if ok:
            added += 1

    _clear_state(user_id)
    q_text, has_items = await _build_queue_text()
    summary = (
        f"✓ ᴀᴅᴅᴇᴅ <code>{added}</code> ᴜʀʟ(s) | ◈ sᴋɪᴘᴘᴇᴅ <code>{skipped}</code> ᴅᴜᴘʟɪᴄᴀᴛᴇ(s)\n\n"
        if urls
        else "✕ ɴᴏ ᴠᴀʟɪᴅ <code>http/https</code> ᴜʀʟs ꜰᴏᴜɴᴅ.\n\n"
    )
    await send_anchor_menu(
        client, user_id, chat_id, summary + q_text,
        kb_queue_panel(has_items), user_msg_id=user_msg_id, photo=_start_photo(),
    )


async def _process_ist_times(
    client: Client, user_id: int, chat_id: int, raw_text: str, user_msg_id: int
):
    valid, invalid = parse_12h_ist_times(raw_text)
    if not valid:
        err = (
            "<b>›› ✕ ɪɴᴠᴀʟɪᴅ ᴛɪᴍᴇ ꜰᴏʀᴍᴀᴛ</b>\n\n"
            "<blockquote>▸ ᴜsᴇ sᴛʀɪᴄᴛ 12-ʜᴏᴜʀ ᴀᴍ/ᴘᴍ ɪsᴛ ꜰᴏʀᴍᴀᴛ.\n"
            "› ᴇxᴀᴍᴘʟᴇ : <code>12:00 PM, 6:00 PM, 9:30 PM</code></blockquote>"
        )
        await send_anchor_menu(
            client, user_id, chat_id, err, kb_cancel("rei:schedule"),
            user_msg_id=user_msg_id, photo=_start_photo(),
        )
        return

    await Seishiro.set_post_times(valid)
    _clear_state(user_id)
    sched_text, paused = await _build_schedule_text()
    note = f"✓ ᴜᴘᴅᴀᴛᴇᴅ ɪsᴛ sʟᴏᴛs: <code>{', '.join(valid)}</code>"
    if invalid:
        note += f"\n◈ ɪɢɴᴏʀᴇᴅ ɪɴᴠᴀʟɪᴅ: <code>{html.escape(', '.join(invalid))}</code>"
    await send_anchor_menu(
        client, user_id, chat_id, note + "\n\n" + sched_text,
        kb_schedule_panel(paused), user_msg_id=user_msg_id, photo=_start_photo(),
    )


@Client.on_message(filters.private & ~filters.command(["start", "add", "queue", "settime", "pause", "resume", "status"]), group=2)
async def rei_state_input_handler(client: Client, message: Message):
    user_id = message.from_user.id
    state = user_states.get(user_id)
    if not state:
        return

    if state == WAITING_BULK_URLS:
        await _process_bulk_urls(client, user_id, message.chat.id, message.text or "", message.message_id)
        message.stop_propagation()

    elif state == WAITING_IST_TIMES:
        await _process_ist_times(client, user_id, message.chat.id, message.text or "", message.message_id)
        message.stop_propagation()

    elif state == WAITING_POOL_PHOTOS:
        info = user_data.get(user_id) or {}
        cat = info.get("pool_cat")
        if cat not in _POOL_LABELS:
            _clear_state(user_id)
            return

        new_val = ""
        if message.photo:
            new_val = message.photo.file_id
        elif message.text and message.text.strip().startswith(("http://", "https://")):
            new_val = message.text.strip()

        spawn_bg_task(safe_delete_message(client, message.chat.id, message.message_id))
        if not new_val:
            return

        total = await Seishiro.add_pool_photo(cat, new_val)
        added_session = int(info.get("added_session", 0)) + 1
        user_data[user_id] = {"pool_cat": cat, "added_session": added_session}

        status_text = (
            f"<blockquote>＋ ᴀᴅᴅ ᴛᴏ {_POOL_LABELS[cat]}</blockquote>\n\n"
            f"✓ ᴀᴅᴅᴇᴅ <code>+{added_session}</code> ᴛʜɪs sᴇssɪᴏɴ\n"
            f"›› <b>ᴛᴏᴛᴀʟ ɪɴ ᴘᴏᴏʟ :</b> <code>{total}</code>\n\n"
            "▸ sᴇɴᴅ ᴍᴏʀᴇ ᴘʜᴏᴛᴏs ᴏʀ ᴛᴀᴘ <b>✓ ᴅᴏɴᴇ</b>."
        )
        await edit_or_anchor_menu(
            client, user_id, message.chat.id, status_text,
            kb_pool_upload_done(), photo=_settings_photo(),
        )
        message.stop_propagation()

    elif state in (WAITING_ADD_ADMIN, WAITING_RM_ADMIN):
        if user_id != Config.USER_ID:
            _clear_state(user_id)
            return
        tokens = (message.text or "").strip().split()
        changed = 0
        for token in tokens:
            if token.isdigit():
                ok = (
                    await Seishiro.add_admin(int(token))
                    if state == WAITING_ADD_ADMIN
                    else await Seishiro.remove_admin(int(token))
                )
                if ok:
                    changed += 1
        _clear_state(user_id)
        verb = "ᴀᴅᴅᴇᴅ" if state == WAITING_ADD_ADMIN else "ʀᴇᴍᴏᴠᴇᴅ"
        note = f"✓ {verb} <code>{changed}</code> ᴀᴅᴍɪɴ(s).\n\n" if changed else ""
        text = await _build_admins_text()
        await send_anchor_menu(
            client, user_id, message.chat.id, note + text,
            kb_admins_panel(), user_msg_id=message.message_id, photo=_settings_photo(),
        )
        message.stop_propagation()