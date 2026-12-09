import logging
import asyncio
import aiofiles
import gc
from pathlib import Path
from typing import List, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont, ImageColor
import zipfile
import re
import io
import pypdf

from curl_cffi.requests import AsyncSession

logger = logging.getLogger(__name__)

IMPERSONATE = "chrome124"

# ◈ RENDER 512 MB RAM & MOBILE PDF VIEWER TUNING ◈
TARGET_WIDTH = 800          # Uniform normalized panel width (px)
MAX_STRIP_HEIGHT = 7000     # Safe for mobile/Telegram GPU texture limits & 512 MB RAM
CBZ_BATCH_SIZE = 15
YIELD_PAUSE = 0.25          # Event-loop yield between strips/batches


class Downloader:
    def __init__(self, Config):
        self.Config = Config
        self.session = None
        self._font_cache = {}  # ◈ avoid re-reading the font file off disk every image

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
    # ◈ DOWNLOADING (unchanged async logic)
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
        # ◈ SMART FIX: Reduced batch size to 5 to prevent memory flooding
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

            gc.collect()
            await asyncio.sleep(0.5)

        success_rate = successful / len(urls)
        logger.info(f"Downloaded {successful}/{len(urls)} images ({success_rate:.1%})")
        return success_rate >= 0.8

    # ==========================================
    # ◈ FONT CACHE & WATERMARK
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
    # ◈ SEAMLESS 0px-GAP STRIP ENGINE
    # ==========================================

    @staticmethod
    def _to_safe_rgb(raw: Image.Image) -> Image.Image:
        """
        Convert any PIL image safely to RGB while its file handle is open.
        Composites RGBA/LA/transparent-P onto solid white so pages never render blank/black.
        """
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
    def _plan_stitched_strips(image_paths: List[Path]) -> List[Tuple[int, List[Tuple[Path, int, int, int]]]]:
        """
        Header-only layout pass (zero pixel RAM).
        Groups consecutive panels with 0px gap into strips <= MAX_STRIP_HEIGHT.
        Starts a new strip before overflowing so normal panels are never sliced mid-bubble.
        """
        Image.MAX_IMAGE_PIXELS = None
        strips: List[Tuple[int, List[Tuple[Path, int, int, int]]]] = []
        current_items: List[Tuple[Path, int, int, int]] = []
        current_h = 0

        for path in image_paths:
            try:
                with Image.open(path) as im:
                    w, h = im.size
                if w <= 0 or h <= 0:
                    continue
                scaled_h = max(1, int(round(h * (TARGET_WIDTH / w))))
            except Exception as e:
                logger.error(f"Skipping unreadable image {path.name}: {e}")
                continue

            # Normal panel: fits inside a single strip without slicing
            if scaled_h <= MAX_STRIP_HEIGHT:
                if current_h > 0 and (current_h + scaled_h) > MAX_STRIP_HEIGHT:
                    strips.append((current_h, current_items))
                    current_items = []
                    current_h = 0

                current_items.append((path, scaled_h, 0, scaled_h))
                current_h += scaled_h
                continue

            # Ultra-tall single image (> MAX_STRIP_HEIGHT): flush current strip, then slice cleanly
            if current_items and current_h > 0:
                strips.append((current_h, current_items))
                current_items = []
                current_h = 0

            for top in range(0, scaled_h, MAX_STRIP_HEIGHT):
                bottom = min(top + MAX_STRIP_HEIGHT, scaled_h)
                slice_h = bottom - top
                strips.append((slice_h, [(path, scaled_h, top, bottom)]))

        if current_items and current_h > 0:
            strips.append((current_h, current_items))

        return strips

    def _render_strip_to_pdf(
        self,
        strip_idx: int,
        strip_h: int,
        items: List[Tuple[Path, int, int, int]],
        out_dir: Path,
        quality: int,
        watermark: dict = None,
    ) -> Optional[Path]:
        """
        Stitch one 800px-wide seamless strip (0px gap) inside open Image contexts
        and write a single-page temporary PDF.
        """
        canvas = None
        pasted_count = 0
        try:
            Image.MAX_IMAGE_PIXELS = None
            canvas = Image.new("RGB", (TARGET_WIDTH, strip_h), (255, 255, 255))
            y_cursor = 0

            for img_path, scaled_h, crop_top, crop_bottom in items:
                rgb_img = None
                resized = None
                piece = None
                try:
                    with Image.open(img_path) as raw:
                        rgb_img = self._to_safe_rgb(raw)

                        if rgb_img.width != TARGET_WIDTH or rgb_img.height != scaled_h:
                            resized = rgb_img.resize((TARGET_WIDTH, scaled_h), Image.Resampling.LANCZOS)
                            work_img = resized
                        else:
                            work_img = rgb_img

                        if watermark:
                            work_img = self.apply_watermark(work_img, watermark)

                        if crop_top > 0 or crop_bottom < scaled_h:
                            piece = work_img.crop((0, crop_top, TARGET_WIDTH, crop_bottom))
                            canvas.paste(piece, (0, y_cursor))
                            y_cursor += piece.height
                        else:
                            canvas.paste(work_img, (0, y_cursor))
                            y_cursor += work_img.height

                        pasted_count += 1
                except Exception as e:
                    logger.error(f"Strip {strip_idx} paste failed for {img_path.name}: {e}")
                finally:
                    for obj in (piece, resized):
                        if obj is not None:
                            try:
                                obj.close()
                            except Exception:
                                pass
                    if rgb_img is not None:
                        try:
                            rgb_img.close()
                        except Exception:
                            pass

            if pasted_count == 0 or y_cursor == 0:
                logger.error(f"Strip {strip_idx} had 0 valid panels; skipping blank page.")
                return None

            # Trim unused white space if any panel in this strip failed to load
            final_canvas = canvas.crop((0, 0, TARGET_WIDTH, y_cursor)) if y_cursor < strip_h else canvas
            t_pdf = out_dir / f"strip_{strip_idx:03d}.pdf"
            final_canvas.save(t_pdf, "PDF", resolution=150.0, quality=quality, optimize=True)
            if final_canvas is not canvas:
                final_canvas.close()
            return t_pdf
        except Exception as e:
            logger.error(f"Strip {strip_idx} render failed: {e}")
            return None
        finally:
            if canvas is not None:
                try:
                    canvas.close()
                except Exception:
                    pass
            gc.collect()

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
    # ◈ LEGACY (SINGLE-BURST) CREATORS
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
                                rgb.save(img_byte_arr, "JPEG", quality=quality, optimize=True)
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
        writer = pypdf.PdfWriter()
        temp_files: List[Path] = []
        try:
            pdf_path = self._build_base_pdf_path(chapter_dir, manga_title, chapter_num, chapter_title)
            img_files = sorted(chapter_dir.glob("*.jpg"))
            if not img_files:
                return None

            final_images: List[Path] = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            strips = self._plan_stitched_strips(final_images)
            if not strips:
                return None

            q = quality if quality is not None else 82
            for idx, (strip_h, items) in enumerate(strips):
                t_pdf = self._render_strip_to_pdf(idx, strip_h, items, chapter_dir.parent, q, watermark)
                if t_pdf and t_pdf.exists():
                    writer.append(str(t_pdf))
                    temp_files.append(t_pdf)

            if not temp_files:
                return None

            if password:
                writer.encrypt(password)

            with open(pdf_path, "wb") as f:
                writer.write(f)

            return pdf_path
        except Exception as e:
            logger.error(f"PDF Streaming Engine failed: {e}")
            return None
        finally:
            try:
                writer.close()
            except Exception:
                pass
            for tf in temp_files:
                if tf.exists():
                    try:
                        tf.unlink()
                    except Exception:
                        pass
            gc.collect()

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
        """Seamless gap-free PDF builder that yields between strips for Render 512 MB RAM."""
        writer = pypdf.PdfWriter()
        all_temp_files: List[Path] = []
        try:
            pdf_path = self._build_base_pdf_path(chapter_dir, manga_title, chapter_num, chapter_title)
            img_files = sorted(chapter_dir.glob("*.jpg"))
            if not img_files:
                return None

            final_images: List[Path] = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            strips = await asyncio.to_thread(self._plan_stitched_strips, final_images)
            if not strips:
                return None

            q = quality if quality is not None else 82
            for idx, (strip_h, items) in enumerate(strips):
                t_pdf = await asyncio.to_thread(
                    self._render_strip_to_pdf, idx, strip_h, items, chapter_dir.parent, q, watermark
                )
                if t_pdf and t_pdf.exists():
                    writer.append(str(t_pdf))
                    all_temp_files.append(t_pdf)
                # ◈ Give the event loop (health route included) a turn
                await asyncio.sleep(YIELD_PAUSE)

            if not all_temp_files:
                return None

            if password:
                writer.encrypt(password)

            with open(pdf_path, "wb") as f:
                writer.write(f)

            return pdf_path
        except Exception as e:
            logger.error(f"Chunked PDF Engine failed: {e}")
            return None
        finally:
            try:
                writer.close()
            except Exception:
                pass
            for tf in all_temp_files:
                if tf.exists():
                    try:
                        tf.unlink()
                    except Exception:
                        pass
            gc.collect()

    def _write_cbz_batch(self, cbz: zipfile.ZipFile, image_batch: list, start_idx: int, quality: int):
        for offset, img_path in enumerate(image_batch):
            idx = start_idx + offset
            if quality is not None:
                try:
                    with Image.open(img_path) as img:
                        rgb = self._to_safe_rgb(img)
                        buf = io.BytesIO()
                        rgb.save(buf, "JPEG", quality=quality, optimize=True)
                        cbz.writestr(f"{idx:04d}.jpg", buf.getvalue())
                        buf.close()
                        if rgb is not img:
                            rgb.close()
                except Exception as e:
                    logger.error(f"CBZ item write failed: {e}")
                    cbz.write(img_path, arcname=f"{idx:04d}.jpg")
            else:
                cbz.write(img_path, arcname=f"{idx:04d}.jpg")
        gc.collect()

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