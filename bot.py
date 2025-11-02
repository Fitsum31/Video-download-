# bot.py
import os
import sqlite3
import asyncio
import shutil
from datetime import datetime
from pathlib import Path
import validators
import logging

from yt_dlp import YoutubeDL
from telegram import Update, InputFile
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler, MessageHandler, filters

import config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Ensure download folder
Path(config.DOWNLOAD_FOLDER).mkdir(parents=True, exist_ok=True)

DB = config.DATABASE_PATH

# --- DB helpers ---
def init_db():
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        coins INTEGER DEFAULT 0,
        referred_by INTEGER,
        joined INTEGER DEFAULT 0
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS stats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        url TEXT,
        size INTEGER,
        timestamp TEXT
    )''')
    conn.commit()
    conn.close()

def get_user(user_id):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT user_id, coins, referred_by, joined FROM users WHERE user_id=?', (user_id,))
    r = c.fetchone()
    if not r:
        c.execute('INSERT INTO users(user_id, coins) VALUES(?,?)', (user_id,0))
        conn.commit()
        c.execute('SELECT user_id, coins, referred_by, joined FROM users WHERE user_id=?', (user_id,))
        r = c.fetchone()
    conn.close()
    return r

def add_coins(user_id, amount):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('UPDATE users SET coins = coins + ? WHERE user_id = ?', (amount, user_id))
    conn.commit()
    conn.close()

def set_joined(user_id):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('UPDATE users SET joined = 1 WHERE user_id = ?', (user_id,))
    conn.commit()
    conn.close()

def record_stat(user_id, url, size):
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('INSERT INTO stats(user_id, url, size, timestamp) VALUES(?,?,?,?)', (user_id, url, size, datetime.utcnow().isoformat()))
    conn.commit()
    conn.close()

# --- Utils ---
async def user_in_channel(application, user_id):
    try:
        chat = await application.bot.get_chat(config.REQUIRED_CHANNEL)
        member = await chat.get_member(user_id)
        status = member.status
        return status in ("creator", "administrator", "member")
    except Exception as e:
        logger.info(f"Channel check failed: {e}")
        return False

async def download_media(url, out_dir=config.DOWNLOAD_FOLDER):
    ydl_opts = {
        'outtmpl': os.path.join(out_dir, '%(id)s.%(ext)s'),
        'format': 'bestvideo+bestaudio/best',
        'merge_output_format': 'mp4',
        'noplaylist': True,
        'quiet': True,
        'no_warnings': True,
    }
    with YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        # find downloaded filename
        filename = ydl.prepare_filename(info)
        # convert to mp4 if necessary (yt-dlp already merged when merge_output_format used)
        return filename, info

# --- Handlers ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    get_user(user.id)  # ensure in DB
    text = (
        f"Hi {user.first_name}!\nSend me any video link (YouTube, TikTok, Instagram, Facebook) and I'll download it for you.\n\n"
        "Commands:\n"
        "/balance - show coins\n"
        "/earn_ad - simulate watching an ad to earn coins\n"
        "/invite <user_id> - invite a friend to earn coins\n"
    )
    await update.message.reply_text(text)

async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    r = get_user(user.id)
    await update.message.reply_text(f"Your coins: {r[1]}")

async def earn_ad(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    # Simulate ad-watching — give 5 coins
    add_coins(user.id, 5)
    await update.message.reply_text("Thanks for watching an ad! You earned 5 coins.")

async def invite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not context.args:
        return await update.message.reply_text("Usage: /invite <telegram_user_id> — when they start, they'll be credited as referred")
    try:
        referred_id = int(context.args[0])
    except:
        return await update.message.reply_text("Provide a numeric user id.")
    # mark in DB (simple)
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('INSERT OR IGNORE INTO users(user_id, coins, referred_by) VALUES(?,?,?)', (referred_id,0,user.id))
    conn.commit()
    conn.close()
    await update.message.reply_text(f"Invite recorded. Ask that user to /start so referral is completed.")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text.strip()
    if not validators.url(text):
        return await update.message.reply_text("Send a valid URL to download.")

    # check channel join
    joined = await user_in_channel(context.application, user.id)
    if not joined:
        await update.message.reply_text(f"Please join {config.REQUIRED_CHANNEL} and try again. After joining, press /checkjoin")
        return

    await update.message.reply_text("Downloading... this can take a bit depending on the source.")
    try:
        filename, info = await asyncio.to_thread(download_media, text)
        size = os.path.getsize(filename)
        record_stat(user.id, text, size)
        # If file too large for bot or config, send a message with direct link instead
        if size > config.MAX_FILE_SIZE_BYTES:
            await update.message.reply_text(f"Downloaded file is {size/1024/1024:.1f} MB which exceeds the allowed limit. Please download from the server where the bot runs.")
            return
        # Send file
        with open(filename, 'rb') as f:
            await update.message.reply_video(video=InputFile(f), caption=f"Source: {info.get('webpage_url')}")
        # cleanup
        try:
            os.remove(filename)
        except:
            pass
    except Exception as e:
        logger.exception(e)
        await update.message.reply_text(f"Error while downloading: {e}")

async def checkjoin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    joined = await user_in_channel(context.application, user.id)
    if joined:
        set_joined(user.id)
        await update.message.reply_text("Thanks — you are a member. You can now download.")
    else:
        await update.message.reply_text(f"Still not a member of {config.REQUIRED_CHANNEL}. Make sure you've joined.")

# Admin commands
async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id != config.ADMIN_ID:
        return await update.message.reply_text("Forbidden")
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT COUNT(*) FROM users')
    users_count = c.fetchone()[0]
    c.execute('SELECT COUNT(*) FROM stats')
    downloads = c.fetchone()[0]
    conn.close()
    await update.message.reply_text(f"Users: {users_count}\nDownloads recorded: {downloads}")

async def admin_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id != config.ADMIN_ID:
        return await update.message.reply_text("Forbidden")
    text = ' '.join(context.args)
    if not text:
        return await update.message.reply_text("Usage: /broadcast <message>")
    conn = sqlite3.connect(DB)
    c = conn.cursor()
    c.execute('SELECT user_id FROM users')
    rows = c.fetchall()
    conn.close()
    sent = 0
    for (uid,) in rows:
        try:
            await context.application.bot.send_message(uid, text)
            sent += 1
        except Exception:
            pass
    await update.message.reply_text(f"Broadcast sent to {sent} users.")

# --- Main ---
def main():
    init_db()
    app = ApplicationBuilder().token(config.BOT_TOKEN).build()

    app.add_handler(CommandHandler('start', start))
    app.add_handler(CommandHandler('balance', balance))
    app.add_handler(CommandHandler('earn_ad', earn_ad))
    app.add_handler(CommandHandler('invite', invite))
    app.add_handler(CommandHandler('checkjoin', checkjoin))
    app.add_handler(CommandHandler('admin_stats', admin_stats))
    app.add_handler(CommandHandler('broadcast', admin_broadcast))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("Bot starting...")
    app.run_polling()

if __name__ == '__main__':
    main()