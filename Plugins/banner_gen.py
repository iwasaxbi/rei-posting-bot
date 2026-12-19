import asyncio
import os
import textwrap
from io import BytesIO
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from Plugins.censor import censor_caption_fields

# Full HD 16:9 Canvas
_W, _H = 1920, 1080
_LEFT_W = 864  # 45% cover panel
_RIGHT_X = _LEFT_W

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FONTS_DIR = os.path.join(_BASE_DIR, "fonts")

_DISPLAY_FONT_PATHS = (
    os.path.join(_FONTS_DIR, "BebasNeue-Regular.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

_SC_FONT_PATHS = (
    os.path.join(_FONTS_DIR, "AlegreyaSansSC-Medium.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
)

_BOLD_FONT_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

_REG_FONT_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
)


def _load_font(size: int, bold: bool = False, style: str = "ui") -> ImageFont.FreeTypeFont:
    if style == "display":
        paths = _DISPLAY_FONT_PATHS
    elif style == "sc":
        paths = _SC_FONT_PATHS
    else:
        paths = _BOLD_FONT_PATHS if bold else _REG_FONT_PATHS

    for p in paths:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _fit_cover(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Center-crops and resizes cover to fill target box with LANCZOS + subtle sharpening."""
    src_w, src_h = img.size
    target_ratio = target_w / float(target_h)
    src_ratio = src_w / float(src_h)

    if src_ratio > target_ratio:
        new_w = int(src_h * target_ratio)
        offset = (src_w - new_w) // 2
        cropped = img.crop((offset, 0, offset + new_w, src_h))
    else:
        new_h = int(src_w / target_ratio)
        offset = max(0, (src_h - new_h) // 4)  # bias slightly toward top/face
        cropped = img.crop((0, offset, src_w, min(src_h, offset + new_h)))

    resized = cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)
    return resized.filter(ImageFilter.UnsharpMask(radius=1.2, percent=115, threshold=3))


def _draw_bottom_gradient(canvas: Image.Image, width: int, height: int) -> None:
    """Applies a smooth dark gradient on the lower 38% of the left cover panel."""
    grad_h = int(height * 0.38)
    overlay = Image.new("RGBA", (width, grad_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(grad_h):
        alpha = int(215 * ((y / float(grad_h)) ** 1.45))
        draw.line([(0, y), (width, y)], fill=(14, 16, 22, alpha))
    canvas.paste(overlay, (0, height - grad_h), overlay)


def _draw_right_soft_gradient(canvas: Image.Image, start_x: int, total_w: int, height: int) -> None:
    """Applies a subtle light-grey bottom fade on the right panel to match the reference."""
    right_w = total_w - start_x
    grad_h = int(height * 0.36)
    overlay = Image.new("RGBA", (right_w, grad_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(grad_h):
        alpha = int(52 * ((y / float(grad_h)) ** 1.2))
        draw.line([(0, y), (right_w, y)], fill=(130, 134, 142, alpha))
    canvas.paste(overlay, (start_x, height - grad_h), overlay)


def _draw_right_soft_gradient(canvas: Image.Image, start_x: int, total_w: int, height: int) -> None:
    """Applies a subtle light-grey bottom fade on the right panel to match the reference."""
    right_w = total_w - start_x
    grad_h = int(height * 0.36)
    overlay = Image.new("RGBA", (right_w, grad_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(grad_h):
        alpha = int(52 * ((y / float(grad_h)) ** 1.2))
        draw.line([(0, y), (right_w, y)], fill=(130, 134, 142, alpha))
    canvas.paste(overlay, (start_x, height - grad_h), overlay)


def _draw_right_soft_gradient(canvas: Image.Image, start_x: int, total_w: int, height: int) -> None:
    """Applies a subtle light-grey bottom fade on the right panel to match the reference."""
    right_w = total_w - start_x
    grad_h = int(height * 0.36)
    overlay = Image.new("RGBA", (right_w, grad_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(grad_h):
        alpha = int(52 * ((y / float(grad_h)) ** 1.2))
        draw.line([(0, y), (right_w, y)], fill=(130, 134, 142, alpha))
    canvas.paste(overlay, (start_x, height - grad_h), overlay)


def _build_banner_sync(
    cover_bytes: bytes,
    title: str,
    synopsis: str,
    brand_top: str = "MANHWA",
    brand_bottom: str = "FLIX",
) -> bytes:
    clean_title, clean_syn = censor_caption_fields(title or "Untitled", synopsis or "")
    clean_title = (clean_title or "Untitled").strip().upper()
    clean_syn = (clean_syn or "Read the latest chapters in HD exclusively on Manhwa Flix.").strip()

    canvas = Image.new("RGBA", (_W, _H), (248, 249, 251, 255))

    # 1. Left Panel: Crisp Cover + Bottom Gradient
    with Image.open(BytesIO(cover_bytes)) as raw_img:
        cover_rgb = raw_img.convert("RGB")
        cover_fitted = _fit_cover(cover_rgb, _LEFT_W, _H).convert("RGBA")
        canvas.paste(cover_fitted, (0, 0))

    _draw_bottom_gradient(canvas, _LEFT_W, _H)
    _draw_right_soft_gradient(canvas, _RIGHT_X, _W, _H)
    draw = ImageDraw.Draw(canvas)

    # Subtle vertical separator shadow between left & right panels
    draw.line([(_LEFT_W, 0), (_LEFT_W, _H)], fill=(225, 228, 234, 255), width=2)

    # Left panel bottom overlay text (Small Caps) + vertical bar + Condensed Brand
    f_left_syn = _load_font(19, style="sc")
    f_left_brand = _load_font(48, style="display")
    left_syn_lines = textwrap.wrap(clean_syn[:230], width=44)[:4]
    ly = _H - 165
    for line in left_syn_lines:
        draw.text((195, ly), line, font=f_left_syn, fill=(238, 240, 244, 240))
        ly += 23

    # 3 white dots under left synopsis
    dot_y = _H - 52
    for idx, dx in enumerate((340, 366, 392)):
        r = 10 if idx == 0 else 8
        fill = (255, 255, 255, 255) if idx == 0 else (255, 255, 255, 175)
        draw.ellipse([dx - r, dot_y - r, dx + r, dot_y + r], fill=fill)

    # Vertical divider & Brand on bottom-right of left panel
    draw.line([(610, _H - 165), (610, _H - 58)], fill=(255, 255, 255, 215), width=3)
    draw.text((628, _H - 162), brand_top, font=f_left_brand, fill=(255, 255, 255, 255))
    draw.text((628, _H - 114), brand_bottom, font=f_left_brand, fill=(255, 255, 255, 255))

    # 2. Right Panel: Top Header Bar
    pad_x = _RIGHT_X + 74
    f_hdr_brand = _load_font(26, bold=True)
    f_hdr_tag = _load_font(21, style="sc")

    draw.text((pad_x, 54), brand_top, font=f_hdr_brand, fill=(18, 20, 24, 255))
    draw.text((pad_x, 82), brand_bottom, font=f_hdr_brand, fill=(45, 48, 56, 255))

    tagline = "Your Hub For The Latest Manhwa!"
    tag_x = _RIGHT_X + 355
    draw.text((tag_x, 66), tagline, font=f_hdr_tag, fill=(35, 38, 45, 255))
    draw.line([(tag_x - 20, 98), (tag_x + 410, 98)], fill=(40, 42, 48, 220), width=2)

    # Hamburger menu icon (top-right)
    hx = _W - 105
    for hy in (66, 77, 88):
        draw.rounded_rectangle([hx, hy, hx + 36, hy + 4], radius=2, fill=(20, 22, 26, 255))

    # 3. Right Panel: Tall Condensed Title & Small-Caps Synopsis (Vertically Balanced)
    title_font_size = 92 if len(clean_title) <= 28 else 76
    f_title = _load_font(title_font_size, style="display")
    title_wrap_w = 26 if title_font_size == 92 else 32
    title_lines = textwrap.wrap(clean_title, width=title_wrap_w)[:2]

    ty = 275
    for line in title_lines:
        draw.text((pad_x, ty), line, font=f_title, fill=(15, 17, 22, 255))
        ty += int(title_font_size * 0.92)

    f_syn = _load_font(26, style="sc")
    syn_lines = textwrap.wrap(clean_syn[:460], width=62)[:6]
    sy = ty + 24
    for line in syn_lines:
        draw.text((pad_x, sy), line, font=f_syn, fill=(45, 48, 56, 255))
        sy += 36

    # 4. Action Row: Black "READ NOW" Pill + Bookmark Circle + ">>>"
    btn_y = max(sy + 48, 695)
    pill_w, pill_h = 240, 68
    draw.rounded_rectangle(
        [pad_x, btn_y, pad_x + pill_w, btn_y + pill_h],
        radius=34,
        fill=(14, 15, 18, 255),
    )
    f_btn = _load_font(24, bold=True)
    draw.text((pad_x + 44, btn_y + 20), "READ", font=f_btn, fill=(224, 52, 46, 255))
    draw.text((pad_x + 126, btn_y + 20), "NOW", font=f_btn, fill=(255, 255, 255, 255))

    # Bookmark circle button
    bm_cx = pad_x + pill_w + 56
    bm_cy = btn_y + pill_h // 2
    bm_r = 34
    draw.ellipse([bm_cx - bm_r, bm_cy - bm_r, bm_cx + bm_r, bm_cy + bm_r], fill=(14, 15, 18, 255))
    # White bookmark ribbon icon inside circle
    draw.polygon(
        [
            (bm_cx - 10, bm_cy - 13),
            (bm_cx + 10, bm_cy - 13),
            (bm_cx + 10, bm_cy + 14),
            (bm_cx, bm_cy + 6),
            (bm_cx - 10, bm_cy + 14),
        ],
        fill=(255, 255, 255, 255),
    )

    # Right chevron arrows ">>>"
    f_chev = _load_font(42, bold=True)
    draw.text((_W - 155, btn_y + 10), ">>>", font=f_chev, fill=(25, 27, 32, 255))

    # 5. Horizontal Divider + Pagination Dots
    div_y = btn_y + 115
    draw.line([(pad_x, div_y), (_W - 74, div_y)], fill=(120, 124, 132, 180), width=2)

    mid_rx = _RIGHT_X + (_W - _RIGHT_X) // 2
    pdot_y = div_y + 34
    for idx, dx in enumerate((mid_rx - 28, mid_rx, mid_rx + 28)):
        r = 10 if idx == 1 else 7
        fill = (18, 20, 24, 255) if idx == 1 else (110, 114, 122, 220)
        draw.ellipse([dx - r, pdot_y - r, dx + r, pdot_y + r], fill=fill)

    # 6. Bottom Dark Navigation Pill (Home | Search | Red + | Heart | Share)
    nav_w, nav_h = 640, 74
    nav_x = mid_rx - nav_w // 2
    nav_y = _H - 118
    draw.rounded_rectangle(
        [nav_x, nav_y, nav_x + nav_w, nav_y + nav_h],
        radius=37,
        fill=(14, 15, 18, 255),
    )

    # Simple vector icons inside nav bar
    iy = nav_y + nav_h // 2
    # Home icon
    hx_i = nav_x + 92
    draw.polygon([(hx_i, iy - 14), (hx_i - 15, iy - 1), (hx_i + 15, iy - 1)], outline=(245, 245, 245, 255), width=2)
    draw.rectangle([hx_i - 10, iy - 1, hx_i + 10, iy + 13], outline=(245, 245, 245, 255), width=2)

    # Search icon
    sx_i = nav_x + 205
    draw.ellipse([sx_i - 11, iy - 13, sx_i + 7, iy + 5], outline=(245, 245, 245, 255), width=3)
    draw.line([(sx_i + 5, iy + 3), (sx_i + 13, iy + 12)], fill=(245, 245, 245, 255), width=3)

    # Center Red "+" Floating Circle
    plus_r = 46
    draw.ellipse([mid_rx - plus_r, iy - plus_r, mid_rx + plus_r, iy + plus_r], fill=(224, 42, 38, 255), outline=(248, 249, 251, 255), width=6)
    draw.line([(mid_rx - 15, iy), (mid_rx + 15, iy)], fill=(255, 255, 255, 255), width=5)
    draw.line([(mid_rx, iy - 15), (mid_rx, iy + 15)], fill=(255, 255, 255, 255), width=5)

    # Heart icon (right-1)
    ht_x = nav_x + nav_w - 205
    draw.ellipse([ht_x - 12, iy - 11, ht_x, iy + 1], outline=(245, 245, 245, 255), width=2)
    draw.ellipse([ht_x, iy - 11, ht_x + 12, iy + 1], outline=(245, 245, 245, 255), width=2)
    draw.polygon([(ht_x - 11, iy - 2), (ht_x + 11, iy - 2), (ht_x, iy + 12)], outline=(245, 245, 245, 255), width=2)

    # Share icon (right-2)
    sh_x = nav_x + nav_w - 92
    draw.line([(sh_x - 10, iy), (sh_x + 8, iy - 10)], fill=(245, 245, 245, 255), width=2)
    draw.line([(sh_x - 10, iy), (sh_x + 8, iy + 10)], fill=(245, 245, 245, 255), width=2)
    for px, py in ((sh_x - 10, iy), (sh_x + 8, iy - 10), (sh_x + 8, iy + 10)):
        draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(245, 245, 245, 255))

    out = BytesIO()
    canvas.convert("RGB").save(out, format="JPEG", quality=92, subsampling=0, optimize=True)
    return out.getvalue()


async def generate_manhwa_banner(
    cover_bytes: bytes,
    title: str,
    synopsis: str,
) -> Optional[bytes]:
    """Async wrapper that generates a 1920x1080 HD split-card banner off the event loop."""
    if not cover_bytes:
        return None
    return await asyncio.to_thread(_build_banner_sync, cover_bytes, title, synopsis)
