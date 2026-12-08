import asyncio
import io
import os
import re
from functools import lru_cache
from typing import List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageOps

# 16:9 HD Editorial UI Split (42% Left Artwork / 58% Right UI Panel)
CANVAS_W = 1600
CANVAS_H = 900
LEFT_W = 672
RIGHT_W = CANVAS_W - LEFT_W

# Palette (Reference 2 Editorial UI)
COLOR_BG_RIGHT = (247, 247, 247, 255)    # #F7F7F7
COLOR_INK_DARK = (20, 20, 20, 255)       # #141414
COLOR_INK_BODY = (43, 43, 43, 255)       # #2B2B2B
COLOR_INK_MUTED = (120, 120, 125, 255)
COLOR_ACCENT_RED = (214, 30, 38, 255)    # Crisp Editorial Red
COLOR_DIVIDER = (190, 190, 195, 255)
COLOR_WHITE = (255, 255, 255, 255)
COLOR_WHITE_SOFT = (238, 240, 244, 225)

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
    clean = (_sanitize_text(title) or "UNKNOWN TITLE").upper()
    for size, line_h in ((52, 60), (44, 52), (36, 44)):
        font = _load_font(bold=True, size=size)
        lines = _wrap_by_width(draw, clean, font, max_width, max_lines=2)
        if not lines[-1].endswith("...") or size == 36:
            return font, lines, line_h
    font = _load_font(bold=True, size=36)
    return font, _wrap_by_width(draw, clean, font, max_width, max_lines=2), 44


def _make_vertical_gradient(
    width: int,
    height: int,
    color_rgb: Tuple[int, int, int],
    max_alpha: int,
    power: float = 1.35,
) -> Image.Image:
    """Fast 1px-strip vertical gradient scaled horizontally."""
    strip = Image.new("RGBA", (1, height))
    r, g, b = color_rgb
    denom = max(height - 1, 1)
    pixels = [(r, g, b, int(max_alpha * ((y / denom) ** power))) for y in range(height)]
    strip.putdata(pixels)
    grad = strip.resize((width, height), resample=Image.Resampling.BILINEAR)
    strip.close()
    return grad


def _make_rounded_card(img: Image.Image, size: Tuple[int, int], radius: int, centering: Tuple[float, float]) -> Image.Image:
    fitted = ImageOps.fit(img, size, method=Image.Resampling.LANCZOS, centering=centering).convert("RGBA")
    mask = Image.new("L", size, 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([(0, 0), (size[0] - 1, size[1] - 1)], radius=radius, fill=255)
    fitted.putalpha(mask)
    mask.close()
    return fitted


def _draw_chevron(draw: ImageDraw.ImageDraw, x: int, cy: int, size: int, direction: str, color, width: int = 3):
    if direction == "right":
        pts = [(x, cy - size), (x + size, cy), (x, cy + size)]
    else:
        pts = [(x + size, cy - size), (x, cy), (x + size, cy + size)]
    draw.line(pts, fill=color, width=width, joint="curve")


def _build_banner_sync(
    cover_path: str,
    title: str,
    genres: str,
    synopsis: str,
    preview_paths: Optional[List[str]] = None,
) -> Optional[io.BytesIO]:
    canvas = None
    cover = None
    left_panel = None
    left_grad = None
    right_grad = None
    rgb_out = None
    temp_imgs: List[Image.Image] = []

    try:
        with Image.open(cover_path) as raw_cover:
            cover = raw_cover.convert("RGB")

        canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), COLOR_BG_RIGHT)

        # ==========================================
        # 1. LEFT PANEL (42%): FULL-BLEED ARTWORK
        # ==========================================
        left_panel = ImageOps.fit(
            cover, (LEFT_W, CANVAS_H), method=Image.Resampling.LANCZOS, centering=(0.5, 0.2)
        ).convert("RGBA")
        left_grad_h = 240
        left_grad = _make_vertical_gradient(LEFT_W, left_grad_h, (8, 10, 14), max_alpha=215)
        left_panel.alpha_composite(left_grad, (0, CANVAS_H - left_grad_h))
        canvas.paste(left_panel, (0, 0))

        draw = ImageDraw.Draw(canvas)

        # Bottom-Left Editorial Lockup (Mini Synopsis + Vertical Divider + MANHWA FLIX + Dots)
        clean_syn = _sanitize_text(synopsis) or "DISCOVER NEW MANGA, EXPLORE EPIC MANHWAS, AND NEVER MISS A CHAPTER RELEASE."
        font_mini = _load_font(bold=False, size=12)
        font_wm = _load_font(bold=True, size=24)

        mini_lines = _wrap_by_width(draw, clean_syn.upper(), font_mini, max_width=320, max_lines=4)
        mini_x = 138
        mini_y = CANVAS_H - 122
        for i, line in enumerate(mini_lines):
            draw.text((mini_x, mini_y + i * 16), line, font=font_mini, fill=COLOR_WHITE_SOFT)

        div_x = 478
        draw.line([(div_x, CANVAS_H - 122), (div_x, CANVAS_H - 58)], fill=COLOR_WHITE, width=2)

        wm_x = div_x + 18
        draw.text((wm_x, CANVAS_H - 122), "MANHWA", font=font_wm, fill=COLOR_WHITE)
        draw.text((wm_x, CANVAS_H - 92), "FLIX", font=font_wm, fill=COLOR_WHITE)

        # 3 Pagination Dots under Left Lockup
        dot_y = CANVAS_H - 36
        for i in range(3):
            dx = 270 + i * 24
            fill = COLOR_WHITE if i == 0 else (255, 255, 255, 130)
            draw.ellipse([(dx, dot_y), (dx + 12, dot_y + 12)], fill=fill)

        # ==========================================
        # 2. RIGHT PANEL (58%): EDITORIAL UI
        # ==========================================
        pad_x = LEFT_W + 72
        right_edge = CANVAS_W - 64
        content_w = right_edge - pad_x

        # --- Top Header Bar ---
        font_hdr_brand = _load_font(bold=True, size=19)
        draw.text((pad_x, 38), "MANHWA", font=font_hdr_brand, fill=COLOR_INK_DARK)
        draw.text((pad_x, 60), "FLIX", font=font_hdr_brand, fill=COLOR_INK_DARK)

        # Center Subtitle + Thin Horizontal Rule
        font_sub = _load_font(bold=True, size=14)
        sub_text = "YOUR HUB FOR THE LATEST MANGA, MANHWA!"
        sub_w, _ = _text_size(draw, sub_text, font_sub)
        sub_cx = LEFT_W + (RIGHT_W // 2) + 20
        sub_x = sub_cx - (sub_w // 2)
        draw.text((sub_x, 44), sub_text, font=font_sub, fill=COLOR_INK_BODY)
        draw.line([(sub_x - 24, 70), (sub_x + sub_w + 24, 70)], fill=COLOR_INK_DARK, width=2)

        # Right 3-Line Menu Icon
        menu_x = right_edge - 28
        for i in range(3):
            my = 46 + i * 8
            draw.line([(menu_x, my), (right_edge, my)], fill=COLOR_INK_DARK, width=3)

        # --- Main Content Block ---
        cursor_y = 265
        font_title, title_lines, line_h = _fit_title(draw, title, content_w)
        for line in title_lines:
            draw.text((pad_x, cursor_y), line, font=font_title, fill=COLOR_INK_DARK)
            cursor_y += line_h

        cursor_y += 16
        font_syn = _load_font(bold=False, size=16)
        syn_lines = _wrap_by_width(draw, clean_syn.upper(), font_syn, max_width=content_w, max_lines=4)
        for line in syn_lines:
            draw.text((pad_x, cursor_y), line, font=font_syn, fill=COLOR_INK_BODY)
            cursor_y += 24

        # --- Action Row (READ NOW Pill + Bookmark Circle + >>> Chevrons) ---
        action_y = max(cursor_y + 34, 520)
        cta_w, cta_h = 205, 56
        draw.rounded_rectangle(
            [(pad_x, action_y), (pad_x + cta_w, action_y + cta_h)],
            radius=28,
            fill=COLOR_INK_DARK,
        )

        font_cta = _load_font(bold=True, size=19)
        p1, p2 = "READ ", "NOW"
        w1, h1 = _text_size(draw, p1, font_cta)
        w2, _ = _text_size(draw, p2, font_cta)
        tx = pad_x + (cta_w - (w1 + w2)) // 2
        ty = action_y + (cta_h - h1) // 2 - 2
        draw.text((tx, ty), p1, font=font_cta, fill=COLOR_ACCENT_RED)
        draw.text((tx + w1, ty), p2, font=font_cta, fill=COLOR_WHITE)

        # Circular Bookmark Button
        bm_x = pad_x + cta_w + 18
        draw.ellipse([(bm_x, action_y), (bm_x + cta_h, action_y + cta_h)], fill=COLOR_INK_DARK)
        # Bookmark ribbon icon
        bx, by = bm_x + 20, action_y + 15
        draw.polygon(
            [(bx, by), (bx + 16, by), (bx + 16, by + 25), (bx + 8, by + 18), (bx, by + 25)],
            fill=COLOR_WHITE,
        )

        # Far-Right >>> Chevrons
        chev_cy = action_y + cta_h // 2
        for i in range(3):
            _draw_chevron(draw, right_edge - 48 + i * 14, chev_cy, 11, "right", COLOR_INK_DARK, width=3)

        # --- Bottom Preview Carousel Strip ---
        div_y = 612
        draw.line([(pad_x, div_y), (right_edge, div_y)], fill=COLOR_DIVIDER, width=2)

        # 3 Carousel Indicator Dots
        center_x = LEFT_W + RIGHT_W // 2
        for i, r in enumerate((6, 9, 6)):
            dx = center_x - 28 + i * 28
            dy = div_y + 22
            fill = COLOR_INK_DARK if i == 1 else (120, 125, 135, 255)
            draw.ellipse([(dx - r, dy - r), (dx + r, dy + r)], fill=fill)

        # Load optional preview images or fall back to 3 distinct HD cover crops
        sources: List[Image.Image] = []
        if preview_paths:
            for p in preview_paths[:3]:
                if p and os.path.exists(p):
                    try:
                        with Image.open(p) as im:
                            im_rgb = im.convert("RGB")
                            sources.append(im_rgb)
                            temp_imgs.append(im_rgb)
                    except Exception:
                        pass
        while len(sources) < 3:
            sources.append(cover)

        crop_centers = [(0.25, 0.25), (0.5, 0.2), (0.75, 0.65)]
        side_size = (172, 172)
        mid_size = (196, 196)
        cards_y = 668

        left_card = _make_rounded_card(sources[0], side_size, radius=20, centering=crop_centers[0])
        mid_card = _make_rounded_card(sources[1], mid_size, radius=22, centering=crop_centers[1])
        right_card = _make_rounded_card(sources[2], side_size, radius=20, centering=crop_centers[2])
        temp_imgs.extend([left_card, mid_card, right_card])

        mid_x = center_x - mid_size[0] // 2
        left_x = mid_x - side_size[0] - 26
        right_x = mid_x + mid_size[0] + 26

        canvas.alpha_composite(left_card, (left_x, cards_y + 12))
        canvas.alpha_composite(right_card, (right_x, cards_y + 12))
        canvas.alpha_composite(mid_card, (mid_x, cards_y))

        # Carousel < and > Arrows
        arrow_cy = cards_y + mid_size[1] // 2
        _draw_chevron(draw, left_x - 38, arrow_cy, 12, "left", COLOR_INK_DARK, width=3)
        _draw_chevron(draw, right_x + side_size[0] + 24, arrow_cy, 12, "right", COLOR_INK_DARK, width=3)

        # Soft Bottom Gradient on Right Panel for Nav Bar Contrast
        right_grad_h = 110
        right_grad = _make_vertical_gradient(RIGHT_W, right_grad_h, (180, 182, 188), max_alpha=155, power=1.5)
        canvas.alpha_composite(right_grad, (LEFT_W, CANVAS_H - right_grad_h))

        # Re-init draw after alpha_composite for crisp top-layer UI
        draw = ImageDraw.Draw(canvas)

        # Bottom-Center Dark Mini Nav Bar
        nav_w, nav_h = 440, 56
        nav_x = center_x - nav_w // 2
        nav_y = CANVAS_H - 56
        draw.rounded_rectangle([(nav_x, nav_y), (nav_x + nav_w, CANVAS_H + 20)], radius=28, fill=COLOR_INK_DARK)

        # Minimal Vector Nav Icons (Home, Search, Heart, Share)
        icon_y = nav_y + 28
        # Home
        hx = nav_x + 62
        draw.polygon([(hx - 11, icon_y + 1), (hx, icon_y - 10), (hx + 11, icon_y + 1)], outline=COLOR_WHITE, width=2)
        draw.rectangle([(hx - 7, icon_y + 1), (hx + 7, icon_y + 11)], outline=COLOR_WHITE, width=2)
        # Search
        sx = nav_x + 146
        draw.ellipse([(sx - 9, icon_y - 9), (sx + 7, icon_y + 7)], outline=COLOR_WHITE, width=2)
        draw.line([(sx + 5, icon_y + 5), (sx + 11, icon_y + 11)], fill=COLOR_WHITE, width=2)
        # Heart
        hrt_x = nav_x + 294
        draw.polygon(
            [(hrt_x, icon_y + 10), (hrt_x - 10, icon_y - 2), (hrt_x - 5, icon_y - 9), (hrt_x, icon_y - 4), (hrt_x + 5, icon_y - 9), (hrt_x + 10, icon_y - 2)],
            outline=COLOR_WHITE,
            width=2,
        )
        # Share
        shx = nav_x + 378
        draw.ellipse([(shx - 9, icon_y - 2), (shx - 3, icon_y + 4)], fill=COLOR_WHITE)
        draw.ellipse([(shx + 4, icon_y - 9), (shx + 10, icon_y - 3)], fill=COLOR_WHITE)
        draw.ellipse([(shx + 4, icon_y + 4), (shx + 10, icon_y + 10)], fill=COLOR_WHITE)
        draw.line([(shx - 4, icon_y), (shx + 5, icon_y - 6)], fill=COLOR_WHITE, width=2)
        draw.line([(shx - 4, icon_y + 2), (shx + 5, icon_y + 7)], fill=COLOR_WHITE, width=2)

        # Red Circular '+' Floating Badge overlapping Center Card & Nav Bar
        plus_r = 34
        plus_cx = center_x
        plus_cy = nav_y + 4
        draw.ellipse(
            [(plus_cx - plus_r - 4, plus_cy - plus_r - 4), (plus_cx + plus_r + 4, plus_cy + plus_r + 4)],
            fill=COLOR_WHITE,
        )
        draw.ellipse(
            [(plus_cx - plus_r, plus_cy - plus_r), (plus_cx + plus_r, plus_cy + plus_r)],
            fill=COLOR_ACCENT_RED,
        )
        draw.line([(plus_cx - 12, plus_cy), (plus_cx + 12, plus_cy)], fill=COLOR_WHITE, width=4)
        draw.line([(plus_cx, plus_cy - 12), (plus_cx, plus_cy + 12)], fill=COLOR_WHITE, width=4)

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
        for img in (*temp_imgs, rgb_out, right_grad, left_grad, left_panel, cover, canvas):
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
) -> Optional[io.BytesIO]:
    """Non-blocking wrapper for editorial dual-panel banner generation."""
    if not cover_path or not os.path.exists(cover_path):
        return None
    return await asyncio.to_thread(
        _build_banner_sync, cover_path, title, genres, synopsis, preview_paths
    )