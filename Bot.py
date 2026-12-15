import sys
import os
# Fix for ModuleNotFoundError: Tell Python to search for modules in the current directory
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import asyncio
import ctypes
import gc
import html
import json
import logging
import re
import shutil
from pathlib import Path
from typing import List, Optional

import aiofiles
from aiohttp import web
from PIL import Image, ImageOps
from pyrogram import enums, idle

if sys.platform.startswith("win"):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from config import Config
from database.database import Seishiro
from Plugins.banner_gen import generate_dual_banner, strip_wp_thumb_suffix
from Plugins.censor import censor_text
from Plugins.commands_menu import setup_bot_commands
from Plugins.downloading import Downloader
from Plugins.helper import (
    build_main_channel_caption,
    format_ist_12h,
    kb_main_channel_post,
    now_ist,
)
from Plugins.Post_Maker import create_manga_collage, encode_payload
from Plugins.Sites.allmanga import AllMangaAPI
from Plugins.Sites.hentai18 import Hentai18API
from Plugins.Sites.hentai20 import Hentai20API
from Plugins.Sites.mangadex import MangaDexAPI
from Plugins.Sites.mangaforest import MangaForestAPI
from Plugins.Sites.mangakakalot import MangakakalotAPI
from Plugins.Sites.manhwa18 import Manhwa18API
from Plugins.Sites.webcentral import WebCentralAPI
from Plugins.uploading import PyrogramHandler
from Plugins.web_server import web_server

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

MAX_THUMB_BYTES = 200 * 1024


def _trim_memory():
    """Run Python GC and return freed heap pages to Linux OS immediately."""
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def _format_clean_pdf_filename(manga_title: str, chapter_num: str, ext: str = ".pdf") -> str:
    """Build sanitized `Chapter {chapter_num} {series_title}.pdf` (no brackets, no channel tag)."""
    clean_chap = re.sub(r"[^0-9A-Za-z._-]+", "", str(chapter_num or "0")).strip() or "0"
    clean_title = re.sub(r"\[[^\]]*\]", "", str(manga_title or "Unknown"))
    clean_title = re.sub(r"@\S+", "", clean_title)
    clean_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", clean_title)
    clean_title = " ".join(clean_title.split()).strip(" .-_") or "Unknown"

    prefix = f"Chapter {clean_chap} "
    max_title_len = max(20, 140 - len(prefix) - len(ext))
    clean_title = clean_title[:max_title_len].rstrip(" .-_")
    return f"{prefix}{clean_title}{ext}"


def _build_dump_caption(manga_title: str, chapter_num: str) -> str:
    clean_chap = re.sub(r"[^0-9A-Za-z._-]+", "", str(chapter_num or "0")).strip() or "0"
    clean_title = re.sub(r"\[[^\]]*\]", "", str(manga_title or "Unknown"))
    clean_title = re.sub(r"@\S+", "", clean_title)
    clean_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "", clean_title)
    clean_title = " ".join(clean_title.split()).strip(" .-_") or "Unknown"
    safe_title = html.escape(censor_text(clean_title))
    return (
        f"<blockquote>CH {clean_chap} {safe_title}</blockquote>\n"
        f"<blockquote>@ManhwaFlixHub</blockquote>"
    )


def _chapter_sort_key(ch: dict) -> float:
    try:
        nums = re.findall(r"\d+\.?\d*", str(ch.get("chapter", "0")))
        return float(nums[0]) if nums else 0.0
    except Exception:
        return 0.0


def _detect_source_and_id(manga_link: str) -> tuple[str, Optional[str]]:
    link_lower = (manga_link or "").lower()
    source = "mangadex"
    manga_id = None

    if "mangadex" in link_lower:
        source = "mangadex"
        m = re.search(r"/title/([a-f0-9\-]+)", manga_link)
        if m:
            manga_id = m.group(1)
    elif "hentai20" in link_lower:
        source = "hentai20"
        raw_id = manga_link.rstrip("/").split("/")[-1]
        manga_id = raw_id.split("-chapter-")[0] if "-chapter-" in raw_id else raw_id
    elif "mangaforest" in link_lower:
        source = "mangaforest"
        m = re.search(r"/manga/([^/?#]+)", manga_link)
        if m:
            manga_id = m.group(1)
    elif "webcentral" in link_lower:
        source = "webcentral"
        m = re.search(r"/manga/([^/?#]+)", manga_link)
        if m:
            manga_id = m.group(1)
    elif "mangakakalot" in link_lower:
        source = "mangakakalot"
        m = re.search(r"/manga/([^/?#]+)", manga_link)
        if m:
            manga_id = m.group(1)
    elif "allmanga" in link_lower:
        source = "allmanga"
        m = re.search(r"/manga/([^/?#]+)", manga_link)
        if m:
            manga_id = m.group(1)
    elif "manhwa18" in link_lower:
        source = "manhwa18"
        m = re.search(r"/manga/([^/?#]+)", manga_link)
        if m:
            manga_id = m.group(1)
    elif "hentai18" in link_lower:
        source = "hentai18"
        m = re.search(r"/read-hentai/([^/?#]+)", manga_link)
        if m:
            manga_id = m.group(1)

    return source, manga_id


class MangaDexBot:
    def __init__(self, Config):
        self.Config = Config
        self.download_dir = Path(Config.DOWNLOAD_DIR)
        self.state_file = Path(Config.STATE_FILE)
        self.cache_file = Path(Config.CACHE_FILE)
        self.download_dir.mkdir(exist_ok=True)
        self.state = {"uploaded_chapters": []}
        self.manga_cache = {}
        self.db_master = Seishiro

        work_dir = Path(__file__).parent
        os.chdir(work_dir)
        self.plugins = {"root": "Plugins"}

        self.upload_channel_id: Optional[int] = None
        self.dump_channel_id: Optional[int] = None
        self.updates_channel_id: Optional[int] = None
        self.log_channel_id: Optional[int] = None
        self.filename_format = Config.DEFAULT_FILENAME_FORMAT
        self.has_custom_thumbnail = False

        self.telegram = PyrogramHandler(
            Config.API_ID,
            Config.API_HASH,
            Config.BOT_TOKEN,
            self.upload_channel_id,
            Config.USER_ID,
            plugins=self.plugins,
            bot_instance=self,
        )
        self.processing = False
        self.abort_event = asyncio.Event()
        self.active_queue_task: Optional[asyncio.Task] = None

    async def _send_alert(self, text: str) -> None:
        """Silent-fail alert dispatcher: sends to Log Channel or falls back to Owner DM."""
        target = self.log_channel_id or self.Config.USER_ID
        if not target:
            return
        try:
            await self.telegram.app.send_message(
                chat_id=target,
                text=text,
                parse_mode=enums.ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as e:
            logger.warning(f"Alert delivery failed ({target}): {e}")

    async def abort_active_jobs(self) -> bool:
        """Immediately signal abort and cancel any running queue/chapter worker."""
        self.abort_event.set()
        was_running = False

        if self.active_queue_task and not self.active_queue_task.done():
            was_running = True
            self.active_queue_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(self.active_queue_task), timeout=5.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

        try:
            await self.db_master.clear_upload_state()
        except Exception:
            pass

        logger.info(f"◈ Active scrape abort executed (was_running={was_running})")
        return was_running

    async def _fetch_channel_from_db(self, db_func):
        if self.Config.USER_ID:
            try:
                ch = await db_func(self.Config.USER_ID)
                if ch:
                    return int(ch)
            except TypeError:
                pass
            except Exception as e:
                logger.error(f"User-level channel fetch error: {e}")

        try:
            ch = await db_func()
            if ch:
                return int(ch)
        except Exception as e:
            logger.error(f"Global channel fetch error: {e}")
        return None

    async def resolve_dynamic_config(self):
        if not self.Config.USE_DATABASE:
            return

        self.upload_channel_id = await self._fetch_channel_from_db(self.db_master.get_default_channel)
        if self.telegram:
            self.telegram.channel_id = self.upload_channel_id

        dump_ch = await self._fetch_channel_from_db(self.db_master.get_dump_channel)
        self.dump_channel_id = dump_ch or self.upload_channel_id

        self.updates_channel_id = await self.db_master.get_updates_channel()
        self.log_channel_id = await self.db_master.get_log_channel()

        logger.info(
            f"◈ Channels -> Main: {self.upload_channel_id} | Dump: {self.dump_channel_id} | "
            f"Updates: {self.updates_channel_id} | Log: {self.log_channel_id}"
        )

        try:
            db_format = await self.db_master.get_format()
            self.filename_format = db_format.strip() if (db_format and db_format.strip()) else self.Config.DEFAULT_FILENAME_FORMAT
        except Exception:
            self.filename_format = self.Config.DEFAULT_FILENAME_FORMAT

        try:
            self.has_custom_thumbnail = bool(await self.db_master.get_thumbnail())
        except Exception:
            self.has_custom_thumbnail = False

    async def load_state(self) -> dict:
        if self.state_file.exists():
            try:
                async with aiofiles.open(self.state_file, "r") as f:
                    state = json.loads(await f.read())
                    return state if "uploaded_chapters" in state else {"uploaded_chapters": []}
            except Exception:
                pass
        return {"uploaded_chapters": []}

    async def save_state(self):
        try:
            async with aiofiles.open(self.state_file, "w") as f:
                await f.write(json.dumps(self.state, indent=2))
        except Exception:
            pass

    async def load_cache(self) -> dict:
        if self.cache_file.exists():
            try:
                async with aiofiles.open(self.cache_file, "r") as f:
                    return json.loads(await f.read())
            except Exception:
                pass
        return {}

    async def save_cache(self):
        try:
            async with aiofiles.open(self.cache_file, "w") as f:
                await f.write(json.dumps(self.manga_cache, indent=2))
        except Exception:
            pass

    async def is_chapter_uploaded(self, chapter_id: str) -> bool:
        if self.Config.USE_DATABASE:
            try:
                return await self.db_master.is_chapter_uploaded(chapter_id)
            except Exception:
                pass
        return chapter_id in self.state["uploaded_chapters"]

    async def mark_chapter_uploaded(
        self,
        chapter_id: str,
        manga_id: str,
        manga_title: str,
        chapter_num: str,
        file_id: str = None,
        message_id: int = None,
    ):
        if self.Config.USE_DATABASE:
            try:
                await self.db_master.manga_store_data(
                    chapter_id, manga_id, manga_title, chapter_num, file_id, message_id
                )
            except Exception:
                pass
        if chapter_id not in self.state["uploaded_chapters"]:
            self.state["uploaded_chapters"].append(chapter_id)

    async def cleanup_downloads(self):
        try:
            if self.download_dir.exists():
                await asyncio.to_thread(shutil.rmtree, self.download_dir, ignore_errors=True)
                self.download_dir.mkdir(exist_ok=True)
                _trim_memory()
        except Exception:
            pass

    def _safe_cleanup(self, chapter_dir, file_path, thumb_path=None, collage_path=None, cover_path=None):
        try:
            if chapter_dir and chapter_dir.exists():
                shutil.rmtree(chapter_dir, ignore_errors=True)
            for p in (file_path, thumb_path, collage_path, cover_path):
                if p and p.exists():
                    p.unlink(missing_ok=True)
        except Exception:
            pass

    def get_api_instance(self, source: str):
        s_low = (source or "mangadex").lower()
        if s_low == "webcentral":
            return WebCentralAPI(self.Config)
        if s_low == "mangaforest":
            return MangaForestAPI(self.Config)
        if s_low == "mangakakalot":
            return MangakakalotAPI(self.Config)
        if s_low == "allmanga":
            return AllMangaAPI(self.Config)
        if s_low == "hentai20":
            return Hentai20API(self.Config)
        if s_low == "manhwa18":
            return Manhwa18API(self.Config)
        if s_low == "hentai18":
            return Hentai18API(self.Config)
        return MangaDexAPI(self.Config)

    async def process_chapter(self, chapter: dict, batch_mode: bool = False) -> Optional[int]:
        """Scrapes, builds PDF, dumps to Private DB Channel, and returns dumped message_id (or None)."""
        chapter_dir = None
        file_path = None
        collage_path = None
        cover_path = None

        try:
            if self.abort_event.is_set():
                return None

            if not batch_mode:
                await self.resolve_dynamic_config()

            manga_id = chapter.get("manga_id")
            manga_title = chapter.get("manga_title", "Unknown")
            chapter_id = chapter.get("id")
            chapter_url = chapter.get("url", chapter.get("id"))
            chapter_num = str(chapter.get("number") or chapter.get("chapter") or "0").strip()
            chapter_title_str = chapter.get("title") or ""

            logger.info(f"Processing: {manga_title} - Ch {chapter_num}")

            last_update_time = 0

            async def progress_hook(current, total, action="Processing"):
                nonlocal last_update_time
                import time
                is_complete = current == total
                if not is_complete and time.time() - last_update_time < 3:
                    return
                last_update_time = time.time()
                idx = 1 if action == "Uploading" else 0
                display_title = f"[{action}] {manga_title} - Ch {chapter_num}"
                await self.db_master.set_upload_state(manga_id, display_title, idx, current, total)

            source = chapter.get("source") or await self.db_master.get_config("manga_source", "mangadex")
            api_instance = self.get_api_instance(source)
            images_arg = chapter_id if isinstance(api_instance, (MangaDexAPI, Hentai20API)) else chapter_url

            if hasattr(api_instance, "__aenter__"):
                async with api_instance as api:
                    images = await api.get_chapter_images(images_arg)
            else:
                images = await api_instance.get_chapter_images(images_arg)

            if self.abort_event.is_set() or not images or len(images) > 300:
                return None

            safe_manga_id = str(manga_id).replace("/", "_").replace(":", "_")[-20:]
            safe_chap_dir = re.sub(r"[^0-9A-Za-z._-]+", "_", chapter_num) or "0"
            chapter_dir = self.download_dir / safe_manga_id / f"ch_{safe_chap_dir}"
            source_headers = getattr(api_instance, "headers", None)

            async with Downloader(self.Config) as downloader:
                async def dl_progress(curr, tot):
                    await progress_hook(curr, tot, "Downloading")

                if not await downloader.download_images(images, chapter_dir, dl_progress, headers=source_headers):
                    return None

                if self.abort_event.is_set():
                    return None

                file_type = await self.db_master.get_config("file_type", "pdf")
                quality = await self.db_master.get_config("image_quality")
                pdf_password = await self.db_master.get_config("pdf_password")
                watermark = await self.db_master.get_watermark()

                base_file = await downloader.create_chapter_file_async(
                    chapter_dir,
                    manga_title,
                    chapter_num,
                    chapter_title_str,
                    file_type,
                    None,
                    None,
                    quality,
                    watermark,
                    password=pdf_password,
                )

                if not base_file or self.abort_event.is_set():
                    return None

                ext = ".cbz" if file_type.lower() == "cbz" else ".pdf"
                final_name = _format_clean_pdf_filename(manga_title, chapter_num, ext)
                file_path = chapter_dir.parent / final_name
                if base_file != file_path:
                    if file_path.exists():
                        file_path.unlink(missing_ok=True)
                    base_file.rename(file_path)

                storage_caption = _build_dump_caption(manga_title, chapter_num)
                target_dump = self.dump_channel_id or self.upload_channel_id
                if not target_dump:
                    logger.error("No Dump or Main channel configured!")
                    return None

                original_cid = self.telegram.channel_id
                self.telegram.channel_id = target_dump

                async def ul_progress(curr, tot):
                    await progress_hook(curr, tot, "Uploading")

                _trim_memory()
                upload_result = await self.telegram.upload_chapter(file_path, storage_caption, None, ul_progress)
                self.telegram.channel_id = original_cid

                if not upload_result:
                    return None

                file_id = upload_result["file_id"]
                message_id = upload_result["message_id"]

                await self.mark_chapter_uploaded(
                    chapter_id, manga_id, manga_title, chapter_num, file_id, message_id
                )
                await self.save_state()
                return int(message_id)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"Chapter processing error: {e}")
            return None
        finally:
            await self.db_master.clear_upload_state()
            try:
                await asyncio.to_thread(
                    self._safe_cleanup, chapter_dir, file_path, None, collage_path, cover_path
                )
            except Exception:
                pass
            _trim_memory()

    # ==========================================
    # ◈ QUEUE PROCESSOR (2000x1000 HD BANNER + EXACT CAPTION + FLIXCHANBOT SYNC)
    # ==========================================
    async def process_queue_item(self, item: dict) -> bool:
        if self.processing:
            return False

        self.processing = True
        temp_cover_path = None
        banner_bio = None
        manga_link = item.get("manga_link", "")
        doc_id = item.get("_id")

        try:
            banner_file_id = item.get("banner_file_id")
            force_rescrape = bool(item.get("force_rescrape", False))
            ch_start = item.get("ch_start")
            ch_end = item.get("ch_end")

            logger.info(f"Processing Queue Item: {manga_link} (rescrape={force_rescrape})")
            await self.resolve_dynamic_config()

            source, manga_id = _detect_source_and_id(manga_link)
            if not manga_id:
                await self._send_alert(
                    f"<b>›› ✕ sᴄʀᴀᴘᴇʀ sᴋɪᴘᴘᴇᴅ (ɪɴᴠᴀʟɪᴅ ᴜʀʟ)</b>\n\n"
                    f"<blockquote>▸ <code>{html.escape(manga_link)}</code></blockquote>"
                )
                await self.db_master.remove_from_queue(doc_id)
                return False

            await self.db_master.set_config("manga_source", source)
            api_instance = self.get_api_instance(source)

            if hasattr(api_instance, "__aenter__"):
                async with api_instance as api:
                    info = await api.get_manga_info(manga_id)
                    chapters_list = await api.get_manga_chapters(manga_id)
            else:
                info = await api_instance.get_manga_info(manga_id)
                chapters_list = await api_instance.get_manga_chapters(manga_id)

            if self.abort_event.is_set():
                return False

            if not info:
                await self._send_alert(
                    f"<b>›› ✕ sᴄʀᴀᴘᴇʀ ꜰᴀɪʟᴇᴅ (404 / ɴᴏ ɪɴꜰᴏ)</b>\n\n"
                    f"<blockquote>▸ sᴏᴜʀᴄᴇ : <code>{html.escape(source)}</code>\n"
                    f"▸ ᴜʀʟ : <code>{html.escape(manga_link)}</code></blockquote>"
                )
                await self.db_master.remove_from_queue(doc_id)
                return False

            title = info.get("title", "Unknown Title")
            raw_synopsis = (info.get("description") or "").strip()
            raw_genres = info.get("genres", [])
            genres = (
                ", ".join(raw_genres)
                if isinstance(raw_genres, list) and raw_genres
                else (str(raw_genres) if raw_genres else "Manhwa")
            )
            status = info.get("status", "Ongoing") or "Ongoing"
            manga_type = info.get("type", "Manhwa") or "Manhwa"
            rating = info.get("rating")

            dumped_msg_ids: List[int] = []
            last_ch_num = "0"

            if chapters_list:
                chapters_list = sorted(chapters_list, key=_chapter_sort_key)
                if ch_start is not None or ch_end is not None:
                    lo = float(ch_start) if ch_start is not None else 0.0
                    hi = float(ch_end) if ch_end is not None else float("inf")
                    chapters_list = [ch for ch in chapters_list if lo <= _chapter_sort_key(ch) <= hi]

                all_chapter_ids = []
                for ch in chapters_list:
                    ch["manga_id"] = manga_id
                    ch["manga_title"] = title
                    ch["source"] = source
                    if "id" not in ch:
                        ch["id"] = ch.get("chapter_id", str(ch.get("chapter")))
                    all_chapter_ids.append(ch["id"])

                uploaded_set = (
                    set()
                    if force_rescrape
                    else await self.db_master.get_uploaded_chapters_bulk(all_chapter_ids)
                )

                for ch in chapters_list:
                    if self.abort_event.is_set():
                        return False
                    last_ch_num = str(ch.get("chapter", last_ch_num))
                    if ch["id"] in uploaded_set:
                        existing_mid = await self.db_master.get_chapter_message_id(ch["id"])
                        if existing_mid:
                            dumped_msg_ids.append(int(existing_mid))
                        continue

                    mid = await self.process_chapter(ch, batch_mode=True)
                    if mid:
                        dumped_msg_ids.append(mid)
                    if self.abort_event.is_set():
                        return False
                    await asyncio.sleep(2.0)

            if self.abort_event.is_set():
                return False

            # Sync batch to shared MongoDB `recent_batches` for FlixChanBot
            import base64
            import uuid

            raw_batch_id = str(uuid.uuid4())[:8]
            start_param = base64.urlsafe_b64encode(
                f"cbatch2-{raw_batch_id}".encode("utf-8")
            ).decode("ascii").rstrip("=")

            target_dump = self.dump_channel_id or self.upload_channel_id
            if target_dump and dumped_msg_ids:
                await self.db_master.save_filestore_batch(
                    batch_id=raw_batch_id,
                    channel_id=target_dump,
                    message_ids=dumped_msg_ids,
                    title=title,
                    manga_id=manga_id,
                )

            # Register Ongoing manhwas for 2-3 hour auto-updater
            await self.db_master.track_ongoing_manga(
                manga_id=manga_id,
                source=source,
                manga_link=manga_link,
                title=title,
                last_chapter=last_ch_num,
                status=status,
                batch_id=start_param,
            )

            # Anti-Ban Censored Exact Main Channel Caption & [ READ NOW ‼️ ] Button
            total_ch = len(chapters_list) if chapters_list else 0
            clean_syn = censor_text(raw_synopsis or "No synopsis available.")
            if len(clean_syn) > 450:
                clean_syn = clean_syn[:447].rstrip() + "..."

            caption = build_main_channel_caption(
                title=censor_text(title),
                manga_type=manga_type,
                chapters=str(total_ch),
                status=status,
                synopsis=clean_syn,
            )
            keyboard = kb_main_channel_post(start_param)

            # 2000x1000 HD Split-Screen Banner Generation
            final_photo = None
            cover_url = strip_wp_thumb_suffix(info.get("cover_url") or "")
            if cover_url:
                try:
                    safe_id = re.sub(r"[^a-zA-Z0-9]", "", str(manga_id))[:20]
                    temp_cover_path = self.download_dir / f"hd_cover_{safe_id}.jpg"
                    source_headers = getattr(api_instance, "headers", None)
                    async with Downloader(self.Config) as downloader:
                        ok = await downloader.download_cover(cover_url, temp_cover_path, headers=source_headers)
                        if ok and temp_cover_path.exists():
                            banner_bio = await generate_dual_banner(
                                str(temp_cover_path),
                                title,
                                genres,
                                raw_synopsis,
                                media_type=manga_type,
                                chapters=str(total_ch),
                                rating=rating,
                            )
                            final_photo = banner_bio or str(temp_cover_path)
                except Exception as e:
                    logger.error(f"HD Banner generation error: {e}")

            if not final_photo and banner_file_id:
                final_photo = banner_file_id

            if self.upload_channel_id and not self.abort_event.is_set():
                if final_photo:
                    await self.telegram.app.send_photo(
                        chat_id=self.upload_channel_id,
                        photo=final_photo,
                        caption=caption,
                        reply_markup=keyboard,
                        parse_mode=enums.ParseMode.HTML,
                    )
                else:
                    await self.telegram.app.send_message(
                        chat_id=self.upload_channel_id,
                        text=caption,
                        reply_markup=keyboard,
                        parse_mode=enums.ParseMode.HTML,
                        disable_web_page_preview=True,
                    )
                logger.info(f"◈ Posted {title} to Main Channel ({self.upload_channel_id}) at {format_ist_12h()} IST")

            await self.db_master.remove_from_queue(doc_id)
            return True

        except asyncio.CancelledError:
            logger.info("◈ Queue item cancelled cleanly by Stop/Flush.")
            return False
        except Exception as e:
            logger.error(f"Queue processing error ({manga_link}): {e}", exc_info=True)
            await self._send_alert(
                f"<b>›› ✕ ǫᴜᴇᴜᴇ ᴇʀʀᴏʀ (sᴋɪᴘᴘᴇᴅ)</b>\n\n"
                f"<blockquote>▸ ᴜʀʟ : <code>{html.escape(manga_link)}</code>\n"
                f"▸ ᴇʀʀᴏʀ : <code>{html.escape(str(e)[:180])}</code></blockquote>"
            )
            await self.db_master.remove_from_queue(doc_id)
            return False
        finally:
            if banner_bio:
                try:
                    banner_bio.close()
                except Exception:
                    pass
            if temp_cover_path and temp_cover_path.exists():
                temp_cover_path.unlink(missing_ok=True)
            self.processing = False
            await self.cleanup_downloads()

    # ==========================================
    # ◈ STAGE 1: INSTANT PDF DUMP WORKER
    # ==========================================
    async def prepare_queue_item(self, item: dict) -> bool:
        """Scrapes and dumps all PDFs to Dump Channel immediately, then marks ready_to_post=True."""
        if self.processing:
            return False

        self.processing = True
        manga_link = item.get("manga_link", "")
        doc_id = item.get("_id")

        try:
            force_rescrape = bool(item.get("force_rescrape", False))
            ch_start = item.get("ch_start")
            ch_end = item.get("ch_end")

            logger.info(f"◈ Instant Dump Started: {manga_link}")
            await self.resolve_dynamic_config()

            source, manga_id = _detect_source_and_id(manga_link)
            if not manga_id:
                await self._send_alert(
                    f"<b>›› ✕ sᴄʀᴀᴘᴇʀ sᴋɪᴘᴘᴇᴅ (ɪɴᴠᴀʟɪᴅ ᴜʀʟ)</b>\n\n"
                    f"<blockquote>▸ <code>{html.escape(manga_link)}</code></blockquote>"
                )
                await self.db_master.remove_from_queue(doc_id)
                return False

            await self.db_master.set_config("manga_source", source)
            api_instance = self.get_api_instance(source)

            if hasattr(api_instance, "__aenter__"):
                async with api_instance as api:
                    info = await api.get_manga_info(manga_id)
                    chapters_list = await api.get_manga_chapters(manga_id)
            else:
                info = await api_instance.get_manga_info(manga_id)
                chapters_list = await api_instance.get_manga_chapters(manga_id)

            if self.abort_event.is_set():
                return False

            if not info:
                await self._send_alert(
                    f"<b>›› ✕ sᴄʀᴀᴘᴇʀ ꜰᴀɪʟᴇᴅ (404 / ɴᴏ ɪɴꜰᴏ)</b>\n\n"
                    f"<blockquote>▸ sᴏᴜʀᴄᴇ : <code>{html.escape(source)}</code>\n"
                    f"▸ ᴜʀʟ : <code>{html.escape(manga_link)}</code></blockquote>"
                )
                await self.db_master.remove_from_queue(doc_id)
                return False

            title = info.get("title", "Unknown Title")
            raw_synopsis = (info.get("description") or "").strip()
            raw_genres = info.get("genres", [])
            genres = (
                ", ".join(raw_genres)
                if isinstance(raw_genres, list) and raw_genres
                else (str(raw_genres) if raw_genres else "Manhwa")
            )
            status = info.get("status", "Ongoing") or "Ongoing"
            manga_type = info.get("type", "Manhwa") or "Manhwa"
            rating = info.get("rating")
            cover_url = strip_wp_thumb_suffix(info.get("cover_url") or "")

            dumped_msg_ids: List[int] = []
            last_ch_num = "0"

            if chapters_list:
                chapters_list = sorted(chapters_list, key=_chapter_sort_key)
                if ch_start is not None or ch_end is not None:
                    lo = float(ch_start) if ch_start is not None else 0.0
                    hi = float(ch_end) if ch_end is not None else float("inf")
                    chapters_list = [ch for ch in chapters_list if lo <= _chapter_sort_key(ch) <= hi]

                all_chapter_ids = []
                for ch in chapters_list:
                    ch["manga_id"] = manga_id
                    ch["manga_title"] = title
                    ch["source"] = source
                    if "id" not in ch:
                        ch["id"] = ch.get("chapter_id", str(ch.get("chapter")))
                    all_chapter_ids.append(ch["id"])

                uploaded_set = (
                    set()
                    if force_rescrape
                    else await self.db_master.get_uploaded_chapters_bulk(all_chapter_ids)
                )

                for ch in chapters_list:
                    if self.abort_event.is_set():
                        return False
                    last_ch_num = str(ch.get("chapter", last_ch_num))
                    if ch["id"] in uploaded_set:
                        existing_mid = await self.db_master.get_chapter_message_id(ch["id"])
                        if existing_mid:
                            dumped_msg_ids.append(int(existing_mid))
                        continue

                    mid = await self.process_chapter(ch, batch_mode=True)
                    if mid:
                        dumped_msg_ids.append(mid)
                    if self.abort_event.is_set():
                        return False
                    await asyncio.sleep(2.0)

            if self.abort_event.is_set():
                return False

            encoded_id = encode_payload(manga_id)
            start_param = f"manga_{encoded_id}"
            target_dump = self.dump_channel_id or self.upload_channel_id
            if target_dump and dumped_msg_ids:
                await self.db_master.save_filestore_batch(
                    batch_id=start_param,
                    channel_id=target_dump,
                    message_ids=dumped_msg_ids,
                    title=title,
                    manga_id=manga_id,
                )

            await self.db_master.track_ongoing_manga(
                manga_id=manga_id,
                source=source,
                manga_link=manga_link,
                title=title,
                last_chapter=last_ch_num,
                status=status,
                batch_id=start_param,
            )

            total_ch = len(chapters_list) if chapters_list else 0
            await self.db_master.post_queue.update_one(
                {"_id": doc_id},
                {
                    "$set": {
                        "title": title,
                        "manga_type": manga_type,
                        "chapters_count": str(total_ch),
                        "status": status,
                        "synopsis": raw_synopsis,
                        "genres": genres,
                        "rating": rating,
                        "cover_url": cover_url,
                        "start_param": start_param,
                        "source": source,
                        "manga_id": manga_id,
                        "ready_to_post": True,
                    }
                },
            )
            logger.info(f"◈ Dump Complete ({total_ch} ch): {title} -> Marked READY TO POST")
            return True

        except asyncio.CancelledError:
            logger.info("◈ Instant dump cancelled cleanly.")
            return False
        except Exception as e:
            logger.error(f"Instant dump error ({manga_link}): {e}", exc_info=True)
            await self._send_alert(
                f"<b>›› ✕ ᴅᴜᴍᴘ ᴇʀʀᴏʀ (sᴋɪᴘᴘᴇᴅ)</b>\n\n"
                f"<blockquote>▸ ᴜʀʟ : <code>{html.escape(manga_link)}</code>\n"
                f"▸ ᴇʀʀᴏʀ : <code>{html.escape(str(e)[:180])}</code></blockquote>"
            )
            await self.db_master.remove_from_queue(doc_id)
            return False
        finally:
            self.processing = False
            await self.cleanup_downloads()

    # ==========================================
    # ◈ STAGE 2: SCHEDULED MAIN CHANNEL PUBLISHER
    # ==========================================
    async def publish_ready_item(self, item: dict) -> bool:
        """Publishes an already-dumped queue item to the Main Channel at its IST slot."""
        temp_cover_path = None
        banner_bio = None
        doc_id = item.get("_id")

        try:
            await self.resolve_dynamic_config()
            title = item.get("title") or "Unknown Title"
            manga_type = item.get("manga_type") or "Manhwa"
            chapters_count = item.get("chapters_count") or "0"
            status = item.get("status") or "Ongoing"
            raw_synopsis = item.get("synopsis") or "No synopsis available."
            genres = item.get("genres") or "Manhwa"
            rating = item.get("rating")
            cover_url = item.get("cover_url") or ""
            start_param = item.get("start_param") or f"manga_{encode_payload(item.get('manga_id', ''))}"
            source = item.get("source") or "mangadex"
            manga_id = item.get("manga_id") or "item"

            clean_syn = censor_text(raw_synopsis)
            if len(clean_syn) > 450:
                clean_syn = clean_syn[:447].rstrip() + "..."

            caption = build_main_channel_caption(
                title=censor_text(title),
                manga_type=manga_type,
                chapters=str(chapters_count),
                status=status,
                synopsis=clean_syn,
            )
            keyboard = kb_main_channel_post(start_param)

            final_photo = None
            if cover_url:
                try:
                    safe_id = re.sub(r"[^a-zA-Z0-9]", "", str(manga_id))[:20]
                    temp_cover_path = self.download_dir / f"hd_cover_{safe_id}.jpg"
                    api_instance = self.get_api_instance(source)
                    source_headers = getattr(api_instance, "headers", None)
                    async with Downloader(self.Config) as downloader:
                        ok = await downloader.download_cover(cover_url, temp_cover_path, headers=source_headers)
                        if ok and temp_cover_path.exists():
                            banner_bio = await generate_dual_banner(
                                str(temp_cover_path),
                                title,
                                genres,
                                raw_synopsis,
                                media_type=manga_type,
                                chapters=str(chapters_count),
                                rating=rating,
                            )
                            final_photo = banner_bio or str(temp_cover_path)
                except Exception as e:
                    logger.error(f"HD Banner generation error: {e}")

            if not final_photo and item.get("banner_file_id"):
                final_photo = item["banner_file_id"]

            if self.upload_channel_id:
                import json
                import aiohttp

                if self.Config.REDIRECT_BASE_URL:
                    read_url = f"{self.Config.REDIRECT_BASE_URL.rstrip('/')}/{start_param}"
                else:
                    read_url = f"https://t.me/{self.Config.FILESTORE_BOT_USERNAME}?start={start_param}"

                reply_markup_json = json.dumps({
                    "inline_keyboard": [[{
                        "text": "𝙍𝙀𝘼𝘿 𝙉𝙊𝙒 ‼️",
                        "url": read_url,
                        "style": "primary",
                    }]]
                })

                bot_api_base = f"https://api.telegram.org/bot{self.Config.BOT_TOKEN}"
                sent_via_api = False

                try:
                    async with aiohttp.ClientSession() as session:
                        if final_photo:
                            form = aiohttp.FormData()
                            form.add_field("chat_id", str(self.upload_channel_id))
                            form.add_field("caption", caption)
                            form.add_field("parse_mode", "HTML")
                            form.add_field("reply_markup", reply_markup_json)

                            if hasattr(final_photo, "getvalue"):
                                form.add_field(
                                    "photo",
                                    final_photo.getvalue(),
                                    filename="banner.jpg",
                                    content_type="image/jpeg",
                                )
                            elif isinstance(final_photo, str) and os.path.exists(final_photo):
                                with open(final_photo, "rb") as f_img:
                                    form.add_field(
                                        "photo",
                                        f_img.read(),
                                        filename="banner.jpg",
                                        content_type="image/jpeg",
                                    )
                            else:
                                form.add_field("photo", str(final_photo))

                            async with session.post(f"{bot_api_base}/sendPhoto", data=form) as resp:
                                res_json = await resp.json()
                                sent_via_api = bool(res_json.get("ok"))
                                if not sent_via_api:
                                    logger.warning(f"Bot API sendPhoto failed: {res_json}")
                        else:
                            payload = {
                                "chat_id": self.upload_channel_id,
                                "text": caption,
                                "parse_mode": "HTML",
                                "disable_web_page_preview": True,
                                "reply_markup": reply_markup_json,
                            }
                            async with session.post(f"{bot_api_base}/sendMessage", data=payload) as resp:
                                res_json = await resp.json()
                                sent_via_api = bool(res_json.get("ok"))
                except Exception as api_err:
                    logger.warning(f"Bot API styled post fallback triggered: {api_err}")

                if not sent_via_api:
                    if final_photo:
                        if hasattr(final_photo, "seek"):
                            final_photo.seek(0)
                        await self.telegram.app.send_photo(
                            chat_id=self.upload_channel_id,
                            photo=final_photo,
                            caption=caption,
                            reply_markup=keyboard,
                            parse_mode=enums.ParseMode.HTML,
                        )
                    else:
                        await self.telegram.app.send_message(
                            chat_id=self.upload_channel_id,
                            text=caption,
                            reply_markup=keyboard,
                            parse_mode=enums.ParseMode.HTML,
                            disable_web_page_preview=True,
                        )
                logger.info(f"◈ Published {title} to Main Channel at {format_ist_12h()} IST")

            await self.db_master.remove_from_queue(doc_id)
            return True
        except Exception as e:
            logger.error(f"Publish error: {e}", exc_info=True)
            return False
        finally:
            if banner_bio:
                try:
                    banner_bio.close()
                except Exception:
                    pass
            if temp_cover_path and temp_cover_path.exists():
                temp_cover_path.unlink(missing_ok=True)
            _trim_memory()

    # ==========================================
    # ◈ ENGINE 1: INSTANT DUMP + 12-HOUR IST PUBLISHER
    # ==========================================
    async def ist_scheduler_loop(self):
        logger.info("◈ Starting Instant Dump + 12-Hour AM/PM IST Publisher...")
        while True:
            try:
                # 1. Immediately dump any un-processed URL in the queue (PDFs go to Dump Channel right away)
                if not self.processing:
                    unprepared = await self.db_master.post_queue.find_one(
                        {"ready_to_post": {"$ne": True}},
                        sort=[("priority", -1), ("added_at", 1)],
                    )
                    if unprepared:
                        self.abort_event.clear()
                        self.active_queue_task = asyncio.create_task(self.prepare_queue_item(unprepared))
                        try:
                            await self.active_queue_task
                        except asyncio.CancelledError:
                            logger.info("◈ Instant dump stopped cleanly.")
                        finally:
                            self.active_queue_task = None
                        await asyncio.sleep(3)
                        continue

                # 2. At configured 12-hour IST slots, publish the next READY item to Main Channel
                if not await self.db_master.is_scheduler_paused():
                    ist_now = now_ist()
                    current_slot = format_ist_12h(ist_now)
                    slot_key = f"{ist_now.strftime('%Y-%m-%d')}_{current_slot}"
                    configured_slots = await self.db_master.get_post_times()
                    last_slot = await self.db_master.get_last_posted_slot()

                    if current_slot in configured_slots and slot_key != last_slot:
                        ready_item = await self.db_master.get_next_in_queue(ready_only=True)
                        if ready_item:
                            await self.db_master.set_last_posted_slot(slot_key)
                            await self.publish_ready_item(ready_item)

                await asyncio.sleep(10)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"IST Scheduler error: {e}")
                await asyncio.sleep(15)

    # ==========================================
    # ◈ ENGINE 2: ONGOING MANHWA AUTO-UPDATER (2-3 HOURS)
    # ==========================================
    async def ongoing_updater_loop(self):
        interval_secs = max(3600, int(self.Config.ONGOING_CHECK_INTERVAL_HOURS) * 3600)
        logger.info(f"◈ Ongoing Auto-Updater active (every {self.Config.ONGOING_CHECK_INTERVAL_HOURS}h)...")
        await asyncio.sleep(120)

        while True:
            try:
                if not await self.db_master.is_scheduler_paused() and not self.processing:
                    await self.resolve_dynamic_config()
                    ongoing_list = await self.db_master.get_all_ongoing_mangas()

                    for entry in ongoing_list:
                        if self.abort_event.is_set() or self.processing:
                            break
                        manga_id = entry["_id"]
                        source = entry.get("source", "mangadex")
                        title = entry.get("title", manga_id)
                        batch_id = entry.get("batch_id") or f"manga_{encode_payload(manga_id)}"

                        try:
                            api_instance = self.get_api_instance(source)
                            if hasattr(api_instance, "__aenter__"):
                                async with api_instance as api:
                                    info = await api.get_manga_info(manga_id)
                                    chapters = await api.get_manga_chapters(manga_id)
                            else:
                                info = await api_instance.get_manga_info(manga_id)
                                chapters = await api_instance.get_manga_chapters(manga_id)

                            if info and str(info.get("status", "")).strip().lower() in ("completed", "finished", "complete"):
                                await self.db_master.mark_manga_completed(manga_id)

                            if not chapters:
                                continue

                            chapters = sorted(chapters, key=_chapter_sort_key)
                            ch_ids = [ch.get("id", str(ch.get("chapter"))) for ch in chapters]
                            uploaded_set = await self.db_master.get_uploaded_chapters_bulk(ch_ids)
                            new_chapters = [ch for ch in chapters if ch.get("id", str(ch.get("chapter"))) not in uploaded_set]

                            if not new_chapters:
                                continue

                            new_mids: List[int] = []
                            for ch in new_chapters:
                                ch["manga_id"] = manga_id
                                ch["manga_title"] = title
                                ch["source"] = source
                                mid = await self.process_chapter(ch, batch_mode=True)
                                if mid:
                                    new_mids.append(mid)
                                await asyncio.sleep(2.0)

                            if new_mids:
                                latest_num = str(new_chapters[-1].get("chapter", ""))
                                await self.db_master.track_ongoing_manga(
                                    manga_id=manga_id,
                                    source=source,
                                    manga_link=entry.get("manga_link", ""),
                                    title=title,
                                    last_chapter=latest_num,
                                    status=info.get("status", "Ongoing") if info else "Ongoing",
                                    batch_id=batch_id,
                                )
                                target_upd = self.updates_channel_id or self.upload_channel_id
                                if target_upd:
                                    upd_caption = (
                                        f"<blockquote><b>{html.escape(censor_text(title))}</b></blockquote>\n\n"
                                        f"›› <b>ɴᴇᴡ ᴄʜᴀᴘᴛᴇʀ(s):</b> <i>+{len(new_mids)} (ᴜᴘ ᴛᴏ ᴄʜ {html.escape(latest_num)})</i>\n\n"
                                        f'<blockquote><a href="{self.Config.MAIN_CHANNEL_URL}">» ᴘᴏᴡᴇʀᴇᴅ ʙʏ: ᴍᴀɴʜᴡᴀ ꜰʟɪx</a></blockquote>'
                                    )
                                    await self.telegram.app.send_message(
                                        chat_id=target_upd,
                                        text=upd_caption,
                                        reply_markup=kb_main_channel_post(batch_id),
                                        parse_mode=enums.ParseMode.HTML,
                                        disable_web_page_preview=True,
                                    )
                        except Exception as e:
                            logger.warning(f"Ongoing check failed for {title}: {e}")
                            await self._send_alert(
                                f"<b>›› ✦ ᴏɴɢᴏɪɴɢ ᴄʜᴇᴄᴋ ᴇʀʀᴏʀ</b>\n\n"
                                f"<blockquote>▸ ᴛɪᴛʟᴇ : <code>{html.escape(title)}</code>\n"
                                f"▸ ᴇʀʀᴏʀ : <code>{html.escape(str(e)[:160])}</code></blockquote>"
                            )
                        await asyncio.sleep(5)

                await asyncio.sleep(interval_secs)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Ongoing updater loop error: {e}")
                await asyncio.sleep(300)

    async def run(self):
        logger.info("=" * 60)
        logger.info("REI POSTING BOT STARTED — 30-DAY DUAL-ENGINE AUTOPILOT")
        logger.info("=" * 60)

        self.state = await self.load_state()
        self.manga_cache = await self.load_cache()

        await self.db_master.create_indexes()
        await self.db_master.warm_cache()

        try:
            app = web.AppRunner(await web_server())
            await app.setup()
            await web.TCPSite(app, "0.0.0.0", self.Config.PORT).start()
            logger.info(f"Web Server started on port {self.Config.PORT}")
        except Exception:
            pass

        await self.telegram.initialize()
        self.telegram.app.bot_instance = self

        try:
            await self.db_master.refresh_admins()
            await setup_bot_commands(self.telegram.app, self.Config.USER_ID, self.db_master.ADMINS)
        except Exception:
            pass

        await self.resolve_dynamic_config()
        await self._send_alert(
            f"<b>›› ✓ ʀᴇɪ ᴀᴜᴛᴏ-ᴘᴏsᴛɪɴɢ ᴇɴɢɪɴᴇ ᴏɴʟɪɴᴇ</b>\n\n"
            f"<blockquote>▸ ɪsᴛ ᴛɪᴍᴇ : <code>{format_ist_12h()} IST</code></blockquote>"
        )

        ist_task = asyncio.create_task(self.ist_scheduler_loop())
        ongoing_task = asyncio.create_task(self.ongoing_updater_loop())

        try:
            await idle()
        except (KeyboardInterrupt, SystemExit):
            pass
        finally:
            await self.abort_active_jobs()
            for task in (ist_task, ongoing_task):
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            await self.telegram.stop()
            await self.save_state()
            await self.save_cache()
            await self.cleanup_downloads()
            logger.info("Bot stopped cleanly")


async def main():
    bot = MangaDexBot(Config)
    await bot.run()


if __name__ == "__main__":
    asyncio.run(main())