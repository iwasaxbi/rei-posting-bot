import asyncio
import base64
import html
import math
import re
from typing import Dict, Optional
from urllib.parse import parse_qs, urlparse

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from config import Config, LOGGER
from database.database import db
from Plugins.banner_gen import generate_manhwa_banner
from Plugins.downloading import request_dump_stop
from Plugins.scheduler import (
    AUTO_BANNER_VER,
    check_all_ongoing,
    check_single_ongoing,
    download_cover_bytes,
    download_cover_file,
    finalize_completed_manga,
    publish_queue_item,
    rescrape_manga_by_id,
)
from Plugins.scout_engine import get_scout_session, render_scout_session_page
from Plugins.scraper import detect_source, scrape_manga_url
from Plugins.ui_helper import (
    edit_or_anchor_menu,
    format_library_card,
    format_main_post_caption,
    format_queue_card,
    kb_batch_upload_done,
    kb_cancel,
    kb_home,
    kb_library_card,
    kb_library_list,
    kb_ongoing_card,
    kb_ongoing_list,
    kb_photo_pools,
    kb_post_sticker,
    kb_pick_ampm,
    kb_pick_hour,
    kb_pick_minute,
    kb_queue_card,
    kb_queue_list,
    kb_read_now,
    kb_remove_slots,
    kb_scheduler,
    kb_scout_card,
    kb_settings,
    safe_delete_message,
    send_anchor_menu,
    spawn_bg_task,
)

log = LOGGER(__name__)
router = Router(name="menus_router")

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_timeout_tasks: Dict[int, asyncio.Task] = {}
_VIEW_ONLY_ALERT = "✕ View-Only Mode — Only authorized admins can use this action."


# ============================================================
# ◆ FSM INPUT STATES
# ============================================================
class BotStates(StatesGroup):
    waiting_manhwa_urls = State()
    waiting_custom_banner = State()
    waiting_library_banner = State()
    waiting_library_search = State()
    waiting_channel_uid = State()
    waiting_redirect_url = State()
    waiting_pool_photos = State()
    waiting_post_sticker = State()


# ============================================================
# ◆ ANTI-FREEZE 5-MINUTE STATE TIMEOUT MANAGER
# ============================================================
def _cancel_timeout(user_id: int) -> None:
    task = _timeout_tasks.pop(user_id, None)
    if task and not task.done():
        task.cancel()


def _arm_timeout(bot: Bot, user_id: int, chat_id: int, state: FSMContext) -> None:
    _cancel_timeout(user_id)

    async def _watcher() -> None:
        try:
            await asyncio.sleep(Config.STATE_TIMEOUT_SECONDS)
            current = await state.get_state()
            if current is None:
                return
            await state.clear()
            paused = await db.is_scheduler_paused()
            await edit_or_anchor_menu(
                bot=bot,
                user_id=user_id,
                chat_id=chat_id,
                text=Config.MESSAGES["INPUT_TIMEOUT"],
                reply_markup=kb_home(scheduler_paused=paused),
                photo=db.pick_random_photo("START"),
                media_changed=True,
            )
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.warning(f"Timeout watcher error for {user_id}: {e}")
        finally:
            _timeout_tasks.pop(user_id, None)

    _timeout_tasks[user_id] = asyncio.create_task(_watcher())


# ============================================================
# ◆ SCREEN RENDERERS (DRY & ZERO-FLICKER)
# ============================================================
def _get_display_name(user) -> str:
    if not user:
        return "User"
    first = (getattr(user, "first_name", None) or "").strip()
    if first:
        return html.escape(first[:32])
    uname = (getattr(user, "username", None) or "").strip()
    if uname:
        return f"@{html.escape(uname[:32])}"
    return "User"


async def _render_home(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
    user_msg_id: Optional[int] = None,
    media_changed: bool = True,
    user_name: str = "",
) -> None:
    paused = await db.is_scheduler_paused()
    photo = db.pick_random_photo("START")

    if db.is_admin(user_id):
        home_text = Config.MESSAGES["HOME"]
    else:
        display = user_name or "User"
        home_text = (
            f"<b>↻ ʀᴇɪ ᴘᴏsᴛɪɴɢ ʙᴏᴛ</b>\n\n"
            f"<blockquote>"
            f"◆ ᴡᴇʟᴄᴏᴍᴇ, <b>{display}</b>\n"
            f"▸ ᴍᴏᴅᴇ : <code>ᴠɪᴇᴡ-ᴏɴʟʏ ᴘʀᴇᴠɪᴇᴡ</code>\n"
            f"▸ ᴇxᴘʟᴏʀᴇ ᴛʜᴇ ǫᴜᴇᴜᴇ, 30-ᴅᴀʏ sᴄʜᴇᴅᴜʟᴇʀ, ᴏɴɢᴏɪɴɢ ᴛʀᴀᴄᴋᴇʀ &amp; ʟɪʙʀᴀʀʏ ᴜɪ.\n"
            f"▸ ᴀᴅᴍɪɴ ᴀᴄᴛɪᴏɴs &amp; ᴘʀɪᴠᴀᴛᴇ sᴇᴛᴛɪɴɢs ᴀʀᴇ ʟᴏᴄᴋᴇᴅ."
            f"</blockquote>"
        )

    if user_msg_id is not None:
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=home_text,
            reply_markup=kb_home(scheduler_paused=paused),
            user_msg_id=user_msg_id,
            photo=photo,
        )
    else:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=home_text,
            reply_markup=kb_home(scheduler_paused=paused),
            message_id=message_id,
            photo=photo,
            media_changed=media_changed,
        )


async def _render_queue(
    bot: Bot,
    user_id: int,
    chat_id: int,
    page: int = 0,
    message_id: Optional[int] = None,
) -> None:
    items, total = await db.get_queue_page(page=page, per_page=8)
    if page > 0 and not items and total > 0:
        page = max(0, math.ceil(total / 8) - 1)
        items, total = await db.get_queue_page(page=page, per_page=8)

    text = (
        f"<b>◈ ᴘᴏsᴛ ǫᴜᴇᴜᴇ ({total})</b>\n\n"
        f"<blockquote>▸ Manage your 30-day Manhwa stock.\n"
        f"▸ ✓ = Ready | ↻ = Dumping PDFs | ✦ = Custom Banner Set.\n"
        f"▸ Tap any title to set a custom banner, preview, or post now.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_queue_list(items, page=page, total=total),
        message_id=message_id,
        photo=db.pick_random_photo("QUEUE"),
        media_changed=True,
    )


async def _get_queued_id_set() -> set:
    q_docs = await db.post_queue.find({}, {"manga_id": 1, "batch_id": 1}).to_list(length=500)
    q_ids = set()
    for d in q_docs:
        if d.get("manga_id"):
            q_ids.add(str(d["manga_id"]))
        if d.get("batch_id"):
            q_ids.add(str(d["batch_id"]))
    return q_ids


async def _render_library(
    bot: Bot,
    user_id: int,
    chat_id: int,
    page: int = 0,
    message_id: Optional[int] = None,
) -> None:
    items, total = await db.get_library_page(page=page, per_page=8)
    if page > 0 and not items and total > 0:
        page = max(0, math.ceil(total / 8) - 1)
        items, total = await db.get_library_page(page=page, per_page=8)

    queued_ids = await _get_queued_id_set()
    text = (
        f"<b>◈ ᴍᴀɴʜᴡᴀ ʟɪʙʀᴀʀʏ ({total})</b>\n\n"
        f"<blockquote>▸ ✓ = Posted | ○ = Queued Stock.\n"
        f"▸ Tap any title to manage banner, rescrape HD, or add to Ongoing.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_library_list(items, page=page, total=total, queued_ids=queued_ids),
        message_id=message_id,
        photo=db.pick_random_photo("START"),
        media_changed=True,
    )


async def _render_scheduler(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
) -> None:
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
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_scheduler(is_paused=paused),
        message_id=message_id,
        photo=db.pick_random_photo("START"),
        media_changed=True,
    )


async def _render_settings(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
) -> None:
    if db.is_admin(user_id):
        main_ch = await db.get_main_channel() or "NOT SET"
        upd_ch = await db.get_updates_channel() or "NOT SET"
        db_ch = await db.get_db_channel() or "NOT SET"
        log_ch = await db.get_log_channel() or "OWNER DM"
        redir = html.escape(await db.get_redirect_base_url() or "DIRECT FILESTORE")
        sticker_status = "✓ SET" if await db.get_post_sticker() else "NOT SET"
    else:
        main_ch = "HIDDEN (ADMIN ONLY)"
        upd_ch = "HIDDEN (ADMIN ONLY)"
        db_ch = "HIDDEN (ADMIN ONLY)"
        log_ch = "HIDDEN (ADMIN ONLY)"
        redir = "HIDDEN (ADMIN ONLY)"
        sticker_status = "HIDDEN (ADMIN ONLY)"

    text = (
        f"<b>✦ sᴇᴛᴛɪɴɢs &amp; ᴄʜᴀɴɴᴇʟs</b>\n\n"
        f"<blockquote>"
        f"▸ ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ : <code>{main_ch}</code>\n"
        f"▸ ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ : <code>{upd_ch}</code>\n"
        f"▸ ᴘʀɪᴠᴀᴛᴇ ᴅʙ ᴄʜᴀɴɴᴇʟ : <code>{db_ch}</code>\n"
        f"▸ ʟᴏɢ ᴄʜᴀɴɴᴇʟ : <code>{log_ch}</code>\n"
        f"▸ ʀᴇᴅɪʀᴇᴄᴛ ᴜʀʟ : <code>{redir}</code>\n"
        f"▸ ᴘᴏsᴛ sᴛɪᴄᴋᴇʀ : <code>{sticker_status}</code>"
        f"</blockquote>\n\n"
        f"<i>Tap any button below to update channels, redirector, photo pools, or divider sticker.</i>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_settings(),
        message_id=message_id,
        photo=db.pick_random_photo("SETTINGS"),
        media_changed=True,
    )


async def _render_post_sticker(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
) -> None:
    sticker_id = await db.get_post_sticker()
    status_txt = "✓ ACTIVE (SILENT DIVIDER)" if sticker_id else "✕ NOT SET"
    text = (
        f"<b>✦ ᴘᴏsᴛ ᴅɪᴠɪᴅᴇʀ sᴛɪᴄᴋᴇʀ</b>\n\n"
        f"<blockquote>"
        f"▸ sᴛᴀᴛᴜs : <code>{status_txt}</code>\n"
        f"▸ Sent silently right after every Main Channel post."
        f"</blockquote>\n\n"
        f"<i>Tap ＋ sᴇᴛ sᴛɪᴄᴋᴇʀ and send any Telegram sticker to save it automatically.</i>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_post_sticker(has_sticker=bool(sticker_id)),
        message_id=message_id,
        photo=db.pick_random_photo("SETTINGS"),
        media_changed=False,
    )


async def _render_photo_pools(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
) -> None:
    counts = db.get_pool_counts()
    text = (
        f"<b>✦ ʀᴀɴᴅᴏᴍ ᴘʜᴏᴛᴏs ᴘᴏᴏʟ</b>\n\n"
        f"<blockquote>"
        f"▸ sᴛᴀʀᴛ : <code>{counts['START']}</code> | "
        f"ǫᴜᴇᴜᴇ : <code>{counts['QUEUE']}</code> | "
        f"sᴇᴛᴛɪɴɢs : <code>{counts['SETTINGS']}</code>"
        f"</blockquote>\n\n"
        f"<i>Add multiple photos per category for instant zero-flicker rotation.</i>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_photo_pools(),
        message_id=message_id,
        photo=db.pick_random_photo("SETTINGS"),
        media_changed=True,
    )


# ============================================================
# ◆ /START & HOME NAVIGATION
# ============================================================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user:
        return

    _cancel_timeout(message.from_user.id)
    await state.clear()
    await _render_home(
        bot=bot,
        user_id=message.from_user.id,
        chat_id=message.chat.id,
        user_msg_id=message.message_id,
        user_name=_get_display_name(message.from_user),
    )


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data == "home")
async def cb_home(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()
    await _render_home(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        user_name=_get_display_name(callback.from_user),
    )


# ============================================================
# ◆ BULK ADD MANHWA (PRE-FLIGHT CHECK + DUPLICATE GUARD)
# ============================================================
@router.callback_query(F.data == "add_manhwa")
async def cb_add_manhwa(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    db_ch = await db.get_db_channel()
    if not db_ch:
        await callback.answer(
            "Configure Private DB Channel in Settings first.", show_alert=True
        )
        return

    await callback.answer()
    await state.set_state(BotStates.waiting_manhwa_urls)
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    text = (
        f"<b>＋ ᴀᴅᴅ ᴍᴀɴʜᴡᴀ (ʙᴜʟᴋ)</b>\n\n"
        f"<blockquote>▸ Send 1 or up to 30 Manhwa URLs (one per line).\n"
        f"▸ Supported: hentai20, hentai18, manhwa18.\n"
        f"▸ Duplicates are skipped automatically and PDFs dump in the background.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_cancel("home"),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.message(BotStates.waiting_manhwa_urls)
async def msg_add_manhwa_urls(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    raw_text = (message.text or "").strip()
    urls = _URL_RE.findall(raw_text)

    if not urls:
        spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ɴᴏ ᴠᴀʟɪᴅ ᴜʀʟs ғᴏᴜɴᴅ</b>\n\n"
                "<blockquote>▸ Please send valid http/https Manhwa links, or tap Cancel.</blockquote>"
            ),
            reply_markup=kb_cancel("home"),
            photo=db.pick_random_photo("START"),
        )
        return

    _cancel_timeout(uid)
    await state.clear()
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    added = 0
    skipped_dup = 0
    skipped_unsup = 0

    for url in dict.fromkeys(urls[:30]):
        source = detect_source(url)
        if not source:
            skipped_unsup += 1
            continue
        norm_url = url.strip().rstrip("/")
        in_lib = await db.recent_batches.find_one({"manga_link": norm_url})
        in_ong = await db.ongoing_tracker.find_one({"manga_link": norm_url})
        if await db.is_url_in_queue(url) or in_lib or in_ong:
            skipped_dup += 1
            continue
        manga_id = await db.next_manga_id()
        await db.add_to_queue(
            manga_link=url,
            source=source,
            manga_id=manga_id,
            title=url.rstrip("/").split("/")[-1].replace("-", " ").title(),
            ready_to_post=False,
        )
        added += 1

    summary = (
        f"<b>✓ ǫᴜᴇᴜᴇ ᴜᴘᴅᴀᴛᴇᴅ</b>\n\n"
        f"<blockquote>"
        f"▸ ᴀᴅᴅᴇᴅ : <code>{added}</code>\n"
        f"▸ ᴅᴜᴘʟɪᴄᴀᴛᴇs sᴋɪᴘᴘᴇᴅ : <code>{skipped_dup}</code>\n"
        f"▸ ᴜɴsᴜᴘᴘᴏʀᴛᴇᴅ : <code>{skipped_unsup}</code>"
        f"</blockquote>\n\n"
        f"<i>Background PDF dumper is processing queued items automatically.</i>"
    )
    paused = await db.is_scheduler_paused()
    await edit_or_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=chat_id,
        text=summary,
        reply_markup=kb_home(scheduler_paused=paused),
        photo=db.pick_random_photo("QUEUE"),
        media_changed=True,
    )


# ============================================================
# ◆ POST QUEUE, CUSTOM BANNER, PREVIEW & POST NOW
# ============================================================
@router.callback_query(F.data.startswith("queue:"))
async def cb_queue_list(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()
    page = int(callback.data.split(":")[1])
    await _render_queue(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        page=page,
        message_id=callback.message.message_id,
    )


@router.callback_query(F.data.startswith("qcard:"))
async def cb_queue_card(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    _, doc_id, page_str = callback.data.split(":")
    page = int(page_str)
    item = await db.get_queue_item(doc_id)
    if not item:
        await callback.answer("Item no longer in queue.", show_alert=True)
        await _render_queue(bot, callback.from_user.id, callback.message.chat.id, page, callback.message.message_id)
        return

    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()

    preview_photo = (
        item.get("custom_banner_file_id")
        or item.get("official_cover")
        or db.pick_random_photo("QUEUE")
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=format_queue_card(item),
        reply_markup=kb_queue_card(doc_id, page=page),
        message_id=callback.message.message_id,
        photo=preview_photo,
        media_changed=True,
    )


@router.callback_query(F.data.startswith("qbanner:"))
async def cb_set_custom_banner(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    _, doc_id, page_str = callback.data.split(":")
    await state.set_state(BotStates.waiting_custom_banner)
    await state.update_data(banner_doc_id=doc_id, banner_page=int(page_str))
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    text = (
        f"<b>＋ sᴇᴛ ᴄᴜsᴛᴏᴍ ʙᴀɴɴᴇʀ</b>\n\n"
        f"<blockquote>▸ Send your custom banner photo now.\n"
        f"▸ The bot will save its permanent Telegram file_id and use it when posting.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_cancel(f"qcard:{doc_id}:{page_str}"),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("QUEUE"),
        media_changed=False,
    )


@router.message(BotStates.waiting_custom_banner)
async def msg_receive_custom_banner(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    data = await state.get_data()
    doc_id = data.get("banner_doc_id", "")
    page = int(data.get("banner_page", 0))

    if not message.photo:
        spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ɪɴᴠᴀʟɪᴅ ɪɴᴘᴜᴛ</b>\n\n"
                "<blockquote>▸ Please send a compressed Photo (not a file/text), or tap Cancel.</blockquote>"
            ),
            reply_markup=kb_cancel(f"qcard:{doc_id}:{page}"),
            photo=db.pick_random_photo("QUEUE"),
        )
        return

    file_id = message.photo[-1].file_id
    await db.set_custom_banner(doc_id, file_id)
    _cancel_timeout(uid)
    await state.clear()
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    item = await db.get_queue_item(doc_id)
    if item:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=format_queue_card(item),
            reply_markup=kb_queue_card(doc_id, page=page),
            photo=file_id,
            media_changed=True,
        )
    else:
        await _render_queue(bot, uid, chat_id, page)


@router.callback_query(F.data.startswith("qprev:"))
async def cb_queue_preview(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    _, doc_id, _ = callback.data.split(":")
    item = await db.get_queue_item(doc_id)
    if not item:
        await callback.answer("Item not found.", show_alert=True)
        return

    await callback.answer("Generating HD preview...")

    title = item.get("title") or "Untitled"
    manga_type = item.get("manga_type") or "Manhwa"
    chapters = str(item.get("chapters_count") or "0")
    status = item.get("status") or "Ongoing"
    synopsis = (item.get("synopsis") or "").strip()
    custom_banner = (item.get("custom_banner_file_id") or "").strip()
    cached_auto_banner = (
        (item.get("auto_banner_file_id") or "").strip()
        if int(item.get("auto_banner_ver") or 0) == AUTO_BANNER_VER
        else ""
    )
    official_cover = (item.get("official_cover") or "").strip()
    official_cover_raw = (item.get("official_cover_raw") or "").strip()
    source = (item.get("source") or "").strip()
    manga_link = (item.get("manga_link") or "").strip()
    manga_id = str(item.get("manga_id") or item.get("batch_id") or "").strip()

    # Priority: Custom Banner -> Cached Auto HD Banner (0ms)
    photo_payload = custom_banner or cached_auto_banner
    generated_new_banner = False

    # 1. Fallback to Library / Ongoing for missing manga_link or saved banner_photo
    if manga_id and (not manga_link or (not photo_payload and not official_cover and not official_cover_raw)):
        try:
            lib_doc = await db.get_library_item(manga_id)
            ong_doc = await db.ongoing_tracker.find_one({"_id": manga_id})
            if not manga_link:
                manga_link = str(
                    (lib_doc or {}).get("manga_link")
                    or (ong_doc or {}).get("manga_link")
                    or ""
                ).strip()
                if manga_link and item.get("_id") is not None:
                    await db.post_queue.update_one(
                        {"_id": item["_id"]},
                        {"$set": {"manga_link": manga_link}},
                    )
            if not photo_payload and not official_cover and not official_cover_raw:
                saved_banner = str(
                    (lib_doc or {}).get("banner_photo")
                    or (ong_doc or {}).get("banner_photo")
                    or ""
                ).strip()
                if saved_banner:
                    if saved_banner.startswith(("http://", "https://")):
                        official_cover = saved_banner
                    else:
                        photo_payload = saved_banner
        except Exception as e:
            log.warning(f"Preview fallback DB lookup failed for {manga_id}: {e}")

    did_live_scrape = False

    async def _refresh_from_source(force_cover: bool = False) -> None:
        nonlocal official_cover, official_cover_raw, synopsis, source, status, manga_type, did_live_scrape
        if did_live_scrape or not manga_link:
            return
        did_live_scrape = True
        try:
            res = await scrape_manga_url(manga_link)
            if res and res.get("ok"):
                updates = {}
                scraped_cover = str(res.get("official_cover") or "").strip()
                scraped_cover_raw = str(res.get("official_cover_raw") or "").strip()
                scraped_syn = str(res.get("synopsis") or "").strip()
                scraped_source = str(res.get("source") or "").strip()
                scraped_status = str(res.get("status") or "").strip()
                scraped_type = str(res.get("manga_type") or res.get("type") or "").strip()

                if scraped_cover and (force_cover or not official_cover):
                    official_cover = scraped_cover
                    updates["official_cover"] = scraped_cover
                if scraped_cover_raw and (force_cover or not official_cover_raw):
                    official_cover_raw = scraped_cover_raw
                    updates["official_cover_raw"] = scraped_cover_raw
                if scraped_syn and not synopsis:
                    synopsis = scraped_syn
                    updates["synopsis"] = scraped_syn
                if scraped_source and not source:
                    source = scraped_source
                    updates["source"] = scraped_source
                if scraped_status and status == "Ongoing":
                    status = scraped_status
                    updates["status"] = scraped_status
                if scraped_type and manga_type == "Manhwa":
                    manga_type = scraped_type
                    updates["manga_type"] = scraped_type

                if updates and item.get("_id") is not None:
                    await db.post_queue.update_one(
                        {"_id": item["_id"]},
                        {"$set": updates},
                    )
        except Exception as e:
            log.warning(f"Preview live scrape fallback failed for {manga_link}: {e}")

    # 2. Live scrape fallback if cover or synopsis is missing in MongoDB
    if (not photo_payload and not official_cover and not official_cover_raw) or not synopsis:
        await _refresh_from_source(force_cover=False)

    # 3. Generate Auto HD Banner from official_cover / official_cover_raw (with stale-URL retry)
    if not photo_payload:
        cover_bytes = None
        if official_cover or official_cover_raw:
            try:
                cover_bytes = await download_cover_bytes(
                    official_cover or official_cover_raw,
                    source=source,
                    fallback_url=official_cover_raw,
                )
            except Exception as de:
                log.warning(f"Preview cover download failed for {title}: {de}")

        # If stored cover URL was stale/404, force a fresh live scrape and retry once
        if not cover_bytes and not did_live_scrape and manga_link:
            await _refresh_from_source(force_cover=True)
            if official_cover or official_cover_raw:
                try:
                    cover_bytes = await download_cover_bytes(
                        official_cover or official_cover_raw,
                        source=source,
                        fallback_url=official_cover_raw,
                    )
                except Exception as de:
                    log.warning(f"Preview cover retry failed for {title}: {de}")

        if cover_bytes:
            try:
                banner_bytes = await generate_manhwa_banner(
                    cover_bytes=cover_bytes,
                    title=title,
                    synopsis=synopsis,
                )
            except Exception as be:
                log.warning(f"Preview HD banner generation failed for {title}: {be}")
                banner_bytes = None

            if banner_bytes:
                photo_payload = BufferedInputFile(banner_bytes, filename="banner_preview.jpg")
                generated_new_banner = True
            else:
                photo_payload = BufferedInputFile(cover_bytes, filename="cover_preview.jpg")

    caption = format_main_post_caption(
        title=title,
        manga_type=manga_type,
        chapters=chapters,
        status=status,
        synopsis=synopsis,
        genres=item.get("genres"),
        rating=item.get("rating") or "N/A",
    )
    redir = await db.get_redirect_base_url()
    safe_start_param = await _resolve_valid_start_param(item, fallback_id=doc_id)
    markup = kb_read_now(safe_start_param, redirect_override=redir)

    try:
        if photo_payload:
            sent_msg = await bot.send_photo(
                chat_id=callback.message.chat.id,
                photo=photo_payload,
                caption=caption,
                parse_mode="HTML",
                reply_markup=markup,
            )
            # Cache permanent Telegram file_id for 0ms future Previews & Auto-Posts
            if (
                generated_new_banner
                and sent_msg
                and getattr(sent_msg, "photo", None)
                and item.get("_id") is not None
            ):
                await db.post_queue.update_one(
                    {"_id": item["_id"]},
                    {
                        "$set": {
                            "auto_banner_file_id": sent_msg.photo[-1].file_id,
                            "auto_banner_ver": AUTO_BANNER_VER,
                        }
                    },
                )
        else:
            reason_line = (
                "✕ ɴᴏ sᴏᴜʀᴄᴇ ᴜʀʟ sᴀᴠᴇᴅ — ᴛᴀᴘ ʙᴇʟᴏᴡ ᴛᴏ ᴀᴛᴛᴀᴄʜ ᴛʜᴇ ᴍᴀɴʜᴡᴀ ᴜʀʟ."
                if not manga_link
                else "✕ ᴏꜰꜰɪᴄɪᴀʟ ᴄᴏᴠᴇʀ ᴄᴏᴜʟᴅ ɴᴏᴛ ʙᴇ ꜰᴇᴛᴄʜᴇᴅ — ᴀᴛᴛᴀᴄʜ ᴀ ꜰʀᴇsʜ ᴜʀʟ ᴏʀ sᴇᴛ ᴀ ᴄᴜsᴛᴏᴍ ʙᴀɴɴᴇʀ."
            )
            warn_note = f"\n\n<blockquote>{reason_line}</blockquote>"
            rows = list(markup.inline_keyboard) if markup and getattr(markup, "inline_keyboard", None) else []
            rows.append(
                [
                    InlineKeyboardButton(
                        text="✦ ATTACH SOURCE URL",
                        callback_data=f"qurl:{doc_id}",
                        style="primary",
                    )
                ]
            )
            fallback_markup = InlineKeyboardMarkup(inline_keyboard=rows)
            await bot.send_message(
                chat_id=callback.message.chat.id,
                text=caption + warn_note,
                parse_mode="HTML",
                reply_markup=fallback_markup,
                disable_web_page_preview=True,
            )
    except Exception as e:
        log.warning(f"Preview send error: {e}")


async def _resolve_valid_start_param(item, fallback_id=""):
    """Finds a valid FileStore start token (m_ / cbatch / batch / get- / Base64) and self-heals post_queue."""
    import base64

    def _is_valid(val):
        s = str(val or "").strip().lstrip("/")
        if not s:
            return False
        if s.startswith(("m_", "cbatch", "batch", "get-")):
            return True
        try:
            padded = s + "=" * (-len(s) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="ignore")
            return decoded.startswith(("cbatch", "batch", "get-"))
        except Exception:
            return False

    raw_start = str(item.get("start_param") or "").strip()
    raw_manga_id = str(item.get("manga_id") or "").strip()
    raw_batch_id = str(item.get("batch_id") or "").strip()

    resolved = ""
    for cand in (raw_start, raw_manga_id, raw_batch_id):
        if _is_valid(cand):
            resolved = cand
            break

    if not resolved:
        manga_link = str(item.get("manga_link") or "").strip().rstrip("/")
        slug = manga_link.rsplit("/", 1)[-1].strip().lower() if manga_link else ""
        id_candidates = [c for c in dict.fromkeys([raw_start, raw_manga_id, raw_batch_id, slug]) if c]
        link_variants = [manga_link, manga_link + "/"] if manga_link else []

        try:
            or_clauses = []
            if id_candidates:
                or_clauses.append({"_id": {"$in": id_candidates}})
                or_clauses.append({"manga_id": {"$in": id_candidates}})
            if link_variants:
                or_clauses.append({"manga_link": {"$in": link_variants}})

            lib_doc = await db.recent_batches.find_one({"$or": or_clauses}) if or_clauses else None
            if lib_doc:
                for cand in (lib_doc.get("start_param"), lib_doc.get("manga_id"), lib_doc.get("_id")):
                    if _is_valid(cand):
                        resolved = str(cand).strip()
                        break

            if not resolved and item.get("title"):
                target_key = db._canonical_key(item.get("title", ""))
                if len(target_key) >= 6:
                    async for doc in db.recent_batches.find(
                        {}, {"_id": 1, "manga_id": 1, "start_param": 1, "title": 1}
                    ):
                        if db._canonical_key(doc.get("title", "")) == target_key:
                            for cand in (doc.get("start_param"), doc.get("manga_id"), doc.get("_id")):
                                if _is_valid(cand):
                                    resolved = str(cand).strip()
                                    break
                            if resolved:
                                break

            if not resolved:
                ong_clauses = []
                if id_candidates:
                    ong_clauses.append({"_id": {"$in": id_candidates}})
                if link_variants:
                    ong_clauses.append({"manga_link": {"$in": link_variants}})
                ong_doc = await db.ongoing_tracker.find_one({"$or": ong_clauses}) if ong_clauses else None
                if ong_doc:
                    for cand in (ong_doc.get("batch_id"), ong_doc.get("_id")):
                        if _is_valid(cand):
                            resolved = str(cand).strip()
                            break
        except Exception as e:
            log.warning(f"start_param DB self-heal lookup failed for {item.get('_id')}: {e}")

    if resolved:
        if item.get("_id") is not None and resolved != raw_start:
            try:
                await db.post_queue.update_one(
                    {"_id": item["_id"]},
                    {"$set": {"start_param": resolved}},
                )
                item["start_param"] = resolved
            except Exception as e:
                log.warning(f"Failed to persist healed start_param for {item.get('_id')}: {e}")
        return resolved

    log.warning(
        f"No valid FileStore token found for queue item {item.get('_id')} "
        f"(start_param={raw_start!r}, manga_id={raw_manga_id!r}, batch_id={raw_batch_id!r})"
    )
    return raw_start or raw_manga_id or raw_batch_id or fallback_id


class QueueUrlStates(StatesGroup):
    waiting_url = State()


@router.callback_query(F.data.startswith("qurl:"))
async def cb_queue_attach_url(callback: CallbackQuery, state: FSMContext) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    doc_id = callback.data.split(":", 1)[1].strip()
    item = await db.get_queue_item(doc_id)
    if not item:
        await callback.answer("Queue item not found.", show_alert=True)
        return

    await callback.answer()
    await state.set_state(QueueUrlStates.waiting_url)
    await state.update_data(
        qurl_doc_id=doc_id,
        qurl_manga_id=str(item.get("manga_id") or item.get("batch_id") or "").strip(),
    )

    title = item.get("title") or "Untitled"
    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✕ CANCEL",
                    callback_data="qurl_cancel",
                    style="danger",
                )
            ]
        ]
    )
    await callback.message.answer(
        f"<b>✦ ᴀᴛᴛᴀᴄʜ sᴏᴜʀᴄᴇ ᴜʀʟ</b>\n"
        f"<blockquote>▸ Title: {title}\n"
        f"▸ Send the Manhwa page URL (Hentai20 / Hentai18 / Manhwa18).\n"
        f"▸ The bot will scrape metadata, generate the HD Banner, and cache it permanently.</blockquote>",
        parse_mode="HTML",
        reply_markup=cancel_kb,
    )


@router.callback_query(F.data == "qurl_cancel")
async def cb_queue_url_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Cancelled.")
    try:
        await callback.message.edit_text(
            "<b>✕ ᴀᴄᴛɪᴏɴ ᴄᴀɴᴄᴇʟʟᴇᴅ</b>\n<blockquote>▸ Source URL attachment was cancelled.</blockquote>",
            parse_mode="HTML",
        )
    except Exception:
        pass


@router.message(QueueUrlStates.waiting_url)
async def msg_queue_receive_url(message: Message, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(message.from_user.id):
        await state.clear()
        return

    url = (message.text or "").strip()
    if not url.startswith(("http://", "https://")):
        await message.answer(
            "<b>✕ ɪɴᴠᴀʟɪᴅ ᴜʀʟ</b>\n<blockquote>▸ Please send a valid URL starting with https:// or tap Cancel.</blockquote>",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    doc_id = data.get("qurl_doc_id") or ""
    manga_id = data.get("qurl_manga_id") or ""
    await state.clear()

    item = await db.get_queue_item(doc_id)
    if not item:
        await message.answer(
            "<b>✕ ɪᴛᴇᴍ ɴᴏᴛ ꜰᴏᴜɴᴅ</b>\n<blockquote>▸ This queue item no longer exists.</blockquote>",
            parse_mode="HTML",
        )
        return

    status_msg = await message.answer(
        "<b>↻ ꜰᴇᴛᴄʜɪɴɢ ᴍᴇᴛᴀᴅᴀᴛᴀ & ɢᴇɴᴇʀᴀᴛɪɴɢ ʜᴅ ʙᴀɴɴᴇʀ...</b>",
        parse_mode="HTML",
    )

    try:
        res = await scrape_manga_url(url)
        if not res or not res.get("ok"):
            err = str((res or {}).get("error") or "Scrape failed.")
            await status_msg.edit_text(
                f"<b>✕ sᴄʀᴀᴘᴇ ꜰᴀɪʟᴇᴅ</b>\n<blockquote>▸ {err}</blockquote>",
                parse_mode="HTML",
            )
            return

        official_cover = str(res.get("official_cover") or "").strip()
        official_cover_raw = str(res.get("official_cover_raw") or "").strip()
        synopsis = str(res.get("synopsis") or "").strip()
        source = str(res.get("source") or "").strip()
        status = str(res.get("status") or item.get("status") or "Ongoing").strip()
        manga_type = str(res.get("manga_type") or res.get("type") or item.get("manga_type") or "Manhwa").strip()
        title = item.get("title") or res.get("title") or "Untitled"
        chapters = str(item.get("chapters_count") or res.get("chapters_count") or "0")

        updates = {
            "manga_link": url.rstrip("/"),
            "source": source,
            "official_cover": official_cover,
            "official_cover_raw": official_cover_raw,
            "synopsis": synopsis,
            "status": status,
            "manga_type": manga_type,
        }
        if item.get("_id") is not None:
            await db.post_queue.update_one({"_id": item["_id"]}, {"$set": updates})
        if manga_id:
            await db.recent_batches.update_one(
                {"_id": manga_id},
                {"$set": {"manga_link": url.rstrip("/"), "source": source}},
            )
            await db.ongoing_tracker.update_one(
                {"_id": manga_id},
                {"$set": {"manga_link": url.rstrip("/"), "source": source}},
            )

        cover_bytes = await download_cover_bytes(
            official_cover or official_cover_raw,
            source=source,
            fallback_url=official_cover_raw,
        )
        if not cover_bytes:
            await status_msg.edit_text(
                "<b>✕ ᴄᴏᴠᴇʀ ᴅᴏᴡɴʟᴏᴀᴅ ꜰᴀɪʟᴇᴅ</b>\n<blockquote>▸ Source URL was saved, but the cover image could not be downloaded.</blockquote>",
                parse_mode="HTML",
            )
            return

        banner_bytes = await generate_manhwa_banner(
            cover_bytes=cover_bytes,
            title=title,
            synopsis=synopsis,
        )
        photo_payload = (
            BufferedInputFile(banner_bytes, filename="banner_preview.jpg")
            if banner_bytes
            else BufferedInputFile(cover_bytes, filename="cover_preview.jpg")
        )

        item.update(updates)
        caption = format_main_post_caption(
            title=title,
            manga_type=manga_type,
            chapters=chapters,
            status=status,
            synopsis=synopsis,
            genres=res.get("genres") or item.get("genres"),
            rating=res.get("rating") or item.get("rating") or "N/A",
        )
        redir = await db.get_redirect_base_url()
        safe_start_param = await _resolve_valid_start_param(item, fallback_id=doc_id)
        markup = kb_read_now(safe_start_param, redirect_override=redir)

        sent_msg = await bot.send_photo(
            chat_id=message.chat.id,
            photo=photo_payload,
            caption=caption,
            parse_mode="HTML",
            reply_markup=markup,
        )
        if (
            banner_bytes
            and sent_msg
            and getattr(sent_msg, "photo", None)
            and item.get("_id") is not None
        ):
            await db.post_queue.update_one(
                {"_id": item["_id"]},
                {
                    "$set": {
                        "auto_banner_file_id": sent_msg.photo[-1].file_id,
                        "auto_banner_ver": AUTO_BANNER_VER,
                    }
                },
            )

        try:
            await status_msg.delete()
        except Exception:
            pass
    except Exception as e:
        log.warning(f"msg_queue_receive_url failed for {url}: {e}")
        await status_msg.edit_text(
            "<b>✕ ᴘʀᴏᴄᴇssɪɴɢ ꜰᴀɪʟᴇᴅ</b>\n<blockquote>▸ Could not generate the banner right now. Please try again.</blockquote>",
            parse_mode="HTML",
        )


@router.callback_query(F.data.startswith("qpost:"))
async def cb_queue_post_now(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    _, doc_id, page_str = callback.data.split(":")
    page = int(page_str)
    item = await db.get_queue_item(doc_id)
    if not item:
        await callback.answer("Item already removed.", show_alert=True)
        return
    if not item.get("ready_to_post"):
        await callback.answer("PDFs are still dumping. Wait until ✓ Ready.", show_alert=True)
        return
    if not await db.get_main_channel():
        await callback.answer("Configure Main Channel in Settings first.", show_alert=True)
        return

    await callback.answer("Publishing to Main Channel...")
    ok = await publish_queue_item(bot, item)
    if not ok:
        await callback.answer("Publish failed. Check Log Channel / Bot Admin rights.", show_alert=True)
        return
    await _render_queue(bot, callback.from_user.id, callback.message.chat.id, page, callback.message.message_id)


@router.callback_query(F.data.startswith("qdel:"))
async def cb_queue_delete(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    _, doc_id, page_str = callback.data.split(":")
    await db.remove_from_queue(doc_id)
    request_dump_stop()
    await callback.answer("Removed from queue & active dump stopped.")
    await _render_queue(bot, callback.from_user.id, callback.message.chat.id, int(page_str), callback.message.message_id)


# ============================================================
# ◆ 12-HOUR AM/PM IST SCHEDULER & 3-STEP SLOT PICKER
# ============================================================
@router.callback_query(F.data == "scheduler")
async def cb_scheduler(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    await _render_scheduler(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


@router.callback_query(F.data == "sched_toggle")
async def cb_sched_toggle(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    paused = await db.is_scheduler_paused()
    if paused:
        if not await db.get_main_channel() or not await db.get_db_channel():
            await callback.answer(
                "Configure Main & DB Channels in Settings before starting.", show_alert=True
            )
            return

    await db.set_scheduler_paused(not paused)
    await callback.answer("Scheduler Paused." if not paused else "Scheduler Activated.")
    await _render_scheduler(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


@router.callback_query(F.data == "slot_add")
async def cb_slot_add(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    text = (
        "<b>＋ ᴀᴅᴅ ɪsᴛ sʟᴏᴛ — sᴛᴇᴘ 1/3</b>\n\n"
        "<blockquote>▸ Select the Hour (12-Hour IST format).</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_pick_hour(),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.callback_query(F.data.startswith("slot_h:"))
async def cb_slot_hour(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    hour = int(callback.data.split(":")[1])
    text = (
        f"<b>＋ ᴀᴅᴅ ɪsᴛ sʟᴏᴛ — sᴛᴇᴘ 2/3</b>\n\n"
        f"<blockquote>▸ Selected Hour: <code>{hour}</code>\n▸ Now select the Minute.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_pick_minute(hour),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.callback_query(F.data.startswith("slot_m:"))
async def cb_slot_minute(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    _, h_str, minute = callback.data.split(":")
    hour = int(h_str)
    text = (
        f"<b>＋ ᴀᴅᴅ ɪsᴛ sʟᴏᴛ — sᴛᴇᴘ 3/3</b>\n\n"
        f"<blockquote>▸ Selected Time: <code>{hour}:{minute}</code>\n▸ Choose AM or PM (IST).</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_pick_ampm(hour, minute),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.callback_query(F.data.startswith("slot_save:"))
async def cb_slot_save(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    _, h_str, minute, ampm = callback.data.split(":")
    slot = f"{int(h_str)}:{minute} {ampm}"
    await db.add_post_time(slot)
    await callback.answer(f"Added {slot} IST.")
    await _render_scheduler(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


@router.callback_query(F.data == "slot_rm_menu")
async def cb_slot_rm_menu(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    slots = await db.get_post_times()
    if len(slots) <= 1:
        await callback.answer("At least 1 active slot must remain.", show_alert=True)
        return
    await callback.answer()
    text = (
        "<b>✕ ʀᴇᴍᴏᴠᴇ ᴛɪᴍᴇ sʟᴏᴛ</b>\n\n"
        "<blockquote>▸ Tap any IST slot below to remove it.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_remove_slots(slots),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.callback_query(F.data.startswith("slot_del:"))
async def cb_slot_del(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    slot = callback.data.split(":", 1)[1]
    await db.remove_post_time(slot)
    await callback.answer(f"Removed {slot}.")
    await _render_scheduler(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


# ============================================================
# ◆ MANHWA LIBRARY (ALL DUMPED / POSTED ARCHIVE)
# ============================================================
@router.callback_query(F.data.startswith("lib:"))
async def cb_library_list(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()
    page = int(callback.data.split(":")[1])
    await _render_library(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        page=page,
        message_id=callback.message.message_id,
    )


@router.callback_query(F.data.startswith("lcard:"))
async def cb_library_card(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    payload = callback.data[len("lcard:"):]
    batch_id, page_str = payload.rsplit(":", 1)
    page = int(page_str)
    item = await db.get_library_item(batch_id)
    if not item:
        await callback.answer("Item not found in library.", show_alert=True)
        await _render_library(bot, callback.from_user.id, callback.message.chat.id, page, callback.message.message_id)
        return

    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()

    banner = item.get("banner_photo") or ""
    photo_payload = None
    if banner:
        if str(banner).startswith(("http://", "https://")):
            photo_payload = await download_cover_file(banner, source=item.get("source", ""))
        else:
            photo_payload = banner

    if not photo_payload:
        photo_payload = db.pick_random_photo("START")

    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=format_library_card(item),
        reply_markup=kb_library_card(batch_id, page=page),
        message_id=callback.message.message_id,
        photo=photo_payload,
        media_changed=True,
    )


@router.callback_query(F.data.startswith("lbanner:"))
async def cb_library_banner(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    payload = callback.data[len("lbanner:"):]
    batch_id, page_str = payload.rsplit(":", 1)
    await state.set_state(BotStates.waiting_library_banner)
    await state.update_data(lib_batch_id=batch_id, lib_page=int(page_str))
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    text = (
        f"<b>＋ ᴜᴘᴅᴀᴛᴇ ʟɪʙʀᴀʀʏ ʙᴀɴɴᴇʀ</b>\n\n"
        f"<blockquote>▸ Send the new banner photo now.\n"
        f"▸ It will be saved in Library and auto-synced to future chapter updates.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_cancel(f"lcard:{batch_id}:{page_str}"),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.message(BotStates.waiting_library_banner)
async def msg_receive_library_banner(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    data = await state.get_data()
    batch_id = data.get("lib_batch_id", "")
    page = int(data.get("lib_page", 0))

    if not message.photo:
        spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ɪɴᴠᴀʟɪᴅ ɪɴᴘᴜᴛ</b>\n\n"
                "<blockquote>▸ Please send a compressed Photo (not a file/text), or tap Cancel.</blockquote>"
            ),
            reply_markup=kb_cancel(f"lcard:{batch_id}:{page}"),
            photo=db.pick_random_photo("START"),
        )
        return

    file_id = message.photo[-1].file_id
    await db.update_library_banner(batch_id, file_id)
    _cancel_timeout(uid)
    await state.clear()
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    item = await db.get_library_item(batch_id)
    if item:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=format_library_card(item),
            reply_markup=kb_library_card(batch_id, page=page),
            photo=file_id,
            media_changed=True,
        )
    else:
        await _render_library(bot, uid, chat_id, page)


@router.callback_query(F.data.startswith("lrescrape:"))
async def cb_library_rescrape_hd(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    payload = callback.data[len("lrescrape:"):]
    batch_id, _ = payload.rsplit(":", 1)
    item = await db.get_library_item(batch_id)
    if not item:
        await callback.answer("Library item not found.", show_alert=True)
        return

    manga_link = str(item.get("manga_link") or "").strip()
    if not manga_link:
        ong_doc = await db.ongoing_tracker.find_one({"_id": batch_id})
        if ong_doc:
            manga_link = str(ong_doc.get("manga_link") or "").strip()

    if not manga_link:
        await callback.answer(
            f"No saved URL for {batch_id}. Use /rescrape {batch_id} <url>",
            show_alert=True,
        )
        return

    await callback.answer("Queued for HD rescrape in background.")
    spawn_bg_task(rescrape_manga_by_id(bot, batch_id, url_override=manga_link))


@router.callback_query(F.data.startswith("lqueue:"))
async def cb_library_send_to_queue(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    payload = callback.data[len("lqueue:"):]
    batch_id, page_str = payload.rsplit(":", 1)
    page = int(page_str)

    item = await db.get_library_item(batch_id)
    if not item:
        await callback.answer("Library item not found.", show_alert=True)
        return

    manga_link = str(item.get("manga_link") or "").strip()
    if manga_link and await db.is_url_in_queue(manga_link):
        await callback.answer("Already in Post Queue.", show_alert=True)
        return

    existing_q = await db.post_queue.find_one({"$or": [{"manga_id": batch_id}, {"batch_id": batch_id}]})
    if existing_q:
        await callback.answer("Already in Post Queue.", show_alert=True)
        return

    source = str(item.get("source") or detect_source(manga_link) or "manhwa18")
    title = str(item.get("title") or batch_id)
    ch_ids = item.get("message_ids") or []
    ch_count = item.get("file_count") or len(ch_ids)
    banner = str(item.get("banner_photo") or "")

    await db.post_queue.insert_one(
        {
            "manga_link": manga_link,
            "source": source,
            "manga_id": batch_id,
            "batch_id": batch_id,
            "start_param": batch_id,
            "title": title,
            "manga_type": "Manhwa",
            "chapters_count": ch_count,
            "status": item.get("manga_status") or "Ongoing",
            "synopsis": "",
            "official_cover": banner if banner.startswith(("http://", "https://")) else "",
            "custom_banner_file_id": banner if banner and not banner.startswith(("http://", "https://")) else "",
            "ready_to_post": bool(ch_ids),
        }
    )

    await callback.answer("Sent to Post Queue (same manga_id).")
    _cancel_timeout(callback.from_user.id)
    await state.clear()
    await _render_queue(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        page=0,
        message_id=callback.message.message_id,
    )


@router.callback_query(F.data == "lib_search")
async def cb_library_search(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    await state.set_state(BotStates.waiting_library_search)
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    text = (
        "<b>⌕ sᴇᴀʀᴄʜ ʟɪʙʀᴀʀʏ</b>\n\n"
        "<blockquote>▸ Send part of a Manhwa title or its <code>manga_id</code>.\n"
        "▸ Matching results will appear instantly.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_cancel("lib:0"),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.message(BotStates.waiting_library_search)
async def msg_library_search(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    query = (message.text or "").strip()
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    if not query:
        return

    _cancel_timeout(uid)
    await state.clear()

    safe_rx = re.escape(query[:64])
    matches = (
        await db.recent_batches.find(
            {
                "$or": [
                    {"title": {"$regex": safe_rx, "$options": "i"}},
                    {"_id": {"$regex": safe_rx, "$options": "i"}},
                ]
            }
        )
        .sort("updated_at", -1)
        .limit(8)
        .to_list(length=8)
    )

    if not matches:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                f"<b>✕ ɴᴏ ʀᴇsᴜʟᴛs ғᴏᴜɴᴅ</b>\n\n"
                f"<blockquote>▸ Query: <code>{html.escape(query[:64])}</code>\n"
                f"▸ Tap ⌕ sᴇᴀʀᴄʜ to try another keyword.</blockquote>"
            ),
            reply_markup=kb_library_list([], page=0, total=0),
            photo=db.pick_random_photo("START"),
            media_changed=False,
        )
        return

    queued_ids = await _get_queued_id_set()
    await edit_or_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=chat_id,
        text=(
            f"<b>⌕ sᴇᴀʀᴄʜ ʀᴇsᴜʟᴛs ({len(matches)})</b>\n\n"
            f"<blockquote>▸ Query: <code>{html.escape(query[:64])}</code>\n"
            f"▸ ✓ = Posted | ○ = Queued Stock.</blockquote>"
        ),
        reply_markup=kb_library_list(matches, page=0, total=len(matches), queued_ids=queued_ids),
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.callback_query(F.data.startswith("longoing:"))
async def cb_library_add_ongoing(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    payload = callback.data[len("longoing:"):]
    batch_id, _ = payload.rsplit(":", 1)
    item = await db.get_library_item(batch_id)
    if not item:
        await callback.answer("Library item not found.", show_alert=True)
        return

    if db.is_completed_status(item.get("manga_status")):
        await callback.answer("Series is already marked Completed.", show_alert=True)
        return

    existing_ong = await db.ongoing_tracker.find_one({"_id": batch_id})
    if existing_ong and existing_ong.get("status") == "Ongoing":
        await callback.answer("Already tracked in Ongoing.", show_alert=True)
        return

    manga_link = str(item.get("manga_link") or "").strip().rstrip("/")
    if not manga_link:
        await callback.answer(
            f"No URL saved. Use /track {batch_id} <url>",
            show_alert=True,
        )
        return

    source = str(item.get("source") or detect_source(manga_link) or "manhwa18")
    title = str(item.get("title") or batch_id)
    msg_ids = item.get("message_ids") or []
    last_ch = str(len(msg_ids) if msg_ids else (item.get("file_count") or "0"))
    banner = str(item.get("banner_photo") or "")

    await db.track_ongoing_manga(
        manga_id=batch_id,
        source=source,
        manga_link=manga_link,
        title=title,
        last_chapter=last_ch,
        status="Ongoing",
        batch_id=batch_id,
        banner_photo=banner,
    )
    await db.recent_batches.update_one(
        {"_id": batch_id},
        {"$set": {"manga_status": "Ongoing"}},
    )
    await callback.answer("Added to Ongoing Tracker.")


@router.callback_query(F.data.startswith("ldel:"))
async def cb_library_delete(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    payload = callback.data[len("ldel:"):]
    batch_id, page_str = payload.rsplit(":", 1)
    page = int(page_str)

    await db.recent_batches.delete_one({"_id": batch_id})
    await callback.answer("Deleted from Library.")
    await _render_library(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        page=page,
        message_id=callback.message.message_id,
    )


def _extract_manga_id(raw_value: str) -> str:
    """
    Extracts and auto-decodes manga_id / batch_id from:
    - Full Telegram/Vercel READ NOW links (?start=...)
    - Raw Base64 start tokens (e.g. Y2JhdGNoMi0wYWM1MDFkNg -> cbatch2-0ac501d6)
    - Plain IDs (e.g. m_105, cbatch2-0ac501d6)
    """
    token = raw_value.strip()
    if token.startswith(("http://", "https://")) or "start=" in token:
        parsed = urlparse(token)
        qs = parse_qs(parsed.query)
        if qs.get("start"):
            token = qs["start"][0].strip()

    if re.match(r"^(m_|cbatch|batch)", token, re.IGNORECASE):
        return token

    try:
        padded = token + "=" * (-len(token) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8").strip()
        if re.fullmatch(r"[A-Za-z0-9_\-:]{3,80}", decoded):
            return decoded
    except Exception:
        pass

    return token


@router.message(Command("track"))
async def cmd_track_ongoing(message: Message) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        await message.answer(Config.MESSAGES["PRIVATE_LOCK"])
        return

    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer(
            "<b>Usage:</b> <code>/track &lt;read_now_link_or_id&gt; &lt;manhwa_url&gt; [last_ch]</code>\n"
            "<i>Auto-decodes links and auto-detects title &amp; latest chapter from source.</i>",
            parse_mode="HTML",
        )
        return

    manga_id = _extract_manga_id(parts[1])
    url = parts[2].strip().rstrip("/")
    manual_ch = parts[3].strip() if len(parts) >= 4 else ""
    source = detect_source(url)
    if not source:
        await message.answer("<b>✕ Unsupported or invalid Manhwa URL.</b>", parse_mode="HTML")
        return

    item = await db.get_library_item(manga_id)
    title = str((item or {}).get("title") or url.split("/")[-1].replace("-", " ").title())
    msg_ids = (item or {}).get("message_ids") or []
    db_ch_count = len(msg_ids) if msg_ids else int((item or {}).get("file_count") or 0)
    last_ch = manual_ch if manual_ch else str(db_ch_count)
    banner = str((item or {}).get("banner_photo") or "")

    scraped_status = str((item or {}).get("manga_status") or "")
    status_msg = None
    if not manual_ch and db_ch_count == 0:
        status_msg = await message.answer(
            "<b>↻ sʏɴᴄɪɴɢ ᴛɪᴛʟᴇ &amp; ᴄʜᴀᴘᴛᴇʀs ғʀᴏᴍ sᴏᴜʀᴄᴇ...</b>",
            parse_mode="HTML",
        )
        try:
            res = await scrape_manga_url(url)
            if res.get("ok"):
                if res.get("title"):
                    title = str(res["title"]).strip()
                chapters = res.get("chapters") or []
                scraped_ch = res.get("chapters_count") or len(chapters)
                if scraped_ch:
                    last_ch = str(scraped_ch)
                if not banner and res.get("official_cover"):
                    banner = str(res["official_cover"]).strip()
                if res.get("status"):
                    scraped_status = str(res["status"]).strip()
        except Exception as e:
            log.warning(f"cmd_track_ongoing auto-scrape failed for {manga_id}: {e}")

    if db.is_completed_status(scraped_status):
        await db.mark_manga_completed(manga_id, final_chapter=last_ch)
        comp_text = (
            f"<b>✓ ᴀʟʀᴇᴀᴅʏ ᴄᴏᴍᴘʟᴇᴛᴇᴅ</b>\n"
            f"<blockquote>▸ ɪᴅ : <code>{html.escape(manga_id)}</code>\n"
            f"▸ ᴛɪᴛʟᴇ : <code>{html.escape(title)}</code>\n"
            f"▸ sᴛᴀᴛᴜs : <code>Completed</code> (Not added to Ongoing)</blockquote>"
        )
        if status_msg:
            await status_msg.edit_text(comp_text, parse_mode="HTML")
        else:
            await message.answer(comp_text, parse_mode="HTML")
        return

    await db.track_ongoing_manga(
        manga_id=manga_id,
        source=source,
        manga_link=url,
        title=title,
        last_chapter=last_ch,
        status="Ongoing",
        batch_id=manga_id,
        banner_photo=banner,
    )
    await db.recent_batches.update_one(
        {"_id": manga_id},
        {"$set": {"manga_link": url, "source": source, "manga_status": "Ongoing"}},
    )

    done_text = (
        f"<b>✓ ᴀᴅᴅᴇᴅ ᴛᴏ ᴏɴɢᴏɪɴɢ</b>\n"
        f"<blockquote>▸ ɪᴅ : <code>{html.escape(manga_id)}</code>\n"
        f"▸ ᴛɪᴛʟᴇ : <code>{html.escape(title)}</code>\n"
        f"▸ ʟᴀsᴛ ᴄʜᴀᴘᴛᴇʀ : <code>{html.escape(last_ch)}</code></blockquote>"
    )
    if status_msg:
        await status_msg.edit_text(done_text, parse_mode="HTML")
    else:
        await message.answer(done_text, parse_mode="HTML")


@router.message(Command("rescrape"))
async def cmd_rescrape(message: Message, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        await message.answer(Config.MESSAGES["PRIVATE_LOCK"])
        return

    parts = (message.text or "").split()
    if len(parts) < 2:
        await message.answer(
            "<b>Usage:</b> <code>/rescrape &lt;manga_id&gt; [url]</code>\n"
            "<i>Or open Library → select Manhwa → tap ↻ ʀᴇsᴄʀᴀᴘᴇ ʜᴅ.</i>",
            parse_mode="HTML",
        )
        return

    manga_id = parts[1].strip()
    url_override = parts[2].strip() if len(parts) >= 3 else ""

    if url_override and not detect_source(url_override):
        await message.answer("Unsupported or invalid Manhwa URL.", parse_mode="HTML")
        return

    spawn_bg_task(rescrape_manga_by_id(bot, manga_id, url_override=url_override))
    await message.answer(
        f"<b>↻ HD Rescrape queued</b> for <code>{html.escape(manga_id)}</code>. Check Log Channel for progress.",
        parse_mode="HTML",
    )


@router.message(Command("banner"))
async def cmd_banner_preview(message: Message, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        await message.answer(Config.MESSAGES["PRIVATE_LOCK"])
        return

    raw_text = message.text or ""
    urls = _URL_RE.findall(raw_text)
    if not urls or not detect_source(urls[0]):
        await message.answer(
            "<b>Usage:</b> <code>/banner &lt;manhwa_url&gt;</code>\n"
            "<i>Generates a random HD Editorial banner (Supported: hentai20, hentai18, manhwa18).</i>",
            parse_mode="HTML",
        )
        return

    url = urls[0].strip()
    status_msg = await message.answer(
        "<b>↻ ɢᴇɴᴇʀᴀᴛɪɴɢ ʜᴅ ʙᴀɴɴᴇʀ ᴘʀᴇᴠɪᴇᴡ...</b>",
        parse_mode="HTML",
    )

    try:
        res = await scrape_manga_url(url)
        if not res.get("ok"):
            await status_msg.edit_text(
                f"<b>✕ sᴄʀᴀᴘᴇ ғᴀɪʟᴇᴅ</b>\n<blockquote>▸ {html.escape(str(res.get('error', 'Unknown')))}</blockquote>",
                parse_mode="HTML",
            )
            return

        cover_url = res.get("official_cover") or ""
        cover_raw_url = res.get("official_cover_raw") or ""
        cover_bytes = await download_cover_bytes(
            cover_url or cover_raw_url,
            source=res.get("source", ""),
            fallback_url=cover_raw_url,
        )
        if not cover_bytes:
            reason = "No cover URL found on page." if not (cover_url or cover_raw_url) else "Cover URL blocked or unreachable."
            await status_msg.edit_text(
                f"<b>✕ ᴄᴏᴠᴇʀ ᴅᴏᴡɴʟᴏᴀᴅ ғᴀɪʟᴇᴅ</b>\n<blockquote>▸ {reason}</blockquote>",
                parse_mode="HTML",
            )
            return

        banner_bytes = await generate_manhwa_banner(
            cover_bytes=cover_bytes,
            title=res.get("title") or "Untitled",
            synopsis=res.get("synopsis") or "",
            style="random",
        )
        if not banner_bytes:
            await status_msg.edit_text(
                "<b>✕ ʙᴀɴɴᴇʀ ɢᴇɴᴇʀᴀᴛɪᴏɴ ғᴀɪʟᴇᴅ</b>",
                parse_mode="HTML",
            )
            return

        await bot.send_photo(
            chat_id=message.chat.id,
            photo=BufferedInputFile(banner_bytes, filename="banner_hd.jpg"),
            caption=(
                f"<b>◈ ʜᴅ ʙᴀɴɴᴇʀ ᴘʀᴇᴠɪᴇᴡ</b>\n"
                f"<blockquote>▸ ᴛɪᴛʟᴇ : <code>{html.escape(res.get('title') or 'Untitled')}</code>\n"
                f"▸ sᴏᴜʀᴄᴇ : <code>{html.escape(res.get('source') or 'unknown')}</code></blockquote>"
            ),
            parse_mode="HTML",
        )
        await safe_delete_message(bot, message.chat.id, status_msg.message_id)
    except Exception as e:
        log.error(f"cmd_banner_preview error: {e}", exc_info=True)
        await status_msg.edit_text(
            f"<b>✕ ᴇʀʀᴏʀ</b>\n<blockquote>▸ <code>{html.escape(str(e)[:160])}</code></blockquote>",
            parse_mode="HTML",
        )


# ============================================================
# ◆ ONGOING MANHWA TRACKER
# ============================================================
@router.callback_query(F.data == "ongoing")
async def cb_ongoing_list(callback: CallbackQuery, bot: Bot) -> None:
    await callback.answer()
    items = await db.get_all_ongoing()
    text = (
        f"<b>↻ ᴏɴɢᴏɪɴɢ ᴛʀᴀᴄᴋᴇʀ ({len(items)})</b>\n\n"
        f"<blockquote>▸ Auto-checks every {Config.ONGOING_CHECK_INTERVAL_HOURS} hours for new chapters.\n"
        f"▸ Tap any title to force-check, mark completed, or remove.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_ongoing_list(items),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=True,
    )


@router.callback_query(F.data == "ongoing_check_all")
async def cb_ongoing_check_all(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer("Checking all ongoing Manhwas in background...")
    spawn_bg_task(check_all_ongoing(bot))


@router.callback_query(F.data.startswith("ocard:"))
async def cb_ongoing_card(callback: CallbackQuery, bot: Bot) -> None:
    mid = callback.data.split(":", 1)[1]
    doc = await db.ongoing_tracker.find_one({"_id": mid})
    if not doc:
        await callback.answer("Not found in tracker.", show_alert=True)
        return
    await callback.answer()
    text = (
        f"<b>◈ {html.escape(doc.get('title') or mid)}</b>\n\n"
        f"<blockquote>"
        f"▸ ɪᴅ : <code>{html.escape(mid)}</code>\n"
        f"▸ ʟᴀsᴛ ᴄʜᴀᴘᴛᴇʀ : <code>{html.escape(str(doc.get('last_chapter', '0')))}</code>\n"
        f"▸ sᴛᴀᴛᴜs : <code>{html.escape(doc.get('status', 'Ongoing'))}</code>"
        f"</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_ongoing_card(mid),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("START"),
        media_changed=False,
    )


@router.callback_query(F.data.startswith("ocheck:"))
async def cb_ongoing_check_one(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    mid = callback.data.split(":", 1)[1]
    await callback.answer("Checking for new chapters in background...")
    spawn_bg_task(check_single_ongoing(bot, mid))


@router.callback_query(F.data.startswith("odone:"))
async def cb_ongoing_done(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    mid = callback.data.split(":", 1)[1]
    await db.mark_manga_completed(mid)
    spawn_bg_task(finalize_completed_manga(bot=bot, manga_id=mid, trigger="manual"))
    await callback.answer("Marked Completed & syncing channels...")
    await cb_ongoing_list(callback, bot)


@router.callback_query(F.data.startswith("odel:"))
async def cb_ongoing_del(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    mid = callback.data.split(":", 1)[1]
    await db.remove_ongoing(mid)
    await callback.answer("Removed from tracker.")
    await cb_ongoing_list(callback, bot)


# ============================================================
# ◆ SETTINGS, STRICT CHANNEL UID VALIDATION & PHOTO POOLS
# ============================================================
@router.callback_query(F.data == "settings")
async def cb_settings(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()
    await _render_settings(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


@router.callback_query(F.data.startswith("set_ch:"))
async def cb_set_channel(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    kind = callback.data.split(":", 1)[1]
    await state.set_state(BotStates.waiting_channel_uid)
    await state.update_data(ch_kind=kind)
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    label_map = {
        "main": "MAIN CHANNEL",
        "updates": "UPDATES CHANNEL",
        "db": "PRIVATE DB CHANNEL",
        "log": "LOG CHANNEL",
    }
    text = (
        f"<b>◈ sᴇᴛ {label_map.get(kind, 'CHANNEL')}</b>\n\n"
        f"<blockquote>▸ Send the Channel UID starting with <code>-100</code>.\n"
        f"▸ Make sure this bot is already an Admin in that channel.\n"
        f"▸ Send <code>0</code> to clear it.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_cancel("settings"),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
        media_changed=False,
    )


@router.message(BotStates.waiting_channel_uid)
async def msg_receive_channel_uid(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    raw = (message.text or "").strip()
    data = await state.get_data()
    kind = data.get("ch_kind", "main")
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    setters = {
        "main": db.set_main_channel,
        "updates": db.set_updates_channel,
        "db": db.set_db_channel,
        "log": db.set_log_channel,
    }

    if raw == "0":
        await setters[kind](None)
        _cancel_timeout(uid)
        await state.clear()
        await _render_settings(bot, uid, chat_id)
        return

    if not re.fullmatch(r"-100\d{6,}", raw):
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ɪɴᴠᴀʟɪᴅ ᴄʜᴀɴɴᴇʟ ᴜɪᴅ</b>\n\n"
                "<blockquote>▸ Channel UID must start with <code>-100</code> (e.g. <code>-1001234567890</code>).\n"
                "▸ Send a valid UID or tap Cancel.</blockquote>"
            ),
            reply_markup=kb_cancel("settings"),
            photo=db.pick_random_photo("SETTINGS"),
        )
        return

    ch_id = int(raw)
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id=ch_id, user_id=me.id)
        if member.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
            raise PermissionError("Bot is not an administrator.")
    except Exception as e:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ʙᴏᴛ ɴᴏᴛ ᴀᴅᴍɪɴ ɪɴ ᴄʜᴀɴɴᴇʟ</b>\n\n"
                f"<blockquote>▸ Could not verify admin rights for <code>{ch_id}</code>.\n"
                f"▸ Add this bot as Admin there first, then send the UID again.\n"
                f"▸ Detail: <code>{html.escape(str(e)[:120])}</code></blockquote>"
            ),
            reply_markup=kb_cancel("settings"),
            photo=db.pick_random_photo("SETTINGS"),
        )
        return

    await setters[kind](ch_id)
    _cancel_timeout(uid)
    await state.clear()
    await _render_settings(bot, uid, chat_id)


@router.callback_query(F.data == "set_redirect")
async def cb_set_redirect(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    await state.set_state(BotStates.waiting_redirect_url)
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    text = (
        "<b>◈ sᴇᴛ ʀᴇᴅɪʀᴇᴄᴛ ʙᴀsᴇ ᴜʀʟ</b>\n\n"
        "<blockquote>▸ Send your Vercel redirector base URL (e.g. <code>https://your-app.vercel.app</code>).\n"
        "▸ Send <code>clear</code> to fallback to direct FileStore links.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_cancel("settings"),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
        media_changed=False,
    )


@router.message(BotStates.waiting_redirect_url)
async def msg_receive_redirect_url(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    raw = (message.text or "").strip()
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    if raw.lower() == "clear":
        await db.set_redirect_base_url("")
    elif raw.startswith(("http://", "https://")):
        await db.set_redirect_base_url(raw)
    else:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ɪɴᴠᴀʟɪᴅ ᴜʀʟ</b>\n\n"
                "<blockquote>▸ URL must start with <code>https://</code>, or send <code>clear</code>.</blockquote>"
            ),
            reply_markup=kb_cancel("settings"),
            photo=db.pick_random_photo("SETTINGS"),
        )
        return

    _cancel_timeout(uid)
    await state.clear()
    await _render_settings(bot, uid, chat_id)


@router.callback_query(F.data == "photo_pools")
async def cb_photo_pools(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()
    await _render_photo_pools(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


@router.callback_query(F.data.startswith("pool_add:"))
async def cb_pool_add(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    cat = callback.data.split(":", 1)[1].upper()
    await state.set_state(BotStates.waiting_pool_photos)
    await state.update_data(pool_cat=cat, pool_added=0)
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    text = (
        f"<b>＋ ᴀᴅᴅ ᴘʜᴏᴛᴏs — {cat} ᴘᴏᴏʟ</b>\n\n"
        f"<blockquote>▸ Send one or multiple photos in a row.\n"
        f"▸ Tap ✓ ᴅᴏɴᴇ when finished.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_batch_upload_done(cat),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
        media_changed=False,
    )


@router.message(BotStates.waiting_pool_photos)
async def msg_receive_pool_photo(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    data = await state.get_data()
    cat = data.get("pool_cat", "START")
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    if not message.photo:
        return

    file_id = message.photo[-1].file_id
    total_in_cat = await db.add_pool_photo(cat, file_id)
    added_count = int(data.get("pool_added", 0)) + 1
    await state.update_data(pool_added=added_count)
    _arm_timeout(bot, uid, chat_id, state)

    text = (
        f"<b>＋ ᴀᴅᴅ ᴘʜᴏᴛᴏs — {cat} ᴘᴏᴏʟ</b>\n\n"
        f"<blockquote>▸ Added this session: <code>{added_count}</code>\n"
        f"▸ Total in {cat} pool: <code>{total_in_cat}</code>\n"
        f"▸ Send more photos or tap ✓ ᴅᴏɴᴇ.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=uid,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_batch_upload_done(cat),
        photo=file_id,
        media_changed=True,
    )


@router.callback_query(F.data.startswith("pool_clr:"))
async def cb_pool_clear(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    cat = callback.data.split(":", 1)[1].upper()
    await db.clear_pool_photos(cat)
    await callback.answer(f"Cleared {cat} photo pool.")
    await _render_photo_pools(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


@router.callback_query(F.data == "post_sticker")
async def cb_post_sticker(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    await callback.answer()
    _cancel_timeout(callback.from_user.id)
    await state.clear()
    await _render_post_sticker(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


@router.callback_query(F.data == "post_sticker_set")
async def cb_post_sticker_set(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await callback.answer()
    await state.set_state(BotStates.waiting_post_sticker)
    _arm_timeout(bot, callback.from_user.id, callback.message.chat.id, state)

    text = (
        "<b>＋ sᴇᴛ ᴘᴏsᴛ sᴛɪᴄᴋᴇʀ</b>\n\n"
        "<blockquote>▸ Send any Telegram sticker now.\n"
        "▸ Rei will save it automatically and post it silently under every Main Channel drop.</blockquote>"
    )
    await edit_or_anchor_menu(
        bot=bot,
        user_id=callback.from_user.id,
        chat_id=callback.message.chat.id,
        text=text,
        reply_markup=kb_cancel("post_sticker"),
        message_id=callback.message.message_id,
        photo=db.pick_random_photo("SETTINGS"),
        media_changed=False,
    )


@router.message(BotStates.waiting_post_sticker)
async def msg_receive_post_sticker(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    uid = message.from_user.id
    chat_id = message.chat.id
    spawn_bg_task(safe_delete_message(bot, chat_id, message.message_id))

    if not message.sticker:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=uid,
            chat_id=chat_id,
            text=(
                "<b>✕ ɪɴᴠᴀʟɪᴅ ɪɴᴘᴜᴛ</b>\n\n"
                "<blockquote>▸ Please send a Telegram Sticker (not a photo/text), or tap Cancel.</blockquote>"
            ),
            reply_markup=kb_cancel("post_sticker"),
            photo=db.pick_random_photo("SETTINGS"),
        )
        return

    await db.set_post_sticker(message.sticker.file_id)
    _cancel_timeout(uid)
    await state.clear()
    await _render_post_sticker(bot, uid, chat_id)


@router.callback_query(F.data == "post_sticker_clr")
async def cb_post_sticker_clear(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return
    await db.set_post_sticker("")
    await callback.answer("Post sticker cleared.")
    await _render_post_sticker(bot, callback.from_user.id, callback.message.chat.id, callback.message.message_id)


# ============================================================
# ◆ SMART SCOUT ENGINE — PAGINATED DECK & 2-STEP CALLBACKS
# ============================================================
def _parse_scout_cb(raw_data: str) -> tuple[str, str, int]:
    """Parses sc_action:{scout_id}[:{session_id}:{page_index}] safely."""
    parts = raw_data.split(":")
    scout_id = parts[1].strip() if len(parts) > 1 else ""
    session_id = parts[2].strip() if len(parts) > 2 else ""
    page_idx = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
    return scout_id, session_id, page_idx


async def _get_session_total(session_id: str) -> int:
    if not session_id:
        return 1
    session = await get_scout_session(session_id)
    return len(session.get("items") or []) if session else 1


@router.callback_query(F.data.startswith("sc_page:"))
async def cb_scout_page(callback: CallbackQuery, bot: Bot) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    parts = callback.data.split(":")
    if len(parts) < 3:
        await callback.answer()
        return

    session_id = parts[1].strip()
    page_idx = int(parts[2]) if parts[2].isdigit() else 0
    await callback.answer()

    ok = await render_scout_session_page(
        bot=bot,
        chat_id=callback.message.chat.id,
        message_id=callback.message.message_id,
        session_id=session_id,
        page_index=page_idx,
    )
    if not ok:
        await callback.answer(
            "Boss, this scout session has expired. Run /scout for fresh titles.",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("sc_add:"))
async def cb_scout_add_step1(callback: CallbackQuery) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    scout_id, session_id, page_idx = _parse_scout_cb(callback.data)
    doc = await db.get_scout_candidate(scout_id)
    if not doc:
        await callback.answer(
            "Boss, this scout card has expired. Run /scout for fresh titles.",
            show_alert=True,
        )
        return

    if doc.get("state") == "added":
        await callback.answer("Already queued, Boss.", show_alert=True)
        return

    await callback.answer()
    total_pages = await _get_session_total(session_id)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=kb_scout_card(
                scout_id=scout_id,
                source_url=doc.get("manga_link", ""),
                stage="confirm_add",
                session_id=session_id,
                page_index=page_idx,
                total_pages=total_pages,
            )
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("sc_cancel:"))
async def cb_scout_cancel(callback: CallbackQuery) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    scout_id, session_id, page_idx = _parse_scout_cb(callback.data)
    doc = await db.get_scout_candidate(scout_id)
    if not doc:
        await callback.answer("Card expired.", show_alert=True)
        return

    await callback.answer()
    total_pages = await _get_session_total(session_id)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=kb_scout_card(
                scout_id=scout_id,
                source_url=doc.get("manga_link", ""),
                stage="default",
                session_id=session_id,
                page_index=page_idx,
                total_pages=total_pages,
            )
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("sc_confirm:"))
async def cb_scout_confirm_add(callback: CallbackQuery) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    scout_id, session_id, page_idx = _parse_scout_cb(callback.data)
    doc = await db.get_scout_candidate(scout_id)
    if not doc:
        await callback.answer(
            "Boss, this scout card has expired. Run /scout for fresh titles.",
            show_alert=True,
        )
        return

    total_pages = await _get_session_total(session_id)
    if doc.get("state") == "added":
        await callback.answer("Already queued, Boss.", show_alert=True)
        return

    manga_link = (doc.get("manga_link") or "").strip()
    if await db.is_url_in_queue(manga_link):
        await db.mark_scout_candidate_state(scout_id, "added")
        await callback.answer("Already in Queue / Library, Boss.", show_alert=True)
        try:
            await callback.message.edit_reply_markup(
                reply_markup=kb_scout_card(
                    scout_id=scout_id,
                    source_url=manga_link,
                    stage="added",
                    session_id=session_id,
                    page_index=page_idx,
                    total_pages=total_pages,
                )
            )
        except Exception:
            pass
        return

    manga_id = await db.next_manga_id()
    await db.add_to_queue(
        manga_link=manga_link,
        source=doc.get("source") or detect_source(manga_link) or "manhwa18",
        manga_id=manga_id,
        title=doc.get("title") or "Untitled",
        manga_type="Manhwa",
        chapters_count=str(doc.get("chapters_count") or "0"),
        status=doc.get("status") or "Ongoing",
        synopsis=doc.get("synopsis") or "",
        official_cover=doc.get("official_cover") or "",
        ready_to_post=False,
    )
    await db.mark_scout_candidate_state(scout_id, "added", manga_id=manga_id)
    await callback.answer(f"Queued ({manga_id}), Boss.")

    try:
        await callback.message.edit_reply_markup(
            reply_markup=kb_scout_card(
                scout_id=scout_id,
                source_url=manga_link,
                stage="added",
                manga_id=manga_id,
                session_id=session_id,
                page_index=page_idx,
                total_pages=total_pages,
            )
        )
    except Exception:
        pass


@router.callback_query(F.data.startswith("sc_skip:"))
async def cb_scout_skip(callback: CallbackQuery) -> None:
    if not db.is_admin(callback.from_user.id):
        await callback.answer(_VIEW_ONLY_ALERT, show_alert=True)
        return

    scout_id, session_id, page_idx = _parse_scout_cb(callback.data)
    doc = await db.get_scout_candidate(scout_id)
    if not doc:
        await callback.answer("Boss, this scout card has expired.", show_alert=True)
        return

    await db.mark_scout_ignored(
        manga_link=doc.get("manga_link", ""),
        title=doc.get("title", ""),
        days=30,
    )
    await db.mark_scout_candidate_state(scout_id, "skipped")
    await callback.answer("Skipped for 30 days, Boss.")

    total_pages = await _get_session_total(session_id)
    try:
        await callback.message.edit_reply_markup(
            reply_markup=kb_scout_card(
                scout_id=scout_id,
                source_url=doc.get("manga_link", ""),
                stage="skipped",
                session_id=session_id,
                page_index=page_idx,
                total_pages=total_pages,
            )
        )
    except Exception:
        pass
