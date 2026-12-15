# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

import logging
import asyncio
import os
from pyrogram import Client, filters, enums
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from pyrogram.errors import (
    FloodWait,
    UserIsBlocked,
    InputUserDeactivated,
    PeerIdInvalid,
    UserIdInvalid,
    ChatIdInvalid,
)

from config import Config
from database.database import Seishiro
from Plugins.helper import admin, check_ban, get_styled_text, user_states

logger = logging.getLogger(__name__)


@Client.on_message(filters.command("add_admin") & filters.private & admin)
async def add_admin_handler(client, message):
    try:
        logger.info(f"Add admin command from {message.from_user.id}")
        if len(message.command) != 2:
            return await message.reply("<b>Usage: /add_admin <user_id></b>", parse_mode=enums.ParseMode.HTML)

        user_id = int(message.command[1])
        await Seishiro.add_admin(user_id)
        await message.reply(f"<b>✅ User {user_id} added as admin</b>", parse_mode=enums.ParseMode.HTML)
        logger.info(f"User {user_id} added as admin by {message.from_user.id}")
    except ValueError:
        await message.reply("<b>Invalid user ID format</b>", parse_mode=enums.ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error adding admin: {e}")
        await message.reply(f"❌ Error: {str(e)}")


@Client.on_message(filters.command("deladmin") & filters.private & admin)
async def del_admin_handler(client, message):
    try:
        logger.info(f"Del admin command from {message.from_user.id}")
        if len(message.command) != 2:
            return await message.reply("<b>Usage: /deladmin <user_id></b>", parse_mode=enums.ParseMode.HTML)

        user_id = int(message.command[1])
        if user_id == Config.USER_ID:
            return await message.reply("<b>❌ Cannot remove server owner</b>", parse_mode=enums.ParseMode.HTML)

        await Seishiro.remove_admin(user_id)
        await message.reply(f"<b>✅ User {user_id} removed from admins</b>", parse_mode=enums.ParseMode.HTML)
        logger.info(f"User {user_id} removed from admins by {message.from_user.id}")
    except ValueError:
        await message.reply("<b>Invalid user ID format</b>", parse_mode=enums.ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error removing admin: {e}")
        await message.reply(f"❌ Error: {str(e)}")


@Client.on_message(filters.command("admins") & filters.private & admin)
async def view_admins_handler(client, message):
    try:
        admins = await Seishiro.get_admins()
        text = "<b>👮‍♂️ Admin List:</b>\n\n"
        text += f"• `{Config.USER_ID}` (Owner)\n"
        for uid in admins:
            text += f"• `{uid}`\n"
        await message.reply(text, parse_mode=enums.ParseMode.HTML)
    except Exception as e:
        logger.error(f"Error listing admins: {e}")
        await message.reply(f"❌ Error: {str(e)}")


# ==========================================
# ◈ LIVE /users STATUS CHECK (ADMIN ONLY)
# ==========================================
@Client.on_message(filters.command("users") & filters.private & admin)
async def get_users_list(client, message):
    try:
        status = await message.reply(
            "<blockquote>◈ <i>Checking live user status...</i></blockquote>",
            parse_mode=enums.ParseMode.HTML
        )

        raw_users = await Seishiro.get_all_users()
        user_ids = []
        for uid in raw_users or []:
            try:
                user_ids.append(int(uid))
            except (TypeError, ValueError):
                continue

        total = len(user_ids)
        if total == 0:
            await status.edit_text(
                "0 Users in database\n\n"
                "✅ Active: 0\n"
                "🚫 Blocked/Deleted: 0\n"
                "👻 Never started bot: 0"
            )
            return

        sem = asyncio.Semaphore(10)

        async def probe_user(uid: int) -> str:
            async with sem:
                for attempt in range(2):
                    try:
                        await client.send_chat_action(uid, enums.ChatAction.TYPING)
                        return "active"
                    except FloodWait as e:
                        await asyncio.sleep(int(getattr(e, "value", 3)) + 1)
                        if attempt == 1:
                            return "active"
                    except (UserIsBlocked, InputUserDeactivated):
                        return "blocked"
                    except (PeerIdInvalid, UserIdInvalid, ChatIdInvalid):
                        return "never_started"
                    except Exception as err:
                        err_text = str(err).upper()
                        if "BLOCKED" in err_text or "DEACTIVATED" in err_text:
                            return "blocked"
                        if "PEER_ID_INVALID" in err_text or "INITIATE" in err_text:
                            return "never_started"
                        return "never_started"
                return "never_started"

        active = 0
        blocked = 0
        never_started = 0

        batch_size = 50
        for i in range(0, total, batch_size):
            batch = user_ids[i:i + batch_size]
            results = await asyncio.gather(*(probe_user(uid) for uid in batch))
            for res in results:
                if res == "active":
                    active += 1
                elif res == "blocked":
                    blocked += 1
                else:
                    never_started += 1

            if i + batch_size < total:
                await asyncio.sleep(0.3)

        await status.edit_text(
            f"{total} Users in database\n\n"
            f"✅ Active: {active}\n"
            f"🚫 Blocked/Deleted: {blocked}\n"
            f"👻 Never started bot: {never_started}"
        )

    except Exception as e:
        logger.error(f"Error in /users command: {e}")
        await message.reply(f"❌ Runtime Error: {str(e)}")


# ==========================================
# ◈ ONE-TIME /sync_users RECOVERY (ADMIN ONLY)
# ==========================================
@Client.on_message(filters.command("sync_users") & filters.private & admin)
async def sync_users_handler(client, message):
    try:
        status = await message.reply(
            "<blockquote>◈ <i>Scanning MongoDB collections for unrecorded user IDs...</i></blockquote>",
            parse_mode=enums.ParseMode.HTML
        )

        discovered_ids = set()

        # 1. Request Force-Sub channel arrays
        async for doc in Seishiro.rqst_fsub_Channel_data.find({}, {"user_ids": 1}):
            for uid in doc.get("user_ids", []) or []:
                if isinstance(uid, int) and uid > 0:
                    discovered_ids.add(uid)

        # 2. Collections where integer _id represents a Telegram user ID
        id_collections = [
            Seishiro.admins_data,
            Seishiro.ban_data,
            Seishiro.channel_data,
            Seishiro.rename_format,
            Seishiro.thumb_data,
            Seishiro.caption_format,
            Seishiro.database["watermark_config"],
        ]
        for col in id_collections:
            async for doc in col.find({}, {"_id": 1}):
                uid = doc.get("_id")
                if isinstance(uid, int) and uid > 0:
                    discovered_ids.add(uid)

        if Config.USER_ID and int(Config.USER_ID) > 0:
            discovered_ids.add(int(Config.USER_ID))

        existing_ids = set(await Seishiro.get_all_users())
        missing_ids = sorted(discovered_ids - existing_ids)

        imported = 0
        for uid in missing_ids:
            user_doc = Seishiro.new_user(uid)
            user_doc.pop("_id", None)
            res = await Seishiro.user_data.update_one(
                {"_id": uid},
                {"$setOnInsert": user_doc},
                upsert=True
            )
            if res.upserted_id is not None:
                imported += 1

        new_total = await Seishiro.total_users_count()
        await status.edit_text(
            f"<b>✅ User Sync Complete</b>\n\n"
            f"• <b>Scanned IDs found:</b> <code>{len(discovered_ids)}</code>\n"
            f"• <b>Newly imported:</b> <code>{imported}</code>\n"
            f"• <b>Total Users in DB:</b> <code>{new_total}</code>",
            parse_mode=enums.ParseMode.HTML
        )
    except Exception as e:
        logger.error(f"Error in /sync_users command: {e}")
        await message.reply(f"❌ Runtime Error: {str(e)}")


@Client.on_message(filters.command("set_watermark") & filters.private & admin)
async def set_watermark_msg(client: Client, message: Message):
    try:
        if len(message.command) < 2:
            await message.reply_text(
                "💧 **Set Watermark**\n\n"
                "**Usage:**\n"
                "`/set_watermark <text> <position> <color> <opacity> <fontsize>`\n\n"
                "**Example:**\n"
                "`/set_watermark {manga_name} ch-{chapter} center #ff0000 100 30`\n\n"
                "**Parameters:**\n"
                "• position: `top-left`, `top-right`, `bottom-left`, `bottom-right`, `center` (default: bottom-right)\n"
                "• color: Hex code like `#ffffff` (default: white)\n"
                "• opacity: 0-255 (default: 128)\n"
                "• font size: 10-100 (default: 20)",
                parse_mode=enums.ParseMode.MARKDOWN
            )
            return

        args = message.text.split()
        args.pop(0)

        position = "bottom-right"
        color = "#FFFFFF"
        opacity = 128
        font_size = 20
        valid_positions = ["top-left", "top-right", "bottom-left", "bottom-right", "center"]

        if len(args) > 1 and args[-1].isdigit():
            val = int(args[-1])
            if 10 <= val <= 100:
                font_size = val
                args.pop()

        if len(args) > 1 and args[-1].isdigit():
            val = int(args[-1])
            if 0 <= val <= 255:
                opacity = val
                args.pop()

        if len(args) > 1 and args[-1].startswith("#") and len(args[-1]) == 7:
            color = args[-1]
            args.pop()

        if len(args) > 1 and args[-1] in valid_positions:
            position = args[-1]
            args.pop()

        text = " ".join(args)
        if not text:
            await message.reply_text("❌ Watermark text is missing.")
            return

        success = await Seishiro.set_watermark(text, position, color, opacity, font_size)
        if success:
            await message.reply_text(
                f"✅ Watermark set successfully!\n\n"
                f"**Text:** `{text}`\n"
                f"**Position:** `{position}`\n"
                f"**Color:** `{color}`\n"
                f"**Opacity:** `{opacity}/255` ({int((opacity/255)*100)}%)\n"
                f"**Font Size:** `{font_size}`\n\n"
                "💧 Applied on all incoming rendering queues.",
                parse_mode=enums.ParseMode.MARKDOWN
            )
        else:
            await message.reply_text("❌ Failed to commit config to database.")

    except Exception as e:
        logger.error(f"Error in set_watermark: {e}", exc_info=True)
        await message.reply_text(f"❌ Error: {str(e)}")


@Client.on_message(filters.command("view_watermark") & filters.private & admin)
async def view_watermark_msg(client: Client, message: Message):
    try:
        current_wm = await Seishiro.get_watermark()
        if current_wm:
            await message.reply_text(
                f"💧 **Current Watermark Configuration:**\n\n"
                f"**Text:** `{current_wm['text']}`\n"
                f"**Position:** `{current_wm['position']}`\n"
                f"**Color:** `{current_wm['color']}`\n"
                f"**Opacity:** `{current_wm['opacity']}`\n"
                f"**Font Size:** `{current_wm['font_size']}`\n\n"
                "Use /set_watermark to update or /rem_watermark to drop configuration.",
                parse_mode=enums.ParseMode.MARKDOWN
            )
        else:
            await message.reply_text("❌ No watermark runtime profile configured.")
    except Exception as e:
        await message.reply_text(f"❌ Failed to parse config: {str(e)}")


@Client.on_message(filters.command("rem_watermark") & filters.private & admin)
async def rem_watermark_msg(client: Client, message: Message):
    try:
        success = await Seishiro.delete_watermark()
        if success:
            await message.reply_text("✅ Engine configuration dropped. Watermark disabled.")
        else:
            await message.reply_text("❌ Failed to drop configuration.")
    except Exception as e:
        await message.reply_text(f"❌ Database error: {str(e)}")


@Client.on_message(filters.command("broadcast") & filters.private & admin)
async def broadcast_handler(client: Client, m: Message):
    try:
        if not m.reply_to_message and len(m.command) < 2:
            return await m.reply("Reply to a message or provide text.\nUsage: `/broadcast <context>`")

        all_users = await Seishiro.get_all_users()
        total = len(all_users)
        successful = 0
        unsuccessful = 0

        status = await m.reply(f"🚀 Initializing parallel broadcast processing for {total} targets...")

        for idx, user_id in enumerate(all_users, 1):
            try:
                if m.reply_to_message:
                    await m.reply_to_message.copy(chat_id=user_id)
                else:
                    text = m.text.split(None, 1)[1]
                    await client.send_message(user_id, text)
                successful += 1
            except FloodWait as e:
                await asyncio.sleep(e.value + 1)
                try:
                    if m.reply_to_message:
                        await m.reply_to_message.copy(chat_id=user_id)
                    else:
                        await client.send_message(user_id, m.text.split(None, 1)[1])
                    successful += 1
                except Exception:
                    unsuccessful += 1
            except (UserIsBlocked, InputUserDeactivated):
                unsuccessful += 1
            except Exception:
                unsuccessful += 1

            if idx % 10 == 0:
                await asyncio.sleep(0.5)

            if idx % 25 == 0:
                try:
                    await status.edit(f"🚀 Distributing payload: {idx}/{total} processed...")
                except Exception:
                    pass

        await status.edit(
            f"✅ **Broadcast Task Completed**\n\n"
            f"👥 **Total Targets:** `{total}`\n"
            f"✅ **Dispatched Successfully:** `{successful}`\n"
            f"❌ **Dropped/Failed:** `{unsuccessful}`"
        )
    except Exception as e:
        logger.error(f"Broadcast System Failure: {e}")
        await m.reply(f"❌ Runtime Error: {str(e)}")


@Client.on_message(filters.command("fsub_mode") & filters.private & admin)
async def fsub_mode(client: Client, message: Message):
    try:
        channels = await Seishiro.get_fsub_channels()
    except Exception:
        try:
            channels = await Seishiro.show_channels()
        except Exception:
            channels = []

    buttons = []
    for cid in channels:
        try:
            chat = await client.get_chat(cid)
            mode = await Seishiro.get_channel_mode(cid)
            status = "🟢" if mode == "on" else "🔴"
            buttons.append([InlineKeyboardButton(f"{status} {chat.title}", callback_data=f"rfs_ch_{cid}")])
        except Exception:
            continue

    if not buttons:
        buttons.append([InlineKeyboardButton("No Channels Configured", callback_data="no_channels")])

    await message.reply_text(
        "Select an active endpoint to toggle force-subscription configuration:",
        reply_markup=InlineKeyboardMarkup(buttons + [[InlineKeyboardButton("Close Menu", callback_data="close_admin")]])
    )


@Client.on_message(filters.command("add_fsub_chnl") & filters.private & admin)
async def add_fsub(client: Client, message: Message):
    try:
        if len(message.command) != 2:
            return await message.reply("Usage: /add_fsub_chnl <channel_id>")

        cid = int(message.command[1])
        try:
            chat = await client.get_chat(cid)
        except Exception:
            return await message.reply("❌ Bot needs permission parameters inside target channel.")

        await Seishiro.add_fsub_channel(cid)
        await message.reply(f"✅ Route defined successfully for target: {chat.title}")
    except Exception as e:
        await message.reply(f"❌ Pipeline Hook Failure: {e}")


@Client.on_message(filters.command("rem_fsub_chnl") & filters.private & admin)
async def rem_fsub(client: Client, message: Message):
    try:
        if len(message.command) != 2:
            return await message.reply("Usage: /rem_fsub_chnl <channel_id>")

        cid = int(message.command[1])
        await Seishiro.remove_fsub_channel(cid)
        await message.reply("✅ Channel dropped from mandatory tracking array.")
    except Exception as e:
        await message.reply(f"❌ Request execution failed: {e}")


@Client.on_message(filters.command("fsub_chnls") & filters.private & admin)
async def view_fsub(client: Client, message: Message):
    try:
        channels = await Seishiro.get_fsub_channels()
    except Exception:
        try:
            channels = await Seishiro.show_channels()
        except Exception:
            channels = []

    if not channels:
        return await message.reply("No target routing configured.")

    text = "<b>📢 Force-Sub Active Targets:</b>\n"
    for cid in channels:
        try:
            chat = await client.get_chat(cid)
            text += f"• {chat.title} (`{cid}`)\n"
        except Exception:
            text += f"• Inaccessible Entity (`{cid}`)\n"

    await message.reply(text, parse_mode=enums.ParseMode.HTML)


@Client.on_callback_query(filters.regex(r"^(rfs_|fsub_back|close_admin)"))
async def fsub_settings_callback(client: Client, callback_query):
    cb_data = callback_query.data

    if cb_data == "close_admin":
        await callback_query.message.delete()
        return

    if cb_data.startswith("rfs_ch_"):
        cid = int(cb_data.split("_")[2])
        try:
            chat = await client.get_chat(cid)
            mode = await Seishiro.get_channel_mode(cid)
            status = "ON" if mode == "on" else "OFF"
            new_mode = "off" if mode == "on" else "on"
            buttons = [
                [InlineKeyboardButton(f"ForceSub Mode {'OFF' if mode == 'on' else 'ON'}",
                                      callback_data=f"rfs_toggle_{cid}_{new_mode}")],
                [InlineKeyboardButton("Back", callback_data="fsub_back")]
            ]
            await callback_query.message.edit_text(
                f"Channel Endpoint: {chat.title}\nStatus: {status}",
                reply_markup=InlineKeyboardMarkup(buttons)
            )
        except Exception:
            await callback_query.answer("Failed to establish channel pipeline", show_alert=True)

    elif cb_data.startswith("rfs_toggle_"):
        parts = cb_data.split("_")[2:]
        cid = int(parts[0])
        action = parts[1]
        mode = "on" if action == "on" else "off"

        await Seishiro.set_channel_mode(cid, mode)
        await callback_query.answer(f"System sync complete. Force-Sub: {mode.upper()}")

        chat = await client.get_chat(cid)
        status = "ON" if mode == "on" else "OFF"
        new_mode = "off" if mode == "on" else "on"
        buttons = [
            [InlineKeyboardButton(f"ForceSub Mode {'OFF' if mode == 'on' else 'ON'}",
                                  callback_data=f"rfs_toggle_{cid}_{new_mode}")],
            [InlineKeyboardButton("Back", callback_data="fsub_back")]
        ]
        await callback_query.message.edit_text(
            f"Channel Endpoint: {chat.title}\nStatus: {status}",
            reply_markup=InlineKeyboardMarkup(buttons)
        )

    elif cb_data == "fsub_back":
        try:
            channels = await Seishiro.get_fsub_channels()
        except Exception:
            try:
                channels = await Seishiro.show_channels()
            except Exception:
                channels = []

        buttons = []
        for cid in channels:
            try:
                chat = await client.get_chat(cid)
                mode = await Seishiro.get_channel_mode(cid)
                status = "🟢" if mode == "on" else "🔴"
                buttons.append([InlineKeyboardButton(f"{status} {chat.title}", callback_data=f"rfs_ch_{cid}")])
            except Exception:
                continue

        if not buttons:
            buttons.append([InlineKeyboardButton("No Channels Configured", callback_data="no_channels")])

        await callback_query.message.edit_text(
            "Select an active endpoint to toggle force-subscription configuration:",
            reply_markup=InlineKeyboardMarkup(buttons + [[InlineKeyboardButton("Close Menu", callback_data="close_admin")]])
        )