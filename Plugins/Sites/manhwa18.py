import html
import json
import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession

logger = logging.getLogger(__name__)

IMPERSONATE = "chrome124"


class Manhwa18API:
    def __init__(self, config=None):
        self.base_url = "https://manhwa18.net"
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

    def _extract_chapter_num(self, name: str, slug: str = "") -> str:
        text = str(name or "")
        match = re.search(r"(?:chapter|ch\.?)\s*[-_]?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if not match and slug:
            match = re.search(r"(?:chapter|ch)[-_]?(\d+(?:\.\d+)?)", str(slug), re.IGNORECASE)
        if not match:
            match = re.search(r"(\d+(?:\.\d+)?)", text)
        if not match:
            return "1"

        num = float(match.group(1))
        if num >= 10000:
            return "1"
        return str(int(num)) if num.is_integer() else str(num)

    async def _get_inertia_props(self, url: str) -> dict | None:
        if self.session is None:
            self.session = AsyncSession(
                impersonate=IMPERSONATE,
                timeout=30,
                headers=self.headers,
            )
        try:
            res = await self.session.get(url, headers=self.headers)
            if res.status_code != 200:
                logger.error(f"Manhwa18 returned status {res.status_code} for {url}")
                return None

            soup = BeautifulSoup(res.text, "html.parser")
            app_div = soup.find("div", id="app")
            if not app_div or not app_div.get("data-page"):
                return None

            return json.loads(html.unescape(app_div["data-page"])).get("props", {})
        except Exception as e:
            logger.error(f"Manhwa18 fetch error ({url}): {e}")
            return None

    async def search_manga(self, query: str, limit: int = 10) -> list:
        # Search URL not yet verified; kept empty to avoid guessing.
        return []

    async def get_manga_info(self, manga_id: str) -> dict | None:
        props = await self._get_inertia_props(f"{self.base_url}/manga/{manga_id}")
        if not props:
            return None

        manga = props.get("manga") or {}
        title = manga.get("name") or manga_id.replace("-", " ").title()
        cover_url = self._fix_url(manga.get("cover_url") or manga.get("thumb_url")) or ""

        raw_syn = (
            manga.get("pilot")
            or manga.get("description")
            or manga.get("synopsis")
            or manga.get("summary")
            or manga.get("content")
            or ""
        )
        description = (
            BeautifulSoup(str(raw_syn), "html.parser").get_text(" ", strip=True)
            if raw_syn
            else ""
        )

        raw_genres = manga.get("genres") or []
        genres = [
            g.get("name", "").strip()
            for g in raw_genres
            if isinstance(g, dict) and g.get("name")
        ]

        status_val = manga.get("status")
        if str(status_val) == "1":
            status = "Completed"
        elif str(status_val) == "2":
            status = "Ongoing"
        elif isinstance(status_val, str) and status_val.strip():
            status = status_val.strip()
        else:
            status = "Ongoing"

        rating_raw = manga.get("rating_average")
        rating = str(round(float(rating_raw), 1)) if rating_raw else None

        return {
            "id": manga_id,
            "title": title,
            "cover_url": cover_url,
            "status": status,
            "genres": genres,
            "description": description,
            "type": "Manhwa",
            "rating": rating,
        }

    async def get_manga_chapters(self, manga_id: str) -> list:
        props = await self._get_inertia_props(f"{self.base_url}/manga/{manga_id}")
        if not props:
            return []

        chapters = []
        for ch in props.get("chapters") or []:
            ch_slug = ch.get("slug") or ""
            if not ch_slug:
                continue
            ch_name = ch.get("name") or ""
            ch_num = self._extract_chapter_num(ch_name, ch_slug)
            ch_url = f"{self.base_url}/manga/{manga_id}/{ch_slug}"

            chapters.append({
                "id": f"{manga_id}/{ch_slug}",
                "chapter": ch_num,
                "title": ch_name or f"Chapter {ch_num}",
                "url": ch_url,
            })

        return chapters

    async def get_chapter_images(self, chapter_ref: str) -> list:
        url = (
            chapter_ref
            if chapter_ref.startswith("http")
            else f"{self.base_url}/manga/{chapter_ref.lstrip('/')}"
        )
        ch_props = await self._get_inertia_props(url)
        if not ch_props:
            return []

        pages = []
        raw_images = ch_props.get("chapterImages") or []
        if isinstance(raw_images, list):
            for img in raw_images:
                raw_url = (
                    img
                    if isinstance(img, str)
                    else (
                        img.get("url")
                        or img.get("src")
                        or img.get("image_url")
                        or img.get("path")
                    )
                    if isinstance(img, dict)
                    else None
                )
                clean = self._fix_url(raw_url)
                if clean:
                    pages.append(clean)

        if not pages and isinstance(ch_props.get("chapterContent"), str):
            soup = BeautifulSoup(ch_props["chapterContent"], "html.parser")
            for img in soup.find_all("img"):
                clean = self._fix_url(
                    img.get("data-src") or img.get("data-original") or img.get("src")
                )
                if clean:
                    pages.append(clean)

        return list(dict.fromkeys(pages))