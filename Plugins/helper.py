# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import asyncio
import html
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Coroutine, Optional
from urllib.parse import quote

import aiohttp
from pyrogram import Client, enums, filters
from pyrogram.errors import (
    BadRequest,
    FloodWait,
    MessageIdInvalid,
    MessageNotModified,
    PeerIdInvalid,
    UserIsBlocked,
)
from pyrogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from config import Config
from database.database import Seishiro

logger = logging.getLogger(__name__)

# IST Timezone (UTC+05:30) — zero external tzdata dependency
IST = timezone(timedelta(hours=5, minutes=30))

# Strong-reference registry to prevent GC from dropping fire-and-forget tasks
background_tasks: set[asyncio.Task] = set()


def spawn_bg_task(coro: Coroutine) -> asyncio.Task:
    """Create a background task with a strong reference until completion."""
    task = asyncio.create_task(coro)
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)
    return task


# ============================================================
# AUTH FILTER & SHARED STATES (PRESERVED + UPGRADED)
# ============================================================
def admin_filter(filter, client, message):
    u = getattr(message, "from_user", None)
    if not u:
        return False
    return Seishiro.is_admin_sync(u.id)


admin = filters.create(admin_filter)

user_states = {}
user_data = {}

# Legacy States (Preserved)
WAITING_RENAME_DB = "WAITING_RENAME_DB"
WAITING_THUMBNAIL = "WAITING_THUMBNAIL"
WAITING_WATERMARK = "WAITING_WATERMARK"
WAITING_CHANNEL_ID = "WAITING_CHANNEL_ID"
WAITING_DUMP_CHANNEL = "WAITING_DUMP_CHANNEL"
WAITING_CHAPTER_INPUT = "WAITING_CHAPTER_INPUT"

# New Cron-Clone UI States
WAITING_BULK_URLS = "WAITING_BULK_URLS"
WAITING_IST_TIMES = "WAITING_IST_TIMES"
WAITING_POOL_PHOTOS = "WAITING_POOL_PHOTOS"
WAITING_ADD_ADMIN = "WAITING_ADD_ADMIN"
WAITING_RM_ADMIN = "WAITING_RM_ADMIN"


# ============================================================
# 12-HOUR AM/PM IST TIME UTILITIES (NO 24-HOUR FORMAT ALLOWED)
# ============================================================
_TIME_12H_RE = re.compile(r"^(1[0-2]|0?[1-9]):([0-5][0-9])\s*(AM|PM)$", re.IGNORECASE)


def now_ist() -> datetime:
    return datetime.now(IST)


def format_ist_12h(dt: Optional[datetime] = None) -> str:
    """Returns current or given datetime in strict 12-hour AM/PM IST (e.g. '2:30 PM')."""
    target = dt.astimezone(IST) if dt else now_ist()
    hour = target.hour % 12 or 12
    ampm = "AM" if target.hour < 12 else "PM"
    return f"{hour}:{target.minute:02d} {ampm}"


def parse_12h_ist_times(raw_text: str) -> tuple[list[str], list[str]]:
    """
    Parses comma-separated 12-hour AM/PM IST slots.
    Returns (valid_normalized_slots, invalid_tokens).
    Strictly rejects 24-hour format (e.g. 13:00, 14:30, 00:00).
    """
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()

    for token in (raw_text or "").split(","):
        cleaned = token.strip()
        if not cleaned:
            continue
        match = _TIME_12H_RE.match(cleaned)
        if not match:
            invalid.append(cleaned)
            continue
        hour = int(match.group(1))
        minute = int(match.group(2))
        ampm = match.group(3).upper()
        normalized = f"{hour}:{minute:02d} {ampm}"
        if normalized not in seen:
            seen.add(normalized)
            valid.append(normalized)

    return valid, invalid


# ============================================================
# PYROGRAM-SAFE BUTTON BUILDER (CRON BOT BLUE/RED COMPATIBLE)
# ============================================================
def styled_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    kwargs = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url

    if style in ("primary", "success", "danger"):
        try:
            return InlineKeyboardButton(**kwargs, style=style)
        except TypeError:
            pass
    return InlineKeyboardButton(**kwargs)


# ============================================================
# SAFE MESSAGE WRAPPERS (ZERO-FLICKER & CASE-INSENSITIVE GUARD)
# ============================================================
async def safe_delete_message(client: Client, chat_id: int, message_id: Optional[int]) -> bool:
    if not message_id:
        return False
    try:
        await client.delete_messages(chat_id=chat_id, message_ids=message_id)
        return True
    except (BadRequest, MessageIdInvalid, UserIsBlocked, PeerIdInvalid):
        return False
    except Exception as e:
        logger.debug(f"Delete ignored ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_text(
    client: Client,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    try:
        await client.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode=enums.ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        return True
    except MessageNotModified:
        return True
    except FloodWait as e:
        await asyncio.sleep(int(getattr(e, "value", 2)) + 1)
        return False
    except (BadRequest, MessageIdInvalid, UserIsBlocked, PeerIdInvalid):
        return False
    except Exception as e:
        logger.warning(f"Unexpected edit_text error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_caption(
    client: Client,
    chat_id: int,
    message_id: int,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """Fastest zero-flicker in-place edit when the banner photo stays the same."""
    try:
        await client.edit_message_caption(
            chat_id=chat_id,
            message_id=message_id,
            caption=caption,
            parse_mode=enums.ParseMode.HTML,
            reply_markup=reply_markup,
        )
        return True
    except MessageNotModified:
        return True
    except FloodWait as e:
        await asyncio.sleep(int(getattr(e, "value", 2)) + 1)
        return False
    except (BadRequest, MessageIdInvalid, UserIsBlocked, PeerIdInvalid):
        return False
    except Exception as e:
        logger.warning(f"Unexpected edit_caption error ({chat_id}/{message_id}): {e}")
        return False


async def safe_edit_media(
    client: Client,
    chat_id: int,
    message_id: int,
    photo: str,
    caption: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
) -> bool:
    """Zero-flicker in-place photo swap (Random Photo Pool rotation)."""
    try:
        media = InputMediaPhoto(media=photo, caption=caption, parse_mode=enums.ParseMode.HTML)
        await client.edit_message_media(
            chat_id=chat_id,
            message_id=message_id,
            media=media,
            reply_markup=reply_markup,
        )
        return True
    except MessageNotModified:
        return True
    except FloodWait as e:
        await asyncio.sleep(int(getattr(e, "value", 2)) + 1)
        return False
    except (BadRequest, MessageIdInvalid, UserIsBlocked, PeerIdInvalid):
        return False
    except Exception as e:
        logger.warning(f"Unexpected edit_media error ({chat_id}/{message_id}): {e}")
        return False


# ============================================================
# ANCHOR MENU UX (SEND-FIRST, BACKGROUND-DELETE — ZERO FLICKER)
# ============================================================
async def _cleanup_and_track_bg(
    client: Client,
    user_id: int,
    chat_id: int,
    new_msg_id: int,
    old_menu_id: Optional[int],
    user_msg_id: Optional[int],
) -> None:
    try:
        await Seishiro.set_last_menu_msg_id(user_id, new_msg_id)
    except Exception as e:
        logger.warning(f"Background set_last_menu_msg_id failed for {user_id}: {e}")

    if old_menu_id and old_menu_id != new_msg_id:
        await safe_delete_message(client, chat_id, old_menu_id)
    if user_msg_id:
        await safe_delete_message(client, chat_id, user_msg_id)


async def send_anchor_menu(
    client: Client,
    user_id: int,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    user_msg_id: Optional[int] = None,
    photo: Optional[str] = None,
) -> Optional[Message]:
    old_menu_id = Seishiro.get_last_menu_msg_id(user_id)

    if user_msg_id is None and old_menu_id:
        ok = (
            await safe_edit_media(client, chat_id, old_menu_id, photo, text, reply_markup)
            if photo
            else await safe_edit_text(client, chat_id, old_menu_id, text, reply_markup)
        )
        if ok:
            return None

    try:
        sent: Optional[Message] = None
        if photo:
            try:
                sent = await client.send_photo(
                    chat_id=chat_id,
                    photo=photo,
                    caption=text,
                    parse_mode=enums.ParseMode.HTML,
                    reply_markup=reply_markup,
                )
            except BadRequest as photo_err:
                logger.warning(f"Photo send failed, falling back to text: {photo_err}")

        if sent is None:
            sent = await client.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=enums.ParseMode.HTML,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )

        spawn_bg_task(
            _cleanup_and_track_bg(
                client, user_id, chat_id, sent.id, old_menu_id, user_msg_id
            )
        )
        return sent
    except (UserIsBlocked, PeerIdInvalid):
        return None
    except Exception as e:
        logger.error(f"Failed to send anchor menu to {user_id}: {e}")
        return None


async def edit_or_anchor_menu(
    client: Client,
    user_id: int,
    chat_id: int,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    message_id: Optional[int] = None,
    photo: Optional[str] = None,
    media_changed: bool = False,
) -> None:
    target_id = message_id or Seishiro.get_last_menu_msg_id(user_id)
    if target_id:
        if photo:
            if media_changed:
                ok = await safe_edit_media(client, chat_id, target_id, photo, text, reply_markup)
            else:
                ok = await safe_edit_caption(client, chat_id, target_id, text, reply_markup)
                if not ok:
                    ok = await safe_edit_media(client, chat_id, target_id, photo, text, reply_markup)
        else:
            ok = await safe_edit_text(client, chat_id, target_id, text, reply_markup)

        if ok:
            if Seishiro.get_last_menu_msg_id(user_id) != target_id:
                spawn_bg_task(Seishiro.set_last_menu_msg_id(user_id, target_id))
            return

    await send_anchor_menu(client, user_id, chat_id, text, reply_markup, photo=photo)


# ============================================================
# CORE-ONLY KEYBOARDS (EXACT CRON JOB BOT THEME)
# ============================================================
def kb_home() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_btn("＋ ᴀᴅᴅ ᴛᴏ ǫᴜᴇᴜᴇ", callback_data="rei:add_queue", style="primary"),
                styled_btn("◈ ǫᴜᴇᴜᴇ", callback_data="rei:queue", style="primary"),
            ],
            [
                styled_btn("✦ sᴄʜᴇᴅᴜʟᴇ (ɪsᴛ)", callback_data="rei:schedule", style="primary"),
                styled_btn("↻ sᴛᴀᴛᴜs", callback_data="rei:status", style="primary"),
            ],
            [
                styled_btn("✦ sᴇᴛᴛɪɴɢs", callback_data="rei:settings", style="danger"),
            ],
        ]
    )


def kb_queue_panel(has_items: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [styled_btn("＋ ʙᴜʟᴋ ᴀᴅᴅ ᴜʀʟs", callback_data="rei:add_queue", style="primary")]
    ]
    if has_items:
        rows.append(
            [styled_btn("✕ ᴄʟᴇᴀʀ ǫᴜᴇᴜᴇ", callback_data="rei:clear_queue", style="danger")]
        )
    rows.append([styled_btn("◂ ʜᴏᴍᴇ", callback_data="rei:home")])
    return InlineKeyboardMarkup(rows)


def kb_schedule_panel(is_paused: bool) -> InlineKeyboardMarkup:
    toggle_btn = (
        styled_btn("✓ ʀᴇsᴜᴍᴇ sᴄʜᴇᴅᴜʟᴇʀ", callback_data="rei:toggle_pause", style="primary")
        if is_paused
        else styled_btn("✕ ᴘᴀᴜsᴇ sᴄʜᴇᴅᴜʟᴇʀ", callback_data="rei:toggle_pause", style="danger")
    )
    return InlineKeyboardMarkup(
        [
            [styled_btn("＋ sᴇᴛ ɪsᴛ ᴛɪᴍᴇs", callback_data="rei:set_times", style="primary")],
            [toggle_btn],
            [styled_btn("◂ ʜᴏᴍᴇ", callback_data="rei:home")],
        ]
    )


def kb_status_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_btn("↻ ʀᴇꜰʀᴇsʜ", callback_data="rei:status", style="primary"),
                styled_btn("◂ ʜᴏᴍᴇ", callback_data="rei:home"),
            ]
        ]
    )


def kb_settings_main() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_btn("◈ ᴘʜᴏᴛᴏ ᴘᴏᴏʟs", callback_data="rei:photos", style="primary"),
                styled_btn("◈ ᴄʜᴀɴɴᴇʟs", callback_data="rei:channels", style="primary"),
            ],
            [
                styled_btn("◈ ᴀᴅᴍɪɴs", callback_data="rei:admins", style="primary"),
                styled_btn("◂ ʜᴏᴍᴇ", callback_data="rei:home"),
            ],
        ]
    )


def kb_photos_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_btn("＋ ᴀᴅᴅ sᴛᴀʀᴛ", callback_data="rei:pool_add:START", style="primary"),
                styled_btn("✕ ᴄʟᴇᴀʀ sᴛᴀʀᴛ", callback_data="rei:pool_clear:START", style="danger"),
            ],
            [
                styled_btn("＋ ᴀᴅᴅ sᴇᴛᴛɪɴɢs", callback_data="rei:pool_add:SETTINGS", style="primary"),
                styled_btn("✕ ᴄʟᴇᴀʀ sᴇᴛᴛɪɴɢs", callback_data="rei:pool_clear:SETTINGS", style="danger"),
            ],
            [styled_btn("◂ ʙᴀᴄᴋ", callback_data="rei:settings")],
        ]
    )


def kb_pool_upload_done() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[styled_btn("✓ ᴅᴏɴᴇ", callback_data="rei:photos", style="primary")]]
    )


def kb_admins_panel() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                styled_btn("＋ ᴀᴅᴅ ᴀᴅᴍɪɴ", callback_data="rei:add_admin", style="primary"),
                styled_btn("✕ ʀᴇᴍᴏᴠᴇ ᴀᴅᴍɪɴ", callback_data="rei:rm_admin", style="danger"),
            ],
            [styled_btn("◂ ʙᴀᴄᴋ", callback_data="rei:settings")],
        ]
    )


def kb_cancel(back_cb: str = "rei:home") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[styled_btn("✕ ᴄᴀɴᴄᴇʟ", callback_data=back_cb, style="danger")]]
    )


# ============================================================
# EXACT MAIN CHANNEL POST CAPTION & INLINE BUTTON LAYOUT
# ============================================================
def build_main_channel_caption(
    title: str,
    manga_type: str,
    chapters: str,
    status: str,
    synopsis: str,
) -> str:
    safe_title = html.escape(str(title or "Unknown").strip())
    safe_type = html.escape(str(manga_type or "Manhwa").strip())
    safe_chapters = html.escape(str(chapters or "Ongoing").strip())
    safe_status = html.escape(str(status or "Ongoing").strip())
    safe_synopsis = html.escape(str(synopsis or "No synopsis available.").strip())

    return (
        f"<blockquote><b>{safe_title}</b></blockquote>\n\n"
        f"›› <b>ᴛʏᴘᴇ:</b> <i>{safe_type}</i>\n"
        f"›› <b>ᴄʜᴀᴘᴛᴇʀs:</b> <i>{safe_chapters}</i>\n"
        f"›› <b>sᴛᴀᴛᴜs:</b> <i>{safe_status}</i>\n\n"
        f"<blockquote expandable><i>{safe_synopsis}</i></blockquote>\n\n"
        f'<blockquote><a href="{Config.MAIN_CHANNEL_URL}">» ᴘᴏᴡᴇʀᴇᴅ ʙʏ: ᴍᴀɴʜᴡᴀ ꜰʟɪx</a></blockquote>'
    )


def kb_main_channel_post(start_param: str) -> InlineKeyboardMarkup:
    url = Config.build_read_url(start_param)
    return InlineKeyboardMarkup([[InlineKeyboardButton("READ NOW ‼️", url=url)]])


# ============================================================
# LEGACY HELPERS (PRESERVED FOR ZERO BREAKAGE)
# ============================================================
def get_styled_text(text: str) -> str:
    return f"<blockquote><i>{text}</i></blockquote>"


async def check_ban(user_id):
    return await Seishiro.is_user_banned(user_id)


def get_random_pic():
    pooled = Seishiro.pick_random_photo("START")
    if pooled:
        return pooled
    if hasattr(Config, "PICS") and Config.PICS:
        return random.choice(Config.PICS)
    return "https://ibb.co/mVkSySr7"


async def edit_msg_with_pic(message, text, buttons, pic_url=None):
    pic = pic_url or (message.photo.file_id if message.photo else get_random_pic())
    try:
        if message.photo:
            await message.edit_media(
                media=InputMediaPhoto(media=pic, caption=text, parse_mode=enums.ParseMode.HTML),
                reply_markup=buttons,
            )
        else:
            await message.delete()
            await message.reply_photo(
                photo=pic,
                caption=text,
                reply_markup=buttons,
                parse_mode=enums.ParseMode.HTML,
            )
    except Exception as e:
        logger.debug(f"Media state modification failed, replacing message frame: {e}")
        try:
            await message.delete()
            await message.reply_photo(
                pic, caption=text, reply_markup=buttons, parse_mode=enums.ParseMode.HTML
            )
        except Exception as err:
            logger.error(f"Failed infrastructure frame deployment: {err}")


async def edit_msg_with_cover(message, text, buttons, cover_url=None):
    pic = cover_url or get_random_pic()
    try:
        if message.photo:
            await message.edit_media(
                media=InputMediaPhoto(media=pic, caption=text, parse_mode=enums.ParseMode.HTML),
                reply_markup=buttons,
            )
        else:
            await message.delete()
            await message.reply_photo(
                photo=pic,
                caption=text,
                reply_markup=buttons,
                parse_mode=enums.ParseMode.HTML,
            )
    except Exception as e:
        logger.debug(f"Cover media state modification failed: {e}")
        try:
            await message.delete()
            await message.reply_photo(
                pic, caption=text, reply_markup=buttons, parse_mode=enums.ParseMode.HTML
            )
        except Exception as err:
            logger.error(f"Failed infrastructure cover frame deployment: {err}")


async def check_fsub(client, user_id):
    try:
        fsub_channels = await Seishiro.get_fsub_channels()
        if not fsub_channels:
            return []

        missing = []
        for cid in fsub_channels:
            mode = await Seishiro.get_channel_mode(cid)
            if mode != "on":
                continue

            try:
                await client.get_chat_member(cid, user_id)
            except Exception:
                try:
                    chat = await client.get_chat(cid)
                    if chat.username:
                        link = f"https://t.me/{chat.username}"
                    else:
                        invite = await client.create_chat_invite_link(cid, member_limit=1)
                        link = invite.invite_link

                    missing.append({"title": chat.title, "url": link})
                except Exception as e:
                    logger.error(f"FSub structural verification failure for {cid}: {e}")
                    continue

        return missing
    except Exception as e:
        logger.error(f"Global FSub structural check broken: {e}")
        return []


async def check_share_gate(user_id):
    try:
        return await Seishiro.is_user_unlocked(user_id)
    except Exception as e:
        logger.error(f"Share gate check failed for {user_id}: {e}")
        return True


async def get_paywall_link(bot_username: str, payload: str) -> str:
    target_url = f"https://t.me/{bot_username}?start=verify_{payload}"
    shortened_url = target_url

    if Config.SHORTX_API:
        try:
            api_url = f"https://shortxlinks.com/api?api={Config.SHORTX_API}&url={quote(target_url)}&format=text"
            async with aiohttp.ClientSession() as session:
                async with session.get(api_url, timeout=10) as response:
                    if response.status == 200:
                        text_resp = (await response.text()).strip()
                        if text_resp.startswith("http"):
                            shortened_url = text_resp
        except Exception as e:
            logger.error(f"Ad-Shortener API rotation failed: {e}")

    if Config.VERCEL_SHIELD_URL and shortened_url != target_url:
        base_shield = Config.VERCEL_SHIELD_URL.rstrip("/")
        return f"{base_shield}/?r={quote(shortened_url)}"

    return shortened_url