import asyncio
import logging
import time

from pyrogram.errors import FloodWait, SlowmodeWait

logger = logging.getLogger(__name__)

FLOOD_STATE_KEY = "flood_guard_wait_until"


class FloodGuard:
    """
    Global FloodWait protection for Pyrogram.

    - Persists cooldown in MongoDB (via db_master.get_config/set_config)
      -> survives HF Space restarts, even on free tier where the local
         filesystem is wiped every time the container restarts.
    - Serializes ALL sends through one lock -> no parallel spam.
    - Enforces a minimum gap between any two sends -> avoids triggering
      FloodWait in the first place.
    - Auto-retries on FloodWait/SlowmodeWait instead of just giving up.
    """

    def __init__(self, db_master, min_gap: float = 1.5):
        self.db_master = db_master
        self.min_gap = min_gap
        self._lock = asyncio.Lock()
        self._last_send = 0.0

    async def _get_wait_until(self) -> float:
        try:
            return float(await self.db_master.get_config(FLOOD_STATE_KEY, 0.0) or 0.0)
        except Exception as e:
            logger.error(f"FloodGuard: DB read failed: {e}")
            return 0.0

    async def _set_wait_until(self, value: float):
        try:
            await self.db_master.set_config(FLOOD_STATE_KEY, value)
        except Exception as e:
            logger.error(f"FloodGuard: DB write failed: {e}")

    async def _respect_persisted_cooldown(self):
        """If a FloodWait was recorded (even before a restart), honor it first."""
        wait_until = await self._get_wait_until()
        now = time.time()
        if wait_until > now:
            remaining = wait_until - now
            logger.warning(f"FloodGuard: persisted cooldown active, sleeping {remaining:.0f}s before any send")
            await asyncio.sleep(remaining)
        if wait_until:
            await self._set_wait_until(0.0)

    async def _throttle(self):
        now = time.time()
        elapsed = now - self._last_send
        if elapsed < self.min_gap:
            await asyncio.sleep(self.min_gap - elapsed)
        self._last_send = time.time()

    async def run(self, coro_fn, *args, max_retries: int = 5, **kwargs):
        """
        Safely call any pyrogram send_* / edit_* coroutine function.
        Usage: await flood_guard.run(app.send_document, chat_id=..., document=...)
        """
        async with self._lock:
            await self._respect_persisted_cooldown()

            last_exc = None
            for attempt in range(1, max_retries + 1):
                await self._throttle()
                try:
                    return await coro_fn(*args, **kwargs)

                except FloodWait as e:
                    wait_s = e.value + 5
                    await self._set_wait_until(time.time() + wait_s)
                    logger.warning(f"FloodGuard: FloodWait {e.value}s hit (attempt {attempt}/{max_retries}) -> sleeping {wait_s}s")
                    await asyncio.sleep(wait_s)
                    await self._set_wait_until(0.0)

                except SlowmodeWait as e:
                    logger.warning(f"FloodGuard: SlowmodeWait {e.value}s (attempt {attempt}/{max_retries})")
                    await asyncio.sleep(e.value + 2)

                except Exception as e:
                    last_exc = e
                    logger.error(f"FloodGuard: send failed (attempt {attempt}/{max_retries}): {e}")
                    if attempt < max_retries:
                        await asyncio.sleep(5 * attempt)

            logger.error(f"FloodGuard: gave up after {max_retries} attempts. Last error: {last_exc}")
            return None