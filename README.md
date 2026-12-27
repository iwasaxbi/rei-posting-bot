<h2 align="center">───「 ʀᴇɪ ᴘᴏsᴛɪɴɢ ʙᴏᴛ — ʙʏ ᴀxʙɪ 」───</h2>

<p align="center">
  <img src="[https://img.shields.io/badge/REPO-OPEN_SOURCE-22c55e?style=for-the-badge&logo=github&labelColor=111114](https://img.shields.io/badge/REPO-OPEN_SOURCE-22c55e?style=for-the-badge&logo=github&labelColor=111114)" alt="Open Source Repo">
  <img src="[https://img.shields.io/badge/STATUS-ACTIVE-22c55e?style=for-the-badge&labelColor=111114](https://img.shields.io/badge/STATUS-ACTIVE-22c55e?style=for-the-badge&labelColor=111114)" alt="Status">
  <img src="[https://img.shields.io/badge/SCHEDULER-30_DAY_IST-229ED9?style=for-the-badge&logo=telegram&logoColor=white&labelColor=111114](https://img.shields.io/badge/SCHEDULER-30_DAY_IST-229ED9?style=for-the-badge&logo=telegram&logoColor=white&labelColor=111114)" alt="30-Day Scheduler">
</p>

<p align="center">
  <img src="[https://img.shields.io/badge/PYTHON_3.10+-111114?style=for-the-badge&logo=python&logoColor=FFD43B](https://img.shields.io/badge/PYTHON_3.10+-111114?style=for-the-badge&logo=python&logoColor=FFD43B)" alt="Python">
  <img src="[https://img.shields.io/badge/AIOGRAM_3-111114?style=for-the-badge&logo=telegram&logoColor=26A5E4](https://img.shields.io/badge/AIOGRAM_3-111114?style=for-the-badge&logo=telegram&logoColor=26A5E4)" alt="Aiogram 3">
  <img src="[https://img.shields.io/badge/MONGODB-111114?style=for-the-badge&logo=mongodb&logoColor=47A248](https://img.shields.io/badge/MONGODB-111114?style=for-the-badge&logo=mongodb&logoColor=47A248)" alt="MongoDB">
  <img src="[https://img.shields.io/badge/DOCKER-111114?style=for-the-badge&logo=docker&logoColor=2496ED](https://img.shields.io/badge/DOCKER-111114?style=for-the-badge&logo=docker&logoColor=2496ED)" alt="Docker">
</p>

---

<h3 align="center">ᴅᴇᴘʟᴏʏᴍᴇɴᴛ ᴍᴇᴛʜᴏᴅꜱ</h3>

<p align="center"><b>─「 ᴅᴇᴘʟᴏʏ ᴏɴ ʀᴇɴᴅᴇʀ / ᴠᴘꜱ / ᴅᴏᴄᴋᴇʀ 」─</b></p>

<p align="center">
  <a href="[https://render.com/deploy?repo=https://github.com/iwasaxbi/rei-posting-bot](https://render.com/deploy?repo=https://github.com/iwasaxbi/rei-posting-bot)">
    <img src="[https://img.shields.io/badge/DEPLOY%20ON%20RENDER-000000?style=for-the-badge&logo=render&logoColor=white](https://img.shields.io/badge/DEPLOY%20ON%20RENDER-000000?style=for-the-badge&logo=render&logoColor=white)" alt="Deploy on Render" height="38">
  </a>
</p>

<p align="center"><b>─「 ᴀᴜᴛᴏᴍᴀᴛɪᴏɴ & ᴅɪꜱᴀꜱᴛᴇʀ ʀᴇᴄᴏᴠᴇʀʏ 」─</b></p>

---

<details>
<summary><b>▸ ꜰᴇᴀᴛᴜʀᴇꜱ ᴀɴᴅ ᴀʀᴄʜɪᴛᴇᴄᴛᴜʀᴇ :</b></summary>
<br>

- **Automated Scraping & HD PDF Pipeline:** Bulk-queue up to 30 Manhwa URLs (`hentai20`, `hentai18`, `manhwa18`) with automatic duplicate detection, background PDF generation, and Private DB Channel dumping.
- **30-Day Dual-Engine Scheduler (IST):** Configure custom 12-hour AM/PM posting slots with pause/resume controls and live queue stock forecasting.
- **Ongoing Chapter Tracker:** Automatically checks tracked series on a configurable interval, dumps new chapters, and posts updates to your Updates Channel.
- **Custom Banner Engine:** Built-in Classic & Polaroid banner generator with live `/banner` preview and per-title custom banner overrides.
- **Master Post DB-Channel Architecture:** Every published post is mirrored to a Private DB Channel, powering both FileStore Bot banners and full channel recovery.
- **Disaster Recovery Engine:**
  - **Streaming DB Backups:** Automatic weekly + manual `/backup` `.ndjson.gz` MongoDB exports delivered straight to your Log Channel (OOM-safe for 1 GB RAM VPS).
  - **Resumable `/rebuild_channel`:** Reconstructs your entire Main Channel from the DB Channel with MongoDB checkpoints, live caption overrides, and FloodWait-safe pacing.
- **Zero-Flicker Monochrome Admin UI:** In-place media edits, role-based Telegram command menus, RAM-cached photo pools, and live `/sysinfo` & `/stats` monitoring.

</details>

<details>
<summary><b>▸ ᴇɴᴠɪʀᴏɴᴍᴇɴᴛ ᴠᴀʀɪᴀʙʟᴇꜱ :</b></summary>
<br>

**Required Variables (`.env` or Server Env)**
| Variable | Description |
| :--- | :--- |
| `BOT_TOKEN` | Your Telegram Bot Token from `@BotFather` |
| `OWNER_ID` | Numeric Telegram User ID of the Bot Owner |
| `DB_URL` | Your MongoDB Connection URI |

**Optional Variables (Configurable via `/settings` as well)**
| Variable | Description |
| :--- | :--- |
| `DB_NAME` | MongoDB database name (default: `rei_posting_bot`) |
| `MAIN_CHANNEL_ID` | Target Main Channel ID |
| `UPDATES_CHANNEL_ID` | Ongoing Updates Channel ID |
| `DB_CHANNEL_ID` | Private DB / Dump Channel ID |
| `LOG_CHANNEL_ID` | Private Log & Backup Channel ID |
| `CHANNEL_BRAND_NAME` | Brand name displayed on posts & banners |
| `MAIN_CHANNEL_URL` | Public/invite link to your Main Channel |
| `FILESTORE_BOT_USERNAME` | Companion FileStore Bot username (without `@`) |
| `REDIRECT_BASE_URL` | Optional redirector base URL for deep links |
| `ONGOING_CHECK_INTERVAL_HOURS` | Ongoing tracker interval in hours (default: `3`) |
| `PORT` | Health-check web server port (default: `8080`) |

</details>

<details>
<summary><b>▸ ᴀᴅᴍɪɴ ᴄᴏᴍᴍᴀɴᴅꜱ :</b></summary>
<br>

| Command | Description |
| :--- | :--- |
| `/start` | Open the interactive Admin Control Panel |
| `/add` | Bulk-add Manhwa URLs to the posting queue |
| `/queue` | View & manage queued Manhwas |
| `/scheduler` | Manage 30-day IST posting slots |
| `/ongoing` | View & force-check tracked ongoing series |
| `/banner` | Preview Classic / Polaroid banners |
| `/backup` | Trigger a manual streaming MongoDB backup |
| `/rebuild_channel` | Rebuild Main Channel from Private DB Channel |
| `/stats` / `/sysinfo` | Live pipeline metrics & VPS resource usage |
| `/settings` | Configure channels, redirector & photo pools |
| `/addadmin` / `/deladmin` | Manage authorized admins (Owner only) |
| `/setcmds` | Force-refresh Telegram role-based command menus |

</details>

<details>
<summary><b>▸ ᴅᴇᴘʟᴏʏᴍᴇɴᴛ & ʟᴏᴄᴀʟ ꜱᴇᴛᴜᴘ :</b></summary>
<br>

**1. Clone & Configure**

```bash
git clone https://github.com/iwasaxbi/rei-posting-bot.git
cd rei-posting-bot
cp .env.example .env
nano .env
```

**2. Run with Docker Compose (Recommended for VPS)**

```bash
docker compose up -d --build
```

**3. Run Locally (Python)**

```bash
pip install -r requirements.txt
python Bot.py
```

</details>

---

<p align="center"><b>✦ ʙᴜɪʟᴛ ꜰᴏʀ ꜱᴘᴇᴇᴅ, ᴀᴜᴛᴏᴍᴀᴛɪᴏɴ & ᴢᴇʀᴏ ᴅᴏᴡɴᴛɪᴍᴇ ✦</b></p>
