import sys
import os
# Fix for ModuleNotFoundError: Tell Python to search for modules in the current directory
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import json
import asyncio
import shutil
import logging
import gc
import re
from pathlib import Path
from datetime import datetime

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
from Plugins.uploading import PyrogramHandler
from Plugins.commands_menu import setup_bot_commands
from Plugins.Post_Maker import create_manga_collage, encode_payload  # 🌟 COLLAGE & PAYLOAD ENCODER
from database.database import *

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger(__name__)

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

    async def resolve_dynamic_config(self):
        """Load channel, format, and thumbnail settings from DB with fallbacks"""
        if not self.Config.USE_DATABASE:
            logger.info("Database disabled — using defaults")
            return

        try:
            db_channel = await self.db_master.get_default_channel()
            if db_channel:
                logger.info(f"Using DB upload channel (Main): {db_channel}")
                self.upload_channel_id = int(db_channel)
            else:
                logger.warning(f"No DB channel found. Please set 'Upload Channel' in Settings.")
                self.upload_channel_id = None
            
            if self.telegram:
                self.telegram.channel_id = self.upload_channel_id
        except Exception as e:
            logger.error(f"Channel load error: {e}")

        try:
            dump_channel = await self.db_master.get_config("dump_channel")
            if dump_channel:
                 logger.info(f"Using DB Dump Channel: {dump_channel}")
                 self.dump_channel_id = int(dump_channel)
            else:
                 logger.warning("No Dump Channel set. PDF will go to Update Channel if possible.")
                 self.dump_channel_id = self.upload_channel_id
        except Exception as e:
             logger.error(f"Dump Channel load error: {e}")

        try:
            db_format = await self.db_master.get_format()
            if db_format and db_format.strip():
                logger.info(f"Using DB filename format: {db_format}")
                self.filename_format = db_format
            else:
                logger.info("No DB format → using default")
        except Exception as e:
            logger.error(f"Format load error: {e}")
            self.filename_format = self.Config.DEFAULT_FILENAME_FORMAT

        try:
            thumb = await self.db_master.get_thumbnail()
            self.has_custom_thumbnail = bool(thumb)
            logger.info(f"Custom thumbnail in DB: {'Yes' if self.has_custom_thumbnail else 'No (using cover)'}")
        except Exception as e:
            logger.error(f"Thumbnail check error: {e}")
            self.has_custom_thumbnail = False

    async def load_state(self) -> dict:
        if self.state_file.exists():
            try:
                async with aiofiles.open(self.state_file, 'r') as f:
                    state = json.loads(await f.read())
                    return state if "uploaded_chapters" in state else {"uploaded_chapters": []}
            except Exception as e:
                logger.error(f"State load failed: {e}")
        return {"uploaded_chapters": []}

    async def save_state(self):
        try:
            async with aiofiles.open(self.state_file, 'w') as f:
                await f.write(json.dumps(self.state, indent=2))
        except Exception as e:
            logger.error(f"State save failed: {e}")

    async def load_cache(self) -> dict:
        if self.cache_file.exists():
            try:
                async with aiofiles.open(self.cache_file, 'r') as f:
                    return json.loads(await f.read())
            except Exception as e:
                logger.error(f"Cache load failed: {e}")
        return {}

    async def save_cache(self):
        try:
            async with aiofiles.open(self.cache_file, 'w') as f:
                await f.write(json.dumps(self.manga_cache, indent=2))
        except Exception as e:
            logger.error(f"Cache save failed: {e}")

    async def is_chapter_uploaded(self, chapter_id: str) -> bool:
        if self.Config.USE_DATABASE:
            try:
                return await self.db_master.is_chapter_uploaded(chapter_id)
            except Exception as e:
                logger.error(f"DB check failed → fallback: {e}")
        return chapter_id in self.state["uploaded_chapters"]

    async def mark_chapter_uploaded(self, chapter_id: str, manga_id: str, manga_title: str, chapter_num: str, file_id: str = None, message_id: int = None):
        if self.Config.USE_DATABASE:
            try:
                await self.db_master.manga_store_data(chapter_id, manga_id, manga_title, chapter_num, file_id, message_id)
            except Exception as e:
                logger.error(f"DB store failed → fallback: {e}")
        if chapter_id not in self.state["uploaded_chapters"]:
            self.state["uploaded_chapters"].append(chapter_id)

    def cleanup_old_records(self):
        if len(self.state["uploaded_chapters"]) > 500:
            self.state["uploaded_chapters"] = self.state["uploaded_chapters"][-500:]
            logger.info("Cleaned old JSON records")

    async def cleanup_downloads(self):
        try:
            if self.download_dir.exists():
                await asyncio.to_thread(shutil.rmtree, self.download_dir, ignore_errors=True)
                self.download_dir.mkdir(exist_ok=True)
                gc.collect()
        except Exception as e:
            logger.error(f"Cleanup failed: {e}")

    def _safe_cleanup(self, chapter_dir, file_path, thumb_path, collage_path=None):
        try:
            if chapter_dir and chapter_dir.exists():
                shutil.rmtree(chapter_dir, ignore_errors=True)
            if file_path and file_path.exists():
                file_path.unlink(missing_ok=True)
            if thumb_path and thumb_path.exists():
                thumb_path.unlink(missing_ok=True)
            if collage_path and collage_path.exists():
                collage_path.unlink(missing_ok=True)
        except Exception as e:
            logger.error(f"Safe cleanup failed: {e}")

    def get_api_instance(self, source: str):
        s_low = source.lower()
        if s_low == "webcentral":
            return WebCentralAPI(self.Config)
        elif s_low == "mangaforest":
             return MangaForestAPI(self.Config)
        elif s_low == "mangakakalot":
             return MangakakalotAPI(self.Config)
        elif s_low == "allmanga":
             return AllMangaAPI(self.Config)
        else:
             return MangaDexAPI(self.Config)

    async def process_chapter(self, chapter: dict) -> bool:
        chapter_dir = None
        file_path = None
        thumb_path = None
        collage_path = None

        try:
            manga_id = chapter['manga_id']
            manga_title = chapter['manga_title']
            chapter_id = chapter['id']
            chapter_url = chapter.get('url', chapter['id']) 
            
            chapter_num = chapter.get('number') or chapter.get('chapter') or '0'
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
                await self.db_master.set_upload_state(
                    manga_id, display_title, idx, current, total
                )

            if await self.is_chapter_uploaded(chapter_id):
                logger.info("Already uploaded")
                return False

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
                except Exception as e:
                    logger.warning(f"Failed to fetch manga info: {e}")

            manga_info = self.manga_cache.get(manga_id, {'cover_url': None})
            cover_url = manga_info.get('cover_url')

            api_instance = self.get_api_instance(source)
            images = []
            
            images_arg = chapter_id if isinstance(api_instance, MangaDexAPI) else chapter_url
            if hasattr(api_instance, '__aenter__'):
                async with api_instance as api:
                    images = await api.get_chapter_images(images_arg)
            else:
                images = await api_instance.get_chapter_images(images_arg)

            if not images or len(images) > 200:
                logger.error("Invalid chapter images")
                return False

            safe_manga_id = str(manga_id).replace('/', '_').replace(':', '_')[-20:]
            chapter_dir = self.download_dir / safe_manga_id / f"ch_{chapter_num}"
            source_headers = getattr(api_instance, 'headers', None)

            async with Downloader(self.Config) as downloader:
                async def dl_progress(curr, tot):
                    await progress_hook(curr, tot, "Downloading")

                if not await downloader.download_images(images, chapter_dir, dl_progress, headers=source_headers):
                    return False

                # 🌟 HD COLLAGE MAKER INTEGRATION 🌟
                try:
                    img_files = sorted(chapter_dir.glob("*.jpg"))
                    if img_files:
                        logger.info("Generating Premium HD Collage Banner...")
                        c_path = chapter_dir.parent / f"collage_{chapter_num}.jpg"
                        success = await create_manga_collage([str(p) for p in img_files[:4]], str(c_path))
                        if success:
                            collage_path = c_path
                            logger.info("HD Collage Generated Successfully!")
                except Exception as e:
                    logger.error(f"Error generating collage: {e}")

                cover_path = chapter_dir.parent / "cover.jpg" if cover_url else None
                if cover_url:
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
                    except Exception as e:
                        logger.error(f"Failed to download intro banner: {e}")
                        intro_path = None

                if banner_2_id:
                    outro_path = chapter_dir.parent / "outro_banner.jpg"
                    try:
                         await self.telegram.app.download_media(banner_2_id, file_name=str(outro_path))
                    except Exception as e:
                         logger.error(f"Failed to download outro banner: {e}")
                         outro_path = None
                
                watermark = await self.db_master.get_watermark()

                base_file = await asyncio.to_thread(
                    downloader.create_chapter_file, 
                    chapter_dir, 
                    manga_title, 
                    chapter_num, 
                    chapter_title_str,
                    file_type,
                    intro_path,
                    outro_path,
                    quality,
                    watermark,
                    password=pdf_password
                )
                
                if intro_path and intro_path.exists(): intro_path.unlink()
                if outro_path and outro_path.exists(): outro_path.unlink()
                
                if not base_file:
                    return False

                safe_manga = "".join(c for c in manga_title if c.isalnum() or c in " -_[]")
                safe_chap = chapter_num.replace('.', '-')
                try:
                    final_name = self.filename_format.format(
                        manga_name=safe_manga,
                        chapter=safe_chap,
                        chapter_title=chapter_title_str.strip()
                    )
                except KeyError:
                    final_name = f"{safe_manga} [Ch-{safe_chap}]"

                final_name = "".join(c for c in final_name if c.isalnum() or c in " -_[]()")[:150].strip()
                ext = ".cbz" if file_type.lower() == "cbz" else ".pdf"
                if not final_name.lower().endswith(ext):
                    final_name += ext
                    
                file_path = chapter_dir.parent / final_name
                if base_file != file_path:
                    base_file.rename(file_path)

                thumb_path = cover_path if cover_path and cover_path.exists() else None

                channel_sticker = await self.db_master.get_config("channel_stickers")
                update_sticker = await self.db_master.get_config("update_sticker")

                if channel_sticker:
                    try:
                        await self.telegram.send_sticker(self.upload_channel_id, channel_sticker)
                    except Exception as e:
                         logger.error(f"Failed to send Channel Sticker: {e}")

                if update_sticker:
                    try:
                         await self.telegram.send_sticker(self.upload_channel_id, update_sticker)
                    except Exception as e:
                         logger.error(f"Failed to send Update Sticker: {e}")

                storage_caption = f"{final_name}\n{manga_title} - Ch {chapter_num}"
                target_dump = self.dump_channel_id if self.dump_channel_id else self.upload_channel_id
                
                if not target_dump:
                     logger.error("No Dump or Upload Channel configured for file storage!")
                     return False
                     
                original_cid = self.telegram.channel_id
                self.telegram.channel_id = target_dump

                async def ul_progress(curr, tot):
                     await progress_hook(curr, tot, "Uploading")
                
                upload_result = await self.telegram.upload_chapter(file_path, storage_caption, thumb_path, ul_progress)
                self.telegram.channel_id = original_cid 
                
                if not upload_result:
                    logger.error("Failed to upload to storage")
                    return False

                # Extracting database bridge info
                file_id = upload_result["file_id"]
                message_id = upload_result["message_id"]

                FILE_STORE_BOT = getattr(self.Config, 'FILE_STORE_BOT_USERNAME', 'Tera_FileStore_Bot')
                deep_link = f"https://t.me/{FILE_STORE_BOT}?start=msg_{message_id}"

                import html
                clean_title = html.escape(manga_title)
                clean_chapter = html.escape(f"Ch {chapter_num}")
                clean_chap_title = html.escape(chapter_title_str) if chapter_title_str else ""
                clean_group = html.escape(chapter.get('group', 'Unknown'))

                caption = (
                    f"<blockquote><b>{clean_title}</b></blockquote>\n\n"
                    f"<blockquote><i>{clean_chapter}</i>"
                )
                if clean_chap_title:
                    caption += f"\n{clean_chap_title}"
                caption += (
                    f"\n{clean_group}\n"
                    f"English</blockquote>\n\n"
                    f"@seishiro_atanime"
                )

                if collage_path and collage_path.exists():
                    post_photo = str(collage_path)
                else:
                    post_photo = str(thumb_path) if thumb_path else None
                    
                channel_link = "https://t.me/about_zani/195"

                success = False
                if self.upload_channel_id:
                     success = await self.telegram.send_post(
                        chat_id=self.upload_channel_id,
                        caption=caption,
                        photo_path=post_photo,
                        button_url=deep_link,
                        channel_link=channel_link
                    )
                
                try:
                     auto_channels = await self.db_master.get_auto_update_channels() 
                     if auto_channels:
                         for ch in auto_channels:
                             cid = ch.get('id')
                             if cid and cid != self.upload_channel_id:
                                  try:
                                      await self.telegram.send_post(
                                            chat_id=cid,
                                            caption=caption,
                                            photo_path=post_photo,
                                            button_url=deep_link,
                                            channel_link=channel_link
                                      )
                                  except Exception as e:
                                        logger.warning(f"Failed to post to Auto Channel {cid}: {e}")
                except Exception as e:
                     logger.error(f"Auto Update broadcast error: {e}")

                if not success and not self.upload_channel_id:
                    logger.info("No Main Update Channel set, but Dump upload successful.")
                    await self.mark_chapter_uploaded(chapter_id, manga_id, manga_title, chapter_num, file_id, message_id)
                    await self.save_state()
                    return True
                
                if not success:
                    return False

                logger.info("Chapter posted successfully!")
                await self.mark_chapter_uploaded(chapter_id, manga_id, manga_title, chapter_num, file_id, message_id)
                await self.save_state()
                await self.telegram.send_notification(f"Posted: {manga_title} - Ch {chapter_num}")
                return True

        except Exception as e:
            logger.error(f"Processing error: {e}")
            return False
        finally:
            await self.db_master.clear_upload_state()
            try:
                await asyncio.to_thread(self._safe_cleanup, chapter_dir, file_path, thumb_path, collage_path)
            except Exception as e:
                logger.error(f"Final cleanup error: {e}")

    # ==========================================
    # ◈ THE SMART SCHEDULER (QUEUE PROCESSOR)
    # ==========================================
    
    async def process_queue_item(self, item: dict) -> bool:
        """Processes a single item from the Drop & Go queue."""
        if self.processing:
            return False
            
        self.processing = True
        try:
            manga_link = item.get("manga_link", "")
            banner_file_id = item.get("banner_file_id")
            doc_id = item.get("_id")
            
            logger.info(f"\n{'='*60}\nProcessing from Queue: {manga_link}\n{'='*60}")
            await self.resolve_dynamic_config()

            # 1. Extract Manga ID (Supports mangadex.org/title/uuid)
            match = re.search(r"/title/([a-f0-9\-]+)", manga_link)
            if not match:
                logger.error("❌ Invalid MangaDex link format in Queue!")
                await self.db_master.remove_from_queue(doc_id)
                return False
                
            manga_id = match.group(1)
            
            # 2. API Auto-Fetch (Title, Synopsis, Genres)
            source = await self.db_master.get_config('manga_source', 'mangadex')
            api_instance = self.get_api_instance(source)
            
            if hasattr(api_instance, '__aenter__'):
                async with api_instance as api:
                    info = await api.get_manga_info(manga_id)
            else:
                info = await api_instance.get_manga_info(manga_id)
                
            if not info:
                logger.error("❌ Could not fetch Manga Info from API!")
                return False

            title = info.get('title', 'Unknown Title')
            # Synopsis ko thoda chota karenge taaki Telegram post limit cross na ho
            synopsis = info.get('description', '')[:350] + "..." 
            genres = ", ".join(info.get('genres', []))
            status = info.get('status', 'Ongoing')

            # 3. Premium UI Decoration (Your Theme)
            caption = (
                f"<blockquote><b>✦ {title} ✦</b></blockquote>\n\n"
                f"<blockquote><b>◈ Genres:</b> <i>{genres}</i>\n"
                f"<b>◈ Status:</b> <i>{status}</i>\n\n"
                f"<b>◈ Synopsis:</b> <i>{synopsis}</i></blockquote>\n\n"
                f"<blockquote>✦ ›› <b>READ ALL CHAPTERS BELOW</b> 👇 ❞</blockquote>"
            )

            # 4. Master Link Generation (The FileStore Magic)
            me = await self.telegram.app.get_me()
            bot_username = me.username
            
            # Shortlink logic for unique payload
            encoded_id = encode_payload(manga_id) 
            master_link = f"https://t.me/{bot_username}?start=manga_{encoded_id}"

            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("📥 DOWNLOAD / READ CHAPTERS", url=master_link)]
            ])

            # 5. Post to Target Channel
            if self.upload_channel_id:
                await self.telegram.app.send_photo(
                    chat_id=self.upload_channel_id,
                    photo=banner_file_id,
                    caption=caption,
                    reply_markup=keyboard,
                    parse_mode=enums.ParseMode.HTML
                )
                logger.info(f"✅ Successfully posted {title} to Main Channel!")
            else:
                logger.warning("⚠️ No Upload Channel set in database!")

            # Safely remove from queue after posting
            await self.db_master.remove_from_queue(doc_id)
            return True

        except Exception as e:
            logger.error(f"Queue processing error: {e}")
            return False
        finally:
            self.processing = False
            await self.cleanup_downloads()

    async def smart_scheduler_loop(self):
        """The New Engine: Only posts from your custom Queue at fixed intervals."""
        logger.info("Starting Smart Scheduler Loop...")
        while True:
            try:
                is_on = await self.db_master.get_monitoring_status()
                
                if is_on:
                    # Queue se next item uthao
                    next_item = await self.db_master.get_next_in_queue()
                    
                    if next_item:
                        logger.info("Found item in Queue. Starting upload...")
                        await self.process_queue_item(next_item)
                    else:
                        logger.info("Queue is empty. Waiting for Drop & Go uploads...")
                else:
                    logger.info("Smart Auto-Post is OFF...")
                
                # Check interval (Settings me jo set kiya hai, e.g., 60 mins)
                interval = await self.db_master.get_check_interval()
                if not interval: interval = 300
                
                await asyncio.sleep(interval)
                
            except asyncio.CancelledError:
                logger.info("Smart Scheduler cancelled")
                break
            except Exception as e:
                logger.error(f"Scheduler error: {e}")
                await asyncio.sleep(60)

    async def run(self):
        logger.info("\n" + "="*60)
        logger.info("MANGADEX BOT STARTED — FULL DYNAMIC CONFIG")
        logger.info("="*60)

        self.state = await self.load_state()
        self.manga_cache = await self.load_cache()

        await self.telegram.initialize()
        
        try:
            await self.db_master.refresh_admins()
            logger.info(f"Loaded {len(self.db_master.ADMINS)} admins from DB")
        except Exception as e:
            logger.error(f"Failed to load admins: {e}")

        try:
            await setup_bot_commands(self.telegram.app, self.Config.USER_ID, self.db_master.ADMINS)
        except Exception as e:
            logger.error(f"Failed to set command menu: {e}")

        await self.resolve_dynamic_config()
        
        if self.upload_channel_id:
            try:
                db_channel = await self.telegram.app.get_chat(self.upload_channel_id)
                self.db_channel = db_channel
                logger.info(f"Connected to DB Channel: {db_channel.title}")
            except Exception as e:
                logger.warning(f"DB Channel Check Failed on {self.upload_channel_id}: {e}")
        else:
            logger.warning("No Upload/Dump Channel Configured!")
        
        try:
            app = web.AppRunner(await web_server())
            await app.setup()
            await web.TCPSite(app, "0.0.0.0", self.Config.PORT).start()
            logger.info(f"Web Server started on port {self.Config.PORT}")
        except Exception as e:
            logger.error(f"Web Server failed to start: {e}")

        try:
            await self.telegram.send_notification("<b><blockquote>🤖 IM ALIVE BOSS</blockquote></b>")
        except:
            pass
            
        logger.info(f"Upload Channel: {self.upload_channel_id}")
        logger.info(f"Filename Format: {self.filename_format}")
        logger.info(f"Custom Thumbnail: {'Enabled' if self.has_custom_thumbnail else 'Disabled'}")
        logger.info("="*60 + "\n")

        monitor_task = asyncio.create_task(self.smart_scheduler_loop())
        
        try:
            await idle()
        except (KeyboardInterrupt, SystemExit):
            logger.info("\nStopping bot...")
        finally:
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