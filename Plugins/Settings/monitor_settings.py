# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import re
from pyrogram import Client, filters
from pyrogram import ContinuePropagation
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database.database import Seishiro
from Plugins.helper import get_styled_text, user_states, edit_msg_with_pic

@Client.on_message(filters.private & filters.text & ~filters.command([]))
async def handle_monitor_inputs(client, message):
    user_id = message.from_user.id
    state_data = user_states.get(user_id)

    # Guard: some other flows (e.g. search.py's chapter-input) store a plain
    # string in user_states instead of a dict. Only handle dict-based states
    # that belong to this file - let everything else pass through untouched.
    if not state_data or not isinstance(state_data, dict):
        raise ContinuePropagation

    state = state_data.get("state")

    # Only handle states that belong to THIS file. Anything else, let it
    # pass through to settings_handler.py so it doesn't get swallowed.
    known_states = (
        "waiting_interval",
        "waiting_fsub_id",
        "waiting_fsub_rem_id",
        "waiting_wm_text",
        "waiting_wm_color",
        "waiting_wm_opacity",
        "waiting_deltimer",
    )
    if state not in known_states:
        raise ContinuePropagation

    text_input = message.text.strip()

    # Try to delete the user's input message to keep the chat clean
    try:
        await message.delete()
    except Exception:
        pass

    # ----------------------------------------------------
    # 1. CUSTOM CHECK INTERVAL
    # ----------------------------------------------------
    if state == "waiting_interval":
        if not text_input.isdigit():
            return

        seconds = int(text_input)
        if seconds < 60 or seconds > 3600:
            return # Let timeout handle it or user try again until valid

        user_states.pop(user_id, None)
        await Seishiro.set_check_interval(seconds)

        # Fake a callback object structure to reuse your existing menu generator
        class FakeCallback:
            def __init__(self):
                self.message = message.reply_to_message if message.reply_to_message else message
                self.from_user = message.from_user
            async def answer(self, text, show_alert=False):
                pass

        from Plugins.Settings.main_settings import settings_main_menu_2
        await settings_main_menu_2(client, FakeCallback())

    # ----------------------------------------------------
    # 2. ADD FSUB CHANNEL
    # ----------------------------------------------------
    elif state == "waiting_fsub_id":
        # Expecting standard Telegram channel IDs starting with -100
        if not text_input.startswith("-100") or not text_input[4:].isdigit():
            return

        channel_id = int(text_input)
        user_states.pop(user_id, None)

        # Add channel to DB (Ensure your DB supports appending or modifying channels list)
        channels = await Seishiro.get_fsub_channels() or []
        if channel_id not in channels:
            channels.append(channel_id)
            # Adjust the set method based on your Seishiro layout:
            if hasattr(Seishiro, "set_fsub_channels"):
                await Seishiro.set_fsub_channels(channels)
            else:
                # Fallback if DB updates items dynamically inside specific methods
                pass

        class FakeCallback:
            def __init__(self):
                self.message = message.reply_to_message if message.reply_to_message else message
                self.from_user = message.from_user

        from Plugins.Settings.main_settings import settings_main_menu_2
        await settings_main_menu_2(client, FakeCallback())

    # ----------------------------------------------------
    # 3. REMOVE FSUB CHANNEL
    # ----------------------------------------------------
    elif state == "waiting_fsub_rem_id":
        try:
            channel_id = int(text_input)
        except ValueError:
            return

        user_states.pop(user_id, None)
        channels = await Seishiro.get_fsub_channels() or []

        if channel_id in channels:
            channels.remove(channel_id)
            if hasattr(Seishiro, "set_fsub_channels"):
                await Seishiro.set_fsub_channels(channels)

        class FakeCallback:
            def __init__(self):
                self.message = message.reply_to_message if message.reply_to_message else message
                self.from_user = message.from_user

        from Plugins.Settings.main_settings import settings_main_menu_2
        await settings_main_menu_2(client, FakeCallback())

    # ----------------------------------------------------
    # 4. WATERMARK TEXT
    # ----------------------------------------------------
    elif state == "waiting_wm_text":
        user_states.pop(user_id, None)
        wm = await Seishiro.get_watermark() or {}

        await Seishiro.set_watermark(
            text=text_input,
            position=wm.get("position", "bottom-right"),
            color=wm.get("color", "#FFFFFF"),
            opacity=wm.get("opacity", 128),
            font_size=wm.get("font_size", 20)
        )

        await message.reply(get_styled_text("✅ Watermark Text Updated!"))

    # ----------------------------------------------------
    # 5. WATERMARK COLOR (HEX)
    # ----------------------------------------------------
    elif state == "waiting_wm_color":
        # Validate 3 or 6 digit hex colors
        if not re.match(r"^#(?:[0-9a-fA-F]{3}){1,2}$", text_input):
            return

        user_states.pop(user_id, None)
        wm = await Seishiro.get_watermark() or {}

        await Seishiro.set_watermark(
            text=wm.get("text", "Default Watermark"),
            position=wm.get("position", "bottom-right"),
            color=text_input.upper(),
            opacity=wm.get("opacity", 128),
            font_size=wm.get("font_size", 20)
        )

        await message.reply(get_styled_text(f"✅ Color Set: {text_input.upper()}"))

    # ----------------------------------------------------
    # 6. WATERMARK OPACITY (0-255)
    # ----------------------------------------------------
    elif state == "waiting_wm_opacity":
        if not text_input.isdigit():
            return

        opacity = int(text_input)
        if opacity < 0 or opacity > 255:
            return

        user_states.pop(user_id, None)
        wm = await Seishiro.get_watermark() or {}

        await Seishiro.set_watermark(
            text=wm.get("text", "Default Watermark"),
            position=wm.get("position", "bottom-right"),
            color=wm.get("color", "#FFFFFF"),
            opacity=opacity,
            font_size=wm.get("font_size", 20)
        )

        await message.reply(get_styled_text(f"✅ Opacity Set: {opacity}"))

    # ----------------------------------------------------
    # 7. CUSTOM AUTO-DELETE TIMER
    # ----------------------------------------------------
    elif state == "waiting_deltimer":
        if not text_input.isdigit():
            return

        val = int(text_input)
        user_states.pop(user_id, None)
        await Seishiro.set_del_timer(val)

        await message.reply(get_styled_text(f"✅ Delete Timer Set: {val}s"))


@Client.on_callback_query(filters.regex("^cancel_input$"))
async def cancel_input_cb(client, callback_query):
    user_id = callback_query.from_user.id
    state_data = user_states.pop(user_id, None)

    if state_data:
        await callback_query.answer("❌ Input cancelled", show_alert=True)
    else:
        await callback_query.answer()

    # Redirect back to the secondary settings panel menu cleanly
    from Plugins.Settings.main_settings import settings_main_menu_2
    await settings_main_menu_2(client, callback_query)

@Client.on_callback_query(filters.regex("^toggle_monitor$"))
async def toggle_monitor_cb(client, callback_query):
    current = await Seishiro.get_monitoring_status()
    new_status = not current
    await Seishiro.set_monitoring_status(new_status)
    await callback_query.answer(f"Monitoring turned {'ON 🟢' if new_status else 'OFF 🔴'}", show_alert=True)

    from Plugins.Settings.main_settings import settings_main_menu_2
    await settings_main_menu_2(client, callback_query) 

# ============================================================
# MISSING HANDLERS — Interval, Fsub, Watermark, Deltimer, etc.
# ============================================================

@Client.on_callback_query(filters.regex("^header_new_items$"))
async def header_new_items_cb(client, callback_query):
    await callback_query.answer("Section header - Use buttons below", show_alert=False)

@Client.on_callback_query(filters.regex("^header_source$"))
async def header_source_cb(client, callback_query):
    await callback_query.answer("Section header - Use buttons below", show_alert=False)

@Client.on_callback_query(filters.regex("^header_admins$"))
async def header_admins_cb(client, callback_query):
    await callback_query.answer("Section header - Use buttons below", show_alert=False)


@Client.on_callback_query(filters.regex("^set_interval_btn$"))
async def set_interval_cb(client, callback_query):
    current = await Seishiro.get_check_interval() or 300
    text = get_styled_text(
        f"<b>⏱️ Set Check Interval</b>\n\n"
        f"Current: {current}s\n\n"
        "Send a number between 60 and 3600 (seconds).\n"
        "<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_query.from_user.id] = {"state": "waiting_interval"}
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))


@Client.on_callback_query(filters.regex("^set_deltimer_btn$"))
async def set_deltimer_cb(client, callback_query):
    text = get_styled_text(
        "<b>🗑️ Set Auto-Delete Timer</b>\n\n"
        "Send number of seconds after which messages auto-delete (0 = disabled).\n"
        "<i>(Auto-close in 30s)</i>"
    )
    user_states[callback_query.from_user.id] = {"state": "waiting_deltimer"}
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))


@Client.on_callback_query(filters.regex("^set_fsub_btn$"))
async def set_fsub_menu_cb(client, callback_query):
    channels = await Seishiro.get_fsub_channels() or []
    text = get_styled_text(
        f"<b>📢 Fsub Mode</b>\n\n"
        f"Current Fsub Channels: {len(channels)}"
    )
    buttons = [
        [InlineKeyboardButton("➕ add", callback_data="fsub_add_input")],
        [InlineKeyboardButton("➖ remove", callback_data="fsub_rem_input")],
        [InlineKeyboardButton("⬅ back", callback_data="settings_menu_2")]
    ]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))

@Client.on_callback_query(filters.regex("^fsub_add_input$"))
async def fsub_add_input_cb(client, callback_query):
    text = get_styled_text("Send the Channel ID (-100...) to add for Fsub.")
    user_states[callback_query.from_user.id] = {"state": "waiting_fsub_id"}
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))

@Client.on_callback_query(filters.regex("^fsub_rem_input$"))
async def fsub_rem_input_cb(client, callback_query):
    text = get_styled_text("Send the Channel ID (-100...) to remove from Fsub.")
    user_states[callback_query.from_user.id] = {"state": "waiting_fsub_rem_id"}
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))


@Client.on_callback_query(filters.regex("^set_watermark_btn$"))
async def set_watermark_menu_cb(client, callback_query):
    wm = await Seishiro.get_watermark() or {}
    text = get_styled_text(
        f"<b>💧 Watermark Settings</b>\n\n"
        f"Text: {wm.get('text', 'Not Set')}\n"
        f"Color: {wm.get('color', '#FFFFFF')}\n"
        f"Opacity: {wm.get('opacity', 128)}"
    )
    buttons = [
        [InlineKeyboardButton("✏️ Set Text", callback_data="wm_set_text")],
        [InlineKeyboardButton("🎨 Set Color", callback_data="wm_set_color")],
        [InlineKeyboardButton("👁 Set Opacity", callback_data="wm_set_opacity")],
        [InlineKeyboardButton("⬅ back", callback_data="settings_menu_2")]
    ]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))

@Client.on_callback_query(filters.regex("^wm_set_text$"))
async def wm_set_text_cb(client, callback_query):
    text = get_styled_text("Send the watermark text now.")
    user_states[callback_query.from_user.id] = {"state": "waiting_wm_text"}
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))

@Client.on_callback_query(filters.regex("^wm_set_color$"))
async def wm_set_color_cb(client, callback_query):
    text = get_styled_text("Send hex color like #ff0000")
    user_states[callback_query.from_user.id] = {"state": "waiting_wm_color"}
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))

@Client.on_callback_query(filters.regex("^wm_set_opacity$"))
async def wm_set_opacity_cb(client, callback_query):
    text = get_styled_text("Send opacity value 0-255")
    user_states[callback_query.from_user.id] = {"state": "waiting_wm_opacity"}
    buttons = [[InlineKeyboardButton("❌ cancel", callback_data="cancel_input")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))


@Client.on_callback_query(filters.regex("^view_progress$"))
async def view_progress_cb(client, callback_query):
    try:
        state = await Seishiro.get_upload_state()
    except Exception:
        state = None

    if not state:
        text = get_styled_text("<b>📊 No active upload right now.</b>")
    else:
        text = get_styled_text(f"<b>📊 Current Progress</b>\n\n<code>{state}</code>")

    buttons = [[InlineKeyboardButton("⬅ back", callback_data="settings_menu_2")]]
    await edit_msg_with_pic(callback_query.message, text, InlineKeyboardMarkup(buttons))    