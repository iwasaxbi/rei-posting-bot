import sys
import os
# Fix for ModuleNotFoundError: Tell Python to search for modules in the current directory
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import ctypes
import html
import json
import asyncio
import shutil
import logging
import gc
import re
from pathlib import Path
from typing import Optional
from PIL import Image, ImageOps

if sys.platform.startswith('win'):
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from pyrogram import enums, idle
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton
import aiofiles
from aiohttp import web
from Plugins.web_server import web_server

from config import Config
from Plugins.downloading import Downloader
from Plugins.Sites.mangadex import MangaDexAPI
from Plugins.Sites.webcentral import WebCentralAPI
from Plugins.Sites.mangaforest import MangaForestAPI
from Plugins.Sites.mangakakalot import MangakakalotAPI
from Plugins.Sites.allmanga import AllMangaAPI
from Plugins.Sites.hentai20 import Hentai20API
from Plugins.Sites.manhwa18 import Manhwa18API
from Plugins.Sites.hentai18 import Hentai18API
from Plugins.uploading import PyrogramHandler
from Plugins.commands_menu import setup_bot_commands
from Plugins.Post_Maker import create_manga_collage, encode_payload
from Plugins.banner_gen import generate_dual_banner
from database.database import *

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger(__name__)

MAX_THUMB_BYTES = 200 * 1024  # 200 KB Telegram thumbnail cap (still used by public-post thumb fallback)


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
    clean_chap = re.sub(r'[^0-9A-Za-z._-]+', '', str(chapter_num or '0')).strip() or "0"
    clean_title = re.sub(r'\[[^\]]*\]', '', str(manga_title or 'Unknown'))
    clean_title = re.sub(r'@\S+', '', clean_title)
    clean_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '', clean_title)
    clean_title = " ".join(clean_title.split()).strip(" .-_") or "Unknown"

    prefix = f"Chapter {clean_chap} "
    max_title_len = max(20, 140 - len(prefix) - len(ext))
    clean_title = clean_title[:max_title_len].rstrip(" .-_")
    return f"{prefix}{clean_title}{ext}"


def _build_dump_caption(manga_title: str, chapter_num: str) -> str:
    """Two separate HTML blockquotes for dump-channel PDF uploads."""
    clean_chap = re.sub(r'[^0-9A-Za-z._-]+', '', str(chapter_num or '0')).strip() or "0"
    clean_title = re.sub(r'\[[^\]]*\]', '', str(manga_title or 'Unknown'))
    clean_title = re.sub(r'@\S+', '', clean_title)
    clean_title = " ".join(clean_title.split()).strip(" .-_") or "Unknown"
    safe_title = html.escape(clean_title)
    return (
        f"<blockquote>CH {clean_chap} {safe_title}</blockquote>\n"
        f"<blockquote>@ManhwaFlixHub</blockquote>"
    )


def _build_pdf_thumbnail(cover_path: Path, out_path: Path) -> Optional[Path]:
    """Resize/compress the manhwa's cover to a 320x320 JPEG (<= 200 KB) inside closed contexts.
    Kept for the public-channel post photo fallback only; NOT used for dump-channel document thumbnails."""
    if not cover_path or not cover_path.exists():
        return None

    fitted = None
    try:
        with Image.open(cover_path) as raw:
            if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                rgba = raw.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                rgba.close()
                rgb = bg
            else:
                rgb = raw.convert("RGB")

            fitted = ImageOps.fit(
                rgb,
                (320, 320),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.25),
            )
            if rgb is not raw:
                rgb.close()

            for q in (90, 82, 74, 65, 55):
                fitted.save(out_path, "JPEG", quality=q, optimize=True)
                if out_path.exists() and out_path.stat().st_size <= MAX_THUMB_BYTES:
                    break

        return out_path if out_path.exists() else None
    except Exception as e:
        logger.warning(f"Cover thumbnail generation failed, using safe fallback: {e}")
        return None
    finally:
        if fitted is not None:
            try:
                fitted.close()
            except Exception:
                pass
        _trim_memory()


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

        self.upload_channel_id = None
        self.dump_channel_id = None
        self.filename_format = Config.DEFAULT_FILENAME_FORMAT
        self.has_custom_thumbnail = False

        self.telegram = PyrogramHandler(
            Config.API_ID, Config.API_HASH, Config.BOT_TOKEN,
            self.upload_channel_id, Config.USER_ID,
            plugins=self.plugins,
            bot_instance=self
        )
        self.processing = False
        self.abort_event = asyncio.Event()
        self.active_queue_task: Optional[asyncio.Task] = None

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
        """Bot se set ki gayi channel ID ko pehle USER_ID se, warna global DB se live fetch karta hai."""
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

        self.upload_channel_id = None
        self.dump_channel_id = None

        try:
            db_channel = await self._fetch_channel_from_db(self.db_master.get_default_channel)
            if db_channel:
                self.upload_channel_id = db_channel
            if self.telegram:
                self.telegram.channel_id = self.upload_channel_id
        except Exception as e:
            logger.error(f"Channel load error: {e}")

        try:
            dump_channel = await self._fetch_channel_from_db(self.db_master.get_dump_channel)
            if dump_channel:
                self.dump_channel_id = dump_channel
            else:
                self.dump_channel_id = self.upload_channel_id
        except Exception as e:
            logger.error(f"Dump Channel load error: {e}")

        logger.info(
            f"◈ Dynamic Channels Loaded -> Update Channel: {self.upload_channel_id} | Dump Channel: {self.dump_channel_id}"
        )

        try:
            db_format = await self.db_master.get_format()
            if db_format and db_format.strip():
                self.filename_format = db_format
            else:
                self.filename_format = self.Config.DEFAULT_FILENAME_FORMAT
        except Exception:
            self.filename_format = self.Config.DEFAULT_FILENAME_FORMAT

        try:
            thumb = await self.db_master.get_thumbnail()
            self.has_custom_thumbnail = bool(thumb)
        except Exception:
            self.has_custom_thumbnail = False

    async def load_state(self) -> dict:
        if self.state_file.exists():
            try:
                async with aiofiles.open(self.state_file, 'r') as f:
                    state = json.loads(await f.read())
                    return state if "uploaded_chapters" in state else {"uploaded_chapters": []}
            except Exception:
                pass
        return {"uploaded_chapters": []}

    async def save_state(self):
        try:
            async with aiofiles.open(self.state_file, 'w') as f:
                await f.write(json.dumps(self.state, indent=2))
        except Exception:
            pass

    async def load_cache(self) -> dict:
        if self.cache_file.exists():
            try:
                async with aiofiles.open(self.cache_file, 'r') as f:
                    return json.loads(await f.read())
            except Exception:
                pass
        return {}

    async def save_cache(self):
        try:
            async with aiofiles.open(self.cache_file, 'w') as f:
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

    async def mark_chapter_uploaded(self, chapter_id: str, manga_id: str, manga_title: str, chapter_num: str, file_id: str = None, message_id: int = None):
        if self.Config.USE_DATABASE:
            try:
                await self.db_master.manga_store_data(chapter_id, manga_id, manga_title, chapter_num, file_id, message_id)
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

    def _safe_cleanup(self, chapter_dir, file_path, thumb_path, collage_path=None, cover_path=None):
        try:
            if chapter_dir and chapter_dir.exists():
                shutil.rmtree(chapter_dir, ignore_errors=True)
            if file_path and file_path.exists():
                file_path.unlink(missing_ok=True)
            if thumb_path and thumb_path.exists():
                thumb_path.unlink(missing_ok=True)
            if collage_path and collage_path.exists():
                collage_path.unlink(missing_ok=True)
            if cover_path and cover_path.exists():
                cover_path.unlink(missing_ok=True)
        except Exception:
            pass

    def get_api_instance(self, source: str):
        s_low = source.lower()
        if s_low == "webcentral": return WebCentralAPI(self.Config)
        elif s_low == "mangaforest": return MangaForestAPI(self.Config)
        elif s_low == "mangakakalot": return MangakakalotAPI(self.Config)
        elif s_low == "allmanga": return AllMangaAPI(self.Config)
        elif s_low == "hentai20": return Hentai20API(self.Config)
        elif s_low == "manhwa18": return Manhwa18API(self.Config)
        elif s_low == "hentai18": return Hentai18API(self.Config)
        else: return MangaDexAPI(self.Config)

    async def process_chapter(self, chapter: dict, batch_mode: bool = False) -> bool:
        chapter_dir = None
        file_path = None
        thumb_path = None
        collage_path = None
        cover_path = None

        try:
            if self.abort_event.is_set():
                return False

            if not batch_mode:
                await self.resolve_dynamic_config()

            manga_id = chapter.get('manga_id')
            manga_title = chapter.get('manga_title', 'Unknown')
            chapter_id = chapter.get('id')
            chapter_url = chapter.get('url', chapter.get('id'))
            chapter_num = str(chapter.get('number') or chapter.get('chapter') or '0').strip()
            chapter_title_str = chapter.get('title') or ''

            logger.info(f"\n{'='*60}\nProcessing: {manga_title} - Ch {chapter_num}\n{'='*60}")

            last_update_time = 0
            async def progress_hook(current, total, action="Processing"):
                nonlocal last_update_time
                import time
                is_complete = (current == total)
                if not is_complete and time.time() - last_update_time < 3:
                    return
                last_update_time = time.time()
                idx = 1 if action == "Uploading" else 0
                display_title = f"[{action}] {manga_title} - Ch {chapter_num}"
                await self.db_master.set_upload_state(manga_id, display_title, idx, current, total)

            source = await self.db_master.get_config('manga_source', 'mangadex')

            if manga_id not in self.manga_cache:
                api_instance = self.get_api_instance(source)
                try:
                    if hasattr(api_instance, '__aenter__'):
                        async with api_instance as api:
                            info = await api.get_manga_info(manga_id)
                    else:
                        info = await api_instance.get_manga_info(manga_id)

                    if info:
                        self.manga_cache[manga_id] = info
                        await self.save_cache()
                except Exception:
                    pass

            manga_info = self.manga_cache.get(manga_id, {'cover_url': None})
            cover_url = manga_info.get('cover_url')

            api_instance = self.get_api_instance(source)
            images = []

            images_arg = chapter_id if isinstance(api_instance, (MangaDexAPI, Hentai20API)) else chapter_url

            if hasattr(api_instance, '__aenter__'):
                async with api_instance as api:
                    images = await api.get_chapter_images(images_arg)
            else:
                images = await api_instance.get_chapter_images(images_arg)

            if self.abort_event.is_set():
                return False

            if not images or len(images) > 300:
                logger.error("Invalid chapter images")
                return False

            safe_manga_id = str(manga_id).replace('/', '_').replace(':', '_')[-20:]
            safe_chap_dir = re.sub(r'[^0-9A-Za-z._-]+', '_', chapter_num) or "0"
            chapter_dir = self.download_dir / safe_manga_id / f"ch_{safe_chap_dir}"
            source_headers = getattr(api_instance, 'headers', None)

            async with Downloader(self.Config) as downloader:
                async def dl_progress(curr, tot):
                    await progress_hook(curr, tot, "Downloading")

                if not await downloader.download_images(images, chapter_dir, dl_progress, headers=source_headers):
                    return False

                if self.abort_event.is_set():
                    return False

                try:
                    img_files = sorted(chapter_dir.glob("*.jpg"))
                    if img_files:
                        c_path = chapter_dir.parent / f"collage_{safe_chap_dir}.jpg"
                        success = await create_manga_collage([str(p) for p in img_files[:4]], str(c_path))
                        if success:
                            collage_path = c_path
                except Exception:
                    pass

                # Fetch dedicated cover for this manhwa (still used for the public-channel post photo below).
                # NOTE: no dump-channel document thumbnail is built anymore — thumb_path stays None so the
                # dump-channel upload shows Telegram's clean default document icon.
                if cover_url:
                    cover_path = chapter_dir.parent / "cover.jpg"
                    if not cover_path.exists():
                        await downloader.download_cover(cover_url, cover_path, headers=source_headers)

                file_type = await self.db_master.get_config("file_type", "pdf")
                quality = await self.db_master.get_config("image_quality")
                pdf_password = await self.db_master.get_config("pdf_password")

                banner_1_id = await self.db_master.get_config("banner_image_1")
                banner_2_id = await self.db_master.get_config("banner_image_2")

                intro_path = None
                outro_path = None

                if banner_1_id:
                    intro_path = chapter_dir.parent / "intro_banner.jpg"
                    try:
                        await self.telegram.app.download_media(banner_1_id, file_name=str(intro_path))
                    except Exception:
                        intro_path = None

                if banner_2_id:
                    outro_path = chapter_dir.parent / "outro_banner.jpg"
                    try:
                        await self.telegram.app.download_media(banner_2_id, file_name=str(outro_path))
                    except Exception:
                        outro_path = None

                watermark = await self.db_master.get_watermark()

                if self.abort_event.is_set():
                    return False

                base_file = await downloader.create_chapter_file_async(
                    chapter_dir, manga_title, chapter_num, chapter_title_str,
                    file_type, intro_path, outro_path, quality, watermark, password=pdf_password
                )

                if intro_path and intro_path.exists(): intro_path.unlink()
                if outro_path and outro_path.exists(): outro_path.unlink()

                if not base_file or self.abort_event.is_set():
                    return False

                ext = ".cbz" if file_type.lower() == "cbz" else ".pdf"
                final_name = _format_clean_pdf_filename(manga_title, chapter_num, ext)

                file_path = chapter_dir.parent / final_name
                if base_file != file_path:
                    if file_path.exists():
                        file_path.unlink(missing_ok=True)
                    base_file.rename(file_path)

                storage_caption = _build_dump_caption(manga_title, chapter_num)

                target_dump = self.dump_channel_id if self.dump_channel_id else self.upload_channel_id
                if not target_dump:
                    logger.error("No Dump or Update channel set in Bot!")
                    return False

                original_cid = self.telegram.channel_id
                self.telegram.channel_id = target_dump

                async def ul_progress(curr, tot):
                    await progress_hook(curr, tot, "Uploading")

                # Trim freed heap pages back to OS before Pyrogram buffers the upload
                _trim_memory()

                # thumb_path intentionally None here: dump-channel document keeps Telegram's default icon.
                upload_result = await self.telegram.upload_chapter(file_path, storage_caption, None, ul_progress)
                self.telegram.channel_id = original_cid

                if not upload_result:
                    return False

                file_id = upload_result["file_id"]
                message_id = upload_result["message_id"]

                if not batch_mode and not self.abort_event.is_set():
                    if collage_path and collage_path.exists():
                        post_photo = str(collage_path)
                    elif cover_path and cover_path.exists():
                        post_photo = str(cover_path)
                    else:
                        post_photo = None

                    caption = f"<blockquote><b>{html.escape(str(manga_title))}</b></blockquote>\n\n<blockquote><i>Ch {html.escape(str(chapter_num))}</i></blockquote>"
                    if self.upload_channel_id:
                        me = await self.telegram.app.get_me()
                        await self.telegram.send_post(
                            chat_id=self.upload_channel_id, caption=caption, photo_path=post_photo,
                            button_url=f"https://t.me/{me.username}?start=manga_{manga_id}",
                            channel_link=None
                        )

                logger.info("Chapter vaulted successfully!")
                await self.mark_chapter_uploaded(chapter_id, manga_id, manga_title, chapter_num, file_id, message_id)
                await self.save_state()
                return True

        except asyncio.CancelledError:
            logger.info("◈ Chapter processing cancelled cleanly by Flush/Stop.")
            raise
        except Exception as e:
            logger.error(f"Processing error: {e}")
            return False
        finally:
            await self.db_master.clear_upload_state()
            try:
                cleanup_cover = cover_path if not batch_mode else None
                await asyncio.to_thread(
                    self._safe_cleanup, chapter_dir, file_path, thumb_path, collage_path, cleanup_cover
                )
            except Exception:
                pass
            _trim_memory()

    # ==========================================
    # ◈ THE SMART SCHEDULER (QUEUE PROCESSOR)
    # ==========================================

    async def process_queue_item(self, item: dict) -> bool:
        if self.processing:
            return False

        self.processing = True
        temp_cover_path = None
        banner_bio = None
        try:
            manga_link = item.get("manga_link", "")
            banner_file_id = item.get("banner_file_id")
            doc_id = item.get("_id")
            force_rescrape = bool(item.get("force_rescrape", False))
            ch_start = item.get("ch_start")
            ch_end = item.get("ch_end")

            logger.info(f"\n{'='*60}\nProcessing from Queue: {manga_link} (rescrape={force_rescrape})\n{'='*60}")
            await self.resolve_dynamic_config()

            link_lower = manga_link.lower()
            source = "mangadex"
            manga_id = None

            if "mangadex" in link_lower:
                source = "mangadex"
                match = re.search(r"/title/([a-f0-9\-]+)", manga_link)
                if match: manga_id = match.group(1)
            elif "hentai20" in link_lower:
                source = "hentai20"
                raw_id = manga_link.rstrip('/').split('/')[-1]
                if "-chapter-" in raw_id:
                    manga_id = raw_id.split("-chapter-")[0]
                else:
                    manga_id = raw_id
            elif "mangaforest" in link_lower:
                source = "mangaforest"
                match = re.search(r"/manga/([^/]+)", manga_link)
                if match: manga_id = match.group(1)
            elif "webcentral" in link_lower:
                source = "webcentral"
                match = re.search(r"/manga/([^/]+)", manga_link)
                if match: manga_id = match.group(1)
            elif "mangakakalot" in link_lower:
                source = "mangakakalot"
                match = re.search(r"/manga/([^/]+)", manga_link)
                if match: manga_id = match.group(1)
            elif "allmanga" in link_lower:
                source = "allmanga"
                match = re.search(r"/manga/([^/]+)", manga_link)
                if match: manga_id = match.group(1)
            elif "manhwa18" in link_lower:
                source = "manhwa18"
                match = re.search(r"/manga/([^/?#]+)", manga_link)
                if match: manga_id = match.group(1)
            elif "hentai18" in link_lower:
                source = "hentai18"
                match = re.search(r"/read-hentai/([^/?#]+)", manga_link)
                if match: manga_id = match.group(1)

            if not manga_id:
                logger.error("Invalid URL format in Queue!")
                await self.db_master.remove_from_queue(doc_id)
                return False

            await self.db_master.set_config('manga_source', source)
            api_instance = self.get_api_instance(source)

            if hasattr(api_instance, '__aenter__'):
                async with api_instance as api:
                    info = await api.get_manga_info(manga_id)
                    chapters_list = await api.get_manga_chapters(manga_id)
            else:
                info = await api_instance.get_manga_info(manga_id)
                chapters_list = await api_instance.get_manga_chapters(manga_id)

            if self.abort_event.is_set():
                return False

            if not info:
                logger.error("◈ Could not fetch Manga Info from API! API returned 404 or bad link.")
                await self.db_master.remove_from_queue(doc_id)
                return False

            title = info.get('title', 'Unknown Title')
            raw_synopsis = (info.get('description') or '').strip()
            raw_genres = info.get('genres', [])
            genres = ", ".join(raw_genres) if isinstance(raw_genres, list) and raw_genres else (str(raw_genres) if raw_genres else "Uncategorized")
            status = info.get('status', 'Ongoing') or 'Ongoing'
            manga_type = info.get('type', 'Manhwa') or 'Manhwa'
            rating = info.get('rating')

            if chapters_list:
                logger.info(f"◈ Found {len(chapters_list)} chapters. Sorting mathematically...")

                def sort_key(ch):
                    try:
                        nums = re.findall(r'\d+\.?\d*', str(ch.get('chapter', '0')))
                        return float(nums[0]) if nums else 0.0
                    except Exception:
                        return 0.0

                chapters_list = sorted(chapters_list, key=sort_key)

                # Optional range filter for /rescrape <url> start-end
                if ch_start is not None or ch_end is not None:
                    lo = float(ch_start) if ch_start is not None else 0.0
                    hi = float(ch_end) if ch_end is not None else float("inf")
                    chapters_list = [ch for ch in chapters_list if lo <= sort_key(ch) <= hi]
                    logger.info(f"◈ Range filter ({lo}..{hi}) matched {len(chapters_list)} chapters.")

                all_chapter_ids = []
                for ch in chapters_list:
                    ch['manga_id'] = manga_id
                    ch['manga_title'] = title
                    if 'id' not in ch:
                        ch['id'] = ch.get('chapter_id', str(ch.get('chapter')))
                    all_chapter_ids.append(ch['id'])

                if force_rescrape:
                    uploaded_set = set()
                    logger.info("◈ Force Re-Scrape active: bypassing previously uploaded chapter filter.")
                else:
                    uploaded_set = await self.db_master.get_uploaded_chapters_bulk(all_chapter_ids)
                    if uploaded_set:
                        logger.info(f"◈ DB Bulk Engine: Skipped {len(uploaded_set)} already vaulted chapters.")

                for ch in chapters_list:
                    if self.abort_event.is_set():
                        logger.info("◈ Queue item aborted mid-loop by Flush/Stop.")
                        return False
                    if ch['id'] not in uploaded_set:
                        await self.process_chapter(ch, batch_mode=True)
                        if self.abort_event.is_set():
                            return False
                        await asyncio.sleep(2.5)
            else:
                logger.warning("◈ No chapters found to vault!")

            if self.abort_event.is_set():
                return False

            # ◈ CLEAN MAIN CHANNEL CAPTION (HTML, <= 1000 chars) ◈
            total_ch = len(chapters_list) if chapters_list else 0

            safe_title = html.escape(str(title))
            safe_type = html.escape(str(manga_type))
            safe_status = html.escape(str(status))
            safe_genres = html.escape(str(genres))

            header_block = f"<blockquote><b>{safe_title}</b></blockquote>\n\n"
            meta_lines = [f"›› <b>ᴛʏᴘᴇ:</b> {safe_type}"]
            if rating:
                meta_lines.append(f"›› <b>ʀᴀᴛɪɴɢ:</b> {html.escape(str(rating))}")
            meta_lines.append(f"›› <b>ᴄʜᴀᴘᴛᴇʀs:</b> {total_ch}")
            meta_lines.append(f"›› <b>sᴛᴀᴛᴜs:</b> {safe_status}")
            if genres and genres.lower() != "uncategorized":
                meta_lines.append(f"›› <b>ɢᴇɴʀᴇs:</b> {safe_genres}")

            meta_block = "\n".join(meta_lines) + "\n\n"
            footer_block = '\n<blockquote><a href="https://t.me/axbimanhwa">» ᴘᴏᴡᴇʀᴇᴅ ʙʏ: ᴍᴀɴʜᴡᴀ ꜰʟɪx</a></blockquote>'

            synopsis_wrapper_overhead = len("<blockquote expandable></blockquote>\n")
            max_syn_budget = max(80, 1000 - len(header_block) - len(meta_block) - len(footer_block) - synopsis_wrapper_overhead)
            clean_syn_text = raw_synopsis or "No synopsis available for this title."
            if len(clean_syn_text) > max_syn_budget:
                clean_syn_text = clean_syn_text[: max_syn_budget - 3].rstrip() + "..."
            safe_synopsis = html.escape(clean_syn_text)

            if len(safe_synopsis) > max_syn_budget:
                safe_synopsis = safe_synopsis[: max_syn_budget - 3].rstrip() + "..."

            synopsis_block = f"<blockquote expandable>{safe_synopsis}</blockquote>\n"
            caption = f"{header_block}{meta_block}{synopsis_block}{footer_block}"

            me = await self.telegram.app.get_me()
            bot_username = me.username
            encoded_id = encode_payload(manga_id)
            master_link = f"https://t.me/{bot_username}?start=manga_{encoded_id}"

            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("• CLICK HERE TO READ •", url=master_link)]
            ])

            final_photo = None
            cover_url = info.get('cover_url')

            if cover_url:
                try:
                    safe_id = re.sub(r'[^a-zA-Z0-9]', '', str(manga_id))[:20]
                    temp_cover_path = self.download_dir / f"auto_banner_{safe_id}.jpg"
                    source_headers = getattr(api_instance, 'headers', None)
                    async with Downloader(self.Config) as downloader:
                        ok = await downloader.download_cover(cover_url, temp_cover_path, headers=source_headers)
                        if ok and temp_cover_path.exists():
                            banner_bio = await generate_dual_banner(
                                str(temp_cover_path), title, genres, raw_synopsis
                            )
                            if banner_bio:
                                final_photo = banner_bio
                            else:
                                final_photo = str(temp_cover_path)
                except Exception as e:
                    logger.error(f"Auto-banner generation failed: {e}")

            if not final_photo and banner_file_id:
                final_photo = banner_file_id

            if self.upload_channel_id and not self.abort_event.is_set():
                if final_photo:
                    await self.telegram.app.send_photo(
                        chat_id=self.upload_channel_id,
                        photo=final_photo,
                        caption=caption,
                        reply_markup=keyboard,
                        parse_mode=enums.ParseMode.HTML
                    )
                else:
                    await self.telegram.app.send_message(
                        chat_id=self.upload_channel_id,
                        text=caption,
                        reply_markup=keyboard,
                        parse_mode=enums.ParseMode.HTML,
                        disable_web_page_preview=True
                    )
                logger.info(f"◈ Successfully posted {title} to Main Channel ({self.upload_channel_id})!")

            await self.db_master.remove_from_queue(doc_id)
            return True

        except asyncio.CancelledError:
            logger.info("◈ Queue item cancelled cleanly by Flush/Stop.")
            return False
        except Exception as e:
            logger.error(f"Queue processing error: {e}")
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

    async def smart_scheduler_loop(self):
        logger.info("Starting Smart Scheduler Loop...")
        while True:
            try:
                is_on = await self.db_master.get_monitoring_status()

                if is_on:
                    next_item = await self.db_master.get_next_in_queue()
                    if next_item:
                        self.abort_event.clear()
                        self.active_queue_task = asyncio.create_task(self.process_queue_item(next_item))
                        try:
                            await self.active_queue_task
                        except asyncio.CancelledError:
                            logger.info("◈ Active queue task stopped. Scheduler remains ready.")
                        finally:
                            self.active_queue_task = None
                    else:
                        logger.info("Queue is empty. Waiting for Drop & Go uploads...")
                else:
                    logger.info("Smart Auto-Post is OFF...")

                interval = await self.db_master.get_check_interval()
                if not interval:
                    interval = 300
                await asyncio.sleep(interval)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Scheduler error: {e}")
                await asyncio.sleep(60)

    async def run(self):
        logger.info("\n" + "="*60)
        logger.info("MANGADEX BOT STARTED — SMART SCHEDULER ENGINE")
        logger.info("="*60)

        self.state = await self.load_state()
        self.manga_cache = await self.load_cache()

        try:
            app = web.AppRunner(await web_server())
            await app.setup()
            await web.TCPSite(app, "0.0.0.0", self.Config.PORT).start()
            logger.info(f"Web Server started on port {self.Config.PORT}")
        except Exception:
            pass

        await self.telegram.initialize()
        # Expose bot controller on the Pyrogram client so plugin handlers can abort active jobs
        self.telegram.app.bot_instance = self

        try:
            await self.db_master.refresh_admins()
            await setup_bot_commands(self.telegram.app, self.Config.USER_ID, self.db_master.ADMINS)
        except Exception:
            pass

        await self.resolve_dynamic_config()

        try:
            await self.telegram.send_notification("<b><blockquote>◈ SYSTEM ONLINE : SCHEDULER ACTIVE</blockquote></b>")
        except Exception:
            pass

        monitor_task = asyncio.create_task(self.smart_scheduler_loop())

        try:
            await idle()
        except (KeyboardInterrupt, SystemExit):
            pass
        finally:
            await self.abort_active_jobs()
            monitor_task.cancel()
            try:
                await monitor_task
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