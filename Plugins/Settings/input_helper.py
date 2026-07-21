# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import asyncio
from Plugins.helper import user_states, get_styled_text, edit_msg_with_pic

async def timeout_handler(client, message, user_id, state_key, delay=30):
    await asyncio.sleep(delay)
    if user_id in user_states and user_states[user_id].get("state") == state_key:
        del user_states[user_id]
        
        text = get_styled_text("❌ <b>Input Timed Out.</b>\n\nYour session expired due to inactivity. Please try again.")
        
        try:
            # Fixed: Using asset-safe edit wrapper to support menus with images/banners smoothly
            await edit_msg_with_pic(message, text, buttons=None)
        except Exception:
            pass