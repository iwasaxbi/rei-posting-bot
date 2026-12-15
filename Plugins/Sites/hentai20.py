import json
import logging
import re
from typing import List, Optional
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

from Plugins.banner_gen import strip_wp_thumb_suffix

logger = logging.getLogger(__name__)


class Hentai20API:
    def __init__(self, config=None):
        self.base_url = "https://hentai20.io"
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": f"{self.base_url}/",
            "Accept-Language": "en-US,en;q=0.9",
        }
        self.timeout = aiohttp.ClientTimeout(total=20)
        self.session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self):
        self.session = aiohttp.ClientSession(headers=self.headers, timeout=self.timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session and not self.session.closed:
            await self.session.close()

    def _normalize_manga_id(self, manga_id: str) -> str:
        raw = str(manga_id or "").strip().rstrip("/")
        if raw.startswith("http"):
            parts = [p for p in raw.split("/") if p]
            return parts[-1] if parts else raw
        return raw

    def _extract_img_url(self, img_tag) -> str:
        if not img_tag:
            return ""
        for attr in ("data-lazy-src", "data-src", "data-original", "src"):
            val = (img_tag.get(attr) or "").strip()
            if val and not val.startswith("data:image") and "blank.gif" not in val.lower():
                if val.startswith("//"):
                    val = "https:" + val
                elif val.startswith("/"):
                    val = urljoin(self.base_url, val)
                return val
        return ""

    async def _get_html(self, url: str, params: Optional[dict] = None) -> Optional[str]:
        if not self.session or self.session.closed:
            self.session = aiohttp.ClientSession(headers=self.headers, timeout=self.timeout)
        async with self.session.get(url, params=params, timeout=self.timeout) as response:
            if response.status != 200:
                logger.error(f"Hentai20 HTTP {response.status} for {url}")
                return None
            return await response.text()

    async def search_manga(self, query: str) -> List[dict]:
        try:
            html_text = await self._get_html(f"{self.base_url}/", params={"s": query})
            if not html_text:
                return []

            soup = BeautifulSoup(html_text, "html.parser")
            results = []

            for card in soup.find_all("div", class_="bsx"):
                a_tag = card.find("a", href=True)
                if not a_tag:
                    continue
                href = a_tag["href"].strip()
                tt_div = card.find("div", class_="tt")
                title = (
                    (a_tag.get("title") or "").strip()
                    or (tt_div.get_text(strip=True) if tt_div else "Unknown")
                )
                manga_id = self._normalize_manga_id(href)
                cover_url = strip_wp_thumb_suffix(self._extract_img_url(card.find("img")))

                results.append(
                    {
                        "id": manga_id,
                        "title": title,
                        "cover_url": cover_url,
                        "url": href,
                    }
                )
            return results
        except Exception as e:
            logger.error(f"Hentai20 Search exception: {e}", exc_info=True)
            return []

    async def get_manga_info(self, manga_id: str) -> Optional[dict]:
        try:
            slug = self._normalize_manga_id(manga_id)
            url = f"{self.base_url}/manga/{slug}/"
            html_text = await self._get_html(url)
            if not html_text:
                return None

            soup = BeautifulSoup(html_text, "html.parser")

            title_tag = soup.find("h1", class_="entry-title")
            title = title_tag.get_text(strip=True) if title_tag else slug.replace("-", " ").title()

            thumb_div = soup.find("div", class_="thumb")
            cover_raw = self._extract_img_url(thumb_div.find("img") if thumb_div else None)
            cover_url = strip_wp_thumb_suffix(cover_raw)

            status = "Ongoing"
            manga_type = "Manhwa"

            # Layout 1: table.infotable
            info_table = soup.find("table", class_="infotable")
            if info_table:
                for row in info_table.find_all("tr"):
                    tds = row.find_all("td")
                    if len(tds) < 2:
                        continue
                    key = tds[0].get_text(strip=True).lower()
                    val = tds[1].get_text(strip=True)
                    if "status" in key and val:
                        status = val
                    elif "type" in key and val:
                        manga_type = val

            # Layout 2: div.tsinfo / div.imptdt (MangaStream fallback)
            for box in soup.select("div.tsinfo div.imptdt, div.fmed"):
                txt = box.get_text(" ", strip=True)
                low = txt.lower()
                if low.startswith("status"):
                    val = re.sub(r"^status\s*:?\s*", "", txt, flags=re.IGNORECASE).strip()
                    if val:
                        status = val
                elif low.startswith("type"):
                    val = re.sub(r"^type\s*:?\s*", "", txt, flags=re.IGNORECASE).strip()
                    if val:
                        manga_type = val

            genres = []
            mgen_div = soup.find("span", class_="mgen")
            if mgen_div:
                genres = [a.get_text(strip=True) for a in mgen_div.find_all("a") if a.get_text(strip=True)]

            description = ""
            desc_div = soup.find("div", itemprop="description") or soup.find("div", class_="entry-content")
            if desc_div:
                p_tags = [p.get_text(" ", strip=True) for p in desc_div.find_all("p") if p.get_text(strip=True)]
                description = " ".join(p_tags) if p_tags else desc_div.get_text(" ", strip=True)

            return {
                "id": slug,
                "title": title,
                "type": manga_type,
                "cover_url": cover_url,
                "status": status,
                "genres": genres,
                "description": description,
                "url": url,
            }
        except Exception as e:
            logger.error(f"Hentai20 Details exception for {manga_id}: {e}", exc_info=True)
            return None

    async def get_manga_chapters(self, manga_id: str) -> List[dict]:
        try:
            slug = self._normalize_manga_id(manga_id)
            url = f"{self.base_url}/manga/{slug}/"
            html_text = await self._get_html(url)
            if not html_text:
                return []

            soup = BeautifulSoup(html_text, "html.parser")
            list_container = soup.find("div", id="chapterlist")
            if not list_container:
                return []

            chapters = []
            seen_ids = set()

            for li in list_container.find_all("li"):
                a_tag = li.find("a", href=True)
                if not a_tag:
                    continue
                href = a_tag["href"].strip()
                chapter_id = self._normalize_manga_id(href)
                if not chapter_id or chapter_id in seen_ids:
                    continue
                seen_ids.add(chapter_id)

                ch_num = (li.get("data-num") or "").strip()
                if not ch_num:
                    m = re.search(r"chapter[-_\s]*(\d+(?:\.\d+)?)", a_tag.get_text(" ", strip=True), re.IGNORECASE)
                    if not m:
                        m = re.search(r"chapter-(\d+(?:-\d+)?)", chapter_id, re.IGNORECASE)
                    ch_num = m.group(1).replace("-", ".") if m else "0"

                chapters.append(
                    {
                        "id": chapter_id,
                        "chapter": ch_num,
                        "url": href,
                    }
                )

            return chapters
        except Exception as e:
            logger.error(f"Hentai20 Chapter list exception for {manga_id}: {e}", exc_info=True)
            return []

    async def get_chapter_info(self, chapter_id: str) -> dict:
        try:
            slug = self._normalize_manga_id(chapter_id)
            manga_title = "Manga"
            parts = slug.split("-chapter-")
            if len(parts) >= 2:
                manga_title = parts[0].replace("-", " ").title()
                ch_num = parts[1].replace("-", ".")
            else:
                m = re.search(r"\d+(?:\.\d+)?", slug)
                ch_num = m.group() if m else "1"

            return {
                "manga_title": manga_title,
                "chapter": ch_num,
                "title": f"Chapter {ch_num}",
            }
        except Exception as e:
            logger.error(f"Hentai20 Chapter info exception: {e}")
            return {"manga_title": "Manga", "chapter": "1", "title": "Chapter 1"}

    async def get_chapter_images(self, chapter_id: str) -> List[str]:
        try:
            slug = self._normalize_manga_id(chapter_id)
            url = f"{self.base_url}/{slug}/"
            html_text = await self._get_html(url)
            if not html_text:
                return []

            soup = BeautifulSoup(html_text, "html.parser")
            images: List[str] = []
            seen: set[str] = set()

            def _add(src: str):
                cleaned = src.replace("\\/", "/").strip()
                if not cleaned or cleaned.startswith("data:image") or "blank.gif" in cleaned.lower():
                    return
                if cleaned.startswith("//"):
                    cleaned = "https:" + cleaned
                elif cleaned.startswith("/"):
                    cleaned = urljoin(self.base_url, cleaned)
                if cleaned.startswith("http") and cleaned not in seen:
                    seen.add(cleaned)
                    images.append(cleaned)

            # 1. Primary: ts_reader JSON block (most reliable on MangaStream/Hentai20)
            script_match = re.search(r'"images"\s*:\s*(\[[^\]]*\])', html_text)
            if script_match:
                try:
                    parsed = json.loads(script_match.group(1))
                    if isinstance(parsed, list):
                        for item in parsed:
                            if isinstance(item, str):
                                _add(item)
                except Exception:
                    raw_urls = script_match.group(1).strip("[]").split(",")
                    for r_url in raw_urls:
                        _add(r_url.strip('"\'\\ '))

            # 2. Fallback: DOM img tags inside #readerarea
            if not images:
                reader_area = soup.find("div", id="readerarea")
                if reader_area:
                    for img in reader_area.find_all("img"):
                        _add(self._extract_img_url(img))

            return images
        except Exception as e:
            logger.error(f"Hentai20 Image extraction exception for {chapter_id}: {e}", exc_info=True)
            return []