import logging
import asyncio
import aiofiles
import ctypes
import gc
import sys
from pathlib import Path
from typing import List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageColor
import zipfile
import re
import io
import img2pdf
import pypdf

from curl_cffi.requests import AsyncSession

logger = logging.getLogger(__name__)

IMPERSONATE = "chrome124"

# ◈ RENDER 512 MB RAM & 7.5 MB HARD-CAP PDF TUNING ◈
TARGET_WIDTH = 680                 # Pass 1 crisp mobile width (px)
FALLBACK_WIDTH = 640               # Pass 2 fallback width if > 7.5 MB
MIN_SPLIT_HEIGHT = 6500            # Start scanning for a blank row here
MAX_STRIP_HEIGHT = 8000            # Hard ceiling if a scene has no blank gap
BLANK_ROW_TOLERANCE = 12           # Max grayscale variance for a uniform blank row
MIN_JPEG_QUALITY = 58
MAX_JPEG_QUALITY = 72
DEFAULT_JPEG_QUALITY = 68          # Pass 1 default JPEG quality
FALLBACK_JPEG_QUALITY = 62         # Pass 2 fallback JPEG quality
PDF_SIZE_CAP_BYTES = int(7.5 * 1024 * 1024)  # 7.5 MB hard ceiling
CBZ_BATCH_SIZE = 15
YIELD_PAUSE = 0.25                 # Event-loop yield between strips/batches


def _trim_memory():
    """Run Python GC and return freed heap pages to Linux OS immediately."""
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


class Downloader:
    def __init__(self, Config):
        self.Config = Config
        self.session = None
        self._font_cache = {}

    async def __aenter__(self):
        self.session = AsyncSession(
            impersonate=IMPERSONATE,
            timeout=120,
            headers={
                'User-Agent': (
                    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                    '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
                ),
                'Referer': 'https://mangadex.org/',
                'Origin': 'https://mangadex.org',
            },
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()
            await asyncio.sleep(0.25)

    # ==========================================
    # ◈ DOWNLOADING
    # ==========================================

    async def download_image(self, url: str, output_path: Path, max_retries: int = 3, headers: dict = None) -> bool:
        if self.session is None:
            self.session = AsyncSession(
                impersonate=IMPERSONATE,
                timeout=120,
                headers={
                    'User-Agent': (
                        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                        '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
                    ),
                    'Referer': 'https://mangadex.org/',
                    'Origin': 'https://mangadex.org',
                },
            )

        for attempt in range(max_retries):
            try:
                request_headers = headers if headers else None
                response = await self.session.get(
                    url, headers=request_headers, impersonate=IMPERSONATE
                )

                if response.status_code == 429:
                    await asyncio.sleep(2 ** attempt)
                    continue
                response.raise_for_status()

                content = response.content
                if len(content) > self.Config.MAX_IMAGE_SIZE:
                    logger.error(f"Image too large: {len(content)} bytes")
                    return False

                async with aiofiles.open(output_path, 'wb') as f:
                    await f.write(content)
                return True
            except Exception as e:
                logger.error(f"Download failed (attempt {attempt + 1}): {e}")
                if attempt < max_retries - 1:
                    await asyncio.sleep(2 ** attempt)
        return False

    async def download_images(self, urls: List[str], output_dir: Path, progress_callback=None, headers: dict = None) -> bool:
        output_dir.mkdir(parents=True, exist_ok=True)
        batch_size = 5
        successful = 0

        for i in range(0, len(urls), batch_size):
            tasks = []
            for j, url in enumerate(urls[i:i + batch_size], i + 1):
                output_path = output_dir / f"{j:03d}.jpg"
                tasks.append(self.download_image(url, output_path, headers=headers))

            results = await asyncio.gather(*tasks, return_exceptions=True)
            successful += sum(1 for r in results if r is True)

            if progress_callback:
                try:
                    await progress_callback(successful, len(urls))
                except Exception:
                    pass

            _trim_memory()
            await asyncio.sleep(0.5)

        success_rate = successful / len(urls)
        logger.info(f"Downloaded {successful}/{len(urls)} images ({success_rate:.1%})")
        return success_rate >= 0.8

    # ==========================================
    # ◈ FONT CACHE, WATERMARK & PASSWORD
    # ==========================================

    def _get_font(self, size: int) -> ImageFont.FreeTypeFont:
        if size not in self._font_cache:
            try:
                self._font_cache[size] = ImageFont.truetype("arial.ttf", size)
            except Exception:
                self._font_cache[size] = ImageFont.load_default()
        return self._font_cache[size]

    def apply_watermark(self, img: Image.Image, watermark: dict) -> Image.Image:
        if not watermark or not watermark.get("text"):
            return img

        try:
            draw = ImageDraw.Draw(img, "RGBA")
            text = watermark["text"]
            position = watermark.get("position", "bottom-right")
            color_hex = watermark.get("color", "#FFFFFF")
            opacity = int(watermark.get("opacity", 128))
            font_size = int(watermark.get("font_size", 30))

            try:
                rgb = ImageColor.getrgb(color_hex)
            except Exception:
                rgb = (255, 255, 255)

            fill_color = (*rgb, opacity)
            font = self._get_font(font_size)

            bbox = draw.textbbox((0, 0), text, font=font)
            text_width = bbox[2] - bbox[0]
            text_height = bbox[3] - bbox[1]

            width, height = img.size
            padding = 20

            x, y = 0, 0
            if position == "top-left":
                x, y = padding, padding
            elif position == "top-right":
                x, y = width - text_width - padding, padding
            elif position == "bottom-left":
                x, y = padding, height - text_height - padding
            elif position == "bottom-right":
                x, y = width - text_width - padding, height - text_height - padding
            elif position == "center":
                x, y = (width - text_width) // 2, (height - text_height) // 2

            draw.text((x, y), text, font=font, fill=fill_color)
            return img
        except Exception as e:
            logger.error(f"Watermark apply failed: {e}")
            return img

    def apply_password(self, pdf_path: Path, password: str) -> bool:
        if not password:
            return True
        try:
            reader = pypdf.PdfReader(pdf_path)
            writer = pypdf.PdfWriter()

            for page in reader.pages:
                writer.add_page(page)

            writer.encrypt(password)

            temp_path = pdf_path.with_suffix('.temp.pdf')
            with open(temp_path, "wb") as f:
                writer.write(f)

            pdf_path.unlink()
            temp_path.rename(pdf_path)
            return True
        except Exception as e:
            logger.error(f"Password protection failed: {e}")
            return False

    # ==========================================
    # ◈ SMART BLANK-ROW 0px-GAP STRIP + IMG2PDF ENGINE
    # ==========================================

    @staticmethod
    def _resolve_jpeg_quality(quality: Optional[int]) -> int:
        """Clamp JPEG quality to [58, 72] so DB overrides cannot bloat PDFs."""
        if quality is None:
            return DEFAULT_JPEG_QUALITY
        try:
            return max(MIN_JPEG_QUALITY, min(MAX_JPEG_QUALITY, int(quality)))
        except (TypeError, ValueError):
            return DEFAULT_JPEG_QUALITY

    @staticmethod
    def _to_safe_rgb(raw: Image.Image) -> Image.Image:
        """Convert any PIL image safely to RGB on a white background."""
        if raw.mode == "RGB":
            raw.load()
            return raw

        if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
            rgba = raw.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            rgba.close()
            return bg

        return raw.convert("RGB")

    @staticmethod
    def _find_smart_split_y(canvas: Image.Image) -> int:
        """
        Scan [MIN_SPLIT_HEIGHT, min(canvas.height, MAX_STRIP_HEIGHT)] bottom-up
        for a uniform horizontal blank row (solid white/black/flat gap).
        Falls back to MAX_STRIP_HEIGHT only if no blank row exists.
        """
        scan_start = MIN_SPLIT_HEIGHT
        scan_end = min(canvas.height, MAX_STRIP_HEIGHT)
        if scan_end <= scan_start:
            return scan_end

        sample_w = 100
        band = None
        band_small = None
        try:
            band = canvas.crop((0, scan_start, canvas.width, scan_end)).convert("L")
            band_small = band.resize((sample_w, band.height), Image.Resampling.BILINEAR)
            raw_bytes = band_small.tobytes()

            for row_idx in range(band.height - 1, -1, -1):
                offset = row_idx * sample_w
                row = raw_bytes[offset:offset + sample_w]
                if (max(row) - min(row)) <= BLANK_ROW_TOLERANCE:
                    return scan_start + row_idx
        except Exception as e:
            logger.warning(f"Blank-row scan fallback to hard split: {e}")
        finally:
            if band_small is not None:
                try:
                    band_small.close()
                except Exception:
                    pass
            if band is not None:
                try:
                    band.close()
                except Exception:
                    pass

        return scan_end

    def _load_normalized_panel(self, img_path: Path, target_width: int, watermark: dict = None) -> Optional[Image.Image]:
        """Load one panel, convert safely to RGB, resize to target_width, and close source."""
        rgb_img = None
        resized = None
        try:
            Image.MAX_IMAGE_PIXELS = None
            with Image.open(img_path) as raw:
                rgb_img = self._to_safe_rgb(raw)
                if rgb_img.width <= 0 or rgb_img.height <= 0:
                    return None

                if rgb_img.width != target_width:
                    scaled_h = max(1, int(round(rgb_img.height * (target_width / rgb_img.width))))
                    resized = rgb_img.resize((target_width, scaled_h), Image.Resampling.LANCZOS)
                    rgb_img.close()
                    rgb_img = None
                    panel = resized
                else:
                    panel = rgb_img
                    rgb_img = None

                if watermark:
                    panel = self.apply_watermark(panel, watermark)
                return panel
        except Exception as e:
            logger.error(f"Skipping unreadable image {img_path.name}: {e}")
            for obj in (resized, rgb_img):
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:
                        pass
            return None

    @staticmethod
    def _stitch_vertical(parts: List[Image.Image], target_width: int) -> Image.Image:
        """Stitch a list of target_width images vertically with 0px gap."""
        total_h = sum(p.height for p in parts)
        canvas = Image.new("RGB", (target_width, total_h), (255, 255, 255))
        y = 0
        for p in parts:
            canvas.paste(p, (0, y))
            y += p.height
        return canvas

    @staticmethod
    def _save_strip_jpeg(img: Image.Image, out_dir: Path, strip_idx: int, quality: int) -> Path:
        t_jpg = out_dir / f"strip_{strip_idx:03d}.jpg"
        img.save(t_jpg, format="JPEG", quality=quality, optimize=False)
        return t_jpg

    def _consume_panel_into_strips(
        self,
        img_path: Path,
        pending: List[Image.Image],
        pending_h: int,
        strip_idx: int,
        out_dir: Path,
        target_width: int,
        quality: int,
        watermark: dict = None,
    ) -> Tuple[List[Image.Image], int, int, List[Path]]:
        """
        Append one normalized panel to the rolling strip buffer and emit
        completed smart-split JPEG strips to disk immediately.
        """
        emitted: List[Path] = []
        panel = self._load_normalized_panel(img_path, target_width=target_width, watermark=watermark)
        if panel is None:
            return pending, pending_h, strip_idx, emitted

        pending.append(panel)
        pending_h += panel.height

        while pending_h >= MAX_STRIP_HEIGHT:
            canvas = self._stitch_vertical(pending, target_width)
            for p in pending:
                try:
                    p.close()
                except Exception:
                    pass
            pending = []

            split_y = self._find_smart_split_y(canvas)
            top_strip = canvas.crop((0, 0, target_width, split_y))
            emitted.append(self._save_strip_jpeg(top_strip, out_dir, strip_idx, quality))
            strip_idx += 1
            top_strip.close()

            if split_y < canvas.height:
                remainder = canvas.crop((0, split_y, target_width, canvas.height))
                pending = [remainder]
                pending_h = remainder.height
            else:
                pending = []
                pending_h = 0

            canvas.close()
            _trim_memory()

        return pending, pending_h, strip_idx, emitted

    def _flush_pending_strip(
        self,
        pending: List[Image.Image],
        strip_idx: int,
        out_dir: Path,
        target_width: int,
        quality: int,
    ) -> Optional[Path]:
        """Flush any remaining panels (< MAX_STRIP_HEIGHT) as the final JPEG strip."""
        if not pending:
            return None
        canvas = None
        try:
            canvas = pending[0] if len(pending) == 1 else self._stitch_vertical(pending, target_width)
            return self._save_strip_jpeg(canvas, out_dir, strip_idx, quality)
        finally:
            for p in pending:
                if p is not canvas:
                    try:
                        p.close()
                    except Exception:
                        pass
            if canvas is not None:
                try:
                    canvas.close()
                except Exception:
                    pass
            _trim_memory()

    def _assemble_pdf_from_jpegs(self, jpeg_paths: List[Path], pdf_path: Path) -> bool:
        """Stream saved JPEG strips directly into a zero-margin PDF on disk via img2pdf."""
        try:
            str_paths = [str(p) for p in jpeg_paths if p.exists()]
            if not str_paths:
                return False

            with open(pdf_path, "wb") as f:
                img2pdf.convert(str_paths, outputstream=f)

            if not pdf_path.exists():
                return False

            max_pdf_size = getattr(self.Config, "MAX_PDF_SIZE", None)
            if max_pdf_size and pdf_path.stat().st_size > max_pdf_size:
                logger.error(f"PDF too large: {pdf_path.stat().st_size} bytes (limit {max_pdf_size})")
                pdf_path.unlink(missing_ok=True)
                return False

            return True
        except Exception as e:
            logger.error(f"img2pdf assembly failed: {e}")
            return False
        finally:
            _trim_memory()

    def _run_pdf_pass_sync(
        self,
        final_images: List[Path],
        out_dir: Path,
        pdf_path: Path,
        target_width: int,
        quality: int,
        watermark: dict = None,
    ) -> bool:
        temp_jpegs: List[Path] = []
        pending: List[Image.Image] = []
        try:
            pending_h = 0
            strip_idx = 0
            for img_path in final_images:
                pending, pending_h, strip_idx, emitted = self._consume_panel_into_strips(
                    img_path, pending, pending_h, strip_idx, out_dir, target_width, quality, watermark
                )
                temp_jpegs.extend(emitted)

            last_jpg = self._flush_pending_strip(pending, strip_idx, out_dir, target_width, quality)
            pending = []
            if last_jpg and last_jpg.exists():
                temp_jpegs.append(last_jpg)

            return self._assemble_pdf_from_jpegs(temp_jpegs, pdf_path)
        finally:
            for p in pending:
                try:
                    p.close()
                except Exception:
                    pass
            for tj in temp_jpegs:
                if tj.exists():
                    try:
                        tj.unlink()
                    except Exception:
                        pass
            _trim_memory()

    async def _run_pdf_pass_async(
        self,
        final_images: List[Path],
        out_dir: Path,
        pdf_path: Path,
        target_width: int,
        quality: int,
        watermark: dict = None,
    ) -> bool:
        temp_jpegs: List[Path] = []
        pending: List[Image.Image] = []
        try:
            pending_h = 0
            strip_idx = 0
            for img_path in final_images:
                pending, pending_h, strip_idx, emitted = await asyncio.to_thread(
                    self._consume_panel_into_strips,
                    img_path, pending, pending_h, strip_idx, out_dir, target_width, quality, watermark
                )
                if emitted:
                    temp_jpegs.extend(emitted)
                    await asyncio.sleep(YIELD_PAUSE)

            last_jpg = await asyncio.to_thread(
                self._flush_pending_strip, pending, strip_idx, out_dir, target_width, quality
            )
            pending = []
            if last_jpg and last_jpg.exists():
                temp_jpegs.append(last_jpg)

            return await asyncio.to_thread(self._assemble_pdf_from_jpegs, temp_jpegs, pdf_path)
        finally:
            for p in pending:
                try:
                    p.close()
                except Exception:
                    pass
            for tj in temp_jpegs:
                if tj.exists():
                    try:
                        tj.unlink()
                    except Exception:
                        pass
            _trim_memory()

    @staticmethod
    def _build_base_pdf_path(chapter_dir: Path, manga_title: str, chapter_num: str, chapter_title: str) -> Path:
        clean_title = re.sub(r'\[Ch-.*?\]', '', manga_title, flags=re.IGNORECASE)
        clean_title = re.sub(r'\s*-\s*Chapter\s*\d+', '', clean_title, flags=re.IGNORECASE).strip()
        base_name = f"{clean_title} - Ch {chapter_num}"
        if chapter_title:
            base_name += f" - {chapter_title}"
        safe_name = "".join(c for c in base_name if c.isalnum() or c in (' ', '-', '_'))[:100]
        return chapter_dir.parent / f"{safe_name}.pdf"

    # ==========================================
    # ◈ SYNC CREATORS
    # ==========================================

    def create_cbz(self, chapter_dir: Path, manga_title: str, chapter_num: str, chapter_title: str, intro: Path = None, outro: Path = None, quality: int = None) -> Optional[Path]:
        try:
            base_name = f"{manga_title} - Ch {chapter_num}"
            if chapter_title:
                base_name += f" - {chapter_title}"
            safe_name = "".join(c for c in base_name if c.isalnum() or c in (' ', '-', '_'))[:100]
            cbz_path = chapter_dir.parent / f"{safe_name}.cbz"

            img_files = sorted(chapter_dir.glob("*.jpg"))
            if not img_files:
                return None

            final_images = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            with zipfile.ZipFile(cbz_path, 'w', zipfile.ZIP_DEFLATED) as cbz:
                for idx, img_path in enumerate(final_images):
                    if quality is not None:
                        try:
                            with Image.open(img_path) as img:
                                rgb = self._to_safe_rgb(img)
                                img_byte_arr = io.BytesIO()
                                rgb.save(img_byte_arr, "JPEG", quality=quality, optimize=False)
                                cbz.writestr(f"{idx:04d}.jpg", img_byte_arr.getvalue())
                                img_byte_arr.close()
                                if rgb is not img:
                                    rgb.close()
                        except Exception as e:
                            logger.error(f"CBZ item write failed: {e}")
                            cbz.write(img_path, arcname=f"{idx:04d}.jpg")
                    else:
                        cbz.write(img_path, arcname=f"{idx:04d}.jpg")
                    gc.collect()

            return cbz_path
        except Exception as e:
            logger.error(f"CBZ creation failed: {e}")
            return None

    def create_chapter_file(self, chapter_dir: Path, manga_title: str, chapter_num: str, chapter_title: str, file_type: str = "pdf", intro: Path = None, outro: Path = None, quality: int = None, watermark: dict = None, password: str = None) -> Optional[Path]:
        if file_type.lower() == "cbz":
            return self.create_cbz(chapter_dir, manga_title, chapter_num, chapter_title, intro, outro, quality)
        return self.create_pdf_v2(chapter_dir, manga_title, chapter_num, chapter_title, intro, outro, quality, watermark, password=password)

    def create_pdf_v2(self, chapter_dir: Path, manga_title: str, chapter_num: str, chapter_title: str, intro: Path = None, outro: Path = None, quality: int = None, watermark: dict = None, password: str = None) -> Optional[Path]:
        try:
            pdf_path = self._build_base_pdf_path(chapter_dir, manga_title, chapter_num, chapter_title)
            img_files = sorted(chapter_dir.glob("*.jpg"))
            if not img_files:
                return None

            final_images: List[Path] = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            q = self._resolve_jpeg_quality(quality)
            ok = self._run_pdf_pass_sync(final_images, chapter_dir.parent, pdf_path, TARGET_WIDTH, q, watermark)
            if not ok:
                return None

            if pdf_path.exists() and pdf_path.stat().st_size > PDF_SIZE_CAP_BYTES:
                logger.info(
                    f"PDF {pdf_path.stat().st_size / (1024*1024):.2f}MB > 7.5MB cap; "
                    f"rebuilding at {FALLBACK_WIDTH}px Q{FALLBACK_JPEG_QUALITY}"
                )
                pdf_path.unlink(missing_ok=True)
                ok = self._run_pdf_pass_sync(
                    final_images, chapter_dir.parent, pdf_path, FALLBACK_WIDTH, FALLBACK_JPEG_QUALITY, watermark
                )
                if not ok:
                    return None

            if password:
                self.apply_password(pdf_path, password)

            _trim_memory()
            return pdf_path
        except Exception as e:
            logger.error(f"PDF Streaming Engine failed: {e}")
            return None

    # ==========================================
    # ◈ CHUNKED, YIELDING CREATORS (Render-Free friendly)
    # ==========================================

    async def create_pdf_v2_chunked(
        self,
        chapter_dir: Path,
        manga_title: str,
        chapter_num: str,
        chapter_title: str,
        intro: Path = None,
        outro: Path = None,
        quality: int = None,
        watermark: dict = None,
        password: str = None,
    ) -> Optional[Path]:
        """Disk-streamed seamless PDF builder with 7.5 MB 2-pass cap + smart blank-row splitting."""
        try:
            pdf_path = self._build_base_pdf_path(chapter_dir, manga_title, chapter_num, chapter_title)
            img_files = sorted(chapter_dir.glob("*.jpg"))
            if not img_files:
                return None

            final_images: List[Path] = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            q = self._resolve_jpeg_quality(quality)
            ok = await self._run_pdf_pass_async(final_images, chapter_dir.parent, pdf_path, TARGET_WIDTH, q, watermark)
            if not ok:
                return None

            if pdf_path.exists() and pdf_path.stat().st_size > PDF_SIZE_CAP_BYTES:
                logger.info(
                    f"PDF {pdf_path.stat().st_size / (1024*1024):.2f}MB > 7.5MB cap; "
                    f"rebuilding at {FALLBACK_WIDTH}px Q{FALLBACK_JPEG_QUALITY}"
                )
                pdf_path.unlink(missing_ok=True)
                ok = await self._run_pdf_pass_async(
                    final_images, chapter_dir.parent, pdf_path, FALLBACK_WIDTH, FALLBACK_JPEG_QUALITY, watermark
                )
                if not ok:
                    return None

            if password:
                await asyncio.to_thread(self.apply_password, pdf_path, password)

            _trim_memory()
            return pdf_path
        except Exception as e:
            logger.error(f"Chunked PDF Engine failed: {e}")
            return None

    def _write_cbz_batch(self, cbz: zipfile.ZipFile, image_batch: list, start_idx: int, quality: int):
        for offset, img_path in enumerate(image_batch):
            idx = start_idx + offset
            if quality is not None:
                try:
                    with Image.open(img_path) as img:
                        rgb = self._to_safe_rgb(img)
                        buf = io.BytesIO()
                        rgb.save(buf, "JPEG", quality=quality, optimize=False)
                        cbz.writestr(f"{idx:04d}.jpg", buf.getvalue())
                        buf.close()
                        if rgb is not img:
                            rgb.close()
                except Exception as e:
                    logger.error(f"CBZ item write failed: {e}")
                    cbz.write(img_path, arcname=f"{idx:04d}.jpg")
            else:
                cbz.write(img_path, arcname=f"{idx:04d}.jpg")
        _trim_memory()

    async def create_cbz_chunked(
        self,
        chapter_dir: Path,
        manga_title: str,
        chapter_num: str,
        chapter_title: str,
        intro: Path = None,
        outro: Path = None,
        quality: int = None,
    ) -> Optional[Path]:
        try:
            base_name = f"{manga_title} - Ch {chapter_num}"
            if chapter_title:
                base_name += f" - {chapter_title}"
            safe_name = "".join(c for c in base_name if c.isalnum() or c in (' ', '-', '_'))[:100]
            cbz_path = chapter_dir.parent / f"{safe_name}.cbz"

            img_files = sorted(chapter_dir.glob("*.jpg"))
            if not img_files:
                return None

            final_images = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            cbz = zipfile.ZipFile(cbz_path, 'w', zipfile.ZIP_DEFLATED)
            try:
                for i in range(0, len(final_images), CBZ_BATCH_SIZE):
                    batch = final_images[i:i + CBZ_BATCH_SIZE]
                    await asyncio.to_thread(self._write_cbz_batch, cbz, batch, i, quality)
                    await asyncio.sleep(YIELD_PAUSE)
            finally:
                cbz.close()

            return cbz_path
        except Exception as e:
            logger.error(f"Chunked CBZ creation failed: {e}")
            return None

    async def create_chapter_file_async(
        self,
        chapter_dir: Path,
        manga_title: str,
        chapter_num: str,
        chapter_title: str,
        file_type: str = "pdf",
        intro: Path = None,
        outro: Path = None,
        quality: int = None,
        watermark: dict = None,
        password: str = None,
    ) -> Optional[Path]:
        if file_type.lower() == "cbz":
            return await self.create_cbz_chunked(
                chapter_dir, manga_title, chapter_num, chapter_title, intro, outro, quality
            )
        return await self.create_pdf_v2_chunked(
            chapter_dir, manga_title, chapter_num, chapter_title,
            intro, outro, quality, watermark, password=password
        )

    async def download_cover(self, cover_url: str, output_path: Path, headers: dict = None) -> bool:
        if not cover_url:
            return False
        return await self.download_image(cover_url, output_path, headers=headers)