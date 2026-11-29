import asyncio
import io
import os
import textwrap
from typing import Optional, List
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

# 16:9 Canvas dimensions
CANVAS_W = 1280
CANVAS_H = 720
LEFT_W = 480
RIGHT_W = CANVAS_W - LEFT_W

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


def _wrap_text(text: str, max_chars: int, max_lines: int) -> List[str]:
    clean = " ".join((text or "").split())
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

        canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), (244, 246, 249, 255))

        # --- RIGHT PANEL: Subtle faded cover background + light info card ---
        bg_right = ImageOps.fit(cover, (RIGHT_W, CANVAS_H), method=Image.Resampling.LANCZOS)
        bg_right = bg_right.filter(ImageFilter.GaussianBlur(radius=22)).convert("RGBA")
        light_overlay = Image.new("RGBA", (RIGHT_W, CANVAS_H), (245, 247, 250, 224))
        right_panel = Image.alpha_composite(bg_right, light_overlay)
        canvas.paste(right_panel, (LEFT_W, 0))

        # --- LEFT PANEL: Cleanly cropped cover + bottom watermark gradient ---
        left_panel = ImageOps.fit(cover, (LEFT_W, CANVAS_H), method=Image.Resampling.LANCZOS).convert("RGBA")

        # Subtle bottom gradient for watermark legibility
        grad_h = 110
        gradient = Image.new("RGBA", (LEFT_W, grad_h), (0, 0, 0, 0))
        grad_draw = ImageDraw.Draw(gradient)
        for y in range(grad_h):
            alpha = int(175 * (y / grad_h))
            grad_draw.line([(0, y), (LEFT_W, y)], fill=(10, 12, 18, alpha))
        left_panel.alpha_composite(gradient, (0, CANVAS_H - grad_h))

        canvas.paste(left_panel, (0, 0))

        # --- DRAW TYPOGRAPHY ---
        draw = ImageDraw.Draw(canvas)

        font_brand_sm = _load_font(FONT_BOLD_PATHS, 18)
        font_brand_top = _load_font(FONT_BOLD_PATHS, 20)
        font_title = _load_font(FONT_BOLD_PATHS, 42)
        font_label = _load_font(FONT_BOLD_PATHS, 18)
        font_genre = _load_font(FONT_REG_PATHS, 22)
        font_synopsis = _load_font(FONT_REG_PATHS, 23)

        # Left bottom watermark: MANHWA FLIX
        wm_text = "MANHWA FLIX"
        wm_bbox = draw.textbbox((0, 0), wm_text, font=font_brand_sm)
        wm_w = wm_bbox[2] - wm_bbox[0]
        draw.text(
            ((LEFT_W - wm_w) // 2, CANVAS_H - 42),
            wm_text,
            font=font_brand_sm,
            fill=(255, 255, 255, 225),
        )

        # Subtle vertical divider between left and right panels
        draw.line([(LEFT_W, 0), (LEFT_W, CANVAS_H)], fill=(210, 216, 226, 255), width=2)

        # Right panel margins
        pad_x = LEFT_W + 52
        right_edge = CANVAS_W - 48

        # Top-right branding
        top_brand = "MANHWA FLIX"
        tb_bbox = draw.textbbox((0, 0), top_brand, font=font_brand_top)
        tb_w = tb_bbox[2] - tb_bbox[0]
        draw.text(
            (right_edge - tb_w, 34),
            top_brand,
            font=font_brand_top,
            fill=(71, 85, 105, 230),
        )

        # Title (max 2 lines)
        cursor_y = 92
        title_lines = _wrap_text(title or "Unknown Title", max_chars=28, max_lines=2)
        for line in title_lines:
            draw.text((pad_x, cursor_y), line, font=font_title, fill=(15, 23, 42, 255))
            cursor_y += 54

        # Accent divider bar
        cursor_y += 12
        draw.rounded_rectangle(
            [(pad_x, cursor_y), (pad_x + 96, cursor_y + 5)],
            radius=3,
            fill=(37, 99, 235, 255),
        )
        cursor_y += 28

        # Genres
        clean_genres = (genres or "").strip()
        if clean_genres and clean_genres.lower() != "uncategorized":
            draw.text((pad_x, cursor_y), "GENRES", font=font_label, fill=(37, 99, 235, 255))
            cursor_y += 28
            genre_lines = _wrap_text(clean_genres, max_chars=52, max_lines=2)
            for line in genre_lines:
                draw.text((pad_x, cursor_y), line, font=font_genre, fill=(51, 65, 85, 255))
                cursor_y += 30
            cursor_y += 22

        # Synopsis preview
        draw.text((pad_x, cursor_y), "SYNOPSIS", font=font_label, fill=(37, 99, 235, 255))
        cursor_y += 30
        syn_lines = _wrap_text(
            synopsis or "No synopsis available for this title.",
            max_chars=54,
            max_lines=6,
        )
        for line in syn_lines:
            if cursor_y > CANVAS_H - 55:
                break
            draw.text((pad_x, cursor_y), line, font=font_synopsis, fill=(55, 65, 81, 255))
            cursor_y += 33

        # Export to BytesIO (JPEG)
        output = io.BytesIO()
        canvas.convert("RGB").save(output, format="JPEG", quality=90, optimize=True)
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
