# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import logging
import random
import base64
import asyncio
import re
from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.database import Seishiro
from config import Config
from Plugins.helper import edit_msg_with_pic

logger = logging.getLogger(__name__)
logger.info("PLUGIN LOAD: start.py loaded successfully")

# In-memory cache to avoid redundant MongoDB writes on every message/click
_SEEN_USERS = set()

PRIVATE_MODE_MSG = "<b>🔒 ᴘʀɪᴠᴀᴛᴇ ᴍᴏᴅᴇ — ᴏɴʟʏ ᴛʜᴇ ᴏᴡɴᴇʀ ᴄᴀɴ ᴜsᴇ ʙᴏᴛ ғᴇᴀᴛᴜʀᴇs.</b>"
PRIVATE_MODE_ALERT = "🔒 Private Bot — Only the owner can use bot features."


async def _is_admin_user(user_id: int) -> bool:
    return (user_id == Config.USER_ID) or bool(await Seishiro.is_admin(user_id))


async def _track_user_bg(client, update):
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
        logger.debug(f"Global user track error: {e}")


@Client.on_message(filters.private, group=-1)
async def global_message_user_tracker(client, message):
    asyncio.create_task(_track_user_bg(client, message))

    u = getattr(message, "from_user", None)
    if not u or getattr(u, "is_bot", False):
        return

    if await _is_admin_user(u.id):
        return

    # Allow /start (menu preview) and channel deep-links (/start manga_... / /start dl_...)
    text = (message.text or "").strip()
    if text == "/start" or text.startswith("/start ") or text.startswith("/start@"):
        return

    await message.reply_text(PRIVATE_MODE_MSG, parse_mode=enums.ParseMode.HTML)
    message.stop_propagation()


@Client.on_callback_query(group=-1)
async def global_callback_user_tracker(client, callback_query):
    asyncio.create_task(_track_user_bg(client, callback_query))

    u = getattr(callback_query, "from_user", None)
    if not u or getattr(u, "is_bot", False):
        return

    if await _is_admin_user(u.id):
        return

    # Keep subscriber deep-link utilities (FSub verify, share unlock, post-delete close) unlocked
    data = callback_query.data or ""
    if data.startswith("fv_") or data in ("confirm_share_unlock", "close_notice"):
        return

    await callback_query.answer(PRIVATE_MODE_ALERT, show_alert=True)
    callback_query.stop_propagation()


# ==========================================
# ◈ DEFAULT TEXT BLOCKS (imported by main_settings.py)
# ==========================================

def _default_start_caption():
    return (
        "╭─〔 <b>Manga Downloader ✦</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        "<blockquote>◈ <i>Fast Manhwa Scraper & Seamless PDF Engine</i>\n"
        "◈ <i>Download chapters cleanly as <b>PDF</b> or <b>CBZ</b></i></blockquote>"
    )


def _default_about_text():
    return (
        "╭─〔 <b>ABOUT MENU</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        "<blockquote>◈ <i>High-Performance Manhwa Scraper & PDF Bot</i></blockquote>\n\n"
        "◈ <b>Info</b>\n"
        "<blockquote>➤ <b>Stack:</b> Python • Pyrogram • MongoDB\n"
        "➤ <b>Engine:</b> Seamless 0px-Gap PDF • 512MB Optimized</blockquote>"
    )


def _default_help_text():
    return (
        "╭─〔 <b>CORE COMMANDS</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        "<blockquote><b>🔍 User Commands</b>\n"
        "• <code>/start</code> — Open main menu\n"
        "• <code>/search &lt;name&gt;</code> — Search & download chapters</blockquote>\n\n"
        "<blockquote><b>👑 Admin Controls</b>\n"
        "• <code>/rescrape &lt;url&gt;</code> — Re-scrape all chapters from Ch 1\n"
        "• <code>/rescrape &lt;url&gt; 1-37</code> — Re-scrape specific range\n"
        "• <code>/stop</code> or <code>/flush</code> — Stop active scrape & clear queue\n"
        "• <code>/status</code> — Live worker & queue status\n"
        "• <code>/users</code> — Live database user breakdown\n"
        "• <code>/sync_users</code> — Recover old user IDs from DB collections</blockquote>"
    )


def _default_lock_caption():
    return (
        "╭─〔 <b>Unlock Required</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        "<blockquote>◈ <i>Share this bot with <b>1 friend</b> to unlock full access.</i></blockquote>\n\n"
        "◈ <b>Steps</b>\n"
        "<blockquote>➤ Tap <b>Share Bot</b> below\n"
        "➤ Send it to any chat\n"
        "➤ Tap <b>I've Shared, Unlock</b></blockquote>"
    )


# ==========================================
# ◈ HELPERS & MENUS
# ==========================================

async def _get_menu_photo(key: str):
    """Fetch custom photo from MongoDB, fallback to Config/Default."""
    photo = await Seishiro.get_ui_photo(key)
    if photo:
        return photo
    if hasattr(Config, "PICS") and Config.PICS:
        return random.choice(Config.PICS)
    return "https://ibb.co/Y7JxBDPp"


async def _build_start_caption():
    return await Seishiro.get_ui_text("ui_start", _default_start_caption())


async def _build_lock_caption():
    return await Seishiro.get_ui_text("ui_lock", _default_lock_caption())


def _build_start_buttons(is_admin: bool = False):
    rows = [
        [
            InlineKeyboardButton("◈ Search Manga", switch_inline_query_current_chat=""),
            InlineKeyboardButton("◆ Settings", callback_data="settings_menu")
        ]
    ]

    if is_admin:
        rows.extend([
            [
                InlineKeyboardButton("📥 Add to Queue", callback_data="batch_upload_start"),
                InlineKeyboardButton("🗂️ Manage Queue", callback_data="manage_queue")
            ],
            [
                InlineKeyboardButton("📊 Status", callback_data="view_status_quick"),
                InlineKeyboardButton("🛑 Stop & Flush", callback_data="flush_queue")
            ]
        ])

    rows.append([
        InlineKeyboardButton("◇ Help", callback_data="help_menu"),
        InlineKeyboardButton("◉ About", callback_data="about_menu")
    ])
    return InlineKeyboardMarkup(rows)


def _build_lock_buttons(bot_username):
    from urllib.parse import quote
    share_url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("◈ Share Bot", url=f"https://t.me/share/url?url={share_url}&text={quote('Check out this manga bot!')}")],
        [InlineKeyboardButton("✓ I've Shared, Unlock", callback_data="confirm_share_unlock")]
    ])


def _chapter_num_key(ch: dict) -> float:
    try:
        nums = re.findall(r'\d+\.?\d*', str(ch.get('chapter_number', '0')))
        return float(nums[0]) if nums else 0.0
    except Exception:
        return 0.0


async def _build_status_text(client) -> str:
    bot_instance = getattr(client, "bot_instance", None)
    is_running = bool(bot_instance and bot_instance.processing)
    monitor_on = await Seishiro.get_monitoring_status()
    queue_count = await Seishiro.get_queue_count()
    upload_state = await Seishiro.get_upload_state()

    worker_line = "🟢 Active (Scraping)" if is_running else "⚪ Idle"
    sched_line = "🟢 ON" if monitor_on else "🔴 OFF"

    progress_line = "<i>None</i>"
    if isinstance(upload_state, dict):
        title = upload_state.get("manga_title", "Working...")
        proc = upload_state.get("processed", 0)
        tot = upload_state.get("total", 0)
        progress_line = f"<code>{title}</code> ({proc}/{tot})"

    return (
        "╭─〔 <b>◈ BOT STATUS</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        f"<blockquote>❑ <b>Worker:</b> {worker_line}\n"
        f"❑ <b>Scheduler:</b> {sched_line}\n"
        f"❑ <b>Queue Pending:</b> <b>{queue_count}</b>\n"
        f"❑ <b>Current Task:</b> {progress_line}</blockquote>"
    )


async def _send_post_delete_notice(client, chat_id: int, payload: str):
    bot_info = await client.get_me()
    refetch_url = f"https://t.me/{bot_info.username}?start={payload}"
    text = (
        "╭─〔 <b>Message Deleted</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        "<blockquote>◈ <i>Previous files were auto-deleted.</i>\n"
        "➤ <i>Tap <b>Get Files</b> below to fetch them again, or close this message.</i></blockquote>"
    )
    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("◈ Get Files", url=refetch_url),
            InlineKeyboardButton("⬡ Close", callback_data="close_notice")
        ]
    ])
    try:
        await client.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=keyboard,
            parse_mode=enums.ParseMode.HTML,
            disable_web_page_preview=True
        )
    except Exception as e:
        logger.error(f"Failed sending post-delete notice: {e}")


# ==========================================
# ◈ COMMANDS & CALLBACKS
# ==========================================

@Client.on_message(filters.command("help") & filters.private)
async def help_command(client, message):
    try:
        await Seishiro.add_user(client, message)
    except Exception as db_e:
        logger.error(db_e)
    caption = await Seishiro.get_ui_text("ui_help", _default_help_text())
    buttons = InlineKeyboardMarkup([[InlineKeyboardButton("⌂ Home", callback_data="start_menu")]])
    await message.reply_text(caption, reply_markup=buttons, parse_mode=enums.ParseMode.HTML)


@Client.on_message(filters.command("status") & filters.private)
async def status_command(client, message):
    if not await _is_admin_user(message.from_user.id):
        return
    text = await _build_status_text(client)
    buttons = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="view_status_quick"),
            InlineKeyboardButton("🛑 Stop & Flush", callback_data="flush_queue")
        ],
        [InlineKeyboardButton("⌂ Home", callback_data="start_menu")]
    ])
    await message.reply_text(text, reply_markup=buttons, parse_mode=enums.ParseMode.HTML)


@Client.on_callback_query(filters.regex("^view_status_quick$"))
async def view_status_quick_cb(client, callback_query):
    if not await _is_admin_user(callback_query.from_user.id):
        await callback_query.answer("❌ Admins only.", show_alert=True)
        return
    text = await _build_status_text(client)
    buttons = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="view_status_quick"),
            InlineKeyboardButton("🛑 Stop & Flush", callback_data="flush_queue")
        ],
        [InlineKeyboardButton("« Back", callback_data="start_menu")]
    ])
    await edit_msg_with_pic(callback_query.message, text, buttons)
    await callback_query.answer()


@Client.on_message(filters.command("start"), group=1)
async def start_msg(client, message):
    try:
        # Always register user immediately before FSub, Share-Gate, or deep-link early returns
        try:
            await Seishiro.add_user(client, message)
        except Exception as db_e:
            logger.error(db_e)

        from Plugins.helper import check_fsub
        missing = await check_fsub(client, message.from_user.id)
        if missing:
            buttons = []
            temp_row = []
            for i, ch in enumerate(missing, start=1):
                temp_row.append(InlineKeyboardButton(f"✦ Channel {i}", url=ch['url']))
                if len(temp_row) == 2:
                    buttons.append(temp_row)
                    temp_row = []
            if temp_row:
                buttons.append(temp_row)

            if len(message.command) > 1:
                deep_link = message.command[1]
                if len(deep_link) > 60:
                    bot_info = await client.get_me()
                    buttons.append([InlineKeyboardButton("✓ I've Joined, Continue", url=f"https://t.me/{bot_info.username}?start={deep_link}")])
                else:
                    buttons.append([InlineKeyboardButton("✓ I've Joined, Continue", callback_data=f"fv_{deep_link}")])
            else:
                buttons.append([InlineKeyboardButton("✓ I've Joined, Continue", callback_data="fv_none")])

            fsub_pic = await _get_menu_photo("fsub")
            fsub_caption = (
                "╭─〔 <b>Access Restricted 🔒</b> 〕─╮\n"
                "╰───────────────╯\n\n"
                "<blockquote>◈ <i>Please join our official updates channels to continue.</i></blockquote>\n\n"
                "<b>How to Unlock:</b>\n"
                "<blockquote>➤ Join the channels linked below.\n"
                "➤ Tap <b>Continue</b> to verify.</blockquote>"
            )
            await message.reply_photo(
                photo=fsub_pic,
                caption=fsub_caption,
                reply_markup=InlineKeyboardMarkup(buttons),
                parse_mode=enums.ParseMode.HTML
            )
            return

        from Plugins.helper import check_share_gate
        is_unlocked = await check_share_gate(message.from_user.id)
        if not is_unlocked:
            await message.reply_text(
                await _build_lock_caption(),
                reply_markup=_build_lock_buttons(client.me.username),
                parse_mode=enums.ParseMode.HTML
            )
            return

        if len(message.command) > 1:
            payload = message.command[1]

            # ◈ 1. SINGLE CHAPTER DOWNLOAD ◈
            if payload.startswith("dl_"):
                chapter_id = payload.replace("dl_", "")
                file_id = await Seishiro.get_chapter_file(chapter_id)
                if file_id:
                    try:
                        sent_msg = await message.reply_document(file_id)
                        alert_msg = await message.reply_text(
                            "╭─〔 <b>Auto-Delete Active</b> 〕─╮\n"
                            "<blockquote>◈ <i>This file will be deleted in <b>5 Minutes</b>.</i>\n"
                            "➤ <i>Forward it to Saved Messages immediately!</i></blockquote>",
                            parse_mode=enums.ParseMode.HTML
                        )

                        async def auto_delete_task(m1, m2, cid, pl):
                            await asyncio.sleep(300)
                            for m in (m1, m2):
                                try:
                                    await m.delete()
                                except Exception:
                                    pass
                            await _send_post_delete_notice(client, cid, pl)

                        asyncio.create_task(auto_delete_task(sent_msg, alert_msg, message.chat.id, payload))
                    except Exception as e:
                        logger.error(f"Failed sending file {file_id}: {e}")
                        await message.reply("◆ error sending file. it might have been deleted.")
                else:
                    await message.reply("◆ file not found or deleted from db.")
                return

            # ◈ 2. MASTER LINK BATCH SENDER / DEEP LINK ◈
            elif payload.startswith("manga_"):
                param = payload.replace("manga_", "")

                if "_" in param:
                    from Plugins.search import get_api_class
                    parts = payload.split("_", 2)
                    if len(parts) < 3:
                        await message.reply("◆ invalid link.")
                        return
                    _, source, manga_id = parts
                    api_class = get_api_class(source)
                    if not api_class:
                        await message.reply(f"◆ source \"{source}\" unavailable.")
                        return

                    status = await message.reply("◈ fetching manga details...")
                    try:
                        async with api_class(Config) as api:
                            info = await api.get_manga_info(manga_id)
                        if not info:
                            await status.edit_text("◆ manga not found, it may have been removed.")
                            return
                    except Exception as e:
                        logger.error(f"Deep-link fetch failed: {e}")
                        await status.edit_text(
                            "◆ could not load this manga.\n\n<blockquote>try searching again.</blockquote>",
                            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◈ Search", switch_inline_query_current_chat="")]]),
                            parse_mode=enums.ParseMode.HTML
                        )
                        return

                    title = info.get('title', 'Unknown')
                    cover = info.get('cover_url') or "https://dummyimage.com/150x200/2b2b2b/ffffff.jpg&text=No+Cover"
                    buttons = InlineKeyboardMarkup([
                        [InlineKeyboardButton("◈ Open", callback_data=f"dlstart_{source}_{manga_id}")],
                        [InlineKeyboardButton("⌂ Home", callback_data="start_menu"), InlineKeyboardButton("⬡ Close", callback_data="stats_close")]
                    ])
                    try:
                        await status.delete()
                        await message.reply_photo(
                            photo=cover,
                            caption=f"<b>{title}</b>\n<blockquote>◈ Source: {source}</blockquote>",
                            reply_markup=buttons,
                            parse_mode=enums.ParseMode.HTML
                        )
                    except Exception:
                        await message.reply_text(
                            f"<b>{title}</b>\n<blockquote>◈ Source: {source}</blockquote>",
                            reply_markup=buttons,
                            parse_mode=enums.ParseMode.HTML
                        )
                    return

                else:
                    def decode_payload(string):
                        padding = 4 - (len(string) % 4)
                        if padding != 4:
                            string += "=" * padding
                        try:
                            return base64.urlsafe_b64decode(string).decode("utf-8")
                        except Exception:
                            return string

                    manga_id = decode_payload(param)
                    status = await message.reply("◈ <i>Accessing Vault...</i>", parse_mode=enums.ParseMode.HTML)

                    chapters = await Seishiro.get_uploaded_chapters(manga_id=manga_id, limit=300)
                    if not chapters:
                        await status.edit_text("❌ <b>Files Not Found.</b> They might have been removed from the server.", parse_mode=enums.ParseMode.HTML)
                        return

                    await status.edit_text(f"✅ Found <b>{len(chapters)}</b> chapters! Sending them now...", parse_mode=enums.ParseMode.HTML)
                    chapters = sorted(chapters, key=_chapter_num_key)

                    success_count = 0
                    sent_messages = []
                    for ch in chapters:
                        file_id = ch.get("file_id")
                        if file_id:
                            try:
                                msg = await message.reply_document(file_id)
                                sent_messages.append(msg)
                                success_count += 1
                                await asyncio.sleep(0.4)
                            except Exception as e:
                                logger.error(f"Failed sending file: {e}")

                    if success_count > 0:
                        alert_msg = await status.edit_text(
                            f"╭─〔 <b>Batch Complete</b> 〕─╮\n"
                            f"<blockquote>✦ Sent <b>{success_count}</b> chapters successfully.</blockquote>\n\n"
                            f"╭─〔 <b>Auto-Delete Active</b> 〕─╮\n"
                            f"<blockquote>◈ <i>These files will be deleted in <b>5 Minutes</b>.</i>\n"
                            f"➤ <i>Forward them to Saved Messages immediately!</i></blockquote>",
                            parse_mode=enums.ParseMode.HTML
                        )
                        sent_messages.append(alert_msg)

                        async def batch_auto_delete(msgs, cid, pl):
                            await asyncio.sleep(300)
                            for m in msgs:
                                try:
                                    await m.delete()
                                except Exception:
                                    pass
                            await _send_post_delete_notice(client, cid, pl)

                        asyncio.create_task(batch_auto_delete(sent_messages, message.chat.id, payload))
                    else:
                        await status.edit_text("❌ Could not send files.")
                    return

        try:
            if await Seishiro.is_user_banned(message.from_user.id):
                await message.reply_text("<b>◆ access denied</b>\n\n<blockquote>you are banned from using this bot.</blockquote>", parse_mode=enums.ParseMode.HTML)
                return
        except Exception as db_e:
            logger.error(db_e)

        is_admin = await _is_admin_user(message.from_user.id)
        caption = await _build_start_caption()
        START_PIC = await _get_menu_photo("start")
        buttons = _build_start_buttons(is_admin=is_admin)

        try:
            await message.reply_photo(
                photo=START_PIC,
                caption=caption,
                reply_markup=buttons,
                parse_mode=enums.ParseMode.HTML
            )
        except Exception as img_e:
            logger.error(img_e)
            await message.reply_text(
                text=caption,
                reply_markup=buttons,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True
            )
    except Exception as e:
        logger.error(e, exc_info=True)


@Client.on_callback_query(filters.regex("^start_menu$"))
async def start_menu_cb(client, callback_query):
    try:
        is_admin = await _is_admin_user(callback_query.from_user.id)
        caption = await _build_start_caption()
        pic = await _get_menu_photo("start")
        buttons = _build_start_buttons(is_admin=is_admin)
        await edit_msg_with_pic(callback_query.message, caption, buttons, pic_url=pic)
        await callback_query.answer()
    except Exception as e:
        logger.error(e)


@Client.on_callback_query(filters.regex("^about_menu$"))
async def about_menu_cb(client, callback_query):
    try:
        caption = await Seishiro.get_ui_text("ui_about", _default_about_text())
        pic = await _get_menu_photo("about")
        buttons = [[InlineKeyboardButton("« Back", callback_data="start_menu")]]
        await edit_msg_with_pic(callback_query.message, caption, InlineKeyboardMarkup(buttons), pic_url=pic)
        await callback_query.answer()
    except Exception as e:
        logger.error(e)


@Client.on_callback_query(filters.regex("^help_menu$"))
async def help_menu(client, callback_query):
    try:
        caption = await Seishiro.get_ui_text("ui_help", _default_help_text())
        pic = await _get_menu_photo("help")
        buttons = [[InlineKeyboardButton("« Back", callback_data="start_menu")]]
        await edit_msg_with_pic(callback_query.message, caption, InlineKeyboardMarkup(buttons), pic_url=pic)
        await callback_query.answer()
    except Exception as e:
        logger.error(e)


@Client.on_callback_query(filters.regex("^confirm_share_unlock$"))
async def confirm_share_unlock_cb(client, callback_query):
    try:
        await Seishiro.add_user(client, callback_query)
        await Seishiro.unlock_user(callback_query.from_user.id)
        await callback_query.answer("Unlocked! Enjoy the bot.", show_alert=True)

        is_admin = await _is_admin_user(callback_query.from_user.id)
        caption = await _build_start_caption()
        START_PIC = await _get_menu_photo("start")
        buttons = _build_start_buttons(is_admin=is_admin)

        try:
            await callback_query.message.delete()
        except Exception:
            pass
        await client.send_photo(
            chat_id=callback_query.from_user.id,
            photo=START_PIC,
            caption=caption,
            reply_markup=buttons,
            parse_mode=enums.ParseMode.HTML
        )
    except Exception as e:
        logger.error(e)
        await callback_query.answer("Something went wrong, try again.", show_alert=True)


@Client.on_callback_query(filters.regex("^fv_(.*)$"))
async def fsub_verify_cb(client, callback_query):
    try:
        deep_link = callback_query.matches[0].group(1)

        from Plugins.helper import check_fsub
        missing = await check_fsub(client, callback_query.from_user.id)
        if missing:
            await callback_query.answer("❌ You haven't joined all channels yet! Please join first.", show_alert=True)
            return

        await callback_query.answer("✅ Verified successfully!", show_alert=False)

        try:
            await callback_query.message.delete()
        except Exception:
            pass

        mock_message = callback_query.message
        mock_message.from_user = callback_query.from_user

        if deep_link != "none":
            mock_message.command = ["start", deep_link]
            mock_message.text = f"/start {deep_link}"
        else:
            mock_message.command = ["start"]
            mock_message.text = "/start"

        await start_msg(client, mock_message)

    except Exception as e:
        logger.error(f"FSub verify error: {e}")
        await callback_query.answer("Something went wrong, please send /start again.", show_alert=True)


@Client.on_callback_query(filters.regex("^close_notice$"))
async def close_notice_cb(client, callback_query):
    try:
        await callback_query.message.delete()
    except Exception:
        pass
    await callback_query.answer()