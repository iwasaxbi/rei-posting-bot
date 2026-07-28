import logging
import asyncio
import aiofiles
import gc
from pathlib import Path
from typing import List, Optional
from PIL import Image, ImageDraw, ImageFont, ImageColor
import zipfile
import re
import pypdf

from curl_cffi.requests import AsyncSession

logger = logging.getLogger(__name__)

IMPERSONATE = "chrome124"

class Downloader:
    def __init__(self, Config):
        self.Config = Config
        self.session = None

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

    async def download_image(self, url: str, output_path: Path, max_retries: int = 3, headers: dict = None) -> bool:
        # CRASH-PROOF FIX: Auto-initialize session if it is None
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
        batch_size = 10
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
                                 if img.mode != 'RGB': img = img.convert('RGB')
                                 with cbz.open(f"{idx:04d}.jpg", "w") as zf:
                                     img.save(zf, "JPEG", quality=quality, optimize=True)
                         except Exception as e:
                             logger.error(f"CBZ item write failed: {e}")
                             cbz.write(img_path, arcname=f"{idx:04d}.jpg")
                    else:
                        cbz.write(img_path, arcname=f"{idx:04d}.jpg")

            return cbz_path
        except Exception as e:
            logger.error(f"CBZ creation failed: {e}")
            return None

    def create_chapter_file(self, chapter_dir: Path, manga_title: str, chapter_num: str, chapter_title: str, file_type: str = "pdf", intro: Path = None, outro: Path = None, quality: int = None, watermark: dict = None, password: str = None) -> Optional[Path]:
        """Dispatcher for creating chapter file based on type"""
        if file_type.lower() == "cbz":
            return self.create_cbz(chapter_dir, manga_title, chapter_num, chapter_title, intro, outro, quality)
        else:
            return self.create_pdf_v2(chapter_dir, manga_title, chapter_num, chapter_title, intro, outro, quality, watermark, password=password)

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

            try:
                font = ImageFont.truetype("arial.ttf", font_size)
            except Exception:
                font = ImageFont.load_default()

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
        """Apply password protection to PDF"""
        if not password: return True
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

    def create_pdf_v2(self, chapter_dir: Path, manga_title: str, chapter_num: str, chapter_title: str, intro: Path = None, outro: Path = None, quality: int = None, watermark: dict = None, password: str = None) -> Optional[Path]:
        try:
            clean_title = re.sub(r'\[Ch-.*?\]', '', manga_title, flags=re.IGNORECASE)
            clean_title = re.sub(r'\s*-\s*Chapter\s*\d+', '', clean_title, flags=re.IGNORECASE)
            clean_title = clean_title.strip()

            base_name = f"{clean_title} - Ch {chapter_num}"
            if chapter_title:
                base_name += f" - {chapter_title}"
            safe_name = "".join(c for c in base_name if c.isalnum() or c in (' ', '-', '_'))[:100]
            pdf_path = chapter_dir.parent / f"{safe_name}.pdf"

            img_files = sorted(chapter_dir.glob("*.jpg"))
            if not img_files:
                return None

            expected_pages = {int(p.stem) for p in img_files if p.stem.isdigit()}
            if expected_pages:
                full_range = set(range(min(expected_pages), max(expected_pages) + 1))
                gaps = sorted(full_range - expected_pages)
                if gaps:
                    logger.warning(f"Missing page numbers in {chapter_dir.name}: {gaps}")

            final_images = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            q = quality if quality is not None else 85

            # Normalize every panel to a common width first - source images
            # from different pages/CDNs often differ slightly in width, and
            # stitching mismatched widths would leave jagged edges or force
            # ugly letterboxing on the narrower ones.
            target_width = 1000
            loaded_imgs = []
            for img_path in final_images:
                img = Image.open(img_path)
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                if img.width != target_width:
                    ratio = target_width / img.width
                    new_height = int(img.height * ratio)
                    img = img.resize((target_width, new_height), Image.Resampling.LANCZOS)
                if watermark:
                    img = self.apply_watermark(img, watermark)
                loaded_imgs.append(img)

            if not loaded_imgs:
                return None

            # Stitch every panel into one continuous vertical strip - this is
            # what makes the chapter read like the original webtoon scroll
            # instead of getting chopped into one PDF page per downloaded
            # image (which is what made chapters feel "broken" before).
            total_height = sum(img.height for img in loaded_imgs)
            full_strip = Image.new('RGB', (target_width, total_height), 'white')
            y_offset = 0
            for img in loaded_imgs:
                full_strip.paste(img, (0, y_offset))
                y_offset += img.height
                img.close()

            # Slice the strip back into page-sized chunks so the PDF stays
            # readable/scrollable in normal viewers instead of being one
            # absurdly tall page. ~3200px per page at this width keeps a
            # roughly A4-like proportion (matches the "4 pages per chapter"
            # reference format) while never cutting through the middle of a
            # speech bubble more than a single-panel PDF already would.
            page_height = 3200
            pages = []
            y = 0
            while y < total_height:
                slice_height = min(page_height, total_height - y)
                page_img = full_strip.crop((0, y, target_width, y + slice_height))
                pages.append(page_img)
                y += slice_height

            full_strip.close()

            if not pages:
                return None

            first_page = pages[0]
            rest_pages = pages[1:]

            first_page.save(
                pdf_path, "PDF",
                resolution=150.0,
                save_all=True,
                append_images=rest_pages,
                quality=q,
                optimize=True
            )

            for p in pages:
                p.close()

            if password:
                self.apply_password(pdf_path, password)

            return pdf_path
        except Exception as e:
            logger.error(f"PDF v2 creation failed: {e}")
            return None

    async def download_cover(self, cover_url: str, output_path: Path, headers: dict = None) -> bool:
        if not cover_url:
            return False
        return await self.download_image(cover_url, output_path, headers=headers)