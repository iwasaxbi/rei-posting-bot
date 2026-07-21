"""
zzz_debug_trace.py — STANDALONE DROP-IN TRACER
=================================================
Isse kisi bhi existing file (mangadex.py, monitor_settings.py, Bot.py)
ko EDIT nahi karna padega. Yeh file khud-ba-khud load hote hi zaroori
functions ko "wrap" (monkey-patch) kar degi taaki unki har call
client.LOGGER se turant (unbuffered) log ho jaye.

INSTRUCTIONS:
1. Isko Plugins/ folder mein daalo, naam rehne do: zzz_debug_trace.py
   ("zzz" prefix isliye taaki yeh alphabetically sabse last mein load
   ho — matlab jab tak yeh load hoga, Seishiro aur mangadex module
   dono already imported ho chuke honge, patch karne ke liye zaroori hai)
2. Bot restart karo.
3. Normal use karo (monitor ON karo, wait karo interval ke liye).
4. Fresh logs dekho — har DB call aur fetch call ab dikhegi.

Agar tumhara DB class ka path "Database.database.Seishiro" nahi hai,
ya mangadex module ka path "Plugins.Sites.mangadex" nahi hai, mujhe
apna exact project structure bata dena — main path yahan adjust
kar dunga.
"""

import functools
import logging

logger_name = "zzz_debug_trace"


def _wrap(obj, attr_name, client_getter):
    """Wrap an async method on `obj` so every call + result/error is logged."""
    if not hasattr(obj, attr_name):
        return  # silently skip if this method doesn't exist in your codebase

    original_func = getattr(obj, attr_name)

    @functools.wraps(original_func)
    async def wrapped(*args, **kwargs):
        client = client_getter()
        log = client.LOGGER(logger_name, client.name) if client else logging.getLogger(logger_name)

        log.info(f"[TRACE] CALL  {attr_name}(args={args[1:] if args else ()}, kwargs={kwargs})")
        try:
            result = await original_func(*args, **kwargs)
            log.info(f"[TRACE] OK    {attr_name} -> {result}")
            return result
        except Exception as e:
            log.info(f"[TRACE] ERROR {attr_name} -> {type(e).__name__}: {e}")
            raise

    setattr(obj, attr_name, wrapped)


# ------------------------------------------------------------
# We need a live Client instance to call client.LOGGER(...).
# Pyrogram clients register themselves; we grab the first one
# lazily on each log call so we don't need to import Bot.py directly
# (avoids circular imports).
# ------------------------------------------------------------
def _get_any_client():
    try:
        from pyrogram import Client as PyroClient
        # pyrogram keeps a global mapping of running client instances
        for name, instance in getattr(PyroClient, "instances", {}).items():
            return instance
    except Exception:
        pass
    return None


# ------------------------------------------------------------
# PATCH TARGET 1 — Database methods used by the monitor
# ------------------------------------------------------------
try:
    from Database.database import Seishiro

    for method in (
        "get_check_interval",
        "get_monitoring_status",
        "get_manga_source",
        "set_monitoring_status",
        "get_fsub_channels",
        "get_watermark",
    ):
        _wrap(Seishiro, method, _get_any_client)

except Exception as e:
    logging.getLogger(logger_name).error(f"[TRACE] Could not patch Database.database.Seishiro: {e}")


# ------------------------------------------------------------
# PATCH TARGET 2 — MangaDex fetch function
# Adjust the import path / function name below if yours differs.
# ------------------------------------------------------------
try:
    import Plugins.Sites.mangadex as mangadex_module

    # Try common function names — only patches the ones that exist
    for func_name in ("get_latest_chapters", "fetch_latest", "check_new_chapters", "get_chapters"):
        _wrap(mangadex_module, func_name, _get_any_client)

except Exception as e:
    logging.getLogger(logger_name).error(f"[TRACE] Could not patch Plugins.Sites.mangadex: {e}")