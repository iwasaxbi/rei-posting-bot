import logging
import re
from typing import List, Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

from Plugins.banner_gen import strip_wp_thumb_suffix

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
        self.session: Optional[AsyncSession] = None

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

    def _normalize_manga_id(self, manga_id: str) -> str:
        raw = str(manga_id or "").strip().rstrip("/")
        if raw.startswith("http"):
            parts = [p for p in raw.split("/") if p]
            return parts[-1] if parts else raw
        if "/" in raw:
            parts = [p for p in raw.split("/") if p]
            return parts[-1] if parts else raw
        return raw

    def _fix_url(self, url: Optional[str]) -> Optional[str]:
        if not url or not isinstance(url, str):
            return None
        url = url.strip()
        if not url or url.startswith("data:") or "blank.gif" in url.lower():
            return None
        if url.startswith("//"):
            return "https:" + url
        if url.startswith("/"):
            return self.base_url + url
        return url if url.startswith("http") else urljoin(self.base_url + "/", url)

    def _extract_img_url(self, img_tag) -> Optional[str]:
        if not img_tag:
            return None
        for attr in ("data-lazy-src", "data-src", "data-original", "src"):
            fixed = self._fix_url(img_tag.get(attr))
            if fixed:
                return fixed
        return None

    def _extract_chapter_num(self, name: str, url: str = "") -> Optional[str]:
        text = str(name or "")
        match = re.search(r"(?:chapter|ch\.?)\s*[-_]?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if not match and url:
            match = re.search(r"(?:chapter|ch)[-_]?(\d+(?:\.\d+)?)", str(url), re.IGNORECASE)
        if not match:
            match = re.search(r"(\d+(?:\.\d+)?)", text)
        if not match:
            return None

        try:
            num = float(match.group(1))
        except ValueError:
            return None
        if num >= 10000:
            return None
        return str(int(num)) if num.is_integer() else str(num)

    async def _fetch_html(self, url: str) -> Optional[str]:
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

    async def search_manga(self, query: str, limit: int = 10) -> List[dict]:
        # Search URL not yet verified; kept empty to avoid guessing.
        return []

    async def get_manga_info(self, manga_id: str) -> Optional[dict]:
        slug = self._normalize_manga_id(manga_id)
        url = f"{self.base_url}/read-hentai/{slug}"
        raw_html = await self._fetch_html(url)
        if not raw_html:
            return None

        soup = BeautifulSoup(raw_html, "html.parser")

        info = soup.find("div", class_="hx-detail-info")
        h1 = info.find("h1") if info else soup.find("h1")
        title = h1.get_text(strip=True) if h1 else slug.replace("-", " ").title()

        poster_img = soup.select_one(".hx-detail-poster img")
        cover_url = strip_wp_thumb_suffix(self._extract_img_url(poster_img) or "")

        rating_el = soup.select_one("[data-rate-avg]")
        rating = None
        if rating_el:
            cleaned = re.sub(r"[^\d.]", "", rating_el.get_text(strip=True))
            if cleaned:
                try:
                    rating = str(round(float(cleaned), 1))
                except ValueError:
                    rating = None

        syn_el = soup.select_one("div.hx-synopsis p.hx-synopsis-text") or soup.select_one("div.hx-synopsis")
        description = syn_el.get_text(" ", strip=True) if syn_el else ""

        status = "Ongoing"
        if info and "completed" in info.get_text(" ", strip=True).lower():
            status = "Completed"

        genres = ["Uncensored"] if "uncensored" in title.lower() else ["Manhwa"]

        return {
            "id": slug,
            "title": title,
            "cover_url": cover_url,
            "status": status,
            "genres": genres,
            "description": description,
            "type": "Manhwa",
            "rating": rating,
            "url": url,
        }

    async def get_manga_chapters(self, manga_id: str) -> List[dict]:
        slug = self._normalize_manga_id(manga_id)
        raw_html = await self._fetch_html(f"{self.base_url}/read-hentai/{slug}")
        if not raw_html:
            return []

        soup = BeautifulSoup(raw_html, "html.parser")
        ch_container = soup.find("div", id="chapter-list")
        if not ch_container:
            return []

        chapters: List[dict] = []
        seen_ids: set[str] = set()

        for a_tag in ch_container.find_all("a", class_="hx-ep", href=True):
            ch_url = self._fix_url(a_tag["href"])
            if not ch_url:
                continue
            ch_name = a_tag.get("data-name") or a_tag.get("title") or a_tag.get_text(strip=True)
            ch_num = self._extract_chapter_num(ch_name, ch_url)
            if ch_num is None:
                continue

            ch_id = ch_url.replace(self.base_url, "").lstrip("/")
            if ch_id in seen_ids:
                continue
            seen_ids.add(ch_id)

            chapters.append(
                {
                    "id": ch_id,
                    "chapter": ch_num,
                    "title": ch_name or f"Chapter {ch_num}",
                    "url": ch_url,
                }
            )

        return chapters

    async def get_chapter_info(self, chapter_ref: str) -> dict:
        ch_num = self._extract_chapter_num("", chapter_ref) or "1"
        return {
            "manga_title": "Manhwa",
            "chapter": ch_num,
            "title": f"Chapter {ch_num}",
        }

    async def get_chapter_images(self, chapter_ref: str) -> List[str]:
        url = (
            chapter_ref
            if chapter_ref.startswith("http")
            else f"{self.base_url}/{chapter_ref.lstrip('/')}"
        )
        raw_html = await self._fetch_html(url)
        if not raw_html:
            return []

        soup = BeautifulSoup(raw_html, "html.parser")
        images: List[str] = []

        for img in soup.select("img[data-page]"):
            src = self._extract_img_url(img)
            if src:
                images.append(src)

        if not images:
            for img in soup.select("#readerarea img, .hx-reader img"):
                src = self._extract_img_url(img)
                if src:
                    images.append(src)

        return list(dict.fromkeys(images))