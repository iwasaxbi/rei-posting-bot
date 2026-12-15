import os


def _env_int(key: str, default: int = 0) -> int:
    val = os.getenv(key, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


class Config:
    # ==========================================
    # ◈ TELEGRAM & AUTH CONFIGURATION
    # ==========================================
    BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
    USER_ID = _env_int("USER_ID", _env_int("OWNER_ID", 0))
    OWNER_ID = USER_ID  # Alias for Cron Job Bot UI compatibility
    API_ID = _env_int("API_ID", 0)
    API_HASH = os.getenv("API_HASH", "").strip()

    # ==========================================
    # ◈ DATABASE CONFIGURATION (SHARED MONGODB)
    # ==========================================
    DB_NAME = os.getenv("DB_NAME", "MangaBot_DB").strip()
    DB_URL = os.getenv("DB_URL", "").strip()
    USE_DATABASE = os.getenv("USE_DATABASE", "true").lower() == "true"

    # ==========================================
    # ◈ CHANNELS (ENV FALLBACKS — OVERRIDABLE IN DB)
    # ==========================================
    MAIN_CHANNEL_ID = _env_int("MAIN_CHANNEL_ID", 0)
    UPDATES_CHANNEL_ID = _env_int("UPDATES_CHANNEL_ID", 0)
    DUMP_CHANNEL_ID = _env_int("DUMP_CHANNEL_ID", 0)
    LOG_CHANNEL_ID = _env_int("LOG_CHANNEL_ID", 0)

    MAIN_CHANNEL_URL = os.getenv("MAIN_CHANNEL_URL", "https://t.me/axbimanhwa").strip()
    CHANNEL_BRAND_NAME = os.getenv("CHANNEL_BRAND_NAME", "MANHWA FLIX").strip()

    # ==========================================
    # ◈ VERCEL REDIRECTOR + FILESTORE BOT SYNC
    # ==========================================
    VERCEL_SHIELD_URL = os.getenv("VERCEL_SHIELD_URL", "").strip().rstrip("/")
    REDIRECT_BASE_URL = (
        os.getenv("REDIRECT_BASE_URL", "").strip().rstrip("/")
        or VERCEL_SHIELD_URL
    )
    FILESTORE_BOT_USERNAME = (
        os.getenv("FILESTORE_BOT_USERNAME", "FlixChanBot").strip().lstrip("@")
    )
    FILE_STORE_BOT_USERNAME = FILESTORE_BOT_USERNAME  # Backward-compatible alias

    SHORTX_API = os.getenv("SHORTX_API", "").strip()
    SHAREUS_API = os.getenv("SHAREUS_API", "").strip()

    @classmethod
    def build_read_url(cls, start_param: str) -> str:
        """
        Future-proof READ NOW / DOWNLOAD link builder:
        - If REDIRECT_BASE_URL is set -> {REDIRECT_BASE_URL}/{start_param}
        - Otherwise -> https://t.me/{FILESTORE_BOT_USERNAME}?start={start_param}
        """
        param = str(start_param or "").strip().lstrip("/")
        if cls.REDIRECT_BASE_URL:
            return f"{cls.REDIRECT_BASE_URL}/{param}"
        return f"https://t.me/{cls.FILESTORE_BOT_USERNAME}?start={param}"

    # ==========================================
    # ◈ 30-DAY DUAL-ENGINE AUTOPILOT (12-HOUR AM/PM IST)
    # ==========================================
    TIMEZONE = "Asia/Kolkata"
    DEFAULT_POST_TIMES = ["12:00 PM", "6:00 PM"]  # Strict 12-hour AM/PM IST
    ONGOING_CHECK_INTERVAL_HOURS = max(1, _env_int("ONGOING_CHECK_INTERVAL_HOURS", 3))
    CHECK_INTERVAL = _env_int("CHECK_INTERVAL", 300)
    MAX_CHAPTERS_PER_CHECK = _env_int("MAX_CHAPTERS", 5)
    LOOKBACK_HOURS = 24

    # ==========================================
    # ◈ FILE, MEMORY & SERVER LIMITS (RENDER 512 MB)
    # ==========================================
    DOWNLOAD_DIR = "downloads"
    STATE_FILE = "bot_state.json"
    CACHE_FILE = "manga_ids_cache.json"

    API_BASE = "https://api.mangadex.org"
    WEB_BASE = "https://mangadex.org"

    MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10 MB
    MAX_PDF_SIZE = 50 * 1024 * 1024    # 50 MB
    DEFAULT_FILENAME_FORMAT = "Chapter {chapter} {manga_name}"

    PORT = _env_int("PORT", 8080)
    TG_BOT_WORKERS = _env_int("TG_BOT_WORKERS", 4)

    # ==========================================
    # ◈ RANDOM PHOTO POOL SEED & CRON-BOT UI THEME
    # ==========================================
    START_BANNER_FILE_ID = os.getenv("START_BANNER_FILE_ID", "").strip()
    PICS = [
        "https://ibb.co/VYSPzSDH",
        "https://ibb.co/rGTqCwBV",
        "https://ibb.co/r2QZ0T0q",
    ]

    MESSAGES = {
        "START": (
            "<b>↻ ʀᴇɪ ᴀᴜᴛᴏ-ᴘᴏsᴛɪɴɢ ᴇɴɢɪɴᴇ</b>\n\n"
            "<blockquote>◈ ᴡᴇʟᴄᴏᴍᴇ {first}, 30-ᴅᴀʏ ᴍᴀɴʜᴡᴀ sᴄʀᴀᴘɪɴɢ, ʜᴅ ʙᴀɴɴᴇʀ "
            "&amp; ᴀᴜᴛᴏ-sᴄʜᴇᴅᴜʟᴇᴅ ᴘᴏsᴛɪɴɢ ᴄᴏɴᴛʀᴏʟ ᴘᴀɴᴇʟ.</blockquote>"
        ),
        "ADD_URLS_PROMPT": (
            "<b>›› ＋ ʙᴜʟᴋ ᴀᴅᴅ ᴛᴏ ǫᴜᴇᴜᴇ</b>\n\n"
            "<blockquote>"
            "◈ ᴘᴀsᴛᴇ 1 ᴛᴏ 30 ᴍᴀɴʜᴡᴀ ᴜʀʟs (ᴏɴᴇ ᴘᴇʀ ʟɪɴᴇ).\n"
            "▸ ᴅᴜᴘʟɪᴄᴀᴛᴇs ᴀʀᴇ sᴋɪᴘᴘᴇᴅ ᴀᴜᴛᴏᴍᴀᴛɪᴄᴀʟʟʏ.\n"
            "› ᴘᴅꜰs ᴀʀᴇ ᴅᴜᴍᴘᴇᴅ ᴛᴏ ᴅʙ ᴄʜᴀɴɴᴇʟ &amp; ǫᴜᴇᴜᴇᴅ ꜰᴏʀ ɪsᴛ sᴄʜᴇᴅᴜʟᴇ."
            "</blockquote>"
        ),
        "SETTIME_PROMPT": (
            "<b>›› ◈ sᴇᴛ ɪsᴛ ᴘᴏsᴛ sʟᴏᴛs (12-ʜᴏᴜʀ ᴀᴍ/ᴘᴍ)</b>\n\n"
            "<blockquote>"
            "◈ sᴇɴᴅ ᴛɪᴍᴇ sʟᴏᴛs sᴇᴘᴀʀᴀᴛᴇᴅ ʙʏ ᴄᴏᴍᴍᴀs.\n"
            "▸ ᴇxᴀᴍᴘʟᴇ : <code>12:00 PM, 6:00 PM, 9:30 PM</code>\n"
            "› 24-ʜᴏᴜʀ ꜰᴏʀᴍᴀᴛ ɪs ɴᴏᴛ ᴀʟʟᴏᴡᴇᴅ."
            "</blockquote>"
        ),
        "PRIVATE_LOCK": (
            "<b>✕ ᴘʀɪᴠᴀᴛᴇ ʙᴏᴛ — ᴀᴅᴍɪɴ ᴀᴄᴄᴇss ᴏɴʟʏ.</b>"
        ),
    }