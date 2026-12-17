import html
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config import Config, LOGGER
from database.database import db
from Plugins.scraper import detect_source, scrape_manga_url
from Plugins.ui_helper import (
    cancel_input_timeout,
    edit_or_anchor_menu,
    format_main_post_caption,
    get_pool_photo,
    kb_cancel,
    kb_home,
    kb_ongoing_list,
    kb_pick_ampm,
    kb_pick_hour,
    kb_pick_minute,
    kb_queue_card,
    kb_queue_list,
    kb_read_now,
    kb_remove_slot,
    kb_scheduler,
    kb_settings,
    safe_answer,
    send_anchor_menu,
    should_rotate_media,
    spawn_bg_task,
    start_input_timeout,
    styled_btn,
)

log = LOGGER(__name__)
router = Router(name="menus")

IST = timezone(timedelta(hours=5, minutes=30))


class MenuStates(StatesGroup):
    waiting_manhwa_urls = State()
    waiting_custom_banner = State()
    waiting_channel_uid = State()
    waiting_redirect_url = State()
    waiting_pool_photo = State()


# ============================================================
# ◆ INTERNAL HELPERS & PRE-FLIGHT CHECKS
# ============================================================
def _now_ist_str() -> str:
    now = datetime.now(IST)
    return now.strftime("%I:%M %p IST").lstrip("0")


async def _preflight_channels() -> tuple[bool, str]:
    """Ensures Main Channel and Private DB Channel are configured before queue/scheduler actions."""
    main_ch = await db.get_main_channel()
    db_ch = await db.get_db_channel()
    missing = []
    if not main_ch:
        missing.append("Main Channel")
    if not db_ch:
        missing.append("Private DB Channel")
    if missing:
        return False, f"× Configure {', '.join(missing)} in SETTINGS first."
    return True, ""


async def _render_home(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
    user_msg_id: Optional[int] = None,
    notice: str = "",
) -> None:
    paused = await db.is_scheduler_paused()
    text = Config.MESSAGES["HOME"]
    if notice:
        text = f"<b>{notice}</b>\n\n{text}"

    markup = kb_home(scheduler_active=not paused)
    photo = get_pool_photo("START")

    if user_msg_id is not None:
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            user_msg_id=user_msg_id,
            photo=photo,
        )
    else:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            message_id=message_id,
            photo=photo,
            media_changed=should_rotate_media("START"),
        )


async def _render_scheduler(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
    notice: str = "",
) -> None:
    paused = await db.is_scheduler_paused()
    slots = await db.get_post_times()
    q_count = await db.get_queue_count()
    last_slot = await db.get_last_posted_slot() or "NONE"

    per_day = max(1, len(slots))
    days_left = round(q_count / per_day, 1) if q_count else 0

    status_label = "▶ ACTIVE" if not paused else "⏸ PAUSED"
    slots_text = ", ".join(slots) if slots else "NONE"

    header = f"<b>{notice}</b>\n\n" if notice else ""
    text = (
        f"{header}<b>» ↻ 12-HOUR IST SCHEDULER</b>\n\n"
        f"<blockquote>"
        f"▸ STATUS : <code>{status_label}</code>\n"
        f"▸ CURRENT IST : <code>{_now_ist_str()}</code>\n"
        f"▸ STOCK LEFT : <code>{q_count} Manhwas (~{days_left} Days)</code>\n"
        f"▸ ACTIVE SLOTS : <code>{html.escape(slots_text)}</code>\n"
        f"▸ LAST POSTED : <code>{html.escape(last_slot)}</code>"
        f"</blockquote>\n\n"
        f"<blockquote>◆ Use the buttons below to toggle autopilot or manage 12-hour AM/PM IST posting slots.</blockquote>"
    )

    await edit_or_anchor_menu(
        bot=bot,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        reply_markup=kb_scheduler(scheduler_active=not paused, has_slots=bool(slots)),
        message_id=message_id,
        photo=get_pool_photo("START"),
        media_changed=should_rotate_media("START"),
    )


async def _render_queue_page(
    bot: Bot,
    user_id: int,
    chat_id: int,
    page: int = 0,
    message_id: Optional[int] = None,
    user_msg_id: Optional[int] = None,
    notice: str = "",
) -> None:
    items, total = await db.get_queue_page(page=page, per_page=8)
    header = f"<b>{notice}</b>\n\n" if notice else ""

    if not items:
        text = (
            f"{header}<b>» ◆ POST QUEUE (0)</b>\n\n"
            f"<blockquote>◆ Your 30-day posting queue is currently empty. "
            f"Tap + ADD MANHWA to paste 1–30 supported URLs.</blockquote>"
        )
    else:
        text = (
            f"{header}<b>» ◆ POST QUEUE ({total} QUEUED)</b>\n\n"
            f"<blockquote>"
            f"◆ Select any title below to set a custom banner, preview the post, publish immediately, or remove it.\n"
            f"▸ <code>◆</code> Ready to Post  |  <code>↻</code> Dumping PDFs"
            f"</blockquote>"
        )

    markup = kb_queue_list(items, page=page, total=total, per_page=8)
    photo = get_pool_photo("START")

    if user_msg_id is not None:
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            user_msg_id=user_msg_id,
            photo=photo,
        )
    else:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            message_id=message_id,
            photo=photo,
            media_changed=should_rotate_media("START"),
        )


async def _render_queue_card(
    bot: Bot,
    user_id: int,
    chat_id: int,
    doc_id: str,
    page: int = 0,
    message_id: Optional[int] = None,
    user_msg_id: Optional[int] = None,
    notice: str = "",
) -> None:
    item = await db.get_queue_item(doc_id)
    if not item:
        await _render_queue_page(bot, user_id, chat_id, page=page, message_id=message_id)
        return

    title = html.escape(item.get("title") or "Untitled")
    chapters = html.escape(str(item.get("chapters_count") or "0"))
    status = html.escape(item.get("status") or "Ongoing")
    ready_str = "READY TO POST" if item.get("ready_to_post") else "DUMPING PDFs"
    has_custom = bool(item.get("custom_banner_file_id"))
    banner_str = "CUSTOM BANNER SET" if has_custom else "OFFICIAL COVER (FALLBACK)"

    header = f"<b>{notice}</b>\n\n" if notice else ""
    text = (
        f"{header}<b>» ◆ {title}</b>\n\n"
        f"<blockquote>"
        f"▸ MANGA ID : <code>{html.escape(item.get('manga_id', 'N/A'))}</code>\n"
        f"▸ CHAPTERS : <code>{chapters}</code>\n"
        f"▸ STATUS : <code>{status}</code>\n"
        f"▸ PIPELINE : <code>{ready_str}</code>\n"
        f"▸ BANNER : <code>{banner_str}</code>"
        f"</blockquote>\n\n"
        f"<blockquote>◆ Set a custom banner image, preview the exact Main Channel post, or publish now.</blockquote>"
    )

    banner_photo = item.get("custom_banner_file_id") or item.get("official_cover") or get_pool_photo("START")
    markup = kb_queue_card(doc_id=doc_id, page=page)

    if user_msg_id is not None:
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            user_msg_id=user_msg_id,
            photo=banner_photo,
        )
    else:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            message_id=message_id,
            photo=banner_photo,
            media_changed=True,
        )


async def _render_settings(
    bot: Bot,
    user_id: int,
    chat_id: int,
    message_id: Optional[int] = None,
    user_msg_id: Optional[int] = None,
    notice: str = "",
) -> None:
    main_ch = await db.get_main_channel()
    upd_ch = await db.get_updates_channel()
    db_ch = await db.get_db_channel()
    log_ch = await db.get_log_channel()
    redir = await db.get_redirect_base_url()
    pool_count = len(db.get_pool_photos("START"))

    header = f"<b>{notice}</b>\n\n" if notice else ""
    text = (
        f"{header}<b>» ✦ SYSTEM SETTINGS</b>\n\n"
        f"<blockquote>"
        f"▸ MAIN CHANNEL : <code>{main_ch or 'NOT SET'}</code>\n"
        f"▸ UPDATES CHANNEL : <code>{upd_ch or 'NOT SET'}</code>\n"
        f"▸ PRIVATE DB CHANNEL : <code>{db_ch or 'NOT SET'}</code>\n"
        f"▸ LOG CHANNEL : <code>{log_ch or 'NOT SET'}</code>\n"
        f"▸ REDIRECT URL : <code>{html.escape(redir) if redir else 'FILESTORE DIRECT'}</code>\n"
        f"▸ PHOTO POOL : <code>{pool_count} Photos</code>"
        f"</blockquote>\n\n"
        f"<blockquote>◆ Select any setting below to update. Bot admin rights are verified automatically.</blockquote>"
    )

    markup = kb_settings()
    photo = get_pool_photo("SETTINGS")

    if user_msg_id is not None:
        await send_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            user_msg_id=user_msg_id,
            photo=photo,
        )
    else:
        await edit_or_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            message_id=message_id,
            photo=photo,
            media_changed=should_rotate_media("SETTINGS"),
        )


# ============================================================
# ◆ /start & HOME NAVIGATION (STRICT ADMIN LOCK)
# ============================================================
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot):
    try:
        user = message.from_user
        if not user or user.is_bot:
            return
        if not db.is_admin(user.id):
            await message.answer(Config.MESSAGES["PRIVATE_LOCK"], parse_mode="HTML")
            return

        cancel_input_timeout(user.id)
        await state.clear()
        await _render_home(
            bot=bot,
            user_id=user.id,
            chat_id=message.chat.id,
            user_msg_id=message.message_id,
        )
    except Exception as e:
        log.error(f"cmd_start error: {e}", exc_info=True)


@router.callback_query(F.data == "home")
async def cb_home(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        cancel_input_timeout(callback.from_user.id)
        await state.clear()
        await _render_home(
            bot=bot,
            user_id=callback.from_user.id,
            chat_id=callback.message.chat.id,
            message_id=callback.message.message_id,
        )
    except Exception as e:
        log.error(f"cb_home error: {e}", exc_info=True)


# ============================================================
# ◆ + ADD MANHWA (BULK 1-30 URLs + PRE-FLIGHT CHECK)
# ============================================================
@router.callback_query(F.data == "add_manhwa")
async def cb_add_manhwa(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        user_id = callback.from_user.id
        if not db.is_admin(user_id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return

        ok, err = await _preflight_channels()
        if not ok:
            await safe_answer(callback, err, show_alert=True)
            return

        await safe_answer(callback)
        await state.set_state(MenuStates.waiting_manhwa_urls)
        start_input_timeout(
            bot, user_id, callback.message.chat.id, state,
            MenuStates.waiting_manhwa_urls.state, callback.message.message_id,
        )

        text = (
            "<b>» + ADD MANHWA TO QUEUE</b>\n\n"
            "<blockquote>"
            "◆ Paste 1 to 30 Manhwa URLs (one per line).\n"
            "▸ Supported Sites : <code>hentai20.io, hentai18.net, manhwa18.net</code>\n"
            "▸ Duplicates are skipped automatically.\n"
            "▸ PDFs will dump to your Private DB Channel in the background."
            "</blockquote>"
        )
        await edit_or_anchor_menu(
            bot=bot,
            user_id=user_id,
            chat_id=callback.message.chat.id,
            text=text,
            reply_markup=kb_cancel("home"),
            message_id=callback.message.message_id,
            photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_add_manhwa error: {e}", exc_info=True)


@router.message(MenuStates.waiting_manhwa_urls)
async def msg_receive_manhwa_urls(message: Message, state: FSMContext, bot: Bot):
    try:
        user_id = message.from_user.id
        if not db.is_admin(user_id):
            return

        raw_text = (message.text or "").strip()
        urls = [u.strip() for u in re.split(r"[\n\s]+", raw_text) if u.strip().startswith(("http://", "https://"))]

        if not urls:
            err_text = (
                "<b>» × INVALID INPUT</b>\n\n"
                "<blockquote>▸ No valid URLs found. Paste one or more <code>https://</code> Manhwa links, or tap CANCEL.</blockquote>"
            )
            await send_anchor_menu(
                bot, user_id, message.chat.id, err_text, kb_cancel("home"),
                user_msg_id=message.message_id, photo=get_pool_photo("START"),
            )
            return

        cancel_input_timeout(user_id)
        await state.clear()

        added, skipped_dup, unsupported, failed = 0, 0, 0, 0
        for url in urls[:30]:
            if not detect_source(url):
                unsupported += 1
                continue
            if await db.is_url_in_queue(url):
                skipped_dup += 1
                continue

            res = await scrape_manga_url(url)
            if not res.get("ok"):
                failed += 1
                continue

            manga_id = await db.next_manga_id()
            await db.add_to_queue(
                manga_link=res["url"],
                source=res["source"],
                manga_id=manga_id,
                title=res["title"],
                manga_type=res["type"],
                chapters_count=res["chapters_count"],
                status=res["status"],
                synopsis=res["synopsis"],
                official_cover=res["official_cover"],
                batch_id=manga_id,
                start_param=manga_id,
                ready_to_post=False,
            )
            added += 1

        notice = (
            f"◆ QUEUE UPDATED — Added: {added} | Duplicates: {skipped_dup} "
            f"| Unsupported: {unsupported} | Failed: {failed}"
        )
        await _render_queue_page(
            bot=bot,
            user_id=user_id,
            chat_id=message.chat.id,
            page=0,
            user_msg_id=message.message_id,
            notice=notice,
        )
    except Exception as e:
        log.error(f"msg_receive_manhwa_urls error: {e}", exc_info=True)


# ============================================================
# ◆ POST QUEUE, CUSTOM BANNER, PREVIEW, POST NOW & REMOVE
# ============================================================
@router.callback_query(F.data.startswith("queue:"))
async def cb_queue_page(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        cancel_input_timeout(callback.from_user.id)
        await state.clear()
        page = int(callback.data.split(":")[1])
        await _render_queue_page(
            bot, callback.from_user.id, callback.message.chat.id,
            page=page, message_id=callback.message.message_id,
        )
    except Exception as e:
        log.error(f"cb_queue_page error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("qcard:"))
async def cb_queue_card(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        cancel_input_timeout(callback.from_user.id)
        await state.clear()
        _, doc_id, page_str = callback.data.split(":")
        await _render_queue_card(
            bot, callback.from_user.id, callback.message.chat.id,
            doc_id=doc_id, page=int(page_str), message_id=callback.message.message_id,
        )
    except Exception as e:
        log.error(f"cb_queue_card error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("qbanner:"))
async def cb_set_custom_banner(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        user_id = callback.from_user.id
        if not db.is_admin(user_id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        _, doc_id, page_str = callback.data.split(":")
        await state.set_state(MenuStates.waiting_custom_banner)
        await state.update_data(doc_id=doc_id, page=int(page_str))
        start_input_timeout(
            bot, user_id, callback.message.chat.id, state,
            MenuStates.waiting_custom_banner.state, callback.message.message_id,
        )

        text = (
            "<b>» + SET CUSTOM BANNER</b>\n\n"
            "<blockquote>◆ Send a photo now to use as the custom banner for this Manhwa post. "
            "If cancelled, the official scraped cover will be used.</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, user_id, callback.message.chat.id, text,
            reply_markup=kb_cancel(f"qcard:{doc_id}:{page_str}"),
            message_id=callback.message.message_id,
            photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_set_custom_banner error: {e}", exc_info=True)


@router.message(MenuStates.waiting_custom_banner)
async def msg_receive_custom_banner(message: Message, state: FSMContext, bot: Bot):
    try:
        user_id = message.from_user.id
        if not db.is_admin(user_id):
            return

        data = await state.get_data()
        doc_id = data.get("doc_id", "")
        page = data.get("page", 0)

        if not message.photo:
            err_text = (
                "<b>» × INVALID BANNER</b>\n\n"
                "<blockquote>▸ Please send an image/photo (not text or a file), or tap CANCEL.</blockquote>"
            )
            await send_anchor_menu(
                bot, user_id, message.chat.id, err_text,
                kb_cancel(f"qcard:{doc_id}:{page}"),
                user_msg_id=message.message_id, photo=get_pool_photo("START"),
            )
            return

        file_id = message.photo[-1].file_id
        await db.set_custom_banner(doc_id, file_id)
        cancel_input_timeout(user_id)
        await state.clear()

        await _render_queue_card(
            bot, user_id, message.chat.id, doc_id=doc_id, page=page,
            user_msg_id=message.message_id, notice="◆ CUSTOM BANNER SAVED",
        )
    except Exception as e:
        log.error(f"msg_receive_custom_banner error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("qprev:"))
async def cb_preview_post(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        _, doc_id, _ = callback.data.split(":")
        item = await db.get_queue_item(doc_id)
        if not item:
            await safe_answer(callback, "× Queue item not found.", show_alert=True)
            return

        await safe_answer(callback, "◆ Sending preview...")
        caption = format_main_post_caption(
            title=item.get("title", "Untitled"),
            manga_type=item.get("manga_type", "Manhwa"),
            chapters=item.get("chapters_count", "0"),
            status=item.get("status", "Ongoing"),
            synopsis=item.get("synopsis", ""),
        )
        redir = await db.get_redirect_base_url()
        markup = kb_read_now(item.get("start_param") or item.get("manga_id", ""), redirect_override=redir)
        photo = item.get("custom_banner_file_id") or item.get("official_cover")

        if photo:
            await bot.send_photo(
                chat_id=callback.message.chat.id,
                photo=photo,
                caption=caption,
                parse_mode="HTML",
                reply_markup=markup,
            )
        else:
            await bot.send_message(
                chat_id=callback.message.chat.id,
                text=caption,
                parse_mode="HTML",
                reply_markup=markup,
            )
    except Exception as e:
        log.error(f"cb_preview_post error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("qpost:"))
async def cb_post_now(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return

        ok, err = await _preflight_channels()
        if not ok:
            await safe_answer(callback, err, show_alert=True)
            return

        _, doc_id, page_str = callback.data.split(":")
        item = await db.get_queue_item(doc_id)
        if not item:
            await safe_answer(callback, "× Queue item not found.", show_alert=True)
            return
        if not item.get("ready_to_post"):
            await safe_answer(callback, "↻ PDFs are still dumping to DB Channel. Please wait.", show_alert=True)
            return

        await safe_answer(callback, "▶ Publishing to Main Channel...")
        from Plugins.scheduler import publish_queue_item

        published = await publish_queue_item(bot, item)
        notice = "▶ POST PUBLISHED TO MAIN CHANNEL" if published else "× FAILED TO PUBLISH POST"
        await _render_queue_page(
            bot, callback.from_user.id, callback.message.chat.id,
            page=int(page_str), message_id=callback.message.message_id, notice=notice,
        )
    except Exception as e:
        log.error(f"cb_post_now error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("qdel:"))
async def cb_remove_queue(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        _, doc_id, page_str = callback.data.split(":")
        await db.remove_from_queue(doc_id)
        await safe_answer(callback, "× Removed from queue.")
        await _render_queue_page(
            bot, callback.from_user.id, callback.message.chat.id,
            page=int(page_str), message_id=callback.message.message_id,
            notice="× ITEM REMOVED FROM QUEUE",
        )
    except Exception as e:
        log.error(f"cb_remove_queue error: {e}", exc_info=True)


# ============================================================
# ◆ 12-HOUR AM/PM IST SCHEDULER & BUTTON PICKER
# ============================================================
@router.callback_query(F.data == "scheduler_menu")
async def cb_scheduler_menu(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        cancel_input_timeout(callback.from_user.id)
        await state.clear()
        await _render_scheduler(
            bot, callback.from_user.id, callback.message.chat.id,
            message_id=callback.message.message_id,
        )
    except Exception as e:
        log.error(f"cb_scheduler_menu error: {e}", exc_info=True)


@router.callback_query(F.data == "sched_toggle")
async def cb_sched_toggle(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return

        currently_paused = await db.is_scheduler_paused()
        if currently_paused:
            ok, err = await _preflight_channels()
            if not ok:
                await safe_answer(callback, err, show_alert=True)
                return

        await db.set_scheduler_paused(not currently_paused)
        toast = "▶ Scheduler started." if currently_paused else "⏸ Scheduler paused."
        await safe_answer(callback, toast)
        await _render_scheduler(
            bot, callback.from_user.id, callback.message.chat.id,
            message_id=callback.message.message_id,
        )
    except Exception as e:
        log.error(f"cb_sched_toggle error: {e}", exc_info=True)


@router.callback_query(F.data == "slot_pick_hr")
async def cb_slot_pick_hr(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        text = (
            "<b>» + ADD IST TIME SLOT (STEP 1/3)</b>\n\n"
            "<blockquote>◆ Select the 12-hour clock Hour (1–12).</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, callback.from_user.id, callback.message.chat.id,
            text=text, reply_markup=kb_pick_hour(),
            message_id=callback.message.message_id, photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_slot_pick_hr error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("slot_hr:"))
async def cb_slot_pick_min(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        hour = int(callback.data.split(":")[1])
        text = (
            f"<b>» + ADD IST TIME SLOT (STEP 2/3)</b>\n\n"
            f"<blockquote>◆ Selected Hour: <code>{hour}</code>\n▸ Choose the minute interval below.</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, callback.from_user.id, callback.message.chat.id,
            text=text, reply_markup=kb_pick_minute(hour),
            message_id=callback.message.message_id, photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_slot_pick_min error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("slot_min:"))
async def cb_slot_pick_ampm(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        _, hr_str, minute = callback.data.split(":")
        hour = int(hr_str)
        text = (
            f"<b>» + ADD IST TIME SLOT (STEP 3/3)</b>\n\n"
            f"<blockquote>◆ Selected Time: <code>{hour}:{minute}</code>\n▸ Choose AM or PM (IST) to save.</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, callback.from_user.id, callback.message.chat.id,
            text=text, reply_markup=kb_pick_ampm(hour, minute),
            message_id=callback.message.message_id, photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_slot_pick_ampm error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("slot_save:"))
async def cb_slot_save(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        _, hr_str, minute, ampm = callback.data.split(":")
        slot = f"{int(hr_str)}:{minute} {ampm}"
        await db.add_post_time(slot)
        await safe_answer(callback, f"◆ Added slot: {slot} IST")
        await _render_scheduler(
            bot, callback.from_user.id, callback.message.chat.id,
            message_id=callback.message.message_id,
            notice=f"◆ ADDED IST SLOT: {slot}",
        )
    except Exception as e:
        log.error(f"cb_slot_save error: {e}", exc_info=True)


@router.callback_query(F.data == "slot_rem_menu")
async def cb_slot_rem_menu(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        slots = await db.get_post_times()
        text = (
            "<b>» × REMOVE IST TIME SLOT</b>\n\n"
            "<blockquote>◆ Tap any active slot below to remove it from the daily schedule.</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, callback.from_user.id, callback.message.chat.id,
            text=text, reply_markup=kb_remove_slot(slots),
            message_id=callback.message.message_id, photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_slot_rem_menu error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("slot_del:"))
async def cb_slot_del(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        slot = callback.data.split(":", 1)[1]
        await db.remove_post_time(slot)
        await safe_answer(callback, f"× Removed {slot}")
        await _render_scheduler(
            bot, callback.from_user.id, callback.message.chat.id,
            message_id=callback.message.message_id,
            notice=f"× REMOVED IST SLOT: {slot}",
        )
    except Exception as e:
        log.error(f"cb_slot_del error: {e}", exc_info=True)


# ============================================================
# ◆ ONGOING TRACKER MENU
# ============================================================
@router.callback_query(F.data == "ongoing_menu")
async def cb_ongoing_menu(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        items = await db.get_all_ongoing()
        text = (
            f"<b>» ↻ ONGOING TRACKER ({len(items)} ACTIVE)</b>\n\n"
            f"<blockquote>"
            f"◆ Tracked Manhwas are checked automatically every {Config.ONGOING_CHECK_INTERVAL_HOURS}h.\n"
            f"▸ Tap a title to check for new chapters now, or tap × STOP to stop tracking."
            f"</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, callback.from_user.id, callback.message.chat.id,
            text=text, reply_markup=kb_ongoing_list(items),
            message_id=callback.message.message_id, photo=get_pool_photo("START"),
            media_changed=should_rotate_media("START"),
        )
    except Exception as e:
        log.error(f"cb_ongoing_menu error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("ong_stop:"))
async def cb_ongoing_stop(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        mid = callback.data.split(":", 1)[1]
        await db.mark_manga_completed(mid)
        await safe_answer(callback, "× Stopped tracking.")
        await cb_ongoing_menu(callback, bot)
    except Exception as e:
        log.error(f"cb_ongoing_stop error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("ong_chk:"))
async def cb_ongoing_check_one(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        mid = callback.data.split(":", 1)[1]
        await safe_answer(callback, "↻ Checking for new chapters in background...")
        from Plugins.scheduler import check_single_ongoing

        spawn_bg_task(check_single_ongoing(bot, mid))
    except Exception as e:
        log.error(f"cb_ongoing_check_one error: {e}", exc_info=True)


@router.callback_query(F.data == "ong_check_all")
async def cb_ongoing_check_all(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback, "↻ Running full ongoing check in background...")
        from Plugins.scheduler import check_all_ongoing

        spawn_bg_task(check_all_ongoing(bot))
    except Exception as e:
        log.error(f"cb_ongoing_check_all error: {e}", exc_info=True)


# ============================================================
# ◆ SETTINGS MENU (STRICT CHANNEL & URL VALIDATION)
# ============================================================
@router.callback_query(F.data == "settings_menu")
async def cb_settings_menu(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        cancel_input_timeout(callback.from_user.id)
        await state.clear()
        await _render_settings(
            bot, callback.from_user.id, callback.message.chat.id,
            message_id=callback.message.message_id,
        )
    except Exception as e:
        log.error(f"cb_settings_menu error: {e}", exc_info=True)


@router.callback_query(F.data.startswith("set_ch:"))
async def cb_set_channel_prompt(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        user_id = callback.from_user.id
        if not db.is_admin(user_id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        target = callback.data.split(":")[1]
        labels = {
            "main": "MAIN CHANNEL",
            "updates": "UPDATES CHANNEL",
            "db": "PRIVATE DB CHANNEL",
            "log": "LOG CHANNEL",
        }
        await state.set_state(MenuStates.waiting_channel_uid)
        await state.update_data(target=target)
        start_input_timeout(
            bot, user_id, callback.message.chat.id, state,
            MenuStates.waiting_channel_uid.state, callback.message.message_id,
        )

        text = (
            f"<b>» ✦ SET {labels.get(target, 'CHANNEL')}</b>\n\n"
            f"<blockquote>"
            f"◆ Send the Channel ID starting with <code>-100</code> (e.g., <code>-1001234567890</code>).\n"
            f"▸ The bot must already be an Admin in that channel."
            f"</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, user_id, callback.message.chat.id, text,
            reply_markup=kb_cancel("settings_menu"),
            message_id=callback.message.message_id, photo=get_pool_photo("SETTINGS"),
        )
    except Exception as e:
        log.error(f"cb_set_channel_prompt error: {e}", exc_info=True)


@router.message(MenuStates.waiting_channel_uid)
async def msg_receive_channel_uid(message: Message, state: FSMContext, bot: Bot):
    try:
        user_id = message.from_user.id
        if not db.is_admin(user_id):
            return

        raw = (message.text or "").strip()
        if not re.fullmatch(r"-100\d{6,15}", raw):
            err_text = (
                "<b>» × INVALID CHANNEL ID</b>\n\n"
                "<blockquote>▸ Channel ID must start with <code>-100</code> followed by digits "
                "(e.g., <code>-1001234567890</code>). Try again or tap CANCEL.</blockquote>"
            )
            await send_anchor_menu(
                bot, user_id, message.chat.id, err_text, kb_cancel("settings_menu"),
                user_msg_id=message.message_id, photo=get_pool_photo("SETTINGS"),
            )
            return

        ch_id = int(raw)
        try:
            me = await bot.get_me()
            member = await bot.get_chat_member(chat_id=ch_id, user_id=me.id)
            if member.status not in ("administrator", "creator"):
                raise TelegramForbiddenError(method=None, message="Bot is not an admin")
        except (TelegramBadRequest, TelegramForbiddenError, Exception):
            err_text = (
                "<b>» × BOT IS NOT ADMIN IN THAT CHANNEL</b>\n\n"
                f"<blockquote>▸ Could not verify admin rights in <code>{ch_id}</code>.\n"
                "▸ Add this bot as an Admin in the channel first, then send the ID again.</blockquote>"
            )
            await send_anchor_menu(
                bot, user_id, message.chat.id, err_text, kb_cancel("settings_menu"),
                user_msg_id=message.message_id, photo=get_pool_photo("SETTINGS"),
            )
            return

        data = await state.get_data()
        target = data.get("target")
        if target == "main":
            await db.set_main_channel(ch_id)
        elif target == "updates":
            await db.set_updates_channel(ch_id)
        elif target == "db":
            await db.set_db_channel(ch_id)
        elif target == "log":
            await db.set_log_channel(ch_id)

        cancel_input_timeout(user_id)
        await state.clear()
        await _render_settings(
            bot, user_id, message.chat.id,
            user_msg_id=message.message_id,
            notice=f"◆ SAVED {str(target).upper()} CHANNEL: {ch_id}",
        )
    except Exception as e:
        log.error(f"msg_receive_channel_uid error: {e}", exc_info=True)


@router.callback_query(F.data == "set_redirect_url")
async def cb_set_redirect_url(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        user_id = callback.from_user.id
        if not db.is_admin(user_id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        await state.set_state(MenuStates.waiting_redirect_url)
        start_input_timeout(
            bot, user_id, callback.message.chat.id, state,
            MenuStates.waiting_redirect_url.state, callback.message.message_id,
        )

        text = (
            "<b>» ✦ SET REDIRECT BASE URL</b>\n\n"
            "<blockquote>"
            "◆ Send your redirector base URL (e.g., <code>https://go.yourdomain.com</code>).\n"
            "▸ Send <code>CLEAR</code> to fall back to direct FileStore Bot links."
            "</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, user_id, callback.message.chat.id, text,
            reply_markup=kb_cancel("settings_menu"),
            message_id=callback.message.message_id, photo=get_pool_photo("SETTINGS"),
        )
    except Exception as e:
        log.error(f"cb_set_redirect_url error: {e}", exc_info=True)


@router.message(MenuStates.waiting_redirect_url)
async def msg_receive_redirect_url(message: Message, state: FSMContext, bot: Bot):
    try:
        user_id = message.from_user.id
        if not db.is_admin(user_id):
            return

        raw = (message.text or "").strip()
        if raw.upper() == "CLEAR":
            await db.set_redirect_base_url("")
            notice = "◆ REDIRECT URL CLEARED (USING FILESTORE DIRECT)"
        elif raw.startswith(("http://", "https://")):
            await db.set_redirect_base_url(raw.rstrip("/"))
            notice = "◆ REDIRECT BASE URL UPDATED"
        else:
            err_text = (
                "<b>» × INVALID URL</b>\n\n"
                "<blockquote>▸ URL must start with <code>https://</code> or send <code>CLEAR</code>.</blockquote>"
            )
            await send_anchor_menu(
                bot, user_id, message.chat.id, err_text, kb_cancel("settings_menu"),
                user_msg_id=message.message_id, photo=get_pool_photo("SETTINGS"),
            )
            return

        cancel_input_timeout(user_id)
        await state.clear()
        await _render_settings(
            bot, user_id, message.chat.id, user_msg_id=message.message_id, notice=notice,
        )
    except Exception as e:
        log.error(f"msg_receive_redirect_url error: {e}", exc_info=True)


# ============================================================
# ◆ RANDOM PHOTO POOL MANAGER
# ============================================================
@router.callback_query(F.data == "pool_menu")
async def cb_pool_menu(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        cancel_input_timeout(callback.from_user.id)
        await state.clear()

        count = len(db.get_pool_photos("START"))
        text = (
            f"<b>» + RANDOM PHOTO POOL ({count} PHOTOS)</b>\n\n"
            f"<blockquote>◆ Photos in this pool rotate automatically across menus with zero flicker.</blockquote>"
        )
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    styled_btn("+ ADD PHOTO", callback_data="pool_add", style="primary"),
                    styled_btn("× CLEAR POOL", callback_data="pool_clear", style="danger"),
                ],
                [styled_btn("⬅ BACK", callback_data="settings_menu", style="danger")],
            ]
        )
        await edit_or_anchor_menu(
            bot, callback.from_user.id, callback.message.chat.id, text,
            reply_markup=markup, message_id=callback.message.message_id,
            photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_pool_menu error: {e}", exc_info=True)


@router.callback_query(F.data == "pool_add")
async def cb_pool_add(callback: CallbackQuery, state: FSMContext, bot: Bot):
    try:
        user_id = callback.from_user.id
        if not db.is_admin(user_id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await safe_answer(callback)
        await state.set_state(MenuStates.waiting_pool_photo)
        start_input_timeout(
            bot, user_id, callback.message.chat.id, state,
            MenuStates.waiting_pool_photo.state, callback.message.message_id,
        )

        text = (
            "<b>» + ADD PHOTO TO POOL</b>\n\n"
            "<blockquote>◆ Send a photo now to add it to the RAM-cached Random Photo Pool.</blockquote>"
        )
        await edit_or_anchor_menu(
            bot, user_id, callback.message.chat.id, text,
            reply_markup=kb_cancel("pool_menu"),
            message_id=callback.message.message_id, photo=get_pool_photo("START"),
        )
    except Exception as e:
        log.error(f"cb_pool_add error: {e}", exc_info=True)


@router.message(MenuStates.waiting_pool_photo)
async def msg_receive_pool_photo(message: Message, state: FSMContext, bot: Bot):
    try:
        user_id = message.from_user.id
        if not db.is_admin(user_id):
            return

        if not message.photo:
            err_text = (
                "<b>» × INVALID INPUT</b>\n\n"
                "<blockquote>▸ Please send a photo, or tap CANCEL.</blockquote>"
            )
            await send_anchor_menu(
                bot, user_id, message.chat.id, err_text, kb_cancel("pool_menu"),
                user_msg_id=message.message_id, photo=get_pool_photo("START"),
            )
            return

        total = await db.add_pool_photo("START", message.photo[-1].file_id)
        cancel_input_timeout(user_id)
        await state.clear()
        await _render_settings(
            bot, user_id, message.chat.id, user_msg_id=message.message_id,
            notice=f"◆ PHOTO ADDED TO POOL (TOTAL: {total})",
        )
    except Exception as e:
        log.error(f"msg_receive_pool_photo error: {e}", exc_info=True)


@router.callback_query(F.data == "pool_clear")
async def cb_pool_clear(callback: CallbackQuery, bot: Bot):
    try:
        if not db.is_admin(callback.from_user.id):
            await safe_answer(callback, "× Authorized admins only.", show_alert=True)
            return
        await db.clear_pool_photos("START")
        await safe_answer(callback, "× Photo pool cleared.")
        await _render_settings(
            bot, callback.from_user.id, callback.message.chat.id,
            message_id=callback.message.message_id, notice="× PHOTO POOL CLEARED",
        )
    except Exception as e:
        log.error(f"cb_pool_clear error: {e}", exc_info=True)
