import logging
import re
import urllib.parse
import sys
import subprocess
import asyncio
from io import BytesIO

logger = logging.getLogger(__name__)

# Core dependency assurance flags
PLAYWRIGHT_AVAILABLE = False
try:
    from playwright.async_api import async_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    logger.info("Playwright framework absent. Initializing safe runtime injection...")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "playwright"])
        subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
        from playwright.async_api import async_playwright
        PLAYWRIGHT_AVAILABLE = True
    except Exception as e:
        logger.error(f"Playwright automated engine expansion failed: {e}")
        PLAYWRIGHT_AVAILABLE = False

try:
    from PIL import Image
    PILLOW_AVAILABLE = True
except ImportError:
    PILLOW_AVAILABLE = False

# Attempt to make the browser look less like an automated headless
# instance, since MangaFire is fronted by Cloudflare's bot challenge
# ("Just a moment...") which blocks the plain Playwright default fairly
# reliably. This is a best-effort mitigation, not a guaranteed bypass -
# if Cloudflare serves a hard interactive captcha instead of the
# lightweight JS challenge, nothing here will get past it.
STEALTH_AVAILABLE = False
_stealth_async = None
try:
    from playwright_stealth import stealth_async as _stealth_async
    STEALTH_AVAILABLE = True
except ImportError:
    logger.info("playwright-stealth absent. Attempting runtime install...")
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "playwright-stealth"])
        from playwright_stealth import stealth_async as _stealth_async
        STEALTH_AVAILABLE = True
    except Exception as e:
        logger.error(f"playwright-stealth install failed: {e}")
        STEALTH_AVAILABLE = False

class ImageDescrambler:
    PIECE_SIZE = 200
    MIN_SPLIT_COUNT = 5

    @classmethod
    def descramble(cls, image_data: bytes, offset: int) -> bytes:
        if not PILLOW_AVAILABLE or offset <= 0:
            return image_data
        try:
            img = Image.open(BytesIO(image_data)).convert("RGBA")
            width, height = img.size
            result = Image.new("RGBA", (width, height))

            piece_width = min(cls.PIECE_SIZE, (width + cls.MIN_SPLIT_COUNT - 1) // cls.MIN_SPLIT_COUNT)
            piece_height = min(cls.PIECE_SIZE, (height + cls.MIN_SPLIT_COUNT - 1) // cls.MIN_SPLIT_COUNT)

            x_max = ((width + piece_width - 1) // piece_width) - 1
            y_max = ((height + piece_height - 1) // piece_height) - 1

            for y in range(y_max + 1):
                for x in range(x_max + 1):
                    x_dst = piece_width * x
                    y_dst = piece_height * y

                    w = min(piece_width, width - x_dst)
                    h = min(piece_height, height - y_dst)

                    x_src = piece_width * x if x == x_max else piece_width * ((x_max - x + offset) % x_max)
                    y_src = piece_height * y if y == y_max else piece_height * ((y_max - y + offset) % y_max)

                    piece = img.crop((x_src, y_src, x_src + w, y_src + h))
                    result.paste(piece, (x_dst, y_dst))

            output = BytesIO()
            result.convert("RGB").save(output, format="JPEG", quality=95)
            return output.getvalue()
        except Exception as e:
            logger.error(f"Asset canvas mapping reassembly failure: {e}")
            return image_data


# ---------------------------------------------------------------------------
# Singleton Playwright/browser manager.
#
# The original implementation launched a brand-new Chromium process (via
# `pw.chromium.launch(...)`) on *every single call* to search_manga,
# get_manga_chapters, get_chapter_images, and download_image_bytes, then
# closed it again at the end of that call. Each launch costs real wall-clock
# time (typically several seconds) and a full browser's worth of RAM/CPU,
# which is why MangaFire was by far the heaviest/slowest source in the
# aggregated search and could stall the whole parallel search.
#
# This manager starts Playwright and one Chromium browser instance lazily on
# first use, then keeps reusing the same browser (and a shared context) for
# every subsequent call, only opening/closing a lightweight new *page* per
# operation. This is Playwright's own recommended pattern for long-running
# processes. The scraping logic, selectors, and everything each method
# returns are unchanged from the original file - only how the browser is
# obtained changed.
# ---------------------------------------------------------------------------
class _BrowserManager:
    def __init__(self):
        self._playwright = None
        self._browser = None
        self._context = None
        self._lock = asyncio.Lock()

    async def get_context(self, user_agent: str):
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                if self._playwright is None:
                    self._playwright = await async_playwright().start()
                self._browser = await self._playwright.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                          "--disable-setuid-sandbox", "--no-zygote"]
                )
                self._context = await self._browser.new_context(
                    user_agent=user_agent,
                    viewport={"width": 1280, "height": 800},
                    ignore_https_errors=True
                )
            return self._context

    async def close(self):
        async with self._lock:
            try:
                if self._context:
                    await self._context.close()
            except Exception:
                pass
            try:
                if self._browser:
                    await self._browser.close()
            except Exception:
                pass
            try:
                if self._playwright:
                    await self._playwright.stop()
            except Exception:
                pass
            self._browser = None
            self._context = None
            self._playwright = None


_browser_manager = _BrowserManager()


class MangaFireAPI:
    def __init__(self, config=None):
        self.base_url = "https://mangafire.to"
        self._current_offsets = {}
        self.user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        # The shared browser/context is intentionally NOT closed here -
        # it's reused across instances/calls. It only gets torn down via
        # _browser_manager.close(), which nothing currently calls
        # automatically, matching how a long-lived bot process is expected
        # to keep one browser alive for its whole runtime.
        pass

    async def _get_context(self):
        return await _browser_manager.get_context(self.user_agent)

    async def _new_page(self, context):
        page = await context.new_page()
        if STEALTH_AVAILABLE and _stealth_async:
            try:
                await _stealth_async(page)
            except Exception as e:
                logger.error(f"playwright-stealth apply failed (continuing without it): {e}")
        return page

    async def search_manga(self, query: str) -> list:
        if not PLAYWRIGHT_AVAILABLE:
            logger.error("Interception failure: Playwright automated drivers are unavailable.")
            return []

        results = []
        try:
            context = await self._get_context()
            page = await self._new_page(context)
            captured_url = None

            def handle_request(req):
                nonlocal captured_url
                url = req.url
                if "mangafire.to" in url and "ajax/manga/search" in url and "vrf=" in url:
                    captured_url = url

            page.on("request", handle_request)
            try:
                await page.goto(f"{self.base_url}/home", wait_until="domcontentloaded", timeout=30000)

                search_input = page.locator(".search-inner input[name=keyword]")
                input_count = await search_input.count()
                logger.info(f"[MangaFire DEBUG] search input found: {input_count > 0}")
                if input_count > 0:
                    await search_input.fill(query)
                    await search_input.press("Enter")
                else:
                    encoded = urllib.parse.quote_plus(query)
                    await page.goto(f"{self.base_url}/filter?keyword={encoded}", wait_until="domcontentloaded", timeout=30000)

                for _ in range(30):
                    if captured_url:
                        break
                    await asyncio.sleep(0.5)

                logger.info(f"[MangaFire DEBUG] vrf url captured: {bool(captured_url)}, page title: {await page.title()!r}, page url: {page.url!r}")

                from bs4 import BeautifulSoup
                content = await page.content()
                soup = BeautifulSoup(content, "html.parser")

                cards = soup.select(".original.card-lg .unit .inner") or soup.find_all("a", class_="item")
                logger.info(f"[MangaFire DEBUG] cards found: {len(cards)}, html length: {len(content)}")
                for card in cards:
                    if card.name == "a":
                        href = card.get("href", "")
                        title_tag = card.find("h9", class_="title") or card.find("b")
                        title = title_tag.text.strip() if title_tag else "Manga"
                        img_tag = card.find("img")
                    else:
                        link = card.select_one(".info > a")
                        if not link: continue
                        href = link.get("href", "")
                        title = link.get_text(strip=True)
                        img_tag = card.select_one("img")

                    if not href: continue
                    full_url = href if href.startswith("http") else f"{self.base_url}{href}"
                    manga_id = full_url.rstrip("/").split("/")[-1]
                    cover_url = img_tag.get("src", "") if img_tag else ""
                    if cover_url.startswith("//"):
                        cover_url = f"https:{cover_url}"

                    results.append({
                        "id": manga_id,
                        "title": title,
                        "cover_url": cover_url,
                        "url": full_url
                    })
            finally:
                await page.close()

        except Exception as e:
            logger.error(f"Playwright extraction workflow execution failure: {e}", exc_info=True)

        return results[:10]

    async def get_manga_info(self, manga_id: str) -> dict:
        return {
            "id": manga_id,
            "title": manga_id.replace("-", " ").title(),
            "cover_url": "",
            "status": "Live Tracking Engine"
        }

    async def get_manga_chapters(self, manga_id: str) -> list:
        if not PLAYWRIGHT_AVAILABLE: return []
        chapters = []
        try:
            context = await self._get_context()
            page = await self._new_page(context)
            target_url = f"{self.base_url}/title/{manga_id}" if not manga_id.isdigit() else f"{self.base_url}/manga/{manga_id}"

            captured_ajax_response = []
            async def handle_response(res):
                if "ajax/manga/" in res.url and "/chapter/" in res.url:
                    try:
                        body = await res.text()
                        captured_ajax_response.append(body)
                    except:
                        pass

            page.on("response", handle_response)
            try:
                await page.goto(target_url, wait_until="networkidle", timeout=30000)

                from bs4 import BeautifulSoup
                content = await page.content()
                soup = BeautifulSoup(content, "html.parser")
                li_elements = soup.select("ul.chapter-list li, div.chapters li") or soup.find_all("li", attrs={"data-number": True})

                if not li_elements and captured_ajax_response:
                    for raw_json in captured_ajax_response:
                        try:
                            import json
                            data = json.loads(raw_json)
                            if "result" in data:
                                soup = BeautifulSoup(data["result"], "html.parser")
                                li_elements = soup.find_all("li")
                                if li_elements: break
                        except:
                            pass

                for idx, li in enumerate(li_elements):
                    a_tag = li.find("a")
                    if not a_tag: continue
                    href = a_tag.get("href", "")
                    num = li.get("data-number") or li.get("data-no") or str(idx + 1)
                    name = a_tag.text.strip() or f"Chapter {num}"

                    chapters.append({
                        "id": href.rstrip("/").split("/")[-1],
                        "chapter": str(num),
                        "url": href if href.startswith("http") else f"{self.base_url}{href}",
                        "title": name
                    })
            finally:
                await page.close()
        except Exception as e:
            logger.error(f"Playwright chapter collection exceptional trace: {e}", exc_info=True)
        return chapters[::-1] if chapters else []

    async def get_chapter_info(self, chapter_id: str) -> dict:
        return {"manga_title": "Manga", "chapter": "Tracked", "title": f"Chapter {chapter_id}"}

    async def get_chapter_images(self, chapter_id: str) -> list:
        if not PLAYWRIGHT_AVAILABLE: return []
        image_urls = []
        try:
            context = await self._get_context()
            page = await self._new_page(context)
            target_url = f"{self.base_url}/read/{chapter_id}"
            captured_data = {}

            async def handle_response(res):
                if "ajax/read/" in res.url:
                    try:
                        import json
                        body = await res.text()
                        captured_data.update(json.loads(body))
                    except:
                        pass

            page.on("response", handle_response)
            try:
                await page.goto(target_url, wait_until="networkidle", timeout=40000)

                images_list = captured_data.get("result", {}).get("images", [])
                self._current_offsets.clear()

                for img in images_list:
                    if isinstance(img, list) and len(img) >= 1:
                        url = img[0]
                        offset = img[2] if len(img) > 2 else 0
                        image_urls.append(url)
                        if isinstance(offset, int) and offset > 0:
                            self._current_offsets[url] = offset

                if not image_urls:
                    from bs4 import BeautifulSoup
                    content = await page.content()
                    soup = BeautifulSoup(content, "html.parser")
                    img_tags = soup.select("#images-wrap img, .reader-area img")
                    for img in img_tags:
                        src = img.get("src", "").strip()
                        if src and not src.endswith("blank.gif"):
                            if src.startswith("//"): src = f"https:{src}"
                            image_urls.append(src)
            finally:
                await page.close()
        except Exception as e:
            logger.error(f"Playwright asset stream retrieval failure: {e}", exc_info=True)
        return image_urls

    async def download_image_bytes(self, url: str) -> bytes:
        if not PLAYWRIGHT_AVAILABLE: return None
        img_data = None
        try:
            context = await self._get_context()
            page = await self._new_page(context)
            try:
                response = await page.goto(url, timeout=30000)
                if response and response.status == 200:
                    img_data = await response.body()
                offset = self._current_offsets.get(url, 0)
                if img_data and offset > 0:
                    img_data = ImageDescrambler.descramble(img_data, offset)
            finally:
                await page.close()
        except Exception as e:
            logger.error(f"Playwright binary stream download error: {e}")
        return img_data