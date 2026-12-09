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


async def _is_admin_user(user_id: int) -> bool:
    return (user_id == Config.USER_ID) or bool(await Seishiro.is_admin(user_id))


async def _flush_and_abort(client) -> bool:
    """Clear pending DB queue and immediately abort any active scrape worker."""
    await Seishiro.clear_queue()
    bot_instance = getattr(client, "bot_instance", None)
    if bot_instance and hasattr(bot_instance, "abort_active_jobs"):
        return await bot_instance.abort_active_jobs()
    return False


# ==========================================
# ◈ PUBLIC SETTINGS MENU
# ==========================================
@Client.on_callback_query(filters.regex("^settings_menu$"))
async def settings_main_menu(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        is_admin = await _is_admin_user(user_id)

        buttons = [
            [
                InlineKeyboardButton("✦ Post Caption", callback_data="prompt_set_caption"),
                InlineKeyboardButton("✦ Watermark", callback_data="prompt_set_watermark")
            ],
            [
                InlineKeyboardButton("⚙ Rename Format", callback_data="prompt_set_format"),
                InlineKeyboardButton("⚙ My Channels", callback_data="user_channels_menu")
            ]
        ]

        if is_admin:
            buttons.append([InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel_1")])

        buttons.append([
            InlineKeyboardButton("⌂ Home", callback_data="start_menu"),
            InlineKeyboardButton("⬡ Close", callback_data="stats_close")
        ])

        text = (
            "<blockquote><b>Personal Settings ✦</b></blockquote>\n\n"
            "<blockquote>Customize how your manga files look and set up your own auto-posting channels. "
            "All changes are saved privately for your account.</blockquote>"
        )

        pic = await _get_menu_photo("settings_p1")

        await edit_msg_with_pic(
            message=callback_query.message,
            text=text,
            buttons=InlineKeyboardMarkup(buttons),
            pic_url=pic
        )
    except Exception:
        await callback_query.answer("Error opening personal settings")


# ==========================================
# ◈ PREMIUM EXPLANATIONS (WHAT IT DOES)
# ==========================================
@Client.on_callback_query(filters.regex("^prompt_set_(caption|watermark|format)$"))
async def prompt_settings_cb(client, callback_query):
    key = callback_query.matches[0].group(1)
    user_id = callback_query.from_user.id

    from Plugins.helper import user_states
    user_states[user_id] = {"state": f"waiting_setting_{key}", "msg_id": callback_query.message.id}

    prompts = {
        "caption": {
            "title": "Post Caption",
            "desc": "This sets the custom text/message that appears automatically under your downloaded manga files or channel posts.",
            "action": "Please send your new caption text below..."
        },
        "watermark": {
            "title": "Watermark Setup",
            "desc": "This adds your channel's name or logo lightly on every manga page to prevent others from stealing your content.",
            "action": "Please send your watermark text below..."
        },
        "format": {
            "title": "Rename Format",
            "desc": "This changes how your downloaded file is named. Use {manga_name} and {chapter} as tags. \n(e.g., {manga_name} - Chapter {chapter})",
            "action": "Please send your new rename format below..."
        }
    }

    data = prompts[key]
    text = (
        f"╭─〔 <b>✦ {data['title']}</b> 〕─╮\n"
        f"╰───────────────╯\n\n"
        f"◈ <b>What it does:</b> <i>{data['desc']}</i>\n\n"
        f"➤ <b>{data['action']}</b>\n"
        f"<blockquote>Use the button below to cancel.</blockquote>"
    )

    await edit_msg_with_pic(
        callback_query.message,
        text,
        InlineKeyboardMarkup([[InlineKeyboardButton("« Cancel", callback_data="settings_menu")]])
    )


@Client.on_callback_query(filters.regex("^user_channels_menu$"))
async def user_channels_menu(client, callback_query):
    try:
        user_id = callback_query.from_user.id
        buttons = [
            [InlineKeyboardButton("⚙ Set Dump Channel", callback_data="prompt_set_dump")],
            [InlineKeyboardButton("⚙ Set Update Channel", callback_data="prompt_set_update")],
            [InlineKeyboardButton("« Back", callback_data="settings_menu"), InlineKeyboardButton("⌂ Home", callback_data="start_menu")]
        ]

        dump_ch = await Seishiro.get_dump_channel(user_id)
        update_ch = await Seishiro.get_default_channel(user_id)

        text = (
            "<blockquote><b>⚙ My Channels Setup</b></blockquote>\n\n"
            f"<b>Your Configuration:</b>\n"
            f"❑ Dump Target: `{dump_ch if dump_ch else 'Not Set'}`\n"
            f"❑ Update Target: `{update_ch if update_ch else 'Not Set'}`\n\n"
            "<blockquote>Connect your Telegram channels below so the bot can upload files directly to them.</blockquote>"
        )
        pic = await _get_menu_photo("fsub")
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons), pic_url=pic)
    except Exception:
        await callback_query.answer("Error opening channels menu")


@Client.on_callback_query(filters.regex("^prompt_set_(dump|update)$"))
async def prompt_channel_cb(client, callback_query):
    key = callback_query.matches[0].group(1)
    user_id = callback_query.from_user.id

    from Plugins.helper import user_states
    user_states[user_id] = {"state": f"waiting_setting_{key}", "msg_id": callback_query.message.id}

    desc = "This is where raw files are stored safely." if key == "dump" else "This is your main channel where the bot will post formatted manga updates."

    text = (
        f"╭─〔 <b>⚙ {key.title()} Channel Setup</b> 〕─╮\n"
        f"╰───────────────╯\n\n"
        f"◈ <b>What it does:</b> <i>{desc}</i>\n\n"
        f"➤ <b>Please forward a message from your channel, or send the Channel ID (e.g., -100123456789)...</b>\n"
        f"<blockquote>Make sure the bot is an Admin in the channel!</blockquote>"
    )
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup([[InlineKeyboardButton("« Cancel", callback_data="user_channels_menu")]]))


# ==========================================
# ◈ ADMIN PANEL (Global Settings)
# ==========================================
@Client.on_callback_query(filters.regex("^admin_panel_1$"))
async def admin_panel_1(client, callback_query):
    try:
        if not await _is_admin_user(callback_query.from_user.id):
            await callback_query.answer("❌ Admins only.", show_alert=True)
            return

        buttons = [
            [InlineKeyboardButton("◈ Edit Text", callback_data="edit_text_menu"), InlineKeyboardButton("◈ Edit Photos", callback_data="edit_photo_menu")],
            [InlineKeyboardButton("✦ Banner Image", callback_data="set_banner_btn"), InlineKeyboardButton("✦ Cover Photo", callback_data="set_thumb_btn")],
            [InlineKeyboardButton("✦ Stickers", callback_data="set_channel_stickers_btn"), InlineKeyboardButton("⚙ Text Links", callback_data="set_hyperlink_btn")],
            [InlineKeyboardButton("« Back", callback_data="settings_menu"), InlineKeyboardButton("Next »", callback_data="admin_panel_2")]
        ]

        text = "<blockquote><b>👑 Admin Panel (Page 1/2)</b></blockquote>\n\n<blockquote>Configure global UI components and visual texts.</blockquote>"
        pic = await _get_menu_photo("settings_p1")
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons), pic_url=pic)
    except Exception:
        await callback_query.answer("Error opening admin page 1")


# ==========================================
# ◈ ADMIN PANEL (Page 2 - The Smart Engine)
# ==========================================
@Client.on_callback_query(filters.regex("^admin_panel_2$"))
async def admin_panel_2(client, callback_query):
    try:
        if not await _is_admin_user(callback_query.from_user.id):
            return

        loop_status = "ON" if await Seishiro.get_monitoring_status() else "OFF"

        buttons = [
            [InlineKeyboardButton(f"❑ Smart Auto-Post: {loop_status}", callback_data="toggle_monitor")],
            [InlineKeyboardButton("📥 Add to Queue", callback_data="batch_upload_start"), InlineKeyboardButton("🗂️ Manage Queue", callback_data="manage_queue")],
            [InlineKeyboardButton("⚙ Set Interval", callback_data="set_interval_btn"), InlineKeyboardButton("⚙ Scraper Source", callback_data="set_source_from_settings")],
            [InlineKeyboardButton("❑ Zip Files", callback_data="set_compress_btn"), InlineKeyboardButton("⚔ ZIP Password", callback_data="set_password_btn")],
            [InlineKeyboardButton("« Back", callback_data="admin_panel_1"), InlineKeyboardButton("⌂ Home", callback_data="start_menu")]
        ]

        text = "<blockquote><b>👑 Admin Panel (Page 2/2)</b></blockquote>\n\n<blockquote>Configure smart scheduling, batch uploads, and backend engines.</blockquote>"
        pic = await _get_menu_photo("settings_p2")
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons), pic_url=pic)
    except Exception:
        await callback_query.answer("Error opening admin page 2")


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
            user_data[user_id]["source_back_target"] = "admin_panel_2"

        back_target = user_data[user_id].get("source_back_target", "start_menu")
        current = await Seishiro.get_config('manga_source', 'mangadex')
        text = (
            "<b>⚙ Select Manga Source</b>\n\n"
            "<blockquote>Choose which source the bot should use for automatic updates and searching.</blockquote>\n\n"
            f"<b>Current Active:</b> <code>{current}</code>"
        )
        buttons = [
            [InlineKeyboardButton(f"{'✦ ' if current == 'mangadex' else ''}MangaDex", callback_data="set_source_mangadex"), InlineKeyboardButton(f"{'✦ ' if current == 'webcentral' else ''}WebCentral", callback_data="set_source_webcentral")],
            [InlineKeyboardButton(f"{'✦ ' if current == 'mangaforest' else ''}MangaForest", callback_data="set_source_mangaforest"), InlineKeyboardButton(f"{'✦ ' if current == 'mangakakalot' else ''}Mangakakalot", callback_data="set_source_mangakakalot")],
            [InlineKeyboardButton(f"{'✦ ' if current == 'allmanga' else ''}AllManga", callback_data="set_source_allmanga"), InlineKeyboardButton(f"{'✦ ' if current == 'hentai20' else ''}Hentai20", callback_data="set_source_hentai20")],
            [InlineKeyboardButton("« Back", callback_data=back_target), InlineKeyboardButton("⌂ Home", callback_data="start_menu")]
        ]
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))
    except Exception:
        await callback_query.answer("Error opening source menu")


@Client.on_callback_query(filters.regex("^set_source_(.+)$"))
async def set_source_callback(client, callback_query):
    new_source = callback_query.matches[0].group(1)
    await Seishiro.set_config('manga_source', new_source)
    await callback_query.answer(f"Source set to: {new_source}", show_alert=True)
    await set_source_menu(client, callback_query)


# ==========================================
# ◈ PREMIUM EDIT TEXT FLOW (Admin)
# ==========================================
@Client.on_callback_query(filters.regex("^edit_text_menu$"))
async def edit_text_menu_cb(client, callback_query):
    try:
        buttons = [
            [InlineKeyboardButton("✦ Start Caption", callback_data="edit_ui_start")],
            [InlineKeyboardButton("◉ About Menu", callback_data="edit_ui_about")],
            [InlineKeyboardButton("◇ Help Menu", callback_data="edit_ui_help")],
            [InlineKeyboardButton("🔒 Lock Text", callback_data="edit_ui_lock")],
            [InlineKeyboardButton("« Back", callback_data="admin_panel_1"), InlineKeyboardButton("⌂ Home", callback_data="start_menu")]
        ]
        text = "<blockquote><b>◈ Edit UI Texts</b></blockquote>\n\n<blockquote>Select a section below to customize its text. HTML formatting is supported.</blockquote>"
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))
    except Exception:
        await callback_query.answer("Error opening Edit Text menu")


@Client.on_callback_query(filters.regex("^edit_ui_(start|about|help|lock)$"))
async def edit_ui_step1(client, callback_query):
    try:
        key = callback_query.matches[0].group(1)
        from Plugins.start import _default_start_caption, _default_about_text, _default_help_text, _default_lock_caption
        defaults = {"start": _default_start_caption(), "about": _default_about_text(), "help": _default_help_text(), "lock": _default_lock_caption()}
        current_text = await Seishiro.get_ui_text(f"ui_{key}", defaults[key])

        prompt = (
            f"╭─〔 <b>Current {key.title()} Text</b> 〕─╮\n"
            f"╰───────────────╯\n\n{current_text}\n\n"
            f"◈ <i>Please send the new text for this section below.</i>\n"
            f"<blockquote>Use the button below to cancel.</blockquote>"
        )

        user_id = callback_query.from_user.id
        if user_id not in user_data:
            user_data[user_id] = {}
        from Plugins.helper import user_states
        user_states[user_id] = {"state": f"waiting_ui_{key}", "msg_id": callback_query.message.id}
        await edit_msg_with_pic(callback_query.message, prompt, InlineKeyboardMarkup([[InlineKeyboardButton("« Cancel", callback_data="edit_text_menu")]]))
    except Exception:
        await callback_query.answer("Error initiating text edit")


# ==========================================
# ◈ PREMIUM EDIT PHOTOS FLOW (Admin)
# ==========================================
@Client.on_callback_query(filters.regex("^edit_photo_menu$"))
async def edit_photo_menu_cb(client, callback_query):
    try:
        buttons = [
            [InlineKeyboardButton("✦ Start Menu", callback_data="edit_pic_start"), InlineKeyboardButton("◇ Help Menu", callback_data="edit_pic_help")],
            [InlineKeyboardButton("◉ About Menu", callback_data="edit_pic_about"), InlineKeyboardButton("⚙ Settings P1", callback_data="edit_pic_settings_p1")],
            [InlineKeyboardButton("⚙ Settings P2", callback_data="edit_pic_settings_p2"), InlineKeyboardButton("🔒 FSub Menu", callback_data="edit_pic_fsub")],
            [InlineKeyboardButton("« Back", callback_data="admin_panel_1"), InlineKeyboardButton("⌂ Home", callback_data="start_menu")]
        ]
        text = "<blockquote><b>◈ Edit UI Photos</b></blockquote>\n\n<blockquote>Select a section below to customize its photo. Images are saved as lightweight file_ids without DB load.</blockquote>"
        await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))
    except Exception:
        await callback_query.answer("Error opening Edit Photo menu")


@Client.on_callback_query(filters.regex("^edit_pic_(start|help|about|settings_p1|settings_p2|fsub)$"))
async def edit_pic_step1(client, callback_query):
    try:
        key = callback_query.matches[0].group(1)
        prompt = (
            f"╭─〔 <b>ᴇᴅɪᴛ ᴘʜᴏᴛᴏs ✦</b> 〕─╮\n╰───────────────╯\n\n"
            f"<blockquote>✦ ›› ᴘʟᴇᴀsᴇ sᴇɴᴅ ᴀ ɴᴇᴡ ᴘʜᴏᴛᴏ ꜰᴏʀ {key.replace('_', ' ').upper()}... ❞</blockquote>\n\n"
            f"<blockquote>Use the button below to cancel.</blockquote>"
        )
        user_id = callback_query.from_user.id
        from Plugins.helper import user_states
        user_states[user_id] = {"state": f"waiting_photo_{key}", "msg_id": callback_query.message.id}
        await edit_msg_with_pic(callback_query.message, prompt, InlineKeyboardMarkup([[InlineKeyboardButton("« Cancel", callback_data="edit_photo_menu")]]))
    except Exception:
        await callback_query.answer("Error initiating photo edit")


# ==========================================
# ◈ MESSAGE HANDLERS (FSM CATCHERS)
# ==========================================
@Client.on_message(
    filters.private
    & (filters.text | filters.forwarded)
    & ~filters.command(["start", "help", "cancel", "stop", "flush", "rescrape"])
)
async def capture_ui_and_settings(client, message):
    user_id = message.from_user.id
    from Plugins.helper import user_states
    state_entry = user_states.get(user_id)
    if not isinstance(state_entry, dict):
        return

    state = state_entry.get("state", "")

    if state.startswith("waiting_photo_"):
        await message.reply_text("❗ <i>Please send a PHOTO, not text. Or send /cancel to abort.</i>", parse_mode=enums.ParseMode.HTML)
        return

    if state.startswith("waiting_ui_"):
        key = state.replace("waiting_ui_", "")
        await Seishiro.set_ui_text(f"ui_{key}", message.text)
        del user_states[user_id]
        await message.reply_text("◈ <i>UI Text updated successfully.</i>", parse_mode=enums.ParseMode.HTML)

    elif state.startswith("waiting_setting_"):
        key = state.replace("waiting_setting_", "")
        new_text = message.text or str(message.forward_from_chat.id if message.forward_from_chat else "")

        if key == "caption":
            await Seishiro.set_caption(new_text, user_id=user_id)
        elif key == "watermark":
            await Seishiro.set_watermark(text=new_text, user_id=user_id)
        elif key == "format":
            await Seishiro.set_format(new_text, user_id=user_id)
        elif key == "dump":
            try:
                ch_id = int(new_text)
                await Seishiro.set_dump_channel(ch_id, user_id=user_id)
            except ValueError:
                await message.reply_text("❌ <i>Invalid Channel ID. Make sure it's a number (e.g., -100...). Try again.</i>", parse_mode=enums.ParseMode.HTML)
                return
        elif key == "update":
            try:
                ch_id = int(new_text)
                await Seishiro.set_default_channel(ch_id, user_id=user_id)
            except ValueError:
                await message.reply_text("❌ <i>Invalid Channel ID. Make sure it's a number (e.g., -100...). Try again.</i>", parse_mode=enums.ParseMode.HTML)
                return

        del user_states[user_id]
        await message.reply_text(f"◈ <i>{key.title()} updated successfully for your account.</i>", parse_mode=enums.ParseMode.HTML)


@Client.on_message(filters.private & filters.photo & ~filters.command(["start", "help", "cancel", "stop", "flush", "rescrape"]))
async def capture_ui_photo(client, message):
    user_id = message.from_user.id
    from Plugins.helper import user_states
    state_entry = user_states.get(user_id)
    if not isinstance(state_entry, dict):
        return

    if state_entry.get("state", "").startswith("waiting_photo_"):
        state = state_entry["state"]
        key = state.replace("waiting_photo_", "")
        file_id = message.photo.file_id
        await Seishiro.set_ui_photo(key, file_id)
        del user_states[user_id]
        await message.reply_text("◈ <i>Photo updated successfully.</i>", parse_mode=enums.ParseMode.HTML)


# ==========================================
# ◈ THE "DROP & GO" QUEUE MANAGER
# ==========================================
@Client.on_callback_query(filters.regex("^batch_upload_start$"))
async def batch_upload_start_cb(client, callback_query):
    user_id = callback_query.from_user.id
    from Plugins.helper import user_states

    user_states[user_id] = {"state": "waiting_batch_upload"}

    text = (
        "<blockquote><b>◈ DROP & GO MODE : ON</b></blockquote>\n\n"
        "<blockquote>Send Manga links one by one (banner will be auto-generated), "
        "or send a custom Banner Image with the Manga link in the <b>Caption</b>.\n\n"
        "<i>(Supported: MangaDex, Hentai20, MangaForest, WebCentral, Mangakakalot, AllManga, Manhwa18, Hentai18)</i></blockquote>"
    )

    buttons = [[InlineKeyboardButton("⬡ Exit Setup", callback_data="admin_panel_2")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))


@Client.on_message(
    filters.private
    & (filters.photo | filters.text)
    & ~filters.command(["start", "help", "cancel", "stop", "flush", "rescrape"]),
    group=1
)
async def catch_batch_upload(client, message):
    user_id = message.from_user.id
    from Plugins.helper import user_states

    state_entry = user_states.get(user_id)
    if not isinstance(state_entry, dict) or state_entry.get("state") != "waiting_batch_upload":
        return

    if message.photo:
        raw_input = message.caption
        file_id = message.photo.file_id
        if not raw_input:
            await message.reply_text("<b>◆ Error:</b> No link found in caption.", parse_mode=enums.ParseMode.HTML)
            return
    else:
        raw_input = message.text
        file_id = ""
        if not raw_input:
            return

    manga_link = raw_input.strip()
    link_lower = manga_link.lower()
    source = None
    if "mangadex" in link_lower: source = "mangadex"
    elif "hentai20" in link_lower: source = "hentai20"
    elif "mangaforest" in link_lower: source = "mangaforest"
    elif "webcentral" in link_lower: source = "webcentral"
    elif "mangakakalot" in link_lower: source = "mangakakalot"
    elif "allmanga" in link_lower: source = "allmanga"
    elif "manhwa18" in link_lower: source = "manhwa18"
    elif "hentai18" in link_lower: source = "hentai18"

    if not source:
        await message.reply_text("<b>◆ Error:</b> Unsupported link source.", parse_mode=enums.ParseMode.HTML)
        return

    success = await Seishiro.add_to_queue(manga_link, file_id)

    if success:
        await message.reply_text(
            f"<b>◈ Added to Queue</b>\n<blockquote>➤ Link: {manga_link}</blockquote>\n\n<i>Send next link/image or /cancel to exit.</i>",
            parse_mode=enums.ParseMode.HTML
        )
    else:
        await message.reply_text("<b>◆ Error:</b> Database save failed.", parse_mode=enums.ParseMode.HTML)


@Client.on_callback_query(filters.regex("^manage_queue$"))
async def manage_queue_cb(client, callback_query):
    count = await Seishiro.get_queue_count()
    bot_instance = getattr(client, "bot_instance", None)
    is_running = bool(bot_instance and bot_instance.processing)
    worker_status = "🟢 Active (Scraping)" if is_running else "⚪ Idle"

    text = (
        f"<blockquote><b>◈ QUEUE MANAGER</b></blockquote>\n\n"
        f"<blockquote>❑ Worker: <b>{worker_status}</b>\n"
        f"❑ Pending in Queue: <b>{count}</b></blockquote>"
    )

    buttons = [
        [InlineKeyboardButton("🛑 Flush Queue & Stop Active", callback_data="flush_queue")],
        [InlineKeyboardButton("« Back", callback_data="admin_panel_2")]
    ]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))


@Client.on_callback_query(filters.regex("^flush_queue$"))
async def flush_queue_cb(client, callback_query):
    if not await _is_admin_user(callback_query.from_user.id):
        await callback_query.answer("❌ Admins only.", show_alert=True)
        return

    was_running = await _flush_and_abort(client)
    msg = "🛑 Queue cleared & active scrape stopped!" if was_running else "✅ Queue flushed (no active job)."
    await callback_query.answer(msg, show_alert=True)
    await manage_queue_cb(client, callback_query)


@Client.on_message(filters.private & filters.command(["stop", "flush"]))
async def stop_and_flush_cmd(client, message):
    if not await _is_admin_user(message.from_user.id):
        return

    was_running = await _flush_and_abort(client)
    if was_running:
        text = "<blockquote><b>🛑 SCRAPE STOPPED & QUEUE FLUSHED</b></blockquote>\n\n<blockquote>Active chapter worker cancelled cleanly and pending queue cleared.</blockquote>"
    else:
        text = "<blockquote><b>✅ QUEUE FLUSHED</b></blockquote>\n\n<blockquote>Pending queue cleared. No active scrape was running.</blockquote>"
    await message.reply_text(text, parse_mode=enums.ParseMode.HTML)