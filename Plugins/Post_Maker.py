# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import base64
import logging
import asyncio
from PIL import Image
from pathlib import Path
from pyrogram import Client, filters, enums
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, Message
from config import Config
from Plugins.helper import admin  # Integrated with your helper admin auth filter

logger = logging.getLogger(__name__)

def encode_payload(string):
    if not string:
        return ""
    return base64.urlsafe_b64encode(string.encode("utf-8")).decode("utf-8").rstrip("=")

# ==========================================
# ◈ THE PREMIUM COLLAGE GENERATOR (PILLOW)
# ==========================================

def _generate_collage_sync(image_paths: list, output_path: str) -> str:
    """Synchronous function to generate a 4-panel side-by-side HD collage."""
    try:
        # Settings for the premium layout
        target_width = 400
        target_height = 800
        separator_width = 10
        max_panels = 4
        
        panels = []
        for img_path in image_paths[:max_panels]:
            if not Path(img_path).exists():
                continue
                
            with Image.open(img_path) as img:
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                
                # Resize width to target_width, maintaining aspect ratio
                ratio = target_width / img.width
                new_height = int(img.height * ratio)
                resized_img = img.resize((target_width, new_height), Image.Resampling.LANCZOS)
                
                # Crop the top part (best for manhwa) to fit the target height
                if resized_img.height >= target_height:
                    cropped_img = resized_img.crop((0, 0, target_width, target_height))
                else:
                    # If image is shorter than 800px, paste it on a white background
                    cropped_img = Image.new('RGB', (target_width, target_height), (255, 255, 255))
                    cropped_img.paste(resized_img, (0, 0))
                
                panels.append(cropped_img)
                
        # If we have less than 4 images, pad the rest with blank white panels
        while len(panels) < max_panels:
            panels.append(Image.new('RGB', (target_width, target_height), (255, 255, 255)))
            
        # Calculate final canvas size: 4 widths + 3 separators
        total_width = (max_panels * target_width) + ((max_panels - 1) * separator_width)
        collage = Image.new('RGB', (total_width, target_height), (255, 255, 255))
        
        # Paste all panels side-by-side
        x_offset = 0
        for panel in panels:
            collage.paste(panel, (x_offset, 0))
            x_offset += target_width + separator_width
            
        # Save the final ultra-wide HD poster
        collage.save(output_path, "JPEG", quality=95, optimize=True)
        return output_path
        
    except Exception as e:
        logger.error(f"Collage generation failed: {e}")
        return None

async def create_manga_collage(image_paths: list, output_path: str):
    """Async wrapper to prevent bot from freezing during heavy image processing."""
    if not image_paths:
        return None
    return await asyncio.to_thread(_generate_collage_sync, image_paths, output_path)

# ==========================================
# ◈ ORIGINAL POST MAKER UTILITY
# ==========================================

@Client.on_message(filters.command("makepost") & filters.private & admin)
async def create_post(client: Client, message: Message):
    try:
        # Check if replied message contains a valid file structure
        if not message.reply_to_message or not (message.reply_to_message.document or message.reply_to_message.document):
            # Check for general media types as fallback option
            media = message.reply_to_message
            if not media or not any([media.document, media.video, media.audio, media.photo]):
                await message.reply_text("❌ Please reply to a valid manga file or document to create a channel post.")
                return

        args = message.text.split(None, 1)
        if len(args) < 2:
            await message.reply_text(
                "❌ **Usage:** `/makepost <Manga Name> | <Caption>`\n"
                "Reply to the target file you want to generate a start-token for.\n\n"
                "**Example:** `/makepost Naruto | Vol 01 - Best series ever!`",
                parse_mode=enums.ParseMode.MARKDOWN
            )
            return

        content = args[1]
        if "|" in content:
            parts = content.split("|", 1)
            manga_name = parts[0].strip()
            caption_text = parts[1].strip()
        else:
            manga_name = content.strip()
            caption_text = "Click the button below to retrieve and read this file."

        # Dynamically extract available media file id
        replied = message.reply_to_message
        file_id = None
        if replied.document: file_id = replied.document.file_id
        elif replied.video: file_id = replied.video.file_id
        elif replied.audio: file_id = replied.audio.file_id
        elif replied.photo: file_id = replied.photo.file_id

        if not file_id:
            await message.reply_text("❌ Could not extract a valid unique File ID reference.")
            return

        encoded_id = encode_payload(file_id)
        
        # Async-safe approach to resolve bot username string
        bot_username = getattr(client, "me", None) and client.me.username
        if not bot_username:
            try:
                me = await client.get_me()
                bot_username = me.username
            except Exception:
                bot_username = "BotUsernameFallback"

        link = f"https://t.me/{bot_username}?start=dl_{encoded_id}"
        
        text = (
            f"<blockquote><b>{manga_name}</b></blockquote>\n\n" 
            f"<blockquote>{caption_text}</blockquote>"
        )
        
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📥 Read Manga", url=link)]
        ])
        
        await message.reply_text(
            text=text,
            reply_markup=keyboard,
            parse_mode=enums.ParseMode.HTML
        )
        logger.info(f"Post payload token generated by admin {message.from_user.id} for: {manga_name}")

    except Exception as e:
        logger.error(f"Error in post maker utility: {e}", exc_info=True)
        await message.reply_text(f"❌ Structural Runtime Error: {str(e)}")