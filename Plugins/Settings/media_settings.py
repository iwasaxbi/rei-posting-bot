# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from Database.database import Seishiro
from Plugins.helper import admin, get_styled_text, user_states, edit_msg_with_pic
from Plugins.Settings.input_helper import timeout_handler
import asyncio
import logging

logger = logging.getLogger(__name__)

# --- BANNER LOGIC ---

async def get_banner_menu(client):
    b1 = await Seishiro.get_config("banner_image_1")
    b2 = await Seishiro.get_config("banner_image_2")
    
    status_1 = "Set ✅" if b1 else "None ❌"
    status_2 = "Set ✅" if b2 else "None ❌"
    
    text = get_styled_text(
        f"<b>⚙️ Banner Settings</b>\n\n"
        f"➥ First Banner: <code>{status_1}</code>\n"
        f"➥ Last Banner: <code>{status_2}</code>"
    )
    
    buttons = [
        [
            InlineKeyboardButton("Set/Change 1 🖼️", callback_data="set_banner_1"),
            InlineKeyboardButton("Delete 1 🗑️", callback_data="del_banner_1")
        ],
        [InlineKeyboardButton("🔍 Show Banner 1", callback_data="show_banner_1")],
        [
            InlineKeyboardButton("Set/Change 2 🖼️", callback_data="set_banner_2"),
            InlineKeyboardButton("Delete 2 🗑️", callback_data="del_banner_2")
        ],
        [InlineKeyboardButton("🔍 Show Banner 2", callback_data="show_banner_2")],
        [
            InlineKeyboardButton("⬅️ Back", callback_data="settings_menu_1"),
            InlineKeyboardButton("❄️ Close", callback_data="stats_close")
        ]
    ]
    return text, InlineKeyboardMarkup(buttons)

@Client.on_callback_query(filters.regex("^set_banner_btn$"))
async def set_banner_cb(client, callback_query):
    text, markup = await get_banner_menu(client)
    await edit_msg_with_pic(callback_query.message, text, markup)

@Client.on_callback_query(filters.regex("^set_banner_(1|2)$"))
async def set_banner_input_cb(client, callback_query):
    num = callback_query.data.split("_")[-1]
    text = get_styled_text(
        f"<i>Send Banner {num} image now...</i>\n"
        f"<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_query.from_user.id] = {"state": f"waiting_banner_{num}"}
    
    buttons = [
        [InlineKeyboardButton("❌ Cancel", callback_data="set_banner_btn")]
    ]
    
    await callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)
    asyncio.create_task(timeout_handler(client, callback_query.message, callback_query.from_user.id, f"waiting_banner_{num}"))

@Client.on_callback_query(filters.regex("^del_banner_(1|2)$"))
async def del_banner_cb(client, callback_query):
    num = callback_query.data.split("_")[-1]
    await Seishiro.set_config(f"banner_image_{num}", None)
    await callback_query.answer(f"Banner {num} deleted!", show_alert=True)
    await set_banner_cb(client, callback_query)

@Client.on_callback_query(filters.regex("^show_banner_(1|2)$"))
async def show_banner_cb(client, callback_query):
    num = callback_query.data.split("_")[-1]
    file_id = await Seishiro.get_config(f"banner_image_{num}")
    if file_id:
        await callback_query.message.reply_photo(file_id, caption=f"Banner {num}")
    else:
        await callback_query.answer("No banner set for this slot.", show_alert=True)

@Client.on_message(filters.command("set_banner") & filters.private & admin)
async def set_banner_cmd(client, message):
    if not message.reply_to_message or not message.reply_to_message.photo:
        return await message.reply("Reply to a photo to set slot 1 banner. Usage: Reply to photo with `/set_banner`")
    file_id = message.reply_to_message.photo.file_id
    await Seishiro.set_config("banner_image_1", file_id)
    await message.reply("<blockquote><b>✅ Default Banner (Slot 1) Updated!</b></blockquote>")


# --- CAPTION LOGIC ---

@Client.on_callback_query(filters.regex("^set_caption_btn$"))
async def set_caption_cb(client, callback_query):
    curr = await Seishiro.get_caption()
    curr_disp = "Set ✅" if curr else "None ❌"
    
    text = get_styled_text(
        "<b>📝 Caption Settings</b>\n\n"
        "<b>Supported Placeholders:</b>\n"
        "➥ <code>{{manga_title}}</code> : Manga Name\n"
        "➥ <code>{{chapter_num}}</code> : Chapter Number\n"
        "➥ <code>{{file_name}}</code> : Document Filename\n\n"
        f"<b>Current Value Status:</b> {curr_disp}"
    )
    
    buttons = [
        [
            InlineKeyboardButton("Set / Change ✍️", callback_data="set_caption_input"),
            InlineKeyboardButton("Delete 🗑️", callback_data="del_caption_btn")
        ],
        [
            InlineKeyboardButton("⬅️ Back", callback_data="settings_menu_1"),
            InlineKeyboardButton("❄️ Close", callback_data="stats_close")
        ]
    ]
    await callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)

@Client.on_callback_query(filters.regex("^set_caption_input$"))
async def caption_input_cb(client, callback_query):
    text = get_styled_text(
        "<i>Send new caption text now...</i>\n"
        "<i>Variables available: {{manga_title}}, {{chapter_num}}, {{file_name}}</i>\n\n"
        "<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_query.from_user.id] = {"state": "waiting_caption"}
    
    buttons = [
        [InlineKeyboardButton("❌ Cancel", callback_data="set_caption_btn")]
    ]
    await callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)
    asyncio.create_task(timeout_handler(client, callback_query.message, callback_query.from_user.id, "waiting_caption"))

@Client.on_callback_query(filters.regex("^del_caption_btn$"))
async def del_caption_cb_ui(client, callback_query):
    await Seishiro.set_caption(None)
    await callback_query.answer("Caption deleted successfully!", show_alert=True)
    await set_caption_cb(client, callback_query)

@Client.on_message(filters.command("set_caption") & filters.private & admin)
async def set_caption_cmd(client, message):
    if len(message.command) < 2:
        return await message.reply("Usage: `/set_caption <text>`")
    text = message.text.split(None, 1)[1]
    await Seishiro.set_caption(text)
    await message.reply("<blockquote><b>✅ Caption Updated Globally!</b></blockquote>")


# --- PLACEHOLDERS & INPUTS GENERICS ---

@Client.on_callback_query(filters.regex("^set_(channel_stickers|update_sticker)_btn$"))
async def sticker_placeholder(client, callback_query):
    key = callback_query.data
    clean_name = key.replace('set_', '').replace('_btn', '').replace('_', ' ').title()
    text = get_styled_text(
        f"<b>👾 Set {clean_name}</b>\n\n"
        "Send the sticker file or forward a sticker to get its ID configuration.\n"
        "<i>Send sticker now...</i>\n"
        "<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_query.from_user.id] = {"state": f"waiting_{key}"}
    
    buttons = [[InlineKeyboardButton("❌ Cancel", callback_data="settings_menu_1")]]
    await callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)
    asyncio.create_task(timeout_handler(client, callback_query.message, callback_query.from_user.id, f"waiting_{key}"))

@Client.on_callback_query(filters.regex("^set_update_text_btn$"))
async def update_text_cb(client, callback_query):
    text = get_styled_text(
        "<b>📝 Set Update Text</b>\n\n"
        "Send the custom notification string text for automated channel updates.\n"
        "<i>Send text now...</i>\n"
        "<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_user_id := callback_query.from_user.id] = {"state": "waiting_update_text"}
    
    buttons = [[InlineKeyboardButton("❌ Cancel", callback_data="settings_menu_2")]]
    await callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)
    asyncio.create_task(timeout_handler(client, callback_query.message, callback_user_id, "waiting_update_text"))

@Client.on_callback_query(filters.regex("^set_thumb_btn$"))
async def set_thumb_cb(client, callback_query):
    text = get_styled_text(
        "<b>🖼️ Set Default Thumbnail</b>\n\n"
        "Upload or send the photo file asset you want to save as default system thumbnail.\n"
        "<i>Send photo now...</i>\n"
        "<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_query.from_user.id] = {"state": "waiting_thumb"}
    
    buttons = [[InlineKeyboardButton("❌ Cancel", callback_data="settings_menu_1")]]
    await callback_query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)
    asyncio.create_task(timeout_handler(client, callback_query.message, callback_query.from_user.id, "waiting_thumb"))