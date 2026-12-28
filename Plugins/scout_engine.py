import asyncio
import gc
import html
import secrets
from datetime import datetime, timezone
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import BufferedInputFile, InputMediaPhoto
from PIL import Image

from config import Config, LOGGER
from database.database import db
from Plugins.scraper import scrape_listing_urls, scrape_manga_url
from Plugins.ui_helper import format_scout_card, kb_scout_card

log = LOGGER(__name__)

_scout_lock = asyncio.Lock()


# ============================================================
# ◆ 1. IMAGE VALIDATOR (STRICT BANNER GATE)
# ============================================================
def _verify_image_bytes(raw_bytes: bytes) -> bool:
    """Validates that downloaded bytes are a real, non-corrupt, reasonably sized image."""
    if not raw_bytes or len(raw_bytes) < 2048:
        return False
    try:
        with Image.open(BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(BytesIO(raw_bytes)) as img2:
            w, h = img2.size
            if w < 120 or h < 120:
                return False
        return True
    except Exception:
        return False


async def validate_cover_image(
    cover_url: str, source: str, fallback_url: str = ""
) -> Optional[bytes]:
    """Downloads and strictly verifies a cover image. Returns valid JPEG bytes or None."""
    from Plugins.scheduler import download_cover_bytes

    if not cover_url and not fallback_url:
        return None
    jpg_bytes = await download_cover_bytes(
        cover_url or fallback_url,
        source=source,
        fallback_url=fallback_url,
    )
    if not jpg_bytes:
        return None
    ok = await asyncio.to_thread(_verify_image_bytes, jpg_bytes)
    return jpg_bytes if ok else None


# ============================================================
# ◆ 2. METADATA NORMALIZER & QUALITY / WEIGHT FILTER
# ============================================================
def normalize_candidate(res: Dict[str, Any], url: str, mode: str) -> Dict[str, Any]:
    """Standardizes scraped Manhwa metadata and computes estimated size in MB."""
    chapters = len(res.get("chapters") or [])
    mb_per_ch = int(getattr(Config, "SCOUT_EST_MB_PER_CHAPTER", 12))
    est_mb = chapters * mb_per_ch

    return {
        "manga_link": (res.get("url") or url).strip().rstrip("/"),
        "title": (res.get("title") or "").strip(),
        "source": (res.get("source") or "unknown").strip().lower(),
        "status": (res.get("status") or "Ongoing").strip(),
        "chapters_count": chapters,
        "est_mb": est_mb,
        "official_cover": (res.get("official_cover") or "").strip(),
        "official_cover_raw": (res.get("official_cover_raw") or "").strip(),
        "synopsis": (res.get("synopsis") or "").strip(),
        "mode": mode,
    }


def passes_quality_and_weight(item: Dict[str, Any]) -> Tuple[bool, str]:
    """Enforces minimum quality, chapter bounds, and lightweight file-size ceiling."""
    if not item["title"] or len(item["title"]) < 2:
        return False, "missing_title"

    min_ch = int(getattr(Config, "SCOUT_MIN_CHAPTERS", 10))
    max_ch = int(getattr(Config, "SCOUT_MAX_CHAPTERS", 90))
    max_mb = int(getattr(Config, "SCOUT_MAX_EST_SIZE_MB", 1100))

    ch = item["chapters_count"]
    if ch < min_ch:
        return False, f"too_short({ch}<{min_ch})"
    if ch > max_ch:
        return False, f"too_heavy_ch({ch}>{max_ch})"
    if item["est_mb"] > max_mb:
        return False, f"too_heavy_mb({item['est_mb']}>{max_mb})"

    if not item["official_cover"] and not item["official_cover_raw"]:
        return False, "no_cover_url"

    return True, "ok"


# ============================================================
# ◆ 3. RANKING ENGINE (LIGHTWEIGHT + QUALITY PRIORITY)
# ============================================================
def score_candidate(item: Dict[str, Any]) -> float:
    """
    Scores validated candidates:
    - Sweet-spot lightweight length (15-65 ch) ranks highest.
    - Completed status gets a strong bonus.
    - Rich synopsis gets a quality bonus.
    """
    score = 50.0
    ch = item["chapters_count"]

    if 15 <= ch <= 50:
        score += 30.0
    elif 51 <= ch <= 75:
        score += 20.0
    elif ch < 15:
        score += 10.0
    else:
        score += 5.0

    if db.is_completed_status(item["status"]):
        score += 15.0

    syn_len = len(item.get("synopsis") or "")
    if syn_len >= 120:
        score += 10.0
    elif syn_len >= 40:
        score += 5.0

    return score


def select_diverse_top(
    candidates: List[Dict[str, Any]], limit: int, max_per_source: int
) -> List[Dict[str, Any]]:
    """
    Ranks candidates by score, interleaves across sources first, and then
    backfills from remaining validated candidates so the deck hits full limit.
    """
    ranked = sorted(candidates, key=lambda x: x.get("score", 0.0), reverse=True)

    by_source: Dict[str, List[Dict[str, Any]]] = {}
    for c in ranked:
        src = c["source"]
        by_source.setdefault(src, []).append(c)

    selected: List[Dict[str, Any]] = []
    seen_links: set[str] = set()
    per_src_count: Dict[str, int] = {}

    # Pass 1: Round-robin diverse pick up to max_per_source
    sources = list(by_source.keys())
    while len(selected) < limit and sources:
        next_sources: List[str] = []
        for src in sources:
            if len(selected) >= limit:
                break
            bucket = by_source[src]
            if not bucket or per_src_count.get(src, 0) >= max_per_source:
                continue
            pick = bucket.pop(0)
            selected.append(pick)
            seen_links.add(pick.get("manga_link", ""))
            per_src_count[src] = per_src_count.get(src, 0) + 1
            if bucket and per_src_count[src] < max_per_source:
                next_sources.append(src)
        sources = next_sources

    # Pass 2: Backfill from remaining validated candidates if total < limit
    if len(selected) < limit:
        for c in ranked:
            if len(selected) >= limit:
                break
            link = c.get("manga_link", "")
            if link and link in seen_links:
                continue
            selected.append(c)
            if link:
                seen_links.add(link)

    return selected


# ============================================================
# ◆ 4. SOURCE MANAGER & DISCOVERY ENGINE
# ============================================================
async def _fetch_all_source_listings(
    mode: str, per_source_fetch: int = 18
) -> Tuple[Dict[str, List[str]], Dict[str, str]]:
    """Queries all configured sources concurrently with isolated error handling."""
    sources = list(getattr(Config, "SCOUT_SOURCES", ["hentai20", "manhwa18", "hentai18"]))
    results = await asyncio.gather(
        *(scrape_listing_urls(src, mode=mode, limit=per_source_fetch) for src in sources),
        return_exceptions=True,
    )

    listings: Dict[str, List[str]] = {}
    health: Dict[str, str] = {}
    for src, res in zip(sources, results):
        if isinstance(res, Exception):
            log.warning(f"Scout source error ({src}): {res}")
            listings[src] = []
            health[src] = "error"
        elif isinstance(res, list) and res:
            listings[src] = res
            health[src] = f"{len(res)} urls"
        else:
            listings[src] = []
            health[src] = "0 urls"
    return listings, health


# ============================================================
# ◆ 5. SESSION STORAGE & PAGINATED LOG CHANNEL PUBLISHER
# ============================================================
async def save_scout_session(
    scout_ids: List[str], mode: str, source_summary: str
) -> str:
    """Saves a paginated Scout Session in scout_candidates (inherits 7-day MongoDB TTL)."""
    session_id = f"ss_{secrets.token_hex(3)}"
    await db.scout_candidates.insert_one(
        {
            "scout_id": session_id,
            "is_session": True,
            "items": scout_ids,
            "mode": mode,
            "source_summary": source_summary,
            "created_at": datetime.now(timezone.utc),
        }
    )
    return session_id


async def get_scout_session(session_id: str) -> Optional[Dict[str, Any]]:
    return await db.scout_candidates.find_one({"scout_id": str(session_id), "is_session": True})


async def render_scout_session_page(
    bot: Bot,
    chat_id: int,
    message_id: int,
    session_id: str,
    page_index: int,
    stage: str = "default",
) -> bool:
    """Zero-flicker in-place edit_message_media for navigating the paginated Scout deck."""
    session = await get_scout_session(session_id)
    if not session:
        return False

    item_ids: List[str] = session.get("items") or []
    if not item_ids:
        return False

    idx = max(0, min(int(page_index), len(item_ids) - 1))
    scout_id = item_ids[idx]
    doc = await db.get_scout_candidate(scout_id)
    if not doc:
        return False

    effective_stage = stage
    if stage == "default":
        if doc.get("state") == "added":
            effective_stage = "added"
        elif doc.get("state") == "skipped":
            effective_stage = "skipped"

    caption = format_scout_card(
        doc,
        page_index=idx,
        total_pages=len(item_ids),
    )
    markup = kb_scout_card(
        scout_id=scout_id,
        source_url=doc.get("manga_link", ""),
        stage=effective_stage,
        manga_id=doc.get("manga_id", ""),
        session_id=session_id,
        page_index=idx,
        total_pages=len(item_ids),
    )

    cached_fid = (doc.get("cover_file_id") or "").strip()
    photo_input: Any = cached_fid
    cover_bytes: Optional[bytes] = None

    if not photo_input:
        cover_bytes = await validate_cover_image(
            doc.get("official_cover", ""),
            source=doc.get("source", ""),
            fallback_url=doc.get("official_cover_raw", ""),
        )
        if cover_bytes:
            photo_input = BufferedInputFile(cover_bytes, filename="scout_cover.jpg")

    try:
        if photo_input:
            media = InputMediaPhoto(
                media=photo_input,
                caption=caption,
                parse_mode="HTML",
            )
            edited_msg = await bot.edit_message_media(
                chat_id=chat_id,
                message_id=message_id,
                media=media,
                reply_markup=markup,
            )
            if not cached_fid and edited_msg and getattr(edited_msg, "photo", None):
                await db.set_scout_cover_file_id(scout_id, edited_msg.photo[-1].file_id)
        else:
            await bot.edit_message_caption(
                chat_id=chat_id,
                message_id=message_id,
                caption=caption,
                parse_mode="HTML",
                reply_markup=markup,
            )
        return True
    except TelegramBadRequest as e:
        if "not modified" in str(e).lower():
            return True
        log.warning(f"render_scout_session_page edit failed: {e}")
        return False
    except Exception as e:
        log.warning(f"render_scout_session_page error: {e}")
        return False


# ============================================================
# ◆ 6. TOP-LEVEL ORCHESTRATOR
# ============================================================
async def run_scout_discovery(
    bot: Bot,
    mode: str = "trending",
    limit: Optional[int] = None,
    trigger: str = "manual",
) -> int:
    """
    Full modular Scout pipeline:
    1. Multi-source parallel listing fetch
    2. 4-layer duplicate & 30-day cooldown shield
    3. Metadata normalization + Quality & Lightweight filter
    4. Strict PIL banner image validation (zero broken/missing banners)
    5. Ranking + source-diverse selection
    6. Single paginated Log Channel deck (zero clutter)
    """
    from Plugins.scheduler import _notify_log

    target_ch = await db.get_log_channel() or Config.OWNER_ID
    if not target_ch:
        return 0

    mode_key = "completed" if str(mode or "").strip().lower() == "completed" else "trending"
    default_limit = int(getattr(Config, "SCOUT_DEFAULT_LIMIT", 10))
    max_limit = int(getattr(Config, "SCOUT_MAX_LIMIT", 15))
    target_limit = max(1, min(int(limit or default_limit), max_limit))
    max_per_src = int(getattr(Config, "SCOUT_MAX_PER_SOURCE", 4))

    async with _scout_lock:
        try:
            listings, health = await _fetch_all_source_listings(mode=mode_key, per_source_fetch=30)
            log.info(f"Scout listings ({mode_key}): {health}")

            # Interleave URLs across all sources before scraping details
            interleaved: List[str] = []
            buckets = [list(urls) for urls in listings.values() if urls]
            while buckets:
                next_buckets = []
                for b in buckets:
                    if b:
                        interleaved.append(b.pop(0))
                    if b:
                        next_buckets.append(b)
                buckets = next_buckets

            validated_pool: List[Dict[str, Any]] = []
            fallback_pool: List[Dict[str, Any]] = []
            seen_titles: set[str] = set()
            rejects = {"dup": 0, "scrape": 0, "short": 0, "heavy": 0, "banner": 0}
            fallback_max_ch = int(getattr(Config, "SCOUT_MAX_CHAPTERS", 90) * 1.7)

            for url in interleaved:
                # Stop once we have plenty of strict lightweight candidates
                if len(validated_pool) >= target_limit * 2:
                    break

                if not await db.is_scout_eligible(url):
                    rejects["dup"] += 1
                    continue

                res = await scrape_manga_url(url)
                if not res.get("ok"):
                    rejects["scrape"] += 1
                    continue

                item = normalize_candidate(res, url, mode_key)
                src = item["source"]

                title_key = db._canonical_key(item["title"])
                if title_key and title_key in seen_titles:
                    rejects["dup"] += 1
                    continue

                ok_filter, reason = passes_quality_and_weight(item)
                is_fallback = False

                if not ok_filter:
                    if reason.startswith("too_heavy_") and item["chapters_count"] <= fallback_max_ch:
                        is_fallback = True
                    else:
                        if reason.startswith("too_short"):
                            rejects["short"] += 1
                        elif reason.startswith("too_heavy"):
                            rejects["heavy"] += 1
                        elif reason == "no_cover_url":
                            rejects["banner"] += 1
                        log.debug(f"Scout filtered out '{item['title']}': {reason}")
                        continue

                # Strict Banner Gate — reject any candidate whose cover fails PIL validation
                cover_bytes = await validate_cover_image(
                    item["official_cover"],
                    source=src,
                    fallback_url=item["official_cover_raw"],
                )
                if not cover_bytes:
                    rejects["banner"] += 1
                    log.debug(f"Scout rejected '{item['title']}': invalid/missing banner")
                    continue

                item["score"] = score_candidate(item)
                item["_cover_bytes"] = cover_bytes
                if title_key:
                    seen_titles.add(title_key)

                if is_fallback:
                    fallback_pool.append(item)
                else:
                    validated_pool.append(item)

                await asyncio.sleep(0.6)

            final_deck = select_diverse_top(validated_pool, target_limit, max_per_src)

            # Tier 2 Graceful Fallback: fill remaining slots from validated 91-150ch pool
            if len(final_deck) < target_limit and fallback_pool:
                remaining = target_limit - len(final_deck)
                extra = select_diverse_top(fallback_pool, remaining, max_per_src)
                final_deck.extend(extra)

            if not final_deck:
                if trigger == "manual":
                    src_txt = " | ".join(f"{k}:{v}" for k, v in health.items())
                    rej_txt = " | ".join(f"{k}:{v}" for k, v in rejects.items() if v > 0) or "none"
                    await _notify_log(
                        bot,
                        f"<b>✦ ʀᴇɪ — sᴄᴏᴜᴛ ʀᴇᴘᴏʀᴛ</b>\n"
                        f"<blockquote>▸ Boss, no fresh <code>{mode_key}</code> titles "
                        f"passed the banner &amp; quality gates.\n"
                        f"▸ Sources: <code>{html.escape(src_txt)}</code>\n"
                        f"▸ Filtered: <code>{html.escape(rej_txt)}</code></blockquote>",
                    )
                return 0

            # Persist each candidate + create 1 paginated session
            scout_ids: List[str] = []
            src_counts: Dict[str, int] = {}
            for card in final_deck:
                cover_buf = card.pop("_cover_bytes", None)
                sid = await db.save_scout_candidate(card)
                card["scout_id"] = sid
                card["_cover_bytes"] = cover_buf
                scout_ids.append(sid)
                src_counts[card["source"]] = src_counts.get(card["source"], 0) + 1

            src_summary = ", ".join(f"{k}({v})" for k, v in src_counts.items())
            session_id = await save_scout_session(scout_ids, mode_key, src_summary)

            # Publish 1 single paginated card in Log Channel (zero clutter)
            first = final_deck[0]
            caption = format_scout_card(
                first,
                page_index=0,
                total_pages=len(final_deck),
                source_summary=src_summary,
            )
            markup = kb_scout_card(
                scout_id=first["scout_id"],
                source_url=first["manga_link"],
                stage="default",
                session_id=session_id,
                page_index=0,
                total_pages=len(final_deck),
            )

            sent_first = None
            try:
                sent_first = await bot.send_photo(
                    chat_id=target_ch,
                    photo=BufferedInputFile(first["_cover_bytes"], filename="scout_cover.jpg"),
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            except TelegramRetryAfter as e:
                await asyncio.sleep(int(e.retry_after) + 2)
                sent_first = await bot.send_photo(
                    chat_id=target_ch,
                    photo=BufferedInputFile(first["_cover_bytes"], filename="scout_cover.jpg"),
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            if sent_first and getattr(sent_first, "photo", None):
                await db.set_scout_cover_file_id(
                    first["scout_id"], sent_first.photo[-1].file_id
                )

            log.info(
                f"Scout deck published ({mode_key}) | Session: {session_id} | "
                f"Count: {len(final_deck)} | Sources: {src_summary}"
            )
            return len(final_deck)

        except Exception as e:
            log.error(f"run_scout_discovery fatal error: {e}", exc_info=True)
            return 0
        finally:
            gc.collect()
