import asyncio
import colorsys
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

_TAGLINES = {
    "clean": "THE HOME BUILT FOR EVERY MANHWA FAN",
    "divider": "THE HOME OF COUNTLESS MANHWA ADVENTURES",
    "tinted": "WHERE EVERY MANHWA MOMENT LIVES FOREVER",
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


def _extract_accent_color(img: Image.Image) -> Tuple[int, int, int]:
    """Extracts a vibrant accent color from the cover for READ NOW & '+' button."""
    fallback = (132, 86, 255)
    try:
        small = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
        best_rgb = None
        best_score = 0.0
        for r, g, b in small.getdata():
            h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            if s < 0.40 or v < 0.35 or v > 0.95:
                continue
            score = (s * 1.45) + (0.65 - abs(v - 0.72))
            if score > best_score:
                best_score = score
                best_rgb = (r, g, b)

        if best_rgb:
            h, s, v = colorsys.rgb_to_hsv(best_rgb[0] / 255.0, best_rgb[1] / 255.0, best_rgb[2] / 255.0)
            s = min(max(s, 0.70), 0.92)
            v = min(max(v, 0.72), 0.92)
            nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
            return (int(nr * 255), int(ng * 255), int(nb * 255))
    except Exception:
        pass
    return fallback


def _draw_left_bottom_gradient(canvas: Image.Image, width: int, height: int) -> None:
    """Smooth dark bottom gradient on the lower 30% of the left HD cover panel."""
    grad_h = int(height * 0.30)
    overlay = Image.new("RGBA", (width, grad_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for y in range(grad_h):
        alpha = int(205 * ((y / float(grad_h)) ** 1.5))
        draw.line([(0, y), (width, y)], fill=(10, 12, 18, alpha))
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

    # 1. Home Icon (filled crisp house)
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

    canvas = Image.new("RGBA", (_W, _H), (246, 247, 250, 255))

    with Image.open(BytesIO(cover_bytes)) as raw_img:
        cover_rgb = raw_img.convert("RGB")
        accent = _extract_accent_color(cover_rgb)

        # 1. Left Panel: Zero-blur sharp HD cover
        left_cover = _fit_cover(cover_rgb, _LEFT_W, _H, sharpen=True).convert("RGBA")
        canvas.paste(left_cover, (0, 0))

        # 2. Right Panel Background: Same HD cover + translucent light veil (never plain white)
        right_bg = _fit_cover(cover_rgb, _RIGHT_W, _H, sharpen=False).convert("RGBA")
        if variant == "tinted":
            veil_r = int(242 + (accent[0] - 242) * 0.08)
            veil_g = int(244 + (accent[1] - 244) * 0.08)
            veil_b = int(248 + (accent[2] - 248) * 0.08)
            veil = Image.new("RGBA", (_RIGHT_W, _H), (veil_r, veil_g, veil_b, 214))
        elif variant == "divider":
            veil = Image.new("RGBA", (_RIGHT_W, _H), (244, 246, 250, 218))
        else:
            veil = Image.new("RGBA", (_RIGHT_W, _H), (246, 247, 251, 220))

        right_panel = Image.alpha_composite(right_bg, veil)
        canvas.paste(right_panel, (_RIGHT_X, 0))

    _draw_left_bottom_gradient(canvas, _LEFT_W, _H)
    draw = ImageDraw.Draw(canvas)

    # Crisp hairline divider between Left Cover & Right Editorial Panel
    draw.line([(_LEFT_W, 0), (_LEFT_W, _H)], fill=(215, 220, 228, 255), width=2)

    # 3. Left Panel Bottom Promo Text + Vertical Bar + Brand
    f_promo = _load_font(15, bold=True)
    promo_lines = (
        "STAY CONNECTED FOR EXCITING UPDATES,",
        "EXCLUSIVE NEWS, RELEASE SCHEDULES, AND",
        "SNEAK PEEKS INTO UPCOMING RELEASES.....",
    )
    py = _H - 126
    for pline in promo_lines:
        draw.text((126, py), pline, font=f_promo, fill=(242, 244, 248, 235))
        py += 23

    bar_x = 468
    draw.line([(bar_x, _H - 128), (bar_x, _H - 64)], fill=(255, 255, 255, 225), width=3)

    f_left_brand = _load_font(34, bold=True)
    draw.text((bar_x + 22, _H - 114), brand_name, font=f_left_brand, fill=(255, 255, 255, 255))

    # 4. Right Panel Top Header Bar
    pad_x = _RIGHT_X + 92
    f_hdr_brand = _load_font(26, bold=True)
    f_hdr_tag = _load_font(16, bold=True)

    draw.text((pad_x, 62), brand_name, font=f_hdr_brand, fill=(52, 56, 66, 245))

    tagline = _TAGLINES.get(variant, _TAGLINES["clean"])
    tag_w = int(draw.textlength(tagline, font=f_hdr_tag))
    hx = _W - 102
    tag_x = max(pad_x + 260, hx - tag_w - 64)
    draw.text((tag_x, 68), tagline, font=f_hdr_tag, fill=(108, 114, 126, 235))

    # Hamburger menu icon (top-right)
    for hy in (62, 74, 86):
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
        # Subtle accent pill bar above title for Style 3
        draw.rounded_rectangle([pad_x, ty - 28, pad_x + 76, ty - 20], radius=4, fill=accent + (255,))

    for line in title_lines:
        draw.text((pad_x, ty), line, font=f_title, fill=(18, 20, 26, 255))
        ty += int(title_size * 1.18)

    # Optional crisp horizontal divider under title (Style 2 — Tougen Anki style)
    if variant == "divider":
        div_y = ty + 14
        draw.line([(pad_x, div_y), (_W - 92, div_y)], fill=(185, 192, 204, 210), width=2)
        sy = div_y + 28
    else:
        sy = ty + 24

    # 6. Clean Synopsis Paragraph
    f_syn = _load_font(23, bold=False)
    syn_lines = textwrap.wrap(clean_syn[:340], width=62)[:4]
    for line in syn_lines:
        draw.text((pad_x, sy), line, font=f_syn, fill=(68, 72, 82, 245))
        sy += 35

    # 7. Action Row: Dark "READ NOW" Pill (Accent NOW) + White Bookmark Circle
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
    draw.text((start_tx, btn_y + 20), read_txt, font=f_btn, fill=(255, 255, 255, 255))
    draw.text((start_tx + read_w, btn_y + 20), now_txt, font=f_btn, fill=accent + (255,))

    # White Circular Bookmark Button
    bm_cx = pad_x + pill_w + 54
    bm_cy = btn_y + pill_h // 2
    bm_r = 34
    draw.ellipse(
        [bm_cx - bm_r, bm_cy - bm_r, bm_cx + bm_r, bm_cy + bm_r],
        fill=(255, 255, 255, 245),
        outline=(220, 224, 232, 255),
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
    """Async wrapper generating a 1920x1080 HD Split Editorial banner (3 random styles)."""
    if not cover_bytes:
        return None

    chosen = (style or "random").strip().lower()
    variant = chosen if chosen in _STYLES else random.choice(_STYLES)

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
