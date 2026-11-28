# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import logging
import random
import base64
import asyncio
from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.database import Seishiro
from config import Config
from Plugins.helper import edit_msg_with_pic, user_data, get_paywall_link

logger = logging.getLogger(__name__)
logger.info("PLUGIN LOAD: start.py loaded successfully")

# ==========================================
# ◈ PAYWALL / CREDIT SYSTEM SWITCH
# False = Direct PDFs (Best for growing channel)
# True  = Credit + Shortener Verification ON
# ==========================================
ENABLE_PAYWALL = False

# ==========================================
# ◈ PREMIUM DEFAULT TEXT BLOCKS
# ==========================================

def _default_start_caption():
    return (
        f"╭─〔 <b>Manga Downloader ✦</b> 〕─╮\n"
        f"╰───────────────╯\n\n"
        f"<blockquote>◈ <i>Search <b>35</b> platforms instantly</i>      ❞\n"
        f"◈ <i>Download chapters as <b>PDF</b> or <b>CBZ</b></i></blockquote>"
    )

def _default_about_text():
    return (
        "╭─〔 <b>ABOUT MENU</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        "<blockquote>◈ <i>A premium Manga Bot built for Telegram</i>      ❞</blockquote>\n\n"
        "◈ <b>Info</b>\n"
        "<blockquote>➤ <b>Dev:</b> V_Sbotmaker      ❞\n"
        "➤ <b>Ver:</b> 2.0.0\n"
        "➤ <b>Stack:</b> Python • Pyrogram • MongoDB\n"
        "➤ <b>Libs:</b> Aiohttp • Pillow</blockquote>"
    )

def _default_help_text():
    return (
        "<b>◆ How to Use</b>\n"
        "—————————————————\n\n"
        "<blockquote><b>Search Manga</b>\n"
        "Send the manga name (e.g. One Piece) to begin.</blockquote>\n\n"
        "<blockquote><b>Select Source</b>\n"
        "Choose your preferred language and website from the options.</blockquote>\n\n"
        "<blockquote><b>Download or Subscribe</b>\n"
        "Download individual chapters or subscribe to get auto-updates when new chapters are released.</blockquote>\n\n"
        "—————————————————\n"
        "<b>Updates Channel:</b> @insaneavii"
    )

def _default_lock_caption():
    return (
        f"╭─〔 <b>Unlock Required</b> 〕─╮\n"
        f"╰───────────────╯\n\n"
        f"<blockquote>◈ <i>This bot is new — share it with <b>1 friend</b> to unlock full access.</i></blockquote>\n\n"
        f"◈ <b>Steps</b>\n"
        f"<blockquote>➤ Tap <b>Share Bot</b> below\n"
        f"➤ Send it to any one chat\n"
        f"➤ Tap <b>I've Shared, Unlock</b></blockquote>"
    )

# ==========================================
# ◈ ASYNC FETCHERS
# ==========================================

async def _get_menu_photo(key: str):
    """Fetch custom photo from MongoDB, fallback to Config/Default"""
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

def _build_start_buttons():
    # ─── PREMIUM SYMMETRICAL GRID LAYOUT ───
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("◈ Search Manga", switch_inline_query_current_chat=""),
            InlineKeyboardButton("◆ Settings", callback_data="settings_menu")
        ],
        [
            InlineKeyboardButton("◉ About", callback_data="about_menu"),
            InlineKeyboardButton("◇ Help", callback_data="help_menu")
        ],
        [
            InlineKeyboardButton("◈ Update", url="https://t.me/insaneavii"),
            InlineKeyboardButton("➤ Support", url="https://t.me/insaneaviii")
        ],
        [
            InlineKeyboardButton("⬡ Developer", url="https://t.me/PROAXBI")
        ]
    ])

def _build_lock_buttons(bot_username):
    from urllib.parse import quote
    share_url = f"https://t.me/{bot_username}"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("◈ Share Bot", url=f"https://t.me/share/url?url={share_url}&text={quote('Check out this manga bot!')}")],
        [InlineKeyboardButton("✓ I've Shared, Unlock", callback_data="confirm_share_unlock")]
    ])

async def _send_post_delete_notice(client, chat_id: int, payload: str):
    bot_info = await client.get_me()
    refetch_url = f"https://t.me/{bot_info.username}?start={payload}"
    text = (
        "╭─〔 <b>Message Deleted</b> 〕─╮\n"
        "╰───────────────╯\n\n"
        "<blockquote>◈ <i>Previous files were auto-deleted.</i>\n"
        "➤ <i>Tap <b>Get Files</b> below to fetch them again, or close this message.</i> ❞</blockquote>"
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

@Client.on_message(filters.command("start"), group=1)
async def start_msg(client, message):
    try:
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
                f"╭─〔 <b>Access Restricted 🔒</b> 〕─╮\n"
                f"╰───────────────╯\n\n"
                f"<blockquote>◈ <i>To prevent spam and keep the bot fast, please join our official updates channels.</i></blockquote>\n\n"
                f"<b>How to Unlock:</b>\n"
                f"<blockquote>➤ Join the channels linked below.\n"
                f"➤ Tap <b>Continue</b> to verify.</blockquote>"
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
            user_id = message.from_user.id

            # ◈ 0. VERIFICATION & REWARD LOGIC ◈
            if payload.startswith("verify_"):
                token = payload.replace("verify_", "")
                
                # Reward 2 Credits
                await Seishiro.add_credits(user_id, 2)
                
                verify_pic = await _get_menu_photo("verify")
                verify_caption = (
                    "╭─〔 <b>Verification Successful</b> 〕─╮\n"
                    "╰───────────────╯\n\n"
                    "<blockquote>◈ <i>Your access token has been verified.</i>      ❞</blockquote>\n\n"
                    "<blockquote>✦ <b>[ +2 CREDITS ]</b> <i>added to your account.</i>\n"
                    "➤ <i>You can now unlock your requested chapters.</i></blockquote>"
                )
                
                bot_info = await client.get_me()
                keyboard = InlineKeyboardMarkup([
                    [InlineKeyboardButton("◈ Access Chapters", url=f"https://t.me/{bot_info.username}?start=manga_{token}")],
                    [InlineKeyboardButton("◆ Buy Premium", url="https://t.me/PROAXBI")]
                ])
                
                await message.reply_photo(
                    photo=verify_pic,
                    caption=verify_caption,
                    reply_markup=keyboard,
                    parse_mode=enums.ParseMode.HTML
                )
                return

            # ◈ 1. SINGLE CHAPTER DOWNLOAD (Legacy Fallback) ◈
            elif payload.startswith("dl_"):
                chapter_id = payload.replace("dl_", "")
                
                # ◈ PAYWALL CHECK (Only if ENABLE_PAYWALL is True) ◈
                if ENABLE_PAYWALL:
                    credits = await Seishiro.get_credits(user_id)
                    if credits < 1:
                        paywall_cap = (
                            "╭─〔 <b>Access Denied</b> 〕─╮\n"
                            "╰───────────────╯\n\n"
                            "<blockquote>◈ <i>You don't have enough credits to read this.</i>\n"
                            "✦ <i>Verify to earn <b>+2 Credits</b> ❞</i></blockquote>"
                        )
                        bot_info = await client.get_me()
                        shield_url = await get_paywall_link(bot_info.username, payload)
                        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("◈ Verify to Unlock", url=shield_url)]])
                        await message.reply_text(paywall_cap, reply_markup=keyboard, parse_mode=enums.ParseMode.HTML)
                        return
                    
                    await Seishiro.deduct_credits(user_id, 1)

                file_id = await Seishiro.get_chapter_file(chapter_id)
                if file_id:
                    try:
                        sent_msg = await message.reply_document(file_id)
                        
                        # Auto Delete Alert
                        alert_msg = await message.reply_text(
                            "╭─〔 <b>Auto-Delete Active</b> 〕─╮\n"
                            "<blockquote>◈ <i>This file will be deleted in <b>5 Minutes</b>.</i>\n"
                            "➤ <i>Forward it to Saved Messages immediately!</i> ❞</blockquote>",
                            parse_mode=enums.ParseMode.HTML
                        )
                        
                        # ◈ THE AUTO DELETE TASK ◈
                        async def auto_delete_task(m1, m2, cid, pl):
                            await asyncio.sleep(300) # 5 Minutes
                            for m in (m1, m2):
                                try:
                                    await m.delete()
                                except Exception:
                                    pass
                            await _send_post_delete_notice(client, cid, pl)
                        
                        asyncio.create_task(auto_delete_task(sent_msg, alert_msg, message.chat.id, payload))
                        
                    except Exception as e:
                        logger.error(f"Failed sending structural file {file_id}: {e}")
                        await message.reply("◆ error sending file. it might have been deleted.")
                else:
                    await message.reply("◆ file not found or deleted from db.")
                return

            # ◈ 2. THE MASTER LINK BATCH SENDER (New FileStore Magic) ◈
            elif payload.startswith("manga_"):
                param = payload.replace("manga_", "")
                
                # Check if it's the OLD deep-link format (manga_mangadex_id)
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
                
                # ─── THE NEW MASTER LINK (ALL-IN-ONE BATCH SENDER) ───
                else:
                    # ◈ PAYWALL CHECK (Only if ENABLE_PAYWALL is True) ◈
                    if ENABLE_PAYWALL:
                        credits = await Seishiro.get_credits(user_id)
                        if credits < 1:
                            paywall_cap = (
                                "╭─〔 <b>Access Denied</b> 〕─╮\n"
                                "╰───────────────╯\n\n"
                                "<blockquote>◈ <i>You don't have enough credits to read this.</i>\n"
                                "✦ <i>Verify to earn <b>+2 Credits</b> ❞</i></blockquote>"
                            )
                            bot_info = await client.get_me()
                            shield_url = await get_paywall_link(bot_info.username, payload)
                            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("◈ Verify to Unlock", url=shield_url)]])
                            await message.reply_text(paywall_cap, reply_markup=keyboard, parse_mode=enums.ParseMode.HTML)
                            return

                    def decode_payload(string):
                        padding = 4 - (len(string) % 4)
                        if padding != 4: string += "=" * padding
                        try:
                            return base64.urlsafe_b64decode(string).decode("utf-8")
                        except:
                            return string
                            
                    manga_id = decode_payload(param)
                    status = await message.reply("◈ <i>Accessing Vault...</i>", parse_mode=enums.ParseMode.HTML)
                    
                    chapters = await Seishiro.get_uploaded_chapters(manga_id=manga_id, limit=300)
                    
                    if not chapters:
                        await status.edit_text("❌ <b>Files Not Found.</b> They might have been removed from the server.", parse_mode=enums.ParseMode.HTML)
                        return
                    
                    # Deduct 1 Credit only if paywall is enabled
                    if ENABLE_PAYWALL:
                        await Seishiro.deduct_credits(user_id, 1)

                    await status.edit_text(f"✅ Found <b>{len(chapters)}</b> chapters! Sending them now...", parse_mode=enums.ParseMode.HTML)
                    
                    try:
                        chapters = sorted(chapters, key=lambda x: float(x.get('chapter_number', 0)))
                    except:
                        pass
                        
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
                            f"<blockquote>✦ Sent <b>{success_count}</b> chapters successfully. Enjoy reading ❞</blockquote>\n\n"
                            f"╭─〔 <b>Auto-Delete Active</b> 〕─╮\n"
                            f"<blockquote>◈ <i>These files will be deleted in <b>5 Minutes</b>.</i>\n"
                            f"➤ <i>Forward them to Saved Messages immediately!</i> ❞</blockquote>",
                            parse_mode=enums.ParseMode.HTML
                        )
                        sent_messages.append(alert_msg)

                        # ◈ THE BATCH AUTO DELETE TASK ◈
                        async def batch_auto_delete(msgs, cid, pl):
                            await asyncio.sleep(300) # 5 Minutes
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

        try:
            await Seishiro.add_user(client, message)
        except Exception as db_e:
            logger.error(db_e)

        caption = await _build_start_caption()
        START_PIC = await _get_menu_photo("start")
        buttons = _build_start_buttons()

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
        caption = await _build_start_caption()
        pic = await _get_menu_photo("start")
        buttons = _build_start_buttons()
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
        await Seishiro.unlock_user(callback_query.from_user.id)
        await callback_query.answer("Unlocked! Enjoy the bot.", show_alert=True)

        caption = await _build_start_caption()
        START_PIC = await _get_menu_photo("start")
        buttons = _build_start_buttons()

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
