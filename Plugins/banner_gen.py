import asyncio
import io
import os
import re
from functools import lru_cache
from typing import List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageOps

# 16:9 High-Res Editorial Split (60% Artwork / 40% Info)
CANVAS_W = 1600
CANVAS_H = 900
LEFT_W = 960
RIGHT_W = CANVAS_W - LEFT_W

# Editorial Color Palette
COLOR_BG_LIGHT = (250, 250, 252, 255)
COLOR_ACCENT = (216, 27, 96, 255)        # Crisp Editorial Crimson
COLOR_ACCENT_SOFT = (216, 27, 96, 26)    # Soft Tint for Pills
COLOR_INK_DARK = (18, 21, 28, 255)       # Deep Charcoal
COLOR_INK_MUTED = (110, 116, 130, 255)   # Subtle Metadata Gray
COLOR_DIVIDER = (228, 231, 238, 255)
COLOR_DOT = (220, 224, 232, 255)
COLOR_WHITE = (255, 255, 255, 255)
COLOR_WHITE_SOFT = (240, 242, 246, 215)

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


def _sanitize_text(text: str) -> str:
    """Strip emojis/unsupported glyphs so Pillow never renders tofu boxes."""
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
    """Pixel-accurate word wrap with clean ellipsis truncation."""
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
        # Truncate last line with ellipsis if text overflowed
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
    """Select the largest clean title font size that fits within 3 lines."""
    clean = (_sanitize_text(title) or "UNKNOWN TITLE").upper()
    for size, line_h in ((56, 66), (48, 58), (40, 48)):
        font = _load_font(bold=True, size=size)
        lines = _wrap_by_width(draw, clean, font, max_width, max_lines=3)
        if not lines[-1].endswith("...") or size == 40:
            return font, lines, line_h
    font = _load_font(bold=True, size=40)
    return font, _wrap_by_width(draw, clean, font, max_width, max_lines=3), 48


def _parse_genres(genres: str, limit: int = 3) -> List[str]:
    clean = _sanitize_text(genres)
    if not clean or clean.upper() == "UNCATEGORIZED":
        return []
    parts = [p.strip().upper() for p in re.split(r"[,|/•]+", clean) if p.strip()]
    return parts[:limit]


def _make_bottom_gradient(width: int, height: int, max_alpha: int = 190) -> Image.Image:
    """Fast 1px-strip vertical gradient scaled horizontally (no per-row draw loops)."""
    strip = Image.new("RGBA", (1, height))
    pixels = [(10, 12, 18, int(max_alpha * ((y / max(height - 1, 1)) ** 1.4))) for y in range(height)]
    strip.putdata(pixels)
    gradient = strip.resize((width, height), resample=Image.Resampling.BILINEAR)
    strip.close()
    return gradient


def _build_banner_sync(
    cover_path: str,
    title: str,
    genres: str,
    synopsis: str,  # Kept for signature compatibility; omitted from layout for minimal aesthetic
) -> Optional[io.BytesIO]:
    canvas = None
    left_panel = None
    gradient = None
    rgb_out = None

    try:
        with Image.open(cover_path) as raw_cover:
            cover = raw_cover.convert("RGB")
            # Upper-weighted crop keeps character faces framed cleanly
            left_panel = ImageOps.fit(
                cover,
                (LEFT_W, CANVAS_H),
                method=Image.Resampling.LANCZOS,
                centering=(0.5, 0.25),
            ).convert("RGBA")
            cover.close()

        canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), COLOR_BG_LIGHT)

        # --- LEFT PANEL (60%): Full-Bleed Artwork + Subtle Bottom Gradient ---
        grad_h = 170
        gradient = _make_bottom_gradient(LEFT_W, grad_h, max_alpha=185)
        left_panel.alpha_composite(gradient, (0, CANVAS_H - grad_h))
        canvas.paste(left_panel, (0, 0))

        draw = ImageDraw.Draw(canvas)

        # Subtle vertical accent seam between artwork and editorial panel
        draw.rectangle([(LEFT_W, 0), (LEFT_W + 4, CANVAS_H)], fill=COLOR_ACCENT)

        # Minimal bottom-left watermark on artwork
        font_wm = _load_font(bold=True, size=20)
        draw.line([(44, CANVAS_H - 64), (44, CANVAS_H - 36)], fill=COLOR_ACCENT, width=4)
        draw.text((60, CANVAS_H - 62), "MANHWA FLIX", font=font_wm, fill=COLOR_WHITE_SOFT)

        # --- RIGHT PANEL (40%): Clean Editorial Info Surface ---
        pad_x = LEFT_W + 56
        right_edge = CANVAS_W - 52
        content_w = right_edge - pad_x

        # Subtle decorative dot-grid in top-right corner
        for row in range(4):
            for col in range(5):
                dx = right_edge - 70 + col * 16
                dy = 48 + row * 16
                draw.ellipse([(dx, dy), (dx + 4, dy + 4)], fill=COLOR_DOT)

        # Top Brand Lockup
        font_brand = _load_font(bold=True, size=22)
        part_a, part_b = "MANHWA ", "FLIX"
        w_a, _ = _text_size(draw, part_a, font_brand)
        draw.text((pad_x, 54), part_a, font=font_brand, fill=COLOR_INK_DARK)
        draw.text((pad_x + w_a, 54), part_b, font=font_brand, fill=COLOR_ACCENT)
        draw.line([(pad_x, 96), (pad_x + 56, 96)], fill=COLOR_ACCENT, width=3)

        # Main Centered Editorial Block
        cursor_y = 225

        # Eyebrow Tag
        font_eyebrow = _load_font(bold=True, size=15)
        draw.text((pad_x, cursor_y), "FEATURED SERIES", font=font_eyebrow, fill=COLOR_ACCENT)
        cursor_y += 34

        # Bold Auto-Scaled Title
        font_title, title_lines, line_h = _fit_title(draw, title, content_w)
        for line in title_lines:
            draw.text((pad_x, cursor_y), line, font=font_title, fill=COLOR_INK_DARK)
            cursor_y += line_h
        cursor_y += 28

        # Compact Genre Pills
        genre_list = _parse_genres(genres, limit=3)
        if genre_list:
            font_pill = _load_font(bold=True, size=15)
            pill_x = pad_x
            pill_y = cursor_y
            pill_h = 36
            pad_h = 18

            for g in genre_list:
                tw, th = _text_size(draw, g, font_pill)
                pill_w = tw + pad_h * 2
                if pill_x + pill_w > right_edge:
                    pill_x = pad_x
                    pill_y += pill_h + 12

                draw.rounded_rectangle(
                    [(pill_x, pill_y), (pill_x + pill_w, pill_y + pill_h)],
                    radius=18,
                    fill=COLOR_ACCENT_SOFT,
                    outline=COLOR_ACCENT,
                    width=1,
                )
                draw.text(
                    (pill_x + pad_h, pill_y + (pill_h - th) // 2 - 2),
                    g,
                    font=font_pill,
                    fill=COLOR_ACCENT,
                )
                pill_x += pill_w + 12

            cursor_y = pill_y + pill_h + 44
        else:
            cursor_y += 16

        # Crisp CTA Pill ("READ NOW")
        font_cta = _load_font(bold=True, size=18)
        cta_text = "READ NOW"
        cta_w, cta_h = 200, 56
        cta_y = min(cursor_y, CANVAS_H - 165)

        draw.rounded_rectangle(
            [(pad_x, cta_y), (pad_x + cta_w, cta_y + cta_h)],
            radius=28,
            fill=COLOR_INK_DARK,
        )
        tw, th = _text_size(draw, cta_text, font_cta)
        draw.text(
            (pad_x + (cta_w - tw) // 2, cta_y + (cta_h - th) // 2 - 2),
            cta_text,
            font=font_cta,
            fill=COLOR_WHITE,
        )

        # Accent Circle Badge beside CTA
        badge_x = pad_x + cta_w + 16
        draw.ellipse([(badge_x, cta_y), (badge_x + cta_h, cta_y + cta_h)], fill=COLOR_ACCENT)
        arrow_w, arrow_h = _text_size(draw, ">", font_cta)
        draw.text(
            (badge_x + (cta_h - arrow_w) // 2, cta_y + (cta_h - arrow_h) // 2 - 2),
            ">",
            font=font_cta,
            fill=COLOR_WHITE,
        )

        # Minimal Bottom Footer
        draw.line([(pad_x, CANVAS_H - 86), (right_edge, CANVAS_H - 86)], fill=COLOR_DIVIDER, width=2)
        font_footer = _load_font(bold=True, size=14)
        draw.text((pad_x, CANVAS_H - 64), "MANHWA FLIX  |  LATEST RELEASE", font=font_footer, fill=COLOR_INK_MUTED)

        # Crisp JPEG Export (subsampling=0 prevents color/text blur)
        output = io.BytesIO()
        rgb_out = canvas.convert("RGB")
        rgb_out.save(output, format="JPEG", quality=92, subsampling=0, optimize=True)
        output.seek(0)
        output.name = "banner.jpg"
        return output

    except Exception:
        return None

    finally:
        for img in (rgb_out, gradient, left_panel, canvas):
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
) -> Optional[io.BytesIO]:
    """Non-blocking wrapper for dual-panel banner generation."""
    if not cover_path or not os.path.exists(cover_path):
        return None
    return await asyncio.to_thread(_build_banner_sync, cover_path, title, genres, synopsis)