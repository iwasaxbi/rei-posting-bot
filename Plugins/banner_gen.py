import asyncio
import io
import os
import re
import textwrap
from typing import List, Optional
from PIL import Image, ImageDraw, ImageFont, ImageOps

# 16:9 Editorial Dual-Panel Dimensions (45% Left Cover / 55% Right Info)
CANVAS_W = 1280
CANVAS_H = 720
LEFT_W = 576
RIGHT_W = CANVAS_W - LEFT_W

# Color Palette
COLOR_ACCENT = (184, 90, 58, 255)      # Warm Terracotta / Rust
COLOR_INK_DARK = (15, 18, 24, 255)     # Deep Charcoal / Black
COLOR_INK_BODY = (38, 42, 50, 255)     # Clean Body Text
COLOR_WHITE = (255, 255, 255, 245)
COLOR_WHITE_SOFT = (240, 242, 245, 230)
COLOR_BG_WASH = (232, 236, 242, 218)   # Soft Light Wash over Monochrome Cover

FONT_BOLD_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
]

FONT_REG_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
]


def _load_font(paths: List[str], size: int) -> ImageFont.FreeTypeFont:
    for path in paths:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _sanitize_text(text: str) -> str:
    """Remove emojis/unsupported glyphs so Pillow never renders tofu boxes."""
    if not text:
        return ""
    cleaned = re.sub(r"[^\x20-\x7E\u2018\u2019\u201C\u201D\u2013\u2014]", "", text)
    return " ".join(cleaned.split())


def _wrap_text(text: str, max_chars: int, max_lines: int) -> List[str]:
    clean = _sanitize_text(text)
    if not clean:
        return []
    lines = textwrap.wrap(clean, width=max_chars)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        if len(lines[-1]) > max_chars - 3:
            lines[-1] = lines[-1][: max_chars - 3].rstrip() + "..."
        else:
            lines[-1] = lines[-1].rstrip(".") + "..."
    return lines


def _build_banner_sync(
    cover_path: str,
    title: str,
    genres: str,
    synopsis: str,
) -> Optional[io.BytesIO]:
    try:
        with Image.open(cover_path) as raw_cover:
            cover = raw_cover.convert("RGB")

        canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), (235, 238, 243, 255))

        # --- RIGHT PANEL: Crisp faded monochrome cover background ---
        bg_right = ImageOps.fit(cover, (RIGHT_W, CANVAS_H), method=Image.Resampling.LANCZOS)
        bg_right = ImageOps.grayscale(bg_right).convert("RGBA")
        wash = Image.new("RGBA", (RIGHT_W, CANVAS_H), COLOR_BG_WASH)
        right_panel = Image.alpha_composite(bg_right, wash)
        canvas.paste(right_panel, (LEFT_W, 0))

        # --- LEFT PANEL: Full-bleed cover + bottom dark gradient ---
        left_panel = ImageOps.fit(cover, (LEFT_W, CANVAS_H), method=Image.Resampling.LANCZOS).convert("RGBA")
        grad_h = 165
        gradient = Image.new("RGBA", (LEFT_W, grad_h), (0, 0, 0, 0))
        grad_draw = ImageDraw.Draw(gradient)
        for y in range(grad_h):
            alpha = int(205 * ((y / grad_h) ** 1.25))
            grad_draw.line([(0, y), (LEFT_W, y)], fill=(8, 10, 14, alpha))
        left_panel.alpha_composite(gradient, (0, CANVAS_H - grad_h))
        canvas.paste(left_panel, (0, 0))

        draw = ImageDraw.Draw(canvas)

        # Load Fonts
        font_nav = _load_font(FONT_BOLD_PATHS, 17)
        font_brand_top = _load_font(FONT_BOLD_PATHS, 19)
        font_label = _load_font(FONT_BOLD_PATHS, 15)
        font_title = _load_font(FONT_BOLD_PATHS, 44)
        font_genre = _load_font(FONT_BOLD_PATHS, 19)
        font_synopsis = _load_font(FONT_REG_PATHS, 19)
        font_wm_sub = _load_font(FONT_BOLD_PATHS, 11)
        font_wm_brand = _load_font(FONT_BOLD_PATHS, 23)

        # --- LEFT BOTTOM EDITORIAL LOCKUP ---
        tagline_lines = [
            "DISCOVER NEW MANGA, EXPLORE",
            "EPIC MANHWAS, AND NEVER MISS",
            "A CHAPTER OR RELEASE AGAIN.....",
        ]
        tagline_x = 88
        tagline_y = CANVAS_H - 78
        for i, t_line in enumerate(tagline_lines):
            draw.text((tagline_x, tagline_y + i * 16), t_line, font=font_wm_sub, fill=COLOR_WHITE_SOFT)

        divider_x = 326
        draw.line([(divider_x, CANVAS_H - 80), (divider_x, CANVAS_H - 30)], fill=COLOR_WHITE, width=2)

        brand_x = divider_x + 16
        draw.text((brand_x, CANVAS_H - 82), "MANHWA", font=font_wm_brand, fill=COLOR_WHITE)
        draw.text((brand_x, CANVAS_H - 56), "FLIX", font=font_wm_brand, fill=COLOR_WHITE)

        # --- RIGHT PANEL LAYOUT ---
        pad_x = LEFT_W + 46
        right_edge = CANVAS_W - 44

        # Top Nav Bar (Left)
        nav_items = ["Home", "Manga", "About", "Search"]
        nav_x = pad_x
        nav_y = 40
        for item in nav_items:
            draw.text((nav_x, nav_y), item, font=font_nav, fill=COLOR_INK_DARK)
            bbox = draw.textbbox((0, 0), item, font=font_nav)
            nav_x += (bbox[2] - bbox[0]) + 34

        # Top Brand (Right): "MANHWA FLIX" (two-tone)
        part_a = "MANHWA "
        part_b = "FLIX"
        w_a = draw.textbbox((0, 0), part_a, font=font_brand_top)[2]
        w_b = draw.textbbox((0, 0), part_b, font=font_brand_top)[2]
        brand_start_x = right_edge - (w_a + w_b)
        draw.text((brand_start_x, nav_y - 1), part_a, font=font_brand_top, fill=COLOR_INK_DARK)
        draw.text((brand_start_x + w_a, nav_y - 1), part_b, font=font_brand_top, fill=COLOR_ACCENT)

        # Main Info Block
        cursor_y = 185

        # TITLE
        draw.text((pad_x, cursor_y), "TITLE", font=font_label, fill=COLOR_ACCENT)
        cursor_y += 24
        title_lines = _wrap_text(title or "Unknown Title", max_chars=24, max_lines=2)
        for line in title_lines:
            draw.text((pad_x, cursor_y), line, font=font_title, fill=COLOR_INK_DARK)
            cursor_y += 52
        cursor_y += 14

        # GENRES
        clean_genres = _sanitize_text(genres).upper()
        if clean_genres and clean_genres != "UNCATEGORIZED":
            draw.text((pad_x, cursor_y), "GENRES", font=font_label, fill=COLOR_ACCENT)
            cursor_y += 23
            genre_lines = _wrap_text(clean_genres, max_chars=46, max_lines=2)
            for line in genre_lines:
                draw.text((pad_x, cursor_y), line, font=font_genre, fill=COLOR_INK_DARK)
                cursor_y += 26
            cursor_y += 18

        # SYNOPSIS
        draw.text((pad_x, cursor_y), "SYNOPSIS", font=font_label, fill=COLOR_ACCENT)
        cursor_y += 24
        syn_lines = _wrap_text(
            synopsis or "No synopsis available for this title.",
            max_chars=60,
            max_lines=4,
        )
        for line in syn_lines:
            if cursor_y > CANVAS_H - 95:
                break
            draw.text((pad_x, cursor_y), line, font=font_synopsis, fill=COLOR_INK_BODY)
            cursor_y += 27

        # Bottom Horizontal Accent Line
        line_y = min(cursor_y + 24, CANVAS_H - 65)
        draw.line([(pad_x, line_y), (right_edge, line_y)], fill=COLOR_ACCENT, width=2)

        # Export to BytesIO (JPEG)
        output = io.BytesIO()
        canvas.convert("RGB").save(output, format="JPEG", quality=92, optimize=True)
        output.seek(0)
        output.name = "banner.jpg"
        return output

    except Exception:
        return None


async def generate_dual_banner(
    cover_path: str,
    title: str,
    genres: str,
    synopsis: str,
) -> Optional[io.BytesIO]:
    """Non-blocking wrapper for dual-panel banner generation."""
    if not cover_path or not os.path.exists(cover_path):
        return None
    return await asyncio.to_thread(_build_banner_sync, cover_path, title, genres, synopsis)
