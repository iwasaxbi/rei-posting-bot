import logging
import re
from bs4 import BeautifulSoup
import aiohttp

logger = logging.getLogger(__name__)

class Hentai20API:
    def __init__(self, config=None):
        self.base_url = "https://hentai20.io"
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": self.base_url,
            "Accept-Language": "en-US,en;q=0.9"
        }
        self.session = None
        # ◈ TELEGRAM-SAFE FALLBACK: Prevents /search command from crashing
        self.fallback_cover = "https://i.imgur.com/qLw0qWd.png"

    async def __aenter__(self):
        self.session = aiohttp.ClientSession(headers=self.headers)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()

    def get_hd_url(self, img_tag) -> str:
        """◈ CORE FIX: Safely extracts HD image without crashing Telegram."""
        if not img_tag:
            return self.fallback_cover
            
        # Priority: data-lazy-src -> data-src -> src
        url = img_tag.get("data-lazy-src") or img_tag.get("data-src") or img_tag.get("src", "")
        url = url.strip()
        
        # 1. Block Base64/Empty URLs from crashing Telegram
        if not url or url.startswith("data:image") or not url.startswith("http"):
            return self.fallback_cover
            
        # 2. Perfect HD Regex: Safely removes '-175x238' while keeping '.jpg' intact
        # Example: image-175x238.jpg?v=1 -> image.jpg?v=1
        hd_url = re.sub(r'-\d+x\d+(\.[a-zA-Z0-9]+)', r'\1', url)
        return hd_url

    async def search_manga(self, query: str) -> list:
        try:
            url = f"{self.base_url}/"
            params = {"s": query}
            
            async with self.session.get(url, params=params, timeout=20.0) as response:
                if response.status != 200:
                    logger.error(f"Hentai20 Search returned status: {response.status}")
                    return []
                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            results = []
            
            cards = soup.find_all("div", class_="bsx")
            for card in cards:
                a_tag = card.find("a", href=True)
                img_tag = card.find("img")
                
                if a_tag:
                    href = a_tag["href"]
                    title = a_tag.get("title") or (card.find("div", class_="tt").text.strip() if card.find("div", class_="tt") else "Unknown")
                    manga_id = href.rstrip("/").split("/")[-1]
                    
                    # ◈ Uses the Fail-Safe Engine
                    cover_url = self.get_hd_url(img_tag)
                    
                    results.append({
                        "id": manga_id,
                        "title": title,
                        "cover_url": cover_url,
                        "url": href
                    })
            return results
        except Exception as e:
            logger.error(f"Hentai20 Search operational exception: {e}", exc_info=True)
            return []

    async def get_manga_info(self, manga_id: str) -> dict:
        try:
            url = f"{self.base_url}/manga/{manga_id}/"
            async with self.session.get(url, timeout=20.0) as response:
                if response.status != 200:
                    logger.error(f"Hentai20 Details engine returned status: {response.status}")
                    return None
                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            
            title_tag = soup.find("h1", class_="entry-title")
            title = title_tag.text.strip() if title_tag else manga_id.replace("-", " ").title()
            
            thumb_div = soup.find("div", class_="thumb")
            img_tag = thumb_div.find("img") if thumb_div else None
            
            # ◈ Uses the Fail-Safe Engine
            cover_url = self.get_hd_url(img_tag)
            
            status = "Unknown"
            info_table = soup.find("table", class_="infotable")
            if info_table:
                for row in info_table.find_all("tr"):
                    tds = row.find_all("td")
                    if len(tds) >= 2 and "status" in tds[0].text.lower():
                        status = tds[1].text.strip()
                        break

            genres = []
            mgen_div = soup.find("span", class_="mgen")
            if mgen_div:
                for a in mgen_div.find_all("a"):
                    genres.append(a.text.strip())

            description = ""
            desc_div = soup.find("div", itemprop="description") or soup.find("div", class_="entry-content")
            if desc_div:
                p_tags = desc_div.find_all("p")
                description = " ".join([p.text.strip() for p in p_tags if p.text.strip()])

            return {
                "id": manga_id,
                "title": title,
                "cover_url": cover_url,
                "status": status,
                "genres": genres,
                "description": description
            }
        except Exception as e:
            logger.error(f"Hentai20 Details operational exception: {e}", exc_info=True)
            return None

    async def get_manga_chapters(self, manga_id: str) -> list:
        try:
            url = f"{self.base_url}/manga/{manga_id}/"
            async with self.session.get(url, timeout=20.0) as response:
                if response.status != 200:
                    return None
                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            chapters = []
            
            list_container = soup.find("div", id="chapterlist")
            if not list_container:
                return []

            li_elements = list_container.find_all("li", attrs={"data-num": True})
            for li in li_elements:
                a_tag = li.find("a", href=True)
                if a_tag:
                    href = a_tag["href"]
                    ch_num = li["data-num"]
                    
                    chapter_id = href.rstrip("/").split("/")[-1]
                    
                    chapters.append({
                        "id": chapter_id,
                        "chapter": ch_num,
                        "url": href
                    })
            
            return chapters
        except Exception as e:
            logger.error(f"Hentai20 Chapter list extraction exception: {e}", exc_info=True)
            return None

    async def get_chapter_info(self, chapter_id: str) -> dict:
        try:
            manga_title = "Manga"
            parts = chapter_id.split("-chapter-")
            if len(parts) >= 2:
                manga_title = parts[0].replace("-", " ").title()
                ch_num = parts[1].replace("-", ".")
            else:
                ch_num = re.search(r'\d+', chapter_id).group() if re.search(r'\d+', chapter_id) else "1"

            return {
                "manga_title": manga_title,
                "chapter": ch_num,
                "title": f"Chapter {ch_num}"
            }
        except Exception as e:
            logger.error(f"Hentai20 Chapter info resolver parsing exception: {e}")
            return {"manga_title": "Manga", "chapter": "1", "title": "Chapter 1"}

    async def get_chapter_images(self, chapter_id: str) -> list:
        try:
            url = f"{self.base_url}/{chapter_id}/"
            async with self.session.get(url, timeout=20.0) as response:
                if response.status != 200:
                    return []
                html = await response.text()

            soup = BeautifulSoup(html, "html.parser")
            images = []
            
            reader_area = soup.find("div", id="readerarea")
            if reader_area:
                img_tags = reader_area.find_all("img", src=True)
                for img in img_tags:
                    src = img["src"].strip()
                    if src and not src.endswith("blank.gif"):
                        images.append(src)

            if not images:
                script_matches = re.findall(r'"images"\s*:\s*\[(.*?)\]', html)
                if script_matches:
                    raw_urls = script_matches[0].split(",")
                    for r_url in raw_urls:
                        clean_url = r_url.strip('"\'\\ ')
                        if clean_url:
                            images.append(clean_url)
            return images
        except Exception as e:
            logger.error(f"Hentai20 Image asset compilation exception: {e}", exc_info=True)
            return []