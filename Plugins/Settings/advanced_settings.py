# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.database import Seishiro
from Plugins.helper import admin, get_styled_text, user_states, edit_msg_with_pic
from Plugins.Settings.input_helper import timeout_handler
from Plugins.Settings.main_settings import settings_main_menu_2 # Imported for UI redraw if needed
import asyncio


@Client.on_callback_query(filters.regex("^set_hyperlink_btn$"))
async def set_hyperlink_cb(client, callback_query):
    current = await Seishiro.get_config("hyperlink_enabled", False)
    new = not current
    await Seishiro.set_config("hyperlink_enabled", new)
    status = "Enabled 🟢" if new else "Disabled 🔴"
    
    # Send quick popup response
    await callback_query.answer(f"Hyperlinks changed to {status}", show_alert=True)
    
    # Automatically redraw/refresh the parent menu layout to reflect changes live
    try:
        from Plugins.Settings.advanced_settings_menu import advanced_settings_menu_cb
        await advanced_settings_menu_cb(client, callback_query)
    except Exception:
        # Fallback to general settings menu if isolated custom menu callback doesn't exist
        try:
            from Plugins.Settings.main_settings import settings_menu_2_cb
            await settings_menu_2_cb(client, callback_query)
        except Exception:
            pass

@Client.on_callback_query(filters.regex("^set_regex_btn$"))
async def set_regex_cb(client, callback_query):
    text = get_styled_text(
        "<b>🔢 Set Regex Replacement</b>\n\n"
        "Send regex pattern to filter/replace in titles.\n"
        "Format: `pattern=replacement`\n"
        "<i>Send regex now...</i>\n"
        "<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_query.from_user.id] = {"state": "waiting_regex"}
    
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))
    
    asyncio.create_task(timeout_handler(client, callback_query.message, callback_query.from_user.id, "waiting_regex"))