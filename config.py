import base64
import logging
import os
from typing import List


def _env_int(key: str, default: int = 0) -> int:
    val = os.getenv(key, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def LOGGER(name: str) -> logging.Logger:
    logging.basicConfig(
        level=logging.INFO,
        format="[%(asctime)s - %(levelname)s] - %(name)s - %(message)s",
        datefmt="%d-%b-%y %H:%M:%S",
    )
    return logging.getLogger(name)


class Config:
    # ==========================================
    # ◆ TELEGRAM & ADMIN AUTH
    # ==========================================
    BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
    OWNER_ID: int = _env_int("OWNER_ID", _env_int("USER_ID", 0))
    USER_ID: int = OWNER_ID  # Backward-compatible alias

    # ==========================================
    # ◆ SHARED MONGODB (SYNCED WITH FILESTORE BOT)
    # ==========================================
    DB_URL: str = os.getenv("DB_URL", os.getenv("DATABASE_URI", "")).strip()
    DB_NAME: str = os.getenv("DB_NAME", "rei_posting_bot").strip()

    # ==========================================
    # ◆ CHANNELS (ENV FALLBACKS — OVERRIDABLE IN DB)
    # ==========================================
    MAIN_CHANNEL_ID: int = _env_int("MAIN_CHANNEL_ID", 0)
    UPDATES_CHANNEL_ID: int = _env_int("UPDATES_CHANNEL_ID", 0)
    DB_CHANNEL_ID: int = _env_int("DB_CHANNEL_ID", _env_int("DUMP_CHANNEL_ID", 0))
    LOG_CHANNEL_ID: int = _env_int("LOG_CHANNEL_ID", 0)

    MAIN_CHANNEL_URL: str = os.getenv("MAIN_CHANNEL_URL", "https://t.me/your_channel").strip()
    CHANNEL_BRAND_NAME: str = os.getenv("CHANNEL_BRAND_NAME", "MANHWA CHANNEL").strip()

    # ==========================================
    # ◆ REDIRECTOR & FILESTORE BOT SYNC
    # ==========================================
    REDIRECT_BASE_URL: str = (
        os.getenv("REDIRECT_BASE_URL", "").strip().rstrip("/")
        or os.getenv("VERCEL_SHIELD_URL", "").strip().rstrip("/")
    )
    FILESTORE_BOT_USERNAME: str = (
        os.getenv("FILESTORE_BOT_USERNAME", "YourFileStoreBot").strip().lstrip("@")
    )

    @classmethod
    def encode_start_param(cls, start_param: str) -> str:
        """
        Ensures FileStore start_param is always in a valid format:
        - Keeps m_... IDs untouched (3-Pillar Immortality safe)
        - URL-safe Base64 encodes raw cbatch.../batch.../get-... tokens
        - Keeps already-encoded tokens untouched
        """
        param = str(start_param or "").strip().lstrip("/")
        if not param:
            return ""
        if param.startswith("m_"):
            return param
        if param.startswith(("cbatch", "batch", "get-")):
            return base64.urlsafe_b64encode(param.encode("utf-8")).decode("ascii").rstrip("=")
        return param

    @classmethod
    def build_read_url(cls, start_param: str, redirect_override: str = "") -> str:
        """
        Future-proof button link builder:
        - Uses DB/ENV REDIRECT_BASE_URL if set -> {REDIRECT_BASE_URL}/{start_param}
        - Otherwise falls back to -> https://t.me/{FILESTORE_BOT_USERNAME}?start={start_param}
        """
        param = cls.encode_start_param(start_param)
        base = (redirect_override or cls.REDIRECT_BASE_URL).strip().rstrip("/")
        if base:
            return f"{base}/{param}"
        return f"https://t.me/{cls.FILESTORE_BOT_USERNAME}?start={param}"

    # ==========================================
    # ◆ 30-DAY DUAL-ENGINE AUTOPILOT (12-HOUR IST)
    # ==========================================
    TIMEZONE: str = "Asia/Kolkata"
    DEFAULT_POST_TIMES: List[str] = ["12:00 PM", "9:00 PM"]
    ONGOING_CHECK_INTERVAL_HOURS: int = max(2, _env_int("ONGOING_CHECK_INTERVAL_HOURS", 3))
    STATE_TIMEOUT_SECONDS: int = 300  # 5-minute anti-freeze input timeout

    # ==========================================
    # ◆ FILE, MEMORY & SERVER LIMITS
    # ==========================================
    DOWNLOAD_DIR: str = "downloads"
    MAX_IMAGE_SIZE: int = 10 * 1024 * 1024  # 10 MB
    MAX_PDF_SIZE: int = 50 * 1024 * 1024    # 50 MB (Bot API limit)
    DEFAULT_FILENAME_FORMAT: str = "Chapter {chapter} - {manga_name}"
    PORT: int = _env_int("PORT", 8080)

    # ==========================================
    # ◆ SMART SCOUT ENGINE CONFIGURATION
    # ==========================================
    SCOUT_SOURCES: List[str] = ["hentai20", "manhwa18", "hentai18"]
    SCOUT_DEFAULT_LIMIT: int = _env_int("SCOUT_DEFAULT_LIMIT", 10)
    SCOUT_MAX_LIMIT: int = _env_int("SCOUT_MAX_LIMIT", 15)
    SCOUT_MIN_CHAPTERS: int = _env_int("SCOUT_MIN_CHAPTERS", 10)
    SCOUT_MAX_CHAPTERS: int = _env_int("SCOUT_MAX_CHAPTERS", 90)
    SCOUT_EST_MB_PER_CHAPTER: int = _env_int("SCOUT_EST_MB_PER_CHAPTER", 12)
    SCOUT_MAX_EST_SIZE_MB: int = _env_int("SCOUT_MAX_EST_SIZE_MB", 1100)  # ~1.1 GB ceiling
    SCOUT_MAX_PER_SOURCE: int = _env_int("SCOUT_MAX_PER_SOURCE", 4)
    SCOUT_STOCK_SKIP_THRESHOLD: int = _env_int("SCOUT_STOCK_SKIP_THRESHOLD", 6)

    # ==========================================
    # ◆ RANDOM PHOTO POOL SEEDS
    # ==========================================
    START_BANNER_FILE_ID: str = os.getenv("START_BANNER_FILE_ID", "").strip()
    PICS: List[str] = [
        "https://ibb.co/VYSPzSDH",
        "https://ibb.co/rGTqCwBV",
        "https://ibb.co/r2QZ0T0q",
    ]

    # ==========================================
    # ◆ 100% ENGLISH + MONOCHROME UI TEMPLATES
    # ==========================================
    MESSAGES = {
        "HOME": (
            "<b>↻ ʀᴇɪ ᴘᴏsᴛɪɴɢ ʙᴏᴛ</b>\n\n"
            "<blockquote>◆ WELCOME ADMIN, AUTOMATE YOUR MANHWA QUEUE, "
            "CUSTOM BANNERS &amp; 30-DAY SCHEDULING WITH ZERO HEADACHE..</blockquote>"
        ),
        "PRIVATE_LOCK": (
            "<b>× ACCESS DENIED — AUTHORIZED ADMINS ONLY.</b>"
        ),
        "INPUT_TIMEOUT": (
            "<b>× INPUT TIMED OUT</b>\n\n"
            "<blockquote>▸ No response received within 5 minutes. "
            "Returned to Home Menu automatically.</blockquote>"
        ),
    }

    @classmethod
    def validate(cls) -> None:
        if not cls.BOT_TOKEN:
            raise ValueError("BOT_TOKEN environment variable is missing.")
        if not cls.DB_URL:
            raise ValueError("DB_URL environment variable is missing.")
        if not cls.OWNER_ID:
            raise ValueError("OWNER_ID / USER_ID environment variable is missing.")
