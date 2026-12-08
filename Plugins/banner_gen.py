# ==========================================
# ◈ STANDALONE HD BANNER GENERATOR (/banner)
# ==========================================

from Plugins.banner_gen import generate_dual_banner


def _resolve_manga_link(url: str):
    """Map a manga URL to (source_name, manga_id) using active SITES."""
    url = url.strip().rstrip("/")
    lower = url.lower()

    if "hentai20" in lower and "Hentai20" in SITES:
        m = re.search(r"/manga/([^/?#]+)", url)
        if m:
            return "Hentai20", m.group(1)

    if "mangadex.org" in lower and "MangaDex" in SITES:
        m = re.search(r"/title/([0-9a-fA-F-]{36})", url)
        if m:
            return "MangaDex", m.group(1)

    if "manhwa18" in lower and "Manhwa18" in SITES:
        m = re.search(r"/(?:manga|webtoon)/([^/?#]+)", url)
        if m:
            return "Manhwa18", m.group(1)

    if "hentai18" in lower and "Hentai18" in SITES:
        m = re.search(r"/(?:manga|webtoon)/([^/?#]+)", url)
        if m:
            return "Hentai18", m.group(1)

    return None, None


@Client.on_message(filters.command("banner") & filters.private)
async def banner_command_handler(client, message):
    if not await check_share_gate(message.from_user.id):
        await _send_lock_message(client, message.from_user.id)
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.reply(
            "<b>Usage:</b> <code>/banner &lt;manga_link&gt;</code>\n"
            "<i>Generates and returns an uncompressed 1600x900 HD editorial banner.</i>",
            parse_mode=enums.ParseMode.HTML,
        )
        return

    url = parts[1].strip()
    source, manga_id = _resolve_manga_link(url)
    if not source or not manga_id:
        await message.reply(
            "❌ <b>Unsupported or invalid manga link.</b>\n"
            f"Active sources: <code>{', '.join(SITES.keys())}</code>",
            parse_mode=enums.ParseMode.HTML,
        )
        return

    status_msg = await message.reply("<i>Generating HD banner...</i>", parse_mode=enums.ParseMode.HTML)

    try:
        api_class = get_api_class(source)
        async with api_class(Config) as api:
            info = await api.get_manga_info(manga_id)
            source_headers = getattr(api, "headers", None)

        if not info or not info.get("cover_url"):
            await status_msg.edit_text("❌ Could not fetch manga info or cover image.")
            return

        title = info.get("title", "Unknown Title")
        raw_genres = info.get("genres", [])
        genres_str = ", ".join(raw_genres) if isinstance(raw_genres, list) else str(raw_genres or "")
        synopsis = info.get("description", "") or ""

        with tempfile.TemporaryDirectory() as tmp_dir:
            cover_path = Path(tmp_dir) / "cover.jpg"
            async with Downloader(Config) as downloader:
                ok = await downloader.download_cover(info["cover_url"], cover_path, headers=source_headers)

            if not ok or not cover_path.exists():
                await status_msg.edit_text("❌ Failed to download HD cover image.")
                return

            banner_buf = await generate_dual_banner(
                cover_path=str(cover_path),
                title=title,
                genres=genres_str,
                synopsis=synopsis,
            )

        if not banner_buf:
            await status_msg.edit_text("❌ Banner rendering failed.")
            return

        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", title).strip("_")[:50] or "banner"
        banner_buf.name = f"{safe_name}_banner.jpg"

        await client.send_document(
            chat_id=message.chat.id,
            document=banner_buf,
            caption=f"<b>{title}</b>",
            parse_mode=enums.ParseMode.HTML,
        )
        await status_msg.delete()

    except Exception as e:
        logger.error(f"/banner command failed: {e}", exc_info=True)
        await status_msg.edit_text(f"❌ Banner error: <code>{e}</code>", parse_mode=enums.ParseMode.HTML)
    finally:
        gc.collect()