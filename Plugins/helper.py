# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import logging
import random
from pyrogram import Client, filters, enums
from pyrogram.types import InputMediaPhoto
from config import Config
from database.database import Seishiro 

logger = logging.getLogger(__name__)

def admin_filter(filter, client, message):
    if not message.from_user:
        return False
    return message.from_user.id == Config.USER_ID

admin = filters.create(admin_filter)

user_states = {}
user_data = {} 

# States
WAITING_RENAME_DB = "WAITING_RENAME_DB"
WAITING_THUMBNAIL = "WAITING_THUMBNAIL" 
WAITING_WATERMARK = "WAITING_WATERMARK"
WAITING_CHANNEL_ID = "WAITING_CHANNEL_ID"
WAITING_DUMP_CHANNEL = "WAITING_DUMP_CHANNEL"
WAITING_CHAPTER_INPUT = "WAITING_CHAPTER_INPUT" 

def get_styled_text(text: str) -> str:
    return f"<blockquote><i>{text}</i></blockquote>"

async def check_ban(user_id):
    return await Seishiro.is_user_banned(user_id)

def get_random_pic():
    if hasattr(Config, "PICS") and Config.PICS:
        return random.choice(Config.PICS)
    return "https://ibb.co/mVkSySr7"

# ─── NAYA UPDATED FUNCTION YAHAN HAI ───
async def edit_msg_with_pic(message, text, buttons, pic_url=None):
    """
    Edits the message text and optionally the media structurally.
    Prevents visual layout fragmentation during state transitions.
    """
    # Agar nayi photo (pic_url) aayi hai toh wo use hogi, warna purani wali hi rahegi
    pic = pic_url or (message.photo.file_id if message.photo else get_random_pic())
    
    try:
        if message.photo:
            await message.edit_media(
                media=InputMediaPhoto(media=pic, caption=text),
                reply_markup=buttons
            )
        else:
            await message.delete()
            await message.reply_photo(
                photo=pic,
                caption=text,
                reply_markup=buttons,
                parse_mode=enums.ParseMode.HTML
            )
    except Exception as e:
        logger.debug(f"Media state modification failed, replacing message frame: {e}")
        try:
             await message.delete()
             await message.reply_photo(pic, caption=text, reply_markup=buttons, parse_mode=enums.ParseMode.HTML)
        except Exception as err:
             logger.error(f"Failed infrastructure frame deployment: {err}")
# ───────────────────────────────────────

async def edit_msg_with_cover(message, text, buttons, cover_url=None):
    pic = cover_url or get_random_pic()
    try:
        if message.photo:
            await message.edit_media(
                media=InputMediaPhoto(media=pic, caption=text),
                reply_markup=buttons
            )
        else:
            await message.delete()
            await message.reply_photo(
                photo=pic,
                caption=text,
                reply_markup=buttons,
                parse_mode=enums.ParseMode.HTML
            )
    except Exception as e:
        logger.debug(f"Cover media state modification failed: {e}")
        try:
            await message.delete()
            await message.reply_photo(pic, caption=text, reply_markup=buttons, parse_mode=enums.ParseMode.HTML)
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
                    
                    missing.append({'title': chat.title, 'url': link})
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
        return True  # fail-open: never lock a user out due to a DB error