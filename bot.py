import os, json, time, hmac, hashlib, logging, sqlite3, asyncio, threading, urllib.parse, random
from pathlib import Path
from contextlib import contextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, ContextTypes

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
DB_FILE = Path(os.getenv("DB_FILE", "bingo80.db"))
ROUND_SECONDS = 60
DRAW_INTERVAL = 2
DRAW_COUNT = 20
STARTING_BALANCE = 1000
PAYOUT_MULTIPLIERS = {2: 15, 3: 30, 4: 100, 5: 300, 6: 1800}
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("bingo80")

app = FastAPI(title="Bingo 80 Demo")
app.mount("/web", StaticFiles(directory="web"), name="web")

@contextmanager
def dbconn():
    conn = sqlite3.connect(DB_FILE, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        yield conn
        conn.commit()
    finally:
        conn.close()

def setup_db():
    with dbconn() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS players (
            user_id INTEGER PRIMARY KEY, username TEXT, balance INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rounds (
            id INTEGER PRIMARY KEY AUTOINCREMENT, ends_at REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'open', drawn_numbers TEXT,
            total_stakes INTEGER DEFAULT 0, owner_share INTEGER DEFAULT 0,
            player_budget INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS bets (
            id INTEGER PRIMARY KEY AUTOINCREMENT, round_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, numbers TEXT NOT NULL, stake INTEGER NOT NULL,
            matches INTEGER DEFAULT 0, payout INTEGER DEFAULT 0
        );
        """)
        cols = {r["name"] for r in db.execute("PRAGMA table_info(rounds)")}
        for name, definition in [
            ("draw_sequence", "TEXT"),
            ("next_draw_at", "REAL"),
            ("created_at", "REAL"),
        ]:
            if name not in cols:
                db.execute(f"ALTER TABLE rounds ADD COLUMN {name} {definition}")
        now = time.time()
        active = db.execute("SELECT id FROM rounds WHERE status IN ('open','drawing')").fetchone()
        if not active:
            db.execute("INSERT INTO rounds (ends_at,status,drawn_numbers,created_at) VALUES (?,?,?,?)",
                       (now + ROUND_SECONDS, "open", "[]", now))

def verify_init_data(init_data: str):
    if not TOKEN:
        raise HTTPException(503, "Bot token is not configured on the server.")
    try:
        values = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = values.pop("hash", None)
        if not received_hash:
            raise ValueError("Missing Telegram signature")
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
        secret_key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            raise ValueError("Invalid Telegram signature")
        auth_date = int(values.get("auth_date", "0"))
        if time.time() - auth_date > 86400:
            raise ValueError("Telegram session expired; reopen the game.")
        user = json.loads(values["user"])
        return int(user["id"]), user.get("username") or user.get("first_name") or "Player"
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(401, f"Telegram verification failed: {exc}")

async def telegram_identity(request: Request):
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    if not init_data:
        raise HTTPException(401, "Open this game from the Telegram bot.")
    return verify_init_data(init_data)

def get_state():
    now = time.time()
    with dbconn() as db:
        current = db.execute("SELECT * FROM rounds WHERE status IN ('open','drawing') ORDER BY id DESC LIMIT 1").fetchone()
        if not current:
            db.execute("INSERT INTO rounds (ends_at,status,drawn_numbers,created_at) VALUES (?,?,?,?)",
                       (now + ROUND_SECONDS, "open", "[]", now))
            current = db.execute("SELECT * FROM rounds WHERE status='open' ORDER BY id DESC LIMIT 1").fetchone()
        history = db.execute("SELECT id,drawn_numbers FROM rounds WHERE status='closed' ORDER BY id DESC LIMIT 5").fetchall()
        return {
            "server_time": now,
            "round": {
                "id": current["id"],
                "status": current["status"],
                "ends_at": current["ends_at"],
                "drawn_numbers": json.loads(current["drawn_numbers"] or "[]"),
                "betting_seconds": max(0, int(current["ends_at"] - now)) if current["status"] == "open" else 0
            },
            "history": [{"id": r["id"], "numbers": json.loads(r["drawn_numbers"] or "[]")} for r in history]
        }

def game_worker():
    log.info("Game worker started")
    while True:
        try:
            now = time.time()
            with dbconn() as db:
                current = db.execute("SELECT * FROM rounds WHERE status IN ('open','drawing') ORDER BY id DESC LIMIT 1").fetchone()
                if not current:
                    db.execute("INSERT INTO rounds (ends_at,status,drawn_numbers,created_at) VALUES (?,?,?,?)",
                               (now + ROUND_SECONDS, "open", "[]", now))
                elif current["status"] == "open" and now >= current["ends_at"]:
                    sequence = random.SystemRandom().sample(range(1, 81), DRAW_COUNT)
                    db.execute("UPDATE rounds SET status='drawing', draw_sequence=?, drawn_numbers='[]', next_draw_at=? WHERE id=?",
                               (json.dumps(sequence), now, current["id"]))
                    log.info("Round %s draw started", current["id"])
                elif current["status"] == "drawing" and now >= (current["next_draw_at"] or now):
                    sequence = json.loads(current["draw_sequence"] or "[]")
                    released = json.loads(current["drawn_numbers"] or "[]")
                    if len(released) < len(sequence):
                        released.append(sequence[len(released)])
                        next_at = now + DRAW_INTERVAL
                        db.execute("UPDATE rounds SET drawn_numbers=?, next_draw_at=? WHERE id=?",
                                   (json.dumps(released), next_at, current["id"]))
                    if len(released) >= DRAW_COUNT:
                        bets = db.execute("SELECT * FROM bets WHERE round_id=?", (current["id"],)).fetchall()
                        total = sum(b["stake"] for b in bets)
                        db.execute("UPDATE rounds SET status='closed', total_stakes=?, owner_share=?, player_budget=? WHERE id=?",
                                   (total, total * 30 // 100, total - total * 30 // 100, current["id"]))
                        for bet in bets:
                            nums = json.loads(bet["numbers"])
                            matches = len(set(nums) & set(sequence))
                            mult = PAYOUT_MULTIPLIERS.get(len(nums), 0)
                            payout = bet["stake"] * mult if matches == len(nums) and mult else 0
                            db.execute("UPDATE bets SET matches=?,payout=? WHERE id=?", (matches, payout, bet["id"]))
                            if payout:
                                db.execute("UPDATE players SET balance=balance+? WHERE user_id=?", (payout, bet["user_id"]))
                        db.execute("INSERT INTO rounds (ends_at,status,drawn_numbers,created_at) VALUES (?,?,?,?)",
                                   (now + ROUND_SECONDS, "open", "[]", now))
                        log.info("Round %s completed", current["id"])
        except Exception:
            log.exception("Game worker error")
        time.sleep(0.5)

def ensure_player(user_id, username):
    with dbconn() as db:
        db.execute("INSERT OR IGNORE INTO players (user_id,username,balance) VALUES (?,?,?)",
                   (user_id, username, STARTING_BALANCE))
        db.execute("UPDATE players SET username=? WHERE user_id=?", (username, user_id))
        row = db.execute("SELECT balance FROM players WHERE user_id=?", (user_id,)).fetchone()
        return row["balance"]

@app.get("/", response_class=HTMLResponse)
async def home():
    return Path("web/index.html").read_text(encoding="utf-8")

@app.get("/api/state")
async def api_state():
    return get_state()

@app.get("/api/me")
async def api_me(request: Request):
    user_id, username = await telegram_identity(request)
    balance = ensure_player(user_id, username)
    with dbconn() as db:
        bet = db.execute("SELECT numbers,stake FROM bets WHERE round_id=(SELECT id FROM rounds WHERE status IN ('open','drawing') ORDER BY id DESC LIMIT 1) AND user_id=?",
                         (user_id,)).fetchone()
    return {"user_id": user_id, "username": username, "balance": balance,
            "bet": {"numbers": json.loads(bet["numbers"]), "stake": bet["stake"]} if bet else None}

@app.post("/api/bet")
async def api_bet(request: Request):
    user_id, username = await telegram_identity(request)
    data = await request.json()
    try:
        numbers = [int(n) for n in data.get("numbers", [])]
        stake = int(data.get("stake", 0))
    except Exception:
        raise HTTPException(400, "Enter valid numbers and stake.")
    if len(numbers) < 2 or len(numbers) > 10 or len(set(numbers)) != len(numbers) or any(n < 1 or n > 80 for n in numbers):
        raise HTTPException(400, "Choose 2–10 different numbers from 1 to 80.")
    if stake < 1 or stake > 1000000:
        raise HTTPException(400, "Stake must be at least 1 point.")
    balance = ensure_player(user_id, username)
    with dbconn() as db:
        current = db.execute("SELECT * FROM rounds WHERE status='open' ORDER BY id DESC LIMIT 1").fetchone()
        if not current or time.time() >= current["ends_at"]:
            raise HTTPException(409, "Betting is closed for this round.")
        existing = db.execute("SELECT id FROM bets WHERE round_id=? AND user_id=?", (current["id"], user_id)).fetchone()
        if existing:
            raise HTTPException(409, "You already placed a bet this round.")
        player = db.execute("SELECT balance FROM players WHERE user_id=?", (user_id,)).fetchone()
        if player["balance"] < stake:
            raise HTTPException(400, "Not enough virtual points.")
        db.execute("UPDATE players SET balance=balance-? WHERE user_id=?", (stake, user_id))
        db.execute("INSERT INTO bets (round_id,user_id,numbers,stake) VALUES (?,?,?,?)",
                   (current["id"], user_id, json.dumps(numbers), stake))
        new_balance = player["balance"] - stake
    return {"ok": True, "balance": new_balance, "round_id": current["id"]}

bot_app = None
def run_bot():
    global bot_app
    async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        ensure_player(user.id, user.username or user.first_name or "Player")
        if WEBAPP_URL:
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🎱 Open Bingo 80", web_app=WebAppInfo(url=WEBAPP_URL))]])
            await update.message.reply_text("Welcome to Bingo 80 Demo! Watch every round for free, or place a virtual-points bet during the 60-second betting period.", reply_markup=keyboard)
        else:
            await update.message.reply_text("The game website is not configured yet. Please try again later.")
    async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        amount = ensure_player(user.id, user.username or user.first_name or "Player")
        await update.message.reply_text(f"Your virtual balance: {amount} points")
    async def history(update: Update, context: ContextTypes.DEFAULT_TYPE):
        with dbconn() as db:
            rows = db.execute("SELECT id,drawn_numbers FROM rounds WHERE status='closed' ORDER BY id DESC LIMIT 5").fetchall()
        if not rows:
            await update.message.reply_text("No completed rounds yet.")
        else:
            msg = "📜 Recent rounds:\n" + "\n".join(f"Round #{r['id']}: {', '.join(map(str,json.loads(r['drawn_numbers'] or '[]')))}" for r in rows)
            await update.message.reply_text(msg)
    async def bot_main():
        global bot_app
        bot_app = Application.builder().token(TOKEN).build()
        bot_app.add_handler(CommandHandler("start", start))
        bot_app.add_handler(CommandHandler("balance", balance))
        bot_app.add_handler(CommandHandler("history", history))
        await bot_app.initialize()
        await bot_app.start()
        await bot_app.updater.start_polling()
        log.info("Telegram bot polling started")
        while True:
            await asyncio.sleep(3600)
    asyncio.run(bot_main())

@app.on_event("startup")
async def startup():
    setup_db()
    threading.Thread(target=game_worker, daemon=True).start()
    if TOKEN:
        threading.Thread(target=run_bot, daemon=True).start()
    else:
        log.warning("BOT_TOKEN missing: web game starts, Telegram bot does not.")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("bot:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
