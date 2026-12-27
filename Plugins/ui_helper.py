import asyncio
import html
import math
from typing import Any, Coroutine, Dict, List, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from config import Config, LOGGER
from database.database import db
from Plugins.censor import censor_caption_fields

log = LOGGER(__name__)

# Strong-reference registry to prevent GC from dropping fire-and-forget tasks
background_tasks: set[asyncio.Task] = set()


def spawn_bg_task(coro: Coroutine) -> asyncio.Task:
    """Create a background task with a strong reference until completion."""
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return task


# ============================================================
# ◆ NATIVE COLORED INLINE BUTTON BUILDER (CRON JOB BOT STYLE)
# ============================================================
def styled_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """
    Telegram Bot API native colored button builder.
    style: "primary" (Blue) | "success" (Green) | "danger" (Red) | None (Neutral)
    """
    kwargs: Dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style in ("primary", "success", "danger"):
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


# ============================================================
# ◆ SAFE MESSAGE WRAPPERS (ZERO-FLICKER)
# ============================================================
async def safe_delete_message(bot: Bot, chat_id: int, message_id: Optional[int]) -> bool:
    if not message_id:
        return False
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
        return True
    except (TelegramBadRequest, TelegramForbiddenError):
        return False
    except Exception as e:
        log.warning(f"Unexpected delete error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_text(
    bot: Bot,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        return True
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_text error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_caption(
    bot: Bot,
    chat_id: int,
    message_id: int,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """Fastest zero-flicker in-place edit when the banner photo stays the same."""
    try:
        await bot.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=caption,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
        return True
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_caption error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_media(
    bot: Bot,
    chat_id: int,
    message_id: int,
    photo: str,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """Zero-flicker in-place photo swap (Random Pool rotation)."""
    try:
        media = InputMediaPhoto(media=photo, caption=caption, parse_mode="HTML")
        await bot.edit_message_media(
            chat_id=chat_id,
            message_id=message_id,
            media=media,
            reply_markup=reply_markup,
        )
        return True
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return True
        return False
    except TelegramForbiddenError:
        return False
    except Exception as e:
        log.warning(f"Unexpected edit_media error ({chat_id}/{message_id}): {e}")
        return False


# ============================================================
# ◆ ANCHOR MENU UX (SEND-FIRST, BACKGROUND-DELETE — ZERO FLICKER)
# ============================================================
async def _cleanup_and_track_bg(
    bot: Bot,
    user_id: int,
    chat_id: int,
    new_msg_id: int,
    old_menu_id: Optional[int],
    user_msg_id: Optional[int],
) -> None:
    try:
        await db.set_last_menu_msg_id(user_id, new_msg_id)
    except Exception as e:
        log.warning(f"Background set_last_menu_msg_id failed for {user_id}: {e}")

    if old_menu_id and old_menu_id != new_msg_id:
        await safe_delete_message(bot, chat_id, old_menu_id)
    if user_msg_id:
        await safe_delete_message(bot, chat_id, user_msg_id)


async def send_anchor_menu(
    bot: Bot,
    user_id: int,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    user_msg_id: Optional[int] = None,
    photo: Optional[str] = None,
) -> Optional[Message]:
    old_menu_id = db.get_last_menu_msg_id(user_id)

    if user_msg_id is None and old_menu_id:
        ok = (
            await safe_edit_media(bot, chat_id, old_menu_id, photo, text, reply_markup)
            if photo
            else await safe_edit_text(bot, chat_id, old_menu_id, text, reply_markup)
        )
        if ok:
            return None

    try:
        sent: Optional[Message] = None
        if photo:
            try:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=photo,
                    caption=text,
                    parse_mode="HTML",
                    reply_markup=reply_markup,
                )
            except TelegramBadRequest as photo_err:
                log.warning(f"Photo send failed, falling back to text: {photo_err}")

        if sent is None:
            sent = await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="HTML",
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )

        spawn_bg_task(
            _cleanup_and_track_bg(
                bot, user_id, chat_id, sent.message_id, old_menu_id, user_msg_id
            )
        )
        return sent
    except Exception as e:
        log.error(f"Failed to send anchor menu to {user_id}: {e}")
        return None


async def edit_or_anchor_menu(
    bot: Bot,
    user_id: int,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    message_id: Optional[int] = None,
    photo: Optional[str] = None,
    media_changed: bool = False,
) -> None:
    target_id = message_id or db.get_last_menu_msg_id(user_id)
    if target_id:
        if photo:
            if media_changed:
                ok = await safe_edit_media(bot, chat_id, target_id, photo, text, reply_markup)
            else:
                ok = await safe_edit_caption(bot, chat_id, target_id, text, reply_markup)
                if not ok:
                    ok = await safe_edit_media(bot, chat_id, target_id, photo, text, reply_markup)
        else:
            ok = await safe_edit_text(bot, chat_id, target_id, text, reply_markup)

        if ok:
            if db.get_last_menu_msg_id(user_id) != target_id:
                spawn_bg_task(db.set_last_menu_msg_id(user_id, target_id))
            return

    await send_anchor_menu(bot, user_id, chat_id, text, reply_markup, photo=photo)


# ============================================================
# ◆ MAIN CHANNEL POST FORMATTER & READ NOW BUTTON
# ============================================================
def escape_no_link(text: str) -> str:
    """
    HTML-escapes text and inserts a zero-width space after dots so Telegram
    never auto-links titles like 'KinkFolder.ZIP' as invalid URLs.
    """
    return html.escape(str(text or "")).replace(".", ".\u200b")


def format_main_post_caption(
    title: str,
    manga_type: str,
    chapters: str,
    status: str,
    synopsis: str,
) -> str:
    """Exact Main Channel HTML caption layout with anti-ban word censoring."""
    clean_title, clean_synopsis = censor_caption_fields(title, synopsis)
    safe_title = escape_no_link(clean_title or "Untitled")
    safe_type = html.escape(manga_type or "Manhwa")
    safe_chapters = html.escape(str(chapters or "0"))
    safe_status = html.escape(status or "Ongoing")
    safe_synopsis = html.escape((clean_synopsis or "No synopsis available.")[:650])

    return (
        f"<blockquote><b>{safe_title}</b></blockquote>\n\n"
        f"›› <b>ᴛʏᴘᴇ:</b> <i>{safe_type}</i>\n"
        f"›› <b>ᴄʜᴀᴘᴛᴇʀs:</b> <i>{safe_chapters}</i>\n"
        f"›› <b>sᴛᴀᴛᴜs:</b> <i>{safe_status}</i>\n\n"
        f"<blockquote expandable><i>{safe_synopsis}</i></blockquote>\n\n"
        f'<blockquote><a href="{Config.MAIN_CHANNEL_URL}">» ᴘᴏᴡᴇʀᴇᴅ ʙʏ: ᴍᴀɴʜᴡᴀ ꜰʟɪx</a></blockquote>'
    )


def format_update_post_caption(
    title: str,
    chapters_label: str,
    read_url: str,
) -> str:
    """Clean Updates Channel HTML caption with anti-ban title censoring."""
    clean_title, _ = censor_caption_fields(title, "")
    safe_title = escape_no_link(clean_title or "Untitled")
    safe_ch = html.escape(str(chapters_label or "New"))
    safe_url = html.escape(read_url or Config.MAIN_CHANNEL_URL, quote=True)

    return (
        f"<blockquote><b>{safe_title}</b></blockquote>\n\n"
        f"➥ <b>ᴄʜᴀᴘᴛᴇʀ {safe_ch} ᴜᴘᴅᴀᴛᴇᴅ</b>\n"
        f'➥ <a href="{safe_url}"><b>ʀᴇᴀᴅ ʜᴇʀᴇ</b></a>'
    )


def kb_read_now(start_param: str, redirect_override: str = "") -> InlineKeyboardMarkup:
    url = Config.build_read_url(start_param, redirect_override=redirect_override)
    return InlineKeyboardMarkup(
        inline_keyboard=[[styled_btn("𝙍𝙀𝘼𝘿 𝙉𝙊𝙒 ‼️", url=url, style="primary")]]
    )


# ============================================================
# ◆ STRICT SMALL CAPS KEYBOARDS (BLUE / GREEN / RED THEME)
# ============================================================
def kb_home(scheduler_paused: bool = False) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("＋ ᴀᴅᴅ ᴍᴀɴʜᴡᴀ", callback_data="add_manhwa", style="primary"),
                styled_btn("◈ ᴘᴏsᴛ ǫᴜᴇᴜᴇ", callback_data="queue:0", style="primary"),
            ],
            [
                styled_btn("↻ sᴄʜᴇᴅᴜʟᴇʀ", callback_data="scheduler", style="primary"),
                styled_btn("↻ ᴏɴɢᴏɪɴɢ", callback_data="ongoing", style="primary"),
            ],
            [
                styled_btn("◈ ʟɪʙʀᴀʀʏ", callback_data="lib:0", style="primary"),
                styled_btn("✦ sᴇᴛᴛɪɴɢs", callback_data="settings", style="danger"),
            ],
        ]
    )


def kb_cancel(back_cb: str = "home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data=back_cb, style="danger")]]
    )


def kb_queue_list(
    items: List[Dict[str, Any]],
    page: int,
    total: int,
    per_page: int = 8,
) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for item in items:
        doc_id = str(item["_id"])
        title = (item.get("title") or item.get("manga_link") or "Untitled")[:32]
        ready_glyph = "✓" if item.get("ready_to_post") else "↻"
        banner_glyph = " ✦" if item.get("custom_banner_file_id") else ""
        rows.append(
            [styled_btn(f"{ready_glyph} {title}{banner_glyph}", callback_data=f"qcard:{doc_id}:{page}")]
        )

    total_pages = max(1, math.ceil(total / per_page))
    if total_pages > 1:
        nav: List[InlineKeyboardButton] = []
        if page > 0:
            nav.append(styled_btn("◂ ᴘʀᴇᴠ", callback_data=f"queue:{page - 1}", style="primary"))
        nav.append(styled_btn(f"◈ {page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav.append(styled_btn("ɴᴇxᴛ ▸", callback_data=f"queue:{page + 1}", style="primary"))
        rows.append(nav)

    rows.append(
        [
            styled_btn("＋ ᴀᴅᴅ ᴍᴀɴʜᴡᴀ", callback_data="add_manhwa", style="primary"),
            styled_btn("◂ ʙᴀᴄᴋ", callback_data="home", style="danger"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_queue_card(doc_id: str, page: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("＋ sᴇᴛ ʙᴀɴɴᴇʀ", callback_data=f"qbanner:{doc_id}:{page}", style="primary"),
                styled_btn("◈ ᴘʀᴇᴠɪᴇᴡ", callback_data=f"qprev:{doc_id}:{page}", style="primary"),
            ],
            [
                styled_btn("▶ ᴘᴏsᴛ ɴᴏᴡ", callback_data=f"qpost:{doc_id}:{page}", style="success"),
                styled_btn("✕ ʀᴇᴍᴏᴠᴇ", callback_data=f"qdel:{doc_id}:{page}", style="danger"),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data=f"queue:{page}", style="danger"),
            ],
        ]
    )


def kb_scheduler(is_paused: bool) -> InlineKeyboardMarkup:
    toggle_btn = (
        styled_btn("▶ sᴛᴀʀᴛ", callback_data="sched_toggle", style="success")
        if is_paused
        else styled_btn("⏸ ᴘᴀᴜsᴇ", callback_data="sched_toggle", style="danger")
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [toggle_btn],
            [
                styled_btn("＋ ᴀᴅᴅ sʟᴏᴛ", callback_data="slot_add", style="primary"),
                styled_btn("✕ ʀᴇᴍᴏᴠᴇ sʟᴏᴛ", callback_data="slot_rm_menu", style="danger"),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="home", style="danger"),
            ],
        ]
    )


def kb_pick_hour() -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for start in (1, 5, 9):
        rows.append(
            [
                styled_btn(f"{h}", callback_data=f"slot_h:{h}", style="primary")
                for h in range(start, start + 4)
            ]
        )
    rows.append([styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="scheduler", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_pick_minute(hour: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn(":00", callback_data=f"slot_m:{hour}:00", style="primary"),
                styled_btn(":15", callback_data=f"slot_m:{hour}:15", style="primary"),
                styled_btn(":30", callback_data=f"slot_m:{hour}:30", style="primary"),
                styled_btn(":45", callback_data=f"slot_m:{hour}:45", style="primary"),
            ],
            [styled_btn("◂ ʙᴀᴄᴋ", callback_data="slot_add", style="danger")],
        ]
    )


def kb_pick_ampm(hour: int, minute: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn(f"{hour}:{minute} ᴀᴍ", callback_data=f"slot_save:{hour}:{minute}:AM", style="primary"),
                styled_btn(f"{hour}:{minute} ᴘᴍ", callback_data=f"slot_save:{hour}:{minute}:PM", style="primary"),
            ],
            [styled_btn("◂ ʙᴀᴄᴋ", callback_data=f"slot_h:{hour}", style="danger")],
        ]
    )


def kb_remove_slots(slots: List[str]) -> InlineKeyboardMarkup:
    rows = [
        [styled_btn(f"✕ {slot} ɪsᴛ", callback_data=f"slot_del:{slot}", style="danger")]
        for slot in slots
    ]
    rows.append([styled_btn("◂ ʙᴀᴄᴋ", callback_data="scheduler", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_ongoing_list(items: List[Dict[str, Any]]) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for item in items[:15]:
        mid = str(item["_id"])
        title = (item.get("title") or mid)[:28]
        last_ch = item.get("last_chapter", "0")
        rows.append([styled_btn(f"◈ {title} (ᴄʜ {last_ch})", callback_data=f"ocard:{mid}")])
    rows.append(
        [
            styled_btn("↻ ᴄʜᴇᴄᴋ ᴀʟʟ ɴᴏᴡ", callback_data="ongoing_check_all", style="primary"),
            styled_btn("◂ ʙᴀᴄᴋ", callback_data="home", style="danger"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_ongoing_card(manga_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("↻ ᴄʜᴇᴄᴋ ɴᴏᴡ", callback_data=f"ocheck:{manga_id}", style="primary"),
                styled_btn("✓ ᴄᴏᴍᴘʟᴇᴛᴇᴅ", callback_data=f"odone:{manga_id}", style="success"),
            ],
            [
                styled_btn("✕ ʀᴇᴍᴏᴠᴇ", callback_data=f"odel:{manga_id}", style="danger"),
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="ongoing", style="danger"),
            ],
        ]
    )


def kb_settings() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("◈ ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ", callback_data="set_ch:main", style="primary"),
                styled_btn("◈ ᴜᴘᴅᴀᴛᴇs ᴄʜᴀɴɴᴇʟ", callback_data="set_ch:updates", style="primary"),
            ],
            [
                styled_btn("◈ ᴅʙ ᴄʜᴀɴɴᴇʟ", callback_data="set_ch:db", style="primary"),
                styled_btn("◈ ʟᴏɢ ᴄʜᴀɴɴᴇʟ", callback_data="set_ch:log", style="primary"),
            ],
            [
                styled_btn("◈ ʀᴇᴅɪʀᴇᴄᴛ ᴜʀʟ", callback_data="set_redirect", style="primary"),
                styled_btn("✦ ᴘʜᴏᴛᴏ ᴘᴏᴏʟs", callback_data="photo_pools", style="primary"),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="home", style="danger"),
            ],
        ]
    )


def kb_photo_pools() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("＋ sᴛᴀʀᴛ", callback_data="pool_add:START", style="primary"),
                styled_btn("✕ ᴄʟᴇᴀʀ sᴛᴀʀᴛ", callback_data="pool_clr:START", style="danger"),
            ],
            [
                styled_btn("＋ ǫᴜᴇᴜᴇ", callback_data="pool_add:QUEUE", style="primary"),
                styled_btn("✕ ᴄʟᴇᴀʀ ǫᴜᴇᴜᴇ", callback_data="pool_clr:QUEUE", style="danger"),
            ],
            [
                styled_btn("＋ sᴇᴛᴛɪɴɢs", callback_data="pool_add:SETTINGS", style="primary"),
                styled_btn("✕ ᴄʟᴇᴀʀ sᴇᴛᴛɪɴɢs", callback_data="pool_clr:SETTINGS", style="danger"),
            ],
            [
                styled_btn("◂ ʙᴀᴄᴋ", callback_data="settings", style="danger"),
            ],
        ]
    )


def kb_batch_upload_done(category: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("✓ ᴅᴏɴᴇ", callback_data="photo_pools", style="success"),
                styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data="photo_pools", style="danger"),
            ]
        ]
    )


# ============================================================
# ◆ MENU TEXT FORMATTERS (100% ENGLISH + SMALL CAPS)
# ============================================================
def kb_library_list(
    items: List[Dict[str, Any]],
    page: int,
    total: int,
    per_page: int = 8,
    queued_ids: Optional[set] = None,
) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    q_set = queued_ids or set()
    for item in items:
        batch_id = str(item["_id"])
        title = (item.get("title") or batch_id)[:26]
        msg_ids = item.get("message_ids") or []
        ch_count = len(msg_ids) if msg_ids else (item.get("file_count") or 0)
        status_glyph = "○" if batch_id in q_set else "✓"
        rows.append(
            [styled_btn(f"{status_glyph} {title} ({ch_count} ᴄʜ)", callback_data=f"lcard:{batch_id}:{page}")]
        )

    total_pages = max(1, math.ceil(total / per_page))
    if total_pages > 1:
        nav: List[InlineKeyboardButton] = []
        if page > 0:
            nav.append(styled_btn("◂ ᴘʀᴇᴠ", callback_data=f"lib:{page - 1}", style="primary"))
        nav.append(styled_btn(f"◈ {page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav.append(styled_btn("ɴᴇxᴛ ▸", callback_data=f"lib:{page + 1}", style="primary"))
        rows.append(nav)

    rows.append(
        [
            styled_btn("⌕ sᴇᴀʀᴄʜ", callback_data="lib_search", style="primary"),
            styled_btn("◂ ʙᴀᴄᴋ", callback_data="home", style="danger"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_library_card(batch_id: str, page: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("＋ ᴜᴘᴅᴀᴛᴇ ʙᴀɴɴᴇʀ", callback_data=f"lbanner:{batch_id}:{page}", style="primary"),
                styled_btn("＋ ᴀᴅᴅ ᴛᴏ ᴏɴɢᴏɪɴɢ", callback_data=f"longoing:{batch_id}:{page}", style="primary"),
            ],
            [
                styled_btn("↻ ʀᴇsᴄʀᴀᴘᴇ ʜᴅ", callback_data=f"lrescrape:{batch_id}:{page}", style="primary"),
                styled_btn("＋ sᴇɴᴅ ᴛᴏ ǫᴜᴇᴜᴇ", callback_data=f"lqueue:{batch_id}:{page}", style="primary"),
            ],
            [
                styled_btn("✕ ᴅᴇʟᴇᴛᴇ", callback_data=f"ldel:{batch_id}:{page}", style="danger"),
                styled_btn("◂ ʙᴀᴄᴋ", callback_data=f"lib:{page}", style="danger"),
            ],
        ]
    )


def format_queue_card(item: Dict[str, Any]) -> str:
    title = escape_no_link(item.get("title") or "Pending Scrape")
    chapters = html.escape(str(item.get("chapters_count") or "0"))
    status = html.escape(item.get("status") or "Ongoing")
    dump_state = "✓ ʀᴇᴀᴅʏ ᴛᴏ ᴘᴏsᴛ" if item.get("ready_to_post") else "↻ ᴅᴜᴍᴘɪɴɢ ᴘᴅғs..."
    banner_state = (
        "✓ ᴄᴜsᴛᴏᴍ ʙᴀɴɴᴇʀ sᴇᴛ"
        if item.get("custom_banner_file_id")
        else "✦ ᴀᴜᴛᴏ ʜᴅ ʙᴀɴɴᴇʀ"
    )
    return (
        f"<b>◈ {title}</b>\n\n"
        f"<blockquote>"
        f"▸ ᴄʜᴀᴘᴛᴇʀs : <code>{chapters}</code>\n"
        f"▸ sᴛᴀᴛᴜs : <code>{status}</code>\n"
        f"▸ ᴘɪᴘᴇʟɪɴᴇ : <code>{dump_state}</code>\n"
        f"▸ ʙᴀɴɴᴇʀ : <code>{banner_state}</code>"
        f"</blockquote>\n\n"
        f"<i>Tap ＋ sᴇᴛ ʙᴀɴɴᴇʀ to attach your custom banner, or ▶ ᴘᴏsᴛ ɴᴏᴡ to publish immediately.</i>"
    )


def format_library_card(item: Dict[str, Any]) -> str:
    title = escape_no_link(item.get("title") or str(item.get("_id") or "Untitled"))
    manga_id = html.escape(str(item.get("manga_id") or item.get("_id") or "N/A"))
    msg_ids = item.get("message_ids") or []
    ch_count = html.escape(str(len(msg_ids) if msg_ids else (item.get("file_count") or 0)))
    status = html.escape(str(item.get("manga_status") or "Posted"))
    banner_state = "✓ sᴀᴠᴇᴅ" if item.get("banner_photo") else "✕ ɴᴏ ʙᴀɴɴᴇʀ sᴀᴠᴇᴅ"
    return (
        f"<b>◈ {title}</b>\n\n"
        f"<blockquote>"
        f"▸ ᴍᴀɴɢᴀ ɪᴅ : <code>{manga_id}</code>\n"
        f"▸ ᴅᴜᴍᴘᴇᴅ ᴄʜᴀᴘᴛᴇʀs : <code>{ch_count}</code>\n"
        f"▸ sᴛᴀᴛᴜs : <code>{status}</code>\n"
        f"▸ ʙᴀɴɴᴇʀ : <code>{banner_state}</code>"
        f"</blockquote>\n\n"
        f"<i>Update banner, upgrade chapters to HD with ↻ ʀᴇsᴄʀᴀᴘᴇ ʜᴅ, or re-add unposted stock to Queue.</i>"
    )


# ============================================================
# ◆ SMART SCOUT ENGINE — PAGINATED LOG CHANNEL DECK & 2-STEP BUTTONS
# ============================================================
def format_scout_card(
    data: Dict[str, Any],
    page_index: int = 0,
    total_pages: int = 1,
    source_summary: str = "",
) -> str:
    """Formats a Rei (F.R.I.D.A.Y.) Paginated Log Channel Scout Discovery card."""
    clean_title, clean_syn = censor_caption_fields(
        data.get("title") or "Untitled",
        data.get("synopsis") or "",
    )
    safe_title = escape_no_link(clean_title or "Untitled")
    source = html.escape(str(data.get("source") or "unknown"))
    status = html.escape(str(data.get("status") or "Ongoing"))
    mode_label = "ᴄᴏᴍᴘʟᴇᴛᴇᴅ" if str(data.get("mode", "")).lower() == "completed" else "ᴛʀᴇɴᴅɪɴɢ"

    chapters = int(data.get("chapters_count") or 0)
    mb_per_ch = int(getattr(Config, "SCOUT_EST_MB_PER_CHAPTER", 12))
    est_mb = int(data.get("est_mb") or (chapters * mb_per_ch))
    size_label = f"~{est_mb} MB" if est_mb < 1024 else f"~{round(est_mb / 1024, 2)} GB"

    raw_syn = (clean_syn or "No synopsis available.").strip()
    if len(raw_syn) > 260:
        raw_syn = raw_syn[:257].rstrip() + "..."
    safe_syn = html.escape(raw_syn)

    page_badge = f" ({page_index + 1}/{max(1, total_pages)})" if total_pages > 1 else ""
    summary_line = (
        f"\n<b>▸ ᴅᴇᴄᴋ ᴍɪx :</b> <code>{html.escape(source_summary)}</code>"
        if source_summary
        else ""
    )

    return (
        f"<b>✦ ʀᴇɪ sᴄᴏᴜᴛ — {mode_label}{page_badge}</b>\n\n"
        f"<blockquote>"
        f"<b>◆ ᴛɪᴛʟᴇ :</b> {safe_title}\n"
        f"<b>▸ sᴏᴜʀᴄᴇ :</b> <code>{source}</code>\n"
        f"<b>▸ sᴛᴀᴛᴜs :</b> <code>{status}</code>\n"
        f"<b>▸ ᴄʜᴀᴘᴛᴇʀs :</b> <code>{chapters}</code> <i>({size_label} est.)</i>"
        f"{summary_line}\n\n"
        f"<b>▸ sʏɴᴏᴘsɪs :</b>\n"
        f"<i>{safe_syn}</i>"
        f"</blockquote>"
    )


def kb_scout_card(
    scout_id: str,
    source_url: str = "",
    stage: str = "default",
    manga_id: str = "",
    session_id: str = "",
    page_index: int = 0,
    total_pages: int = 1,
) -> InlineKeyboardMarkup:
    """
    Paginated 2-step inline confirmation keyboard for Scout cards (64-byte callback safe).
    stage: "default" | "confirm_add" | "added" | "skipped"
    """
    rows: List[List[InlineKeyboardButton]] = []
    suffix = f":{session_id}:{page_index}" if session_id else ""

    if stage == "confirm_add":
        rows.append(
            [
                styled_btn("✓ ᴄᴏɴғɪʀᴍ ᴀᴅᴅ", callback_data=f"sc_confirm:{scout_id}{suffix}", style="success"),
                styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data=f"sc_cancel:{scout_id}{suffix}", style="danger"),
            ]
        )
    elif stage == "added":
        label = f"✓ ǫᴜᴇᴜᴇᴅ ({manga_id})" if manga_id else "✓ ǫᴜᴇᴜᴇᴅ"
        rows.append([styled_btn(label, callback_data="noop", style="success")])
    elif stage == "skipped":
        rows.append([styled_btn("✕ sᴋɪᴘᴘᴇᴅ (30ᴅ ᴄᴏᴏʟᴅᴏᴡɴ)", callback_data="noop", style="danger")])
    else:
        rows.append(
            [
                styled_btn("＋ ᴀᴅᴅ ᴛᴏ ǫᴜᴇᴜᴇ", callback_data=f"sc_add:{scout_id}{suffix}", style="primary"),
                styled_btn("✕ sᴋɪᴘ", callback_data=f"sc_skip:{scout_id}{suffix}", style="danger"),
            ]
        )

    if session_id and total_pages > 1:
        nav: List[InlineKeyboardButton] = []
        if page_index > 0:
            nav.append(
                styled_btn("◂ ᴘʀᴇᴠ", callback_data=f"sc_page:{session_id}:{page_index - 1}", style="primary")
            )
        nav.append(styled_btn(f"◈ {page_index + 1}/{total_pages}", callback_data="noop"))
        if page_index + 1 < total_pages:
            nav.append(
                styled_btn("ɴᴇxᴛ ▸", callback_data=f"sc_page:{session_id}:{page_index + 1}", style="primary")
            )
        rows.append(nav)

    if source_url and source_url.startswith(("http://", "https://")):
        rows.append([styled_btn("◈ ᴏᴘᴇɴ sᴏᴜʀᴄᴇ", url=source_url)])

    return InlineKeyboardMarkup(inline_keyboard=rows)
# ============================================================
# ◆ SMART SCOUT ENGINE — PAGINATED LOG CHANNEL DECK & 2-STEP BUTTONS
# ============================================================
def format_scout_card(
    data: Dict[str, Any],
    page_index: int = 0,
    total_pages: int = 1,
    source_summary: str = "",
) -> str:
    """Formats a Rei (F.R.I.D.A.Y.) Paginated Log Channel Scout Discovery card."""
    clean_title, clean_syn = censor_caption_fields(
        data.get("title") or "Untitled",
        data.get("synopsis") or "",
    )
    safe_title = escape_no_link(clean_title or "Untitled")
    source = html.escape(str(data.get("source") or "unknown"))
    status = html.escape(str(data.get("status") or "Ongoing"))
    mode_label = "ᴄᴏᴍᴘʟᴇᴛᴇᴅ" if str(data.get("mode", "")).lower() == "completed" else "ᴛʀᴇɴᴅɪɴɢ"

    chapters = int(data.get("chapters_count") or 0)
    mb_per_ch = int(getattr(Config, "SCOUT_EST_MB_PER_CHAPTER", 12))
    est_mb = int(data.get("est_mb") or (chapters * mb_per_ch))
    size_label = f"~{est_mb} MB" if est_mb < 1024 else f"~{round(est_mb / 1024, 2)} GB"

    raw_syn = (clean_syn or "No synopsis available.").strip()
    if len(raw_syn) > 260:
        raw_syn = raw_syn[:257].rstrip() + "..."
    safe_syn = html.escape(raw_syn)

    page_badge = f" ({page_index + 1}/{max(1, total_pages)})" if total_pages > 1 else ""
    summary_line = (
        f"\n<b>▸ ᴅᴇᴄᴋ ᴍɪx :</b> <code>{html.escape(source_summary)}</code>"
        if source_summary
        else ""
    )

    return (
        f"<b>✦ ʀᴇɪ sᴄᴏᴜᴛ — {mode_label}{page_badge}</b>\n\n"
        f"<blockquote>"
        f"<b>◆ ᴛɪᴛʟᴇ :</b> {safe_title}\n"
        f"<b>▸ sᴏᴜʀᴄᴇ :</b> <code>{source}</code>\n"
        f"<b>▸ sᴛᴀᴛᴜs :</b> <code>{status}</code>\n"
        f"<b>▸ ᴄʜᴀᴘᴛᴇʀs :</b> <code>{chapters}</code> <i>({size_label} est.)</i>"
        f"{summary_line}\n\n"
        f"<b>▸ sʏɴᴏᴘsɪs :</b>\n"
        f"<i>{safe_syn}</i>"
        f"</blockquote>"
    )


def kb_scout_card(
    scout_id: str,
    source_url: str = "",
    stage: str = "default",
    manga_id: str = "",
    session_id: str = "",
    page_index: int = 0,
    total_pages: int = 1,
) -> InlineKeyboardMarkup:
    """
    Paginated 2-step inline confirmation keyboard for Scout cards (64-byte callback safe).
    stage: "default" | "confirm_add" | "added" | "skipped"
    """
    rows: List[List[InlineKeyboardButton]] = []
    suffix = f":{session_id}:{page_index}" if session_id else ""

    if stage == "confirm_add":
        rows.append(
            [
                styled_btn("✓ ᴄᴏɴғɪʀᴍ ᴀᴅᴅ", callback_data=f"sc_confirm:{scout_id}{suffix}", style="success"),
                styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data=f"sc_cancel:{scout_id}{suffix}", style="danger"),
            ]
        )
    elif stage == "added":
        label = f"✓ ǫᴜᴇᴜᴇᴅ ({manga_id})" if manga_id else "✓ ǫᴜᴇᴜᴇᴅ"
        rows.append([styled_btn(label, callback_data="noop", style="success")])
    elif stage == "skipped":
        rows.append([styled_btn("✕ sᴋɪᴘᴘᴇᴅ (30ᴅ ᴄᴏᴏʟᴅᴏᴡɴ)", callback_data="noop", style="danger")])
    else:
        rows.append(
            [
                styled_btn("＋ ᴀᴅᴅ ᴛᴏ ǫᴜᴇᴜᴇ", callback_data=f"sc_add:{scout_id}{suffix}", style="primary"),
                styled_btn("✕ sᴋɪᴘ", callback_data=f"sc_skip:{scout_id}{suffix}", style="danger"),
            ]
        )

    if session_id and total_pages > 1:
        nav: List[InlineKeyboardButton] = []
        if page_index > 0:
            nav.append(
                styled_btn("◂ ᴘʀᴇᴠ", callback_data=f"sc_page:{session_id}:{page_index - 1}", style="primary")
            )
        nav.append(styled_btn(f"◈ {page_index + 1}/{total_pages}", callback_data="noop"))
        if page_index + 1 < total_pages:
            nav.append(
                styled_btn("ɴᴇxᴛ ▸", callback_data=f"sc_page:{session_id}:{page_index + 1}", style="primary")
            )
        rows.append(nav)

    if source_url and source_url.startswith(("http://", "https://")):
        rows.append([styled_btn("◈ ᴏᴘᴇɴ sᴏᴜʀᴄᴇ", url=source_url)])

    return InlineKeyboardMarkup(inline_keyboard=rows)
