# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import logging
import random
import aiohttp
from urllib.parse import quote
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

async def edit_msg_with_pic(message, text, buttons, pic_url=None):
    """
    Edits the message text and optionally the media structurally.
    Prevents visual layout fragmentation during state transitions.
    """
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
        return True  

# ==========================================
# ◈ MONETIZATION & SHIELD ENGINE (NEW)
# ==========================================

async def get_paywall_link(bot_username: str, payload: str) -> str:
    """
    ◈ THE MASTER ROTATOR ENGINE
    Generates a secure, shielded shortlink for the verification process.
    Flow: Target URL -> Shortener API -> Vercel Shield
    """
    # 1. Generate the final reward link that user needs to reach
    target_url = f"https://t.me/{bot_username}?start=verify_{payload}"
    shortened_url = target_url # Safe fallback
    
    # 2. Call Ad-Shortener API (Using ShortX as primary)
    if Config.SHORTX_API:
        try:
            # Change shortxlinks.com to your actual shortener domain if different
            api_url = f"https://shortxlinks.com/api?api={Config.SHORTX_API}&url={quote(target_url)}&format=text"
            
            async with aiohttp.ClientSession() as session:
                async with session.get(api_url, timeout=10) as response:
                    if response.status == 200:
                        text_resp = (await response.text()).strip()
                        # Verify we got a real URL back, not an error message
                        if text_resp.startswith("http"):
                            shortened_url = text_resp
        except Exception as e:
            logger.error(f"Ad-Shortener API rotation failed: {e}")
            
    # 3. Wrap the shortened link inside the Vercel Shield
    if Config.VERCEL_SHIELD_URL and shortened_url != target_url:
        base_shield = Config.VERCEL_SHIELD_URL.rstrip('/')
        final_shield_url = f"{base_shield}/?r={quote(shortened_url)}"
        return final_shield_url
        
    return shortened_url