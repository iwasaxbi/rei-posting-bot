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

    async def __aenter__(self):
        self.session = aiohttp.ClientSession(headers=self.headers)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.session:
            await self.session.close()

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
                    
                    # ◈ ZERO GUESSING FIX: Bypass lazy loading placeholders & Base64 crash
                    cover_url = ""
                    if img_tag:
                        # Priority 1: Real Lazy-Load URLs
                        cover_url = img_tag.get("data-src") or img_tag.get("data-lazy-src") or img_tag.get("src", "")
                        
                        # Fix Telegram Crash: Reject base64 strings
                        if cover_url.startswith("data:image"):
                            cover_url = "https://placehold.co/400x600.jpg?text=No+Cover"
                            
                        # HD UPGRADE: Strip WordPress dimension filters (-175x238) safely
                        if cover_url and not cover_url.startswith("http://placehold.co"):
                            cover_url = re.sub(r'-\d+x\d+(?=\.[a-zA-Z0-9]+$)', '', cover_url)
                    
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
            cover_img = thumb_div.find("img") if thumb_div else None
            
            # ◈ ZERO GUESSING FIX: Same protection for Details page
            cover_url = ""
            if cover_img:
                cover_url = cover_img.get("data-src") or cover_img.get("data-lazy-src") or cover_img.get("src", "")
                if cover_url.startswith("data:image"):
                    cover_url = "https://placehold.co/400x600.jpg?text=No+Cover"
                if cover_url and not cover_url.startswith("http://placehold.co"):
                    cover_url = re.sub(r'-\d+x\d+(?=\.[a-zA-Z0-9]+$)', '', cover_url)
            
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