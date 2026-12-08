import asyncio
import io
import math
import os
import re
from functools import lru_cache
from typing import List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

# 16:9 HD Anilist-Style Dark Ambient Split Card
CANVAS_W = 1600
CANVAS_H = 900
SLANT_TOP_X = int(CANVAS_W * 0.58)     # 928px (top-left of slanted hero)
SLANT_BOT_X = int(CANVAS_W * 0.53)     # 848px (bottom-left of slanted hero)
HERO_W = CANVAS_W - SLANT_BOT_X        # 752px

# Color Palette
COLOR_BG_BASE = (15, 17, 23, 255)      # #0F1117 Deep Slate
COLOR_META = (200, 205, 214, 255)      # #C8CDD6 Soft Light-Grey
COLOR_WHITE = (255, 255, 255, 255)     # #FFFFFF
COLOR_ACCENT = (91, 164, 207, 255)     # #5BA4CF Accent Blue
COLOR_PILL_BG = (15, 17, 23, 175)      # Dark Translucent Pill
COLOR_PILL_BORDER = (255, 255, 255, 55)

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


@lru_cache(maxsize=1)
def _get_slanted_mask() -> Image.Image:
    """Cached 2x supersampled anti-aliased diagonal mask for the right hero art."""
    scale = 2
    w, h = CANVAS_W * scale, CANVAS_H * scale
    mask = Image.new("L", (w, h), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.polygon(
        [(SLANT_TOP_X * scale, 0), (w, 0), (w, h), (SLANT_BOT_X * scale, h)],
        fill=255,
    )
    aa_mask = mask.resize((CANVAS_W, CANVAS_H), resample=Image.Resampling.LANCZOS)
    mask.close()
    return aa_mask


@lru_cache(maxsize=1)
def _get_ambient_overlay() -> Image.Image:
    """Cached dark-slate horizontal gradient overlay for text contrast."""
    strip = Image.new("RGBA", (CANVAS_W, 1))
    pixels = []
    for x in range(CANVAS_W):
        ratio = x / max(CANVAS_W - 1, 1)
        alpha = int(218 - 30 * ratio)  # ~0.85 left -> ~0.74 right
        pixels.append((15, 17, 23, alpha))
    strip.putdata(pixels)
    overlay = strip.resize((CANVAS_W, CANVAS_H), resample=Image.Resampling.BILINEAR)
    strip.close()
    return overlay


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
    for size, line_h in ((68, 80), (58, 68), (48, 58), (40, 48)):
        font = _load_font(bold=True, size=size)
        lines = _wrap_by_width(draw, clean, font, max_width, max_lines=2)
        if not lines[-1].endswith("...") or size == 40:
            return font, lines, line_h
    font = _load_font(bold=True, size=40)
    return font, _wrap_by_width(draw, clean, font, max_width, max_lines=2), 48


def _parse_genres(genres: str, limit: int = 3) -> List[str]:
    clean = _sanitize_text(genres)
    if not clean or clean.upper() == "UNCATEGORIZED":
        return []
    parts = [p.strip().title() for p in re.split(r"[,|/•]+", clean) if p.strip()]
    return parts[:limit]


def _draw_star(draw: ImageDraw.ImageDraw, cx: int, cy: int, r_outer: int, r_inner: int, fill):
    """Draw a crisp 5-pointed vector star (avoids missing font glyph issues)."""
    pts = []
    for i in range(10):
        angle = math.radians(-90 + i * 36)
        r = r_outer if i % 2 == 0 else r_inner
        pts.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    draw.polygon(pts, fill=fill)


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
) -> Optional[io.BytesIO]:
    cover = None
    small_bg = None
    blurred_bg = None
    canvas = None
    hero_crop = None
    hero_layer = None
    rgb_out = None

    try:
        with Image.open(cover_path) as raw_cover:
            cover = raw_cover.convert("RGB")

        # 1. Left Ambient Blurred Background (fast downscale -> blur -> upscale)
        small_bg = ImageOps.fit(cover, (400, 225), method=Image.Resampling.BILINEAR)
        blurred_bg = small_bg.filter(ImageFilter.GaussianBlur(radius=10)).resize(
            (CANVAS_W, CANVAS_H), resample=Image.Resampling.BILINEAR
        )
        canvas = blurred_bg.convert("RGBA")
        canvas.alpha_composite(_get_ambient_overlay())

        # 2. Right Slanted Sharp HD Hero Artwork
        hero_crop = ImageOps.fit(
            cover,
            (HERO_W, CANVAS_H),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.2),
        ).convert("RGBA")
        hero_layer = Image.new("RGBA", (CANVAS_W, CANVAS_H), (0, 0, 0, 0))
        hero_layer.paste(hero_crop, (SLANT_BOT_X, 0))
        canvas.paste(hero_layer, (0, 0), _get_slanted_mask())

        # Subtle soft seam shadow along the diagonal edge
        draw = ImageDraw.Draw(canvas, "RGBA")
        draw.line(
            [(SLANT_TOP_X, 0), (SLANT_BOT_X, CANVAS_H)],
            fill=(15, 17, 23, 140),
            width=4,
        )

        # 3. Minimal Left Typography Stack
        pad_x = 76
        max_text_w = SLANT_BOT_X - pad_x - 44  # Safe margin before diagonal edge

        # Top Metadata Line: Year • Type • Chapters
        meta_parts = []
        if year:
            meta_parts.append(_sanitize_text(str(year)))
        meta_parts.append(_sanitize_text(media_type or "Manhwa"))
        if chapters:
            ch_clean = _sanitize_text(str(chapters))
            meta_parts.append(ch_clean if "chapter" in ch_clean.lower() else f"{ch_clean} Chapters")
        else:
            meta_parts.append("Featured")

        meta_text = "  •  ".join(p for p in meta_parts if p)
        font_meta = _load_font(bold=True, size=24)
        draw.text((pad_x, 185), meta_text, font=font_meta, fill=COLOR_META)

        # Main Series Title (Bold White, Max 2 Lines)
        cursor_y = 240
        font_title, title_lines, line_h = _fit_title(draw, title, max_text_w)
        for line in title_lines:
            draw.text((pad_x, cursor_y), line, font=font_title, fill=COLOR_WHITE)
            cursor_y += line_h

        # Subtitle / Author / Brand in Accent Blue
        cursor_y += 18
        sub_text = _sanitize_text(author) if author else "Manhwa Flix"
        font_sub = _load_font(bold=True, size=28)
        draw.text((pad_x, cursor_y), sub_text, font=font_sub, fill=COLOR_ACCENT)

        # Lower-Left Rating Stat (Vector Star + Bold Score)
        rating_y = 635
        _draw_star(draw, pad_x + 20, rating_y + 24, r_outer=20, r_inner=8, fill=COLOR_ACCENT)
        font_score = _load_font(bold=True, size=46)
        score_text = _sanitize_text(str(rating)) if rating else "8.8"
        draw.text((pad_x + 56, rating_y), score_text, font=font_score, fill=COLOR_WHITE)

        # Bottom-Left Genre Pills (Up to 3 Rounded Translucent Badges)
        genre_list = _parse_genres(genres, limit=3)
        if genre_list:
            font_pill = _load_font(bold=True, size=20)
            pill_x = pad_x
            pill_y = 740
            pill_h = 46
            pill_pad_x = 24

            for g in genre_list:
                tw, th = _text_size(draw, g, font_pill)
                pill_w = tw + pill_pad_x * 2
                if pill_x + pill_w > SLANT_BOT_X - 36:
                    break
                draw.rounded_rectangle(
                    [(pill_x, pill_y), (pill_x + pill_w, pill_y + pill_h)],
                    radius=23,
                    fill=COLOR_PILL_BG,
                    outline=COLOR_PILL_BORDER,
                    width=2,
                )
                draw.text(
                    (pill_x + pill_pad_x, pill_y + (pill_h - th) // 2 - 2),
                    g,
                    font=font_pill,
                    fill=COLOR_WHITE,
                )
                pill_x += pill_w + 16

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
        for img in (rgb_out, hero_layer, hero_crop, canvas, blurred_bg, small_bg, cover):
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
) -> Optional[io.BytesIO]:
    """Non-blocking wrapper for Anilist-style dark ambient split-card banner."""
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
    )