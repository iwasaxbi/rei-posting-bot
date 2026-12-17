import asyncio
import gc
import html
import os
import re
import shutil
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import img2pdf
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import FSInputFile
from PIL import Image

from config import Config, LOGGER
from database.database import db
from Plugins.censor import censor_text
from Plugins.scraper import chapter_sort_key, scrape_chapter_images

log = LOGGER(__name__)

# Optional Cloudflare-bypass HTTP client (from requirements.txt)
try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
except ImportError:
    CurlAsyncSession = None

_SOURCE_REFERERS = {
    "hentai20": "https://hentai20.io/",
    "hentai18": "https://hentai18.net/",
    "manhwa18": "https://manhwa18.net/",
}

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Keep concurrency modest for Render 512 MB RAM safety
_MAX_IMAGE_CONCURRENCY = 5
_PDF_BRAND_HANDLE = "@ManhwaFlixHub"


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]', "", str(name or "Manga")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned[:90] or "Manga").strip()


def format_pdf_caption(title: str, chapter_num: str) -> str:
    """Formats the exact censored double-blockquote PDF caption for the DB Channel."""
    safe_title = html.escape(censor_text(title))
    safe_ch = html.escape(str(chapter_num))
    return (
        f"<blockquote>CH {safe_ch} {safe_title}</blockquote>\n\n"
        f"<blockquote>{_PDF_BRAND_HANDLE}</blockquote>"
    )


def _normalize_image_to_jpeg(raw_bytes: bytes, quality: int = 85) -> Optional[bytes]:
    """Converts any downloaded image (WebP/PNG/RGBA/CMYK) into a clean RGB JPEG."""
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            if img.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")

            # Downscale ultra-wide images slightly to stay under Telegram's 50 MB PDF cap
            max_width = 1600
            if img.width > max_width:
                ratio = max_width / float(img.width)
                new_height = max(1, int(img.height * ratio))
                img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)

            out = BytesIO()
            img.save(out, format="JPEG", quality=quality, optimize=True)
            return out.getvalue()
    except Exception:
        return None


def _build_pdf_sync(image_paths: List[str], pdf_path: str) -> bool:
    """Builds a lightweight PDF from ordered JPEG files using img2pdf."""
    if not image_paths:
        return False
    try:
        with open(pdf_path, "wb") as f:
            f.write(img2pdf.convert(image_paths))
        return os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 0
    except Exception as e:
        log.error(f"PDF build error ({pdf_path}): {e}")
        return False


async def _fetch_image_bytes(
    url: str,
    headers: Dict[str, str],
    a_session: aiohttp.ClientSession,
    c_session=None,
) -> Optional[bytes]:
    """Downloads a single page image with aiohttp and curl_cffi fallback."""
    try:
        async with a_session.get(
            url, headers=headers, timeout=aiohttp.ClientTimeout(total=25)
        ) as resp:
            if resp.status == 200:
                data = await resp.read()
                if 0 < len(data) <= Config.MAX_IMAGE_SIZE:
                    return data
            elif resp.status not in (403, 503):
                return None
    except Exception:
        pass

    if c_session is not None:
        try:
            res = await c_session.get(url, headers=headers, timeout=25)
            if res.status_code == 200 and 0 < len(res.content) <= Config.MAX_IMAGE_SIZE:
                return res.content
        except Exception:
            pass

    return None


async def download_and_build_chapter_pdf(
    source: str,
    chapter_url: str,
    manga_title: str,
    chapter_num: str,
    work_dir: Path,
) -> Optional[Path]:
    """
    Scrapes chapter images, downloads them concurrently, normalizes to JPEG,
    and compiles a single PDF inside work_dir.
    """
    image_urls = await scrape_chapter_images(source, chapter_url)
    if not image_urls:
        log.warning(f"No images found for {manga_title} Ch.{chapter_num} ({chapter_url})")
        return None

    headers = dict(_DEFAULT_HEADERS)
    if source in _SOURCE_REFERERS:
        headers["Referer"] = _SOURCE_REFERERS[source]

    img_dir = work_dir / "pages"
    img_dir.mkdir(parents=True, exist_ok=True)

    sem = asyncio.Semaphore(_MAX_IMAGE_CONCURRENCY)
    saved_paths: Dict[int, str] = {}

    c_session = (
        CurlAsyncSession(impersonate="chrome124", timeout=25, headers=headers)
        if CurlAsyncSession is not None
        else None
    )

    try:
        async with aiohttp.ClientSession(headers=headers) as a_session:
            async def _worker(idx: int, img_url: str) -> None:
                async with sem:
                    raw = await _fetch_image_bytes(img_url, headers, a_session, c_session)
                    if not raw:
                        return
                    jpeg_bytes = await asyncio.to_thread(_normalize_image_to_jpeg, raw)
                    if not jpeg_bytes:
                        return
                    out_file = img_dir / f"{idx:04d}.jpg"
                    out_file.write_bytes(jpeg_bytes)
                    saved_paths[idx] = str(out_file)

            await asyncio.gather(*(_worker(i, u) for i, u in enumerate(image_urls)))
    finally:
        if c_session is not None:
            await c_session.close()

    ordered_paths = [saved_paths[i] for i in sorted(saved_paths.keys())]
    if not ordered_paths:
        log.warning(f"All image downloads failed for {manga_title} Ch.{chapter_num}")
        return None

    safe_name = _sanitize_filename(f"Chapter {chapter_num} {manga_title}")
    pdf_path = work_dir / f"{safe_name}.pdf"

    ok = await asyncio.to_thread(_build_pdf_sync, ordered_paths, str(pdf_path))
    if not ok:
        return None

    # Enforce Telegram Bot API 50 MB document limit
    if pdf_path.stat().st_size > Config.MAX_PDF_SIZE:
        log.warning(
            f"PDF exceeds 50 MB limit ({pdf_path.stat().st_size} bytes) for {manga_title} Ch.{chapter_num}"
        )
        return None

    return pdf_path


async def upload_pdf_to_db_channel(
    bot: Bot,
    db_channel_id: int,
    pdf_path: Path,
    caption: str,
) -> Optional[int]:
    """Uploads a chapter PDF to the Private DB Channel with FloodWait retry handling."""
    for attempt in range(3):
        try:
            doc = FSInputFile(path=str(pdf_path), filename=pdf_path.name)
            sent = await bot.send_document(
                chat_id=db_channel_id,
                document=doc,
                caption=caption,
                parse_mode="HTML",
                request_timeout=120,
            )
            return sent.message_id
        except TelegramRetryAfter as e:
            wait_sec = int(e.retry_after) + 2
            log.warning(f"FloodWait {wait_sec}s while uploading {pdf_path.name}")
            await asyncio.sleep(wait_sec)
        except TelegramBadRequest as e:
            log.error(f"TelegramBadRequest uploading {pdf_path.name}: {e}")
            return None
        except Exception as e:
            log.error(f"Upload attempt {attempt + 1} failed for {pdf_path.name}: {e}")
            await asyncio.sleep(3)
    return None


async def dump_manga_chapters(
    bot: Bot,
    manga_id: str,
    manga_data: Dict[str, Any],
    db_channel_id: int,
    chapters_subset: Optional[List[Dict[str, str]]] = None,
) -> Tuple[List[int], List[str]]:
    """
    Downloads, converts to PDF, uploads to Private DB Channel, and maps each chapter
    in MongoDB (`manga_chapters` + shared `recent_batches` for AxbiFlixBot).
    Always deletes temporary files immediately after each chapter.

    Returns: (all_ordered_message_ids, newly_uploaded_chapter_nums)
    """
    source = manga_data["source"]
    title = manga_data["title"]
    chapters = chapters_subset if chapters_subset is not None else manga_data.get("chapters", [])

    # Fetch existing chapter->message_id map so already-dumped chapters are never re-uploaded
    existing_map = await db.get_manga_chapter_map(manga_id)
    newly_uploaded: List[str] = []

    base_dir = Path(Config.DOWNLOAD_DIR)
    base_dir.mkdir(parents=True, exist_ok=True)

    for ch in chapters:
        ch_num = str(ch["chapter"])
        ch_url = ch["url"]

        if ch_num in existing_map:
            continue

        work_dir = base_dir / f"{manga_id}_{uuid.uuid4().hex[:8]}"
        work_dir.mkdir(parents=True, exist_ok=True)

        try:
            pdf_path = await download_and_build_chapter_pdf(
                source=source,
                chapter_url=ch_url,
                manga_title=title,
                chapter_num=ch_num,
                work_dir=work_dir,
            )
            if not pdf_path:
                continue

            caption = format_pdf_caption(title=title, chapter_num=ch_num)
            msg_id = await upload_pdf_to_db_channel(
                bot=bot,
                db_channel_id=db_channel_id,
                pdf_path=pdf_path,
                caption=caption,
            )
            if msg_id:
                await db.save_chapter_mapping(
                    manga_id=manga_id,
                    chapter_num=ch_num,
                    db_channel_id=db_channel_id,
                    message_id=msg_id,
                )
                existing_map[ch_num] = msg_id
                newly_uploaded.append(ch_num)
                # Gentle pacing to avoid Telegram channel upload FloodWaits
                await asyncio.sleep(1.5)
        except Exception as e:
            log.error(f"Chapter pipeline error ({manga_id} Ch.{ch_num}): {e}", exc_info=True)
        finally:
            # Immediate auto disk cleanup after every single chapter
            shutil.rmtree(work_dir, ignore_errors=True)
            gc.collect()

    # Build ordered full batch of message IDs for AxbiFlixBot (`recent_batches`)
    ordered_chs = sorted(existing_map.keys(), key=chapter_sort_key)
    all_msg_ids = [existing_map[c] for c in ordered_chs]

    if all_msg_ids:
        await db.save_filestore_batch(
            batch_id=manga_id,
            channel_id=db_channel_id,
            message_ids=all_msg_ids,
            title=title,
            manga_id=manga_id,
        )

    return all_msg_ids, newly_uploaded
