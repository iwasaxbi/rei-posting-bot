import html
import json
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup

from config import LOGGER

log = LOGGER(__name__)

# Optional Cloudflare-bypass HTTP client (from requirements.txt)
try:
    from curl_cffi.requests import AsyncSession as CurlAsyncSession
except ImportError:
    CurlAsyncSession = None

IMPERSONATE = "chrome"


# ==========================================
# ◆ SHARED SCRAPER UTILITIES
# ==========================================
_WP_THUMB_RE = re.compile(r"-\d{2,4}x\d{2,4}(?=\.(?:jpe?g|png|webp|gif)(?:\?|$))", re.IGNORECASE)


def strip_wp_thumb_suffix(url: str) -> str:
    """Converts WordPress resized cover URLs (e.g. cover-225x300.jpg) to full-resolution originals."""
    if not url:
        return ""
    return _WP_THUMB_RE.sub("", url.strip())


def _resolve_url(base_url: str, url: Optional[str]) -> str:
    """Normalizes relative or protocol-relative URLs and skips blank/data placeholders."""
    if not url or not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned or cleaned.startswith("data:") or "blank.gif" in cleaned.lower():
        return ""
    if cleaned.startswith("//"):
        return "https:" + cleaned
    if cleaned.startswith("/"):
        return urljoin(base_url, cleaned)
    return cleaned if cleaned.startswith(("http://", "https://")) else urljoin(base_url.rstrip("/") + "/", cleaned)


def _extract_meta_content(soup: BeautifulSoup, *attrs_list: Dict[str, str]) -> str:
    """Returns the first non-empty <meta content='...'> matching the given attributes."""
    for attrs in attrs_list:
        tag = soup.find("meta", attrs=attrs)
        if tag:
            val = html.unescape((tag.get("content") or "").strip())
            if val:
                return val
    return ""


def _extract_first_srcset_url(srcset_val: Optional[str]) -> str:
    """Picks the highest-resolution candidate URL from a srcset/data-srcset string."""
    if not srcset_val:
        return ""
    best_url = ""
    best_score = -1.0
    for part in srcset_val.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        url = tokens[0]
        score = 0.0
        if len(tokens) > 1:
            desc = tokens[1].lower()
            m = re.match(r"(\d+(?:\.\d+)?)(w|x)$", desc)
            if m:
                val = float(m.group(1))
                score = val if m.group(2) == "w" else val * 1000.0
        if score >= best_score:
            best_score = score
            best_url = url
    return best_url


def _looks_like_cf_challenge(raw_html: str) -> bool:
    """Detects Cloudflare interstitial challenge HTML pages."""
    if not raw_html:
        return False
    low = raw_html[:6000].lower()
    return (
        "<title>just a moment" in low
        or "cf-browser-verification" in low
        or "checking your browser before accessing" in low
    )


def _clean_text(value: Any) -> str:
    if not value:
        return ""
    return BeautifulSoup(str(value), "html.parser").get_text(" ", strip=True)


def _clean_genres(raw_list: List[str], limit: int = 6) -> List[str]:
    """Deduplicates and trims scraped genre tags."""
    out: List[str] = []
    seen: set[str] = set()
    for g in raw_list:
        val = re.sub(r"\s+", " ", str(g or "")).strip(" ,•|")
        low = val.lower()
        if not val or len(val) > 32 or low in seen:
            continue
        seen.add(low)
        out.append(val)
        if len(out) >= limit:
            break
    return out


def _clean_rating(raw_val: Any) -> str:
    """Normalizes numeric rating strings (e.g. 4.8, 8.7) or returns 'N/A'."""
    text = str(raw_val or "").strip()
    if not text:
        return "N/A"
    m = re.search(r"\d+(?:\.\d+)?", text)
    if not m:
        return "N/A"
    try:
        num = float(m.group(0))
        if num <= 0:
            return "N/A"
        return f"{num:.1f}" if not num.is_integer() else str(int(num))
    except ValueError:
        return "N/A"


def chapter_sort_key(ch_num: str) -> float:
    """Extracts a float sort key so chapters order properly (1, 2, 10, 10.5)."""
    m = re.search(r"\d+(?:\.\d+)?", str(ch_num or ""))
    return float(m.group(0)) if m else 0.0


def detect_source(url: str) -> Optional[str]:
    """Identifies the scraper source from a pasted Manhwa URL."""
    raw = (url or "").strip().lower()
    if not raw.startswith(("http://", "https://")):
        return None
    host = urlparse(raw).netloc
    if "hentai20" in host:
        return "hentai20"
    if "hentai18" in host:
        return "hentai18"
    if "manhwa18" in host:
        return "manhwa18"
    return None


# ==========================================
# ◆ HENTAI20 SCRAPER (AUDITED & HARDENED)
# ==========================================
class Hentai20Scraper:
    BASE_URL = "https://hentai20.io"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://hentai20.io/",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def __init__(self) -> None:
        self.timeout = aiohttp.ClientTimeout(total=25)
        self.session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> "Hentai20Scraper":
        self.session = aiohttp.ClientSession(headers=self.HEADERS, timeout=self.timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.session and not self.session.closed:
            await self.session.close()

    def _normalize_slug(self, raw: str) -> str:
        text = str(raw or "").strip().rstrip("/")
        if text.startswith(("http://", "https://")):
            parts = [p for p in urlparse(text).path.split("/") if p]
            return parts[-1] if parts else text
        return text

    def _extract_img_url(self, img_tag) -> str:
        if not img_tag:
            return ""
        for attr in ("data-lazy-srcset", "data-srcset", "srcset"):
            fixed = _resolve_url(self.BASE_URL, _extract_first_srcset_url(img_tag.get(attr)))
            if fixed:
                return fixed
        for attr in ("data-lazy-src", "data-src", "data-original", "src"):
            fixed = _resolve_url(self.BASE_URL, img_tag.get(attr))
            if fixed:
                return fixed
        return ""

    async def _get_html(self, url: str) -> Optional[str]:
        if not self.session or self.session.closed:
            self.session = aiohttp.ClientSession(headers=self.HEADERS, timeout=self.timeout)

        try:
            async with self.session.get(url, timeout=self.timeout) as resp:
                if resp.status == 200:
                    body = await resp.text()
                    if not _looks_like_cf_challenge(body):
                        return body
                    log.warning(f"Hentai20 CF challenge for {url} — attempting curl_cffi fallback")
                elif resp.status not in (403, 503):
                    log.warning(f"Hentai20 HTTP {resp.status} for {url}")
                    return None
                else:
                    log.warning(f"Hentai20 HTTP {resp.status} for {url} — attempting curl_cffi fallback")
        except Exception as e:
            log.warning(f"Hentai20 aiohttp error for {url}: {e}")

        if CurlAsyncSession is not None:
            try:
                async with CurlAsyncSession(impersonate=IMPERSONATE, timeout=25) as c_sess:
                    r = await c_sess.get(url, headers=self.HEADERS)
                    if r.status_code == 200 and not _looks_like_cf_challenge(r.text):
                        return r.text
                    log.error(f"Hentai20 curl_cffi HTTP {r.status_code} for {url}")
            except Exception as e:
                log.error(f"Hentai20 curl_cffi failed for {url}: {e}")

        return None

    async def scrape_manga(self, manga_url: str) -> Optional[Dict[str, Any]]:
        """Single-fetch scrape for metadata, full-res official cover, and ascending chapter list."""
        slug = self._normalize_slug(manga_url)
        target_url = (
            manga_url.strip()
            if manga_url.strip().startswith(("http://", "https://"))
            else f"{self.BASE_URL}/manga/{slug}/"
        )

        html_text = await self._get_html(target_url)
        if not html_text:
            return None

        soup = BeautifulSoup(html_text, "html.parser")

        title_tag = soup.find("h1", class_="entry-title")
        title = title_tag.get_text(strip=True) if title_tag else slug.replace("-", " ").title()

        cover_raw = ""
        for sel in (
            "div.thumb img",
            ".summary_image img",
            ".poster img",
            ".manga-poster img",
            "img[itemprop='image']",
        ):
            cover_raw = self._extract_img_url(soup.select_one(sel))
            if cover_raw:
                break

        meta_cover = _resolve_url(
            self.BASE_URL,
            _extract_meta_content(
                soup,
                {"property": "og:image"},
                {"property": "og:image:secure_url"},
                {"name": "twitter:image"},
            ),
        )
        if meta_cover and not any(k in meta_cover.lower() for k in ("logo", "favicon", "icon")):
            official_cover = strip_wp_thumb_suffix(meta_cover) or meta_cover
            cover_raw = cover_raw or meta_cover
        else:
            official_cover = strip_wp_thumb_suffix(cover_raw) or cover_raw

        status = "Ongoing"
        manga_type = "Manhwa"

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

        synopsis = ""
        for sel in (
            "div[itemprop='description']",
            "div.entry-content",
            "div.summary__content",
            "div.description-summary",
            "div.synopsis",
        ):
            desc_div = soup.select_one(sel)
            if desc_div:
                p_tags = [p.get_text(" ", strip=True) for p in desc_div.find_all("p") if p.get_text(strip=True)]
                synopsis = " ".join(p_tags) if p_tags else desc_div.get_text(" ", strip=True)
                if synopsis:
                    break
        if not synopsis:
            synopsis = _extract_meta_content(
                soup,
                {"property": "og:description"},
                {"name": "description"},
                {"name": "twitter:description"},
            )

        chapters: List[Dict[str, str]] = []
        seen_ids: set[str] = set()
        list_container = soup.find("div", id="chapterlist")
        if list_container:
            for li in list_container.find_all("li"):
                a_tag = li.find("a", href=True)
                if not a_tag:
                    continue
                href = urljoin(self.BASE_URL, a_tag["href"].strip())
                ch_id = self._normalize_slug(href)
                if not ch_id or ch_id in seen_ids:
                    continue
                seen_ids.add(ch_id)

                ch_num = (li.get("data-num") or "").strip()
                if not ch_num:
                    m = re.search(
                        r"chapter[-_\s]*(\d+(?:\.\d+)?)",
                        a_tag.get_text(" ", strip=True),
                        re.IGNORECASE,
                    )
                    if not m:
                        m = re.search(r"chapter-(\d+(?:-\d+)?)", ch_id, re.IGNORECASE)
                    ch_num = m.group(1).replace("-", ".") if m else "0"

                chapters.append({"id": ch_id, "chapter": ch_num, "url": href})

        chapters.sort(key=lambda c: chapter_sort_key(c["chapter"]))
        latest_chapter = chapters[-1]["chapter"] if chapters else "0"

        raw_genres: List[str] = []
        for sel in ("span.mgen a", "div.wd-full span.mgen a", ".genres-content a", "a[rel='tag']"):
            tags = soup.select(sel)
            if tags:
                raw_genres = [t.get_text(" ", strip=True) for t in tags]
                break
        genres = _clean_genres(raw_genres)

        rating = "N/A"
        for sel in ("div.num[itemprop='ratingValue']", "div.rt div.num", "span.rating-prc", "[itemprop='ratingValue']"):
            r_el = soup.select_one(sel)
            if r_el:
                candidate = _clean_rating(r_el.get("content") or r_el.get_text(" ", strip=True))
                if candidate != "N/A":
                    rating = candidate
                    break

        return {
            "slug": slug,
            "source": "hentai20",
            "url": target_url,
            "title": title,
            "type": manga_type,
            "status": status,
            "synopsis": synopsis,
            "genres": genres,
            "rating": rating,
            "official_cover": official_cover,
            "official_cover_raw": cover_raw,
            "chapters": chapters,
            "chapters_count": str(len(chapters)),
            "latest_chapter": latest_chapter,
        }

    async def get_chapter_images(self, chapter_url_or_id: str) -> List[str]:
        """Extracts ordered chapter page image URLs from ts_reader JSON or #readerarea DOM."""
        raw = (chapter_url_or_id or "").strip()
        target_url = (
            raw
            if raw.startswith(("http://", "https://"))
            else f"{self.BASE_URL}/{self._normalize_slug(raw)}/"
        )

        html_text = await self._get_html(target_url)
        if not html_text:
            return []

        images: List[str] = []
        seen: set[str] = set()

        def _add(src: str) -> None:
            cleaned = src.replace("\\/", "/").strip()
            if not cleaned or cleaned.startswith("data:image") or "blank.gif" in cleaned.lower():
                return
            if cleaned.startswith("//"):
                cleaned = "https:" + cleaned
            elif cleaned.startswith("/"):
                cleaned = urljoin(self.BASE_URL, cleaned)
            if cleaned.startswith(("http://", "https://")) and cleaned not in seen:
                seen.add(cleaned)
                images.append(cleaned)

        script_match = re.search(r'"images"\s*:\s*(\[[^\]]*\])', html_text)
        if script_match:
            try:
                parsed = json.loads(script_match.group(1))
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, str):
                            _add(item)
            except Exception:
                for r_url in script_match.group(1).strip("[]").split(","):
                    _add(r_url.strip('"\'\\ '))

        if not images:
            soup = BeautifulSoup(html_text, "html.parser")
            reader_area = soup.find("div", id="readerarea")
            if reader_area:
                for img in reader_area.find_all("img"):
                    _add(self._extract_img_url(img))

        return images

    async def scrape_listing_urls(
        self, mode: str = "trending", limit: int = 20
    ) -> List[str]:
        """Fetches top Trending or Completed Manhwa URLs from Hentai20 listing pages."""
        mode_key = (mode or "trending").strip().lower()
        if mode_key == "completed":
            candidate_pages = [
                f"{self.BASE_URL}/manga/?status=completed&order=popular",
                f"{self.BASE_URL}/manga/?status=completed",
            ]
        else:
            candidate_pages = [
                f"{self.BASE_URL}/manga/?order=popular",
                f"{self.BASE_URL}/manga/?order=update",
            ]

        urls: List[str] = []
        seen: set[str] = set()

        for page_url in candidate_pages:
            html_text = await self._get_html(page_url)
            if not html_text:
                continue
            soup = BeautifulSoup(html_text, "html.parser")
            for a_tag in soup.select("div.bsx a[href], div.listupd a[href], a[href*='/manga/']"):
                href = urljoin(self.BASE_URL, (a_tag.get("href") or "").strip())
                parsed = urlparse(href)
                parts = [p for p in parsed.path.split("/") if p]
                # Keep only direct /manga/<slug> pages (skip listing root, queries, and chapters)
                if len(parts) != 2 or parts[0].lower() != "manga":
                    continue
                if "chapter" in parts[1].lower():
                    continue
                clean_url = f"{self.BASE_URL}/manga/{parts[1]}/"
                if clean_url not in seen:
                    seen.add(clean_url)
                    urls.append(clean_url)
                    if len(urls) >= limit:
                        return urls
            if urls:
                break

        return urls


# ==========================================
# ◆ HENTAI18 SCRAPER (AUDITED & HARDENED)
# ==========================================
class Hentai18Scraper:
    BASE_URL = "https://hentai18.net"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://hentai18.net/",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def __init__(self) -> None:
        self.timeout = aiohttp.ClientTimeout(total=30)
        self.c_session = None
        self.a_session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> "Hentai18Scraper":
        if CurlAsyncSession is not None:
            self.c_session = CurlAsyncSession(
                impersonate=IMPERSONATE,
                timeout=30,
                headers=self.HEADERS,
            )
        else:
            self.a_session = aiohttp.ClientSession(headers=self.HEADERS, timeout=self.timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.c_session is not None:
            await self.c_session.close()
            self.c_session = None
        if self.a_session and not self.a_session.closed:
            await self.a_session.close()
            self.a_session = None

    def _normalize_slug(self, raw: str) -> str:
        text = str(raw or "").strip().rstrip("/")
        if text.startswith(("http://", "https://")):
            parts = [p for p in urlparse(text).path.split("/") if p]
            return parts[-1] if parts else text
        if "/" in text:
            parts = [p for p in text.split("/") if p]
            return parts[-1] if parts else text
        return text

    def _fix_url(self, url: Optional[str]) -> str:
        if not url or not isinstance(url, str):
            return ""
        cleaned = url.strip()
        if not cleaned or cleaned.startswith("data:") or "blank.gif" in cleaned.lower():
            return ""
        if cleaned.startswith("//"):
            return "https:" + cleaned
        if cleaned.startswith("/"):
            return self.BASE_URL + cleaned
        return cleaned if cleaned.startswith("http") else urljoin(self.BASE_URL + "/", cleaned)

    def _extract_img_url(self, img_tag) -> str:
        if not img_tag:
            return ""
        for attr in ("data-lazy-srcset", "data-srcset", "srcset"):
            fixed = self._fix_url(_extract_first_srcset_url(img_tag.get(attr)))
            if fixed:
                return fixed
        for attr in ("data-lazy-src", "data-src", "data-original", "src"):
            fixed = self._fix_url(img_tag.get(attr))
            if fixed:
                return fixed
        return ""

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

    async def _get_html(self, url: str) -> Optional[str]:
        if self.c_session is not None:
            try:
                res = await self.c_session.get(url, headers=self.HEADERS)
                if res.status_code == 200:
                    return res.text
                log.error(f"Hentai18 HTTP {res.status_code} for {url}")
                return None
            except Exception as e:
                log.error(f"Hentai18 curl_cffi error ({url}): {e}")
                return None

        if not self.a_session or self.a_session.closed:
            self.a_session = aiohttp.ClientSession(headers=self.HEADERS, timeout=self.timeout)
        try:
            async with self.a_session.get(url, timeout=self.timeout) as resp:
                if resp.status == 200:
                    return await resp.text()
                log.error(f"Hentai18 HTTP {resp.status} for {url}")
                return None
        except Exception as e:
            log.error(f"Hentai18 aiohttp error ({url}): {e}")
            return None

    async def scrape_manga(self, manga_url: str) -> Optional[Dict[str, Any]]:
        """Single-fetch scrape for Hentai18 metadata, full-res cover, and ascending chapters."""
        slug = self._normalize_slug(manga_url)
        target_url = (
            manga_url.strip()
            if manga_url.strip().startswith(("http://", "https://"))
            else f"{self.BASE_URL}/read-hentai/{slug}"
        )

        raw_html = await self._get_html(target_url)
        if not raw_html:
            return None

        soup = BeautifulSoup(raw_html, "html.parser")

        info = soup.find("div", class_="hx-detail-info")
        h1 = info.find("h1") if info else soup.find("h1")
        title = h1.get_text(strip=True) if h1 else slug.replace("-", " ").title()

        cover_raw = ""
        for sel in (
            ".hx-detail-poster img",
            ".poster img",
            ".summary_image img",
            ".thumb img",
            ".manga-cover img",
            ".cover img",
            "img[itemprop='image']",
        ):
            cover_raw = self._extract_img_url(soup.select_one(sel))
            if cover_raw:
                break

        meta_cover = self._fix_url(
            _extract_meta_content(
                soup,
                {"property": "og:image"},
                {"property": "og:image:secure_url"},
                {"name": "twitter:image"},
            )
        )
        if meta_cover and not any(k in meta_cover.lower() for k in ("logo", "favicon", "icon")):
            official_cover = strip_wp_thumb_suffix(meta_cover) or meta_cover
            cover_raw = cover_raw or meta_cover
        else:
            official_cover = strip_wp_thumb_suffix(cover_raw) or cover_raw

        synopsis = ""
        for sel in (
            "div.hx-synopsis p.hx-synopsis-text",
            "div.hx-synopsis",
            "div.summary__content",
            "div.description-summary",
            "div[itemprop='description']",
            "div.synopsis",
            "p.description",
            "div.entry-content",
        ):
            syn_el = soup.select_one(sel)
            if syn_el:
                synopsis = syn_el.get_text(" ", strip=True)
                if synopsis:
                    break
        if not synopsis:
            synopsis = _extract_meta_content(
                soup,
                {"property": "og:description"},
                {"name": "description"},
                {"name": "twitter:description"},
            )

        status = "Ongoing"
        if info and "completed" in info.get_text(" ", strip=True).lower():
            status = "Completed"

        chapters: List[Dict[str, str]] = []
        seen_ids: set[str] = set()
        ch_container = soup.find("div", id="chapter-list")
        if ch_container:
            for a_tag in ch_container.find_all("a", class_="hx-ep", href=True):
                ch_url = self._fix_url(a_tag["href"])
                if not ch_url:
                    continue
                ch_name = a_tag.get("data-name") or a_tag.get("title") or a_tag.get_text(strip=True)
                ch_num = self._extract_chapter_num(ch_name, ch_url)
                if ch_num is None:
                    continue

                ch_id = ch_url.replace(self.BASE_URL, "").lstrip("/")
                if ch_id in seen_ids:
                    continue
                seen_ids.add(ch_id)

                chapters.append({"id": ch_id, "chapter": ch_num, "url": ch_url})

        chapters.sort(key=lambda c: chapter_sort_key(c["chapter"]))
        latest_chapter = chapters[-1]["chapter"] if chapters else "0"

        raw_genres: List[str] = []
        for sel in (".hx-genres a", ".hx-tags a", ".genres-content a", "a[href*='/genre/']", "a[href*='genre=']"):
            tags = soup.select(sel)
            if tags:
                raw_genres = [t.get_text(" ", strip=True) for t in tags]
                break
        genres = _clean_genres(raw_genres)

        rating = "N/A"
        for sel in (".hx-rating", "[itemprop='ratingValue']", ".rating-prc", ".score"):
            r_el = soup.select_one(sel)
            if r_el:
                candidate = _clean_rating(r_el.get("content") or r_el.get_text(" ", strip=True))
                if candidate != "N/A":
                    rating = candidate
                    break

        return {
            "slug": slug,
            "source": "hentai18",
            "url": target_url,
            "title": title,
            "type": "Manhwa",
            "status": status,
            "synopsis": synopsis,
            "genres": genres,
            "rating": rating,
            "official_cover": official_cover,
            "official_cover_raw": cover_raw,
            "chapters": chapters,
            "chapters_count": str(len(chapters)),
            "latest_chapter": latest_chapter,
        }

    async def get_chapter_images(self, chapter_url_or_id: str) -> List[str]:
        """Extracts ordered chapter page image URLs from img[data-page] or reader fallbacks."""
        raw = (chapter_url_or_id or "").strip()
        target_url = (
            raw
            if raw.startswith(("http://", "https://"))
            else f"{self.BASE_URL}/{raw.lstrip('/')}"
        )

        raw_html = await self._get_html(target_url)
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

    async def scrape_listing_urls(
        self, mode: str = "trending", limit: int = 20
    ) -> List[str]:
        """Fetches Trending or Completed Manhwa URLs from Hentai18 listing pages."""
        mode_key = (mode or "trending").strip().lower()
        if mode_key == "completed":
            candidate_pages = [
                f"{self.BASE_URL}/completed",
                f"{self.BASE_URL}/hentai-list?status=completed",
                f"{self.BASE_URL}/",
            ]
        else:
            candidate_pages = [
                f"{self.BASE_URL}/popular",
                f"{self.BASE_URL}/hentai-list",
                f"{self.BASE_URL}/",
            ]

        urls: List[str] = []
        seen: set[str] = set()

        for page_url in candidate_pages:
            raw_html = await self._get_html(page_url)
            if not raw_html:
                continue
            soup = BeautifulSoup(raw_html, "html.parser")
            for a_tag in soup.select("a[href*='/read-hentai/']"):
                href = self._fix_url(a_tag.get("href"))
                if not href:
                    continue
                parsed = urlparse(href)
                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) != 2 or parts[0].lower() != "read-hentai":
                    continue
                clean_url = f"{self.BASE_URL}/read-hentai/{parts[1]}"
                if clean_url not in seen:
                    seen.add(clean_url)
                    urls.append(clean_url)
                    if len(urls) >= limit:
                        return urls
            if urls:
                break

        return urls


# ==========================================
# ◆ MANHWA18 SCRAPER (AUDITED & HARDENED)
# ==========================================
class Manhwa18Scraper:
    BASE_URL = "https://manhwa18.net"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        "Referer": "https://manhwa18.net/",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def __init__(self) -> None:
        self.timeout = aiohttp.ClientTimeout(total=30)
        self.c_session = None
        self.a_session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self) -> "Manhwa18Scraper":
        if CurlAsyncSession is not None:
            self.c_session = CurlAsyncSession(
                impersonate=IMPERSONATE,
                timeout=30,
                headers=self.HEADERS,
            )
        else:
            self.a_session = aiohttp.ClientSession(headers=self.HEADERS, timeout=self.timeout)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if self.c_session is not None:
            await self.c_session.close()
            self.c_session = None
        if self.a_session and not self.a_session.closed:
            await self.a_session.close()
            self.a_session = None

    def _normalize_slug(self, raw: str) -> str:
        text = str(raw or "").strip().rstrip("/")
        if text.startswith(("http://", "https://")):
            parts = [p for p in urlparse(text).path.split("/") if p]
            if "manga" in parts:
                idx = parts.index("manga")
                if idx + 1 < len(parts):
                    return parts[idx + 1]
            return parts[-1] if parts else text
        if "/" in text:
            parts = [p for p in text.split("/") if p]
            return parts[0] if parts else text
        return text

    def _fix_url(self, url: Optional[str]) -> str:
        if not url or not isinstance(url, str):
            return ""
        cleaned = url.strip()
        if not cleaned or cleaned.startswith("data:") or "blank.gif" in cleaned.lower():
            return ""
        if cleaned.startswith("//"):
            return "https:" + cleaned
        if cleaned.startswith("/"):
            return self.BASE_URL + cleaned
        return cleaned if cleaned.startswith("http") else urljoin(self.BASE_URL + "/", cleaned)

    def _extract_chapter_num(self, name: str, slug: str = "") -> str:
        text = str(name or "")
        match = re.search(r"(?:chapter|ch\.?)\s*[-_]?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if not match and slug:
            match = re.search(r"(?:chapter|ch)[-_]?(\d+(?:\.\d+)?)", str(slug), re.IGNORECASE)
        if not match:
            match = re.search(r"(\d+(?:\.\d+)?)", text)
        if not match:
            return "1"
        try:
            num = float(match.group(1))
        except ValueError:
            return "1"
        if num >= 10000:
            return "1"
        return str(int(num)) if num.is_integer() else str(num)

    async def _get_inertia_props(self, url: str) -> Optional[dict]:
        raw_html: Optional[str] = None
        if self.c_session is not None:
            try:
                res = await self.c_session.get(url, headers=self.HEADERS)
                if res.status_code == 200:
                    raw_html = res.text
                else:
                    log.error(f"Manhwa18 HTTP {res.status_code} for {url}")
                    return None
            except Exception as e:
                log.error(f"Manhwa18 curl_cffi error ({url}): {e}")
                return None
        else:
            if not self.a_session or self.a_session.closed:
                self.a_session = aiohttp.ClientSession(headers=self.HEADERS, timeout=self.timeout)
            try:
                async with self.a_session.get(url, timeout=self.timeout) as resp:
                    if resp.status == 200:
                        raw_html = await resp.text()
                    else:
                        log.error(f"Manhwa18 HTTP {resp.status} for {url}")
                        return None
            except Exception as e:
                log.error(f"Manhwa18 aiohttp error ({url}): {e}")
                return None

        if not raw_html:
            return None
        if _looks_like_cf_challenge(raw_html):
            log.warning(f"Manhwa18 Cloudflare challenge page returned for {url}")
            return None

        try:
            soup = BeautifulSoup(raw_html, "html.parser")
            meta_cover = _extract_meta_content(
                soup,
                {"property": "og:image"},
                {"property": "og:image:secure_url"},
                {"name": "twitter:image"},
            )
            meta_synopsis = _extract_meta_content(
                soup,
                {"property": "og:description"},
                {"name": "description"},
                {"name": "twitter:description"},
            )
            app_div = soup.find("div", id="app")
            if not app_div or not app_div.get("data-page"):
                log.warning(f"Manhwa18 Inertia data-page missing for {url}")
                return None
            props = json.loads(html.unescape(app_div["data-page"])).get("props", {})
            if isinstance(props, dict):
                props["_meta_cover"] = meta_cover
                props["_meta_synopsis"] = meta_synopsis
                dom_img = soup.select_one(
                    ".summary_image img, .poster img, .thumb img, .manga-cover img, img[itemprop='image']"
                )
                if dom_img:
                    for attr in ("data-lazy-src", "data-src", "data-original", "src"):
                        val = self._fix_url(dom_img.get(attr))
                        if val:
                            props["_dom_cover"] = val
                            break
                for sel in (
                    "div.summary__content",
                    "div.description-summary",
                    "div[itemprop='description']",
                    "div.synopsis",
                    "div.entry-content",
                ):
                    el = soup.select_one(sel)
                    if el and el.get_text(" ", strip=True):
                        props["_dom_synopsis"] = el.get_text(" ", strip=True)
                        break
            return props
        except Exception as e:
            log.error(f"Manhwa18 Inertia parse error ({url}): {e}")
            return None

    async def scrape_manga(self, manga_url: str) -> Optional[Dict[str, Any]]:
        """Single-fetch scrape for Manhwa18 Inertia metadata, cover, and ascending chapters."""
        slug = self._normalize_slug(manga_url)
        target_url = (
            manga_url.strip()
            if manga_url.strip().startswith(("http://", "https://"))
            else f"{self.BASE_URL}/manga/{slug}"
        )

        props = await self._get_inertia_props(target_url)
        if not props:
            return None

        manga = props.get("manga") or {}
        title = manga.get("name") or manga.get("title") or slug.replace("-", " ").title()

        raw_cover_candidate = (
            manga.get("cover_url")
            or manga.get("thumb_url")
            or manga.get("coverUrl")
            or manga.get("thumbUrl")
            or manga.get("cover")
            or manga.get("poster")
            or manga.get("thumbnail")
            or manga.get("image")
            or manga.get("avatar")
            or props.get("_dom_cover")
            or props.get("_meta_cover")
            or ""
        )
        cover_raw = self._fix_url(raw_cover_candidate)
        official_cover = strip_wp_thumb_suffix(cover_raw) or cover_raw

        raw_syn = (
            manga.get("pilot")
            or manga.get("description")
            or manga.get("synopsis")
            or manga.get("summary")
            or manga.get("content")
            or manga.get("desc")
            or manga.get("plot")
            or manga.get("intro")
            or props.get("_dom_synopsis")
            or props.get("_meta_synopsis")
            or ""
        )
        synopsis = _clean_text(raw_syn)

        status_val = manga.get("status")
        if str(status_val) == "1":
            status = "Completed"
        elif str(status_val) == "2":
            status = "Ongoing"
        elif isinstance(status_val, str) and status_val.strip():
            status = status_val.strip()
        else:
            status = "Ongoing"

        chapters: List[Dict[str, str]] = []
        seen_ids: set[str] = set()
        for ch in props.get("chapters") or []:
            ch_slug = (ch.get("slug") or "").strip()
            if not ch_slug:
                continue
            ch_id = f"{slug}/{ch_slug}"
            if ch_id in seen_ids:
                continue
            seen_ids.add(ch_id)

            ch_name = ch.get("name") or ""
            ch_num = self._extract_chapter_num(ch_name, ch_slug)
            ch_url = f"{self.BASE_URL}/manga/{slug}/{ch_slug}"
            chapters.append({"id": ch_id, "chapter": ch_num, "url": ch_url})

        chapters.sort(key=lambda c: chapter_sort_key(c["chapter"]))
        latest_chapter = chapters[-1]["chapter"] if chapters else "0"

        raw_genre_objs = manga.get("genres") or props.get("genres") or []
        raw_genres: List[str] = []
        if isinstance(raw_genre_objs, list):
            for g in raw_genre_objs:
                if isinstance(g, dict):
                    name = g.get("name") or g.get("title") or ""
                    if name:
                        raw_genres.append(str(name))
                elif isinstance(g, str) and g.strip():
                    raw_genres.append(g)
        genres = _clean_genres(raw_genres)

        raw_rating = (
            manga.get("rating")
            or manga.get("average_rating")
            or manga.get("rate")
            or manga.get("score")
            or props.get("rating")
        )
        rating = _clean_rating(raw_rating)

        return {
            "slug": slug,
            "source": "manhwa18",
            "url": target_url,
            "title": title,
            "type": "Manhwa",
            "status": status,
            "synopsis": synopsis,
            "genres": genres,
            "rating": rating,
            "official_cover": official_cover,
            "official_cover_raw": cover_raw,
            "chapters": chapters,
            "chapters_count": str(len(chapters)),
            "latest_chapter": latest_chapter,
        }

    async def get_chapter_images(self, chapter_url_or_id: str) -> List[str]:
        """Extracts ordered chapter page image URLs from Inertia props or HTML fallback."""
        raw = (chapter_url_or_id or "").strip()
        target_url = (
            raw
            if raw.startswith(("http://", "https://"))
            else f"{self.BASE_URL}/manga/{raw.lstrip('/')}"
        )

        ch_props = await self._get_inertia_props(target_url)
        if not ch_props:
            return []

        pages: List[str] = []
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
                    img.get("data-lazy-src")
                    or img.get("data-src")
                    or img.get("data-original")
                    or img.get("src")
                )
                if clean:
                    pages.append(clean)

        return list(dict.fromkeys(pages))

    async def _fetch_raw_html(self, url: str) -> Optional[str]:
        """Fetches raw HTML for listing fallback when Inertia props structure varies."""
        if self.c_session is not None:
            try:
                res = await self.c_session.get(url, headers=self.HEADERS)
                if res.status_code == 200 and not _looks_like_cf_challenge(res.text):
                    return res.text
            except Exception as e:
                log.warning(f"Manhwa18 raw curl_cffi error ({url}): {e}")
            return None

        if not self.a_session or self.a_session.closed:
            self.a_session = aiohttp.ClientSession(headers=self.HEADERS, timeout=self.timeout)
        try:
            async with self.a_session.get(url, timeout=self.timeout) as resp:
                if resp.status == 200:
                    body = await resp.text()
                    if not _looks_like_cf_challenge(body):
                        return body
        except Exception as e:
            log.warning(f"Manhwa18 raw aiohttp error ({url}): {e}")
        return None

    async def scrape_listing_urls(
        self, mode: str = "trending", limit: int = 20
    ) -> List[str]:
        """Fetches Trending or Completed Manhwa URLs from Manhwa18 (Inertia + DOM fallback)."""
        mode_key = (mode or "trending").strip().lower()
        if mode_key == "completed":
            candidate_pages = [
                f"{self.BASE_URL}/manga-list?status=1&sort=views",
                f"{self.BASE_URL}/manga-list?status=1",
                f"{self.BASE_URL}/manga-list",
            ]
        else:
            candidate_pages = [
                f"{self.BASE_URL}/manga-list?sort=views",
                f"{self.BASE_URL}/manga-list?sort=latest",
                f"{self.BASE_URL}/manga-list",
                f"{self.BASE_URL}/",
            ]

        urls: List[str] = []
        seen: set[str] = set()

        for page_url in candidate_pages:
            raw_html = await self._fetch_raw_html(page_url)
            if not raw_html:
                continue

            soup = BeautifulSoup(raw_html, "html.parser")

            # 1. Try Inertia JSON props first
            app_div = soup.find("div", id="app")
            if app_div and app_div.get("data-page"):
                try:
                    props = json.loads(html.unescape(app_div["data-page"])).get("props", {})
                    if isinstance(props, dict):
                        raw_items: List[Any] = []
                        for key in ("mangas", "popularMangas", "latestMangas", "items", "list", "data"):
                            val = props.get(key)
                            if isinstance(val, list) and val:
                                raw_items = val
                                break
                            if isinstance(val, dict) and isinstance(val.get("data"), list) and val["data"]:
                                raw_items = val["data"]
                                break

                        for item in raw_items:
                            if not isinstance(item, dict):
                                continue
                            slug = (item.get("slug") or "").strip().strip("/")
                            if not slug:
                                continue
                            clean_url = f"{self.BASE_URL}/manga/{slug}"
                            if clean_url not in seen:
                                seen.add(clean_url)
                                urls.append(clean_url)
                                if len(urls) >= limit:
                                    return urls
                except Exception as e:
                    log.warning(f"Manhwa18 listing Inertia parse error ({page_url}): {e}")

            # 2. DOM fallback if Inertia props yielded nothing
            if not urls:
                for a_tag in soup.select("a[href*='/manga/']"):
                    href = self._fix_url(a_tag.get("href"))
                    if not href:
                        continue
                    parsed = urlparse(href)
                    parts = [p for p in parsed.path.split("/") if p]
                    if len(parts) != 2 or parts[0].lower() != "manga":
                        continue
                    clean_url = f"{self.BASE_URL}/manga/{parts[1]}"
                    if clean_url not in seen:
                        seen.add(clean_url)
                        urls.append(clean_url)
                        if len(urls) >= limit:
                            return urls

            if urls:
                break

        return urls


# ==========================================
# ◆ UNIFIED SCRAPER ROUTER
# ==========================================
SCRAPER_REGISTRY = {
    "hentai20": Hentai20Scraper,
    "hentai18": Hentai18Scraper,
    "manhwa18": Manhwa18Scraper,
}


async def scrape_manga_url(url: str) -> Dict[str, Any]:
    """Top-level entry point to scrape any registered Manhwa site URL."""
    source = detect_source(url)
    if not source or source not in SCRAPER_REGISTRY:
        supported = ", ".join(SCRAPER_REGISTRY.keys())
        return {
            "ok": False,
            "error": f"Unsupported URL. Registered sites: {supported}",
        }

    scraper_cls = SCRAPER_REGISTRY[source]
    try:
        async with scraper_cls() as scraper:
            data = await scraper.scrape_manga(url)
            if not data:
                return {"ok": False, "error": f"Failed to fetch manga page from {source}."}
            if not data.get("official_cover") or not data.get("synopsis"):
                log.warning(
                    f"Partial metadata from {source} for {url} | "
                    f"cover={bool(data.get('official_cover'))} | synopsis={bool(data.get('synopsis'))}"
                )
            return {"ok": True, **data}
    except Exception as e:
        log.error(f"scrape_manga_url error ({url}): {e}", exc_info=True)
        return {"ok": False, "error": f"Scraper error: {e}"}


async def scrape_chapter_images(source: str, chapter_url: str) -> List[str]:
    """Top-level entry point to fetch ordered image URLs for a single chapter."""
    scraper_cls = SCRAPER_REGISTRY.get(source)
    if not scraper_cls:
        return []
    try:
        async with scraper_cls() as scraper:
            return await scraper.get_chapter_images(chapter_url)
    except Exception as e:
        log.error(f"scrape_chapter_images error ({chapter_url}): {e}", exc_info=True)
        return []


async def scrape_listing_urls(
    source: str, mode: str = "trending", limit: int = 20
) -> List[str]:
    """Top-level entry point to fetch Trending or Completed listing URLs for Smart Scout."""
    scraper_cls = SCRAPER_REGISTRY.get(source)
    if not scraper_cls or not hasattr(scraper_cls, "scrape_listing_urls"):
        return []
    try:
        async with scraper_cls() as scraper:
            return await scraper.scrape_listing_urls(mode=mode, limit=limit)
    except Exception as e:
        log.error(f"scrape_listing_urls error ({source}/{mode}): {e}", exc_info=True)
        return []
