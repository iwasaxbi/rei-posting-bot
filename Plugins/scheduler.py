import asyncio
import base64
import gc
import html
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, Dict, List, Optional

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup
from PIL import Image

from config import Config, LOGGER
from database.database import db
from Plugins.banner_gen import generate_manhwa_banner
from Plugins.disaster_recovery import weekly_backup_loop
from Plugins.downloading import (
    CurlAsyncSession,
    _DEFAULT_HEADERS,
    _SOURCE_REFERERS,
    dump_manga_chapters,
    is_dump_stopped,
    request_dump_stop,
    reset_dump_stop,
)
from Plugins.scraper import chapter_sort_key, scrape_listing_urls, scrape_manga_url
from Plugins.ui_helper import (
    format_main_post_caption,
    format_scout_card,
    format_update_post_caption,
    kb_read_now,
    kb_scout_card,
)

log = LOGGER(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
AUTO_BANNER_VER = 3  # Bump whenever banner_gen.py styles change to auto-invalidate stale caches
DAILY_SOFT_CHAPTER_CAP = 250  # Safe daily dump cap for 1 GiB RAM & 100 GB/month bandwidth
SCOUT_MIN_CHAPTERS = 10       # Filter out short promos / oneshots
SCOUT_STOCK_SKIP_THRESHOLD = 6

# Engine task handles & locks
_engine_tasks: List[asyncio.Task] = []
_dump_lock = asyncio.Lock()
_ongoing_lock = asyncio.Lock()
_scout_lock = asyncio.Lock()


def _convert_cover_to_jpeg(raw_bytes: bytes) -> Optional[bytes]:
    """Converts any scraped cover (WebP/PNG/RGBA) to a clean Telegram-safe RGB JPEG."""
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                rgb = bg
            elif img.mode != "RGB":
                rgb = img.convert("RGB")
            else:
                rgb = img.copy()

            if rgb.width > 1920:
                ratio = 1920 / float(rgb.width)
                rgb = rgb.resize((1920, max(1, int(rgb.height * ratio))), Image.Resampling.LANCZOS)

            out = BytesIO()
            rgb.save(out, format="JPEG", quality=96, subsampling=0, optimize=True)
            rgb.close()
            return out.getvalue()
    except Exception:
        return None


async def download_cover_bytes(
    url: str,
    source: str = "",
    fallback_url: str = "",
) -> Optional[bytes]:
    """Downloads a scraped cover URL (with fallback_url + Referer/no-Referer + curl_cffi retries)."""
    candidate_urls = [
        str(u).strip()
        for u in dict.fromkeys([url, fallback_url])
        if u and str(u).strip().startswith(("http://", "https://"))
    ]
    if not candidate_urls:
        return None

    headers_with_ref = dict(_DEFAULT_HEADERS)
    headers_with_ref["Accept"] = "image/webp,image/apng,image/*,*/*;q=0.8"
    if source in _SOURCE_REFERERS:
        headers_with_ref["Referer"] = _SOURCE_REFERERS[source]

    headers_no_ref = dict(headers_with_ref)
    headers_no_ref.pop("Referer", None)

    header_variants = [headers_with_ref]
    if headers_with_ref != headers_no_ref:
        header_variants.append(headers_no_ref)

    raw: Optional[bytes] = None
    last_status = "none"
    used_url = candidate_urls[0]

    for target_url in candidate_urls:
        used_url = target_url
        for hdrs in header_variants:
            try:
                async with aiohttp.ClientSession(headers=hdrs) as session:
                    async with session.get(
                        target_url, headers=hdrs, timeout=aiohttp.ClientTimeout(total=20)
                    ) as resp:
                        last_status = f"aiohttp:{resp.status}"
                        if resp.status == 200:
                            ctype = (resp.headers.get("Content-Type") or "").lower()
                            data = await resp.read()
                            if (
                                0 < len(data) <= Config.MAX_IMAGE_SIZE
                                and "text/html" not in ctype
                                and not data[:256].lstrip().lower().startswith((b"<!doctype", b"<html"))
                            ):
                                raw = data
                                break
            except Exception as e:
                last_status = f"aiohttp_err:{type(e).__name__}"

        if raw:
            break

        if CurlAsyncSession is not None:
            for hdrs in header_variants:
                try:
                    async with CurlAsyncSession(impersonate="chrome", timeout=20, headers=hdrs) as c_session:
                        res = await c_session.get(target_url, headers=hdrs, timeout=20)
                        last_status = f"curl:{res.status_code}"
                        if res.status_code == 200 and 0 < len(res.content) <= Config.MAX_IMAGE_SIZE:
                            ctype = (res.headers.get("content-type") or "").lower()
                            if (
                                "text/html" not in ctype
                                and not res.content[:256].lstrip().lower().startswith((b"<!doctype", b"<html"))
                            ):
                                raw = res.content
                                break
                except Exception as e:
                    last_status = f"curl_err:{type(e).__name__}"

        if raw:
            break

    if not raw:
        log.warning(f"download_cover_bytes failed ({last_status}) for {used_url}")
        return None

    converted = await asyncio.to_thread(_convert_cover_to_jpeg, raw)
    if not converted:
        log.warning(f"download_cover_bytes JPEG conversion failed for {used_url}")
    return converted


async def download_cover_file(url: str, source: str = "") -> Optional[BufferedInputFile]:
    """Returns a Telegram-ready BufferedInputFile for a scraped cover URL."""
    jpg_bytes = await download_cover_bytes(url, source=source)
    if not jpg_bytes:
        return None
    return BufferedInputFile(jpg_bytes, filename="cover.jpg")


# ============================================================
# ◆ LOGGING SHIELD (LOG CHANNEL / OWNER DM)
# ============================================================
async def _notify_log(bot: Bot, message_html: str) -> None:
    """Sends operational alerts/errors to Log Channel (fallback: Owner DM)."""
    target = await db.get_log_channel() or Config.OWNER_ID
    if not target:
        return
    try:
        await bot.send_message(
            chat_id=target,
            text=message_html,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        log.warning(f"Failed to send log notification: {e}")


# ============================================================
# ◆ MAIN CHANNEL PUBLISHER (SCHEDULED + POST NOW)
# ============================================================
async def publish_queue_item(bot: Bot, item: Dict[str, Any]) -> bool:
    """
    Publishes a single queued Manhwa to the Main Channel using the exact
    HTML template + READ NOW button, removes it from the queue, and registers
    it in the Ongoing Tracker if status is Ongoing.
    """
    main_ch = await db.get_main_channel()
    if not main_ch:
        log.error("publish_queue_item aborted: Main Channel not configured.")
        return False

    doc_id = str(item["_id"])
    manga_id = item.get("manga_id") or doc_id
    title = item.get("title") or "Untitled"
    manga_type = item.get("manga_type") or "Manhwa"
    chapters = str(item.get("chapters_count") or "0")
    status = item.get("status") or "Ongoing"
    synopsis = item.get("synopsis") or ""
    start_param = item.get("start_param") or manga_id

    caption = format_main_post_caption(
        title=title,
        manga_type=manga_type,
        chapters=chapters,
        status=status,
        synopsis=synopsis,
    )
    redir = await db.get_redirect_base_url()
    markup = kb_read_now(start_param, redirect_override=redir)
    custom_banner = item.get("custom_banner_file_id") or ""
    cached_auto_banner = (
        (item.get("auto_banner_file_id") or "")
        if int(item.get("auto_banner_ver") or 0) == AUTO_BANNER_VER
        else ""
    )
    official_cover = item.get("official_cover") or ""
    official_cover_raw = item.get("official_cover_raw") or ""
    source = item.get("source") or ""

    # Priority: Custom Banner -> Cached Auto HD Banner (0ms) -> Live Generate
    photo_payload: Any = custom_banner or cached_auto_banner
    if not photo_payload and (official_cover or official_cover_raw):
        cover_bytes = await download_cover_bytes(
            official_cover or official_cover_raw,
            source=source,
            fallback_url=official_cover_raw,
        )
        if cover_bytes:
            banner_bytes = await generate_manhwa_banner(
                cover_bytes=cover_bytes,
                title=title,
                synopsis=synopsis,
            )
            if banner_bytes:
                photo_payload = BufferedInputFile(banner_bytes, filename="banner.jpg")

    if not photo_payload:
        log.warning(f"Publish blocked for {title}: no custom banner and auto-banner failed.")
        await _notify_log(
            bot,
            f"<b>✕ ᴘᴜʙʟɪsʜ ʙʟᴏᴄᴋᴇᴅ — ʙᴀɴɴᴇʀ ғᴀɪʟᴇᴅ</b>\n"
            f"<blockquote>▸ Title: {html.escape(title)}\n"
            f"▸ Kept safely in queue. Attach a Custom Banner in /queue.</blockquote>",
        )
        return False

    sent = False
    sent_msg = None
    for attempt in range(3):
        try:
            sent_msg = await bot.send_photo(
                chat_id=main_ch,
                photo=photo_payload,
                caption=caption,
                parse_mode="HTML",
                reply_markup=markup,
                has_spoiler=True,
            )
            sent = True
            break
        except TelegramRetryAfter as e:
            await asyncio.sleep(int(e.retry_after) + 2)
        except TelegramBadRequest as e:
            log.error(f"Publish photo TelegramBadRequest for {title}: {e}")
            break
        except Exception as e:
            log.error(f"Publish attempt {attempt + 1} failed for {title}: {e}")
            await asyncio.sleep(3)

    if not sent:
        await _notify_log(
            bot,
            f"<b>✕ ᴘᴜʙʟɪsʜ ғᴀɪʟᴇᴅ</b>\n<blockquote>▸ Title: {html.escape(title)}</blockquote>",
        )
        return False

    # Remove from queue after successful post
    await db.remove_from_queue(doc_id)

    # Prefer permanent Telegram file_id for 0ms Library & Updates Channel loads
    final_banner = custom_banner
    if not final_banner and sent_msg and getattr(sent_msg, "photo", None):
        final_banner = sent_msg.photo[-1].file_id
    if not final_banner:
        final_banner = official_cover

    batch_id = item.get("batch_id") or manga_id
    is_completed = db.is_completed_status(status)
    main_post_msg_id = int(sent_msg.message_id) if sent_msg else None

    # Silently dump full Master Post into Private DB Channel (Dual Purpose:
    # 1. File Store Bot 0ms banner self-caching | 2. /rebuild_channel copy_message source)
    banner_channel_id = None
    master_post_msg_id = None
    db_ch = await db.get_db_channel()
    if db_ch and final_banner:
        try:
            db_master_msg = await bot.send_photo(
                chat_id=db_ch,
                photo=final_banner,
                caption=caption,
                parse_mode="HTML",
                reply_markup=markup,
                has_spoiler=True,
                disable_notification=True,
            )
            if db_master_msg:
                banner_channel_id = int(db_ch)
                master_post_msg_id = int(db_master_msg.message_id)
        except Exception as e:
            log.warning(f"Silent DB-channel Master Post dump failed for {title}: {e}")

    update_fields: Dict[str, Any] = {
        "banner_photo": final_banner,
        "source": source,
        "manga_link": str(item.get("manga_link", "")).strip().rstrip("/"),
        "manga_type": manga_type,
        "synopsis": synopsis,
        "manga_status": "Completed" if is_completed else "Ongoing",
        "updated_at": datetime.now(timezone.utc),
    }
    if main_post_msg_id:
        update_fields["main_channel_id"] = int(main_ch)
        update_fields["main_post_msg_id"] = main_post_msg_id
    update_ops: Dict[str, Any] = {"$set": update_fields}
    if banner_channel_id and master_post_msg_id:
        update_fields["banner_channel_id"] = banner_channel_id
        update_fields["banner_msg_id"] = master_post_msg_id
        update_fields["master_post_msg_id"] = master_post_msg_id
        update_ops["$unset"] = {"fs_banner_file_id": ""}

    # Sync banner & metadata to Library without touching AxbiFlixBot's `status: posted`
    await db.recent_batches.update_one(
        {"_id": str(batch_id)},
        update_ops,
    )

    # Register in Ongoing Tracker if still Ongoing
    if not is_completed:
        await db.track_ongoing_manga(
            manga_id=manga_id,
            source=source,
            manga_link=item.get("manga_link", ""),
            title=title,
            last_chapter=chapters,
            status=status,
            batch_id=batch_id,
            banner_photo=final_banner,
        )

    await _notify_log(
        bot,
        f"<b>▶ ʀᴇɪ — ᴘᴜʙʟɪsʜᴇᴅ ᴛᴏ ᴍᴀɪɴ ᴄʜᴀɴɴᴇʟ</b>\n"
        f"<blockquote>▸ All set, Boss. <b>{html.escape(title)}</b> is now live.\n"
        f"▸ ID: <code>{html.escape(manga_id)}</code></blockquote>",
    )

    stats = await db.get_queue_stock_stats()
    total_ready = stats["ready_with_banner"] + stats["ready_without_banner"]
    if total_ready <= 2:
        await _notify_log(
            bot,
            f"<b>✦ ʀᴇɪ — ʟᴏᴡ ǫᴜᴇᴜᴇ sᴛᴏᴄᴋ ᴀʟᴇʀᴛ</b>\n"
            f"<blockquote>▸ Heads up, Boss. Ready stock is running low.\n"
            f"▸ Ready to Post: <code>{total_ready}</code> (Custom Banner: <code>{stats['ready_with_banner']}</code>)\n"
            f"▸ Dumping PDFs: <code>{stats['dumping']}</code>\n"
            f"▸ Auto HD banners are active — add new titles to keep autopilot smooth.</blockquote>",
        )
    return True


# ============================================================
# ◆ ENGINE 1A: BACKGROUND PDF DUMPER WORKER
# ============================================================
async def _pdf_dumper_loop(bot: Bot) -> None:
    """Continuously dumps pending queued Manhwas into the Private DB Channel."""
    log.info("Engine 1A (Background PDF Dumper) started.")
    cap_notified_date = ""
    while True:
        try:
            # Daily Soft Chapter Cap (protects 1 GiB RAM & 100 GB/month bandwidth)
            dumped_today = await db.get_daily_dumped_chapters()
            if dumped_today >= DAILY_SOFT_CHAPTER_CAP:
                today_key = datetime.now(IST).strftime("%Y-%m-%d")
                if cap_notified_date != today_key:
                    cap_notified_date = today_key
                    await _notify_log(
                        bot,
                        f"<b>⏸ ʀᴇɪ — ᴅᴀɪʟʏ ʙᴀɴᴅᴡɪᴅᴛʜ ᴄᴀᴘ ʀᴇᴀᴄʜᴇᴅ</b>\n"
                        f"<blockquote>▸ Boss, we've dumped <code>{dumped_today}</code> chapters today "
                        f"(safe cap: <code>{DAILY_SOFT_CHAPTER_CAP}</code>).\n"
                        f"▸ Pausing background dumps until midnight IST to protect VPS RAM & Telegram limits.</blockquote>",
                    )
                await asyncio.sleep(600)
                continue

            item = await db.get_next_pending_dump()
            if not item:
                await asyncio.sleep(15)
                continue

            db_ch = await db.get_db_channel()
            if not db_ch:
                await asyncio.sleep(30)
                continue

            async with _dump_lock:
                # Clear any previous Clear Queue stop signal before starting a fresh item
                reset_dump_stop()

                doc_id = str(item["_id"])
                manga_id = item.get("manga_id") or doc_id
                manga_link = item.get("manga_link", "")

                res = await scrape_manga_url(manga_link)
                if is_dump_stopped():
                    log.info(f"Dumper aborted right after scrape by Clear Queue ({manga_id}).")
                    continue

                if not res.get("ok"):
                    log.warning(f"Dumper scrape failed for {manga_link}: {res.get('error')}")
                    await _notify_log(
                        bot,
                        f"<b>✕ sᴄʀᴀᴘᴇ ғᴀɪʟᴇᴅ</b>\n<blockquote>▸ URL: <code>{html.escape(manga_link)}</code>\n"
                        f"▸ Error: {html.escape(str(res.get('error', 'Unknown')))}</blockquote>",
                    )
                    await asyncio.sleep(20)
                    continue

                all_msg_ids, newly_uploaded = await dump_manga_chapters(
                    bot=bot,
                    manga_id=manga_id,
                    manga_data=res,
                    db_channel_id=db_ch,
                )
                if newly_uploaded:
                    await db.increment_daily_dumped_chapters(len(newly_uploaded))
                gc.collect()

                # Never mark partially dumped manga as ready if Clear Queue interrupted it
                if is_dump_stopped():
                    log.info(f"Dump interrupted by Clear Queue for {res['title']} ({manga_id}); skipping ready_to_post.")
                    continue

                if all_msg_ids:
                    await db.update_queue_item(
                        doc_id,
                        {
                            "title": res["title"],
                            "manga_type": res["type"],
                            "chapters_count": res["chapters_count"],
                            "status": res["status"],
                            "synopsis": res["synopsis"],
                            "official_cover": res["official_cover"],
                            "official_cover_raw": res.get("official_cover_raw", ""),
                            "batch_id": manga_id,
                            "start_param": manga_id,
                            "ready_to_post": True,
                        },
                    )
                    await db.recent_batches.update_one(
                        {"_id": str(manga_id)},
                        {
                            "$set": {
                                "source": res.get("source", ""),
                                "manga_link": manga_link.strip().rstrip("/"),
                                "manga_status": res.get("status", "Ongoing"),
                                "banner_photo": item.get("custom_banner_file_id")
                                or res.get("official_cover", ""),
                            }
                        },
                    )
                    log.info(
                        f"Dump Ready: {res['title']} ({manga_id}) | "
                        f"Total: {len(all_msg_ids)} | New: {len(newly_uploaded)}"
                    )
                    banner_note = (
                        "Custom Banner attached"
                        if item.get("custom_banner_file_id")
                        else "Auto HD Editorial Banner ready (optional Custom Banner in /queue)"
                    )
                    await _notify_log(
                        bot,
                        f"<b>✓ ʀᴇɪ — ᴘᴅғ ᴅᴜᴍᴘ ʀᴇᴀᴅʏ</b>\n"
                        f"<blockquote>▸ Done, Boss. <b>{html.escape(res['title'])}</b> is queued and ready.\n"
                        f"▸ Chapters Dumped: <code>{len(all_msg_ids)}</code>\n"
                        f"▸ Banner: {banner_note}</blockquote>",
                    )
                else:
                    log.warning(f"No chapters dumped for {res['title']} ({manga_id}).")
                    await asyncio.sleep(30)

        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error(f"PDF Dumper loop error: {e}", exc_info=True)
            await asyncio.sleep(20)


# ============================================================
# ◆ ENGINE 1B: 12-HOUR AM/PM IST AUTO-POSTER
# ============================================================
async def _ist_scheduler_loop(bot: Bot) -> None:
    """Posts 1 ready Manhwa from the queue at each configured 12-hour AM/PM IST slot."""
    log.info("Engine 1B (12-Hour AM/PM IST Auto-Poster) started.")
    while True:
        try:
            if await db.is_scheduler_paused():
                await asyncio.sleep(20)
                continue

            now_ist = datetime.now(IST)
            current_slot = now_ist.strftime("%I:%M %p").lstrip("0")
            slot_key = f"{now_ist.strftime('%Y-%m-%d')}_{current_slot}"

            active_slots = await db.get_post_times()
            if current_slot in active_slots:
                last_slot = await db.get_last_posted_slot()
                if last_slot != slot_key:
                    item = await db.get_next_ready_in_queue(require_custom_banner=False)
                    if item:
                        ok = await publish_queue_item(bot, item)
                        if ok:
                            await db.set_last_posted_slot(slot_key)
                    else:
                        log.info(f"IST slot {current_slot} triggered, but queue has no ready Manhwa.")
                        await db.set_last_posted_slot(slot_key)

            await asyncio.sleep(20)
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error(f"IST Scheduler loop error: {e}", exc_info=True)
            await asyncio.sleep(20)


# ============================================================
# ◆ ENGINE 2: ONGOING MANHWA AUTO-UPDATER
# ============================================================
async def _sync_cbatch2_chapters(manga_id: str) -> None:
    """
    Syncs dumped chapter message_ids from manga_chapters into the real
    recent_batches document (without the 'cbatch2-' prefix) read by AxbiFlixBot.
    Also self-heals already-dumped chapters on the next check without re-downloading.
    """
    if not str(manga_id).startswith("cbatch2-"):
        return
    real_batch_id = str(manga_id).split("cbatch2-", 1)[1]
    if not real_batch_id:
        return
    try:
        existing_doc = await db.recent_batches.find_one({"_id": real_batch_id})
        ch_map = await db.get_manga_chapter_map(manga_id)
        if not existing_doc or not ch_map:
            return

        existing_ids: List[int] = [int(mid) for mid in (existing_doc.get("message_ids") or [])]
        sorted_ch_keys = sorted(ch_map.keys(), key=chapter_sort_key)
        sorted_mids = [int(ch_map[ch_num]) for ch_num in sorted_ch_keys]

        # Full-set case: manga_chapters starts from Ch 1 (or Ch 0) -> replace cleanly to prevent duplicates
        if sorted_ch_keys and chapter_sort_key(sorted_ch_keys[0]) <= chapter_sort_key("1"):
            new_ids = list(dict.fromkeys(sorted_mids))
        else:
            # Incremental legacy case: keep existing Ch 1..N and append only new unseen chapters
            seen = set(existing_ids)
            new_ids = list(existing_ids)
            for mid in sorted_mids:
                if mid not in seen:
                    new_ids.append(mid)
                    seen.add(mid)

        if new_ids != existing_ids:
            await db.recent_batches.update_one(
                {"_id": real_batch_id},
                {
                    "$set": {
                        "message_ids": new_ids,
                        "file_count": len(new_ids),
                        "updated_at": datetime.now(timezone.utc),
                    }
                },
            )
            log.info(
                f"Synced clean chapters into recent_batches[{real_batch_id}] "
                f"(Total: {len(new_ids)})."
            )
    except Exception as e:
        log.warning(f"_sync_cbatch2_chapters failed for {manga_id}: {e}")


async def check_single_ongoing(bot: Bot, manga_id: str) -> None:
    """Checks one tracked Ongoing Manhwa for new chapters, dumps them, and posts to Updates Channel."""
    async with _ongoing_lock:
        try:
            doc = await db.ongoing_tracker.find_one({"_id": str(manga_id)})
            if not doc or doc.get("status") != "Ongoing":
                return

            # Unposted Guard: never post updates for a Manhwa still waiting in Post Queue
            in_queue = await db.post_queue.find_one(
                {"$or": [{"manga_id": str(manga_id)}, {"batch_id": str(manga_id)}]}
            )
            if in_queue:
                log.info(f"Skipping ongoing check for unposted queued Manhwa ({manga_id}).")
                return

            db_ch = await db.get_db_channel()
            if not db_ch:
                return

            res = await scrape_manga_url(doc["manga_link"])
            if not res.get("ok"):
                return

            existing_map = await db.get_manga_chapter_map(manga_id)
            last_tracked = str(doc.get("last_chapter") or "").strip()
            is_legacy = not str(manga_id).lower().startswith("m_")
            if (is_legacy or not existing_map) and last_tracked and last_tracked != "0":
                cutoff_key = chapter_sort_key(last_tracked)
                new_chapters = [
                    ch for ch in res.get("chapters", [])
                    if str(ch["chapter"]) not in existing_map
                    and chapter_sort_key(str(ch["chapter"])) > cutoff_key
                ]
            else:
                new_chapters = [
                    ch for ch in res.get("chapters", [])
                    if str(ch["chapter"]) not in existing_map
                ]

            if new_chapters:
                async with _dump_lock:
                    reset_dump_stop()
                    _, newly_uploaded = await dump_manga_chapters(
                        bot=bot,
                        manga_id=manga_id,
                        manga_data=res,
                        db_channel_id=db_ch,
                        chapters_subset=new_chapters,
                    )

                await _sync_cbatch2_chapters(manga_id)

                banner_photo = doc.get("banner_photo") or res.get("official_cover") or ""
                if newly_uploaded:
                    newly_uploaded.sort(key=chapter_sort_key)
                    latest_ch = newly_uploaded[-1]
                    await _post_chapter_update(
                        bot=bot,
                        manga_id=manga_id,
                        title=res["title"],
                        new_chapters=newly_uploaded,
                        latest_ch=latest_ch,
                        banner_photo=banner_photo,
                        source=res.get("source", ""),
                        synopsis=res.get("synopsis", ""),
                    )
                    await _notify_log(
                        bot,
                        f"<b>↻ ᴏɴɢᴏɪɴɢ ᴜᴘᴅᴀᴛᴇᴅ</b>\n"
                        f"<blockquote>▸ Title: {html.escape(res['title'])}\n"
                        f"▸ New Chapters: <code>{len(newly_uploaded)}</code> (Latest: Ch {html.escape(str(latest_ch))})</blockquote>",
                    )
            else:
                await _sync_cbatch2_chapters(manga_id)

            # Update tracker status (auto-finalizes if Completed)
            latest_overall = res.get("latest_chapter") or doc.get("last_chapter", "0")
            saved_banner = doc.get("banner_photo") or res.get("official_cover") or ""
            if db.is_completed_status(res.get("status")):
                await finalize_completed_manga(
                    bot=bot,
                    manga_id=manga_id,
                    title=res.get("title") or doc.get("title") or manga_id,
                    final_chapter=str(latest_overall),
                    manga_type=res.get("type") or "Manhwa",
                    synopsis=res.get("synopsis") or "",
                    banner_photo=saved_banner,
                    source=res.get("source") or doc.get("source", ""),
                    trigger="auto",
                )
            else:
                await db.track_ongoing_manga(
                    manga_id=manga_id,
                    source=res["source"],
                    manga_link=res["url"],
                    title=res["title"],
                    last_chapter=latest_overall,
                    status=res["status"],
                    batch_id=manga_id,
                    banner_photo=saved_banner,
                )
        except Exception as e:
            log.error(f"check_single_ongoing error ({manga_id}): {e}", exc_info=True)


async def finalize_completed_manga(
    bot: Bot,
    manga_id: str,
    title: str = "",
    final_chapter: str = "",
    manga_type: str = "",
    synopsis: str = "",
    banner_photo: str = "",
    source: str = "",
    trigger: str = "auto",
) -> None:
    """
    Official completion pipeline (used by both auto-detect & manual odone: button):
    1. Marks Completed in ongoing_tracker + recent_batches (Library).
    2. Edits Main Channel post caption in-place to Status: Completed (when msg_id exists).
    3. Posts a clean Series Completed notice to the Updates Channel.
    4. Sends a summary to the Log Channel.
    """
    mid = str(manga_id).strip()
    ong_doc = await db.ongoing_tracker.find_one({"_id": mid}) or {}
    lib_doc = await db.find_library_doc(mid) or {}

    final_title = (title or ong_doc.get("title") or lib_doc.get("title") or mid).strip()
    final_ch = str(
        final_chapter
        or ong_doc.get("last_chapter")
        or lib_doc.get("file_count")
        or len(lib_doc.get("message_ids") or [])
        or "0"
    ).strip()
    final_type = (manga_type or lib_doc.get("manga_type") or "Manhwa").strip()
    final_syn = (synopsis or lib_doc.get("synopsis") or "").strip()
    final_banner = (
        banner_photo
        or ong_doc.get("banner_photo")
        or lib_doc.get("banner_photo")
        or ""
    ).strip()
    final_source = (source or ong_doc.get("source") or lib_doc.get("source") or "").strip()

    # 1. Sync Completed status in DB (Ongoing + Library)
    await db.mark_manga_completed(mid, final_chapter=final_ch)

    redir = await db.get_redirect_base_url()
    markup = kb_read_now(mid, redirect_override=redir)

    # 2. In-place Main Channel caption edit (if original post msg_id is stored)
    main_edited = False
    main_ch_id = lib_doc.get("main_channel_id") or await db.get_main_channel()
    main_msg_id = lib_doc.get("main_post_msg_id")
    if main_ch_id and main_msg_id:
        new_caption = format_main_post_caption(
            title=final_title,
            manga_type=final_type,
            chapters=final_ch,
            status="Completed",
            synopsis=final_syn,
        )
        try:
            await bot.edit_message_caption(
                chat_id=int(main_ch_id),
                message_id=int(main_msg_id),
                caption=new_caption,
                parse_mode="HTML",
                reply_markup=markup,
            )
            main_edited = True
        except TelegramBadRequest as e:
            if "not modified" in str(e).lower():
                main_edited = True
            else:
                log.warning(f"Main channel caption edit failed for {final_title}: {e}")
        except Exception as e:
            log.warning(f"Main channel caption edit error for {final_title}: {e}")

    # 3. Official Series Completed notice in Updates Channel
    updates_sent = False
    updates_ch = await db.get_updates_channel()
    if updates_ch:
        comp_caption = (
            f"<b>✓ sᴇʀɪᴇs ᴄᴏᴍᴘʟᴇᴛᴇᴅ</b>\n\n"
            f"<blockquote>"
            f"▸ ᴛɪᴛʟᴇ : <b>{html.escape(final_title)}</b>\n"
            f"▸ sᴛᴀᴛᴜs : <code>Completed</code>\n"
            f"▸ ᴛᴏᴛᴀʟ ᴄʜᴀᴘᴛᴇʀs : <code>{html.escape(final_ch)}</code>\n"
            f"▸ ᴀʟʟ ᴄʜᴀᴘᴛᴇʀs ᴀʀᴇ ɴᴏᴡ ʀᴇᴀᴅʏ ᴛᴏ ʙɪɴɢᴇ ɪɴ ʜᴅ."
            f"</blockquote>"
        )
        try:
            photo_payload: Any = final_banner
            if final_banner and final_banner.startswith(("http://", "https://")):
                cover_bytes = await download_cover_bytes(final_banner, source=final_source)
                if cover_bytes:
                    banner_bytes = await generate_manhwa_banner(
                        cover_bytes=cover_bytes,
                        title=final_title,
                        synopsis=final_syn,
                    )
                    photo_payload = (
                        BufferedInputFile(banner_bytes, filename="completed_banner.jpg")
                        if banner_bytes
                        else BufferedInputFile(cover_bytes, filename="cover.jpg")
                    )
                else:
                    photo_payload = ""

            if photo_payload:
                await bot.send_photo(
                    chat_id=updates_ch,
                    photo=photo_payload,
                    caption=comp_caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                    has_spoiler=False,
                )
            else:
                await bot.send_message(
                    chat_id=updates_ch,
                    text=comp_caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
            updates_sent = True
        except Exception as e:
            log.warning(f"Completed notice failed for {final_title}: {e}")

    # 4. Log Channel summary
    mode_lbl = "ᴀᴜᴛᴏ-ᴄᴏᴍᴘʟᴇᴛᴇᴅ" if trigger == "auto" else "ᴍᴀʀᴋᴇᴅ ᴄᴏᴍᴘʟᴇᴛᴇᴅ"
    main_lbl = "✓ Edited" if main_edited else "— Skipped (no msg_id)"
    upd_lbl = "✓ Posted" if updates_sent else "— Skipped"
    await _notify_log(
        bot,
        f"<b>✓ ᴍᴀɴʜᴡᴀ {mode_lbl}</b>\n"
        f"<blockquote>"
        f"▸ Title: {html.escape(final_title)}\n"
        f"▸ Final Ch: <code>{html.escape(final_ch)}</code>\n"
        f"▸ Main Channel: <code>{main_lbl}</code>\n"
        f"▸ Updates Channel: <code>{upd_lbl}</code>"
        f"</blockquote>",
    )


def _pad_chapter(ch: str) -> str:
    s = str(ch).strip()
    return s.zfill(3) if s.isdigit() else s


async def _post_chapter_update(
    bot: Bot,
    manga_id: str,
    title: str,
    new_chapters: List[str],
    latest_ch: str,
    banner_photo: str = "",
    source: str = "",
    synopsis: str = "",
) -> None:
    updates_ch = await db.get_updates_channel()
    if not updates_ch:
        return

    chapters_label = (
        str(latest_ch)
        if len(new_chapters) == 1
        else f"{new_chapters[0]} - {latest_ch}"
    )
    redir = await db.get_redirect_base_url()
    if str(manga_id).lower().startswith(("cbatch", "batch")):
        raw_ch_token = f"{manga_id}_ch{latest_ch}"
        start_param = (
            base64.urlsafe_b64encode(raw_ch_token.encode("utf-8"))
            .decode("ascii")
            .rstrip("=")
        )
    else:
        start_param = f"{manga_id}_ch{latest_ch}"
    read_url = Config.build_read_url(start_param, redirect_override=redir)
    caption = format_update_post_caption(
        title=title,
        chapters_label=chapters_label,
        read_url=read_url,
    )
    markup = kb_read_now(start_param, redirect_override=redir)

    try:
        photo_payload: Any = banner_photo
        generated_new = False
        if banner_photo and str(banner_photo).startswith(("http://", "https://")):
            cover_bytes = await download_cover_bytes(banner_photo, source=source)
            if cover_bytes:
                banner_bytes = await generate_manhwa_banner(
                    cover_bytes=cover_bytes,
                    title=title,
                    synopsis=synopsis,
                )
                if banner_bytes:
                    photo_payload = BufferedInputFile(banner_bytes, filename="update_banner.jpg")
                    generated_new = True
                else:
                    photo_payload = BufferedInputFile(cover_bytes, filename="cover.jpg")

        if photo_payload:
            try:
                sent_msg = await bot.send_photo(
                    chat_id=updates_ch,
                    photo=photo_payload,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                    has_spoiler=False,
                )
                if generated_new and sent_msg and getattr(sent_msg, "photo", None):
                    fid = sent_msg.photo[-1].file_id
                    await db.ongoing_tracker.update_one(
                        {"_id": str(manga_id)}, {"$set": {"banner_photo": fid}}
                    )
                    await db.recent_batches.update_one(
                        {"_id": str(manga_id)}, {"$set": {"banner_photo": fid}}
                    )
                return
            except TelegramBadRequest as e:
                log.warning(f"Update banner failed for {title}, falling back to text: {e}")

        await bot.send_message(
            chat_id=updates_ch,
            text=caption,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
        )
    except Exception as e:
        log.error(f"Failed to post update for {title}: {e}")


async def check_all_ongoing(bot: Bot) -> None:
    """Iterates through all tracked Ongoing Manhwas and checks for new chapters."""
    try:
        items = await db.get_all_ongoing()
        for item in items:
            await check_single_ongoing(bot, str(item["_id"]))
            await asyncio.sleep(5)
    except Exception as e:
        log.error(f"check_all_ongoing error: {e}", exc_info=True)


async def _ongoing_updater_loop(bot: Bot) -> None:
    """Runs Engine 2 every ONGOING_CHECK_INTERVAL_HOURS hours."""
    interval_sec = Config.ONGOING_CHECK_INTERVAL_HOURS * 3600
    log.info(f"Engine 2 (Ongoing Auto-Updater) started (every {Config.ONGOING_CHECK_INTERVAL_HOURS}h).")
    while True:
        try:
            await asyncio.sleep(interval_sec)
            await check_all_ongoing(bot)
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error(f"Ongoing updater loop error: {e}", exc_info=True)
            await asyncio.sleep(60)


# ============================================================
# ◆ ON-DEMAND HD RESCRAPE ENGINE (LOCK-SAFE & IMMORTALITY-SAFE)
# ============================================================
async def rescrape_manga_by_id(
    bot: Bot,
    manga_id: str,
    url_override: str = "",
) -> None:
    """
    Re-dumps all chapters of an existing manga_id using the HD PDF engine
    under _dump_lock without creating duplicate IDs or breaking Vercel links.
    """
    manga_id = str(manga_id).strip()
    db_ch = await db.get_db_channel()
    if not db_ch:
        await _notify_log(
            bot,
            f"<b>✕ ʀᴇsᴄʀᴀᴘᴇ ᴀʙᴏʀᴛᴇᴅ</b>\n<blockquote>▸ ID: <code>{html.escape(manga_id)}</code>\n"
            f"▸ Private DB Channel is not configured.</blockquote>",
        )
        return

    manga_link = str(url_override or "").strip()
    if not manga_link:
        lib_doc = await db.recent_batches.find_one({"_id": manga_id})
        if lib_doc:
            manga_link = str(lib_doc.get("manga_link") or "").strip()
    if not manga_link:
        ong_doc = await db.ongoing_tracker.find_one({"_id": manga_id})
        if ong_doc:
            manga_link = str(ong_doc.get("manga_link") or "").strip()

    if not manga_link:
        await _notify_log(
            bot,
            f"<b>✕ ʀᴇsᴄʀᴀᴘᴇ ᴀʙᴏʀᴛᴇᴅ — ɴᴏ ᴜʀʟ</b>\n"
            f"<blockquote>▸ ID: <code>{html.escape(manga_id)}</code>\n"
            f"▸ No source URL saved. Run <code>/rescrape {html.escape(manga_id)} &lt;url&gt;</code></blockquote>",
        )
        return

    async with _dump_lock:
        try:
            reset_dump_stop()
            await _notify_log(
                bot,
                f"<b>↻ ʜᴅ ʀᴇsᴄʀᴀᴘᴇ sᴛᴀʀᴛᴇᴅ</b>\n"
                f"<blockquote>▸ ID: <code>{html.escape(manga_id)}</code>\n"
                f"▸ URL: <code>{html.escape(manga_link)}</code></blockquote>",
            )

            res = await scrape_manga_url(manga_link)
            if is_dump_stopped():
                log.info(f"HD Rescrape aborted right after scrape ({manga_id}).")
                return

            if not res.get("ok"):
                await _notify_log(
                    bot,
                    f"<b>✕ ʜᴅ ʀᴇsᴄʀᴀᴘᴇ ғᴀɪʟᴇᴅ</b>\n"
                    f"<blockquote>▸ ID: <code>{html.escape(manga_id)}</code>\n"
                    f"▸ Error: {html.escape(str(res.get('error', 'Unknown')))}</blockquote>",
                )
                return

            all_msg_ids, newly_uploaded = await dump_manga_chapters(
                bot=bot,
                manga_id=manga_id,
                manga_data=res,
                db_channel_id=db_ch,
                force_rescrape=True,
            )

            if is_dump_stopped():
                await _notify_log(
                    bot,
                    f"<b>✕ ʜᴅ ʀᴇsᴄʀᴀᴘᴇ sᴛᴏᴘᴘᴇᴅ</b>\n"
                    f"<blockquote>▸ Title: {html.escape(res['title'])}\n"
                    f"▸ Upgraded before stop: <code>{len(newly_uploaded)}</code> chapters (remaining links intact).</blockquote>",
                )
                return

            if all_msg_ids:
                await db.recent_batches.update_one(
                    {"_id": manga_id},
                    {
                        "$set": {
                            "source": res.get("source", ""),
                            "manga_link": manga_link.rstrip("/"),
                            "manga_status": res.get("status", "Ongoing"),
                            "updated_at": datetime.now(timezone.utc),
                        }
                    },
                )
                await _notify_log(
                    bot,
                    f"<b>✓ ʜᴅ ʀᴇsᴄʀᴀᴘᴇ ᴄᴏᴍᴘʟᴇᴛᴇ</b>\n"
                    f"<blockquote>▸ Title: {html.escape(res['title'])}\n"
                    f"▸ ID: <code>{html.escape(manga_id)}</code>\n"
                    f"▸ HD Chapters Upgraded: <code>{len(newly_uploaded)}/{len(all_msg_ids)}</code>\n"
                    f"▸ Existing Vercel / FileStore links now serve HD PDFs automatically.</blockquote>",
                )
            else:
                await _notify_log(
                    bot,
                    f"<b>✕ ʜᴅ ʀᴇsᴄʀᴀᴘᴇ ᴇᴍᴘᴛʏ</b>\n"
                    f"<blockquote>▸ Title: {html.escape(res['title'])}\n"
                    f"▸ No chapters could be rebuilt.</blockquote>",
                )
        except Exception as e:
            log.error(f"rescrape_manga_by_id error ({manga_id}): {e}", exc_info=True)
            await _notify_log(
                bot,
                f"<b>✕ ʜᴅ ʀᴇsᴄʀᴀᴘᴇ ᴇʀʀᴏʀ</b>\n"
                f"<blockquote>▸ ID: <code>{html.escape(manga_id)}</code>\n"
                f"▸ Detail: <code>{html.escape(str(e)[:160])}</code></blockquote>",
            )


# ============================================================
# ◆ ENGINE 3: SMART SCOUT DISCOVERY (LOG CHANNEL CARDS)
# ============================================================
async def run_scout_discovery(
    bot: Bot,
    mode: str = "trending",
    limit: int = 5,
    trigger: str = "manual",
) -> int:
    """
    Scans Hentai20 & Manhwa18 for fresh Trending/Completed titles (10+ chapters),
    filters through the 4-layer shield, and posts Official Cover cards to Log Channel.
    """
    target_ch = await db.get_log_channel() or Config.OWNER_ID
    if not target_ch:
        return 0

    mode_key = "completed" if str(mode or "").strip().lower() == "completed" else "trending"
    sent_count = 0

    async with _scout_lock:
        try:
            h20_urls, m18_urls = await asyncio.gather(
                scrape_listing_urls("hentai20", mode=mode_key, limit=15),
                scrape_listing_urls("manhwa18", mode=mode_key, limit=15),
                return_exceptions=True,
            )
            list_a = h20_urls if isinstance(h20_urls, list) else []
            list_b = m18_urls if isinstance(m18_urls, list) else []

            # Interleave both sources for variety
            candidate_urls: List[str] = []
            max_len = max(len(list_a), len(list_b))
            for i in range(max_len):
                if i < len(list_a):
                    candidate_urls.append(list_a[i])
                if i < len(list_b):
                    candidate_urls.append(list_b[i])

            approved_cards: List[Dict[str, Any]] = []
            for url in candidate_urls:
                if len(approved_cards) >= limit:
                    break
                if not await db.is_scout_eligible(url):
                    continue

                res = await scrape_manga_url(url)
                if not res.get("ok"):
                    continue

                ch_count = len(res.get("chapters") or [])
                if ch_count < SCOUT_MIN_CHAPTERS:
                    continue

                card_data = {
                    "manga_link": res.get("url") or url,
                    "title": res.get("title") or "Untitled",
                    "source": res.get("source") or "unknown",
                    "status": res.get("status") or "Ongoing",
                    "chapters_count": ch_count,
                    "official_cover": res.get("official_cover") or "",
                    "synopsis": res.get("synopsis") or "",
                    "mode": mode_key,
                }
                scout_id = await db.save_scout_candidate(card_data)
                card_data["scout_id"] = scout_id
                approved_cards.append(card_data)
                await asyncio.sleep(1.0)

            if not approved_cards:
                if trigger == "manual":
                    await _notify_log(
                        bot,
                        f"<b>✦ ʀᴇɪ — sᴄᴏᴜᴛ ʀᴇᴘᴏʀᴛ</b>\n"
                        f"<blockquote>▸ Boss, I scanned both sources for <code>{mode_key}</code> titles, "
                        f"but no fresh {SCOUT_MIN_CHAPTERS}+ chapter Manhwas passed the duplicate shield.</blockquote>",
                    )
                return 0

            stats = await db.get_queue_stock_stats()
            ready_stock = stats["ready_with_banner"] + stats["ready_without_banner"]
            greeting = "Good morning, Boss." if trigger == "auto" else "Scout scan complete, Boss."
            await _notify_log(
                bot,
                f"<b>✦ ʀᴇɪ — sᴄᴏᴜᴛ ʀᴇᴘᴏʀᴛ ({mode_key.upper()})</b>\n"
                f"<blockquote>▸ {greeting} Current ready stock: <code>{ready_stock}</code>.\n"
                f"▸ Filtered <code>{len(approved_cards)}</code> high-potential titles below.\n"
                f"▸ Tap <b>＋ ᴀᴅᴅ ᴛᴏ ǫᴜᴇᴜᴇ</b> on any card to queue it for background dumping.</blockquote>",
            )
            await asyncio.sleep(1.5)

            for card in approved_cards:
                caption = format_scout_card(card)
                markup = kb_scout_card(
                    scout_id=card["scout_id"],
                    source_url=card["manga_link"],
                    stage="default",
                )
                cover_file = None
                if card.get("official_cover"):
                    cover_file = await download_cover_file(
                        card["official_cover"], source=card.get("source", "")
                    )

                try:
                    if cover_file:
                        await bot.send_photo(
                            chat_id=target_ch,
                            photo=cover_file,
                            caption=caption,
                            parse_mode="HTML",
                            reply_markup=markup,
                        )
                    else:
                        await bot.send_message(
                            chat_id=target_ch,
                            text=caption,
                            parse_mode="HTML",
                            reply_markup=markup,
                            disable_web_page_preview=True,
                        )
                    sent_count += 1
                except TelegramRetryAfter as e:
                    await asyncio.sleep(int(e.retry_after) + 2)
                except Exception as e:
                    log.warning(f"Failed to send scout card for {card['title']}: {e}")

                await asyncio.sleep(3.0)

        except Exception as e:
            log.error(f"run_scout_discovery error: {e}", exc_info=True)
        finally:
            gc.collect()

    return sent_count


async def _daily_scout_loop(bot: Bot) -> None:
    """Auto-runs Smart Scout once daily at 10:00 AM IST if ready stock is below 6."""
    log.info("Engine 3 (Daily 10:00 AM IST Smart Scout) started.")
    while True:
        try:
            now_ist = datetime.now(IST)
            today_key = now_ist.strftime("%Y-%m-%d")
            if now_ist.hour == 10 and now_ist.minute < 10:
                last_scout = str(await db.get_config("last_scout_date", "") or "")
                if last_scout != today_key:
                    await db.set_config("last_scout_date", today_key)
                    stats = await db.get_queue_stock_stats()
                    ready_stock = stats["ready_with_banner"] + stats["ready_without_banner"]
                    if ready_stock < SCOUT_STOCK_SKIP_THRESHOLD:
                        await run_scout_discovery(bot, mode="trending", limit=5, trigger="auto")
                    else:
                        log.info(f"Daily auto-scout skipped (ready stock {ready_stock} >= {SCOUT_STOCK_SKIP_THRESHOLD}).")
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error(f"Daily scout loop error: {e}", exc_info=True)
            await asyncio.sleep(60)


# ============================================================
# ◆ ENGINE LIFECYCLE MANAGEMENT
# ============================================================
def start_background_engines(bot: Bot) -> None:
    """Starts all 5 background autopilot, scout & disaster-recovery loops safely."""
    stop_background_engines()
    reset_dump_stop()
    _engine_tasks.append(asyncio.create_task(_pdf_dumper_loop(bot)))
    _engine_tasks.append(asyncio.create_task(_ist_scheduler_loop(bot)))
    _engine_tasks.append(asyncio.create_task(_ongoing_updater_loop(bot)))
    _engine_tasks.append(asyncio.create_task(_daily_scout_loop(bot)))
    _engine_tasks.append(asyncio.create_task(weekly_backup_loop(bot)))
    log.info("All 5 Autopilot, Smart Scout & Disaster-Recovery Background Engines are running.")


def stop_background_engines() -> None:
    """Cancels all running background tasks cleanly on shutdown."""
    request_dump_stop()
    for task in _engine_tasks:
        if not task.done():
            task.cancel()
    _engine_tasks.clear()
