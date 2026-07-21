# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import logging
import asyncio
import aiohttp
import re
import hashlib
from typing import List, Dict, Optional
from urllib.parse import urljoin, quote
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

class WebCentralAPI:
    def __init__(self, Config):
        self.Config = Config
        self.base_url = "https://weebcentral.com"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
            "Referer": "https://weebcentral.com/"
        }

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass

    async def get_latest_chapters(self, limit: int = 50) -> List[Dict]:
        """Scrape latest updates from WebCentral Homepage"""
        chapters = []
        urls = [self.base_url]
        
        async with aiohttp.ClientSession(headers=self.headers) as session:
            for url in urls:
                try:
                    async with session.get(url, timeout=30) as resp:
                        if resp.status != 200: continue
                        html = await resp.text()
                        soup = BeautifulSoup(html, "html.parser")
                        
                        links = soup.find_all("a", href=re.compile(r"/chapters/"))
                        seen_ids = set()
                        
                        for a in links:
                            href = a.get("href")
                            full_url = urljoin(self.base_url, href)
                            text_content = a.get_text(separator=" ", strip=True)
                            
                            m = re.search(r"(.+?)\s+(?:Episode|Chapter)\s+(\d+(?:\.\d+)?)", text_content, re.I)
                            
                            if m:
                                manga_title = m.group(1).strip()
                                chap_num = m.group(2)
                                full_title = f"{manga_title} - Chapter {chap_num}"
                            else:
                                manga_title = text_content[:50]
                                chap_num = "0"
                                full_title = text_content
                            
                            chap_id_hash = hashlib.md5(full_url.encode()).hexdigest()
                            
                            if chap_id_hash not in seen_ids:
                                seen_ids.add(chap_id_hash)
                                chapters.append({
                                    'id': chap_id_hash,
                                    'manga_id': chap_id_hash,
                                    'manga_title': manga_title,
                                    'chapter': chap_num,
                                    'title': full_title,
                                    'group': "WebCentral",
                                    'url': full_url
                                })
                                
                                if len(chapters) >= limit:
                                    break
                                
                except Exception as e:
                    logger.error(f"WebCentral check failed: {e}")
                    
        return chapters

    async def get_manga_info(self, manga_id: str) -> Optional[Dict]:
        """Fetch manga info via chapter URL reference"""
        try:
            async with aiohttp.ClientSession(headers=self.headers) as session:
                async with session.get(manga_id, timeout=30) as resp:
                    if resp.status != 200: return {'id': manga_id, 'title': 'Unknown', 'cover_url': None}
                    html = await resp.text()
                    soup = BeautifulSoup(html, "html.parser")
                    
                    series_link = soup.find("a", href=re.compile(r"/series/"))
                    title = "Unknown"
                    if series_link:
                         title = series_link.get_text(strip=True)
                    
                    cover_url = None
                    og_img = soup.find("meta", property="og:image")
                    if og_img:
                        cover_url = og_img.get("content")
                    
                    return {'id': manga_id, 'title': title, 'cover_url': cover_url}
        except Exception as e:
            logger.error(f"WebCentral get_manga_info failed: {e}")
            return None

    async def get_chapter_images(self, chapter_url: str) -> Optional[List[str]]:
        """Scrape images from a chapter URL using internal HTMX components"""
        images = []
        async with aiohttp.ClientSession(headers=self.headers) as session:
             try:
                async with session.get(chapter_url, timeout=30) as resp:
                    if resp.status != 200: return None
                    await resp.text()

                base_chap_url = chapter_url.rstrip('/')
                api_url = f"{base_chap_url}/images?is_prev=False&current_page=1&reading_style=long_strip"
                
                api_headers = self.headers.copy()
                api_headers.update({
                    "HX-Request": "True",
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": chapter_url
                })
                
                async with session.get(api_url, headers=api_headers, timeout=30) as resp:
                    if resp.status != 200: 
                        logger.error(f"WebCentral API failed: {resp.status}")
                        return None
                    html = await resp.text()
                    soup = BeautifulSoup(html, "html.parser")
                    
                    imgs = soup.find_all("img")
                    for img in imgs:
                        src = img.get("src") or img.get("data-src")
                        if not src: continue
                        
                        if any(x in src.lower() for x in ["logo", "avatar", "icon", "banner", "loader", "broken_image"]):
                            continue
                            
                        full_src = urljoin(self.base_url, src)
                        if full_src not in images:
                            images.append(full_src)
                            
             except Exception as e:
                 logger.error(f"WebCentral DL failed: {e}")
                 return None
        return images
    
    async def search_manga(self, query: str, limit: int = 10) -> List[Dict]:
        """
        Search manga on weebcentral.com

        --- IMPLEMENTED (checked against real site HTML on 2026-07-18) ---
        This was a hardcoded empty stub before ("return []" with no real
        request). WebCentral's search page (https://weebcentral.com/search)
        loads its results client-side via an HTMX GET request to
        "/search/data" with query params matching the search form's field
        names (confirmed from the live page's <form> and its
        `name="text"` search input).

        Real result HTML shape (confirmed from a live "/search/data" response):
            <article class="bg-base-300 flex gap-4 p-4">
                <section>
                    <a href="https://weebcentral.com/series/{ID}/{Slug}">
                        <img src="....../normal/{ID}.webp">
                    </a>
                </section>
                <section>
                    <span class="tooltip tooltip-bottom" data-tip="{Manga Title}">
                        <a href="https://weebcentral.com/series/{ID}/{Slug}"
                           class="line-clamp-1 link link-hover">{Manga Title}</a>
                    </span>
                    ...
                </section>
            </article>

        The manga link + title both live in the `span.tooltip a` element,
        and its `data-tip` attribute is a clean, already-unescaped copy of
        the title (used as a fallback in case the inner text is ever empty).
        The cover image is the first <img> in the article.
        """
        results = []
        # WebCentral's search results are server-rendered HTML fetched via
        # this HTMX endpoint - same params as the on-page <form>.
        search_url = f"{self.base_url}/search/data"
        params = {
            "text": query,
            "sort": "Best Match",
            "order": "Descending",
            "official": "Any",
            "anime": "Any",
            "adult": "Any",
            "display_mode": "Full Display",
        }

        async with aiohttp.ClientSession(headers=self.headers) as session:
            try:
                async with session.get(search_url, params=params, timeout=30) as resp:
                    if resp.status != 200:
                        logger.error(f"WebCentral search HTTP {resp.status} for {search_url}")
                        return []
                    html = await resp.text()
                    soup = BeautifulSoup(html, "html.parser")

                    articles = soup.find_all("article", class_="bg-base-300")[:limit]

                    for article in articles:
                        # Title + link live together inside span.tooltip > a
                        name_tag = article.select_one("span.tooltip a")
                        if not name_tag:
                            continue

                        href = name_tag.get("href")
                        if not href:
                            continue

                        # Prefer the data-tip attribute (clean title), fall
                        # back to the link's own text if data-tip is missing.
                        title = name_tag.get("data-tip") or name_tag.get_text(strip=True)
                        if not title:
                            continue

                        img_tag = article.find("img")
                        cover = None
                        if img_tag:
                            cover = img_tag.get("src") or img_tag.get("data-src")
                            if cover:
                                cover = urljoin(self.base_url, cover)

                        results.append({
                            'id': urljoin(self.base_url, href),
                            'title': title,
                            'description': f"WebCentral: {title}",
                            'cover_url': cover
                        })
            except Exception as e:
                logger.error(f"WebCentral search failed: {e}")

        return results
        
    async def get_manga_chapters(self, manga_id: str, limit: int = 20, offset: int = 0, languages: list = ['en']) -> List[Dict]:
        """
        Fetch the chapter list for a manga from its series page.

        --- IMPLEMENTED & VERIFIED (checked against real site HTML on 2026-07-18) ---
        WebCentral's series page loads its chapter list via HTMX at
        "{series_url}/full-chapter-list" - confirmed directly from the
        "Show All Chapters" button on a live series page:
            <button hx-get="https://weebcentral.com/series/{ID}/full-chapter-list"
                    hx-target="#chapter-list">Show All Chapters</button>

        Real chapter row HTML shape (confirmed from a live series page):
            <a href="https://weebcentral.com/chapters/{CHAPTER_ID}" ...>
                <span class="me-2">...icon svg...</span>
                <span class="grow flex items-center gap-2">
                    <span class="">Chapter 200</span>
                    <span ... x-show="last_read_chapter === '...'">Last Read</span>
                    <span x-show="new_chapter">...new badge svg...</span>
                </span>
                <time datetime="...">...</time>
            </a>

        Important: the clean "Chapter N" text lives in the FIRST child
        <span> inside span.grow - not in the <a> tag's full text, which can
        also pick up "Last Read" / date text mixed in. Reading only that
        first span avoids polluting the chapter number regex with that
        extra text.
        """
        chapters = []
        async with aiohttp.ClientSession(headers=self.headers) as session:
            try:
                chapter_list_url = f"{manga_id.rstrip('/')}/full-chapter-list"
                api_headers = self.headers.copy()
                api_headers.update({
                    "HX-Request": "True",
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": manga_id
                })

                async with session.get(chapter_list_url, headers=api_headers, timeout=30) as resp:
                    if resp.status != 200:
                        logger.error(f"WebCentral chapter list HTTP {resp.status} for {chapter_list_url}")
                        return []
                    html = await resp.text()
                    soup = BeautifulSoup(html, "html.parser")

                    chapter_as = soup.find_all("a", href=re.compile(r"/chapters/"))

                    for a in chapter_as:
                        href = a.get("href")
                        if not href:
                            continue
                        full_url = urljoin(self.base_url, href)

                        # The clean chapter label lives in the first <span>
                        # inside span.grow - grab that specifically instead
                        # of the whole <a> text (which also contains
                        # "Last Read" / timestamp text on some rows).
                        label_span = a.select_one("span.grow > span")
                        text_content = label_span.get_text(strip=True) if label_span else a.get_text(separator=" ", strip=True)

                        num_match = re.search(r"Chapter\s+(\d+(?:\.\d+)?)", text_content, re.I)
                        chapter_num = num_match.group(1) if num_match else "0"

                        chapters.append({
                            'id': hashlib.md5(full_url.encode()).hexdigest(),
                            'chapter': chapter_num,
                            'title': text_content,
                            'url': full_url,
                        })

            except Exception as e:
                logger.error(f"WebCentral get_manga_chapters failed: {e}")
                return []

        # Sort newest-first (highest chapter number first), then paginate
        # using the offset/limit the caller asked for.
        def _sort_key(ch):
            try:
                return float(ch['chapter'])
            except (TypeError, ValueError):
                return 0.0

        chapters.sort(key=_sort_key, reverse=True)
        return chapters[offset:offset + limit]

    async def get_chapter_info(self, chapter_id: str) -> Optional[Dict]:
        """Fetch structural chapter data metadata"""
        try:
             async with aiohttp.ClientSession(headers=self.headers) as session:
                async with session.get(chapter_id, timeout=30) as resp:
                    if resp.status != 200: return {'id': chapter_id, 'chapter': '0', 'title': 'Unknown', 'manga_title': 'WebCentral', 'manga_id': chapter_id}
                    html = await resp.text()
                    soup = BeautifulSoup(html, "html.parser")
                    
                    manga_title = "Unknown"
                    series_link = soup.find("a", href=re.compile(r"/series/"))
                    if series_link:
                         manga_title = series_link.get_text(strip=True)
                    
                    chapter_num = "0"
                    selected_option = soup.find("option", selected=True)
                    if selected_option:
                        txt = selected_option.get_text(strip=True)
                        match = re.search(r"Chapter\s+(\d+(?:\.\d+)?)", txt, re.I)
                        if match: chapter_num = match.group(1)
                    
                    if chapter_num == "0":
                         page_title = soup.title.string if soup.title else ""
                         match = re.search(r"Chapter\s+(\d+(?:\.\d+)?)", page_title, re.I)
                         if match: chapter_num = match.group(1)

                    return {
                        'id': hashlib.md5(chapter_id.encode()).hexdigest(),
                        'chapter': chapter_num,
                        'title': '',
                        'manga_title': manga_title,
                        'manga_id': series_link['href'] if series_link else chapter_id
                    }
        except Exception as e:
            logger.error(f"WebCentral get_chapter_info failed: {e}")
            return None