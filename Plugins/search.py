import logging
import asyncio
import re
import tempfile
import gc
from pathlib import Path
from typing import Optional
from PIL import Image, ImageOps

from pyrogram import Client, filters, enums
from pyrogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    InlineQueryResultPhoto
)
from config import Config
from Plugins.downloading import Downloader
from database.database import Seishiro
from Plugins.helper import (
    user_states, user_data, WAITING_CHAPTER_INPUT, check_share_gate
)

logger = logging.getLogger(__name__)

PDF_CAPTION = "𝗠𝗔𝗜𝗡 𝗖𝗛𝗔𝗡𝗡𝗘𝗟 : @ManhwaFlixHub"
MAX_THUMB_BYTES = 200 * 1024

# Base Registry
SITES = {}

try:
    from Plugins.Sites.mangadex import MangaDexAPI
    SITES["MangaDex"] = MangaDexAPI
except Exception as e:
    logger.error(f"MangaDex binding error: {e}")

try:
    from Plugins.Sites.hentai20 import Hentai20API
    SITES["Hentai20"] = Hentai20API
except Exception as e:
    logger.error(f"Hentai20 binding error: {e}")

try:
    from Plugins.Sites.manhwa18 import Manhwa18API
    SITES["Manhwa18"] = Manhwa18API
except Exception as e:
    logger.error(f"Manhwa18 binding error: {e}")

try:
    from Plugins.Sites.hentai18 import Hentai18API
    SITES["Hentai18"] = Hentai18API
except Exception as e:
    logger.error(f"Hentai18 binding error: {e}")


def get_api_class(source):
    return SITES.get(source)


async def _is_admin_user(user_id: int) -> bool:
    return (user_id == Config.USER_ID) or bool(await Seishiro.is_admin(user_id))


async def _send_lock_message(client, user_id):
    from Plugins.start import _build_lock_caption, _build_lock_buttons
    bot_username = client.me.username
    await client.send_message(
        chat_id=user_id,
        text=_build_lock_caption(),
        reply_markup=_build_lock_buttons(bot_username),
        parse_mode=enums.ParseMode.HTML
    )


def _chapter_sort_key(ch: dict) -> float:
    try:
        nums = re.findall(r'\d+\.?\d*', str(ch.get('chapter', '0')))
        return float(nums[0]) if nums else 0.0
    except Exception:
        return 0.0


def _format_clean_filename(manga_title: str, chapter_num: str, ext: str = ".pdf") -> str:
    clean_chap = re.sub(r'[^0-9A-Za-z._-]+', '', str(chapter_num or '0')).strip() or "0"
    clean_title = re.sub(r'\[[^\]]*\]', '', str(manga_title or 'Unknown'))
    clean_title = re.sub(r'@\S+', '', clean_title)
    clean_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '', clean_title)
    clean_title = " ".join(clean_title.split()).strip(" .-_") or "Unknown"

    prefix = f"[Ch-{clean_chap}] "
    max_title_len = max(20, 140 - len(prefix) - len(ext))
    clean_title = clean_title[:max_title_len].rstrip(" .-_")
    return f"{prefix}{clean_title}{ext}"


def _build_cover_thumb(cover_path: Path, out_path: Path) -> Optional[Path]:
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

            fitted = ImageOps.fit(rgb, (320, 320), method=Image.Resampling.LANCZOS, centering=(0.5, 0.25))
            if rgb is not raw:
                rgb.close()

            for q in (90, 82, 74, 65, 55):
                fitted.save(out_path, "JPEG", quality=q, optimize=True)
                if out_path.exists() and out_path.stat().st_size <= MAX_THUMB_BYTES:
                    break
        return out_path if out_path.exists() else None
    except Exception as e:
        logger.warning(f"Cover thumbnail build failed: {e}")
        return None
    finally:
        if fitted is not None:
            try:
                fitted.close()
            except Exception:
                pass
        gc.collect()


async def _build_and_send_chapter(client, user_id: int, api_class, info: dict, chapter: dict, fmt: str, downloader: Downloader) -> bool:
    """Unified, non-blocking, seamless PDF/CBZ builder & sender for all manual downloads."""
    async with api_class(Config) as api:
        image_urls = await api.get_chapter_images(chapter['id'])
        source_headers = getattr(api, 'headers', None)

    if not image_urls:
        return False

    title = info.get('title', 'Unknown')
    chap_num = str(chapter.get('chapter', '0')).strip()
    ext = ".cbz" if fmt.lower() == "cbz" else ".pdf"

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        pages_dir = tmp_root / "pages"
        pages_dir.mkdir(exist_ok=True)

        # Download & resize cover outside pages_dir so it never leaks into PDF pages
        thumb_path = None
        cover_url = info.get('cover_url')
        if cover_url:
            raw_cover = tmp_root / "cover.jpg"
            if await downloader.download_cover(cover_url, raw_cover, headers=source_headers):
                thumb_path = await asyncio.to_thread(_build_cover_thumb, raw_cover, tmp_root / "thumb.jpg")

        ok = await downloader.download_images(image_urls, pages_dir, headers=source_headers)
        if not ok:
            return False

        quality = await Seishiro.get_config("image_quality")
        watermark = await Seishiro.get_watermark()
        pdf_password = await Seishiro.get_config("pdf_password")

        base_file = await downloader.create_chapter_file_async(
            chapter_dir=pages_dir,
            manga_title=title,
            chapter_num=chap_num,
            chapter_title=chapter.get('title', ''),
            file_type=fmt,
            quality=quality,
            watermark=watermark,
            password=pdf_password
        )

        if not base_file or not base_file.exists():
            return False

        final_path = tmp_root / _format_clean_filename(title, chap_num, ext)
        if base_file != final_path:
            if final_path.exists():
                final_path.unlink(missing_ok=True)
            base_file.rename(final_path)

        await client.send_document(
            chat_id=user_id,
            document=str(final_path),
            thumb=str(thumb_path) if thumb_path and thumb_path.exists() else None,
            caption=PDF_CAPTION
        )

    gc.collect()
    return True


ITEMS_PER_PAGE = 10
MAX_RESULTS_PER_SOURCE = 5
MAX_TOTAL_RESULTS = 20
SESSION_TTL_SECONDS = 24 * 3600
DUMMY_COVER = "https://dummyimage.com/150x200/2b2b2b/ffffff.jpg&text=No+Cover"


async def get_session(user_id) -> dict:
    data = await Seishiro.get_temp_cache(f"sess_{user_id}")
    return data or {}


async def update_session(user_id, **kwargs) -> dict:
    session = await get_session(user_id)
    session.update(kwargs)
    await Seishiro.set_temp_cache(f"sess_{user_id}", session, ttl=SESSION_TTL_SECONDS)
    return session


async def _search_one_source(source_name, api_class, query, timeout=6):
    try:
        async with api_class(Config) as api:
            results = await asyncio.wait_for(api.search_manga(query), timeout=timeout)
        return source_name, (results or [])
    except Exception as e:
        logger.error(f"Search failure on node {source_name}: {e}")
        return source_name, []


async def _fetch_and_parse_chapters(api_class, source, manga_id, info):
    all_chapters = []
    async with api_class(Config) as api:
        fetched = await api.get_manga_chapters(manga_id)
        if fetched:
            all_chapters.extend(fetched)
    return all_chapters


# ==========================================
# ◈ FAST RE-SCRAPE FROM CHAPTER 1 (/rescrape)
# ==========================================
SUPPORTED_RESCRAPE_HOSTS = (
    "mangadex", "hentai20", "mangaforest", "webcentral",
    "mangakakalot", "allmanga", "manhwa18", "hentai18"
)


@Client.on_message(filters.command("rescrape") & filters.private)
async def rescrape_command_handler(client, message):
    if not await _is_admin_user(message.from_user.id):
        await message.reply("❌ <b>Admin only command.</b>", parse_mode=enums.ParseMode.HTML)
        return

    parts = message.text.split()
    if len(parts) < 2:
        await message.reply(
            "<blockquote><b>◈ FAST RE-SCRAPE</b></blockquote>\n\n"
            "<blockquote><b>Usage:</b>\n"
            "• <code>/rescrape &lt;series_url&gt;</code> <i>(All chapters from Ch 1)</i>\n"
            "• <code>/rescrape &lt;series_url&gt; 1-37</code> <i>(Specific range)</i></blockquote>",
            parse_mode=enums.ParseMode.HTML
        )
        return

    manga_link = parts[1].strip()
    if not any(h in manga_link.lower() for h in SUPPORTED_RESCRAPE_HOSTS):
        await message.reply(
            "❌ <b>Unsupported URL.</b>\n"
            "<blockquote>Supported: MangaDex, Hentai20, MangaForest, WebCentral, Mangakakalot, AllManga, Manhwa18, Hentai18</blockquote>",
            parse_mode=enums.ParseMode.HTML
        )
        return

    ch_start: Optional[float] = None
    ch_end: Optional[float] = None
    range_label = "Chapter 1 → Latest (All)"

    if len(parts) >= 3:
        raw_range = parts[2].strip()
        try:
            if "-" in raw_range:
                s_str, e_str = raw_range.split("-", 1)
                ch_start, ch_end = float(s_str), float(e_str)
                if ch_start > ch_end:
                    ch_start, ch_end = ch_end, ch_start
                range_label = f"Ch {s_str} → Ch {e_str}"
            else:
                val = float(raw_range)
                ch_start, ch_end = val, val
                range_label = f"Ch {raw_range} only"
        except ValueError:
            await message.reply(
                "❌ <b>Invalid range format.</b> Use <code>1-37</code> or a single number like <code>5</code>.",
                parse_mode=enums.ParseMode.HTML
            )
            return

    added = await Seishiro.add_to_queue(
        manga_link=manga_link,
        banner_file_id="",
        force_rescrape=True,
        ch_start=ch_start,
        ch_end=ch_end,
        priority=1,
    )

    if not added:
        await message.reply("❌ <b>Database error while queueing re-scrape.</b>", parse_mode=enums.ParseMode.HTML)
        return

    # Kick worker immediately if idle so admin doesn't wait for the scheduler sleep interval
    started_now = False
    bot_instance = getattr(client, "bot_instance", None)
    if bot_instance and not bot_instance.processing:
        next_item = await Seishiro.get_next_in_queue()
        if next_item:
            bot_instance.abort_event.clear()
            bot_instance.active_queue_task = asyncio.create_task(bot_instance.process_queue_item(next_item))
            started_now = True

    status_line = "⚡ Started immediately" if started_now else "⏳ Queued with high priority (starts after active job)"
    await message.reply(
        f"<blockquote><b>◈ RE-SCRAPE QUEUED</b></blockquote>\n\n"
        f"<blockquote>❑ <b>Link:</b> <code>{manga_link}</code>\n"
        f"❑ <b>Range:</b> <i>{range_label}</i>\n"
        f"❑ <b>Order:</b> <i>Strict Ascending (Ch 1 → End)</i>\n"
        f"❑ <b>Status:</b> <i>{status_line}</i></blockquote>\n\n"
        f"<i>Use /stop anytime to abort and clear the queue.</i>",
        parse_mode=enums.ParseMode.HTML
    )


# ==========================================
# ◈ SEARCH & MANUAL DOWNLOAD FLOWS
# ==========================================
@Client.on_message(filters.command("search") & filters.private)
async def search_command_handler(client, message):
    logger.info(f"Standard search hit by user: {message.from_user.id}")
    if not await check_share_gate(message.from_user.id):
        await _send_lock_message(client, message.from_user.id)
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.reply("usage: /search <query>")
        return
    query = parts[1].strip()
    status_msg = await message.reply(f"<i>searching all sources for \"{query}\"...</i>")

    tasks = [_search_one_source(name, cls, query) for name, cls in SITES.items() if cls is not None]
    results_per_source = await asyncio.gather(*tasks)
    combined = []
    for source_name, results in results_per_source:
        for m in results[:MAX_RESULTS_PER_SOURCE]:
            combined.append((source_name, m))

    if not combined:
        await status_msg.edit_text(f"no results found for <code>{query}</code>.")
        return

    combined = combined[:MAX_TOTAL_RESULTS]
    await update_session(message.from_user.id, search_results=combined)
    buttons = [[InlineKeyboardButton(f"[{s}] {m['title']}"[:55], callback_data=f"viewres_{idx}")] for idx, (s, m) in enumerate(combined)]
    buttons.append([InlineKeyboardButton("⌂ Home", callback_data="start_menu"), InlineKeyboardButton("⬡ Close", callback_data="stats_close")])
    await status_msg.edit_text("<b>Search Results:</b>", reply_markup=InlineKeyboardMarkup(buttons))


@Client.on_callback_query(filters.regex("^viewres_"))
async def view_search_result_cb(client, callback_query):
    if not await check_share_gate(callback_query.from_user.id):
        await callback_query.answer("Please unlock the bot first.", show_alert=True)
        await _send_lock_message(client, callback_query.from_user.id)
        return
    session = await get_session(callback_query.from_user.id)
    results = session.get('search_results')
    if not results:
        await callback_query.answer("Session expired, search again.", show_alert=True)
        return
    idx = int(callback_query.data.split("_")[1])
    source, m = results[idx]
    api_class = get_api_class(source)

    await callback_query.answer("Loading...")

    async with api_class(Config) as api:
        info = await api.get_manga_info(m['id'])

    if not info:
        await callback_query.answer("Manga not found.", show_alert=True)
        return

    chapters = await _fetch_and_parse_chapters(api_class, source, m['id'], info)
    if not chapters:
        try:
            await callback_query.message.delete()
        except Exception:
            pass
        await client.send_message(
            chat_id=callback_query.from_user.id,
            text=(
                f"<b>{info.get('title', 'Unknown')}</b>\n\n"
                f"<blockquote>◆ No chapters available on <b>{source}</b> right now.</blockquote>\n"
                f"Try a different source or search again."
            ),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◈ Search", switch_inline_query_current_chat="")]]),
            parse_mode=enums.ParseMode.HTML
        )
        return

    default_fmt = await Seishiro.get_config("file_type", "pdf")
    await update_session(callback_query.from_user.id, ctx={'source': source, 'manga_id': m['id'], 'info': info, 'format': default_fmt})
    await render_manga_page(client, callback_query, callback_query.from_user.id, source, m['id'], info, default_fmt, page=0, is_first_load=True)


async def render_manga_page(client, callback_query, user_id, source, manga_id, info, fmt='pdf', page=0, is_first_load=False):
    fmt_upper = fmt.upper()
    title = info.get('title', 'Unknown')
    short_title = title[:20] + "..." if len(title) > 20 else title
    status = info.get('status', 'Unknown')

    caption = (
        f"<b>{title}</b>\n\n"
        f"╭──〔 <b>{short_title} ✦</b> 〕──╮\n"
        f"<blockquote>❖ <b>Status:</b> <i>{status}</i>\n"
        f"❖ <b>Source:</b> <i>{source}</i>\n"
        f"❖ <b>Format:</b> <i>{fmt_upper}</i></blockquote>\n\n"
        f"╭──〔 <b>Download Guide</b> 〕──╮\n"
        f"<blockquote>➤ <b>Multiple Chapters:</b> <i>Click Download Chapters to enter a range like 10-20.</i>\n"
        f"➤ <b>Full Manga:</b> <i>Click Download All.</i></blockquote>"
    )

    pdf_label = "• PDF" if fmt == "pdf" else "◇ PDF"
    cbz_label = "• CBZ" if fmt == "cbz" else "◇ CBZ"

    buttons = [
        [
            InlineKeyboardButton(pdf_label, callback_data="fmt_pdf"),
            InlineKeyboardButton(cbz_label, callback_data="fmt_cbz")
        ],
        [InlineKeyboardButton("Download Chapters", callback_data="dl_chapters_prompt")],
        [InlineKeyboardButton("Download All", callback_data="dl_all")],
        [
            InlineKeyboardButton("← Back", callback_data="start_menu"),
            InlineKeyboardButton("⌂ Home", callback_data="start_menu"),
            InlineKeyboardButton("⬡ Close", callback_data="stats_close")
        ]
    ]

    markup = InlineKeyboardMarkup(buttons)
    cover_url = info.get('cover_url') or DUMMY_COVER

    if is_first_load:
        try:
            await callback_query.message.delete()
        except Exception:
            pass
        await client.send_photo(chat_id=user_id, photo=cover_url, caption=caption, reply_markup=markup, parse_mode=enums.ParseMode.HTML)
    else:
        try:
            await callback_query.edit_message_caption(caption=caption, reply_markup=markup, parse_mode=enums.ParseMode.HTML)
        except Exception:
            await client.send_photo(chat_id=user_id, photo=cover_url, caption=caption, reply_markup=markup, parse_mode=enums.ParseMode.HTML)


@Client.on_callback_query(filters.regex("^fmt_"))
async def fmt_toggle_cb(client, callback_query):
    if not await check_share_gate(callback_query.from_user.id):
        await callback_query.answer("Please unlock the bot first.", show_alert=True)
        await _send_lock_message(client, callback_query.from_user.id)
        return
    new_fmt = callback_query.data.split("_")[1]
    session = await get_session(callback_query.from_user.id)
    ctx = session.get('ctx')
    if not ctx:
        await callback_query.answer("Session expired.", show_alert=True)
        return
    ctx['format'] = new_fmt
    await update_session(callback_query.from_user.id, ctx=ctx)
    await callback_query.answer(f"Format set to {new_fmt.upper()}")
    await render_manga_page(client, callback_query, callback_query.from_user.id, ctx['source'], ctx['manga_id'], ctx['info'], new_fmt, page=0, is_first_load=False)


# --- STOP DOWNLOAD BUTTON ---
def get_stop_markup():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⛔ Stop Download", callback_data="stop_dl")]])


def is_stopped(user_id):
    return bool(user_data.get(user_id, {}).get("stop_download"))


def clear_stop_flag(user_id):
    user_data.setdefault(user_id, {})["stop_download"] = False


@Client.on_callback_query(filters.regex("^stop_dl$"))
async def stop_download_cb(client, callback_query):
    user_id = callback_query.from_user.id
    user_data.setdefault(user_id, {})["stop_download"] = True
    await callback_query.answer("Stopping download...", show_alert=False)
    try:
        await callback_query.edit_message_text("⛔ <i>Download stopped by user.</i>", parse_mode=enums.ParseMode.HTML)
    except Exception:
        pass


def state_filter(_, __, message):
    return bool(user_states.get(message.from_user.id) == WAITING_CHAPTER_INPUT)


waiting_chapter_filter = filters.create(state_filter)


@Client.on_message(filters.private & filters.text & waiting_chapter_filter, group=1)
async def chapter_input_handler(client, message):
    if not await check_share_gate(message.from_user.id):
        await _send_lock_message(client, message.from_user.id)
        return
    user_id = message.from_user.id
    user_states[user_id] = None

    user_input = message.text.strip()
    session = await get_session(user_id)
    ctx = session.get('ctx')

    if not ctx:
        await message.reply("Session expired, please search again.")
        return

    source = ctx['source']
    manga_id = ctx['manga_id']
    info = ctx['info']
    fmt = ctx.get('format', 'pdf')

    api_class = get_api_class(source)
    all_chapters = await _fetch_and_parse_chapters(api_class, source, manga_id, info)

    if not all_chapters:
        await message.reply(
            f"<b>{info.get('title', 'Unknown')}</b>\n\n"
            f"<blockquote>◆ Could not fetch chapters right now on <b>{source}</b>.</blockquote>",
            parse_mode=enums.ParseMode.HTML
        )
        return

    try:
        if "-" in user_input:
            start, end = map(float, user_input.split("-", 1))
            if start > end:
                start, end = end, start
            selected_chapters = [ch for ch in all_chapters if start <= _chapter_sort_key(ch) <= end]
        else:
            target = float(user_input)
            selected_chapters = [ch for ch in all_chapters if _chapter_sort_key(ch) == target]
    except ValueError:
        await message.reply("❌ Invalid format. Please send a single number (e.g., 5) or a range (e.g., 10-20).")
        return

    if not selected_chapters:
        chapter_nums = sorted({_chapter_sort_key(ch) for ch in all_chapters})
        if chapter_nums:
            lo, hi = chapter_nums[0], chapter_nums[-1]
            lo_str = str(int(lo)) if lo == int(lo) else str(lo)
            hi_str = str(int(hi)) if hi == int(hi) else str(hi)
            await message.reply(
                f"◆ No chapters found matching <code>{user_input}</code>.\n\n"
                f"<blockquote>This manga has chapters from <b>{lo_str}</b> to <b>{hi_str}</b> "
                f"({len(chapter_nums)} total).</blockquote>",
                parse_mode=enums.ParseMode.HTML
            )
        else:
            await message.reply("❌ No chapters found matching that input.")
        return

    selected_chapters = sorted(selected_chapters, key=_chapter_sort_key)
    clear_stop_flag(user_id)
    total = len(selected_chapters)
    status_msg = await message.reply(
        f"╭──〔 <b>Downloading</b> 〕──╮\n"
        f"<blockquote>◈ <b>Manga:</b> <i>{info.get('title', 'Unknown')}</i>\n"
        f"◈ <b>Chapters:</b> <i>{total}</i>\n"
        f"◈ <b>Progress:</b> <i>0/{total}</i></blockquote>",
        reply_markup=get_stop_markup(),
        parse_mode=enums.ParseMode.HTML
    )

    done = 0
    try:
        async with Downloader(Config) as downloader:
            for chapter in selected_chapters:
                if is_stopped(user_id):
                    break

                await _build_and_send_chapter(client, user_id, api_class, info, chapter, fmt, downloader)
                done += 1

                try:
                    await status_msg.edit_text(
                        f"╭──〔 <b>Downloading</b> 〕──╮\n"
                        f"<blockquote>◈ <b>Manga:</b> <i>{info.get('title', 'Unknown')}</i>\n"
                        f"◈ <b>Chapters:</b> <i>{total}</i>\n"
                        f"◈ <b>Progress:</b> <i>{done}/{total}</i></blockquote>",
                        reply_markup=get_stop_markup(),
                        parse_mode=enums.ParseMode.HTML
                    )
                except Exception:
                    pass

                await asyncio.sleep(0.3)

        if not is_stopped(user_id):
            await status_msg.delete()
        clear_stop_flag(user_id)
    except Exception as e:
        logger.error(f"Download chapters failed: {e}")
        await status_msg.edit_text(f"error downloading chapters: {e}")


@Client.on_callback_query(filters.regex("^dl_chapters_prompt$"))
async def dl_chapters_prompt_cb(client, callback_query):
    if not await check_share_gate(callback_query.from_user.id):
        await callback_query.answer("Please unlock the bot first.", show_alert=True)
        await _send_lock_message(client, callback_query.from_user.id)
        return
    user_id = callback_query.from_user.id
    user_states[user_id] = WAITING_CHAPTER_INPUT

    prompt_text = (
        "╭──〔 <b>Download Chapters</b> 〕──╮\n"
        "<blockquote><b>Send the chapter number you want to download.</b>\n"
        "You can send a single chapter or a range.\n\n"
        "❖ <b>Examples:</b>\n"
        "  <code>5</code> <i>( Chapter 5 )</i>\n"
        "  <code>10-20</code> <i>( Chapters 10 to 20 )</i></blockquote>"
    )
    await callback_query.answer()
    await client.send_message(chat_id=user_id, text=prompt_text, parse_mode=enums.ParseMode.HTML)


@Client.on_callback_query(filters.regex("^dl_all$"))
async def dl_all_cb(client, callback_query):
    if not await check_share_gate(callback_query.from_user.id):
        await callback_query.answer("Please unlock the bot first.", show_alert=True)
        await _send_lock_message(client, callback_query.from_user.id)
        return
    await callback_query.answer("Fetching all chapters...", show_alert=False)
    session = await get_session(callback_query.from_user.id)
    ctx = session.get('ctx')
    if not ctx:
        await callback_query.answer("Session expired, please search again.", show_alert=True)
        return

    source = ctx['source']
    manga_id = ctx['manga_id']
    info = ctx['info']
    fmt = ctx.get('format', 'pdf')
    user_id = callback_query.from_user.id

    api_class = get_api_class(source)
    all_chapters = await _fetch_and_parse_chapters(api_class, source, manga_id, info)

    if not all_chapters:
        await callback_query.answer("No chapters found for this manga.", show_alert=True)
        return

    clear_stop_flag(user_id)
    ordered_chapters = sorted(all_chapters, key=_chapter_sort_key)
    total = len(ordered_chapters)
    status_msg = await callback_query.message.reply(
        f"╭──〔 <b>Downloading All</b> 〕──╮\n"
        f"<blockquote>◈ <b>Manga:</b> <i>{info.get('title', 'Unknown')}</i>\n"
        f"◈ <b>Chapters:</b> <i>{total}</i>\n"
        f"◈ <b>Progress:</b> <i>0/{total}</i></blockquote>",
        reply_markup=get_stop_markup(),
        parse_mode=enums.ParseMode.HTML
    )

    done = 0
    try:
        async with Downloader(Config) as downloader:
            for chapter in ordered_chapters:
                if is_stopped(user_id):
                    break

                await _build_and_send_chapter(client, user_id, api_class, info, chapter, fmt, downloader)
                done += 1

                try:
                    await status_msg.edit_text(
                        f"╭──〔 <b>Downloading All</b> 〕──╮\n"
                        f"<blockquote>◈ <b>Manga:</b> <i>{info.get('title', 'Unknown')}</i>\n"
                        f"◈ <b>Chapters:</b> <i>{total}</i>\n"
                        f"◈ <b>Progress:</b> <i>{done}/{total}</i></blockquote>",
                        reply_markup=get_stop_markup(),
                        parse_mode=enums.ParseMode.HTML
                    )
                except Exception:
                    pass

                await asyncio.sleep(0.3)

        if not is_stopped(user_id):
            await status_msg.delete()
        clear_stop_flag(user_id)
    except Exception as e:
        logger.error(f"Download all failed: {e}")
        await status_msg.edit_text(f"error downloading chapters: {e}")


@Client.on_callback_query(filters.regex("^dl_ask_"))
async def dl_ask_cb(client, callback_query):
    if not await check_share_gate(callback_query.from_user.id):
        await callback_query.answer("Please unlock the bot first.", show_alert=True)
        await _send_lock_message(client, callback_query.from_user.id)
        return
    idx = int(callback_query.data.split("_")[2])
    session = await get_session(callback_query.from_user.id)
    ctx = session.get('ctx')
    if not ctx:
        await callback_query.answer("Session expired, please search again.", show_alert=True)
        return

    source = ctx['source']
    manga_id = ctx['manga_id']
    info = ctx['info']
    fmt = ctx.get('format', 'pdf')

    api_class = get_api_class(source)
    all_chapters = await _fetch_and_parse_chapters(api_class, source, manga_id, info)
    if idx >= len(all_chapters):
        await callback_query.answer("Chapter not found.", show_alert=True)
        return

    chapter = all_chapters[idx]
    await callback_query.answer(f"Downloading Chapter {chapter.get('chapter')}...")
    status_msg = await callback_query.message.reply(f"<i>downloading chapter {chapter.get('chapter')} as {fmt.upper()}...</i>")

    try:
        async with Downloader(Config) as downloader:
            ok = await _build_and_send_chapter(
                client, callback_query.from_user.id, api_class, info, chapter, fmt, downloader
            )
        if not ok:
            await status_msg.edit_text("failed to build chapter file.")
            return
        await status_msg.delete()
    except Exception as e:
        logger.error(f"Chapter download failed: {e}")
        await status_msg.edit_text(f"error downloading chapter: {e}")


@Client.on_inline_query()
async def inline_search_handler(client, inline_query):
    if not await check_share_gate(inline_query.from_user.id):
        await inline_query.answer(
            results=[],
            cache_time=1,
            switch_pm_text="Unlock bot first — tap here",
            switch_pm_parameter="start"
        )
        return
    query = inline_query.query.strip()

    if not query:
        await inline_query.answer(
            results=[],
            cache_time=1,
            switch_pm_text="Type a manga name to search",
            switch_pm_parameter="start"
        )
        return

    tasks = [_search_one_source(name, cls, query) for name, cls in SITES.items() if cls is not None]
    results_per_source = await asyncio.gather(*tasks)

    combined = []
    for source_name, results in results_per_source:
        for m in results[:MAX_RESULTS_PER_SOURCE]:
            combined.append((source_name, m))

    combined = combined[:MAX_TOTAL_RESULTS]

    if not combined:
        await inline_query.answer(
            results=[],
            cache_time=1,
            switch_pm_text=f'No results for "{query}"',
            switch_pm_parameter="start"
        )
        return

    bot_username = client.me.username
    inline_results = []
    for idx, (source_name, m) in enumerate(combined):
        title = m.get('title', 'Unknown')
        cover_url = m.get('cover_url') or DUMMY_COVER
        manga_id = m.get('id')

        inline_results.append(
            InlineQueryResultPhoto(
                id=f"{idx}_{source_name}_{manga_id}",
                photo_url=cover_url,
                thumb_url=cover_url,
                title=title,
                description=f"Source: {source_name}",
                caption=f"<b>{title}</b>\n<blockquote>◈ Source: {source_name}</blockquote>",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("◈ Read Now", url=f"https://t.me/{bot_username}?start=manga_{source_name}_{manga_id}")]]
                )
            )
        )

    await inline_query.answer(
        results=inline_results,
        cache_time=1,
        is_gallery=True
    )


@Client.on_callback_query(filters.regex("^dlstart_"))
async def dlstart_cb(client, callback_query):
    if not await check_share_gate(callback_query.from_user.id):
        await callback_query.answer("Please unlock the bot first.", show_alert=True)
        await _send_lock_message(client, callback_query.from_user.id)
        return
    try:
        _, source, manga_id = callback_query.data.split("_", 2)
    except ValueError:
        await callback_query.answer("Invalid request.", show_alert=True)
        return

    api_class = get_api_class(source)
    if not api_class:
        await callback_query.answer("Source unavailable.", show_alert=True)
        return

    await callback_query.answer("Loading...")

    try:
        async with api_class(Config) as api:
            info = await api.get_manga_info(manga_id)
    except Exception as e:
        logger.error(f"dlstart fetch failed: {e}")
        await callback_query.answer("Failed to load manga.", show_alert=True)
        return

    if not info:
        await callback_query.answer("Manga not found.", show_alert=True)
        return

    default_fmt = await Seishiro.get_config("file_type", "pdf")
    await update_session(callback_query.from_user.id, ctx={'source': source, 'manga_id': manga_id, 'info': info, 'format': default_fmt})
    await render_manga_page(client, callback_query, callback_query.from_user.id, source, manga_id, info, default_fmt, page=0, is_first_load=True)