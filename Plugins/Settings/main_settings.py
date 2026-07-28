# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import random
from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from config import Config
from database.database import Seishiro
from Plugins.helper import edit_msg_with_pic, user_data

# ==========================================
# ◈ ASYNC PHOTO FETCHER
# ==========================================
async def _get_menu_photo(key: str):
    photo = await Seishiro.get_ui_photo(key)
    if photo:
        return photo
    if hasattr(Config, "PICS") and Config.PICS:
        return random.choice(Config.PICS)
    return "https://ibb.co/Y7JxBDPp"

@Client.on_callback_query(filters.regex("^settings_menu$|^settings_menu_1$"))
async def settings_main_menu(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        if user_id != Config.USER_ID and not await Seishiro.is_admin(user_id):
            await callback_query.answer("❌ You are not authorized to use settings.", show_alert=True)
            return

        buttons = [
            [
                InlineKeyboardButton("✦ Banner Image", callback_data="set_banner_btn"),
                InlineKeyboardButton("✦ Post Caption", callback_data="set_caption_btn")
            ],
            [
                InlineKeyboardButton("✦ Stickers", callback_data="set_channel_stickers_btn"),
                InlineKeyboardButton("❑ Zip Files", callback_data="set_compress_btn")
            ],
            [
                InlineKeyboardButton("⚙ Rename Format", callback_data="set_format_btn"),
                InlineKeyboardButton("⚙ File Extension", callback_data="set_file_type_btn")
            ],
            [
                InlineKeyboardButton("✦ Cover Photo", callback_data="set_thumb_btn"), 
                InlineKeyboardButton("⚙ Text Links", callback_data="set_hyperlink_btn")
            ],
            [
                InlineKeyboardButton("◈ Edit Text", callback_data="edit_text_menu"),
                InlineKeyboardButton("◈ Edit Photos", callback_data="edit_photo_menu")
            ],
            [
                InlineKeyboardButton("⌂ Home", callback_data="start_menu"),
                InlineKeyboardButton("Next »", callback_data="settings_menu_2")
            ]
        ]
        
        text = (
            "<blockquote><b>Settings Menu (Page 1/2)</b></blockquote>\n\n"
            "<blockquote>Select an option below to configure the bot. "
            "All changes are saved instantly to the database.</blockquote>"
        )

        pic = await _get_menu_photo("settings_p1")

        await edit_msg_with_pic(
            message=callback_query.message,
            text=text,
            buttons=InlineKeyboardMarkup(buttons),
            pic_url=pic
        )
    except Exception as e:
        await callback_query.answer("Error opening settings page 1")

@Client.on_callback_query(filters.regex("^settings_menu_2$"))
async def settings_main_menu_2(client, callback_query):
    try:
        buttons = [
            [
                InlineKeyboardButton("⚙ Manage Channels", callback_data="channel_settings_menu")
            ],
            [
                InlineKeyboardButton(f"❑ Auto-Post Loop: {'ON' if await Seishiro.get_monitoring_status() else 'OFF'}", callback_data="toggle_monitor")
            ],
            [
                InlineKeyboardButton("⚙ View Progress", callback_data="view_progress"),
                InlineKeyboardButton("⚙ Set Interval", callback_data="set_interval_btn")
            ],
            [
                InlineKeyboardButton("⚔ ZIP Password", callback_data="set_password_btn"),
                InlineKeyboardButton("✦ Watermark", callback_data="set_watermark_btn")
            ],
            [
                InlineKeyboardButton("⚙ Scraper Source", callback_data="set_source_from_settings"),
                InlineKeyboardButton("⚔ Manage Admins", callback_data="admin_menu_btn")
            ],
            [
                InlineKeyboardButton("« Back", callback_data="settings_menu_1"),
                InlineKeyboardButton("⌂ Home", callback_data="start_menu"),
                InlineKeyboardButton("⚙ Close", callback_data="stats_close")
            ]
        ]
        
        text = (
            "<blockquote><b>Settings Menu (Page 2/2)</b></blockquote>\n\n"
            "<blockquote>Configure automation and backend control engine components.</blockquote>"
        )

        pic = await _get_menu_photo("settings_p2")

        await edit_msg_with_pic(
            message=callback_query.message,
            text=text,
            buttons=InlineKeyboardMarkup(buttons),
            pic_url=pic
        )
    except Exception as e:
        await callback_query.answer("Error opening settings page 2")

@Client.on_callback_query(filters.regex("^channel_settings_menu$"))
async def channel_settings_menu(client, callback_query):
    try:
        buttons = [
            [
                InlineKeyboardButton("⚙ Set Dump Channel", callback_data="header_dump_channel")
            ],
            [
                InlineKeyboardButton("⚙ Set Update Channel", callback_data="set_channel_btn")
            ],
            [
                InlineKeyboardButton("« Back", callback_data="settings_menu_2"),
                InlineKeyboardButton("⌂ Home", callback_data="start_menu")
            ]
        ]
        
        dump_ch = await Seishiro.get_config("dump_channel")
        update_ch = await Seishiro.get_default_channel()
        
        text = (
            "<blockquote><b>⚙ Connected Channels Setup</b></blockquote>\n\n"
            f"<b>Current Configuration:</b>\n"
            f"❑ Dump Target: `{dump_ch if dump_ch else 'Not Set'}`\n"
            f"❑ Update Target: `{update_ch if update_ch else 'Not Set'}`\n\n"
            "<blockquote>Manage your target upload destination structures below.</blockquote>"
        )

        pic = await _get_menu_photo("fsub")

        await edit_msg_with_pic(
            message=callback_query.message,
            text=text,
            buttons=InlineKeyboardMarkup(buttons),
            pic_url=pic
        )
    except Exception as e:
        await callback_query.answer("Error opening channel settings menu")

@Client.on_callback_query(filters.regex("^header_(?!dump_channel|source|auto_update_channels|auto_upload_channels|new_items)"))
async def header_callback(client, callback_query):
    await callback_query.answer("Section operational marker", show_alert=False)

@Client.on_callback_query(filters.regex("^stats_close$"))
async def close_callback(client, callback_query):
    await callback_query.message.delete()

@Client.on_callback_query(filters.regex("^set_source_btn$|^set_source_from_settings$"))
async def set_source_menu(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        if user_id not in user_data:
            user_data[user_id] = {}
            
        if callback_query.data == "set_source_from_settings":
            user_data[user_id]["source_back_target"] = "settings_menu_2"
            
        back_target = user_data[user_id].get("source_back_target", "start_menu")

        current = await Seishiro.get_config('manga_source', 'mangadex')
        text = (
            "<b>⚙ Select Manga Source</b>\n\n"
            "<blockquote>Choose which source the bot should use for automatic updates and searching.</blockquote>\n\n"
            f"<b>Current Active:</b> <code>{current}</code>"
        )
        
        buttons = [
            [
                InlineKeyboardButton(f"{'✦ ' if current == 'mangadex' else ''}MangaDex", callback_data="set_source_mangadex"),
                InlineKeyboardButton(f"{'✦ ' if current == 'webcentral' else ''}WebCentral", callback_data="set_source_webcentral")
            ],
            [
                InlineKeyboardButton(f"{'✦ ' if current == 'mangaforest' else ''}MangaForest", callback_data="set_source_mangaforest"),
                InlineKeyboardButton(f"{'✦ ' if current == 'mangakakalot' else ''}Mangakakalot", callback_data="set_source_mangakakalot")
            ],
            [
                InlineKeyboardButton(f"{'✦ ' if current == 'allmanga' else ''}AllManga", callback_data="set_source_allmanga"),
                InlineKeyboardButton(f"{'✦ ' if current == 'hentai20' else ''}Hentai20", callback_data="set_source_hentai20")
            ],
            [
                InlineKeyboardButton("« Back", callback_data=back_target),
                InlineKeyboardButton("⌂ Home", callback_data="start_menu")
            ]
        ]
        
        await edit_msg_with_pic(
            message=callback_query.message,
            text=text,
            buttons=InlineKeyboardMarkup(buttons)
        )
    except Exception as e:
        await callback_query.answer("Error opening source menu")

@Client.on_callback_query(filters.regex("^set_source_(.+)$"))
async def set_source_callback(client, callback_query):
    new_source = callback_query.matches[0].group(1)
    await Seishiro.set_config('manga_source', new_source)
    await callback_query.answer(f"Source set to: {new_source}", show_alert=True)
    await set_source_menu(client, callback_query)

# ==========================================
# ◈ PREMIUM EDIT TEXT FLOW
# ==========================================

@Client.on_callback_query(filters.regex("^edit_text_menu$"))
async def edit_text_menu_cb(client, callback_query):
    try:
        buttons = [
            [InlineKeyboardButton("✦ Start Caption", callback_data="edit_ui_start")],
            [InlineKeyboardButton("◉ About Menu", callback_data="edit_ui_about")],
            [InlineKeyboardButton("◇ Help Menu", callback_data="edit_ui_help")],
            [InlineKeyboardButton("🔒 Lock Text", callback_data="edit_ui_lock")],
            [
                InlineKeyboardButton("« Back", callback_data="settings_menu_1"),
                InlineKeyboardButton("⌂ Home", callback_data="start_menu")
            ]
        ]
        text = (
            "<blockquote><b>◈ Edit UI Texts</b></blockquote>\n\n"
            "<blockquote>Select a section below to customize its text. "
            "HTML formatting is supported.</blockquote>"
        )
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))
    except Exception as e:
        await callback_query.answer("Error opening Edit Text menu")

@Client.on_callback_query(filters.regex("^edit_ui_(start|about|help|lock)$"))
async def edit_ui_step1(client, callback_query):
    try:
        key = callback_query.matches[0].group(1)
        
        from Plugins.start import _default_start_caption, _default_about_text, _default_help_text, _default_lock_caption
        
        defaults = {
            "start": _default_start_caption(),
            "about": _default_about_text(),
            "help": _default_help_text(),
            "lock": _default_lock_caption()
        }
        
        current_text = await Seishiro.get_ui_text(f"ui_{key}", defaults[key])
        
        prompt = (
            f"╭─〔 <b>Current {key.title()} Text</b> 〕─╮\n"
            f"╰───────────────╯\n\n"
            f"{current_text}\n\n"
            f"◈ <i>Please send the new text for this section below.</i>\n"
            f"<blockquote>Use the button below to cancel.</blockquote>"
        )
        
        user_id = callback_query.from_user.id
        if user_id not in user_data:
            user_data[user_id] = {}
            
        from Plugins.helper import user_states
        user_states[user_id] = {"state": f"waiting_ui_{key}", "msg_id": callback_query.message.id}
        
        await edit_msg_with_pic(
            callback_query.message, 
            prompt, 
            InlineKeyboardMarkup([[InlineKeyboardButton("« Cancel", callback_data="edit_text_menu")]])
        )
    except Exception as e:
        await callback_query.answer("Error initiating text edit")

# ==========================================
# ◈ PREMIUM EDIT PHOTOS FLOW
# ==========================================

@Client.on_callback_query(filters.regex("^edit_photo_menu$"))
async def edit_photo_menu_cb(client, callback_query):
    try:
        buttons = [
            [
                InlineKeyboardButton("✦ Start Menu", callback_data="edit_pic_start"),
                InlineKeyboardButton("◇ Help Menu", callback_data="edit_pic_help")
            ],
            [
                InlineKeyboardButton("◉ About Menu", callback_data="edit_pic_about"),
                InlineKeyboardButton("⚙ Settings P1", callback_data="edit_pic_settings_p1")
            ],
            [
                InlineKeyboardButton("⚙ Settings P2", callback_data="edit_pic_settings_p2"),
                InlineKeyboardButton("🔒 FSub Menu", callback_data="edit_pic_fsub")
            ],
            [
                InlineKeyboardButton("« Back", callback_data="settings_menu_1"),
                InlineKeyboardButton("⌂ Home", callback_data="start_menu")
            ]
        ]
        text = (
            "<blockquote><b>◈ Edit UI Photos</b></blockquote>\n\n"
            "<blockquote>Select a section below to customize its photo. "
            "Images are saved as lightweight file_ids without DB load.</blockquote>"
        )
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))
    except Exception as e:
        await callback_query.answer("Error opening Edit Photo menu")

@Client.on_callback_query(filters.regex("^edit_pic_(start|help|about|settings_p1|settings_p2|fsub)$"))
async def edit_pic_step1(client, callback_query):
    try:
        key = callback_query.matches[0].group(1)
        
        prompt = (
            f"╭─〔 <b>ᴇᴅɪᴛ ᴘʜᴏᴛᴏs ✦</b> 〕─╮\n"
            f"╰───────────────╯\n\n"
            f"<blockquote>✦ ›› ᴘʟᴇᴀsᴇ sᴇɴᴅ ᴀ ɴᴇᴡ ᴘʜᴏᴛᴏ ꜰᴏʀ {key.replace('_', ' ').upper()}... ❞</blockquote>\n"
            f"<blockquote>Use the button below to cancel.</blockquote>"
        )
        
        user_id = callback_query.from_user.id
        from Plugins.helper import user_states
        
        user_states[user_id] = {"state": f"waiting_photo_{key}", "msg_id": callback_query.message.id}
        
        await edit_msg_with_pic(
            callback_query.message, 
            prompt, 
            InlineKeyboardMarkup([[InlineKeyboardButton("« Cancel", callback_data="edit_photo_menu")]])
        )
    except Exception as e:
        await callback_query.answer("Error initiating photo edit")


        # ==========================================
# ◈ MESSAGE HANDLERS (FSM CATCHERS)
# ==========================================

@Client.on_message(filters.private & filters.text & ~filters.command(["start", "help", "cancel"]))
async def capture_ui_text(client, message):
    user_id = message.from_user.id
    from Plugins.helper import user_states
    state_entry = user_states.get(user_id)
    if not isinstance(state_entry, dict):
        return
    
    # Fail-Safe for Photo State
    if state_entry.get("state", "").startswith("waiting_photo_"):
        await message.reply_text("❗ <i>Please send a PHOTO, not text. Or send /cancel to abort.</i>", parse_mode=enums.ParseMode.HTML)
        return
        
    if state_entry.get("state", "").startswith("waiting_ui_"):
        state = state_entry["state"]
        key = state.replace("waiting_ui_", "")
        new_text = message.text
        await Seishiro.set_ui_text(f"ui_{key}", new_text)
        del user_states[user_id]
        await message.reply_text("◈ <i>Text updated successfully.</i>", parse_mode=enums.ParseMode.HTML)


@Client.on_message(filters.private & filters.photo & ~filters.command(["start", "help", "cancel"]))
async def capture_ui_photo(client, message):
    user_id = message.from_user.id
    from Plugins.helper import user_states
    state_entry = user_states.get(user_id)
    if not isinstance(state_entry, dict):
        return
        
    if state_entry.get("state", "").startswith("waiting_photo_"):
        state = state_entry["state"]
        key = state.replace("waiting_photo_", "")
        
        # Catching the photo file_id
        file_id = message.photo.file_id
        
        await Seishiro.set_ui_photo(key, file_id)
        del user_states[user_id]
        
        await message.reply_text("◈ <i>Photo updated successfully.</i>", parse_mode=enums.ParseMode.HTML)