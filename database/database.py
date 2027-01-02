import random
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import motor.motor_asyncio
from bson import ObjectId
from pymongo import ReturnDocument

from config import Config, LOGGER

log = LOGGER(__name__)

POOL_CATEGORIES = ("START", "QUEUE", "SETTINGS")


class Database:
    def __init__(self, uri: str, db_name: str):
        self.client = motor.motor_asyncio.AsyncIOMotorClient(uri)
        self.db = self.client[db_name]

        # Core collections
        self.bot_config = self.db["bot_config"]
        self.admins_col = self.db["admins"]
        self.users_col = self.db["rei_users"]
        self.photo_pools_col = self.db["photo_pools"]

        # Manhwa pipeline & shared FileStore bridge
        self.post_queue = self.db["post_queue"]
        self.ongoing_tracker = self.db["ongoing_tracker"]
        self.manga_chapters = self.db["manga_chapters"]
        self.recent_batches = self.db["recent_batches"]  # Shared with AxbiFlixBot

        # Smart Scout Engine & Daily Soft Cap
        self.scout_candidates = self.db["scout_candidates"]
        self.scout_ignored = self.db["scout_ignored"]
        self.daily_dump_stats = self.db["daily_dump_stats"]

        # RAM caches (0ms UI reads, zero-flicker anchor tracking)
        self._admins_cache: set[int] = {Config.OWNER_ID} if Config.OWNER_ID else set()
        self._last_menu_msg_ids: Dict[int, Optional[int]] = {}
        self._photo_pools: Dict[str, List[str]] = {cat: [] for cat in POOL_CATEGORIES}
        self._last_picked_photo: Dict[str, Optional[str]] = {}

    # ==========================================
    # ◆ STARTUP: INDEXES & RAM CACHE WARMUP
    # ==========================================
    async def create_indexes(self) -> None:
        try:
            await self.post_queue.create_index([("added_at", 1)])
            await self.post_queue.create_index([("manga_link", 1)])
            await self.ongoing_tracker.create_index([("status", 1)])
            await self.manga_chapters.create_index(
                [("manga_id", 1), ("chapter_num", 1)], unique=True
            )
            await self.scout_candidates.create_index(
                [("created_at", 1)], expireAfterSeconds=7 * 86400
            )
            await self.scout_candidates.create_index([("scout_id", 1)], unique=True)
            await self.scout_ignored.create_index(
                [("skip_until", 1)], expireAfterSeconds=0
            )
            await self.scout_ignored.create_index([("url", 1)], unique=True)
        except Exception as e:
            log.warning(f"Index creation warning: {e}")

    async def warm_cache(self) -> None:
        """Loads admins, anchor menu IDs, and Random Photo Pools into RAM at startup."""
        self._admins_cache = {Config.OWNER_ID} if Config.OWNER_ID else set()
        async for doc in self.admins_col.find({}, {"_id": 1}):
            uid = doc.get("_id")
            if isinstance(uid, int):
                self._admins_cache.add(uid)

        self._last_menu_msg_ids.clear()
        async for doc in self.users_col.find({}, {"_id": 1, "last_menu_msg_id": 1}):
            uid = doc.get("_id")
            if isinstance(uid, int) and doc.get("last_menu_msg_id"):
                self._last_menu_msg_ids[uid] = doc["last_menu_msg_id"]

        self._photo_pools = {cat: [] for cat in POOL_CATEGORIES}
        self._last_picked_photo.clear()
        async for doc in self.photo_pools_col.find({}):
            cat = str(doc.get("_id", "")).upper()
            photos = doc.get("photos", [])
            if cat in self._photo_pools and isinstance(photos, list):
                self._photo_pools[cat] = [p for p in photos if isinstance(p, str) and p]

        if not self._photo_pools["START"]:
            if Config.START_BANNER_FILE_ID:
                self._photo_pools["START"] = [Config.START_BANNER_FILE_ID]
            elif Config.PICS:
                self._photo_pools["START"] = list(Config.PICS)

        log.info(
            f"RAM Cache Ready | Admins: {len(self._admins_cache)} | "
            f"Photo Pools: START={len(self._photo_pools['START'])}, "
            f"QUEUE={len(self._photo_pools['QUEUE'])}, "
            f"SETTINGS={len(self._photo_pools['SETTINGS'])}"
        )

    # ==========================================
    # ◆ STRICT ADMIN-ONLY AUTH (RAM-CACHED)
    # ==========================================
    def is_admin(self, user_id: int) -> bool:
        return int(user_id) in self._admins_cache

    def get_admins(self) -> List[int]:
        return sorted(self._admins_cache)

    async def add_admin(self, user_id: int) -> bool:
        uid = int(user_id)
        await self.admins_col.update_one(
            {"_id": uid},
            {"$set": {"_id": uid, "added_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
        self._admins_cache.add(uid)
        return True

    async def remove_admin(self, user_id: int) -> bool:
        uid = int(user_id)
        if uid == Config.OWNER_ID:
            return False
        res = await self.admins_col.delete_one({"_id": uid})
        self._admins_cache.discard(uid)
        return res.deleted_count > 0

    # ==========================================
    # ◆ ZERO-FLICKER ANCHOR MENU TRACKER
    # ==========================================
    def get_last_menu_msg_id(self, user_id: int) -> Optional[int]:
        return self._last_menu_msg_ids.get(int(user_id))

    async def set_last_menu_msg_id(self, user_id: int, msg_id: Optional[int]) -> None:
        uid = int(user_id)
        self._last_menu_msg_ids[uid] = msg_id
        await self.users_col.update_one(
            {"_id": uid},
            {"$set": {"last_menu_msg_id": msg_id}},
            upsert=True,
        )

    # ==========================================
    # ◆ RAM-CACHED RANDOM PHOTO POOL
    # ==========================================
    def get_pool_photos(self, category: str = "START") -> List[str]:
        return list(self._photo_pools.get(category.upper(), []))

    def get_pool_counts(self) -> Dict[str, int]:
        return {cat: len(self._photo_pools.get(cat, [])) for cat in POOL_CATEGORIES}

    def pick_random_photo(self, category: str = "START") -> Optional[str]:
        """0ms RAM lookup; avoids back-to-back repeats when pool has 2+ photos."""
        cat = category.upper()
        pool = self._photo_pools.get(cat) or []
        if not pool and cat != "START":
            pool = self._photo_pools.get("START") or []
        if not pool:
            return None

        last = self._last_picked_photo.get(cat)
        choices = [p for p in pool if p != last] if len(pool) > 1 else pool
        chosen = random.choice(choices)
        self._last_picked_photo[cat] = chosen
        return chosen

    async def add_pool_photo(self, category: str, file_id: str) -> int:
        cat = category.upper()
        if cat not in self._photo_pools:
            self._photo_pools[cat] = []
        if file_id not in self._photo_pools[cat]:
            self._photo_pools[cat].append(file_id)
        await self.photo_pools_col.update_one(
            {"_id": cat},
            {"$addToSet": {"photos": file_id}},
            upsert=True,
        )
        return len(self._photo_pools[cat])

    async def clear_pool_photos(self, category: str) -> None:
        cat = category.upper()
        self._photo_pools[cat] = []
        self._last_picked_photo.pop(cat, None)
        await self.photo_pools_col.update_one(
            {"_id": cat},
            {"$set": {"photos": []}},
            upsert=True,
        )

    # ==========================================
    # ◆ GENERIC CONFIG & CHANNEL SETTINGS
    # ==========================================
    async def get_config(self, key: str, default: Any = None) -> Any:
        doc = await self.bot_config.find_one({"_id": key})
        return doc.get("value", default) if doc else default

    async def set_config(self, key: str, value: Any) -> None:
        await self.bot_config.update_one(
            {"_id": key},
            {"$set": {"value": value, "updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )

    async def get_main_channel(self) -> Optional[int]:
        val = await self.get_config("main_channel_id")
        return int(val) if val else (Config.MAIN_CHANNEL_ID or None)

    async def set_main_channel(self, channel_id: Optional[int]) -> None:
        await self.set_config("main_channel_id", int(channel_id) if channel_id else None)

    async def get_updates_channel(self) -> Optional[int]:
        val = await self.get_config("updates_channel_id")
        return int(val) if val else (Config.UPDATES_CHANNEL_ID or None)

    async def set_updates_channel(self, channel_id: Optional[int]) -> None:
        await self.set_config("updates_channel_id", int(channel_id) if channel_id else None)

    async def get_db_channel(self) -> Optional[int]:
        val = await self.get_config("db_channel_id")
        return int(val) if val else (Config.DB_CHANNEL_ID or None)

    async def set_db_channel(self, channel_id: Optional[int]) -> None:
        await self.set_config("db_channel_id", int(channel_id) if channel_id else None)

    async def get_log_channel(self) -> Optional[int]:
        val = await self.get_config("log_channel_id")
        return int(val) if val else (Config.LOG_CHANNEL_ID or None)

    async def set_log_channel(self, channel_id: Optional[int]) -> None:
        await self.set_config("log_channel_id", int(channel_id) if channel_id else None)

    async def get_redirect_base_url(self) -> str:
        val = await self.get_config("redirect_base_url")
        if val is not None:
            return str(val).strip().rstrip("/")
        return Config.REDIRECT_BASE_URL

    async def set_redirect_base_url(self, url: str) -> None:
        await self.set_config("redirect_base_url", url.strip().rstrip("/"))

    async def get_post_sticker(self) -> str:
        val = await self.get_config("post_divider_sticker_id", "")
        return str(val or "").strip()

    async def set_post_sticker(self, file_id: str) -> None:
        await self.set_config("post_divider_sticker_id", str(file_id or "").strip())

    # ==========================================
    # ◆ 12-HOUR AM/PM IST SCHEDULER STATE
    # ==========================================
    async def get_post_times(self) -> List[str]:
        times = await self.get_config("ist_post_times")
        if isinstance(times, list) and times:
            return times
        return list(Config.DEFAULT_POST_TIMES)

    async def add_post_time(self, slot: str) -> List[str]:
        times = await self.get_post_times()
        if slot not in times:
            times.append(slot)
            await self.set_config("ist_post_times", times)
        return times

    async def remove_post_time(self, slot: str) -> List[str]:
        times = await self.get_post_times()
        if slot in times:
            times.remove(slot)
            await self.set_config("ist_post_times", times)
        return times

    async def is_scheduler_paused(self) -> bool:
        return bool(await self.get_config("scheduler_paused", False))

    async def set_scheduler_paused(self, paused: bool) -> None:
        await self.set_config("scheduler_paused", bool(paused))

    async def get_last_posted_slot(self) -> str:
        return str(await self.get_config("last_posted_slot", "") or "")

    async def set_last_posted_slot(self, slot_key: str) -> None:
        await self.set_config("last_posted_slot", slot_key)

    # ==========================================
    # ◆ UNIQUE MANGA ID GENERATOR (m_101, m_102...)
    # ==========================================
    async def next_manga_id(self) -> str:
        doc = await self.bot_config.find_one_and_update(
            {"_id": "manga_seq"},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        seq = doc.get("seq", 1) + 100
        return f"m_{seq}"

    # ==========================================
    # ◆ 30-DAY POST QUEUE (CUSTOM BANNER SUPPORT)
    # ==========================================
    @staticmethod
    def _canonical_key(text: str) -> str:
        """Normalizes a URL slug or title for legacy duplicate matching (preserves digits)."""
        cleaned = "".join(ch if ch.isalnum() else " " for ch in str(text or "").lower())
        tokens = [
            t for t in cleaned.split()
            if t not in ("uncensored", "censored", "raw", "eng", "manga", "manhwa")
        ]
        return "".join(tokens)

    async def is_url_in_queue(self, manga_link: str) -> bool:
        """Full-lifecycle duplicate guard across Queue, Ongoing Tracker, and Library."""
        norm = manga_link.strip().rstrip("/")
        variants = [norm, norm + "/"]
        if await self.post_queue.find_one({"manga_link": {"$in": variants}}, {"_id": 1}):
            return True
        if await self.ongoing_tracker.find_one({"manga_link": {"$in": variants}}, {"_id": 1}):
            return True

        slug = norm.rsplit("/", 1)[-1].strip().lower()
        lib_query: Dict[str, Any] = {"manga_link": {"$in": variants}}
        if slug:
            lib_query = {"$or": [{"manga_link": {"$in": variants}}, {"_id": slug}]}
        if await self.recent_batches.find_one(lib_query, {"_id": 1}):
            return True

        # Legacy fallback: match URL slug against stored titles (catches pre-update m_101/m_102 docs)
        slug_key = self._canonical_key(slug)
        if len(slug_key) >= 6:
            for col in (self.post_queue, self.ongoing_tracker, self.recent_batches):
                async for doc in col.find({}, {"title": 1}):
                    if self._canonical_key(doc.get("title", "")) == slug_key:
                        return True
        return False

    async def add_to_queue(
        self,
        manga_link: str,
        source: str,
        manga_id: str,
        title: str = "",
        manga_type: str = "Manhwa",
        chapters_count: str = "0",
        status: str = "Ongoing",
        synopsis: str = "",
        genres: Optional[List[str]] = None,
        rating: str = "N/A",
        official_cover: str = "",
        custom_banner_file_id: str = "",
        batch_id: str = "",
        start_param: str = "",
        ready_to_post: bool = False,
    ) -> str:
        res = await self.post_queue.insert_one(
            {
                "manga_id": manga_id,
                "manga_link": manga_link.strip().rstrip("/"),
                "source": source,
                "title": title,
                "manga_type": manga_type,
                "chapters_count": str(chapters_count),
                "status": status,
                "synopsis": synopsis,
                "genres": list(genres) if isinstance(genres, (list, tuple)) else [],
                "rating": str(rating or "N/A"),
                "official_cover": official_cover,
                "custom_banner_file_id": custom_banner_file_id,
                "batch_id": batch_id,
                "start_param": start_param,
                "ready_to_post": bool(ready_to_post),
                "added_at": datetime.now(timezone.utc),
            }
        )
        return str(res.inserted_id)

    async def update_queue_item(self, doc_id: str, updates: Dict[str, Any]) -> bool:
        res = await self.post_queue.update_one(
            {"_id": ObjectId(doc_id)},
            {"$set": updates},
        )
        return res.modified_count > 0

    async def set_custom_banner(self, doc_id: str, file_id: str) -> bool:
        return await self.update_queue_item(doc_id, {"custom_banner_file_id": file_id})

    async def get_queue_item(self, doc_id: str) -> Optional[Dict[str, Any]]:
        try:
            return await self.post_queue.find_one({"_id": ObjectId(doc_id)})
        except Exception:
            return None

    async def get_next_ready_in_queue(
        self, require_custom_banner: bool = False
    ) -> Optional[Dict[str, Any]]:
        query: Dict[str, Any] = {"ready_to_post": True}
        if require_custom_banner:
            query["custom_banner_file_id"] = {"$exists": True, "$ne": ""}
        return await self.post_queue.find_one(query, sort=[("added_at", 1)])

    async def get_queue_stock_stats(self) -> Dict[str, int]:
        """Returns exact queue stock breakdown for Log Channel alerts."""
        ready_with_banner = await self.post_queue.count_documents(
            {"ready_to_post": True, "custom_banner_file_id": {"$exists": True, "$ne": ""}}
        )
        ready_without_banner = await self.post_queue.count_documents(
            {
                "ready_to_post": True,
                "$or": [
                    {"custom_banner_file_id": {"$exists": False}},
                    {"custom_banner_file_id": ""},
                    {"custom_banner_file_id": None},
                ],
            }
        )
        dumping = await self.post_queue.count_documents({"ready_to_post": False})
        return {
            "ready_with_banner": ready_with_banner,
            "ready_without_banner": ready_without_banner,
            "dumping": dumping,
        }

    @staticmethod
    def _parse_ch_count(val: Any) -> int:
        digits = "".join(ch for ch in str(val or "") if ch.isdigit())
        return int(digits) if digits else 0

    async def get_next_pending_dump(
        self, heavy_threshold: int = 100, min_safe_stock: int = 2
    ) -> Optional[Dict[str, Any]]:
        """
        Stock-Aware Priority Picker:
        - If ready stock < min_safe_stock: prioritize normal (<100 ch) series first
          to protect 6:00 PM & 12:00 AM IST slots.
        - Fallback: if only heavy series exist, pick oldest heavy series (zero starvation).
        - If ready stock >= min_safe_stock: pick oldest pending item (heavy runs full).
        """
        pending = await self.post_queue.find({"ready_to_post": False}).sort("added_at", 1).to_list(length=50)
        if not pending:
            return None

        ready_stock = await self.post_queue.count_documents({"ready_to_post": True})
        if ready_stock < min_safe_stock:
            for item in pending:
                if self._parse_ch_count(item.get("chapters_count")) < heavy_threshold:
                    return item

        return pending[0]

    async def get_queue_page(
        self, page: int = 0, per_page: int = 8
    ) -> tuple[List[Dict[str, Any]], int]:
        total = await self.post_queue.count_documents({})
        cursor = (
            self.post_queue.find({})
            .sort("added_at", 1)
            .skip(page * per_page)
            .limit(per_page)
        )
        items = await cursor.to_list(length=per_page)
        return items, total

    async def get_queue_count(self) -> int:
        return await self.post_queue.count_documents({})

    async def remove_from_queue(self, doc_id: str) -> bool:
        try:
            res = await self.post_queue.delete_one({"_id": ObjectId(doc_id)})
            return res.deleted_count > 0
        except Exception:
            return False

    # ==========================================
    # ◆ DYNAMIC CHAPTER-TO-DB-MESSAGE MAPPING
    # ==========================================
    async def save_chapter_mapping(
        self,
        manga_id: str,
        chapter_num: str,
        db_channel_id: int,
        message_id: int,
    ) -> None:
        await self.manga_chapters.update_one(
            {"manga_id": manga_id, "chapter_num": str(chapter_num)},
            {
                "$set": {
                    "db_channel_id": int(db_channel_id),
                    "message_id": int(message_id),
                    "uploaded_at": datetime.now(timezone.utc),
                }
            },
            upsert=True,
        )

    async def get_manga_chapter_map(self, manga_id: str) -> Dict[str, int]:
        cursor = self.manga_chapters.find({"manga_id": manga_id})
        mapping: Dict[str, int] = {}
        async for doc in cursor:
            mapping[str(doc["chapter_num"])] = int(doc["message_id"])
        return mapping

    # ==========================================
    # ◆ SHARED FILESTORE BRIDGE (AxbiFlixBot) & LIBRARY
    # ==========================================
    async def save_filestore_batch(
        self,
        batch_id: str,
        channel_id: int,
        message_ids: List[int],
        title: str = "",
        manga_id: str = "",
        banner_photo: str = "",
        source: str = "",
    ) -> bool:
        """Writes directly to shared `recent_batches` collection read by AxbiFlixBot."""
        try:
            now = datetime.now(timezone.utc)
            set_fields: Dict[str, Any] = {
                "channel_id": int(channel_id),
                "message_ids": [int(mid) for mid in message_ids],
                "title": title,
                "manga_id": str(manga_id),
                "file_count": len(message_ids),
                "status": "posted",
                "updated_at": now,
            }
            if banner_photo:
                set_fields["banner_photo"] = banner_photo
            if source:
                set_fields["source"] = source

            await self.recent_batches.update_one(
                {"_id": str(batch_id)},
                {
                    "$set": set_fields,
                    "$setOnInsert": {"created_at": now, "timestamp": now.timestamp()},
                },
                upsert=True,
            )
            return True
        except Exception as e:
            log.error(f"save_filestore_batch error: {e}")
            return False

    async def get_library_page(
        self, page: int = 0, per_page: int = 8
    ) -> tuple[List[Dict[str, Any]], int]:
        """Returns paginated archive of all dumped/posted Manhwas (Ongoing + Completed)."""
        query = {"manga_id": {"$exists": True, "$ne": ""}}
        total = await self.recent_batches.count_documents(query)
        cursor = (
            self.recent_batches.find(query)
            .sort("updated_at", -1)
            .skip(page * per_page)
            .limit(per_page)
        )
        items = await cursor.to_list(length=per_page)
        return items, total

    async def get_library_item(self, batch_id: str) -> Optional[Dict[str, Any]]:
        return await self.recent_batches.find_one({"_id": str(batch_id)})

    async def update_library_banner(self, batch_id: str, banner_photo: str) -> bool:
        """Updates saved banner in Library and auto-syncs to Ongoing Tracker if tracked."""
        doc = await self.recent_batches.find_one({"_id": str(batch_id)})
        if not doc:
            return False

        now = datetime.now(timezone.utc)
        await self.recent_batches.update_one(
            {"_id": str(batch_id)},
            {"$set": {"banner_photo": banner_photo, "updated_at": now}},
        )

        manga_id = str(doc.get("manga_id") or "")
        if manga_id:
            await self.ongoing_tracker.update_one(
                {"_id": manga_id},
                {"$set": {"banner_photo": banner_photo, "updated_at": now}},
            )
        return True

    # ==========================================
    # ◆ ONGOING MANHWA AUTO-UPDATER TRACKER
    # ==========================================
    @staticmethod
    def is_completed_status(status: Any) -> bool:
        val = str(status or "").strip().lower()
        return val in ("completed", "finished", "complete", "ended", "end") or "completed" in val

    async def find_library_doc(self, manga_id: str) -> Optional[Dict[str, Any]]:
        """Finds the matching recent_batches doc for m_xxx or legacy cbatch2-xxx IDs."""
        mid = str(manga_id or "").strip()
        if not mid:
            return None
        candidates = [mid]
        if mid.startswith("cbatch2-"):
            stripped = mid.split("cbatch2-", 1)[1]
            if stripped:
                candidates.append(stripped)
        return await self.recent_batches.find_one(
            {"$or": [{"_id": {"$in": candidates}}, {"manga_id": {"$in": candidates}}]}
        )

    async def track_ongoing_manga(
        self,
        manga_id: str,
        source: str,
        manga_link: str,
        title: str,
        last_chapter: str,
        status: str = "Ongoing",
        batch_id: str = "",
        banner_photo: str = "",
    ) -> None:
        is_completed = self.is_completed_status(status)
        set_data: Dict[str, Any] = {
            "source": source,
            "manga_link": manga_link.strip().rstrip("/"),
            "title": title,
            "last_chapter": str(last_chapter),
            "status": "Completed" if is_completed else "Ongoing",
            "batch_id": batch_id,
            "updated_at": datetime.now(timezone.utc),
        }
        if banner_photo:
            set_data["banner_photo"] = banner_photo

        await self.ongoing_tracker.update_one(
            {"_id": str(manga_id)},
            {
                "$set": set_data,
                "$setOnInsert": {"created_at": datetime.now(timezone.utc)},
            },
            upsert=True,
        )

    async def get_all_ongoing(self) -> List[Dict[str, Any]]:
        cursor = self.ongoing_tracker.find({"status": "Ongoing"}).sort("updated_at", 1)
        return await cursor.to_list(length=None)

    async def get_ongoing_count(self) -> int:
        return await self.ongoing_tracker.count_documents({"status": "Ongoing"})

    async def mark_manga_completed(
        self, manga_id: str, final_chapter: str = ""
    ) -> bool:
        """Marks a Manhwa Completed in both ongoing_tracker and recent_batches (Library)."""
        mid = str(manga_id).strip()
        now = datetime.now(timezone.utc)

        ong_set: Dict[str, Any] = {"status": "Completed", "updated_at": now}
        if final_chapter:
            ong_set["last_chapter"] = str(final_chapter)
        res = await self.ongoing_tracker.update_one(
            {"_id": mid},
            {"$set": ong_set},
        )

        candidates = [mid]
        if mid.startswith("cbatch2-"):
            stripped = mid.split("cbatch2-", 1)[1]
            if stripped:
                candidates.append(stripped)
        lib_res = await self.recent_batches.update_many(
            {"$or": [{"_id": {"$in": candidates}}, {"manga_id": {"$in": candidates}}]},
            {"$set": {"manga_status": "Completed", "updated_at": now}},
        )
        return res.modified_count > 0 or lib_res.modified_count > 0

    async def remove_ongoing(self, manga_id: str) -> bool:
        res = await self.ongoing_tracker.delete_one({"_id": str(manga_id)})
        return res.deleted_count > 0

    # ==========================================
    # ◆ SMART SCOUT ENGINE & DAILY SOFT CAP
    # ==========================================
    @staticmethod
    def _normalize_scout_url(url: str) -> str:
        return (url or "").strip().rstrip("/").lower()

    async def is_scout_eligible(self, manga_link: str) -> bool:
        """4-layer shield: 30-day skip cooldown, active 7-day scout, Queue, Ongoing, Library."""
        norm = self._normalize_scout_url(manga_link)
        if not norm:
            return False

        now_utc = datetime.now(timezone.utc)
        if await self.scout_ignored.find_one({"url": norm, "skip_until": {"$gt": now_utc}}, {"_id": 1}):
            return False
        if await self.scout_candidates.find_one({"norm_url": norm}, {"_id": 1}):
            return False
        if await self.is_url_in_queue(manga_link):
            return False
        return True

    async def save_scout_candidate(self, data: Dict[str, Any]) -> str:
        """Saves a scouted Manhwa with a short 64-byte-safe ID (auto-expires in 7 days)."""
        scout_id = f"sc_{secrets.token_hex(3)}"
        doc = {
            "scout_id": scout_id,
            "manga_link": (data.get("manga_link") or "").strip().rstrip("/"),
            "norm_url": self._normalize_scout_url(data.get("manga_link") or ""),
            "title": (data.get("title") or "Unknown").strip(),
            "source": (data.get("source") or "unknown").strip(),
            "status": (data.get("status") or "Ongoing").strip(),
            "chapters_count": int(data.get("chapters_count") or 0),
            "est_mb": int(data.get("est_mb") or 0),
            "official_cover": (data.get("official_cover") or "").strip(),
            "official_cover_raw": (data.get("official_cover_raw") or "").strip(),
            "cover_file_id": (data.get("cover_file_id") or "").strip(),
            "synopsis": (data.get("synopsis") or "").strip(),
            "mode": (data.get("mode") or "trending").strip(),
            "state": "pending",  # pending | added | skipped
            "created_at": datetime.now(timezone.utc),
        }
        await self.scout_candidates.insert_one(doc)
        return scout_id

    async def get_scout_candidate(self, scout_id: str) -> Optional[Dict[str, Any]]:
        return await self.scout_candidates.find_one({"scout_id": str(scout_id)})

    async def set_scout_cover_file_id(self, scout_id: str, file_id: str) -> None:
        if not scout_id or not file_id:
            return
        await self.scout_candidates.update_one(
            {"scout_id": str(scout_id)},
            {"$set": {"cover_file_id": str(file_id).strip()}},
        )

    async def mark_scout_candidate_state(
        self, scout_id: str, state: str, manga_id: str = ""
    ) -> None:
        update: Dict[str, Any] = {"state": state}
        if manga_id:
            update["manga_id"] = manga_id
        await self.scout_candidates.update_one(
            {"scout_id": str(scout_id)}, {"$set": update}
        )

    async def mark_scout_ignored(
        self, manga_link: str, title: str = "", days: int = 30
    ) -> None:
        """Puts a skipped title on a 30-day cooldown (not a permanent ban)."""
        norm = self._normalize_scout_url(manga_link)
        if not norm:
            return
        skip_until = datetime.now(timezone.utc) + timedelta(days=days)
        await self.scout_ignored.update_one(
            {"url": norm},
            {
                "$set": {
                    "url": norm,
                    "title": (title or "").strip(),
                    "skip_until": skip_until,
                }
            },
            upsert=True,
        )

    @staticmethod
    def _ist_date_key() -> str:
        ist = timezone(timedelta(hours=5, minutes=30))
        return datetime.now(ist).strftime("%Y-%m-%d")

    async def get_daily_dumped_chapters(self) -> int:
        doc = await self.daily_dump_stats.find_one({"_id": self._ist_date_key()})
        return int(doc.get("chapters", 0)) if doc else 0

    async def increment_daily_dumped_chapters(self, count: int = 1) -> int:
        key = self._ist_date_key()
        doc = await self.daily_dump_stats.find_one_and_update(
            {"_id": key},
            {"$inc": {"chapters": int(count)}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(doc.get("chapters", 0)) if doc else int(count)


db = Database(Config.DB_URL, Config.DB_NAME)
