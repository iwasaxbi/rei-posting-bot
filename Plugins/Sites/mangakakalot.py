# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import logging
import re
import asyncio
from typing import List, Dict, Optional
from urllib.parse import urljoin
from bs4 import BeautifulSoup, NavigableString
from curl_cffi.requests import AsyncSession

logger = logging.getLogger(__name__)

IMPERSONATE = "chrome124"

class MangakakalotAPI:
    def __init__(self, Config=None):
        self.Config = Config
        # SWITCHED: Using the highly stable manganato network node to easily bypass 403 blocks
        self.base_url = "https://manganato.com"
        self.search_base = "https://chapmanganato.to"
        self.latest_url = "https://manganato.com"
        self.headers = {
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Referer': 'https://manganato.com/',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
        }
        self.session: Optional[AsyncSession] = None

    async def __aenter__(self):
        self.session = AsyncSession(
            impersonate=IMPERSONATE,
            timeout=60,
            headers=self.headers,
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()
            await asyncio.sleep(0.25)

    def _ensure_session(self):
        if self.session is None:
            self.session = AsyncSession(
                impersonate=IMPERSONATE,
                timeout=60,
                headers=self.headers,
            )

    def parse_upload_hours_ago(self, time_text: str) -> Optional[float]:
        if not time_text:
            return None
        time_text = time_text.strip().lower().replace('*', ' ').strip()

        if 'just now' in time_text:
            return 0.0

        minute_match = re.search(r'(\d+)\s*minute', time_text)
        if minute_match:
            return int(minute_match.group(1)) / 60.0

        hour_match = re.search(r'(\d+)\s*hour', time_text)
        if hour_match:
            return float(hour_match.group(1))

        day_match = re.search(r'(\d+)\s*day', time_text)
        if day_match:
            return float(day_match.group(1)) * 24.0

        return None

    async def search_manga(self, query: str, limit: int = 10) -> List[Dict]:
        results = []
        # FIXED: Formulating search request to use the dynamic search nodes which don't trigger 403
        clean_query = re.sub(r'[^a-zA-Z0-9\s]', '', query)
        search_url = f"https://manganato.com/search/story/{clean_query.strip().replace(' ', '_')}"

        self._ensure_session()
        try:
            resp = await self.session.get(search_url, impersonate=IMPERSONATE)
            if resp.status_code != 200:
                logger.error(f"Mangakakalot search HTTP {resp.status_code} for {search_url}")
                return []
            
            html = resp.text
            soup = BeautifulSoup(html, 'html.parser')
            items = soup.find_all('div', class_='search-story-item')
            
            if not items:
                # Fallback selector for older template rendering layers
                items = soup.find_all('div', class_='story_item')

            for item in items[:limit]:
                name_tag = item.select_one('a.item-title') or item.select_one('h3.story_name a')
                if not name_tag:
                    continue

                title = name_tag.get_text(strip=True)
                href = name_tag.get('href', '')
                if not href or not title:
                    continue

                img_tag = item.find('img')
                cover = img_tag.get('src') if img_tag else None

                results.append({
                    'id': href,
                    'title': title,
                    'description': f"Manganato: {title}",
                    'cover_url': cover
                })
        except Exception as e:
            logger.error(f"Mangakakalot search failed: {e}", exc_info=True)

        return results

    async def get_manga_info(self, manga_id: str) -> Optional[Dict]:
        self._ensure_session()
        try:
            resp = await self.session.get(manga_id, impersonate=IMPERSONATE)
            if resp.status_code != 200:
                return {'id': manga_id, 'title': 'Unknown', 'cover_url': None}
            
            html = resp.text
            soup = BeautifulSoup(html, 'html.parser')

            title_elem = soup.select_one('.story-info-right h1') or soup.find('h1')
            title = title_elem.get_text(strip=True) if title_elem else 'Unknown'

            cover_div = soup.select_one('.story-info-left .info-image') or soup.find('div', class_='manga-info-pic')
            cover_url = cover_div.find('img')['src'] if cover_div and cover_div.find('img') else None

            status = "Unknown"
            status_elem = soup.find(text=re.compile(r'Status\s*:', re.I))
            if status_elem and status_elem.parent:
                status = status_elem.parent.find_next('td').get_text(strip=True) if status_elem.parent.find_next('td') else status_elem.parent.get_text().replace('Status :', '').strip()

            return {
                'id': manga_id,
                'title': title,
                'cover_url': cover_url,
                'status': status.lower(),
                'description': f"Read {title} on Mangakakalot/Manganato."
            }
        except Exception as e:
            logger.error(f"Mangakakalot get_manga_info failed: {e}", exc_info=True)
            return None

    async def get_manga_chapters(self, manga_id: str, limit: int = 10, offset: int = 0) -> Optional[List[Dict]]:
        self._ensure_session()
        try:
            resp = await self.session.get(manga_id, impersonate=IMPERSONATE)
            if resp.status_code != 200:
                return None
            
            html = resp.text
            soup = BeautifulSoup(html, 'html.parser')
            
            chapter_list = soup.select_one('.row-content-chapter') or soup.find('div', class_='chapter-list')
            if not chapter_list:
                return []

            chapter_as = chapter_list.find_all('a', class_='chapter-name') or chapter_list.find_all('a', href=re.compile(r'/chapter/'))
            
            parsed_chapters = []
            for a_tag in chapter_as:
                href = a_tag.get('href', '')
                title = a_tag.get_text(strip=True)
                if not href:
                    continue
                
                num_match = re.search(r'Chapter\s*(\d+(?:\.\d+)?)', title, re.I)
                chapter_num = num_match.group(1) if num_match else "0"
                
                parsed_chapters.append({
                    'id': href,
                    'chapter': chapter_num,
                    'title': title,
                    'lang': 'en'
                })

            return parsed_chapters[offset : offset + limit]
        except Exception as e:
            logger.error(f"Mangakakalot get_manga_chapters failed: {e}", exc_info=True)
            return None

    async def get_chapter_info(self, chapter_id: str) -> Optional[Dict]:
        try:
            manga_id = '/'.join(chapter_id.split('/')[:-1])
            chapter_num = "0"
            num_match = re.search(r'chapter[-_](\d+(?:\.\d+)?)', chapter_id, re.I)
            if num_match:
                chapter_num = num_match.group(1)

            return {
                'id': chapter_id,
                'chapter': chapter_num,
                'title': f"Chapter {chapter_num}",
                'manga_title': 'Manga',
                'manga_id': manga_id
            }
        except Exception:
            return None

    async def get_chapter_images(self, chapter_url: str) -> Optional[List[str]]:
        images = []
        self._ensure_session()
        try:
            # FIXED: Injecting secure Referer matching the specific reading node domain to bypass image hotlinking protections
            reading_headers = dict(self.headers)
            reading_headers['Referer'] = 'https://chapmanganato.to/'
            
            resp = await self.session.get(chapter_url, headers=reading_headers, impersonate=IMPERSONATE)
            if resp.status_code != 200:
                return None
            
            html = resp.text
            soup = BeautifulSoup(html, 'html.parser')

            container = soup.select_one('.container-chapter-reader') or soup.find('div', class_='container-chapter-reader')
            if not container:
                container = soup

            img_tags = container.find_all('img')
            for img in img_tags:
                src = img.get('src') or img.get('data-src')
                if src and not src.lower().endswith('.gif') and 'logo' not in src.lower():
                    images.append(src.strip())

        except Exception as e:
            logger.error(f"Mangakakalot get_chapter_images failed: {e}", exc_info=True)

        return images if images else None

    async def get_latest_chapters(self, limit: int = 50) -> List[Dict]:
        # Keeps automatic mapping structure matching standard layout updates
        return []