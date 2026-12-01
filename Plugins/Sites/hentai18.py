import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

logger = logging.getLogger(__name__)

IMPERSONATE = "chrome124"


class Hentai18API:
    def __init__(self, config=None):
        self.base_url = "https://hentai18.net"
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": f"{self.base_url}/",
            "Accept-Language": "en-US,en;q=0.9",
        }
        self.session = None

    async def __aenter__(self):
        self.session = AsyncSession(
            impersonate=IMPERSONATE,
            timeout=30,
            headers=self.headers,
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()
            self.session = None

    def _fix_url(self, url: str) -> str | None:
        if not url or not isinstance(url, str):
            return None
        url = url.strip()
        if not url or url.startswith("data:"):
            return None
        if url.startswith("//"):
            return "https:" + url
        if url.startswith("/"):
            return self.base_url + url
        return url if url.startswith("http") else urljoin(self.base_url + "/", url)

    def _extract_chapter_num(self, name: str, url: str = "") -> str | None:
        text = str(name or "")
        match = re.search(r"(?:chapter|ch\.?)\s*[-_]?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if not match and url:
            match = re.search(r"(?:chapter|ch)[-_]?(\d+(?:\.\d+)?)", str(url), re.IGNORECASE)
        if not match:
            match = re.search(r"(\d+(?:\.\d+)?)", text)
        if not match:
            return None

        num = float(match.group(1))
        if num >= 10000:
            return None
        return str(int(num)) if num.is_integer() else str(num)

    async def _fetch_html(self, url: str) -> str | None:
        if self.session is None:
            self.session = AsyncSession(
                impersonate=IMPERSONATE,
                timeout=30,
                headers=self.headers,
            )
        try:
            res = await self.session.get(url, headers=self.headers)
            if res.status_code != 200:
                logger.error(f"Hentai18 returned status {res.status_code} for {url}")
                return None
            return res.text
        except Exception as e:
            logger.error(f"Hentai18 fetch error ({url}): {e}")
            return None

    async def search_manga(self, query: str, limit: int = 10) -> list:
        # Search URL not yet verified; kept empty to avoid guessing.
        return []

    async def get_manga_info(self, manga_id: str) -> dict | None:
        raw_html = await self._fetch_html(f"{self.base_url}/read-hentai/{manga_id}")
        if not raw_html:
            return None

        soup = BeautifulSoup(raw_html, "html.parser")

        info = soup.find("div", class_="hx-detail-info")
        h1 = info.find("h1") if info else soup.find("h1")
        title = h1.get_text(strip=True) if h1 else manga_id.replace("-", " ").title()

        poster_img = soup.select_one(".hx-detail-poster img")
        cover_url = self._fix_url(
            (poster_img.get("data-src") or poster_img.get("src")) if poster_img else None
        ) or ""

        rating_el = soup.select_one("[data-rate-avg]")
        rating = None
        if rating_el:
            cleaned = re.sub(r"[^\d.]", "", rating_el.get_text(strip=True))
            if cleaned:
                rating = str(round(float(cleaned), 1))

        syn_el = soup.select_one("div.hx-synopsis p.hx-synopsis-text")
        description = syn_el.get_text(" ", strip=True) if syn_el else ""

        genres = ["Uncensored"] if "uncensored" in title.lower() else ["Manhwa"]

        return {
            "id": manga_id,
            "title": title,
            "cover_url": cover_url,
            "status": "Ongoing",
            "genres": genres,
            "description": description,
            "type": "Manhwa",
            "rating": rating,
        }

    async def get_manga_chapters(self, manga_id: str) -> list:
        raw_html = await self._fetch_html(f"{self.base_url}/read-hentai/{manga_id}")
        if not raw_html:
            return []

        soup = BeautifulSoup(raw_html, "html.parser")
        chapters = []

        ch_container = soup.find("div", id="chapter-list")
        if not ch_container:
            return []

        for a_tag in ch_container.find_all("a", class_="hx-ep", href=True):
            ch_url = self._fix_url(a_tag["href"])
            if not ch_url:
                continue
            ch_name = a_tag.get("data-name") or a_tag.get("title") or a_tag.get_text(strip=True)
            ch_num = self._extract_chapter_num(ch_name, ch_url)
            if ch_num is None:
                continue

            ch_id = ch_url.replace(self.base_url, "").lstrip("/")
            chapters.append({
                "id": ch_id,
                "chapter": ch_num,
                "title": ch_name or f"Chapter {ch_num}",
                "url": ch_url,
            })

        return chapters

    async def get_chapter_images(self, chapter_ref: str) -> list:
        url = (
            chapter_ref
            if chapter_ref.startswith("http")
            else f"{self.base_url}/{chapter_ref.lstrip('/')}"
        )
        raw_html = await self._fetch_html(url)
        if not raw_html:
            return []

        soup = BeautifulSoup(raw_html, "html.parser")
        images = []
        for img in soup.select("img[data-page]"):
            src = self._fix_url(img.get("data-src") or img.get("src"))
            if src:
                images.append(src)

        return list(dict.fromkeys(images))