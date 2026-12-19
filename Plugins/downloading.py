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

# Azure VPS concurrency (fast downloads, RAM-safe)
_MAX_IMAGE_CONCURRENCY = 8
_PDF_BRAND_HANDLE = "@ManhwaFlixHub"

# Seamless Smart Stitch & Smooth-Scroll HD Constants (800px + Fast-Decode + <10 MB Cap)
_TARGET_WIDTH = 800
_MIN_SLICE_HEIGHT = 1400
_TARGET_SLICE_HEIGHT = 1800
_MAX_SLICE_HEIGHT = 2400
_MAX_TARGET_PDF_BYTES = int(9.5 * 1024 * 1024)  # 9.5 MB strict cap (always <10 MB)
_HARD_MAX_PDF_BYTES = int(48 * 1024 * 1024)     # 48 MB Telegram Bot API safety cap
_WIDTH_STEPS = (800, 740, 680)
_QUALITY_STEPS = (82, 75, 68)

# Global instant hard-stop signal for Clear Queue
_DUMP_STOP_EVENT = asyncio.Event()


def request_dump_stop() -> None:
    """Signals any active chapter download/PDF/upload loop to abort immediately."""
    _DUMP_STOP_EVENT.set()


def reset_dump_stop() -> None:
    """Clears the stop signal before starting a new queue job."""
    _DUMP_STOP_EVENT.clear()


def is_dump_stopped() -> bool:
    """Returns True if Clear Queue / Stop was triggered."""
    return _DUMP_STOP_EVENT.is_set()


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


def _open_normalized_rgb(raw_bytes: bytes, target_width: int = _TARGET_WIDTH) -> Optional[Image.Image]:
    """Converts any downloaded image into a clean RGB image normalized to target_width."""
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

            if rgb.width != target_width and rgb.width > 0:
                ratio = target_width / float(rgb.width)
                new_h = max(1, int(rgb.height * ratio))
                resized = rgb.resize((target_width, new_h), Image.Resampling.LANCZOS)
                rgb.close()
                return resized
            return rgb
    except Exception:
        return None


def _find_gutter_cut_y(canvas: Image.Image, min_y: int, target_y: int, max_y: int) -> int:
    """
    Scans [min_y, max_y] for a solid/blank horizontal gutter (between panels)
    closest to target_y so page breaks never slice through faces or panels.
    """
    h = canvas.height
    lo = max(1, min(min_y, h - 1))
    hi = max(lo + 1, min(max_y, h))
    band_h = hi - lo

    # Downsample width to 64px grayscale for ultra-fast, low-RAM row scanning
    band = canvas.crop((0, lo, canvas.width, hi)).convert("L").resize((64, band_h))
    raw = band.tobytes()
    band.close()

    best_y = min(target_y, hi)
    best_score = float("inf")

    for offset in range(band_h):
        row = raw[offset * 64 : (offset + 1) * 64]
        spread = max(row) - min(row)
        y = lo + offset

        # Pure solid/blank gutter (white, black, or flat background)
        if spread <= 12:
            dist = abs(y - target_y)
            score = dist * 0.01  # Prefer gutter closest to target_y
        else:
            # Fallback: prefer lowest-variance row if no pure gutter exists
            score = 1000.0 + spread * 10.0 + abs(y - target_y) * 0.005

        if score < best_score:
            best_score = score
            best_y = y

    return best_y


def _detect_effective_width(raw_paths: List[str], max_width: int = _TARGET_WIDTH) -> int:
    """
    Detects the source chapter's native width so we NEVER upscale smaller
    images (prevents useless file bloat) while capping huge images at max_width.
    """
    for path in raw_paths:
        try:
            with Image.open(path) as img:
                if img.width > 0:
                    return min(img.width, max_width)
        except Exception:
            continue
    return max_width


def _stitch_and_slice_sync(raw_paths: List[str], slices_dir: Path) -> List[str]:
    """
    Stitches raw chapter chunks seamlessly in a RAM-safe rolling buffer and
    slices them only at detected panel gutters into crisp HD JPEG pages.
    """
    slice_paths: List[str] = []
    buffer_img: Optional[Image.Image] = None
    slice_idx = 0
    effective_width = _detect_effective_width(raw_paths, _TARGET_WIDTH)

    def _save_slice(img_to_save: Image.Image) -> None:
        nonlocal slice_idx
        out_path = slices_dir / f"slice_{slice_idx:04d}.jpg"
        img_to_save.save(
            out_path,
            format="JPEG",
            quality=_QUALITY_STEPS[0],
            subsampling=2,
            progressive=False,
            optimize=True,
        )
        slice_paths.append(str(out_path))
        slice_idx += 1

    try:
        for path in raw_paths:
            if is_dump_stopped():
                return []

            with open(path, "rb") as f:
                chunk = _open_normalized_rgb(f.read(), effective_width)
            if chunk is None:
                continue

            if buffer_img is None:
                buffer_img = chunk
            else:
                combined = Image.new("RGB", (effective_width, buffer_img.height + chunk.height), (255, 255, 255))
                combined.paste(buffer_img, (0, 0))
                combined.paste(chunk, (0, buffer_img.height))
                buffer_img.close()
                chunk.close()
                buffer_img = combined

            # Flush completed slices while buffer exceeds max/target height
            while buffer_img is not None and buffer_img.height >= _MAX_SLICE_HEIGHT:
                cut_y = _find_gutter_cut_y(
                    buffer_img,
                    _MIN_SLICE_HEIGHT,
                    _TARGET_SLICE_HEIGHT,
                    _MAX_SLICE_HEIGHT,
                )
                top = buffer_img.crop((0, 0, buffer_img.width, cut_y))
                _save_slice(top)
                top.close()

                if cut_y < buffer_img.height:
                    rem = buffer_img.crop((0, cut_y, buffer_img.width, buffer_img.height))
                    buffer_img.close()
                    buffer_img = rem
                else:
                    buffer_img.close()
                    buffer_img = None

        # Flush remaining tail (split once more if tail is still very tall)
        if buffer_img is not None and not is_dump_stopped():
            if buffer_img.height > _MAX_SLICE_HEIGHT:
                cut_y = _find_gutter_cut_y(
                    buffer_img,
                    _MIN_SLICE_HEIGHT,
                    _TARGET_SLICE_HEIGHT,
                    _MAX_SLICE_HEIGHT,
                )
                top = buffer_img.crop((0, 0, buffer_img.width, cut_y))
                _save_slice(top)
                top.close()
                rem = buffer_img.crop((0, cut_y, buffer_img.width, buffer_img.height))
                _save_slice(rem)
                rem.close()
            else:
                _save_slice(buffer_img)
            buffer_img.close()
            buffer_img = None
    finally:
        if buffer_img is not None:
            buffer_img.close()

    return slice_paths


def _recompress_slices_sync(slice_paths: List[str], quality: int, max_width: int) -> None:
    """Re-encodes already stitched slices at a lower quality/width to fit strictly under 10 MB."""
    for sp in slice_paths:
        with Image.open(sp) as img:
            rgb = img.convert("RGB")
            if rgb.width > max_width:
                ratio = max_width / float(rgb.width)
                rgb = rgb.resize((max_width, max(1, int(rgb.height * ratio))), Image.Resampling.LANCZOS)
            rgb.save(
                sp,
                format="JPEG",
                quality=quality,
                subsampling=2,
                progressive=False,
                optimize=True,
            )
            rgb.close()


def _build_under_5mb_pdf_sync(raw_paths: List[str], slices_dir: Path, pdf_path: str) -> bool:
    """
    Stitches raw images cleanly, compiles HD PDF with img2pdf, and adaptively
    steps down only if the PDF exceeds the 18 MB sweet-spot cap.
    """
    slice_paths = _stitch_and_slice_sync(raw_paths, slices_dir)
    if not slice_paths or is_dump_stopped():
        return False

    try:
        for step_idx, (target_w, quality) in enumerate(zip(_WIDTH_STEPS, _QUALITY_STEPS)):
            if is_dump_stopped():
                return False

            if step_idx > 0:
                _recompress_slices_sync(slice_paths, quality=quality, max_width=target_w)

            with open(pdf_path, "wb") as f:
                f.write(img2pdf.convert(slice_paths))

            if os.path.exists(pdf_path):
                size = os.path.getsize(pdf_path)
                if 0 < size <= _MAX_TARGET_PDF_BYTES:
                    return True
                log.info(
                    f"PDF size {size / (1024 * 1024):.2f} MB > 9.5 MB at q={quality}; stepping down..."
                )

        # Final Telegram 50 MB API safety check (48 MB hard cap)
        return os.path.exists(pdf_path) and 0 < os.path.getsize(pdf_path) <= _HARD_MAX_PDF_BYTES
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
    if is_dump_stopped():
        return None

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

    if c_session is not None and not is_dump_stopped():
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
    Scrapes chapter images, downloads them concurrently, stitches seamlessly
    with gutter-aware slicing, and compiles a strict <5 MB PDF inside work_dir.
    """
    if is_dump_stopped():
        return None

    image_urls = await scrape_chapter_images(source, chapter_url)
    if not image_urls or is_dump_stopped():
        if not image_urls:
            log.warning(f"No images found for {manga_title} Ch.{chapter_num} ({chapter_url})")
        return None

    headers = dict(_DEFAULT_HEADERS)
    if source in _SOURCE_REFERERS:
        headers["Referer"] = _SOURCE_REFERERS[source]

    raw_dir = work_dir / "raw"
    slices_dir = work_dir / "slices"
    raw_dir.mkdir(parents=True, exist_ok=True)
    slices_dir.mkdir(parents=True, exist_ok=True)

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
                if is_dump_stopped():
                    return
                async with sem:
                    if is_dump_stopped():
                        return
                    raw = await _fetch_image_bytes(img_url, headers, a_session, c_session)
                    if not raw or is_dump_stopped():
                        return
                    out_file = raw_dir / f"{idx:04d}.bin"
                    out_file.write_bytes(raw)
                    saved_paths[idx] = str(out_file)

            await asyncio.gather(*(_worker(i, u) for i, u in enumerate(image_urls)))
    finally:
        if c_session is not None:
            await c_session.close()

    if is_dump_stopped():
        return None

    ordered_raw_paths = [saved_paths[i] for i in sorted(saved_paths.keys())]
    if not ordered_raw_paths:
        log.warning(f"All image downloads failed for {manga_title} Ch.{chapter_num}")
        return None

    safe_name = _sanitize_filename(f"Chapter {chapter_num} {manga_title}")
    pdf_path = work_dir / f"{safe_name}.pdf"

    ok = await asyncio.to_thread(
        _build_under_5mb_pdf_sync, ordered_raw_paths, slices_dir, str(pdf_path)
    )
    if not ok or is_dump_stopped():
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
        if is_dump_stopped():
            return None
        try:
            doc = FSInputFile(path=str(pdf_path), filename=pdf_path.name)
            sent = await bot.send_document(
                chat_id=db_channel_id,
                document=doc,
                caption=caption,
                parse_mode="HTML",
                request_timeout=180,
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
    force_rescrape: bool = False,
) -> Tuple[List[int], List[str]]:
    """
    Downloads, stitches, compiles HD PDFs, uploads to Private DB Channel,
    and maps each chapter in MongoDB. Aborts immediately if Clear Queue is triggered.
    When force_rescrape=True, re-uploads existing chapters atomically without deleting DB records.
    """
    source = manga_data["source"]
    title = manga_data["title"]
    chapters = chapters_subset if chapters_subset is not None else manga_data.get("chapters", [])

    existing_map = await db.get_manga_chapter_map(manga_id)
    newly_uploaded: List[str] = []

    base_dir = Path(Config.DOWNLOAD_DIR)
    base_dir.mkdir(parents=True, exist_ok=True)

    for ch in chapters:
        if is_dump_stopped():
            log.info(f"Dump stopped immediately by Clear Queue for {manga_id}.")
            break

        ch_num = str(ch["chapter"])
        ch_url = ch["url"]

        if not force_rescrape and ch_num in existing_map:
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
            if not pdf_path or is_dump_stopped():
                if is_dump_stopped():
                    break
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
                await asyncio.sleep(1.5)
        except Exception as e:
            log.error(f"Chapter pipeline error ({manga_id} Ch.{ch_num}): {e}", exc_info=True)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            gc.collect()

    ordered_chs = sorted(existing_map.keys(), key=chapter_sort_key)
    all_msg_ids = [existing_map[c] for c in ordered_chs]

    # Merge-Only Safety Guard: never shrink existing message_ids / file_count
    existing_batch = await db.recent_batches.find_one({"_id": str(manga_id)})
    prev_ids = list(existing_batch.get("message_ids") or []) if existing_batch else []
    if len(prev_ids) > len(all_msg_ids):
        merged = list(all_msg_ids)
        seen = set(merged)
        for mid in prev_ids:
            if mid not in seen:
                merged.append(mid)
                seen.add(mid)
        all_msg_ids = merged

    should_save = bool(all_msg_ids) and (
        not is_dump_stopped() or (force_rescrape and bool(newly_uploaded))
    )
    if should_save:
        await db.save_filestore_batch(
            batch_id=manga_id,
            channel_id=db_channel_id,
            message_ids=all_msg_ids,
            title=title,
            manga_id=manga_id,
        )

    return all_msg_ids, newly_uploaded
