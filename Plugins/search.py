import logging
import asyncio
import shutil
import re
import tempfile
import os
import gc
from pathlib import Path

from pyrogram import Client, filters, enums
from pyrogram.types import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    InlineQueryResultPhoto, InputMediaPhoto 
)
from config import Config
from Plugins.downloading import Downloader
from database.database import Seishiro
from Plugins.helper import (
    edit_msg_with_pic, edit_msg_with_cover, get_styled_text,
    user_states, user_data, WAITING_CHAPTER_INPUT, check_share_gate
)

logger = logging.getLogger(__name__)

# Base Registry
SITES = {}

# Dynamic Fallback Scraper Loader Engine
try:
    from Plugins.Sites.mangadex import MangaDexAPI
    SITES["MangaDex"] = MangaDexAPI
except Exception as e:
    logger.error(f"MangaDex binding error: {e}")

try:
    from Plugins.Sites.mangaforest import MangaForestAPI
#     SITES["MangaForest"] = MangaForestAPI
except Exception as e:
    logger.error(f"MangaForest binding error: {e}")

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

try:
    from Plugins.Sites.allmanga import AllMangaAPI
#     SITES["AllManga"] = AllMangaAPI
except Exception as e:
    logger.error(f"AllManga binding error: {e}")

try:
    from Plugins.Sites.mangakakalot import MangakakalotAPI
#     SITES["Mangakakalot"] = MangakakalotAPI
except Exception as e:
    logger.error(f"Mangakakalot binding error: {e}")

def get_api_class(source):
    return SITES.get(source)

async def _send_lock_message(client, user_id):
    from Plugins.start import _build_lock_caption, _build_lock_buttons
    bot_username = client.me.username
    await client.send_message(
        chat_id=user_id,
        text=_build_lock_caption(),
        reply_markup=_build_lock_buttons(bot_username),
        parse_mode=enums.ParseMode.HTML
    )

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

@Client.on_message(filters.command("testsource") & filters.private)
async def test_source_diagnostic(client, message):
    logger.info(f"Diagnostic command triggered by user: {message.from_user.id}")
    parts = message.text.split(maxsplit=2)
    if len(parts) < 3:
        await message.reply("⚙ <b>Usage:</b> <code>/testsource <SourceName> <query></code>")
        return

    source_name = parts[1].strip()
    query = parts[2].strip()

    if source_name not in SITES:
        available = ", ".join(SITES.keys())
        await message.reply(f"❌ <b>Source '{source_name}' active nahi hai.</b>\nAvailable: <code>{available}</code>")
        return

    api_class = SITES[source_name]
    status_msg = await message.reply(f"⚔ <b>Running Diagnostic Protocol for [{source_name}]...</b>")

    report = [f"╭─〔 <b>Diagnostic: {source_name}</b> 〕─╮", f"◈ <b>Query:</b> {query}\n"]

    try:
        async with api_class(Config) as api:
            report.append("❑ <b>1. Testing search_manga()...</b>")
            search_results = await api.search_manga(query, limit=3)

            if not search_results:
                report.append("  ❌ <i>Returned empty data list.</i>")
                await status_msg.edit_text("\n".join(report), parse_mode=enums.ParseMode.HTML)
                return

            report.append(f"  ✅ Found {len(search_results)} items.")
            manga_id = search_results[0].get('id')
            report.append(f"  ↳ Top ID: <code>{manga_id[:35]}...</code>")

            report.append("\n❑ <b>2. Testing get_manga_info()...</b>")
            info = await api.get_manga_info(manga_id)
            if not info:
                report.append("  ❌ <i>Info metadata keys missing.</i>")
                await status_msg.edit_text("\n".join(report), parse_mode=enums.ParseMode.HTML)
                return
            report.append(f"  ✅ Title: {info.get('title')}\n  ✅ Status: {info.get('status')}")

    except Exception as e:
        report.append(f"\n❌ <b>Crash Log:</b>\n<code>{str(e)}</code>")

    report.append("\n╰─────────────────────╯")
    await status_msg.edit_text("\n".join(report), parse_mode=enums.ParseMode.HTML)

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
        f"╭──〔 <b>Format Guide</b> 〕──╮\n"
        f"<blockquote>➤ <b>PDF:</b> <i>Normal reading on Mobile or Chrome.</i>\n"
        f"➤ <b>CBZ:</b> <i>Fast reading inside Manga Apps.</i>\n"
        f"➤ <b>Selection:</b> <i>Click PDF or CBZ button below to change format.</i></blockquote>\n\n"
        f"╭──〔 <b>Download Guide</b> 〕──╮\n"
        f"<blockquote>➤ <b>Single Chapter:</b> <i>Click any Chapter button below.</i>\n"
        f"➤ <b>Multiple Chapters:</b> <i>Click Download Chapters to enter a range like 10-20.</i>\n"
        f"➤ <b>Full Manga:</b> <i>Click Download All.</i></blockquote>"
    )

    pdf_label = "• PDF" if fmt == "pdf" else "◇ PDF"
    cbz_label = "• CBZ" if fmt == "cbz" else "◇ CBZ"

    buttons = [
        [
            InlineKeyboardButton(pdf_label, callback_data="fmt_pdf"),
            InlineKeyboardButton(cbz_label, callback_data="fmt_cbz")
        ],
        [
            InlineKeyboardButton("Download Chapters", callback_data="dl_chapters_prompt")
        ],
        [
            InlineKeyboardButton("Download All", callback_data="dl_all")
        ],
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
# ----------------------------------


# --- FIX 1: RANGE HANDLER LOGIC ---
def state_filter(_, __, message):
    return bool(user_states.get(message.from_user.id) == WAITING_CHAPTER_INPUT)

waiting_chapter_filter = filters.create(state_filter)

# PREMIUM FIX: Added group=1 to prevent clash with UI Text Catcher
@Client.on_message(filters.private & filters.text & waiting_chapter_filter, group=1)
async def chapter_input_handler(client, message):
    if not await check_share_gate(message.from_user.id):
        await _send_lock_message(client, message.from_user.id)
        return
    user_id = message.from_user.id
    user_states[user_id] = None  # Clear state to prevent loop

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
            f"<blockquote>◆ Could not fetch chapters right now on <b>{source}</b>.</blockquote>\n"
            f"This can happen if the source is temporarily slow. Try again in a moment.",
            parse_mode=enums.ParseMode.HTML
        )
        return

    selected_chapters = []
    try:
        if "-" in user_input:
            start, end = map(float, user_input.split("-"))
            selected_chapters = [ch for ch in all_chapters if start <= float(ch.get('chapter', 0)) <= end]
        else:
            target = float(user_input)
            selected_chapters = [ch for ch in all_chapters if float(ch.get('chapter', 0)) == target]
    except ValueError:
        await message.reply("❌ Invalid format. Please send a single number (e.g., 5) or a range (e.g., 10-20).")
        return

    if not selected_chapters:
        chapter_nums = sorted({float(ch.get('chapter', 0)) for ch in all_chapters})
        if chapter_nums:
            lo, hi = chapter_nums[0], chapter_nums[-1]
            lo_str = str(int(lo)) if lo == int(lo) else str(lo)
            hi_str = str(int(hi)) if hi == int(hi) else str(hi)
            await message.reply(
                f"◆ No chapters found matching <code>{user_input}</code>.\n\n"
                f"<blockquote>This manga has chapters from <b>{lo_str}</b> to <b>{hi_str}</b> "
                f"({len(chapter_nums)} total). Send a number in that range.</blockquote>",
                parse_mode=enums.ParseMode.HTML
            )
        else:
            await message.reply("❌ No chapters found matching that input.")
        return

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
        downloader = Downloader(Config)
        for chapter in selected_chapters:
            if is_stopped(user_id):
                break

            async with api_class(Config) as api:
                image_urls = await api.get_chapter_images(chapter['id'])
                source_headers = getattr(api, 'headers', None)

            if not image_urls:
                done += 1
                continue

            if is_stopped(user_id):
                break

            output_file = None
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_path = Path(tmp_dir)

                thumb_path = None
                cover_url = info.get('cover_url')
                if cover_url:
                    thumb_path = tmp_path / "cover_thumb.jpg"
                    thumb_ok = await downloader.download_cover(cover_url, thumb_path, headers=source_headers)
                    if not thumb_ok:
                        thumb_path = None

                success = await downloader.download_images(image_urls, tmp_path, headers=source_headers)
                if not success:
                    done += 1
                    continue

                if is_stopped(user_id):
                    break

                output_file = downloader.create_chapter_file(
                    chapter_dir=tmp_path,
                    manga_title=info.get('title', 'Unknown'),
                    chapter_num=str(chapter.get('chapter', '0')),
                    chapter_title=chapter.get('title', ''),
                    file_type=fmt
                )

                if output_file and output_file.exists():
                    await client.send_document(
                        chat_id=user_id,
                        document=str(output_file),
                        thumb=str(thumb_path) if thumb_path and thumb_path.exists() else None,
                        caption=f"<b>{info.get('title')}</b>\nChapter {chapter.get('chapter')} [{fmt.upper()}]"
                    )

            output_file = None
            done += 1
            gc.collect()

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
# ----------------------------------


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
    total = len(all_chapters)
    status_msg = await callback_query.message.reply(
        f"╭──〔 <b>Downloading All</b> 〕──╮\n"
        f"<blockquote>◈ <b>Manga:</b> <i>{info.get('title', 'Unknown')}</i>\n"
        f"◈ <b>Chapters:</b> <i>{total}</i>\n"
        f"◈ <b>Progress:</b> <i>0/{total}</i></blockquote>",
        reply_markup=get_stop_markup(),
        parse_mode=enums.ParseMode.HTML
    )

    ordered_chapters = sorted(all_chapters, key=lambda c: float(c.get('chapter', 0)))

    done = 0
    try:
        downloader = Downloader(Config)
        for chapter in ordered_chapters:
            if is_stopped(user_id):
                break

            async with api_class(Config) as api:
                image_urls = await api.get_chapter_images(chapter['id'])
                source_headers = getattr(api, 'headers', None)

            if not image_urls:
                done += 1
                continue

            if is_stopped(user_id):
                break

            output_file = None
            with tempfile.TemporaryDirectory() as tmp_dir:
                tmp_path = Path(tmp_dir)
                success = await downloader.download_images(image_urls, tmp_path, headers=source_headers)
                if not success:
                    done += 1
                    continue

                if is_stopped(user_id):
                    break

                output_file = downloader.create_chapter_file(
                    chapter_dir=tmp_path,
                    manga_title=info.get('title', 'Unknown'),
                    chapter_num=str(chapter.get('chapter', '0')),
                    chapter_title=chapter.get('title', ''),
                    file_type=fmt
                )

                if output_file and output_file.exists():
                    await client.send_document(
                        chat_id=user_id,
                        document=str(output_file),
                        caption=f"<b>{info.get('title')}</b>\nChapter {chapter.get('chapter')} [{fmt.upper()}]"
                    )

            output_file = None
            done += 1
            gc.collect()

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
        async with api_class(Config) as api:
            image_urls = await api.get_chapter_images(chapter['id'])
            source_headers = getattr(api, 'headers', None)

        if not image_urls:
            await status_msg.edit_text("no images found for this chapter.")
            return

        downloader = Downloader(Config)
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            success = await downloader.download_images(image_urls, tmp_path, headers=source_headers)
            if not success:
                await status_msg.edit_text("failed to download chapter images.")
                return

            output_file = downloader.create_chapter_file(
                chapter_dir=tmp_path,
                manga_title=info.get('title', 'Unknown'),
                chapter_num=str(chapter.get('chapter', '0')),
                chapter_title=chapter.get('title', ''),
                file_type=fmt
            )

            if not output_file or not output_file.exists():
                await status_msg.edit_text("failed to create chapter file.")
                return

            await client.send_document(
                chat_id=callback_query.from_user.id,
                document=str(output_file),
                caption=f"<b>{info.get('title')}</b>\nChapter {chapter.get('chapter')} [{fmt.upper()}]"
            )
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


    # ==========================================
# ◈ STANDALONE HD BANNER GENERATOR (/banner)
# ==========================================

from Plugins.banner_gen import generate_dual_banner, fetch_best_panels


def _resolve_manga_link(url: str):
    """Map a manga URL to (source_name, manga_id) using active SITES."""
    url = url.strip().rstrip("/")
    lower = url.lower()

    if "hentai20" in lower and "Hentai20" in SITES:
        m = re.search(r"/manga/([^/?#]+)", url)
        if m:
            return "Hentai20", m.group(1)

    if "mangadex.org" in lower and "MangaDex" in SITES:
        m = re.search(r"/title/([0-9a-fA-F-]{36})", url)
        if m:
            return "MangaDex", m.group(1)

    if "manhwa18" in lower and "Manhwa18" in SITES:
        m = re.search(r"/(?:manga|webtoon)/([^/?#]+)", url)
        if m:
            return "Manhwa18", m.group(1)

    if "hentai18" in lower and "Hentai18" in SITES:
        m = re.search(r"/(?:manga|webtoon)/([^/?#]+)", url)
        if m:
            return "Hentai18", m.group(1)

    return None, None


@Client.on_message(filters.command("banner") & filters.private)
async def banner_command_handler(client, message):
    if not await check_share_gate(message.from_user.id):
        await _send_lock_message(client, message.from_user.id)
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.reply(
            "<b>Usage:</b> <code>/banner &lt;manga_link&gt;</code>\n"
            "<i>Generates and returns an uncompressed 1600x900 HD editorial banner.</i>",
            parse_mode=enums.ParseMode.HTML,
        )
        return

    url = parts[1].strip()
    source, manga_id = _resolve_manga_link(url)
    if not source or not manga_id:
        await message.reply(
            "❌ <b>Unsupported or invalid manga link.</b>\n"
            f"Active sources: <code>{', '.join(SITES.keys())}</code>",
            parse_mode=enums.ParseMode.HTML,
        )
        return

    status_msg = await message.reply("<i>Generating HD banner...</i>", parse_mode=enums.ParseMode.HTML)

    try:
        api_class = get_api_class(source)
        async with api_class(Config) as api:
            info = await api.get_manga_info(manga_id)
            source_headers = getattr(api, "headers", None)
            panels = await fetch_best_panels(api, manga_id, max_panels=3) if info else []

        if not info or not info.get("cover_url"):
            await status_msg.edit_text("❌ Could not fetch manga info or cover image.")
            return

        title = info.get("title", "Unknown Title")
        raw_genres = info.get("genres", [])
        genres_str = ", ".join(raw_genres) if isinstance(raw_genres, list) else str(raw_genres or "")
        synopsis = info.get("description", "") or ""

        with tempfile.TemporaryDirectory() as tmp_dir:
            cover_path = Path(tmp_dir) / "cover.jpg"
            async with Downloader(Config) as downloader:
                ok = await downloader.download_cover(info["cover_url"], cover_path, headers=source_headers)

            if not ok or not cover_path.exists():
                await status_msg.edit_text("❌ Failed to download HD cover image.")
                return

            banner_buf = await generate_dual_banner(
                cover_path=str(cover_path),
                title=title,
                genres=genres_str,
                synopsis=synopsis,
                panel_bytes_list=panels,
            )

        if not banner_buf:
            await status_msg.edit_text("❌ Banner rendering failed.")
            return

        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", title).strip("_")[:50] or "banner"
        banner_buf.name = f"{safe_name}_banner.jpg"

        await client.send_document(
            chat_id=message.chat.id,
            document=banner_buf,
            caption=f"<b>{title}</b>",
            parse_mode=enums.ParseMode.HTML,
        )
        await status_msg.delete()

    except Exception as e:
        logger.error(f"/banner command failed: {e}", exc_info=True)
        await status_msg.edit_text(f"❌ Banner error: <code>{e}</code>", parse_mode=enums.ParseMode.HTML)
    finally:
        gc.collect()