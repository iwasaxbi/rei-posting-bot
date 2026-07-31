import asyncio
import re
import logging
import gc
import shutil

# Configure logger
logger = logging.getLogger(__name__)

class MangaBot:
    def __init__(self, db_master, bot_client):
        """
        Initialize the MangaBot with Database and Telegram Client.
        """
        self.db_master = db_master
        self.bot = bot_client
        logger.info("◈ MangaBot Engine Initialized Successfully ◈")

    def get_api_instance(self, url, source_name=None):
        """
        Dynamic Source Routing: Route the URL to the correct scraper API.
        (Dummy implementation - replace with your actual router logic)
        """
        # Example: return MangaDexAPI() or WebCentralAPI() based on URL
        pass

    async def process_chapter(self, chapter_data, batch_mode=False):
        """
        Process, download, package (PDF/CBZ), and upload a single chapter.
        """
        logger.info(f"◈ Processing Chapter: {chapter_data.get('chapter')} | ID: {chapter_data.get('id')}")
        # Insert your PDF/CBZ creation and Telegram upload logic here
        pass

    async def process_queue_item(self, url, source_name=None):
        """
        Main pipeline to process a Manga URL from the queue.
        """
        logger.info(f"\n=========================================\n◈ Processing Queue Item: {url}\n=========================================")
        
        try:
            # 1. INITIALIZATION & METADATA FETCHING
            api = self.get_api_instance(url, source_name)
            if not api:
                logger.error(f"◈ Failed to route URL to a valid scraper API: {url}")
                return

            manga_id = api.extract_manga_id(url)
            title, cover_url, description = await api.get_manga_info(manga_id)
            chapters_list = await api.get_chapters_list(manga_id)

            logger.info(f"◈ Manga: {title} | ID: {manga_id}")

            # =================================================================
            # 2. THE SMART SEQUENTIAL VAULTING (Fix for Reverse Counting & DB Load)
            # =================================================================
            if chapters_list:
                logger.info(f"◈ Found {len(chapters_list)} chapters. Sorting mathematically...")
                
                def sort_key(ch):
                    try:
                        nums = re.findall(r'\d+\.?\d*', str(ch.get('chapter', '0')))
                        return float(nums[0]) if nums else 0.0
                    except:
                        return 0.0
                        
                chapters_list = sorted(chapters_list, key=sort_key)
                
                # ◈ BULK QUERY SYSTEM PREP ◈
                all_chapter_ids = []
                for ch in chapters_list:
                    ch['manga_id'] = manga_id
                    ch['manga_title'] = title
                    if 'id' not in ch:
                        ch['id'] = ch.get('chapter_id', str(ch.get('chapter')))
                    all_chapter_ids.append(ch['id'])

                # Send 1 single query instead of 100!
                uploaded_set = await self.db_master.get_uploaded_chapters_bulk(all_chapter_ids)
                
                skipped_count = len(uploaded_set)
                if skipped_count > 0:
                    logger.info(f"◈ DB Bulk Engine: Skipped {skipped_count} already vaulted chapters.")
                
                for ch in chapters_list:
                    # O(1) Instant lookup
                    if ch['id'] not in uploaded_set:
                        await self.process_chapter(ch, batch_mode=True)
                        await asyncio.sleep(2.5) # FloodWait Safety Buffer
            else:
                logger.warning("◈ No chapters found to vault!")
            # =================================================================

        except Exception as e:
            logger.error(f"◈ Critical Error processing queue item {url}: {e}")
            
        finally:
            # Memory and Storage Management
            self.cleanup_downloads()

    def cleanup_downloads(self):
        """
        Free up RAM and Storage after processing.
        """
        logger.info("◈ Running Cleanup: Clearing RAM and temporary storage...")
        gc.collect()
        # shutil.rmtree('./temp_downloads', ignore_errors=True) # Uncomment to clear local temp files

    async def smart_scheduler_loop(self):
        """
        Autonomous background worker polling the database queue.
        """
        logger.info("◈ Smart Scheduler Loop Started ◈")
        while True:
            try:
                # Fetch next item from database queue
                # queue_item = await self.db_master.get_next_queue_item()
                queue_item = None # Placeholder
                
                if queue_item:
                    await self.process_queue_item(queue_item['url'], queue_item.get('source'))
                else:
                    await asyncio.sleep(10) # Wait before checking the queue again
            except Exception as e:
                logger.error(f"◈ Scheduler Error: {e}")
                await asyncio.sleep(5)

# Example Usage Block (For running the bot directly)
if __name__ == "__main__":
    # Dummy DB and Bot client imports would go here
    # db_master = DatabaseMaster()
    # bot_client = TelegramClient(...)
    # bot = MangaBot(db_master, bot_client)
    # asyncio.run(bot.smart_scheduler_loop())
    pass