import asyncio
import hashlib
import logging
import os
from pathlib import Path
from typing import Optional

from pyrogram import Client, enums
from pyrogram.errors import (
    AuthKeyDuplicated,
    AuthKeyUnregistered,
    FloodWait,
    SessionExpired,
    SessionRevoked,
)
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database.database import Seishiro
from Plugins.flood_guard import FloodGuard

logger = logging.getLogger(__name__)

MAX_UPLOAD_RETRIES = 3
POST_UPLOAD_PACE_SEC = 1.0
_SESSION_CONFIG_KEY = "pyrogram_bot_session"


class PyrogramHandler:
    def __init__(
        self,
        api_id: int,
        api_hash: str,
        bot_token: str,
        channel_id: int,
        user_id: int,
        plugins: dict = None,
        bot_instance=None,
    ):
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

    def _token_fingerprint(self) -> str:
        return hashlib.sha256((self.bot_token or "").encode("utf-8")).hexdigest()[:16]

    async def _load_saved_session(self) -> Optional[str]:
        env_session = os.getenv("SESSION_STRING", "").strip()
        if env_session:
            return env_session
        try:
            saved = await Seishiro.get_config(_SESSION_CONFIG_KEY, None)
            if (
                isinstance(saved, dict)
                and saved.get("token_fp") == self._token_fingerprint()
                and saved.get("session_string")
            ):
                return str(saved["session_string"]).strip()
        except Exception as e:
            logger.warning(f"Could not read saved session from DB: {e}")
        return None

    async def _save_session(self, session_string: str) -> None:
        if not session_string:
            return
        try:
            await Seishiro.set_config(
                _SESSION_CONFIG_KEY,
                {
                    "token_fp": self._token_fingerprint(),
                    "session_string": session_string,
                },
            )
            logger.info("◈ Bot session string cached in MongoDB (immune to Render restarts)")
        except Exception as e:
            logger.warning(f"Could not save session string to DB: {e}")

    async def _clear_saved_session(self) -> None:
        try:
            await Seishiro.set_config(_SESSION_CONFIG_KEY, None)
        except Exception:
            pass

    def _build_client(self, session_string: Optional[str]) -> Client:
        kwargs = {
            "name": "mangadex_bot_session",
            "api_id": self.api_id,
            "api_hash": self.api_hash,
            "in_memory": True,
            "no_updates": False,
            "plugins": self.plugins,
        }
        if session_string:
            kwargs["session_string"] = session_string
        else:
            kwargs["bot_token"] = self.bot_token

        app = Client(**kwargs)
        if self.bot_instance:
            app.bot_instance = self.bot_instance
        return app

    async def initialize(self):
        logger.info(f"Initializing Pyrogram with plugins: {self.plugins}")
        saved_session = await self._load_saved_session()
        using_saved = bool(saved_session)

        while True:
            self.app = self._build_client(saved_session if using_saved else None)
            try:
                await self.app.start()
                logger.info(
                    "Pyrogram Client started (%s)",
                    "cached session" if using_saved else "fresh bot_token",
                )
                if not using_saved:
                    try:
                        exported = await self.app.export_session_string()
                        await self._save_session(exported)
                    except Exception as exp_err:
                        logger.warning(f"Session export skipped: {exp_err}")
                return
            except FloodWait as e:
                wait_sec = int(getattr(e, "value", 30)) + 2
                logger.warning(
                    f"Startup FloodWait ({wait_sec}s). Sleeping cleanly instead of crash-looping..."
                )
                await asyncio.sleep(wait_sec)
            except (AuthKeyUnregistered, AuthKeyDuplicated, SessionExpired, SessionRevoked) as e:
                if using_saved:
                    logger.warning(f"Cached session invalid ({e}); clearing and retrying with BOT_TOKEN...")
                    await self._clear_saved_session()
                    using_saved = False
                    saved_session = None
                    continue
                logger.error(f"Failed to start Pyrogram: {e}")
                raise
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

    async def upload_chapter(
        self,
        file_path: Path,
        caption: str,
        thumbnail_path: Optional[Path] = None,
        progress_callback=None,
    ):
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
            "chat_id": msg.chat.id,
        }

    async def send_post(
        self,
        chat_id: int,
        caption: str,
        photo_path: Optional[str] = None,
        button_url: str = None,
        channel_link: str = None,
    ) -> bool:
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