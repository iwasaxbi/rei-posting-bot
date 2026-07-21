# CantarellaBots
# Don't Remove Credit
# Telegram Channel @CantarellaBots
# Support group @rexbotschat

from pyrogram import Client, filters, enums
from pyrogram import ContinuePropagation
from Database.database import Seishiro
from Plugins.helper import user_states, get_styled_text
from config import Config
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import asyncio
import logging

logger = logging.getLogger(__name__)


@Client.on_callback_query(filters.regex("^cancel_input$"))
async def cancel_input_cb(client, callback_query):
    user_id = callback_query.from_user.id
    user_states.pop(user_id, None)
    
    buttons = [[InlineKeyboardButton("🔙 back to settings", callback_data="settings_menu")]]
    await callback_query.message.edit_text(
        get_styled_text("❌ Input Cancelled."),
        parse_mode=enums.ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons)
    )


@Client.on_message(filters.private & ~filters.command([
    "start", "help", "settings", "search", "admin",
    "add_admin", "deladmin", "admins",
    "set_watermark", "view_watermark", "rem_watermark",
    "broadcast", "fsub_mode", "add_fsub_chnl", "rem_fsub_chnl", "fsub_chnls", "makepost"]))
async def settings_input_listener(client, message):
    user_id = message.from_user.id
    if user_id not in user_states:
        return

    state_info = user_states[user_id]

    # Guard: some other flows (e.g. search.py's chapter-input) store a plain
    # string in user_states instead of a dict. Only handle dict-based states
    # that belong to this file - let everything else pass through untouched.
    if not isinstance(state_info, dict):
        raise ContinuePropagation

    state = state_info.get("state")
    text_input = message.text.strip() if message.text else ""
    
    try:
        if state == "waiting_caption":
            await Seishiro.set_caption(text_input)
            await message.reply(get_styled_text("✅ Caption Updated Successfully!"), parse_mode=enums.ParseMode.HTML)
            
            curr = await Seishiro.get_caption()
            curr_disp = "Set" if curr else "None"
            text = get_styled_text(
                "<b>Caption</b>\n\n"
                "<b>Format:</b>\n"
                "➥ {manga_title}: Manga Name\n"
                "➥ {chapter_num}: Chapter Number\n"
                "➥ {file_name}: File Name\n\n"
                f"➥ Your Value: {curr_disp}"
            )
            buttons = [
                [
                    InlineKeyboardButton("set / change", callback_data="set_caption_input"),
                    InlineKeyboardButton("delete", callback_data="del_caption_btn")
                ],
                [
                    InlineKeyboardButton("⬅ back", callback_data="settings_menu"),
                    InlineKeyboardButton("❄ close ❄", callback_data="stats_close")
                ]
            ]
            await message.reply(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)

        elif state == "waiting_format":
            await Seishiro.set_format(text_input)
            await message.reply(get_styled_text("✅ File Name Format Updated!"), parse_mode=enums.ParseMode.HTML)

        elif state.startswith("waiting_banner_"):
            num = state.split("_")[-1]
            if message.photo:
                await Seishiro.set_config(f"banner_image_{num}", message.photo.file_id)
                from Plugins.Settings.media_settings import get_banner_menu
                text, markup = await get_banner_menu(client)
                await message.reply(text, reply_markup=markup, parse_mode=enums.ParseMode.HTML)
            else:
                await message.reply("❌ Please send a photo.")
                return

        elif state == "waiting_channel":
            try:
                cid = int(text_input)
                await Seishiro.set_default_channel(cid)
                await message.reply(get_styled_text(f"✅ Upload Channel Set: {cid}"), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid channel ID. Send a number like -100...")
                return

        elif state == "waiting_dump_channel":
            try:
                cid = int(text_input)
                await Seishiro.set_config("dump_channel", cid)
                await message.reply(get_styled_text(f"✅ Dump Channel Set: {cid}"), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid ID.")
                return

        elif state == "waiting_auc_id":
            try:
                cid = int(text_input)
                try:
                    chat = await client.get_chat(cid)
                    title = chat.title
                except Exception as e:
                    await message.reply(f"❌ <b>Error:</b> Bot cannot access channel or invalid ID.\n`{e}`", parse_mode=enums.ParseMode.HTML)
                    return
                
                curr_list = await Seishiro.get_auto_update_channels() or []
                if any(c.get('_id') == cid for c in curr_list):
                     await message.reply("❌ Channel already in auto update list.")
                     return

                if not await Seishiro.add_auto_update_channel(cid, title):
                    await message.reply("❌ Failed to add channel to DB.")
                    return
                
                curr_list = await Seishiro.get_auto_update_channels() or []
                list_text = "\n".join([f"• {c.get('title', 'Unknown')} (`{c.get('_id')}`)" for c in curr_list])
                
                text = get_styled_text(
                    f"✅ Added Auto Update Channel:\n{title} ({cid})\n\n"
                    f"<b>Current List:</b>\n{list_text}"
                )
                buttons = [[InlineKeyboardButton("🔙 back to list", callback_data="header_auto_update_channels")]]
                await message.reply(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid ID format.")
                return

        elif state == "waiting_auc_rem_id":
            try:
                cid = int(text_input)
                if await Seishiro.remove_auto_update_channel(cid):
                     curr_list = await Seishiro.get_auto_update_channels() or []
                     list_text = "\n".join([f"• {c.get('title', 'Unknown')} (`{c.get('_id')}`)" for c in curr_list])
                     if not list_text: 
                         list_text = "None"

                     text = get_styled_text(
                        f"✅ Removed Auto Update Channel: {cid}\n\n"
                        f"<b>Current List:</b>\n{list_text}"
                     )
                     buttons = [[InlineKeyboardButton("🔙 back to list", callback_data="header_auto_update_channels")]]
                     await message.reply(text, reply_markup=InlineKeyboardMarkup(buttons), parse_mode=enums.ParseMode.HTML)
                else:
                     await message.reply("❌ Channel ID not found in list.")
            except ValueError:
                await message.reply("❌ Invalid ID format.")
                return
        
        elif state == "waiting_password":
            if text_input.upper() == "OFF":
                await Seishiro.set_config("pdf_password", None)
                await message.reply(get_styled_text("✅ Password Protection Disabled."), parse_mode=enums.ParseMode.HTML)
            else:
                await Seishiro.set_config("pdf_password", text_input)
                await message.reply(get_styled_text(f"✅ Password Set: {text_input}"), parse_mode=enums.ParseMode.HTML)

        elif state == "waiting_merge_size":
            try:
                size = int(text_input)
                await Seishiro.set_config("merge_size_limit", size)
                await message.reply(get_styled_text(f"✅ Merge Size Limit: {size}MB"), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Send a number.")
                return

        elif state == "waiting_regex":
            await Seishiro.set_config("filename_regex", text_input)
            await message.reply(get_styled_text("✅ Regex Pattern Saved."), parse_mode=enums.ParseMode.HTML)

        elif state == "waiting_update_text":
            await Seishiro.set_config("update_text", text_input)
            await message.reply(get_styled_text("✅ Update Text Saved."), parse_mode=enums.ParseMode.HTML)
            
        elif state == "waiting_interval":
            try:
                val = int(text_input)
                if not (60 <= val <= 3600):
                    await message.reply("❌ Value out of range (60-3600).")
                    return

                if await Seishiro.set_check_interval(val):
                    await message.reply(get_styled_text(f"✅ Check Interval Set: {val}s"), parse_mode=enums.ParseMode.HTML)
                else:
                    await message.reply("❌ Error setting interval.")
            except ValueError:
                await message.reply("❌ Invalid number.")

        elif state == "waiting_fsub_id":
            try:
                cid = int(text_input)
                try:
                    await client.get_chat(cid)
                except Exception:
                    await message.reply("❌ Bot cannot access this channel. Add bot as admin first!")
                    return
                
                await Seishiro.add_fsub_channel(cid)
                await message.reply(get_styled_text(f"✅ FSub Channel Added: {cid}"), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid ID.")

        elif state == "waiting_fsub_rem_id":
            try:
                cid = int(text_input)
                if await Seishiro.remove_fsub_channel(cid):
                     await message.reply(get_styled_text(f"✅ FSub Channel Removed: {cid}"), parse_mode=enums.ParseMode.HTML)
                else:
                     await message.reply("❌ Channel not found in FSub list.")
            except ValueError:
                await message.reply("❌ Invalid ID.")

        elif state == "waiting_wm_text":
            wm = await Seishiro.get_watermark() or {}
            await Seishiro.set_watermark(
                text=text_input,
                position=wm.get("position", "bottom-right"),
                color=wm.get("color", "#FFFFFF"),
                opacity=wm.get("opacity", 128),
                font_size=wm.get("font_size", 20)
            )
            await message.reply(get_styled_text("✅ Watermark Text Updated!"), parse_mode=enums.ParseMode.HTML)

        elif state == "waiting_wm_color":
            if not text_input.startswith("#") or len(text_input) not in [4, 7]:
                 await message.reply("❌ Invalid format. Use #rrggbb (e.g. #ff0000).")
                 return
            
            wm = await Seishiro.get_watermark() or {}
            await Seishiro.set_watermark(
                text=wm.get("text", "Default"),
                position=wm.get("position", "bottom-right"),
                color=text_input,
                opacity=wm.get("opacity", 128),
                font_size=wm.get("font_size", 20)
            )
            await message.reply(get_styled_text(f"✅ Color Set: {text_input}"), parse_mode=enums.ParseMode.HTML)

        elif state == "waiting_wm_opacity":
            try:
                op = int(text_input)
                if not (0 <= op <= 255): 
                    raise ValueError
                
                wm = await Seishiro.get_watermark() or {}
                await Seishiro.set_watermark(
                    text=wm.get("text", "Default"),
                    position=wm.get("position", "bottom-right"),
                    color=wm.get("color", "#FFFFFF"),
                    opacity=op,
                    font_size=wm.get("font_size", 20)
                )
                await message.reply(get_styled_text(f"✅ Opacity Set: {op}"), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid number (0-255).")

        elif state == "waiting_deltimer":
            try:
                val = int(text_input)
                await Seishiro.set_del_timer(val)
                await message.reply(get_styled_text(f"✅ Delete Timer Set: {val}s"), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid number.")

        elif state == "waiting_thumb":
            if message.photo:
                await Seishiro.set_config("custom_thumbnail", message.photo.file_id)
                await message.reply(get_styled_text("✅ Custom Thumbnail Set!"), parse_mode=enums.ParseMode.HTML)
            else:
                await message.reply("❌ Please send a photo.")
                return

        elif state in ["waiting_channel_stickers", "waiting_update_sticker"]:
            val = None
            if message.sticker:
                val = message.sticker.file_id
            elif text_input and len(text_input) > 10: 
                val = text_input
            
            if not val:
                await message.reply("❌ Invalid input. Please send a sticker or a valid file ID string.")
                return

            key = state.replace("waiting_", "")
            await Seishiro.set_config(key, val)
            await message.reply(get_styled_text(f"✅ {key.replace('_', ' ').title()} Saved.\nID: `{val}`"), parse_mode=enums.ParseMode.HTML)

        elif state == "waiting_add_admin":
            try:
                new_admin_id = int(text_input)
                await Seishiro.add_admin(new_admin_id)
                await message.reply(get_styled_text(f"✅ User {new_admin_id} added as Admin."), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid user ID.")
            except Exception as e:
                await message.reply(f"❌ Error: {e}")

        elif state == "waiting_del_admin":
            try:
                del_id = int(text_input)
                if del_id == Config.USER_ID:
                    await message.reply("❌ Cannot remove owner.")
                else:
                    await Seishiro.remove_admin(del_id)
                    await message.reply(get_styled_text(f"✅ User {del_id} removed from Admins."), parse_mode=enums.ParseMode.HTML)
            except ValueError:
                await message.reply("❌ Invalid user ID.")
            except Exception as e:
                await message.reply(f"❌ Error: {e}")

        elif state == "waiting_broadcast_msg":
             try:
                status_msg = await message.reply("🚀 Preparing broadcast...")
                all_users = await Seishiro.get_all_users() or []
                total = len(all_users)
                successful, unsuccessful = 0, 0
                
                for idx, target_user_id in enumerate(all_users, start=1):
                    try:
                        await message.copy(chat_id=target_user_id)
                        successful += 1
                    except Exception:
                        unsuccessful += 1
                        
                    if idx % 20 == 0:
                        try:
                            await status_msg.edit(f"🚀 Broadcasting... {successful + unsuccessful}/{total} sent.")
                        except Exception:
                            pass
                    await asyncio.sleep(0.05) # Safe gap against flood limits
                
                await status_msg.edit(
                    f"✅ **Broadcast Complete**\n\n"
                    f"👥 Total: {total}\n"
                    f"✅ Sent: {successful}\n"
                    f"❌ Failed: {unsuccessful}"
                )
             except Exception as e:
                await message.reply(f"❌ Broadcast error: {e}")

        elif state == "waiting_ban_id":
            try:
                target_id = int(text_input)
                if target_id == Config.USER_ID or target_id == message.from_user.id:
                     await message.reply("❌ Cannot ban owner or self.")
                else:
                    if await Seishiro.ban_user(target_id):
                        await message.reply(get_styled_text(f"🚫 User {target_id} has been BANNED."), parse_mode=enums.ParseMode.HTML)
                    else:
                        await message.reply("❌ Failed to ban user.")
            except ValueError:
                await message.reply("❌ Invalid user ID.")

        elif state == "waiting_unban_id":
            try:
                target_id = int(text_input)
                if await Seishiro.unban_user(target_id):
                    await message.reply(get_styled_text(f"✅ User {target_id} has been UNBANNED."), parse_mode=enums.ParseMode.HTML)
                else:
                    await message.reply("❌ Failed to unban user.")
            except ValueError:
                await message.reply("❌ Invalid user ID.")

    except Exception as e:
        logger.error(f"Error handling state {state}: {e}", exc_info=True)
        await message.reply(f"❌ Error: {e}")
    finally:
        user_states.pop(user_id, None)