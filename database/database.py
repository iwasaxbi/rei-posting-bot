import logging
import random
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

import motor.motor_asyncio
from config import Config

logging.basicConfig(level=logging.INFO)


class Master:
    def __init__(self, DB_URL, DB_NAME):
        self.dbclient = motor.motor_asyncio.AsyncIOMotorClient(DB_URL)
        self.database = self.dbclient[DB_NAME]

        # Core collections
        self.user_data = self.database["users"]
        self.channel_data = self.database["channels"]
        self.admins_data = self.database["admins"]
        self.ban_data = self.database["ban_data"]
        self.fsub_data = self.database["fsub"]
        self.rqst_fsub_data = self.database["request_forcesub"]
        self.rqst_fsub_Channel_data = self.database["request_forcesub_channel"]
        self.rename_format = self.database["rename_format"]
        self.thumb_data = self.database["thumb_data"]
        self.upload_data = self.database["upload_data"]
        self.manga_chapters = self.database["manga_chapters"]
        self.caption_format = self.database["caption_format"]
        self.del_timer_data = self.database["del_timer_data"]
        self.interval_time = self.database["interval_time"]
        self.manga_cache = self.database["manga_cache"]
        self.temp_cache = self.database["temp_cache"]

        # 30-Day Autopilot, Ongoing Tracker, Photo Pools & Shared FileStore Bridge
        self.post_queue = self.database["post_queue"]
        self.ongoing_tracker = self.database["ongoing_tracker"]
        self.photo_pools_col = self.database["photo_pools"]
        self.recent_batches = self.database["recent_batches"]
        self.bot_config = self.database["bot_config"]
        self.col = self.user_data

        # In-Memory RAM Caches (Zero-Flicker & 0ms Photo Pool)
        self.ADMINS: List[int] = []
        self._admins_cache: set[int] = {Config.USER_ID} if Config.USER_ID else set()
        self._last_menu_msg_ids: dict[int, Optional[int]] = {}
        self._photo_pools: dict[str, list[str]] = {
            "START": [],
            "SETTINGS": [],
            "FSUB": [],
        }
        self._last_picked_photo: dict[str, Optional[str]] = {}
        self._cache_ready: bool = False

    # ==========================================
    # ◈ STARTUP: INDEXES & RAM CACHE WARMUP
    # ==========================================
    async def create_indexes(self):
        try:
            await self.post_queue.create_index([("priority", -1), ("added_at", 1)])
            await self.post_queue.create_index([("manga_link", 1)])
            await self.ongoing_tracker.create_index([("status", 1)])
            await self.manga_chapters.create_index([("manga_id", 1)])
        except Exception as e:
            logging.warning(f"Index creation warning: {e}")

    async def warm_cache(self):
        """Loads admins, anchor menu IDs, and Random Photo Pools into RAM at startup."""
        self._admins_cache = {Config.USER_ID} if Config.USER_ID else set()
        self._last_menu_msg_ids.clear()

        async for doc in self.admins_data.find({}, {"_id": 1}):
            uid = doc.get("_id")
            if isinstance(uid, int):
                self._admins_cache.add(uid)
        self.ADMINS = sorted(self._admins_cache)

        async for user in self.user_data.find({}, {"_id": 1, "last_menu_msg_id": 1}):
            uid = user.get("_id")
            if isinstance(uid, int) and user.get("last_menu_msg_id"):
                self._last_menu_msg_ids[uid] = user.get("last_menu_msg_id")

        self._photo_pools = {"START": [], "SETTINGS": [], "FSUB": []}
        self._last_picked_photo.clear()
        async for doc in self.photo_pools_col.find({}):
            cat = str(doc.get("_id", "")).upper()
            photos = doc.get("photos", [])
            if cat in self._photo_pools and isinstance(photos, list):
                self._photo_pools[cat] = [p for p in photos if isinstance(p, str) and p]

        if not self._photo_pools["START"]:
            if getattr(Config, "START_BANNER_FILE_ID", ""):
                self._photo_pools["START"] = [Config.START_BANNER_FILE_ID]
            elif getattr(Config, "PICS", None):
                self._photo_pools["START"] = list(Config.PICS)

        self._cache_ready = True
        logging.info(
            f"RAM Cache Ready | Admins: {len(self._admins_cache)} | "
            f"Pools: START={len(self._photo_pools['START'])}, "
            f"SETTINGS={len(self._photo_pools['SETTINGS'])}"
        )

    # ==========================================
    # ◈ RAM-CACHED RANDOM PHOTO POOL (CRON BOT PORT)
    # ==========================================
    def get_pool_photos(self, category: str) -> list[str]:
        return list(self._photo_pools.get(category.upper(), []))

    def get_pool_counts(self) -> dict[str, int]:
        return {
            "START": len(self._photo_pools.get("START", [])),
            "SETTINGS": len(self._photo_pools.get("SETTINGS", [])),
            "FSUB": len(self._photo_pools.get("FSUB", [])),
        }

    def pick_random_photo(self, category: str) -> Optional[str]:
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
    # ◈ ZERO-FLICKER ANCHOR MENU CACHE
    # ==========================================
    def get_last_menu_msg_id(self, user_id: int) -> Optional[int]:
        return self._last_menu_msg_ids.get(int(user_id))

    async def set_last_menu_msg_id(self, user_id: int, msg_id: Optional[int]):
        uid = int(user_id)
        self._last_menu_msg_ids[uid] = msg_id
        await self.user_data.update_one(
            {"_id": uid},
            {"$set": {"last_menu_msg_id": msg_id}},
            upsert=True,
        )

    # ==========================================
    # ◈ USERS & ADMINS
    # ==========================================
    def new_user(self, id, username=None):
        return dict(
            _id=int(id),
            username=username.lower() if username else None,
            join_date=date.today().isoformat(),
            credits=0,
            last_menu_msg_id=None,
            ban_status=dict(
                is_banned=False,
                ban_duration=0,
                banned_on=date.max.isoformat(),
                ban_reason="",
            ),
        )

    async def add_user(self, b, m):
        u = getattr(m, "from_user", None)
        if not u:
            return
        user_id = int(u.id)
        username = u.username.lower() if u.username else None
        user_doc = self.new_user(user_id, username)
        user_doc.pop("_id", None)
        user_doc.pop("username", None)
        try:
            res = await self.user_data.update_one(
                {"_id": user_id},
                {
                    "$setOnInsert": user_doc,
                    "$set": {"username": username},
                },
                upsert=True,
            )
            if res.upserted_id is not None:
                logging.info(f"New user added: {user_id}")
        except Exception as e:
            logging.error(f"Error adding user {user_id}: {e}")

    async def is_user_exist(self, id):
        try:
            user = await self.user_data.find_one({"_id": int(id)}, {"_id": 1})
            return bool(user)
        except Exception:
            return False

    async def get_all_users(self):
        cursor = self.user_data.find({}, {"_id": 1})
        users = await cursor.to_list(length=None)
        valid_ids = []
        for user in users:
            uid = user.get("_id")
            if isinstance(uid, int):
                valid_ids.append(uid)
            elif isinstance(uid, str) and uid.isdigit():
                valid_ids.append(int(uid))
        return valid_ids

    async def total_users_count(self):
        return await self.user_data.count_documents({})

    async def delete_user(self, user_id):
        await self.user_data.delete_one({"_id": int(user_id)})

    def is_admin_sync(self, user_id: int) -> bool:
        uid = int(user_id)
        return uid == Config.USER_ID or uid in self._admins_cache

    async def is_admin(self, user_id: int) -> bool:
        uid = int(user_id)
        if uid == Config.USER_ID or uid in self._admins_cache:
            return True
        found = bool(await self.admins_data.find_one({"_id": uid}, {"_id": 1}))
        if found:
            self._admins_cache.add(uid)
        return found

    async def add_admin(self, user_id: int) -> bool:
        try:
            uid = int(user_id)
            await self.admins_data.update_one(
                {"_id": uid},
                {"$set": {"_id": uid, "added_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            self._admins_cache.add(uid)
            self.ADMINS = sorted(self._admins_cache)
            return True
        except Exception:
            return False

    async def remove_admin(self, user_id: int) -> bool:
        uid = int(user_id)
        if uid == Config.USER_ID:
            return False
        result = await self.admins_data.delete_one({"_id": uid})
        self._admins_cache.discard(uid)
        self.ADMINS = sorted(self._admins_cache)
        return result.deleted_count > 0

    async def list_admins(self) -> list:
        admins = await self.admins_data.find({}, {"_id": 1}).to_list(None)
        self._admins_cache = {Config.USER_ID} if Config.USER_ID else set()
        for a in admins:
            if isinstance(a.get("_id"), int):
                self._admins_cache.add(a["_id"])
        self.ADMINS = sorted(self._admins_cache)
        return self.ADMINS

    async def get_admins(self) -> list:
        if not self._cache_ready and not self.ADMINS:
            await self.list_admins()
        return sorted(self._admins_cache)

    async def refresh_admins(self):
        await self.list_admins()

    # ==========================================
    # ◈ 30-DAY POST QUEUE & 12-HOUR IST SCHEDULER
    # ==========================================
    async def is_url_in_queue(self, manga_link: str) -> bool:
        normalized = manga_link.strip().rstrip("/")
        doc = await self.post_queue.find_one(
            {"manga_link": {"$in": [normalized, normalized + "/"]}},
            {"_id": 1},
        )
        return bool(doc)

    async def add_to_queue(
        self,
        manga_link: str,
        banner_file_id: str = "",
        force_rescrape: bool = False,
        ch_start: Optional[float] = None,
        ch_end: Optional[float] = None,
        priority: int = 0,
        title: str = "",
        manga_type: str = "Manhwa",
        chapters_count: str = "",
        status: str = "Ongoing",
        synopsis: str = "",
        start_param: str = "",
        batch_id: str = "",
        source: str = "",
        manga_id: str = "",
        ready_to_post: bool = False,
    ) -> bool:
        try:
            await self.post_queue.insert_one(
                {
                    "manga_link": manga_link.strip(),
                    "banner_file_id": banner_file_id,
                    "force_rescrape": bool(force_rescrape),
                    "ch_start": ch_start,
                    "ch_end": ch_end,
                    "priority": int(priority),
                    "title": title,
                    "manga_type": manga_type,
                    "chapters_count": chapters_count,
                    "status": status,
                    "synopsis": synopsis,
                    "start_param": start_param,
                    "batch_id": batch_id,
                    "source": source,
                    "manga_id": manga_id,
                    "ready_to_post": bool(ready_to_post),
                    "added_at": datetime.now(timezone.utc),
                }
            )
            return True
        except Exception as e:
            logging.error(f"Queue insert error: {e}")
            return False

    async def get_next_in_queue(self, ready_only: bool = False) -> Optional[dict]:
        try:
            query = {"ready_to_post": True} if ready_only else {}
            return await self.post_queue.find_one(query, sort=[("priority", -1), ("added_at", 1)])
        except Exception:
            return None

    async def get_queue_list(self, limit: int = 30) -> List[dict]:
        try:
            cursor = (
                self.post_queue.find({})
                .sort([("priority", -1), ("added_at", 1)])
                .limit(limit)
            )
            return await cursor.to_list(length=limit)
        except Exception:
            return []

    async def remove_from_queue(self, doc_id) -> bool:
        try:
            res = await self.post_queue.delete_one({"_id": doc_id})
            return res.deleted_count > 0
        except Exception:
            return False

    async def clear_queue(self) -> bool:
        try:
            await self.post_queue.delete_many({})
            return True
        except Exception:
            return False

    async def get_queue_count(self) -> int:
        try:
            return await self.post_queue.count_documents({})
        except Exception:
            return 0

    async def get_post_times(self) -> List[str]:
        """Returns 12-hour AM/PM IST time slots (e.g., ['12:00 PM', '6:00 PM'])."""
        times = await self.get_config("ist_post_times", None)
        if isinstance(times, list) and times:
            return times
        return list(Config.DEFAULT_POST_TIMES)

    async def set_post_times(self, times: List[str]) -> bool:
        return await self.set_config("ist_post_times", list(times))

    async def is_scheduler_paused(self) -> bool:
        return bool(await self.get_config("scheduler_paused", False))

    async def set_scheduler_paused(self, paused: bool) -> bool:
        return await self.set_config("scheduler_paused", bool(paused))

    async def get_last_posted_slot(self) -> str:
        return str(await self.get_config("last_posted_slot", "") or "")

    async def set_last_posted_slot(self, slot_key: str) -> bool:
        return await self.set_config("last_posted_slot", slot_key)

    # ==========================================
    # ◈ ONGOING MANHWA AUTO-UPDATER ENGINE
    # ==========================================
    async def track_ongoing_manga(
        self,
        manga_id: str,
        source: str,
        manga_link: str,
        title: str,
        last_chapter: str,
        status: str = "Ongoing",
        batch_id: str = "",
    ) -> bool:
        try:
            is_completed = str(status).strip().lower() in ("completed", "finished", "complete")
            await self.ongoing_tracker.update_one(
                {"_id": str(manga_id)},
                {
                    "$set": {
                        "source": source,
                        "manga_link": manga_link,
                        "title": title,
                        "last_chapter": str(last_chapter),
                        "status": "Completed" if is_completed else "Ongoing",
                        "batch_id": batch_id,
                        "updated_at": datetime.now(timezone.utc),
                    },
                    "$setOnInsert": {"created_at": datetime.now(timezone.utc)},
                },
                upsert=True,
            )
            return True
        except Exception as e:
            logging.error(f"track_ongoing_manga error: {e}")
            return False

    async def get_all_ongoing_mangas(self) -> List[dict]:
        try:
            cursor = self.ongoing_tracker.find({"status": "Ongoing"})
            return await cursor.to_list(length=None)
        except Exception:
            return []

    async def mark_manga_completed(self, manga_id: str) -> bool:
        try:
            res = await self.ongoing_tracker.update_one(
                {"_id": str(manga_id)},
                {"$set": {"status": "Completed", "updated_at": datetime.now(timezone.utc)}},
            )
            return res.modified_count > 0
        except Exception:
            return False

    # ==========================================
    # ◈ SHARED FILESTORE (FlixChanBot) BRIDGE
    # ==========================================
    async def save_filestore_batch(
        self,
        batch_id: str,
        channel_id: int,
        message_ids: List[int],
        title: str = "",
        manga_id: str = "",
    ) -> bool:
        """Writes to shared `recent_batches` collection read by FlixChanBot."""
        try:
            now = datetime.now(timezone.utc)
            await self.recent_batches.update_one(
                {"_id": str(batch_id)},
                {
                    "$set": {
                        "channel_id": int(channel_id),
                        "message_ids": [int(mid) for mid in message_ids],
                        "title": title,
                        "manga_id": str(manga_id),
                        "file_count": len(message_ids),
                        "status": "posted",
                        "updated_at": now,
                    },
                    "$setOnInsert": {"created_at": now, "timestamp": now.timestamp()},
                },
                upsert=True,
            )
            return True
        except Exception as e:
            logging.error(f"save_filestore_batch error: {e}")
            return False

    # ==========================================
    # ◈ CHANNELS (MAIN, UPDATES, DUMP, LOG)
    # ==========================================
    async def get_default_channel(self, user_id: int = None) -> Optional[int]:
        try:
            if user_id:
                doc = await self.channel_data.find_one({"_id": int(user_id)})
                if doc and doc.get("channel_id"):
                    return doc.get("channel_id")
            doc = await self.channel_data.find_one({"_id": "default_channel"})
            if doc and doc.get("channel_id"):
                return doc.get("channel_id")
            return Config.MAIN_CHANNEL_ID or None
        except Exception:
            return Config.MAIN_CHANNEL_ID or None

    async def set_default_channel(self, channel_id: int, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "default_channel"
            if channel_id is None:
                return await self.remove_default_channel(user_id)
            await self.channel_data.update_one(
                {"_id": target_id},
                {"$set": {"channel_id": int(channel_id), "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def remove_default_channel(self, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "default_channel"
            result = await self.channel_data.delete_one({"_id": target_id})
            return result.deleted_count > 0
        except Exception:
            return False

    async def get_dump_channel(self, user_id: int = None) -> Optional[int]:
        try:
            if user_id:
                doc = await self.channel_data.find_one({"_id": f"dump_{user_id}"})
                if doc and doc.get("channel_id"):
                    return doc.get("channel_id")
            doc = await self.bot_config.find_one({"_id": "dump_channel"})
            if doc and doc.get("value"):
                return int(doc.get("value"))
            return Config.DUMP_CHANNEL_ID or None
        except Exception:
            return Config.DUMP_CHANNEL_ID or None

    async def set_dump_channel(self, channel_id: int, user_id: int = None) -> bool:
        try:
            if user_id:
                await self.channel_data.update_one(
                    {"_id": f"dump_{user_id}"},
                    {"$set": {"channel_id": int(channel_id), "updated_at": datetime.now(timezone.utc)}},
                    upsert=True,
                )
            else:
                await self.bot_config.update_one(
                    {"_id": "dump_channel"},
                    {"$set": {"value": int(channel_id), "updated_at": datetime.now(timezone.utc)}},
                    upsert=True,
                )
            return True
        except Exception:
            return False

    async def get_updates_channel(self) -> Optional[int]:
        val = await self.get_config("updates_channel", None)
        return int(val) if val else (Config.UPDATES_CHANNEL_ID or None)

    async def set_updates_channel(self, channel_id: int) -> bool:
        return await self.set_config("updates_channel", int(channel_id))

    async def get_log_channel(self) -> Optional[int]:
        val = await self.get_config("log_channel", None)
        return int(val) if val else (Config.LOG_CHANNEL_ID or None)

    async def set_log_channel(self, channel_id: int) -> bool:
        return await self.set_config("log_channel", int(channel_id))

    # ==========================================
    # ◈ LEGACY COMPATIBILITY METHODS (ZERO BREAKAGE)
    # ==========================================
    async def get_credits(self, user_id: int) -> int:
        try:
            user = await self.user_data.find_one({"_id": int(user_id)})
            return user.get("credits", 0) if user else 0
        except Exception:
            return 0

    async def add_credits(self, user_id: int, amount: int) -> bool:
        try:
            await self.user_data.update_one(
                {"_id": int(user_id)}, {"$inc": {"credits": amount}}, upsert=True
            )
            return True
        except Exception:
            return False

    async def deduct_credits(self, user_id: int, amount: int) -> bool:
        try:
            await self.user_data.update_one(
                {"_id": int(user_id)}, {"$inc": {"credits": -amount}}
            )
            return True
        except Exception:
            return False

    async def is_user_banned(self, user_id):
        try:
            user = await self.ban_data.find_one({"_id": int(user_id)})
            if user:
                return user.get("ban_status", {}).get("is_banned", False)
            return False
        except Exception:
            return False

    async def is_user_unlocked(self, user_id):
        try:
            user = await self.user_data.find_one({"_id": int(user_id)})
            return user.get("is_unlocked", False) if user else False
        except Exception:
            return False

    async def unlock_user(self, user_id):
        try:
            await self.user_data.update_one(
                {"_id": int(user_id)}, {"$set": {"is_unlocked": True}}, upsert=True
            )
            return True
        except Exception:
            return False

    async def ban_user(self, user_id: int, reason: str = None, duration: int = 0) -> bool:
        try:
            ban_status = {
                "is_banned": True,
                "ban_duration": duration,
                "banned_on": date.today().isoformat(),
                "ban_reason": reason or "No reason provided",
            }
            await self.ban_data.update_one(
                {"_id": int(user_id)}, {"$set": {"ban_status": ban_status}}, upsert=True
            )
            return True
        except Exception:
            return False

    async def unban_user(self, user_id: int) -> bool:
        try:
            await self.ban_data.update_one(
                {"_id": int(user_id)}, {"$set": {"ban_status": {"is_banned": False}}}
            )
            return True
        except Exception:
            return False

    async def add_fsub_channel(self, channel_id: int) -> bool:
        try:
            await self.fsub_data.update_one(
                {"channel_id": channel_id},
                {
                    "$set": {
                        "channel_id": channel_id,
                        "created_at": datetime.now(timezone.utc),
                        "status": "active",
                        "mode": "off",
                    }
                },
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def remove_fsub_channel(self, channel_id: int) -> bool:
        result = await self.fsub_data.delete_one({"channel_id": channel_id})
        return result.deleted_count > 0

    async def get_fsub_channels(self) -> List[int]:
        cursor = self.fsub_data.find({"status": "active"})
        channels = await cursor.to_list(None)
        return [ch["channel_id"] for ch in channels if "channel_id" in ch]

    async def show_channels(self) -> List[int]:
        return await self.get_fsub_channels()

    async def get_channel_mode(self, channel_id: int) -> str:
        data = await self.fsub_data.find_one({"channel_id": channel_id})
        return data.get("mode", "off") if data else "off"

    async def get_channel_mode_all(self, channel_id: int) -> str:
        return await self.get_channel_mode(channel_id)

    async def set_channel_mode(self, channel_id: int, mode: str):
        await self.fsub_data.update_one(
            {"channel_id": channel_id}, {"$set": {"mode": mode}}, upsert=True
        )

    async def req_user(self, channel_id: int, user_id: int):
        await self.rqst_fsub_Channel_data.update_one(
            {"channel_id": int(channel_id)},
            {"$addToSet": {"user_ids": int(user_id)}},
            upsert=True,
        )

    async def del_req_user(self, channel_id: int, user_id: int):
        await self.rqst_fsub_Channel_data.update_one(
            {"channel_id": channel_id}, {"$pull": {"user_ids": user_id}}
        )

    async def req_user_exist(self, channel_id: int, user_id: int) -> bool:
        found = await self.rqst_fsub_Channel_data.find_one(
            {"channel_id": int(channel_id), "user_ids": int(user_id)}
        )
        return bool(found)

    async def set_del_timer(self, value: int):
        existing = await self.del_timer_data.find_one({})
        if existing:
            await self.del_timer_data.update_one({}, {"$set": {"value": value}})
        else:
            await self.del_timer_data.insert_one({"value": value})

    async def get_del_timer(self):
        data = await self.del_timer_data.find_one({})
        return data.get("value", 600) if data else 600

    async def set_check_interval(self, interval: int) -> bool:
        try:
            interval = max(60, min(3600, interval))
            await self.interval_time.update_one(
                {"_id": "bot_config"}, {"$set": {"check_interval": interval}}, upsert=True
            )
            return True
        except Exception:
            return False

    async def get_check_interval(self) -> int:
        try:
            config_doc = await self.interval_time.find_one({"_id": "bot_config"})
            return config_doc.get("check_interval", 300) if config_doc else 300
        except Exception:
            return 300

    async def get_format(self, user_id: int = None) -> str:
        try:
            if user_id:
                doc = await self.rename_format.find_one({"_id": int(user_id)})
                if doc and doc.get("format"):
                    return doc.get("format")
            doc = await self.rename_format.find_one({"_id": "filename_format"})
            return doc.get("format", Config.DEFAULT_FILENAME_FORMAT) if doc else Config.DEFAULT_FILENAME_FORMAT
        except Exception:
            return Config.DEFAULT_FILENAME_FORMAT

    async def set_format(self, format_str: str, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "filename_format"
            await self.rename_format.update_one(
                {"_id": target_id},
                {"$set": {"format": format_str, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def get_thumbnail(self, user_id: int = None) -> Optional[str]:
        try:
            if user_id:
                doc = await self.thumb_data.find_one({"_id": int(user_id)})
                if doc and doc.get("file_id"):
                    return doc.get("file_id")
            doc = await self.thumb_data.find_one({"_id": "thumbnail"})
            return doc.get("file_id") if doc else None
        except Exception:
            return None

    async def set_thumbnail(self, file_id: str, file_unique_id: str, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "thumbnail"
            await self.thumb_data.update_one(
                {"_id": target_id},
                {
                    "$set": {
                        "file_id": file_id,
                        "file_unique_id": file_unique_id,
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def delete_thumbnail(self, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "thumbnail"
            result = await self.thumb_data.delete_one({"_id": target_id})
            return result.deleted_count > 0
        except Exception:
            return False

    async def get_caption(self, user_id: int = None) -> Optional[str]:
        try:
            if user_id:
                doc = await self.caption_format.find_one({"_id": int(user_id)})
                if doc and doc.get("caption"):
                    return doc.get("caption")
            doc = await self.caption_format.find_one({"_id": "caption_format"})
            return doc.get("caption") if doc else None
        except Exception:
            return None

    async def set_caption(self, caption_str: str, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "caption_format"
            await self.caption_format.update_one(
                {"_id": target_id},
                {"$set": {"caption": caption_str, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def delete_caption(self, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "caption_format"
            result = await self.caption_format.delete_one({"_id": target_id})
            return result.deleted_count > 0
        except Exception:
            return False

    async def get_watermark(self, user_id: int = None) -> Optional[dict]:
        try:
            if user_id:
                doc = await self.database["watermark_config"].find_one({"_id": int(user_id)})
                if doc:
                    return doc
            doc = await self.database["watermark_config"].find_one({"_id": "watermark"})
            if doc:
                return {
                    "text": doc.get("text"),
                    "position": doc.get("position", "bottom-right"),
                    "color": doc.get("color", "#FFFFFF"),
                    "opacity": doc.get("opacity", 128),
                    "font_size": doc.get("font_size", 20),
                }
            return None
        except Exception:
            return None

    async def set_watermark(
        self,
        text: str,
        position: str = "bottom-right",
        color: str = "#FFFFFF",
        opacity: int = 128,
        font_size: int = 20,
        user_id: int = None,
    ) -> bool:
        try:
            target_id = int(user_id) if user_id else "watermark"
            await self.database["watermark_config"].update_one(
                {"_id": target_id},
                {
                    "$set": {
                        "text": text,
                        "position": position,
                        "color": color,
                        "opacity": opacity,
                        "font_size": font_size,
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def delete_watermark(self, user_id: int = None) -> bool:
        try:
            target_id = int(user_id) if user_id else "watermark"
            res = await self.database["watermark_config"].delete_one({"_id": target_id})
            return res.deleted_count > 0
        except Exception:
            return False

    async def get_upload_state(self) -> Optional[dict]:
        try:
            doc = await self.upload_data.find_one({"_id": "upload_state"})
            return doc.get("state") if doc else None
        except Exception:
            return None

    async def set_upload_state(
        self, manga_id: str, manga_title: str, current_index: int, processed: int, total: int
    ) -> bool:
        try:
            state = {
                "manga_id": manga_id,
                "manga_title": manga_title,
                "current_index": current_index,
                "processed": processed,
                "total": total,
                "updated_at": datetime.now(timezone.utc),
            }
            await self.upload_data.update_one(
                {"_id": "upload_state"}, {"$set": {"state": state}}, upsert=True
            )
            return True
        except Exception:
            return False

    async def clear_upload_state(self) -> bool:
        try:
            result = await self.upload_data.delete_one({"_id": "upload_state"})
            return result.deleted_count > 0
        except Exception:
            return False

    async def manga_store_data(
        self,
        chapter_id: str,
        manga_id: str,
        manga_title: str,
        chapter_number: str,
        file_id: str = None,
        message_id: int = None,
    ) -> bool:
        try:
            chapter_data = {
                "_id": chapter_id,
                "manga_id": manga_id,
                "manga_title": manga_title,
                "chapter_number": chapter_number,
                "file_id": file_id,
                "message_id": message_id,
                "uploaded_at": datetime.now(timezone.utc),
            }
            await self.manga_chapters.update_one(
                {"_id": chapter_id}, {"$set": chapter_data}, upsert=True
            )
            return True
        except Exception:
            return False

    async def is_chapter_uploaded(self, chapter_id: str) -> bool:
        try:
            return bool(await self.manga_chapters.find_one({"_id": chapter_id}, {"_id": 1}))
        except Exception:
            return False

    async def get_uploaded_chapters_bulk(self, chapter_ids: List[str]) -> set:
        try:
            if not chapter_ids:
                return set()
            cursor = self.manga_chapters.find({"_id": {"$in": chapter_ids}}, {"_id": 1})
            uploaded = await cursor.to_list(length=len(chapter_ids))
            return {doc["_id"] for doc in uploaded}
        except Exception as e:
            logging.error(f"Bulk chapter check error: {e}")
            return set()

    async def get_chapter_file(self, chapter_id: str) -> Optional[str]:
        try:
            chapter = await self.manga_chapters.find_one({"_id": chapter_id})
            return chapter.get("file_id") if chapter else None
        except Exception:
            return None

    async def get_chapter_message_id(self, chapter_id: str) -> Optional[int]:
        try:
            chapter = await self.manga_chapters.find_one({"_id": chapter_id})
            return chapter.get("message_id") if chapter else None
        except Exception:
            return None

    async def get_uploaded_chapters(self, manga_id: Optional[str] = None, limit: int = 100) -> List[dict]:
        try:
            query = {"manga_id": manga_id} if manga_id else {}
            cursor = self.manga_chapters.find(query).sort("uploaded_at", -1).limit(limit)
            return await cursor.to_list(length=limit)
        except Exception:
            return []

    async def delete_chapter_record(self, chapter_id: str) -> bool:
        try:
            result = await self.manga_chapters.delete_one({"_id": chapter_id})
            return result.deleted_count > 0
        except Exception:
            return False

    async def clear_manga_chapters(self, manga_id: str) -> int:
        try:
            result = await self.manga_chapters.delete_many({"manga_id": manga_id})
            return result.deleted_count
        except Exception:
            return 0

    async def cleanup_old_chapters(self, days: int = 30) -> int:
        try:
            cutoff_date = datetime.now(timezone.utc) - timedelta(days=days)
            result = await self.manga_chapters.delete_many({"uploaded_at": {"$lt": cutoff_date}})
            return result.deleted_count
        except Exception:
            return 0

    async def get_chapter_count(self) -> int:
        try:
            return await self.manga_chapters.count_documents({})
        except Exception:
            return 0

    async def cache_manga_search(self, manga_id: str, data: dict, ttl: int = 3600):
        try:
            await self.manga_cache.update_one(
                {"_id": manga_id},
                {
                    "$set": {
                        "data": data,
                        "cached_at": datetime.now(timezone.utc),
                        "expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl),
                    }
                },
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def get_cached_manga(self, manga_id: str):
        try:
            result = await self.manga_cache.find_one({"_id": manga_id})
            if result and result.get("expires_at") > datetime.now(timezone.utc):
                return result.get("data")
            return None
        except Exception:
            return None

    async def set_temp_cache(self, key: str, value, ttl: int = 86400) -> bool:
        try:
            if not getattr(self, "_temp_cache_indexed", False):
                try:
                    await self.temp_cache.create_index("expires_at", expireAfterSeconds=0)
                except Exception:
                    pass
                self._temp_cache_indexed = True

            await self.temp_cache.update_one(
                {"_id": key},
                {
                    "$set": {
                        "value": value,
                        "created_at": datetime.now(timezone.utc),
                        "expires_at": datetime.now(timezone.utc) + timedelta(seconds=ttl),
                    }
                },
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def get_temp_cache(self, key: str):
        try:
            doc = await self.temp_cache.find_one({"_id": key})
            if doc and doc.get("expires_at") and doc["expires_at"] > datetime.now(timezone.utc):
                return doc.get("value")
            return None
        except Exception:
            return None

    async def get_monitoring_status(self) -> bool:
        try:
            doc = await self.database["bot_settings"].find_one({"_id": "monitoring_status"})
            return doc.get("enabled", True) if doc else True
        except Exception:
            return True

    async def set_monitoring_status(self, enabled: bool) -> bool:
        try:
            await self.database["bot_settings"].update_one(
                {"_id": "monitoring_status"},
                {"$set": {"enabled": enabled, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def get_config(self, key: str, default=None):
        try:
            doc = await self.bot_config.find_one({"_id": key})
            return doc.get("value", default) if doc else default
        except Exception:
            return default

    async def set_config(self, key: str, value):
        try:
            await self.bot_config.update_one(
                {"_id": key},
                {"$set": {"value": value, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def get_auto_update_channels(self) -> List[dict]:
        try:
            cursor = self.database["auto_update_channels"].find({})
            return await cursor.to_list(None)
        except Exception:
            return []

    async def add_auto_update_channel(self, channel_id: int, title: str) -> bool:
        try:
            await self.database["auto_update_channels"].update_one(
                {"_id": channel_id},
                {"$set": {"_id": channel_id, "title": title, "added_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def remove_auto_update_channel(self, channel_id: int) -> bool:
        try:
            res = await self.database["auto_update_channels"].delete_one({"_id": channel_id})
            return res.deleted_count > 0
        except Exception:
            return False

    async def clear_auto_update_channels(self) -> bool:
        try:
            await self.database["auto_update_channels"].delete_many({})
            return True
        except Exception:
            return False

    async def get_ui_text(self, key: str, default: str) -> str:
        try:
            doc = await self.database["ui_texts"].find_one({"_id": key})
            return doc.get("text", default) if doc else default
        except Exception:
            return default

    async def set_ui_text(self, key: str, text: str) -> bool:
        try:
            await self.database["ui_texts"].update_one(
                {"_id": key},
                {"$set": {"text": text, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False

    async def get_ui_photo(self, key: str) -> Optional[str]:
        try:
            doc = await self.database["ui_photos"].find_one({"_id": key})
            return doc.get("file_id") if doc else None
        except Exception:
            return None

    async def set_ui_photo(self, key: str, file_id: str) -> bool:
        try:
            await self.database["ui_photos"].update_one(
                {"_id": key},
                {"$set": {"file_id": file_id, "updated_at": datetime.now(timezone.utc)}},
                upsert=True,
            )
            return True
        except Exception:
            return False


Seishiro = Master(Config.DB_URL, Config.DB_NAME)