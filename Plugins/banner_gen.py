# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import asyncio
import io
import os
import re
from functools import lru_cache
from typing import List, Optional, Tuple

import aiohttp
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

from config import Config
from Plugins.censor import censor_text

# 2000x1000 HD Split-Screen Dimensions
CANVAS_W = 2000
CANVAS_H = 1000
LEFT_W = 720
RIGHT_X = LEFT_W
RIGHT_W = CANVAS_W - RIGHT_X  # 1280px

# Color Palette (Monochrome Dark + Accent Blue)
COLOR_BG_DARK = (11, 13, 20, 255)        # #0B0D14 Deep Dark Base
COLOR_WATERMARK_MASK = (11, 13, 20, 224) # Lets subtle cover watermark show through
COLOR_WHITE = (255, 255, 255, 255)
COLOR_META = (200, 208, 220, 255)
COLOR_SYNOPSIS = (213, 220, 230, 255)
COLOR_ACCENT = (91, 164, 207, 255)       # #5BA4CF Accent Blue
COLOR_DIVIDER = (255, 255, 255, 36)
COLOR_BADGE_BORDER = (255, 255, 255, 90)

FONT_BOLD_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

FONT_REG_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
)

# Strips WordPress / Madara thumbnail size suffixes like -193x278.jpg or -300x420.webp
_WP_THUMB_RE = re.compile(r"-\d{2,4}x\d{2,4}(?=\.(?:jpe?g|png|webp)(?:\?.*)?$)", re.IGNORECASE)


def strip_wp_thumb_suffix(url: str) -> str:
    """Removes WordPress/Madara thumbnail dimensions to fetch the original HD cover."""
    if not url:
        return ""
    return _WP_THUMB_RE.sub("", str(url).strip())


@lru_cache(maxsize=32)
def _load_font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    paths = FONT_BOLD_PATHS if bold else FONT_REG_PATHS
    for path in paths:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _sanitize_text(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"[^\x20-\x7E\u2018\u2019\u201C\u201D\u2013\u2014]", "", str(text))
    return " ".join(cleaned.split())


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> Tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _wrap_by_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int,
) -> List[str]:
    words = text.split()
    if not words:
        return []
    lines: List[str] = []
    current = words[0]
    truncated = False

    for word in words[1:]:
        candidate = f"{current} {word}"
        if _text_size(draw, candidate, font)[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) == max_lines:
                truncated = True
                break

    if not truncated and len(lines) < max_lines:
        lines.append(current)
    elif lines:
        last = lines[-1]
        while last and _text_size(draw, f"{last}...", font)[0] > max_width:
            last = last[:-1].rstrip()
        lines[-1] = f"{last}..." if last else "..."

    return lines


def _fit_title(
    draw: ImageDraw.ImageDraw,
    title: str,
    max_width: int,
) -> Tuple[ImageFont.FreeTypeFont, List[str], int]:
    clean = _sanitize_text(censor_text(title)) or "Unknown Title"
    for size, line_h in ((66, 78), (54, 66), (44, 54)):
        font = _load_font(bold=True, size=size)
        lines = _wrap_by_width(draw, clean, font, max_width, max_lines=2)
        if not lines[-1].endswith("...") or size == 44:
            return font, lines, line_h
    font = _load_font(bold=True, size=44)
    return font, _wrap_by_width(draw, clean, font, max_width, max_lines=2), 54


def _first_genre(genres: str) -> str:
    clean = _sanitize_text(censor_text(genres))
    if not clean or clean.upper() == "UNCATEGORIZED":
        return ""
    parts = [p.strip().title() for p in re.split(r"[,|/•]+", clean) if p.strip()]
    return parts[0] if parts else ""


# ==========================================
# ◈ PRESERVED PANEL HELPER (BACKWARD COMPATIBLE)
# ==========================================
def _validate_panel_bytes(raw_bytes: bytes, min_width: int = 550, min_stddev: float = 28.0) -> bool:
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.width < min_width or img.height < 300:
                return False
            thumb = img.convert("RGB")
            thumb.thumbnail((160, 160), Image.Resampling.BILINEAR)
            stat = ImageStat.Stat(thumb)
            avg_stddev = sum(stat.stddev) / len(stat.stddev)
            thumb.close()
            return avg_stddev >= min_stddev
    except Exception:
        return False


def _pick_middle_url(image_urls: List[str], offset_ratio: float = 0.5) -> Optional[str]:
    if not image_urls:
        return None
    trimmed = image_urls[2:-2] if len(image_urls) > 5 else image_urls
    if not trimmed:
        return None
    lo = int(len(trimmed) * 0.35)
    hi = max(lo + 1, int(len(trimmed) * 0.75))
    window = trimmed[lo:hi] or trimmed
    idx = min(int(len(window) * offset_ratio), len(window) - 1)
    return window[idx]


async def fetch_best_panels(
    api,
    manga_id: str,
    max_panels: int = 3,
    timeout: float = 8.0,
) -> List[bytes]:
    valid_panels: List[bytes] = []
    try:
        chapters = await asyncio.wait_for(api.get_manga_chapters(manga_id), timeout=12.0)
        if not chapters:
            return []
        try:
            ordered = sorted(chapters, key=lambda c: float(c.get("chapter", 0)))
        except Exception:
            ordered = list(reversed(chapters))

        sampled = ordered[:4]
        headers = getattr(api, "headers", None) or {}
        client_timeout = aiohttp.ClientTimeout(total=timeout)

        async with aiohttp.ClientSession(headers=headers, timeout=client_timeout) as session:
            for idx, ch in enumerate(sampled):
                if len(valid_panels) >= max_panels:
                    break
                try:
                    img_urls = await asyncio.wait_for(api.get_chapter_images(ch["id"]), timeout=10.0)
                    cand_url = _pick_middle_url(img_urls, offset_ratio=0.3 + (idx * 0.2) % 0.6)
                    if not cand_url:
                        continue
                    async with session.get(cand_url) as resp:
                        if resp.status != 200:
                            continue
                        raw = await resp.read()
                    if await asyncio.to_thread(_validate_panel_bytes, raw):
                        valid_panels.append(raw)
                except Exception:
                    continue
    except Exception:
        return valid_panels
    return valid_panels


# ==========================================
# ◈ 2000x1000 HD SPLIT-SCREEN BANNER RENDERER
# ==========================================
def _build_banner_sync(
    cover_path: str,
    title: str,
    genres: str,
    synopsis: str,
    preview_paths: Optional[List[str]] = None,
    year: Optional[str] = None,
    media_type: str = "Manhwa",
    chapters: Optional[str] = None,
    author: Optional[str] = None,
    rating: Optional[str] = None,
    panel_bytes_list: Optional[List[bytes]] = None,
) -> Optional[io.BytesIO]:
    canvas = None
    cover = None
    left_panel = None
    watermark_bg = None
    watermark_overlay = None
    rgb_out = None

    try:
        with Image.open(cover_path) as raw_cover:
            needs_upscale = raw_cover.width < LEFT_W or raw_cover.height < CANVAS_H
            cover = raw_cover.convert("RGB")

        canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), COLOR_BG_DARK)

        # --- 1. LEFT SIDE (720x1000): Full Vertical Official HD Cover ---
        left_panel = ImageOps.fit(
            cover, (LEFT_W, CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.2)
        )
        if needs_upscale:
            left_panel = left_panel.filter(
                ImageFilter.UnsharpMask(radius=1.2, percent=90, threshold=3)
            )
        canvas.paste(left_panel.convert("RGBA"), (0, 0))

        # --- 2. RIGHT SIDE (1280x1000): Light Cover Watermark Background ---
        watermark_bg = ImageOps.fit(
            cover, (RIGHT_W, CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.35)
        ).filter(ImageFilter.GaussianBlur(radius=8)).convert("RGBA")
        watermark_overlay = Image.new("RGBA", (RIGHT_W, CANVAS_H), COLOR_WATERMARK_MASK)
        watermark_bg.alpha_composite(watermark_overlay)
        canvas.paste(watermark_bg, (RIGHT_X, 0))

        draw = ImageDraw.Draw(canvas, "RGBA")

        # Crisp vertical separator between cover and editorial panel
        draw.line([(RIGHT_X, 0), (RIGHT_X, CANVAS_H)], fill=COLOR_DIVIDER, width=2)

        # --- 3. RIGHT SIDE TYPOGRAPHY (ZERO OVERLAP) ---
        pad_x = 84
        text_x = RIGHT_X + pad_x
        max_text_w = RIGHT_W - (pad_x * 2)

        font_brand = _load_font(bold=True, size=24)
        font_meta = _load_font(bold=True, size=24)
        font_synopsis = _load_font(bold=False, size=28)
        font_badge = _load_font(bold=True, size=26)

        cursor_y = 92

        # Channel Branding
        brand_name = _sanitize_text(getattr(Config, "CHANNEL_BRAND_NAME", "MANHWA FLIX")).upper()
        draw.rectangle([(text_x, cursor_y + 4), (text_x + 6, cursor_y + 28)], fill=COLOR_ACCENT)
        draw.text((text_x + 20, cursor_y), brand_name, font=font_brand, fill=COLOR_ACCENT)
        cursor_y += 58

        # Title (Max 2 Lines, Auto-Sized)
        font_title, title_lines, title_line_h = _fit_title(draw, title, max_text_w)
        for line in title_lines:
            draw.text((text_x, cursor_y), line, font=font_title, fill=COLOR_WHITE)
            cursor_y += title_line_h
        cursor_y += 18

        # Compact Metadata Line (Type • Chapters • Genre/Rating)
        meta_parts = [_sanitize_text(media_type or "Manhwa")]
        if chapters:
            ch_s = _sanitize_text(str(chapters))
            meta_parts.append(ch_s if "ch" in ch_s.lower() else f"{ch_s} Chapters")
        if rating:
            meta_parts.append(f"★ {_sanitize_text(str(rating))}")
        first_g = _first_genre(genres)
        if first_g:
            meta_parts.append(first_g)
        meta_text = "   •   ".join(meta_parts)
        draw.text((text_x, cursor_y), meta_text, font=font_meta, fill=COLOR_META)
        cursor_y += 54

        # Subtle Horizontal Divider
        draw.line([(text_x, cursor_y), (text_x + max_text_w, cursor_y)], fill=COLOR_DIVIDER, width=2)
        cursor_y += 38

        # Auto-Truncated Synopsis (3-4 Lines Max, Guaranteed Clearance Above Badge)
        badge_h = 74
        badge_y = CANVAS_H - 96 - badge_h
        available_syn_h = max(140, badge_y - cursor_y - 36)
        syn_line_h = 44
        max_syn_lines = max(3, min(4, available_syn_h // syn_line_h))

        clean_syn = _sanitize_text(censor_text(synopsis)) or "Read all chapters in crisp HD PDF format."
        syn_lines = _wrap_by_width(draw, clean_syn, font_synopsis, max_text_w, max_lines=max_syn_lines)
        for line in syn_lines:
            draw.text((text_x, cursor_y), line, font=font_synopsis, fill=COLOR_SYNOPSIS)
            cursor_y += syn_line_h

        # --- 4. READ NOW UI BADGE ---
        badge_text = "READ NOW   ›"
        tw, th = _text_size(draw, badge_text, font_badge)
        badge_w = tw + 88
        draw.rounded_rectangle(
            [(text_x, badge_y), (text_x + badge_w, badge_y + badge_h)],
            radius=16,
            fill=COLOR_ACCENT,
            outline=COLOR_BADGE_BORDER,
            width=2,
        )
        draw.text(
            (text_x + (badge_w - tw) // 2, badge_y + (badge_h - th) // 2 - 2),
            badge_text,
            font=font_badge,
            fill=COLOR_WHITE,
        )

        # Crisp HD JPEG Export (2000x1000, quality=95, subsampling=0)
        output = io.BytesIO()
        rgb_out = canvas.convert("RGB")
        rgb_out.save(output, format="JPEG", quality=95, subsampling=0, optimize=True)
        output.seek(0)
        output.name = "banner.jpg"
        return output

    except Exception:
        return None

    finally:
        for img in (rgb_out, watermark_overlay, watermark_bg, left_panel, cover, canvas):
            if img is not None:
                try:
                    img.close()
                except Exception:
                    pass


async def generate_dual_banner(
    cover_path: str,
    title: str,
    genres: str,
    synopsis: str,
    preview_paths: Optional[List[str]] = None,
    year: Optional[str] = None,
    media_type: str = "Manhwa",
    chapters: Optional[str] = None,
    author: Optional[str] = None,
    rating: Optional[str] = None,
    panel_bytes_list: Optional[List[bytes]] = None,
) -> Optional[io.BytesIO]:
    """Non-blocking wrapper for 2000x1000 HD split-screen banner generation."""
    if not cover_path or not os.path.exists(cover_path):
        return None
    return await asyncio.to_thread(
        _build_banner_sync,
        cover_path,
        title,
        genres,
        synopsis,
        preview_paths,
        year,
        media_type,
        chapters,
        author,
        rating,
        panel_bytes_list,
    )