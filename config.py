import os

class Config:
    # Telegram Configuration (Safe fallbacks ke sath)
    BOT_TOKEN = os.getenv("BOT_TOKEN", "")
    USER_ID = int(os.getenv("USER_ID", "0")) if os.getenv("USER_ID") else 0
    API_ID = int(os.getenv("API_ID", "0")) if os.getenv("API_ID") else 0
    API_HASH = os.getenv("API_HASH", "")
    
    # Database Configuration
    DB_NAME = os.getenv("DB_NAME", "MangaBot_DB")
    DB_URL = os.getenv("DB_URL", "")
    USE_DATABASE = os.getenv("USE_DATABASE", "true").lower() == "true"
    
    # Bot Settings
    CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "300"))
    MAX_CHAPTERS_PER_CHECK = int(os.getenv("MAX_CHAPTERS", "5"))
    LOOKBACK_HOURS = 24
    
    # File & Directory Paths
    DOWNLOAD_DIR = "downloads"
    STATE_FILE = "bot_state.json"
    CACHE_FILE = "manga_ids_cache.json"
    
    # Source APIs
    API_BASE = "https://api.mangadex.org"
    WEB_BASE = "https://mangadex.org"
    
    # File Limits (Bytes)
    MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10MB
    MAX_PDF_SIZE = 50 * 1024 * 1024    # 50MB
    
    # Server & Workers
    PORT = int(os.getenv("PORT", "8080"))
    TG_BOT_WORKERS = int(os.getenv("TG_BOT_WORKERS", "4"))

    # Random Channel Posters/Pics
    PICS = [
        "https://ibb.co/VYSPzSDH",
        "https://ibb.co/rGTqCwBV",
        "https://ibb.co/r2QZ0T0q"
    ]

    DEFAULT_FILENAME_FORMAT = "{manga_name} [Ch-{chapter}]"
    FILE_STORE_BOT_USERNAME = "AxbiFlixBot"

    # ==========================================
    # ◈ MONETIZATION & SHIELD (NEW)
    # ==========================================
    VERCEL_SHIELD_URL = os.getenv("VERCEL_SHIELD_URL", "") # e.g., https://your-shield.vercel.app/
    SHORTX_API = os.getenv("SHORTX_API", "")
    SHAREUS_API = os.getenv("SHAREUS_API", "")