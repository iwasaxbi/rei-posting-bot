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

# 2000x1000 HD Split-Screen Dimensions (Exact Reference Proportions)
CANVAS_W = 2000
CANVAS_H = 1000
LEFT_W = 820
RIGHT_X = LEFT_W
RIGHT_W = CANVAS_W - RIGHT_X  # 1180px

# Color Palette (Exact Light Editorial + Black Pill + Royal Blue Accent)
COLOR_BG_LIGHT = (242, 244, 248, 255)
COLOR_FROST_MASK = (244, 245, 248, 224)  # Soft white veil over subtle cover watermark
COLOR_BLACK = (18, 20, 24, 255)
COLOR_PILL = (14, 16, 20, 255)
COLOR_WHITE = (255, 255, 255, 255)
COLOR_TAGLINE = (110, 116, 128, 255)
COLOR_SYNOPSIS = (68, 74, 86, 255)
COLOR_BLUE = (47, 128, 237, 255)         # #2F80ED Royal Blue Accent
COLOR_BORDER_LIGHT = (218, 222, 230, 255)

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
    for size, line_h in ((78, 92), (66, 78), (54, 66)):
        font = _load_font(bold=True, size=size)
        lines = _wrap_by_width(draw, clean, font, max_width, max_lines=2)
        if not lines[-1].endswith("...") or size == 54:
            return font, lines, line_h
    font = _load_font(bold=True, size=54)
    return font, _wrap_by_width(draw, clean, font, max_width, max_lines=2), 66


# ==========================================
# ◈ VECTOR UI ICONS (NO MISSING EMOJI FONTS)
# ==========================================
def _draw_hamburger(draw: ImageDraw.ImageDraw, x: int, y: int) -> None:
    for i in range(3):
        yy = y + i * 11
        draw.rounded_rectangle([(x, yy), (x + 36, yy + 4)], radius=2, fill=COLOR_BLACK)


def _draw_bookmark_circle(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int = 34) -> None:
    draw.ellipse(
        [(cx - r, cy - r), (cx + r, cy + r)],
        fill=COLOR_WHITE,
        outline=COLOR_BORDER_LIGHT,
        width=2,
    )
    # Bookmark ribbon polygon
    bw, bh = 18, 26
    x0, y0 = cx - bw // 2, cy - bh // 2
    pts = [
        (x0, y0),
        (x0 + bw, y0),
        (x0 + bw, y0 + bh),
        (cx, y0 + bh - 8),
        (x0, y0 + bh),
    ]
    draw.polygon(pts, fill=COLOR_BLACK)


def _draw_bottom_navbar(draw: ImageDraw.ImageDraw, center_x: int, y: int) -> None:
    bar_w, bar_h = 470, 82
    x0 = center_x - bar_w // 2
    draw.rounded_rectangle([(x0, y), (x0 + bar_w, y + bar_h)], radius=bar_h // 2, fill=COLOR_PILL)

    cy = y + bar_h // 2
    positions = [x0 + 68, x0 + 152, center_x, x0 + bar_w - 152, x0 + bar_w - 68]

    # 1. Home Icon
    hx = positions[0]
    draw.polygon([(hx, cy - 14), (hx - 15, cy - 1), (hx + 15, cy - 1)], fill=COLOR_WHITE)
    draw.rectangle([(hx - 10, cy - 1), (hx + 10, cy + 13)], fill=COLOR_WHITE)

    # 2. Search Icon
    sx = positions[1]
    draw.ellipse([(sx - 12, cy - 12), (sx + 6, cy + 6)], outline=COLOR_WHITE, width=3)
    draw.line([(sx + 4, cy + 4), (sx + 13, cy + 13)], fill=COLOR_WHITE, width=3)

    # 3. Center Blue '+' Circle
    px = positions[2]
    pr = 26
    draw.ellipse([(px - pr, cy - pr), (px + pr, cy + pr)], fill=COLOR_BLUE, outline=COLOR_WHITE, width=2)
    draw.line([(px - 10, cy), (px + 10, cy)], fill=COLOR_WHITE, width=3)
    draw.line([(px, cy - 10), (px, cy + 10)], fill=COLOR_WHITE, width=3)

    # 4. User Icon
    ux = positions[3]
    draw.ellipse([(ux - 6, cy - 13), (ux + 6, cy - 1)], fill=COLOR_WHITE)
    draw.pieslice([(ux - 13, cy + 1), (ux + 13, cy + 20)], 180, 360, fill=COLOR_WHITE)

    # 5. Share Icon
    shx = positions[4]
    p_left = (shx - 9, cy)
    p_top = (shx + 9, cy - 10)
    p_bot = (shx + 9, cy + 10)
    draw.line([p_left, p_top], fill=COLOR_WHITE, width=3)
    draw.line([p_left, p_bot], fill=COLOR_WHITE, width=3)
    for cx_p, cy_p in (p_left, p_top, p_bot):
        draw.ellipse([(cx_p - 4, cy_p - 4), (cx_p + 4, cy_p + 4)], fill=COLOR_WHITE)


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
    scrim = None
    watermark_bg = None
    watermark_overlay = None
    rgb_out = None

    try:
        with Image.open(cover_path) as raw_cover:
            needs_upscale = raw_cover.width < LEFT_W or raw_cover.height < CANVAS_H
            cover = raw_cover.convert("RGB")

        canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), COLOR_BG_LIGHT)
        brand_name = _sanitize_text(getattr(Config, "CHANNEL_BRAND_NAME", "MANHWA FLIX")).upper()

        # --- 1. LEFT SIDE (820x1000): Full Vertical HD Cover + Bottom Scrim ---
        left_panel = ImageOps.fit(
            cover, (LEFT_W, CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.2)
        )
        if needs_upscale:
            left_panel = left_panel.filter(
                ImageFilter.UnsharpMask(radius=1.2, percent=95, threshold=3)
            )
        left_rgba = left_panel.convert("RGBA")

        # Smooth bottom dark gradient for left footer text
        scrim_h = 220
        scrim = Image.new("RGBA", (LEFT_W, scrim_h), (0, 0, 0, 0))
        s_draw = ImageDraw.Draw(scrim)
        for row in range(scrim_h):
            alpha = int(190 * ((row / scrim_h) ** 1.5))
            s_draw.line([(0, row), (LEFT_W, row)], fill=(8, 10, 16, alpha))
        left_rgba.alpha_composite(scrim, (0, CANVAS_H - scrim_h))
        canvas.paste(left_rgba, (0, 0))
        left_rgba.close()

        # --- 2. RIGHT SIDE (1180x1000): Frosted White Editorial Panel ---
        watermark_bg = ImageOps.fit(
            cover, (RIGHT_W, CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.3)
        ).filter(ImageFilter.GaussianBlur(radius=3)).convert("RGBA")
        watermark_overlay = Image.new("RGBA", (RIGHT_W, CANVAS_H), COLOR_FROST_MASK)
        watermark_bg.alpha_composite(watermark_overlay)
        canvas.paste(watermark_bg, (RIGHT_X, 0))

        draw = ImageDraw.Draw(canvas, "RGBA")

        # --- 3. LEFT BOTTOM FOOTER (PROMO TEXT | BRAND) ---
        font_promo = _load_font(bold=True, size=14)
        font_left_brand = _load_font(bold=True, size=30)

        promo_lines = [
            "STAY CONNECTED FOR EXCITING UPDATES,",
            "EXCLUSIVE CHAPTERS, RELEASE SCHEDULES, AND",
            "SNEAK PEEKS INTO UPCOMING MANHWAS......",
        ]
        promo_x = 100
        promo_y = CANVAS_H - 112
        for idx, pline in enumerate(promo_lines):
            draw.text((promo_x, promo_y + idx * 20), pline, font=font_promo, fill=(235, 240, 248, 235))

        div_x = 468
        draw.line([(div_x, promo_y - 4), (div_x, promo_y + 62)], fill=COLOR_WHITE, width=3)
        draw.text((div_x + 20, promo_y + 12), brand_name, font=font_left_brand, fill=COLOR_WHITE)

        # --- 4. RIGHT TOP HEADER BAR ---
        pad_x = 88
        text_x = RIGHT_X + pad_x
        max_text_w = RIGHT_W - (pad_x * 2)

        font_top_brand = _load_font(bold=True, size=24)
        font_tagline = _load_font(bold=True, size=16)

        draw.text((text_x, 54), brand_name, font=font_top_brand, fill=COLOR_BLACK)

        tagline = "WHERE EVERY MANHWA MOMENT LIVES FOREVER"
        tag_w, _ = _text_size(draw, tagline, font_tagline)
        draw.text((RIGHT_X + RIGHT_W - pad_x - 86 - tag_w, 60), tagline, font=font_tagline, fill=COLOR_TAGLINE)
        _draw_hamburger(draw, RIGHT_X + RIGHT_W - pad_x - 36, 56)

        # --- 5. TITLE (HEAVY BLACK, MAX 2 LINES) ---
        cursor_y = 335
        font_title, title_lines, title_line_h = _fit_title(draw, title, max_text_w)
        for line in title_lines:
            draw.text((text_x, cursor_y), line, font=font_title, fill=COLOR_BLACK)
            cursor_y += title_line_h
        cursor_y += 32

        # --- 6. SYNOPSIS (CLEAN 4-LINE EDITORIAL PARAGRAPH) ---
        font_synopsis = _load_font(bold=False, size=25)
        clean_syn = _sanitize_text(censor_text(synopsis)) or "Read all chapters in crisp HD PDF format."
        syn_lines = _wrap_by_width(draw, clean_syn, font_synopsis, max_text_w, max_lines=4)
        for line in syn_lines:
            draw.text((text_x, cursor_y), line, font=font_synopsis, fill=COLOR_SYNOPSIS)
            cursor_y += 36

        # --- 7. ACTION ROW: [ READ NOW ] BLACK PILL + BOOKMARK CIRCLE ---
        pill_y = max(cursor_y + 42, 718)
        pill_h = 68
        pill_w = 236
        draw.rounded_rectangle(
            [(text_x, pill_y), (text_x + pill_w, pill_y + pill_h)],
            radius=pill_h // 2,
            fill=COLOR_PILL,
        )

        font_btn = _load_font(bold=True, size=22)
        w1, h1 = _text_size(draw, "READ ", font_btn)
        w2, _ = _text_size(draw, "NOW", font_btn)
        start_bx = text_x + (pill_w - (w1 + w2)) // 2
        start_by = pill_y + (pill_h - h1) // 2 - 2
        draw.text((start_bx, start_by), "READ ", font=font_btn, fill=COLOR_WHITE)
        draw.text((start_bx + w1, start_by), "NOW", font=font_btn, fill=COLOR_BLUE)

        _draw_bookmark_circle(draw, text_x + pill_w + 56, pill_y + pill_h // 2, r=34)

        # --- 8. BOTTOM FLOATING NAVBAR ---
        _draw_bottom_navbar(draw, RIGHT_X + RIGHT_W // 2, CANVAS_H - 116)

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
        for img in (rgb_out, watermark_overlay, watermark_bg, scrim, left_panel, cover, canvas):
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