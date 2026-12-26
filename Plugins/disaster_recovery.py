import asyncio
import gzip
import html
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from aiogram import Bot, Router
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, FSInputFile, Message
from bson import ObjectId

from config import Config, LOGGER
from database.database import db
from Plugins.banner_gen import generate_manhwa_banner
from Plugins.ui_helper import format_main_post_caption, kb_read_now

log = LOGGER(__name__)
router = Router(name="disaster_recovery")

IST = timezone(timedelta(hours=5, minutes=30))

# Collections included in the weekly / manual streaming backup
BACKUP_COLLECTIONS = (
    "recent_batches",
    "manga_chapters",
    "ongoing_tracker",
    "post_queue",
)

# Runtime state for resumable /rebuild_channel
_rebuild_task: Optional[asyncio.Task] = None
_rebuild_stop_event = asyncio.Event()


def _json_default(obj: Any) -> Any:
    """Safe JSON serializer for MongoDB BSON types (ObjectId, datetime, bytes)."""
    if isinstance(obj, ObjectId):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    return str(obj)


async def _send_log(bot: Bot, text_html: str) -> None:
    """Sends disaster-recovery alerts to Private Log Channel (fallback: Owner DM)."""
    target = await db.get_log_channel() or Config.OWNER_ID
    if not target:
        return
    try:
        await bot.send_message(
            chat_id=target,
            text=text_html,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as e:
        log.warning(f"DisasterRecovery log send failed: {e}")


# ============================================================
# ◆ 1. OOM-SAFE STREAMING .JSON.GZ BACKUP ENGINE
# ============================================================
async def run_streaming_backup(
    bot: Bot,
    target_chat_id: Optional[int] = None,
    trigger_label: str = "Weekly Auto",
) -> Tuple[bool, str]:
    """
    Streams core MongoDB collections line-by-line into a gzip-compressed NDJSON
    file on disk (<15 MB RAM even with 100k+ chapters), uploads to Log Channel
    (or target_chat_id), and deletes the temporary file.
    """
    dest = target_chat_id or await db.get_log_channel() or Config.OWNER_ID
    if not dest:
        return False, "No Log Channel or OWNER_ID configured."

    now_ist = datetime.now(IST)
    stamp = now_ist.strftime("%Y-%m-%d_%H-%M_IST")
    filename = f"rei_db_backup_{stamp}.ndjson.gz"
    tmp_path = os.path.join(tempfile.gettempdir(), filename)

    counts: Dict[str, int] = {}
    total_docs = 0

    try:
        with gzip.open(tmp_path, "wt", encoding="utf-8", compresslevel=6) as gz:
            meta = {
                "_meta": True,
                "created_at_ist": now_ist.isoformat(),
                "trigger": trigger_label,
                "collections": list(BACKUP_COLLECTIONS),
            }
            gz.write(json.dumps(meta, default=_json_default) + "\n")

            for col_name in BACKUP_COLLECTIONS:
                col = db.db[col_name]
                col_count = 0
                cursor = col.find({})
                async for doc in cursor:
                    record = {"_col": col_name, "doc": doc}
                    gz.write(json.dumps(record, default=_json_default, ensure_ascii=False) + "\n")
                    col_count += 1
                    total_docs += 1
                    if col_count % 500 == 0:
                        await asyncio.sleep(0)  # Yield to event loop
                counts[col_name] = col_count

        size_kb = max(1, os.path.getsize(tmp_path) // 1024)
        breakdown = "\n".join(
            f"▸ {col}: <code>{cnt}</code>" for col, cnt in counts.items()
        )
        caption = (
            f"<b>✦ ᴅᴀᴛᴀʙᴀsᴇ ʙᴀᴄᴋᴜᴘ ({html.escape(trigger_label)})</b>\n\n"
            f"<blockquote>"
            f"▸ ᴅᴀᴛᴇ: <code>{now_ist.strftime('%d %b %Y, %I:%M %p IST')}</code>\n"
            f"▸ ᴛᴏᴛᴀʟ ᴅᴏᴄs: <code>{total_docs}</code> | <code>{size_kb} KB</code>\n"
            f"{breakdown}"
            f"</blockquote>"
        )

        await bot.send_document(
            chat_id=dest,
            document=FSInputFile(tmp_path, filename=filename),
            caption=caption,
            parse_mode="HTML",
            disable_notification=True,
        )
        log.info(f"Streaming DB backup sent ({trigger_label}) | Docs: {total_docs} | {size_kb} KB")
        return True, f"{total_docs} docs ({size_kb} KB)"

    except Exception as e:
        log.error(f"run_streaming_backup failed: {e}", exc_info=True)
        return False, str(e)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


async def weekly_backup_loop(bot: Bot) -> None:
    """Background loop: runs a streaming DB backup every Sunday at 3:00 AM IST."""
    log.info("Engine 3 (Weekly Streaming DB Backup) started.")
    while True:
        try:
            now_ist = datetime.now(IST)
            # Sunday == 6, 03:00 AM IST window
            if now_ist.weekday() == 6 and now_ist.hour == 3 and now_ist.minute < 15:
                week_key = now_ist.strftime("%Y-W%W")
                last_week = await db.get_config("last_weekly_backup_key", "")
                if last_week != week_key:
                    ok, detail = await run_streaming_backup(bot, trigger_label="Weekly Auto")
                    if ok:
                        await db.set_config("last_weekly_backup_key", week_key)
                    else:
                        await _send_log(
                            bot,
                            f"<b>✕ ᴡᴇᴇᴋʟʏ ʙᴀᴄᴋᴜᴘ ғᴀɪʟᴇᴅ</b>\n"
                            f"<blockquote>▸ ᴇʀʀᴏʀ: <code>{html.escape(detail[:180])}</code></blockquote>",
                        )
            await asyncio.sleep(300)  # Check every 5 minutes
        except asyncio.CancelledError:
            break
        except Exception as e:
            log.error(f"weekly_backup_loop error: {e}", exc_info=True)
            await asyncio.sleep(300)


# ============================================================
# ◆ 2. RESUMABLE & FLOODWAIT-SAFE /REBUILD_CHANNEL ENGINE
# ============================================================
async def _post_single_rebuild_item(
    bot: Bot,
    target_ch: int,
    db_ch: Optional[int],
    doc: Dict[str, Any],
    redir: str,
) -> Tuple[bool, str]:
    """
    Posts one Manhwa to target_ch:
    - Fast Path: copy_message() from Private DB Channel Master Post + live caption override.
    - Legacy Path: 4-Tier Banner Fallback (banner_photo -> banner_msg_id -> official_cover -> text)
      + silent Master Post backfill into Private DB Channel.
    """
    batch_id = str(doc["_id"])
    title = str(doc.get("title") or "Untitled")
    manga_type = str(doc.get("manga_type") or "Manhwa")
    msg_ids = doc.get("message_ids") or []
    chapters = str(len(msg_ids))
    status = str(doc.get("manga_status") or "Ongoing")
    synopsis = str(
        doc.get("synopsis") or "Read all chapters in HD via the button below."
    )
    start_param = str(doc.get("start_param") or batch_id)

    caption = format_main_post_caption(
        title=title,
        manga_type=manga_type,
        chapters=chapters,
        status=status,
        synopsis=synopsis,
    )
    markup = kb_read_now(start_param, redirect_override=redir)

    master_msg_id = doc.get("master_post_msg_id")
    banner_ch = doc.get("banner_channel_id") or db_ch

    # ── FAST PATH: Direct copy_message() from Private DB Channel Master Post ──
    if master_msg_id and banner_ch:
        for attempt in range(3):
            try:
                await bot.copy_message(
                    chat_id=target_ch,
                    from_chat_id=int(banner_ch),
                    message_id=int(master_msg_id),
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
                return True, "master_copy"
            except TelegramRetryAfter as e:
                await asyncio.sleep(int(e.retry_after) + 2)
            except TelegramBadRequest as e:
                log.warning(f"Rebuild master copy failed for {batch_id}, falling back: {e}")
                break
            except Exception as e:
                log.warning(f"Rebuild master copy attempt {attempt + 1} error ({batch_id}): {e}")
                await asyncio.sleep(3)

    # ── LEGACY PATH: 4-Tier Banner Fallback ──
    # Tier 1: Saved banner_photo (rei-posting-bot file_id)
    photo_payload: Any = ""
    saved_banner = str(doc.get("banner_photo") or "").strip()
    if saved_banner and not saved_banner.startswith(("http://", "https://")):
        photo_payload = saved_banner

    # Tier 2: banner_msg_id in Private DB Channel (copy_message directly)
    b_mid = doc.get("banner_msg_id")
    if not photo_payload and b_mid and banner_ch:
        try:
            await bot.copy_message(
                chat_id=target_ch,
                from_chat_id=int(banner_ch),
                message_id=int(b_mid),
                caption=caption,
                parse_mode="HTML",
                reply_markup=markup,
            )
            return True, "db_banner_copy"
        except Exception as e:
            log.warning(f"Rebuild Tier-2 banner copy failed ({batch_id}): {e}")

    # Tier 3: Generate fresh HD banner from saved HTTP cover URL
    if not photo_payload and saved_banner.startswith(("http://", "https://")):
        try:
            from Plugins.scheduler import download_cover_bytes

            cover_bytes = await download_cover_bytes(
                saved_banner, source=str(doc.get("source") or "")
            )
            if cover_bytes:
                banner_bytes = await generate_manhwa_banner(
                    cover_bytes=cover_bytes,
                    title=title,
                    synopsis=synopsis,
                )
                if banner_bytes:
                    photo_payload = BufferedInputFile(banner_bytes, filename="banner.jpg")
        except Exception as e:
            log.warning(f"Rebuild Tier-3 auto-banner failed ({batch_id}): {e}")

    # Send Photo Post (Tier 1 or Tier 3)
    sent_msg = None
    if photo_payload:
        for attempt in range(3):
            try:
                sent_msg = await bot.send_photo(
                    chat_id=target_ch,
                    photo=photo_payload,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                    has_spoiler=True,
                )
                break
            except TelegramRetryAfter as e:
                await asyncio.sleep(int(e.retry_after) + 2)
            except TelegramBadRequest as e:
                log.warning(f"Rebuild send_photo failed ({batch_id}), using Tier-4 text: {e}")
                sent_msg = None
                break
            except Exception as e:
                log.warning(f"Rebuild send_photo attempt {attempt + 1} error ({batch_id}): {e}")
                await asyncio.sleep(3)

    if sent_msg:
        # Silently backfill Master Post into Private DB Channel for future 0ms rebuilds & banners
        new_fid = sent_msg.photo[-1].file_id if getattr(sent_msg, "photo", None) else ""
        if db_ch and new_fid:
            try:
                db_master = await bot.send_photo(
                    chat_id=int(db_ch),
                    photo=new_fid,
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                    has_spoiler=True,
                    disable_notification=True,
                )
                if db_master:
                    await db.recent_batches.update_one(
                        {"_id": batch_id},
                        {
                            "$set": {
                                "banner_photo": new_fid,
                                "banner_channel_id": int(db_ch),
                                "banner_msg_id": int(db_master.message_id),
                                "master_post_msg_id": int(db_master.message_id),
                            },
                            "$unset": {"fs_banner_file_id": ""},
                        },
                    )
            except Exception as e:
                log.warning(f"Rebuild DB backfill failed ({batch_id}): {e}")
        return True, "photo_fallback"

    # Tier 4: Zero-Crash Text Post Fallback
    for attempt in range(3):
        try:
            await bot.send_message(
                chat_id=target_ch,
                text=caption,
                parse_mode="HTML",
                reply_markup=markup,
                disable_web_page_preview=True,
            )
            return True, "text_fallback"
        except TelegramRetryAfter as e:
            await asyncio.sleep(int(e.retry_after) + 2)
        except Exception as e:
            log.error(f"Rebuild Tier-4 text post failed ({batch_id}): {e}")
            await asyncio.sleep(3)

    return False, "failed"


async def _rebuild_channel_worker(bot: Bot, target_ch: int, admin_chat_id: int) -> None:
    """Resumable, FloodWait-safe channel rebuilder with MongoDB checkpoints."""
    state_key = f"rebuild_state_{target_ch}"
    saved = await db.get_config(state_key, {}) or {}
    done_ids = set(saved.get("done_ids") or [])

    # Exclude unposted Manhwas still waiting in post_queue
    queued_ids = set()
    async for q in db.post_queue.find({}, {"manga_id": 1, "batch_id": 1}):
        if q.get("manga_id"):
            queued_ids.add(str(q["manga_id"]))
        if q.get("batch_id"):
            queued_ids.add(str(q["batch_id"]))

    # Fetch all posted Manhwas in oldest-to-newest order
    cursor = db.recent_batches.find(
        {"message_ids.0": {"$exists": True}}
    ).sort("created_at", 1)
    all_docs: List[Dict[str, Any]] = []
    async for doc in cursor:
        bid = str(doc["_id"])
        if bid not in queued_ids:
            all_docs.append(doc)

    total = len(all_docs)
    pending = [d for d in all_docs if str(d["_id"]) not in done_ids]

    if not pending:
        await bot.send_message(
            chat_id=admin_chat_id,
            text=(
                "<b>✓ ʀᴇʙᴜɪʟᴅ ᴀʟʀᴇᴀᴅʏ ᴄᴏᴍᴘʟᴇᴛᴇ</b>\n\n"
                f"<blockquote>▸ ᴛᴀʀɢᴇᴛ: <code>{target_ch}</code>\n"
                f"▸ ᴀʟʟ <code>{total}</code> ᴍᴀɴʜᴡᴀs ᴀʀᴇ ᴀʟʀᴇᴀᴅʏ ᴘᴏsᴛᴇᴅ.</blockquote>"
            ),
            parse_mode="HTML",
        )
        return

    db_ch = await db.get_db_channel()
    redir = await db.get_redirect_base_url()
    posted_now = 0
    failed_ids: List[str] = []

    await bot.send_message(
        chat_id=admin_chat_id,
        text=(
            "<b>↻ ᴄʜᴀɴɴᴇʟ ʀᴇʙᴜɪʟᴅ sᴛᴀʀᴛᴇᴅ</b>\n\n"
            f"<blockquote>"
            f"▸ ᴛᴀʀɢᴇᴛ: <code>{target_ch}</code>\n"
            f"▸ ᴘᴇɴᴅɪɴɢ: <code>{len(pending)}/{total}</code> (ʀᴇsᴜᴍᴀʙʟᴇ)\n"
            f"▸ ᴘᴀᴄɪɴɢ: <code>5s / post</code> (ꜰʟᴏᴏᴅᴡᴀɪᴛ-sᴀꜰᴇ)\n"
            f"▸ sᴇɴᴅ <code>/stop_rebuild</code> ᴛᴏ ᴘᴀᴜsᴇ ᴀɴʏᴛɪᴍᴇ."
            f"</blockquote>"
        ),
        parse_mode="HTML",
    )

    try:
        for doc in pending:
            if _rebuild_stop_event.is_set():
                await bot.send_message(
                    chat_id=admin_chat_id,
                    text=(
                        "<b>✕ ʀᴇʙᴜɪʟᴅ ᴘᴀᴜsᴇᴅ</b>\n\n"
                        f"<blockquote>"
                        f"▸ ᴘʀᴏɢʀᴇss sᴀᴠᴇᴅ: <code>{len(done_ids)}/{total}</code>\n"
                        f"▸ ʀᴜɴ <code>/rebuild_channel {target_ch}</code> ᴛᴏ ʀᴇsᴜᴍᴇ."
                        f"</blockquote>"
                    ),
                    parse_mode="HTML",
                )
                return

            bid = str(doc["_id"])
            ok, mode = await _post_single_rebuild_item(bot, target_ch, db_ch, doc, redir)
            if ok:
                done_ids.add(bid)
                posted_now += 1
                await db.set_config(state_key, {"done_ids": list(done_ids)})
            else:
                failed_ids.append(bid)

            await asyncio.sleep(5)  # Safe anti-spam pacing for new channels

        # Clear checkpoint when fully finished
        if not failed_ids:
            await db.set_config(state_key, {"done_ids": []})

        failed_note = (
            f"\n▸ ꜰᴀɪʟᴇᴅ: <code>{', '.join(failed_ids[:10])}</code>"
            if failed_ids
            else ""
        )
        summary = (
            "<b>✓ ᴄʜᴀɴɴᴇʟ ʀᴇʙᴜɪʟᴅ ᴄᴏᴍᴘʟᴇᴛᴇ</b>\n\n"
            f"<blockquote>"
            f"▸ ᴛᴀʀɢᴇᴛ: <code>{target_ch}</code>\n"
            f"▸ ᴘᴏsᴛᴇᴅ: <code>{posted_now}</code> | ᴛᴏᴛᴀʟ: <code>{len(done_ids)}/{total}</code>"
            f"{failed_note}"
            f"</blockquote>"
        )
        await bot.send_message(chat_id=admin_chat_id, text=summary, parse_mode="HTML")
        await _send_log(bot, summary)

    except asyncio.CancelledError:
        log.info(f"Rebuild worker cancelled cleanly ({len(done_ids)}/{total} saved).")
    except Exception as e:
        log.error(f"_rebuild_channel_worker crashed: {e}", exc_info=True)
        await bot.send_message(
            chat_id=admin_chat_id,
            text=(
                "<b>✕ ʀᴇʙᴜɪʟᴅ ɪɴᴛᴇʀʀᴜᴘᴛᴇᴅ</b>\n\n"
                f"<blockquote>▸ ᴘʀᴏɢʀᴇss sᴀᴠᴇᴅ: <code>{len(done_ids)}/{total}</code>\n"
                f"▸ ᴇʀʀᴏʀ: <code>{html.escape(str(e)[:160])}</code></blockquote>"
            ),
            parse_mode="HTML",
        )


# ============================================================
# ◆ 3. ADMIN COMMANDS (/backup, /rebuild_channel, /stop_rebuild)
# ============================================================
@router.message(Command("backup"))
async def cmd_backup(message: Message) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    status_msg = await message.reply(
        "<blockquote>↻ ᴄʀᴇᴀᴛɪɴɢ sᴛʀᴇᴀᴍɪɴɢ ᴅᴀᴛᴀʙᴀsᴇ ʙᴀᴄᴋᴜᴘ...</blockquote>",
        parse_mode="HTML",
    )
    log_ch = await db.get_log_channel()
    ok, detail = await run_streaming_backup(
        bot=message.bot,
        target_chat_id=log_ch or message.chat.id,
        trigger_label="Manual",
    )
    dest_label = "ʟᴏɢ ᴄʜᴀɴɴᴇʟ" if log_ch else "ᴅᴍ"
    if ok:
        await status_msg.edit_text(
            f"<b>✓ ʙᴀᴄᴋᴜᴘ ᴄᴏᴍᴘʟᴇᴛᴇ</b>\n\n"
            f"<blockquote>▸ ᴇxᴘᴏʀᴛᴇᴅ: <code>{html.escape(detail)}</code>\n"
            f"▸ sᴇɴᴛ ᴛᴏ: <code>{dest_label}</code></blockquote>",
            parse_mode="HTML",
        )
    else:
        await status_msg.edit_text(
            f"<b>✕ ʙᴀᴄᴋᴜᴘ ғᴀɪʟᴇᴅ</b>\n\n"
            f"<blockquote>▸ ᴇʀʀᴏʀ: <code>{html.escape(detail[:180])}</code></blockquote>",
            parse_mode="HTML",
        )


@router.message(Command("rebuild_channel"))
async def cmd_rebuild_channel(message: Message) -> None:
    global _rebuild_task
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    if _rebuild_task and not _rebuild_task.done():
        await message.reply(
            "<b>✕ ʀᴇʙᴜɪʟᴅ ᴀʟʀᴇᴀᴅʏ ʀᴜɴɴɪɴɢ</b>\n\n"
            "<blockquote>▸ sᴇɴᴅ <code>/stop_rebuild</code> ᴛᴏ ᴘᴀᴜsᴇ ᴛʜᴇ ᴀᴄᴛɪᴠᴇ ᴊᴏʙ.</blockquote>",
            parse_mode="HTML",
        )
        return

    parts = (message.text or "").split(maxsplit=1)
    target_ch: Optional[int] = None
    if len(parts) > 1:
        raw_id = parts[1].strip()
        if raw_id.lstrip("-").isdigit():
            target_ch = int(raw_id)
    if not target_ch:
        target_ch = await db.get_main_channel()

    if not target_ch:
        await message.reply(
            "<b>✕ ɴᴏ ᴛᴀʀɢᴇᴛ ᴄʜᴀɴɴᴇʟ</b>\n\n"
            "<blockquote>▸ ᴜsᴀɢᴇ: <code>/rebuild_channel -100xxxxxxxxxx</code></blockquote>",
            parse_mode="HTML",
        )
        return

    _rebuild_stop_event.clear()
    _rebuild_task = asyncio.create_task(
        _rebuild_channel_worker(message.bot, target_ch, message.chat.id)
    )


@router.message(Command("stop_rebuild"))
async def cmd_stop_rebuild(message: Message) -> None:
    if not message.from_user or not db.is_admin(message.from_user.id):
        return

    if not _rebuild_task or _rebuild_task.done():
        await message.reply(
            "<b>◈ ɴᴏ ᴀᴄᴛɪᴠᴇ ʀᴇʙᴜɪʟᴅ</b>\n\n"
            "<blockquote>▸ ᴛʜᴇʀᴇ ɪs ɴᴏ ʀᴜɴɴɪɴɢ ᴄʜᴀɴɴᴇʟ ʀᴇʙᴜɪʟᴅ ᴛᴏ sᴛᴏᴘ.</blockquote>",
            parse_mode="HTML",
        )
        return

    _rebuild_stop_event.set()
    await message.reply(
        "<blockquote>↻ ᴘᴀᴜsɪɴɢ ʀᴇʙᴜɪʟᴅ ᴀꜰᴛᴇʀ ᴄᴜʀʀᴇɴᴛ ᴘᴏsᴛ (ᴘʀᴏɢʀᴇss ɪs sᴀᴠᴇᴅ)...</blockquote>",
        parse_mode="HTML",
    )
