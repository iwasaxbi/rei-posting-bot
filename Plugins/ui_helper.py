import asyncio
import html
from typing import Coroutine, Dict, List, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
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

# Per-user 5-minute anti-freeze input timeout tasks
_timeout_tasks: Dict[int, asyncio.Task] = {}


def spawn_bg_task(coro: Coroutine) -> asyncio.Task:
    """Create a background task with a strong reference until completion."""
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return task


# ============================================================
# ◆ NATIVE COLORED INLINE BUTTON BUILDER (CRON BOT CLONE)
# ============================================================
def styled_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """
    Telegram Bot API native colored button builder:
    - style="primary" -> Blue
    - style="success" -> Green
    - style="danger"  -> Red
    - style=None      -> Neutral
    """
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style in ("primary", "success", "danger"):
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


# ============================================================
# ◆ SAFE MESSAGE & CALLBACK WRAPPERS (ZERO-FLICKER)
# ============================================================
async def safe_answer(
    callback: CallbackQuery,
    text: Optional[str] = None,
    show_alert: bool = False,
) -> None:
    """Instant callback acknowledgement to prevent infinite loading spinners."""
    try:
        await callback.answer(text=text, show_alert=show_alert)
    except Exception:
        pass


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
    """Zero-flicker in-place photo swap (Random Photo Pool rotation)."""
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
# ◆ ANCHOR MENU UX (SEND-FIRST, BACKGROUND-DELETE)
# ============================================================
def get_pool_photo(category: str = "START") -> Optional[str]:
    return db.pick_random_photo(category)


def should_rotate_media(category: str = "START") -> bool:
    return len(db.get_pool_photos(category)) > 1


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
# ◆ ANTI-FREEZE 5-MINUTE INPUT TIMEOUT MANAGER
# ============================================================
def cancel_input_timeout(user_id: int) -> None:
    task = _timeout_tasks.pop(user_id, None)
    if task and not task.done():
        task.cancel()


def start_input_timeout(
    bot: Bot,
    user_id: int,
    chat_id: int,
    state: FSMContext,
    expected_state: str,
    message_id: Optional[int] = None,
) -> None:
    """Auto-clears FSM state after 5 minutes so the bot never freezes on abandoned prompts."""
    cancel_input_timeout(user_id)

    async def _watcher() -> None:
        try:
            await asyncio.sleep(Config.STATE_TIMEOUT_SECONDS)
            current = await state.get_state()
            if current == expected_state:
                await state.clear()
                paused = await db.is_scheduler_paused()
                await edit_or_anchor_menu(
                    bot=bot,
                    user_id=user_id,
                    chat_id=chat_id,
                    text=Config.MESSAGES["INPUT_TIMEOUT"],
                    reply_markup=kb_home(scheduler_active=not paused),
                    message_id=message_id,
                    photo=get_pool_photo("START"),
                    media_changed=should_rotate_media("START"),
                )
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.warning(f"Input timeout watcher error for {user_id}: {e}")
        finally:
            _timeout_tasks.pop(user_id, None)

    _timeout_tasks[user_id] = spawn_bg_task(_watcher())


# ============================================================
# ◆ MENU KEYBOARDS (STRICT BLUE / GREEN / RED THEME)
# ============================================================
def kb_home(scheduler_active: bool) -> InlineKeyboardMarkup:
    sched_style = "success" if scheduler_active else "danger"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("+ ADD MANHWA", callback_data="add_manhwa", style="primary"),
                styled_btn("◆ POST QUEUE", callback_data="queue:0", style="primary"),
            ],
            [
                styled_btn("↻ SCHEDULER", callback_data="scheduler_menu", style=sched_style),
                styled_btn("↻ ONGOING TRACKER", callback_data="ongoing_menu", style="primary"),
            ],
            [
                styled_btn("✦ SETTINGS", callback_data="settings_menu", style="danger"),
            ],
        ]
    )


def kb_cancel(back_callback: str = "home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("× CANCEL", callback_data=back_callback, style="danger")]
        ]
    )


def kb_scheduler(scheduler_active: bool, has_slots: bool) -> InlineKeyboardMarkup:
    toggle_btn = (
        styled_btn("⏸ PAUSE SCHEDULER", callback_data="sched_toggle", style="danger")
        if scheduler_active
        else styled_btn("▶ START SCHEDULER", callback_data="sched_toggle", style="success")
    )
    rows = [[toggle_btn]]
    slot_row = [styled_btn("+ ADD TIME SLOT", callback_data="slot_pick_hr", style="primary")]
    if has_slots:
        slot_row.append(styled_btn("× REMOVE SLOT", callback_data="slot_rem_menu", style="danger"))
    rows.append(slot_row)
    rows.append([styled_btn("⬅ BACK", callback_data="home", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_pick_hour() -> InlineKeyboardMarkup:
    """Step 1 of 12-Hour AM/PM IST Picker: Hours 1 to 12."""
    rows = []
    for start in (1, 5, 9):
        rows.append(
            [
                styled_btn(str(h), callback_data=f"slot_hr:{h}", style="primary")
                for h in range(start, start + 4)
            ]
        )
    rows.append([styled_btn("× CANCEL", callback_data="scheduler_menu", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_pick_minute(hour: int) -> InlineKeyboardMarkup:
    """Step 2 of 12-Hour AM/PM IST Picker: :00, :15, :30, :45."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn(f"{hour}:00", callback_data=f"slot_min:{hour}:00", style="primary"),
                styled_btn(f"{hour}:15", callback_data=f"slot_min:{hour}:15", style="primary"),
                styled_btn(f"{hour}:30", callback_data=f"slot_min:{hour}:30", style="primary"),
                styled_btn(f"{hour}:45", callback_data=f"slot_min:{hour}:45", style="primary"),
            ],
            [styled_btn("⬅ BACK", callback_data="slot_pick_hr", style="danger")],
        ]
    )


def kb_pick_ampm(hour: int, minute: str) -> InlineKeyboardMarkup:
    """Step 3 of 12-Hour AM/PM IST Picker: AM or PM (IST)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn(f"{hour}:{minute} AM", callback_data=f"slot_save:{hour}:{minute}:AM", style="success"),
                styled_btn(f"{hour}:{minute} PM", callback_data=f"slot_save:{hour}:{minute}:PM", style="success"),
            ],
            [styled_btn("⬅ BACK", callback_data=f"slot_hr:{hour}", style="danger")],
        ]
    )


def kb_remove_slot(slots: List[str]) -> InlineKeyboardMarkup:
    rows = [
        [styled_btn(f"× {slot} IST", callback_data=f"slot_del:{slot}", style="danger")]
        for slot in slots
    ]
    rows.append([styled_btn("⬅ BACK", callback_data="scheduler_menu", style="danger")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_queue_list(
    items: List[dict], page: int, total: int, per_page: int = 8
) -> InlineKeyboardMarkup:
    rows = []
    for item in items:
        doc_id = str(item["_id"])
        title = (item.get("title") or item.get("manga_link", "Untitled"))[:28]
        glyph = "◆" if item.get("ready_to_post") else "↻"
        rows.append([styled_btn(f"{glyph} {title}", callback_data=f"qcard:{doc_id}:{page}", style="primary")])

    nav = []
    if page > 0:
        nav.append(styled_btn("« PREV", callback_data=f"queue:{page - 1}", style="primary"))
    if (page + 1) * per_page < total:
        nav.append(styled_btn("NEXT »", callback_data=f"queue:{page + 1}", style="primary"))
    if nav:
        rows.append(nav)

    rows.append(
        [
            styled_btn("+ ADD MANHWA", callback_data="add_manhwa", style="primary"),
            styled_btn("⬅ BACK", callback_data="home", style="danger"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_queue_card(doc_id: str, page: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("+ SET CUSTOM BANNER", callback_data=f"qbanner:{doc_id}:{page}", style="primary"),
                styled_btn("◆ PREVIEW POST", callback_data=f"qprev:{doc_id}:{page}", style="primary"),
            ],
            [
                styled_btn("▶ POST NOW", callback_data=f"qpost:{doc_id}:{page}", style="success"),
                styled_btn("× REMOVE", callback_data=f"qdel:{doc_id}:{page}", style="danger"),
            ],
            [
                styled_btn("⬅ BACK", callback_data=f"queue:{page}", style="danger"),
            ],
        ]
    )


def kb_ongoing_list(items: List[dict]) -> InlineKeyboardMarkup:
    rows = []
    for item in items[:10]:
        mid = str(item["_id"])
        title = (item.get("title") or mid)[:24]
        ch = item.get("last_chapter", "?")
        rows.append(
            [
                styled_btn(f"↻ {title} (Ch.{ch})", callback_data=f"ong_chk:{mid}", style="primary"),
                styled_btn("× STOP", callback_data=f"ong_stop:{mid}", style="danger"),
            ]
        )
    rows.append(
        [
            styled_btn("↻ CHECK ALL NOW", callback_data="ong_check_all", style="success"),
            styled_btn("⬅ BACK", callback_data="home", style="danger"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kb_settings() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                styled_btn("✦ MAIN CHANNEL", callback_data="set_ch:main", style="primary"),
                styled_btn("✦ UPDATES CHANNEL", callback_data="set_ch:updates", style="primary"),
            ],
            [
                styled_btn("✦ PRIVATE DB CHANNEL", callback_data="set_ch:db", style="primary"),
                styled_btn("✦ LOG CHANNEL", callback_data="set_ch:log", style="primary"),
            ],
            [
                styled_btn("✦ REDIRECT BASE URL", callback_data="set_redirect_url", style="primary"),
                styled_btn("+ PHOTO POOL", callback_data="pool_menu", style="primary"),
            ],
            [
                styled_btn("⬅ BACK", callback_data="home", style="danger"),
            ],
        ]
    )


# ============================================================
# ◆ EXACT MAIN CHANNEL POST CAPTION & READ NOW BUTTON
# ============================================================
def format_main_post_caption(
    title: str,
    manga_type: str,
    chapters: str,
    status: str,
    synopsis: str,
) -> str:
    safe_title, safe_synopsis = censor_caption_fields(title, synopsis)
    safe_title = html.escape(safe_title or "Untitled")
    safe_type = html.escape(manga_type or "Manhwa")
    safe_chapters = html.escape(str(chapters or "Ongoing"))
    safe_status = html.escape(status or "Ongoing")
    safe_synopsis = html.escape((safe_synopsis or "No synopsis available.")[:650])

    return (
        f"<blockquote><b>{safe_title}</b></blockquote>\n\n"
        f"›› <b>ᴛʏᴘᴇ:</b> <i>{safe_type}</i>\n"
        f"›› <b>ᴄʜᴀᴘᴛᴇʀs:</b> <i>{safe_chapters}</i>\n"
        f"›› <b>sᴛᴀᴛᴜs:</b> <i>{safe_status}</i>\n\n"
        f"<blockquote expandable><i>{safe_synopsis}</i></blockquote>\n\n"
        f'<blockquote><a href="{Config.MAIN_CHANNEL_URL}">» ᴘᴏᴡᴇʀᴇᴅ ʙʏ: {Config.CHANNEL_BRAND_NAME.lower()}</a></blockquote>'
    )


def kb_read_now(start_param: str, redirect_override: str = "") -> InlineKeyboardMarkup:
    url = Config.build_read_url(start_param, redirect_override=redirect_override)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [styled_btn("READ NOW ‼️", url=url, style="primary")]
        ]
    )
