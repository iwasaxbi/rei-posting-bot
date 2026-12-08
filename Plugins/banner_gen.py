import asyncio
import io
import os
import re
from functools import lru_cache
from typing import List, Optional, Tuple
import aiohttp
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat

# 16:9 HD Multi-Panel Collage Dimensions (48% Left Cover / 52% Right 3-Panel Grid)
CANVAS_W = 1600
CANVAS_H = 900
GUTTER = 12
LEFT_W = 768
RIGHT_X = LEFT_W + GUTTER
RIGHT_W = CANVAS_W - RIGHT_X

# Color Palette
COLOR_BG_DARK = (15, 17, 23, 255)      # #0F1117 Crisp Dark Gutter
COLOR_WHITE = (255, 255, 255, 255)
COLOR_META = (210, 215, 224, 255)
COLOR_ACCENT = (91, 164, 207, 255)     # #5BA4CF Accent Blue
COLOR_BORDER = (255, 255, 255, 40)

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


@lru_cache(maxsize=2)
def _get_bottom_gradient(width: int, height: int) -> Image.Image:
    """Cached 1px-strip vertical dark gradient for bottom-left text contrast."""
    strip = Image.new("RGBA", (1, height))
    denom = max(height - 1, 1)
    pixels = [(10, 12, 18, int(230 * ((y / denom) ** 1.35))) for y in range(height)]
    strip.putdata(pixels)
    grad = strip.resize((width, height), resample=Image.Resampling.BILINEAR)
    strip.close()
    return grad


def _sanitize_text(text: str) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"[^\x20-\x7E\u2018\u2019\u201C\u201D\u2013\u2014]", "", text)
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
    for word in words[1:]:
        candidate = f"{current} {word}"
        if _text_size(draw, candidate, font)[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) == max_lines:
                break
    if len(lines) < max_lines:
        lines.append(current)
    else:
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
    clean = _sanitize_text(title) or "Unknown Title"
    for size, line_h in ((48, 56), (40, 48), (34, 42)):
        font = _load_font(bold=True, size=size)
        lines = _wrap_by_width(draw, clean, font, max_width, max_lines=2)
        if not lines[-1].endswith("...") or size == 34:
            return font, lines, line_h
    font = _load_font(bold=True, size=34)
    return font, _wrap_by_width(draw, clean, font, max_width, max_lines=2), 42


def _first_genre(genres: str) -> str:
    clean = _sanitize_text(genres)
    if not clean or clean.upper() == "UNCATEGORIZED":
        return ""
    parts = [p.strip().title() for p in re.split(r"[,|/•]+", clean) if p.strip()]
    return parts[0] if parts else ""


# ==========================================
# ◈ LIGHTWEIGHT BEST-PANEL SELECTOR
# ==========================================

def _validate_panel_bytes(raw_bytes: bytes, min_width: int = 550, min_stddev: float = 28.0) -> bool:
    """Reject tiny icons and mostly-blank spacer pages using color variance."""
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
    """Skip first 2 and last 2 pages (credits/ads), pick from 35%-75% range."""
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
    """Sample 3-4 early chapters and return up to `max_panels` visually rich panel bytes."""
    valid_panels: List[bytes] = []
    try:
        chapters = await asyncio.wait_for(api.get_manga_chapters(manga_id), timeout=12.0)
        if not chapters:
            return []

        # Sort ascending by chapter number and sample up to 4 early chapters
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
# ◈ MULTI-PANEL COLLAGE RENDERER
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
    rgb_out = None
    temp_imgs: List[Image.Image] = []

    try:
        with Image.open(cover_path) as raw_cover:
            cover = raw_cover.convert("RGB")

        canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), COLOR_BG_DARK)

        # --- 1. LEFT PANEL (48%): Full-Bleed Main HD Cover ---
        left_panel = ImageOps.fit(
            cover, (LEFT_W, CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.2)
        ).convert("RGBA")

        grad_h = 260
        left_panel.alpha_composite(_get_bottom_gradient(LEFT_W, grad_h), (0, CANVAS_H - grad_h))
        canvas.paste(left_panel, (0, 0))

        # --- 2. RIGHT COLLAGE (52%): 3-Panel Editorial Grid ---
        panel_sources: List[Image.Image] = []

        if panel_bytes_list:
            for raw in panel_bytes_list[:3]:
                try:
                    with Image.open(io.BytesIO(raw)) as im:
                        rgb_im = im.convert("RGB")
                        panel_sources.append(rgb_im)
                        temp_imgs.append(rgb_im)
                except Exception:
                    pass

        if len(panel_sources) < 3 and preview_paths:
            for p in preview_paths:
                if len(panel_sources) >= 3:
                    break
                if p and os.path.exists(p):
                    try:
                        with Image.open(p) as im:
                            rgb_im = im.convert("RGB")
                            panel_sources.append(rgb_im)
                            temp_imgs.append(rgb_im)
                    except Exception:
                        pass

        # Fallback cleanly to distinct smart crops of the main cover
        fallback_centers = [(0.5, 0.18), (0.25, 0.52), (0.78, 0.72)]
        while len(panel_sources) < 3:
            panel_sources.append(cover)

        top_h = (CANVAS_H - GUTTER) // 2           # 444px
        bot_h = CANVAS_H - top_h - GUTTER          # 444px
        bot_w1 = (RIGHT_W - GUTTER) // 2           # 404px
        bot_w2 = RIGHT_W - bot_w1 - GUTTER         # 404px

        slots = [
            (panel_sources[0], (RIGHT_X, 0), (RIGHT_W, top_h), fallback_centers[0]),
            (panel_sources[1], (RIGHT_X, top_h + GUTTER), (bot_w1, bot_h), fallback_centers[1]),
            (panel_sources[2], (RIGHT_X + bot_w1 + GUTTER, top_h + GUTTER), (bot_w2, bot_h), fallback_centers[2]),
        ]

        draw = ImageDraw.Draw(canvas, "RGBA")
        for src_img, (sx, sy), (sw, sh), center in slots:
            # For real chapter panels, bias slightly upper-center; for cover fallback, use varied crops
            use_center = (0.5, 0.35) if src_img is not cover else center
            fitted = ImageOps.fit(src_img, (sw, sh), method=Image.Resampling.LANCZOS, centering=use_center)
            temp_imgs.append(fitted)
            canvas.paste(fitted, (sx, sy))
            draw.rectangle([(sx, sy), (sx + sw - 1, sy + sh - 1)], outline=COLOR_BORDER, width=1)

        # --- 3. MINIMAL BOTTOM-LEFT TYPOGRAPHY OVERLAY ---
        pad_x = 40
        max_text_w = LEFT_W - (pad_x * 2)

        font_title, title_lines, line_h = _fit_title(draw, title, max_text_w)
        font_brand = _load_font(bold=True, size=16)
        font_meta = _load_font(bold=True, size=18)

        # Compact Metadata: Chapters • Rating • Genre
        meta_parts = []
        if chapters:
            ch_s = _sanitize_text(str(chapters))
            meta_parts.append(ch_s if "ch" in ch_s.lower() else f"{ch_s} Ch")
        if rating:
            meta_parts.append(f"★ {_sanitize_text(str(rating))}")
        first_g = _first_genre(genres)
        if first_g:
            meta_parts.append(first_g)
        if not meta_parts:
            meta_parts.append(_sanitize_text(media_type or "Manhwa"))
        meta_text = "  •  ".join(meta_parts)

        # Anchor cleanly to bottom-left so 85%+ of artwork stays unobstructed
        meta_y = CANVAS_H - 54
        title_block_h = len(title_lines) * line_h
        title_y = meta_y - title_block_h - 10
        brand_y = title_y - 30

        # Subtle accent bar + MANHWA FLIX brand tag
        draw.rectangle([(pad_x, brand_y + 3), (pad_x + 4, brand_y + 19)], fill=COLOR_ACCENT)
        draw.text((pad_x + 14, brand_y), "MANHWA FLIX", font=font_brand, fill=COLOR_ACCENT)

        for i, line in enumerate(title_lines):
            draw.text((pad_x, title_y + i * line_h), line, font=font_title, fill=COLOR_WHITE)

        draw.text((pad_x, meta_y), meta_text, font=font_meta, fill=COLOR_META)

        # Crisp HD JPEG Export
        output = io.BytesIO()
        rgb_out = canvas.convert("RGB")
        rgb_out.save(output, format="JPEG", quality=95, subsampling=0, optimize=True)
        output.seek(0)
        output.name = "banner.jpg"
        return output

    except Exception:
        return None

    finally:
        for img in (*temp_imgs, rgb_out, left_panel, cover, canvas):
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
    """Non-blocking wrapper for 1600x900 multi-panel collage banner generation."""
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