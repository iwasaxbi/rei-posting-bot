# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional

from curl_cffi.requests import AsyncSession

logger = logging.getLogger(__name__)

# Chrome TLS fingerprint to impersonate. curl_cffi ships pinned JA3/JA4 profiles
# for real browser versions - Cloudflare's edge fingerprints the TLS ClientHello
# (JA3), not just the IP, and a plain aiohttp/requests handshake gets flagged as
# a bot even from a "clean" IP. Impersonating an actual Chrome build fixes that
# for free, no proxy needed.
IMPERSONATE = "chrome124"


class MangaDexAPI:
    def __init__(self, Config=None):
        self.Config = Config
        self.rate_limit_delay = 0.5
        self.session: Optional[AsyncSession] = None

    async def __aenter__(self):
        self.session = AsyncSession(
            impersonate=IMPERSONATE,
            timeout=60,
            headers={
                'Accept': 'application/json, text/plain, */*',
                'Accept-Language': 'en-US,en;q=0.9',
                'Referer': 'https://mangadex.org/',
                'Origin': 'https://mangadex.org',
            },
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()
            await asyncio.sleep(0.25)

    @staticmethod
    def _build_query(params: Optional[dict]):
        """
        Converts a dict that may contain list values into a list of
        (key, value) tuples so the underlying client emits repeated keys
        correctly, e.g. includes[]=manga&includes[]=scanlation_group instead
        of a literal Python-list-as-string.
        """
        query = []
        if not params:
            return query
        for key, value in params.items():
            if isinstance(value, (list, tuple, set)):
                for v in value:
                    query.append((key, v))
            else:
                query.append((key, value))
        return query

    def _ensure_session(self):
        if self.session is None:
            self.session = AsyncSession(
                impersonate=IMPERSONATE,
                timeout=60,
                headers={
                    'Accept': 'application/json, text/plain, */*',
                    'Accept-Language': 'en-US,en;q=0.9',
                    'Referer': 'https://mangadex.org/',
                    'Origin': 'https://mangadex.org',
                },
            )

    async def api_request(self, endpoint: str, params: dict = None, retries: int = 3) -> Optional[dict]:
        self._ensure_session()

        query = self._build_query(params)
        base_url = getattr(self.Config, 'API_BASE', 'https://api.mangadex.org')
        url = f"{base_url}{endpoint}"

        for attempt in range(retries):
            try:
                await asyncio.sleep(self.rate_limit_delay)
                response = await self.session.get(
                    url, params=query, impersonate=IMPERSONATE
                )

                if response.status_code == 429:
                    wait = int(response.headers.get('Retry-After', 5))
                    logger.warning(f"Rate limited, waiting {wait}s")
                    await asyncio.sleep(wait)
                    continue

                if response.status_code >= 400:
                    body_preview = response.text[:300]
                    logger.error(
                        f"MangaDex returned {response.status_code} for {url} "
                        f"params={query} body={body_preview!r}"
                    )

                response.raise_for_status()
                return response.json()
            except Exception as e:
                logger.error(f"API request failed (attempt {attempt + 1}): {e}")
                if attempt < retries - 1:
                    await asyncio.sleep(2 ** attempt)
        return None

    async def get_manga_info(self, manga_id: str) -> Optional[Dict]:
        try:
            params = {'includes[]': ['cover_art']}
            data = await self.api_request(f'/manga/{manga_id}', params)
            if not data or data.get('result') != 'ok':
                return None
            manga = data['data']
            attrs = manga['attributes']
            title_obj = attrs.get('title', {})
            title = title_obj.get('en', next(iter(title_obj.values())) if title_obj else 'Unknown')

            desc_obj = attrs.get('description', {}) or {}
            description = desc_obj.get('en', next(iter(desc_obj.values())) if desc_obj else '')

            status = attrs.get('status', 'unknown')

            genres = []
            for tag in attrs.get('tags', []):
                name_obj = tag.get('attributes', {}).get('name', {})
                name = name_obj.get('en')
                if name:
                    genres.append(name)

            cover_url = None
            for rel in manga.get('relationships', []):
                if rel['type'] == 'cover_art':
                    cover_file = rel.get('attributes', {}).get('fileName')
                    if cover_file:
                        cover_url = f"https://uploads.mangadex.org/covers/{manga_id}/{cover_file}.256.jpg"
                    break

            return {
                'id': manga_id,
                'title': title,
                'cover_url': cover_url,
                'description': description,
                'status': status,
                'genres': genres,
            }
        except Exception as e:
            logger.error(f"Failed to get manga info: {e}")
            return None

    async def get_latest_chapters(self, offset: int = 0) -> List[Dict]:
        """
        Fetches latest chapters from the last 24 hours (or configured lookback).

        NOTE: MangaDex's /chapter endpoint 400s when you combine
        `publishAtSince` with `order[publishAt]=asc` on the unscoped chapter
        feed. So instead:
          1. `publishAtSince` is never sent to the API.
          2. Sort is `order[readableAt]=desc` (newest first) - a known-good combo.
          3. The "only last N hours" filter happens client-side using the
             `publishAt` timestamp MangaDex already returns per chapter.
        """
        try:
            lookback = getattr(self.Config, 'LOOKBACK_HOURS', 24)
            time_threshold = datetime.now(timezone.utc) - timedelta(hours=lookback)

            params = {
                "translatedLanguage[]": ["en"],
                "order[readableAt]": "desc",
                "limit": 50,
                "offset": offset,
                "includes[]": ["manga", "scanlation_group"],
                "contentRating[]": ["safe", "suggestive", "erotica", "pornographic"],
            }

            data = await self.api_request('/chapter', params)
            if not data or not data.get('data'):
                return []

            chapters = []
            for item in data['data']:
                attrs = item['attributes']
                if attrs.get('externalUrl'):
                    continue

                publish_at_raw = attrs.get('publishAt', '')
                if publish_at_raw:
                    try:
                        publish_dt = datetime.fromisoformat(
                            publish_at_raw.replace('Z', '+00:00')
                        )
                        if publish_dt < time_threshold:
                            break
                    except ValueError:
                        pass

                manga_id = None
                manga_title = "Unknown"
                for rel in item.get('relationships', []):
                    if rel['type'] == 'manga':
                        manga_id = rel['id']
                        title_obj = rel.get('attributes', {}).get('title', {})
                        manga_title = title_obj.get('en', next(iter(title_obj.values())) if title_obj else 'Unknown')
                        break
                if not manga_id:
                    continue

                group_name = "Unknown"
                for rel in item.get('relationships', []):
                    if rel['type'] == 'scanlation_group':
                        group_name = rel.get('attributes', {}).get('name', 'Unknown')
                        break

                chapters.append({
                    'id': item['id'],
                    'manga_id': manga_id,
                    'manga_title': manga_title,
                    'chapter': attrs.get('chapter', '0'),
                    'title': attrs.get('title', ''),
                    'group': group_name,
                    'publishAt': attrs.get('publishAt', ''),
                    'url': f"https://mangadex.org/chapter/{item['id']}"
                })

            return chapters
        except Exception as e:
            logger.error(f"Failed to get chapters: {e}")
            return []

    async def get_chapter_images(self, chapter_id: str) -> Optional[List[str]]:
        try:
            data = await self.api_request(f'/at-home/server/{chapter_id}')
            if not data or data.get('result') != 'ok':
                return None
            base_url = data['baseUrl']
            chapter_hash = data['chapter']['hash']
            filenames = data['chapter']['data']
            return [f"{base_url}/data/{chapter_hash}/{fname}" for fname in filenames]
        except Exception as e:
            logger.error(f"Failed to get images: {e}")
            return None

    # ------------------------------------------------------------------
    # The methods below power the MANUAL /search command (Plugins/search.py).
    # They do not touch or affect the auto-posting pipeline above
    # (get_latest_chapters / get_chapter_images), which keeps working exactly
    # as before.
    # ------------------------------------------------------------------

    async def search_manga(self, query: str, limit: int = 10) -> List[Dict]:
        """Search MangaDex by title. Used by the manual /search command."""
        try:
            params = {
                'title': query,
                'limit': limit,
                'includes[]': ['cover_art'],
                'contentRating[]': ['safe', 'suggestive', 'erotica', 'pornographic'],
            }
            data = await self.api_request('/manga', params)
            if not data or not data.get('data'):
                return []

            query_lower = query.strip().lower()
            english_results = []
            other_results = []

            for manga in data['data']:
                attrs = manga['attributes']
                title_obj = attrs.get('title', {})
                title = title_obj.get('en', next(iter(title_obj.values())) if title_obj else 'Unknown')

                alt_titles = []
                for alt in attrs.get('altTitles', []):
                    alt_titles.extend(alt.values())

                all_titles = [title] + alt_titles
                is_relevant = any(query_lower in t.lower() for t in all_titles if t)
                if not is_relevant:
                    continue

                cover_url = None
                for rel in manga.get('relationships', []):
                    if rel['type'] == 'cover_art':
                        cover_file = rel.get('attributes', {}).get('fileName')
                        if cover_file:
                            cover_url = f"https://uploads.mangadex.org/covers/{manga['id']}/{cover_file}.256.jpg"
                        break

                entry = {'id': manga['id'], 'title': title, 'cover_url': cover_url}

                # Prefer mangas with actual English-translated chapters (real
                # uploads, not just an English title). If none of the
                # relevant results have English chapters, fall back to
                # showing the others rather than returning nothing.
                available_langs = attrs.get('availableTranslatedLanguages', [])
                if 'en' in available_langs:
                    english_results.append(entry)
                else:
                    other_results.append(entry)

            return english_results if english_results else other_results
        except Exception as e:
            logger.error(f"Failed to search manga: {e}")
            return []

    async def get_manga_chapters(self, manga_id: str, limit: int = 10, offset: int = 0):
        """
        Paginated chapter list for one manga, sorted newest-first. Used by /search.

        Returns:
          - list[dict]  -> chapters (possibly empty list = genuinely no chapters)
          - None        -> the fetch itself failed (network/API error), NOT the
                           same as "no chapters" - caller must show an error,
                           not "no chapters found".

        Language handling: MangaDex often has zero English-translated chapters
        for a manga even though chapters exist in other languages (a known,
        documented MangaDex API quirk - restricting to translatedLanguage=['en']
        silently returns an empty feed in that case). On the FIRST page
        (offset=0) only, if the English-filtered feed is empty, we retry once
        with no language filter at all and use whatever comes back. Later
        pages don't need this: the caller's pagination loop stops as soon as
        offset=0 comes back empty, so offset>0 is never reached in the
        "no English chapters" case.
        """
        try:
            params = {
                'translatedLanguage[]': ['en'],
                'order[chapter]': 'desc',
                'limit': limit,
                'offset': offset,
                'contentRating[]': ['safe', 'suggestive', 'erotica', 'pornographic'],
            }
            data = await self.api_request(f'/manga/{manga_id}/feed', params)

            if data is None:
                # api_request already retried internally and still failed -
                # this is a real fetch error, not "zero chapters".
                return None

            chapters = self._parse_chapter_feed(data)

            if not chapters and offset == 0:
                # No English chapters on page 1 - check if the manga has
                # chapters in ANY language before concluding it's truly empty.
                fallback_params = dict(params)
                fallback_params.pop('translatedLanguage[]', None)
                fallback_data = await self.api_request(f'/manga/{manga_id}/feed', fallback_params)

                if fallback_data is None:
                    return None

                chapters = self._parse_chapter_feed(fallback_data)

            return chapters
        except Exception as e:
            logger.error(f"Failed to get manga chapters: {e}")
            return None

    @staticmethod
    def _parse_chapter_feed(data: dict) -> List[Dict]:
        if not data or not data.get('data'):
            return []
        chapters = []
        for item in data['data']:
            attrs = item['attributes']
            if attrs.get('externalUrl'):
                continue
            chapters.append({
                'id': item['id'],
                'chapter': attrs.get('chapter', '0'),
                'title': attrs.get('title', ''),
                'lang': attrs.get('translatedLanguage', ''),
            })
        return chapters

    async def get_chapter_info(self, chapter_id: str) -> Optional[Dict]:
        """Metadata (manga title, chapter number/title) for one chapter. Used by /search."""
        try:
            params = {'includes[]': ['manga']}
            data = await self.api_request(f'/chapter/{chapter_id}', params)
            if not data or data.get('result') != 'ok':
                return None

            item = data['data']
            attrs = item['attributes']

            manga_title = 'Unknown'
            for rel in item.get('relationships', []):
                if rel['type'] == 'manga':
                    title_obj = rel.get('attributes', {}).get('title', {})
                    if title_obj:
                        manga_title = title_obj.get('en', next(iter(title_obj.values())))
                    break

            return {
                'manga_title': manga_title,
                'chapter': attrs.get('chapter', '0'),
                'title': attrs.get('title', ''),
            }
        except Exception as e:
            logger.error(f"Failed to get chapter info: {e}")
            return None


async def start_mangadex_polling(upload_handler, check_interval_minutes: int = 5):
    api = MangaDexAPI()
    logger.info(f"MangaDex polling started - checking every {check_interval_minutes} minutes.")
    while True:
        try:
            logger.info("Starting check for new MangaDex chapters...")
            async with api:
                chapters = await api.get_latest_chapters()
            if chapters:
                logger.info(f"Found {len(chapters)} new chapters from MangaDex!")
                await upload_handler(chapters)
            else:
                logger.info("No new chapters found on MangaDex.")
        except Exception as e:
            logger.error(f"Error during MangaDex polling loop sequence: {e}")
        await asyncio.sleep(check_interval_minutes * 60)