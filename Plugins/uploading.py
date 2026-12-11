import asyncio
import logging
import os
from pathlib import Path
from typing import Optional

from pyrogram import Client, enums
from pyrogram.errors import FloodWait
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from Plugins.flood_guard import FloodGuard
from database.database import Seishiro

logger = logging.getLogger(__name__)

MAX_UPLOAD_RETRIES = 3
POST_UPLOAD_PACE_SEC = 1.0


class PyrogramHandler:
    def __init__(self, api_id: int, api_hash: str, bot_token: str, channel_id: int, user_id: int, plugins: dict = None, bot_instance=None):
        self.api_id = api_id
        self.api_hash = api_hash
        self.bot_token = bot_token
        self.channel_id = channel_id
        self.user_id = user_id
        self.plugins = plugins
        self.bot_instance = bot_instance
        self.app = None
        # Persistent, serialized flood-wait protection for ALL sends.
        # Cooldown state lives in MongoDB (Seishiro), so it survives restarts.
        self.flood_guard = FloodGuard(db_master=Seishiro, min_gap=2.0)

    async def initialize(self):
        try:
            logger.info(f"Initializing Pyrogram with plugins: {self.plugins}")
            self.app = Client(
                "mangadex_bot_session",
                api_id=self.api_id,
                api_hash=self.api_hash,
                bot_token=self.bot_token,
                workdir=".",
                in_memory=False,
                no_updates=False,
                plugins=self.plugins
            )
            if self.bot_instance:
                self.app.bot_instance = self.bot_instance

            await self.app.start()
            logger.info("Pyrogram Client started")
        except Exception as e:
            logger.error(f"Failed to start Pyrogram: {e}")
            raise

    async def stop(self):
        if self.app:
            await self.app.stop()
            logger.info("Pyrogram stopped")

    async def send_notification(self, message: str) -> bool:
        if not self.user_id or not self.app:
            return False
        result = await self.flood_guard.run(
            self.app.send_message,
            chat_id=self.user_id,
            text=message,
        )
        return result is not None

    async def upload_chapter(self, file_path: Path, caption: str, thumbnail_path: Optional[Path] = None, progress_callback=None):
        if not self.app:
            logger.error("Pyrogram client not initialized")
            return None

        if not file_path.exists():
            logger.error(f"File not found: {file_path}")
            return None

        file_size = file_path.stat().st_size
        if file_size > 50 * 1024 * 1024:
            logger.error(f"File too large: {file_size / (1024*1024):.1f}MB")
            return None

        # Passes None when thumbnail_path is None (clean default document icon)
        thumb = str(thumbnail_path) if thumbnail_path and thumbnail_path.exists() else None
        logger.info(f"Uploading to {self.channel_id} -> {file_path.name} ({file_size/(1024*1024):.1f}MB)")

        msg = None
        for attempt in range(1, MAX_UPLOAD_RETRIES + 1):
            try:
                msg = await self.flood_guard.run(
                    self.app.send_document,
                    chat_id=self.channel_id,
                    document=str(file_path),
                    caption=caption,
                    thumb=thumb,
                    file_name=file_path.name,
                    parse_mode=enums.ParseMode.HTML,
                    progress=progress_callback,
                )
                if msg is not None:
                    break
                if attempt < MAX_UPLOAD_RETRIES:
                    await asyncio.sleep(2 * attempt)
            except FloodWait as e:
                wait_sec = int(getattr(e, "value", 5)) + 1
                logger.warning(f"FloodWait on upload (attempt {attempt}/{MAX_UPLOAD_RETRIES}): sleeping {wait_sec}s")
                await asyncio.sleep(wait_sec)
            except Exception as e:
                logger.error(f"Upload attempt {attempt}/{MAX_UPLOAD_RETRIES} failed: {e}")
                if attempt < MAX_UPLOAD_RETRIES:
                    await asyncio.sleep(2 * attempt)

        if msg is None or not getattr(msg, "document", None):
            logger.error("Upload failed after retries")
            return None

        logger.info("Upload successful")
        await asyncio.sleep(POST_UPLOAD_PACE_SEC)

        return {
            "file_id": msg.document.file_id,
            "message_id": msg.id,
            "chat_id": msg.chat.id
        }

    async def send_post(self, chat_id: int, caption: str, photo_path: Optional[str] = None, button_url: str = None, channel_link: str = None) -> bool:
        if not self.app:
            return False

        buttons = []
        if button_url:
            buttons.append(InlineKeyboardButton("📥 read manga", url=button_url))
        if channel_link:
            buttons.append(InlineKeyboardButton("📢 join channel", url=channel_link))

        markup = InlineKeyboardMarkup([buttons]) if buttons else None
        has_photo = bool(photo_path and os.path.exists(photo_path))

        for attempt in range(1, MAX_UPLOAD_RETRIES + 1):
            try:
                if has_photo:
                    result = await self.flood_guard.run(
                        self.app.send_photo,
                        chat_id=chat_id,
                        photo=photo_path,
                        caption=caption,
                        reply_markup=markup,
                        parse_mode=enums.ParseMode.HTML,
                    )
                else:
                    result = await self.flood_guard.run(
                        self.app.send_message,
                        chat_id=chat_id,
                        text=caption,
                        reply_markup=markup,
                        parse_mode=enums.ParseMode.HTML,
                        disable_web_page_preview=True,
                    )

                if result is not None:
                    return True
                if attempt < MAX_UPLOAD_RETRIES:
                    await asyncio.sleep(2 * attempt)
            except FloodWait as e:
                wait_sec = int(getattr(e, "value", 5)) + 1
                logger.warning(f"FloodWait on send_post (attempt {attempt}/{MAX_UPLOAD_RETRIES}): sleeping {wait_sec}s")
                await asyncio.sleep(wait_sec)
            except Exception as e:
                logger.error(f"send_post attempt {attempt}/{MAX_UPLOAD_RETRIES} failed: {e}")
                if attempt < MAX_UPLOAD_RETRIES:
                    await asyncio.sleep(2 * attempt)

        return False

    async def send_sticker(self, chat_id: int, sticker_id: str) -> bool:
        if not self.app:
            return False
        result = await self.flood_guard.run(
            self.app.send_sticker,
            chat_id=chat_id,
            sticker=sticker_id,
        )
        return result is not None