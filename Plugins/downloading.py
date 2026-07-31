import logging
import asyncio
import aiofiles
import gc
from pathlib import Path
from typing import List, Optional
from PIL import Image, ImageDraw, ImageFont, ImageColor
import zipfile
import re
import io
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
        # ◈ SMART FIX: Reduced batch size to 5 to prevent aiohttp memory flooding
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
                                 # ◈ SMART FIX: Process strictly in BytesIO to avoid keeping raw image in memory
                                 img_byte_arr = io.BytesIO()
                                 img.save(img_byte_arr, "JPEG", quality=quality, optimize=True)
                                 cbz.writestr(f"{idx:04d}.jpg", img_byte_arr.getvalue())
                                 
                                 img_byte_arr.close()
                                 del img_byte_arr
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
        # Legacy fallback - password is now applied directly during PDF streaming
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
        writer = pypdf.PdfWriter()
        temp_files = []
        
        try:
            Image.MAX_IMAGE_PIXELS = None
            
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

            final_images = []
            if intro and intro.exists(): final_images.append(intro)
            final_images.extend(img_files)
            if outro and outro.exists(): final_images.append(outro)

            if not final_images:
                return None

            q = quality if quality is not None else 75

            # ◈ THE DISK-STREAMING ENGINE (Zero RAM Spikes) ◈
            for idx, img_path in enumerate(final_images):
                with Image.open(img_path) as img:
                    if img.mode != 'RGB':
                        img = img.convert('RGB')
                    
                    if watermark:
                        img = self.apply_watermark(img, watermark)

                    max_h = 3000
                    if img.height > max_h:
                        for piece_idx, i in enumerate(range(0, img.height, max_h)):
                            box = (0, i, img.width, min(i + max_h, img.height))
                            piece = img.crop(box)
                            t_pdf = chapter_dir.parent / f"t_{idx}_{piece_idx}.pdf"
                            piece.save(t_pdf, "PDF", resolution=150.0, quality=q, optimize=True)
                            writer.append(str(t_pdf))
                            temp_files.append(t_pdf)
                            piece.close()
                            del piece
                    else:
                        t_pdf = chapter_dir.parent / f"t_{idx}.pdf"
                        img.save(t_pdf, "PDF", resolution=150.0, quality=q, optimize=True)
                        writer.append(str(t_pdf))
                        temp_files.append(t_pdf)
                
                # Immediately flush RAM after saving the temp file to disk
                gc.collect()

            # ◈ Apply Password directly without reading the file twice! ◈
            if password:
                writer.encrypt(password)

            with open(pdf_path, "wb") as f:
                writer.write(f)

            return pdf_path
            
        except Exception as e:
            logger.error(f"PDF Streaming Engine failed: {e}")
            return None
            
        finally:
            # ◈ STRICT CLEANUP ◈
            try:
                writer.close()
            except:
                pass
                
            for tf in temp_files:
                if tf.exists():
                    try:
                        tf.unlink()
                    except:
                        pass
            gc.collect()

    async def download_cover(self, cover_url: str, output_path: Path, headers: dict = None) -> bool:
        if not cover_url:
            return False
        return await self.download_image(cover_url, output_path, headers=headers)