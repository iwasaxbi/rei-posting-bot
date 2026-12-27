import asyncio
import os
import random
import textwrap
from io import BytesIO
from typing import List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from config import LOGGER
from Plugins.censor import censor_caption_fields

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

log = LOGGER(__name__)

# Full HD 16:9 Canvas
_W, _H = 1920, 1080
_LEFT_W = 864  # 45% sharp HD cover panel
_RIGHT_X = _LEFT_W
_RIGHT_W = _W - _LEFT_W  # 55% translucent editorial panel

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FONTS_DIR = os.path.join(_BASE_DIR, "fonts")
_CASCADE_PATH = os.path.join(_BASE_DIR, "assets", "lbpcascade_animeface.xml")
_FACE_CASCADE = None
_CASCADE_TRIED = False

_STYLES = ("clean", "divider", "tinted")
_LAST_VARIANT: Optional[str] = None

# 3 Distinct Signature Color Themes (Accent, Left Bottom Gradient Tint, Right Translucent Veil)
_STYLE_THEMES = {
    "clean": {
        "accent": (138, 92, 255),       # Electric Violet
        "grad_rgb": (18, 12, 36),       # Deep Violet-Black
        "veil_rgba": (246, 245, 253, 218),
        "tagline": "THE HOME BUILT FOR EVERY MANHWA FAN",
    },
    "divider": {
        "accent": (232, 48, 118),       # Rose Crimson
        "grad_rgb": (34, 10, 22),       # Deep Crimson-Black
        "veil_rgba": (253, 245, 248, 216),
        "tagline": "THE HOME OF COUNTLESS MANHWA ADVENTURES",
    },
    "tinted": {
        "accent": (28, 148, 255),       # Cyber Blue
        "grad_rgb": (10, 20, 38),       # Deep Navy-Black
        "veil_rgba": (240, 247, 255, 214),
        "tagline": "WHERE EVERY MANHWA MOMENT LIVES FOREVER",
    },
}

_BOLD_FONT_PATHS = (
    os.path.join(_FONTS_DIR, "Montserrat-ExtraBold.ttf"),
    os.path.join(_FONTS_DIR, "Poppins-Bold.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

_REG_FONT_PATHS = (
    os.path.join(_FONTS_DIR, "Montserrat-Medium.ttf"),
    os.path.join(_FONTS_DIR, "Poppins-Regular.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
)

_SC_FONT_PATHS = (
    os.path.join(_FONTS_DIR, "AlegreyaSansSC-Medium.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)


def _get_face_cascade():
    """Lazy-loads the lightweight ~250KB anime face cascade once into RAM."""
    global _FACE_CASCADE, _CASCADE_TRIED
    if _CASCADE_TRIED:
        return _FACE_CASCADE
    _CASCADE_TRIED = True
    if cv2 is not None and os.path.exists(_CASCADE_PATH):
        try:
            clf = cv2.CascadeClassifier(_CASCADE_PATH)
            if not clf.empty():
                _FACE_CASCADE = clf
                log.info("Loaded lbpcascade_animeface.xml for smart cover cropping.")
        except Exception as e:
            log.warning(f"Failed to load anime face cascade: {e}")
    return _FACE_CASCADE


def _detect_primary_face(img: Image.Image) -> Optional[Tuple[int, int, int, int]]:
    """Returns (x, y, w, h) of the clearest anime/manhwa face in original image coordinates."""
    cascade = _get_face_cascade()
    if cascade is None or cv2 is None or np is None:
        return None
    try:
        src_w, src_h = img.size
        scale = min(1.0, 640.0 / float(max(src_w, 1)))
        det_w = max(1, int(src_w * scale))
        det_h = max(1, int(src_h * scale))
        small = img.convert("RGB").resize((det_w, det_h), Image.Resampling.BILINEAR)
        gray = cv2.cvtColor(np.array(small), cv2.COLOR_RGB2GRAY)
        gray = cv2.equalizeHist(gray)

        faces = cascade.detectMultiScale(
            gray,
            scaleFactor=1.1,
            minNeighbors=4,
            minSize=(28, 28),
        )
        if len(faces) == 0:
            return None

        fx, fy, fw, fh = max(faces, key=lambda b: int(b[2]) * int(b[3]))
        inv = 1.0 / scale
        return (int(fx * inv), int(fy * inv), int(fw * inv), int(fh * inv))
    except Exception:
        return None


def _load_font(size: int, bold: bool = False, style: str = "ui") -> ImageFont.FreeTypeFont:
    if style == "sc":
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


def _fit_cover(
    img: Image.Image,
    target_w: int,
    target_h: int,
    sharpen: bool = True,
) -> Image.Image:
    """Face-locked smart crop + LANCZOS resize + subtle HD sharpening (zero blur)."""
    src_w, src_h = img.size
    target_ratio = target_w / float(target_h)
    src_ratio = src_w / float(src_h)
    face = _detect_primary_face(img)

    if src_ratio > target_ratio:
        new_w = int(src_h * target_ratio)
        if face:
            fx, _, fw, _ = face
            face_cx = fx + fw // 2
            offset = max(0, min(src_w - new_w, face_cx - new_w // 2))
        else:
            offset = (src_w - new_w) // 2
        cropped = img.crop((offset, 0, offset + new_w, src_h))
    else:
        new_h = int(src_w / target_ratio)
        if face:
            _, fy, _, fh = face
            face_cy = fy + fh // 2
            desired_top = face_cy - int(new_h * 0.28)
            offset = max(0, min(src_h - new_h, desired_top))
        else:
            offset = max(0, (src_h - new_h) // 4)
        cropped = img.crop((0, offset, src_w, min(src_h, offset + new_h)))

    resized = cropped.resize((target_w, target_h), Image.Resampling.LANCZOS)
    if sharpen:
        return resized.filter(ImageFilter.UnsharpMask(radius=1.1, percent=125, threshold=2))
    return resized


def _draw_left_bottom_gradient(
    canvas: Image.Image,
    width: int,
    height: int,
    tint_rgb: Tuple[int, int, int] = (14, 14, 22),
) -> None:
    """Smooth tinted dark bottom gradient on the lower 32% of the left HD cover panel."""
    grad_h = int(height * 0.32)
    overlay = Image.new("RGBA", (width, grad_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    r, g, b = tint_rgb
    for y in range(grad_h):
        alpha = int(218 * ((y / float(grad_h)) ** 1.45))
        draw.line([(0, y), (width, y)], fill=(r, g, b, alpha))
    canvas.paste(overlay, (0, height - grad_h), overlay)


def _draw_nav_bar(
    draw: ImageDraw.ImageDraw,
    mid_rx: int,
    nav_y: int,
    accent_rgb: Tuple[int, int, int],
) -> None:
    """Draws the floating dark pill navigation bar with Home, Search, Accent +, Profile, Share."""
    nav_w, nav_h = 520, 84
    nav_x = mid_rx - nav_w // 2
    draw.rounded_rectangle(
        [nav_x, nav_y, nav_x + nav_w, nav_y + nav_h],
        radius=42,
        fill=(10, 11, 15, 255),
    )

    iy = nav_y + nav_h // 2
    white = (255, 255, 255, 255)

    # 1. Home Icon
    hx = nav_x + 86
    draw.polygon([(hx, iy - 16), (hx - 16, iy - 2), (hx + 16, iy - 2)], fill=white)
    draw.rectangle([hx - 11, iy - 2, hx + 11, iy + 14], fill=white)

    # 2. Search Icon
    sx = nav_x + 174
    draw.ellipse([sx - 12, iy - 14, sx + 8, iy + 6], outline=white, width=3)
    draw.line([(sx + 6, iy + 4), (sx + 15, iy + 13)], fill=white, width=3)

    # 3. Center Accent '+' Circle
    plus_r = 28
    draw.ellipse(
        [mid_rx - plus_r, iy - plus_r, mid_rx + plus_r, iy + plus_r],
        fill=accent_rgb + (255,),
        outline=white,
        width=3,
    )
    draw.line([(mid_rx - 11, iy), (mid_rx + 11, iy)], fill=white, width=3)
    draw.line([(mid_rx, iy - 11), (mid_rx, iy + 11)], fill=white, width=3)

    # 4. User / Profile Icon
    ux = nav_x + nav_w - 174
    draw.ellipse([ux - 8, iy - 15, ux + 8, iy + 1], fill=white)
    draw.pieslice([ux - 14, iy + 2, ux + 14, iy + 22], start=180, end=360, fill=white)

    # 5. Share Icon
    shx = nav_x + nav_w - 86
    draw.line([(shx - 10, iy), (shx + 9, iy - 11)], fill=white, width=3)
    draw.line([(shx - 10, iy), (shx + 9, iy + 11)], fill=white, width=3)
    for px, py in ((shx - 10, iy), (shx + 9, iy - 11), (shx + 9, iy + 11)):
        draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=white)


def _build_editorial_banner_sync(
    cover_bytes: bytes,
    title: str,
    synopsis: str,
    variant: str = "clean",
    brand_name: str = "MANHWA FLIX",
) -> bytes:
    clean_title, clean_syn = censor_caption_fields(title or "Untitled", synopsis or "")
    clean_title = (clean_title or "Untitled").strip()
    clean_syn = (clean_syn or "Read the latest chapters in HD exclusively on Manhwa Flix.").strip()

    theme = _STYLE_THEMES.get(variant, _STYLE_THEMES["clean"])
    accent: Tuple[int, int, int] = theme["accent"]
    grad_rgb: Tuple[int, int, int] = theme["grad_rgb"]
    veil_rgba: Tuple[int, int, int, int] = theme["veil_rgba"]
    tagline: str = theme["tagline"]

    canvas = Image.new("RGBA", (_W, _H), (246, 247, 250, 255))

    with Image.open(BytesIO(cover_bytes)) as raw_img:
        cover_rgb = raw_img.convert("RGB")

        # 1. Left Panel: Zero-blur sharp HD cover
        left_cover = _fit_cover(cover_rgb, _LEFT_W, _H, sharpen=True).convert("RGBA")
        canvas.paste(left_cover, (0, 0))

        # 2. Right Panel Background: Same HD cover + style-tinted translucent veil
        right_bg = _fit_cover(cover_rgb, _RIGHT_W, _H, sharpen=False).convert("RGBA")
        veil = Image.new("RGBA", (_RIGHT_W, _H), veil_rgba)
        right_panel = Image.alpha_composite(right_bg, veil)
        canvas.paste(right_panel, (_RIGHT_X, 0))

    _draw_left_bottom_gradient(canvas, _LEFT_W, _H, tint_rgb=grad_rgb)
    draw = ImageDraw.Draw(canvas)

    # Crisp hairline divider between Left Cover & Right Editorial Panel
    draw.line([(_LEFT_W, 0), (_LEFT_W, _H)], fill=(215, 220, 228, 255), width=2)

    # 3. Left Panel Bottom Promo Text + Accent Vertical Bar + Brand (Dynamically Centered)
    f_promo = _load_font(14, bold=True)
    f_left_brand = _load_font(32, bold=True)
    promo_lines = (
        "STAY CONNECTED FOR EXCITING UPDATES,",
        "EXCLUSIVE NEWS, RELEASE SCHEDULES, AND",
        "SNEAK PEEKS INTO UPCOMING RELEASES...",
    )
    promo_w = max(int(draw.textlength(line, font=f_promo)) for line in promo_lines)
    brand_w = int(draw.textlength(brand_name, font=f_left_brand))
    gap = 24
    bar_w = 4
    total_block_w = promo_w + gap + bar_w + gap + brand_w
    start_x = max(36, (_LEFT_W - total_block_w) // 2)

    block_cy = _H - 92
    line_step = 22
    first_line_cy = block_cy - line_step
    for idx, pline in enumerate(promo_lines):
        draw.text(
            (start_x, first_line_cy + idx * line_step),
            pline,
            font=f_promo,
            fill=(242, 244, 248, 240),
            anchor="lm",
        )

    bar_x = start_x + promo_w + gap
    draw.line([(bar_x, block_cy - 30), (bar_x, block_cy + 30)], fill=accent + (255,), width=bar_w)

    brand_x = bar_x + bar_w + gap
    draw.text(
        (brand_x, block_cy),
        brand_name,
        font=f_left_brand,
        fill=(255, 255, 255, 255),
        anchor="lm",
    )

    # 4. Right Panel Top Header Bar (Single Horizontal Centerline)
    pad_x = _RIGHT_X + 92
    hdr_cy = 76
    f_hdr_brand = _load_font(26, bold=True)
    f_hdr_tag = _load_font(16, bold=True)

    draw.text((pad_x, hdr_cy), brand_name, font=f_hdr_brand, fill=(46, 50, 60, 245), anchor="lm")

    tag_w = int(draw.textlength(tagline, font=f_hdr_tag))
    hx = _W - 102
    tag_x = max(pad_x + 260, hx - tag_w - 56)
    draw.text((tag_x, hdr_cy), tagline, font=f_hdr_tag, fill=(104, 110, 124, 235), anchor="lm")

    # Hamburger menu icon (centered on hdr_cy)
    for offset in (-12, 0, 12):
        hy = hdr_cy + offset - 2
        draw.rounded_rectangle([hx, hy, hx + 36, hy + 4], radius=2, fill=(32, 35, 42, 255))

    # 5. Right Panel Main Title (Bold Editorial)
    display_title = clean_title.upper() if variant == "divider" else clean_title
    title_size = 76 if len(display_title) <= 26 else 64
    f_title = _load_font(title_size, bold=True)
    wrap_w = 21 if title_size == 76 else 25
    title_lines = textwrap.wrap(display_title, width=wrap_w)[:2]
    if len(textwrap.wrap(display_title, width=wrap_w)) > 2 and len(title_lines) == 2:
        title_lines[1] = title_lines[1].rstrip(" .,-")[: max(1, wrap_w - 3)] + "..."

    ty = 368 if len(title_lines) == 2 else 402
    if variant == "tinted":
        # Crisp accent bar above title for Style 3 (Cyber Blue)
        draw.rounded_rectangle([pad_x, ty - 28, pad_x + 88, ty - 20], radius=4, fill=accent + (255,))

    for line in title_lines:
        draw.text((pad_x, ty), line, font=f_title, fill=(18, 20, 26, 255))
        ty += int(title_size * 1.18)

    # Crisp accent-tinted horizontal divider under title for Style 2 (Rose Crimson)
    if variant == "divider":
        div_y = ty + 14
        draw.line([(pad_x, div_y), (_W - 92, div_y)], fill=accent + (180,), width=3)
        sy = div_y + 28
    else:
        sy = ty + 24

    # 6. Clean Synopsis Paragraph
    f_syn = _load_font(23, bold=False)
    syn_lines = textwrap.wrap(clean_syn[:340], width=62)[:4]
    for line in syn_lines:
        draw.text((pad_x, sy), line, font=f_syn, fill=(64, 68, 78, 245))
        sy += 35

    # 7. Action Row: Dark "READ NOW" Pill (Style-Accent NOW) + White Bookmark Circle
    btn_y = max(sy + 48, 718)
    pill_w, pill_h = 246, 68
    draw.rounded_rectangle(
        [pad_x, btn_y, pad_x + pill_w, btn_y + pill_h],
        radius=34,
        fill=(20, 22, 28, 255),
    )

    f_btn = _load_font(23, bold=True)
    read_txt = "READ "
    now_txt = "NOW"
    read_w = int(draw.textlength(read_txt, font=f_btn))
    now_w = int(draw.textlength(now_txt, font=f_btn))
    start_tx = pad_x + (pill_w - (read_w + now_w)) // 2
    btn_cy = btn_y + pill_h // 2
    draw.text((start_tx, btn_cy), read_txt, font=f_btn, fill=(255, 255, 255, 255), anchor="lm")
    draw.text((start_tx + read_w, btn_cy), now_txt, font=f_btn, fill=accent + (255,), anchor="lm")

    # White Circular Bookmark Button
    bm_cx = pad_x + pill_w + 54
    bm_cy = btn_y + pill_h // 2
    bm_r = 34
    draw.ellipse(
        [bm_cx - bm_r, bm_cy - bm_r, bm_cx + bm_r, bm_cy + bm_r],
        fill=(255, 255, 255, 245),
        outline=accent + (165,),
        width=2,
    )
    draw.polygon(
        [
            (bm_cx - 10, bm_cy - 13),
            (bm_cx + 10, bm_cy - 13),
            (bm_cx + 10, bm_cy + 14),
            (bm_cx, bm_cy + 6),
            (bm_cx - 10, bm_cy + 14),
        ],
        fill=(20, 22, 28, 255),
    )

    # 8. Bottom Floating Dark Navigation Bar
    mid_rx = _RIGHT_X + (_RIGHT_W // 2)
    _draw_nav_bar(draw, mid_rx=mid_rx, nav_y=_H - 122, accent_rgb=accent)

    out = BytesIO()
    canvas.convert("RGB").save(out, format="JPEG", quality=95, subsampling=0, optimize=True)
    return out.getvalue()


async def select_best_panels(candidates: Sequence[bytes], count: int = 2) -> List[bytes]:
    """Kept for backward compatibility; no longer needed for Editorial banners."""
    return list(candidates[:count]) if candidates else []


async def generate_manhwa_banner(
    cover_bytes: bytes,
    title: str,
    synopsis: str,
    style: str = "random",
    extra_images: Optional[Sequence[bytes]] = None,
    genres: Optional[Sequence[str]] = None,
    chapters: Optional[str] = None,
    rating: Optional[str] = None,
) -> Optional[bytes]:
    """Async wrapper generating a 1920x1080 HD Split Editorial banner with 3 distinct color themes."""
    global _LAST_VARIANT
    if not cover_bytes:
        return None

    chosen = (style or "random").strip().lower()
    if chosen in _STYLES:
        variant = chosen
    else:
        pool = [s for s in _STYLES if s != _LAST_VARIANT]
        variant = random.choice(pool)
    _LAST_VARIANT = variant

    try:
        return await asyncio.to_thread(
            _build_editorial_banner_sync,
            cover_bytes,
            title,
            synopsis,
            variant,
        )
    except Exception as e:
        log.warning(f"generate_manhwa_banner ({variant}) failed for '{title}': {e}")
        return None
