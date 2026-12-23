import asyncio
import colorsys
import os
import textwrap
from io import BytesIO
from typing import List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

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
_LEFT_W = 864  # 45% cover panel
_RIGHT_X = _LEFT_W

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_FONTS_DIR = os.path.join(_BASE_DIR, "fonts")
_CASCADE_PATH = os.path.join(_BASE_DIR, "assets", "lbpcascade_animeface.xml")
_FACE_CASCADE = None
_CASCADE_TRIED = False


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
                log.info("Loaded lbpcascade_animeface.xml for smart panel cropping.")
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
        # Downscale width to <= 640px for fast, low-RAM detection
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

        # Pick the largest/clearest face
        fx, fy, fw, fh = max(faces, key=lambda b: int(b[2]) * int(b[3]))
        inv = 1.0 / scale
        return (int(fx * inv), int(fy * inv), int(fw * inv), int(fh * inv))
    except Exception:
        return None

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
    """Face-locked smart crop + LANCZOS resize so character faces are never sliced off."""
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
            # Place face in the upper-third (~28% from top) for natural portrait headroom
            face_cy = fy + fh // 2
            desired_top = face_cy - int(new_h * 0.28)
            offset = max(0, min(src_h - new_h, desired_top))
        else:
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


# ============================================================================
# TEMPLATE 1: CLASSIC SPLIT BANNER (UNTOUCHED)
# ============================================================================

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

    iy = nav_y + nav_h // 2
    hx_i = nav_x + 92
    draw.polygon([(hx_i, iy - 14), (hx_i - 15, iy - 1), (hx_i + 15, iy - 1)], outline=(245, 245, 245, 255), width=2)
    draw.rectangle([hx_i - 10, iy - 1, hx_i + 10, iy + 13], outline=(245, 245, 245, 255), width=2)

    sx_i = nav_x + 205
    draw.ellipse([sx_i - 11, iy - 13, sx_i + 7, iy + 5], outline=(245, 245, 245, 255), width=3)
    draw.line([(sx_i + 5, iy + 3), (sx_i + 13, iy + 12)], fill=(245, 245, 245, 255), width=3)

    plus_r = 46
    draw.ellipse([mid_rx - plus_r, iy - plus_r, mid_rx + plus_r, iy + plus_r], fill=(224, 42, 38, 255), outline=(248, 249, 251, 255), width=6)
    draw.line([(mid_rx - 15, iy), (mid_rx + 15, iy)], fill=(255, 255, 255, 255), width=5)
    draw.line([(mid_rx, iy - 15), (mid_rx, iy + 15)], fill=(255, 255, 255, 255), width=5)

    ht_x = nav_x + nav_w - 205
    draw.ellipse([ht_x - 12, iy - 11, ht_x, iy + 1], outline=(245, 245, 245, 255), width=2)
    draw.ellipse([ht_x, iy - 11, ht_x + 12, iy + 1], outline=(245, 245, 245, 255), width=2)
    draw.polygon([(ht_x - 11, iy - 2), (ht_x + 11, iy - 2), (ht_x, iy + 12)], outline=(245, 245, 245, 255), width=2)

    sh_x = nav_x + nav_w - 92
    draw.line([(sh_x - 10, iy), (sh_x + 8, iy - 10)], fill=(245, 245, 245, 255), width=2)
    draw.line([(sh_x - 10, iy), (sh_x + 8, iy + 10)], fill=(245, 245, 245, 255), width=2)
    for px, py in ((sh_x - 10, iy), (sh_x + 8, iy - 10), (sh_x + 8, iy + 10)):
        draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(245, 245, 245, 255))

    out = BytesIO()
    canvas.convert("RGB").save(out, format="JPEG", quality=92, subsampling=0, optimize=True)
    return out.getvalue()


# ============================================================================
# TEMPLATE 2: POLAROID 3-CARD EDITORIAL BANNER
# ============================================================================

def _extract_accent_color(img: Image.Image) -> Tuple[int, int, int]:
    """Picks a clean, vibrant accent color from the cover image (fallback: crimson-magenta)."""
    fallback = (212, 20, 90)
    try:
        small = img.convert("RGB").resize((64, 64), Image.Resampling.BILINEAR)
        best_rgb = None
        best_score = 0.0
        for r, g, b in small.getdata():
            h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            if s < 0.42 or v < 0.35 or v > 0.94:
                continue
            # Slight preference for rich saturated tones that pop on white
            score = (s * 1.4) + (0.6 - abs(v - 0.68))
            if score > best_score:
                best_score = score
                best_rgb = (r, g, b)

        if best_rgb:
            # Normalize brightness/saturation so text & pill remain crisp on white
            h, s, v = colorsys.rgb_to_hsv(best_rgb[0] / 255.0, best_rgb[1] / 255.0, best_rgb[2] / 255.0)
            s = min(max(s, 0.72), 0.92)
            v = min(max(v, 0.58), 0.80)
            nr, ng, nb = colorsys.hsv_to_rgb(h, s, v)
            return (int(nr * 255), int(ng * 255), int(nb * 255))
    except Exception:
        pass
    return fallback


def _tint_pastel(rgb: Tuple[int, int, int], factor: float = 0.90) -> Tuple[int, int, int, int]:
    """Blends an RGB accent color toward white for soft background geometric shapes."""
    r = int(rgb[0] + (255 - rgb[0]) * factor)
    g = int(rgb[1] + (255 - rgb[1]) * factor)
    b = int(rgb[2] + (255 - rgb[2]) * factor)
    return (r, g, b, 255)


def _make_crop_variant(img: Image.Image, variant: str) -> Image.Image:
    """Creates distinct zoomed/shifted crops from the main cover when extra panels are absent."""
    w, h = img.size
    if variant == "top_left":
        return img.crop((0, 0, int(w * 0.78), int(h * 0.72)))
    if variant == "mid_right":
        return img.crop((int(w * 0.18), int(h * 0.14), w, int(h * 0.86)))
    return img


def _make_polaroid_card(
    img: Image.Image,
    card_num: str,
    sub_label: str,
    accent_rgb: Tuple[int, int, int],
    card_w: int,
    card_h: int,
    angle: float,
) -> Image.Image:
    """Renders a tilted white Polaroid frame with soft drop shadow and corner badges."""
    border_side = 24
    border_top = 24
    border_bottom = 94

    photo_w = card_w - (border_side * 2)
    photo_h = card_h - border_top - border_bottom

    card = Image.new("RGBA", (card_w, card_h), (255, 255, 255, 255))
    cdraw = ImageDraw.Draw(card)

    # Subtle outer hairline border on white frame
    cdraw.rectangle([0, 0, card_w - 1, card_h - 1], outline=(228, 232, 238, 255), width=2)

    # Photo area
    fitted = _fit_cover(img.convert("RGB"), photo_w, photo_h).convert("RGBA")
    card.paste(fitted, (border_side, border_top))

    # Top-right dark badge ("01" / "02" / "03")
    f_badge = _load_font(20, bold=True)
    bx2 = border_side + photo_w - 14
    by1 = border_top + 14
    bx1 = bx2 - 46
    by2 = by1 + 32
    cdraw.rounded_rectangle([bx1, by1, bx2, by2], radius=6, fill=(22, 24, 30, 215))
    cdraw.text((bx1 + 10, by1 + 4), card_num, font=f_badge, fill=(255, 255, 255, 255))

    # Bottom-left accent bar + "CARD XX"
    f_card_lbl = _load_font(24, bold=True)
    ly = card_h - border_bottom + 28
    cdraw.rectangle([border_side, ly + 2, border_side + 7, ly + 28], fill=accent_rgb + (255,))
    cdraw.text((border_side + 18, ly), f"CARD {card_num}", font=f_card_lbl, fill=(24, 26, 32, 255))

    # Bottom-right mini sub-label
    f_sub = _load_font(13, bold=True)
    sub_w = int(cdraw.textlength(sub_label, font=f_sub))
    sx = card_w - border_side - sub_w
    cdraw.rectangle([sx + sub_w // 2 - 12, ly + 4, sx + sub_w // 2 + 12, ly + 10], fill=accent_rgb + (140,))
    cdraw.text((sx, ly + 16), sub_label, font=f_sub, fill=(135, 140, 150, 255))

    # Add padding for soft drop shadow before rotation
    pad = 44
    stage = Image.new("RGBA", (card_w + pad * 2, card_h + pad * 2), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (card_w + pad * 2, card_h + pad * 2), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rectangle(
        [pad + 6, pad + 14, pad + card_w + 6, pad + card_h + 14],
        fill=(15, 20, 32, 78),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=18))

    stage.alpha_composite(shadow)
    stage.paste(card, (pad, pad), card)

    return stage.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)


def _build_polaroid_banner_sync(
    cover_bytes: bytes,
    title: str,
    synopsis: str,
    extra_images: Optional[Sequence[bytes]] = None,
    genres: Optional[Sequence[str]] = None,
    chapters: Optional[str] = None,
    rating: Optional[str] = None,
    brand_top: str = "MANHWA",
    brand_bottom: str = "FLIX",
) -> bytes:
    clean_title, clean_syn = censor_caption_fields(title or "Untitled", synopsis or "")
    clean_title = (clean_title or "Untitled").strip().upper()
    clean_syn = (clean_syn or "Read the latest chapters in HD exclusively on Manhwa Flix.").strip()

    with Image.open(BytesIO(cover_bytes)) as raw_cover:
        main_cover = raw_cover.convert("RGB")
        accent = _extract_accent_color(main_cover)

        # Resolve 3 images: Card 03 = Main Cover, Card 01 & 02 = Extra panels or smart cover crops
        card_imgs = [None, None, main_cover]
        if extra_images:
            loaded = []
            for b in extra_images[:2]:
                if not b:
                    continue
                try:
                    with Image.open(BytesIO(b)) as ex:
                        loaded.append(ex.convert("RGB"))
                except Exception:
                    continue
            if len(loaded) >= 1:
                card_imgs[0] = loaded[0]
            if len(loaded) >= 2:
                card_imgs[1] = loaded[1]

        if card_imgs[0] is None:
            card_imgs[0] = _make_crop_variant(main_cover, "top_left")
        if card_imgs[1] is None:
            card_imgs[1] = _make_crop_variant(main_cover, "mid_right")

    accent_rgba = accent + (255,)
    pastel_bg = _tint_pastel(accent, factor=0.91)
    pastel_dot = _tint_pastel(accent, factor=0.72)

    canvas = Image.new("RGBA", (_W, _H), (252, 253, 255, 255))
    draw = ImageDraw.Draw(canvas)

    # 1. Soft Background Geometric Accents (Pastel Diamonds + Subtle Dot Grids)
    draw.polygon([(870, 0), (1090, 210), (870, 420), (650, 210)], fill=pastel_bg)
    draw.polygon([(0, 680), (290, 970), (160, 1080), (0, 1080)], fill=pastel_bg)

    # Top-center dot grid
    for r in range(5):
        for c in range(6):
            dx = 905 + c * 28
            dy = 175 + r * 28
            draw.ellipse([dx - 3, dy - 3, dx + 3, dy + 3], fill=pastel_dot)

    # Bottom-right dot grid
    for r in range(4):
        for c in range(5):
            dx = 1750 + c * 28
            dy = 825 + r * 28
            draw.ellipse([dx - 3, dy - 3, dx + 3, dy + 3], fill=pastel_dot)

    # 2. Top-Left Bookmark Ribbon & Top Accent Triangle
    draw.polygon([(56, 0), (114, 0), (114, 78), (85, 102), (56, 78)], fill=accent_rgba)
    draw.polygon([(396, 0), (500, 0), (448, 86)], fill=accent_rgba)

    # 3. Top Editorial Navigation Strip
    f_nav = _load_font(21, bold=True)
    nav_items = [("CHAPTERS", 148), ("HOME", 416), ("LATEST", 636), ("DETAIL & MORE", 836)]
    for label, nx in nav_items:
        draw.text((nx, 102), label, font=f_nav, fill=(22, 24, 30, 255))
        if label == "HOME":
            tw = int(draw.textlength(label, font=f_nav))
            draw.rounded_rectangle([nx + 6, 134, nx + tw - 6, 141], radius=3, fill=accent_rgba)

    # 4. Left Content Column
    left_x = 150

    # Brand Mini-Header
    f_brand_hdr = _load_font(26, bold=True)
    draw.rectangle([left_x + 8, 276, left_x + 28, 282], fill=(70, 74, 84, 255))
    draw.text((left_x + 56, 266), brand_top, font=f_brand_hdr, fill=(24, 26, 32, 255))
    bt_w = int(draw.textlength(brand_top + " ", font=f_brand_hdr))
    draw.text((left_x + 56 + bt_w, 266), brand_bottom, font=f_brand_hdr, fill=accent_rgba)

    # Bold 2-Line Title (Line 2 in dynamic accent color)
    title_size = 86 if len(clean_title) <= 22 else 74
    f_title = _load_font(title_size, bold=True)
    wrap_chars = 16 if title_size == 86 else 20
    title_lines = textwrap.wrap(clean_title, width=wrap_chars)[:2]
    if len(textwrap.wrap(clean_title, width=wrap_chars)) > 2 and len(title_lines) == 2:
        title_lines[1] = title_lines[1].rstrip(" .,-")[: max(1, wrap_chars - 3)] + "..."

    ty = 342
    for idx, line in enumerate(title_lines):
        fill = accent_rgba if idx == 1 else (18, 20, 26, 255)
        draw.text((left_x, ty), line, font=f_title, fill=fill)
        ty += int(title_size * 1.15)

    # Metadata Row
    meta_parts = []
    if rating and str(rating).strip().upper() != "N/A":
        meta_parts.append(str(rating).strip())
    if genres:
        g_clean = " · ".join(str(g).strip().upper() for g in genres[:2] if str(g).strip())
        if g_clean:
            meta_parts.append(g_clean)
    if chapters:
        ch_str = str(chapters).strip().upper()
        meta_parts.append(ch_str if "CH" in ch_str else f"{ch_str} (CH)")
    meta_parts.append("MANHWA")
    meta_line = "  |  ".join(meta_parts)

    f_meta = _load_font(22, bold=True)
    my = ty + 14
    draw.text((left_x, my), meta_line, font=f_meta, fill=(142, 148, 158, 255))

    # Accent Line + 5 Dots Divider
    div_y = my + 48
    draw.line([(left_x, div_y), (left_x + 122, div_y)], fill=accent_rgba, width=3)
    for i in range(5):
        dx = left_x + 144 + i * 20
        draw.ellipse([dx - 4, div_y - 4, dx + 4, div_y + 4], fill=accent_rgba)

    # 3-Line Synopsis
    f_syn = _load_font(23, bold=False)
    syn_lines = textwrap.wrap(clean_syn[:280], width=48)[:3]
    sy = div_y + 38
    for line in syn_lines:
        draw.text((left_x, sy), line, font=f_syn, fill=(92, 96, 108, 255))
        sy += 38

    # Action Row: Colored "READ NOW" Pill + Circular Icon + Diamond Accent
    btn_y = max(sy + 48, 712)
    pill_w, pill_h = 228, 72
    draw.rounded_rectangle(
        [left_x, btn_y, left_x + pill_w, btn_y + pill_h],
        radius=36,
        fill=accent_rgba,
    )
    f_btn = _load_font(22, bold=True)
    btn_txt = "READ NOW"
    btn_tw = int(draw.textlength(btn_txt, font=f_btn))
    draw.text((left_x + (pill_w - btn_tw) // 2, btn_y + 22), btn_txt, font=f_btn, fill=(255, 255, 255, 255))

    # Circular Book Icon Button
    c_cx = left_x + pill_w + 56
    c_cy = btn_y + pill_h // 2
    c_r = 36
    draw.ellipse([c_cx - c_r, c_cy - c_r, c_cx + c_r, c_cy + c_r], fill=accent_rgba)
    # Minimal open-book glyph inside circle
    draw.rectangle([c_cx - 14, c_cy - 11, c_cx - 2, c_cy + 11], fill=(255, 255, 255, 255))
    draw.rectangle([c_cx + 2, c_cy - 11, c_cx + 14, c_cy + 11], fill=(255, 255, 255, 255))

    # Mini Diamond Accent
    dm_x = c_cx + 68
    draw.polygon([(dm_x, c_cy - 12), (dm_x + 12, c_cy), (dm_x, c_cy + 12), (dm_x - 12, c_cy)], fill=accent_rgba)

    # Bottom-Left Brand Footer
    f_foot = _load_font(24, bold=True)
    draw.rectangle([left_x, _H - 96, left_x + 5, _H - 58], fill=accent_rgba)
    draw.text((left_x + 20, _H - 92), f"{brand_top} {brand_bottom}", font=f_foot, fill=(148, 152, 162, 255))

    # 5. Right Side: 3 Layered Tilted Polaroid Cards (Back -> Mid -> Front)
    c1 = _make_polaroid_card(card_imgs[0], "01", "PREVIEW 01", accent, 465, 595, angle=-10)
    c2 = _make_polaroid_card(card_imgs[1], "02", "CHAPTER FILE", accent, 495, 625, angle=9)
    c3 = _make_polaroid_card(card_imgs[2], "03", "COVER ART", accent, 540, 680, angle=-6)

    canvas.alpha_composite(c1, (955, -18))
    canvas.alpha_composite(c2, (1270, 95))
    canvas.alpha_composite(c3, (1015, 330))

    out = BytesIO()
    canvas.convert("RGB").save(out, format="JPEG", quality=92, subsampling=0, optimize=True)
    return out.getvalue()


def _slice_webtoon_strip(rgb: Image.Image) -> List[Image.Image]:
    """Splits a tall vertical webtoon strip into clean individual art panels by cutting white/black gaps."""
    w, h = rgb.size
    if h <= int(w * 1.55) or np is None:
        return [rgb]

    try:
        scale = min(1.0, 180.0 / float(max(w, 1)))
        sw = max(1, int(w * scale))
        sh = max(1, int(h * scale))
        small = np.array(rgb.resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)

        row_mean = small.mean(axis=(1, 2))
        row_std = small.std(axis=(1, 2))
        # A row is an empty gap if it is nearly uniform white or uniform black
        is_gap = (row_std < 13.0) & ((row_mean > 236.0) | (row_mean < 18.0))

        slices: List[Image.Image] = []
        min_panel_h = max(240, int(w * 0.55))
        in_seg = False
        seg_start = 0

        for y in range(sh):
            if not is_gap[y] and not in_seg:
                in_seg = True
                seg_start = y
            elif (is_gap[y] or y == sh - 1) and in_seg:
                seg_end = y if is_gap[y] else sh
                in_seg = False
                orig_y1 = int(seg_start / scale)
                orig_y2 = min(h, int(seg_end / scale))
                seg_h = orig_y2 - orig_y1
                if seg_h >= min_panel_h:
                    # If a single continuous segment is still very tall, take its upper-middle chunk
                    if seg_h > int(w * 2.0):
                        orig_y2 = min(h, orig_y1 + int(w * 1.6))
                    slices.append(rgb.crop((0, orig_y1, w, orig_y2)))
                    if len(slices) >= 6:
                        break

        return slices if slices else [rgb]
    except Exception:
        return [rgb]


def _score_sliced_panel(rgb: Image.Image) -> float:
    """Rejects blank/white-heavy/text panels and scores art by vibrancy, detail, and anime face."""
    w, h = rgb.size
    if w < 240 or h < 240:
        return -1.0

    thumb = rgb.resize((80, 80), Image.Resampling.BILINEAR)
    stat = ImageStat.Stat(thumb)
    avg_std = sum(stat.stddev) / 3.0
    if avg_std < 28.0:
        return -1.0

    # Strict white/black empty-space rejection (>35% blank = reject)
    pixels = list(thumb.getdata())
    total_px = float(len(pixels))
    blank_px = sum(
        1
        for r, g, b in pixels
        if (r > 236 and g > 236 and b > 236) or (r < 18 and g < 18 and b < 18)
    )
    if (blank_px / total_px) > 0.35:
        return -1.0

    # Color vibrancy check (rejects monochrome text/credit boxes)
    hsv_thumb = thumb.convert("HSV")
    sat_vals = [px[1] for px in hsv_thumb.getdata()]
    vibrant_ratio = sum(1 for s in sat_vals if s > 55) / total_px
    if vibrant_ratio < 0.10:
        return -1.0

    score = (avg_std * 0.5) + (vibrant_ratio * 85.0)

    # Edge/detail sharpness
    edges = thumb.convert("L").filter(ImageFilter.FIND_EDGES)
    edge_mean = ImageStat.Stat(edges).mean[0]
    score += min(edge_mean, 45.0) * 0.6

    # Single-pass anime face bonus on the clean sliced panel
    face = _detect_primary_face(rgb)
    if face:
        _, _, fw, fh = face
        face_area_ratio = (fw * fh) / float(max(w * h, 1))
        score += 130.0 + min(face_area_ratio * 450.0, 45.0)

    return score


def _select_best_panels_sync(candidates: Sequence[bytes], count: int = 2) -> List[bytes]:
    scored = []
    for strip_idx, raw_bytes in enumerate(candidates):
        if not raw_bytes:
            continue
        try:
            with Image.open(BytesIO(raw_bytes)) as raw:
                rgb = raw.convert("RGB")
                for panel in _slice_webtoon_strip(rgb):
                    sc = _score_sliced_panel(panel)
                    if sc > 0:
                        scored.append((sc, strip_idx, panel))
        except Exception:
            continue

    if not scored:
        return []

    scored.sort(key=lambda x: x[0], reverse=True)

    # Prefer picking top panels from distinct strips so Card 01 & Card 02 look varied
    chosen_panels: List[Image.Image] = []
    used_strips: set = set()
    for sc, s_idx, panel in scored:
        if s_idx in used_strips:
            continue
        chosen_panels.append(panel)
        used_strips.add(s_idx)
        if len(chosen_panels) >= count:
            break

    if len(chosen_panels) < count:
        for sc, s_idx, panel in scored:
            if panel not in chosen_panels:
                chosen_panels.append(panel)
                if len(chosen_panels) >= count:
                    break

    result_bytes: List[bytes] = []
    for p in chosen_panels[:count]:
        buf = BytesIO()
        p.save(buf, format="JPEG", quality=90)
        result_bytes.append(buf.getvalue())
    return result_bytes


async def select_best_panels(candidates: Sequence[bytes], count: int = 2) -> List[bytes]:
    """Async wrapper that slices webtoon strips and picks the cleanest, face-rich panels."""
    if not candidates:
        return []
    try:
        return await asyncio.to_thread(_select_best_panels_sync, candidates, count)
    except Exception as e:
        log.warning(f"select_best_panels failed: {e}")
        return list(candidates[:count])


async def generate_manhwa_banner(
    cover_bytes: bytes,
    title: str,
    synopsis: str,
    style: str = "classic",
    extra_images: Optional[Sequence[bytes]] = None,
    genres: Optional[Sequence[str]] = None,
    chapters: Optional[str] = None,
    rating: Optional[str] = None,
) -> Optional[bytes]:
    """Async wrapper generating a 1920x1080 HD banner ('classic' or 'polaroid') off the event loop."""
    if not cover_bytes:
        return None

    chosen = (style or "classic").strip().lower()
    if chosen == "polaroid":
        try:
            return await asyncio.to_thread(
                _build_polaroid_banner_sync,
                cover_bytes,
                title,
                synopsis,
                extra_images,
                genres,
                chapters,
                rating,
            )
        except Exception as e:
            log.warning(f"generate_manhwa_banner (polaroid) failed for '{title}', falling back to classic: {e}")

    try:
        return await asyncio.to_thread(_build_banner_sync, cover_bytes, title, synopsis)
    except Exception as e:
        log.warning(f"generate_manhwa_banner (classic) failed for '{title}': {e}")
        return None
