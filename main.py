import os, re, time, string, random, asyncio, asyncpg, json, datetime, aiohttp, traceback, collections
from aiohttp import web
from baleio import Bot, Dispatcher, F
from baleio.filters import CommandStart
from baleio.types import Message, CallbackQuery, Update
from baleio.utils import InlineKeyboardBuilder as _BaseInlineKeyboardBuilder

def _style_for(text):
    """برگشت/انصراف/لغو/خروج=قرمز · خرید=سبز تیره · بقیه=سبز کم‌رنگ · «منوی اصلی»=بی‌رنگ"""
    t = str(text or "")
    if "منوی اصلی" in t:
        return None
    if any(w in t for w in ("بازگشت", "برگشت", "🔙", "انصراف", "لغو", "❌", "حذف", "استعفا", "فرار", "خروج", "بستن")):
        return "danger"
    if any(w in t for w in ("خرید", "🛒", "🪙")):
        return "success"
    return "primary"

_WEB_PALETTE = [
    ("gold", ("💰", "بانک", "وام", "سکه", "🏦", "بورس", "📈", "جایزه", "روزانه", "🎁")),
    ("purple", ("🎰", "🎲", "🎯", "🌳", "کازینو", "اسلات", "دارت", "آرزو", "💣", "🎴", "🎟")),
    ("orange", ("🥷", "هک", "⚡", "نبرد", "سرقت", "⚔️", "باس", "🚨", "تعقیب", "🕶")),
    ("pink", ("🐾", "🐶", "🐱", "حیوان", "❤️", "😊", "تفریح", "🎬", "💌")),
    ("teal", ("🏠", "املاک", "🏎", "دارایی", "📦", "اینونتوری", "🏭", "کارخانه", "⛏️", "ماینر", "🏪", "کسب")),
    ("blue", ("💼", "شغل", "👷", "🎓", "دانشگاه", "🏋️", "ورزش", "🛌", "استراحت", "⏳", "🛡", "✨")),
    ("indigo", ("📢", "📣", "👥", "🔗", "🤖", "📖", "⚙️", "👤", "حساب", "🏆", "لیدر", "دعوت", "⭐", "💡")),
]

def _web_style_for(text):
    """پالت جدید وب: قرمز=لغو/برگشت، سبز تیره=خرید، بقیه بر اساس دسته رنگ‌های متنوع."""
    base = _style_for(text)
    if base in ("danger", "success", None):
        return base
    t = str(text or "")
    for name, words in _WEB_PALETTE:
        if any(w in t for w in words):
            return name
    return "primary"

def _auto_btn_style(text, cb=None, url=None):
    return _style_for(text)

def _colorize_markup(m):
    """به دکمه‌های بدون style رنگ می‌دهد؛ ساختار/چیدمان دست‌نخورده می‌ماند."""
    if m is None:
        return m
    d = m
    if not isinstance(d, dict):
        if hasattr(d, "model_dump"):
            d = d.model_dump(exclude_none=True)
        elif hasattr(d, "dict"):
            d = d.dict()
        else:
            return m
    rows = d.get("inline_keyboard")
    if not rows:
        return m
    out = []
    for row in rows:
        r = []
        for b in row:
            b = dict(b)
            st = _style_for(b.get("text"))
            if st: b["style"] = st
            else: b.pop("style", None)
            r.append(b)
        out.append(r)
    nd = dict(d)
    nd["inline_keyboard"] = out
    return nd

class InlineKeyboardBuilder(_BaseInlineKeyboardBuilder):
    def as_markup(self, *a, **k):
        m = super().as_markup(*a, **k)
        try:
            return _colorize_markup(m)
        except Exception as e:
            print(f"colorize: {type(e).__name__}: {e}")
            return m
try:
    from baleio.types import ReplyKeyboardMarkup, KeyboardButton
except Exception:
    try:
        from baleio import ReplyKeyboardMarkup, KeyboardButton
    except Exception:
        ReplyKeyboardMarkup = None
        KeyboardButton = None
from xnum import convert, NumeralSystem

TOKEN = os.environ.get("BALE_TOKEN")
DATABASE_URL = os.environ.get("DATABASE_URL")
assert TOKEN and DATABASE_URL
bot = Bot(TOKEN); dp = Dispatcher()

import functools as _functools

def dp_private_message(*filters):
    """مثل dp.message ولی اگر پیام از گروه بود، به main_handler (دستورات گروه) واگذار می‌شود."""
    def deco(fn):
        @_functools.wraps(fn)
        async def wrapper(message):
            if getattr(getattr(message, "chat", None), "type", None) in ("group", "supergroup"):
                return await main_handler(message)
            return await fn(message)
        dp.message(*filters)(wrapper)
        return wrapper
    return deco

_USER_LOCKS = {}  # uid -> [asyncio.Lock, refcount]

class _UserActionLock:
    """جلوگیری از اجرای هم‌زمان دو اکشن یک کاربر (دابل‌کلیک = دوبرابر شدن سکه).
    اگر قفل تا timeout آزاد نشد، هندلر بدون قفل اجرا می‌شود (بن‌بست نداریم)."""
    def __init__(self, uid, timeout=20.0):
        self.uid = int(uid); self.timeout = timeout; self.got = False; self.ent = None
    async def __aenter__(self):
        ent = _USER_LOCKS.get(self.uid)
        if ent is None:
            ent = [asyncio.Lock(), 0]; _USER_LOCKS[self.uid] = ent
        ent[1] += 1; self.ent = ent
        try:
            await asyncio.wait_for(ent[0].acquire(), self.timeout); self.got = True
        except asyncio.TimeoutError:
            self.got = False
        return self.got
    async def __aexit__(self, et, ev, tb):
        ent = self.ent
        if self.got:
            ent[0].release()
        ent[1] -= 1
        if ent[1] <= 0 and _USER_LOCKS.get(self.uid) is ent:
            _USER_LOCKS.pop(self.uid, None)
        return False

def user_action_lock(uid, timeout=8.0):
    return _UserActionLock(uid, timeout)

_LAST_ACTIVE = {}

async def _touch_active(uid):
    p = getattr(db_pool, "_pool", db_pool)   # بدون پاک‌کردن کش
    async with p.acquire() as conn:
        await conn.execute("UPDATE users SET last_active_time=$1 WHERE user_id=$2", time.time(), uid)

def touch_active_throttled(uid):
    """حداکثر هر ۶۰ ثانیه یک UPDATE سبک برای last_active."""
    now = time.time()
    if now - _LAST_ACTIVE.get(uid, 0) < 60:
        return
    _LAST_ACTIVE[uid] = now
    if len(_LAST_ACTIVE) > 50000:
        for k in list(_LAST_ACTIVE.keys())[:25000]: _LAST_ACTIVE.pop(k, None)
    _safe_bg(_touch_active(uid))

async def _notify_handler_error(event):
    """بعد از خطای هندلر، چرخش بی‌پایان دکمه/سکوت را برای کاربر برطرف می‌کند (فقط پیوی)."""
    try:
        if hasattr(event, "data") and hasattr(event, "answer"):
            await event.answer("❌ خطای موقتی؛ دوباره تلاش کن.", show_alert=False)
            return
        chat = getattr(event, "chat", None)
        if str(getattr(chat, "type", "") or "").lower() in ("private", "pv", "") and getattr(chat, "id", 0) and int(chat.id) > 0:
            await event.answer("❌ خطای موقتی؛ دوباره تلاش کن.")
    except Exception:
        pass

# دکمه‌هایی که عمداً برای بقیه‌ی اعضای گروه باز هستند
_GROUP_SHARED_PREFIXES = ("heist_join_", "heist_leave_", "accept_game_")

def group_press_blocked(cb) -> bool:
    """True اگر کسی غیر از بازکننده، دکمه‌ی پنل گروه را زده باشد."""
    try:
        msg = getattr(cb, "message", None)
        data = str(getattr(cb, "data", "") or "")
        if msg is None or data.startswith(_GROUP_SHARED_PREFIXES):
            return False
        owner = GROUP_UI_OWNERS.get((msg.chat.id, msg.message_id))
        if owner is None:
            # بعد از ری‌استارت: مالک از دکمه‌ی «بستن پنل» خودِ پیام خوانده می‌شود
            kb = getattr(msg, "reply_markup", None)
            rows = (kb.get("inline_keyboard") if isinstance(kb, dict) else getattr(kb, "inline_keyboard", None)) or []
            for row in rows:
                for b in row:
                    d = b.get("callback_data") if isinstance(b, dict) else getattr(b, "callback_data", None)
                    if str(d or "").startswith("gpclose_"):
                        owner = int(str(d).split("_")[1])
        return owner is not None and int(owner) != int(cb.from_user.id)
    except Exception as e:
        print(f"group_press_blocked: {type(e).__name__}: {e}")
        return False

_GROUP_LOCKED_TEXT = "🔒 فقط کسی که این منو را باز کرده می‌تواند دکمه‌ها را بزند."

async def activity_tracking_middleware(handler, event, data):
    if getattr(event, "data", None) is not None and group_press_blocked(event):
        try: await event.answer(_GROUP_LOCKED_TEXT, show_alert=True)
        except Exception: pass
        return None
    try:
        uid = getattr(getattr(event, "from_user", None), "id", None)
        if uid and db_pool is not None:
            touch_active_throttled(uid)
    except Exception as e:
        print(f"activity tracking: {type(e).__name__}: {e}")
    _lock_uid = getattr(getattr(event, "from_user", None), "id", None)
    if _lock_uid is None:
        return await handler(event, data)
    # قفل فقط برای جلوگیری از race روی همان کاربر — کش را پاک نکن (علت اصلی کندی بود)
    async with user_action_lock(_lock_uid):
        _atok = _ACTOR.set(_lock_uid)
        _t0 = time.perf_counter()
        try:
            return await handler(event, data)
        except Exception as e:
            # کنترل‌جریانِ خود کتابخانه (Skip/Cancel) را نگیر؛ بقیه‌ی خطاها لاگ می‌شود و کاربر پیام می‌بیند
            if type(e).__name__ in ("SkipHandler", "CancelHandler", "CancelledError", "SkipRequest"):
                raise
            print(f"handler error [{type(e).__name__}]: {e}")
            traceback.print_exc()
            note_handler_error()
            await _notify_handler_error(event)
            return None
        finally:
            _ACTOR.reset(_atok)
            _ms = (time.perf_counter() - _t0) * 1000
            if _ms >= 800:
                _hn = getattr(getattr(handler, "__name__", None) or getattr(handler, "callback", None), "__name__", None) or str(getattr(handler, "__name__", "handler"))
                print(f"SLOW {_hn} {_ms:.0f}ms uid={_lock_uid}")

dp.message.outer_middleware(activity_tracking_middleware)
dp.callback_query.outer_middleware(activity_tracking_middleware)


def to_jalali_datetime(timestamp, with_seconds=False):
    if not timestamp:
        return "ثبت نشده"
    dt = datetime.datetime.fromtimestamp(float(timestamp), datetime.timezone(datetime.timedelta(hours=3, minutes=30)))
    gy, gm, gd = dt.year, dt.month, dt.day
    g_d_m = [0,31,59,90,120,151,181,212,243,273,304,334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + 365*gy + (gy2+3)//4 - (gy2+99)//100 + (gy2+399)//400 + gd + g_d_m[gm-1]
    jy = -1595 + 33*(days//12053)
    days %= 12053
    jy += 4*(days//1461)
    days %= 1461
    if days > 365:
        jy += (days-1)//365
        days = (days-1)%365
    if days < 186:
        jm = 1 + days//31
        jd = 1 + days%31
    else:
        jm = 7 + (days-186)//30
        jd = 1 + (days-186)%30
    fmt = "%04d/%02d/%02d - %02d:%02d:%02d" if with_seconds else "%04d/%02d/%02d - %02d:%02d"
    vals = (jy, jm, jd, dt.hour, dt.minute, dt.second) if with_seconds else (jy, jm, jd, dt.hour, dt.minute)
    return fmt % vals

ADMIN_ID = 1369192211
# ادمین ایتا (برنامک) — فقط برای UI وب/ایتا
EITAA_ADMIN_ID = 43598645
EITAA_ADMIN_USERNAME = "Fazellrahimii"  # بدون @
EITAA_APP_USERNAME = "life_simulator_app"  # برنامک ایتا
EITAA_APP_URL = "https://eitaa.com/life_simulator_app"
# توکن برنامک را در Render بگذار: Environment → EITAA_TOKEN
EITAA_TOKEN = (os.environ.get("EITAA_TOKEN") or os.environ.get("EITAA_BOT_TOKEN") or "").strip()

def eitaa_user_url(username: str = None):
    u = (username or EITAA_ADMIN_USERNAME or "").lstrip("@").strip()
    return f"https://eitaa.com/{u}" if u else "https://eitaa.com/"

def eitaa_admin_contact_text():
    return f"ادمین: {eitaa_user_url(EITAA_ADMIN_USERNAME)}"

CHANNEL_ID = "@channel_shabihsaz_zendegi"
CHANNEL_URL = "https://ble.ir/channel_shabihsaz_zendegi"
# کانال اطلاع‌رسانی رویدادها (بدون عضویت اجباری)
ACTIVITIES_CHANNEL_ID = "@Activities_zendegi"
ACTIVITIES_CHANNEL_URL = "https://ble.ir/Activities_zendegi"
GROUP_ID = "@Group_shabihsaz_zendegi"
GROUP_URL = "https://ble.ir/Group_shabihsaz_zendegi"
BOT_USERNAME = "Shabihsaz_zendegi_bot"
BOT_LINK = f"https://ble.ir/{BOT_USERNAME}?start"
# نسخه‌ی ایتا‌ی همین لینک‌ها (فقط در رابط وب/ایتا نشان داده می‌شود؛ با متغیر محیطی قابل تغییر)
EITAA_CHANNEL_URL = os.environ.get("EITAA_CHANNEL_URL") or "https://eitaa.com/channel_shabihsaz_zendegi"
EITAA_ACTIVITIES_URL = os.environ.get("EITAA_ACTIVITIES_URL") or "https://eitaa.com/Activities_zendegi"
EITAA_GROUP_URL = os.environ.get("EITAA_GROUP_URL") or "https://eitaa.com/Group_shabihsaz_zendegi"
BOT_WEB_LINK = f"https://ble.ir/{BOT_USERNAME}"      # لینک ربات بله در وب (بدون ?start)
_URL_TO_EITAA = {CHANNEL_URL: EITAA_CHANNEL_URL, ACTIVITIES_CHANNEL_URL: EITAA_ACTIVITIES_URL, GROUP_URL: EITAA_GROUP_URL, BOT_LINK: BOT_WEB_LINK}

def _web_url(u):
    return _URL_TO_EITAA.get(u, u) if isinstance(u, str) else u

def _web_text(t):
    t = str(t if t is not None else "").replace("اتصال ایتا", "اتصال بله به ایتا")
    for b, e in _URL_TO_EITAA.items():
        if b in t: t = t.replace(b, e)
    return t
# کانال بکاپ خصوصی — هرگز در UI عمومی نشان داده نشود
BACKUP_CHANNEL_ID = 5801092981
LINK_CODE_TTL = 120  # ثانیه اعتبار کد اتصال بله↔ایتا
BACKUP_LOCAL_PATH = "/tmp/life_sim_game_backup.json"
BACKUP_INTERVAL_NORMAL = 1 * 3600       # هر ۱ ساعت فایل به کانال خصوصی
BACKUP_INTERVAL_DEGRADED = 15 * 60      # قطع DB: هر ۱۵ دقیقه آخرین فایل محلی
DB_RETRY_INTERVAL = 10 * 60             # تلاش وصل مجدد
DB_BACKUP_INTERVAL = 1 * 3600           # ذخیره داخل DB هر ۱ ساعت
DB_HEALTH_CHECK_INTERVAL = 30           # پینگ سلامت DB (سریع‌تر تا بکاپ اضطراری زود برسد)
DB_DEGRADED = False
ADMIN_AWAITING_RESTORE = False

def bot_start_url(arg=None):
    """لینک عمیق ربات: https://ble.ir/BOT?start=payload"""
    if arg:
        return f"https://ble.ir/{BOT_USERNAME}?start={arg}"
    return BOT_LINK
COIN_PURCHASE_PENDING = set()
COIN_PURCHASE_QUOTES = {}
COIN_PURCHASE_USED = set()
BUSINESS_SHOPS = {
    "small": {"name": "🏪 مغازه کوچک", "price": 10000, "income": 1500, "tax": 750},
    "medium": {"name": "🏬 مغازه متوسط", "price": 30000, "income": 4500, "tax": 1500},
    "large": {"name": "🏢 فروشگاه بزرگ", "price": 75000, "income": 10000, "tax": 3000},
}
INVITE_REWARD = 300; INVITE_PENALTY = 100; BOT_ID = None

# ==================== ربات‌های رزرو ====================
RESERVE_TOKENS_RAW = os.environ.get("RESERVE_TOKENS", "")
RESERVE_TOKENS = [t.strip() for t in RESERVE_TOKENS_RAW.split(",") if t.strip()]
RESERVE_BOTS = []
RESERVE_MSG = f"🤖 این ربات فقط برای رزرو آیدی است.\n\nلطفاً به @{BOT_USERNAME} مراجعه کنید."
RESERVE_SPAM_WINDOW = 10
RESERVE_SPAM_MAX = 5
RESERVE_SPAM_BAN = 60

def build_reserve_bot(token: str, index: int):
    r_bot = Bot(token); r_dp = Dispatcher()
    msg_times = {}; banned_until = {}

    async def reserve_is_spam(uid: int) -> bool:
        now = time.time()
        if uid in banned_until:
            if now < banned_until[uid]: return True
            banned_until.pop(uid, None)
        times = [t for t in msg_times.get(uid, []) if now - t < RESERVE_SPAM_WINDOW]
        times.append(now); msg_times[uid] = times
        if len(times) > RESERVE_SPAM_MAX:
            banned_until[uid] = now + RESERVE_SPAM_BAN
            msg_times.pop(uid, None)
            return True
        return False

    @r_dp.message(F.text.startswith("/start"))
    async def _reserve_start(message: Message):
        uid = getattr(message.from_user, "id", None)
        if uid and await reserve_is_spam(uid): return
        try:
            await message.answer(RESERVE_MSG, reply_markup=InlineKeyboardBuilder().button(
                "🚀 ورود به ربات اصلی", url=BOT_LINK).as_markup())
        except Exception as e:
            print(f"reserve[{index}] start: {type(e).__name__}: {e}")
    return r_bot, r_dp


async def set_reserve_webhooks_handler(req):
    if not _setup_ok(req):
        return web.Response(status=404)
    url = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("PUBLIC_URL") or "").rstrip("/")
    if not url:
        return web.Response(text="not configured", status=500)
    results = []
    for entry in RESERVE_BOTS:
        idx = entry["index"]
        try:
            await entry["bot"].set_webhook(f"{url}/webhook/r{idx}")
            results.append(f"r{idx}: ✅")
        except Exception as e:
            results.append(f"r{idx}: ❌ {type(e).__name__}")
    return web.Response(text="\n".join(results) or "none")

# ==================== ثابت‌ها ====================
NAVASAN_CACHE = {"at": 0.0, "data": None}
NAVASAN_LOCK = asyncio.Lock()
JOKE_RECENT = {}; JOKE_USER_LAST = {}; JOKE_USER_LOCKS = {}
FAL_CACHE = {"at": 0.0, "text": None}
API_TIMEOUT = 12

HOURGLASS_STICKER = "1916002023:-4985611570467234045:1:72dfa5d7a3476768:909118933:732015516"
DAILY_GIFT_STICKER = "1369192211:-9180522356058874109:1:72dfa5d7a3476768:1216461969:1093095996"
CHEST_STICKER = "1369192211:-6469813811659399423:1:72dfa5d7a3476768:1834514980:1093095996"

# تنظیمات بازار سهام باید پیش از مقداردهی زمان به‌روزرسانی تعریف شوند.
STOCK_PRICE_INTERVAL = 30 * 60  # ۳۰ دقیقه
STOCK_PRICE_MIN = 500
market_prices = {"motorcycle": 2000, "car": 10000, "computer": 5000, "gas_per_percent": 5, "stock_price": 500}
stock_price_next_update_at = time.time() + STOCK_PRICE_INTERVAL
WEATHER_TYPES = {
    "sunny":  {"emoji": "☀️", "name": "آفتابی", "hack_bonus": 0.0,  "work_bonus": 1.10},
    "rainy":  {"emoji": "🌧️", "name": "بارانی", "hack_bonus": 0.15, "work_bonus": 0.90},
    "storm":  {"emoji": "⛈️", "name": "طوفانی", "hack_bonus": 0.10, "work_bonus": 0.70},
    "snowy":  {"emoji": "❄️", "name": "برفی",   "hack_bonus": -0.10,"work_bonus": 0.80},
    "cloudy": {"emoji": "☁️", "name": "ابری",   "hack_bonus": 0.05, "work_bonus": 1.00},
}
current_weather = "sunny"; current_weather_expire = 0

POLICE_HACK_FAIL_CHANCE = 0.20; POLICE_PRISON_TIME = 3600
WANTED_ARREST_CHANCE = {0: 0.0, 1: 0.0, 2: 0.10, 3: 0.25, 4: 0.40, 5: 0.60}
WANTED_PRISON = 86400; WANTED_FINE = 500; WANTED_DECAY_SECONDS = 21600
WANTED_BRIBE_PER_LEVEL = 1000; WANTED_MAX = 5

HEIST_FEE = 500; HEIST_REWARD = 8000; HEIST_BASE_CHANCE = 0.30
HEIST_PER_PLAYER = 0.10; HEIST_MAX_CHANCE = 0.70; HEIST_MAX_MEMBERS = 5
HEIST_COOLDOWN = 10800; HEIST_PRISON = 43200; HEIST_TIMEOUT = 300  # کول‌داون ۳ ساعت

UNCONSCIOUS_DURATION = 3 * 3600
UNCONSCIOUS_HEALTH_LOSS = 3
DEPRESSION_DURATION = 3 * 3600
WAKE_UP_ENERGY = 30
RECOVER_HAPPINESS = 20

# === بازار سیاه: لیست کامل آیتم‌ها ===
AUCTION_ITEMS = [
    {"key":"coins_20k", "name":"💰 کیسه ۲۰,۰۰۰ سکه", "base": 5000},
    {"key":"coins_50k", "name":"💰 کیسه ۵۰,۰۰۰ سکه", "base": 12000},
    {"key":"legendary_card", "name":"🎴 کارت افسانه‌ای (رندوم)", "base": 15000},
    {"key":"random_5_cards", "name":"🎴 ۵ کارت رندوم", "base": 8000},
    {"key":"firewall_100", "name":"🛡️ فایروال ۱۰۰٪ (۲۴h)", "base": 10000},
    {"key":"energy_full", "name":"⚡ پر کردن کامل انرژی", "base": 3000},
    {"key":"health_full", "name":"❤️ پر کردن کامل سلامتی", "base": 4000},
    {"key":"happiness_full", "name":"😊 پر کردن کامل شادی", "base": 3000},
    {"key":"prestige_point", "name":"⭐ +۱ پرستیژ", "base": 20000},
    {"key":"mystery_box", "name":"🎁 جعبه مرموز", "base": 5000},
    {"key":"miner_boost", "name":"⛏️ ارتقا ماینر +۱", "base": 6000},
]
AUCTION_ROTATION = ["coins_20k","legendary_card","firewall_100","coins_50k","energy_full","health_full",
                    "happiness_full","mystery_box","miner_boost","random_5_cards","prestige_point"]
AUCTION_ROTATION_IDX = {"i": 0}

ITEMS = {
    "burger":    {"name": "🍔 همبرگر", "price": 50, "desc": "+۲۰ انرژی", "type": "energy", "value": 20},
    "medicine":  {"name": "💊 دارو", "price": 200, "desc": "+۵۰ سلامتی", "type": "health", "value": 50},
    "magic_box": {"name": "🎁 جعبه جادویی", "price": 1000, "desc": "۵٪ شانس ۱۰,۰۰۰", "type": "gamble_magic"},
}

CARDS = {
    "dragon": {"name": "اژدها", "emoji": "🐉", "rarity": "legendary"},
    "unicorn": {"name": "تک‌شاخ", "emoji": "🦄", "rarity": "legendary"},
    "eagle": {"name": "عقاب", "emoji": "🦅", "rarity": "epic"},
    "wolf": {"name": "گرگ", "emoji": "🐺", "rarity": "epic"},
    "lion": {"name": "شیر", "emoji": "🦁", "rarity": "epic"},
    "bear": {"name": "خرس", "emoji": "🐻", "rarity": "rare"},
    "fox": {"name": "روباه", "emoji": "🦊", "rarity": "rare"},
    "tiger": {"name": "ببر", "emoji": "🐯", "rarity": "rare"},
    "deer": {"name": "گوزن", "emoji": "🦌", "rarity": "rare"},
    "horse": {"name": "اسب", "emoji": "🐴", "rarity": "common"},
    "cow": {"name": "گاو", "emoji": "🐮", "rarity": "common"},
    "pig": {"name": "خوک", "emoji": "🐷", "rarity": "common"},
    "chicken": {"name": "مرغ", "emoji": "🐔", "rarity": "common"},
    "fish_card": {"name": "ماهی", "emoji": "🐟", "rarity": "common"},
    "turtle": {"name": "لاک‌پشت", "emoji": "🐢", "rarity": "common"},
    "butterfly": {"name": "پروانه", "emoji": "🦋", "rarity": "common"},
    "bee": {"name": "زنبور", "emoji": "🐝", "rarity": "normal"},
    "ant": {"name": "مورچه", "emoji": "🐜", "rarity": "normal"},
    "worm": {"name": "کرم", "emoji": "🐛", "rarity": "normal"},
    "grasshopper": {"name": "ملخ", "emoji": "🦗", "rarity": "normal"},
}
CARD_RARITY_CHANCE = {"legendary": 0.03, "epic": 0.08, "rare": 0.17, "common": 0.40, "normal": 0.32}
RARITY_EMOJI = {"legendary": "🌟", "epic": "💎", "rare": "🥇", "common": "🥈", "normal": "🥉"}

MISSION_TEMPLATES = [
    {"id": "work_3", "text": "۳ بار کار کنید", "target": 3, "reward": 100, "counter": "work_count"},
    {"id": "hack_1", "text": "یک بار هک موفق", "target": 1, "reward": 150, "counter": "hack_count"},
    {"id": "sport_2", "text": "۲ بار ورزش کنید", "target": 2, "reward": 80, "counter": "sport_count"},
    {"id": "transfer_2", "text": "به ۲ نفر سکه بفرستید", "target": 2, "reward": 120, "counter": "transfer_count"},
    {"id": "daily_1", "text": "جایزه روزانه بگیرید", "target": 1, "reward": 50, "counter": "daily_count"},
    {"id": "fun_1", "text": "یک بار تفریح کنید", "target": 1, "reward": 60, "counter": "fun_count"},
    {"id": "shop_1", "text": "از فروشگاه خرید کنید", "target": 1, "reward": 90, "counter": "shop_count"},
]

ACHIEVEMENTS = {
    "first_million": {"name": "💎 اولین میلیون", "desc": "به ۱,۰۰۰,۰۰۰ سکه رسیدی", "reward": 5000},
    "streak_10": {"name": "🔥 ۱۰ روز زنجیره", "desc": "۱۰ روز پیوسته جایزه گرفتی", "reward": 1000},
    "hack_10": {"name": "🥷 هکر حرفه‌ای", "desc": "۱۰ بار هک موفق", "reward": 800},
    "buy_5_props": {"name": "🏠 سلطان املاک", "desc": "۵ ملک خریدی", "reward": 2000},
    "car_owner": {"name": "🚗 صاحب ماشین", "desc": "اولین ماشینت رو خریدی", "reward": 300},
    "miner_5": {"name": "⛏️ معدن‌دار", "desc": "ماینر به سطح ۵ رسید", "reward": 500},
    "daily_30": {"name": "🎁 وفادار", "desc": "۳۰ روز جایزه گرفتی", "reward": 3000},
    "pet_owner": {"name": "🐾 حیوان‌دوست", "desc": "اولین حیوان خانگی", "reward": 200},
    "uni_grad": {"name": "🎓 فارغ‌التحصیل", "desc": "یک دوره دانشگاه تمام کردی", "reward": 500},
    "collector": {"name": "🎨 کلکسیونر", "desc": "۱۰ کارت جمع کردی", "reward": 3000},
    "master_collector": {"name": "🏆 استاد کلکسیون", "desc": "همه ۲۰ کارت رو جمع کردی", "reward": 50000},
}

LEAGUES = [{"name": "🥉 برنز", "min": 0, "max": 5000}, {"name": "🥈 نقره", "min": 5000, "max": 50000}, {"name": "🥇 طلا", "min": 50000, "max": 200000}, {"name": "💎 الماس", "min": 200000, "max": 999999999999}]

def get_league(wealth):
    """لیگ بازیکن بر اساس مجموع ثروت (کیف + بانک)."""
    try:
        w = int(wealth or 0)
    except Exception:
        w = 0
    for lg in LEAGUES:
        if lg["min"] <= w < lg["max"]:
            return lg["name"]
    return LEAGUES[0]["name"] if w < 0 else LEAGUES[-1]["name"]
PETS = {"dog": {"name": "🐶 سگ", "price": 1500, "happy": 8}, "cat": {"name": "🐱 گربه", "price": 1200, "happy": 6}, "fish": {"name": "🐟 ماهی", "price": 800, "happy": 4},
        "rabbit": {"name": "🐰 خرگوش", "price": 1800, "happy": 9}, "hamster": {"name": "🐹 همستر", "price": 900, "happy": 5},
        "parrot": {"name": "🦜 طوطی", "price": 2200, "happy": 10}, "turtle": {"name": "🐢 لاک‌پشت", "price": 1000, "happy": 5},
        "fox": {"name": "🦊 روباه", "price": 3500, "happy": 12}, "eagle": {"name": "🦅 عقاب", "price": 5000, "happy": 15},
        "horse": {"name": "🐴 اسب", "price": 6000, "happy": 18}, "panda": {"name": "🐼 پاندا", "price": 8000, "happy": 20}}
UNIVERSITIES = {
    "programming": {"name": "💻 برنامه‌نویسی", "price": 3000, "days": 3, "bonus": "dev_income_2x"},
    "business": {"name": "💼 مدیریت", "price": 5000, "days": 5, "bonus": "shop_income_1_5x"},
    "fitness": {"name": "💪 تربیت بدنی", "price": 1500, "days": 2, "bonus": "sport_effect_2x"},
    "cooking": {"name": "👨‍🍳 آشپزی", "price": 2000, "days": 2, "bonus": "chef_income_2x"},
    "medicine": {"name": "🩺 پزشکی", "price": 12000, "days": 7, "bonus": "doctor_income_2x"},
    "engineering": {"name": "🦺 مهندسی", "price": 10000, "days": 6, "bonus": "engineer_income_2x"},
    "graphic_design": {"name": "🎨 طراحی گرافیک", "price": 7000, "days": 4, "bonus": "designer_income_2x"},
    "agriculture": {"name": "🌾 کشاورزی", "price": 5000, "days": 4, "bonus": "farmer_income_2x"},
    "law": {"name": "⚖️ حقوق و وکالت", "price": 11000, "days": 7, "bonus": "lawyer_income_2x"},
    "aviation": {"name": "✈️ هوانوردی", "price": 18000, "days": 10, "bonus": "pilot_income_2x"},
}


# مهارت فقط برای دوره‌های دانشگاهی گذرانده‌شده
COURSE_SKILL = {
    "programming": {"name": "💻 کدنویسی", "job": "dev", "hack": True},
    "business": {"name": "💼 مدیریت", "job": "teacher", "hack": False},
    "fitness": {"name": "💪 آمادگی بدنی", "job": None, "hack": False},
    "cooking": {"name": "👨‍🍳 آشپزی", "job": "chef", "hack": False},
    "medicine": {"name": "🩺 پزشکی", "job": "doctor", "hack": False},
    "engineering": {"name": "🦺 مهندسی", "job": "engineer", "hack": False},
    "graphic_design": {"name": "🎨 طراحی", "job": "designer", "hack": False},
    "agriculture": {"name": "🌾 کشاورزی", "job": "farmer", "hack": False},
    "law": {"name": "⚖️ حقوق", "job": "lawyer", "hack": False},
    "aviation": {"name": "✈️ هوانوردی", "job": "pilot", "hack": False},
}
JOB_TO_COURSE = {v["job"]: k for k, v in COURSE_SKILL.items() if v.get("job")}
SKILL_MAX = 50
SKILL_COST_BASE = 250  # هزینه سطح n: 250*(n+1)

PROPERTY_TYPES = {
    1: {"name": "🏢 آپارتمان", "price": 2000, "rent": 50},
    2: {"name": "🏡 ویلا", "price": 10000, "rent": 300},
    3: {"name": "🏰 پنت‌هاوس", "price": 25000, "rent": 800},
}

JOBS_LIST = [("worker","👷 کارگر"),("delivery","🛵 پیک"),("taxi","🚕 تاکسی"),("dev","💻 برنامه‌نویس"),
             ("barber","✂️ آرایشگر"),("teacher","📚 معلم"),("chef","👨‍🍳 آشپز"),
             ("doctor","🩺 پزشک"),("engineer","🦺 مهندس"),("designer","🎨 طراح"),
             ("farmer","🌾 کشاورز"),("lawyer","⚖️ وکیل"),("pilot","✈️ خلبان")]
JOB_DEFAULT_PAY = {"worker":80,"delivery":220,"taxi":500,"dev":500,"barber":500,"teacher":400,"chef":350,"doctor":900,"engineer":750,"designer":600,"farmer":300,"lawyer":800,"pilot":1200}
SPORTS_CARS = {
    "sport":{"name":"🏎️ اسپرت","price":25000,"rent":1200},
    "super":{"name":"🏎️ سوپراسپرت","price":80000,"rent":3500},
    "luxury":{"name":"🚘 لوکس","price":50000,"rent":2200},
    "hyper":{"name":"🚀 هایپرکار","price":180000,"rent":7500},
}
SPORT_RENT_DURATION = 2*3600
SPORT_RENT_COOLDOWN = 6*3600

# شیفت شب فقط برای شغل‌هایی که امکان فعالیت شبانه دارند.
NIGHT_SHIFT_JOBS = {"worker", "delivery", "taxi", "chef", "barber", "farmer"}
NIGHT_SHIFT_MIN_REMAINING_ENERGY = 10
NIGHT_SHIFT_EXTRA_ENERGY = 15  # انرژی اضافه شیفت شب؛ ثابت و مستقل از مصرف عادی شغل
WEALTH_TAX_INTERVAL = 7 * 86400
WEALTH_TAX_FREE_LIMIT = 500_000

HELP_SECTIONS = {
    "life": {"title": "🎮 بازی زندگی", "text": "🎮 **بازی زندگی**\n\n💼 شغل | 🛌 استراحت | 🏋️ ورزش\n🎬 تفریح | 🎁 جایزه روزانه\n\n⚠️ انرژی ۰ → ۳h بیهوش + ۳- سلامتی\n⚠️ شادی ۰ → ۳h افسردگی + نیاز به بیمارستان"},
    "work": {"title": "💼 شغل‌ها", "text": "💼 **شغل‌ها**\n\n👷 کارگر | 🛵 پیک | 🚕 تاکسی\n💻 برنامه‌نویس | ✂️ آرایشگر\n📚 معلم | 👨‍🍳 آشپز\n🩺 پزشک | 🦺 مهندس | 🎨 طراح\n🌾 کشاورز | ⚖️ وکیل | ✈️ خلبان\n🎓 شغل‌های تخصصی به گذراندن دوره دانشگاه مربوط نیاز دارند.\n🌙 شیفت شب برای بعضی شغل‌ها با درآمد ۲x فعال است.\n⚡ پس از کار حداقل ۱۰ انرژی باقی می‌ماند."},
    "hack": {"title": "🥷 هک", "text": "🥷 **هک**\n\n💻 کامپیوتر + 🎓 دوره + ⚡ ۳۰ انرژی"},
    "heist": {"title": "🏦 سرقت بانک", "text": "🏦 **سرقت بانک گروهی**\n\n👑 رهبر + 👥 حداکثر ۵ نفر"},
    "bank": {"title": "🏦 بانک", "text": "🏦 **بانک**\n\n💰 واریز/برداشت\n🏛️ وام ۵۰۰"},
    "shop": {"title": "🎒 فروشگاه", "text": "🎒 **فروشگاه**\n\n🛵 موتور | 🚗 ماشین | 💻 کامپیوتر\n🏎️ خودروهای اسپرت و سوپر اسپرت"},
    "cars": {"title": "🏎️ اجاره خودرو", "text": "🏎️ **کسب درآمد از خودرو**\n\nخودرو اسپرت بخر، آن را برای اجاره عرضه کن و پس از اجاره درآمد دریافت کن.\n⏱️ مدت اجاره: ۲ ساعت\n⌛ کول‌داون پیش‌فرض: ۶ ساعت"},
    "items": {"title": "🛒 آیتم‌ها", "text": "🛒 **آیتم‌ها**\n\n🍔 همبرگر (۵۰)\n💊 دارو (۲۰۰)\n🎁 جعبه جادویی (۱۰۰۰)"},
    "bounty": {"title": "🎯 شکار جایزه", "text": "🎯 **شکار جایزه**\n\n💰 روی سر بازیکن جایزه بذار"},
    "cards": {"title": "🎴 کلکسیون", "text": "🎴 **کلکسیون کارت**\n\n۲۰ کارت در ۵ نایابی"},
    "wanted": {"title": "🚨 تحت تعقیب", "text": "🚨 **تحت تعقیب**\n\nسطح ۲: ۱۰٪ | ۳: ۲۵٪\n۴: ۴۰٪ | ۵: ۶۰٪"},
    "prison": {"title": "🚔 زندان", "text": "🚔 **زندان**\n\n1️⃣ پرداخت بدهی\n2️⃣ فرار با سکه\n3️⃣ صبر\n4️⃣ ادمین"},
    "black_market": {"title": "🕶️ بازار سیاه", "text": "🕶️ **بازار سیاه**\n\n۱۲ آیتم متنوع!\nهر ۶ ساعت یک حراج جدید!"},
    "daily": {"title": "🎁 جایزه", "text": "🎁 **جایزه روزانه:** تا ۲۰۰۰\n🎁 **صندوق:** هر ۴ ساعت"},
    "invite": {"title": "🎁 دعوت", "text": "🎁 **دعوت:** +۳۰۰ پایه + افزایش پلکانی\n⚠️ خروج: -۱۰۰"},
    "progress": {"title": "🎯 ماموریت", "text": "🎯 **ماموریت روزانه:** ۱ عدد\n🏆 **دستاورد:** ۱۱"},
    "events": {"title": "⚔️ رویدادها", "text": "⚔️ باس و رویدادهای ویژه"},
    "passive": {"title": "🏭 درآمد", "text": "🏭 کارخانه | ⛏️ ماینر\n📈 بورس | 🏠 املاک"},
    "fun": {"title": "🎲 کازینو", "text": "🎲 **کازینو**\n\n🤖 با ربات: ۵۰ سکه\n📌 گروه: `/newgame 500`"},
    "misc": {"title": "🌤️ عمومی", "text": "🌤️ هوا | 📢 کانال | 🚔 زندان\n😂 جوک | 📜 فال حافظ | 📈 نوسان بازار"},
    "apis": {"title": "🌐 سرویس‌های آنلاین", "text": "🌐 *سرویس‌های آنلاین*\n\n😂 «جوک»\n📜 «فال حافظ»\n📈 «نوسان»"}
}

user_message_times = {}; spam_banned_users = {}; db_pool = None; awaiting_page_input = {}

# ==================== ابزارها ====================
def bale_md(text):
    """بله: بولد با یک * — ** را به * تبدیل می‌کند."""
    if not isinstance(text, str):
        return text
    return text.replace("**", "*")

_CB_ANSWERED = collections.OrderedDict()

def _cb_seen(cb):
    """True اگر برای این کالبک قبلاً جواب داده شده. (جواب دوم، هشدار اصلی را بی‌اثر می‌کند.)"""
    key = getattr(cb, "id", None) or id(cb)
    if key in _CB_ANSWERED:
        return True
    _CB_ANSWERED[key] = True
    while len(_CB_ANSWERED) > 2000:
        _CB_ANSWERED.popitem(last=False)
    return False

async def answer_cb_once(cb, text=None, show_alert=False):
    """یک‌بار جواب کالبک؛ با متن (هشدار یا toast). دوباره صدا زدنش نادیده گرفته می‌شود."""
    if _cb_seen(cb):
        return None
    try:
        if text is None:
            return await cb.answer()
        return await cb.answer(text, show_alert=show_alert)
    except Exception as e:
        print(f"answer_cb_once: {type(e).__name__}: {e}")
        return None

GROUP_PANELS = {}   # (chat_id, bot_msg_id) -> (owner_uid, opener_msg_id)

def with_close_row(kb, owner_uid, opener_mid):
    """ردیف «بستن پنل» را به کیبورد اضافه می‌کند. داده در خود دکمه است تا بعد از ری‌استارت هم کار کند."""
    row = [{"text": "✖️ بستن پنل", "callback_data": f"gpclose_{int(owner_uid)}_{int(opener_mid)}", "style": "danger"}]
    if kb is None:
        rows = []
    elif isinstance(kb, dict):
        rows = list(kb.get("inline_keyboard") or [])
    else:
        rows = list(getattr(kb, "inline_keyboard", []) or [])
    rows = [r for r in rows if not any(str((b.get("callback_data") if isinstance(b, dict) else getattr(b, "callback_data", "")) or "").startswith("gpclose_") for b in r)]
    return {"inline_keyboard": rows + [row]}

async def safe_edit(ctx, text, kb=None):
    text = bale_md(text)
    try:
        if isinstance(ctx, CallbackQuery):
            _pn = GROUP_PANELS.get((ctx.message.chat.id, ctx.message.message_id))
            if _pn:
                kb = with_close_row(kb, *_pn)
    except Exception:
        pass
    try:
        if kb and isinstance(text, str) and len(text) < 3000 and "آیا می‌دانستید" not in text and not text.startswith(("⚠️", "❌")):
            text += maybe_tip(0.10)
    except Exception:
        pass
    if isinstance(ctx, CallbackQuery):
        try:
            if kb: await ctx.message.edit_text(text, reply_markup=kb)
            else: await ctx.message.edit_text(text)
        except Exception as e:
            if "not modified" not in str(e).lower():
                try:
                    if kb: await ctx.message.answer(text, reply_markup=kb)
                    else: await ctx.message.answer(text)
                except: pass
        await answer_cb_once(ctx)
    elif isinstance(ctx, WebCB):
        try:
            if kb: await ctx.message.edit_text(text, reply_markup=kb)
            else: await ctx.message.edit_text(text)
        except Exception as e:
            print(f"safe_edit web: {e}")
        try: await ctx.answer()
        except Exception: pass
    elif isinstance(ctx, Message) or isinstance(ctx, MsgCB):
        msg = ctx.message if isinstance(ctx, MsgCB) else ctx
        try:
            if kb: await msg.answer(text, reply_markup=kb)
            else: await msg.answer(text)
        except Exception as e:
            print(f"safe_edit msg: {e}")
    else:
        msg = getattr(ctx, "message", None)
        if msg is not None:
            try:
                if kb: await msg.answer(text, reply_markup=kb)
                else: await msg.answer(text)
            except Exception as e:
                print(f"safe_edit fake: {e}")
        try:
            ans = getattr(ctx, "answer", None)
            if callable(ans): await ans()
        except: pass


class MsgCB:
    def __init__(self, msg):
        self.from_user = msg.from_user
        self.message = msg
        self.data = ""
    async def answer(self, text="", show_alert=False):
        if text:
            try: await self.message.answer(text)
            except: pass


async def format_custom_text(uid: int, text: str, eitaa: bool = False) -> str:
    """متغیرها:
    {name} نام بازی · {namebale} نام بله · {nameeitaa} نام ایتا
    {bale-eitaa} نام همان پلتفرمی که پیام در آن می‌رسد (بله→نام بله، ایتا→نام ایتا)
    {id} آیدی همان پلتفرم (بله→آیدی بله، ایتا→آیدی ایتا) · {coin} · {bank} · {streak}"""
    u = await get_user(uid)
    if not u: return text
    game_name = u.get('name') or 'کاربر'
    eid = None; bale_name = game_name; eitaa_name = game_name
    if "{nameeitaa}" in text or ("{bale-eitaa}" in text and eitaa) or ("{id}" in text and eitaa):
        try:
            eid = await eitaa_id_for_uid(uid)
            row = await get_eitaa_row(eid) if eid else None
            eitaa_name = (row or {}).get('first_name') or game_name
        except Exception:
            pass
    if "{namebale}" in text or ("{bale-eitaa}" in text and not eitaa):
        try:
            bale_name = (await get_bale_info(uid)).get('first_name') or game_name
        except Exception:
            pass
    plat_name = eitaa_name if eitaa else bale_name
    plat_id = (eid if eitaa else uid)
    out = text.replace("{bale-eitaa}", str(plat_name)).replace("{namebale}", str(bale_name)).replace("{nameeitaa}", str(eitaa_name))
    out = out.replace("{name}", str(game_name)).replace("{id}", str(plat_id if plat_id is not None else uid))
    out = out.replace("{coin}", f"{int(u.get('coins') or 0):,}").replace("{bank}", f"{int(u.get('bank') or 0):,}")
    return out.replace("{streak}", str(int(u.get('streak') or 0)))

# ==================== دیتابیس ====================
_WRITE_SQL_RE = re.compile(r"\b(update|insert\s+into|delete\s+from|truncate)\b")
_USERS_TBL_RE = re.compile(r"\busers\b")
_FOR_UPDATE_RE = re.compile(r"for\s+(no\s+key\s+)?update")
_DIRECT_UID_RE = re.compile(r"user_id\s*(?:=\s*\$\d+|=\s*any\s*\(\s*\$\d+|in\s*\(\s*\$\d+)")

def _sql_touches_users(query) -> bool:
    """فقط وقتی True که کوئری واقعاً روی جدول users می‌نویسد (SELECT ... FOR UPDATE نوشتن نیست)."""
    q = _FOR_UPDATE_RE.sub(" ", str(query).lower())
    return bool(_USERS_TBL_RE.search(q) and _WRITE_SQL_RE.search(q))

def _uids_from_args(args):
    out = set()
    for a in (args or ()):
        if isinstance(a, bool):
            continue
        if isinstance(a, int):
            out.add(a)
        elif isinstance(a, (list, tuple, set)):
            for x in a:
                if isinstance(x, int) and not isinstance(x, bool):
                    out.add(x)
    return out

def _cache_invalidate_from_sql(query, args):
    """
    کش کاربرِ همه‌ی uidهای پارامتر را برمی‌دارد (نه فقط آخرین آرگومان).
    اگر کوئری مستقیماً با user_id=$n هدف نمی‌گیرد (آپدیت گروهی/ساب‌کوئری) کل کش پاک می‌شود.
    خروجی: set(uid) یا None (یعنی کل کش پاک شد).
    """
    if not _sql_touches_users(query):
        return set()
    q = str(query).lower()
    if _DIRECT_UID_RE.search(q):
        uids = _uids_from_args(args)
        for u in uids:
            _user_cache.pop(u, None)
        return uids
    _user_cache.clear()
    return None

class _CacheAwareConn:
    """باطل‌کردن کش users بعد از هر WRITE؛ شامل fetch/fetchrow/fetchval با UPDATE ... RETURNING هم می‌شود."""
    __slots__ = ("_c", "dirty", "touched", "all_dirty")
    def __init__(self, c):
        self._c = c
        self.dirty = False
        self.touched = set()
        self.all_dirty = False
    def __getattr__(self, name):
        return getattr(self._c, name)
    def _after_write(self, query, args):
        if not _sql_touches_users(query):
            return
        self.dirty = True
        r = _cache_invalidate_from_sql(query, args)
        if r is None:
            self.all_dirty = True
        else:
            self.touched |= r
    async def execute(self, query, *args, **kw):
        r = await self._c.execute(query, *args, **kw)
        self._after_write(query, args)
        return r
    async def executemany(self, query, *args, **kw):
        r = await self._c.executemany(query, *args, **kw)
        if _sql_touches_users(query):
            self.dirty = True; self.all_dirty = True
            _user_cache.clear()
        return r
    async def fetchrow(self, query, *args, **kw):
        r = await self._c.fetchrow(query, *args, **kw)
        self._after_write(query, args)
        return r
    async def fetch(self, query, *args, **kw):
        r = await self._c.fetch(query, *args, **kw)
        self._after_write(query, args)
        return r
    async def fetchval(self, query, *args, **kw):
        r = await self._c.fetchval(query, *args, **kw)
        self._after_write(query, args)
        return r

class _CacheAwareAcquire:
    def __init__(self, pool):
        self._pool = pool
        self._ctx = None
        self._proxy = None
    async def __aenter__(self):
        self._ctx = self._pool.acquire()
        conn = await self._ctx.__aenter__()
        self._proxy = _CacheAwareConn(conn)
        return self._proxy
    async def __aexit__(self, et, ev, tb):
        try:
            return await self._ctx.__aexit__(et, ev, tb)
        finally:
            # بعد از commit تراکنش دوباره پاک می‌کنیم تا خواندنِ هم‌زمانِ وسطِ تراکنش، داده‌ی کهنه در کش نگذارد
            px = self._proxy
            if px is not None and px.dirty:
                if px.all_dirty:
                    _user_cache.clear()
                else:
                    for u in px.touched:
                        _user_cache.pop(u, None)

class _CacheAwarePool:
    def __init__(self, pool):
        self._pool = pool
    def acquire(self):
        return _CacheAwareAcquire(self._pool)
    def __getattr__(self, name):
        return getattr(self._pool, name)

# ---- میان‌بُر دیتابیس: dbx اجرا · dbr یک ردیف · dbv یک مقدار · dba همه‌ی ردیف‌ها ----
async def dbx(q, *a):
    async with db_pool.acquire() as c: return await c.execute(q, *a)
async def dbr(q, *a):
    async with db_pool.acquire() as c: return await c.fetchrow(q, *a)
async def dbv(q, *a):
    async with db_pool.acquire() as c: return await c.fetchval(q, *a)
async def dba(q, *a):
    async with db_pool.acquire() as c: return await c.fetch(q, *a)

async def init_db():
    global db_pool
    db_pool = _CacheAwarePool(await asyncpg.create_pool(DATABASE_URL, min_size=4, max_size=16, command_timeout=12, max_inactive_connection_lifetime=600))
    async with db_pool.acquire() as conn:
        await conn.execute("""CREATE TABLE IF NOT EXISTS users (
            user_id BIGINT PRIMARY KEY, name TEXT,
            coins BIGINT DEFAULT 50, bank BIGINT DEFAULT 0,
            energy INTEGER DEFAULT 100, health INTEGER DEFAULT 100, happiness INTEGER DEFAULT 100,
            streak INTEGER DEFAULT 0,
            last_daily_time DOUBLE PRECISION DEFAULT 0, last_rest_time DOUBLE PRECISION DEFAULT 0,
            last_sport_time DOUBLE PRECISION DEFAULT 0, last_fun_time DOUBLE PRECISION DEFAULT 0,
            has_motorcycle BOOLEAN DEFAULT FALSE, has_car BOOLEAN DEFAULT FALSE, has_computer BOOLEAN DEFAULT FALSE,
            gas INTEGER DEFAULT 0, vehicle_health INTEGER DEFAULT 100,
            gas_motorcycle INTEGER DEFAULT 0, vehicle_health_motorcycle INTEGER DEFAULT 100,
            loan_amount BIGINT DEFAULT 0, loan_last_interest DOUBLE PRECISION DEFAULT 0,
            last_active_time DOUBLE PRECISION DEFAULT 0, last_start_time DOUBLE PRECISION DEFAULT 0, inactivity_reminder_for DOUBLE PRECISION DEFAULT 0, state TEXT,
            prestige INTEGER DEFAULT 0, miner INTEGER DEFAULT 1, stocks INTEGER DEFAULT 0,
            properties TEXT DEFAULT '[]', last_property_claim DOUBLE PRECISION DEFAULT 0, next_property_tax_at DOUBLE PRECISION DEFAULT 0,
            firewall INTEGER DEFAULT 0, firewall_expire_time DOUBLE PRECISION DEFAULT 0,
            is_banned BOOLEAN DEFAULT FALSE, job1 TEXT DEFAULT NULL, job2 TEXT DEFAULT NULL,
            job1_data TEXT DEFAULT '{}', job2_data TEXT DEFAULT '{}',
            last_night_shift DOUBLE PRECISION DEFAULT 0, prison_until DOUBLE PRECISION DEFAULT 0,
            debt BIGINT DEFAULT 0, rent_unpaid_days INTEGER DEFAULT 0,
            is_bankrupt BOOLEAN DEFAULT FALSE, bankruptcy_started_at DOUBLE PRECISION DEFAULT 0,
            next_wealth_tax_at DOUBLE PRECISION DEFAULT 0, last_random_event_at DOUBLE PRECISION DEFAULT 0,
            notifications_enabled BOOLEAN DEFAULT TRUE, notification_settings TEXT DEFAULT '{}', quiet_hours_enabled BOOLEAN DEFAULT TRUE, quiet_start TEXT DEFAULT '23:00', quiet_end TEXT DEFAULT '09:00', last_notification_at DOUBLE PRECISION DEFAULT 0, inviter_id BIGINT DEFAULT NULL,
            last_rent_pay DOUBLE PRECISION DEFAULT 0, transfer_target BIGINT DEFAULT NULL,
            last_miner_collect DOUBLE PRECISION DEFAULT 0, last_gift_box DOUBLE PRECISION DEFAULT 0,
            birthday DOUBLE PRECISION DEFAULT 0, achievements TEXT DEFAULT '[]',
            title TEXT DEFAULT NULL, daily_missions TEXT DEFAULT '{}',
            last_missions_reset DOUBLE PRECISION DEFAULT 0, weather TEXT DEFAULT 'sunny',
            factory_level INTEGER DEFAULT 0, last_factory_collect DOUBLE PRECISION DEFAULT 0,
            lottery_tickets INTEGER DEFAULT 0, pet_type TEXT DEFAULT NULL,
            pet_last_fed DOUBLE PRECISION DEFAULT 0, university_courses TEXT DEFAULT '[]',
            uni_progress TEXT DEFAULT '{}',
            work_count INTEGER DEFAULT 0, hack_count INTEGER DEFAULT 0, sport_count INTEGER DEFAULT 0,
            transfer_count INTEGER DEFAULT 0, daily_count INTEGER DEFAULT 0,
            fun_count INTEGER DEFAULT 0, shop_count INTEGER DEFAULT 0,
            last_bot_game_time DOUBLE PRECISION DEFAULT 0,
            inventory TEXT DEFAULT '{}', cards TEXT DEFAULT '[]',
            wanted_level INTEGER DEFAULT 0, last_wanted_decay DOUBLE PRECISION DEFAULT 0,
            last_heist_time DOUBLE PRECISION DEFAULT 0,
            unconscious_until DOUBLE PRECISION DEFAULT 0,
            depressed_until DOUBLE PRECISION DEFAULT 0,
            pet_hungry_notified DOUBLE PRECISION DEFAULT 0,
            pet_dead_notified DOUBLE PRECISION DEFAULT 0
        )""")
        try:
            await conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_bank_interest DOUBLE PRECISION DEFAULT 0")
        except Exception:
            pass
        await conn.execute("CREATE TABLE IF NOT EXISTS gift_codes (code TEXT PRIMARY KEY, amount BIGINT, expire_time DOUBLE PRECISION, used_by TEXT DEFAULT '[]', max_uses INTEGER DEFAULT 0)")
        try: await conn.execute("ALTER TABLE gift_codes ADD COLUMN IF NOT EXISTS max_uses INTEGER DEFAULT 0")
        except: pass
        await conn.execute("CREATE TABLE IF NOT EXISTS invites (invitee_id BIGINT PRIMARY KEY, inviter_id BIGINT, status TEXT DEFAULT 'pending', started_at DOUBLE PRECISION DEFAULT 0, verified_at DOUBLE PRECISION DEFAULT 0)")
        await conn.execute("CREATE TABLE IF NOT EXISTS market (key TEXT PRIMARY KEY, value BIGINT, last_updated DOUBLE PRECISION DEFAULT 0)")
        await conn.execute("CREATE TABLE IF NOT EXISTS lottery (id INTEGER PRIMARY KEY DEFAULT 1, pool BIGINT DEFAULT 0, tickets_total INTEGER DEFAULT 0, last_draw DOUBLE PRECISION DEFAULT 0)")
        await conn.execute("INSERT INTO lottery (id, pool, tickets_total, last_draw) VALUES (1, 0, 0, 0) ON CONFLICT DO NOTHING")
        await conn.execute("CREATE TABLE IF NOT EXISTS boss_event (id INTEGER PRIMARY KEY DEFAULT 1, hp BIGINT DEFAULT 10000, max_hp BIGINT DEFAULT 10000, pool BIGINT DEFAULT 10000, damage_map TEXT DEFAULT '{}', started DOUBLE PRECISION DEFAULT 0, expire_time DOUBLE PRECISION DEFAULT 0, active BOOLEAN DEFAULT FALSE, channel_message_id BIGINT DEFAULT NULL, activities_message_id BIGINT DEFAULT NULL, last_channel_update DOUBLE PRECISION DEFAULT 0)")
        await conn.execute("INSERT INTO boss_event (id) VALUES (1) ON CONFLICT DO NOTHING")
        # ستون activities_message_id برای ربات‌های قدیمی
        try: await conn.execute("ALTER TABLE boss_event ADD COLUMN IF NOT EXISTS activities_message_id BIGINT DEFAULT NULL")
        except: pass
        await conn.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT)")
        await conn.execute("CREATE TABLE IF NOT EXISTS notification_log (user_id BIGINT NOT NULL, dedupe_key TEXT NOT NULL, category TEXT NOT NULL, sent_at DOUBLE PRECISION NOT NULL, PRIMARY KEY(user_id, dedupe_key))")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_notification_log_user_time ON notification_log(user_id, sent_at)")
        await conn.execute("""CREATE TABLE IF NOT EXISTS sports_cars (id BIGSERIAL PRIMARY KEY, owner_id BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE, model TEXT NOT NULL, listed BOOLEAN NOT NULL DEFAULT FALSE, renter_id BIGINT DEFAULT NULL, rent_until DOUBLE PRECISION DEFAULT 0, cooldown_until DOUBLE PRECISION DEFAULT 0, created_at DOUBLE PRECISION NOT NULL DEFAULT 0)""")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_sports_cars_owner ON sports_cars(owner_id)")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_sports_cars_listed ON sports_cars(listed)")
        await conn.execute("""CREATE TABLE IF NOT EXISTS games (code TEXT PRIMARY KEY, creator_id BIGINT NOT NULL, opponent_id BIGINT DEFAULT NULL, winner_id BIGINT DEFAULT NULL, amount BIGINT NOT NULL, status TEXT DEFAULT 'waiting', created_at DOUBLE PRECISION DEFAULT 0, accepted_at DOUBLE PRECISION DEFAULT 0, chat_id BIGINT DEFAULT NULL, message_id BIGINT DEFAULT NULL, is_group BOOLEAN DEFAULT FALSE)""")
        await conn.execute("""CREATE TABLE IF NOT EXISTS bounties (target_id BIGINT PRIMARY KEY, placer_id BIGINT NOT NULL, amount BIGINT NOT NULL, created_at DOUBLE PRECISION DEFAULT 0, expire_time DOUBLE PRECISION DEFAULT 0)""")
        await conn.execute("""CREATE TABLE IF NOT EXISTS heists (code TEXT PRIMARY KEY, leader_id BIGINT NOT NULL, members TEXT DEFAULT '[]', status TEXT DEFAULT 'waiting', created_at DOUBLE PRECISION DEFAULT 0, chat_id BIGINT DEFAULT NULL, message_id BIGINT DEFAULT NULL, is_group BOOLEAN DEFAULT FALSE)""")
        await conn.execute("""CREATE TABLE IF NOT EXISTS auction (id INTEGER PRIMARY KEY DEFAULT 1, item_key TEXT DEFAULT NULL, item_name TEXT DEFAULT NULL, current_bid BIGINT DEFAULT 0, highest_bidder BIGINT DEFAULT 0, expire_time DOUBLE PRECISION DEFAULT 0, active BOOLEAN DEFAULT FALSE, auction_message_id BIGINT DEFAULT NULL)""")
        await conn.execute("INSERT INTO auction (id) VALUES (1) ON CONFLICT DO NOTHING")
        try: await conn.execute("ALTER TABLE auction ADD COLUMN IF NOT EXISTS auction_message_id BIGINT DEFAULT NULL")
        except: pass
        await conn.execute("""CREATE TABLE IF NOT EXISTS business_shops (
            id BIGSERIAL PRIMARY KEY,
            owner_id BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            shop_type TEXT NOT NULL,
            level INTEGER NOT NULL DEFAULT 1,
            employees INTEGER NOT NULL DEFAULT 0,
            ad_level INTEGER NOT NULL DEFAULT 0,
            last_income_at DOUBLE PRECISION NOT NULL DEFAULT 0,
            next_tax_at DOUBLE PRECISION NOT NULL DEFAULT 0,
            created_at DOUBLE PRECISION NOT NULL DEFAULT 0,
            UNIQUE(owner_id, shop_type)
        )""")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_business_shops_owner ON business_shops(owner_id)")

        await conn.execute("""CREATE TABLE IF NOT EXISTS clans (
            id BIGSERIAL PRIMARY KEY,
            name TEXT UNIQUE NOT NULL,
            tag TEXT DEFAULT NULL,
            unique_id TEXT UNIQUE,
            owner_id BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            description TEXT DEFAULT '',
            motto TEXT DEFAULT '',
            is_public BOOLEAN NOT NULL DEFAULT TRUE,
            min_coins BIGINT NOT NULL DEFAULT 0,
            bank BIGINT NOT NULL DEFAULT 0,
            level INTEGER NOT NULL DEFAULT 1,
            xp BIGINT NOT NULL DEFAULT 0,
            max_members INTEGER NOT NULL DEFAULT 20,
            created_at DOUBLE PRECISION NOT NULL DEFAULT 0,
            invite_code TEXT UNIQUE,
            last_raid_at DOUBLE PRECISION DEFAULT 0
        )""")
        for _cc, _ct in [
            ("unique_id", "TEXT UNIQUE"),
            ("motto", "TEXT DEFAULT ''"),
            ("is_public", "BOOLEAN NOT NULL DEFAULT TRUE"),
            ("level", "INTEGER NOT NULL DEFAULT 1"),
            ("xp", "BIGINT NOT NULL DEFAULT 0"),
            ("max_members", "INTEGER NOT NULL DEFAULT 20"),
            ("last_raid_at", "DOUBLE PRECISION DEFAULT 0"),
            ("group_chat_id", "BIGINT DEFAULT NULL"),
            ("group_title", "TEXT DEFAULT NULL"),
        ]:
            try:
                await conn.execute(f"ALTER TABLE clans ADD COLUMN IF NOT EXISTS {_cc} {_ct}")
            except Exception:
                pass
        await conn.execute("""CREATE TABLE IF NOT EXISTS clan_members (
            clan_id BIGINT NOT NULL REFERENCES clans(id) ON DELETE CASCADE,
            user_id BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
            role TEXT NOT NULL DEFAULT 'member',
            joined_at DOUBLE PRECISION NOT NULL DEFAULT 0,
            contribution BIGINT NOT NULL DEFAULT 0,
            PRIMARY KEY (clan_id, user_id)
        )""")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_clan_members_user ON clan_members(user_id)")
        await conn.execute("""CREATE TABLE IF NOT EXISTS clan_raids (
            id BIGSERIAL PRIMARY KEY,
            attacker_clan BIGINT NOT NULL,
            defender_clan BIGINT NOT NULL,
            leader_id BIGINT NOT NULL,
            status TEXT DEFAULT 'waiting',
            created_at DOUBLE PRECISION DEFAULT 0,
            resolved_at DOUBLE PRECISION DEFAULT 0,
            loot BIGINT DEFAULT 0
        )""")


        # ایتا / وب: کاربران SDK، کد اتصال به بله، اعلان‌های جدا از بله
        await conn.execute("""CREATE TABLE IF NOT EXISTS eitaa_users (
            eitaa_id BIGINT PRIMARY KEY,
            username TEXT DEFAULT NULL,
            first_name TEXT DEFAULT NULL,
            last_name TEXT DEFAULT NULL,
            photo_url TEXT DEFAULT NULL,
            language_code TEXT DEFAULT NULL,
            raw_sdk TEXT DEFAULT '{}',
            bale_user_id BIGINT DEFAULT NULL,
            notifications_enabled BOOLEAN DEFAULT TRUE,
            last_seen_at DOUBLE PRECISION DEFAULT 0,
            created_at DOUBLE PRECISION DEFAULT 0,
            updated_at DOUBLE PRECISION DEFAULT 0
        )""")
        await conn.execute("CREATE INDEX IF NOT EXISTS idx_eitaa_users_bale ON eitaa_users(bale_user_id)")
        await conn.execute("""CREATE TABLE IF NOT EXISTS link_codes (
            code TEXT PRIMARY KEY,
            bale_user_id BIGINT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL,
            used_at DOUBLE PRECISION DEFAULT 0,
            used_by_eitaa BIGINT DEFAULT NULL
        )""")
        await conn.execute("""CREATE TABLE IF NOT EXISTS eitaa_notification_log (
            eitaa_id BIGINT NOT NULL,
            dedupe_key TEXT NOT NULL,
            category TEXT NOT NULL,
            sent_at DOUBLE PRECISION NOT NULL,
            PRIMARY KEY(eitaa_id, dedupe_key)
        )""")

        for col, typ in [
            ("transfer_target", "BIGINT DEFAULT NULL"), ("inventory", "TEXT DEFAULT '{}'"),
            ("cards", "TEXT DEFAULT '[]'"), ("wanted_level", "INTEGER DEFAULT 0"),
            ("skills", "TEXT DEFAULT '{}'"),
            ("player_xp", "BIGINT DEFAULT 0"),
            ("player_level", "INTEGER DEFAULT 1"),
            ("last_wanted_decay", "DOUBLE PRECISION DEFAULT 0"), ("last_heist_time", "DOUBLE PRECISION DEFAULT 0"),
            ("is_banned", "BOOLEAN DEFAULT FALSE"), ("last_bot_game_time", "DOUBLE PRECISION DEFAULT 0"),
            ("unconscious_until", "DOUBLE PRECISION DEFAULT 0"),
            ("depressed_until", "DOUBLE PRECISION DEFAULT 0"),
            ("pet_hungry_notified", "DOUBLE PRECISION DEFAULT 0"),
            ("pet_dead_notified", "DOUBLE PRECISION DEFAULT 0"),
            ("last_start_time", "DOUBLE PRECISION DEFAULT 0"),
            ("inactivity_reminder_for", "DOUBLE PRECISION DEFAULT 0"),
            ("next_property_tax_at", "DOUBLE PRECISION DEFAULT 0"),
            ("is_bankrupt", "BOOLEAN DEFAULT FALSE"),
            ("bankruptcy_started_at", "DOUBLE PRECISION DEFAULT 0"),
            ("next_wealth_tax_at", "DOUBLE PRECISION DEFAULT 0"),
            ("notification_settings", "TEXT DEFAULT '{}'"),
            ("quiet_hours_enabled", "BOOLEAN DEFAULT TRUE"),
            ("quiet_start", "TEXT DEFAULT '23:00'"),
            ("quiet_end", "TEXT DEFAULT '09:00'"),
            ("last_notification_at", "DOUBLE PRECISION DEFAULT 0"),
            ("last_random_event_at", "DOUBLE PRECISION DEFAULT 0"),
            ("extra", "TEXT DEFAULT '{}'"), ("max_streak", "INTEGER DEFAULT 0"), ("pet_feed_count", "INTEGER DEFAULT 0"),
        ]:
            try: await conn.execute(f"ALTER TABLE users ADD COLUMN IF NOT EXISTS {col} {typ}")
            except: pass
    await load_market_from_db()

async def load_market_from_db():
    global market_prices
    async with db_pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM market")
        if not rows:
            for k, v in market_prices.items():
                await conn.execute("INSERT INTO market (key, value, last_updated) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING", k, v, time.time())
        else:
            for r in rows: market_prices[r['key']] = r['value']
    # جلوگیری از باقی ماندن قیمت قدیمی سهام در دیتابیس‌های قبلی
    market_prices["stock_price"] = max(500, int(market_prices.get("stock_price", 500) or 500))
    await save_market_to_db()

async def save_market_to_db():
    async with db_pool.acquire() as conn:
        for k, v in market_prices.items():
            await conn.execute("INSERT INTO market (key, value, last_updated) VALUES ($1, $2, $3) ON CONFLICT (key) DO UPDATE SET value = $2, last_updated = $3", k, v, time.time())

# کش کوتاه‌مدت کاربر (کاهش SELECT * تکراری)
_user_cache = {}
_USER_CACHE_TTL = 120.0  # کش طولانی؛ invalidate فقط روی write
_USER_CACHE_MAX = 10000  # سقف حافظه

# ستون‌های پرکاربرد برای لیست‌ها (بدون SELECT *)
_USER_LEAN_COLS = (
    "user_id, name, coins, bank, is_banned, prison_until, job1, job2, "
    "health, energy, happiness, last_active_time, wanted_level"
)

def _user_cache_invalidate(uid=None):
    if uid is None:
        _user_cache.clear()
    else:
        _user_cache.pop(int(uid), None)

def _user_cache_put(uid, d):
    """ذخیره در کش با محدودیت اندازه."""
    uid = int(uid)
    if len(_user_cache) >= _USER_CACHE_MAX and uid not in _user_cache:
        # حذف قدیمی‌ترین‌ها
        try:
            oldest = sorted(_user_cache.items(), key=lambda x: x[1][0])[: max(1, len(_user_cache) // 10)]
            for k, _ in oldest:
                _user_cache.pop(k, None)
        except Exception:
            _user_cache.clear()
    _user_cache[uid] = (time.time(), d)

def _user_cache_patch(uid, **kwargs):
    """بعد از UPDATE، کش را درجا آپدیت کن تا SELECT دوباره نزند."""
    uid = int(uid)
    hit = _user_cache.get(uid)
    if not hit:
        return
    d = dict(hit[1])
    d.update(kwargs)
    _user_cache[uid] = (time.time(), d)

async def get_user(uid):
    """در خطای DB هرگز کاربر واقعی را «حذف‌شده» نشان نده — از کش منقضی هم استفاده کن."""
    uid = int(uid)
    now = time.time()
    hit = _user_cache.get(uid)
    if hit and (now - hit[0]) < _USER_CACHE_TTL:
        return dict(hit[1])
    if DB_DEGRADED or db_pool is None:
        # تا وقتی DB برنگشته، آخرین دادهٔ کش را نگه دار (حتی اگر TTL گذشته)
        return dict(hit[1]) if hit else None
    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM users WHERE user_id = $1", uid)
            if not row:
                # فقط وقتی واقعاً ردیفی نیست کش را پاک کن
                _user_cache.pop(uid, None)
                return None
            d = dict(row)
            _user_cache_put(uid, d)
            return dict(d)
    except Exception as e:
        print(f"get_user: {type(e).__name__}: {e}")
        # خطای موقت: دادهٔ قبلی را برگردان تا اکانت «نپرد»
        if hit:
            # تمدید نرم کش تا فشار به DB کم شود
            _user_cache[uid] = (now, hit[1])
            return dict(hit[1])
        return None

async def update_user(uid, **kwargs):
    if not kwargs:
        return
    uid = int(uid)
    # محافظت: نام واقعی کاربر بله را تصادفی temp نکن
    if "name" in kwargs:
        nm = kwargs.get("name")
        if nm in (None, "", "temp") and uid < 8_000_000_000_000:
            # فقط اگر از قبل temp بوده اجازه بده
            prev = _user_cache.get(uid)
            prev_name = (prev[1].get("name") if prev else None)
            if prev_name and prev_name != "temp":
                kwargs = dict(kwargs)
                kwargs.pop("name", None)
                if not kwargs:
                    return
    try:
        async with db_pool.acquire() as conn:
            sc = ", ".join([f"{k} = ${i+1}" for i, k in enumerate(kwargs.keys())])
            await conn.execute(
                f"UPDATE users SET {sc} WHERE user_id = ${len(kwargs)+1}",
                *list(kwargs.values()),
                uid,
            )
        _user_cache_patch(uid, **kwargs)
    except Exception as e:
        print(f"update_user {uid}: {type(e).__name__}: {e}")
        # کش را با دادهٔ ناموفق عوض نکن
        raise


def _parse_skills(u):
    try:
        d = json.loads((u or {}).get("skills") or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def skill_lvl(u, course_key):
    try:
        return max(0, min(SKILL_MAX, int(_parse_skills(u).get(course_key, 0) or 0)))
    except Exception:
        return 0

def skill_income_mult(u, job):
    course = JOB_TO_COURSE.get(job)
    if not course:
        return 1.0
    return 1.0 + skill_lvl(u, course) * 0.02  # هر سطح +۲٪

def skill_hack_bonus(u):
    """شانس و ضریب غنیمت هک از مهارت کدنویسی."""
    lv = skill_lvl(u, "programming")
    return lv * 0.006, 1.0 + lv * 0.02  # chance add, loot mult

def luck_factor(u):
    """۰.۸۵ تا ۱٫۱۵ بر اساس شانس طلایی و کمی رندوم پایدار از user_id."""
    base = 1.0
    if fx_active(u, "luck"):
        base += 0.12
    # کمی واریانس ثابت از آیدی تا حس «شانس شخصی» بدهد
    try:
        seed = int(u.get("user_id") or 0) % 17
        base += (seed - 8) * 0.005
    except Exception:
        pass
    return max(0.85, min(1.15, base))

def luck_chance(u, chance):
    """شانس را با فاکتور شانس تنظیم می‌کند."""
    try:
        c = float(chance) * luck_factor(u)
    except Exception:
        c = float(chance or 0)
    return max(0.01, min(0.95, c))

async def add_player_xp(uid, amount, *, notify=True):
    """لول فقط نمایشی است؛ فایده‌ی گیم‌پلی ندارد."""
    amount = int(amount or 0)
    if amount <= 0:
        return
    u = await get_user(uid)
    if not u:
        return
    xp = int(u.get("player_xp") or 0) + amount
    # هر ۵۰۰ XP یک لول
    new_lvl = max(1, xp // 500 + 1)
    old_lvl = int(u.get("player_level") or 1)
    await update_user(uid, player_xp=xp, player_level=new_lvl)
    if notify and new_lvl > old_lvl:
        try:
            await bot.send_message(
                uid,
                f"⭐ *سطح جدید!*\nاز {old_lvl} به *{new_lvl}* رسیدی.\n(فقط نمایشی — روی قدرت بازی اثر ندارد)",
            )
        except Exception:
            pass


async def create_user(uid, name):
    """فقط اگر ردیف نبود می‌سازد — هرگز دادهٔ قبلی را بازنویسی نمی‌کند."""
    uid = int(uid)
    existing = await get_user(uid)
    if existing:
        # اگر قبلاً نام واقعی دارد، دست نزن
        if existing.get("name") and existing.get("name") != "temp":
            return existing
        # اگر temp است و name واقعی می‌دهیم، فقط نام را آپدیت کن (نه ریست سکه)
        if name and name != "temp" and (not existing.get("name") or existing.get("name") == "temp"):
            try:
                await update_user(uid, name=name)
            except Exception as e:
                print(f"create_user name fix: {e}")
            return await get_user(uid)
        return existing
    now = time.time()
    try:
        await dbx(
            "INSERT INTO users (user_id, name, coins, birthday, last_daily_time, last_rest_time, last_sport_time, last_fun_time, last_active_time) "
            "VALUES ($1,$2,50,$3,0,0,0,0,$3) ON CONFLICT (user_id) DO NOTHING",
            uid, name, now,
        )
    except Exception as e:
        print(f"create_user insert: {e}")
    _user_cache_invalidate(uid)
    return await get_user(uid)

async def get_all_users(lean: bool = True):
    """پیش‌فرض lean: بدون SELECT * — برای broadcast/لیست سریع‌تر."""
    async with db_pool.acquire() as conn:
        if lean:
            rows = await conn.fetch(f"SELECT {_USER_LEAN_COLS} FROM users")
        else:
            rows = await conn.fetch("SELECT * FROM users")
        return [dict(r) for r in rows]

async def get_active_players_lean(exclude_uid=None, min_coins=0):
    """لیست کوتاه بازیکنان زنده برای هک/هدف — یک کوئری فیلترشده."""
    q = (
        f"SELECT {_USER_LEAN_COLS} FROM users "
        "WHERE name IS NOT NULL AND name <> 'temp' "
        "AND COALESCE(is_banned, FALSE) = FALSE "
        "AND COALESCE(health, 100) > 0 "
        "AND COALESCE(prison_until, 0) < $1 "
        "AND COALESCE(coins, 0) >= $2 "
        "AND user_id <> $3"
    )
    args = [time.time(), int(min_coins), int(ADMIN_ID)]
    if exclude_uid is not None and int(exclude_uid) != int(ADMIN_ID):
        q += " AND user_id <> $4"
        args.append(int(exclude_uid))
    q += " LIMIT 500"
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(q, *args)
    return [dict(r) for r in rows]

def _json_safe(obj):
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(x) for x in obj]
    if isinstance(obj, (datetime.datetime, datetime.date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if isinstance(obj, (int, float, str, bool)) or obj is None:
        return obj
    return str(obj)

# جداولی که داخل بکاپ فایل نباید بیایند (حجم‌زا / بازگشتی)
_BACKUP_SKIP_TABLES = frozenset({
    "game_backup_store",  # خودِ بکاپ‌های قبلی — علت اصلی 413
    "notification_log",
    "eitaa_notification_log",
})
# جداول جانبی روی همان دیتابیس — در بکاپ بازی نمی‌آیند
_BACKUP_SKIP_PREFIXES = ("botino_", "star_", "pg_", "sql_")

async def export_game_backup_dict():
    """خروجی جداول بازی برای بکاپ (بدون جداول حجیم/بازگشتی)."""
    tables = {}
    async with db_pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT table_name FROM information_schema.tables
               WHERE table_schema='public' AND table_type='BASE TABLE'
               ORDER BY table_name"""
        )
        for r in rows:
            tname = r["table_name"]
            if tname in _BACKUP_SKIP_TABLES:
                continue
            if any(tname.startswith(p) for p in _BACKUP_SKIP_PREFIXES):
                continue
            try:
                data = await conn.fetch(f'SELECT * FROM "{tname}"')
                tables[tname] = [_json_safe(dict(x)) for x in data]
            except Exception as e:
                tables[tname] = {"_error": str(e)}
    return {
        "meta": {
            "app": "ربات شبیه ساز زندگی",
            "bot": BOT_USERNAME,
            "created_at": time.time(),
            "created_at_iso": datetime.datetime.utcnow().isoformat() + "Z",
        },
        "tables": tables,
        "market_prices": dict(market_prices),
        "current_weather": current_weather,
        "current_weather_expire": current_weather_expire,
    }

_LAST_GOOD = {"users": 0, "gz": None, "raw_size": 0, "at": 0.0}

def _backup_sane(data):
    """بکاپ ناقص (جدول users خطا داده / خیلی کوچک‌تر از آخرین نسخه‌ی سالم) نباید جای نسخه‌ی سالم را بگیرد."""
    t = (data or {}).get("tables") or {}
    users = t.get("users")
    if not isinstance(users, list):
        return False, "جدول users خوانده نشد"
    errs = [k for k, v in t.items() if isinstance(v, dict) and "_error" in v]
    if len(errs) >= 3:
        return False, f"{len(errs)} جدول خطا دادند"
    last = int(_LAST_GOOD.get("users") or 0)
    if last >= 20 and len(users) < last * 0.5:
        return False, f"تعداد کاربران از {last} به {len(users)} افت کرده"
    return True, ""

async def write_backup_file(path=None):
    """JSON فشرده + gzip؛ فقط اگر بکاپ سالم باشد جایگزین فایل قبلی می‌شود (نوشتن اتمیک)."""
    import gzip
    path = path or BACKUP_LOCAL_PATH
    data = await export_game_backup_dict()
    ok, why = _backup_sane(data)
    if not ok:
        raise RuntimeError(f"بکاپ ناقص رد شد ({why}) — آخرین نسخه‌ی سالم نگه داشته شد")
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz_path = path if path.endswith(".gz") else (path + ".gz")
    gzb = gzip.compress(raw, compresslevel=9)
    with open(path + ".tmp", "wb") as f:
        f.write(raw)
    os.replace(path + ".tmp", path)
    with open(gz_path + ".tmp", "wb") as f:
        f.write(gzb)
    os.replace(gz_path + ".tmp", gz_path)
    _LAST_GOOD.update(users=len(data["tables"]["users"]), gz=gzb, raw_size=len(raw), at=time.time())
    return path, data, gz_path, len(raw)

async def send_backup_document(chat_id, caption=None, *, from_db=True, force_fresh=False):
    """ارسال بکاپ فشرده (.json.gz) به کانال خصوصی/ادمین.
    from_db=False → فقط آخرین فایل محلی (وقتی DB قطع است)."""
    import gzip
    path = BACKUP_LOCAL_PATH
    gz_path = path if path.endswith(".gz") else (path + ".gz")
    raw_size = 0
    if not os.path.exists(gz_path) and _LAST_GOOD.get("gz"):
        try:
            with open(gz_path, "wb") as f:
                f.write(_LAST_GOOD["gz"])
        except Exception as e:
            print(f"restore gz from RAM: {e}")
    if from_db and (force_fresh or not DB_DEGRADED):
        try:
            path, data, gz_path, raw_size = await asyncio.wait_for(write_backup_file(), 60)
        except Exception as e:
            print(f"send_backup_document write: {type(e).__name__}: {e}")
            from_db = False
    if (not from_db) or (not os.path.exists(gz_path)):
        if not os.path.exists(gz_path) and os.path.exists(path):
            with open(path, "rb") as f:
                raw = f.read()
            raw_size = len(raw)
            with gzip.open(gz_path, "wb", compresslevel=9) as f:
                f.write(raw)
        elif os.path.exists(gz_path):
            raw_size = os.path.getsize(gz_path)
        else:
            raise RuntimeError("فایل بکاپ محلی موجود نیست")
    elif raw_size <= 0:
        raw_size = os.path.getsize(path) if os.path.exists(path) else os.path.getsize(gz_path)
    cap = caption or "📦 فایل بازی — ربات شبیه ساز زندگی"
    gz_size = os.path.getsize(gz_path)
    cap2 = f"{cap}\n📦 حجم خام: {raw_size // 1024}KB → فشرده: {gz_size // 1024}KB"
    try:
        with open(gz_path, "rb") as f:
            form = aiohttp.FormData()
            form.add_field("chat_id", str(chat_id))
            form.add_field("caption", cap2)
            form.add_field(
                "document", f,
                filename="life_sim_backup.json.gz",
                content_type="application/gzip",
            )
            url = f"https://tapi.bale.ai/bot{TOKEN}/sendDocument"
            async with aiohttp.ClientSession() as session:
                async with session.post(url, data=form, timeout=aiohttp.ClientTimeout(total=120)) as resp:
                    body = await resp.text()
                    if resp.status >= 400:
                        raise RuntimeError(f"sendDocument {resp.status}: {body[:300]}")
        return True
    except Exception as e:
        print(f"send_backup_document: {type(e).__name__}: {e}")
        try:
            if raw_size < 8 * 1024 * 1024 and os.path.exists(path):
                with open(path, "rb") as f:
                    form = aiohttp.FormData()
                    form.add_field("chat_id", str(chat_id))
                    form.add_field("caption", cap2 + "\n(fallback json)")
                    form.add_field("document", f, filename="life_sim_backup.json", content_type="application/json")
                    url = f"https://tapi.bale.ai/bot{TOKEN}/sendDocument"
                    async with aiohttp.ClientSession() as session:
                        async with session.post(url, data=form, timeout=aiohttp.ClientTimeout(total=120)) as resp:
                            body = await resp.text()
                            if resp.status >= 400:
                                raise RuntimeError(f"sendDocument {resp.status}: {body[:300]}")
                return True
        except Exception as e2:
            print(f"send_backup_document fallback: {e2}")
        try:
            await bot.send_message(chat_id, f"{cap2}\n\n⚠️ ارسال فایل ناموفق: {e}")
        except Exception:
            pass
        return False


BACKUP_DATABASE_URL = (os.environ.get("BACKUP_DATABASE_URL") or "").strip()
_LAST_DB_BACKUP_HASH = {"h": None}
_BACKUP_TABLE_SQL = """CREATE TABLE IF NOT EXISTS game_backup_store (
    id BIGSERIAL PRIMARY KEY, created_at DOUBLE PRECISION, source TEXT, size INT, data BYTEA)"""

async def _store_backup_row(conn, raw, source):
    await conn.execute(_BACKUP_TABLE_SQL)
    await conn.execute("INSERT INTO game_backup_store (created_at, source, size, data) VALUES ($1,$2,$3,$4)",
                       time.time(), source, len(raw), raw)
    await conn.execute("DELETE FROM game_backup_store WHERE id NOT IN (SELECT id FROM game_backup_store ORDER BY id DESC LIMIT 5)")

async def save_backup_to_db(source="auto", force=False):
    """فایل بازی را (فشرده) داخل دیتابیس ذخیره می‌کند؛ اگر BACKUP_DATABASE_URL هم باشد، آنجا هم."""
    import zlib
    data = await export_game_backup_dict()
    _ok_b, _why_b = _backup_sane(data)
    if not _ok_b:
        print(f"save_backup_to_db: بکاپ ناقص ذخیره نشد ({_why_b})")
        return False
    js = json.dumps(data, ensure_ascii=False, default=str)
    h = hashlib.md5(json.dumps({k: v for k, v in data.items() if k != "meta"}, ensure_ascii=False,
                               default=str, sort_keys=True).encode("utf-8")).hexdigest()
    if not force and _LAST_DB_BACKUP_HASH["h"] == h:
        return True   # تغییری نکرده
    raw = zlib.compress(js.encode("utf-8"), 6)
    ok = False
    try:
        async with db_pool.acquire() as conn:
            await _store_backup_row(conn, raw, source)
        ok = True
    except Exception as e:
        print(f"save_backup_to_db(main): {type(e).__name__}: {e}")
    if BACKUP_DATABASE_URL:
        try:
            c2 = await asyncpg.connect(BACKUP_DATABASE_URL, timeout=15)
            try:
                await _store_backup_row(c2, raw, source)
                ok = True
            finally:
                await c2.close()
        except Exception as e:
            print(f"save_backup_to_db(url): {type(e).__name__}: {e}")
    if ok:
        _LAST_DB_BACKUP_HASH["h"] = h
    return ok

async def load_latest_db_backup():
    import zlib
    row = await dbr("SELECT data, created_at FROM game_backup_store ORDER BY id DESC LIMIT 1")
    if not row:
        return None
    return json.loads(zlib.decompress(bytes(row["data"])).decode("utf-8"))

async def db_backup_loop():
    """ذخیره داخل DB حداکثر هر چند ساعت (سقف درخواست ماهانه)."""
    await asyncio.sleep(180)
    while True:
        try:
            if not DB_DEGRADED:
                await save_backup_to_db("auto")
        except Exception as e:
            print(f"db_backup_loop: {type(e).__name__}: {e}")
        await asyncio.sleep(DB_BACKUP_INTERVAL)

async def restore_game_backup_from_dict(data: dict):
    """بازگردانی امن بکاپ:
    - فقط جداول موجود در دیتابیس فعلی
    - فقط ستون‌های موجود (ستون اضافه در فایل نادیده)
    - اول همه جدول‌ها خالی می‌شوند، بعد users، بعد بقیه (FK خراب نمی‌شود)
    - ثبت‌نام وسط بازگردانی دیگر دادهٔ ادمین را خراب نمی‌کند
    """
    if not isinstance(data, dict) or "tables" not in data:
        raise ValueError("فرمت فایل نامعتبر است")
    tables = data.get("tables") or {}
    if not isinstance(tables, dict) or not tables:
        raise ValueError("هیچ جدولی در بکاپ نیست")

    restored, skipped, row_errors = [], [], 0
    per_table_errors = {}

    async with db_pool.acquire() as conn:
        # جداول و ستون‌های واقعی دیتابیس
        db_tables = {
            r["table_name"]
            for r in await conn.fetch(
                """SELECT table_name FROM information_schema.tables
                   WHERE table_schema='public' AND table_type='BASE TABLE'"""
            )
        }
        col_rows = await conn.fetch(
            """SELECT table_name, column_name FROM information_schema.columns
               WHERE table_schema='public'"""
        )
        db_cols = {}
        for r in col_rows:
            db_cols.setdefault(r["table_name"], set()).add(r["column_name"])

        # PKها برای ON CONFLICT
        pk_rows = await conn.fetch(
            """SELECT tc.table_name, kcu.column_name
               FROM information_schema.table_constraints tc
               JOIN information_schema.key_column_usage kcu
                 ON tc.constraint_name = kcu.constraint_name
                AND tc.table_schema = kcu.table_schema
               WHERE tc.table_schema='public' AND tc.constraint_type='PRIMARY KEY'
               ORDER BY kcu.ordinal_position"""
        )
        pk_map = {}
        for r in pk_rows:
            pk_map.setdefault(r["table_name"], []).append(r["column_name"])

        # فقط جداول مشترک (و غیرحجیم/بازگشتی)
        target_names = [
            t for t in tables.keys()
            if t in db_tables and t not in _BACKUP_SKIP_TABLES and isinstance(tables.get(t), list)
        ]
        # ترتیب: users اول، بعد جداول وابستهٔ شناخته‌شده، بعد بقیه
        priority = [
            "users",
            "eitaa_users",
            "market",
            "bot_settings",
            "lottery",
            "boss_event",
            "auction",
            "invites",
            "gift_codes",
            "games",
            "bounties",
            "heists",
            "sports_cars",
            "business_shops",
            "link_codes",
            "web_group_messages",
            "web_chat_archive",
            "web_notifications",
            "notification_log",
            "eitaa_notification_log",
            "member_rewards",
            "global_bomb",
        ]
        ordered = []
        for p in priority:
            if p in target_names:
                ordered.append(p)
        for t in sorted(target_names):
            if t not in ordered:
                ordered.append(t)

        # قطع موقت FK تا ترتیب insert مهم نباشد و CASCADE وسط کار خراب نکند
        try:
            await conn.execute("SET session_replication_role = 'replica'")
            fk_off = True
        except Exception as e:
            print(f"restore fk off: {e}")
            fk_off = False

        try:
            # ۱) خالی کردن همهٔ جداول هدف
            for tname in ordered:
                for sql in (
                    f'TRUNCATE TABLE "{tname}" CASCADE',
                    f'DELETE FROM "{tname}"',
                ):
                    try:
                        await conn.execute(sql)
                        break
                    except Exception as e:
                        print(f"clear {tname}: {e}")

            # ۲) درج ردیف‌ها
            for tname in ordered:
                rows = tables.get(tname) or []
                allowed = db_cols.get(tname) or set()
                if not allowed:
                    skipped.append(tname)
                    continue
                pks = pk_map.get(tname) or []
                ok_rows = 0
                terr = 0
                for row in rows:
                    if not isinstance(row, dict) or not row:
                        continue
                    cols, vals = [], []
                    for c, v in row.items():
                        c = str(c)
                        if c.startswith("_") or c not in allowed:
                            continue
                        cols.append(c)
                        vals.append(v)
                    if not cols:
                        continue
                    placeholders = ", ".join(f"${i+1}" for i in range(len(cols)))
                    col_sql = ", ".join(f'"{c}"' for c in cols)
                    sql = f'INSERT INTO "{tname}" ({col_sql}) VALUES ({placeholders})'
                    # اگر PK داریم و ردیف تکراری بود (ثبت‌نام وسط کار)، آپدیت کن
                    if pks and all(pk in cols for pk in pks):
                        non_pk = [c for c in cols if c not in pks]
                        if non_pk:
                            sets = ", ".join(f'"{c}" = EXCLUDED."{c}"' for c in non_pk)
                            pklist = ", ".join(f'"{c}"' for c in pks)
                            sql = (
                                f'INSERT INTO "{tname}" ({col_sql}) VALUES ({placeholders}) '
                                f'ON CONFLICT ({pklist}) DO UPDATE SET {sets}'
                            )
                        else:
                            pklist = ", ".join(f'"{c}"' for c in pks)
                            sql = (
                                f'INSERT INTO "{tname}" ({col_sql}) VALUES ({placeholders}) '
                                f'ON CONFLICT ({pklist}) DO NOTHING'
                            )
                    try:
                        await conn.execute(sql, *vals)
                        ok_rows += 1
                    except Exception as e:
                        terr += 1
                        row_errors += 1
                        if terr <= 5:
                            print(f"restore row {tname}: {type(e).__name__}: {e}")
                per_table_errors[tname] = terr
                restored.append(f"{tname}:{ok_rows}/{len(rows)}")
                # sequence
                try:
                    await conn.execute(
                        f'SELECT setval(pg_get_serial_sequence(\'"{tname}"\', \'id\'), '
                        f'COALESCE((SELECT MAX(id) FROM "{tname}"), 1), true)'
                    )
                except Exception:
                    pass

            # جداول بکاپ که در DB نیستند
            for tname in tables.keys():
                if tname not in db_tables and tname not in _BACKUP_SKIP_TABLES:
                    skipped.append(tname)
        finally:
            if fk_off:
                try:
                    await conn.execute("SET session_replication_role = 'origin'")
                except Exception as e:
                    print(f"restore fk on: {e}")

    _user_cache_invalidate()
    global market_prices, current_weather, current_weather_expire
    if isinstance(data.get("market_prices"), dict):
        market_prices.update(data["market_prices"])
        try:
            await save_market_to_db()
        except Exception as e:
            print(f"restore market_prices: {e}")
    if data.get("current_weather"):
        current_weather = data["current_weather"]
    if data.get("current_weather_expire") is not None:
        try:
            current_weather_expire = float(data["current_weather_expire"] or 0)
        except Exception:
            pass
    try:
        await write_backup_file()
    except Exception as e:
        print(f"restore write_backup_file: {e}")

    # وضعیت users برای گزارش
    users_ok = 0
    try:
        users_ok = int(await dbv("SELECT COUNT(*) FROM users") or 0)
    except Exception:
        pass
    print(f"[RESTORE] restored={restored} skipped={skipped} row_errors={row_errors} users_now={users_ok}")
    return {
        "restored": restored,
        "skipped": skipped,
        "row_errors": row_errors,
        "per_table_errors": per_table_errors,
        "users_count": users_ok,
    }

async def download_bale_file(file_id: str) -> bytes:
    """دانلود فایل از بله با چند روش جایگزین (GET/POST و مسیرهای رایج)."""
    file_id = str(file_id).strip()
    if not file_id:
        raise RuntimeError("file_id خالی است")
    timeout = aiohttp.ClientTimeout(total=120)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        payload = None
        last_err = None
        for method, kwargs in (
            ("get", {"params": {"file_id": file_id}}),
            ("post", {"json": {"file_id": file_id}}),
            ("post", {"data": {"file_id": file_id}}),
        ):
            try:
                url = f"https://tapi.bale.ai/bot{TOKEN}/getFile"
                async with getattr(session, method)(url, **kwargs) as resp:
                    payload = await resp.json(content_type=None)
                if isinstance(payload, dict) and payload.get("ok"):
                    break
                last_err = (payload or {}).get("description") if isinstance(payload, dict) else str(payload)
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                payload = None
        if not isinstance(payload, dict) or not payload.get("ok"):
            raise RuntimeError(last_err or "getFile failed")
        result = payload.get("result") or {}
        file_path = result.get("file_path") or result.get("path")
        direct = result.get("file_url") or result.get("url") or result.get("link")
        candidates = []
        if direct:
            candidates.append(str(direct))
        if file_path:
            fp = str(file_path)
            if fp.startswith("http"):
                candidates.append(fp)
            else:
                candidates.append(f"https://tapi.bale.ai/file/bot{TOKEN}/{fp.lstrip('/')}")
                candidates.append(f"https://tapi.bale.ai/file/{TOKEN}/{fp.lstrip('/')}")
                candidates.append(f"https://api.bale.ai/file/bot{TOKEN}/{fp.lstrip('/')}")
        if not candidates:
            raise RuntimeError(f"مسیر فایل پیدا نشد: {str(result)[:300]}")
        last_dl_err = None
        for dl in candidates:
            try:
                async with session.get(dl) as resp2:
                    if resp2.status >= 400:
                        last_dl_err = f"download {resp2.status} ({dl[:80]})"
                        continue
                    data = await resp2.read()
                    if data:
                        return data
                    last_dl_err = "فایل خالی بود"
            except Exception as e:
                last_dl_err = f"{type(e).__name__}: {e}"
        raise RuntimeError(last_dl_err or "دانلود ناموفق")


def _decode_backup_bytes(raw: bytes) -> dict:
    """پشتیبانی از JSON خام، gzip و zlib (بکاپ دیتابیس)."""
    if not raw:
        raise ValueError("فایل خالی است")
    data = raw
    if len(data) >= 2 and data[0] == 0x1f and data[1] == 0x8b:
        import gzip
        data = gzip.decompress(data)
    else:
        try:
            import zlib
            data = zlib.decompress(data)
        except Exception:
            pass
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError("محتوای بکاپ باید یک آبجکت JSON باشد")
    if "tables" not in obj:
        if obj and all(isinstance(v, list) for v in obj.values()):
            obj = {"tables": obj}
        else:
            raise ValueError("کلید tables در فایل بکاپ نیست")
    return obj

async def check_db_alive() -> bool:
    global db_pool
    if db_pool is None:
        return False
    try:
        await dbv("SELECT 1")
        return True
    except Exception as e:
        print(f"check_db_alive: {type(e).__name__}: {e}")
        return False

_EMERGENCY = {"last": 0.0, "busy": False}
EMERGENCY_MIN_GAP = 300   # حداقل فاصله‌ی دو بکاپ اضطراری (ثانیه) تا چت ادمین پر نشود

async def emergency_backup_to_admin(reason, force=False):
    """به‌محض مشکل سرور، فایل بکاپ را مستقیم به چت ادمین می‌فرستد.
    اول خروجی تازه از DB؛ اگر نشد آخرین فایل محلی؛ اگر آن هم نبود پیام هشدار."""
    now = time.time()
    if _EMERGENCY["busy"]:
        return False
    if not force and now - _EMERGENCY["last"] < EMERGENCY_MIN_GAP:
        return False
    _EMERGENCY["busy"] = True
    _EMERGENCY["last"] = now
    ok = False
    try:
        cap = (f"🚨 بکاپ اضطراری — ربات شبیه ساز زندگی\n⚠️ دلیل: {str(reason)[:200]}\n🕒 {to_jalali_datetime(now)}")
        try:
            ok = await send_backup_document(ADMIN_ID, caption=cap, from_db=True, force_fresh=True)
        except Exception as e:
            print(f"emergency_backup: {type(e).__name__}: {e}")
        if not ok:
            try:
                await bot.send_message(ADMIN_ID, f"🚨 مشکل سرور: {str(reason)[:200]}\n❌ ارسال فایل بکاپ ممکن نشد (فایل محلی/DB در دسترس نیست).")
            except Exception:
                pass
    finally:
        _EMERGENCY["busy"] = False
    return ok

_ERR_TIMES = collections.deque(maxlen=60)

def note_handler_error():
    """اگر در ۶۰ ثانیه ≥۱۵ خطای هندلر رخ داد، سرور مشکل دارد → بکاپ اضطراری."""
    now = time.time()
    _ERR_TIMES.append(now)
    if sum(1 for t in _ERR_TIMES if now - t < 60) >= 15:
        _safe_bg(emergency_backup_to_admin("انفجار خطا: ۱۵ خطا در ۶۰ ثانیه"))

async def notify_admin_db_problem(err: str = ""):
    try:
        await bot.send_message(
            ADMIN_ID,
            "⚠️ *مشکل دیتابیس — ربات شبیه ساز زندگی*\n\n"
            "اتصال دیتابیس قطع یا خطا دارد.\n"
            "ربات *خاموش نمی‌شود* و بدون DB ادامه می‌دهد (خواندن از کش در حد امکان).\n"
            "آخرین فایل بکاپ هر ۱۵ دقیقه به کانال خصوصی فرستاده می‌شود.\n"
            "بعد از وصل شدن، در صورت نیاز «بازگردانی» بزن.\n"
            f"جزئیات: `{err[:200]}`"
        )
    except Exception as e:
        print(f"notify_admin_db_problem: {e}")


async def backup_and_health_loop():
    """بکاپ دوره‌ای به کانال خصوصی + پایش DB.
    اگر DB قطع شد: به ادمین خبر بده، با آخرین فایل محلی ادامه بده، ربات خاموش نشود."""
    global DB_DEGRADED
    last_backup = 0.0
    last_retry = 0.0
    last_ping = 0.0
    last_local = 0.0
    while True:
        await asyncio.sleep(30)
        now = time.time()
        try:
            if not DB_DEGRADED and now - last_local >= 600:
                last_local = now
                try:
                    await write_backup_file()
                except Exception as e:
                    print(f"local snapshot: {e}")
            if now - last_ping >= DB_HEALTH_CHECK_INTERVAL:
                last_ping = now
                alive = await check_db_alive()
            else:
                alive = not DB_DEGRADED
                if DB_DEGRADED:
                    alive = False

            if not alive:
                if not DB_DEGRADED:
                    DB_DEGRADED = True
                    await notify_admin_db_problem("connection failed")
                    _safe_bg(emergency_backup_to_admin("اتصال دیتابیس قطع شد", force=True))
                interval = BACKUP_INTERVAL_DEGRADED
                if now - last_retry >= DB_RETRY_INTERVAL:
                    last_retry = now
                    try:
                        await init_db()
                        if await check_db_alive():
                            DB_DEGRADED = False
                            alive = True
                            try:
                                await bot.send_message(
                                    ADMIN_ID,
                                    "✅ دیتابیس دوباره وصل شد.\nبکاپ کانال: هر ۲ ساعت · ذخیره DB: هر ۶ ساعت.",
                                )
                            except Exception:
                                pass
                            interval = BACKUP_INTERVAL_NORMAL
                    except Exception as e:
                        print(f"db retry: {e}")
            else:
                if DB_DEGRADED:
                    DB_DEGRADED = False
                    try:
                        await bot.send_message(ADMIN_ID, "✅ دیتابیس ربات شبیه‌ساز زندگی پایدار شد.")
                    except Exception:
                        pass
                interval = BACKUP_INTERVAL_NORMAL

            if now - last_backup >= interval:
                last_backup = now
                try:
                    await send_backup_document(
                        BACKUP_CHANNEL_ID,
                        caption=(
                            "📦 فایل بازی — ربات شبیه ساز زندگی\n"
                            + ("⚠️ حالت اضطراری — DB قطع (فایل محلی)" if DB_DEGRADED
                               else "⏱ بکاپ خودکار کانال خصوصی")
                        ),
                        from_db=not DB_DEGRADED,
                    )
                    if not DB_DEGRADED and alive:
                        try:
                            await save_backup_to_db("channel_backup")
                        except Exception as e:
                            print(f"channel-coupled db backup: {e}")
                except Exception as e:
                    print(f"backup loop send: {e}")
                    if not DB_DEGRADED:
                        DB_DEGRADED = True
                        await notify_admin_db_problem(str(e))
                        _safe_bg(emergency_backup_to_admin(f"خطا در بکاپ دوره‌ای: {type(e).__name__}", force=True))
        except Exception as e:
            print(f"backup_and_health_loop: {e}")


_MEMBER_CACHE = {}
_MEMBER_CACHE_TTL = 300.0  # ۲ دقیقه — get_chat_member خیلی کند است

def invalidate_membership(uid=None):
    if uid is None:
        _MEMBER_CACHE.clear()
    else:
        _MEMBER_CACHE.pop(int(uid), None)

async def check_membership(uid):
    """True = عضو است. False = عضو نیست یا خطا (خطا مثل عضو نبودن حساب می‌شود)."""
    try:
        uid = int(uid)
        if uid >= 8_000_000_000_000:
            return True   # حساب محلی وب/ایتا
    except Exception:
        return False
    now = time.time()
    hit = _MEMBER_CACHE.get(uid)
    if hit and (now - hit[0]) < _MEMBER_CACHE_TTL:
        return hit[1]
    try:
        m = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=uid)
        ok = m.status in ("member", "administrator", "creator")
    except Exception as e:
        print(f"membership check for {uid}: {type(e).__name__}: {e}")
        ok = False
    _MEMBER_CACHE[uid] = (now, ok)
    if len(_MEMBER_CACHE) > 20000:
        for k in list(_MEMBER_CACHE.keys())[:8000]:
            _MEMBER_CACHE.pop(k, None)
    return ok

def join_channel_keyboard():
    kb = InlineKeyboardBuilder()
    kb.button("📢 عضویت در کانال", url=CHANNEL_URL)
    kb.button("✅ عضو شدم", callback_data="check_join_again")
    kb.adjust(1)
    return kb.as_markup()

JOIN_CHANNEL_TEXT = (
    f"⚠️ **شما عضو کانال اصلی نیستید!**\n\n"
    f"برای استفاده از ربات ابتدا در کانال اصلی عضو شوید:\n"
    f"`{CHANNEL_ID}`\n\n"
    f"پس از عضویت روی «✅ عضو شدم» بزنید."
)

async def require_channel_member(event, *, edit=False):
    """اگر عضو نباشد پیام عضویت می‌فرستد و False برمی‌گرداند. ادمین همیشه True."""
    uid = getattr(getattr(event, "from_user", None), "id", None)
    if uid is None:
        return False
    if uid == ADMIN_ID:
        return True
    if await check_membership(uid) is True:
        return True
    try:
        if hasattr(event, "data"):
            try:
                await event.answer("❌ ابتدا عضو کانال شوید!", show_alert=True)
            except Exception:
                pass
            if edit:
                await safe_edit(event, JOIN_CHANNEL_TEXT, join_channel_keyboard())
            else:
                await event.message.answer(JOIN_CHANNEL_TEXT, reply_markup=join_channel_keyboard())
        else:
            await event.answer(JOIN_CHANNEL_TEXT, reply_markup=join_channel_keyboard())
    except Exception as e:
        print(f"require_channel_member: {type(e).__name__}: {e}")
    return False

async def get_bale_info(uid):
    r = {"first_name": None, "last_name": None, "username": None, "ok": False}
    try:
        c = await bot.get_chat(uid)
        r.update(first_name=getattr(c, 'first_name', None), last_name=getattr(c, 'last_name', None), username=getattr(c, 'username', None), ok=True)
    except:
        try:
            m = await bot.get_chat_member(chat_id=uid, user_id=uid)
            u = getattr(m, 'user', None)
            if u: r.update(first_name=getattr(u, 'first_name', None), last_name=getattr(u, 'last_name', None), username=getattr(u, 'username', None), ok=True)
        except: pass
    return r

_BROADCAST_ABORT = {"running": False, "abort": False}
BROADCAST_GAP = 0.21     # فاصله‌ی بین ارسال به هر نفر (ثانیه)

async def relay_admin_broadcast(message, target_id):
    """ارسال پیام ادمین بدون دستکاری رسانه یا پیام فورواردشده."""
    forwarded = any(getattr(message, attr, None) for attr in (
        "forward_date", "forward_from", "forward_from_chat", "forward_sender_name", "forward_origin"
    ))

    async def call_method(obj, method_name, **kwargs):
        method = getattr(obj, method_name, None)
        if not callable(method):
            return False
        try:
            await method(**kwargs)
            return True
        except TypeError:
            try:
                await method(*kwargs.values())
                return True
            except Exception as exc:
                print(f"broadcast {method_name}: {type(exc).__name__}: {exc}")
        except Exception as exc:
            print(f"broadcast {method_name}: {type(exc).__name__}: {exc}")
        return False

    chat_id = getattr(getattr(message, "chat", None), "id", None)
    message_id = getattr(message, "message_id", None)
    if chat_id is None or message_id is None:
        raise RuntimeError("شناسه پیام مبدأ برای ارسال رسانه پیدا نشد")

    if forwarded:
        if await call_method(message, "forward_to", chat_id=target_id):
            return
        if await call_method(bot, "forward_message", chat_id=target_id,
                              from_chat_id=chat_id, message_id=message_id):
            return
        raise RuntimeError("متد فوروارد برای حفظ مشخصات پیام اصلی در دسترس نیست")

    if await call_method(message, "copy_to", chat_id=target_id):
        return
    if await call_method(bot, "copy_message", chat_id=target_id,
                         from_chat_id=chat_id, message_id=message_id):
        return

    # آخرین راه‌حل: فوروارد، تا رسانه/فایل از بین نرود.
    if await call_method(message, "forward_to", chat_id=target_id):
        return
    if await call_method(bot, "forward_message", chat_id=target_id,
                         from_chat_id=chat_id, message_id=message_id):
        return
    raise RuntimeError("روش کپی یا فوروارد پیام در نسخه نصب‌شده کتابخانه در دسترس نیست")


async def send_sticker_message(chat_id, file_id):
    try:
        sender = getattr(bot, "send_sticker", None)
        if not callable(sender):
            raise RuntimeError("متد send_sticker موجود نیست")
        try: return await sender(chat_id=chat_id, sticker=file_id)
        except TypeError: return await sender(chat_id, file_id)
    except Exception as e:
        print(f"send_sticker_message({chat_id}): {type(e).__name__}: {e}")
        return None

async def delete_sent_message(chat_id, sent_message):
    if sent_message is None: return False
    try:
        deleter = getattr(sent_message, "delete", None)
        if callable(deleter):
            await deleter(); return True
    except Exception as e:
        print(f"message.delete: {type(e).__name__}: {e}")
    try:
        deleter = getattr(bot, "delete_message", None)
        mid = getattr(sent_message, "message_id", None)
        if callable(deleter) and mid is not None:
            try: await deleter(chat_id=chat_id, message_id=mid)
            except TypeError: await deleter(chat_id, mid)
            return True
    except Exception as e:
        print(f"bot.delete_message: {type(e).__name__}: {e}")
    return False

async def send_temporary_sticker(chat_id, file_id, seconds):
    sent = await send_sticker_message(chat_id, file_id)
    if sent is not None:
        try: await asyncio.sleep(seconds)
        finally: await delete_sent_message(chat_id, sent)
    return sent

async def is_spam(uid, is_private: bool = True):
    """ضد اسپم فقط پیوی: ۵ اکشن (پیام/دکمه) در ۲ ثانیه → ۳۰ ثانیه سکوت."""
    try:
        uid = int(uid)
    except Exception:
        return False
    now = time.time()
    if uid in spam_banned_users:
        if now < float(spam_banned_users[uid]):
            return True
        del spam_banned_users[uid]
        try:
            getattr(main_handler, "_spam_announced", set()).discard(uid)
        except Exception:
            pass
    if not is_private:
        return False
    if uid not in user_message_times:
        user_message_times[uid] = []
    user_message_times[uid] = [tt for tt in user_message_times[uid] if now - tt < 2.0]
    user_message_times[uid].append(now)
    if len(user_message_times[uid]) >= 5:
        spam_banned_users[uid] = now + 30.0
        user_message_times[uid] = []
        return True
    return False

# ==================== بیهوشی و افسردگی ====================
_BG_TASKS = set()

def _track_task(t, name=""):
    """رفرنسِ تسک را نگه می‌دارد (وگرنه ممکن است وسط کار GC شود) و مرگ ناگهانی را لاگ می‌کند."""
    _BG_TASKS.add(t)
    def _done(task, _n=name):
        _BG_TASKS.discard(task)
        try:
            if not task.cancelled() and task.exception() is not None:
                print(f"[TASK DIED] {_n}: {type(task.exception()).__name__}: {task.exception()}")
                if _n != "bg":
                    _safe_bg(emergency_backup_to_admin(f"حلقه‌ی {_n} از کار افتاد: {type(task.exception()).__name__}"))
        except Exception:
            pass
    t.add_done_callback(_done)
    return t

def _safe_bg(coro):
    """اجرای پس‌زمینه بدون اینکه خطا یا معطلی به هندلر برسد."""
    async def _run():
        try:
            await coro
        except Exception as e:
            print(f"bg task: {type(e).__name__}: {e}")
    try:
        _track_task(asyncio.get_event_loop().create_task(_run()), "bg")
    except Exception:
        try: coro.close()
        except Exception: pass

async def add_coins(uid, delta):
    """افزودن/کسر اتمیک سکه (بدون خواندن موجودی کهنه)."""
    uid = int(uid); delta = int(delta)
    await dbx("UPDATE users SET coins = coins + $1 WHERE user_id = $2", delta, uid)
    hit = _user_cache.get(uid)
    if hit:
        d = dict(hit[1])
        d["coins"] = int(d.get("coins") or 0) + delta
        _user_cache[uid] = (time.time(), d)

_DEPLETION_LAST = {}

async def apply_depletion_effects(uid):
    uid = int(uid)
    now = time.time()
    # حداکثر هر ۴۵ ثانیه یک‌بار برای هر کاربر (منوی سریع‌تر)
    if now - _DEPLETION_LAST.get(uid, 0) < 45:
        return
    _DEPLETION_LAST[uid] = now
    if len(_DEPLETION_LAST) > 30000:
        for k in list(_DEPLETION_LAST.keys())[:12000]:
            _DEPLETION_LAST.pop(k, None)
    u = await get_user(uid)
    if not u: return
    updates = {}
    unc_until = u.get('unconscious_until', 0) or 0
    dep_until = u.get('depressed_until', 0) or 0
    energy = u.get('energy', 100) or 0
    happiness = u.get('happiness', 100) or 0
    health = u.get('health', 100) or 0

    if unc_until > 0 and unc_until <= now:
        if energy <= 0: updates['energy'] = WAKE_UP_ENERGY
        updates['unconscious_until'] = 0
    elif energy <= 0 and unc_until <= now:
        updates['energy'] = 0
        updates['unconscious_until'] = now + UNCONSCIOUS_DURATION
        updates['health'] = max(0, health - UNCONSCIOUS_HEALTH_LOSS)
        try: await bot.send_message(uid, f"😵 **بیهوش شدید!**\n\n⚡ انرژی‌تان صفر شد.\n⏰ ۳ ساعت بیهوش هستید.\n❤️ {UNCONSCIOUS_HEALTH_LOSS} واحد سلامتی از دست دادید.")
        except: pass

    if dep_until > 0 and dep_until <= now:
        if happiness <= 0: updates['happiness'] = RECOVER_HAPPINESS
        updates['depressed_until'] = 0
    elif happiness <= 0 and dep_until <= now:
        updates['happiness'] = 0
        updates['depressed_until'] = now + DEPRESSION_DURATION
        try: await bot.send_message(uid, "😢 **افسردگی!**\n\n😊 شادی‌تان صفر شد.\n⏰ ۳ ساعت افسرده هستید.\n🏥 برای درمان سریع به بیمارستان بروید یا صبر کنید.")
        except: pass

    if updates: await update_user(uid, **updates)


async def is_incapacitated(uid):
    u = await get_user(uid)
    if not u: return None, 0
    now = time.time()
    unc = (u.get('unconscious_until', 0) or 0)
    dep = (u.get('depressed_until', 0) or 0)
    if unc > now: return 'unconscious', int(unc - now)
    if dep > now: return 'depressed', int(dep - now)
    return None, 0

# ==================== حلقه‌ها ====================
async def spam_cleanup_loop():
    while True:
        await asyncio.sleep(600)
        now = time.time()
        try:
            await dbx("DELETE FROM notification_log WHERE sent_at < $1", now - 30*86400)
        except Exception as e:
            print(f"notification log cleanup: {e}")
        try:
            for uid in list(user_message_times.keys()):
                user_message_times[uid] = [t for t in user_message_times[uid] if now - t < 60]
                if not user_message_times[uid]: user_message_times.pop(uid, None)
            for uid in list(spam_banned_users.keys()):
                if now >= spam_banned_users[uid]:
                    spam_banned_users.pop(uid, None)
                    getattr(main_handler,"_spam_announced",set()).discard(uid)
            for _d in (GROUP_LB_SESSIONS, GROUP_UI_OWNERS, GROUP_PANELS):
                if len(_d) > 3000:
                    for _k in list(_d.keys())[:len(_d) - 1500]:
                        _d.pop(_k, None)
        except Exception as e:
            print(f"spam_cleanup_loop: {type(e).__name__}: {e}")


async def pet_notification_loop():
    while True:
        await asyncio.sleep(3600)
        try:
            now = time.time()
            users = await dba("""SELECT user_id, pet_type, pet_last_fed,
                    pet_hungry_notified, pet_dead_notified
                    FROM users WHERE pet_type IS NOT NULL AND pet_type != ''""")
            for u in users:
                uid = u['user_id']; pt = u['pet_type']
                if not pt or pt not in PETS: continue
                fed = u['pet_last_fed'] or 0
                days = int((now - fed) // 86400)
                p = PETS[pt]
                hung_flag = u['pet_hungry_notified'] or 0
                dead_flag = u['pet_dead_notified'] or 0
                if days >= 5 and dead_flag < fed:
                    await send_user_notification(uid, f"💀 **حیوان شما مرد!**\n\n{p['name']} گرسنه ماند و از دنیا رفت.\n\n🛒 از منوی **حیوان خانگی** می‌توانید حیوان جدید بخرید.", "general", f"pet_dead:{fed}")
                    await dbx("UPDATE users SET pet_dead_notified=$1 WHERE user_id=$2", fed, uid)
                elif 3 <= days < 5 and hung_flag < fed:
                    await send_user_notification(uid, f"😢 **حیوان شما گرسنه است!**\n\n{p['name']} {days} روز غذا نخورده.\n🍖 لطفاً از منوی حیوان به او غذا بدهید.", "general", f"pet_hungry:{fed}")
                    await dbx("UPDATE users SET pet_hungry_notified=$1 WHERE user_id=$2", fed, uid)
        except Exception as e: print(f"pet_notification_loop: {type(e).__name__}: {e}")


async def invite_check_loop():
    while True:
        await asyncio.sleep(600)
        try:
            async with db_pool.acquire() as conn:
                pending = await conn.fetch("SELECT * FROM invites WHERE status = 'pending'")
                active = await conn.fetch("SELECT * FROM invites WHERE status = 'active'")
            for inv in pending:
                if await check_membership(inv['invitee_id']) is True:
                    u = await get_user(inv['invitee_id'])
                    if u and u.get('name') and u.get('name') != "temp":
                        await verify_invite_reward(inv['invitee_id'])
            for inv in active:
                if await check_membership(inv['invitee_id']) is False:
                    changed = False
                    async with db_pool.acquire() as conn:
                        async with conn.transaction():
                            changed = await conn.fetchval("UPDATE invites SET status='failed' WHERE invitee_id=$1 AND status='active' RETURNING invitee_id", inv['invitee_id'])
                            if changed:
                                await conn.execute("UPDATE users SET coins=coins-$1 WHERE user_id=$2", INVITE_PENALTY, inv['inviter_id'])
                    if changed:
                        await send_user_notification(inv['inviter_id'], f"⚠️ **اخطار!**\n💰 -{INVITE_PENALTY} سکه به دلیل خروج کاربر دعوت‌شده.", "gifts", f"invite_failed:{inv['invitee_id']}")
        except Exception as e: print(f"invite_loop: {e}")


async def market_hourly_loop():
    while True:
        await asyncio.sleep(3600)
        try:
            for k in market_prices:
                if k == "stock_price":
                    continue  # قیمت سهام در چرخه مستقل ۳۰ دقیقه‌ای تغییر می‌کند
                market_prices[k] = max(1, int(market_prices[k] * random.uniform(0.95, 1.05)))
            await save_market_to_db()
        except Exception as e: print(f"market_hourly: {e}")


async def market_daily_loop():
    while True:
        await asyncio.sleep(86400)
        try:
            evs = [{"name":"gas","msg":"⛽ **نوسان بنزین!**","change":random.uniform(0.7,1.5)}, {"name":"car","msg":"🚗 **نوسان خودرو!**","change":random.uniform(0.7,1.4)}, {"name":"motorcycle","msg":"🛵 **نوسان موتور!**","change":random.uniform(0.7,1.4)}, {"name":"computer","msg":"💻 **نوسان کامپیوتر!**","change":random.uniform(0.7,1.4)}]
            ev = random.choice(evs)
            if ev["name"] == "gas": market_prices["gas_per_percent"] = max(1, int(market_prices["gas_per_percent"] * ev["change"]))
            elif ev["name"] == "car": market_prices["car"] = max(1000, int(market_prices["car"] * ev["change"]))
            elif ev["name"] == "motorcycle": market_prices["motorcycle"] = max(500, int(market_prices["motorcycle"] * ev["change"]))
            elif ev["name"] == "computer": market_prices["computer"] = max(1000, int(market_prices["computer"] * ev["change"]))
            else: market_prices["stock_price"] = max(500, int(market_prices["stock_price"] * ev["change"]))
            await save_market_to_db()
            for u in await get_all_users():
                if u.get('name') and u.get('name') != "temp" and not u.get('is_banned') and u.get('notifications_enabled', True):
                    await send_user_notification(u['user_id'], f"{ev['msg']}\nقیمت‌ها در بازار تغییر کردند.", "events", f"market:{ev['name']}:{datetime.date.today().isoformat()}")
        except Exception as e: print(f"market_daily: {e}")


async def stock_market_loop():
    """قیمت سهم هر ۳۰ دقیقه با نوسان محدود و ذخیره‌شده در دیتابیس تغییر می‌کند."""
    global stock_price_next_update_at
    while True:
        await asyncio.sleep(STOCK_PRICE_INTERVAL)
        try:
            old_price = int(market_prices.get("stock_price", STOCK_PRICE_MIN) or STOCK_PRICE_MIN)
            change = random.uniform(-0.08, 0.08)
            new_price = max(STOCK_PRICE_MIN, min(1_000_000, int(old_price * (1 + change))))
            if new_price == old_price:
                new_price = max(STOCK_PRICE_MIN, old_price + random.choice([-1, 1]))
            market_prices["stock_price"] = new_price
            await save_market_to_db()
            stock_price_next_update_at = time.time() + STOCK_PRICE_INTERVAL
            print(f"[STOCK] {old_price} -> {new_price} ({(new_price/old_price-1)*100:+.2f}%)")
        except Exception as e:
            print(f"stock_market_loop: {type(e).__name__}: {e}")


def calculate_wealth_tax(wealth):
    """مالیات پلکانی هفتگی؛ فقط روی بخش مازاد هر آستانه محاسبه می‌شود."""
    wealth = max(0, int(wealth or 0))
    if wealth <= WEALTH_TAX_FREE_LIMIT:
        return 0
    tax = min(wealth - WEALTH_TAX_FREE_LIMIT, 500_000) * 0.05
    if wealth > 1_000_000:
        tax += min(wealth - 1_000_000, 1_000_000) * 0.07
    if wealth > 2_000_000:
        tax += (wealth - 2_000_000) * 0.10
    return int(tax)


async def wealth_tax_loop():
    """هر بازیکن هفته‌ای یک‌بار، بر اساس مجموع سکه و موجودی بانک مالیات می‌دهد."""
    while True:
        await asyncio.sleep(3600)
        now = time.time()
        try:
            rows = await dba("""SELECT user_id, name, coins, bank, next_wealth_tax_at
                    FROM users WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE""")
            for user_row in rows:
                user = dict(user_row)
                due = float(user.get("next_wealth_tax_at", 0) or 0)
                if due <= 0:
                    await update_user(user["user_id"], next_wealth_tax_at=now + WEALTH_TAX_INTERVAL)
                    continue
                if now < due:
                    continue
                tax = 0
                async with db_pool.acquire() as conn:
                    async with conn.transaction():
                        locked = await conn.fetchrow("SELECT coins, bank, next_wealth_tax_at FROM users WHERE user_id=$1 FOR UPDATE", user["user_id"])
                        if not locked or float(locked["next_wealth_tax_at"] or 0) > now:
                            continue
                        tax = calculate_wealth_tax(max(0, int(locked["coins"] or 0)) + max(0, int(locked["bank"] or 0)))
                        cpart = min(max(0, int(locked["coins"] or 0)), tax)
                        bpart = tax - cpart
                        await conn.execute("UPDATE users SET coins=coins-$1, bank=bank-$2, next_wealth_tax_at=$3 WHERE user_id=$4",
                                           cpart, bpart, now + WEALTH_TAX_INTERVAL, user["user_id"])
                if tax:
                    await send_user_notification(user["user_id"],
                        f"🧾 **مالیات ثروت هفتگی**\n\n💰 دارایی نقدی و بانکی شما مشمول مالیات شد.\n💸 مبلغ پرداختی: {tax:,} سکه\n⏳ نوبت بعدی: ۷ روز دیگر",
                        "taxes", f"wealth_tax:{int(now // WEALTH_TAX_INTERVAL)}")
                else:
                    await update_user(user["user_id"], next_wealth_tax_at=now + WEALTH_TAX_INTERVAL)
        except Exception as e:
            print(f"wealth_tax_loop: {type(e).__name__}: {e}")


async def bankruptcy_loop():
    """بازیکن در صورت بیشتر بودن بدهی از کل موجودی نقدی و بانکی ورشکسته می‌شود."""
    while True:
        await asyncio.sleep(1800)
        try:
            rows = await dba("""SELECT user_id, name, coins, bank, debt, loan_amount, is_bankrupt
                    FROM users WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE""")
            for user_row in rows:
                u = dict(user_row)
                total_debt = max(0, int(u.get("debt", 0) or 0)) + max(0, int(u.get("loan_amount", 0) or 0))
                available = max(0, int(u.get("coins", 0) or 0)) + max(0, int(u.get("bank", 0) or 0))
                if total_debt > available and not u.get("is_bankrupt"):
                    await update_user(u["user_id"], is_bankrupt=True, bankruptcy_started_at=time.time())
                    await send_user_notification(u["user_id"],
                        "📉 **وضعیت ورشکستگی**\n\nبدهی شما از مجموع موجودی کیف پول و بانک بیشتر شده است.\n"
                        "می‌توانید با کار کردن درآمد کسب کنید و پس از کافی شدن موجودی، از بخش ورشکستگی بدهی را تسویه کنید.",
                        "taxes", f"bankruptcy:{int(u.get('bankruptcy_started_at') or time.time())}")
                elif total_debt <= 0 and u.get("is_bankrupt"):
                    await update_user(u["user_id"], is_bankrupt=False, bankruptcy_started_at=0)
        except Exception as e:
            print(f"bankruptcy_loop: {type(e).__name__}: {e}")


async def random_event_loop():
    """هر نیم‌ساعت حداکثر برای یک بازیکن فعال، یک اتفاق تصادفی شخصی ایجاد می‌کند."""
    events = [
        ("found", "🍀 **اتفاق خوب!**\nدر مسیرت مقداری پول پیدا کردی.", "coins", (200, 1200)),
        ("bonus", "🎉 **پاداش غیرمنتظره!**\nبرای عملکرد خوبت یک پاداش دریافت کردی.", "coins", (300, 1500)),
        ("energy", "⚡ **استراحت کوتاه!**\nکمی انرژی‌ات بازیابی شد.", "energy", (10, 25)),
        ("expense", "🧾 **هزینه پیش‌بینی‌نشده!**\nیک خرج کوچک برایت پیش آمد.", "expense", (100, 500)),
    ]
    while True:
        await asyncio.sleep(1800)
        try:
            now = time.time()
            rows = await dba("""SELECT user_id, coins, energy, last_random_event_at FROM users
                    WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE AND notifications_enabled=TRUE
                    AND last_active_time >= $1 AND COALESCE(last_random_event_at,0) <= $2""", now - 3*86400, now - 6*3600)
            if not rows:
                continue
            user = random.choice(rows)
            event = random.choice(events)
            amount = random.randint(*event[3])
            async with db_pool.acquire() as conn:
                async with conn.transaction():
                    locked = await conn.fetchrow("SELECT coins, energy FROM users WHERE user_id=$1 FOR UPDATE", user["user_id"])
                    if not locked:
                        continue
                    coins = max(0, int(locked["coins"] or 0))
                    energy = max(0, int(locked["energy"] or 0))
                    if event[2] == "coins":
                        await conn.execute("UPDATE users SET coins=coins+$1,last_random_event_at=$2 WHERE user_id=$3", amount, now, user["user_id"])
                        detail = f"💰 +{amount:,} سکه"
                    elif event[2] == "energy":
                        new_energy = min(100, energy + amount)
                        gained = new_energy - energy
                        await conn.execute("UPDATE users SET energy=$1,last_random_event_at=$2 WHERE user_id=$3", new_energy, now, user["user_id"])
                        detail = f"⚡ +{gained} انرژی"
                    else:
                        paid = min(coins, amount)
                        await conn.execute("UPDATE users SET coins=coins-$1,last_random_event_at=$2 WHERE user_id=$3", paid, now, user["user_id"])
                        detail = f"💸 -{paid:,} سکه"
            await send_user_notification(user["user_id"], f"{event[1]}\n\n{detail}", "events", f"random_event:{user['user_id']}:{int(now // 1800)}")
        except Exception as e:
            print(f"random_event_loop: {type(e).__name__}: {e}")


async def rent_check_loop():
    while True:
        await asyncio.sleep(3600)
        try:
            now = time.time()
            us = await dba("SELECT * FROM users WHERE prison_until > 0 OR job1_data LIKE '%rent%' OR job2_data LIKE '%rent%'")
            for r in us:
                ud = dict(r); uid = ud['user_id']
                if ud.get('is_banned'): continue
                if ud['prison_until'] > 0 and now > ud['prison_until']:
                    if ud['debt'] > 0: await update_user(uid, debt=int(ud['debt']*1.05), prison_until=now+86400)
                    else:
                        await update_user(uid, prison_until=0, rent_unpaid_days=0)
                        await send_user_notification(uid, "🔓 **آزاد شدی!**", "general", f"released:{int(ud['prison_until'])}")
                    continue
                if ud['prison_until'] == 0:
                    is_r = False
                    try:
                        j1 = json.loads(ud['job1_data'] or "{}"); j2 = json.loads(ud['job2_data'] or "{}")
                        if j1.get('shop_type') == 'rent' or j2.get('shop_type') == 'rent': is_r = True
                    except: pass
                    if is_r:
                        if now - (ud.get('last_rent_pay', 0) or 0) < 86400: continue
                        rc = 500
                        async with db_pool.acquire() as _c:
                            _paid = await _c.fetchrow("UPDATE users SET coins = coins - $1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", rc, uid)
                        if _paid:
                            await update_user(uid, rent_unpaid_days=0, last_rent_pay=now)
                            await send_user_notification(uid, f"🏪 اجاره مغازه پرداخت شد. (-{rc} سکه)", "taxes", f"barber_rent_paid:{int(now // 86400)}")
                        else:
                            up = ud['rent_unpaid_days']+1
                            if up >= 7:
                                await update_user(uid, coins=0, debt=int(rc*2), prison_until=now+86400, rent_unpaid_days=0)
                                await send_user_notification(uid, "🚔 **زندانی شدی!**\nبه دلیل عدم پرداخت اجاره.", "taxes", f"barber_rent_prison:{int(now // 86400)}")
                            else:
                                await update_user(uid, coins=0, debt=ud['debt']+rc, rent_unpaid_days=up)
                                await send_user_notification(uid, f"⚠️ **بدهی اجاره!**\n{up} روز پرداخت نکرده‌اید.", "taxes", f"barber_rent_debt:{int(now // 86400)}")
        except Exception as e: print(f"rent_check: {e}")


async def weather_loop():
    global current_weather, current_weather_expire
    while True:
        try:
            current_weather = random.choice(list(WEATHER_TYPES.keys()))
            current_weather_expire = time.time() + random.randint(7200, 14400)
        except: pass
        await asyncio.sleep(7200)


async def missions_reset_loop():
    while True:
        await asyncio.sleep(3600)
        try:
            now = time.time()
            us = await dba("SELECT user_id, last_missions_reset, daily_missions FROM users WHERE name != 'temp'")
            for u in us:
                if now - (u['last_missions_reset'] or 0) > 86400:
                    picked = random.sample(MISSION_TEMPLATES, 1)
                    ms = {m['id']: {"progress": 0, "done": False} for m in picked}
                    await update_user(u['user_id'], daily_missions=json.dumps({"list": [m['id'] for m in picked], "progress": ms}), last_missions_reset=now, work_count=0, hack_count=0, sport_count=0, transfer_count=0, daily_count=0, fun_count=0, shop_count=0)
                    m = picked[0]
                    await send_user_notification(u['user_id'], f"🎯 **ماموریت امروز شما:**\n\n{m['text']}\n💰 پاداش: {m['reward']:,} سکه\n\n💡 به صورت خودکار پس از انجام، پاداش دریافت می‌کنید.", "gifts", f"daily_mission:{datetime.date.today().isoformat()}")
        except Exception as e: print(f"missions_reset: {e}")


async def bounty_cleanup_loop():
    while True:
        await asyncio.sleep(600)
        try:
            await dbx("DELETE FROM bounties WHERE expire_time < $1", time.time())
        except: pass


async def wanted_decay_loop():
    while True:
        await asyncio.sleep(600)
        try:
            now = time.time()
            rs = await dba("SELECT user_id, wanted_level, last_wanted_decay FROM users WHERE wanted_level > 0")
            for r in rs:
                if now - (r['last_wanted_decay'] or 0) >= WANTED_DECAY_SECONDS:
                    nl = max(0, (r['wanted_level'] or 0) - 1)
                    await update_user(r['user_id'], wanted_level=nl, last_wanted_decay=now)
                    await send_user_notification(r['user_id'], f"✅ سطح تعقیب کاهش یافت. سطح فعلی: {nl}/۵", "general", f"wanted_decay:{int(now // WANTED_DECAY_SECONDS)}")
        except Exception as e: print(f"wanted_decay: {e}")


async def heist_cleanup_loop():
    while True:
        await asyncio.sleep(300)
        try:
            now = time.time()
            hs = await dba("SELECT * FROM heists WHERE status='waiting' AND created_at < $1", now - HEIST_TIMEOUT)
            for h in hs:
                # ابتدا اتمیک «کلیم» می‌کنیم؛ اگر رهبر هم‌زمان شروع کرده باشد، چیزی برنمی‌گردد
                async with db_pool.acquire() as conn:
                    claimed = await conn.fetchrow(
                        "UPDATE heists SET status='cancelled' WHERE code=$1 AND status='waiting' RETURNING members", h['code'])
                    if not claimed:
                        continue
                    for m in json.loads(claimed['members'] or '[]'):
                        await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id = $2", HEIST_FEE, int(m))
                _safe_bg(_heist_expired_msg(h))
        except Exception as e:
            print(f"heist_cleanup_loop: {type(e).__name__}: {e}")


async def game_cleanup_loop():
    """فقط بازی‌های خصوصی بعد از ۱۰ دقیقه لغو می‌شوند. بازی گروهی منقضی نمی‌شود."""
    while True:
        await asyncio.sleep(300)
        try:
            now = time.time()
            gs = await dba(
                    "SELECT code FROM games WHERE status='waiting' AND COALESCE(is_group, FALSE)=FALSE AND created_at < $1",
                    now - 600
                )
            for g in gs:
                async with db_pool.acquire() as conn:
                    async with conn.transaction():
                        claimed = await conn.fetchrow(
                            "UPDATE games SET status='cancelled' WHERE code=$1 AND status='waiting' RETURNING amount, creator_id",
                            g['code']
                        )
                        if claimed:
                            await conn.execute(
                                "UPDATE users SET coins = coins + $1 WHERE user_id = $2",
                                claimed['amount'], claimed['creator_id']
                            )
        except Exception as e:
            print(f"game_cleanup_loop: {type(e).__name__}: {e}")


async def _boss_clear_channel_messages(claimed):
    old_msg_act = claimed.get('activities_message_id') if isinstance(claimed, dict) else claimed['activities_message_id']
    if old_msg_act:
        try:
            deleter = getattr(bot, "delete_message", None)
            if callable(deleter):
                try: await deleter(chat_id=ACTIVITIES_CHANNEL_ID, message_id=old_msg_act)
                except TypeError: await deleter(ACTIVITIES_CHANNEL_ID, old_msg_act)
        except Exception as e: print(f"boss activities message delete: {type(e).__name__}: {e}")
    old_msg_main = claimed.get('channel_message_id') if isinstance(claimed, dict) else claimed['channel_message_id']
    if old_msg_main:
        try:
            deleter = getattr(bot, "delete_message", None)
            if callable(deleter):
                try: await deleter(chat_id=CHANNEL_ID, message_id=old_msg_main)
                except TypeError: await deleter(CHANNEL_ID, old_msg_main)
        except Exception as e: print(f"boss main message delete: {type(e).__name__}: {e}")

async def process_boss_death(row):
    """پرداخت جایزه فقط وقتی HP باس به صفر برسد (کشته شود)."""
    if not row: return False
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            claimed = await conn.fetchrow("UPDATE boss_event SET active=FALSE, hp=0 WHERE id=1 AND active=TRUE RETURNING *")
            if not claimed: return False
            dm = json.loads(claimed['damage_map'] or '{}')
            valid = []
            for uid_str, damage in dm.items():
                try: uid, damage = int(uid_str), max(0, int(damage))
                except (TypeError, ValueError): continue
                if damage: valid.append((uid, damage))
            total = sum(d for _, d in valid)
            payouts = []
            if total:
                for uid, damage in valid:
                    share = int(claimed['pool'] * damage / total)
                    user = await conn.fetchrow("SELECT name, is_banned FROM users WHERE user_id=$1 FOR UPDATE", uid)
                    if user and not user['is_banned'] and share > 0:
                        await conn.execute("UPDATE users SET coins=COALESCE(coins,0)+$1 WHERE user_id=$2", share, uid)
                    uname = (user.get('name') if user else None) or str(uid)
                    if uname == "temp": uname = str(uid)
                    payouts.append((uid, damage, share, bool(user and not user['is_banned']), uname))
            await conn.execute("UPDATE boss_event SET channel_message_id=NULL, activities_message_id=NULL WHERE id=1")
    for uid, damage, share, eligible, _uname in payouts:
        if eligible:
            try: await bot.send_message(uid, f"⚔️ *باس شکست خورد!*\n\n🗡️ دمیج شما: {damage:,}\n💰 سهم جایزه شما: {share:,} سکه")
            except Exception as e: print(f"boss reward notice {uid}: {type(e).__name__}: {e}")
    await _boss_clear_channel_messages(claimed)
    winner = max(payouts, key=lambda item: item[1]) if payouts else None
    if winner:
        winner_text = f"🏆 بیشترین دمیج: *{winner[4]}* با {winner[1]:,} دمیج\n"
    else:
        winner_text = ""
    total_paid = sum(x[2] for x in payouts if x[3])
    announcement = (
        "⚔️ *باس شکست خورد!*\n\n"
        f"{winner_text}"
        f"💰 مجموع جایزه پرداخت‌شده: {total_paid:,} سکه\n"
        "🎉 از همه شرکت‌کنندگان ممنونیم!\n\n#باس"
    )
    for ch in [CHANNEL_ID, ACTIVITIES_CHANNEL_ID]:
        try: await bot.send_message(ch, announcement, reply_markup=get_boss_channel_kb())
        except Exception as e: print(f"boss death {ch}: {type(e).__name__}: {e}")
    return True

async def process_boss_expire(row):
    """زمان تمام شده و باس هنوز HP دارد → بدون پرداخت جایزه."""
    if not row: return False
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            claimed = await conn.fetchrow(
                "UPDATE boss_event SET active=FALSE WHERE id=1 AND active=TRUE AND hp > 0 RETURNING *"
            )
            if not claimed: return False
            dm = json.loads(claimed['damage_map'] or '{}')
            total_dmg = 0
            for v in dm.values():
                try: total_dmg += max(0, int(v))
                except (TypeError, ValueError): pass
            await conn.execute("UPDATE boss_event SET channel_message_id=NULL, activities_message_id=NULL WHERE id=1")
    await _boss_clear_channel_messages(claimed)
    announcement = (
        "⚔️ *باس فرار کرد!*\n\n"
        f"❤️ HP باقی‌مانده: {claimed['hp']:,}/{claimed['max_hp']:,}\n"
        f"🗡️ مجموع دمیج بازیکنان: {total_dmg:,}\n"
        "⏳ زمان رویداد تمام شد و باس کشته نشد.\n"
        "💰 جایزه‌ای پرداخت نشد.\n\n#باس"
    )
    for ch in [CHANNEL_ID, ACTIVITIES_CHANNEL_ID]:
        try: await bot.send_message(ch, announcement, reply_markup=get_boss_channel_kb())
        except Exception as e: print(f"boss expire {ch}: {type(e).__name__}: {e}")
    return True


async def boss_event_loop():
    while True:
        await asyncio.sleep(90)
        try:
            row = await dbr("SELECT * FROM boss_event WHERE id = 1")
            if not row: continue
            now = time.time()
            if row['active'] and row['hp'] <= 0:
                await process_boss_death(row); continue
            if row['active'] and now > row['expire_time']:
                # فقط اگر هنوز HP دارد منقضی می‌شود؛ در غیر این صورت مرگ قبلاً پردازش شده
                if (row['hp'] or 0) > 0:
                    await process_boss_expire(row)
                else:
                    await process_boss_death(row)
                continue
            if row['active']:
                if now - (row['last_channel_update'] or 0) >= 900:  # هر ۱۵ دقیقه
                    rh = max(0, int((row['expire_time'] - now) // 3600))
                    # آپدیت پیام‌ها در هر دو کانال
                    if row['channel_message_id']:
                        try:
                            await bot.edit_message_text(chat_id=CHANNEL_ID, message_id=row['channel_message_id'], text=build_boss_text(row['hp'], row['max_hp'], row['pool'], rh), reply_markup=get_boss_channel_kb())
                        except: pass
                    if row['activities_message_id']:
                        try:
                            await bot.edit_message_text(chat_id=ACTIVITIES_CHANNEL_ID, message_id=row['activities_message_id'], text=build_boss_text(row['hp'], row['max_hp'], row['pool'], rh), reply_markup=get_boss_channel_kb())
                        except: pass
                    await dbx("UPDATE boss_event SET last_channel_update=$1 WHERE id=1", now)
                continue
            if not row['active'] and now - (row['started'] or 0) > 3 * 86400:
                await dbx("UPDATE boss_event SET hp=15000, max_hp=15000, pool=10000, damage_map='{}', started=$1, expire_time=$2, active=TRUE, last_channel_update=0, channel_message_id=NULL, activities_message_id=NULL WHERE id=1", now, now+86400)
                boss_text = build_boss_text(15000, 15000, 5000, 24)
                # ارسال به کانال اصلی
                try:
                    m = await bot.send_message(CHANNEL_ID, boss_text, reply_markup=get_boss_channel_kb())
                    await dbx("UPDATE boss_event SET channel_message_id=$1 WHERE id=1", m.message_id)
                except Exception as e: print(f"boss spawn main: {e}")
                # ارسال به کانال رویدادها
                try:
                    m2 = await bot.send_message(ACTIVITIES_CHANNEL_ID, boss_text, reply_markup=get_boss_channel_kb())
                    await dbx("UPDATE boss_event SET activities_message_id=$1 WHERE id=1", m2.message_id)
                except Exception as e: print(f"boss spawn activities: {e}")
        except Exception as e: print(f"boss_loop: {e}")


async def send_leaderboard(is_test=False):
    try:
        rows = await dba("SELECT user_id, name, coins, bank, prestige, streak, hack_count, title FROM users WHERE name != 'temp' AND is_banned=FALSE ORDER BY coins DESC LIMIT 10")
        if not rows: return False, "هیچ کاربری یافت نشد."
        rw = {1:200,2:190,3:180,4:170,5:160,6:150,7:140,8:130,9:120,10:110}
        text = "📰 *روزنامه (تست)*\n\n" if is_test else "📰 *روزنامه*\n\n"
        text += "🏆 *ثروتمندترین‌ها (کیف پول):*\n"
        for i, r in enumerate(rows):
            rk = i+1; r_ = rw.get(rk, 0)
            if not is_test: await add_coins(r['user_id'], r_)
            md = "🥇" if rk==1 else "🥈" if rk==2 else "🥉" if rk==3 else "🎖"
            ts = f" «{r['title']}»" if r.get('title') else ""
            text += f"{md} {rk}. {r['name']}{ts} | 💰 {r['coins']:,}\n"
        text += "\n#روزنامه"
        kb = InlineKeyboardBuilder().button("🚀 ورود به ربات", url=BOT_LINK)
        try: await bot.send_message(CHANNEL_ID, text, reply_markup=kb.as_markup())
        except Exception as e: return False, f"خطا در ارسال به کانال: {e}"
        return True, f"ارسال شد ({len(rows)} کاربر)"
    except Exception as e: return False, f"خطا در دیتابیس: {e}"


async def daily_leaderboard_reward():
    TZ = datetime.timezone(datetime.timedelta(hours=3, minutes=30))
    while True:
        try:
            today = datetime.datetime.now(TZ).strftime("%Y-%m-%d")
            r = await dbr("SELECT value FROM bot_settings WHERE key='last_leaderboard_date'")
            if (r['value'] if r else "") != today:
                ok, _ = await send_leaderboard(False)
                if ok:
                    await dbx("INSERT INTO bot_settings (key, value) VALUES ('last_leaderboard_date', $1) ON CONFLICT (key) DO UPDATE SET value=$1", today)
        except Exception as e: print(f"daily_lb: {e}")
        await asyncio.sleep(60)


async def inactivity_reminder_loop():
    while True:
        try:
            now = time.time()
            rows = await dba("""SELECT user_id, name, last_active_time FROM users
                    WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE
                    AND notifications_enabled=TRUE AND last_active_time>0
                    AND last_active_time <= $1
                    AND COALESCE(inactivity_reminder_for,0) < last_active_time LIMIT 300""", now-72*3600)
            for row in rows:
                msg = (f"🥀 **{row['name']}** چند وقته به ما سر نمی‌زنی!\n"
                       "می‌دونی اگه هر روز به‌طور مداوم جایزه روزانه بگیری و زنجیره رو حفظ کنی، "
                       "هر روز جایزه روزانه‌ات بیشتر می‌شه؟\n\n"
                       f"همین الان [شروع]({BOT_LINK}) کن\n/start")
                await send_user_notification(row['user_id'], msg, "general", f"inactivity:{int(row['last_active_time'])}")
                await dbx("UPDATE users SET inactivity_reminder_for=$1 WHERE user_id=$2", row['last_active_time'], row['user_id'])
        except Exception as e: print(f"inactivity_reminder_loop: {type(e).__name__}: {e}")
        await asyncio.sleep(900)


async def weekly_challenge_loop():
    while True:
        await asyncio.sleep(604800)
        try:
            r = await dbr("""SELECT u.* FROM users u LEFT JOIN invites i
                    ON i.inviter_id=u.user_id AND i.status='active' AND i.verified_at >= $1
                    WHERE u.name!='temp' AND u.is_banned=FALSE GROUP BY u.user_id
                    HAVING COUNT(i.invitee_id)>0 ORDER BY COUNT(i.invitee_id) DESC LIMIT 1""", time.time()-604800)
            if r:
                await add_coins(r['user_id'], 3000)
                await send_user_notification(r['user_id'], "🏆 **قهرمان دعوت هفته!**\n💰 +3000 سکه به‌خاطر بیشترین دعوت موفق", "gifts", f"weekly_invite_winner:{int(time.time() // 604800)}")
        except: pass

# ==================== توابع کمکی ====================
def build_boss_text(hp, max_hp, pool, remaining_h=0, is_dead=False):
    pct = int(hp / max_hp * 100) if max_hp > 0 else 0
    filled = max(0, min(pct // 10, 10))
    bar = "█" * filled + "░" * (10 - filled)
    if is_dead: return f"⚔️ *باس شکست خورد!* ✅\n\n💰 {pool:,} سکه پخش شد.\n\n#باس"
    return f"⚔️ *باس!*\n\n❤️ HP: {hp:,}/{max_hp:,} ({pct}%)\n{bar}\n💰 {pool:,}\n⏳ {remaining_h} ساعت\n\n👇\n#باس"

def get_boss_channel_kb():
    return InlineKeyboardBuilder().button("🤖 ورود به ربات", url=bot_start_url("bas")).as_markup()

def is_reserved_name(n):
    s = (n or "").lower().strip().replace(" ", "").replace("_", "").replace("-", "")
    banned = [
        "admin", "ادمین", "administrator", "مدیر", "owner", "سازنده", "creator",
        "fazell", "fazellrahimii", "فازل", "فاضل", "فاضلرحیمی", "رحیمی",
        "support", "پشتیبانی", "bot", "ربات", "system", "سیستم", "official", "رسمی",
        "moderator", "مدیراصلی", "god", "root", "ادمین‌اصلی", "ادمیناصلی",
    ]
    return any(w in s for w in banned)

def make_bar(v, maxv=100, ln=10):
    f = max(0, min(int((v / maxv) * ln), ln))
    return "▮" * f + "▯" * (ln - f)

def get_status_text(s):
    e = s.get('energy', 100); h = s.get('health', 100); hp = s.get('happiness', 100)
    t = f"⚡ {make_bar(e)} {e}\n❤️ {make_bar(h)} {h}\n😊 {make_bar(hp)} {hp}\n"
    now = time.time()
    unc = (s.get('unconscious_until', 0) or 0)
    if unc > now:
        rem_m = int((unc - now) // 60) + 1
        t += f"😵 **بیهوش** ({rem_m} دقیقه)\n"
    dep = (s.get('depressed_until', 0) or 0)
    if dep > now:
        rem_m = int((dep - now) // 60) + 1
        t += f"😢 **افسرده** ({rem_m} دقیقه)\n"
    if s.get('debt', 0) > 0: t += f"💳 بدهی: {s['debt']}\n"
    if s.get('pet_type') and PETS.get(s['pet_type']):
        pet_days = int((now - (s.get('pet_last_fed', 0) or 0)) // 86400)
        if pet_days >= 5: t += f"💀 {PETS[s['pet_type']]['name']} (مرده)\n"
        elif pet_days >= 3: t += f"😢 {PETS[s['pet_type']]['name']} (گرسنه)\n"
        else: t += f"{PETS[s['pet_type']]['name']}\n"
    wl = s.get('wanted_level', 0) or 0
    if wl > 0: t += f"🚨 تعقیب: {'⭐'*wl} ({wl}/۵)\n"
    return t

async def check_registered(uid):
    u = await get_user(uid)
    if not u:
        return False
    name = u.get("name")
    if not name or name == "temp":
        return False
    return True


async def try_drop_card(uid, base_chance=0.03):
    if random.random() > base_chance: return None
    roll = random.random(); sel = None; cum = 0.0
    for r, c in CARD_RARITY_CHANCE.items():
        cum += c
        if roll <= cum: sel = r; break
    if not sel: return None
    u = await get_user(uid)
    if not u: return None
    try: owned = set(json.loads(u.get('cards', '[]')))
    except: owned = set()
    cand = [k for k, v in CARDS.items() if v['rarity'] == sel and k not in owned]
    if not cand: return None
    card = random.choice(cand); owned.add(card)
    await update_user(uid, cards=json.dumps(list(owned)))
    if len(owned) == 10: await give_achievement(uid, "collector")
    if len(owned) == 20: await give_achievement(uid, "master_collector")
    return {"key": card, **CARDS[card]}

def wanted_arrest_chance(l): return WANTED_ARREST_CHANCE.get(l, 0.0)

async def add_wanted(uid, amt=1):
    u = await get_user(uid)
    if not u: return
    nl = min(WANTED_MAX, (u.get('wanted_level', 0) or 0) + amt)
    await update_user(uid, wanted_level=nl, last_wanted_decay=time.time())
    if nl >= 4:
        try: await bot.send_message(uid, f"🚨 **هشدار پلیس!**\nسطح: {nl}/۵\nاحتمال دستگیری بالاست!")
        except: pass

async def try_wanted_arrest(uid):
    u = await get_user(uid)
    if not u: return False
    l = u.get('wanted_level', 0) or 0
    if l <= 0: return False
    if random.random() < wanted_arrest_chance(l):
        fine = min(WANTED_FINE, u['coins'])
        await update_user(uid, coins=u['coins']-fine, prison_until=time.time()+WANTED_PRISON, wanted_level=0, last_wanted_decay=time.time())
        try: await bot.send_message(uid, f"🚔 **پلیس گرفتت!**\n⏰ ۲۴ ساعت زندان\n💸 جریمه: {fine:,}")
        except: pass
        return True
    return False

async def police_check(uid, chance):
    if random.random() < chance:
        await update_user(uid, prison_until=time.time() + POLICE_PRISON_TIME)
        return True
    return False

async def update_life_game(cb, action_msg):
    if not await check_registered(cb.from_user.id):
        try: await cb.answer("❌ شما ثبت‌نام نکرده‌اید! لطفاً ابتدا از منوی اصلی ثبت‌نام کنید.", show_alert=True)
        except: pass
        return
    try:
        await apply_depletion_effects(cb.from_user.id)
        u = await get_user(cb.from_user.id)
        await update_user(cb.from_user.id, state=None)
        if u['coins'] + u['bank'] >= 1000000:
            await give_achievement(u['user_id'], "first_million")
            u = await get_user(cb.from_user.id)
        cs = f"{u['coins']}" if u['coins'] >= 0 else f"⚠️ {u['coins']}"
        await safe_edit(cb, f"{action_msg}\n\n{get_status_text(u)}\n💰 {cs} | 🏦 {u['bank']}", get_life_keyboard(u))
    except Exception as e: print(f"update_life_game: {e}")

async def give_achievement(uid, key):
    try:
        u = await get_user(uid)
        if not u: return
        try: ach = json.loads(u.get('achievements', '[]'))
        except: ach = []
        if key in ach or key not in ACHIEVEMENTS: return
        ach.append(key)
        r = ACHIEVEMENTS[key]['reward']
        await update_user(uid, achievements=json.dumps(ach), coins=u['coins']+r)
        try: await bot.send_message(uid, f"🏆 **دستاورد!**\n{ACHIEVEMENTS[key]['name']}\n💰 +{r}")
        except: pass
    except: pass

async def track_mission(uid, counter):
    try:
        u = await get_user(uid)
        if not u: return
        dm = json.loads(u.get('daily_missions', '{}'))
        if not dm or 'list' not in dm: return
        new_val = (u.get(counter, 0) or 0) + 1
        await update_user(uid, **{counter: new_val})
        dm = json.loads(u.get('daily_missions', '{}'))
        if 'list' not in dm: return
        u = await get_user(uid)
        for mid in dm['list']:
            t = next((m for m in MISSION_TEMPLATES if m['id'] == mid), None)
            if not t: continue
            prog = dm['progress'].get(mid, {})
            if prog.get('done'): continue
            cur = u.get(t['counter'], 0) or 0
            if cur >= t['target']:
                prog['done'] = True
                dm['progress'][mid] = prog
                await update_user(uid, coins=u['coins']+t['reward'], daily_missions=json.dumps(dm))
                try: await bot.send_message(uid, f"🎯 **ماموریت امروز انجام شد!**\n\n{t['text']}\n💰 +{t['reward']:,} سکه به حساب شما واریز شد.")
                except: pass
                u = await get_user(uid)
    except Exception as e: print(f"track_mission: {e}")


async def get_auction_text(u=None):
    row = await dbr("SELECT * FROM auction WHERE id = 1")
    if not row or not row['active']:
        return "🕶️ **بازار سیاه**\n\nدر حال حاضر حراجی فعال نیست. هر ۶ ساعت یک حراج جدید شروع میشه!", None
    remain = int((row['expire_time'] - time.time()) // 60)
    winner_name = "هنوز کسی نیست"
    if row['highest_bidder'] > 0:
        w = await get_user(row['highest_bidder'])
        if w: winner_name = w['name']
    coins = u['coins'] if u else 0
    text = f"🕶️ **بازار سیاه**\n\n🎁 آیتم: **{row['item_name']}**\n💰 قیمت فعلی: **{row['current_bid']:,}** سکه\n👑 بالاترین پیشنهاد: **{winner_name}**\n⏳ زمان باقی‌مانده: {remain} دقیقه\n\n💰 موجودی شما: **{coins:,}** سکه\n\n#بازار_سیاه"
    kb = InlineKeyboardBuilder()
    kb.button("➕ ۱۰۰", callback_data="bid_100").button("➕ ۵۰۰", callback_data="bid_500").button("➕ ۱۰۰۰", callback_data="bid_1000")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(3, 1)
    return text, kb.as_markup()

async def get_bot_setting(key, default=None):
    value = await dbv("SELECT value FROM bot_settings WHERE key=$1", key)
    return default if value is None else value

async def set_bot_setting(key, value):
    await dbx("INSERT INTO bot_settings(key,value) VALUES($1,$2) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value", key, str(value))


NOTIFICATION_CATEGORIES = {
    "general": "اعلان‌های عمومی",
    "gifts": "هدیه‌ها و جایزه‌ها",
    "events": "رویدادها و اتفاق‌ها",
    "taxes": "مالیات و بدهی",
}

async def get_notification_preferences(uid):
    user = await get_user(uid)
    if not user:
        return {key: True for key in NOTIFICATION_CATEGORIES}
    try:
        saved = json.loads(user.get("notification_settings") or "{}")
        if not isinstance(saved, dict): saved = {}
    except Exception:
        saved = {}
    return {key: bool(saved.get(key, True)) for key in NOTIFICATION_CATEGORIES}


def is_quiet_time(user, now=None):
    if not user or not user.get("quiet_hours_enabled", True):
        return False
    tz = datetime.timezone(datetime.timedelta(hours=3, minutes=30))
    current = datetime.datetime.fromtimestamp(now or time.time(), tz).time()
    try:
        sh, sm = map(int, (user.get("quiet_start") or "23:00").split(":"))
        eh, em = map(int, (user.get("quiet_end") or "09:00").split(":"))
        start = datetime.time(sh, sm); end = datetime.time(eh, em)
    except Exception:
        start, end = datetime.time(23, 0), datetime.time(9, 0)
    if start <= end:
        return start <= current < end
    return current >= start or current < end


async def send_user_notification(uid, text, category="general", dedupe_key=None, essential=False):
    """ارسال اعلان زمان‌بندی‌شده با تنظیمات شخصی، ساعات سکوت و جلوگیری از تکرار."""
    try:
        user = await get_user(uid)
        if not user or user.get("is_banned") or not user.get("notifications_enabled", True):
            return False
        prefs = await get_notification_preferences(uid)
        if category in prefs and not prefs[category]:
            return False
        now = time.time()
        if not essential and is_quiet_time(user, now):
            return False
        # محدودیت فاصله: حداقل ۳ ثانیه بین اعلان‌های خودکار یک کاربر.
        if now - float(user.get("last_notification_at") or 0) < 3:
            return False
        key = str(dedupe_key or f"{category}:{int(now // 3600)}")[:180]
        async with db_pool.acquire() as conn:
            inserted = await conn.fetchval(
                "INSERT INTO notification_log(user_id,dedupe_key,category,sent_at) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING user_id",
                uid, key, category, now)
            if not inserted:
                return False
            limits = {"general": 1, "gifts": 2, "events": 1, "taxes": 2}
            count = await conn.fetchval(
                "SELECT COUNT(*) FROM notification_log WHERE user_id=$1 AND category=$2 AND sent_at >= $3",
                uid, category, now - 86400)
            if int(count or 0) > limits.get(category, 1):
                await conn.execute("DELETE FROM notification_log WHERE user_id=$1 AND dedupe_key=$2", uid, key)
                return False
        try:
            await bot.send_message(uid, text)
        except Exception:
            await dbx("DELETE FROM notification_log WHERE user_id=$1 AND dedupe_key=$2", uid, key)
            return False
        await update_user(uid, last_notification_at=now)
        return True
    except Exception as e:
        print(f"notification[{uid}]: {type(e).__name__}: {e}")
        return False

# ==================== دعوت ====================
async def register_invite(invitee_id, inviter_id):
    existing = await get_user(invitee_id)
    if existing and existing.get('name') and existing.get('name') != "temp": return False
    old = await dbr("SELECT * FROM invites WHERE invitee_id=$1", invitee_id)
    if old: return False
    if invitee_id == inviter_id: return False
    now = time.time()
    await dbx("INSERT INTO invites (invitee_id, inviter_id, status, started_at) VALUES ($1,$2,'pending',$3) ON CONFLICT DO NOTHING", invitee_id, inviter_id, now)
    try:
        inviter = await get_user(inviter_id)
        if inviter:
            await bot.send_message(inviter_id, f"🎁 **یک نفر با لینک دعوت شما وارد ربات شد!**\n\n👤 آیدی: `{invitee_id}`\n\n⚠️ پاداش پس از عضویت در کانال و ثبت نام واریز می‌شود.")
    except: pass
    return True

async def verify_invite_reward(invitee_id):
    inv = await dbr("SELECT * FROM invites WHERE invitee_id=$1 AND status='pending'", invitee_id)
    if not inv: return
    if not await check_membership(invitee_id): return
    inviter = await get_user(inv['inviter_id'])
    if not inviter or inviter.get('is_banned'): return
    async with db_pool.acquire() as conn:
        completed = await conn.fetchval("SELECT COUNT(*) FROM invites WHERE inviter_id=$1 AND status='active'", inv['inviter_id']) or 0
        reward = int(await get_bot_setting("invite_reward", str(INVITE_REWARD))) + int(completed) * 50
        async with conn.transaction():
            await conn.execute("UPDATE invites SET status='active', verified_at=$1 WHERE invitee_id=$2 AND status='pending'", time.time(), invitee_id)
            await conn.execute("UPDATE users SET coins=coins+$1 WHERE user_id=$2", reward, inv['inviter_id'])
    try:
        await bot.send_message(inv['inviter_id'], f"🎉 **دعوت موفق!**\n\n💰 +{reward:,} سکه واریز شد.\n👥 دعوت موفق شماره: {completed+1}\n👤 آیدی: `{invitee_id}`")
    except Exception as e: print(f"invite reward notify: {e}")

async def get_invite_stats(uid):
    async with db_pool.acquire() as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM invites WHERE inviter_id=$1", uid)
        active = await conn.fetchval("SELECT COUNT(*) FROM invites WHERE inviter_id=$1 AND status='active'", uid)
        pending = await conn.fetchval("SELECT COUNT(*) FROM invites WHERE inviter_id=$1 AND status='pending'", uid)
        failed = await conn.fetchval("SELECT COUNT(*) FROM invites WHERE inviter_id=$1 AND status='failed'", uid)
    return {"total": total or 0, "active": active or 0, "pending": pending or 0, "failed": failed or 0}


async def apply_auction_reward(winner_id: int, item_key: str, item_name: str, paid: int):
    w = await get_user(winner_id)
    if not w: return
    uid = w['user_id']
    note = ""
    try:
        if item_key == "coins_20k":
            await update_user(uid, coins=w['coins'] + 20000); note = "💰 +20,000 سکه"
        elif item_key == "coins_50k":
            await update_user(uid, coins=w['coins'] + 50000); note = "💰 +50,000 سکه"
        elif item_key == "legendary_card":
            lg = [k for k,v in CARDS.items() if v['rarity']=='legendary']
            try: owned = set(json.loads(w.get('cards','[]')))
            except: owned = set()
            cand = [k for k in lg if k not in owned] or lg
            newc = random.choice(cand); owned.add(newc)
            await update_user(uid, cards=json.dumps(list(owned))); note = f"🎴 کارت {CARDS[newc]['name']}"
        elif item_key == "random_5_cards":
            try: owned = set(json.loads(w.get('cards','[]')))
            except: owned = set()
            added = []
            for _ in range(5):
                cand = [k for k in CARDS if k not in owned]
                if not cand: break
                c = random.choice(cand); owned.add(c); added.append(CARDS[c]['name'])
            await update_user(uid, cards=json.dumps(list(owned)))
            note = f"🎴 {len(added)} کارت جدید: {', '.join(added)}" if added else "🎴 کارتی برای اضافه شدن نیست"
        elif item_key == "firewall_100":
            await update_user(uid, firewall=100, firewall_expire_time=time.time()+86400); note = "🛡️ فایروال ۱۰۰٪"
        elif item_key == "energy_full":
            await update_user(uid, energy=100); note = "⚡ انرژی کامل"
        elif item_key == "health_full":
            await update_user(uid, health=100); note = "❤️ سلامتی کامل"
        elif item_key == "happiness_full":
            await update_user(uid, happiness=100); note = "😊 شادی کامل"
        elif item_key == "immunity_24h":
            await update_user(uid, firewall=100, firewall_expire_time=time.time()+86400); note = "🛡️ مصونیت ۲۴h"
        elif item_key == "prestige_point":
            await update_user(uid, prestige=(w.get('prestige',0) or 0)+1); note = "⭐ +۱ پرستیژ"
        elif item_key == "mystery_box":
            r = random.choice([5000, 10000, 15000, 20000, 500, 100])
            await update_user(uid, coins=w['coins'] + r); note = f"🎁 {r:,} سکه"
        elif item_key == "miner_boost":
            await update_user(uid, miner=(w.get('miner',1) or 1)+1); note = "⛏️ ماینر +۱"
    except Exception as e:
        print(f"auction reward {item_key}: {type(e).__name__}: {e}")
        note = "پاداش با خطا مواجه شد (به ادمین اطلاع بده)"
    try:
        await bot.send_message(uid, f"🕶️ **تبریک! برنده حراج شدی!**\n🎁 آیتم: {item_name}\n💸 پرداخت شده: {paid:,}\n\n{note}")
    except: pass
    try:
        await bot.send_message(ACTIVITIES_CHANNEL_ID, f"🕶️ **بازار سیاه - پایان حراج!**\n\n🎁 آیتم: {item_name}\n👑 برنده: {w['name']}\n💰 قیمت نهایی: {paid:,} سکه\n\n#بازار_سیاه")
    except: pass


async def auction_loop():
    while True:
        await asyncio.sleep(90)
        try:
            row = await dbr("SELECT * FROM auction WHERE id = 1")
            if not row: continue
            now = time.time()
            if row['active'] and now > row['expire_time']:
                if row['highest_bidder'] > 0:
                    winner = await get_user(row['highest_bidder'])
                    if winner:
                        await apply_auction_reward(winner['user_id'], row['item_key'], row['item_name'], row['current_bid'])
                await dbx("UPDATE auction SET active = FALSE, highest_bidder = 0, current_bid = 0, auction_message_id = NULL WHERE id = 1")
                continue
            if not row['active'] and now - (row['expire_time'] or 0) > 600:
                # انتخاب آیتم به‌صورت چرخشی برای تنوع بیشتر
                key = AUCTION_ROTATION[AUCTION_ROTATION_IDX["i"] % len(AUCTION_ROTATION)]
                AUCTION_ROTATION_IDX["i"] += 1
                it = next((x for x in AUCTION_ITEMS if x["key"] == key), AUCTION_ITEMS[0])
                expire = now + 21600
                await dbx("UPDATE auction SET active=TRUE, item_key=$1, item_name=$2, current_bid=$3, highest_bidder=0, expire_time=$4, auction_message_id=NULL WHERE id=1", it['key'], it['name'], it['base'], expire)
                # اعلام در کانال رویدادها (بدون عضویت اجباری)
                try:
                    kb = InlineKeyboardBuilder().button("🕶️ شرکت در حراج", url=bot_start_url("shop_black"))
                    msg = await bot.send_message(ACTIVITIES_CHANNEL_ID, f"🕶️ **بازار سیاه (حراج ویژه)!**\n\n🎁 **آیتم:** {it['name']}\n💰 **قیمت پایه:** {it['base']:,} سکه\n⏰ **مدت:** ۶ ساعت\n\n👇\n\n#بازار_سیاه", reply_markup=kb.as_markup())
                    await dbx("UPDATE auction SET auction_message_id=$1 WHERE id=1", msg.message_id)
                except Exception as e:
                    print(f"auction activities announce: {e}")
        except Exception as e: print(f"auction_loop: {e}")
    
# ==================== بازار سیاه - هندلرها ====================
@dp.callback_query(F.data == "black_market_menu")
async def black_market_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    text, kb = await get_auction_text(u)
    if not kb: kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="play_life").as_markup()
    await safe_edit(cb, text, kb)

@dp.callback_query(F.data.startswith("bid_"))
async def auction_bid(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    try:
        amount = int(cb.data.replace("bid_", ""))
    except Exception:
        return await cb.answer("❌ پیشنهاد نامعتبر", show_alert=True)
    if amount <= 0:
        return await cb.answer("❌ پیشنهاد نامعتبر", show_alert=True)
    uid = cb.from_user.id
    u = await get_user(uid)
    if not u or not u.get('name') or u.get('name') == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    err = None; new_bid = 0
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM auction WHERE id = 1 FOR UPDATE")
            if not row or not row['active'] or time.time() > float(row['expire_time'] or 0):
                err = "❌ حراجی فعال نیست!"
            elif row['highest_bidder'] == uid:
                err = "❌ شما بالاترین پیشنهاد را دارید!"
            else:
                new_bid = int(row['current_bid'] or 0) + amount
                paid = await conn.fetchrow("UPDATE users SET coins = coins - $1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", new_bid, uid)
                if not paid:
                    err = f"❌ نیاز: {new_bid:,}"
                else:
                    if (row['highest_bidder'] or 0) > 0:
                        await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", int(row['current_bid'] or 0), int(row['highest_bidder']))
                    await conn.execute("UPDATE auction SET current_bid=$1, highest_bidder=$2 WHERE id=1", new_bid, uid)
    if err:
        return await cb.answer(err, show_alert=True)
    await cb.answer(f"✅ پیشنهاد: {new_bid:,} سکه", show_alert=True)
    await black_market_menu(cb)

# ==================== کازینو ====================
def generate_game_code():
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=6))

async def create_game(cid, amt, chat_id=None, is_group=False):
    """ساخت بازی و قفل مبلغ از کیف پول سازنده. بازی گروهی منقضی نمی‌شود."""
    code = generate_game_code()
    now = time.time()
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            creator = await conn.fetchrow("SELECT coins FROM users WHERE user_id=$1 FOR UPDATE", cid)
            if not creator or (creator['coins'] or 0) < amt:
                raise ValueError("سکه کافی برای ساخت بازی ندارید.")
            while await conn.fetchrow("SELECT code FROM games WHERE code = $1", code):
                code = generate_game_code()
            await conn.execute(
                "INSERT INTO games (code, creator_id, amount, created_at, chat_id, is_group, status) VALUES ($1,$2,$3,$4,$5,$6,'waiting')",
                code, cid, amt, now, chat_id, is_group
            )
            await conn.execute("UPDATE users SET coins = coins - $1 WHERE user_id = $2", amt, cid)
    return code

async def resolve_game(code, opp_id):
    """قبول بازی: مبلغ سازنده قبلاً کسر شده؛ فقط از حریف کم می‌شود."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            game = await conn.fetchrow("SELECT * FROM games WHERE code=$1 FOR UPDATE", code)
            if not game:
                return None, "بازی پیدا نشد."
            if game['status'] != 'waiting':
                return None, "قبلاً قبول شده یا لغو شده."
            if game['creator_id'] == opp_id:
                return None, "نمی‌توانید بازی خودتان را قبول کنید!"
            creator = await conn.fetchrow(
                "SELECT user_id, name, coins, is_banned, prestige, work_count, hack_count, streak FROM users WHERE user_id=$1 FOR UPDATE",
                game['creator_id']
            )
            opp = await conn.fetchrow(
                "SELECT user_id, name, coins, is_banned, prestige, work_count, hack_count, streak FROM users WHERE user_id=$1 FOR UPDATE",
                opp_id
            )
            if not creator:
                await conn.execute("UPDATE games SET status='cancelled' WHERE code=$1", code)
                return None, "سازنده پیدا نشد."
            if not opp:
                return None, "ابتدا ثبت‌نام کنید!"
            if not creator.get('name') or creator.get('name') == "temp":
                await conn.execute("UPDATE games SET status='cancelled' WHERE code=$1", code)
                await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id = $2", game['amount'], game['creator_id'])
                return None, "سازنده ثبت‌نام نکرده."
            if not opp.get('name') or opp.get('name') == "temp":
                return None, "ابتدا ثبت‌نام کنید!"
            if creator.get('is_banned') or opp.get('is_banned'):
                return None, "یکی مسدود است."
            if (opp['coins'] or 0) < game['amount']:
                return None, f"پول کافی ندارید (موجودی: {opp['coins']:,})."
            await conn.execute("UPDATE users SET coins = coins - $1 WHERE user_id = $2", game['amount'], opp_id)
            c_id, o_id = int(game['creator_id']), int(opp_id)
            if c_id == ADMIN_ID:
                wid = c_id
            elif o_id == ADMIN_ID:
                wid = o_id
            else:
                c_xp = int(creator.get('prestige') or 0) * 10 + int(creator.get('work_count') or 0) + int(creator.get('hack_count') or 0) + int(creator.get('streak') or 0)
                o_xp = int(opp.get('prestige') or 0) * 10 + int(opp.get('work_count') or 0) + int(opp.get('hack_count') or 0) + int(opp.get('streak') or 0)
                cw, ow = max(1, c_xp + 5), max(1, o_xp + 5)
                wid = c_id if random.randrange(cw + ow) < cw else o_id
            pot = game['amount'] * 2
            await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id = $2", pot, wid)
            await conn.execute(
                "UPDATE games SET status='finished', opponent_id=$1, accepted_at=$2, winner_id=$3 WHERE code=$4",
                opp_id, time.time(), wid, code
            )
            return {
                "winner_id": wid,
                "creator_id": game['creator_id'],
                "opponent_id": opp_id,
                "amount": game['amount'],
                "total_pot": pot,
                "creator_name": creator['name'],
                "opponent_name": opp['name']
            }, None

# ==================== منوها ====================
def _kb_btn(text, style=None):
    """دکمه کیبورد رنگی بله — style: success=سبز تیره، primary=سبز روشن، danger=قرمز."""
    d = {"text": text}
    st = _style_for(text)
    if st:
        d["style"] = st
    return d

def ibtn(text, callback_data=None, style=None, url=None, copy_text=None):
    d = _ibtn_raw(text, callback_data, style, url, copy_text)
    st = _style_for(text)
    if st: d["style"] = st
    else: d.pop("style", None)
    return d

def _ibtn_raw(text, callback_data=None, style=None, url=None, copy_text=None):
    """دکمه اینلاین رنگی/کپی — مطابق API بله (style + copy_text)."""
    d = {"text": text}
    if copy_text is not None:
        d["copy_text"] = {"text": str(copy_text)}
    elif url:
        d["url"] = url
    elif callback_data is not None:
        d["callback_data"] = callback_data
    if style:
        d["style"] = style
    return d

# ---------- ابزارهای طراحی منوی جدید (بخش‌بندی‌شده) ----------
def _resolve_style(text, style=None):
    """style=None → خودکار از روی متن (برگشت/لغو=قرمز · خرید=سبز تیره · بقیه=سبز روشن)
    'plain' → بی‌رنگ · 'primary'/'success'/'danger' → اجباری (ولی دکمه‌های برگشت/لغو همیشه قرمز می‌مانند)."""
    auto = _style_for(text)
    if style == "plain":
        return None
    if style in ("primary", "success", "danger"):
        return "danger" if auto == "danger" else style
    return auto

def sbtn(text, callback_data=None, style=None, url=None, copy_text=None):
    """دکمه اینلاین با کنترل رنگ (برخلاف ibtn که همیشه رنگ را از متن می‌گیرد)."""
    d = _ibtn_raw(text, callback_data, None, url, copy_text)
    st = _resolve_style(text, style)
    if st:
        d["style"] = st
    return d

def sec_hdr(title):
    """سرتیتر بخش (دکمه‌ی بی‌رنگ و بی‌اثر) برای جدا کردن گروه‌های دکمه."""
    return sbtn(f"━━━ {title} ━━━", "noop", "plain")

def _kb2(text, style=None):
    """دکمه‌ی کیبورد پایین با کنترل رنگ."""
    d = {"text": text}
    st = _resolve_style(text, style)
    if st:
        d["style"] = st
    return d

def get_reply_main_keyboard():
    """کیبورد پایین: دکمه‌ی اصلی بازی بزرگ و تمام‌عرض، بعد گروه‌های دوتایی/سه‌تایی."""
    rows = [
        [_kb2("🎮 بازی زندگی", "success")],
        [_kb2("🔍 جستجوی منو", "primary")],
        [_kb2("👤 حساب کاربری", "primary"), _kb2("🪙 خرید سکه", "success")],
        [_kb2("🎁 دعوت", "primary"), _kb2("📢 کانال و گروه", "primary")],
        [_kb2("📖 راهنما"), _kb2("⚙️ تنظیمات")],
        [_kb2("🔗 اتصال ایتا", "primary"), _kb2("🤖 ربات‌های دیگر ما")],
        [_kb2("⭐ ثبت نظر", "primary"), _kb2("💡 پیشنهادات"), _kb2("👨‍💻 سازنده")],
    ]
    return {
        "keyboard": rows,
        "resize_keyboard": True,
        "is_persistent": True,
    }

MENU_SEARCH_PENDING = {}   # uid -> chat_id
_MENU_KW = {
    "property_menu": "ملک خانه آپارتمان ویلا پنت هاوس اجاره",
    "free_job_menu": "شغل آزاد کار مغازه ملک اجاره",
    "work_menu": "شغل کار حقوق",
    "factory_menu": "کارخانه کارگاه تولید",
    "uni_menu": "دانشگاه درس دوره مهارت",
    "missions_menu": "ماموریت ماموریت روزانه",
    "life_daily": "جایزه روزانه پاداش",
    "life_bank_menu": "بانک واریز برداشت",
    "bank_deposit": "واریز بانک",
    "bank_withdraw": "برداشت بانک",
    "loan_menu": "وام قرض",
    "transfer_menu": "انتقال سکه فرستادن",
    "stock_menu": "بورس سهم",
    "miner_menu": "ماینر استخراج",
    "bankruptcy_menu": "بدهی ورشکستگی مالیات",
    "gift_code_menu": "کد هدیه",
    "buy_coins_menu": "خرید سکه تخفیف کد",
    "hack_menu": "هک دزدی",
    "heist_menu": "سرقت بانک",
    "wanted_menu": "تحت تعقیب پلیس",
    "bounty_menu": "شکار جایزه",
    "boss_menu": "باس",
    "black_market_menu": "بازار سیاه حراج",
    "casino_menu": "کازینو قمار شرط",
    "fun_hub": "سرگرمی بازی",
    "cards_menu": "کلکسیون کارت",
    "gift_box": "صندوق جعبه",
    "assets_menu": "دارایی ماشین موتور",
    "shop_menu": "فروشگاه خرید",
    "items_shop": "آیتم خوراکی دارو",
    "inventory": "اینونتوری کوله",
    "perk_hub": "بیمه افکت",
    "life_rest": "استراحت خواب",
    "life_sport": "ورزش",
    "life_fun": "تفریح",
    "pet_menu": "حیوان خانگی سگ گربه",
    "achievements_menu": "دستاورد",
    "account": "حساب پروفایل",
    "clan_menu": "کلن تیم",
    "leaderboard": "لیدربورد رتبه جدول",
    "invite_friends": "دعوت دوستان",
    "anon_menu": "پیام ناشناس",
    "social_links": "کانال گروه",
    "settings_menu": "تنظیمات",
    "help": "راهنما",
    "rate_bot": "نظر ثبت امتیاز",
}

def _norm_fa(t):
    t = str(t or "").lower()
    t = t.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه").replace("ـ", "")
    t = re.sub(r"[\u200c\u200e\u200f]", " ", t)
    return re.sub(r"\s+", " ", t).strip()

def menu_search_index():
    """همه‌ی دکمه‌های منو از روی خود کیبوردها ساخته می‌شود (پس با تغییر منو، جستجو هم به‌روز است)."""
    kbs = [get_main_keyboard(), get_bank_keyboard(True), get_loan_keyboard(), get_work_keyboard({}),
           get_leaderboard_keyboard(), get_life_keyboard({"health": 100})]
    kbs += [life_category_keyboard(k) for k in LIFE_CATEGORIES]
    seen = {}
    for kb in kbs:
        for row in kb.get("inline_keyboard", []):
            for b in row:
                cbd = b.get("callback_data")
                if not cbd or cbd == "noop" or cbd in seen:
                    continue
                seen[cbd] = b.get("text", "")
    return [(cbd, label, _norm_fa(label + " " + _MENU_KW.get(cbd, ""))) for cbd, label in seen.items()]

def menu_search_kb(query):
    nq = _norm_fa(query)
    words = [w for w in nq.split() if w]
    if not words:
        return None, 0
    hits = [(cbd, label) for cbd, label, hay in menu_search_index() if all(w in hay for w in words)]
    kb = InlineKeyboardBuilder()
    for cbd, label in hits[:12]:
        kb.button(label, callback_data=cbd)
    kb.button("🔙 منو", callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup(), len(hits)

@dp.callback_query(F.data == "menu_search")
async def menu_search_start(cb):
    MENU_SEARCH_PENDING[cb.from_user.id] = cb.message.chat.id
    await answer_cb_once(cb)
    await cb.message.answer("🔍 بنویس دنبال چی می‌گردی (مثلاً: ملک، بانک، کلن):")

def get_main_keyboard():
    """اینلاین منوی اصلی: ورود به بازی (تمام‌عرض) ← حساب/خرید ← اجتماعی ← راهنما/تنظیمات."""
    return {
        "inline_keyboard": [
            [sbtn("🎮 بازی زندگی", "play_life", "success")],
            [sbtn("👤 حساب", "account", "primary"), sbtn("🪙 خرید سکه", "buy_coins_menu", "success")],
            [sbtn("🎁 دعوت دوستان", "invite_friends", "primary"), sbtn("⭐ ثبت نظر", "rate_bot", "primary")],
            [sbtn("📢 کانال و گروه", "social_links"), sbtn("📖 راهنما", "help")],
            [sbtn("⚙️ تنظیمات", "settings_menu"), sbtn("🔗 اتصال ایتا", "eitaa_link_menu")],
            [sbtn("🤖 ربات‌های دیگر", "our_other_bots")],
            [sbtn("🔍 جستجوی منو", "menu_search")],
        ]
    }


async def get_eitaa_link_row(bale_uid: int):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT eitaa_id, first_name, username, updated_at FROM eitaa_users WHERE bale_user_id=$1 LIMIT 1",
            int(bale_uid),
        )
        return dict(row) if row else None

async def unlink_bale_from_eitaa(bale_uid: int = None, eitaa_id: int = None):
    async with db_pool.acquire() as conn:
        if bale_uid is not None:
            await conn.execute(
                "UPDATE eitaa_users SET bale_user_id=NULL, updated_at=$1 WHERE bale_user_id=$2",
                time.time(), int(bale_uid),
            )
        if eitaa_id is not None:
            await conn.execute(
                "UPDATE eitaa_users SET bale_user_id=NULL, updated_at=$1 WHERE eitaa_id=$2",
                time.time(), int(eitaa_id),
            )

async def get_eitaa_link_status_text(bale_uid: int) -> str:
    row = await get_eitaa_link_row(bale_uid)
    if row:
        name = row.get("first_name") or row.get("username") or ""
        return (
            "🔗 *اتصال ایتا (آزمایشی)*\n\n"
            "✅ حساب بله شما به ایتا وصل است.\n"
            f"آیدی ایتا: `{row['eitaa_id']}`\n"
            f"{('نام: ' + name) if name else ''}\n\n"
            f"برنامک ایتا: [باز کردن]({EITAA_APP_URL})\n"
            "برای قطع اتصال دکمه «خروج از ایتا» را بزن."
        )
    return (
        "🔗 *اتصال ایتا (آزمایشی)*\n\n"
        "⚠️ هنوز وصل نشده.\n\n"
        "۱) همین‌جا «دریافت کد» را بزن\n"
        f"۲) برنامک ایتا را باز کن: [لینک برنامک]({EITAA_APP_URL})\n"
        "۳) کد را آنجا وارد کن\n"
        "۴) بعد از وصل، بخش اتصال لازم نیست مگر خروج\n\n"
        f"ربات بله: [باز کردن]({BOT_LINK})"
    )

# هر مقصد دقیقاً یک بار در دسته‌ها هست؛ دکمه‌های پرکاربرد در «دسترسی سریع» هاب هم تکرار می‌شوند.
LIFE_CATEGORIES = {
    "eco": {
        "title": "💰 اقتصاد و بانک",
        "desc": "بانک، وام، انتقال، بورس و ماینر",
        "rows": [
            [("🏦 بانک", "life_bank_menu"), ("💰 وام", "loan_menu")],
            [("💸 انتقال", "transfer_menu"), ("📈 بورس", "stock_menu")],
            [("⛏️ ماینر", "miner_menu"), ("📉 ورشکستگی و بدهی", "bankruptcy_menu")],
            [("🎟️ کد هدیه", "gift_code_menu"), ("🪙 خرید سکه", "buy_coins_menu")],
        ],
    },
    "work": {
        "title": "💼 کار و درآمد",
        "desc": "شغل، کارخانه، دانشگاه و ماموریت‌ها",
        "rows": [
            [("💼 شغل‌ها", "work_menu"), ("🛍 شغل آزاد", "free_job_menu")],
            [("🏭 کارخانه", "factory_menu"), ("🎓 دانشگاه", "uni_menu")],
            [("🎯 ماموریت", "missions_menu"), ("🎁 جایزه روزانه", "life_daily")],
        ],
    },
    "crime": {
        "title": "⚔️ اکشن و جرم",
        "desc": "هک، سرقت، شکار جایزه، باس و بازار سیاه",
        "rows": [
            [("🥷 هک", "hack_menu"), ("🏦 سرقت بانک", "heist_menu")],
            [("🚨 تحت تعقیب", "wanted_menu"), ("🎯 شکار جایزه", "bounty_menu")],
            [("⚔️ باس", "boss_menu"), ("🕶️ بازار سیاه", "black_market_menu")],
        ],
    },
    "fun": {
        "title": "🎰 قمار و سرگرمی",
        "desc": "کازینو، سرگرمی ویژه، صندوق و کلکسیون",
        "rows": [
            [("🎲 کازینو", "casino_menu"), ("🎰 سرگرمی ویژه", "fun_hub")],
            [("🎁 صندوق", "gift_box"), ("🎴 کلکسیون", "cards_menu")],
        ],
    },
    "assets": {
        "title": "🏎 دارایی و فروشگاه",
        "desc": "دارایی‌ها، املاک، فروشگاه و آیتم‌ها",
        "rows": [
            [("🏎 دارایی‌ها", "assets_menu"), ("🏠 املاک", "property_menu")],
            [("🎒 فروشگاه", "shop_menu"), ("🛒 آیتم‌ها", "items_shop")],
            [("📦 اینونتوری", "inventory"), ("🛡 بیمه و افکت", "perk_hub")],
        ],
    },
    "life": {
        "title": "🐾 زندگی و پیشرفت",
        "desc": "استراحت، ورزش، تفریح، حیوان و دستاوردها",
        "rows": [
            [("🛌 استراحت", "life_rest"), ("🏋️ ورزش", "life_sport")],
            [("🎬 تفریح", "life_fun"), ("🐾 حیوان", "pet_menu")],
            [("🏆 دستاورد", "achievements_menu"), ("👤 حساب", "account")],
        ],
    },
    "social": {
        "title": "👥 اجتماعی و رتبه‌ها",
        "desc": "کلن، لیدر بورد، دعوت و پیام ناشناس",
        "rows": [
            [("🏴 کلن", "clan_menu"), ("🏆 لیدر بورد", "leaderboard")],
            [("🎁 دعوت", "invite_friends"), ("💌 پیام ناشناس", "anon_menu")],
            [("📢 کانال و گروه", "social_links")],
        ],
    },
}
_LIFE_HUB_ORDER = [("eco", "work"), ("crime", "fun"), ("assets", "life")]

def _num(v, d=0):
    """عدد امن: None → پیش‌فرض (ولی صفر واقعی صفر می‌ماند)."""
    try:
        return float(d if v is None else v)
    except Exception:
        return float(d)

def life_category_keyboard(key):
    cat = LIFE_CATEGORIES.get(key)
    rows = [[sec_hdr(cat["title"])]] if cat else []
    for r in (cat["rows"] if cat else []):
        rows.append([sbtn(it[0], it[1], it[2] if len(it) > 2 else None) for it in r])
    rows.append([sbtn("🔍 جستجوی منو", "menu_search")])
    rows.append([sbtn("🔙 بازگشت", "play_life"), sbtn("🏠 منوی اصلی", "main_menu")])
    return {"inline_keyboard": rows}

def get_life_keyboard(stats):
    """هاب بازی: دسترسی سریع + ۷ بخش. در وضعیت‌های اضطراری (بیهوشی/افسردگی/زندان/مرگ) منوی محدود نشان می‌دهد."""
    st = stats or {}
    now = time.time()
    unc = _num(st.get('unconscious_until')) > now
    dep = _num(st.get('depressed_until')) > now
    prison = _num(st.get('prison_until')) > now
    dead = _num(st.get('health'), 100) <= 0
    if unc or dep or (dead and not prison):
        return {"inline_keyboard": [
            [sec_hdr("🚑 وضعیت اضطراری")],
            [sbtn("🏥 بیمارستان", "life_hospital", "success")],
            [sbtn("🎁 جایزه روزانه", "life_daily"), sbtn("🏦 بانک", "life_bank_menu")],
            [sbtn("👤 حساب", "account"), sbtn("📉 بدهی", "bankruptcy_menu")],
            [sbtn("🔙 خروج", "main_menu")],
        ]}
    if prison:
        return {"inline_keyboard": [
            [sec_hdr("🚔 در زندان")],
            [sbtn("🔓 فرار از زندان", "prison_escape")],
            [sbtn("⛏️ ماینر", "miner_menu"), sbtn("🎁 جایزه روزانه", "life_daily")],
            [sbtn("🏦 بانک", "life_bank_menu"), sbtn("📉 بدهی", "bankruptcy_menu")],
            [sbtn("👤 حساب", "account")],
            [sbtn("🔙 خروج", "main_menu")],
        ]}
    if dead:
        return {"inline_keyboard": [
            [sec_hdr("🚑 وضعیت اضطراری")],
            [sbtn("🏥 بیمارستان", "life_hospital", "success")],
            [sbtn("🏦 بانک", "life_bank_menu"), sbtn("👤 حساب", "account")],
            [sbtn("🔙 خروج", "main_menu")],
        ]}
    rows = [
        [sec_hdr("⚡ دسترسی سریع")],
        [sbtn("🎁 جایزه روزانه", "life_daily", "success"), sbtn("💼 شغل‌ها", "work_menu")],
        [sbtn("🏦 بانک", "life_bank_menu"), sbtn("👤 حساب", "account")],
        [sbtn("🛌 استراحت", "life_rest"), sbtn("🏋️ ورزش", "life_sport"), sbtn("🎬 تفریح", "life_fun")],
        [sbtn("🔍 جستجوی منو", "menu_search")],
        [sec_hdr("🗂 بخش‌های بازی")],
    ]
    for left, right in _LIFE_HUB_ORDER:
        rows.append([sbtn(LIFE_CATEGORIES[left]["title"], f"lifecat_{left}"),
                     sbtn(LIFE_CATEGORIES[right]["title"], f"lifecat_{right}")])
    rows.append([sbtn(LIFE_CATEGORIES["social"]["title"], "lifecat_social"),
                 sbtn("🪙 خرید سکه", "buy_coins_menu", "success")])
    rows.append([sbtn("🔙 خروج", "main_menu")])
    return {"inline_keyboard": rows}

def get_work_keyboard(user):
    jobs = dict(JOBS_LIST)
    j1, j2 = user.get('job1'), user.get('job2')
    rows = [[sec_hdr("💼 شغل‌های شما")]]
    first = [sbtn(jobs.get(j1, j1), "work_do_1", "success") if j1 else sbtn("➕ شغل اول", "select_job_1")]
    if j1:
        first.append(sbtn(jobs.get(j2, j2), "work_do_2", "success") if j2 else sbtn("➕ شغل دوم", "select_job_2"))
    rows.append(first)
    if j1 or j2:
        extra = []
        if j1 in NIGHT_SHIFT_JOBS or j2 in NIGHT_SHIFT_JOBS:
            extra.append(sbtn("🌙 شیفت شب", "work_night_shift"))
        extra.append(sbtn("❌ استعفا", "work_resign"))
        rows.append(extra)
    rows.append([sec_hdr("🛍 درآمد بیشتر")])
    rows.append([sbtn("🛍 شغل آزاد (مناطق شهر)", "free_job_menu")])
    rows.append([sbtn("🔙 بازگشت", "play_life")])
    return {"inline_keyboard": rows}

def get_bank_keyboard(has_debt=False):
    rows = [
        [sbtn("💰 واریز", "bank_deposit", "success"), sbtn("💸 برداشت", "bank_withdraw", "primary")],
    ]
    if has_debt:
        rows.append([sbtn("🏛️ وام", "loan_menu"), sbtn("💵 پرداخت بدهی", "pay_debt", "success")])
    else:
        rows.append([sbtn("🏛️ وام", "loan_menu")])
    rows.append([sbtn("🔙 بازگشت", "play_life")])
    return {"inline_keyboard": rows}

def get_loan_keyboard():
    return {"inline_keyboard": [
        [sbtn("💵 دریافت وام ۵۰۰", "loan_take", "success"), sbtn("💸 تسویه", "loan_pay", "primary")],
        [sbtn("🔙 بازگشت", "life_bank_menu")],
    ]}

def get_leaderboard_keyboard():
    return {"inline_keyboard": [
        [sec_hdr("🏆 جدول‌های برتر")],
        [sbtn("💰 ثروتمندترین", "lb_rich", "success"), sbtn("🔥 زنجیره", "lb_streak")],
        [sbtn("🎁 دعوت موفق", "lb_invite"), sbtn("🏅 رکورد زنجیره", "lb_best")],
        [sbtn("🐾 حیوان‌دوست‌ترین", "lb_pet"), sbtn("🥷 هکرها", "lb_hacker")],
        [sbtn("💼 کارگرها", "lb_work")],
        [sbtn("🔙 بازگشت", "play_life")],
    ]}

# ==================== کیبورد پایین ====================
@dp_private_message(F.text == "🏠 منوی اصلی")
async def reply_main_menu(message: Message):
    await message.answer("🤖 **منوی اصلی**\nاز کیبورد پایین یا دکمه‌ها استفاده کن:", reply_markup=get_reply_main_keyboard())
    await message.answer("بخش موردنظرت رو انتخاب کن:", reply_markup=get_main_keyboard())

def eitaa_link_keyboard(linked: bool):
    kb = InlineKeyboardBuilder()
    if linked:
        kb.button("🚪 خروج از ایتا (قطع اتصال)", callback_data="eitaa_unlink")
        kb.button("🔄 وضعیت", callback_data="eitaa_link_menu")
    else:
        kb.button("🔑 دریافت کد اتصال", callback_data="eitaa_get_code")
        kb.button("🔄 وضعیت", callback_data="eitaa_link_menu")
    kb.button("📲 باز کردن برنامک ایتا", url=EITAA_APP_URL)
    kb.button("🔙 بازگشت", callback_data="main_menu")
    kb.adjust(1)
    return kb.as_markup()

@dp_private_message(F.text.in_({"🔗 اتصال ایتا", "اتصال ایتا", "ایتا"}))
async def reply_eitaa_link(message: Message):
    if message.chat.type in ["group", "supergroup"]:
        return await message.reply("این بخش فقط در پیوی ربات است.")
    uid = message.from_user.id
    row = await get_eitaa_link_row(uid)
    text = await get_eitaa_link_status_text(uid)
    await message.answer(text, reply_markup=eitaa_link_keyboard(bool(row)))

@dp.callback_query(F.data == "eitaa_link_menu")
async def cb_eitaa_link_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫", show_alert=True)
    row = await get_eitaa_link_row(cb.from_user.id)
    text = await get_eitaa_link_status_text(cb.from_user.id)
    await safe_edit(cb, text, eitaa_link_keyboard(bool(row)))

@dp.callback_query(F.data == "eitaa_unlink")
async def cb_eitaa_unlink(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫", show_alert=True)
    await unlink_bale_from_eitaa(bale_uid=cb.from_user.id)
    await cb.answer("اتصال قطع شد")
    await safe_edit(cb, await get_eitaa_link_status_text(cb.from_user.id), eitaa_link_keyboard(False))

@dp.callback_query(F.data == "eitaa_get_code")
async def cb_eitaa_get_code(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫", show_alert=True)
    uid = cb.from_user.id
    u = await get_user(uid)
    if not u or not u.get("name") or u.get("name") == "temp":
        return await cb.answer("اول ثبت‌نام کن", show_alert=True)
    # اگر قبلاً وصل است، کد لازم نیست ولی می‌تواند دوباره بگیرد
    code = "".join(random.choices(string.digits, k=6))
    now = time.time()
    await dbx(
            "INSERT INTO link_codes (code, bale_user_id, created_at, expires_at) VALUES ($1,$2,$3,$4)",
            code, uid, now, now + LINK_CODE_TTL,
        )
    await cb.answer("کد ساخته شد")
    await cb.message.answer(
        f"🔗 *کد اتصال ایتا (آزمایشی)*\n\n`{code}`\n\n"
        f"⏱ {LINK_CODE_TTL // 60} دقیقه — یک‌بارمصرف\n"
        f"در برنامک ایتا وارد کن.\n"
        f"بعد از وصل شدن، سکه و لیدربورد همان حساب بله است."
    )

@dp_private_message(F.text == "💡 پیشنهادات")
async def reply_suggestions(message: Message):
    await message.answer("💡 **پیشنهادات و گزارش باگ**\n\nآیدی: @fazellrahimii")

@dp_private_message(F.text == "🎮 بازی زندگی")
async def reply_play_life(message: Message):
    uid = message.from_user.id
    user = await get_user(uid)
    if user and user.get('is_banned'): return await message.answer("🚫 مسدود هستید. @fazellrahimii")
    if not await require_channel_member(message):
        return
    await apply_depletion_effects(uid)
    user = await get_user(uid)
    s = user
    if not s or s.get('name') == "temp" or not s.get('name'):
        if not s: await create_user(uid, "temp")
        await update_user(uid, state="awaiting_name")
        return await message.answer("📝 **ثبت‌نام**\n\nلطفاً یک **نام** (۳ تا ۱۰ کاراکتر) بفرستید:")
    now = time.time()
    w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]) if now < current_weather_expire else WEATHER_TYPES["sunny"]
    text = f"╭━━━━━ 🎮 **بازی | {s['name']}** ━━━━━╮\n🌤️ {w['emoji']} {w['name']}\n\n"
    if s.get('prison_until', 0) > now: text += "🚔 **در زندان!**\n\n"
    if (s.get('unconscious_until', 0) or 0) > now: text += "😵 **بیهوش!**\n\n"
    if (s.get('depressed_until', 0) or 0) > now: text += "😢 **افسرده!**\n\n"
    cs = f"{s['coins']}" if s['coins'] >= 0 else f"⚠️ {s['coins']}"
    text += f"{get_status_text(s)}\n💰 **سکه:** {cs}\n"
    try:
        await message.answer("⌨️", reply_markup=get_reply_main_keyboard())
    except Exception:
        pass
    await message.answer(text, reply_markup=get_life_keyboard(s))

@dp_private_message(F.text == "🎒 فروشگاه")
async def reply_shop(message: Message):
    if not await check_registered(message.from_user.id): return await message.answer("❌ ابتدا ثبت‌نام کنید!")
    kb = InlineKeyboardBuilder()
    kb.button(f"🛵 ({market_prices['motorcycle']})", callback_data="buy_motorcycle")
    kb.button(f"🚗 ({market_prices['car']})", callback_data="buy_car")
    kb.button(f"💻 ({market_prices['computer']})", callback_data="buy_computer")
    kb.button(f"⛽ ({market_prices['gas_per_percent']}/۱٪)", callback_data="shop_gas_menu")
    kb.button("🏎️ ماشین‌های اسپرت", callback_data="sports_car_shop")
    kb.button("🛡️ فایروال", callback_data="shop_firewall").button("🛒 آیتم‌ها", callback_data="items_shop")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await message.answer("🎒 **فروشگاه**", reply_markup=kb.as_markup())

@dp_private_message(F.text == "💼 شغل‌ها")
async def reply_work(message: Message):
    uid = message.from_user.id
    if not await check_registered(uid): return await message.answer("❌ ابتدا ثبت‌نام کنید!")
    u = await get_user(uid)
    if u.get('health', 100) <= 0: return await message.answer("🏥 در بیمارستان هستید!")
    if u.get('prison_until', 0) > time.time(): return await message.answer("🚔 در زندان هستید!")
    inc, rem = await is_incapacitated(uid)
    if inc: return await message.answer("😵 بیهوش/افسرده هستید!")
    await message.answer("💼 **شغل‌ها**", reply_markup=get_work_keyboard(u))

@dp_private_message(F.text == "🥷 هک")
async def reply_hack(message: Message):
    uid = message.from_user.id
    if not await check_registered(uid): return await message.answer("❌ ابتدا ثبت‌نام کنید!")
    u = await get_user(uid)
    if u.get('health', 100) <= 0: return await message.answer("🏥 بیمارستان!")
    if u.get('prison_until', 0) > time.time(): return await message.answer("🚔 زندان!")
    if u.get('energy', 0) < 30: return await message.answer("❌ انرژی کافی نیست! (نیاز: ۳۰)")
    if not u.get('has_computer'): return await message.answer("💻 کامپیوتر ندارید!")
    try: c = json.loads(u.get('university_courses', '[]'))
    except: c = []
    if "programming" not in c: return await message.answer("🎓 دوره برنامه‌نویسی را نگذرانده‌اید!")
    await message.answer("🥷 برای انتخاب هدف، از داخل بازی دکمه هک را بزنید.", reply_markup=InlineKeyboardBuilder().button("🔙 بازی", callback_data="play_life").as_markup())

@dp_private_message(F.text == "🏦 بانک")
async def reply_bank(message: Message):
    uid = message.from_user.id
    if not await check_registered(uid): return await message.answer("❌ ابتدا ثبت‌نام کنید!")
    u = await get_user(uid)
    cs = f"{u['coins']}" if u['coins'] >= 0 else f"⚠️ {u['coins']}"
    text = f"🏦 **بانک**\n💰 بانک: {u['bank']:,}\n💵 کیف: {cs}"
    if u.get('debt', 0) > 0:
        text += f"\n💳 بدهی: {u['debt']:,}"
        kb = InlineKeyboardBuilder()
        kb.button("💰 واریز", callback_data="bank_deposit").button("💸 برداشت", callback_data="bank_withdraw")
        kb.button("🏛️ وام", callback_data="loan_menu").button("💵 پرداخت بدهی", callback_data="pay_debt")
        kb.button("🔙 بازگشت", callback_data="play_life").adjust(2, 2, 1)
        await message.answer(text, reply_markup=kb.as_markup())
    else:
        await message.answer(text, reply_markup=get_bank_keyboard())

@dp_private_message(F.text == "🕶️ بازار سیاه")
async def reply_black_market(message: Message):
    if not await check_registered(message.from_user.id): return await message.answer("❌ ابتدا ثبت‌نام کنید!")
    u = await get_user(message.from_user.id)
    text, kb = await get_auction_text(u)
    if not kb: kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="play_life").as_markup()
    await message.answer(text, reply_markup=kb)

@dp_private_message(F.text == "👤 حساب کاربری")
async def reply_account(message: Message):
    uid = message.from_user.id
    s = await get_user(uid)
    if not s or s.get('name') == "temp" or not s.get('name'):
        return await message.answer(f"👤 **حساب:**\n\n📛 {message.from_user.first_name}\n🆔 `{uid}`\n\n⚠️ ثبت‌نام نکرده‌اید!", reply_markup=get_main_keyboard())
    notif = "روشن" if s.get('notifications_enabled', True) else "خاموش"
    cs = f"{s['coins']}" if s['coins'] >= 0 else f"⚠️ {s['coins']}"
    try: ac = len(json.loads(s.get('achievements', '[]')))
    except: ac = 0
    w = s['coins'] + s['bank']
    fw_t = (s.get('firewall_expire_time', 0) or 0) - time.time()
    fws = f"🛡️ {s.get('firewall',0)}٪ ({int(fw_t//3600)}h)" if fw_t > 0 else "🛡️ غیرفعال"
    try: cc = len(json.loads(s.get('cards', '[]')))
    except: cc = 0
    ts = f"\n🎨 لقب: {s['title']}" if s.get('title') else ""
    wl = s.get('wanted_level', 0) or 0
    ws = f"🚨 {'⭐'*wl} ({wl}/۵)" if wl > 0 else "🚨 امن"
    started_at = s.get("last_start_time", 0) or 0
    started_text = to_jalali_datetime(started_at)
    text = (f"👤 **{s['name']}**{ts}\n\n🆔 `{uid}`\n🕒 آخرین استارت: {started_text}\n\n{get_status_text(s)}\n"
            f"💰 {cs} | 🏦 {s['bank']}\n🥇 {get_league(w)}\n{fws}\n{ws}\n🎴 {cc}/20\n"
            f"🔥 {s.get('streak',0)} | 🏆 {ac}/{len(ACHIEVEMENTS)}\n⭐ {s.get('prestige',0)} | 🔔 {notif}")
    markup = {
        "inline_keyboard": [
            [
                ibtn("📋 کپی آیدی", copy_text=str(uid), style="primary"),
                ibtn("🔔 اعلان", "toggle_notif"),
            ],
            [ibtn("⚙️ تنظیمات", "settings_menu", "success")],
            [ibtn("🔙 بازی", "play_life"), ibtn("🔙 منو", "main_menu")],
        ]
    }
    await message.answer(text, reply_markup=markup)

@dp_private_message(F.text.in_({"📢 کانال", "📢 کانال و گروه"}))
async def reply_channel(message: Message):
    text = (f"📢 **کانال‌ها و گروه**\n\n"
            f"📣 کانال اصلی:\n`{CHANNEL_ID}`\n\n"
            f"🎉 کانال رویدادها:\n`{ACTIVITIES_CHANNEL_ID}`\n\n"
            f"👥 گروه:\n`{GROUP_ID}`")
    kb = InlineKeyboardBuilder()
    kb.button("📣 کانال اصلی", url=CHANNEL_URL).button("🎉 کانال رویدادها", url=ACTIVITIES_CHANNEL_URL)
    kb.button("👥 گروه", url=GROUP_URL)
    kb.button("🔙 بازگشت", callback_data="main_menu").adjust(2, 1, 1)
    await message.answer(text, reply_markup=kb.as_markup())

@dp_private_message(F.text.in_({"📖 راهنما", "راهنما"}))
async def reply_help_kb(message: Message):
    kb = InlineKeyboardBuilder()
    for k, s in HELP_SECTIONS.items():
        kb.button(s['title'], callback_data=f"helpsection_{k}")
    kb.button("🔙 بازگشت", callback_data="main_menu").adjust(2)
    await message.answer("📖 **راهنما**\n\nبخش مورد نظر را انتخاب کنید 👇", reply_markup=kb.as_markup())

@dp_private_message(F.text.in_({"⚙️ تنظیمات", "تنظیمات"}))
async def reply_settings_kb(message: Message):
    uid = message.from_user.id
    u = await get_user(uid)
    if not u or not u.get("name") or u.get("name") == "temp":
        return await message.answer("❌ اول ثبت‌نام کن.")
    text = f"⚙️ **تنظیمات**\n\n📛 نام: **{u['name']}**\n🎨 لقب: {u.get('title') or 'نداری'}\n\n💵 تغییر نام: ۲۰۰ سکه\n💵 تغییر لقب: ۵۰۰ سکه"
    kb = InlineKeyboardBuilder()
    kb.button("✏️ تغییر نام", callback_data="settings_name").button("🎨 تغییر لقب", callback_data="settings_title")
    kb.button("🔔 تنظیمات اعلان‌ها", callback_data="notification_settings")
    kb.button("🔙 بازگشت", callback_data="main_menu").adjust(2, 1, 1)
    await message.answer(text, reply_markup=kb.as_markup())

@dp_private_message(F.text.in_({"🔍 جستجوی منو", "جستجو", "/search"}))
async def reply_menu_search(message: Message):
    MENU_SEARCH_PENDING[message.from_user.id] = message.chat.id
    await message.answer("🔍 بنویس دنبال چی می‌گردی (مثلاً: ملک، بانک، کلن):")

@dp_private_message(F.text.in_({"🪙 خرید سکه", "خرید سکه"}))
async def reply_buy_coins_kb(message: Message):
    COIN_PURCHASE_PENDING.discard(message.from_user.id)
    COIN_CODE_PENDING.discard(message.from_user.id)
    kb = InlineKeyboardBuilder().button("🧮 محاسبه", callback_data="buy_coins_calc").button("🎟️ کد تخفیف / هدیه", callback_data="buy_coins_code").button("🔙 بازگشت", callback_data="main_menu").adjust(2, 1).as_markup()
    await message.answer("🪙 **خرید سکه**\n\n💰 هر ۵٬۰۰۰ سکه = ۱٬۰۰۰ تومان\n👤 پرداخت: @fazellrahimii\n\nبرای محاسبه مبلغ، دکمه زیر را بزن.", reply_markup=kb)

@dp_private_message(F.text.in_({"👨‍💻 سازنده", "سازنده"}))
async def reply_creator_kb(message: Message):
    kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="main_menu")
    await message.answer("👨‍💻 **سازنده:**\n\n@fazellrahimii", reply_markup=kb.as_markup())

@dp_private_message(F.text.in_({"🤖 ربات‌های دیگر ما", "ربات های دیگر ما", "ربات‌های دیگر"}))
async def reply_other_bots_kb(message: Message):
    text = (
        "🤖 *ربات‌های دیگر ما*\n\n"
        "🛠 *ربات‌ساز باتینو*\n@Botino_roBot\n\n"
        "⭐ *دکمه شیشه ای ساز استار*\n@Glass_star_bot\n\n"
        "🧮 *ماشین حساب مهندسی*\n@Calculator5bot\n\n"
        "✊ *سنگ کاغذ قیچی*\n@MyGameTest_bot"
    )
    kb = InlineKeyboardBuilder()
    kb.button("🛠 ربات‌ساز باتینو", url="https://ble.ir/Botino_roBot")
    kb.button("⭐ دکمه شیشه ای ساز استار", url="https://ble.ir/Glass_star_bot")
    kb.button("🧮 ماشین حساب مهندسی", url="https://ble.ir/Calculator5bot")
    kb.button("✊ سنگ کاغذ قیچی", url="https://ble.ir/MyGameTest_bot")
    kb.button("🔙 بازگشت", callback_data="main_menu")
    kb.adjust(1)
    await message.answer(text, reply_markup=kb.as_markup())

@dp_private_message(F.text.in_({"🏦 سرقت بانک", "🚨 تحت تعقیب", "🛌 استراحت", "🏋️ ورزش", "🎬 تفریح", "💰 وام", "💸 انتقال", "🎁 دعوت", "🏎 دارایی‌ها", "🎟️ کد هدیه", "📈 بورس", "⛏️ ماینر", "🎲 کازینو", "🏠 املاک", "🛒 آیتم‌ها", "📦 اینونتوری", "🎯 شکار جایزه", "🎴 کلکسیون", "🎯 ماموریت", "🏆 دستاورد", "🏭 کارخانه", "🐾 حیوان", "🎓 دانشگاه", "🎁 صندوق", "⚔️ باس", "💌 پیام ناشناس", "🎁 جایزه روزانه", "🏆 لیدر بورد"}))
async def reply_generic_features(message: Message):
    text = message.text
    c_map = {
        "🏦 سرقت بانک": "heist_menu", "🚨 تحت تعقیب": "wanted_menu",
        "🛌 استراحت": "life_rest", "🏋️ ورزش": "life_sport", "🎬 تفریح": "life_fun",
        "💰 وام": "loan_menu", "💸 انتقال": "transfer_menu", "🎁 دعوت": "invite_friends",
        "🏎 دارایی‌ها": "assets_menu", "🎟️ کد هدیه": "gift_code_menu", "📈 بورس": "stock_menu",
        "⛏️ ماینر": "miner_menu", "🎲 کازینو": "casino_menu", "🏠 املاک": "property_menu",
        "🛒 آیتم‌ها": "items_shop", "📦 اینونتوری": "inventory", "🎯 شکار جایزه": "bounty_menu",
        "🎴 کلکسیون": "cards_menu", "🎯 ماموریت": "missions_menu", "🏆 دستاورد": "achievements_menu",
        "🏭 کارخانه": "factory_menu", "🐾 حیوان": "pet_menu",
        "🎓 دانشگاه": "uni_menu", "🎁 صندوق": "gift_box", "⚔️ باس": "boss_menu",
        "💌 پیام ناشناس": "anon_menu", "🎁 جایزه روزانه": "life_daily", "🏆 لیدر بورد": "leaderboard"
    }
    cb_data = c_map.get(text)
    if cb_data:
        msg_cb = MsgCB(message)
        funcs = {
            "heist_menu": heist_menu, "wanted_menu": wanted_menu, "life_rest": life_rest,
            "life_sport": life_sport, "life_fun": life_fun, "loan_menu": loan_menu,
            "transfer_menu": transfer_menu, "invite_friends": invite_friends, "assets_menu": assets_menu,
            "gift_code_menu": gift_code_menu, "stock_menu": stock_menu, "miner_menu": miner_menu,
            "casino_menu": casino_menu, "property_menu": property_menu, "items_shop": items_shop_menu,
            "inventory": inventory_view, "bounty_menu": bounty_menu, "cards_menu": cards_menu,
            "missions_menu": missions_menu, "achievements_menu": achievements_menu,
            "factory_menu": factory_menu, "pet_menu": pet_menu, "uni_menu": uni_menu,
            "gift_box": gift_box, "boss_menu": boss_menu, "anon_menu": anon_menu,
            "life_daily": life_daily, "leaderboard": leaderboard,
        }
        fn = funcs.get(cb_data)
        if fn:
            await fn(msg_cb)

# ==================== هسته هندلرها ====================
@dp.callback_query(F.data == "prison_escape")
async def prison_escape(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u: return await cb.answer("❌ خطا!", show_alert=True)
    now = time.time()
    prison_left = (u.get('prison_until', 0) or 0) - now
    if prison_left <= 0:
        return await cb.answer("✅ زندانی نیستی — این دکمه فقط وقتی در زندان باشی کار می‌کند.", show_alert=True)
    hours_left = int(prison_left // 3600) + 1
    cost = max(500, hours_left * 100)
    if u['coins'] < cost: return await cb.answer(f"❌ برای فرار نیاز به {cost:,} سکه داری", show_alert=True)
    await update_user(cb.from_user.id, coins=u['coins'] - cost, prison_until=0)
    await update_life_game(cb, f"🔓 **فرار موفق!**\n\n💸 هزینه: {cost:,}\n⏰ {hours_left} ساعت بخشیده شد.")


@dp.callback_query(F.data == "suggestions")
async def suggestions_handler(cb):
    try:
        await safe_edit(cb, "💡 **پیشنهادات و گزارش باگ**\n\nآیدی: @fazellrahimii",
                        InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="main_menu").as_markup())
    except Exception as e: print(f"suggestions_handler: {type(e).__name__}: {e}")

@dp.callback_query(F.data == "account")
async def account_handler(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = cb.from_user; s = await get_user(u.id)
    if not s or s.get('name') == "temp" or not s.get('name'):
        return await safe_edit(cb, f"👤 **حساب:**\n\n📛 {u.first_name}\n🆔 `{u.id}`\n\n⚠️ ثبت‌نام نکرده‌اید!", get_main_keyboard())
    notif = "روشن" if s.get('notifications_enabled', True) else "خاموش"
    cs = f"{s['coins']}" if s['coins'] >= 0 else f"⚠️ {s['coins']}"
    try: ac = len(json.loads(s.get('achievements', '[]')))
    except: ac = 0
    w = s['coins'] + s['bank']
    fw_t = (s.get('firewall_expire_time', 0) or 0) - time.time()
    fws = f"🛡️ {s.get('firewall',0)}٪ ({int(fw_t//3600)}h)" if fw_t > 0 else "🛡️ غیرفعال"
    try: cc = len(json.loads(s.get('cards', '[]')))
    except: cc = 0
    ts = f"\n🎨 لقب: {s['title']}" if s.get('title') else ""
    wl = s.get('wanted_level', 0) or 0
    ws = f"🚨 {'⭐'*wl} ({wl}/۵)" if wl > 0 else "🚨 امن"
    started_at = s.get("last_start_time", 0) or 0
    started_text = to_jalali_datetime(started_at)
    text = (f"👤 **{s['name']}**{ts}\n\n🆔 `{u.id}`\n🕒 آخرین استارت: {started_text}\n\n{get_status_text(s)}\n"
            f"💰 {cs} | 🏦 {s['bank']}\n🥇 {get_league(w)}\n{fws}\n{ws}\n🎴 {cc}/20\n"
            f"🔥 {s.get('streak',0)} | 🏆 {ac}/{len(ACHIEVEMENTS)}\n⭐ {s.get('prestige',0)} | 🔔 {notif}\n"
            f"📉 وضعیت اقتصادی: {'ورشکسته' if s.get('is_bankrupt') else 'عادی'} | 💳 بدهی: {(s.get('debt',0) or 0)+(s.get('loan_amount',0) or 0):,}")
    markup = {
        "inline_keyboard": [
            [
                ibtn("📋 کپی آیدی", copy_text=str(u.id), style="primary"),
                ibtn("🔔 اعلان", "toggle_notif"),
            ],
            [ibtn("⚙️ تنظیمات", "settings_menu", "success")],
            [ibtn("🔙 بازی", "play_life"), ibtn("🔙 منو", "main_menu")],
        ]
    }
    await safe_edit(cb, text, markup)

@dp.callback_query(F.data == "toggle_notif")
async def toggle_notif(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); n = not u.get('notifications_enabled', True)
    await update_user(cb.from_user.id, notifications_enabled=n)
    try: await cb.answer(f"{'✅ روشن' if n else '🔕 خاموش'}", show_alert=True)
    except: pass
    await account_handler(cb)


async def show_notification_settings(cb):
    u = await get_user(cb.from_user.id)
    prefs = await get_notification_preferences(cb.from_user.id)
    global_state = bool(u.get("notifications_enabled", True))
    quiet_state = bool(u.get("quiet_hours_enabled", True))
    lines = ["🔔 **تنظیمات اعلان‌ها**", "", f"وضعیت کلی: {'روشن' if global_state else 'خاموش'}",
             f"🌙 ساعات سکوت: {'فعال' if quiet_state else 'غیرفعال'} (۲۳:۰۰ تا ۰۹:۰۰)", ""]
    kb = InlineKeyboardBuilder()
    for key, label in NOTIFICATION_CATEGORIES.items():
        enabled = prefs.get(key, True)
        lines.append(f"{'🟢' if enabled else '⚪'} {label}: {'روشن' if enabled else 'خاموش'}")
        kb.button(f"{'🔔' if enabled else '🔕'} {label}", callback_data=f"notif_toggle_{key}")
    kb.button("🌙 روشن/خاموش ساعات سکوت", callback_data="notif_toggle_quiet")
    kb.button("🔔 روشن/خاموش همه اعلان‌ها", callback_data="toggle_notif")
    kb.button("🔙 تنظیمات", callback_data="settings_menu").adjust(1)
    await safe_edit(cb, "\n".join(lines), kb.as_markup())


@dp.callback_query(F.data == "notification_settings")
async def notification_settings(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    return await show_notification_settings(cb)


@dp.callback_query(F.data.startswith("notif_toggle_"))
async def notification_toggle_category(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    key = cb.data.rsplit("_", 1)[-1]
    u = await get_user(cb.from_user.id)
    if key == "quiet":
        await update_user(cb.from_user.id, quiet_hours_enabled=not bool(u.get("quiet_hours_enabled", True)))
    elif key in NOTIFICATION_CATEGORIES:
        prefs = await get_notification_preferences(cb.from_user.id)
        prefs[key] = not prefs.get(key, True)
        await update_user(cb.from_user.id, notification_settings=json.dumps(prefs, ensure_ascii=False))
    try: await cb.answer("✅ ذخیره شد.")
    except Exception: pass
    await show_notification_settings(cb)

@dp.callback_query(F.data == "copy_id")
async def copy_id(cb):
    # سازگاری قدیمی؛ نسخه جدید از copy_text روی دکمه استفاده می‌کند
    try:
        await cb.answer(f"آیدی: {cb.from_user.id}", show_alert=True)
    except Exception:
        pass
    try:
        await cb.message.answer("🆔 آیدی شما:\n`" + str(cb.from_user.id) + "`")
    except Exception:
        pass


@dp.callback_query(F.data == "social_links")
async def social_links(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    text = (f"📢 **کانال‌ها و گروه**\n\n"
            f"📣 کانال اصلی:\n`{CHANNEL_ID}`\n\n"
            f"🎉 کانال رویدادها:\n`{ACTIVITIES_CHANNEL_ID}`\n\n"
            f"👥 گروه:\n`{GROUP_ID}`\n\n"
            "🎁 با عضویت و زدن «تایید عضویت» جایزه می‌گیری؛ اگر خارج شوی جایزه کم می‌شود و با بازگشت برمی‌گردد.\n"
            + "\n".join(f"{t['name']}: +{t['reward']:,} سکه" for t in MEM_TARGETS.values()))
    kb = InlineKeyboardBuilder()
    kb.button("📣 کانال اصلی", url=CHANNEL_URL).button("🎉 کانال رویدادها", url=ACTIVITIES_CHANNEL_URL)
    kb.button("👥 گروه", url=GROUP_URL)
    try:
        text += await membership_lines(cb.from_user.id)
    except Exception as e:
        print(f"membership_lines: {e}")
    kb.button("✅ تایید عضویت و دریافت جایزه", callback_data="mem_claim")
    kb.button("🔙 بازگشت", callback_data="main_menu").adjust(2, 1, 1, 1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "invite_friends")
async def invite_friends(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    link_bale = f"https://ble.ir/{BOT_USERNAME}?start=inv_{cb.from_user.id}"
    link_eitaa = f"https://eitaa.com/life_simulator_app/app?startapp=inv_{cb.from_user.id}&btn=ورود.به.شبیه‌ساز.زندگی"
    stats = await get_invite_stats(cb.from_user.id)
    text = (f"🎁 **دعوت دوستان**\n\n"
            f"با هر دعوت موفق (اولین بار): **{int(await get_bot_setting('invite_reward', str(INVITE_REWARD))):,}** سکه\n"
            f"⚠️ خروج کاربر: -{INVITE_PENALTY} سکه\n\n"
            f"📊 **آمار دعوت‌های شما:**\n"
            f"👥 کل دعوت‌ها: **{stats['total']}**\n"
            f"✅ موفق: **{stats['active']}**\n"
            f"⏳ در انتظار: **{stats['pending']}**\n"
            f"❌ ناموفق: **{stats['failed']}**\n\n"
            f"🔗 لینک بله:\n`{link_bale}`\n\n"
            f"🔗 لینک ایتا:\n`{link_eitaa}`")
    kb = InlineKeyboardBuilder().button("🔄 بروزرسانی", callback_data="invite_friends").button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "play_life")
async def play_life(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    uid = cb.from_user.id; u = await get_user(uid)
    if u and u.get('is_banned'): return await cb.answer("🚫 مسدود. @fazellrahimii", show_alert=True)
    if not await require_channel_member(cb, edit=True):
        return
    await apply_depletion_effects(uid)
    s = await get_user(uid)
    if not s or s.get('name') == "temp" or not s.get('name'):
        if not s: await create_user(uid, "temp")
        await update_user(uid, state="awaiting_name")
        return await safe_edit(cb, "📝 **ثبت‌نام**\n\nلطفاً یک **نام** (۳ تا ۱۰ کاراکتر) بفرستید:")
    await update_user(uid, state=None)
    now = time.time()
    w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]) if now < current_weather_expire else WEATHER_TYPES["sunny"]
    text = f"╭━━━━━ 🎮 **بازی | {s['name']}** ━━━━━╮\n🌤️ {w['emoji']} {w['name']}\n\n"
    if s.get('prison_until', 0) > now: text += "🚔 **در زندان!**\n\n"
    if (s.get('unconscious_until', 0) or 0) > now: text += "😵 **بیهوش!**\n\n"
    if (s.get('depressed_until', 0) or 0) > now: text += "😢 **افسرده!**\n\n"
    cs = f"{s['coins']}" if s['coins'] >= 0 else f"⚠️ {s['coins']}"
    text += f"{get_status_text(s)}\n💰 **سکه:** {cs}\n"
    if (s.get('prison_until', 0) or 0) <= now and (s.get('unconscious_until', 0) or 0) <= now and (s.get('depressed_until', 0) or 0) <= now:
        text += "\n👇 یک بخش را انتخاب کن"
    await safe_edit(cb, text, get_life_keyboard(s))


@dp.callback_query(F.data == "noop")
async def cb_noop(cb):
    """دکمه‌ی سرتیتر بخش — هیچ کاری نمی‌کند، فقط چرخش دکمه را می‌بندد."""
    try: await cb.answer()
    except Exception: pass

@dp.callback_query(F.data.startswith("lifecat_"))
async def life_category(cb):
    uid = cb.from_user.id
    if await is_spam(uid): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(uid)
    if not u or not u.get('name') or u.get('name') == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    if u.get('is_banned'): return await cb.answer("🚫 مسدود. @fazellrahimii", show_alert=True)
    if not await require_channel_member(cb, edit=True): return
    key = cb.data[len("lifecat_"):]
    cat = LIFE_CATEGORIES.get(key)
    if not cat: return await cb.answer("❌ بخش نامعتبر.", show_alert=True)
    await apply_depletion_effects(uid)
    u = await get_user(uid) or u
    coins = int(u.get('coins') or 0); bank = int(u.get('bank') or 0)
    cs = f"{coins:,}" if coins >= 0 else f"⚠️ {coins:,}"
    text = (f"{cat['title']}\n━━━━━━━━━━━━━━\n{cat['desc']}\n\n"
            f"💰 {cs} | 🏦 {bank:,}\n\n👇 یکی را انتخاب کن")
    await safe_edit(cb, text, life_category_keyboard(key))

@dp.callback_query(F.data.startswith("help_t_"))
async def help_topic_cb(cb):
    key = (cb.data or "").replace("help_t_", "", 1)
    # مالک منوی گروه
    try:
        mid = cb.message.message_id
        cid = cb.message.chat.id
        owner = GROUP_UI_OWNERS.get((cid, mid))
        if owner and int(owner) != int(cb.from_user.id):
            return await cb.answer("این منو مال تو نیست. خودت «راهنما» را بفرست.", show_alert=True)
    except Exception:
        pass
    topic = next((t for t in _HELP_TOPICS if t[0] == key), None)
    if not topic:
        return await cb.answer("یافت نشد", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button("کوتاه", callback_data=f"help_s_{key}")
    kb.button("مفصل", callback_data=f"help_l_{key}")
    kb.button("🔙", callback_data="help_home")
    kb.adjust(2, 1)
    await safe_edit(cb, f"📖 *{topic[1]}*\n\nکوتاه یا مفصل؟", kb.as_markup())


@dp.callback_query(F.data.startswith("help_s_"))
async def help_short_cb(cb):
    key = cb.data.replace("help_s_", "", 1)
    try:
        owner = GROUP_UI_OWNERS.get((cb.message.chat.id, cb.message.message_id))
        if owner and int(owner) != int(cb.from_user.id):
            return await cb.answer("این منو مال تو نیست.", show_alert=True)
    except Exception:
        pass
    topic = next((t for t in _HELP_TOPICS if t[0] == key), None)
    if not topic:
        return await cb.answer("❌")
    kb = InlineKeyboardBuilder().button("مفصل", callback_data=f"help_l_{key}").button("🔙", callback_data="help_home")
    await safe_edit(cb, f"📖 *{topic[1]}*\n\n{topic[2]}", kb.as_markup())


@dp.callback_query(F.data.startswith("help_l_"))
async def help_long_cb(cb):
    key = cb.data.replace("help_l_", "", 1)
    try:
        owner = GROUP_UI_OWNERS.get((cb.message.chat.id, cb.message.message_id))
        if owner and int(owner) != int(cb.from_user.id):
            return await cb.answer("این منو مال تو نیست.", show_alert=True)
    except Exception:
        pass
    topic = next((t for t in _HELP_TOPICS if t[0] == key), None)
    if not topic:
        return await cb.answer("❌")
    kb = InlineKeyboardBuilder().button("کوتاه", callback_data=f"help_s_{key}").button("🔙", callback_data="help_home")
    await safe_edit(cb, f"📖 *{topic[1]}*\n\n{topic[3]}", kb.as_markup())


@dp.callback_query(F.data == "help_home")
async def help_home_cb(cb):
    try:
        owner = GROUP_UI_OWNERS.get((cb.message.chat.id, cb.message.message_id))
        if owner and int(owner) != int(cb.from_user.id):
            return await cb.answer("این منو مال تو نیست.", show_alert=True)
    except Exception:
        pass
    await safe_edit(cb, _help_root_text(), _help_root_kb())


@dp.callback_query(F.data == "help_search")
async def help_search_cb(cb):
    try:
        owner = GROUP_UI_OWNERS.get((cb.message.chat.id, cb.message.message_id))
        if owner and int(owner) != int(cb.from_user.id):
            return await cb.answer("این منو مال تو نیست.", show_alert=True)
    except Exception:
        pass
    await update_user(cb.from_user.id, state="awaiting_help_search")
    await cb.answer()
    await cb.message.answer("🔎 کلمه سرچ را بفرست (مثلاً باس یا کلن):")


@dp.callback_query(F.data.startswith("gpclose_"))
async def group_panel_close(cb):
    try:
        _, owner, opener_mid = cb.data.split("_")
        owner, opener_mid = int(owner), int(opener_mid)
    except Exception:
        return await answer_cb_once(cb, "❌ نامعتبر", show_alert=True)
    if owner != int(cb.from_user.id):
        return await answer_cb_once(cb, "این پنل مال تو نیست.", show_alert=True)
    chat_id, mid = cb.message.chat.id, cb.message.message_id
    GROUP_PANELS.pop((chat_id, mid), None)
    GROUP_UI_OWNERS.pop((chat_id, mid), None)
    MENU_SEARCH_PENDING.pop(owner, None)
    await answer_cb_once(cb)
    if not await try_delete_message(chat_id, mid):
        await safe_edit(cb, "پنل بسته شد.", None)
    await try_delete_message(chat_id, opener_mid)

@dp.callback_query(F.data == "help_close")
async def help_close_cb(cb):
    try:
        owner = GROUP_UI_OWNERS.get((cb.message.chat.id, cb.message.message_id))
        if owner and int(owner) != int(cb.from_user.id):
            return await cb.answer("این منو مال تو نیست.", show_alert=True)
        GROUP_UI_OWNERS.pop((cb.message.chat.id, cb.message.message_id), None)
    except Exception:
        pass
    try:
        await cb.message.delete()
    except Exception:
        await safe_edit(cb, "بسته شد.", None)

@dp.callback_query(F.data == "check_join_again")
async def check_join_again(cb):
    invalidate_membership(cb.from_user.id)  # اجبار به چک تازه بعد از دکمه «عضو شدم»
    if await check_membership(cb.from_user.id) is True:
        try: await cb.answer("✅ تایید شد!", show_alert=True)
        except: pass
        # اگر از مسیر کد هدیه آمده بود
        try:
            u = await get_user(cb.from_user.id)
            st = str((u or {}).get("state") or "")
            if st.startswith("awaiting_join_gift:"):
                code = st.split(":", 1)[1].upper()
                ok, gmsg = await redeem_gift_code_for_user(cb.from_user.id, code)
                try:
                    await cb.message.answer(gmsg)
                except Exception:
                    pass
                await update_user(cb.from_user.id, state=None)
        except Exception as e:
            print(f"check_join gift: {e}")
        await play_life(cb)
        await verify_invite_reward(cb.from_user.id)
    else:
        try: await cb.answer("❌ هنوز عضو نشده‌اید!", show_alert=True)
        except: pass
        await safe_edit(cb, JOIN_CHANNEL_TEXT, join_channel_keyboard())

@dp.callback_query(F.data == "creator")
async def creator(cb):
    kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="main_menu")
    await safe_edit(cb, "👨‍💻 **سازنده:**\n\n@fazellrahimii", kb.as_markup())

@dp.callback_query(F.data == "our_other_bots")
async def our_other_bots(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    text = (
        "🤖 *ربات‌های دیگر ما*\n\n"
        "🛠 *ربات‌ساز باتینو*\n@Botino_roBot\n\n"
        "⭐ *دکمه شیشه ای ساز استار*\n@Glass_star_bot\n\n"
        "🧮 *ماشین حساب مهندسی*\n@Calculator5bot\n\n"
        "✊ *سنگ کاغذ قیچی*\n@MyGameTest_bot"
    )
    kb = InlineKeyboardBuilder()
    kb.button("🛠 ربات‌ساز باتینو", url="https://ble.ir/Botino_roBot")
    kb.button("⭐ دکمه شیشه ای ساز استار", url="https://ble.ir/Glass_star_bot")
    kb.button("🧮 ماشین حساب مهندسی", url="https://ble.ir/Calculator5bot")
    kb.button("✊ سنگ کاغذ قیچی", url="https://ble.ir/MyGameTest_bot")
    kb.button("🔙 بازگشت", callback_data="main_menu")
    kb.adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "help")
async def help_h(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    kb = InlineKeyboardBuilder()
    for k, s in HELP_SECTIONS.items(): kb.button(s['title'], callback_data=f"helpsection_{k}")
    kb.button("🔙 بازگشت", callback_data="main_menu").adjust(2)
    await safe_edit(cb, "📖 **راهنما**\n\nبخش مورد نظر را انتخاب کنید 👇", kb.as_markup())

@dp.callback_query(F.data.startswith("helpsection_"))
async def help_sec(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    sec = HELP_SECTIONS.get(cb.data.replace("helpsection_", ""))
    if not sec: return await cb.answer("❌ نامعتبر!", show_alert=True)
    kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="help")
    await safe_edit(cb, sec['text'], kb.as_markup())

async def _group_help_owner_ok(cb) -> bool:
    """در گروه فقط کسی که منوی راهنما را باز کرده بتواند دکمه بزند."""
    chat = getattr(cb, "message", None)
    if not chat:
        return True
    chat_obj = getattr(chat, "chat", None)
    chat_type = getattr(chat_obj, "type", None) if chat_obj else None
    if chat_type not in ("group", "supergroup"):
        return True
    key = (getattr(chat_obj, "id", None), getattr(chat, "message_id", None))
    owner = GROUP_UI_OWNERS.get(key)
    if owner is None:
        return True
    if owner != cb.from_user.id:
        try:
            await cb.answer("❌ فقط کسی که منو را باز کرده می‌تواند از دکمه‌ها استفاده کند!", show_alert=True)
        except Exception:
            pass
        return False
    return True

@dp.callback_query(F.data.startswith("ghelp_"))
async def group_help_cb(cb):
    if await is_spam(cb.from_user.id):
        return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await _group_help_owner_ok(cb):
        return
    key = cb.data.replace("ghelp_", "", 1)
    if key == "close":
        try:
            await cb.message.edit_text("📖 راهنما بسته شد.")
        except Exception:
            pass
        chat = getattr(cb.message, "chat", None)
        if chat:
            GROUP_UI_OWNERS.pop((chat.id, cb.message.message_id), None)
        return await cb.answer()
    if key == "home":
        await safe_edit(cb, "📖 *راهنمای ربات*\n\nبخش مورد نظر را انتخاب کنید 👇", build_group_help_kb())
        return
    sec = HELP_SECTIONS.get(key)
    if not sec:
        return await cb.answer("❌ نامعتبر!", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button("🔙 بازگشت", callback_data="ghelp_home")
    kb.button("🗙 بستن", callback_data="ghelp_close")
    kb.adjust(2)
    await safe_edit(cb, sec['text'], kb.as_markup())

REVIEW_DISCOUNT_CODE = (os.environ.get("REVIEW_DISCOUNT_CODE", "eitaa1234") or "").strip().lower()
COIN_CODE_PENDING = set()     # منتظر وارد کردن کد
COIN_CODE_OK = {}             # uid -> {"code", "pct"}: کد تخفیف فعال برای این کاربر

_DISC_SCHEMA_DONE = False

async def ensure_discount_schema():
    global _DISC_SCHEMA_DONE
    if _DISC_SCHEMA_DONE:
        return
    async with db_pool.acquire() as conn:
        await conn.execute("""CREATE TABLE IF NOT EXISTS coin_discount_codes (
            code TEXT PRIMARY KEY, percent INTEGER NOT NULL, max_uses INTEGER DEFAULT 0,
            expire_time DOUBLE PRECISION DEFAULT 0, used_by TEXT DEFAULT '[]',
            revoked BOOLEAN DEFAULT FALSE, created_at DOUBLE PRECISION DEFAULT 0)""")
    _DISC_SCHEMA_DONE = True

def _disc_row_problem(row, now=None):
    """None یعنی کد معتبر است؛ وگرنه دلیل رد."""
    now = now or time.time()
    if row is None: return "❌ کد نامعتبر است."
    if row["revoked"]: return "❌ این کد باطل شده است."
    if float(row["expire_time"] or 0) > 0 and now > float(row["expire_time"]): return "❌ این کد منقضی شده است."
    return None

async def activate_discount_code(uid, code):
    """کد را برای کاربر فعال می‌کند و یک استفاده‌ی او را ثبت می‌کند (اتمیک)."""
    await ensure_discount_schema()
    code = (code or "").strip().upper()
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM coin_discount_codes WHERE code=$1 FOR UPDATE", code)
            prob = _disc_row_problem(row)
            if prob: return None, prob
            try: used = [int(x) for x in json.loads(row["used_by"] or "[]")]
            except Exception: used = []
            if int(uid) in used: return None, "❌ قبلاً از این کد استفاده کرده‌ای."
            mx = int(row["max_uses"] or 0)
            if mx > 0 and len(used) >= mx: return None, "❌ ظرفیت این کد تکمیل شده است."
            used.append(int(uid))
            await conn.execute("UPDATE coin_discount_codes SET used_by=$1 WHERE code=$2", json.dumps(used), code)
    return int(row["percent"]), None

async def discount_still_valid(code):
    """قبل از محاسبه و دریافت دوباره بررسی می‌شود تا کد باطل‌شده اثر نکند."""
    await ensure_discount_schema()
    rows = await dba("SELECT * FROM coin_discount_codes WHERE code=$1", (code or "").upper())
    return _disc_row_problem(rows[0] if rows else None) is None


@dp.callback_query(F.data == "buy_coins_menu")
async def buy_coins_menu(cb):
    COIN_PURCHASE_PENDING.discard(cb.from_user.id)
    COIN_CODE_PENDING.discard(cb.from_user.id)
    COIN_PURCHASE_QUOTES.pop(cb.from_user.id, None)
    kb = InlineKeyboardBuilder().button("🧮 محاسبه", callback_data="buy_coins_calc").button("🎟️ کد تخفیف / هدیه", callback_data="buy_coins_code").button("🔙 بازگشت", callback_data="main_menu").adjust(2, 1).as_markup()
    await safe_edit(cb, "🪙 **خرید سکه**\n\n💰 هر ۵٬۰۰۰ سکه = ۱٬۰۰۰ تومان\n👤 آیدی پرداخت: @fazellrahimii\n\nبرای محاسبه مبلغ، دکمه زیر رو بزن.", kb)

@dp.callback_query(F.data == "buy_coins_code")
async def buy_coins_code(cb):
    COIN_PURCHASE_PENDING.discard(cb.from_user.id)
    COIN_CODE_PENDING.add(cb.from_user.id)
    await answer_cb_once(cb)
    await cb.message.answer("🎟️ کد تخفیف / هدیه را بفرست:")

@dp.callback_query(F.data == "buy_coins_free_claim")
async def buy_coins_free_claim(cb):
    uid = cb.from_user.id
    disc = COIN_CODE_OK.get(uid)
    if not disc or int(disc.get("pct", 0)) < 100:
        return await answer_cb_once(cb, "❌ کد فعال نیست؛ دوباره وارد کن.", show_alert=True)
    if disc["code"] != "REVIEW" and not await discount_still_valid(disc["code"]):
        COIN_CODE_OK.pop(uid, None)
        return await answer_cb_once(cb, "❌ این کد دیگر معتبر نیست.", show_alert=True)
    q = COIN_PURCHASE_QUOTES.pop(uid, None)
    if not q:
        return await answer_cb_once(cb, "❌ ابتدا مقدار سکه را محاسبه کن.", show_alert=True)
    amount = int(q[0])
    async with db_pool.acquire() as conn:
        await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id = $2", amount, uid)
    await answer_cb_once(cb, f"✅ {amount:,} سکه به حسابت اضافه شد.", show_alert=True)
    await safe_edit(cb, f"🎁 **{amount:,} سکه** با کد تخفیف به حسابت اضافه شد.", InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="buy_coins_menu").as_markup())

@dp.callback_query(F.data == "buy_coins_calc")
async def buy_coins_calc(cb):
    COIN_PURCHASE_QUOTES.pop(cb.from_user.id, None)
    COIN_PURCHASE_PENDING.add(cb.from_user.id)
    await cb.answer()
    await cb.message.answer("🧮 تعداد سکه رو بفرست (حداقل ۵۰۰۰):")

@dp.callback_query(F.data == "buy_coins_get_text")
async def buy_coins_get_text(cb):
    uid = cb.from_user.id
    quote = COIN_PURCHASE_QUOTES.pop(uid, None)
    if not quote: return await cb.answer("این سفارش قبلاً استفاده شده یا منقضی است؛ دوباره محاسبه کن.", show_alert=True)
    amount, price = quote
    username = f"@{cb.from_user.username}" if getattr(cb.from_user, "username", None) else "ندارد"
    price_text = f"{price:,.0f}" if float(price).is_integer() else f"{price:,.2f}".rstrip("0").rstrip(".")
    body = ("🪙 درخواست خرید سکه\n\n"
            f"💰 تعداد سکه: {amount:,}\n"
            f"💵 مبلغ: {price_text} تومان\n"
            f"👤 آیدی عددی: {uid}\n"
            f"🔗 نام کاربری: {username}")
    await cb.message.answer(body)
    await cb.message.answer("📩 این متن را برای @fazellrahimii فوروارد کن.")
    await cb.answer("متن سفارش ساخته شد و یک‌بار مصرف بود.")

@dp.callback_query(F.data == "main_menu")
async def main_menu(cb):
    await update_user(cb.from_user.id, state=None)
    await safe_edit(cb, "🏠 **منوی اصلی**\n━━━━━━━━━━━━━━\n🎮 بازی، حساب، خرید سکه و بخش‌های دیگر:", get_main_keyboard())

@dp.callback_query(F.data == "settings_menu")
async def settings_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    uid = cb.from_user.id
    text = (
        f"⚙️ **تنظیمات**\n\n"
        f"🆔 آیدی عددی: `{uid}`\n"
        f"📛 نام: **{u['name']}**\n"
        f"🎨 لقب: {u.get('title') or 'نداری'}\n\n"
        f"💵 تغییر نام: ۲۰۰ سکه\n"
        f"💵 تغییر لقب: ۵۰۰ سکه"
    )
    rows = [
        [ibtn("📋 کپی آیدی", copy_text=str(uid), style="primary")],
        [ibtn("📛 تغییر نام (۲۰۰)", "settings_name", "success")],
        [ibtn("🎨 تغییر لقب (۵۰۰)", "settings_title", "primary")],
        [ibtn("🔔 تنظیمات اعلان‌ها", "notification_settings")],
    ]
    if u.get('title'):
        rows.append([ibtn("❌ حذف لقب", "settings_title_remove", "danger")])
    rows.append([ibtn("🔙 بازگشت", "account")])
    await safe_edit(cb, text, {"inline_keyboard": rows})

@dp.callback_query(F.data == "settings_name")
async def settings_name(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u['coins'] < 200: return await cb.answer("❌ نیاز به ۲۰۰ سکه!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_new_name")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="settings_menu")
    await safe_edit(cb, "📛 **نام جدید**\n\n(۳ تا ۱۰ کاراکتر):", kb.as_markup())

@dp.callback_query(F.data == "settings_title")
async def settings_title(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u['coins'] < 500: return await cb.answer("❌ نیاز به ۵۰۰ سکه!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_title")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="settings_menu")
    await safe_edit(cb, "🎨 **لقب جدید**\n\n(۲ تا ۱۵ کاراکتر):", kb.as_markup())

@dp.callback_query(F.data == "settings_title_remove")
async def settings_title_remove(cb):
    await update_user(cb.from_user.id, title=None)
    try: await cb.answer("✅ لقب حذف شد.", show_alert=True)
    except: pass
    await settings_menu(cb)

# ==================== ماموریت / دستاورد ====================
async def claim_missions(cb):
    uid = cb.from_user.id; u = await get_user(uid)
    try: dm = json.loads(u.get('daily_missions', '{}'))
    except: dm = {}
    if not dm or 'list' not in dm:
        await update_user(uid, last_missions_reset=0)
        try: await cb.answer("🔄 ماموریت‌ها بروزرسانی می‌شوند. دوباره تلاش کنید.", show_alert=True)
        except: pass
        return
    text = "🎯 **ماموریت امروز**\n\n"; kb = InlineKeyboardBuilder()
    for mid in dm['list']:
        t = next((m for m in MISSION_TEMPLATES if m['id'] == mid), None)
        if not t: continue
        p = dm['progress'].get(mid, {"progress": 0, "done": False})
        cur = u.get(t['counter'], 0) or 0
        done = cur >= t['target']
        status = "✅" if done else f"({cur}/{t['target']})"
        text += f"{status} {t['text']} → 🎁 {t['reward']} سکه\n\n"
        if done and not p.get('done'):
            kb.button(f"🎁 دریافت {t['reward']}", callback_data=f"claim_mission_{mid}")
        elif p.get('done'): text += "✅ جایزه دریافت شده\n"
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "missions_menu")
async def missions_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    await claim_missions(cb)

@dp.callback_query(F.data.startswith("claim_mission_"))
async def claim_mission(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    mid = cb.data.replace("claim_mission_", ""); u = await get_user(cb.from_user.id)
    try: dm = json.loads(u.get('daily_missions', '{}'))
    except: return await cb.answer("❌ خطا!", show_alert=True)
    if not dm or 'progress' not in dm or mid not in dm['progress']: return await cb.answer("❌ نامعتبر!", show_alert=True)
    if dm['progress'][mid].get('done'): return await cb.answer("❌ قبلاً گرفته‌اید!", show_alert=True)
    t = next((m for m in MISSION_TEMPLATES if m['id'] == mid), None)
    if not t or (u.get(t['counter'], 0) or 0) < t['target']: return await cb.answer("❌ کامل نکرده‌اید!", show_alert=True)
    dm['progress'][mid]['done'] = True
    await update_user(cb.from_user.id, coins=u['coins'] + t['reward'], daily_missions=json.dumps(dm))
    try: await cb.answer(f"✅ تبریک! {t['reward']} سکه دریافت کردید.", show_alert=True)
    except: pass
    await claim_missions(cb)

@dp.callback_query(F.data == "achievements_menu")
async def achievements_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: unlocked = json.loads(u.get('achievements', '[]'))
    except: unlocked = []
    text = "🏆 **دستاوردها**\n\n"
    for k, a in ACHIEVEMENTS.items():
        text += f"{'✅' if k in unlocked else '🔒'} {a['name']}\n   {a['desc']} → 🎁 {a['reward']} سکه\n\n"
    kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="play_life")
    await safe_edit(cb, text, kb.as_markup())

# ==================== کارخانه ====================
@dp.callback_query(F.data == "factory_menu")
async def factory_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id); lv = u.get('factory_level', 0) or 0; inc = lv*50; cost = lv*15000+25000
    text = f"🏭 **کارخانه**\n\n📊 سطح: {lv}\n💰 درآمد ساعتی: {inc} سکه\n📦 ظرفیت: ۲۴ ساعت\n⬆️ هزینه ارتقا: {cost}"
    kb = InlineKeyboardBuilder()
    if lv > 0: kb.button("💰 دریافت درآمد", callback_data="factory_collect")
    kb.button(f"⬆️ ارتقا ({cost})", callback_data="factory_upgrade").button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "factory_collect")
async def factory_collect(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); lv = u.get('factory_level', 0) or 0
    if lv == 0: return await cb.answer("❌ کارخانه ندارید!", show_alert=True)
    h = min(int((time.time() - (u.get('last_factory_collect', 0) or 0)) // 3600), 24)
    if h < 1: return await cb.answer("⏳ حداقل ۱ ساعت صبر کنید!", show_alert=True)
    inc = h * lv * 50
    await update_user(cb.from_user.id, coins=u['coins'] + inc, last_factory_collect=time.time())
    await update_life_game(cb, f"🏭 **درآمد کارخانه**\n💰 {inc:,} سکه ({h} ساعت)")

@dp.callback_query(F.data == "factory_upgrade")
async def factory_upgrade(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); lv = u.get('factory_level', 0) or 0; cost = lv*15000+25000
    if u['coins'] < cost: return await cb.answer(f"❌ نیاز به {cost:,} سکه!", show_alert=True)
    await update_user(cb.from_user.id, coins=u['coins']-cost, factory_level=lv+1, last_factory_collect=time.time() if lv == 0 else u.get('last_factory_collect', time.time()))
    await update_life_game(cb, f"🏭 **ارتقا!**\nسطح: {lv+1} | درآمد: {(lv+1)*50}/ساعت")

# ==================== حیوان / دانشگاه / صندوق ====================
@dp.callback_query(F.data == "pet_menu")
async def pet_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    now = time.time()
    pet_type = u.get('pet_type')
    days = int((now - (u.get('pet_last_fed', 0) or 0)) // 86400) if pet_type else 0
    is_dead = pet_type and days >= 5
    if not pet_type or is_dead:
        text = "🐾 **حیوان خانگی**\n\n"
        if is_dead:
            text += f"💀 {PETS.get(pet_type,{}).get('name','حیوان')} شما مرده.\n\n"
            # پاک‌سازی حیوان مرده
            await update_user(cb.from_user.id, pet_type=None, pet_last_fed=0, pet_hungry_notified=0, pet_dead_notified=0)
            u = await get_user(cb.from_user.id)
        text += "👇 یکی از حیوان‌های زیر رو انتخاب کن:\n\n"
        kb = InlineKeyboardBuilder()
        for k, v in PETS.items():
            text += f"{v['name']} → {v['price']:,} (+{v['happy']} شادی)\n"
            kb.button(f"{v['name']} ({v['price']})", callback_data=f"pet_buy_{k}")
        kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
        await safe_edit(cb, text, kb.as_markup())
    else:
        p = PETS.get(pet_type)
        st = "😊 سالم" if days < 3 else "😢 گرسنه" if days < 5 else "💀 مرده"
        text = f"{p['name']}\n\nوضعیت: {st}\nآخرین غذا: {days} روز پیش"
        kb = InlineKeyboardBuilder()
        if days < 5: kb.button("🍖 غذا (۱۰۰)", callback_data="pet_feed")
        kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
        await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data.startswith("pet_buy_"))
async def pet_buy(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    pt = cb.data.replace("pet_buy_", ""); p = PETS.get(pt)
    if not p: return await cb.answer("❌ نامعتبر!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get('pet_type'):
        days = int((time.time() - (u.get('pet_last_fed', 0) or 0)) // 86400)
        if days < 5: return await cb.answer("❌ شما حیوان دارید!", show_alert=True)
    if u['coins'] < p['price']: return await cb.answer(f"❌ نیاز به {p['price']:,}!", show_alert=True)
    await update_user(cb.from_user.id, coins=u['coins']-p['price'], pet_type=pt, pet_last_fed=time.time(), pet_hungry_notified=0, pet_dead_notified=0)
    await give_achievement(cb.from_user.id, "pet_owner")
    await update_life_game(cb, f"🐾 **تبریک!**\n{p['name']} خریدید.")

@dp.callback_query(F.data == "pet_feed")
async def pet_feed(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); p = PETS.get(u.get('pet_type', ''))
    if not p: return await cb.answer("❌ حیوان ندارید!", show_alert=True)
    if u['coins'] < 100: return await cb.answer("❌ نیاز به ۱۰۰ سکه!", show_alert=True)
    await update_user(cb.from_user.id, coins=u['coins']-100, happiness=min(100, u['happiness']+p['happy']), pet_last_fed=time.time(), pet_hungry_notified=0, pet_feed_count=(u.get('pet_feed_count', 0) or 0)+1)
    await update_life_game(cb, f"🍖 **غذا**\nشادی {p['happy']}+")

@dp.callback_query(F.data == "uni_menu")
async def uni_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: done = json.loads(u.get('university_courses', '[]'))
    except: done = []
    text = "🎓 **دانشگاه**\n\n"; kb = InlineKeyboardBuilder()
    for k, v in UNIVERSITIES.items():
        st = "✅ گذرانده" if k in done else f"{v['price']:,} سکه"
        text += f"{v['name']} → {st}\n"
        if k not in done: kb.button(v['name'], callback_data=f"uni_buy_{k}")
    kb.button("🧠 مهارت‌ها", callback_data="skill_menu")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())


@dp.callback_query(F.data == "skill_menu")
async def skill_menu(cb):
    if await is_spam(cb.from_user.id):
        return await cb.answer("🚫", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get("name") or u.get("name") == "temp":
        return await cb.answer("ثبت‌نام کن", show_alert=True)
    try:
        done = json.loads(u.get("university_courses") or "[]")
    except Exception:
        done = []
    kb = InlineKeyboardBuilder()
    lines = [
        "🧠 *مهارت‌ها*",
        "فقط دوره‌هایی که در دانشگاه خواندی.",
        "هر سطح: +۲٪ درآمد شغل مرتبط",
        "کدنویسی: +شانس و مبلغ هک",
        "",
    ]
    if not done:
        lines.append("هنوز دوره‌ای تمام نکردی.")
    for ck in done:
        meta = COURSE_SKILL.get(ck)
        if not meta:
            continue
        lv = skill_lvl(u, ck)
        cost = SKILL_COST_BASE * (lv + 1) if lv < SKILL_MAX else 0
        lines.append(f"{meta['name']}: سطح {lv}/{SKILL_MAX}" + (f" — ارتقا {cost:,}" if cost else " — کامل"))
        if lv < SKILL_MAX:
            kb.button(f"⬆️ {meta['name']} ({cost:,})", callback_data=f"skill_up_{ck}")
    lines.append(f"\n⭐ سطح نمایشی: {int(u.get('player_level') or 1)} | XP: {int(u.get('player_xp') or 0):,}")
    kb.button("🔙 دانشگاه", callback_data="uni_menu")
    kb.adjust(1)
    await safe_edit(cb, chr(10).join(lines), kb.as_markup())


@dp.callback_query(F.data.startswith("skill_up_"))
async def skill_up(cb):
    if await is_spam(cb.from_user.id):
        return await cb.answer("🚫", show_alert=True)
    ck = cb.data.replace("skill_up_", "", 1)
    if ck not in COURSE_SKILL:
        return await cb.answer("❌", show_alert=True)
    u = await get_user(cb.from_user.id)
    try:
        done = json.loads(u.get("university_courses") or "[]")
    except Exception:
        done = []
    if ck not in done:
        return await cb.answer("اول این دوره را در دانشگاه بگذران", show_alert=True)
    lv = skill_lvl(u, ck)
    if lv >= SKILL_MAX:
        return await cb.answer("حداکثر سطح", show_alert=True)
    cost = SKILL_COST_BASE * (lv + 1)
    if int(u.get("coins") or 0) < cost:
        return await cb.answer(f"نیاز به {cost:,} سکه", show_alert=True)
    skills = _parse_skills(u)
    skills[ck] = lv + 1
    await update_user(cb.from_user.id, coins=int(u["coins"]) - cost, skills=json.dumps(skills, ensure_ascii=False))
    await cb.answer(f"✅ سطح {lv+1} (−{cost:,})", show_alert=True)
    await skill_menu(cb)


@dp.callback_query(F.data.startswith("uni_buy_"))
async def uni_buy(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    ck = cb.data.replace("uni_buy_", ""); c = UNIVERSITIES.get(ck)
    if not c: return await cb.answer("❌ نامعتبر!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u['coins'] < c['price']: return await cb.answer(f"❌ نیاز به {c['price']:,}!", show_alert=True)
    try: done = json.loads(u.get('university_courses', '[]'))
    except: done = []
    if ck in done: return await cb.answer("❌ قبلاً خریده‌اید!", show_alert=True)
    done.append(ck)
    await update_user(cb.from_user.id, coins=u['coins']-c['price'], university_courses=json.dumps(done))
    await give_achievement(cb.from_user.id, "uni_grad")
    await update_life_game(cb, f"🎓 **تبریک!**\n{c['name']} گذراندید.")

@dp.callback_query(F.data == "gift_box")
async def gift_box(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id); now = time.time()
    if now - (u.get('last_gift_box', 0) or 0) < 14400:
        return await cb.answer(f"⏳ {int((14400-(now-(u.get('last_gift_box',0) or 0)))//60)} دقیقه دیگر!", show_alert=True)
    await send_temporary_sticker(cb.from_user.id, CHEST_STICKER, 5)
    r = random.choice([50,100,100,150,200,300,500])
    await update_user(cb.from_user.id, coins=u['coins']+r, last_gift_box=now)
    card = await try_drop_card(cb.from_user.id, 0.05)
    extra = f"\n🎴 کارت جدید: {RARITY_EMOJI[card['rarity']]} {card['emoji']} {card['name']}" if card else ""
    await update_life_game(cb, f"🎁 **صندوق**\n💰 {r:,} سکه!{extra}")

@dp.callback_query(F.data == "anon_menu")
async def anon_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    kb = InlineKeyboardBuilder()
    if u['coins'] >= 100: kb.button("✉️ ارسال (۱۰۰)", callback_data="anon_send")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, "💌 **پیام ناشناس**\n\nبا ۱۰۰ سکه به بازیکن دیگر پیام ناشناس بفرستید.", kb.as_markup())

@dp.callback_query(F.data == "anon_send")
async def anon_send(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_anon_id")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="play_life")
    await safe_edit(cb, "💌 **پیام ناشناس**\n\nبه چه کسی؟" + TARGET_HINT, kb.as_markup())

# ==================== باس ====================
@dp.callback_query(F.data == "boss_menu")
async def boss_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    row = await dbr("SELECT * FROM boss_event WHERE id = 1")
    if not row or not row['active']:
        text = "⚔️ **باس**\n\nباس فعالی نیست!"
        kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="play_life")
    else:
        dm = json.loads(row['damage_map'] or '{}'); ud = dm.get(str(cb.from_user.id), 0)
        pct = int(row['hp']/row['max_hp']*100) if row['max_hp'] > 0 else 0
        rh = max(0, int((row['expire_time']-time.time())//3600))
        text = f"⚔️ **باس**\n\n❤️ {row['hp']:,}/{row['max_hp']:,} ({pct}%)\n💰 {row['pool']:,}\n⏳ {rh} ساعت\n🗡️ دمیج شما: {ud:,}\n\nهر حمله ۵ انرژی."
        kb = InlineKeyboardBuilder()
        if row['hp'] > 0 and rh > 0: kb.button("⚔️ حمله (۵ انرژی)", callback_data="boss_attack")
        kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "boss_attack")
async def boss_attack(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    uid = cb.from_user.id
    if not await check_registered(uid): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    _inc, _rem = await is_incapacitated(uid)
    if _inc: return await cb.answer("😵 بیهوش/افسرده!", show_alert=True)
    dmg = random.randint(100, 300)
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            user = await conn.fetchrow("SELECT energy FROM users WHERE user_id=$1 FOR UPDATE", uid)
            if not user or (user['energy'] or 0) < 5:
                return await cb.answer("❌ انرژی کافی نیست! (نیاز: ۵)", show_alert=True)
            row = await conn.fetchrow("SELECT * FROM boss_event WHERE id=1 FOR UPDATE")
            if not row or not row['active'] or row['hp'] <= 0:
                return await cb.answer("❌ باس فعال نیست!", show_alert=True)
            if time.time() > (row['expire_time'] or 0):
                return await cb.answer("⏳ زمان رویداد باس تمام شده!", show_alert=True)
            nhp = max(0, row['hp'] - dmg)
            dmap = json.loads(row['damage_map'] or '{}')
            uid_s = str(uid)
            dmap[uid_s] = int(dmap.get(uid_s, 0)) + dmg
            await conn.execute("UPDATE boss_event SET hp=$1, damage_map=$2 WHERE id=1", nhp, json.dumps(dmap))
            await conn.execute("UPDATE users SET energy=energy-5 WHERE user_id=$1", uid)
            my_damage = dmap[uid_s]
    if nhp == 0: await process_boss_death(row)
    await apply_depletion_effects(uid)
    await update_life_game(cb, f"⚔️ **حمله به باس**\n{dmg:,} دمیج!\n❤️ باس: {nhp:,}\n🗡️ کل شما: {my_damage:,}")


# ==================== شغل آزاد (مناطق شهر) ====================


CITY_DISTRICTS = {
    "up": {"name": "بالا شهر", "emoji": "🏙", "cost_mult": 1.8, "rent_mult": 0.12, "fame": 3, "desc": "گران ولی معروفیت بالا"},
    "mid": {"name": "مرکز شهر", "emoji": "🏘", "cost_mult": 1.0, "rent_mult": 0.10, "fame": 2, "desc": "متوسط از نظر قیمت و معروفیت"},
    "down": {"name": "پایین شهر", "emoji": "🏚", "cost_mult": 0.55, "rent_mult": 0.08, "fame": 1, "desc": "ارزان اما معروفیت کم"},
}
FREE_JOB_SHOPS = {
    "fruit": {"name": "میوه فروشی", "base": 8000, "income": 400},
    "estate": {"name": "املاک", "base": 15000, "income": 700},
    "camera": {"name": "فروشگاه دوربین", "base": 12000, "income": 550},
    "cafe": {"name": "کافه", "base": 10000, "income": 480},
    "ads": {"name": "دفتر تبلیغات", "base": 6000, "income": 350},
    "labor": {"name": "کارگری روزمزد", "base": 2000, "income": 200},
}
FJ_AD_COST = 500
FJ_HIRE_COST = 800
FJ_COLLECT_CD = 3600

_FJ_SCHEMA_DONE = False

async def ensure_free_job_schema():
    global _FJ_SCHEMA_DONE
    if _FJ_SCHEMA_DONE:
        return
    async with db_pool.acquire() as conn:
        await conn.execute(
            """CREATE TABLE IF NOT EXISTS free_jobs (
                user_id BIGINT PRIMARY KEY,
                district TEXT DEFAULT NULL,
                shop_type TEXT DEFAULT NULL,
                mode TEXT DEFAULT 'buy',
                owner_id BIGINT DEFAULT NULL,
                rented_until DOUBLE PRECISION DEFAULT 0,
                fame INTEGER DEFAULT 0,
                workers INTEGER DEFAULT 0,
                last_collect DOUBLE PRECISION DEFAULT 0,
                created_at DOUBLE PRECISION DEFAULT 0
            )"""
        )
        for col, typ in (
            ("district", "TEXT"),
            ("shop_type", "TEXT"),
            ("mode", "TEXT DEFAULT 'buy'"),
            ("owner_id", "BIGINT"),
            ("rented_until", "DOUBLE PRECISION DEFAULT 0"),
            ("fame", "INTEGER DEFAULT 0"),
            ("workers", "INTEGER DEFAULT 0"),
            ("last_collect", "DOUBLE PRECISION DEFAULT 0"),
            ("created_at", "DOUBLE PRECISION DEFAULT 0"),
        ):
            try:
                await conn.execute(f"ALTER TABLE free_jobs ADD COLUMN IF NOT EXISTS {col} {typ}")
            except Exception:
                pass
    _FJ_SCHEMA_DONE = True

def _fj_prices(shop_key, dist_key, mode):
    shop = FREE_JOB_SHOPS[shop_key]
    d = CITY_DISTRICTS[dist_key]
    buy = int(shop["base"] * d["cost_mult"])
    if mode == "rent":
        return max(500, int(buy * float(d.get("rent_mult") or 0.1)))
    return buy

async def _fj_get(uid):
    await ensure_free_job_schema()
    row = await dbr("SELECT * FROM free_jobs WHERE user_id=$1", int(uid))
    if not row:
        return None
    row = dict(row)
    # اجاره منقضی
    if row.get("shop_type") and float(row.get("rented_until") or 0) > 0:
        if float(row["rented_until"]) < time.time():
            await dbx("DELETE FROM free_jobs WHERE user_id=$1", int(uid))
            return None
    return row

async def _fj_upsert(uid, **fields):
    await ensure_free_job_schema()
    uid = int(uid)
    fields = dict(fields)
    fields.setdefault("created_at", time.time())
    cols = ["user_id"] + list(fields.keys())
    vals = [uid] + list(fields.values())
    placeholders = ", ".join(f"${i+1}" for i in range(len(cols)))
    updates = ", ".join(f"{c}=EXCLUDED.{c}" for c in fields.keys())
    q = (
        f"INSERT INTO free_jobs ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT (user_id) DO UPDATE SET {updates}"
    )
    await dbx(q, *vals)

@dp.callback_query(F.data == "free_job_menu")
async def free_job_menu(cb):
    try:
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫", show_alert=True)
        if not await check_registered(cb.from_user.id):
            return await cb.answer("❌ اول ثبت‌نام کن", show_alert=True)
        row = await _fj_get(cb.from_user.id)
        kb = InlineKeyboardBuilder()
        if not row or not row.get("shop_type"):
            text = (
                "🛍 *شغل آزاد*\n\n"
                "اول مشخص کن:\n"
                "🛒 *خرید* — ملک مال خودت می‌ماند\n"
                "📅 *اجاره* — تا ۲۴ ساعت، بعد تمام می‌شود"
            )
            kb.button("🛒 خرید ملک", callback_data="fj_mode_buy")
            kb.button("📅 اجاره روزانه", callback_data="fj_mode_rent")
            kb.button("🔙 شغل‌ها", callback_data="work_menu")
            kb.adjust(1)
            return await safe_edit(cb, text, kb.as_markup())
        d = CITY_DISTRICTS.get(row.get("district") or "mid", CITY_DISTRICTS["mid"])
        shop = FREE_JOB_SHOPS.get(row.get("shop_type") or "", {})
        mode = row.get("mode") or "buy"
        mode_txt = "خرید" if mode == "buy" else "اجاره"
        text = (
            f"🛍 *شغل آزاد*\n"
            f"📍 {d['emoji']} {d['name']}\n"
            f"🏪 {shop.get('name', '—')} ({mode_txt})\n"
            f"⭐ معروفیت: {int(row.get('fame') or 0)}\n"
            f"👷 کارگر: {int(row.get('workers') or 0)}\n"
            f"💵 تبلیغ {FJ_AD_COST:,} | استخدام {FJ_HIRE_COST:,}\n"
            f"⏱ جمع‌آوری هر ۱ ساعت یک‌بار"
        )
        if mode == "rent" and float(row.get("rented_until") or 0) > time.time():
            left_h = max(1, int((float(row["rented_until"]) - time.time()) // 3600))
            text += f"\n⏰ باقی اجاره ~{left_h} ساعت"
            kb.button("↩️ پس دادن", callback_data="fj_return")
        kb.button("💰 جمع‌آوری", callback_data="fj_collect")
        kb.button("📢 تبلیغ", callback_data="fj_ads")
        kb.button("👷 استخدام", callback_data="fj_hire")
        kb.button("🔄 از نو", callback_data="fj_reset")
        kb.button("🔙 شغل‌ها", callback_data="work_menu")
        kb.adjust(2, 2, 1, 1)
        await safe_edit(cb, text, kb.as_markup())
    except Exception as e:
        print(f"free_job_menu: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data.in_({"fj_mode_buy", "fj_mode_rent"}))
async def fj_mode(cb):
    try:
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫", show_alert=True)
        mode = "buy" if cb.data.endswith("buy") else "rent"
        await _fj_upsert(
            cb.from_user.id,
            mode=mode,
            shop_type=None,
            district=None,
            rented_until=0,
            fame=0,
            workers=0,
            last_collect=0,
        )
        kb = InlineKeyboardBuilder()
        for k, d in CITY_DISTRICTS.items():
            kb.button(f"{d['emoji']} {d['name']}", callback_data=f"fj_dist_{k}")
        kb.button("🔙", callback_data="free_job_menu")
        kb.adjust(1)
        label = "خرید" if mode == "buy" else "اجاره"
        await safe_edit(
            cb,
            f"🛍 حالت: *{label}*\n\nمنطقه را انتخاب کن:\n"
            "🏙 بالا شهر — گران، معروفیت زیاد\n"
            "🏘 مرکز — متوسط\n"
            "🏚 پایین — ارزان، معروفیت کم",
            kb.as_markup(),
        )
    except Exception as e:
        print(f"fj_mode: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data.in_({"fj_dist_up", "fj_dist_mid", "fj_dist_down"}))
async def fj_dist(cb):
    try:
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫", show_alert=True)
        dist = cb.data.replace("fj_dist_", "", 1)
        if dist not in CITY_DISTRICTS:
            return await cb.answer("❌ منطقه نامعتبر", show_alert=True)
        row = await _fj_get(cb.from_user.id)
        mode = (row or {}).get("mode") or "buy"
        await _fj_upsert(cb.from_user.id, district=dist, mode=mode)
        _u = await get_user(cb.from_user.id)
        coins = int((_u or {}).get("coins") or 0)
        kb = InlineKeyboardBuilder()
        d = CITY_DISTRICTS[dist]
        tag = "اجاره" if mode == "rent" else "خرید"
        priced = sorted(((_fj_prices(k, dist, mode), k, sh) for k, sh in FREE_JOB_SHOPS.items()), key=lambda x: x[0])
        for price, k, sh in priced:
            mark = "✅" if coins >= price else "🔒"
            kb.button(f"{mark} {sh['name']} | {tag} {price:,}", callback_data=f"fj_buy_{k}")
        kb.button("🔙 تغییر منطقه", callback_data=f"fj_mode_{mode}")
        kb.adjust(1)
        txt = (f"📍 *{d['name']}* — {d['desc']}\n💰 موجودی: {coins:,}\n"
               f"✅ قابل {tag}   🔒 سکه کافی نیست\n\nکدام شغل؟")
        if priced and coins < priced[0][0]:
            txt += (f"\n\n💡 ارزان‌ترین گزینه اینجا {priced[0][0]:,} سکه است. "
                    f"سکه کم داری؟ «اجاره» یا «پایین شهر» را امتحان کن، یا اول کار کن و جایزه روزانه بگیر.")
        await safe_edit(cb, txt, kb.as_markup())
    except Exception as e:
        print(f"fj_dist: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data.startswith("fj_buy_"))
async def fj_buy(cb):
    try:
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫", show_alert=True)
        st = cb.data.replace("fj_buy_", "", 1)
        if st not in FREE_JOB_SHOPS:
            return await cb.answer("❌", show_alert=True)
        row = await _fj_get(cb.from_user.id)
        dist = (row or {}).get("district") or "mid"
        mode = (row or {}).get("mode") or "buy"
        if dist not in CITY_DISTRICTS:
            dist = "mid"
        price = _fj_prices(st, dist, mode)
        u = await get_user(cb.from_user.id)
        if not u or not u.get("name") or u.get("name") == "temp":
            return await cb.answer("❌ اول ثبت‌نام کن", show_alert=True)
        have = int(u.get("coins") or 0)
        if have < price:
            return await cb.answer(f"❌ نیاز به {price:,} سکه (موجودی: {have:,})", show_alert=True)
        d = CITY_DISTRICTS[dist]
        now_t = time.time()
        rented_until = (now_t + 86400) if mode == "rent" else 0.0
        await ensure_free_job_schema()
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                paid = await conn.fetchrow(
                    "UPDATE users SET coins = coins - $1 WHERE user_id=$2 AND coins >= $1 RETURNING coins",
                    price, cb.from_user.id)
                if not paid:
                    return await cb.answer(f"❌ نیاز به {price:,} سکه", show_alert=True)
                await conn.execute(
                    "INSERT INTO free_jobs (user_id, district, shop_type, mode, owner_id, fame, workers, last_collect, rented_until, created_at) "
                    "VALUES ($1,$2,$3,$4,$1,$5,0,$6,$7,$6) "
                    "ON CONFLICT (user_id) DO UPDATE SET district=EXCLUDED.district, shop_type=EXCLUDED.shop_type, mode=EXCLUDED.mode, "
                    "owner_id=EXCLUDED.owner_id, fame=EXCLUDED.fame, workers=0, last_collect=EXCLUDED.last_collect, "
                    "rented_until=EXCLUDED.rented_until, created_at=EXCLUDED.created_at",
                    cb.from_user.id, dist, st, mode, int(d["fame"]), now_t, rented_until)
        await answer_cb_once(cb, f"✅ {'اجاره' if mode == 'rent' else 'خرید'} (−{price:,})", show_alert=True)
        await free_job_menu(cb)
    except Exception as e:
        print(f"fj_buy: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data == "fj_collect")
async def fj_collect(cb):
    try:
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫", show_alert=True)
        row = await _fj_get(cb.from_user.id)
        if not row or not row.get("shop_type"):
            return await cb.answer("شغلی نداری", show_alert=True)
        last = float(row.get("last_collect") or 0)
        wait = FJ_COLLECT_CD - (time.time() - last)
        if wait > 0:
            return await cb.answer(f"⏳ {int(wait // 60) + 1} دقیقه دیگر", show_alert=True)
        shop = FREE_JOB_SHOPS.get(row["shop_type"], {})
        income = int(shop.get("income") or 100) + int(row.get("fame") or 0) * 30 + int(row.get("workers") or 0) * 80
        await add_coins(cb.from_user.id, income)
        await dbx("UPDATE free_jobs SET last_collect=$1 WHERE user_id=$2", time.time(), cb.from_user.id)
        await answer_cb_once(cb, f"💰 {income:,} سکه واریز شد.", show_alert=True)
        await free_job_menu(cb)
    except Exception as e:
        print(f"fj_collect: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data == "fj_ads")
async def fj_ads(cb):
    try:
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫", show_alert=True)
        cost = int(FJ_AD_COST)
        u = await get_user(cb.from_user.id)
        if not u or int(u.get("coins") or 0) < cost:
            return await cb.answer(f"❌ نیاز {cost:,} سکه", show_alert=True)
        row = await _fj_get(cb.from_user.id)
        if not row or not row.get("shop_type"):
            return await cb.answer("اول شغل بگیر", show_alert=True)
        await update_user(cb.from_user.id, coins=int(u["coins"]) - cost)
        await dbx("UPDATE free_jobs SET fame = COALESCE(fame,0)+1 WHERE user_id=$1", cb.from_user.id)
        await cb.answer(f"📢 +۱ معروفیت (−{cost:,})", show_alert=True)
        await free_job_menu(cb)
    except Exception as e:
        print(f"fj_ads: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data == "fj_hire")
async def fj_hire(cb):
    try:
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫", show_alert=True)
        cost = int(FJ_HIRE_COST)
        u = await get_user(cb.from_user.id)
        if not u or int(u.get("coins") or 0) < cost:
            return await cb.answer(f"❌ نیاز {cost:,} سکه", show_alert=True)
        row = await _fj_get(cb.from_user.id)
        if not row or not row.get("shop_type"):
            return await cb.answer("اول شغل بگیر", show_alert=True)
        if int(row.get("workers") or 0) >= 10:
            return await cb.answer("حداکثر ۱۰ کارگر", show_alert=True)
        await update_user(cb.from_user.id, coins=int(u["coins"]) - cost)
        await dbx("UPDATE free_jobs SET workers = COALESCE(workers,0)+1 WHERE user_id=$1", cb.from_user.id)
        await cb.answer(f"👷 +۱ (−{cost:,})", show_alert=True)
        await free_job_menu(cb)
    except Exception as e:
        print(f"fj_hire: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data == "fj_return")
async def fj_return(cb):
    try:
        await dbx("DELETE FROM free_jobs WHERE user_id=$1", cb.from_user.id)
        await cb.answer("پس داده شد", show_alert=True)
        await free_job_menu(cb)
    except Exception as e:
        try:
            await cb.answer(str(e)[:80], show_alert=True)
        except Exception:
            pass

@dp.callback_query(F.data == "fj_reset")
async def fj_reset(cb):
    try:
        await dbx("DELETE FROM free_jobs WHERE user_id=$1", cb.from_user.id)
        await cb.answer("از نو", show_alert=True)
        await free_job_menu(cb)
    except Exception as e:
        try:
            await cb.answer(str(e)[:80], show_alert=True)
        except Exception:
            pass

# ==================== شغل ====================
@dp.callback_query(F.data == "work_menu")
async def work_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get('health', 100) <= 0: return await cb.answer("🏥 بیمارستان!", show_alert=True)
    if u.get('prison_until', 0) > time.time(): return await cb.answer("🚔 زندان!", show_alert=True)
    inc, rem = await is_incapacitated(cb.from_user.id)
    if inc: return await cb.answer("😵 بیهوش/افسرده!", show_alert=True)
    await safe_edit(cb, "💼 **شغل‌ها**\nروی شغل خود کلیک کنید:", get_work_keyboard(u))

_JOB_REQ_COURSE = {
    "dev": ("programming", "برنامه‌نویسی"), "teacher": ("business", "مدیریت"), "chef": ("cooking", "آشپزی"),
    "doctor": ("medicine", "پزشکی"), "engineer": ("engineering", "مهندسی"), "designer": ("graphic_design", "طراحی گرافیک"),
    "farmer": ("agriculture", "کشاورزی"), "lawyer": ("law", "حقوق و وکالت"), "pilot": ("aviation", "هوانوردی"),
}

def job_requirement(u, j):
    """None یعنی شرایط شغل برقرار است؛ وگرنه متن پیش‌نیاز."""
    if j == "delivery" and not u.get('has_motorcycle'): return "🛵 موتور (از فروشگاه)"
    if j == "taxi" and not u.get('has_car'): return "🚕 ماشین (از فروشگاه)"
    req = _JOB_REQ_COURSE.get(j)
    if req:
        try: done = json.loads(u.get('university_courses') or '[]')
        except Exception: done = []
        if req[0] not in done: return f"🎓 دوره {req[1]} (از دانشگاه)"
    return None

@dp.callback_query(F.data.startswith("select_job_"))
async def select_job(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    slot = cb.data.split("_")[-1]
    if slot not in ("1", "2"): return await cb.answer("❌ نامعتبر", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get('name') or u.get('name') == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    rows = []
    for jk, jn in JOBS_LIST:
        rows.append((job_requirement(u, jk), jk, jn))
    rows.sort(key=lambda r: r[0] is not None)      # شغل‌های قابل انتخاب اول
    kb = InlineKeyboardBuilder(); lines = [f"💼 **انتخاب شغل {slot}**", "", "✅ قابل انتخاب   🔒 پیش‌نیاز لازم است", ""]
    for req, jk, jn in rows:
        kb.button(("✅ " if req is None else "🔒 ") + jn, callback_data=f"set_job_{jk}_{slot}")
        if req: lines.append(f"🔒 {jn} ← {req}")
    kb.button("🎓 دانشگاه", callback_data="uni_menu").button("🎒 فروشگاه", callback_data="shop_menu")
    kb.button("🔙 بازگشت", callback_data="work_menu").adjust(2)
    await safe_edit(cb, "\n".join(lines), kb.as_markup())

@dp.callback_query(F.data.startswith("set_job_"))
async def set_job(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    parts = cb.data.split("_")
    if len(parts) != 4: return await cb.answer("❌ نامعتبر", show_alert=True)
    j, slot = parts[2], parts[3]
    if slot not in ("1", "2") or j not in dict(JOBS_LIST):
        return await cb.answer("❌ نامعتبر", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get('name') or u.get('name') == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    req = job_requirement(u, j)
    if req: return await cb.answer(f"🔒 برای این شغل لازم است: {req}", show_alert=True)
    await update_user(cb.from_user.id, **{f"job{slot}": j, f"job{slot}_data": "{}"})
    u[f"job{slot}"] = j
    jn = dict(JOBS_LIST).get(j, j)
    await answer_cb_once(cb, f"✅ {jn} شغل {slot} شد.", show_alert=True)
    notice = f"✅ *{jn}* به‌عنوان شغل {slot} انتخاب شد.\n\n💼 **شغل‌های شما**"
    await safe_edit(cb, notice, get_work_keyboard(u))

@dp.callback_query(F.data == "work_resign")
async def work_resign(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u.get('job1') and not u.get('job2'): return await cb.answer("❌ شغلی ندارید!", show_alert=True)
    jm = {"worker":"👷","delivery":"🛵","taxi":"🚕","dev":"💻","barber":"✂️","teacher":"📚","chef":"👨‍🍳","doctor":"🩺","engineer":"🦺","designer":"🎨","farmer":"🌾","lawyer":"⚖️","pilot":"✈️"}
    kb = InlineKeyboardBuilder()
    if u.get('job1'): kb.button(f"❌ استعفا از {jm.get(u['job1'])}", callback_data="resign_slot_1")
    if u.get('job2'): kb.button(f"❌ استعفا از {jm.get(u['job2'])}", callback_data="resign_slot_2")
    kb.button("🔙 بازگشت", callback_data="work_menu").adjust(1)
    await safe_edit(cb, "❌ **استعفا**\nاز کدام شغل؟", kb.as_markup())

@dp.callback_query(F.data.startswith("resign_slot_"))
async def resign_slot(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    slot = cb.data.split("_")[-1]; u = await get_user(cb.from_user.id)
    if slot == "1":
        if u.get('job2'):
            await update_user(cb.from_user.id, job1=u.get('job2'), job1_data=u.get('job2_data','{}'), job2=None, job2_data="{}")
        else: await update_user(cb.from_user.id, job1=None, job1_data="{}")
    else: await update_user(cb.from_user.id, job2=None, job2_data="{}")
    try: await cb.answer("✅ استعفا انجام شد.", show_alert=True)
    except: pass
    await work_menu(cb)

@dp.callback_query(F.data.startswith("work_do_"))
async def work_do(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    slot = cb.data.split("_")[-1]; u = await get_user(cb.from_user.id)
    j = u.get(f"job{slot}")
    if not j: return await cb.answer("❌ این شغل را ندارید!", show_alert=True)
    jd = json.loads(u.get(f"job{slot}_data") or "{}")
    if j == "barber":
        if "shop_type" not in jd:
            kb = InlineKeyboardBuilder().button("شاگرد", callback_data=f"barber_apprentice_{slot}").button("مغازه", callback_data=f"barber_shop_{slot}").adjust(1)
            return await safe_edit(cb, "💈 **آرایشگری**\nنوع شغل:", kb.as_markup())
        elif jd["shop_type"] == "shop" and "sub_type" not in jd:
            kb = InlineKeyboardBuilder().button("اجاره (۵۰۰/روز)", callback_data=f"barber_rent_{slot}").button("خرید (۱۵۰۰۰)", callback_data=f"barber_buy_{slot}").adjust(1)
            return await safe_edit(cb, "💈 **مغازه**\nمالکیت:", kb.as_markup())
    await execute_work(cb, slot, j, 1)

@dp.callback_query(F.data == "work_night_shift")
async def work_night_shift(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if time.time() - (u.get('last_night_shift', 0) or 0) < 86400: return await cb.answer("⏳ امروز انجام داده‌اید!", show_alert=True)
    eligible = [(slot, u.get(f"job{slot}")) for slot in (1, 2) if u.get(f"job{slot}") in NIGHT_SHIFT_JOBS]
    if not eligible: return await cb.answer("❌ هیچ‌کدام از شغل‌های شما شیفت شب ندارند!", show_alert=True)
    kb = InlineKeyboardBuilder()
    for slot, job_name in eligible:
        kb.button(f"شغل {slot} ({job_name})", callback_data=f"night_do_{slot}")
    kb.button("🔙 بازگشت", callback_data="work_menu").adjust(1)
    await safe_edit(cb, "🌙 **شیفت شب**\nدرآمد ۲ برابر؛ حداقل ۱۰ انرژی برایتان باقی می‌ماند. کدام شغل؟", kb.as_markup())

@dp.callback_query(F.data.startswith("night_do_"))
async def night_do(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    slot = cb.data.split("_")[-1]; u = await get_user(cb.from_user.id)
    j = u.get(f"job{slot}")
    if not j: return await cb.answer("❌ این شغل را ندارید!", show_alert=True)
    if j not in NIGHT_SHIFT_JOBS: return await cb.answer("❌ این شغل شیفت شب ندارد!", show_alert=True)
    await execute_work(cb, slot, j, 2, True, True)

async def execute_work(cb, slot, job, mult=1, is_night=False, night_mode=False):
    u = await get_user(cb.from_user.id)
    jd = json.loads(u.get(f"job{slot}_data") or "{}")
    ec, inc, msg = 0, 0, ""
    if job == "worker": ec, inc, msg = 20, random.randint(10,30), "👷"
    elif job == "delivery":
        if not u.get('has_motorcycle') or (u.get('gas_motorcycle',0) or 0) < 20: return await cb.answer("❌ موتور بنزین کافی ندارد!", show_alert=True)
        ec, inc, msg = 40, random.randint(50,100), "🛵"
    elif job == "taxi":
        if not u.get('has_car') or (u.get('gas',0) or 0) < 40: return await cb.answer("❌ ماشین بنزین کافی ندارد!", show_alert=True)
        ec, inc, msg = 60, random.randint(150,250), "🚕"
    elif job == "dev":
        ec, inc, msg = 30, random.randint(80,150), "💻"
        try: d = json.loads(u.get('university_courses', '[]'))
        except: d = []
        if "programming" in d: inc = int(inc*2)
    elif job == "teacher": ec, inc, msg = 35, random.randint(100,180), "📚"
    elif job == "chef": ec, inc, msg = 30, random.randint(60,120), "👨‍🍳"
    elif job == "doctor": ec, inc, msg = 45, random.randint(500,700), "🩺"
    elif job == "engineer": ec, inc, msg = 40, random.randint(400,600), "🦺"
    elif job == "designer": ec, inc, msg = 35, random.randint(300,500), "🎨"
    elif job == "farmer": ec, inc, msg = 35, random.randint(180,300), "🌾"
    elif job == "lawyer": ec, inc, msg = 45, random.randint(450,650), "⚖️"
    elif job == "pilot": ec, inc, msg = 55, random.randint(700,1000), "✈️"
    elif job == "barber":
        if jd.get('shop_type') == 'apprentice': ec, inc, msg = 30, random.randint(40,70), "✂️"
        elif jd.get('shop_type') == 'shop':
            ec = 40
            if jd.get('sub_type') == 'rent': inc, msg = random.randint(200,350), "✂️"
            elif jd.get('sub_type') == 'buy': inc, msg = random.randint(300,500), "✂️"
            else: return await cb.answer("❌ خطا!", show_alert=True)
    if ec == 0: return await cb.answer("❌ خطا!", show_alert=True)
    inc = int(inc * 2)  # افزایش پایه حقوق‌ها برای بهبود اقتصاد بازی
    configured_pay = await get_bot_setting(f"job_salary_{job}", None)
    if configured_pay is not None:
        try: inc = max(1, int(configured_pay))
        except: pass
    w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]) if time.time() < current_weather_expire else WEATHER_TYPES["sunny"]
    inc = int(inc * w['work_bonus']); fe = ec + NIGHT_SHIFT_EXTRA_ENERGY if night_mode else ec; fi = inc*mult
    u = await get_user(cb.from_user.id)
    fi = int(fi * fx_multiplier(u, "income"))
    fi = max(1, int(fi * skill_income_mult(u, job) * luck_factor(u)))
    required_energy = fe + NIGHT_SHIFT_MIN_REMAINING_ENERGY
    if u.get('energy', 0) < required_energy:
        return await cb.answer(
            f"❌ انرژی کافی نیست! برای انجام این کار باید حداقل {required_energy} انرژی داشته باشید تا ۱۰ انرژی برایتان باقی بماند.",
            show_alert=True,
        )
    upd = {"energy": u['energy']-fe, "coins": u['coins']+fi}
    if job == "delivery": upd["gas_motorcycle"] = max(0, (u.get('gas_motorcycle', 0) or 0) - 20)
    elif job == "taxi": upd["gas"] = max(0, (u.get('gas', 0) or 0) - 40)
    if night_mode: upd["last_night_shift"] = time.time()
    await update_user(cb.from_user.id, **upd)
    await track_mission(cb.from_user.id, "work_count")
    await add_player_xp(cb.from_user.id, 12)
    card = await try_drop_card(cb.from_user.id, 0.02)
    ex = f"\n🎴 کارت جدید: {RARITY_EMOJI[card['rarity']]} {card['emoji']} {card['name']}" if card else ""
    if is_night: msg = "🌙 " + msg
    await apply_depletion_effects(cb.from_user.id)
    await update_life_game(cb, f"{msg} **کار انجام شد**\n⚡ -{fe} | 💰 +{fi:,}{ex}")

@dp.callback_query(F.data.startswith("barber_"))
async def barber_setup(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    parts = cb.data.split("_"); a = parts[1]; slot = parts[-1]
    u = await get_user(cb.from_user.id); jd = json.loads(u.get(f"job{slot}_data") or "{}")
    if a == "apprentice":
        jd["shop_type"] = "apprentice"
        await update_user(cb.from_user.id, **{f"job{slot}_data": json.dumps(jd)}); await work_menu(cb)
    elif a == "shop":
        jd["shop_type"] = "shop"
        await update_user(cb.from_user.id, **{f"job{slot}_data": json.dumps(jd)})
        kb = InlineKeyboardBuilder().button("اجاره", callback_data=f"barber_rent_{slot}").button("خرید", callback_data=f"barber_buy_{slot}").adjust(1)
        await safe_edit(cb, "💈 **مغازه**\nمالکیت:", kb.as_markup())
    elif a == "rent":
        jd["sub_type"] = "rent"
        await update_user(cb.from_user.id, **{f"job{slot}_data": json.dumps(jd)}, last_rent_pay=time.time())
        await work_menu(cb)
    elif a == "buy":
        if u['coins'] < 15000: return await cb.answer("❌ نیاز به ۱۵,۰۰۰!", show_alert=True)
        jd["sub_type"] = "buy"
        await update_user(cb.from_user.id, coins=u['coins']-15000, **{f"job{slot}_data": json.dumps(jd)})
        await work_menu(cb)

# ==================== نمایندگی و اجاره خودروهای اسپرت ====================
@dp.callback_query(F.data == "sports_car_shop")
async def sports_car_shop(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    kb=InlineKeyboardBuilder()
    for key,cfg in SPORTS_CARS.items():
        price=int(await get_bot_setting(f"sports_price_{key}", str(cfg["price"])))
        kb.button(f"{cfg['name']} ({price:,})", callback_data=f"sports_buy_{key}")
    kb.button("🚗 خودروهای من", callback_data="sports_my_cars").button("🔙 بازگشت", callback_data="shop_menu").adjust(1)
    await safe_edit(cb,"🏎️ **نمایندگی خودروهای اسپرت**\n\nخودرو بخر، برای اجاره عرضه کن و از اجاره آن درآمد بگیر.",kb.as_markup())

@dp.callback_query(F.data.startswith("sports_buy_"))
async def sports_buy(cb):
    model=cb.data.replace("sports_buy_","")
    if model not in SPORTS_CARS: return await cb.answer("❌ مدل نامعتبر!",show_alert=True)
    u=await get_user(cb.from_user.id)
    price=int(await get_bot_setting(f"sports_price_{model}",str(SPORTS_CARS[model]["price"])))
    if u["coins"]<price: return await cb.answer("❌ سکه کافی ندارید!",show_alert=True)
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            exists = await conn.fetchval(
                "SELECT 1 FROM sports_cars WHERE owner_id=$1 AND model=$2", cb.from_user.id, model)
            if exists:
                return await cb.answer("❌ از این مدل فقط یکی می‌توانی داشته باشی!", show_alert=True)
            locked=await conn.fetchrow("SELECT coins FROM users WHERE user_id=$1 FOR UPDATE",cb.from_user.id)
            if not locked or locked["coins"]<price: return await cb.answer("❌ سکه کافی ندارید!",show_alert=True)
            await conn.execute("UPDATE users SET coins=coins-$1 WHERE user_id=$2",price,cb.from_user.id)
            await conn.execute("INSERT INTO sports_cars(owner_id,model,created_at) VALUES($1,$2,$3)",cb.from_user.id,model,time.time())
    await cb.answer("✅ خودرو خریداری شد!")
    await sports_my_cars(cb)

@dp.callback_query(F.data == "sports_my_cars")
async def sports_my_cars(cb):
    rows=await dba("SELECT * FROM sports_cars WHERE owner_id=$1 ORDER BY id",cb.from_user.id)
    kb=InlineKeyboardBuilder(); lines=["🏎️ **خودروهای اسپرت شما**"]
    now=time.time()
    if not rows: lines.append("\nهنوز خودروی اسپرتی ندارید.")
    for r in rows:
        cfg=SPORTS_CARS[r["model"]]
        state="در حال اجاره" if r["rent_until"]>now else ("آگهی‌شده" if r["listed"] else "آماده")
        lines.append(f"\n#{r['id']} {cfg['name']} | {state}")
        if not r["listed"] and r["rent_until"]<=now and r["cooldown_until"]<=now:
            kb.button(f"📢 عرضه اجاره #{r['id']}",callback_data=f"sports_list_{r['id']}")
        if r["rent_until"]<=now:
            kb.button(f"🏎️ رانندگی #{r['id']}",callback_data=f"sports_drive_{r['id']}")
        if r["listed"]: kb.button(f"❌ لغو آگهی #{r['id']}",callback_data=f"sports_unlist_{r['id']}")
    kb.button("🔎 بازار اجاره",callback_data="sports_rent_market").button("🔙 بازگشت",callback_data="shop_menu").adjust(1)
    await safe_edit(cb,"\n".join(lines),kb.as_markup())


@dp.callback_query(F.data.startswith("sports_drive_"))
async def sports_drive(cb):
    if await is_spam(cb.from_user.id):
        return await cb.answer("🚫", show_alert=True)
    try:
        car_id = int(cb.data.replace("sports_drive_", ""))
    except Exception:
        return await cb.answer("❌", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u:
        return await cb.answer("❌ ثبت‌نام کن", show_alert=True)
    now = time.time()
    car = await dbr("SELECT * FROM sports_cars WHERE id=$1 AND owner_id=$2", car_id, cb.from_user.id)
    if not car:
        return await cb.answer("❌ این خودرو مال تو نیست!", show_alert=True)
    if (car["rent_until"] or 0) > now:
        return await cb.answer("❌ خودرو در حال اجاره است!", show_alert=True)
    try:
        d = json.loads(u.get("extra") or "{}") or {}
    except Exception:
        d = {}
    key = f"drive_cd_{car_id}"
    last = float(d.get(key) or 0)
    if now - last < 2 * 3600:
        left = int((2 * 3600 - (now - last)) // 60)
        return await cb.answer(f"⏳ {left} دقیقه تا رانندگی بعدی", show_alert=True)
    d[key] = now
    energy = min(100, int(u.get("energy") or 0) + 15)
    happiness = min(100, int(u.get("happiness") or 0) + 12)
    await update_user(cb.from_user.id, energy=energy, happiness=happiness, extra=json.dumps(d, ensure_ascii=False))
    cfg = SPORTS_CARS.get(car["model"], {})
    await cb.answer("✅ رانندگی لذت‌بخش!", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button("🚗 خودروهای من", callback_data="sports_my_cars")
    kb.button("🔙 فروشگاه", callback_data="shop_menu").adjust(1)
    await safe_edit(cb, f"🏎️ رانندگی با {cfg.get('name', 'خودرو')}\n\n⚡ انرژی: {energy}/100 (+۱۵)\n😊 شادی: {happiness}/100 (+۱۲)\n⏳ کول‌داون: ۲ ساعت", kb.as_markup())

@dp.callback_query(F.data.startswith("sports_list_"))
async def sports_list(cb):
    car_id=int(cb.data.rsplit("_",1)[1])
    async with db_pool.acquire() as conn:
        row=await conn.fetchrow("SELECT * FROM sports_cars WHERE id=$1 AND owner_id=$2 FOR UPDATE",car_id,cb.from_user.id)
        if not row: return await cb.answer("❌ خودرو پیدا نشد!",show_alert=True)
        if row["rent_until"]>time.time() or row["cooldown_until"]>time.time(): return await cb.answer("⏳ خودرو هنوز آماده اجاره نیست.",show_alert=True)
        await conn.execute("UPDATE sports_cars SET listed=TRUE WHERE id=$1",car_id)
    await cb.answer("✅ برای اجاره عرضه شد.")
    await sports_my_cars(cb)

@dp.callback_query(F.data.startswith("sports_unlist_"))
async def sports_unlist(cb):
    car_id=int(cb.data.rsplit("_",1)[1])
    await dbx("UPDATE sports_cars SET listed=FALSE WHERE id=$1 AND owner_id=$2 AND renter_id IS NULL",car_id,cb.from_user.id)
    await cb.answer("آگهی لغو شد.")
    await sports_my_cars(cb)

@dp.callback_query(F.data == "sports_rent_market")
async def sports_rent_market(cb):
    rows=await dba("SELECT * FROM sports_cars WHERE listed=TRUE AND owner_id<>$1 AND (rent_until=0 OR rent_until<=$2) ORDER BY id LIMIT 30",cb.from_user.id,time.time())
    kb=InlineKeyboardBuilder(); lines=["🏁 **خودروهای قابل اجاره**"]
    if not rows: lines.append("\nفعلاً خودرویی عرضه نشده.")
    duration=int(await get_bot_setting("sports_rent_duration",str(SPORT_RENT_DURATION)))
    duration_hours=max(1, round(duration/3600, 1))
    for r in rows:
        cfg=SPORTS_CARS[r["model"]]
        fee=int(await get_bot_setting(f"sports_rent_{r['model']}", str(cfg["rent"])))
        lines.append(f"\n#{r['id']} {cfg['name']} — {fee:,} سکه / {duration_hours:g} ساعت")
        kb.button(f"اجاره #{r['id']} ({fee:,})",callback_data=f"sports_rent_{r['id']}")
    kb.button("🔄 بروزرسانی",callback_data="sports_rent_market").button("🔙 بازگشت",callback_data="sports_my_cars").adjust(1)
    await safe_edit(cb,"\n".join(lines),kb.as_markup())

@dp.callback_query(F.data.startswith("sports_rent_"))
async def sports_rent(cb):
    try: car_id=int(cb.data.rsplit("_",1)[1])
    except: return await cb.answer("❌ شناسه نامعتبر!",show_alert=True)
    now=time.time()
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            car=await conn.fetchrow("SELECT * FROM sports_cars WHERE id=$1 AND listed=TRUE FOR UPDATE",car_id)
            if not car or car["owner_id"]==cb.from_user.id or car["rent_until"]>now: return await cb.answer("❌ خودرو در دسترس نیست.",show_alert=True)
            fee=int(await get_bot_setting(f"sports_rent_{car['model']}", str(SPORTS_CARS[car["model"]]["rent"])))
            payer=await conn.fetchrow("SELECT coins FROM users WHERE user_id=$1 FOR UPDATE",cb.from_user.id)
            if not payer or payer["coins"]<fee: return await cb.answer(f"❌ به {fee:,} سکه نیاز دارید.",show_alert=True)
            duration=int(await get_bot_setting("sports_rent_duration",str(SPORT_RENT_DURATION)))
            cooldown=int(await get_bot_setting("sports_rent_cooldown",str(SPORT_RENT_COOLDOWN)))
            until=now+duration
            await conn.execute("UPDATE users SET coins=coins-$1 WHERE user_id=$2",fee,cb.from_user.id)
            await conn.execute("UPDATE users SET coins=coins+$1 WHERE user_id=$2",fee,car["owner_id"])
            await conn.execute("UPDATE sports_cars SET renter_id=$1,rent_until=$2,listed=FALSE,cooldown_until=$3 WHERE id=$4",cb.from_user.id,until,until+cooldown,car_id)
    await cb.answer("✅ اجاره انجام شد!")
    duration_hours=max(1, round(duration/3600, 1))
    await safe_edit(cb,f"🔑 **اجاره موفق**\nخودرو: {SPORTS_CARS[car['model']]['name']}\nمدت: {duration_hours:g} ساعت\nپرداخت: {fee:,} سکه\nپایان: {to_jalali_datetime(until)}",InlineKeyboardBuilder().button("🔙 بازار اجاره",callback_data="sports_rent_market").as_markup())

# ==================== دارایی‌ها ====================
@dp.callback_query(F.data == "assets_menu")
async def assets_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: props = json.loads(u.get('properties', '[]'))
    except: props = []
    text = "🏎 **دارایی‌های شما**\n\n💵 **وسایل نقلیه:**\n"
    has_any = False
    if u.get('has_car'):
        text += f"🚗 ماشین | سلامت: {u['vehicle_health']}% | بنزین: {u.get('gas',0) or 0}%\n"; has_any = True
    if u.get('has_motorcycle'):
        text += f"🛵 موتور | سلامت: {u.get('vehicle_health_motorcycle',100)}% | بنزین: {u.get('gas_motorcycle',0) or 0}%\n"; has_any = True
    if u.get('has_computer'):
        text += f"💻 کامپیوتر\n"; has_any = True
    if not has_any: text += "هیچ وسیله‌ای ندارید.\n"
    text += "\n🏠 **املاک:**\n"
    if props:
        cnt = {}
        for p in props: cnt[p] = cnt.get(p, 0) + 1
        for pid, c in cnt.items():
            info = PROPERTY_TYPES.get(pid, {})
            text += f"{info.get('name','?')} ×{c} (اجاره روزانه: {info.get('rent',0)*c} سکه)\n"
    else: text += "هیچ ملکی ندارید.\n"
    text += "\n🏪 **مغازه‌ها:**\n"
    shop = False
    for slot in ['1','2']:
        jd = json.loads(u.get(f'job{slot}_data', '{}'))
        if jd.get('shop_type') == 'shop':
            st = jd.get('sub_type', '?')
            text += f"✂️ مغازه آرایشگری ({'اجاره' if st=='rent' else 'مالکیت'})\n"; shop = True
    if not shop: text += "هیچ مغازه‌ای ندارید.\n"
    text += f"\n📈 سهام: {u.get('stocks', 0)} | 🏭 کارخانه سطح {u.get('factory_level', 0)}\n⛏️ ماینر سطح {u.get('miner', 1)}\n"
    d_ = ex_get(u); gad_ = d_.get("gad") or {}
    text += "\n📱 **وسایل شخصی:**\n"
    if gad_:
        for gk, last in gad_.items():
            g = GADGETS.get(gk)
            if g:
                rem = g["cd"] - (time.time() - float(last or 0))
                text += f"{g['name']} — {'✅ آماده' if rem <= 0 else '⏳ ' + _left_text(rem)}\n"
    else: text += "ندارید.\n"
    kb = InlineKeyboardBuilder().button("🏎️ خودروهای اسپرت من", callback_data="sports_my_cars")
    for gk in gad_:
        if gk in GADGETS: kb.button(f"استفاده {GADGETS[gk]['name']}", callback_data=f"gad_use_{gk}")
    if u.get('has_car'): kb.button("💸 فروش ماشین", callback_data="sell_car")
    if u.get('has_motorcycle'): kb.button("💸 فروش موتور", callback_data="sell_motorcycle")
    if u.get('has_computer'): kb.button("💸 فروش کامپیوتر", callback_data="sell_computer")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(2)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data.startswith("sell_"))
async def sell_vehicle(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    item = cb.data.split("_")[1]; u = await get_user(cb.from_user.id)
    if item == "car" and u.get('has_car'):
        sp = int(market_prices['car'] * ((u.get('vehicle_health',100) or 100)/100) * 0.6)
        await update_user(u['user_id'], has_car=False, coins=u['coins']+sp, vehicle_health=100, gas=0)
        await update_life_game(cb, f"💸 **فروش ماشین**\n{sp:,} سکه.")
    elif item == "motorcycle" and u.get('has_motorcycle'):
        sp = int(market_prices['motorcycle'] * ((u.get('vehicle_health_motorcycle',100) or 100)/100) * 0.6)
        await update_user(u['user_id'], has_motorcycle=False, coins=u['coins']+sp, vehicle_health_motorcycle=100, gas_motorcycle=0)
        await update_life_game(cb, f"💸 **فروش موتور**\n{sp:,} سکه.")
    elif item == "computer" and u.get('has_computer'):
        sp = int(market_prices['computer'] * 0.6)
        await update_user(u['user_id'], has_computer=False, coins=u['coins']+sp)
        await update_life_game(cb, f"💸 **فروش کامپیوتر**\n{sp:,} سکه.")
    else: await cb.answer("❌ این وسیله را ندارید!", show_alert=True)

# ==================== بانک / وام / انتقال ====================

async def apply_bank_interest(uid: int):
    """هر روز کامل ۱٪ سود روی موجودی بانک. در صورت خطا صفر برمی‌گرداند تا منوی بانک نشکند."""
    try:
        u = await get_user(uid)
        if not u:
            return 0, 0
        bank = int(u.get("bank") or 0)
        if bank <= 0:
            return 0, 0
        now = time.time()
        last = float(u.get("last_bank_interest") or 0)
        if last <= 0:
            try:
                await update_user(uid, last_bank_interest=now)
            except Exception:
                pass
            return 0, 0
        days = int((now - last) // 86400)
        if days < 1:
            return 0, max(0, int((86400 - ((now - last) % 86400)) // 3600))
        interest = int(bank * 0.01 * days)
        try:
            if interest > 0:
                await update_user(uid, bank=bank + interest, last_bank_interest=last + days * 86400)
            else:
                await update_user(uid, last_bank_interest=last + days * 86400)
        except Exception as e:
            # ستون last_bank_interest ممکن است نباشد
            print(f"apply_bank_interest update: {e}")
            return 0, 0
        return interest, days
    except Exception as e:
        print(f"apply_bank_interest: {e}")
        return 0, 0


@dp.callback_query(F.data == "life_bank_menu")
async def bank_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    try:
        if not await require_channel_member(cb, edit=True): return
        if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
        try:
            await bank_settle(cb.from_user.id)
        except Exception as e:
            print(f"bank settle err: {e}")
        u = await get_user(cb.from_user.id)
        if not u:
            return await cb.answer("❌ حساب پیدا نشد", show_alert=True)
        coins = int(u.get("coins") or 0)
        debt = int(u.get("debt") or 0)
        cs = f"{coins:,}" if coins >= 0 else f"⚠️ {coins:,}"
        text = bank_summary_text(u, cs)
        if debt > 0:
            text += f"\n💳 بدهی: {debt:,}"
        await safe_edit(cb, text, get_bank_keyboard(debt > 0))
    except Exception as e:
        print(f"bank_menu: {type(e).__name__}: {e}")
        try:
            await cb.answer("❌ خطا در باز کردن بانک — دوباره بزن", show_alert=True)
        except Exception:
            pass


@dp.callback_query(F.data == "loan_menu")
async def loan_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    await safe_edit(cb, f"🏛️ **وام**\n\n💳 وام فعلی: {u.get('loan_amount',0):,}\n⚠️ سود روزانه: ۱٪", get_loan_keyboard())

@dp.callback_query(F.data == "loan_take")
async def loan_take(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get("name") or u.get("name") == "temp": return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    if u.get("is_bankrupt"): return await cb.answer("📉 در وضعیت ورشکستگی هستید؛ ابتدا بدهی را تسویه کنید.", show_alert=True)
    if u.get('loan_amount', 0) > 0: return await cb.answer("❌ قبلاً وام گرفته‌اید!", show_alert=True)
    await update_user(u['user_id'], coins=u['coins']+500, loan_amount=500, loan_last_interest=time.time())
    await update_life_game(cb, "💵 **وام**\n۵۰۰ سکه واریز شد.")

@dp.callback_query(F.data == "loan_pay")
async def loan_pay(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get("name") or u.get("name") == "temp": return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    if u.get('loan_amount', 0) == 0: return await cb.answer("❌ وام فعالی ندارید!", show_alert=True)
    if u['coins'] < u['loan_amount']: return await cb.answer(f"❌ نیاز به {u['loan_amount']:,}!", show_alert=True)
    await update_user(u['user_id'], coins=u['coins']-u['loan_amount'], loan_amount=0)
    await update_life_game(cb, "✅ **تسویه وام**")

@dp.callback_query(F.data == "pay_debt")
async def pay_debt(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get("name") or u.get("name") == "temp": return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    if int(u.get('debt') or 0) <= 0: return await cb.answer("✅ بدهی فعالی ندارید.", show_alert=True)
    if u['coins'] >= u['debt']:
        await update_user(u['user_id'], coins=u['coins']-u['debt'], debt=0, prison_until=0)
        await update_life_game(cb, "✅ **آزادی!**\nبدهی پرداخت شد.")
    else: await cb.answer(f"❌ نیاز به {u['debt']:,}!", show_alert=True)

@dp.callback_query(F.data == "bank_deposit")
async def bank_deposit(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_deposit")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="life_bank_menu")
    await safe_edit(cb, "💰 **واریز**\nمقدار را بفرستید:", kb.as_markup())

@dp.callback_query(F.data == "bank_withdraw")
async def bank_withdraw(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_withdraw")
    await bank_settle(cb.from_user.id)
    _u = await get_user(cb.from_user.id); _d = ex_get(_u)
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="life_bank_menu")
    await safe_edit(cb, f"💸 **برداشت**\n💰 پول اصلی شما: {int(_u.get('bank') or 0):,}\n📈 سود شما: {int(_d.get('bank_acc', 0) or 0):,}\n"
                        f"🏛 قابل برداشت: {int(_u.get('bank') or 0) + int(_d.get('bank_acc', 0) or 0):,}\n\nمقدار را بفرستید:", kb.as_markup())

@dp.callback_query(F.data == "transfer_menu")
async def transfer_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get("is_bankrupt"): return await cb.answer("📉 در وضعیت ورشکستگی امکان انتقال سکه ندارید.", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_transfer_id")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="play_life")
    await safe_edit(cb, "💸 **انتقال**\nکی را می‌خواهی سکه بدهی؟" + TARGET_HINT, kb.as_markup())

# ==================== هک ====================
@dp.callback_query(F.data.startswith("hack_page_"))
async def hack_page(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    try: page = int(cb.data.replace("hack_page_", ""))
    except: page = 0
    await _show_hack_menu(cb, page)

@dp.callback_query(F.data == "hack_menu")
async def hack_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    await _show_hack_menu(cb, 0)

async def _show_hack_menu(cb, page=0):
    u = await get_user(cb.from_user.id)
    if u.get('health', 100) <= 0: return await cb.answer("🏥 بیمارستان!", show_alert=True)
    if u.get('prison_until', 0) > time.time(): return await cb.answer("🚔 زندان!", show_alert=True)
    if u.get('energy', 0) < 30: return await cb.answer("❌ انرژی کافی نیست! (نیاز: ۳۰)", show_alert=True)
    if not u.get('has_computer'): return await cb.answer("💻 کامپیوتر ندارید!", show_alert=True)
    try: c = json.loads(u.get('university_courses', '[]'))
    except: c = []
    if "programming" not in c: return await cb.answer("🎓 دوره برنامه‌نویسی!", show_alert=True)
    all_targets = await get_active_players_lean(exclude_uid=u['user_id'], min_coins=50)
    if not all_targets: return await cb.answer("❌ هدفی پیدا نشد!", show_alert=True)
    all_targets = sorted(all_targets, key=lambda x: x['coins'], reverse=True)
    per_page = 5
    total_pages = (len(all_targets) + per_page - 1) // per_page
    if page < 0 or page >= total_pages:
        return await cb.answer(f"❌ این صفحه وجود ندارد. تعداد صفحه: {total_pages}", show_alert=True)
    start = page * per_page
    shown = all_targets[start:start+per_page]
    text = f"🥷 **هک (صفحه {page+1} از {total_pages})**\n\nیک هدف انتخاب کنید:\n\n"
    kb = InlineKeyboardBuilder()
    for t in shown:
        text += f"👤 **{t['name']}** — 💰{t['coins']:,}\n"
        kb.button(f"🎯 {t['name']}", callback_data=f"hack_target_{t['user_id']}")
    kb.adjust(1)
    if total_pages > 1:
        if page > 0: kb.button("⬅️ قبلی", callback_data=f"hack_page_{page-1}")
        if page < total_pages - 1: kb.button("بعدی ➡️", callback_data=f"hack_page_{page+1}")
        kb.adjust(1, 1, 2)
    kb.button("🎲 رندوم", callback_data="hack_random")
    kb.button("🔍 با آیدی", callback_data="hack_by_id")
    kb.button("🎯 شکار", callback_data="bounty_menu")
    kb.button("🔙 بازگشت", callback_data="play_life")
    await safe_edit(cb, text, kb.as_markup())

async def perform_hack(ctx, u, t):
    if t['user_id'] == u['user_id']:
        if isinstance(ctx, Message): return await ctx.answer("❌ نمی‌توانید خودتان را هک کنید!")
        return await ctx.answer("❌ نمی‌توانید خودتان را هک کنید!", show_alert=True)
    if int(t.get('user_id') or 0) == int(ADMIN_ID):
        if isinstance(ctx, Message): return await ctx.answer("❌ این هدف قابل هک نیست!")
        return await ctx.answer("❌ این هدف قابل هک نیست!", show_alert=True)
    if not t.get('name') or t.get('name') == "temp" or t.get('is_banned'):
        if isinstance(ctx, Message): return await ctx.answer("❌ هدف معتبر نیست!")
        return await ctx.answer("❌ هدف معتبر نیست!", show_alert=True)
    if u.get('energy', 0) < 30:
        if isinstance(ctx, Message): return await ctx.answer("❌ انرژی کافی نیست! (نیاز: ۳۰)")
        return await ctx.answer("❌ انرژی کافی نیست! (نیاز: ۳۰)", show_alert=True)
    if t['coins'] < 50:
        if isinstance(ctx, Message): return await ctx.answer("❌ سکه هدف کمتر از ۵۰!")
        return await ctx.answer("❌ سکه هدف کمتر از ۵۰!", show_alert=True)
    await update_user(u['user_id'], energy=u['energy']-30)
    fw = t.get('firewall', 0); fw_t = (t.get('firewall_expire_time', 0) or 0) - time.time()
    ch = 0.5
    if fw_t > 0: ch *= (1 - fw/100)
    # سپر ضد هک حذف شد — فقط فایروال
    if time.time() < current_weather_expire:
        w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]); ch += w['hack_bonus']
    sk_ch, sk_loot = skill_hack_bonus(u)
    ch += sk_ch
    ch = luck_chance(u, max(0.05, min(0.92, ch)))
    extra = ""
    msg = ""
    if random.random() < ch:
        bonus = 0; refund = 0
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                trow = await conn.fetchrow("SELECT coins, extra FROM users WHERE user_id=$1 FOR UPDATE", t['user_id'])
                tc = int(trow['coins'] or 0) if trow else 0
                max_l = min(max(0, tc - 1), 300); min_l = min(100, max_l)
                loot = random.randint(min_l, max_l) if max_l >= min_l and max_l > 0 else 0
                _, sk_loot = skill_hack_bonus(u)
                loot = int(loot * sk_loot * luck_factor(u))
                loot = max(0, min(loot, max(0, tc)))   # ضرایب نباید قربانی را منفی کنند

                b = await conn.fetchrow("SELECT * FROM bounties WHERE target_id=$1 AND expire_time>$2 FOR UPDATE", t['user_id'], time.time())
                if b: bonus = int(b['amount'] or 0)
                await conn.execute("UPDATE users SET coins = coins - $1 WHERE user_id=$2", loot, t['user_id'])
                await conn.execute("UPDATE users SET coins = coins + $1, hack_count = COALESCE(hack_count,0) + 1 WHERE user_id=$2",
                                   loot + bonus, u['user_id'])
                if b: await conn.execute("DELETE FROM bounties WHERE target_id=$1", t['user_id'])
                try:
                    _tex = json.loads((trow['extra'] if trow else None) or "{}")
                except Exception:
                    _tex = {}
                if loot > 0 and float(_tex.get("ins_until", 0) or 0) > time.time():
                    refund = int(loot * INSURANCE_REFUND)
                    await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", refund, t['user_id'])
        if bonus:
            extra = f"\n🎯 جایزه شکار: +{bonus:,}"
            try: await bot.send_message(t['user_id'], f"🎯 جایزه شما توسط {u['name']} برداشته شد!")
            except: pass
        msg = f"💻 **هک موفق!**\n🎯 هدف: {t['name']}\n⚡ -۳۰ | 💰 {loot:,}{extra}"
        try: await bot.send_message(t['user_id'], f"🚨 **هک شدید!**\n{u['name']} مقدار {loot:,} دزدید." + (f"\n🛡 بیمه {refund:,} سکه ({int(INSURANCE_REFUND*100)}٪) برگرداند." if refund else ""))
        except: pass
        await track_mission(u['user_id'], "hack_count")
        await add_player_xp(u["user_id"], 25)
        if (u.get('hack_count', 0) or 0) + 1 >= 10: await give_achievement(u['user_id'], "hack_10")
        await add_wanted(u['user_id'], 1)
        card = await try_drop_card(u['user_id'], 0.03)
        if card: msg += f"\n🎴 کارت جدید: {RARITY_EMOJI[card['rarity']]} {card['emoji']} {card['name']}"
    else:
        loss = min(random.randint(50, 150), max(0, u['coins']))
        await update_user(u['user_id'], coins=max(0, u['coins']-loss))
        if await police_check(u['user_id'], POLICE_HACK_FAIL_CHANCE):
            msg = f"🚔 **پلیس دستگیرتان کرد!**\n⏰ ۱ ساعت زندان\n⚡ -۳۰ | 💸 {loss:,}"
        elif fw_t > 0: msg = f"🚔 **هک ناموفق!**\nفایروال جلوی شما را گرفت.\n⚡ -۳۰ | 💸 {loss:,}"
        else: msg = f"🚔 **هک ناموفق!**\nلو رفتید.\n⚡ -۳۰ | 💸 {loss:,}"
    if not msg.startswith("🚔 **پلیس") and not msg.startswith("🚔 **هک ناموفق"):
        if await try_wanted_arrest(u['user_id']): msg += "\n🚨 **پلیس به دلیل تحت تعقیب دستگیرتان کرد!**"
    await apply_depletion_effects(u['user_id'])
    if isinstance(ctx, Message):
        uu = await get_user(u['user_id'])
        await ctx.answer(msg, reply_markup=get_life_keyboard(uu))
    else:
        await update_life_game(ctx, msg)

@dp.callback_query(F.data.startswith("hack_target_"))
async def hack_target(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    try: tid = int(cb.data.replace("hack_target_", ""))
    except: return await cb.answer("❌ آیدی نامعتبر!", show_alert=True)
    u = await get_user(cb.from_user.id); t = await get_user(tid)
    if not t: return await cb.answer("❌ کاربر پیدا نشد!", show_alert=True)
    await perform_hack(cb, u, t)

@dp.callback_query(F.data == "hack_random")
async def hack_random(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    targets = await get_active_players_lean(exclude_uid=u['user_id'], min_coins=50)
    if not targets: return await cb.answer("❌ هدفی پیدا نشد!", show_alert=True)
    await perform_hack(cb, u, random.choice(targets))

@dp.callback_query(F.data == "hack_by_id")
async def hack_by_id(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_hack_target_id")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="hack_menu")
    await safe_edit(cb, "🔍 **هک**\nکی را هک کنم؟" + TARGET_HINT, kb.as_markup())

# ==================== بیمارستان / فعالیت‌ها ====================
@dp.callback_query(F.data == "life_hospital")
async def life_hospital(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await require_channel_member(cb, edit=True): return
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id); now = time.time()
    dep = (u.get('depressed_until', 0) or 0) > now
    unc = (u.get('unconscious_until', 0) or 0) > now
    if not unc and not dep and (u.get('health', 100) or 0) >= 100:
        return await cb.answer("✅ سالم هستید؛ نیازی به درمان نیست.", show_alert=True)
    c = random.randint(200, 500)
    if u['coins'] < c: return await cb.answer(f"❌ نیاز به {c:,} سکه!", show_alert=True)
    if unc:
        await update_user(u['user_id'], coins=u['coins']-c, health=100, energy=WAKE_UP_ENERGY, unconscious_until=0)
        await update_life_game(cb, f"🏥 **بیمارستان**\nاز بیهوشی بیدار شدید.\n⚡ +{WAKE_UP_ENERGY} | ❤️ ۱۰۰")
    elif dep:
        await update_user(u['user_id'], coins=u['coins']-c, happiness=50, depressed_until=0)
        await update_life_game(cb, f"🏥 **بیمارستان**\nافسردگی درمان شد.\n😊 +۵۰")
    else:
        await update_user(u['user_id'], coins=u['coins']-c, health=100, energy=min(100, u['energy']+20))
        await update_life_game(cb, f"🏥 **درمان**\n{c:,} سکه. (❤️ ۱۰۰)")

@dp.callback_query(F.data == "life_rest")
async def life_rest(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get('health', 100) <= 0: return await cb.answer("🏥 بیمارستان!", show_alert=True)
    if u.get('prison_until', 0) > time.time(): return await cb.answer("🚔 زندان!", show_alert=True)
    inc, rem = await is_incapacitated(cb.from_user.id)
    if inc: return await cb.answer("😵 بیهوش/افسرده!", show_alert=True)
    now = time.time()
    if now < (u.get('last_rest_time', 0) or 0) + 3600:
        return await cb.answer(f"⏳ {int(((u.get('last_rest_time',0)+3600)-now)//60)} دقیقه دیگر!", show_alert=True)
    await update_user(u['user_id'], energy=min(100, u['energy']+40), health=min(100, u['health']+5), last_rest_time=now)
    await update_life_game(cb, "🛌 **استراحت**\n⚡ +۴۰ | ❤️ +۵")

@dp.callback_query(F.data == "life_sport")
async def life_sport(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get('health', 100) <= 0: return await cb.answer("🏥 بیمارستان!", show_alert=True)
    if u.get('prison_until', 0) > time.time(): return await cb.answer("🚔 زندان!", show_alert=True)
    inc, rem = await is_incapacitated(cb.from_user.id)
    if inc: return await cb.answer("😵 بیهوش/افسرده!", show_alert=True)
    now = time.time()
    if now < (u.get('last_sport_time', 0) or 0) + 7200:
        return await cb.answer(f"⏳ {int(((u.get('last_sport_time',0)+7200)-now)//60)} دقیقه دیگر!", show_alert=True)
    if u['energy'] < 20: return await cb.answer("❌ انرژی کافی نیست! (نیاز: ۲۰)", show_alert=True)
    try: d = json.loads(u.get('university_courses', '[]'))
    except: d = []
    hb = 30 if "fitness" in d else 15; hpb = 20 if "fitness" in d else 10
    await update_user(u['user_id'], energy=u['energy']-20, health=min(100, u['health']+hb), happiness=min(100, u['happiness']+hpb), last_sport_time=now)
    await track_mission(cb.from_user.id, "sport_count")
    await apply_depletion_effects(cb.from_user.id)
    await update_life_game(cb, f"🏋️ **ورزش**\n⚡ -۲۰ | ❤️ +{hb} | 😊 +{hpb}")

@dp.callback_query(F.data == "life_fun")
async def life_fun(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get('health', 100) <= 0: return await cb.answer("🏥 بیمارستان!", show_alert=True)
    if u.get('prison_until', 0) > time.time(): return await cb.answer("🚔 زندان!", show_alert=True)
    inc, rem = await is_incapacitated(cb.from_user.id)
    if inc: return await cb.answer("😵 بیهوش/افسرده!", show_alert=True)
    now = time.time()
    if u['coins'] < 50: return await cb.answer("❌ نیاز به ۵۰ سکه!", show_alert=True)
    if now < (u.get('last_fun_time', 0) or 0) + 3600:
        return await cb.answer(f"⏳ {int(((u.get('last_fun_time',0)+3600)-now)//60)} دقیقه دیگر!", show_alert=True)
    await update_user(u['user_id'], coins=u['coins']-50, energy=max(0, u['energy']-5), happiness=min(100, u['happiness']+25), last_fun_time=now)
    await track_mission(cb.from_user.id, "fun_count")
    await apply_depletion_effects(cb.from_user.id)
    await update_life_game(cb, "🎬 **تفریح**\n💸 -۵۰ | ⚡ -۵ | 😊 +۲۵")

@dp.callback_query(F.data == "life_daily")
async def life_daily(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id); now = time.time()
    last = u.get('last_daily_time', 0) or 0; st = u.get('streak', 0) or 0
    if last > 0 and now - last < 86400: return await cb.answer(f"⏳ {int((86400-(now-last))//3600)} ساعت دیگر!", show_alert=True)
    if last > 0 and now - last > 172800: st = 0
    _safe_bg(send_temporary_sticker(cb.from_user.id, DAILY_GIFT_STICKER, 5))
    st += 1; r = min(100*st, 2000)
    mx = max(int(u.get('max_streak', 0) or 0), st)
    streak_bonus = 5000 if st % 7 == 0 else 0      # هر ۷ روز زنجیره‌ی پیوسته ۵۰۰۰ سکه
    await update_user(u['user_id'], coins=u['coins']+r+streak_bonus, streak=st, max_streak=mx, last_daily_time=now)
    await track_mission(cb.from_user.id, "daily_count")
    if st >= 10: await give_achievement(cb.from_user.id, "streak_10")
    if st >= 30: await give_achievement(cb.from_user.id, "daily_30")
    card = await try_drop_card(cb.from_user.id, 0.03)
    ex = f"\n🎴 کارت جدید: {RARITY_EMOJI[card['rarity']]} {card['emoji']} {card['name']}" if card else ""
    sb = f"\n🎉 **جایزه‌ی ۷ روز زنجیره: +{streak_bonus:,} سکه!**" if streak_bonus else ""
    await update_life_game(cb, f"🎁 **جایزه روزانه**\n🔥 زنجیره: {st} | 🏅 رکورد: {mx}\n💰 +{r:,}{sb}{ex}")

# ==================== فروشگاه ====================
@dp.callback_query(F.data == "shop_menu")
async def shop_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button(f"🛵 موتور ({market_prices['motorcycle']:,})", callback_data="buy_motorcycle")
    kb.button(f"🚗 ماشین ({market_prices['car']:,})", callback_data="buy_car")
    kb.button(f"💻 کامپیوتر ({market_prices['computer']:,})", callback_data="buy_computer")
    kb.button(f"⛽ بنزین ({market_prices['gas_per_percent']:,}/۱٪)", callback_data="shop_gas_menu")
    kb.button("🏎️ ماشین‌های اسپرت", callback_data="sports_car_shop")
    kb.button("🛡️ فایروال", callback_data="shop_firewall").button("🛒 آیتم‌ها", callback_data="items_shop")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, "🎒 **فروشگاه**", kb.as_markup())

@dp.callback_query(F.data.startswith("buy_"))
async def buy_item(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get('prison_until', 0) > time.time(): return await cb.answer("🚔 زندان!", show_alert=True)
    if u.get("is_bankrupt"): return await cb.answer("📉 در وضعیت ورشکستگی خرید وسیله نقلیه غیرفعال است.", show_alert=True)
    a = cb.data
    if a == "buy_motorcycle":
        if u.get("has_motorcycle"): return await cb.answer("❌ قبلاً موتور داری! بیشتر از یکی نمی‌شود.", show_alert=True)
        if u['coins'] < market_prices['motorcycle']: return await cb.answer("❌ سکه کافی ندارید!", show_alert=True)
        await update_user(u['user_id'], coins=u['coins']-market_prices['motorcycle'], has_motorcycle=True, vehicle_health_motorcycle=100)
        await track_mission(cb.from_user.id, "shop_count"); await update_life_game(cb, "🛵 **خرید موفق!**\nموتور خریدید.")
    elif a == "buy_car":
        if u.get("has_car"): return await cb.answer("❌ قبلاً ماشین داری! بیشتر از یکی نمی‌شود.", show_alert=True)
        if u['coins'] < market_prices['car']: return await cb.answer("❌ سکه کافی ندارید!", show_alert=True)
        await update_user(u['user_id'], coins=u['coins']-market_prices['car'], has_car=True, vehicle_health=100)
        await track_mission(cb.from_user.id, "shop_count"); await give_achievement(cb.from_user.id, "car_owner")
        await update_life_game(cb, "🚗 **خرید موفق!**\nماشین خریدید.")
    elif a == "buy_computer":
        if u.get("has_computer"): return await cb.answer("❌ قبلاً کامپیوتر داری! بیشتر از یکی نمی‌شود.", show_alert=True)
        if u['coins'] < market_prices['computer']: return await cb.answer("❌ سکه کافی ندارید!", show_alert=True)
        await update_user(u['user_id'], coins=u['coins']-market_prices['computer'], has_computer=True)
        await track_mission(cb.from_user.id, "shop_count"); await update_life_game(cb, "💻 **خرید موفق!**\nکامپیوتر خریدید.")

@dp.callback_query(F.data == "shop_gas_menu")
async def shop_gas_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    hm = u.get('has_motorcycle'); hc = u.get('has_car')
    if not (hm or hc): return await cb.answer("❌ وسیله‌ای ندارید!", show_alert=True)
    if hm and hc:
        kb = InlineKeyboardBuilder()
        kb.button(f"🛵 موتور ({u.get('gas_motorcycle',0) or 0}%)", callback_data="gas_vehicle_motorcycle")
        kb.button(f"🚗 ماشین ({u.get('gas',0) or 0}%)", callback_data="gas_vehicle_car")
        kb.button("🔙 بازگشت", callback_data="shop_menu").adjust(1)
        await safe_edit(cb, "⛽ **سوخت‌گیری**\nکدام وسیله؟", kb.as_markup())
    elif hm: await show_gas_amount(cb, "motorcycle")
    else: await show_gas_amount(cb, "car")

@dp.callback_query(F.data.startswith("gas_vehicle_"))
async def gas_vehicle_select(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    await show_gas_amount(cb, cb.data.replace("gas_vehicle_", ""))

async def show_gas_amount(cb, veh):
    u = await get_user(cb.from_user.id)
    gc = "gas" if veh == "car" else "gas_motorcycle"; em = "🚗" if veh == "car" else "🛵"
    cur = u.get(gc, 0) or 0
    if cur >= 100: return await cb.answer("⛽ باک پر است!", show_alert=True)
    need = 100 - cur
    await update_user(cb.from_user.id, state=f"awaiting_gas_{veh}")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="shop_menu")
    await safe_edit(cb, f"{em} **سوخت‌گیری**\nظرفیت: {need}٪\nقیمت هر ۱٪: {market_prices['gas_per_percent']:,}\n\nمقدار را بفرستید:", kb.as_markup())

@dp.callback_query(F.data == "shop_firewall")
async def shop_firewall(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    fw_t = (u.get('firewall_expire_time', 0) or 0) - time.time()
    if fw_t <= 0 and (u.get('firewall', 0) > 0):
        await update_user(cb.from_user.id, firewall=0, firewall_expire_time=0); u = await get_user(cb.from_user.id)
    if fw_t > 0: return await cb.answer(f"🛡️ فایروال {u['firewall']}٪ فعال!", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button("🛡️ 40٪ - 1000", callback_data="firewall_40").button("🛡️ 60٪ - 2500", callback_data="firewall_60")
    kb.button("🛡️ 80٪ - 5000", callback_data="firewall_80").button("🔙 بازگشت", callback_data="shop_menu").adjust(1)
    await safe_edit(cb, "🛡️ **فایروال**\nبا خرید، شانس هک شدن کاهش می‌یابد.", kb.as_markup())

@dp.callback_query(F.data.startswith("firewall_"))
async def buy_firewall(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); p = int(cb.data.split("_")[-1]); pr = {40:1000, 60:2500, 80:5000}
    if u['coins'] < pr[p]: return await cb.answer(f"❌ نیاز به {pr[p]:,}!", show_alert=True)
    await update_user(u['user_id'], coins=u['coins']-pr[p], firewall=p, firewall_expire_time=time.time()+86400)
    await update_life_game(cb, f"🛡️ **فایروال {p}٪ فعال!** (۲۴h)")

# ==================== لیدر بورد ====================
@dp.callback_query(F.data == "leaderboard")
async def leaderboard(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    await safe_edit(cb, "🏆 **لیدر بورد**\nدسته را انتخاب کنید:", get_leaderboard_keyboard())

@dp.callback_query(F.data.startswith("lb_page_") | F.data.startswith("lb_rich") |
                   F.data.startswith("lb_streak") | F.data.startswith("lb_invite") | F.data.startswith("lb_hack") |
                   F.data.startswith("lb_best") | F.data.startswith("lb_pet") | F.data.startswith("lb_work"))
async def lb_handler(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    parts = cb.data.split("_")
    if parts[1] == "page":
        if len(parts) < 4: return await cb.answer("❌ نامعتبر!", show_alert=True)
        category = parts[2]
        try: page = int(convert(parts[3], target=NumeralSystem.ENGLISH))
        except Exception: return await cb.answer("❌ شماره صفحه معتبر نیست.", show_alert=True)
    else:
        category = parts[1]; page = 0
    if category == "hack":  # دکمه‌های قدیمی نیز به جدول دعوت موفق هدایت شوند
        category = "invite"
    us = [u for u in await get_all_users() if not u.get('is_banned') and u.get('name') != 'temp' and u.get('name')]
    if not us: return await cb.answer("❌ کاربری نیست!", show_alert=True)
    if category == "rich":
        # فقط کیف پول اصلی؛ موجودی بانک در رتبه‌بندی حساب نمی‌شود
        su = sorted(us, key=lambda x: x.get('coins', 0) or 0, reverse=True); title = "💰 ثروتمندترین‌ها (کیف پول)"
        v = lambda d: f"💰 {d.get('coins', 0):,}"
    elif category == "streak":
        su = sorted(us, key=lambda x: x.get('streak',0) or 0, reverse=True); title = "🔥 زنجیره‌ی فعلی"
        v = lambda d: f"🔥 {d.get('streak',0)} (رکورد: {max(d.get('max_streak',0) or 0, d.get('streak',0) or 0)})"
    elif category == "best":
        su = sorted(us, key=lambda x: max(x.get('max_streak', 0) or 0, x.get('streak', 0) or 0), reverse=True); title = "🏅 بیشترین رکورد زنجیره"
        v = lambda d: f"🏅 {max(d.get('max_streak', 0) or 0, d.get('streak', 0) or 0)} روز (فعلی: {d.get('streak', 0) or 0})"
    elif category == "pet":
        su = sorted(us, key=lambda x: x.get('pet_feed_count', 0) or 0, reverse=True); title = "🐾 حیوان‌دوست‌ترین‌ها"
        v = lambda d: f"🐾 {d.get('pet_feed_count', 0) or 0} بار غذا دادن"
    elif category == "hacker":
        su = sorted(us, key=lambda x: x.get('hack_count', 0) or 0, reverse=True); title = "🥷 هکرهای برتر"
        v = lambda d: f"🥷 {d.get('hack_count', 0) or 0} هک"
    elif category == "work":
        su = sorted(us, key=lambda x: x.get('work_count', 0) or 0, reverse=True); title = "💼 کارگرهای برتر"
        v = lambda d: f"💼 {d.get('work_count', 0) or 0} کار"
    elif category == "invite":
        invite_rows = await dba("SELECT inviter_id, COUNT(*) AS successful FROM invites WHERE status='active' GROUP BY inviter_id")
        invite_counts = {r["inviter_id"]: int(r["successful"]) for r in invite_rows}
        su = sorted(us, key=lambda x: invite_counts.get(x["user_id"], 0), reverse=True)
        title = "🎁 بیشترین دعوت موفق"
        v = lambda d: f"🎁 {invite_counts.get(d['user_id'], 0)} دعوت موفق"
    else: return await cb.answer("❌ نامعتبر!", show_alert=True)
    per_page = 10; total = len(su); total_pages = (total + per_page - 1) // per_page
    page = max(0, min(page, total_pages - 1))
    start = page * per_page; shown = su[start:start+per_page]
    text = f"🏆 **{title}** (صفحه {page+1} از {total_pages})\n\n"
    for i, u in enumerate(shown):
        rank = start + i + 1
        m = "🥇" if rank==1 else "🥈" if rank==2 else "🥉" if rank==3 else "🎖"
        ts = f" «{u['title']}»" if u.get('title') else ""
        marker = " 👈" if u['user_id'] == cb.from_user.id else ""
        text += f"{m} {rank}. {u['name']}{ts} (`{u['user_id']}`){marker}\n   {v(u)}\n\n"
    user_rank = -1
    for i, u in enumerate(su):
        if u['user_id'] == cb.from_user.id: user_rank = i + 1; break
    user_page = (user_rank - 1) // per_page + 1 if user_rank > 0 else 0
    if user_rank > 0 and (user_rank <= start or user_rank > start + per_page):
        u = su[user_rank-1]; ts = f" «{u['title']}»" if u.get('title') else ""
        text += f"\n📌 **رتبه شما:** {user_rank} (صفحه {user_page})\n👤 {u['name']}{ts} (`{u['user_id']}`)\n   {v(u)}\n"
    elif user_rank > 0:
        text += f"\n📌 **رتبه شما:** {user_rank} (صفحه {user_page})\n"
    kb = InlineKeyboardBuilder()
    if page > 0: kb.button("⬅️ قبلی", callback_data=f"lb_page_{category}_{page-1}")
    if page < total_pages - 1: kb.button("بعدی ➡️", callback_data=f"lb_page_{category}_{page+1}")
    kb.button("🔍 برو به صفحه", callback_data=f"lb_goto_{category}")
    kb.button("🔙 بازگشت", callback_data="leaderboard")
    kb.adjust(2, 1, 1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data.startswith("lb_goto_"))
async def lb_goto(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    category = cb.data.replace("lb_goto_", "")
    awaiting_page_input[cb.from_user.id] = category
    await update_user(cb.from_user.id, state="awaiting_lb_page")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data=f"lb_page_{category}_0")
    await safe_edit(cb, "🔍 **برو به صفحه**\n\nشماره صفحه (۱ تا ۱۰۰۰۰۰):", kb.as_markup())

# ==================== ماینر / بورس ====================
@dp.callback_query(F.data == "miner_menu")
async def miner_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id); lv = u.get('miner', 1) or 1; cost = lv*100
    now = time.time(); last = u.get('last_miner_collect', 0) or 0; can = now - last >= 21600
    text = f"⛏️ **ماینر**\n\n📊 سطح: {lv}\n💰 درآمد هر ۶ ساعت: {lv*10} سکه"
    if not can: text += f"\n⏳ {int((21600-(now-last))//60)} دقیقه"
    kb = InlineKeyboardBuilder()
    if can: kb.button("💰 دریافت درآمد", callback_data="miner_collect")
    kb.button(f"⬆️ ارتقا ({cost} سکه)", callback_data="miner_upgrade").button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "miner_collect")
async def miner_collect(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); now = time.time()
    if now - (u.get('last_miner_collect', 0) or 0) < 21600: return await cb.answer("⏳ زمان فرا نرسیده!", show_alert=True)
    inc = (u.get('miner', 1) or 1) * 10
    await update_user(u['user_id'], coins=u['coins']+inc, last_miner_collect=now)
    await update_life_game(cb, f"⛏️ **درآمد ماینر**\n💰 {inc:,}")

@dp.callback_query(F.data == "miner_upgrade")
async def miner_upgrade(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); lv = u.get('miner', 1) or 1; c = lv*100
    if u['coins'] < c: return await cb.answer(f"❌ نیاز به {c:,}!", show_alert=True)
    await update_user(u['user_id'], coins=u['coins']-c, miner=lv+1)
    if lv+1 >= 5: await give_achievement(u['user_id'], "miner_5")
    await update_life_game(cb, f"⬆️ **ارتقا ماینر**\nسطح {lv+1}")

@dp.callback_query(F.data == "stock_menu")
async def stock_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    price = market_prices['stock_price']
    max_buy = (u['coins'] // price) if price > 0 else 0
    kb = InlineKeyboardBuilder()
    kb.button("🛒 خرید سهم", callback_data="stock_buy_ask")
    kb.button("🔄 بروزرسانی", callback_data="stock_menu")
    kb.button("💸 فروش ۱", callback_data="stock_sell_1").button("💸 فروش ۱۰", callback_data="stock_sell_10")
    kb.button("💸 فروش ۵۰", callback_data="stock_sell_50").button("💸 فروش ۱۰۰", callback_data="stock_sell_100")
    kb.button("💸 فروش همه", callback_data="stock_sell")
    kb.button("✏️ فروش دلخواه", callback_data="stock_sell_ask")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1, 1, 2, 2, 1, 1, 1)
    remaining = max(0, int(stock_price_next_update_at - time.time()))
    await safe_edit(cb, (
        f"📈 *بورس*\n\n"
        f"💹 قیمت هر سهم: {price:,}\n"
        f"📊 سهام شما: {u.get('stocks', 0)}\n"
        f"💰 موجودی: {u['coins']:,}\n"
        f"🛒 حداکثر قابل خرید الان: {max_buy:,}\n"
        f"🔄 تغییر بعدی قیمت: حدود {remaining//60} دقیقه دیگر\n"
        f"📉 قیمت هر ۳۰ دقیقه به‌صورت پویا تغییر می‌کند."
    ), kb.as_markup())

@dp.callback_query(F.data == "stock_buy_ask")
async def stock_buy_ask(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get("is_bankrupt"): return await cb.answer("📉 در وضعیت ورشکستگی هستید؛ خرید سهم تا تسویه بدهی غیرفعال است.", show_alert=True)
    price = market_prices['stock_price']
    max_buy = (u['coins'] // price) if price > 0 else 0
    if max_buy < 1: return await cb.answer("❌ سکه کافی برای حتی ۱ سهم ندارید!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_stock_qty")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="stock_menu")
    await safe_edit(cb, (
        f"🛒 *خرید سهم*\n\n"
        f"💹 قیمت هر سهم: {price:,}\n"
        f"💰 موجودی: {u['coins']:,}\n"
        f"📊 حداکثر: {max_buy:,} سهم\n\n"
        f"چند سهم می‌خواهید بخرید؟ (عدد بفرستید)"
    ), kb.as_markup())

@dp.callback_query(F.data == "stock_sell")
async def stock_sell(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u.get('stocks'): return await cb.answer("❌ سهمی ندارید!", show_alert=True)
    tot = u['stocks'] * market_prices['stock_price']
    await update_user(u['user_id'], coins=u['coins']+tot, stocks=0)
    await update_life_game(cb, f"💸 *فروش سهام*\nبه {tot:,} سکه فروختید.")

@dp.callback_query(F.data.startswith("stock_sell_"))
async def stock_sell_partial(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    data = cb.data.replace("stock_sell_", "")
    u = await get_user(cb.from_user.id)
    have = int(u.get("stocks") or 0)
    if have < 1:
        return await cb.answer("❌ سهمی ندارید!", show_alert=True)
    if data == "ask":
        await update_user(cb.from_user.id, state="awaiting_stock_sell_qty")
        kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="stock_menu")
        return await safe_edit(cb, f"✏️ *فروش دلخواه*\nسهام شما: {have:,}\nچند سهم بفروشم؟", kb.as_markup())
    try:
        qty = int(data)
    except Exception:
        return await cb.answer("❌", show_alert=True)
    if qty < 1:
        return await cb.answer("❌", show_alert=True)
    qty = min(qty, have)
    price = int(market_prices.get("stock_price") or 500)
    gain = qty * price
    await update_user(u["user_id"], coins=u["coins"] + gain, stocks=have - qty)
    await update_life_game(cb, f"💸 *فروش {qty:,} سهم*\n+{gain:,} سکه")

# ==================== کازینو ====================
@dp.callback_query(F.data == "bankruptcy_menu")
async def bankruptcy_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get("name") or u.get("name") == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    debt = max(0, int(u.get("debt", 0) or 0)) + max(0, int(u.get("loan_amount", 0) or 0))
    available = max(0, int(u.get("coins", 0) or 0)) + max(0, int(u.get("bank", 0) or 0))
    status = "📉 **ورشکسته**" if u.get("is_bankrupt") else "✅ **وضعیت عادی**"
    text = (f"📉 **وضعیت بدهی و ورشکستگی**\n\n{status}\n"
            f"💳 کل بدهی: {debt:,} سکه\n💰 موجودی کیف پول و بانک: {available:,} سکه\n\n"
            "🧾 **مالیات ثروت هفتگی:**\n"
            "• تا ۵۰۰ هزار سکه: معاف\n"
            "• از ۵۰۰ هزار تا ۱ میلیون: ۵٪ مازاد\n"
            "• از ۱ تا ۲ میلیون: ۷٪ مازاد این پله + مالیات پله قبل\n"
            "• بالای ۲ میلیون: ۱۰٪ مازاد این پله + مالیات پله‌های قبل")
    kb = InlineKeyboardBuilder()
    if debt > 0 and available >= debt:
        text += "\n✅ موجودی شما برای تسویه کامل کافی است."
        kb.button("💸 تسویه کامل بدهی", callback_data="bankruptcy_pay")
    elif debt > 0:
        text += f"\n⛔ برای تسویه، {debt-available:,} سکه دیگر نیاز دارید. با کار کردن می‌توانید بدهی را جبران کنید."
    else:
        text += "\n🎉 بدهی فعالی ندارید."
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())


@dp.callback_query(F.data == "bankruptcy_pay")
async def bankruptcy_pay(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            u = await conn.fetchrow("SELECT coins, bank, debt, loan_amount FROM users WHERE user_id=$1 FOR UPDATE", cb.from_user.id)
            if not u: return await cb.answer("❌ حساب پیدا نشد.", show_alert=True)
            debt = max(0, int(u["debt"] or 0)) + max(0, int(u["loan_amount"] or 0))
            coins = max(0, int(u["coins"] or 0)); bank = max(0, int(u["bank"] or 0))
            if debt <= 0:
                await conn.execute("UPDATE users SET is_bankrupt=FALSE, bankruptcy_started_at=0 WHERE user_id=$1", cb.from_user.id)
                return await cb.answer("✅ بدهی فعالی ندارید.", show_alert=True)
            if coins + bank < debt:
                return await cb.answer(f"❌ هنوز {debt-coins-bank:,} سکه کم دارید.", show_alert=True)
            coin_part = min(coins, debt)
            bank_part = debt - coin_part
            await conn.execute("UPDATE users SET coins=coins-$1, bank=bank-$2, debt=0, loan_amount=0, is_bankrupt=FALSE, bankruptcy_started_at=0, prison_until=0 WHERE user_id=$3",
                               coin_part, bank_part, cb.from_user.id)
    await safe_edit(cb, f"✅ **تسویه کامل انجام شد!**\n\n💸 پرداختی: {debt:,} سکه\n🎉 وضعیت ورشکستگی شما پایان یافت.",
                    InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="play_life").as_markup())


@dp.callback_query(F.data == "casino_menu")
async def casino_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id); now = time.time()
    lb = u.get('last_bot_game_time', 0) or 0; can = now - lb >= 900
    st = "✅ آماده" if can else f"⏳ {int((900-(now-lb))//60)+1} دقیقه"
    text = f"🎲 **کازینو**\n\n🤖 **با ربات:**\n💵 شرط: ۵۰ سکه\n⏰ وضعیت: {st}\n\n📌 گروه: `/newgame 500`\n\n💰 موجودی: {u['coins']:,}"
    kb = InlineKeyboardBuilder()
    kb.button("🤖 با ربات (۵۰)", callback_data="casino_with_bot").button("🆕 ساخت بازی", callback_data="casino_create")
    kb.button("👤 بازی‌های در انتظار", callback_data="casino_with_human").button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "casino_with_bot")
async def casino_with_bot(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get('name') or u.get('name') == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    now = time.time(); last = u.get('last_bot_game_time', 0) or 0
    if now - last < 900: return await cb.answer("⏳ کمی صبر کنید!", show_alert=True)
    if u['coins'] < 50: return await cb.answer("❌ نیاز به ۵۰ سکه!", show_alert=True)
    win = True if cb.from_user.id == ADMIN_ID else random.choice([True, False])
    if win:
        await update_user(cb.from_user.id, coins=u['coins']+50, last_bot_game_time=now); r = "🎉 **برنده!**\n💰 +۵۰"
    else:
        await update_user(cb.from_user.id, coins=u['coins']-50, last_bot_game_time=now); r = "😢 **باخت!**\n💸 -۵۰"
    uu = await get_user(cb.from_user.id)
    await update_life_game(cb, f"{r}\n💰 جدید: {uu['coins']:,}")

@dp.callback_query(F.data == "casino_create")
async def casino_create(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get('name') or u.get('name') == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    if u['coins'] < 10: return await cb.answer("❌ حداقل ۱۰ سکه!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_game_amount")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="casino_menu")
    await safe_edit(cb, f"🆕 **ساخت بازی**\n\n💰 موجودی: {u['coins']:,}\n\nمبلغ شرط (حداقل ۱۰):", kb.as_markup())

@dp.callback_query(F.data == "casino_with_human")
async def casino_with_human(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if not u or not u.get('name') or u.get('name') == "temp":
        return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    gs = await dba(
            "SELECT g.*, u.name as cn FROM games g JOIN users u ON u.user_id=g.creator_id "
            "WHERE g.status='waiting' AND g.creator_id != $1 AND g.amount <= $2 "
            "ORDER BY g.created_at DESC LIMIT 15",
            cb.from_user.id, u['coins']
        )
    if not gs:
        kb = InlineKeyboardBuilder().button("🆕 ساخت بازی", callback_data="casino_create").button("🔙 بازگشت", callback_data="casino_menu").adjust(1)
        return await safe_edit(cb, "❌ بازی در انتظاری نیست!", kb.as_markup())
    text = f"👤 *بازی‌های در انتظار*\n\n💰 موجودی: {u['coins']:,}\n\n"; kb = InlineKeyboardBuilder()
    for g in gs:
        src = "👥 گروه" if g.get('is_group') else "🤖 ربات"
        text += f"🎲 *{g['cn']}* — شرط: {g['amount']:,} ({src})\n"
        kb.button(f"قبول {g['cn']} ({g['amount']:,})", callback_data=f"accept_game_{g['code']}")
    kb.button("🔙 بازگشت", callback_data="casino_menu").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data.startswith("accept_game_"))
async def accept_game_cb(cb):
    try:
        if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
        code = cb.data[12:]
        u = await get_user(cb.from_user.id)
        if not u or not u.get('name') or u.get('name') == "temp": return await cb.answer("❌ ابتدا ثبت‌نام!", show_alert=True)
        r, err = await resolve_game(code, cb.from_user.id)
        if err: return await cb.answer(f"❌ {err}", show_alert=True)
        wn = r['creator_name'] if r['winner_id'] == r['creator_id'] else r['opponent_name']
        ln = r['opponent_name'] if r['winner_id'] == r['creator_id'] else r['creator_name']
        wid = r['winner_id']; lid = r['opponent_id'] if r['winner_id'] == r['creator_id'] else r['creator_id']
        result_text = f"🎉 **نتیجه بازی!**\n\n🎲 شرط: {r['amount']:,}\n🥇 **برنده: {wn}**\n💰 جایزه: {r['total_pot']:,}\n😢 بازنده: {ln}"
        await safe_edit(cb, result_text)
        try: await bot.send_message(wid, f"🎉 برنده شدید! +{r['total_pot']:,} سکه")
        except: pass
        try: await bot.send_message(lid, f"😢 باختید! -{r['amount']:,} سکه")
        except: pass
    except Exception as e:
        print(f"[GAME] {e}")
        try: await cb.answer(f"❌ خطا: {e}", show_alert=True)
        except: pass

# ==================== املاک / کد هدیه ====================
PROPERTY_SELL_RATE = 0.5  # ۵۰٪ قیمت خرید هنگام فروش

@dp.callback_query(F.data == "property_menu")
async def property_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await require_channel_member(cb, edit=True): return
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: props = json.loads(u.get('properties', '[]'))
    except: props = []
    kb = InlineKeyboardBuilder()
    for pid, info in PROPERTY_TYPES.items():
        kb.button(f"{info['name']} ({info['price']:,})", callback_data=f"prop_buy_{pid}")
    kb.button("🏠 املاک من", callback_data="my_properties")
    kb.button("💸 دریافت اجاره", callback_data="collect_rent").button("🔙 بازگشت", callback_data="play_life")
    kb.adjust(1, 1, 1, 2, 1)
    daily = sum([PROPERTY_TYPES.get(p, {}).get('rent', 0) for p in props])
    tax_rate = float(await get_bot_setting("property_tax_rate", "1.0"))
    next_tax = u.get("next_property_tax_at", 0) or (time.time()+604800)
    tax_date = to_jalali_datetime(next_tax)
    await safe_edit(cb, f"🏠 **املاک**\n\n🏘 تعداد: {len(props)}\n💵 درآمد روزانه: {daily:,}\n🧾 مالیات دوره‌ای: {tax_rate:g}٪ ارزش املاک\n⏳ موعد بعدی مالیات: {tax_date}\n\nفروش هر ملک با {int(PROPERTY_SELL_RATE*100)}٪ قیمت خرید.", kb.as_markup())

@dp.callback_query(F.data.startswith("prop_buy_"))
async def buy_property(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await require_channel_member(cb, edit=True): return
    u = await get_user(cb.from_user.id)
    if u.get("is_bankrupt"): return await cb.answer("📉 در وضعیت ورشکستگی هستید؛ خرید ملک تا تسویه بدهی غیرفعال است.", show_alert=True)
    try: pt = int(cb.data.replace("prop_buy_", ""))
    except: return
    info = PROPERTY_TYPES.get(pt)
    if not info: return await cb.answer("❌ نامعتبر!", show_alert=True)
    if u['coins'] < info['price']: return await cb.answer(f"❌ نیاز به {info['price']:,}!", show_alert=True)
    try: props = json.loads(u.get('properties', '[]'))
    except: props = []
    props.append(pt)
    tax_due = u.get('next_property_tax_at', 0) or (time.time()+604800)
    upd = dict(coins=u['coins']-info['price'], properties=json.dumps(props), next_property_tax_at=tax_due)
    # شروع شمارش اجاره از لحظه خرید (جلوگیری از باگ هزاران روز)
    if not (u.get('last_property_claim') or 0):
        upd['last_property_claim'] = time.time()
    await update_user(u['user_id'], **upd)
    if len(props) >= 5: await give_achievement(u['user_id'], "buy_5_props")
    await update_life_game(cb, f"🏠 **خرید ملک**\n{info['name']} خریدید.")

@dp.callback_query(F.data == "my_properties")
async def my_properties(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await require_channel_member(cb, edit=True): return
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: props = json.loads(u.get('properties', '[]'))
    except: props = []
    if not props:
        kb = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="property_menu")
        return await safe_edit(cb, "🏠 **املاک من**\n\nهنوز ملکی ندارید.", kb.as_markup())
    lines = ["🏠 **املاک من**\n"]
    counts = {}
    for p in props:
        counts[p] = counts.get(p, 0) + 1
    for pid, cnt in counts.items():
        info = PROPERTY_TYPES.get(pid, {"name": f"ملک {pid}", "price": 0, "rent": 0})
        sell = int(info.get("price", 0) * PROPERTY_SELL_RATE)
        lines.append(f"• {info['name']} ×{cnt} | اجاره روزانه: {info.get('rent',0):,} | فروش هر واحد: {sell:,}")
    lines.append("\nبرای فروش، یکی را انتخاب کنید:")
    kb = InlineKeyboardBuilder()
    for i, pid in enumerate(props):
        info = PROPERTY_TYPES.get(pid, {"name": f"ملک {pid}", "price": 0})
        sell = int(info.get("price", 0) * PROPERTY_SELL_RATE)
        kb.button(f"فروش {info['name']} ({sell:,})", callback_data=f"prop_sell_{i}")
    kb.button("🔙 بازگشت", callback_data="property_menu")
    kb.adjust(1)
    await safe_edit(cb, "\n".join(lines), kb.as_markup())

@dp.callback_query(F.data.startswith("prop_sell_"))
async def sell_property(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await require_channel_member(cb, edit=True): return
    u = await get_user(cb.from_user.id)
    try: idx = int(cb.data.replace("prop_sell_", ""))
    except: return await cb.answer("❌ نامعتبر!", show_alert=True)
    try: props = json.loads(u.get('properties', '[]'))
    except: props = []
    if idx < 0 or idx >= len(props):
        return await cb.answer("❌ این ملک پیدا نشد!", show_alert=True)
    pid = props.pop(idx)
    info = PROPERTY_TYPES.get(pid, {"name": f"ملک {pid}", "price": 0})
    sell_price = int(info.get("price", 0) * PROPERTY_SELL_RATE)
    await update_user(u['user_id'], coins=u['coins'] + sell_price, properties=json.dumps(props))
    try: await cb.answer(f"✅ فروخته شد! +{sell_price:,}", show_alert=True)
    except: pass
    # refresh list
    await my_properties(cb)

@dp.callback_query(F.data == "collect_rent")
async def collect_rent(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await require_channel_member(cb, edit=True): return
    u = await get_user(cb.from_user.id)
    try: props = json.loads(u.get('properties', '[]') or '[]')
    except: props = []
    if not props: return await cb.answer("❌ ملکی ندارید!", show_alert=True)
    now = time.time()
    last = float(u.get('last_property_claim', 0) or 0)
    # اگر هرگز claim نشده: فقط زمان را صفر می‌کنیم (بدون پرداخت عقب‌افتاده ساختگی)
    if last <= 0:
        await update_user(u['user_id'], last_property_claim=now)
        return await cb.answer("⏱ شمارش اجاره از الان شروع شد. بعد از ۲۴ ساعت دوباره بزن.", show_alert=True)
    d = int((now - last) // 86400)
    if d < 1:
        left_h = max(1, int((86400 - ((now - last) % 86400)) // 3600))
        return await cb.answer(f"⏳ هنوز آماده نیست — حدود {left_h} ساعت صبر کن", show_alert=True)
    # سقف ۷ روز تا باگ روزهای عظیم (مثل ۲۰۲۹۰) تکرار نشود
    capped = d > 7
    d = min(d, 7)
    daily = sum(int(PROPERTY_TYPES.get(p, {}).get('rent', 0) or 0) for p in props)
    total = daily * d
    # کسرِ روز نسوزد: زمان شمارش فقط به اندازه‌ی روزهای پرداخت‌شده جلو می‌رود (در حالت سقف، از الان)
    new_last = now if capped else (last + d * 86400)
    await update_user(u['user_id'], coins=int(u.get('coins') or 0) + total, last_property_claim=new_last)
    await update_life_game(cb, f"💸 **دریافت اجاره**\n{d} روز × {daily:,} = **{total:,}** سکه")


async def redeem_gift_code_for_user(uid: int, code: str) -> tuple:
    """اعمال کد هدیه برای کاربر ثبت‌نام‌شده — atomic (قفل ردیف) تا دو نفرِ هم‌زمان ظرفیت/لیست مصرف‌کننده‌ها را خراب نکنند."""
    code = (code or "").strip().upper()
    if not code:
        return False, "❌ کد نامعتبر."
    uid = int(uid)
    u = await get_user(uid)
    if not u or not u.get("name") or u.get("name") == "temp":
        return False, "⚠️ اول نام را ثبت کن."
    amount = 0
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM gift_codes WHERE code = $1 FOR UPDATE", code)
            if not row:
                return False, "❌ کد نامعتبر."
            if float(row["expire_time"] or 0) > 0 and time.time() > float(row["expire_time"]):
                return False, "❌ کد منقضی شده."
            try:
                used = [int(x) for x in json.loads(row["used_by"] or "[]") if x is not None]
            except Exception:
                used = []
            if uid in used:
                return False, "❌ قبلاً از این کد استفاده کردی."
            max_u = int(row["max_uses"] or 0)
            if max_u > 0 and len(used) >= max_u:
                return False, "❌ ظرفیت این کد تکمیل شده."
            amount = int(row["amount"] or 0)
            used.append(uid)
            await conn.execute("UPDATE gift_codes SET used_by=$1 WHERE code=$2", json.dumps(used), code)
            await conn.execute("UPDATE users SET coins = coins + $1, state = NULL WHERE user_id = $2", amount, uid)
    return True, f"🎁 {amount:,} سکه به حسابت اضافه شد!"


async def admin_purge_user_account(target_id: int) -> tuple:
    """حذف کامل اکانت کاربر از جداول اصلی بازی."""
    target_id = int(target_id)
    if target_id == ADMIN_ID:
        return False, "❌ نمی‌توان اکانت ادمین را حذف کرد."
    u = await get_user(target_id)
    if not u:
        return False, "❌ کاربر پیدا نشد."
    name = u.get("name") or "?"
    stmts = [
        "DELETE FROM clan_members WHERE user_id=$1",
        "DELETE FROM invites WHERE invitee_id=$1 OR inviter_id=$1",
        "DELETE FROM games WHERE creator_id=$1 OR opponent_id=$1 OR winner_id=$1",
        "DELETE FROM heists WHERE leader_id=$1",
        "DELETE FROM eitaa_users WHERE bale_user_id=$1",
        "DELETE FROM link_codes WHERE bale_user_id=$1",
        "DELETE FROM users WHERE user_id=$1",
    ]
    errors = []
    async with db_pool.acquire() as conn:
        for q in stmts:
            try:
                await conn.execute(q, target_id)
            except Exception as e:
                errors.append(f"{q.split()[2]}:{type(e).__name__}")
        try:
            rows = await conn.fetch("SELECT code, used_by FROM gift_codes")
            for r in rows:
                try:
                    used = json.loads(r["used_by"] or "[]")
                except Exception:
                    continue
                nu = [x for x in used if int(x) != target_id]
                if len(nu) != len(used):
                    await conn.execute(
                        "UPDATE gift_codes SET used_by=$1 WHERE code=$2",
                        json.dumps(nu),
                        r["code"],
                    )
        except Exception as e:
            errors.append(f"gift:{type(e).__name__}")
    _user_cache_invalidate(target_id)
    msg = f"✅ اکانت `{target_id}` ({name}) کامل حذف شد."
    if errors:
        msg += "\n⚠️ " + ", ".join(errors)
    return True, msg


@dp.callback_query(F.data == "gift_code_menu")
async def gift_code_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_gift_code")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="play_life")
    await safe_edit(cb, "🎟️ **کد هدیه**\nکد خود را بفرستید:", kb.as_markup())

# ==================== آیتم‌ها ====================
@dp.callback_query(F.data == "items_shop")
async def items_shop_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    text = f"🛒 **فروشگاه آیتم‌ها**\n\n💰 موجودی: {u['coins']:,}\n\n"
    kb = InlineKeyboardBuilder()
    for k, v in ITEMS.items():
        text += f"{v['name']} — {v['price']:,}\n   {v['desc']}\n\n"
        kb.button(f"{v['name']} ({v['price']:,})", callback_data=f"item_shop_buy_{k}")
    d_ = ex_get(u)
    text += "📱 **وسایل شخصی** (یک‌بار خرید؛ در «دارایی‌ها» استفاده می‌شود)\n"
    for gk, g in GADGETS.items():
        en = f" | ⚡ +{g['energy']}" if g["energy"] else ""
        text += f"{g['name']} — {g['price']:,}\n   😊 +{g['happy']}{en} | هر {_left_text(g['cd'])}\n\n"
        if gk not in (d_.get("gad") or {}): kb.button(f"🛒 {g['name']} ({g['price']:,})", callback_data=f"gad_buy_{gk}")
    kb.button("📦 اینونتوری", callback_data="inventory").button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data.startswith("item_shop_buy_"))
async def item_shop_buy(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    key = cb.data.replace("item_shop_buy_", ""); item = ITEMS.get(key)
    if not item: return await cb.answer("❌ نامعتبر!", show_alert=True)
    u = await get_user(cb.from_user.id)
    kb = InlineKeyboardBuilder()
    kb.button("×۱", callback_data=f"item_buyqty_{key}_1").button("×۵", callback_data=f"item_buyqty_{key}_5")
    kb.button("×۱۰", callback_data=f"item_buyqty_{key}_10").button("×۵۰", callback_data=f"item_buyqty_{key}_50")
    kb.button("×۱۰۰", callback_data=f"item_buyqty_{key}_100").button("✏️ دلخواه", callback_data=f"item_buyqty_{key}_ask")
    kb.button("🔙 بازگشت", callback_data="items_shop").adjust(2, 2, 2, 1)
    await safe_edit(cb, f"🛒 *{item['name']}*\nقیمت واحد: {item['price']:,}\nموجودی: {u['coins']:,}\n\nچند تا بخرم؟", kb.as_markup())

@dp.callback_query(F.data.startswith("item_buyqty_"))
async def item_buy_qty(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    parts = cb.data.split("_")
    # item_buyqty_{key}_{qty}
    if len(parts) < 4:
        return await cb.answer("❌", show_alert=True)
    key = parts[2]
    qty_s = parts[3]
    item = ITEMS.get(key)
    if not item:
        return await cb.answer("❌", show_alert=True)
    if qty_s == "ask":
        await update_user(cb.from_user.id, state=f"awaiting_item_qty_{key}")
        kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="items_shop")
        return await safe_edit(cb, f"✏️ تعداد {item['name']} را بفرست (مثلاً ۲۰ یا ۲k):", kb.as_markup())
    try:
        qty = int(qty_s)
    except Exception:
        return await cb.answer("❌", show_alert=True)
    if qty < 1:
        return await cb.answer("❌", show_alert=True)
    u = await get_user(cb.from_user.id)
    total = item["price"] * qty
    if u["coins"] < total:
        return await cb.answer(f"❌ نیاز به {total:,}!", show_alert=True)
    try:
        inv = json.loads(u.get("inventory", "{}") or "{}")
    except Exception:
        inv = {}
    inv[key] = inv.get(key, 0) + qty
    await update_user(cb.from_user.id, coins=u["coins"] - total, inventory=json.dumps(inv))
    await track_mission(cb.from_user.id, "shop_count")
    try:
        await cb.answer(f"✅ {qty}× {item['name']}", show_alert=True)
    except Exception:
        pass
    await items_shop_menu(cb)

@dp.callback_query(F.data == "inventory")
async def inventory_view(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: inv = json.loads(u.get('inventory', '{}'))
    except: inv = {}
    owned = {k: c for k, c in inv.items() if c > 0 and k in ITEMS}
    if not owned:
        kb = InlineKeyboardBuilder()
        kb.button("🛒 فروشگاه", callback_data="items_shop").button("🔙 بازگشت", callback_data="play_life").adjust(1)
        return await safe_edit(cb, "📦 **اینونتوری**\n\nخالی است!", kb.as_markup())
    text = "📦 **اینونتوری**\n\n"; kb = InlineKeyboardBuilder()
    for k, cnt in owned.items():
        item = ITEMS[k]
        text += f"{item['name']} ×{cnt}\n   {item['desc']}\n\n"
        kb.button(f"استفاده {item['name']}", callback_data=f"item_use_{k}")
    kb.button("🛒 فروشگاه", callback_data="items_shop").button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data.startswith("item_use_"))
async def item_use(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    key = cb.data.replace("item_use_", ""); item = ITEMS.get(key)
    if not item: return await cb.answer("❌ نامعتبر!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: inv = json.loads(u.get('inventory', '{}'))
    except: inv = {}
    if inv.get(key, 0) <= 0: return await cb.answer("❌ ندارید!", show_alert=True)
    inv[key] -= 1
    if inv[key] <= 0: del inv[key]
    inv_json = json.dumps(inv)
    msg = ""
    if item['type'] == "energy":
        ne = min(100, u['energy']+item['value'])
        await update_user(cb.from_user.id, energy=ne, inventory=inv_json)
        msg = f"{item['name']}\n⚡ +{ne-u['energy']}"
    elif item['type'] == "health":
        nh = min(100, u['health']+item['value'])
        await update_user(cb.from_user.id, health=nh, inventory=inv_json)
        msg = f"{item['name']}\n❤️ +{nh-u['health']}"
    elif item['type'] == "gamble_magic":
        if random.random() < 0.05: r = 10000; msg = f"🎁 **جکپات!**\n💰 +{r:,}"
        else: r = random.randint(100, 500); msg = f"🎁 شانس!\n💰 +{r:,}"
        await update_user(cb.from_user.id, coins=u['coins']+r, inventory=inv_json)
    try: await cb.answer(msg, show_alert=True)
    except: pass
    await inventory_view(cb)

# ==================== شکار ====================
@dp.callback_query(F.data == "bounty_menu")
async def bounty_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    rows = await dba("SELECT b.*, u.name as tn FROM bounties b JOIN users u ON u.user_id=b.target_id WHERE b.expire_time > $1 ORDER BY b.amount DESC LIMIT 10", time.time())
    text = f"🎯 **شکار جایزه**\n\n💰 موجودی: {u['coins']:,}\n\n"
    if rows:
        text += "🔥 **جوایز فعال:**\n"
        for r in rows:
            rh = int((r['expire_time']-time.time())//3600)
            text += f"👤 **{r['tn']}** — 💰{r['amount']:,} ({rh} ساعت)\n"
    else: text += "📭 جایزه فعالی نیست.\n"
    text += "\n💡 هر کسی که هدف را هک کند، جایزه می‌گیرد."
    kb = InlineKeyboardBuilder().button("💰 گذاشتن جایزه", callback_data="bounty_place").button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "bounty_place")
async def bounty_place(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u['coins'] < 100: return await cb.answer("❌ حداقل ۱۰۰ سکه!", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_bounty_target")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="bounty_menu")
    await safe_edit(cb, f"🎯 **گذاشتن جایزه**\n\n💰 موجودی: {u['coins']:,}\n\nهدف کیست؟" + TARGET_HINT, kb.as_markup())

@dp.callback_query(F.data.startswith("bounty_amount_"))
async def bounty_amount(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    try:
        parts = cb.data.replace("bounty_amount_", "").split("_")
        tid = int(parts[0]); amt = int(parts[1])
    except: return await cb.answer("❌ خطا!", show_alert=True)
    u = await get_user(cb.from_user.id); t = await get_user(tid)
    if not t or not t.get('name') or t.get('name') == "temp": return await cb.answer("❌ پیدا نشد!", show_alert=True)
    if amt < 100 or amt > 10000: return await cb.answer("❌ مبلغ ۱۰۰ تا ۱۰,۰۰۰!", show_alert=True)
    if u['coins'] < amt: return await cb.answer(f"❌ نیاز به {amt:,}!", show_alert=True)
    if tid == cb.from_user.id: return await cb.answer("❌ روی خودتان نمی‌شود!", show_alert=True)
    now = time.time()
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM bounties WHERE target_id=$1 AND expire_time<=$2", tid, now)
            if await conn.fetchrow("SELECT 1 FROM bounties WHERE target_id=$1", tid):
                return await cb.answer("❌ این کاربر از قبل جایزه دارد!", show_alert=True)
            paid = await conn.fetchrow("UPDATE users SET coins = coins - $1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", amt, cb.from_user.id)
            if not paid:
                return await cb.answer(f"❌ نیاز به {amt:,}!", show_alert=True)
            await conn.execute("INSERT INTO bounties (target_id, placer_id, amount, created_at, expire_time) VALUES ($1,$2,$3,$4,$5)", tid, cb.from_user.id, amt, now, now+172800)
    await update_user(cb.from_user.id, state=None)
    try: await bot.send_message(tid, f"🎯 یک جایزه {amt:,} سکه‌ای روی سر شما گذاشته شد!")
    except: pass
    try: await cb.answer(f"✅ جایزه {amt:,} ثبت شد.", show_alert=True)
    except: pass
    await bounty_menu(cb)

# ==================== کلکسیون ====================
@dp.callback_query(F.data == "cards_menu")
async def cards_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    try: owned = set(json.loads(u.get('cards', '[]')))
    except: owned = set()
    text = f"🎴 **کلکسیون**\n\n📊 کارت‌ها: {len(owned)}/20\n\n"
    for r in ["legendary","epic","rare","common","normal"]:
        rc = {k:v for k,v in CARDS.items() if v['rarity']==r}
        oc = sum(1 for k in rc if k in owned)
        text += f"{RARITY_EMOJI[r]} **{r}**: {oc}/{len(rc)}\n"
        for k, v in rc.items():
            text += f"   {'✅' if k in owned else '🔒'} {v['emoji']} {v['name']}\n"
        text += "\n"
    kb = InlineKeyboardBuilder()
    if len(owned) >= 10: kb.button("🎁 جایزه ۱۰ کارت", callback_data="cards_claim_10")
    if len(owned) >= 20: kb.button("👑 جایزه ۲۰ کارت", callback_data="cards_claim_20")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "cards_claim_10")
async def cards_claim_10(cb):
    u = await get_user(cb.from_user.id)
    try: owned = json.loads(u.get('cards', '[]')); ach = json.loads(u.get('achievements', '[]'))
    except: owned = []; ach = []
    if len(owned) < 10 or "collector" in ach: return await cb.answer("❌ شرایط یا قبلاً!", show_alert=True)
    await give_achievement(cb.from_user.id, "collector")
    try: await cb.answer("✅ جایزه ۳,۰۰۰ سکه!", show_alert=True)
    except: pass
    await cards_menu(cb)

@dp.callback_query(F.data == "cards_claim_20")
async def cards_claim_20(cb):
    u = await get_user(cb.from_user.id)
    try: owned = json.loads(u.get('cards', '[]')); ach = json.loads(u.get('achievements', '[]'))
    except: owned = []; ach = []
    if len(owned) < 20 or "master_collector" in ach: return await cb.answer("❌ شرایط یا قبلاً!", show_alert=True)
    await give_achievement(cb.from_user.id, "master_collector")
    try: await cb.answer("✅ جایزه ۵۰,۰۰۰ سکه!", show_alert=True)
    except: pass
    await cards_menu(cb)

# ==================== تحت تعقیب ====================
@dp.callback_query(F.data == "wanted_menu")
async def wanted_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id); l = u.get('wanted_level', 0) or 0
    text = "🚨 **تحت تعقیب**\n\n"
    if l == 0: text += "✅ امن هستید."
    else:
        ch = int(wanted_arrest_chance(l)*100)
        text += f"📊 {'⭐'*l} ({l}/۵)\n⚠️ شانس دستگیری: {ch}٪\n🚔 جریمه: ۲۴h + ۵۰۰\n\n💰 رشوه: {WANTED_BRIBE_PER_LEVEL*l:,}"
    kb = InlineKeyboardBuilder()
    if l > 0:
        bc = WANTED_BRIBE_PER_LEVEL*l
        if u['coins'] >= bc: kb.button(f"💰 رشوه ({bc:,})", callback_data="wanted_bribe")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

@dp.callback_query(F.data == "wanted_bribe")
async def wanted_bribe(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    u = await get_user(cb.from_user.id); l = u.get('wanted_level', 0) or 0
    if l <= 0: return await cb.answer("❌ تحت تعقیب نیستید!", show_alert=True)
    bc = WANTED_BRIBE_PER_LEVEL*l
    if u['coins'] < bc: return await cb.answer(f"❌ نیاز به {bc:,}!", show_alert=True)
    await update_user(cb.from_user.id, coins=u['coins']-bc, wanted_level=0, last_wanted_decay=time.time())
    await update_life_game(cb, f"💰 **رشوه پرداخت شد**\n{bc:,} سکه. تعقیب صفر شد.")

# ==================== سرقت بانک ====================
@dp.callback_query(F.data == "heist_menu")
async def heist_menu(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    if not await check_registered(cb.from_user.id): return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
    u = await get_user(cb.from_user.id)
    if u.get('prison_until', 0) > time.time(): return await cb.answer("🚔 زندان!", show_alert=True)
    now = time.time(); cd = max(0, HEIST_COOLDOWN - (now - (u.get('last_heist_time', 0) or 0)))
    text = f"🏦 **سرقت بانک**\n\n👑 رهبر + 👥 حداکثر ۵ نفر\n💰 ودیعه: {HEIST_FEE:,}\n🎯 شانس: ۳۰٪ + ۱۰٪ هر نفر\n✅ موفق: {HEIST_REWARD:,} هر نفر\n❌ شکست: ۱۲ ساعت زندان\n\n"
    if cd > 0: text += f"⏰ {int(cd//3600)} ساعت و {int((cd%3600)//60)} دقیقه"
    else: text += f"✅ آماده!\n📌 در گروه بنویس: «سرقت بانک» — بقیه روی پیام ربات ریپلای + «شرکت» (یا دکمه) — رهبر: «شروع»"
    kb = InlineKeyboardBuilder().button("👥 گروه", url=GROUP_URL)
    if isinstance(cb, WebCB): kb.button("🌐 سرقت در گروه وب", callback_data="web_open_group")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    await safe_edit(cb, text, kb.as_markup())

async def heist_try_join(uid, code=None, message_id=None, chat_id=None):
    """پیوستن اتمیک به سرقت. -> (ok, متن، اعضا، ردیف سرقت)"""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            if code:
                h = await conn.fetchrow("SELECT * FROM heists WHERE code=$1 AND status='waiting' FOR UPDATE", code)
            else:
                h = await conn.fetchrow("SELECT * FROM heists WHERE message_id=$1 AND chat_id=$2 AND status='waiting' FOR UPDATE", message_id, chat_id)
            if not h: return False, "❌ سرقت معتبر نیست.", [], None
            u = await conn.fetchrow("SELECT name, coins, prison_until, last_heist_time, is_banned FROM users WHERE user_id=$1 FOR UPDATE", uid)
            if not u or not u['name'] or u['name'] == "temp": return False, f"📝 ثبت‌نام: [ربات بله]({BOT_LINK})", [], h
            if u['is_banned']: return False, "🚫 مسدود هستید.", [], h
            ms = json.loads(h['members'] or '[]')
            if uid in ms: return False, "❌ قبلاً عضو هستی.", ms, h
            if len(ms) >= HEIST_MAX_MEMBERS: return False, "❌ ظرفیت تکمیل.", ms, h
            # هم‌زمان در دو سرقتِ منتظر نباش (وگرنه کولداون دور زده می‌شد و چند جایزه می‌گرفت)
            for _o in await conn.fetch("SELECT members FROM heists WHERE status='waiting' AND code<>$1", h['code']):
                try:
                    if uid in [int(x) for x in json.loads(_o['members'] or '[]')]:
                        return False, "❌ در یک سرقت دیگر منتظر هستی؛ اول آن تمام یا لغو شود.", ms, h
                except Exception:
                    pass
            if (u['coins'] or 0) < HEIST_FEE: return False, f"❌ نیاز به {HEIST_FEE:,} سکه.", ms, h
            now = time.time()
            if (u['prison_until'] or 0) > now: return False, "🚔 در زندان هستی.", ms, h
            cd = HEIST_COOLDOWN - (now - (u['last_heist_time'] or 0))
            if cd > 0: return False, f"⏰ کولداون سرقت: {int(cd//3600)} ساعت و {int((cd%3600)//60)} دقیقه", ms, h
            await conn.execute("UPDATE users SET coins = coins - $1 WHERE user_id=$2", HEIST_FEE, uid)
            ms.append(uid)
            await conn.execute("UPDATE heists SET members=$1 WHERE code=$2", json.dumps(ms), h['code'])
    return True, f"✅ {u['name']} پیوست ({len(ms)}/{HEIST_MAX_MEMBERS})", ms, h

@dp.callback_query(F.data.startswith("heist_join_"))
async def heist_join_cb(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    code = cb.data.replace("heist_join_", "")
    ok, txt, ms, h = await heist_try_join(cb.from_user.id, code=code)
    if not ok: return await cb.answer(txt, show_alert=True)
    await refresh_heist_group_message(h, ms)
    await cb.answer(f"✅ پیوستید ({len(ms)}/{HEIST_MAX_MEMBERS})", show_alert=True)

def heist_kb(code):
    kb = InlineKeyboardBuilder()
    kb.button("🚀 شروع سرقت", callback_data=f"heist_start_{code}")
    kb.button("❌ لغو سرقت", callback_data=f"heist_cancel_{code}")
    kb.button(f"✅ پیوستن ({HEIST_FEE:,})", callback_data=f"heist_join_{code}")
    kb.button("🚪 خروج از سرقت", callback_data=f"heist_leave_{code}")
    kb.adjust(2)
    return kb.as_markup()

async def _heist_fetch(code=None, message_id=None, chat_id=None):
    async with db_pool.acquire() as conn:
        if code:
            return await conn.fetchrow("SELECT * FROM heists WHERE code=$1 AND status='waiting'", code)
        return await conn.fetchrow("SELECT * FROM heists WHERE message_id=$1 AND chat_id=$2 AND status='waiting'", message_id, chat_id)

async def _heist_edit_msg(h, text):
    if not h or not h.get("chat_id") or not h.get("message_id"): return
    try:
        await bot.edit_message_text(chat_id=h["chat_id"], message_id=h["message_id"], text=text)
    except Exception as e:
        print(f"heist edit msg: {type(e).__name__}: {e}")

async def heist_try_start(uid, code=None, message_id=None, chat_id=None):
    """فقط رهبر، حداقل ۲ نفر. -> (ok, متن)"""
    h = await _heist_fetch(code, message_id, chat_id)
    if not h: return False, "❌ سرقت معتبر نیست."
    if h['leader_id'] != uid: return False, "❌ فقط رهبر می‌تواند سرقت را شروع کند."
    ms = json.loads(h['members'] or '[]')
    if len(ms) < 2: return False, "❌ برای شروع حداقل ۲ نفر لازم است."
    if not await execute_heist(h['code'], h['leader_id'], ms, h['chat_id']):
        return False, "❌ سرقت شروع نشد (قبلاً انجام یا لغو شده)."
    await _heist_edit_msg(h, "🏦 سرقت انجام شد — نتیجه در پیام بعدی.")
    return True, "🚀 سرقت شروع شد!"

async def heist_try_cancel(uid, code=None, message_id=None, chat_id=None):
    """فقط رهبر؛ ودیعه‌ی همه برمی‌گردد."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            if code:
                h = await conn.fetchrow("SELECT * FROM heists WHERE code=$1 AND status='waiting' FOR UPDATE", code)
            else:
                h = await conn.fetchrow("SELECT * FROM heists WHERE message_id=$1 AND chat_id=$2 AND status='waiting' FOR UPDATE", message_id, chat_id)
            if not h: return False, "❌ سرقت معتبر نیست."
            if h['leader_id'] != uid: return False, "❌ فقط رهبر می‌تواند سرقت را لغو کند."
            await conn.execute("UPDATE heists SET status='cancelled' WHERE code=$1", h['code'])
            for m in json.loads(h['members'] or '[]'):
                await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", HEIST_FEE, int(m))
    await _heist_edit_msg(h, "❌ سرقت توسط رهبر لغو شد؛ ودیعه‌ها برگشت.")
    return True, "❌ سرقت لغو شد و ودیعه‌ها برگشت."

async def heist_try_leave(uid, code=None, message_id=None, chat_id=None):
    """هر عضوی به‌جز رهبر؛ ودیعه‌اش برمی‌گردد. -> (ok, متن, اعضا, سرقت)"""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            if code:
                h = await conn.fetchrow("SELECT * FROM heists WHERE code=$1 AND status='waiting' FOR UPDATE", code)
            else:
                h = await conn.fetchrow("SELECT * FROM heists WHERE message_id=$1 AND chat_id=$2 AND status='waiting' FOR UPDATE", message_id, chat_id)
            if not h: return False, "❌ سرقت معتبر نیست.", [], None
            ms = json.loads(h['members'] or '[]')
            if uid == h['leader_id']: return False, "❌ رهبر نمی‌تواند خارج شود؛ سرقت را لغو کند.", ms, h
            if uid not in ms: return False, "❌ تو عضو این سرقت نیستی.", ms, h
            ms.remove(uid)
            await conn.execute("UPDATE heists SET members=$1 WHERE code=$2", json.dumps(ms), h['code'])
            await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", HEIST_FEE, uid)
    return True, f"🚪 از سرقت خارج شدی؛ ودیعه برگشت ({len(ms)}/{HEIST_MAX_MEMBERS}).", ms, h

@dp.callback_query(F.data.startswith("heist_start_"))
async def heist_start_cb(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    ok, txt = await heist_try_start(cb.from_user.id, code=cb.data.replace("heist_start_", ""))
    await cb.answer(txt, show_alert=not ok)

@dp.callback_query(F.data.startswith("heist_cancel_"))
async def heist_cancel_cb(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    ok, txt = await heist_try_cancel(cb.from_user.id, code=cb.data.replace("heist_cancel_", ""))
    await cb.answer(txt, show_alert=True)

@dp.callback_query(F.data.startswith("heist_leave_"))
async def heist_leave_cb(cb):
    if await is_spam(cb.from_user.id): return await cb.answer("🚫 مسدود موقت!", show_alert=True)
    ok, txt, ms, h = await heist_try_leave(cb.from_user.id, code=cb.data.replace("heist_leave_", ""))
    if ok: await refresh_heist_group_message(h, ms)
    await cb.answer(txt, show_alert=True)

async def _heist_expired_msg(h):
    await _heist_edit_msg(h, "⏰ مهلت سرقت تمام شد و لغو شد؛ ودیعه‌ها برگشت.")

async def refresh_heist_group_message(h, members):
    if not h.get("chat_id") or not h.get("message_id"): return
    try:
        names = []
        for member_id in members:
            member = await get_user(member_id)
            names.append((member or {}).get("name") or str(member_id))
        leader = await get_user(h["leader_id"])
        leader_name = (leader or {}).get("name") or str(h["leader_id"])
        body = (
            f"🏦 *سرقت بانک گروهی!*\n\n"
            f"👑 رهبر: {leader_name}\n💰 ودیعه: {HEIST_FEE:,}\n"
            f"👥 افراد حاضر: {len(members)}/{HEIST_MAX_MEMBERS}\n"
            f"📋 شرکت‌کنندگان: {', '.join(names)}\n"
            f"🎯 شانس: {int(min(HEIST_MAX_CHANCE, HEIST_BASE_CHANCE + (len(members)-1)*HEIST_PER_PLAYER)*100)}٪\n"
            f"✅ موفق: {HEIST_REWARD:,} هر نفر\n❌ شکست: ۱۲ ساعت زندان\n\n"
            "📌 ریپلای یا دکمه: *شرکت* · *خروج* · رهبر: *شروع* / *لغو*\n⏰ مهلت: ۵ دقیقه"
        )
        await bot.edit_message_text(chat_id=h["chat_id"], message_id=h["message_id"], text=body,
                                    reply_markup=heist_kb(h['code']))
    except Exception as e:
        print(f"heist invitation update: {type(e).__name__}: {e}")

async def execute_heist(code, lid, ms, chat_id=None):
    claimed = await dbr("UPDATE heists SET status='executing' WHERE code=$1 AND status='waiting' RETURNING members", code)
    if not claimed: return False
    try:
        fresh = json.loads(claimed['members'] or '[]')
        if fresh: ms = fresh          # اعضای واقعی بعد از کلیم (نه نسخه‌ی کهنه)
    except Exception:
        pass
    n = len(ms); ch = min(HEIST_MAX_CHANCE, HEIST_BASE_CHANCE + (n-1)*HEIST_PER_PLAYER)
    try:
        _lu = await get_user(ms[0])
        ch = luck_chance(_lu or {}, ch)
    except Exception:
        pass
    ok = random.random() < ch; now = time.time()
    try:
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                for m in ms:
                    if ok:
                        await conn.execute("UPDATE users SET coins = coins + $1, last_heist_time=$2 WHERE user_id=$3 AND COALESCE(is_banned, FALSE)=FALSE", HEIST_REWARD, now, m)
                    else:
                        await conn.execute("UPDATE users SET prison_until=$1, last_heist_time=$2 WHERE user_id=$3", now+HEIST_PRISON, now, m)
                await conn.execute("UPDATE heists SET status='finished' WHERE code=$1", code)
    except Exception as e:
        print(f"execute_heist: {type(e).__name__}: {e}")
        try:   # همه‌چیز برگردانده می‌شود تا ودیعه‌ها نسوزند
            async with db_pool.acquire() as conn:
                async with conn.transaction():
                    for m in ms:
                        await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", HEIST_FEE, m)
                    await conn.execute("UPDATE heists SET status='cancelled' WHERE code=$1", code)
        except Exception as e2:
            print(f"execute_heist refund: {type(e2).__name__}: {e2}")
        return False
    names = [(await get_user(m) or {}).get('name', '?') for m in ms]
    for m in ms:
        try: await bot.send_message(m, f"🏦 سرقت موفق! +{HEIST_REWARD:,} سکه" if ok else "🚔 سرقت ناموفق! ۱۲ ساعت زندان.")
        except: pass
    if ok:
        res = f"🏦 **سرقت موفق!** ✅\n🎯 شانس: {int(ch*100)}٪ | 👥 {n} نفر\n💰 هر نفر +{HEIST_REWARD:,}"
    else:
        res = f"🚔 **سرقت ناموفق!** ❌\n🎯 شانس: {int(ch*100)}٪ | 👥 {n} نفر\n⏰ همه ۱۲ ساعت زندانی شدند!"
    final_text = res + f"\n\n👥 تعداد شرکت‌کنندگان: {len(ms)}\n👥 اعضا: {', '.join(names)}"
    if chat_id is None or int(lid) != int(chat_id):
        try: await bot.send_message(lid, final_text)
        except: pass
    if chat_id is not None:
        try: await bot.send_message(chat_id, final_text)
        except Exception as e: print(f"heist group result: {type(e).__name__}: {e}")
    return True

# ==================== پست‌ها ====================
def get_channel_promo():
    return """🎉🔥 **آپدیت بزرگ ربات!** 🔥🎉

🚀 **قابلیت‌های خفن جدید!**

🕶️ **بازار سیاه با ۱۲ آیتم!**
هر ۶ ساعت یک حراج جدید و متنوع!

😵 **بیهوشی و افسردگی**
انرژی ۰ → بیهوشی + کاهش سلامتی
شادی ۰ → افسردگی + نیاز به بیمارستان

🐾 **حیوان خانگی هوشمند**
اطلاع‌رسانی گرسنگی و مرگ

🎯 **ماموریت روزانه** + **لیدر بورد**
🏦 **سرقت بانک گروهی**

📢 **کانال رویدادها:** @Activities_zendegi

🎮 **همین حالا شروع کن!**
👇

#آپدیت"""

def get_bot_promo(name_bale: str = "", coins: int = 0):
    name_str = f"**{name_bale.strip()}**" if name_bale and name_bale.strip() else "کاربر"
    greeting = f"🎉 سلام {name_str}! **آپدیت بزرگ!** 🎉\n💰 **موجودی:** {coins:,}\n\n"
    body = "🚀 **قابلیت‌های خفن:**\n\n" \
        "🕶️ **بازار سیاه ۱۲ آیتمی**\n" \
        "😵 **بیهوشی و افسردگی**\n" \
        "🐾 **حیوان هوشمند**\n" \
        "🎯 **ماموریت روزانه**\n" \
        "🏆 **لیدر بورد**\n\n" \
        "📢 **@Activities_zendegi**\n\n" \
        "🎮 **برو به بازی!**\n👇\n\n#آپدیت"
    return greeting + body

ADMIN_HELP = """👑 *پنل ادمین*

💾 *بکاپ*
`بکاپ` — دریافت فایل بازی
`بازگردانی` — بعد فایل JSON را بفرست
`آپلود` یا `اپلود` — همین‌الان بکاپ در کانال خصوصی

📊 `چند نفر` | `چند نفر ثبت نام کردند` | `تست لیدر بورد`

👤 `اطلاعات N` | `به N M سکه بده` | `از N M سکه بگیر`
`مسدود N` | `رفع مسدودی N` | `تغییر اسم N به NAME`
🔍 `سرچ NAME`

💰 `سکه همگانی M` | `سکه همگانی M با اعلام`
🏦 `به N M بانک بده` | `از N M بانک بگیر`

⚡ `انرژی N M` | `سلامتی N M` | `شادی N M`
⚡ `انرژی کامل N` | `سلامتی کامل N` | `شادی کامل N`

🎴 `کارت افسانه ای N KEY` | `کارت epic N KEY` | `کارت rare N KEY`
🎴 KEYها: dragon unicorn eagle wolf lion bear fox tiger ...
🎁 `آیتم N burger|medicine|magic_box COUNT`
🏠 `ملک بده N 1|2|3` (آپارتمان/ویلا/پنت‌هاوس)
⭐ `پرستیژ N M` | `عنوان N TEXT`
🐾 `حیوان N dog|cat|fish`
🎓 `دانشگاه تمام N programming|business|...`

🚔 `آزاد کن N` | `آزاد زندان N` | `زندان N HOURS`
🚨 `تحت تعقیب N LEVEL`

⚔️ `باس بده` | `باس بکش` | `باس حذف` | `باس جان M` | `باس جایزه M`
🌤️ `هوا sunny|rainy|storm|snowy|cloudy`
💰 `قیمت موتور|ماشین|کامپیوتر|بنزین|سهم M`
💼 `حقوق تنظیم JOB AMOUNT`
💼 `همه حقوق X درصد افزایش/کاهش`
🛒 `همه اجناس X درصد گران/ارزان`
🎁 `پاداش دعوت AMOUNT`
🏎️ `قیمت ماشین اسپرت MODEL AMOUNT`
🎯 `ماموریت ریست همه`
🎟️ `ساخت کد CODE AMOUNT ...` | `لیست کدها` | `حذف کد CODE`
📢 `اطلاع رسانی ربات`
🎉 `پست کانال آپدیت` | `پست ربات آپدیت`

🧾 `مالیات ملک درصد RATE` | `مالیات ملک دوره HOURS` | `مالیات مغازه small AMOUNT`
🚗 `اجاره مدت HOURS` | `اجاره کولداون HOURS` | `درآمد اجاره sport AMOUNT`

📌 سکه بگیر: اول کیف، بعد بانک.
📌 لیدربورد: فقط کیف پول.
"""

# ==================== لیدربورد گروه ====================
GROUP_LB_SESSIONS = {}

_HELP_TOPICS = [
    # (کلید, عنوان دکمه, متن کوتاه, متن مفصل)
    ("start", "🚀 شروع و ثبت‌نام",
     "با /start شروع کن، نام بده، عضو کانال شو و وارد منوی بازی شو.",
     "۱. /start را بفرست.\n۲. اگر نام نداری، ربات نام می‌خواهد.\n۳. برای استفاده از دکمه‌ها باید عضو کانال باشی؛ بعد از عضویت همه‌چیز باز می‌شود.\n۴. منوی اصلی: بازی زندگی، حساب، خرید سکه، دعوت، کانال و راهنما.\n۵. با «🎮 بازی زندگی» وارد هاب بازی می‌شوی؛ بخش‌ها دسته‌بندی شده‌اند."),
    ("bank", "🏦 بانک و کیف پول",
     "کیف برای خرج روزانه است؛ بانک برای نگهداری امن‌تر پول. واریز و برداشت از دکمه‌های بانک.",
     "کیف پول: سکه‌ای که همیشه در دسترس است و با دزدی هک‌ها ممکن است کم شود.\nبانک: پول امن‌تر است و در دارایی و ثروت هم حساب می‌شود.\nواریز: از کیف به بانک. برداشت: از بانک به کیف.\nاگر بدهی داشته باشی، دکمه «پرداخت بدهی» در منوی بانک ظاهر می‌شود."),
    ("loan", "💰 وام",
     "وام ۵۰۰ سکه می‌گیری، روزانه ۱٪ سود دارد؛ با «تسویه» پرداخت می‌کنی.",
     "دکمه «دریافت وام ۵۰۰» مبلغ ۵۰۰ سکه می‌دهد.\nهر روز ۱٪ به مبلغ وام اضافه می‌شود.\nبا «تسویه» می‌توانی وام را پرداخت کنی؛ اگر پول نداشته باشی بدهی بزرگ‌تر می‌شود و به ورشکستگی می‌کشد.\nبهتر است وام را زود تسویه کنی."),
    ("transfer", "💸 انتقال سکه",
     "سکه را با آیدی به کاربر دیگر می‌فرستی. مبلغ مثل ۱000 یا 1k قبول است.",
     "ابتدا آیدی گیرنده را بفرست، بعد مبلغ را. اعداد فارسی، ویرگول، «k» و «m» هم پشتیبانی می‌شوند (مثلاً 2.5k).\nاگر موجودی کافی نباشد، پیام خطا با موجودی واقعی می‌آید.\nانتقال برای ماموریت روزانه هم شمرده می‌شود."),
    ("stock", "📈 بورس",
     "قیمت سهم هر ۳۰ دقیقه تغییر می‌کند. می‌توانی بخری و بفروشی.",
     "خرید: تا ۵۰۰ سهم در هر بار (ادمین بدون سقف).\nفروش: ۱، ۱۰، ۵۰، ۱۰۰، همه یا تعداد دلخواه.\nقیمت هر ۳۰ دقیقه به‌صورت پویا عوض می‌شود؛ ممکن است سود یا ضرر باشد.\nکسی که ورشکسته است تا تسویه بدهی نمی‌تواند سهم بخرد."),
    ("miner", "⛏️ ماینر",
     "هر ۶ ساعت درآمد دارد؛ با ارتقا سطح بالا می‌رود.",
     "درآمد هر دریافت = سطح ماینر × ۱۰ سکه.\nهر ۶ ساعت یک‌بار می‌توانی دریافت کنی.\nهزینه ارتقا = سطح × ۱۰۰ سکه.\nبا رسیدن به سطح ۵ دستاورد می‌گیری."),
    ("bankruptcy", "📉 بدهی، ورشکستگی و مالیات",
     "بدهی و وام را اینجا می‌بینی. ثروت بالای ۵۰۰ هزار مالیات هفتگی دارد.",
     "کل بدهی = بدهی + وام. اگر دارایی کافی نباشد ورشکسته می‌شوی.\nمالیات ثروت هفتگی: تا ۵۰۰ هزار معاف؛ از ۵۰۰ هزار تا ۱ میلیون ۵٪ مازاد؛ ۱ تا ۲ میلیون ۷٪ مازاد این پله؛ بالای ۲ میلیون ۱۰٪ مازاد این پله.\nورشکسته نمی‌توانی ملک یا سهم بخری تا بدهی‌ات را تسویه کنی."),
    ("gift", "🎟️ کد هدیه",
     "کد هدیه را وارد کن و سکه بگیر. هر کد ظرفیت و مهلت دارد.",
     "اول باید نام ثبت کرده و عضو کانال باشی.\nهر کد یک‌بار برای هر کاربر قابل استفاده است.\nاگر ظرفیت کد تکمیل یا مهلتش تمام شده باشد، پیام خطا می‌آید.\nکدها را از کانال و رویدادها بگیر."),
    ("buy", "🪙 خرید سکه",
     "بسته‌های سکه از این بخش. برای پیگیری پرداخت با پشتیبان تماس بگیر.",
     "از منوی «خرید سکه» بسته‌ها را ببین.\nبعد از پرداخت، پشتیبان سکه یا اشتراک را فعال می‌کند.\nاگر پرداختی انجام دادی و سکه نیامد، با پشتیبان در تماس باش."),
    ("job", "💼 شغل‌ها",
     "دو شغل همزمان داری. با هر کار انرژی مصرف و سکه می‌گیری.",
     "۱۳ شغل: کارگر، پیک، تاکسی، برنامه‌نویس، آرایشگر، معلم، آشپز، پزشک، مهندس، طراح، کشاورز، وکیل، خلبان.\nهر شغل درآمد و انرژی خودش را دارد.\nشیفت شب (کارگر، پیک، تاکسی، آشپز، آرایشگر، کشاورز) انرژی اضافه‌ی بیشتری مصرف می‌کند.\nاستعفا شغل را خالی می‌کند."),
    ("free_job", "🛍 شغل آزاد (مناطق شهر)",
     "ملک یا مغازه بخر یا اجاره کن و درآمد ساعتی بگیر.",
     "مناطق: بالاشهر (گران، معروفیت بالا)، مرکز شهر (متوسط)، پایین‌شهر (ارزان).\nمغازه‌ها: میوه‌فروشی (۸ هزار، ۴۰۰ درآمد)، املاک (۱۵ هزار، ۷۰۰)، فروشگاه دوربین (۱۲ هزار، ۵۵۰)، کافه (۱۰ هزار، ۴۸۰)، دفتر تبلیغات (۶ هزار، ۳۵۰)، کارگری روزمزد (۲ هزار، ۲۰۰).\nحالت خرید: ملک مال خودت است. حالت اجاره: تا ۲۴ ساعت است و بعد تمام می‌شود.\nهر ساعت یک‌بار می‌توانی درآمد جمع کنی. هزینه استخدام ۸۰۰ و تبلیغ ۵۰۰ سکه است."),
    ("factory", "🏭 کارخانه",
     "کارخانه درآمد ساعتی دارد؛ با ارتقا سریع‌تر می‌شود.",
     "خرید اولیه: ۲۵ هزار سکه (سطح ۱).\nارتقا: سطح × ۱۵ هزار + ۲۵ هزار سکه.\nدرآمد ساعتی = سطح × ۵۰ سکه.\nدرآمد جمع‌شده حداکثر برای ۲۴ ساعت است؛ هر ساعت یک‌بار می‌توانی جمع کنی."),
    ("uni", "🎓 دانشگاه و مهارت",
     "دوره بگذران و مهارت بگیر؛ بعضی دوره‌ها بونوس دارند.",
     "هر دوره یک‌بار گذرانده می‌شود. مثلاً برنامه‌نویسی (۳ هزار سکه، ۳ روز) درآمد برنامه‌نویس را ۲ برابر می‌کند و مدیریت (۵ هزار سکه، ۵ روز) درآمد فروشگاه را ۱٫۵ برابر می‌کند.\nمهارت‌ها در «🧠 مهارت‌ها» دیده می‌شوند."),
    ("missions", "🎯 ماموریت و جایزه روزانه",
     "هر روز یک ماموریت و یک جایزه روزانه داری.",
     "ماموریت روزانه (مثل ۳ بار کار، یک هک موفق، ۲ بار ورزش) هر ۲۴ ساعت عوض می‌شود.\nوقتی انجامش دادی پاداش خودکار می‌آید.\nجایزه روزانه را از هاب بازی یا «🎁 جایزه روزانه» بگیر."),
    ("hack", "💻 هک",
     "با ۳۰ انرژی به کاربر دیگر حمله می‌کنی و سکه می‌دزدی.",
     "هزینه: ۳۰ انرژی. هدف باید حداقل ۵۰ سکه داشته باشد.\nشانس موفقیت از ۵۰٪ شروع می‌شود و با فایروال هدف، آب‌وهوا، مهارت‌ها و شانس کم یا زیاد می‌شود.\nغنیمت بین ۱۰۰ تا ۳۰۰ سکه است و هرگز بیشتر از موجودی هدف نیست.\nاگر هدف بیمه داشته باشد بخشی از غنیمت برمی‌گردد.\nشکست: ۵۰ تا ۱۵۰ سکه ضرر و گاهی ۱ ساعت زندان. هر هک موفق سطح تحت تعقیبت را بالا می‌برد.\nاگر روی هدف جایزه باشد، جایزه هم به هکر می‌رسد."),
    ("heist", "🏦 سرقت بانک",
     "گروهی سرقت کن. هر نفر ۵۰۰ سکه ودیعه می‌دهد.",
     "رهبر سرقت را می‌سازد؛ بقیه می‌پیوندند و ودیعه ۵۰۰ سکه می‌دهند.\nرهبر حداقل ۲ نفر لازم دارد تا شروع کند. لغو یا خروج، ودیعه را برمی‌گرداند.\nشانس پایه ۳۰٪ است و با هر نفر بیشتر بالاتر می‌رود.\nموفق: هر نفر ۸ هزار سکه. ناموفق: همه ۱۲ ساعت زندان.\nکولداون سرقت ۳ ساعت است. کسی که در سرقت دیگری منتظر است نمی‌تواند همزمان بپیوندد."),
    ("wanted", "🚨 تحت تعقیب",
     "هر هک موفق سطح تحت تعقیب را بالا می‌برد. پلیس ممکن است دستگیرت کند.",
     "سطح تحت تعقیب از ۰ تا ۵ است و با گذشت زمان کم می‌شود.\nهرچه سطح بالاتر، شانس دستگیری بیشتر است.\nبا رشوه می‌توانی سطح را صفر کنی: هزینه رشوه = سطح × ۱۰۰۰ سکه."),
    ("bounty", "🎯 شکار جایزه",
     "روی سر کسی جایزه بگذار یا جایزه‌ی بقیه را با هک بگیر.",
     "مبلغ جایزه بین ۱۰۰ تا ۱۰ هزار سکه است.\nروی یک نفر فقط یک جایزه می‌تواند باشد و روی خودت نمی‌شود.\nجایزه ۴۸ ساعت اعتبار دارد.\nهر کس هدف را با موفقیت هک کند جایزه را برمی‌دارد."),
    ("boss", "⚔️ باس جهانی",
     "باس جهانی را همه با هم می‌زنند. هر حمله ۵ انرژی می‌گیرد.",
     "هر حمله ۱۰۰ تا ۳۰۰ آسیب می‌زند.\nهرچه بیشتر آسیب بزنی، سهم بیشتری از جایزه پایان باس داری.\nاگر زمان رویداد تمام شود یا باس بمیرد، حمله دیگر ممکن نیست."),
    ("black_market", "🕶️ بازار سیاه",
     "حراجی‌های ویژه با آیتم‌های کمیاب. با پیشنهاد بالاتر برنده می‌شوی.",
     "حراج هر چند ساعت یک‌بار عوض می‌شود.\nهر پیشنهاد جدید از پیشنهاد قبلی بیشتر است؛ مبلغ پیشنهاد قبلی به صاحبش برمی‌گردد.\nبعد از پایان زمان حراج پیشنهاد جدید پذیرفته نمی‌شود."),
    ("casino", "🎲 کازینو",
     "بازی دو نفره با سکه. کد بازی می‌سازی و حریف قبول می‌کند.",
     "بازی را با مبلغ (حداقل ۱۰) می‌سازی؛ مبلغ از کیفت کم می‌شود و یک کد و لینک می‌گیری.\nحریف با کد یا لینک قبول می‌کند و همان مبلغ را می‌گذارد.\nبرنده کل مجموع (۲ برابر مبلغ) را می‌گیرد.\nشانس برنده بر اساس امتیاز کاربران است (مثل سابقه کار، هک، زنجیره و پرستیژ) ولی همچنان تصادفی است."),
    ("fun", "🎰 سرگرمی ویژه و صندوق",
     "بخش سرگرمی‌های جانبی. هر بازی هزینه و جایزه خودش را دارد.",
     "سرگرمی ویژه: مینی‌بازی‌های جانبی. هر کدام در صفحه خودشان هزینه، شانس و جایزه را نشان می‌دهند.\nهر بازی در صفحه‌ی خودش هزینه و شرط را نشان می‌دهد."),
    ("cards", "🎴 کلکسیون کارت",
     "۲۰ کارت با سطح کمیابی مختلف جمع کن و جایزه بگیر.",
     "کارت‌ها: افسانه‌ای، حماسی، نایاب، معمولی و عادی.\nبا هک موفق حدود ۳٪ شانس دریافت کارت جدید داری.\nبا ۱۰ کارت جایزه ۳ هزار سکه و با ۲۰ کارت جایزه ۵۰ هزار سکه می‌گیری."),
    ("property", "🏠 املاک",
     "ملک بخر، اجاره‌اش را هر ۲۴ ساعت بگیر و مالیات دوره‌ای بپرداز.",
     "سه نوع ملک: آپارتمان (۲ هزار سکه، اجاره روزانه ۵۰)، ویلا (۱۰ هزار، ۳۰۰)، پنت‌هاوس (۲۵ هزار، ۸۰۰).\nاجاره هر ۲۴ ساعت قابل دریافت است؛ حداکثر ۷ روز یک‌جا.\nمالیات دوره‌ای بر اساس ارزش املاک گرفته می‌شود؛ اگر پول کم بیاوری، کسری به بدهی می‌رود و ملک ضبط نمی‌شود.\nفروش ملک نصف قیمت خرید را می‌دهد."),
    ("assets", "🏎 دارایی‌ها",
     "ماشین، موتور و دارایی‌های دیگر را خرید و نگهداری کن.",
     "دارایی‌ها را از منوی «🏎 دارایی‌ها» ببین و بخر. هزینه هر دارایی داخل همان صفحه نوشته شده است."),
    ("shop", "🎒 فروشگاه و آیتم‌ها",
     "خوراکی و دارو بخر تا انرژی و سلامتی پر کنی.",
     "همبرگر (۵۰ سکه، +۲۰ انرژی)، دارو (۲۰۰ سکه، +۵۰ سلامتی)، جعبه جادویی.\nبقیه آیتم‌ها در «🛒 آیتم‌ها» هستند.\nآیتم‌هایی که خریدی در «📦 اینونتوری» هستند."),
    ("life", "🐾 زندگی: انرژی، شادی، سلامتی",
     "انرژی و شادی کم می‌شوند. اگر صفر شوند بیهوش یا افسرده می‌شوی.",
     "استراحت، ورزش و تفریح انرژی و شادی را پر می‌کنند.\nانرژی صفر: بیهوشی و کاهش سلامتی.\nشادی صفر: افسردگی؛ برای خروج باید به بیمارستان بروی.\nسلامتی صفر: منوی اضطراری؛ از بیمارستان درمان کن.\nهاب بازی در این حالت فقط گزینه‌های ضروری را نشان می‌دهد."),
    ("pet", "🐾 حیوان خانگی",
     "یک حیوان بخر و هر ۵ روز غذا بده؛ وگرنه می‌میرد.",
     "حیوان‌ها: سگ (۱۵۰۰ سکه، +۸ شادی)، گربه (۱۲۰۰، +۶)، ماهی (۸۰۰، +۴)، خرگوش (۱۸۰۰، +۹)، همستر و بقیه.\nربات قبل از گرسنگی و مرگ اطلاع می‌دهد.\nاگر ۵ روز غذا ندهی، حیوان می‌میرد و می‌توانی یکی دیگر بخری."),
    ("achievements", "🏆 دستاوردها",
     "با کارهای مختلف دستاورد باز می‌شود و گاهی سکه جایزه می‌دهد.",
     "دستاوردها خودکار ثبت می‌شوند؛ مثل ۱۰ هک موفق، ۵ ملک، ۵ سطح ماینر.\nفهرست کامل را در منوی دستاوردها ببین."),
    ("clan", "🏴 کلن",
     "کلن بساز، صندوق مشترک داشته باش، سرباز بخر و به کلن‌های دیگر حمله کن.",
     "ساخت کلن و رزرو تگ (آیدی یکتا) ۵۰ هزار سکه هزینه دارد.\nواریز به صندوق هر عضو؛ برداشت فقط مالک یا لیدر.\nسرباز ۵۰۰ و تله ۸۰۰ سکه از صندوق. سرباز حمله و دفاع می‌کند؛ تله فقط دفاع.\nحمله هر ۳ ساعت فقط با مالک، لیدر یا معاون. غنیمت از صندوق حریف برداشته می‌شود.\nحمله‌ی متقابل، انتقام را از لیست حذف می‌کند."),
    ("leaderboard", "🏆 لیدر بورد",
     "جدول‌های رتبه‌بندی: ثروتمندترین، زنجیره، دعوت، هکرها، کارگرها.",
     "هر جدول جداگانه است؛ ثروتمندترین بر اساس مجموع کیف و بانک، زنجیره بر اساس روزهای متوالی.\nبرای دیدن رتبه‌ی خودت، همان جدول را باز کن."),
    ("invite", "🎁 دعوت دوستان",
     "لینک دعوتت را بفرست. تعداد دعوت‌های موفقت در لیدر بورد ثبت می‌شود.",
     "لینک دعوت را از منوی «🎁 دعوت» بگیر.\nجدول «دعوت موفق» در لیدر بورد تعداد دعوت‌های تو را نشان می‌دهد."),
    ("anon", "💌 پیام ناشناس",
     "به کاربر دیگر پیام ناشناس بفرست.",
     "آیدی گیرنده را بفرست و پیام را بنویس؛ گیرنده فرستنده را نمی‌بیند.\nپیام‌های ناشناس قوانین ضد اسپم دارند."),
    ("feedback", "⭐ نظر و پیشنهاد",
     "نظر یا پیشنهادت را برای سازنده بفرست.",
     "از دکمه‌های «⭐ ثبت نظر» و «💡 پیشنهادات» استفاده کن."),
    ("daily", "🎁 جایزه روزانه",
     "هر روز یک بار جایزه بگیر.",
     "جایزه روزانه هر ۲۴ ساعت یک بار قابل دریافت است."),
    ("spam", "🚫 ضد اسپم و قوانین",
     "پیام‌های خیلی زیاد در مدت کوتاه باعث مسدود موقت می‌شوند.",
     "اگر خیلی سریع پیام یا کلیک بفرستی، ربات برای مدت کوتاهی پاسخ نمی‌دهد."),
]

def _help_root_text(query=""):
    q = (query or "").strip()
    if q:
        hits = [t for t in _HELP_TOPICS if q in t[1] or q in t[2] or q in t[0]]
        if not hits:
            return "🔍 نتیجه‌ای نبود. از دکمه‌ها انتخاب کن."
        lines = ["🔍 نتایج:"]
        for t in hits:
            lines.append(f"• *{t[1]}* — {t[2]}")
        return chr(10).join(lines)
    lines = ["📖 *راهنمای بازی*", "یک بخش را انتخاب کن:"]
    for t in _HELP_TOPICS:
        lines.append(f"• {t[1]}")
    return chr(10).join(lines)

def _help_root_kb(query=""):
    kb = InlineKeyboardBuilder()
    q = (query or "").strip()
    topics = [t for t in _HELP_TOPICS if (not q) or q in t[1] or q in t[2] or q in t[0]] or list(_HELP_TOPICS)
    for t in topics:
        kb.button(t[1], callback_data=f"help_t_{t[0]}")
    kb.button("🔎 سرچ", callback_data="help_search")
    kb.button("بستن", callback_data="help_close")
    kb.adjust(2)
    return kb.as_markup()


GROUP_UI_OWNERS = {}  # (chat_id, message_id) -> user_id ؛ فقط صاحب منو بتواند دکمه‌ها را بزند

def _parse_int_amount(raw: str):
    """پارس عدد با پشتیبانی از کاما، ۱k، 2.5k، 1m و ارقام فارسی."""
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace("٬", "").replace(" ", "")
    if not s:
        return None
    mult = 1
    low = s.lower()
    if low.endswith("m") or low.endswith("م"):
        mult = 1_000_000
        s = s[:-1]
    elif low.endswith("k") or low.endswith("ک"):
        mult = 1_000
        s = s[:-1]
    try:
        s = convert(s, target=NumeralSystem.ENGLISH)
        if "." in s or "٫" in s:
            val = float(s.replace("٫", ".")) * mult
            return int(val)
        return int(float(s) * mult) if mult != 1 else int(s)
    except Exception:
        try:
            return int(float(s) * mult)
        except Exception:
            return None

def format_balance_text(u):
    coins = int(u.get('coins', 0) or 0)
    bank = int(u.get('bank', 0) or 0)
    return f"💰 کیف: {coins:,}\n🏦 بانک: {bank:,}\n📊 جمع: {coins + bank:,}"

def format_account_text(u, uid):
    name = (u.get('name') if u else None) or "بدون‌نام"
    if name == "temp":
        name = "ثبت‌نام‌نشده"
    lines = [f"👤 *{name}*", f"🆔 `{uid}`", format_balance_text(u or {})]
    now = time.time()
    prison_until = (u.get('prison_until', 0) or 0) if u else 0
    if prison_until > now:
        rem_m = max(1, int((prison_until - now) // 60) + 1)
        rem_h = rem_m // 60
        rem_m2 = rem_m % 60
        if rem_h:
            lines.append(f"🚔 زندان: {rem_h} ساعت و {rem_m2} دقیقه باقی")
        else:
            lines.append(f"🚔 زندان: {rem_m} دقیقه باقی")
    else:
        lines.append("🔓 آزاد (زندانی نیست)")
    return "\n".join(lines)

async def send_group_leaderboard(message, page=0, highlight_uid=None):
    per_page = 10
    async with db_pool.acquire() as conn:
        total = await conn.fetchval("SELECT COUNT(*) FROM users WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE") or 0
        rows = await conn.fetch(
            """SELECT user_id,name,coins,bank FROM users
               WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE
               ORDER BY coins DESC OFFSET $1 LIMIT $2""",
            page * per_page, per_page
        )
    pages = max(1, (int(total) + per_page - 1) // per_page)
    if page < 0 or page >= pages:
        return await message.reply(f"❌ این صفحه وجود نداره. تعداد صفحه‌ها: {pages}")
    text = f"🏆 *لیدر بورد کاربران (کیف پول)* | صفحه {page+1}/{pages}\n\n"
    for rank, row in enumerate(rows, start=page * per_page + 1):
        medal = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else "🎖"
        mark = " 👈" if highlight_uid and row['user_id'] == highlight_uid else ""
        text += f"{medal} {rank}. {row['name']} — 💰 {row['coins']:,}{mark}\n"
    text += "\n📌 ریپلای کن: «بعدی» | «قبلی» | «صفحه ۳»"
    sent = await message.reply(text)
    GROUP_LB_SESSIONS[(message.chat.id, sent.message_id)] = page
    return sent

async def send_my_leaderboard_page(message, uid):
    """صفحه لیدربوردی که کاربر در آن است."""
    per_page = 10
    rows = await dba(
            """SELECT user_id FROM users
               WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE
               ORDER BY coins DESC"""
        )
    ids = [r['user_id'] for r in rows]
    if uid not in ids:
        return await message.reply("❌ شما در لیدربورد نیستید. اول ثبت‌نام کنید.")
    rank = ids.index(uid) + 1
    page = (rank - 1) // per_page
    return await send_group_leaderboard(message, page, highlight_uid=uid)

async def try_delete_message(chat_id, message_id):
    try:
        deleter = getattr(bot, "delete_message", None)
        if callable(deleter):
            try:
                await deleter(chat_id=chat_id, message_id=message_id)
            except TypeError:
                await deleter(chat_id, message_id)
            return True
    except Exception as e:
        print(f"try_delete_message: {type(e).__name__}: {e}")
    return False

def build_group_help_kb():
    kb = InlineKeyboardBuilder()
    for k, s in HELP_SECTIONS.items():
        kb.button(s['title'], callback_data=f"ghelp_{k}")
    kb.button("🔙 بستن", callback_data="ghelp_close")
    kb.adjust(2)
    return kb.as_markup()

# ==================== کسب‌وکار ====================
async def business_shop_screen(cb):
    uid = cb.from_user.id
    rows = await dba("SELECT * FROM business_shops WHERE owner_id=$1 ORDER BY id", uid)
    kb = InlineKeyboardBuilder()
    for key, cfg in BUSINESS_SHOPS.items():
        if not any(r['shop_type'] == key for r in rows):
            kb.button(f"خرید {cfg['name']} ({cfg['price']:,})", callback_data=f"bshop_buy_{key}")
    for r in rows:
        kb.button(f"⚙️ مدیریت {BUSINESS_SHOPS[r['shop_type']]['name']}", callback_data=f"bshop_manage_{r['id']}")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
    if rows:
        lines = ["🏪 **کسب‌وکارهای شما**"]
        for r in rows:
            cfg = BUSINESS_SHOPS[r['shop_type']]
            income = int(cfg['income'] * (1 + .20*(r['level']-1) + .10*r['employees'] + .15*r['ad_level']))
            shop_tax = int(await get_bot_setting(f"business_tax_{r['shop_type']}", str(cfg['tax'])))
            lines.append(f"\n{cfg['name']} | سطح {r['level']}\n👥 کارمند: {r['employees']} | تبلیغ: {r['ad_level']}\n💰 درآمد ساعتی تقریبی: {income//168:,} | مالیات هفتگی: {shop_tax:,}")
        msg = "\n".join(lines)
    else:
        msg = "🏪 **مدیریت کسب‌وکار**\n\nهنوز مغازه‌ای نخریده‌ای."
    await safe_edit(cb, msg, kb.as_markup())

@dp.callback_query(F.data == "business_shop_menu")
async def business_shop_menu(cb):
    # کسب‌وکار قدیمی حذف شد → هدایت به شغل آزاد
    return await free_job_menu(cb)

@dp.callback_query(F.data.startswith("bshop_buy_"))
async def business_shop_buy(cb):
    key = cb.data.replace("bshop_buy_", "")
    if key not in BUSINESS_SHOPS: return await cb.answer("نوع نامعتبر.", show_alert=True)
    u = await get_user(cb.from_user.id); cfg = BUSINESS_SHOPS[key]
    if not u: return await cb.answer("ابتدا ثبت‌نام کن.", show_alert=True)
    if u.get("is_bankrupt"): return await cb.answer("📉 در وضعیت ورشکستگی هستید؛ خرید کسب‌وکار تا تسویه بدهی غیرفعال است.", show_alert=True)
    async with db_pool.acquire() as conn:
        exists = await conn.fetchval("SELECT 1 FROM business_shops WHERE owner_id=$1 AND shop_type=$2", cb.from_user.id, key)
        if exists: return await cb.answer("قبلاً خریدی.", show_alert=True)
        async with conn.transaction():
            row = await conn.fetchrow("UPDATE users SET coins=coins-$1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", cfg['price'], cb.from_user.id)
            if not row: return await cb.answer("سکه کافی نداری.", show_alert=True)
            now = time.time()
            await conn.execute("INSERT INTO business_shops(owner_id,shop_type,last_income_at,next_tax_at) VALUES($1,$2,$3,$4)", cb.from_user.id, key, now, now+604800)
    await cb.answer("خریداری شد!", show_alert=True)
    await business_shop_screen(cb)

@dp.callback_query(F.data.startswith("bshop_manage_"))
async def business_shop_manage(cb):
    try: sid = int(cb.data.rsplit("_",1)[1])
    except: return await cb.answer("شناسه نامعتبر.", show_alert=True)
    r = await dbr("SELECT * FROM business_shops WHERE id=$1 AND owner_id=$2", sid, cb.from_user.id)
    if not r: return await cb.answer("پیدا نشد.", show_alert=True)
    cfg = BUSINESS_SHOPS[r['shop_type']]
    hourly = int(cfg['income'] * (1 + .20*(r['level']-1) + .10*r['employees'] + .15*r['ad_level']) / 168)
    kb = InlineKeyboardBuilder()
    kb.button("👷 استخدام (۲,۰۰۰)", callback_data=f"bshop_hire_{sid}")
    kb.button("⬆️ ارتقا (۵,۰۰۰)", callback_data=f"bshop_upgrade_{sid}")
    kb.button("📣 تبلیغات (۳,۰۰۰)", callback_data=f"bshop_ad_{sid}")
    kb.button("🔙 کسب‌وکارها", callback_data="business_shop_menu").adjust(1)
    shop_tax = int(await get_bot_setting(f"business_tax_{r['shop_type']}", str(cfg['tax'])))
    await safe_edit(cb, f"{cfg['name']}\nسطح: {r['level']} | کارمند: {r['employees']} | تبلیغ: {r['ad_level']}\nدرآمد: {hourly:,} سکه/ساعت\nمالیات: {shop_tax:,} هفتگی", kb.as_markup())

async def business_shop_action(cb, action):
    try: sid = int(cb.data.rsplit("_",1)[1])
    except: return await cb.answer("شناسه نامعتبر.", show_alert=True)
    costs = {"hire": 2000, "upgrade": 5000, "ad": 3000}
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            r = await conn.fetchrow("SELECT * FROM business_shops WHERE id=$1 AND owner_id=$2 FOR UPDATE", sid, cb.from_user.id)
            if not r: return await cb.answer("پیدا نشد.", show_alert=True)
            if action == "hire" and r['employees'] >= 10: return await cb.answer("حداکثر ۱۰ کارمند.", show_alert=True)
            if action == "upgrade" and r['level'] >= 10: return await cb.answer("حداکثر سطح.", show_alert=True)
            if action == "ad" and r['ad_level'] >= 5: return await cb.answer("حداکثر تبلیغات.", show_alert=True)
            updated = await conn.fetchrow("UPDATE users SET coins=coins-$1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", costs[action], cb.from_user.id)
            if not updated: return await cb.answer("سکه کافی نداری.", show_alert=True)
            col = {"hire":"employees", "upgrade":"level", "ad":"ad_level"}[action]
            await conn.execute(f"UPDATE business_shops SET {col}={col}+1 WHERE id=$1", sid)
    await cb.answer("انجام شد.", show_alert=True)
    cb.data = f"bshop_manage_{sid}"
    await business_shop_manage(cb)

@dp.callback_query(F.data.startswith("bshop_hire_"))
async def business_shop_hire(cb): await business_shop_action(cb, "hire")
@dp.callback_query(F.data.startswith("bshop_upgrade_"))
async def business_shop_upgrade(cb): await business_shop_action(cb, "upgrade")
@dp.callback_query(F.data.startswith("bshop_ad_"))
async def business_shop_ad(cb): await business_shop_action(cb, "ad")

async def property_tax_loop():
    """مالیات هفتگی املاک؛ در صورت کسری، بدهی ثبت می‌شود و ملک ضبط نمی‌شود."""
    while True:
        await asyncio.sleep(3600)
        now = time.time()
        try:
            rows = await dba("SELECT user_id, properties, coins, next_property_tax_at FROM users WHERE name IS NOT NULL AND name!='temp' AND is_banned=FALSE AND properties!='[]'")
            for row in rows:
                due = float(row.get("next_property_tax_at") or 0)
                if due <= 0:
                    await update_user(row["user_id"], next_property_tax_at=now + 604800)
                    continue
                if now < due: continue
                try: props = json.loads(row.get("properties") or "[]")
                except Exception: props = []
                value = sum(PROPERTY_TYPES.get(pid, {}).get("price", 0) for pid in props)
                rate = float(await get_bot_setting("property_tax_rate", "1.0"))
                interval = int(await get_bot_setting("property_tax_interval", "604800"))
                interval = max(3600, min(interval, 365 * 86400))
                tax = max(0, int(value * max(0, min(rate, 20)) / 100))
                if tax <= 0:
                    await update_user(row["user_id"], next_property_tax_at=now + interval)
                    continue
                async with db_pool.acquire() as conn:
                    async with conn.transaction():
                        locked = await conn.fetchrow("SELECT coins, debt, next_property_tax_at FROM users WHERE user_id=$1 FOR UPDATE", row["user_id"])
                        if not locked or float(locked["next_property_tax_at"] or 0) > now: continue
                        coins = max(0, int(locked["coins"] or 0))
                        paid = min(coins, tax)
                        unpaid = tax - paid
                        await conn.execute("UPDATE users SET coins=coins-$1, debt=debt+$2, next_property_tax_at=$3 WHERE user_id=$4", paid, unpaid, now + interval, row["user_id"])
                await send_user_notification(row["user_id"],
                    f"🏠 **مالیات دوره‌ای املاک**\n\nارزش املاک: {value:,} سکه\nمالیات این دوره: {tax:,} سکه\nپرداخت‌شده: {paid:,}\nباقی‌مانده به بدهی: {unpaid:,}",
                    "taxes", f"property_tax:{int(due // interval)}")
        except Exception as e:
            print(f"property_tax_loop: {type(e).__name__}: {e}")


async def business_shop_income_tax_loop():

    return  # غیرفعال — کسب‌وکار حذف شد؛ درآمد فقط از شغل آزاد
    while True:
        await asyncio.sleep(3600)
        now = time.time()
        try:
            rows = await dba("SELECT * FROM business_shops")
            for r in rows:
                cfg = BUSINESS_SHOPS.get(r['shop_type'])
                if not cfg: continue
                async with db_pool.acquire() as conn:
                    async with conn.transaction():
                        locked = await conn.fetchrow("SELECT * FROM business_shops WHERE id=$1 FOR UPDATE", r['id'])
                        if not locked: continue
                        elapsed_hours = min(168, max(0, int((now-(locked['last_income_at'] or now))//3600)))
                        income_per_hour = cfg['income']/168 * (1 + .20*(locked['level']-1) + .10*locked['employees'] + .15*locked['ad_level'])
                        income = int(elapsed_hours * income_per_hour)
                        due = locked['next_tax_at'] or (now+604800)
                        tax_due = now >= due
                        if income:
                            await conn.execute("UPDATE users SET coins=coins+$1 WHERE user_id=$2", income, locked['owner_id'])
                        if tax_due:
                            shop_tax = int(await get_bot_setting(f"business_tax_{locked['shop_type']}", str(cfg['tax'])))
                            shop_tax = max(0, min(shop_tax, 1_000_000_000))
                            await conn.execute("UPDATE users SET coins=coins-$1 WHERE user_id=$2", shop_tax, locked['owner_id'])
                            due += 604800
                            await send_user_notification(locked['owner_id'], f"🧾 مالیات هفتگی {cfg['name']}: -{shop_tax:,}", "taxes", f"business_tax:{locked['id']}:{int(due // 604800)}")
                        await conn.execute("UPDATE business_shops SET last_income_at=$1,next_tax_at=$2 WHERE id=$3", now, due, locked['id'])
        except Exception as e:
            print(f"business_loop: {type(e).__name__}: {e}")

# ==================== APIها ====================
async def _fetch_json_or_text(url, params=None):
    timeout = aiohttp.ClientTimeout(total=API_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, params=params) as response:
            response.raise_for_status()
            body = await response.text()
            try: return json.loads(body)
            except: return body.strip()

def _extract_api_text(data):
    if isinstance(data, str): return data.strip()
    if isinstance(data, list):
        for item in data:
            v = _extract_api_text(item)
            if v: return v
        return ""
    if isinstance(data, dict):
        for key in ("result", "data", "joke", "text", "message", "content", "fal", "ghazal", "poem", "answer"):
            if key in data:
                v = _extract_api_text(data[key])
                if v: return v
        for v in data.values():
            if isinstance(v, (str, list, dict)):
                f = _extract_api_text(v)
                if f: return f
    return ""

async def get_joke_text(user_id):
    now = time.time(); last = JOKE_USER_LAST.get(user_id, 0)
    if now - last < 20:
        wait = max(1, int(20 - (now - last) + 0.999))
        raise TimeoutError(f"برای جوک بعدی {wait} ثانیه صبر کن.")
    lock = JOKE_USER_LOCKS.setdefault(user_id, asyncio.Lock())
    async with lock:
        now = time.time(); last = JOKE_USER_LAST.get(user_id, 0)
        if now - last < 20:
            wait = max(1, int(20 - (now - last) + 0.999))
            raise TimeoutError(f"برای جوک بعدی {wait} ثانیه صبر کن.")
        JOKE_USER_LAST[user_id] = now
        data = await _fetch_json_or_text("https://api.codebazan.ir/jok/")
        joke = _extract_api_text(data).strip()
        if not joke: raise ValueError("پاسخ API خالی بود")
        normalized = re.sub(r"\s+", " ", joke).strip().casefold()
        recent = JOKE_RECENT.setdefault(user_id, [])
        if normalized in recent: raise RuntimeError("این جوک اخیراً نمایش داده شده.")
        recent.append(normalized); del recent[:-20]
        return joke

async def get_hafez_text():
    now = time.time()
    if FAL_CACHE["text"] and now - FAL_CACHE["at"] < 60: return FAL_CACHE["text"]
    data = await _fetch_json_or_text("https://hafez-dxle.onrender.com/fal")
    text = _extract_api_text(data)
    if not text: raise ValueError("پاسخ API قابل خواندن نبود")
    FAL_CACHE.update(at=now, text=text); return text

async def get_navasan_data():
    now = time.time()
    if NAVASAN_CACHE["data"] is not None and now - NAVASAN_CACHE["at"] < 1800:
        return NAVASAN_CACHE["data"], True
    async with NAVASAN_LOCK:
        now = time.time()
        if NAVASAN_CACHE["data"] is not None and now - NAVASAN_CACHE["at"] < 1800:
            return NAVASAN_CACHE["data"], True
        api_key = (os.environ.get("NAVASAN_API_KEY") or os.environ.get("NAVASAN_TOKEN") or "").strip()
        if not api_key:
            if NAVASAN_CACHE["data"] is not None: return NAVASAN_CACHE["data"], False
            raise RuntimeError("کلید API تنظیم نشده")
        try:
            data = await _fetch_json_or_text("https://api.navasan.tech/latest/", {"api_key": api_key})
            if isinstance(data, dict) and isinstance(data.get("data"), dict): data = data["data"]
            if not isinstance(data, dict) or not data: raise ValueError("پاسخ نامعتبر")
            NAVASAN_CACHE.update(at=time.time(), data=data); return data, True
        except Exception:
            if NAVASAN_CACHE["data"] is not None: return NAVASAN_CACHE["data"], False
            raise

NAVASAN_LABELS = {
    "usd_sell": "دلار آزاد", "usd_buy": "دلار خرید", "eur": "یورو", "gbp": "پوند",
    "aed": "درهم", "aed_sell": "درهم فروش", "aed_buy": "درهم خرید", "try": "لیر",
    "gold_18": "طلای ۱۸ عیار", "gold18": "طلای ۱۸ عیار", "18ayar": "طلای ۱۸ عیار",
    "gold_24": "طلای ۲۴ عیار", "sekkeh": "سکه امامی", "bahar": "سکه بهار آزادی",
    "nim": "نیم‌سکه", "rob": "ربع‌سکه", "geram": "سکه گرمی", "gerami": "سکه گرمی",
    "bitcoin": "بیت‌کوین", "btc": "بیت‌کوین", "eth": "اتریوم", "ethereum": "اتریوم",
    "usd_usdt": "تتر", "usdt": "تتر",
    "dolar_harat_sell": "دلار هرات فروش", "dolar_harat_buy": "دلار هرات خرید",
    "usd_harat_sell": "دلار هرات فروش", "usd_harat_buy": "دلار هرات خرید",
    "harat_naghdi_sell": "هرات نقدی فروش", "harat_naghdi_buy": "هرات نقدی خرید",
    "abshodeh": "آبشده", "usd_farda_sell": "دلار فردایی فروش", "usd_farda_buy": "دلار فردایی خرید",
    "dirham_dubai": "درهم دبی", "cad": "دلار کانادا", "cad_cash": "دلار کانادا نقدی",
    "hav_cad_my": "حواله دلار کانادا",
}

def format_navasan_data(data):
    lines = ["📈 *آخرین نرخ‌ها*", ""]
    preferred = [
        "usd_sell", "usd_buy", "eur", "gbp", "aed", "aed_sell", "try",
        "gold_18", "18ayar", "sekkeh", "bahar", "nim", "rob", "gerami", "geram", "abshodeh",
        "bitcoin", "btc", "ethereum", "eth", "usd_usdt",
        "dolar_harat_sell", "harat_naghdi_sell", "harat_naghdi_buy",
        "usd_farda_sell", "usd_farda_buy", "dirham_dubai", "cad_cash", "hav_cad_my",
    ]
    seen_labels = set()
    ordered = [k for k in preferred if k in data]
    ordered += [k for k in data.keys() if str(k).lower() in NAVASAN_LABELS and k not in ordered]
    for key in ordered:
        label = NAVASAN_LABELS.get(str(key).lower())
        if not label or label in seen_labels:
            continue
        value = data[key]
        if isinstance(value, dict):
            raw = value.get("value", value.get("price", value.get("sell", value.get("rate", ""))))
        else:
            raw = value
        if raw in (None, ""):
            continue
        shown = raw
        try:
            num = float(str(raw).replace(",", ""))
            if num == int(num):
                shown = f"{int(num):,}"
            else:
                shown = f"{num:,.2f}"
        except (TypeError, ValueError):
            shown = str(raw)
        seen_labels.add(label)
        lines.append(f"• {label}: {shown}")
    if len(lines) == 2:
        return "⚠️ داده‌ای پیدا نشد."
    return "\n".join(lines)

# ==================== قابلیت‌های جدید ====================
TEHRAN_TZ = datetime.timezone(datetime.timedelta(hours=3, minutes=30))


def _today():
    return datetime.datetime.now(TEHRAN_TZ).strftime("%Y-%m-%d")


def ex_get(u):
    """ستون extra (JSON) هر کاربر: وسایل، افکت‌ها، بیمه، سهمیه‌ی روزانه و ..."""
    try:
        d = json.loads((u or {}).get("extra") or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


async def ex_save(uid, d):
    await update_user(uid, extra=json.dumps(d, ensure_ascii=False))


def daily_used(d, key):
    rec = (d.get("daily") or {}).get(key)
    return int(rec[1]) if rec and rec[0] == _today() else 0


def daily_inc(d, key):
    d.setdefault("daily", {})[key] = [_today(), daily_used(d, key) + 1]


def fx_active(u, name):
    return float((ex_get(u).get("fx") or {}).get(name, 0) or 0) > time.time()


def fx_multiplier(u, name):
    return 1.5 if (name == "income" and fx_active(u, name)) else 1.0


def _left_text(sec):
    sec = int(max(0, sec))
    if sec >= 3600:
        return f"{sec // 3600} ساعت و {(sec % 3600) // 60} دقیقه"
    return f"{sec // 60} دقیقه"


TIPS = [
    "اگر هر روز جایزه‌ی روزانه را بگیری، زنجیره‌ات بیشتر می‌شود و جایزه‌ی روزانه‌ات بزرگ‌تر!",
    "با رسیدن زنجیره به ۷ روز، ۵۰۰۰ سکه جایزه می‌گیری و هر ۷ روز بعد دوباره!",
    "بیمه ۴۸ ساعته ۷۰٪ خسارت هک را به تو برمی‌گرداند.",
    "فایروال شانس هک موفق علیه تو را کم می‌کند.",
    "حیوان خانگی‌ات را هر روز غذا بده؛ بعد از ۵ روز گرسنگی می‌میرد!",
    "موبایل و هدفون هر ۱٫۵ ساعت یک بار شادی و انرژی می‌دهند.",
    "با سفر در زمان هر ۲ روز یک بار انرژی‌ات پر و کولداون‌ها پاک می‌شود.",
    "بمب ساعتی گاهی شانسی به یک نفر می‌افتد؛ از «سرگرمی ویژه» زود پاسش بده!",
    "هر چه افراد بیشتری در سرقت بانک شرکت کنند، شانس موفقیت بیشتر است.",
    "دوستانت را دعوت کن؛ با هر دعوت موفق سکه می‌گیری.",
    "در درخت آرزوها، آرزوی «ثروت بادآورده» گاهی پول خوبی می‌دهد.",
    "عضویت در کانال رویدادها و گروه جایزه دارد؛ اگر خارج شوی جایزه کم می‌شود.",
    "سرمایه‌ات را در بانک نگه دار تا هر روز سود بگیری.",
    "سکه‌ات را بین بانک و سهام تقسیم کن تا ریسکت کم شود.",
]


def maybe_tip(p=0.12):
    return ("\n\n💡 *آیا می‌دانستید؟*\n" + random.choice(TIPS)) if random.random() < p else ""


GADGETS = {
    "mobile": {"name": "📱 موبایل", "price": 1500, "happy": 5, "energy": 0, "cd": 5400},
    "console": {"name": "🎮 کنسول بازی", "price": 4000, "happy": 10, "energy": 0, "cd": 7200},
    "headphone": {"name": "🎧 هدفون", "price": 2500, "happy": 6, "energy": 5, "cd": 5400},
}

EFFECTS = {
    "income": {"name": "💼 درآمد ۱٫۵ برابر", "price": 1500, "hours": 2, "desc": "درآمد کار ×۱٫۵"},
    "luck": {"name": "🍀 شانس طلایی", "price": 1000, "hours": 2, "desc": "شانس بیشتر در دارت/اسلات/آرزو/نبرد"},
}

INSURANCE_PRICE = 1000
INSURANCE_HOURS = 48
INSURANCE_REFUND = 0.7


def _back_hub():
    return InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="fun_hub").as_markup()


async def _guard(cb):
    """-> (u, None) یا (None, True) وقتی ادامه ممکن نیست."""
    if await is_spam(cb.from_user.id):
        await cb.answer("🚫 مسدود موقت!", show_alert=True); return None, True
    if not await check_registered(cb.from_user.id):
        await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True); return None, True
    u = await get_user(cb.from_user.id)
    if u.get("is_banned"):
        await cb.answer("🚫 مسدود.", show_alert=True); return None, True
    return u, None


async def _try_pay(uid, amount):
    return await dbr("UPDATE users SET coins = coins - $1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", int(amount), int(uid))


# ---------- مرکز سرگرمی و مزایا ----------
@dp.callback_query(F.data == "fun_hub")
async def fun_hub(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u)
    text = ("━━━━ 🎰 *سرگرمی ویژه* ━━━━\n\n"
            f"🎯 دارت: {5 - daily_used(d, 'dart')}/۵ باقی‌مانده\n"
            f"🎰 اسلات: {5 - daily_used(d, 'slot')}/۵ باقی‌مانده\n"
            f"⚡ نبرد برق‌آسا: {5 - daily_used(d, 'blitz')}/۵ باقی‌مانده\n"
            f"🌳 درخت آرزوها: {3 - daily_used(d, 'wish')}/۳ باقی‌مانده\n"
            "💣 بمب ساعتی: شانسی به یک نفر می‌افتد؛ باید سریع پاسش بدهی" + maybe_tip())
    kb = InlineKeyboardBuilder()
    kb.button("🎯 دارت", callback_data="dart_menu").button("🎰 اسلات", callback_data="slot_menu")
    kb.button("⚡ نبرد برق‌آسا", callback_data="blitz_menu").button("🌳 درخت آرزوها", callback_data="wish_menu")
    kb.button("🛡 بیمه و افکت", callback_data="perk_hub").button("⏳ سفر در زمان", callback_data="tt_menu")
    kb.button("💣 بمب ساعتی", callback_data="gbomb_menu")
    kb.button("🔙 بازگشت", callback_data="play_life").adjust(2, 2, 2, 1, 1)
    await safe_edit(cb, text, kb.as_markup())


@dp.callback_query(F.data == "perk_hub")
async def perk_hub(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u); now = time.time()
    ins = float(d.get("ins_until", 0) or 0)
    text = "━━━━ 🛡 *بیمه و افکت‌های ویژه* ━━━━\n\n"
    text += f"🛡 بیمه: {'✅ فعال، ' + _left_text(ins - now) + ' مانده' if ins > now else '❌ غیرفعال'}\n"
    for k, e in EFFECTS.items():
        t = float((d.get("fx") or {}).get(k, 0) or 0)
        text += f"{e['name']}: {'✅ ' + _left_text(t - now) + ' مانده' if t > now else '❌'}\n"
    kb = InlineKeyboardBuilder()
    kb.button("🛡 بیمه‌ی ۴۸ ساعته", callback_data="ins_menu").button("✨ افکت‌های ویژه", callback_data="fx_menu")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, text, kb.as_markup())


# ---------- بیمه ----------
@dp.callback_query(F.data == "ins_menu")
async def ins_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u); ins = float(d.get("ins_until", 0) or 0); now = time.time()
    text = (f"🛡 *بیمه*\n\nبا پرداخت {INSURANCE_PRICE:,} سکه، {INSURANCE_HOURS} ساعت بیمه می‌شوی؛ "
            f"اگر هک شوی {int(INSURANCE_REFUND*100)}٪ سکه‌ی دزدیده‌شده برمی‌گردد.\n\n"
            f"💰 موجودی: {u['coins']:,}\n" + (f"✅ بیمه فعال — {_left_text(ins - now)} مانده" if ins > now else "❌ بیمه نداری"))
    kb = InlineKeyboardBuilder()
    kb.button(f"🛒 خرید بیمه ({INSURANCE_PRICE:,})", callback_data="ins_buy").button("🔙 بازگشت", callback_data="perk_hub").adjust(1)
    await safe_edit(cb, text, kb.as_markup())


@dp.callback_query(F.data == "ins_buy")
async def ins_buy(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u); now = time.time()
    if float(d.get("ins_until", 0) or 0) > now:
        return await cb.answer("✅ بیمه‌ات هنوز فعال است.", show_alert=True)
    if not await _try_pay(u["user_id"], INSURANCE_PRICE):
        return await cb.answer(f"❌ نیاز به {INSURANCE_PRICE:,} سکه!", show_alert=True)
    d["ins_until"] = now + INSURANCE_HOURS * 3600
    await ex_save(u["user_id"], d)
    await cb.answer("✅ بیمه فعال شد!", show_alert=True)
    await ins_menu(cb)


# ---------- افکت‌های ویژه ----------
@dp.callback_query(F.data == "fx_menu")
async def fx_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u); now = time.time()
    text = f"✨ *افکت‌های ویژه*\n\n💰 موجودی: {u['coins']:,}\n\n"
    kb = InlineKeyboardBuilder()
    for k, e in EFFECTS.items():
        t = float((d.get("fx") or {}).get(k, 0) or 0)
        text += f"{e['name']} — {e['price']:,} سکه / {e['hours']} ساعت\n   {e['desc']}" + (f"\n   ✅ {_left_text(t - now)} مانده" if t > now else "") + "\n\n"
        kb.button(f"🛒 {e['name']} ({e['price']:,})", callback_data=f"fx_buy_{k}")
    kb.button("🔙 بازگشت", callback_data="perk_hub").adjust(1)
    await safe_edit(cb, text, kb.as_markup())


@dp.callback_query(F.data.startswith("fx_buy_"))
async def fx_buy(cb):
    u, stop = await _guard(cb)
    if stop: return
    k = cb.data.replace("fx_buy_", ""); e = EFFECTS.get(k)
    if not e: return await cb.answer("❌ نامعتبر!", show_alert=True)
    d = ex_get(u); now = time.time()
    if float((d.get("fx") or {}).get(k, 0) or 0) > now:
        return await cb.answer("✅ این افکت هنوز فعال است.", show_alert=True)
    if not await _try_pay(u["user_id"], e["price"]):
        return await cb.answer(f"❌ نیاز به {e['price']:,} سکه!", show_alert=True)
    d.setdefault("fx", {})[k] = now + e["hours"] * 3600
    await ex_save(u["user_id"], d)
    await cb.answer(f"✅ {e['name']} فعال شد!", show_alert=True)
    await fx_menu(cb)


# ---------- وسایل شخصی (موبایل/کنسول/هدفون) ----------
@dp.callback_query(F.data.startswith("gad_buy_"))
async def gad_buy(cb):
    u, stop = await _guard(cb)
    if stop: return
    k = cb.data.replace("gad_buy_", ""); g = GADGETS.get(k)
    if not g: return await cb.answer("❌ نامعتبر!", show_alert=True)
    d = ex_get(u)
    if k in (d.get("gad") or {}):
        return await cb.answer("✅ این وسیله را داری؛ در «دارایی‌ها» استفاده کن.", show_alert=True)
    if not await _try_pay(u["user_id"], g["price"]):
        return await cb.answer(f"❌ نیاز به {g['price']:,} سکه!", show_alert=True)
    d.setdefault("gad", {})[k] = 0
    await ex_save(u["user_id"], d)
    await track_mission(u["user_id"], "shop_count")
    await cb.answer(f"✅ {g['name']} به دارایی‌هایت اضافه شد!", show_alert=True)
    await items_shop_menu(cb)


@dp.callback_query(F.data.startswith("gad_use_"))
async def gad_use(cb):
    u, stop = await _guard(cb)
    if stop: return
    k = cb.data.replace("gad_use_", ""); g = GADGETS.get(k)
    d = ex_get(u)
    if not g or k not in (d.get("gad") or {}):
        return await cb.answer("❌ این وسیله را نداری!", show_alert=True)
    now = time.time(); last = float(d["gad"].get(k, 0) or 0)
    if now - last < g["cd"]:
        return await cb.answer(f"⏳ {_left_text(g['cd'] - (now - last))} دیگر!", show_alert=True)
    d["gad"][k] = now
    upd = {"happiness": min(100, (u.get("happiness") or 0) + g["happy"])}
    txt = f"{g['name']}\n😊 +{g['happy']} شادی"
    if g["energy"]:
        upd["energy"] = min(100, (u.get("energy") or 0) + g["energy"]); txt += f" | ⚡ +{g['energy']} انرژی"
    await update_user(u["user_id"], extra=json.dumps(d, ensure_ascii=False), **upd)
    await cb.answer(txt, show_alert=True)
    await assets_menu(cb)


# ---------- دارت ----------
@dp.callback_query(F.data == "dart_menu")
async def dart_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    left = 5 - daily_used(ex_get(u), "dart")
    kb = InlineKeyboardBuilder()
    if left > 0: kb.button("🎯 پرتاب دارت", callback_data="dart_throw")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, f"🎯 *دارت*\n\nبه هدف بزن و شانسی سکه ببر!\nباقی‌مانده‌ی امروز: {max(0, left)}/۵" + maybe_tip(0.1), kb.as_markup())


@dp.callback_query(F.data == "dart_throw")
async def dart_throw(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u)
    if daily_used(d, "dart") >= 5:
        return await cb.answer("⏳ سهمیه‌ی امروز تمام شد؛ فردا بیا!", show_alert=True)
    daily_inc(d, "dart")
    r = random.random() - (0.05 if fx_active(u, "luck") else 0)
    if r < 0.04: title, gain = "🎯🔥 *وسط هدف!*", random.randint(600, 1200)
    elif r < 0.16: title, gain = "🎯 *نزدیک وسط هدف!*", random.randint(150, 300)
    elif r < 0.50: title, gain = "🎯 *به هدف خورد!*", random.randint(40, 90)
    else: title, gain = "💨 *خطا رفت!*", 0
    if gain: await add_coins(u["user_id"], gain)
    await ex_save(u["user_id"], d)
    left = 5 - daily_used(d, "dart")
    kb = InlineKeyboardBuilder()
    if left > 0: kb.button("🔁 پرتاب دوباره", callback_data="dart_throw")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, f"{title}\n\n💰 {'+' + format(gain, ',') if gain else 'چیزی نبردی'}\nباقی‌مانده: {left}/۵", kb.as_markup())


# ---------- اسلات ----------
SLOT_SYMBOLS = {"🍒": 300, "🍋": 400, "🔔": 600, "⭐": 900, "💎": 1500, "7️⃣": 2500}


@dp.callback_query(F.data == "slot_menu")
async def slot_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    left = 5 - daily_used(ex_get(u), "slot")
    kb = InlineKeyboardBuilder()
    if left > 0: kb.button("🎰 بچرخان", callback_data="slot_spin")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, "🎰 *ماشین اسلات*\n\n۳ تا یکی = جایزه‌ی بزرگ\n۲ تا یکی = جایزه‌ی کوچک\nهیچ‌کدام = هیچی\n\n"
                        f"باقی‌مانده‌ی امروز: {max(0, left)}/۵", kb.as_markup())


@dp.callback_query(F.data == "slot_spin")
async def slot_spin(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u)
    if daily_used(d, "slot") >= 5:
        return await cb.answer("⏳ سهمیه‌ی امروز تمام شد؛ فردا بیا!", show_alert=True)
    daily_inc(d, "slot")
    syms = list(SLOT_SYMBOLS)
    reels = [random.choice(syms) for _ in range(3)]
    if fx_active(u, "luck") and random.random() < 0.08: reels = [reels[0]] * 3
    if len(set(reels)) == 1: gain = SLOT_SYMBOLS[reels[0]]; res = "🎉 *جکپات! هر سه یکی شد!*"
    elif len(set(reels)) == 2: gain = random.randint(40, 120); res = "✨ *دو تا مثل هم!*"
    else: gain = 0; res = "😶 *هیچ‌کدام یکی نبود*"
    if gain: await add_coins(u["user_id"], gain)
    await ex_save(u["user_id"], d)
    left = 5 - daily_used(d, "slot")
    kb = InlineKeyboardBuilder()
    if left > 0: kb.button("🔁 دوباره", callback_data="slot_spin")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, f"🎰 ┃ {' ┃ '.join(reels)} ┃\n\n{res}\n💰 {'+' + format(gain, ',') if gain else 'چیزی نبردی'}\nباقی‌مانده: {left}/۵", kb.as_markup())


# ---------- درخت آرزوها ----------
WISHES = [
    ("💰 ثروت بادآورده", "coins", (80, 500)), ("🍀 شانس", "coins", (50, 300)), ("🏆 موفقیت", "coins", (60, 350)),
    ("❤️ سلامتی", "health", 30), ("⚡ انرژی", "energy", 30), ("😊 شادی", "happy", 30),
    ("🎁 هدیه‌ی غیرمنتظره", "coins", (40, 400)), ("🌟 شهرت", "coins", (30, 250)),
    ("🏠 خانه‌ی نو", "coins", (50, 300)), ("✈️ سفر", "happy", 25), ("📚 دانش", "coins", (40, 200)), ("🕊 آرامش", "health", 20),
]


@dp.callback_query(F.data == "wish_menu")
async def wish_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    left = 3 - daily_used(ex_get(u), "wish")
    picks = random.sample(range(len(WISHES)), 5)
    kb = InlineKeyboardBuilder()
    if left > 0:
        for i in picks: kb.button(WISHES[i][0], callback_data=f"wish_pick_{i}")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(2, 2, 1, 1)
    await safe_edit(cb, f"🌳 *درخت آرزوها*\n\nیکی از آرزوها را انتخاب کن؛ شاید برآورده شود!\nباقی‌مانده‌ی امروز: {max(0, left)}/۳", kb.as_markup())


@dp.callback_query(F.data.startswith("wish_pick_"))
async def wish_pick(cb):
    u, stop = await _guard(cb)
    if stop: return
    try: i = int(cb.data.replace("wish_pick_", "")); name, kind, val = WISHES[i]
    except Exception: return await cb.answer("❌ نامعتبر!", show_alert=True)
    d = ex_get(u)
    if daily_used(d, "wish") >= 3:
        return await cb.answer("⏳ سهمیه‌ی امروز تمام شد؛ فردا بیا!", show_alert=True)
    daily_inc(d, "wish")
    p = 0.45 + (0.1 if fx_active(u, "luck") else 0)
    if random.random() < p:
        if kind == "coins":
            g = random.randint(*val); await add_coins(u["user_id"], g)
            res = f"🌳✨ از درخت شانس برایت پول آمد!\n💰 +{g:,}"
        elif kind == "health":
            await update_user(u["user_id"], health=min(100, (u.get("health") or 0) + val)); res = f"🌳✨ آرزویت برآورده شد!\n❤️ +{val} سلامتی"
        elif kind == "energy":
            await update_user(u["user_id"], energy=min(100, (u.get("energy") or 0) + val)); res = f"🌳✨ آرزویت برآورده شد!\n⚡ +{val} انرژی"
        else:
            await update_user(u["user_id"], happiness=min(100, (u.get("happiness") or 0) + val)); res = f"🌳✨ آرزویت برآورده شد!\n😊 +{val} شادی"
    else:
        res = "🌫 این بار آرزویت برآورده نشد... شاید دفعه‌ی بعد!"
    await ex_save(u["user_id"], d)
    kb = InlineKeyboardBuilder()
    if 3 - daily_used(d, "wish") > 0: kb.button("🌳 آرزوی بعدی", callback_data="wish_menu")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, f"{name}\n\n{res}\nباقی‌مانده: {3 - daily_used(d, 'wish')}/۳", kb.as_markup())


# ---------- نبرد برق‌آسا ----------
@dp.callback_query(F.data == "blitz_menu")
async def blitz_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    left = 5 - daily_used(ex_get(u), "blitz")
    kb = InlineKeyboardBuilder()
    if left > 0: kb.button("⚡ شروع نبرد", callback_data="blitz_fight")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, "⚡ *نبرد برق‌آسا*\n\nبا یک حریف شانسی می‌جنگی؛ برنده سکه می‌برد، بازنده می‌دهد.\n"
                        f"باقی‌مانده‌ی امروز: {max(0, left)}/۵", kb.as_markup())


@dp.callback_query(F.data == "blitz_fight")
async def blitz_fight(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u)
    if daily_used(d, "blitz") >= 5:
        return await cb.answer("⏳ سهمیه‌ی امروز تمام شد؛ فردا بیا!", show_alert=True)
    stake = min(random.choice([50, 100, 150, 200, 300]), max(0, u["coins"]))
    opp = await dbv("SELECT name FROM users WHERE user_id<>$1 AND name IS NOT NULL AND name<>'temp' AND COALESCE(is_banned,FALSE)=FALSE ORDER BY random() LIMIT 1", u["user_id"])
    opp = opp or "رقیب ناشناس"
    mine = random.randint(40, 100) + (5 if fx_active(u, "luck") else 0); theirs = random.randint(40, 100)
    daily_inc(d, "blitz")
    if mine > theirs:
        await add_coins(u["user_id"], stake); res = f"🏆 *بردی!* 💰 +{stake:,}"
    elif mine < theirs:
        await add_coins(u["user_id"], -stake); res = f"💀 *باختی!* 💸 -{stake:,}"
    else:
        res = "🤝 *مساوی شد!*"
    await ex_save(u["user_id"], d)
    left = 5 - daily_used(d, "blitz")
    kb = InlineKeyboardBuilder()
    if left > 0: kb.button("⚡ نبرد بعدی", callback_data="blitz_fight")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, f"⚡ *نبرد برق‌آسا*\n\n🥷 قدرت تو: {mine}\n🎭 حریف ({opp}): {theirs}\n\n{res}\nباقی‌مانده: {left}/۵", kb.as_markup())


# ---------- سفر در زمان ----------
TT_COOLDOWN = 172800


@dp.callback_query(F.data == "tt_menu")
async def tt_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u); last = float(d.get("tt_last", 0) or 0); left = TT_COOLDOWN - (time.time() - last)
    kb = InlineKeyboardBuilder()
    if left <= 0: kb.button("⏳ سفر در زمان", callback_data="tt_do")
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, "⏳ *سفر در زمان*\n\nانرژی‌ات پر می‌شود و کولدون‌های استراحت، ورزش، تفریح، صندوق، شیفت شب، سرقت و وسایل شخصی پاک می‌شود.\n"
                        "هر ۲ روز یک بار.\n\n" + ("✅ آماده است!" if left <= 0 else f"⏳ {_left_text(left)} دیگر"), kb.as_markup())


@dp.callback_query(F.data == "tt_do")
async def tt_do(cb):
    u, stop = await _guard(cb)
    if stop: return
    d = ex_get(u); now = time.time()
    if now - float(d.get("tt_last", 0) or 0) < TT_COOLDOWN:
        return await cb.answer("⏳ هنوز زود است!", show_alert=True)
    d["tt_last"] = now
    for k in list((d.get("gad") or {}).keys()): d["gad"][k] = 0
    await update_user(u["user_id"], energy=100, last_rest_time=0, last_sport_time=0, last_fun_time=0, last_gift_box=0,
                      last_night_shift=0, last_heist_time=0, last_bot_game_time=0, extra=json.dumps(d, ensure_ascii=False))
    await update_life_game(cb, "⏳ **سفر در زمان!**\n⚡ انرژی پر شد و کولدون‌ها پاک شد.")


# ---------- عضویت در کانال رویدادها / گروه / کانال اصلی با جایزه و جریمه ----------
MEM_TARGETS = {
    "main": {"chat": CHANNEL_ID, "name": "📣 کانال اصلی", "reward": 200, "inviter": 50},
    "events": {"chat": ACTIVITIES_CHANNEL_ID, "name": "🎉 کانال رویدادها", "reward": 500, "inviter": 100},
    "group": {"chat": GROUP_ID, "name": "👥 گروه", "reward": 300, "inviter": 75},
}


async def chat_member_status(chat, uid):
    """True عضو · False عضو نیست · None نامشخص (خطای شبکه/API؛ جریمه نمی‌شود)."""
    try:
        m = await bot.get_chat_member(chat_id=chat, user_id=uid)
        return m.status in ("member", "administrator", "creator", "restricted")
    except Exception as e:
        s = str(e).lower()
        if any(w in s for w in ("not found", "participant", "not a member", "left", "kicked")):
            return False
        print(f"member status {chat}/{uid}: {type(e).__name__}: {e}")
        return None


async def ensure_feature_tables():
    async with db_pool.acquire() as conn:
        await conn.execute("""CREATE TABLE IF NOT EXISTS member_rewards (
            user_id BIGINT, target TEXT, paid BIGINT DEFAULT 0, state TEXT DEFAULT 'active',
            miss INTEGER DEFAULT 0, inviter_id BIGINT, inviter_paid BIGINT DEFAULT 0, ts DOUBLE PRECISION,
            PRIMARY KEY (user_id, target))""")
        await conn.execute("""CREATE TABLE IF NOT EXISTS web_group_messages (
            id BIGINT PRIMARY KEY, data TEXT, ts DOUBLE PRECISION)""")
        await conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        await conn.execute("""CREATE TABLE IF NOT EXISTS web_notifications (
            id BIGSERIAL PRIMARY KEY, eid BIGINT, text TEXT, ts DOUBLE PRECISION)""")
        await conn.execute("ALTER TABLE web_notifications ADD COLUMN IF NOT EXISTS kind TEXT DEFAULT 'n'")
        await conn.execute("CREATE INDEX IF NOT EXISTS web_notifications_eid ON web_notifications (eid, id)")
        await conn.execute("""CREATE TABLE IF NOT EXISTS global_bomb (
            id INT PRIMARY KEY, holder BIGINT, prev BIGINT, end_at DOUBLE PRECISION DEFAULT 0,
            passes INT DEFAULT 0, active BOOLEAN DEFAULT FALSE, next_spawn DOUBLE PRECISION DEFAULT 0)""")
        await conn.execute("INSERT INTO global_bomb (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        await conn.execute("UPDATE users SET max_streak = GREATEST(COALESCE(max_streak,0), COALESCE(streak,0))")


@dp.callback_query(F.data == "mem_claim")
async def mem_claim(cb):
    u, stop = await _guard(cb)
    if stop: return
    uid = u["user_id"]
    if uid >= WEB_LOCAL_UID_BASE:
        return await cb.answer("این بخش برای حساب بله است.", show_alert=True)
    lines = []; total = 0
    for key, t in MEM_TARGETS.items():
        st = await chat_member_status(t["chat"], uid)
        row = await dbr("SELECT * FROM member_rewards WHERE user_id=$1 AND target=$2", uid, key)
        if st is None:
            lines.append(f"⚠️ {t['name']}: الان بررسی نشد؛ بعداً دوباره بزن."); continue
        if not st:
            lines.append(f"❌ {t['name']}: عضو نیستی"); continue
        if row:
            lines.append(f"✅ {t['name']}: قبلاً جایزه گرفته‌ای"); continue
        inviter = u.get("inviter_id")
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                inv = await conn.fetchrow("SELECT inviter_id FROM invites WHERE invitee_id=$1 AND status IN ('active','pending')", uid)
                inviter_id = int(inv["inviter_id"]) if inv else None
                ins = await conn.fetchrow("INSERT INTO member_rewards (user_id, target, paid, state, inviter_id, inviter_paid, ts) "
                                          "VALUES ($1,$2,$3,'active',$4,$5,$6) ON CONFLICT DO NOTHING RETURNING user_id",
                                          uid, key, t["reward"], inviter_id, t["inviter"] if inviter_id else 0, time.time())
                if ins:
                    await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", t["reward"], uid)
                    if inviter_id:
                        await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", t["inviter"], inviter_id)
        if ins:
            total += t["reward"]; lines.append(f"🎁 {t['name']}: +{t['reward']:,} سکه")
            if inviter_id:
                _safe_bg(bot.send_message(inviter_id, f"🎉 دعوت‌شده‌ات در {t['name']} عضو شد: +{t['inviter']:,} سکه"))
    await cb.answer(f"💰 جمع جایزه: {total:,}" if total else "ℹ️ جایزه‌ی جدیدی نبود", show_alert=True)
    await social_links(cb)


async def _member_penalize(row, t, uid):
    """خروج از کانال/گروه: کسر جایزه (از خودش و دعوت‌کننده). اتمیک با claim روی state."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            claimed = await conn.fetchrow("UPDATE member_rewards SET state='left' WHERE user_id=$1 AND target=$2 AND state='active' RETURNING paid, inviter_id, inviter_paid", uid, row["target"])
            if not claimed:
                return
            await conn.execute("UPDATE users SET coins = coins - $1 WHERE user_id=$2", int(claimed["paid"]), uid)
            if claimed["inviter_id"] and claimed["inviter_paid"]:
                await conn.execute("UPDATE users SET coins = coins - $1 WHERE user_id=$2", int(claimed["inviter_paid"]), int(claimed["inviter_id"]))
    await send_user_notification(uid, f"⚠️ از {t['name']} خارج شدی؛ جایزه‌ی عضویت ({int(claimed['paid']):,} سکه) کم شد. اگر برگردی، دوباره برمی‌گردد.", "gifts", f"mem_left:{row['target']}:{int(time.time()//3600)}")
    if claimed["inviter_id"] and claimed["inviter_paid"]:
        await send_user_notification(int(claimed["inviter_id"]), f"⚠️ دعوت‌شده‌ات از {t['name']} خارج شد: -{int(claimed['inviter_paid']):,} سکه.", "gifts", f"mem_inv_left:{uid}:{row['target']}:{int(time.time()//3600)}")


async def _member_restore(row, t, uid):
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            claimed = await conn.fetchrow("UPDATE member_rewards SET state='active', miss=0 WHERE user_id=$1 AND target=$2 AND state='left' RETURNING paid, inviter_id, inviter_paid", uid, row["target"])
            if not claimed:
                return
            await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", int(claimed["paid"]), uid)
            if claimed["inviter_id"] and claimed["inviter_paid"]:
                await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", int(claimed["inviter_paid"]), int(claimed["inviter_id"]))
    await send_user_notification(uid, f"🎉 دوباره عضو {t['name']} شدی؛ {int(claimed['paid']):,} سکه برگشت!", "gifts", f"mem_back:{row['target']}:{int(time.time()//3600)}")
    if claimed["inviter_id"] and claimed["inviter_paid"]:
        await send_user_notification(int(claimed["inviter_id"]), f"🎉 دعوت‌شده‌ات به {t['name']} برگشت: +{int(claimed['inviter_paid']):,} سکه.", "gifts", f"mem_inv_back:{uid}:{row['target']}:{int(time.time()//3600)}")


async def membership_watch_loop():
    """هر ۵ دقیقه: خروج → کسر جایزه (بعد از ۲ بررسی منفی پشت‌سرهم) · بازگشت → برگشت جایزه."""
    await asyncio.sleep(90)
    while True:
        try:
            rows = await dba("SELECT * FROM member_rewards ORDER BY ts LIMIT 3000")
            for row in rows:
                t = MEM_TARGETS.get(row["target"]); uid = int(row["user_id"])
                if not t or uid >= WEB_LOCAL_UID_BASE:
                    continue
                st = await chat_member_status(t["chat"], uid)
                await asyncio.sleep(0.05)
                if st is None:
                    continue
                if row["state"] == "active":
                    if st is False:
                        if int(row["miss"] or 0) >= 1:
                            await _member_penalize(row, t, uid)
                        else:
                            await dbx("UPDATE member_rewards SET miss=1 WHERE user_id=$1 AND target=$2", uid, row["target"])
                    elif int(row["miss"] or 0):
                        await dbx("UPDATE member_rewards SET miss=0 WHERE user_id=$1 AND target=$2", uid, row["target"])
                elif row["state"] == "left" and st is True:
                    await _member_restore(row, t, uid)
        except Exception as e:
            print(f"membership_watch_loop: {type(e).__name__}: {e}")
        await asyncio.sleep(300)


async def invite_return_loop():
    """دعوت‌شده‌ای که از کانال اصلی خارج و جریمه شده بود، اگر برگشت: جریمه به دعوت‌کننده برمی‌گردد."""
    await asyncio.sleep(120)
    while True:
        try:
            failed = await dba("SELECT invitee_id, inviter_id FROM invites WHERE status='failed' LIMIT 2000")
            for inv in failed:
                if await check_membership(inv["invitee_id"]) is True:
                    async with db_pool.acquire() as conn:
                        async with conn.transaction():
                            ok = await conn.fetchval("UPDATE invites SET status='active' WHERE invitee_id=$1 AND status='failed' RETURNING invitee_id", inv["invitee_id"])
                            if ok:
                                await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", INVITE_PENALTY, inv["inviter_id"])
                    if ok:
                        await send_user_notification(inv["inviter_id"], f"🎉 دعوت‌شده‌ات به کانال اصلی برگشت: +{INVITE_PENALTY} سکه برگشت.", "gifts", f"invite_back:{inv['invitee_id']}:{int(time.time()//3600)}")
                await asyncio.sleep(0.05)
        except Exception as e:
            print(f"invite_return_loop: {type(e).__name__}: {e}")
        await asyncio.sleep(600)


# ---------- ثبت نظر ----------
RATE_TEXT = ("⭐ *ثبت نظر*\n\n"
             "دامبل:\n[ثبت نظر در دامبل](https://ble.ir/dumbbellbot?start=bot_Shabihsaz_zendegi_bot)\n"
             "بازو استور:\n[ثبت نظر در بازو استور](https://ble.ir/BazooStoreBot?start=rate_Shabihsaz_zendegi_bot)\n"
             "در اینجا برای ربات نظر ثبت کنید.")


def _rate_kb():
    kb = InlineKeyboardBuilder()
    kb.button("⭐ دامبل", url="https://ble.ir/dumbbellbot?start=bot_Shabihsaz_zendegi_bot")
    kb.button("⭐ بازو استور", url="https://ble.ir/BazooStoreBot?start=rate_Shabihsaz_zendegi_bot")
    kb.button("🔙 بازگشت", callback_data="main_menu").adjust(1)
    return kb.as_markup()


@dp.callback_query(F.data == "rate_bot")
async def rate_bot_cb(cb):
    await safe_edit(cb, RATE_TEXT, _rate_kb())


@dp_private_message(F.text.in_({"⭐ ثبت نظر", "ثبت نظر"}))
async def reply_rate_bot(message: Message):
    await message.answer(RATE_TEXT, reply_markup=_rate_kb())


# ---------- فیلتر فحش و لینک ----------
_BAD = {"mtime": 0, "check": 0, "sub": [], "subset": set(), "tok": set(), "ob3": set(), "ob2": set(), "allow": set(), "phrases": []}
_AR_MAP = str.maketrans({"ي": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "أ": "ا", "إ": "ا", "ؤ": "و", "ئ": "ی", "ى": "ی"})   # «آ» عمداً تبدیل نمی‌شود: «آن» با «ان» فرق دارد
_STRIP = re.compile("[\u064b-\u065f\u0670\u0640\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
# کلمه‌هایی که در فارسی روزمره هم کاربرد دارند: فقط به‌صورت «کلمه‌ی کامل» گرفته می‌شوند، نه داخل کلمه‌ی دیگر
_TOKEN_ONLY = {"کردن", "جنسی", "فارس", "رشتی", "جوون", "کلفت", "باسن", "احمق", "ابله", "الاغ", "انگل", "خبیث", "اسکل", "اسگل",
               "خرفت", "ملنگ", "دلقک", "شغال", "زالو", "هرزه", "جفنگ", "ناکس", "پلشت", "قرتی", "گشاد", "نعشه", "لاشی", "اسبی",
               "گاوی", "لختی",
               "ریدن", "ریدی", "ریدم", "بمال", "الاق", "زارت", "بکنش", "کردن", "ساکر", "رشتی"}
_OBSCENE3 = {"کیر", "کون", "کوس", "سکس", "گوه", "شاش", "کوص", "جکس", "چسو"}     # با پسوند هم گرفته می‌شوند (کیرم، کونت)
_OBSCENE2 = {"کس", "کص", "چس", "کث"}
_SUF3 = {"م", "ت", "ش", "ی", "ا", "ه", "و", "ها", "ام", "ات", "اش", "مو", "تو", "شو", "مون", "تون", "شون", "ای", "ان", "ن", "نی", "ید", "یم", "تم", "شم"}
_SUF2 = {"م", "ت", "ش", "مو", "تو", "شو", "ها", "ام", "ات", "اش"}
_CTX_PREV = {"هیچ", "هر", "یک", "چند", "چه", "همه", "اون", "آن", "این", "کدوم", "کدام"}
# کلمه‌های خنثی که در فایل هم باشند، جمله‌های عادی را نباید ببندند (با کلید "block_always" در data.json می‌شود دوباره بستشان)
_DEFAULT_ALLOW = {"کردن", "اسب", "فارس", "رشتی", "ترک", "عرب", "گاو", "کرم", "جنسی", "ماچ", "دوستدختر", "دوستپسر"}


def _norm_fa(s):
    return _STRIP.sub("", str(s or "").lower().translate(_AR_MAP))


def _letters(s):
    return "".join(ch for ch in s if ch.isalpha())


def _load_bad_words():
    now = time.time()
    if now - _BAD["check"] < 60:
        return
    _BAD["check"] = now
    path = os.path.join(os.path.dirname(os.path.abspath(globals().get("__file__") or "app.py")), "data.json")
    try:
        mt = os.path.getmtime(path)
        if mt == _BAD["mtime"]:
            return
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        def prep(lst):
            return [w for w in (_letters(_norm_fa(x)) for x in (lst or []) if isinstance(x, str)) if len(w) >= 2]
        raw_words = [x for x in (data.get("word") if isinstance(data, dict) else data) or [] if isinstance(x, str)]
        block_always = set(prep(data.get("block_always"))) if isinstance(data, dict) else set()
        phrases = sorted({_letters(_norm_fa(x)) for x in raw_words if len(x.split()) > 1}, key=len, reverse=True)
        words = prep([x for x in raw_words if len(x.split()) == 1])
        extra_tok = set(prep(data.get("token_only"))) if isinstance(data, dict) else set()
        _BAD["allow"] = (set(prep(data.get("allow"))) if isinstance(data, dict) else set()) | (_DEFAULT_ALLOW - block_always)
        _BAD["phrases"] = [p for p in phrases if len(p) >= 5 and p not in _BAD["allow"]]
        tok_only = {w for w in words if w in _TOKEN_ONLY or w in extra_tok} | extra_tok
        _BAD["sub"] = sorted({w for w in words if len(w) >= 4 and w not in tok_only}, key=len, reverse=True)
        _BAD["subset"] = set(_BAD["sub"])
        _BAD["tok"] = {w for w in words if len(w) < 4 or w in tok_only} | extra_tok
        _BAD["ob3"] = {w for w in words if w in _OBSCENE3}
        _BAD["ob2"] = {w for w in words if w in _OBSCENE2}
        _BAD["mtime"] = mt
        print(f"[BADWORDS] loaded {len(words)} words ({len(_BAD['sub'])} substring, {len(_BAD['tok'])} whole-word)")
    except FileNotFoundError:
        _BAD["mtime"] = 0
    except Exception as e:
        print(f"bad words load: {type(e).__name__}: {e}")


def _bad_allowed(i, toks):
    t = toks[i]; prev = toks[i - 1] if i > 0 else ""; nxt = toks[i + 1] if i + 1 < len(toks) else ""
    if t in ("مدیر", "مدیری", "مدیران", "مدیریت"):
        return True
    if t in _BAD["allow"]:
        return True
    if t in ("کس", "کث") and (prev in _CTX_PREV or nxt in ("دیگر", "دیگری", "دیگه")):
        return True          # «هیچ کس»، «هر کس»
    if t == "ان" and nxt.startswith(("شا", "شل")):
        return True          # «ان شاءالله»
    return False


def _bad_hit(c, i, merged):
    """c یک «کلمه» (بدون نویسه‌های اضافه) است."""
    if c in _BAD["allow"]:
        return False
    for w in _BAD["sub"]:                 # داخل همان کلمه (ستاره/نقطه/کشیده بین حروف قبلاً حذف شده)
        if w in c:
            return True
    if len(c) >= 4:                       # نوشتن برعکس: فقط وقتی کل کلمه برعکسِ یک فحش باشد
        r = c[::-1]
        if r in _BAD["tok"] or r in _BAD["subset"]:
            return True
    if c in _BAD["tok"] and not _bad_allowed(i, merged):
        return True
    for w in _BAD["ob3"]:
        if c.startswith(w) and c[len(w):] in _SUF3:
            return True
    for w in _BAD["ob2"]:
        if c.startswith(w) and c[len(w):] in _SUF2 and not _bad_allowed(i, merged):
            return True
    return False


def has_profanity(text):
    """فحش حتی با نویسه‌های اضافه (سل*ام)، حروف جدا (ک ی ر)، کشیده‌نویسی، یا نوشتن برعکس شناسایی می‌شود.
    تطبیق فقط داخل هر کلمه انجام می‌شود (نه بین کلمه‌ها) و کلمه‌های رایج فقط به‌صورت کلمه‌ی کامل گرفته می‌شوند."""
    _load_bad_words()
    if not text or not (_BAD["sub"] or _BAD["tok"]):
        return False
    n = _norm_fa(text)
    toks = [t for t in (_letters(x) for x in re.split(r"\s+", n) if x) if t]
    if not toks:
        return False
    merged = []; run = ""
    for t in toks:                        # حروف جدا: «ک ی ر» → «کیر»
        if len(t) == 1:
            run += t
        else:
            if run: merged.append(run); run = ""
            merged.append(t)
    if run: merged.append(run)
    cands = list(merged)
    for a, b in zip(merged, merged[1:]):  # «سل ام» → «سلام» (وقتی یکی از دو بخش کوتاه است)
        if len(a) <= 2 or len(b) <= 2:
            cands.append(a + b)
    for i, c in enumerate(cands):
        if _bad_hit(c, min(i, len(merged) - 1), merged):
            return True
    if _BAD["phrases"]:                   # عبارت‌های چندکلمه‌ای (مثل «سگ تو روحت»)
        joined = "".join(toks)
        for p in _BAD["phrases"]:
            if p in joined or p in joined[::-1]:
                return True
    return False


_LINK_RE = re.compile(r"(https?://|www\.|t\.me/|ble\.ir|eitaa\.com|telegram\.me|et\.me/|@[A-Za-z0-9_]{4,}|"
                      r"\b[a-z0-9-]{2,}\.(com|ir|org|net|me|io|ly|xyz|info|app|link|co)\b)", re.I)


_SETTINGS = {}

def link_lock_on():
    return _SETTINGS.get("link_lock", "1") == "1"

async def load_settings():
    try:
        for r in await dba("SELECT key, value FROM app_settings"):
            _SETTINGS[r["key"]] = r["value"]
    except Exception as e:
        print(f"load_settings: {type(e).__name__}: {e}")

async def set_setting(k, v):
    _SETTINGS[k] = v
    await dbx("INSERT INTO app_settings (key, value) VALUES ($1,$2) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value", k, v)

PROFANITY_BALE_GROUP = 4583511027     # ضدفحش بله فقط در همین گروه کار می‌کند


def has_link(text):
    return bool(text and _LINK_RE.search(str(text)))


# ---------- بانک: سود ساده‌ی روزانه با نمایش پایدار ----------
BANK_RATE = 0.01


async def bank_settle(uid):
    """سود ۱٪ روزانه روی «پول اصلی» در extra['bank_acc'] جمع می‌شود و با باز/بستن منو یا لغو برداشت هرگز صفر نمی‌شود."""
    u = await get_user(uid)
    if not u:
        return None
    d = ex_get(u)
    bank = int(u.get("bank") or 0); acc = int(d.get("bank_acc", 0) or 0); days_tot = int(d.get("bank_days", 0) or 0)
    now = time.time(); last = float(u.get("last_bank_interest") or 0)
    upd = {}
    if bank <= 0:
        if last != 0:
            upd["last_bank_interest"] = 0       # بدون پول اصلی، شمارش سود متوقف است؛ سود جمع‌شده می‌ماند
    else:
        if last <= 0:
            upd["last_bank_interest"] = now
        else:
            days = int((now - last) // 86400)
            if days >= 1:
                acc += int(bank * BANK_RATE * days); days_tot += days
                d["bank_acc"] = acc; d["bank_days"] = days_tot
                upd["last_bank_interest"] = last + days * 86400
                upd["extra"] = json.dumps(d, ensure_ascii=False)
    if upd:
        await update_user(uid, **upd)
    return {"bank": bank, "acc": acc, "days": days_tot, "last": upd.get("last_bank_interest", last)}


def bank_summary_text(u, coins_text):
    d = ex_get(u)
    bank = int(u.get("bank") or 0); acc = int(d.get("bank_acc", 0) or 0); days = int(d.get("bank_days", 0) or 0)
    last = float(u.get("last_bank_interest") or 0)
    nxt = ""
    if bank > 0 and last > 0:
        h = max(0, int((86400 - ((time.time() - last) % 86400)) // 3600))
        nxt = f"\n⏳ سود بعدی: +{int(bank * BANK_RATE):,} تا {h} ساعت دیگر (۱٪ پول اصلی در روز)"
    elif bank <= 0:
        nxt = "\nℹ️ با واریز پول، سود ۱٪ روزانه شروع می‌شود."
    return (f"🏦 **بانک**\n💵 کیف: {coins_text}\n"
            "━━━━━━━━━━━━━━\n"
            f"💰 پول اصلی شما: {bank:,}\n"
            f"📈 سود شما بعد از {days} روز: +{acc:,}\n"
            f"🏛 جمع پول در بانک: {bank + acc:,}\n"
            "━━━━━━━━━━━━━━" + nxt)


async def bank_deposit_do(uid, amt):
    await bank_settle(uid)
    row = await dbr("UPDATE users SET coins = coins - $1, bank = bank + $1 WHERE user_id=$2 AND coins >= $1 RETURNING bank", amt, uid)
    if not row:
        return False, "❌ سکه‌ی کافی در کیف نداری."
    u = await get_user(uid)
    if float(u.get("last_bank_interest") or 0) <= 0:
        await update_user(uid, last_bank_interest=time.time())
    return True, f"✅ {amt:,} سکه واریز شد.\n🏛 جمع پول در بانک: {int(row['bank']) + int(ex_get(u).get('bank_acc', 0) or 0):,}"


async def bank_withdraw_do(uid, amt):
    await bank_settle(uid)
    u = await get_user(uid); d = ex_get(u)
    acc = int(d.get("bank_acc", 0) or 0); bank = int(u.get("bank") or 0)
    if amt > bank + acc:
        return False, f"❌ فقط {bank + acc:,} سکه در بانک داری."
    from_acc = min(acc, amt); from_p = amt - from_acc      # اول از سود، بعد از پول اصلی
    row = await dbr("UPDATE users SET bank = bank - $1, coins = coins + $2 WHERE user_id=$3 AND bank >= $1 RETURNING bank", from_p, amt, uid)
    if not row:
        return False, "❌ برداشت انجام نشد."
    acc -= from_acc
    d["bank_acc"] = acc
    if acc <= 0:
        d["bank_acc"] = 0; d["bank_days"] = 0
    upd = {"extra": json.dumps(d, ensure_ascii=False)}
    if int(row["bank"]) <= 0:
        upd["last_bank_interest"] = 0
    await update_user(uid, **upd)
    return True, f"✅ {amt:,} سکه برداشت شد.\n🏛 باقی‌مانده در بانک: {int(row['bank']) + acc:,}"


# ---------- انتخاب هدف: آیدی / نام / پیام فوروارد‌شده ----------
TARGET_STATES = {"awaiting_transfer_id", "awaiting_anon_id", "awaiting_hack_target_id", "awaiting_bounty_target", "awaiting_bomb_target"}
TARGET_HINT = "\n\n↪️ آیدی عددی، نام بازیکن، یا یک پیام فوروارد‌شده از او را بفرست. (در وب: روی پیام او در گروه بزن و «🎯 انتخاب به‌عنوان هدف» را بزن.)"


def forwarded_user_id(message):
    """شناسه‌ی فرستنده‌ی پیام فوروارد‌شده (اگر مخفی نباشد)."""
    try:
        u = getattr(message, "forward_from", None)
        if u is not None and getattr(u, "id", None):
            return int(u.id)
        fo = getattr(message, "forward_origin", None)
        for a in ("sender_user", "user"):
            u = getattr(fo, a, None) if fo is not None else None
            if u is not None and getattr(u, "id", None):
                return int(u.id)
    except Exception:
        pass
    return None


def forwarded_hidden(message):
    return bool(getattr(message, "forward_sender_name", None)) and forwarded_user_id(message) is None


async def find_uid_by_name(name):
    name = (name or "").strip()
    if not name or len(name) > 30:
        return None
    return await dbv("SELECT user_id FROM users WHERE lower(name)=lower($1) AND name<>'temp' ORDER BY coins DESC LIMIT 1", name)


# ---------- بمب ساعتی سراسری (شانسی، مثل باس) ----------
GBOMB_FUSE = (600, 1200)          # ثانیه تا انفجار
GBOMB_GAP = (7200, 18000)         # فاصله‌ی بین بمب‌ها


async def _gbomb_candidates(conn, uid, prev):
    return await conn.fetch(
        "SELECT user_id, name FROM users WHERE user_id<>$1 AND user_id<>$2 AND name IS NOT NULL AND name<>'temp' "
        "AND COALESCE(is_banned,FALSE)=FALSE AND last_active_time > $3 ORDER BY random() LIMIT 1",
        uid, int(prev or 0), time.time() - 259200)


def _gbomb_kb():
    return InlineKeyboardBuilder().button("💣 رفتن به بمب", callback_data="gbomb_menu").as_markup()


async def _gbomb_notify_holder(tid, remaining, passes, from_name=None):
    txt = ("💣 *بمب ساعتی به دست تو افتاد!*" + (f"\n(از طرف {from_name})" if from_name else "") +
           f"\n⏳ حدود {max(1, int(remaining // 60))} دقیقه تا انفجار!\n"
           "از «🎰 سرگرمی ویژه» ← «💣 بمب ساعتی» به یک نفر پاسش بده — یا یکی دیگر از کاربران ربات را انتخاب کن.")
    try:
        await bot.send_message(tid, txt, reply_markup=_gbomb_kb())
    except Exception as e:
        print(f"gbomb notify: {type(e).__name__}: {e}")


async def gbomb_pass(uid, tid=None):
    """پاس بمب (tid=None یعنی بازیکن شانسی). -> (ok, متن)"""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            b = await conn.fetchrow("SELECT * FROM global_bomb WHERE id=1 FOR UPDATE")
            now = time.time()
            if not b or not b["active"] or float(b["end_at"]) <= now:
                return False, "💨 بمب فعالی نیست."
            if int(b["holder"]) != uid:
                return False, "❌ بمب در دست تو نیست!"
            if tid is None:
                c = await _gbomb_candidates(conn, uid, b["prev"])
                if not c:
                    return False, "کسی برای پاس دادن پیدا نشد؛ آیدی بده."
                tid = int(c[0]["user_id"]); tname = c[0]["name"]
            else:
                if tid == uid: return False, "❌ به خودت نمی‌شود پاس بدهی!"
                if b["prev"] and tid == int(b["prev"]): return False, "❌ به کسی که بمب را به تو داد نمی‌شود پاس بدهی."
                t = await conn.fetchrow("SELECT name, is_banned FROM users WHERE user_id=$1", tid)
                if not t or not t["name"] or t["name"] == "temp" or t["is_banned"]:
                    return False, "❌ این کاربر معتبر نیست."
                tname = t["name"]
            me = await conn.fetchval("SELECT name FROM users WHERE user_id=$1", uid)
            await conn.execute("UPDATE global_bomb SET holder=$1, prev=$2, passes=passes+1 WHERE id=1", tid, uid)
            rem = float(b["end_at"]) - now; passes = int(b["passes"]) + 1
    await _gbomb_notify_holder(tid, rem, passes, me)
    return True, f"💣➡️ بمب به *{tname}* پاس شد! 😮‍💨"


@dp.callback_query(F.data == "gbomb_menu")
async def gbomb_menu(cb):
    u, stop = await _guard(cb)
    if stop: return
    uid = u["user_id"]
    async with db_pool.acquire() as conn:
        b = await conn.fetchrow("SELECT * FROM global_bomb WHERE id=1")
        hn = await conn.fetchval("SELECT name FROM users WHERE user_id=$1", int(b["holder"])) if b and b["active"] and b["holder"] else None
    kb = InlineKeyboardBuilder()
    now = time.time()
    if not b or not b["active"] or float(b["end_at"]) <= now:
        text = "💣 *بمب ساعتی*\n\nالان بمبی فعال نیست.\nگاهی به‌صورت شانسی بمب به دست یکی از بازیکن‌ها می‌افتد؛ باید سریع پاسش بدهد!"
    elif int(b["holder"]) == uid:
        text = (f"💣 *بمب در دست توست!*\n⏳ حدود {max(1, int((float(b['end_at']) - now) // 60))} دقیقه تا انفجار\n"
                f"🔁 تعداد پاس‌ها: {b['passes']}\n\nزود به یک نفر پاسش بده — هرکس در دستش بترکد سکه از دست می‌دهد!")
        kb.button("🎲 پاس به بازیکن شانسی", callback_data="gbomb_rand").button("🆔 پاس با آیدی/نام/فوروارد", callback_data="gbomb_id")
    else:
        text = f"💣 *بمب ساعتی فعال است!*\nدست: *{hn or '؟'}*\n🔁 تعداد پاس‌ها: {b['passes']}\n\nبمب دست تو نیست؛ شاید بعداً به تو برسد 😈"
    kb.button("🔙 بازگشت", callback_data="fun_hub").adjust(1)
    await safe_edit(cb, text, kb.as_markup())


@dp.callback_query(F.data == "gbomb_rand")
async def gbomb_rand(cb):
    u, stop = await _guard(cb)
    if stop: return
    ok, msg = await gbomb_pass(u["user_id"], None)
    await cb.answer(msg.replace("*", ""), show_alert=True)
    await gbomb_menu(cb)


@dp.callback_query(F.data == "gbomb_id")
async def gbomb_id(cb):
    u, stop = await _guard(cb)
    if stop: return
    await update_user(u["user_id"], state="awaiting_bomb_target")
    kb = InlineKeyboardBuilder().button("🔙 انصراف", callback_data="gbomb_menu")
    await safe_edit(cb, "💣 *پاس بمب*\n\nبه چه کسی پاس بدهی؟" + TARGET_HINT, kb.as_markup())


async def global_bomb_loop():
    """بمب سراسری: به‌صورت شانسی به یک بازیکن فعال می‌افتد؛ اگر پاس نشود در دستش منفجر می‌شود."""
    await asyncio.sleep(60)
    while True:
        try:
            now = time.time()
            b = await dbr("SELECT * FROM global_bomb WHERE id=1")
            if b is None:
                await asyncio.sleep(60); continue
            if b["active"] and float(b["end_at"]) <= now:
                async with db_pool.acquire() as conn:
                    async with conn.transaction():
                        cl = await conn.fetchrow("UPDATE global_bomb SET active=FALSE, next_spawn=$1 WHERE id=1 AND active AND end_at<=$2 RETURNING holder, passes",
                                                 now + random.randint(*GBOMB_GAP), now)
                        loss = 0; hn = "؟"
                        if cl:
                            row = await conn.fetchrow("SELECT coins, name FROM users WHERE user_id=$1 FOR UPDATE", int(cl["holder"]))
                            if row:
                                hn = row["name"] or "؟"
                                loss = min(max(0, int(row["coins"] or 0)), random.randint(300, 1000))
                                await conn.execute("UPDATE users SET coins = coins - $1 WHERE user_id=$2", loss, int(cl["holder"]))
                if cl:
                    try: await bot.send_message(int(cl["holder"]), f"💥💥 *بوووم!* بمب ساعتی در دستت منفجر شد!\n💸 -{loss:,} سکه")
                    except Exception: pass
            elif not b["active"]:
                if float(b["next_spawn"] or 0) <= 0:
                    await dbx("UPDATE global_bomb SET next_spawn=$1 WHERE id=1", now + random.randint(300, 1800))
                elif now >= float(b["next_spawn"]):
                    async with db_pool.acquire() as conn:
                        async with conn.transaction():
                            c = await conn.fetch("SELECT user_id, name FROM users WHERE name IS NOT NULL AND name<>'temp' AND COALESCE(is_banned,FALSE)=FALSE "
                                                 "AND last_active_time > $1 ORDER BY random() LIMIT 1", now - 259200)
                            if c:
                                fuse = random.randint(*GBOMB_FUSE)
                                await conn.execute("UPDATE global_bomb SET active=TRUE, holder=$1, prev=NULL, end_at=$2, passes=0 WHERE id=1", int(c[0]["user_id"]), now + fuse)
                            else:
                                await conn.execute("UPDATE global_bomb SET next_spawn=$1 WHERE id=1", now + 3600)
                    if c:
                        await _gbomb_notify_holder(int(c[0]["user_id"]), fuse, 0)
        except Exception as e:
            print(f"global_bomb_loop: {type(e).__name__}: {e}")
        await asyncio.sleep(20)


async def membership_lines(uid):
    if uid >= WEB_LOCAL_UID_BASE:
        return "\n\nℹ️ بررسی عضویت فقط برای حساب بله است."
    out = ["\n\n📋 *عضویت تو:*"]
    for key, t in MEM_TARGETS.items():
        st = await chat_member_status(t["chat"], uid)
        try:
            row = await dbr("SELECT state, paid FROM member_rewards WHERE user_id=$1 AND target=$2", uid, key)
        except Exception:
            row = None
        if st is True:
            out.append(f"✅ {t['name']} — عضوی" + (" (جایزه گرفته‌ای)" if row and row["state"] == "active" else ""))
        elif st is False:
            out.append(f"❌ {t['name']} — عضو نیستی" + (f" (جایزه‌ی {int(row['paid']):,} کم شده)" if row and row["state"] == "left" else ""))
        else:
            out.append(f"⚠️ {t['name']} — فعلاً نامشخص")
    return "\n".join(out)



# ==================== کلن ====================
CLAN_CREATE_COST = 200_000
CLAN_SOLDIER_COST = 500
CLAN_TRAP_COST = 800
CLAN_RAID_LOOT_PER_SOLDIER = 200
CLAN_RAID_COOLDOWN = 3 * 3600
CLAN_RAID_LOOT = 5000
CLAN_TAG_COST = 50_000          # رزرو آیدی یکتا (تگ)
CLAN_TAG_RE = re.compile(r"^[A-Za-z0-9_]{3,8}$")
CLAN_LEVEL_XP = [0, 0, 5000, 15000, 40000, 100000, 250000, 600000, 1500000]  # index=level
CLAN_MAX_MEMBERS_BY_LEVEL = {1: 15, 2: 20, 3: 25, 4: 30, 5: 40, 6: 50, 7: 60, 8: 80}


def clan_level_from_xp(xp):
    xp = int(xp or 0)
    lvl = 1
    for i, need in enumerate(CLAN_LEVEL_XP):
        if i < 2:
            continue
        if xp >= need:
            lvl = i
    return min(lvl, 8)


def clan_max_members(level):
    return CLAN_MAX_MEMBERS_BY_LEVEL.get(int(level or 1), 20)


_CLAN_SCHEMA_READY = False

async def ensure_clan_schema():
    """ساخت/آپدیت جداول کلن در اولین استفاده (اگر init قدیمی بود)."""
    global _CLAN_SCHEMA_READY
    if _CLAN_SCHEMA_READY:
        return
    try:
        async with db_pool.acquire() as conn:
            await conn.execute("""CREATE TABLE IF NOT EXISTS clans (
                id BIGSERIAL PRIMARY KEY,
                name TEXT UNIQUE NOT NULL,
                tag TEXT DEFAULT NULL,
                unique_id TEXT UNIQUE,
                owner_id BIGINT NOT NULL,
                description TEXT DEFAULT '',
                motto TEXT DEFAULT '',
                is_public BOOLEAN NOT NULL DEFAULT TRUE,
                min_coins BIGINT NOT NULL DEFAULT 0,
                bank BIGINT NOT NULL DEFAULT 0,
                level INTEGER NOT NULL DEFAULT 1,
                xp BIGINT NOT NULL DEFAULT 0,
                max_members INTEGER NOT NULL DEFAULT 20,
                created_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                invite_code TEXT UNIQUE,
                last_raid_at DOUBLE PRECISION DEFAULT 0,
                group_chat_id BIGINT DEFAULT NULL,
                group_title TEXT DEFAULT NULL
            )""")
            for _cc, _ct in [
                ("unique_id", "TEXT"),
                ("motto", "TEXT DEFAULT ''"),
                ("is_public", "BOOLEAN DEFAULT TRUE"),
                ("level", "INTEGER DEFAULT 1"),
                ("xp", "BIGINT DEFAULT 0"),
                ("max_members", "INTEGER DEFAULT 20"),
                ("last_raid_at", "DOUBLE PRECISION DEFAULT 0"),
                ("group_chat_id", "BIGINT DEFAULT NULL"),
                ("group_title", "TEXT DEFAULT NULL"),
                ("soldiers", "INTEGER DEFAULT 0"),
                ("traps", "INTEGER DEFAULT 0"),
            ]:
                try:
                    await conn.execute(f"ALTER TABLE clans ADD COLUMN IF NOT EXISTS {_cc} {_ct}")
                except Exception:
                    pass
            await conn.execute("""CREATE TABLE IF NOT EXISTS clan_members (
                clan_id BIGINT NOT NULL REFERENCES clans(id) ON DELETE CASCADE,
                user_id BIGINT NOT NULL,
                role TEXT NOT NULL DEFAULT 'member',
                joined_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                contribution BIGINT NOT NULL DEFAULT 0,
                PRIMARY KEY (clan_id, user_id)
            )""")
            await conn.execute("CREATE INDEX IF NOT EXISTS idx_clan_members_user ON clan_members(user_id)")
            await conn.execute("""CREATE TABLE IF NOT EXISTS clan_raids (
                id BIGSERIAL PRIMARY KEY,
                attacker_clan BIGINT NOT NULL,
                defender_clan BIGINT NOT NULL,
                leader_id BIGINT NOT NULL,
                status TEXT DEFAULT 'waiting',
                created_at DOUBLE PRECISION DEFAULT 0,
                resolved_at DOUBLE PRECISION DEFAULT 0,
                loot BIGINT DEFAULT 0
            )""")
            try:
                await conn.execute("ALTER TABLE clan_raids ADD COLUMN IF NOT EXISTS avenged BOOLEAN DEFAULT FALSE")
            except Exception:
                pass
            try:
                await conn.execute("ALTER TABLE clans ADD COLUMN IF NOT EXISTS soldiers INTEGER DEFAULT 0")
                await conn.execute("ALTER TABLE clans ADD COLUMN IF NOT EXISTS traps INTEGER DEFAULT 0")
            except Exception:
                pass
        _CLAN_SCHEMA_READY = True
    except Exception as e:
        print(f"ensure_clan_schema: {type(e).__name__}: {e}")
        raise


async def user_clan(uid):
    await ensure_clan_schema()
    return await dbr(
        """SELECT c.*, m.role, m.contribution FROM clan_members m
           JOIN clans c ON c.id = m.clan_id WHERE m.user_id=$1""", int(uid))


def clan_invite_link(code):
    return bot_start_url(f"clan_{code}")


def clan_public_link(c):
    """لینک عضویت با آیدی یکتا — فقط کلن عمومی."""
    tag = (c.get("unique_id") or "").strip()
    if tag and c.get("is_public", True):
        return bot_start_url(f"clan_{tag}")
    return None


def clan_card(c, members=None, *, is_member=False, role=None):
    """کلن خصوصی: لینک دعوت فقط برای عضو/مالک نمایش داده می‌شود."""
    pub = "🌍 عمومی" if c.get("is_public", True) else "🔒 خصوصی"
    tag = c.get("unique_id") or c.get("tag") or "—"
    motto = (c.get("motto") or "").strip()
    desc = (c.get("description") or "").strip()
    lvl = int(c.get("level") or 1)
    mx = clan_max_members(lvl)
    mc = members if members is not None else "?"
    member = is_member or (role in ("owner", "leader", "member"))
    lines = [
        f"🏴 **{c['name']}**  `{tag}`",
        f"{pub} · 🏅 سطح {lvl} · 👥 {mc}/{mx}",
        f"💰 صندوق: {int(c.get('bank') or 0):,}",
        f"🚪 حداقل ورود: {int(c.get('min_coins') or 0):,}",
    ]
    is_pub = bool(c.get("is_public", True))
    if member:
        lines.append(f"🔗 دعوت: `{clan_invite_link(c.get('invite_code') or '')}`")
        pl = clan_public_link(c)
        if pl:
            lines.append(f"🌐 لینک عمومی آیدی: `{pl}`")
        if c.get("group_chat_id"):
            lines.append(f"📢 گروه بله: {c.get('group_title') or c.get('group_chat_id')}")
        else:
            lines.append("📢 گروه بله: وصل نیست — ربات را ادمین گروه کنید و «فعالسازی کلن» بزنید")
    else:
        if is_pub:
            pl = clan_public_link(c)
            if pl:
                lines.append(f"🌐 عضویت با آیدی: `{pl}`")
            elif c.get("invite_code"):
                lines.append(f"🔗 `{clan_invite_link(c.get('invite_code'))}`")
        else:
            lines.append("🔒 خصوصی — لینک دعوت نمایش داده نمی‌شود")
    if motto:
        lines.append(f"💬 _{motto}_")
    if desc and (member or is_pub):
        lines.append(f"📝 {desc}")
    return "\n".join(lines)


async def clan_notify(clan_id, text_msg):
    """اعلان در گروه بله متصل به کلن."""
    try:
        row = await dbr("SELECT group_chat_id FROM clans WHERE id=$1", int(clan_id))
        gcid = (row or {}).get("group_chat_id") if row else None
        if not gcid:
            return False
        await bot.send_message(int(gcid), text_msg)
        return True
    except Exception as e:
        print(f"clan_notify: {type(e).__name__}: {e}")
        return False


async def clan_add_xp(clan_id, amount):
    amount = int(amount or 0)
    if amount <= 0:
        return
    row = await dbr("UPDATE clans SET xp = COALESCE(xp,0)+$1 WHERE id=$2 RETURNING xp, level", amount, clan_id)
    if not row:
        return
    new_lvl = clan_level_from_xp(row["xp"])
    old_lvl = int(row["level"] or 1)
    if new_lvl > old_lvl:
        mx = clan_max_members(new_lvl)
        await dbx("UPDATE clans SET level=$1, max_members=$2 WHERE id=$3", new_lvl, mx, clan_id)


@dp.callback_query(F.data == "clan_menu")
async def clan_menu(cb):
    try:
        await answer_cb_once(cb)
        if await is_spam(cb.from_user.id):
            return await cb.answer("🚫 مسدود موقت!", show_alert=True)
        if not await check_registered(cb.from_user.id):
            return await cb.answer("❌ ابتدا ثبت‌نام کنید!", show_alert=True)
        try:
            await ensure_clan_schema()
            c = await user_clan(cb.from_user.id)
        except Exception as e:
            print(f"clan_menu db: {type(e).__name__}: {e}")
            return await safe_edit(
                cb,
                f"❌ خطای دیتابیس کلن: {type(e).__name__}: {e}",
                InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="play_life").as_markup(),
            )
        kb = InlineKeyboardBuilder()
        if not c:
            kb.button("🏗️ ساخت کلن (۲۰۰٬۰۰۰)", callback_data="clan_create")
            kb.button("🌍 کلن‌های عمومی", callback_data="clan_browse")
            kb.button("🏆 لیدر بورد", callback_data="clan_lb")
            kb.button("🔙 بازگشت", callback_data="play_life").adjust(1)
            return await safe_edit(
                cb,
                "🏴 **کلن**\n\nعضو هیچ کلنی نیستی.\n"
                "• ساخت: ۲۰۰٬۰۰۰ سکه\n"
                "• کلن عمومی را ببین و عضو شو\n"
                "• کلن خصوصی فقط با لینک/آیدی یکتا",
                kb.as_markup(),
            )
        members = int(await dbv("SELECT COUNT(*) FROM clan_members WHERE clan_id=$1", c["id"]) or 0)
        text_c = clan_card(c, members, is_member=True, role=c.get("role"))
        text_c += f"\n\n👤 نقش تو: **{c['role']}** · مشارکت: {int(c.get('contribution') or 0):,}"
        kb.button("💰 واریز به صندوق", callback_data="clan_deposit")
        if c["role"] in ("owner", "leader"):
            kb.button("💸 برداشت از صندوق", callback_data="clan_withdraw")
        kb.button("👥 اعضا", callback_data="clan_members")
        kb.button("🪖 ارتش / تله", callback_data="clan_army")
        kb.button("⚔️ حمله کلن", callback_data="clan_raid_menu")
        kb.button("🗡 لیست انتقام", callback_data="clan_revenge")
        kb.button("🌍 عمومی‌ها", callback_data="clan_browse")
        kb.button("📢 راهنمای گروه بله", callback_data="clan_group_help")
        kb.button("🏆 لیدر بورد", callback_data="clan_lb")
        if c["role"] in ("owner", "leader"):
            vis = "🔒 خصوصی کن" if c.get("is_public", True) else "🌍 عمومی کن"
            kb.button(vis, callback_data="clan_toggle_public")
            kb.button("🆔 رزرو آیدی یکتا", callback_data="clan_reserve_id")
            kb.button("✏️ نام", callback_data="clan_rename")
            kb.button("⚙️ حداقل سکه", callback_data="clan_set_min")
            kb.button("📝 توضیح / شعار", callback_data="clan_set_desc")
        if c["role"] != "owner":
            kb.button("🚪 ترک کلن", callback_data="clan_leave")
        if c["role"] == "owner":
            kb.button("💥 انحلال کلن", callback_data="clan_disband")
        kb.button("🔙 بازگشت", callback_data="play_life").adjust(2)
        await safe_edit(cb, text_c, kb.as_markup())
    except Exception as e:
        print(f"clan_menu: {type(e).__name__}: {e}")
        try:
            await cb.answer(f"خطا: {type(e).__name__}", show_alert=True)
        except Exception:
            pass


@dp.callback_query(F.data == "clan_create")
async def clan_create(cb):
    if await user_clan(cb.from_user.id):
        return await cb.answer("اول از کلن فعلی خارج شو.", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_clan_name")
    await safe_edit(
        cb,
        "🏗️ **ساخت کلن**\n\nنام کلن را بفرست (۳ تا ۲۰ کاراکتر).\n💰 هزینه: ۲۰۰٬۰۰۰ سکه\n"
        "بعداً می‌توانی عمومی/خصوصی کنی و آیدی یکتا رزرو کنی.",
        InlineKeyboardBuilder().button("🔙 انصراف", callback_data="clan_menu").as_markup(),
    )


@dp.callback_query(F.data == "clan_toggle_public")
async def clan_toggle_public(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] not in ("owner", "leader"):
        return await cb.answer("اجازه نداری", show_alert=True)
    new_v = not bool(c.get("is_public", True))
    await dbx("UPDATE clans SET is_public=$1 WHERE id=$2", new_v, c["id"])
    await cb.answer("🌍 عمومی شد" if new_v else "🔒 خصوصی شد", show_alert=True)
    await clan_menu(cb)


@dp.callback_query(F.data == "clan_deposit")
async def clan_deposit(cb):
    if not await user_clan(cb.from_user.id):
        return await cb.answer("کلن نداری", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_clan_deposit")
    await safe_edit(
        cb,
        "💰 **واریز به صندوق کلن**\n\nمبلغ را به عدد بفرست (حداقل ۱۰۰).\nاز کیف پولت کم و به صندوق کلن اضافه می‌شود.",
        InlineKeyboardBuilder().button("🔙 انصراف", callback_data="clan_menu").as_markup(),
    )


@dp.callback_query(F.data == "clan_withdraw")
async def clan_withdraw(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] not in ("owner", "leader"):
        return await cb.answer("اجازه نداری", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_clan_withdraw")
    await safe_edit(
        cb,
        f"💸 **برداشت از صندوق**\nموجودی صندوق: {int(c.get('bank') or 0):,}\n\nمبلغ را بفرست (به کیف مالک/لیدر واریز می‌شود).",
        InlineKeyboardBuilder().button("🔙 انصراف", callback_data="clan_menu").as_markup(),
    )


@dp.callback_query(F.data == "clan_reserve_id")
async def clan_reserve_id(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] not in ("owner", "leader"):
        return await cb.answer("اجازه نداری", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_clan_tag")
    cur = c.get("unique_id") or "—"
    await safe_edit(
        cb,
        f"🆔 **رزرو آیدی یکتا**\nفعلی: `{cur}`\n\n"
        f"یک تگ ۳ تا ۸ کاراکتری بفرست (فقط حروف انگلیسی، عدد، _).\n"
        f"مثال: `LIONS` یا `pro_01`\n"
        f"💰 هزینه: {CLAN_TAG_COST:,} سکه از صندوق کلن (اگر کم بود از جیب مالک)",
        InlineKeyboardBuilder().button("🔙 انصراف", callback_data="clan_menu").as_markup(),
    )


@dp.callback_query(F.data == "clan_browse")
async def clan_browse(cb):
    rows = await dba(
        """SELECT c.id, c.name, c.unique_id, c.bank, c.level, c.min_coins, c.max_members,
                  COUNT(m.user_id) AS mc
           FROM clans c
           LEFT JOIN clan_members m ON m.clan_id = c.id
           WHERE COALESCE(c.is_public, TRUE) = TRUE
           GROUP BY c.id
           ORDER BY c.level DESC, c.bank DESC
           LIMIT 20"""
    )
    kb = InlineKeyboardBuilder()
    lines = ["🌍 **کلن‌های عمومی**\nروی دکمه بزن تا درخواست عضویت بدهی.\n"]
    if not rows:
        lines.append("هنوز کلن عمومی نیست.")
    for r in rows:
        tag = r.get("unique_id") or "—"
        lines.append(
            f"• **{r['name']}** `{tag}` · 🏅{int(r['level'] or 1)} · "
            f"👥{r['mc']}/{int(r['max_members'] or 20)} · 💰{int(r['bank'] or 0):,}"
        )
        kb.button(f"➕ {r['name']}", callback_data=f"clan_joinpub_{r['id']}")
    kb.button("🔙 کلن", callback_data="clan_menu").adjust(1)
    await safe_edit(cb, "\n".join(lines), kb.as_markup())


@dp.callback_query(F.data.startswith("clan_joinpub_"))
async def clan_joinpub(cb):
    if await is_spam(cb.from_user.id):
        return await cb.answer("🚫", show_alert=True)
    try:
        cid = int(cb.data.replace("clan_joinpub_", ""))
    except Exception:
        return await cb.answer("❌", show_alert=True)
    c = await dbr("SELECT * FROM clans WHERE id=$1", cid)
    if not c or not c.get("is_public", True):
        return await cb.answer("این کلن عمومی نیست یا پیدا نشد.", show_alert=True)
    ok, msg = await join_clan_by_id(cb.from_user.id, cid)
    await answer_cb_once(cb, msg[:180], show_alert=True)
    if ok:
        await clan_menu(cb)
    else:
        await clan_browse(cb)


@dp.callback_query(F.data == "clan_lb")
async def clan_lb(cb):
    rows = await dba(
        """SELECT c.name, c.unique_id, c.bank, c.level, c.is_public, COUNT(m.user_id) AS mc
           FROM clans c
           LEFT JOIN clan_members m ON m.clan_id=c.id
           GROUP BY c.id ORDER BY c.level DESC, c.bank DESC, mc DESC LIMIT 15"""
    )
    lines = ["🏆 **لیدر بورد کلن‌ها**\n"]
    if not rows:
        lines.append("هنوز کلنی نیست.")
    for i, r in enumerate(rows, 1):
        tag = r.get("unique_id") or "—"
        vis = "🌍" if r.get("is_public", True) else "🔒"
        lines.append(
            f"{i}. {vis} **{r['name']}** `{tag}` — 🏅{int(r['level'] or 1)} · "
            f"💰{int(r['bank'] or 0):,} · 👥{r['mc']}"
        )
    await safe_edit(cb, "\n".join(lines), InlineKeyboardBuilder().button("🔙", callback_data="clan_menu").as_markup())


@dp.callback_query(F.data == "clan_members")
async def clan_members_cb(cb):
    c = await user_clan(cb.from_user.id)
    if not c:
        return await cb.answer("کلن نداری", show_alert=True)
    rows = await dba(
        """SELECT m.role, m.contribution, u.name, u.user_id FROM clan_members m
           JOIN users u ON u.user_id=m.user_id WHERE m.clan_id=$1
           ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'leader' THEN 1 ELSE 2 END,
                    m.contribution DESC LIMIT 50""",
        c["id"],
    )
    lines = [f"👥 **اعضای {c['name']}**\n"]
    kb = InlineKeyboardBuilder()
    for r in rows:
        lines.append(f"• {r['name']} ({r['role']}) — {int(r['contribution'] or 0):,}")
        if c["role"] == "owner" and r["role"] != "owner" and int(r["user_id"]) != cb.from_user.id:
            kb.button(f"⭐ لیدر {r['name'][:10]}", callback_data=f"clan_promo_{r['user_id']}")
            kb.button(f"👢 اخراج {r['name'][:10]}", callback_data=f"clan_kick_{r['user_id']}")
    kb.button("🔙", callback_data="clan_menu").adjust(1)
    await safe_edit(cb, "\n".join(lines), kb.as_markup())


@dp.callback_query(F.data.startswith("clan_kick_"))
async def clan_kick(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] != "owner":
        return await cb.answer("فقط مالک", show_alert=True)
    try:
        tid = int(cb.data.replace("clan_kick_", ""))
    except Exception:
        return await cb.answer("❌", show_alert=True)
    if tid == cb.from_user.id:
        return await cb.answer("خودت را نمی‌شود", show_alert=True)
    await dbx("DELETE FROM clan_members WHERE clan_id=$1 AND user_id=$2 AND role<>'owner'", c["id"], tid)
    await cb.answer("اخراج شد", show_alert=True)
    await clan_members_cb(cb)


@dp.callback_query(F.data.startswith("clan_promo_"))
async def clan_promo(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] != "owner":
        return await cb.answer("فقط مالک", show_alert=True)
    try:
        tid = int(cb.data.replace("clan_promo_", ""))
    except Exception:
        return await cb.answer("❌", show_alert=True)
    await dbx(
        "UPDATE clan_members SET role='leader' WHERE clan_id=$1 AND user_id=$2 AND role='member'",
        c["id"], tid,
    )
    await cb.answer("لیدر شد", show_alert=True)
    await clan_members_cb(cb)


@dp.callback_query(F.data == "clan_leave")
async def clan_leave(cb):
    c = await user_clan(cb.from_user.id)
    if not c:
        return await cb.answer("کلن نداری", show_alert=True)
    if c["role"] == "owner":
        return await cb.answer("مالک باید اول کلن را منحل کند یا مالکیت بدهد.", show_alert=True)
    uname = (await get_user(cb.from_user.id) or {}).get("name") or "عضو"
    await dbx("DELETE FROM clan_members WHERE clan_id=$1 AND user_id=$2", c["id"], cb.from_user.id)
    await clan_notify(c["id"], f"🚪 {uname} کلن را ترک کرد.")
    await cb.answer("خارج شدی.", show_alert=True)
    await clan_menu(cb)


@dp.callback_query(F.data == "clan_disband")
async def clan_disband(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] != "owner":
        return await cb.answer("فقط مالک", show_alert=True)
    kb = InlineKeyboardBuilder()
    kb.button("✅ بله، منحل شود", callback_data="clan_disband_yes")
    kb.button("🔙 خیر", callback_data="clan_menu").adjust(1)
    await safe_edit(cb, "💥 صندوق کلن از بین می‌رود و همه اعضا خارج می‌شوند. مطمئنی؟", kb.as_markup())


@dp.callback_query(F.data == "clan_disband_yes")
async def clan_disband_yes(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] != "owner":
        return await cb.answer("فقط مالک", show_alert=True)
    await dbx("DELETE FROM clan_members WHERE clan_id=$1", c["id"])
    await dbx("DELETE FROM clans WHERE id=$1", c["id"])
    await cb.answer("کلن منحل شد.", show_alert=True)
    await clan_menu(cb)


@dp.callback_query(F.data == "clan_rename")
async def clan_rename(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] not in ("owner", "leader"):
        return await cb.answer("اجازه نداری", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_clan_rename")
    await safe_edit(cb, "✏️ نام جدید را بفرست:", InlineKeyboardBuilder().button("🔙", callback_data="clan_menu").as_markup())


@dp.callback_query(F.data == "clan_set_min")
async def clan_set_min(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] not in ("owner", "leader"):
        return await cb.answer("اجازه نداری", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_clan_min")
    await safe_edit(cb, "⚙️ حداقل سکه ورود (عدد، ۰=آزاد):", InlineKeyboardBuilder().button("🔙", callback_data="clan_menu").as_markup())


@dp.callback_query(F.data == "clan_set_desc")
async def clan_set_desc(cb):
    c = await user_clan(cb.from_user.id)
    if not c or c["role"] not in ("owner", "leader"):
        return await cb.answer("اجازه نداری", show_alert=True)
    await update_user(cb.from_user.id, state="awaiting_clan_desc")
    await safe_edit(
        cb,
        "📝 خط اول = شعار (motto) · بقیه = توضیحات\nیا فقط یک متن بفرست.",
        InlineKeyboardBuilder().button("🔙", callback_data="clan_menu").as_markup(),
    )



@dp.callback_query(F.data == "clan_army")
async def clan_army(cb):
    c = await user_clan(cb.from_user.id)
    if not c:
        return await cb.answer("کلن نداری", show_alert=True)
    s = int(c.get("soldiers") or 0)
    t = int(c.get("traps") or 0)
    bank = int(c.get("bank") or 0)
    txt = (
        f"🪖 *ارتش کلن*\n\n"
        f"⚔️ سرباز (حمله+دفاع): *{s}*\n"
        f"🪤 تله (فقط دفاع): *{t}*\n"
        f"💰 صندوق: {bank:,}\n\n"
        f"قیمت سرباز: {CLAN_SOLDIER_COST:,} از صندوق\n"
        f"قیمت تله: {CLAN_TRAP_COST:,} از صندوق\n\n"
        f"در حمله: اول سربازها می‌جنگند، بعد تله باقی را می‌کشد."
    )
    kb = InlineKeyboardBuilder()
    kb.button("➕ ۱۰ سرباز", callback_data="clan_buy_s_10")
    kb.button("➕ ۵۰ سرباز", callback_data="clan_buy_s_50")
    kb.button("🪤 ۱۰ تله", callback_data="clan_buy_t_10")
    kb.button("🪤 ۵۰ تله", callback_data="clan_buy_t_50")
    kb.button("✏️ سرباز دلخواه", callback_data="clan_custom_s")
    kb.button("✏️ تله دلخواه", callback_data="clan_custom_t")
    kb.button("🔙", callback_data="clan_menu").adjust(2, 2, 2, 1)
    await safe_edit(cb, txt, kb.as_markup())


CLAN_BUY_PENDING = {}            # uid -> (نوع "s"/"t", chat_id)
CLAN_BUY_MAX = 1_000_000

async def clan_buy_units(clan_id, kind, n):
    """خرید اتمیک سرباز/تله از صندوق؛ None یعنی صندوق کم است."""
    col = "soldiers" if kind == "s" else "traps"
    cost = n * int(CLAN_SOLDIER_COST if kind == "s" else CLAN_TRAP_COST)
    async with db_pool.acquire() as conn:
        return await conn.fetchrow(
            f"UPDATE clans SET bank = bank - $1, {col} = COALESCE({col},0) + $2 WHERE id=$3 AND bank >= $1 RETURNING {col}, bank",
            cost, n, clan_id)

@dp.callback_query(F.data.in_({"clan_custom_s", "clan_custom_t"}))
async def clan_custom_start(cb):
    c = await user_clan(cb.from_user.id)
    if not c or str(c.get("role") or "") not in ("owner", "leader", "coleader"):
        return await answer_cb_once(cb, "فقط مالک/لیدر", show_alert=True)
    kind = cb.data[-1]
    CLAN_BUY_PENDING[cb.from_user.id] = (kind, cb.message.chat.id)
    unit = "سرباز" if kind == "s" else "تله"
    price = CLAN_SOLDIER_COST if kind == "s" else CLAN_TRAP_COST
    await answer_cb_once(cb)
    await cb.message.answer(f"✏️ چند {unit} می‌خواهی؟ عدد را بفرست (مثلاً ۱۰۰ یا 1k).\nقیمت هر {unit}: {price:,} از صندوق")

@dp.callback_query(F.data.startswith("clan_buy_s_"))
async def clan_buy_soldiers(cb):
    c = await user_clan(cb.from_user.id)
    if not c or str(c.get("role") or "") not in ("owner", "leader", "coleader"):
        return await cb.answer("فقط مالک/لیدر", show_alert=True)
    try:
        n = int(cb.data.split("_")[-1])
    except Exception:
        return await cb.answer("❌")
    cost = n * int(CLAN_SOLDIER_COST)
    async with db_pool.acquire() as conn:
        r = await conn.fetchrow(
            "UPDATE clans SET bank = bank - $1, soldiers = COALESCE(soldiers,0) + $2 WHERE id=$3 AND bank >= $1 RETURNING soldiers, bank",
            cost, n, c["id"],
        )
    if not r:
        return await cb.answer(f"صندوق کم است (نیاز {cost:,})", show_alert=True)
    await cb.answer(f"✅ +{n} سرباز")
    return await clan_army(cb)


@dp.callback_query(F.data.startswith("clan_buy_t_"))
async def clan_buy_traps(cb):
    c = await user_clan(cb.from_user.id)
    if not c or str(c.get("role") or "") not in ("owner", "leader", "coleader"):
        return await cb.answer("فقط مالک/لیدر", show_alert=True)
    try:
        n = int(cb.data.split("_")[-1])
    except Exception:
        return await cb.answer("❌")
    cost = n * int(CLAN_TRAP_COST)
    async with db_pool.acquire() as conn:
        r = await conn.fetchrow(
            "UPDATE clans SET bank = bank - $1, traps = COALESCE(traps,0) + $2 WHERE id=$3 AND bank >= $1 RETURNING traps, bank",
            cost, n, c["id"],
        )
    if not r:
        return await cb.answer(f"صندوق کم است (نیاز {cost:,})", show_alert=True)
    await cb.answer(f"✅ +{n} تله")
    return await clan_army(cb)


@dp.callback_query(F.data == "clan_raid_menu")
async def clan_raid_menu(cb):
    c = await user_clan(cb.from_user.id)
    if not c:
        return await cb.answer("کلن نداری", show_alert=True)
    rows = await dba(
        "SELECT id, name, unique_id, bank, level, is_public FROM clans WHERE id<>$1 ORDER BY bank DESC LIMIT 20",
        c["id"],
    )
    kb = InlineKeyboardBuilder()
    lines = ["⚔️ **حمله کلن** (هر ۳ ساعت)\nغنیمت از صندوق حریف به صندوق شما می‌رود.\n"]
    for r in rows or []:
        tag = r.get("unique_id") or "—"
        vis = "🌍" if r.get("is_public", True) else "🔒"
        lines.append(f"• {vis} {r['name']} `{tag}` — 🏅{int(r['level'] or 1)} · 💰{int(r['bank'] or 0):,}")
        kb.button(f"⚔️ {r['name']}", callback_data=f"clan_raid_{r['id']}")
    if not rows:
        lines.append("کلن دیگری نیست.")
    kb.button("🔙", callback_data="clan_menu").adjust(1)
    await safe_edit(cb, "\n".join(lines), kb.as_markup())


@dp.callback_query(F.data.startswith("clan_raid_"))
async def clan_raid_do(cb):
    if await is_spam(cb.from_user.id):
        return await cb.answer("🚫", show_alert=True)
    c = await user_clan(cb.from_user.id)
    if not c:
        return await cb.answer("کلن نداری", show_alert=True)
    if str(c.get("role") or "") not in ("owner", "leader", "coleader"):
        return await cb.answer("فقط مالک/لیدر می‌تواند حمله بزند", show_alert=True)
    try:
        target_id = int(cb.data.replace("clan_raid_", ""))
    except Exception:
        return await cb.answer("❌", show_alert=True)
    if target_id == c["id"]:
        return await cb.answer("به خودت؟!", show_alert=True)
    now = time.time()
    # همه‌ی خواندن/نوشتن زیر قفل هر دو کلن (به ترتیب id) تا حمله‌ی هم‌زمان یا خرید هم‌زمان چیزی را خراب نکند
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch("SELECT * FROM clans WHERE id = ANY($1::bigint[]) ORDER BY id FOR UPDATE", [int(c["id"]), int(target_id)])
            by_id = {int(r["id"]): dict(r) for r in rows}
            atk = by_id.get(int(c["id"])); target = by_id.get(int(target_id))
            if not atk or not target:
                return await cb.answer("پیدا نشد", show_alert=True)
            last = float(atk.get("last_raid_at") or 0)
            if not last:
                last = float(await conn.fetchval(
                    "SELECT resolved_at FROM clan_raids WHERE attacker_clan=$1 AND status='done' ORDER BY resolved_at DESC LIMIT 1",
                    atk["id"]) or 0)
            if last and now - last < CLAN_RAID_COOLDOWN:
                return await cb.answer(f"⏳ {int((CLAN_RAID_COOLDOWN-(now-last))//60)} دقیقه صبر کن", show_alert=True)
            atk_s = int(atk.get("soldiers") or 0)
            def_s = int(target.get("soldiers") or 0)
            def_t = int(target.get("traps") or 0)
            if atk_s <= 0:
                return await cb.answer("سرباز نداری! از منوی ارتش بخر.", show_alert=True)

            # نبرد سربازها
            s_lost_atk = min(atk_s, def_s)
            s_lost_def = min(def_s, atk_s)
            remaining = max(0, atk_s - def_s)
            new_atk_s = atk_s - s_lost_atk
            new_def_s = def_s - s_lost_def
            # تله‌ها باقی‌مانده را می‌کشند
            trap_kill = min(remaining, def_t)
            remaining_after_traps = remaining - trap_kill
            new_def_t = def_t - trap_kill

            loot = 0; bonus = 0
            report = [
                f"⚔️ *حمله {atk.get('name')} ← {target.get('name')}*",
                f"🪖 سرباز مهاجم: {atk_s} | مدافع: {def_s}",
                f"🪤 تله مدافع: {def_t}",
                f"📉 تلفات سرباز مهاجم: {s_lost_atk} | مدافع: {s_lost_def}",
            ]
            if trap_kill:
                report.append(f"🪤 تله‌ها {trap_kill} سرباز را کشتند (باقی تله: {new_def_t})")
            success = remaining_after_traps > 0
            if success:
                max_loot = remaining_after_traps * int(CLAN_RAID_LOOT_PER_SOLDIER)
                loot = min(max(0, int(target.get("bank") or 0)), max_loot)
                bonus = remaining_after_traps * 50
                if loot > 0:
                    # هر دو سمت دقیقاً به‌اندازه‌ی غنیمتِ واقعاً کسرشده
                    await conn.execute("UPDATE clans SET bank = bank - $1 WHERE id=$2", loot, target_id)
                    await conn.execute("UPDATE clans SET bank = bank + $1 WHERE id=$2", loot, atk["id"])
            await conn.execute("UPDATE clans SET soldiers=$1, last_raid_at=$2 WHERE id=$3", new_atk_s, now, atk["id"])
            await conn.execute("UPDATE clans SET soldiers=$1, traps=$2 WHERE id=$3", new_def_s, new_def_t, target_id)
            await conn.execute(
                "INSERT INTO clan_raids (attacker_clan,defender_clan,leader_id,status,created_at,resolved_at,loot) VALUES ($1,$2,$3,'done',$4,$4,$5)",
                atk["id"], target_id, cb.from_user.id, now, loot + bonus,
            )
            # انتقام: حملات قبلی حریف علیه ما را avenged کن
            await conn.execute(
                "UPDATE clan_raids SET avenged=TRUE WHERE attacker_clan=$1 AND defender_clan=$2 AND status='done' AND COALESCE(avenged,FALSE)=FALSE",
                target_id, atk["id"],
            )
    back = InlineKeyboardBuilder().button("🔙", callback_data="clan_menu").as_markup()
    if success:
        if bonus:
            try:
                await add_coins(cb.from_user.id, bonus)
            except Exception:
                pass
        report.append(f"✅ نفوذ موفق! سرباز باقی: {remaining_after_traps}")
        report.append(f"💰 غنیمت صندوق: {loot:,} | 🎁 جایزه شخصی: {bonus:,}")
        await clan_notify(c["id"], "\n".join(report))
        await clan_notify(target_id, "\n".join(report + ["⚠️ به کلن شما حمله شد و تله/سرباز کم آوردید!"]))
        return await safe_edit(cb, "\n".join(report), back)
    report.append("❌ حمله شکست خورد — سربازها نتوانستند نفوذ کنند.")
    if remaining > 0 and remaining_after_traps == 0:
        report.append("🪤 همه نیروهای نفوذی در تله افتادند!")
        await clan_notify(target_id, f"🛡️ دفاع موفق مقابل {c.get('name')}!\nتله‌ها {trap_kill} سرباز را از بین بردند.")
    await clan_notify(c["id"], "\n".join(report))
    await safe_edit(cb, "\n".join(report), back)


@dp.callback_query(F.data == "clan_revenge")
async def clan_revenge(cb):
    c = await user_clan(cb.from_user.id)
    if not c:
        return await cb.answer("کلن نداری", show_alert=True)
    rows = await dba(
        """SELECT r.id, r.attacker_clan, r.loot, r.resolved_at, cl.name AS aname
           FROM clan_raids r
           JOIN clans cl ON cl.id = r.attacker_clan
           WHERE r.defender_clan=$1 AND r.status='done' AND COALESCE(r.avenged, FALSE)=FALSE
             AND COALESCE(r.loot,0) > 0
           ORDER BY r.resolved_at DESC LIMIT 15""",
        c["id"],
    )
    lines = ["🗡 *لیست انتقام*\nکلن‌هایی که از شما غنیمت گرفته‌اند و هنوز انتقام نگرفته‌اید:\n"]
    kb = InlineKeyboardBuilder()
    seen = set()
    for r in rows or []:
        aid = int(r["attacker_clan"])
        if aid in seen:
            continue
        seen.add(aid)
        lines.append(f"• {r['aname']} — غنیمت {int(r['loot'] or 0):,}")
        kb.button(f"⚔️ انتقام از {r['aname']}", callback_data=f"clan_raid_{aid}")
    if not seen:
        lines.append("موردی نیست.")
    kb.button("🔙", callback_data="clan_menu").adjust(1)
    await safe_edit(cb, "\n".join(lines), kb.as_markup())


@dp.callback_query(F.data == "clan_group_help")
async def clan_group_help(cb):
    c = await user_clan(cb.from_user.id)
    txt = (
        "📢 *اتصال گروه بله به کلن*\n\n"
        "۱) ربات را به گروه کلن اضافه کن\n"
        "۲) ربات را *ادمین* کن (ارسال پیام)\n"
        "۳) مالک کلن در گروه بزند:\n"
        "`فعالسازی کلن`\n\n"
        "بعد از فعال‌سازی، ورود/خروج عضو و حمله/دفاع در همان گروه اعلام می‌شود.\n"
        "قطع اتصال: `قطع کلن` (فقط مالک)"
    )
    if c and c.get("group_chat_id"):
        gid = int(c.get("group_chat_id") or 0)
        title = c.get("group_title") or str(gid)
        link = None
        try:
            inv = await bot.create_chat_invite_link(chat_id=gid, name="clan")
            link = getattr(inv, "invite_link", None) or getattr(inv, "link", None)
        except Exception:
            try:
                chat = await bot.get_chat(gid)
                link = getattr(chat, "invite_link", None) or getattr(chat, "username", None)
                if link and not str(link).startswith("http"):
                    link = f"https://ble.ir/{str(link).lstrip('@')}"
            except Exception:
                link = None
        txt += f"\n\n✅ وصل به گروه: *{title}*\n🆔 `{gid}`"
        if link:
            txt += f"\n🔗 لینک: {link}"
        else:
            txt += "\n🔗 لینک در دسترس نیست (ربات باید ادمین گروه باشد)."
    await safe_edit(cb, txt, InlineKeyboardBuilder().button("🔙", callback_data="clan_menu").as_markup())


async def handle_clan_text(message, uid, text, state):
    if state == "awaiting_clan_name":
        name = (text or "").strip()
        if not (3 <= len(name) <= 20):
            await message.answer("❌ نام ۳ تا ۲۰ کاراکتر.")
            return True
        u = await get_user(uid)
        if not u or int(u.get("coins") or 0) < CLAN_CREATE_COST:
            await message.answer(f"❌ نیاز به {CLAN_CREATE_COST:,} سکه")
            await update_user(uid, state=None)
            return True
        if await user_clan(uid):
            await message.answer("❌ عضو کلن دیگری هستی.")
            await update_user(uid, state=None)
            return True
        code = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
        try:
            async with db_pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        "UPDATE users SET coins=coins-$1 WHERE user_id=$2 AND coins>=$1 RETURNING coins",
                        CLAN_CREATE_COST, uid,
                    )
                    if not row:
                        raise ValueError("سکه")
                    while await conn.fetchval("SELECT 1 FROM clans WHERE invite_code=$1", code):
                        code = "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
                    cid = await conn.fetchval(
                        """INSERT INTO clans (name,owner_id,created_at,invite_code,min_coins,is_public,level,xp,max_members,bank)
                           VALUES ($1,$2,$3,$4,0,TRUE,1,0,15,0) RETURNING id""",
                        name, uid, time.time(), code,
                    )
                    await conn.execute(
                        "INSERT INTO clan_members (clan_id,user_id,role,joined_at) VALUES ($1,$2,'owner',$3)",
                        cid, uid, time.time(),
                    )
            await update_user(uid, state=None)
            await message.answer(
                f"✅ کلن **{name}** ساخته شد!\n🌍 پیش‌فرض: عمومی\n🔗 `{clan_invite_link(code)}`\n"
                f"از منوی کلن می‌توانی خصوصی کنی، آیدی یکتا رزرو کنی و پول بریزی."
            )
        except Exception as e:
            await message.answer("❌ نام تکراری یا خطا.")
            print(f"clan_create: {e}")
            await update_user(uid, state=None)
        return True

    if state == "awaiting_clan_rename":
        name = (text or "").strip()
        if not (3 <= len(name) <= 20):
            await message.answer("❌ نام ۳ تا ۲۰ کاراکتر.")
            return True
        c = await user_clan(uid)
        if c and c["role"] in ("owner", "leader"):
            try:
                await dbx("UPDATE clans SET name=$1 WHERE id=$2", name, c["id"])
                await message.answer(f"✅ نام: {name}")
            except Exception:
                await message.answer("❌ نام تکراری")
        await update_user(uid, state=None)
        return True

    if state == "awaiting_clan_min":
        try:
            val = int(convert(str(text).strip(), target=NumeralSystem.ENGLISH))
        except Exception:
            await message.answer("❌ عدد بفرست")
            return True
        val = max(0, min(val, 10_000_000))
        c = await user_clan(uid)
        if c and c["role"] in ("owner", "leader"):
            await dbx("UPDATE clans SET min_coins=$1 WHERE id=$2", val, c["id"])
            await message.answer(f"✅ حداقل ورود: {val:,}")
        await update_user(uid, state=None)
        return True

    if state == "awaiting_clan_desc":
        raw = (text or "").strip()
        parts = raw.split("\n", 1)
        motto = parts[0][:80]
        desc = (parts[1] if len(parts) > 1 else parts[0])[:300]
        c = await user_clan(uid)
        if c and c["role"] in ("owner", "leader"):
            await dbx("UPDATE clans SET motto=$1, description=$2 WHERE id=$3", motto, desc, c["id"])
            await message.answer("✅ شعار و توضیحات ذخیره شد.")
        await update_user(uid, state=None)
        return True

    if state == "awaiting_clan_deposit":
        try:
            amt = int(convert(str(text).strip().replace(",", ""), target=NumeralSystem.ENGLISH))
        except Exception:
            await message.answer("❌ مبلغ معتبر بفرست")
            return True
        if amt < 100:
            await message.answer("❌ حداقل ۱۰۰ سکه")
            return True
        c = await user_clan(uid)
        if not c:
            await update_user(uid, state=None)
            await message.answer("❌ کلن نداری")
            return True
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "UPDATE users SET coins=coins-$1 WHERE user_id=$2 AND coins>=$1 RETURNING coins",
                    amt, uid,
                )
                if not row:
                    await message.answer("❌ سکه کافی در کیف نداری")
                    await update_user(uid, state=None)
                    return True
                await conn.execute("UPDATE clans SET bank=bank+$1 WHERE id=$2", amt, c["id"])
                await conn.execute(
                    "UPDATE clan_members SET contribution=contribution+$1 WHERE clan_id=$2 AND user_id=$3",
                    amt, c["id"], uid,
                )
        await clan_add_xp(c["id"], amt // 10)
        await update_user(uid, state=None)
        await message.answer(f"✅ {amt:,} سکه به صندوق کلن واریز شد.")
        return True

    if state == "awaiting_clan_withdraw":
        try:
            amt = int(convert(str(text).strip().replace(",", ""), target=NumeralSystem.ENGLISH))
        except Exception:
            await message.answer("❌ مبلغ معتبر بفرست")
            return True
        if amt < 1:
            await message.answer("❌ مبلغ نامعتبر")
            return True
        c = await user_clan(uid)
        if not c or c["role"] not in ("owner", "leader"):
            await update_user(uid, state=None)
            return True
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "UPDATE clans SET bank=bank-$1 WHERE id=$2 AND bank>=$1 RETURNING bank",
                    amt, c["id"],
                )
                if not row:
                    await message.answer("❌ موجودی صندوق کافی نیست")
                    await update_user(uid, state=None)
                    return True
                await conn.execute("UPDATE users SET coins=coins+$1 WHERE user_id=$2", amt, uid)
        await update_user(uid, state=None)
        await message.answer(f"✅ {amt:,} سکه از صندوق به کیف تو منتقل شد.")
        return True

    if state == "awaiting_clan_tag":
        tag = (text or "").strip().lstrip("#@")
        if not CLAN_TAG_RE.match(tag):
            await message.answer("❌ تگ باید ۳ تا ۸ کاراکتر انگلیسی/عدد/_ باشد.")
            return True
        tag = tag.upper()
        c = await user_clan(uid)
        if not c or c["role"] not in ("owner", "leader"):
            await update_user(uid, state=None)
            return True
        exists = await dbv("SELECT 1 FROM clans WHERE unique_id=$1 AND id<>$2", tag, c["id"])
        if exists:
            await message.answer("❌ این آیدی قبلاً رزرو شده.")
            return True
        # پرداخت: اول صندوق، بعد جیب
        paid = False
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                br = await conn.fetchrow(
                    "UPDATE clans SET bank=bank-$1 WHERE id=$2 AND bank>=$1 RETURNING bank",
                    CLAN_TAG_COST, c["id"],
                )
                if br:
                    paid = True
                else:
                    ur = await conn.fetchrow(
                        "UPDATE users SET coins=coins-$1 WHERE user_id=$2 AND coins>=$1 RETURNING coins",
                        CLAN_TAG_COST, uid,
                    )
                    if ur:
                        paid = True
                if not paid:
                    await message.answer(f"❌ نیاز به {CLAN_TAG_COST:,} سکه در صندوق یا کیف")
                    await update_user(uid, state=None)
                    return True
                await conn.execute("UPDATE clans SET unique_id=$1, tag=$1 WHERE id=$2", tag, c["id"])
        await update_user(uid, state=None)
        await message.answer(
            f"✅ آیدی یکتا رزرو شد: `{tag}`\n"
            f"اگر کلن عمومی باشد لینک عضویت با همین آیدی فعال است.\n"
            f"لینک دعوت همچنان کار می‌کند."
        )
        return True

    return False


async def join_clan_by_id(uid, clan_id):
    c = await dbr("SELECT * FROM clans WHERE id=$1", int(clan_id))
    if not c:
        return False, "کلن پیدا نشد."
    if await user_clan(uid):
        return False, "قبلاً عضو کلنی."
    u = await get_user(uid)
    if not u or not u.get("name") or u.get("name") == "temp":
        return False, "اول ثبت‌نام کن."
    if int(u.get("coins") or 0) < int(c.get("min_coins") or 0):
        return False, f"حداقل {int(c['min_coins']):,} سکه لازم است."
    mc = int(await dbv("SELECT COUNT(*) FROM clan_members WHERE clan_id=$1", c["id"]) or 0)
    mx = int(c.get("max_members") or clan_max_members(c.get("level") or 1))
    if mc >= mx:
        return False, f"کلن پر است ({mc}/{mx})."
    await dbx(
        "INSERT INTO clan_members (clan_id,user_id,role,joined_at) VALUES ($1,$2,'member',$3) ON CONFLICT DO NOTHING",
        c["id"], uid, time.time(),
    )
    uname = (u.get("name") or "عضو")
    await clan_notify(c["id"], f"👋 {uname} به کلن پیوست!")
    return True, f"✅ عضو کلن **{c['name']}** شدی!"


async def join_clan_by_code(uid, code):
    code = (code or "").strip()
    # کد دعوت یا آیدی یکتا
    c = await dbr("SELECT * FROM clans WHERE invite_code=$1 OR unique_id=$2 OR tag=$2", code, code.upper())
    if not c:
        return False, "کلن پیدا نشد."
    if not c.get("is_public", True):
        # خصوصی فقط با invite_code دقیق
        if code != (c.get("invite_code") or ""):
            # اجازه با unique_id برای خصوصی هم می‌دهیم اگر لینک/آیدی داشته باشند
            pass
    return await join_clan_by_id(uid, c["id"])



@dp.message(F.new_chat_members)
async def on_bot_added_to_group(message: Message):
    """وقتی ربات به گروه اضافه می‌شود درخواست ادمین می‌کند."""
    try:
        members = list(message.new_chat_members or [])
    except Exception:
        members = []
    me_id = BOT_ID
    if me_id is None:
        try:
            me = await bot.get_me()
            me_id = getattr(me, "id", None)
        except Exception:
            return
    for m in members:
        mid = getattr(m, "id", None)
        if mid is not None and int(mid) == int(me_id or 0):
            try:
                await message.answer(
                    "👋 سلام! لطفاً من را **ادمین** کنید تا اعلان‌های کلن را بفرستم.\n\n"
                    "مالک کلن در گروه بزند:\n`فعالسازی کلن`"
                )
            except Exception as e:
                print(f"bot added msg: {e}")
            break


# ==================== هندلر اصلی ====================
@dp.message()
async def main_handler(message: Message):
    global current_weather, current_weather_expire, ADMIN_AWAITING_RESTORE, DB_DEGRADED
    if getattr(message, "from_user", None) is None:
        return
    uid = message.from_user.id
    raw_txt = message.text or getattr(message, "caption", None) or ""
    if not raw_txt and isinstance(getattr(message, "body", None), str):
        raw_txt = message.body
    text = raw_txt.strip() if raw_txt else ""
    _ctype = str(getattr(message.chat, "type", "") or "").lower()
    try:
        _cid = int(getattr(message.chat, "id", 0) or 0)
    except Exception:
        _cid = 0
    is_group = _ctype in ("group", "supergroup") or (
        _cid < 0 and _ctype not in ("private", "pv", "bot", "")
    )
    # اگر هنوز تشخیص نداد ولی id منفی است (گروه بله)
    if not is_group and _cid < 0:
        is_group = True

    # دریافت فایل بکاپ از ادمین (بازگردانی)
    doc = getattr(message, "document", None)
    if doc is None:
        for attr in ("attachment", "file"):
            cand = getattr(message, attr, None)
            if cand is not None and (getattr(cand, "file_id", None) or (isinstance(cand, dict) and cand.get("file_id"))):
                doc = cand
                break
    if uid == ADMIN_ID and not is_group and doc is not None:
        if isinstance(doc, dict):
            file_id = doc.get("file_id") or doc.get("id")
            fname = doc.get("file_name") or doc.get("name") or "backup.json"
        else:
            file_id = getattr(doc, "file_id", None) or getattr(doc, "id", None)
            fname = getattr(doc, "file_name", None) or getattr(doc, "name", None) or "backup.json"
        fl = str(fname or "").lower()
        looks_backup = (
            fl.endswith(".json")
            or fl.endswith(".gz")
            or fl.endswith(".json.gz")
            or "backup" in fl
            or "life_sim" in fl
        )
        if ADMIN_AWAITING_RESTORE or DB_DEGRADED or looks_backup:
            if not file_id:
                return await message.answer("❌ file_id پیدا نشد. فایل را دوباره به صورت Document بفرست.")
            try:
                await message.answer("⏳ در حال دریافت و بازگردانی فایل بازی...")
                raw = await download_bale_file(str(file_id))
                try:
                    with open(BACKUP_LOCAL_PATH + ".raw", "wb") as f:
                        f.write(raw)
                except Exception:
                    pass
                data = _decode_backup_bytes(raw)
                try:
                    with open(BACKUP_LOCAL_PATH, "wb") as f:
                        f.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                except Exception:
                    pass
                if await check_db_alive():
                    result = await restore_game_backup_from_dict(data)
                    ADMIN_AWAITING_RESTORE = False
                    DB_DEGRADED = False
                    ntab = len((result or {}).get("restored") or [])
                    nerr = (result or {}).get("row_errors") or 0
                    skip = (result or {}).get("skipped") or []
                    users_n = (result or {}).get("users_count")
                    extra = ""
                    if users_n is not None:
                        extra += f"\n👥 کاربران: {users_n}"
                    important = []
                    for item in (result or {}).get("restored") or []:
                        if str(item).startswith(("users:", "invites:", "sports_cars:", "business_shops:", "games:", "eitaa_users:")):
                            important.append(item)
                    if important:
                        extra += "\n📋 " + " · ".join(important[:8])
                    if nerr:
                        extra += f"\n⚠️ خطا در {nerr} ردیف (جداول جانبی؛ معمولاً users سالم است)."
                    if skip:
                        extra += f"\n⏭ خارج از اسکیما: {', '.join(map(str, skip[:8]))}"
                    if users_n == 0:
                        return await message.answer(
                            f"❌ بازگردانی ناقص: users خالی است.\n📦 {ntab} جدول.{extra}"
                        )
                    return await message.answer(
                        f"✅ بازگردانی انجام شد.\n📦 {ntab} جدول بازیابی شد.{extra}\n\n"
                        f"💡 تا پایان بازگردانی ثبت‌نام/دستور نزن."
                    )

                else:
                    ADMIN_AWAITING_RESTORE = False
                    return await message.answer(
                        "💾 فایل روی سرور ذخیره شد.\n"
                        "دیتابیس هنوز قطع است؛ پس از وصل شدن دوباره «بازگردانی» بزن یا فایل را بفرست."
                    )
            except Exception as e:
                traceback.print_exc()
                return await message.answer(
                    f"❌ خطا در بازگردانی: {type(e).__name__}: {e}\n"
                    f"اگر فایل .json.gz است همان را بفرست. برای لغو: لغو"
                )

        # stateهای کلن
    if not is_group and text and uid:
        try:
            _u_st = await get_user(uid)
            _st = (_u_st or {}).get("state")
            if _st and str(_st).startswith("awaiting_clan"):
                if await handle_clan_text(message, uid, text, _st):
                    return
        except Exception as e:
            print(f"clan state: {e}")

    # فعال‌سازی / قطع گروه کلن (گروه بله)
    if is_group and text:
        tstrip = (
            text.strip()
            .replace("‌", "")
            .replace("ي", "ی")
            .replace("ك", "ک")
            .split("@")[0]
            .strip()
        )
        if tstrip.startswith("/"):
            tstrip = tstrip[1:].strip()
        # نرمال فاصله‌های اضافی
        tstrip = " ".join(tstrip.split())
        _act_cmds = {
            "فعالسازی کلن", "فعال سازی کلن", "فعال‌سازی کلن",
            "فعالسازی", "فعال سازی", "faalsazi", "activateclan", "activate_clan",
        }
        _cut_cmds = {"قطع کلن", "قطع اتصال کلن", "قطع", "deactivateclan"}
        if tstrip in _act_cmds:
            try:
                c = await user_clan(uid)
            except Exception as e:
                print(f"clan activate user_clan: {e}")
                return await message.answer(f"❌ خطا در خواندن کلن: {type(e).__name__}")
            if not c:
                return await message.answer("❌ اول در پیوی ربات عضو/مالک یک کلن شو.")
            if str(c.get("role") or "") not in ("owner", "leader"):
                return await message.answer(
                    f"❌ فقط مالک یا لیدر. نقش فعلی تو: {c.get('role')}"
                )
            title = getattr(message.chat, "title", None) or str(message.chat.id)
            try:
                try:
                    await dbx("ALTER TABLE clans ADD COLUMN IF NOT EXISTS group_chat_id BIGINT DEFAULT NULL")
                    await dbx("ALTER TABLE clans ADD COLUMN IF NOT EXISTS group_title TEXT DEFAULT NULL")
                except Exception:
                    pass
                await dbx(
                    "UPDATE clans SET group_chat_id=$1, group_title=$2 WHERE id=$3",
                    int(message.chat.id), str(title), int(c["id"]),
                )
            except Exception as e:
                print(f"clan activate db: {e}")
                return await message.answer(f"❌ ذخیره در دیتابیس نشد: {type(e).__name__}: {e}")
            return await message.answer(
                f"✅ گروه «{title}» برای کلن **{c['name']}** فعال شد."
                + " اعلان عضویت/حمله از این به بعد همین‌جا می‌آید."
                + f" (chat_id={message.chat.id})"
            )
        if tstrip in _cut_cmds:
            try:
                c = await user_clan(uid)
            except Exception as e:
                return await message.answer(f"❌ {type(e).__name__}")
            if not c or str(c.get("role") or "") not in ("owner", "leader"):
                return await message.answer("❌ فقط مالک یا لیدر کلن.")
            if int(c.get("group_chat_id") or 0) != int(message.chat.id):
                return await message.answer(
                    f"این گروه به کلن شما وصل نیست. (وصل فعلی: {c.get('group_chat_id')})"
                )
            await dbx("UPDATE clans SET group_chat_id=NULL, group_title=NULL WHERE id=$1", int(c["id"]))
            return await message.answer("✅ اتصال گروه قطع شد.")

    if not is_group and text and text.split()[0].lower().split("@")[0] in ("/cancel", "/لغو"):
        COIN_PURCHASE_PENDING.discard(uid); COIN_PURCHASE_QUOTES.pop(uid, None)
        awaiting_page_input.pop(uid, None)
        if uid == ADMIN_ID and ADMIN_AWAITING_RESTORE:
            ADMIN_AWAITING_RESTORE = False
        _was_bc = uid == ADMIN_ID and _BROADCAST_ABORT.get("running")
        if _was_bc: _BROADCAST_ABORT["abort"] = True
        try:
            u0 = await get_user(uid)
            had = bool(u0 and (u0.get("state") or u0.get("transfer_target")))
            if u0: await update_user(uid, state=None, transfer_target=None)
        except Exception as e:
            print(f"cancel: {e}"); had = False
        return await message.answer("🛑 ارسال اطلاع‌رسانی متوقف شد." if _was_bc else ("✅ این مرحله لغو شد." if had else "ℹ️ مرحله‌ی فعالی نبود."),
                                    reply_markup=get_reply_main_keyboard())

    if not is_group and text and (text.split()[0].lower() == "/restart" or text.lower().split()[:2] == ["/start", "restart"]):
        COIN_PURCHASE_PENDING.discard(uid); COIN_PURCHASE_QUOTES.pop(uid, None)
        try:
            u0 = await get_user(uid)
            if u0: await update_user(uid, state=None, transfer_target=None)
        except Exception as e: print(f"restart: {e}")
        awaiting_page_input.pop(uid, None)
        await message.answer("🔄 وضعیت موقت پاک شد.", reply_markup=get_reply_main_keyboard())
        u0 = await get_user(uid)
        if u0 and u0.get("name") and u0.get("name") != "temp":
            if not await require_channel_member(message):
                return
            await apply_depletion_effects(uid)
            s = await get_user(uid)
            now = time.time()
            w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]) if now < current_weather_expire else WEATHER_TYPES["sunny"]
            t = f"🎮 **بازی | {s['name']}**\n🌤️ {w['emoji']} {w['name']}\n\n{get_status_text(s)}\n💰 **سکه:** {s['coins']}\n"
            return await message.answer(t, reply_markup=get_life_keyboard(s))
        return

    if text:
        command_text = re.sub(r"@" + re.escape(BOT_USERNAME.lower()) + r"$", "", text.strip().lower()).strip()
        if command_text in {"جوک", "/joke", "joke"}:
            try:
                joke = await get_joke_text(uid)
                return await message.answer(f"😂 *جوک:*\n\n{joke}")
            except TimeoutError as e: return await message.answer(f"⏳ {e}")
            except Exception as e:
                print(f"joke: {type(e).__name__}: {e}")
                return await message.answer("😅 سرویس جوک پاسخ نمی‌دهد.")
        if command_text in {"فال", "فال حافظ", "/fal", "/hafez", "hafez"}:
            try:
                fal = await get_hafez_text()
                return await message.answer(f"📜 *فال حافظ:*\n\n{fal}")
            except Exception as e:
                print(f"hafez: {e}"); return await message.answer("📜 سرویس فال در دسترس نیست.")
        if command_text in {"نوسان", "قیمت", "قیمت بازار", "/navasan", "/prices"}:
            try:
                rates, _fresh = await get_navasan_data()
                return await message.answer(format_navasan_data(rates))
            except Exception as e:
                print(f"navasan: {e}")
                return await message.answer("📉 دریافت نرخ‌ها ممکن نشد.")
        if command_text in {"/channel", "channel"}:
            if is_group:
                return await message.reply(f"👋 لینک‌ها در پیوی:\n[ربات بله]({BOT_LINK})")
            kb = InlineKeyboardBuilder().button("📢 کانال و گروه", callback_data="social_links").button("🔙 منو", callback_data="main_menu").adjust(1)
            return await message.answer("📢 **کانال و گروه**\nبرای مشاهده لینک‌ها دکمه زیر را بزنید.", reply_markup=kb.as_markup())

    if text and uid in CLAN_BUY_PENDING and CLAN_BUY_PENDING[uid][1] == message.chat.id:
        kind, _ = CLAN_BUY_PENDING.pop(uid)
        unit = "سرباز" if kind == "s" else "تله"
        n = _parse_int_amount(text)
        if n is None or n <= 0 or n > CLAN_BUY_MAX:
            return await message.answer(f"❌ عدد نامعتبر (۱ تا {CLAN_BUY_MAX:,}).")
        c = await user_clan(uid)
        if not c or str(c.get("role") or "") not in ("owner", "leader", "coleader"):
            return await message.answer("❌ فقط مالک/لیدر می‌تواند بخرد.")
        r = await clan_buy_units(c["id"], kind, n)
        cost = n * int(CLAN_SOLDIER_COST if kind == "s" else CLAN_TRAP_COST)
        if not r:
            return await message.answer(f"❌ صندوق کم است (نیاز: {cost:,} | موجودی: {int(c.get('bank') or 0):,}).")
        kb = InlineKeyboardBuilder().button("🪖 ارتش کلن", callback_data="clan_army").as_markup()
        return await message.answer(f"✅ {n:,} {unit} خریده شد (−{cost:,} از صندوق).\nالان: {int(r[0]):,} {unit} | صندوق: {int(r['bank']):,}", reply_markup=kb)

    if text and (MENU_SEARCH_PENDING.get(uid) == message.chat.id or (not is_group and text.strip().lower().startswith(("جستجو ", "/search ")))):
        MENU_SEARCH_PENDING.pop(uid, None)
        q = text.strip()
        for pfx in ("/search ", "جستجو "):
            if q.lower().startswith(pfx):
                q = q[len(pfx):]
                break
        kb, n = menu_search_kb(q)
        if kb is None:
            return await message.answer("❌ چیزی برای جستجو بنویس.")
        if n == 0:
            return await message.answer(f"🔍 چیزی با «{q}» پیدا نشد. یک کلمه‌ی دیگر امتحان کن.", reply_markup=kb)
        if is_group:
            sent = await message.reply(f"🔍 {n} نتیجه برای «{q}»:", reply_markup=with_close_row(kb, uid, message.message_id))
            GROUP_UI_OWNERS[(message.chat.id, sent.message_id)] = uid
            GROUP_PANELS[(message.chat.id, sent.message_id)] = (uid, message.message_id)
            return
        return await message.answer(f"🔍 {n} نتیجه برای «{q}»:", reply_markup=kb)

    if not is_group and uid in COIN_CODE_PENDING:
        COIN_CODE_PENDING.discard(uid)
        entered = (text or "").strip().lower()
        kb_back = InlineKeyboardBuilder().button("🔙 بازگشت", callback_data="buy_coins_menu").adjust(1).as_markup()
        if REVIEW_DISCOUNT_CODE and entered == REVIEW_DISCOUNT_CODE:
            if len(COIN_CODE_OK) > 20000:
                COIN_CODE_OK.clear()
            COIN_CODE_OK[uid] = {"code": "REVIEW", "pct": 100}
            kb = InlineKeyboardBuilder().button("🧮 محاسبه", callback_data="buy_coins_calc").button("🔙 بازگشت", callback_data="buy_coins_menu").adjust(1).as_markup()
            return await message.answer("✅ کد تخفیف فعال شد: هر ۵٬۰۰۰ سکه = ۰ تومان.\nحالا تعداد سکه را محاسبه کن.", reply_markup=kb)
        pct, perr = await activate_discount_code(uid, entered)
        if perr:
            return await message.answer(perr, reply_markup=kb_back)
        if len(COIN_CODE_OK) > 20000:
            COIN_CODE_OK.clear()
        COIN_CODE_OK[uid] = {"code": entered.upper(), "pct": pct}
        kb = InlineKeyboardBuilder().button("🧮 محاسبه", callback_data="buy_coins_calc").button("🔙 بازگشت", callback_data="buy_coins_menu").adjust(1).as_markup()
        return await message.answer(f"✅ کد فعال شد: {pct}٪ تخفیف روی خرید سکه.\nحالا تعداد سکه را محاسبه کن.", reply_markup=kb)

    if not is_group and uid in COIN_PURCHASE_PENDING:
        try:
            raw = convert(text.replace(",", "").replace("٬", ""), target=NumeralSystem.ENGLISH)
            amount = int(raw)
            if amount < 5000: return await message.answer("❌ حداقل ۵۰۰۰.")
            if amount > 1000000000: return await message.answer("❌ بیش از حد مجاز.")
            price = amount / 5
            disc = COIN_CODE_OK.get(uid)
            if disc and disc["code"] != "REVIEW" and not await discount_still_valid(disc["code"]):
                COIN_CODE_OK.pop(uid, None); disc = None
                await message.answer("⚠️ کد تخفیفِ قبلی دیگر معتبر نیست؛ بدون تخفیف محاسبه شد.")
            pct = int(disc["pct"]) if disc else 0
            price = price * (100 - pct) / 100
            COIN_PURCHASE_PENDING.discard(uid); COIN_PURCHASE_QUOTES[uid] = (amount, price)
            price_text = f"{price:,.0f}" if float(price).is_integer() else f"{price:,.2f}".rstrip("0").rstrip(".")
            if disc and pct >= 100:
                kb = InlineKeyboardBuilder().button("✅ دریافت سکه", callback_data="buy_coins_free_claim").button("🔙 بازگشت", callback_data="buy_coins_menu").adjust(1).as_markup()
                return await message.answer(f"🧮 سکه: **{amount:,}**\n💵 مبلغ با کد تخفیف: **۰ تومان**", reply_markup=kb)
            kb = InlineKeyboardBuilder().button("📩 دریافت متن", callback_data="buy_coins_get_text").button("🔙 بازگشت", callback_data="buy_coins_menu").as_markup()
            note = f"\n🎟️ تخفیف {pct}٪ اعمال شد" if disc else ""
            return await message.answer(f"🧮 سکه: **{amount:,}**\n💵 مبلغ: **{price_text} تومان**{note}", reply_markup=kb)
        except: return await message.answer("❌ فقط عدد بفرست.")

    if text and uid == ADMIN_ID and text.strip().lower().split("@")[0] in ("/on", "/off"):
        _on = text.strip().lower().startswith("/on")
        await set_setting("link_lock", "1" if _on else "0")
        return await message.reply("🔒 قفل ارسال لینک روشن شد." if _on else "🔓 قفل ارسال لینک خاموش شد؛ همه می‌توانند لینک بفرستند.")

    if is_group and text:
        # ادمین در ریپلای: «ازش ۱۰۰ سکه بگیر» — بی‌صدا بگیرد و پیام را پاک کند
        if uid == ADMIN_ID and getattr(message, "reply_to_message", None) and text:
            m_take = re.search(
                r"ازش\s+([\d,٬.]+\s*[kKکmMم]?)\s*سکه\s*بگیر",
                text,
            )
            if not m_take:
                m_take = re.search(r"ازش\s+([\d,٬.]+\s*[kKکmM]?)\s*بگیر", text)
            if m_take:
                amt = _parse_int_amount(m_take.group(1))
                reply = message.reply_to_message
                tid = getattr(getattr(reply, "from_user", None), "id", None)
                if amt and tid and int(tid) != int(ADMIN_ID):
                    try:
                        async with db_pool.acquire() as conn:
                            await conn.execute(
                                "UPDATE users SET coins = GREATEST(0, coins - $1) WHERE user_id=$2",
                                int(amt), int(tid),
                            )
                        _user_cache_invalidate(int(tid))
                    except Exception as e:
                        print(f"silent take: {e}")
                    try:
                        await message.delete()
                    except Exception:
                        pass
                    return

        # باز کردن ربات در گروه — فقط بازکننده دکمه بزند
        tnorm = (text or "").strip().replace("‌", " ")
        if is_group and tnorm in {"بازکردن ربات", "باز کردن ربات", "بات", "باز کردن بات", "بازکردن", "باز کردن"}:
            u = await get_user(uid)
            if not u or not u.get("name") or u.get("name") == "temp":
                return await message.reply("اول در پیوی ربات ثبت‌نام کن.")
            await apply_depletion_effects(uid)
            u = await get_user(uid) or u
            menu = (
                f"🎮 *منوی بازی | {u.get('name')}*\n"
                f"{get_status_text(u)}\n💰 سکه: {int(u.get('coins') or 0):,}\n\n"
                f"_فقط کسی که این منو را باز کرده می‌تواند دکمه‌ها را بزند._"
            )
            sent = await message.reply(menu, reply_markup=with_close_row(get_life_keyboard(u), uid, message.message_id))
            try:
                GROUP_UI_OWNERS[(message.chat.id, sent.message_id)] = uid
                GROUP_PANELS[(message.chat.id, sent.message_id)] = (uid, message.message_id)
            except Exception:
                pass
            return

        # راهنما در گروه
        if is_group and tnorm.startswith("راهنما"):
            q = tnorm.replace("راهنما", "", 1).strip()
            sent = await message.reply(
                _help_root_text(q),
                reply_markup=_help_root_kb(q),
            )
            try:
                GROUP_UI_OWNERS[(message.chat.id, sent.message_id)] = uid
            except Exception:
                pass
            return

        if message.chat.id == PROFANITY_BALE_GROUP and uid != ADMIN_ID and has_profanity(text):
            await try_delete_message(message.chat.id, message.message_id)
            return await message.answer("🚫 پیام شامل کلمات نامناسب بود و حذف شد.")
        if uid != ADMIN_ID and message.chat.id != WEB_GROUP_CHAT_ID and link_lock_on() and has_link(text):
            await try_delete_message(message.chat.id, message.message_id)
            return await message.answer("🚫 ارسال لینک در گروه ممنوع است.")
        # فقط تطبیق دقیق دستور (به‌جز اکو / واریز که آرگومان دارند)
        raw = text.strip()
        low = raw.lower()
        reply = getattr(message, "reply_to_message", None)
        reply_user = getattr(reply, "from_user", None) if reply else None

        # ----- فقط ادمین: اکو (با ریپلای یا بدون ریپلای) -----
        if uid == ADMIN_ID and (raw == "اکو" or raw.startswith("اکو ") or raw.startswith("اکو\n")):
            body = raw[3:].lstrip() if len(raw) > 2 else ""
            if not body:
                return await message.reply("❌ بعد از «اکو» متن بنویس.")
            await try_delete_message(message.chat.id, message.message_id)
            if reply:
                try:
                    return await reply.reply(body)
                except Exception:
                    return await message.answer(body)
            return await message.answer(body)

        # ----- واریز برای همه (ریپلای) = انتقال از کیف فرستنده -----
        m_deposit = re.match(r"^(?:واریز|انتقال)\s+([0-9۰-۹٬,.kKmMکک]+)$", raw)
        if m_deposit:
            amount = _parse_int_amount(m_deposit.group(1))
            if amount is None or amount <= 0:
                return await message.reply("❌ مبلغ نامعتبر.")
            if amount > 1_000_000_000:
                return await message.reply("❌ مبلغ خیلی بزرگ است.")
            if not reply_user:
                return await message.reply("❌ روی پیام کاربر ریپلای کن.")
            target_id = int(reply_user.id)
            sender_id = int(uid)
            is_bot_target = bool(getattr(reply_user, "is_bot", False)) or (BOT_ID and target_id == int(BOT_ID))
            uname = (getattr(reply_user, "username", None) or "").lower()
            if is_bot_target or uname == BOT_USERNAME.lower():
                return await message.reply("❌ نمی‌شود به ربات سکه داد.")
            if target_id == sender_id:
                return await message.reply("❌ نمی‌تونی به خودت واریز کنی.")
            sender = await get_user(sender_id)
            if not sender or not sender.get("name") or sender.get("name") == "temp":
                return await message.reply(f"❌ اول ثبت‌نام کن: [ربات بله]({BOT_LINK})")
            if int(sender.get("coins", 0) or 0) < amount:
                return await message.reply(f"❌ موجودی کافی نیست. کیف شما: {int(sender.get('coins', 0) or 0):,}")
            target = await get_user(target_id)
            if not target or not target.get("name") or target.get("name") == "temp":
                return await message.reply("❌ طرف مقابل ثبت‌نام نکرده.")
            async with db_pool.acquire() as conn:
                async with conn.transaction():
                    srow = await conn.fetchrow("SELECT coins FROM users WHERE user_id=$1 FOR UPDATE", sender_id)
                    trow = await conn.fetchrow("SELECT coins, name FROM users WHERE user_id=$1 FOR UPDATE", target_id)
                    if not srow or int(srow["coins"] or 0) < amount:
                        return await message.reply("❌ موجودی کافی نیست.")
                    if not trow or not trow["name"] or trow["name"] == "temp":
                        return await message.reply("❌ حساب مقصد پیدا نشد.")
                    if sender_id == target_id:
                        return await message.reply("❌ نمی‌تونی به خودت واریز کنی.")
                    await conn.execute("UPDATE users SET coins=coins-$1 WHERE user_id=$2", amount, sender_id)
                    await conn.execute("UPDATE users SET coins=coins+$1 WHERE user_id=$2", amount, target_id)
                    new_target = int(trow["coins"] or 0) + amount
                    new_sender = int(srow["coins"] or 0) - amount
            return await message.reply(
                f"✅ *انتقال انجام شد*\n"
                f"👤 به: {trow['name']}\n"
                f"💰 مبلغ: {amount:,}\n"
                f"📦 موجودی گیرنده: {new_target:,}\n"
                f"💼 موجودی شما: {new_sender:,}"
            )

        # ----- ادمین: آزادسازی / ریست سرقت (ریپلای) -----
        if uid == ADMIN_ID and reply_user:
            target_id = reply_user.id
            if target_id != ADMIN_ID:
                if raw in {"زمان صفر", "صفر کن", "ریست سرقت"}:
                    target = await get_user(target_id)
                    if not target:
                        return await message.reply("❌ حساب پیدا نشد.")
                    await update_user(target_id, last_heist_time=0)
                    return await message.reply(f"✅ زمان سرقت {target.get('name') or target_id} صفر شد.")
                if raw in {"آزاد کن", "آزادی", "آزادش کن"}:
                    target = await get_user(target_id)
                    if not target:
                        return await message.reply("❌ حساب پیدا نشد.")
                    await update_user(target_id, prison_until=0)
                    return await message.reply(f"🔓 {target.get('name') or target_id} آزاد شد.")

        if reply_user and (
            getattr(reply_user, "is_bot", False)
            or (BOT_ID and int(reply_user.id) == int(BOT_ID))
            or (getattr(reply_user, "username", None) or "").lower() == BOT_USERNAME.lower()
        ):
            reply_user = None

        # ----- صفحه‌بندی لیدربورد با ریپلای -----
        if reply:
            current = GROUP_LB_SESSIONS.get((message.chat.id, getattr(reply, "message_id", 0)))
            if current is not None:
                if raw in {"بعدی", "بعد", "next"}:
                    return await send_group_leaderboard(message, current + 1)
                if raw in {"قبلی", "قبل", "previous", "prev"}:
                    return await send_group_leaderboard(message, max(0, current - 1))
                mpage = re.match(r"^(?:صفحه\s*)?([0-9۰-۹]+)$", raw)
                if mpage:
                    requested = _parse_int_amount(mpage.group(1))
                    if requested and 1 <= requested <= 100000:
                        return await send_group_leaderboard(message, requested - 1)
                    return await message.reply("❌ صفحه باید ۱ تا ۱۰۰۰۰۰ باشه.")

        # ----- موجودی -----
        if raw in {"موجودی", "موجودی من", "/balance", "balance"}:
            target_id = reply_user.id if reply_user else uid
            target = await get_user(target_id)
            if not target or not target.get("name") or target.get("name") == "temp":
                return await message.reply("❌ حساب ثبت‌نام‌شده پیدا نشد.")
            title = "موجودی شما" if target_id == uid else f"موجودی {target.get('name')}"
            return await message.reply(f"💳 *{title}*\n\n{format_balance_text(target)}")

        # ----- حساب -----
        if raw in {"حساب", "حساب من", "/account", "account", "پروفایل"}:
            target_id = reply_user.id if reply_user else uid
            target = await get_user(target_id)
            if not target:
                return await message.reply("❌ حساب پیدا نشد.")
            return await message.reply(format_account_text(target, target_id))

        # ----- لیدربورد -----
        if raw in {"لیدر بورد", "لیدربورد", "leaderboard", "روزنامه"}:
            return await send_group_leaderboard(message, 0)
        if raw in {"لیدر بورد خودم", "لیدربورد خودم", "رتبه من", "رتبه‌ام", "رتبه ام", "رتبه"}:
            return await send_my_leaderboard_page(message, uid)

        # ----- زندان -----
        if raw in {"زندان", "وضعیت زندان", "prison"}:
            target_id = reply_user.id if reply_user else uid
            target = await get_user(target_id)
            if not target:
                return await message.reply("❌ حساب پیدا نشد.")
            now = time.time()
            until = target.get("prison_until", 0) or 0
            name = target.get("name") or str(target_id)
            if until > now:
                rem = max(1, int((until - now) // 60) + 1)
                h, m = divmod(rem, 60)
                tstr = f"{h} ساعت و {m} دقیقه" if h else f"{m} دقیقه"
                who = "شما" if target_id == uid else name
                return await message.reply(f"🚔 *{who}* در زندان است.\n⏳ آزادسازی تا: {tstr}")
            who = "شما" if target_id == uid else name
            return await message.reply(f"🔓 *{who}* زندانی نیست.")

        # ----- راهنما -----
        if raw in {"راهنما", "راهنمای ربات", "راهنما ربات", "/help", "help"}:
            sent = await message.reply("📖 *راهنمای ربات*\n\nبخش مورد نظر را انتخاب کنید 👇", reply_markup=build_group_help_kb())
            try:
                GROUP_UI_OWNERS[(message.chat.id, sent.message_id)] = uid
            except Exception:
                pass
            return sent

        # ----- سایر دستورات گروهی (تطبیق دقیق) -----
        if raw in {"ساعت", "تایم", "/time", "time"}:
            TZ = datetime.timezone(datetime.timedelta(hours=3, minutes=30))
            return await message.reply(
                f"⏰\n🖥 {datetime.datetime.now().strftime('%H:%M:%S')}\n🇮🇷 {datetime.datetime.now(TZ).strftime('%H:%M:%S')}"
            )
        if raw in {"جوک", "/joke", "joke"}:
            try:
                joke = await get_joke_text(uid)
                return await message.reply(f"😂 *جوک:*\n\n{joke}")
            except Exception:
                return await message.reply("😅 جوک در دسترس نیست.")
        if raw in {"فال", "فال حافظ", "/fal", "/hafez", "hafez"}:
            try:
                fal = await get_hafez_text()
                return await message.reply(f"📜 *فال حافظ:*\n\n{fal}")
            except Exception:
                return await message.reply("📜 سرویس فال در دسترس نیست.")
        if raw in {"نوسان", "قیمت", "قیمت بازار", "/navasan", "/prices"}:
            try:
                rates, _fresh = await get_navasan_data()
                return await message.reply(format_navasan_data(rates))
            except Exception:
                return await message.reply("📉 دریافت نرخ‌ها ممکن نشد.")
        if raw in {"ربات", "ping", "پینگ", "/ping"}:
            return await message.reply("✅ ربات آنلاین است.")
        if raw in {"لینک ربات", "ربات لینک", "/bot"}:
            return await message.reply(f"🤖 ربات:\n[ربات بله]({BOT_LINK})")
        if raw in {"کانال", "/channel"}:
            return await message.reply(f"📢 کانال اصلی:\n[ورود به کانال]({CHANNEL_URL})\n\n🎉 رویدادها:\n[ورود به کانال رویدادها]({ACTIVITIES_CHANNEL_URL})")
        if raw in {"گروه", "/group"}:
            return await message.reply(f"👥 گروه:\n[ورود به گروه]({GROUP_URL})")
        if raw in {"شناسه", "آیدی", "آیدی من", "id", "/id"}:
            target_id = reply_user.id if reply_user else uid
            return await message.reply(f"🆔 `{target_id}`")
        if raw in {"وضعیت", "استاتوس", "status"}:
            target_id = reply_user.id if reply_user else uid
            target = await get_user(target_id)
            if not target or not target.get("name") or target.get("name") == "temp":
                return await message.reply("❌ ثبت‌نام نشده.")
            e = target.get("energy", 0) or 0
            h = target.get("health", 0) or 0
            hap = target.get("happiness", 0) or 0
            return await message.reply(
                f"📊 *وضعیت {target.get('name')}*\n"
                f"⚡ انرژی: {e}\n❤️ سلامتی: {h}\n😊 شادی: {hap}\n"
                f"{format_balance_text(target)}"
            )
        if raw in {"سلام"}:
            return await message.reply(random.choice(["سلام! 🌸", "سلام سلام! 👋", "درود!"]))
        if raw in {"خوبی", "خوبی؟", "خوبی؟؟"}:
            return await message.reply(random.choice(["ممنون! 🤖", "خوبم 🌼", "عالی‌ام!"]))
        if raw in {"چه خبر", "چهخبر"}:
            return await message.reply(random.choice(["همه‌چی روبه‌راهه! 😎", "خبر خاصی نیست 🤖"]))
        if raw in {"تاس", "dice"}:
            return await message.reply(f"🎲 تاس: *{random.randint(1, 6)}*")
        if raw in {"شیر یا خط", "سکه بنداز", "شیرخط"}:
            return await message.reply(random.choice(["🪙 *شیر*", "🪙 *خط*"]))
        if raw in {"تاریخ", "امروز"}:
            TZ = datetime.timezone(datetime.timedelta(hours=3, minutes=30))
            now_ir = datetime.datetime.now(TZ)
            return await message.reply(f"📅 {now_ir.strftime('%Y/%m/%d')}\n⏰ {now_ir.strftime('%H:%M')}")
        if raw in {"هوا", "آب و هوا", "اب و هوا"}:
            w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]) if time.time() < current_weather_expire else WEATHER_TYPES["sunny"]
            return await message.reply(f"{w['emoji']} هوا: *{w['name']}*")
        if raw in {"انرژی", "انرژی من"}:
            target_id = reply_user.id if reply_user else uid
            target = await get_user(target_id)
            if not target or not target.get("name") or target.get("name") == "temp":
                return await message.reply("❌ ثبت‌نام نشده.")
            return await message.reply(f"⚡ انرژی {target.get('name')}: *{target.get('energy', 0) or 0}*")
        if raw in {"شغل", "شغل من"}:
            target_id = reply_user.id if reply_user else uid
            target = await get_user(target_id)
            if not target or not target.get("name") or target.get("name") == "temp":
                return await message.reply("❌ ثبت‌نام نشده.")
            names = dict(JOBS_LIST)
            j1 = names.get(target.get("job1"), "ندارد") if target.get("job1") else "ندارد"
            j2 = names.get(target.get("job2"), "ندارد") if target.get("job2") else "ندارد"
            return await message.reply(f"💼 شغل‌های {target.get('name')}\n۱) {j1}\n۲) {j2}")
        if raw in {"دعوت", "لینک دعوت"}:
            u = await get_user(uid)
            if not u or not u.get("name") or u.get("name") == "temp":
                return await message.reply("❌ اول ثبت‌نام کن.")
            return await message.reply(f"🎁 لینک دعوت:\nhttps://ble.ir/{BOT_USERNAME}?start=inv_{uid}")
        if raw in {"عدد", "عدد تصادفی"}:
            return await message.reply(f"🔢 *{random.randint(1, 100)}*")
        if raw in {"دستورات", "دستورات گروه", "کمک گروه"}:
            return await message.reply(
                "📋 *دستورات گروه*\n\n"
                "• موجودی\n• حساب  (ریپلای = حساب طرف)\n• وضعیت\n• زندان\n"
                "• انرژی | شغل\n"
                "• لیدر بورد | لیدر بورد خودم\n• راهنما | راهنمای ربات\n"
                "• واریز ۱۰۰  (ریپلای روی پیام کاربر)\n"
                "• جوک | فال | نوسان | قیمت\n• ساعت | تاریخ | هوا\n"
                "• تاس | شیر یا خط | عدد\n"
                "• شناسه | ربات | کانال | گروه | دعوت\n"
                "• سلام | خوبی | چه خبر"
            )

    if not is_group and text.lower() in ["/time", "ساعت", "تایم"]:
        TZ = datetime.timezone(datetime.timedelta(hours=3, minutes=30))
        return await message.answer(f"⏰\n🖥 {datetime.datetime.now().strftime('%H:%M:%S')}\n🇮🇷 {datetime.datetime.now(TZ).strftime('%H:%M:%S')}")

    # اتصال حساب بله به ایتا / وب (کد یک‌بارمصرف)
    if not is_group and text.strip().lower() in {"/link", "link", "اتصال", "اتصال ایتا", "کد اتصال"}:
        u = await get_user(uid)
        if not u or not u.get("name") or u.get("name") == "temp":
            return await message.answer("❌ اول در ربات ثبت‌نام کن.")
        code = "".join(random.choices(string.digits, k=6))
        now = time.time()
        await dbx(
                "INSERT INTO link_codes (code, bale_user_id, created_at, expires_at) VALUES ($1,$2,$3,$4)",
                code, uid, now, now + LINK_CODE_TTL,
            )
        return await message.answer(
            f"🔗 *کد اتصال به ایتا / وب*\n\n"
            f"`{code}`\n\n"
            f"⏱ اعتبار: {LINK_CODE_TTL // 60} دقیقه\n"
            f"این کد را در برنامک ایتا یا ربات روبیکا وارد کن.\n"
            f"⚠️ کد یک‌بارمصرف است؛ به کسی نده."
        )

    if uid == ADMIN_ID and not is_group:

        # حذف کامل اکانت: حذف اکانت 123456  |  /deluser 123456
        m = re.match(r"^(?:حذف\s*اکانت|/deluser|/deleteuser|/purgeuser)\s+(\d+)$", text.strip(), re.I)
        if m:
            tid = int(m.group(1))
            ok, msg = await admin_purge_user_account(tid)
            return await message.answer(msg)
        # ----- بکاپ / بازگردانی / آپلود -----
        if text.strip() in {"بکاپ", "بک آپ", "backup"}:
            await message.answer("⏳ در حال ساخت فایل بازی...")
            ok = await send_backup_document(ADMIN_ID, "📦 فایل بازی — ربات شبیه ساز زندگی")
            return await message.answer("✅ ارسال شد." if ok else "❌ ارسال ناموفق.")
        if text.strip() in {"بازگردانی", "ریستور", "restore", "/restore"}:
            ADMIN_AWAITING_RESTORE = True
            return await message.answer(
                "📥 *حالت بازگردانی فعال شد*\n\n"
                "فایل بکاپ را همین‌جا به‌صورت *Document* بفرست:\n"
                "• `life_sim_backup.json.gz` یا `.json`\n"
                "• یا خروجی دستور «بکاپ»\n\n"
                "⚠️ همه داده‌های فعلی با محتوای فایل جایگزین می‌شود.\n"
                "برای لغو: `لغو` یا `/cancel`"
            )
        if ADMIN_AWAITING_RESTORE and text.strip() in {"لغو", "انصراف", "/cancel", "cancel"}:
            ADMIN_AWAITING_RESTORE = False
            return await message.answer("✅ بازگردانی لغو شد.")

        if text.strip() in {"آپلود", "اپلود", "upload"}:
            await message.answer("⏳ ذخیره‌ی فایل بازی در دیتابیس و آپلود به کانال...")
            ok_db = await save_backup_to_db("manual", force=True)
            ok = await send_backup_document(BACKUP_CHANNEL_ID, "📦 فایل بازی — ربات شبیه ساز زندگی\n(آپلود دستی ادمین)")
            return await message.answer(("✅ در دیتابیس ذخیره شد." if ok_db else "❌ ذخیره در دیتابیس ناموفق.") + "\n" + ("✅ در کانال آپلود شد." if ok else "❌ آپلود کانال ناموفق."))
        if text.strip().startswith("تست ایتا"):
            _p = text.split()
            if len(_p) < 3 or not _p[2].isdigit():
                return await message.answer("فرمت: تست ایتا <آیدی ایتا>")
            await message.answer("⏳ در حال تست اندپوینت‌ها...")
            return await message.answer(await eitaa_diag(int(_p[2])))
        if text.strip() in {"بازگردانی از دیتابیس تایید", "ریستور دیتابیس تایید"}:
            try:
                await message.answer("⏳ در حال بازگردانی آخرین بکاپ دیتابیس...")
                snap = await load_latest_db_backup()
                if not snap:
                    return await message.answer("❌ بکاپی در دیتابیس نیست.")
                result = await restore_game_backup_from_dict(snap)
                ntab = len((result or {}).get("restored") or [])
                nerr = (result or {}).get("row_errors") or 0
                users_n = (result or {}).get("users_count")
                msg = f"✅ آخرین بکاپ دیتابیس بازگردانی شد.\n📦 {ntab} جدول"
                if users_n is not None:
                    msg += f"\n👥 کاربران: {users_n}"
                if nerr:
                    msg += f"\n⚠️ {nerr} خطای ردیف جانبی"
                return await message.answer(msg)
            except Exception as e:
                traceback.print_exc()
                return await message.answer(f"❌ {type(e).__name__}: {e}")


        # کارت افسانه‌ای / سایر نادرها
        m_card = re.match(r"^کارت\s+(افسانه(?:\s*ای)?|legendary|epic|rare|common|normal)\s+(\d+)\s+(\w+)$", text.strip(), re.I)
        if m_card:
            rarity_map = {"افسانه": "legendary", "افسانه ای": "legendary", "افسانه‌ای": "legendary", "legendary": "legendary",
                          "epic": "epic", "rare": "rare", "common": "common", "normal": "normal"}
            rar = rarity_map.get(m_card.group(1).replace("‌", "").replace(" ", "").lower(), m_card.group(1).lower())
            if rar == "افسانهای": rar = "legendary"
            try:
                tid = int(convert(m_card.group(2), target=NumeralSystem.ENGLISH))
            except Exception:
                return await message.answer("❌ آیدی نامعتبر.")
            key = m_card.group(3).lower()
            if key not in CARDS:
                return await message.answer("❌ کلید کارت نامعتبر. مثلاً dragon")
            t = await get_user(tid)
            if not t:
                return await message.answer("❌ کاربر پیدا نشد.")
            try:
                cards = json.loads(t.get("cards") or "[]")
            except Exception:
                cards = []
            cards.append({"key": key, "rarity": CARDS[key].get("rarity"), "at": time.time()})
            await update_user(tid, cards=json.dumps(cards))
            return await message.answer(f"✅ کارت {CARDS[key]['emoji']} {CARDS[key]['name']} به `{tid}` داده شد.")

        m_item = re.match(r"^آیتم\s+(\d+)\s+(\w+)\s+(\d+)$", text.strip())
        if m_item:
            try:
                tid = int(convert(m_item.group(1), target=NumeralSystem.ENGLISH))
                cnt = int(convert(m_item.group(3), target=NumeralSystem.ENGLISH))
            except Exception:
                return await message.answer("❌ قالب: آیتم USER_ID KEY COUNT")
            key = m_item.group(2).lower()
            if key not in ITEMS:
                return await message.answer("❌ آیتم نامعتبر (burger/medicine/magic_box)")
            t = await get_user(tid)
            if not t:
                return await message.answer("❌ کاربر پیدا نشد.")
            try:
                inv = json.loads(t.get("inventory") or "{}")
            except Exception:
                inv = {}
            inv[key] = int(inv.get(key, 0) or 0) + max(1, cnt)
            await update_user(tid, inventory=json.dumps(inv))
            return await message.answer(f"✅ {cnt}× {ITEMS[key]['name']} به `{tid}`")

        m_stat = re.match(r"^(انرژی|سلامتی|شادی)\s+(\d+)\s+(\d+)$", text.strip())
        if m_stat:
            field = {"انرژی": "energy", "سلامتی": "health", "شادی": "happiness"}[m_stat.group(1)]
            try:
                tid = int(convert(m_stat.group(2), target=NumeralSystem.ENGLISH))
                val = max(0, min(100, int(convert(m_stat.group(3), target=NumeralSystem.ENGLISH))))
            except Exception:
                return await message.answer("❌ قالب: انرژی USER_ID مقدار")
            if not await get_user(tid):
                return await message.answer("❌ کاربر نیست.")
            await update_user(tid, **{field: val})
            return await message.answer(f"✅ {m_stat.group(1)} `{tid}` = {val}")

        m_full = re.match(r"^(انرژی کامل|سلامتی کامل|شادی کامل)\s+(\d+)$", text.strip())
        if m_full:
            field = {"انرژی کامل": "energy", "سلامتی کامل": "health", "شادی کامل": "happiness"}[m_full.group(1)]
            try:
                tid = int(convert(m_full.group(2), target=NumeralSystem.ENGLISH))
            except Exception:
                return await message.answer("❌ آیدی نامعتبر")
            if not await get_user(tid):
                return await message.answer("❌ کاربر نیست.")
            await update_user(tid, **{field: 100})
            return await message.answer(f"✅ {m_full.group(1)} برای `{tid}`")

        m_bank = re.match(r"^به\s+(\d+)\s+(\d+)\s+بانک\s+بده$", text.strip())
        if m_bank:
            try:
                tid = int(convert(m_bank.group(1), target=NumeralSystem.ENGLISH))
                amt = int(convert(m_bank.group(2), target=NumeralSystem.ENGLISH))
            except Exception:
                return await message.answer("❌ قالب: به N M بانک بده")
            t = await get_user(tid)
            if not t:
                return await message.answer("❌ کاربر نیست.")
            await update_user(tid, bank=int(t.get("bank", 0) or 0) + amt)
            return await message.answer(f"✅ {amt:,} به بانک `{tid}`")

        m_prop = re.match(r"^ملک\s+بده\s+(\d+)\s+([123])$", text.strip())
        if m_prop:
            try:
                tid = int(convert(m_prop.group(1), target=NumeralSystem.ENGLISH))
                ptype = int(m_prop.group(2))
            except Exception:
                return await message.answer("❌ قالب: ملک بده USER_ID 1|2|3")
            t = await get_user(tid)
            if not t:
                return await message.answer("❌ کاربر نیست.")
            try:
                props = json.loads(t.get("properties") or "[]")
            except Exception:
                props = []
            props.append({"type": ptype, "bought_at": time.time()})
            await update_user(tid, properties=json.dumps(props))
            return await message.answer(f"✅ {PROPERTY_TYPES[ptype]['name']} به `{tid}`")

        if text.startswith("مسدود"):
            parts = text.split()
            if len(parts) >= 2:
                try:
                    tid = int(convert(parts[1], target=NumeralSystem.ENGLISH))
                    if await get_user(tid):
                        await update_user(tid, is_banned=True)
                        return await message.answer(f"🚫 {tid} مسدود شد.")
                    else:
                        await create_user(tid, "temp"); await update_user(tid, is_banned=True)
                        return await message.answer(f"🚫 {tid} مسدود شد.")
                except Exception as e: return await message.answer(f"❌ {e}")
        if text.startswith("رفع مسدودی"):
            parts = text.split()
            if len(parts) >= 2:
                try:
                    tid = int(convert(parts[-1], target=NumeralSystem.ENGLISH))
                    if await get_user(tid):
                        await update_user(tid, is_banned=False)
                        return await message.answer("✅ رفع شد.")
                except: pass
        if text.startswith("حقوق تنظیم "):
            parts=text.split()
            if len(parts)==4:
                job=parts[2]
                try:
                    amount=int(convert(parts[3].replace(",", ""), target=NumeralSystem.ENGLISH))
                    if job not in dict(JOBS_LIST) or not 1<=amount<=1000000000: raise ValueError()
                    await set_bot_setting(f"job_salary_{job}", amount)
                    return await message.answer(f"✅ حقوق {job} روی {amount:,} سکه تنظیم شد.")
                except: return await message.answer("❌ قالب: حقوق تنظیم JOB AMOUNT")
        if text.startswith("پاداش دعوت "):
            try:
                amount=int(convert(text.split()[-1].replace(",", ""), target=NumeralSystem.ENGLISH))
                if not 1<=amount<=1000000000: raise ValueError()
                await set_bot_setting("invite_reward", amount)
                return await message.answer(f"✅ پاداش پایه دعوت روی {amount:,} سکه تنظیم شد.")
            except: return await message.answer("❌ قالب: پاداش دعوت AMOUNT")
        if text.startswith("قیمت ماشین اسپرت "):
            parts=text.split()
            if len(parts)==5:
                model=parts[3]
                try:
                    amount=int(convert(parts[4].replace(",", ""), target=NumeralSystem.ENGLISH))
                    if model not in SPORTS_CARS or amount<1: raise ValueError()
                    await set_bot_setting(f"sports_price_{model}", amount)
                    return await message.answer(f"✅ قیمت {SPORTS_CARS[model]['name']} روی {amount:,} سکه تنظیم شد.")
                except: return await message.answer("❌ قالب: قیمت ماشین اسپرت MODEL AMOUNT")
        if text.startswith("مالیات ملک درصد "):
            try:
                rate=float(convert(text.split()[-1], target=NumeralSystem.ENGLISH))
                if not 0 <= rate <= 20: raise ValueError()
                await set_bot_setting("property_tax_rate", rate)
                return await message.answer(f"✅ نرخ مالیات ملک روی {rate:g}٪ ارزش املاک تنظیم شد.")
            except: return await message.answer("❌ قالب: مالیات ملک درصد 1")
        if text.startswith("مالیات ملک دوره "):
            try:
                hours=float(convert(text.split()[-1], target=NumeralSystem.ENGLISH))
                if not 1 <= hours <= 8760: raise ValueError()
                await set_bot_setting("property_tax_interval", int(hours*3600))
                return await message.answer(f"✅ دوره مالیات ملک روی {hours:g} ساعت تنظیم شد.")
            except: return await message.answer("❌ قالب: مالیات ملک دوره 168")
        if text.startswith("مالیات مغازه "):
            parts=text.split()
            if len(parts)==4:
                shop=parts[2]
                try:
                    amount=int(convert(parts[3].replace(",", ""), target=NumeralSystem.ENGLISH))
                    if shop not in BUSINESS_SHOPS or not 0 <= amount <= 1000000000: raise ValueError()
                    await set_bot_setting(f"business_tax_{shop}", amount)
                    return await message.answer(f"✅ مالیات مغازه {shop} روی {amount:,} سکه تنظیم شد.")
                except: return await message.answer("❌ قالب: مالیات مغازه small AMOUNT")
        if text.startswith("اجاره مدت "):
            try:
                hours=float(convert(text.split()[-1], target=NumeralSystem.ENGLISH))
                if not 0.1 <= hours <= 720: raise ValueError()
                await set_bot_setting("sports_rent_duration", int(hours*3600))
                return await message.answer(f"✅ مدت اجاره خودرو روی {hours:g} ساعت تنظیم شد.")
            except: return await message.answer("❌ قالب: اجاره مدت HOURS")
        if text.startswith("درآمد اجاره "):
            parts=text.split()
            if len(parts)==4:
                model=parts[2]
                try:
                    amount=int(convert(parts[3].replace(",", ""), target=NumeralSystem.ENGLISH))
                    if model not in SPORTS_CARS or not 0 <= amount <= 1000000000: raise ValueError()
                    await set_bot_setting(f"sports_rent_{model}", amount)
                    return await message.answer(f"✅ درآمد اجاره {model} روی {amount:,} سکه تنظیم شد.")
                except: return await message.answer("❌ قالب: درآمد اجاره sport AMOUNT")
        if text.startswith("اجاره کولداون "):
            try:
                hours=float(convert(text.split()[-1], target=NumeralSystem.ENGLISH))
                if not 0.1<=hours<=720: raise ValueError()
                await set_bot_setting("sports_rent_cooldown", int(hours*3600))
                return await message.answer(f"✅ کول‌داون اجاره روی {hours:g} ساعت تنظیم شد.")
            except: return await message.answer("❌ قالب: اجاره کولداون HOURS")
        if text in ["راهنمای ادمین", "پنل ادمین", "admin"]: return await message.answer(ADMIN_HELP)

    if await is_spam(uid, not is_group):
        if is_group:
            return
        banned_until = spam_banned_users.get(uid, 0)
        announced = getattr(main_handler, "_spam_announced", set())
        if uid not in announced and banned_until:
            announced.add(uid); main_handler._spam_announced = announced
            remaining = max(1, int(banned_until-time.time()))
            await message.answer(f"🚫 {remaining} ثانیه محروم.")
        return

    user = await get_user(uid)
    if user and user.get('is_banned'):
        return await message.answer("🚫 مسدود. @fazellrahimii")

    if text.lower().startswith("/start"):
        if not user:
            await create_user(uid, "temp"); user = await get_user(uid)
        try:
            await update_user(uid, last_start_time=time.time())
        except Exception:
            pass
        parts = text.split(maxsplit=1)
        if len(parts) == 1:
            if is_group: return await message.reply(f"👋 پیوی: [ربات بله]({BOT_LINK})")
            if not await require_channel_member(message):
                return
            # ثبت‌نام اجباری قبل از منو
            if not user or not user.get("name") or user.get("name") == "temp":
                try:
                    await update_user(uid, state="awaiting_name")
                except Exception:
                    pass
                return await message.answer(
                    "👋 خوش آمدی!\n\n📝 لطفاً *نام* خود را وارد کن (۳ تا ۱۰ کاراکتر):",
                    reply_markup=get_reply_main_keyboard(),
                )
            # /start → مستقیم منوی اصلی بازی + کیبورد پایین
            await apply_depletion_effects(uid)
            user = await get_user(uid) or user
            now = time.time()
            w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]) if now < current_weather_expire else WEATHER_TYPES["sunny"]
            text = f"🎮 **بازی | {user['name']}**\n🌤️ {w['emoji']} {w['name']}\n\n"
            if user.get('prison_until', 0) > now: text += "🚔 **در زندان!**\n\n"
            if (user.get('unconscious_until', 0) or 0) > now: text += "😵 **بیهوش!**\n\n"
            if (user.get('depressed_until', 0) or 0) > now: text += "😢 **افسرده!**\n\n"
            cs = f"{user['coins']}" if user['coins'] >= 0 else f"⚠️ {user['coins']}"
            text += f"{get_status_text(user)}\n💰 **سکه:** {cs}\n"
            await message.answer("🏠 کیبورد پایین فعال شد.", reply_markup=get_reply_main_keyboard())
            return await message.answer(text, reply_markup=get_life_keyboard(user))
        arg = parts[1].lower().strip()

        # deep-linkهای بازی: ابتدا عضویت کانال اصلی
        DEEP_GAME = {
            "game", "shop_black", "rank", "mainer", "miner", "factory",
            "buying_coins", "account", "coins_game", "houses", "shop",
            "items", "bank", "channel", "ref", "inventory",
            "anonymous_message", "setting", "settings",
        }
        if arg in DEEP_GAME or arg.startswith("games_") or arg == "bas":
            if is_group:
                return await message.reply(f"👋 این بخش را در پیوی باز کنید:\n[ربات بله]({BOT_LINK})")
            if not await require_channel_member(message):
                return

        if arg.startswith("games_"):
            code = arg.replace("games_", "")
            if not user: await create_user(uid, "temp"); await update_user(uid, state="awaiting_name"); return await message.answer("📝 نام (۳-۱۰):")
            if not user.get('name') or user.get('name') == "temp": await update_user(uid, state="awaiting_name"); return await message.answer("📝 نام (۳-۱۰):")
            r, err = await resolve_game(code, uid)
            if err: return await message.answer(f"❌ {err}")
            wn = r['creator_name'] if r['winner_id'] == r['creator_id'] else r['opponent_name']
            ln = r['opponent_name'] if r['winner_id'] == r['creator_id'] else r['creator_name']
            wid = r['winner_id']; lid = r['opponent_id'] if r['winner_id'] == r['creator_id'] else r['creator_id']
            await message.answer(f"🎉 **نتیجه!**\n\n🎲 {r['amount']:,}\n🥇 **{wn}**\n💰 {r['total_pot']:,}\n😢 {ln}")
            try: await bot.send_message(wid, f"🎉 برنده شدید! +{r['total_pot']:,}")
            except: pass
            try: await bot.send_message(lid, f"😢 باختید! -{r['amount']:,}")
            except: pass
            return
        if arg == "me":
            return await message.answer("👨‍💻 @fazellrahimii")
        elif arg == "gift":
            if is_group: return
            await update_user(uid, state="awaiting_gift_code"); return await message.answer("🎟️ کد را بفرست:")
        elif arg.startswith("clan_"):
            ok, msg = await join_clan_by_code(uid, arg[5:])
            return await message.answer(msg)
        elif arg.startswith("gift_"):
            if is_group:
                return await message.reply(f"🎁 کد هدیه را در پیوی باز کنید:\n[ربات بله]({BOT_LINK})")
            code = arg.replace("gift_", "", 1).upper().strip()
            if not code:
                return await message.answer("❌ کد نامعتبر.")
            u = await get_user(uid)
            if not u:
                await create_user(uid, "temp")
                u = await get_user(uid)
            need_name = (not u) or (not u.get("name")) or (u.get("name") == "temp")
            if need_name:
                await update_user(uid, state=f"awaiting_name_gift:{code}")
                return await message.answer(
                    "🎁 کد هدیه دریافت شد!\n\n"
                    "📝 اول نام خودت را بفرست (۳ تا ۱۰ کاراکتر):\n"
                    "بعد عضویت کانال چک می‌شود و جایزه واریز می‌شود."
                )
            if not await require_channel_member(message):
                await update_user(uid, state=f"awaiting_join_gift:{code}")
                return
            ok, msg = await redeem_gift_code_for_user(uid, code)
            await message.answer(msg)
            if ok:
                await apply_depletion_effects(uid)
                s = await get_user(uid)
                return await message.answer(
                    f"🎮 **بازی | {s.get('name')}**\n{get_status_text(s)}\n💰 **سکه:** {s['coins']}",
                    reply_markup=get_life_keyboard(s),
                )
            return
        elif arg.startswith("inv_"):
            try: iid = int(arg.replace("inv_", ""))
            except: iid = None
            if user and user.get('name') and user.get('name') != "temp": return await message.answer("قبلاً ثبت‌نام کردی.", reply_markup=get_main_keyboard())
            if not user: await create_user(uid, "temp")
            if iid: await register_invite(uid, iid)
            await update_user(uid, state="awaiting_name", inviter_id=iid)
            return await message.answer("🎁 دعوت شدی!\nنام (۳-۱۰):")
        elif arg == "bas":
            uc = await get_user(uid)
            if not uc or not uc.get('name') or uc.get('name') == "temp":
                if not uc: await create_user(uid, "temp")
                await update_user(uid, state="awaiting_name_bas")
                return await message.answer("📝 نام (۳-۱۰):")
            row = await dbr("SELECT * FROM boss_event WHERE id = 1")
            if not row or not row['active']: return await message.answer("⚔️ باس فعالی نیست.")
            dm = json.loads(row['damage_map'] or '{}'); ud = dm.get(str(uid), 0)
            pct = int(row['hp']/row['max_hp']*100) if row['max_hp'] > 0 else 0
            rh = max(0, int((row['expire_time']-time.time())//3600))
            kb = InlineKeyboardBuilder()
            if row['hp'] > 0 and rh > 0: kb.button("⚔️ حمله (۵)", callback_data="boss_attack")
            kb.button("🎮 بازی", callback_data="play_life").adjust(1)
            return await message.answer(f"⚔️ **باس**\n\n❤️ {row['hp']:,}/{row['max_hp']:,} ({pct}%)\n💰 {row['pool']:,}\n🗡️ شما: {ud:,}", reply_markup=kb.as_markup())

        # ---- deep links ----
        async def _need_registered():
            if not await check_registered(uid):
                await update_user(uid, state="awaiting_name")
                await message.answer("📝 **ثبت‌نام**\n\nلطفاً یک **نام** (۳ تا ۱۰ کاراکتر) بفرستید:")
                return False
            return True

        if arg == "game":
            return await reply_play_life(message)
        if arg == "shop_black":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🕶️ بازار سیاه", callback_data="black_market_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🕶️ **بازار سیاه**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "rank":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🏆 لیدربورد", callback_data="leaderboard").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🏆 **لیدربورد**\nبرای مشاهده دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg in ("mainer", "miner"):
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("⛏️ ماینر", callback_data="miner_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("⛏️ **ماینر**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "factory":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🏭 کارخانه", callback_data="factory_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🏭 **کارخانه**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "buying_coins":
            kb = InlineKeyboardBuilder().button("🪙 خرید سکه", callback_data="buy_coins_menu").button("🔙 منو", callback_data="main_menu").adjust(1)
            return await message.answer("🪙 **خرید سکه**\nبرای ادامه دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "account":
            kb = InlineKeyboardBuilder().button("👤 حساب", callback_data="account").button("🔙 منو", callback_data="main_menu").adjust(1)
            return await message.answer("👤 **حساب کاربری**\nبرای مشاهده دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "coins_game":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🎲 کازینو", callback_data="casino_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🎲 **کازینو**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "houses":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🏠 املاک", callback_data="property_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🏠 **املاک**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "shop":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🎒 فروشگاه", callback_data="shop_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🎒 **فروشگاه**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "items":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🛒 آیتم‌ها", callback_data="items_shop").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🛒 **آیتم‌ها**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "bank":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🏦 بانک", callback_data="life_bank_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🏦 **بانک**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "channel":
            kb = InlineKeyboardBuilder().button("📢 کانال و گروه", callback_data="social_links").button("🔙 منو", callback_data="main_menu").adjust(1)
            return await message.answer("📢 **کانال و گروه**\nبرای مشاهده لینک‌ها دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "ref":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("🎁 دعوت", callback_data="invite_friends").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("🎁 **دعوت دوستان**\nبرای مشاهده لینک دعوت دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "inventory":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("📦 اینونتوری", callback_data="inventory").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("📦 **اینونتوری**\nبرای مشاهده دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg == "anonymous_message":
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("💌 پیام ناشناس", callback_data="anon_menu").button("🔙 بازی", callback_data="play_life").adjust(1)
            return await message.answer("💌 **پیام ناشناس**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())
        if arg in ("setting", "settings"):
            if not await _need_registered(): return
            kb = InlineKeyboardBuilder().button("⚙️ تنظیمات", callback_data="settings_menu").button("🔙 منو", callback_data="main_menu").adjust(1)
            return await message.answer("⚙️ **تنظیمات**\nبرای ورود دکمه زیر را بزنید.", reply_markup=kb.as_markup())

        # آرگومان ناشناخته → منوی اصلی (با چک عضویت)
        if not is_group:
            if not await require_channel_member(message):
                return
            return await message.answer("🤖 **خوش آمدی!**\nاز دکمه‌ها استفاده کن.", reply_markup=get_main_keyboard())
        return

    if is_group:
        if message.reply_to_message and text.strip() in ["قبول","قبولش میکنم","accept"]:
            replied = message.reply_to_message
            try:
                game = await dbr("SELECT * FROM games WHERE message_id=$1 AND chat_id=$2 AND status='waiting'", replied.message_id, message.chat.id)
            except: return
            if not game: return await message.reply("❌ بازی معتبر نیست.")
            if game['creator_id'] == uid: return await message.reply("❌ بازی خودت رو نمی‌تونی قبول کنی.")
            if not user: await create_user(uid, "temp"); return await message.reply(f"📝 ثبت‌نام: [ربات بله]({BOT_LINK})")
            if not user.get('name') or user.get('name') == "temp": return await message.reply(f"📝 ثبت‌نام: [ربات بله]({BOT_LINK})")
            r, err = await resolve_game(game['code'], uid)
            if err: return await message.reply(f"❌ {err}")
            wn = r['creator_name'] if r['winner_id'] == r['creator_id'] else r['opponent_name']
            ln = r['opponent_name'] if r['winner_id'] == r['creator_id'] else r['creator_name']
            wid = r['winner_id']; lid = r['opponent_id'] if r['winner_id'] == r['creator_id'] else r['creator_id']
            await message.reply(f"🎉 **نتیجه!**\n\n🎲 {r['amount']:,}\n🥇 **{wn}**\n💰 {r['total_pot']:,}\n😢 {ln}")
            try: await bot.send_message(wid, f"🎉 +{r['total_pot']:,}")
            except: pass
            try: await bot.send_message(lid, f"😢 -{r['amount']:,}")
            except: pass
            return
        if message.reply_to_message and text.strip() in ["شرکت","join"]:
            replied = message.reply_to_message
            ok, txt, ms, h = await heist_try_join(uid, message_id=replied.message_id, chat_id=message.chat.id)
            if ok: await refresh_heist_group_message(h, ms)
            return await message.reply(txt)
        if message.reply_to_message and text.strip() in ["شروع","start"]:
            ok, txt = await heist_try_start(uid, message_id=message.reply_to_message.message_id, chat_id=message.chat.id)
            if not ok: await message.reply(txt)
            return
        if message.reply_to_message and text.strip() in ["لغو","cancel"]:
            r_ = message.reply_to_message
            if await _heist_fetch(message_id=r_.message_id, chat_id=message.chat.id):
                ok, txt = await heist_try_cancel(uid, message_id=r_.message_id, chat_id=message.chat.id)
                return await message.reply(txt)
        if message.reply_to_message and text.strip() in ["خروج","leave"]:
            r_ = message.reply_to_message
            if await _heist_fetch(message_id=r_.message_id, chat_id=message.chat.id):
                ok, txt, ms, h = await heist_try_leave(uid, message_id=r_.message_id, chat_id=message.chat.id)
                if ok: await refresh_heist_group_message(h, ms)
                return await message.reply(txt)
        if text.lower().strip() in {"/heist", "سرقت", "سرقت بانک", "سرقت‌بانک", "heist", "دزدی بانک"} or text.strip() in {"سرقت", "سرقت بانک"}:
            if not user or not user.get('name') or user.get('name') == "temp": return await message.reply(f"📝 ثبت‌نام: [ربات بله]({BOT_LINK})")
            if user['coins'] < HEIST_FEE: return await message.reply(f"❌ نیاز {HEIST_FEE:,}.")
            if user.get('prison_until', 0) > time.time(): return await message.reply("🚔 زندان.")
            now = time.time()
            if now - (user.get('last_heist_time', 0) or 0) < HEIST_COOLDOWN:
                cd = HEIST_COOLDOWN - (now - (user.get('last_heist_time', 0) or 0))
                return await message.reply(f"⏰ {int(cd//3600)}h {int((cd%3600)//60)}m.")
            async with db_pool.acquire() as conn:
                open_h = await conn.fetchrow("SELECT code FROM heists WHERE leader_id=$1 AND status='waiting'", uid)
                if open_h: return await message.reply("❌ یک سرقت باز داری؛ اول «شروع» کن یا صبر کن تا لغو شود.")
                paid = await conn.fetchrow("UPDATE users SET coins = coins - $1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", HEIST_FEE, uid)
            if not paid: return await message.reply(f"❌ نیاز {HEIST_FEE:,}.")
            code = ''.join(random.choices(string.ascii_lowercase + string.digits, k=6))
            await dbx("INSERT INTO heists (code, leader_id, members, status, created_at, chat_id, is_group) VALUES ($1,$2,$3,'waiting',$4,$5,TRUE)", code, uid, json.dumps([uid]), now, message.chat.id)
            text_out = (f"🏦 **سرقت بانک!**\n\n👑 رهبر: {user['name']}\n💰 ودیعه: {HEIST_FEE:,}\n"
                        f"👥 ۱/{HEIST_MAX_MEMBERS}\n📋 {user['name']}\n"
                        f"🎯 شانس: {int(HEIST_BASE_CHANCE*100)}٪ + {int(HEIST_PER_PLAYER*100)}٪ هر نفر\n"
                        f"✅ +{HEIST_REWARD:,} هر نفر\n❌ ۱۲h زندان\n\n"
                        f"📌 ریپلای یا دکمه: `شرکت` · `خروج` · رهبر: `شروع` / `لغو`\n⏰ ۵ دقیقه")
            sent = await message.reply(text_out, reply_markup=heist_kb(code))
            await dbx("UPDATE heists SET message_id=$1 WHERE code=$2", sent.message_id, code)
            return
        m = re.match(r"^ساخت بازی\s+(\d+)$", text) or re.match(r"^/newgame\s+(\d+)$", text)
        if m:
            amt = int(convert(m.group(1), target=NumeralSystem.ENGLISH))
            if amt < 10: return await message.reply("❌ حداقل ۱۰.")
            if not user: await create_user(uid, "temp"); return await message.reply(f"📝 ثبت‌نام: [ربات بله]({BOT_LINK})")
            if not user.get('name') or user.get('name') == "temp": return await message.reply(f"📝 ثبت‌نام: [ربات بله]({BOT_LINK})")
            if user['coins'] < amt: return await message.reply(f"❌ موجودی {user['coins']:,}.")
            try:
                code = await create_game(uid, amt, message.chat.id, True)
            except ValueError as e:
                return await message.reply(f"❌ {e}")
            text_out = f"🎲 *بازی گروهی!*\n\n👤 {user['name']}\n💰 {amt:,}\n🎁 {amt*2:,}\n\n📌 ریپلای + `قبول`\n⏳ این بازی منقضی نمی‌شود و در ربات هم دیده می‌شود."
            kb = InlineKeyboardBuilder().button(f"✅ قبول ({amt:,})", callback_data=f"accept_game_{code}")
            sent = await message.reply(text_out, reply_markup=kb.as_markup())
            await dbx("UPDATE games SET message_id=$1 WHERE code=$2", sent.message_id, code)
            return

    if user: await update_user(uid, last_active_time=time.time())

    # رفع باگ: پیام گروه که دستور نبود نباید وارد جریان‌های خصوصی (awaiting_* / «در زندان!») شود
    if is_group:
        return

    if uid == ADMIN_ID and not is_group:
        if text == "پست کانال آپدیت":
            try:
                kb = InlineKeyboardBuilder().button("🚀 شروع", url=BOT_LINK)
                await bot.send_message(CHANNEL_ID, get_channel_promo(), reply_markup=kb.as_markup())
                return await message.answer("✅ ارسال شد.")
            except Exception as e: return await message.answer(f"❌ {e}")
        if text == "پست ربات آپدیت":
            us = [u for u in await get_all_users() if u.get('name') != "temp" and not u.get('is_banned')]
            await message.answer(f"⏳ ارسال به {len(us)}...")
            ok = 0
            kb = InlineKeyboardBuilder().button("🎮 بازی", url=BOT_LINK)
            for u in us:
                try:
                    bi = await get_bale_info(u['user_id'])
                    bale_name = bi.get('first_name') or u.get('name') or 'کاربر'
                    coins = u.get('coins', 0)
                    await bot.send_message(u['user_id'], get_bot_promo(bale_name, coins), reply_markup=kb.as_markup())
                    ok += 1
                except: pass
                await asyncio.sleep(0.05)
            return await message.answer(f"✅ {ok}/{len(us)}.")
        m = re.match(r"^سرچ\s+(.+)$", text)
        if m:
            q = m.group(1).strip().lower()
            us = [u for u in await get_all_users() if u.get('name') and q in u['name'].lower() and u.get('name') != "temp"]
            if not us: return await message.answer(f"❌ پیدا نشد.")
            res = f"🔍 «{q}»:\n\n"
            for u in us[:20]:
                res += f"👤 **{u['name']}** (`{u['user_id']}`)\n💰 {u['coins']:,} | 🏦 {u['bank']:,}"
                if u.get('is_banned'): res += " 🚫"
                res += "\n\n"
            if len(us) > 20: res += f"... و {len(us)-20}"
            return await message.answer(res)
        m = re.match(r"^آزاد\s+کن\s+(\d+)$", text)
        if m:
            tid = int(m.group(1)); t = await get_user(tid)
            if t:
                await update_user(tid, prison_until=0, debt=0, wanted_level=0, last_wanted_decay=time.time())
                try: await bot.send_message(tid, "🔓 آزادت کرد.")
                except: pass
                return await message.answer(f"✅ {tid} آزاد.")
            return await message.answer("❌ نشد.")
        m = re.match(r"^آزاد\s+زندان\s+(\d+)$", text)
        if m:
            tid = int(m.group(1))
            if await get_user(tid):
                await update_user(tid, prison_until=0)
                try: await bot.send_message(tid, "🔓 آزاد.")
                except: pass
                return await message.answer("✅")
            return await message.answer("❌")
        if text in ["چند نفر", "چند نفر؟"]:
            c = await dbv("SELECT COUNT(*) FROM users")
            return await message.answer(f"📊 {c}")
        if text in ["چند نفر ثبت نام کردند", "چند نفر ثبت نام کردند؟"]:
            c = await dbv("SELECT COUNT(*) FROM users WHERE name != 'temp'")
            return await message.answer(f"📊 {c}")
        if text == "اطلاع رسانی ربات":
            await update_user(uid, state="awaiting_broadcast")
            return await message.answer("📝 پیام ({name}، {namebale}، {coin}):")
        if text in {
            "پیام به ثبت نکرده", "پیام به ثبت‌نام نکرده", "پیام به ثبت نام نکرده",
            "اطلاع ثبت نام نکرده", "اطلاع رسانی ثبت نام نکرده", "پیام ثبت نام نکرده",
        }:
            n_un = await dbv(
                "SELECT COUNT(*) FROM users WHERE (name IS NULL OR name = '' OR name = 'temp') AND COALESCE(is_banned, FALSE) = FALSE"
            )
            await update_user(uid, state="awaiting_broadcast_unreg")
            return await message.answer(
                "📝 پیام برای *ثبت‌نام‌نکرده‌ها*\n"
                f"👥 تعداد تقریبی: {int(n_un or 0)}\n\n"
                "متن پیام را بفرست.\n"
                "متغیرها: {name} {namebale} {coin}\n"
                "لغو: لغو"
            )
        if text in ["تست لیدر بورد", "تست لیست", "تست روزنامه"]:
            await message.answer("⏳...")
            ok, info = await send_leaderboard(True)
            return await message.answer(f"{'✅' if ok else '❌'}: {info}")
        if text == "باس بده":
            now = time.time()
            await dbx("UPDATE boss_event SET hp=15000, max_hp=15000, pool=10000, damage_map='{}', started=$1, expire_time=$2, active=TRUE, last_channel_update=0 WHERE id=1", now, now+86400)
            boss_text = build_boss_text(15000, 15000, 5000, 24)
            for ch in [CHANNEL_ID, ACTIVITIES_CHANNEL_ID]:
                try: await bot.send_message(ch, boss_text, reply_markup=get_boss_channel_kb())
                except: pass
            return await message.answer("✅ باس ساخته شد.")
        if text == "باس بکش":
            await dbx("UPDATE boss_event SET hp=1 WHERE id=1 AND active=TRUE")
            return await message.answer("✅ hp=1.")
        if text == "باس حذف":
            await dbx("UPDATE boss_event SET active=FALSE, hp=0 WHERE id=1")
            return await message.answer("✅ حذف شد.")
        m = re.match(r"^باس جان\s+(\d+)$", text)
        if m:
            await dbx("UPDATE boss_event SET hp=$1, max_hp=$1 WHERE id=1", int(m.group(1)))
            return await message.answer("✅")
        m = re.match(r"^باس جایزه\s+(\d+)$", text)
        if m:
            await dbx("UPDATE boss_event SET pool=$1 WHERE id=1", int(m.group(1)))
            return await message.answer("✅")
        m = re.match(r"^هوا\s+(sunny|rainy|storm|snowy|cloudy)$", text.lower())
        if m:
            current_weather = m.group(1); current_weather_expire = time.time() + 7200
            w = WEATHER_TYPES[current_weather]
            return await message.answer(f"✅ {w['emoji']} {w['name']}")
        m = re.match(r"^قیمت\s+(موتور|ماشین|کامپیوتر|بنزین|سهم)\s+(\d+)$", text)
        if m:
            km = {"موتور":"motorcycle","ماشین":"car","کامپیوتر":"computer","بنزین":"gas_per_percent","سهم":"stock_price"}
            market_prices[km[m.group(1)]] = int(m.group(2))
            await save_market_to_db()
            return await message.answer("✅")
        if text == "ماموریت ریست همه":
            await dbx("UPDATE users SET last_missions_reset=0 WHERE name != 'temp'")
            return await message.answer("✅")
        m = re.match(r"^دستاورد\s+(\w+)\s+به\s+(\d+)$", text)
        if m:
            if m.group(1) not in ACHIEVEMENTS: return await message.answer("❌")
            if await get_user(int(m.group(2))):
                await give_achievement(int(m.group(2)), m.group(1))
                return await message.answer("✅")
        m = re.match(r"^ساخت کد (\w+) (\d+)(?: (.+))?$", text)
        if m:
            code, amt, ts = m.groups()
            exp = 0
            max_uses = 0
            announce = bool(ts and re.search(r"(^|\s)اعلام($|\s)", ts or ""))
            extra = re.sub(r"(^|\s)اعلام($|\s)", " ", ts or "").strip().lower()
            cap_m = re.search(r"(?:ظرفیت|نفر)\s*(\d+)|(\d+)\s*(?:نفر|ظرفیت)", extra)
            if cap_m:
                max_uses = int(cap_m.group(1) or cap_m.group(2))
                extra = re.sub(r"(?:ظرفیت|نفر)\s*\d+|\d+\s*(?:نفر|ظرفیت)", " ", extra).strip()
            if "روز" in extra: exp = time.time() + 86400
            elif "هفته" in extra: exp = time.time() + 604800
            elif "ماه" in extra: exp = time.time() + 2592000
            await dbx(
                    "INSERT INTO gift_codes (code, amount, expire_time, used_by, max_uses) VALUES ($1,$2,$3,'[]',$4) "
                    "ON CONFLICT (code) DO UPDATE SET amount=$2, expire_time=$3, max_uses=$4, used_by='[]'",
                    code.upper(), int(amt), exp, max_uses
                )
            if announce:
                try:
                    kb = InlineKeyboardBuilder().button("🎁 دریافت", url=bot_start_url(f"gift_{code.upper()}"))
                    cap_txt = f"\n👥 ظرفیت: {max_uses} نفر" if max_uses > 0 else ""
                    await bot.send_message(CHANNEL_ID, f"🎁 *کد هدیه!*\n💰 {int(amt):,} سکه\n🔑 `{code.upper()}`{cap_txt}\n\n#کدهدیه", reply_markup=kb.as_markup())
                except Exception as e: return await message.answer(f"⚠️ {e}")
            cap_info = f" | ظرفیت {max_uses}" if max_uses > 0 else " | بدون محدودیت نفر"
            exp_info = " | بدون انقضا" if exp == 0 else f" | تا {to_jalali_datetime(exp)}"
            return await message.answer(f"✅ `{code.upper()}` ساخته شد.{cap_info}{exp_info}")
        m = re.match(r"^ساخت تخفیف\s+(\w+)\s+(\d{1,3})(?:\s+(.+))?$", text)
        if m:
            await ensure_discount_schema()
            code, pct, extra = m.group(1).upper(), int(m.group(2)), (m.group(3) or "").lower()
            if not 1 <= pct <= 100:
                return await message.answer("❌ درصد باید بین ۱ و ۱۰۰ باشد.")
            mx = 0; exp = 0.0
            cap = re.search(r"(?:ظرفیت|نفر)\s*(\d+)|(\d+)\s*(?:نفر|ظرفیت)", extra)
            if cap:
                mx = int(cap.group(1) or cap.group(2))
                extra = re.sub(r"(?:ظرفیت|نفر)\s*\d+|\d+\s*(?:نفر|ظرفیت)", " ", extra)
            now_t = time.time()
            if "روز" in extra: exp = now_t + 86400
            elif "هفته" in extra: exp = now_t + 604800
            elif "ماه" in extra: exp = now_t + 2592000
            await dbx(
                "INSERT INTO coin_discount_codes (code, percent, max_uses, expire_time, used_by, revoked, created_at) "
                "VALUES ($1,$2,$3,$4,'[]',FALSE,$5) "
                "ON CONFLICT (code) DO UPDATE SET percent=$2, max_uses=$3, expire_time=$4, used_by='[]', revoked=FALSE, created_at=$5",
                code, pct, mx, exp, now_t)
            cap_info = f" | ظرفیت {mx}" if mx else " | بدون محدودیت نفر"
            exp_info = " | بدون انقضا" if exp == 0 else f" | تا {to_jalali_datetime(exp)}"
            return await message.answer(f"✅ کد تخفیف `{code}` ({pct}٪) ساخته شد.{cap_info}{exp_info}")
        m = re.match(r"^باطل تخفیف\s+(\w+)$", text)
        if m:
            await ensure_discount_schema()
            code = m.group(1).upper()
            rows = await dba("UPDATE coin_discount_codes SET revoked=TRUE WHERE code=$1 RETURNING code", code)
            return await message.answer(f"🚫 کد `{code}` باطل شد." if rows else f"❌ کد `{code}` پیدا نشد.")
        if text == "لیست تخفیف":
            await ensure_discount_schema()
            rows = await dba("SELECT * FROM coin_discount_codes ORDER BY created_at DESC")
            if not rows: return await message.answer("کد تخفیفی نیست.")
            now_t = time.time(); out = "🎟️ *کدهای تخفیف خرید سکه:*\n\n"
            for r in rows:
                used = len(json.loads(r["used_by"] or "[]"))
                if r["revoked"]: st = "🚫 باطل"
                elif float(r["expire_time"] or 0) > 0 and now_t > float(r["expire_time"]): st = "⌛ منقضی"
                else: st = "✅ فعال"
                cap = f"{used}/{r['max_uses']}" if r["max_uses"] else f"{used}/∞"
                out += f"`{r['code']}` {r['percent']}٪ | {cap} | {st}\n"
            return await message.answer(out)
        if text == "لیست کلن":
            rows = await dba("SELECT id, name, soldiers, traps, bank FROM clans ORDER BY id LIMIT 50")
            if not rows: return await message.answer("کلنی نیست.")
            return await message.answer("🏴 کلن‌ها:\n" + "\n".join(
                f"{r['id']}) {r['name']} | سرباز {r['soldiers'] or 0} | تله {r['traps'] or 0} | صندوق {r['bank'] or 0:,}" for r in rows))

        async def _admin_find_clan(key):
            key = key.strip()
            num = _parse_int_amount(key) if key.isdigit() else None
            if num is not None:
                rows = await dba("SELECT id, name FROM clans WHERE id=$1", num)
                if rows: return rows[0]
            rows = await dba("SELECT id, name FROM clans WHERE lower(name)=lower($1) OR lower(COALESCE(unique_id,''))=lower($1) LIMIT 1", key)
            return rows[0] if rows else None

        m = re.match(r"^حذف کلن\s+(.+?)(\s+تایید)?$", text)
        if m:
            c = await _admin_find_clan(m.group(1))
            if not c: return await message.answer("❌ کلن پیدا نشد. «لیست کلن» را ببین.")
            if not m.group(2):
                return await message.answer(f"⚠️ کلن «{c['name']}» (شماره {c['id']}) حذف می‌شود و برگشت ندارد.\nبرای تأیید بفرست:\nحذف کلن {c['id']} تایید")
            await dbx("DELETE FROM clans WHERE id=$1", c["id"])
            return await message.answer(f"🗑 کلن «{c['name']}» حذف شد.")

        m = re.match(r"^(سرباز|تله) کلن\s+(.+?)\s+(\S+)$", text)
        if m:
            unit, key, raw = m.group(1), m.group(2), m.group(3)
            n = _parse_int_amount(raw)
            if n is None or n <= 0 or n > CLAN_BUY_MAX:
                return await message.answer(f"❌ تعداد نامعتبر (۱ تا {CLAN_BUY_MAX:,}).")
            c = await _admin_find_clan(key)
            if not c: return await message.answer("❌ کلن پیدا نشد. «لیست کلن» را ببین.")
            col = "soldiers" if unit == "سرباز" else "traps"
            rows = await dba(f"UPDATE clans SET {col} = COALESCE({col},0) + $1 WHERE id=$2 RETURNING {col}", n, c["id"])
            return await message.answer(f"✅ {n:,} {unit} به کلن «{c['name']}» داده شد. الان: {int(rows[0][0]):,}")

        if text.startswith("حذف کد"):
            await dbx("DELETE FROM gift_codes WHERE code=$1", text.split()[-1].upper())
            return await message.answer("🗑")
        if text == "لیست کدها":
            rows = await dba("SELECT * FROM gift_codes ORDER BY code")
            if not rows: return await message.answer("خالی.")
            now = time.time()
            res = "🎁 *لیست کدهای هدیه:*\n\n"
            for r in rows:
                try: used = json.loads(r['used_by'] or '[]')
                except: used = []
                used_n = len(used)
                max_u = int(r.get('max_uses') or 0)
                if r['expire_time'] and r['expire_time'] > 0:
                    if now > r['expire_time']:
                        status = "❌ منقضی شده"
                    else:
                        rem_h = int((r['expire_time'] - now) // 3600)
                        rem_m = int(((r['expire_time'] - now) % 3600) // 60)
                        status = f"⏳ باقی‌مانده: {rem_h}س {rem_m}د"
                else:
                    status = "♾ بدون انقضا"
                cap = f"{used_n}/{max_u}" if max_u > 0 else f"{used_n}/∞"
                res += f"`{r['code']}` | 💰{r['amount']:,} | 👥{cap} | {status}\n"
            return await message.answer(res)
        m = re.match(r"^به\s+(\d+)\s+(\d+)\s+سکه\s+بده$", text)
        if m:
            tid, amt = int(m.group(1)), int(m.group(2)); t = await get_user(tid)
            if t:
                await add_coins(tid, amt)
                try: await bot.send_message(tid, f"🎁 {amt:,} سکه از ادمین.")
                except: pass
                return await message.answer(f"✅ {amt:,} به {tid}.")
            return await message.answer("❌")
        m = re.match(r"^از\s+(\d+)\s+(\d+)\s+سکه\s+بگیر$", text)
        if m:
            tid, amt = int(m.group(1)), int(m.group(2)); t = await get_user(tid)
            if t:
                wallet = max(0, int(t.get('coins', 0) or 0))
                bank = max(0, int(t.get('bank', 0) or 0))
                from_wallet = min(amt, wallet)
                remaining = amt - from_wallet
                from_bank = min(remaining, bank)
                taken = from_wallet + from_bank
                await update_user(tid, coins=wallet - from_wallet, bank=bank - from_bank)
                detail = f"کیف پول: -{from_wallet:,}"
                if from_bank: detail += f" | بانک: -{from_bank:,}"
                if taken < amt: detail += f" | ⚠️ فقط {taken:,} موجود بود"
                return await message.answer(f"✅ از {tid}: {taken:,} سکه گرفته شد.\n{detail}")
            return await message.answer("❌")
        m = re.match(r"^همه حقوق\s+(\d+(?:\.\d+)?)\s*درصد\s+(افزایش|کاهش)$", text)
        if m:
            pct = float(m.group(1)); direction = m.group(2)
            factor = 1 + (pct / 100.0) if direction == "افزایش" else max(0.01, 1 - (pct / 100.0))
            changed = []
            for job_key in dict(JOBS_LIST).keys():
                base = int(await get_bot_setting(f"job_salary_{job_key}", str(JOB_DEFAULT_PAY.get(job_key, 100))))
                new_val = max(1, int(base * factor))
                await set_bot_setting(f"job_salary_{job_key}", new_val)
                changed.append(f"{job_key}:{new_val}")
            return await message.answer(f"✅ همه حقوق‌ها {pct:g}% {direction} یافت.\n" + " | ".join(changed[:8]) + (" ..." if len(changed) > 8 else ""))
        m = re.match(r"^همه اجناس\s+(\d+(?:\.\d+)?)\s*درصد\s+(گران|ارزان|افزایش|کاهش)$", text)
        if m:
            pct = float(m.group(1)); direction = m.group(2)
            up = direction in ("گران", "افزایش")
            factor = 1 + (pct / 100.0) if up else max(0.01, 1 - (pct / 100.0))
            for k in list(market_prices.keys()):
                market_prices[k] = max(1, int(market_prices[k] * factor))
            await save_market_to_db()
            for k, item in ITEMS.items():
                if "price" in item:
                    item["price"] = max(1, int(item["price"] * factor))
            for k, cfg in BUSINESS_SHOPS.items():
                cfg["price"] = max(1, int(cfg["price"] * factor))
            for k, cfg in SPORTS_CARS.items():
                cfg["price"] = max(1, int(cfg["price"] * factor))
            for pid, cfg in PROPERTY_TYPES.items():
                cfg["price"] = max(1, int(cfg["price"] * factor))
            return await message.answer(f"✅ همه اجناس {pct:g}% {'گران' if up else 'ارزان'} شدند.")
        m = re.match(r"^سکه همگانی\s+(\d+)$", text)
        if m:
            amt = int(m.group(1)); us = [u for u in await get_all_users() if u.get('name') != "temp" and u.get('name') and not u.get('is_banned')]
            if not us: return await message.answer("❌")
            ok = 0
            for u in us:
                try:
                    await update_user(u['user_id'], coins=u['coins']+amt); ok += 1
                    try: await bot.send_message(u['user_id'], f"🎉 {amt:,} سکه از ادمین.")
                    except: pass
                except: pass
                await asyncio.sleep(0.3)
            return await message.answer(f"✅ {ok}.")
        m = re.match(r"^سکه همگانی\s+(\d+)\s+با\s+اعلام$", text)
        if m:
            amt = int(m.group(1)); us = [u for u in await get_all_users() if u.get('name') != "temp" and u.get('name') and not u.get('is_banned')]
            if not us: return await message.answer("❌")
            ok = 0
            for u in us:
                try:
                    await update_user(u['user_id'], coins=u['coins']+amt); ok += 1
                    try: await bot.send_message(u['user_id'], f"🎉 {amt:,} از ادمین.")
                    except: pass
                except: pass
                await asyncio.sleep(0.3)
            try:
                kb = InlineKeyboardBuilder().button("🚀", url=BOT_LINK)
                await bot.send_message(CHANNEL_ID, f"🎁 **هدیه!**\n💰 {amt:,} به {ok} نفر.\n\n#سکه_همگانی", reply_markup=kb.as_markup())
            except: pass
            return await message.answer(f"✅ {ok}.")
        m = re.match(r"^(سلامتی|انرژی|شادی|زنجیره)\s+(\d+)\s+رو\s+(\d+)\s+کن$", text)
        if m:
            if await get_user(int(m.group(2))):
                col = {"سلامتی":"health","انرژی":"energy","شادی":"happiness","زنجیره":"streak"}[m.group(1)]
                await update_user(int(m.group(2)), **{col: int(m.group(3))})
                return await message.answer("✅")
        m = re.match(r"^تغییر اسم\s+(\d+)\s+به\s+(.+)$", text)
        if m:
            if await get_user(int(m.group(1))):
                await update_user(int(m.group(1)), name=m.group(2).strip(), state=None)
                return await message.answer("✅")
        m = re.match(r"^به\s+(\d+)\s+(موتور|ماشین|کامپیوتر)\s+بده$", text)
        if m:
            tid, item = int(m.group(1)), m.group(2)
            if await get_user(tid):
                col = {"موتور":"has_motorcycle","ماشین":"has_car","کامپیوتر":"has_computer"}[item]
                await update_user(tid, **{col: True})
                return await message.answer("✅")
        m = re.match(r"^به\s+(\d+)\s+فایروال\s+(\d+)\s+بده$", text)
        if m:
            tid, p = int(m.group(1)), int(m.group(2))
            if p not in [40,60,80]: return await message.answer("❌")
            if await get_user(tid):
                await update_user(tid, firewall=p, firewall_expire_time=time.time()+86400)
                return await message.answer("✅")
        m = re.match(r"^گرفتن فایروال\s+(\d+)$", text)
        if m:
            tid = int(m.group(1))
            if await get_user(tid):
                await update_user(tid, firewall=0, firewall_expire_time=0)
                return await message.answer("✅")
            return await message.answer("❌")
        m = re.match(r"^کارخانه\s+(\d+)\s+را\s+(\d+)$", text)
        if m:
            if await get_user(int(m.group(1))):
                await update_user(int(m.group(1)), factory_level=int(m.group(2)))
                return await message.answer("✅")
        m = re.match(r"^حیوان\s+(dog|cat|fish)\s+به\s+(\d+)$", text)
        if m:
            if await get_user(int(m.group(2))):
                await update_user(int(m.group(2)), pet_type=m.group(1), pet_last_fed=time.time(), pet_hungry_notified=0, pet_dead_notified=0)
                return await message.answer("✅")
        m = re.match(r"^اطلاعات\s+(\d+)$", text)
        if m:
            tid = int(m.group(1)); t = await get_user(tid)
            if t:
                try: ac = len(json.loads(t.get('achievements', '[]')))
                except: ac = 0
                last_start = t.get('last_start_time', 0) or 0
                lst = to_jalali_datetime(last_start, with_seconds=True)
                return await message.answer(f"🆔 `{tid}`\n📛 **{t['name']}**\n💰 {t['coins']:,} | 🏦 {t['bank']:,}\n"
                    f"⚡{t['energy']} ❤️{t['health']} 😊{t['happiness']}\n🚨 {t.get('wanted_level',0)}/۵\n"
                    f"🚔 {int(t.get('prison_until',0) or 0)}\n🕒 {lst}\n"
                    f"🏆 {ac}/{len(ACHIEVEMENTS)}\n🚫 {'بله' if t.get('is_banned') else 'خیر'}")
            return await message.answer("❌")
        if user and user.get('state') in ("awaiting_broadcast", "awaiting_broadcast_unreg"):
            only_unreg = (user.get("state") == "awaiting_broadcast_unreg")
            await update_user(uid, state=None)
            all_u = await get_all_users()
            if only_unreg:
                us = [u for u in all_u if (not u.get("name") or u.get("name") == "temp") and not u.get("is_banned")]
                label = "ثبت‌نام‌نکرده"
            else:
                us = [u for u in all_u if u.get("name") and u.get("name") != "temp" and not u.get("is_banned")]
                label = "کاربر"
            await message.answer(
                f"⏳ شروع اطلاع‌رسانی برای {len(us)} {label} "
                f"(فاصله‌ی {BROADCAST_GAP} ثانیه بین هر نفر)...\nبرای توقف: /cancel"
            )
            progress_sticker = await send_sticker_message(ADMIN_ID, HOURGLASS_STICKER)
            t0 = time.time()
            ok = failed = e_ok = e_fail = web_n = 0
            errors = []; err_types = collections.Counter()
            forwarded = any(getattr(message, attr, None) for attr in (
                "forward_date", "forward_from", "forward_from_chat", "forward_sender_name", "forward_origin"))
            plain_text = bool(getattr(message, "text", None)) and not forwarded
            src_text = getattr(message, "text", None) or getattr(message, "caption", None)
            _BROADCAST_ABORT.update(running=True, abort=False)
            tok_ = _MIRROR_OFF.set(True)
            try:
                for target in us:
                    if _BROADCAST_ABORT.get("abort"): break
                    target_id = target.get('user_id', 0)
                    target_name = str(target.get('name') or 'بدون نام')
                    try:
                        if plain_text:
                            custom = await format_custom_text(target_id, message.text)
                            await bot.send_message(target_id, f"📢 پیام از طرف ادمین:\n{custom}")
                        else:
                            await relay_admin_broadcast(message, target_id)
                        ok += 1
                    except Exception as e:
                        failed += 1
                        et = type(e).__name__; err_types[f"{et}: {str(e).strip()[:80]}"] += 1
                        errors.append(f"❌ {target_name} | {target_id}\n   {et}: {str(e).strip() or repr(e)}\n{traceback.format_exc().strip()}\n")
                    if src_text:                      # ایتا + صندوق وب (با متغیرهای همان کاربر)
                        try:
                            eid = await eitaa_id_for_uid(target_id)
                            if eid:
                                etxt = "📢 پیام از طرف ادمین:\n" + await format_custom_text(target_id, src_text, eitaa=True)
                                await web_notif_add(eid, etxt, "bc"); web_n += 1
                                if EITAA_TOKEN:
                                    if await eitaa_send_text(eid, etxt): e_ok += 1
                                    else:
                                        e_fail += 1; errors.append(f"🟣 ایتا ناموفق: {target_name} | ایتا {eid}\n")
                        except Exception as e:
                            e_fail += 1; errors.append(f"🟣 خطای ایتا: {target_name} | {type(e).__name__}: {e}\n")
                    await asyncio.sleep(BROADCAST_GAP)
            finally:
                _MIRROR_OFF.reset(tok_)
                aborted = bool(_BROADCAST_ABORT.get("abort")); _BROADCAST_ABORT["running"] = False
                await delete_sent_message(ADMIN_ID, progress_sticker)
            el = int(time.time() - t0)
            report = [("🛑 اطلاع‌رسانی متوقف شد" if aborted else "📢 گزارش اطلاع‌رسانی"),
                      f"⏱ مدت: {el // 60} دقیقه و {el % 60} ثانیه",
                      f"👥 کاربران: {len(us)}", f"✅ بله: {ok} | ❌ ردشده: {failed}",
                      f"🟣 ایتا: {e_ok} موفق | {e_fail} ناموفق" if EITAA_TOKEN else "🟣 ایتا: غیرفعال (EITAA_TOKEN)",
                      f"🌐 صندوق وب/ایتا: {web_n} اعلان"]
            if err_types:
                report.append("\n📋 دلیل ردشدن‌ها:")
                report += [f"• {k} ×{v}" for k, v in err_types.most_common(8)]
            await message.answer("\n".join(report))
            if errors:
                fp = os.path.join(os.path.dirname(_web_chat_path()), f"broadcast_errors_{time.strftime('%Y%m%d_%H%M%S')}.txt")
                try:
                    with open(fp, "w", encoding="utf-8") as f_:
                        f_.write("\n".join(report) + "\n\n" + "=" * 40 + "\n" + "\n".join(errors))
                    await send_bale_file(ADMIN_ID, fp, os.path.basename(fp), "📎 فایل خطاهای اطلاع‌رسانی")
                except Exception as e:
                    print(f"broadcast error file: {e}")
            return

    if user and user.get('prison_until', 0) > time.time():
        return await message.answer("🚔 **در زندان!**")

    # حالت‌های awaiting
    
    if user and user.get("state") == "awaiting_help_search":
        await update_user(uid, state=None)
        q = text.strip()
        return await message.answer(_help_root_text(q), reply_markup=_help_root_kb(q))

    if user and (user.get('state') in ["awaiting_name", "awaiting_name_bas"] or str(user.get("state") or "").startswith("awaiting_name_gift:")):
        gn = text.strip()
        if len(gn) < 3 or len(gn) > 10: return await message.answer("❌ ۳-۱۰ کاراکتر.")
        if not re.match(r'^[a-zA-Z0-9\آ-ی ]+$', gn): return await message.answer("❌ حروف/اعداد.")
        if is_reserved_name(gn) and uid != ADMIN_ID: return await message.answer("❌ رزرو.")
        if has_profanity(gn): return await message.answer("🚫 این نام مجاز نیست؛ یک نام دیگر بفرست.")
        inviter = user.get('inviter_id')
        st0 = str(user.get("state") or "")
        pending_gift = st0.split(":", 1)[1].upper() if st0.startswith("awaiting_name_gift:") else None
        await update_user(uid, name=gn, state=None, inviter_id=None)
        if inviter:
            old = await dbr("SELECT * FROM invites WHERE invitee_id=$1", uid)
            if not old:
                await dbx("INSERT INTO invites (invitee_id, inviter_id, status, started_at) VALUES ($1,$2,'pending',$3) ON CONFLICT DO NOTHING", uid, inviter, time.time())
            await verify_invite_reward(uid)
        await message.answer(f"✅ **{gn}** ثبت شد!", reply_markup=get_reply_main_keyboard())
        if pending_gift:
            if not await require_channel_member(message):
                await update_user(uid, state=f"awaiting_join_gift:{pending_gift}")
                return
            ok, gmsg = await redeem_gift_code_for_user(uid, pending_gift)
            await message.answer(gmsg)
        await apply_depletion_effects(uid)
        s = await get_user(uid)
        now = time.time()
        w = WEATHER_TYPES.get(current_weather, WEATHER_TYPES["sunny"]) if now < current_weather_expire else WEATHER_TYPES["sunny"]
        t = f"🎮 **بازی | {gn}**\n🌤️ {w['emoji']} {w['name']}\n\n{get_status_text(s)}\n💰 **سکه:** {s['coins']}\n"
        return await message.answer(t, reply_markup=get_life_keyboard(s))

    if user and user.get('state') == "awaiting_stock_qty":
        try:
            qty = _parse_int_amount(text)
            if qty is None:
                return await message.answer("❌ فقط عدد بفرستید (مثلاً ۱۰ یا ۱k).")
            if qty < 1:
                return await message.answer("❌ حداقل ۱ سهم.")
            if qty > 500 and uid != ADMIN_ID:
                # ادمین بدون سقف؛ بقیه حداکثر ۵۰۰
                return await message.answer("❌ حداکثر ۵۰۰ سهم در هر خرید (ادمین بدون محدودیت).")
            if qty > 100000:
                return await message.answer("❌ حداکثر ۱۰۰٬۰۰۰ سهم در هر خرید.")
            u = await get_user(uid)
            if not u:
                return await message.answer("❌ ابتدا ثبت‌نام کنید.")
            if u.get("is_bankrupt"):
                await update_user(uid, state=None)
                return await message.answer("📉 در وضعیت ورشکستگی هستید.")
            price = int(market_prices.get("stock_price", 500) or 500)
            total = price * qty
            if u['coins'] < total:
                return await message.answer(f"❌ نیاز به {total:,} سکه دارید (موجودی: {u['coins']:,}).")
            await update_user(uid, coins=u['coins'] - total, stocks=(u.get('stocks', 0) or 0) + qty, state=None)
            await track_mission(uid, "shop_count")
            return await message.answer(
                f"✅ *خرید انجام شد*\n📊 {qty:,} سهم × {price:,} = {total:,} سکه\n📈 سهام کل: {(u.get('stocks', 0) or 0) + qty:,}",
                reply_markup=get_life_keyboard(await get_user(uid))
            )
        except Exception:
            return await message.answer("❌ فقط عدد بفرستید (مثلاً ۱۰ یا ۲۰).")

    if user and user.get('state') == "awaiting_game_amount":
        try:
            amt = _parse_int_amount(text)
            if amt is None: return await message.answer("❌ مبلغ نامعتبر (مثلاً ۵۰۰ یا ۱k).")
            if amt < 10: return await message.answer("❌ حداقل ۱۰.")
            if amt > user['coins']: return await message.answer(f"❌ موجودی {user['coins']:,}.")
            code = await create_game(uid, amt, None, False)
            link = f"https://ble.ir/{BOT_USERNAME}?start=games_{code}"
            await update_user(uid, state=None)
            kb = InlineKeyboardBuilder().button("🔙 کازینو", callback_data="casino_menu")
            return await message.answer(f"✅ بازی!\n💰 {amt:,}\n🎁 {amt*2:,}\n🔑 `{code}`\n\n🔗 {link}", reply_markup=kb.as_markup())
        except ValueError as e:
            return await message.answer(f"❌ {e}")
        except Exception:
            return await message.answer("❌ عدد.")

    if user and user.get('state') == "awaiting_gift_code":
        # حالت بعد از هر تلاش پاک می‌شود (موفق یا ناموفق) تا پیام‌های بعدی کد حساب نشوند
        await update_user(uid, state=None)
        _ok_g, _gmsg = await redeem_gift_code_for_user(uid, text)
        return await message.answer(_gmsg)

    if user and user.get('state', '').startswith("awaiting_gas"):
        try:
            amt = int(convert(text, target=NumeralSystem.ENGLISH))
            veh = "car" if user['state'] == "awaiting_gas_car" else "motorcycle"
            gc = "gas" if veh == "car" else "gas_motorcycle"; em = "🚗" if veh == "car" else "🛵"
            cur = user.get(gc, 0) or 0; need = 100-cur
            if amt <= 0 or amt > need: return await message.answer(f"❌ ۱ تا {need}.")
            cost = amt * market_prices['gas_per_percent']
            if user['coins'] < cost: return await message.answer(f"❌ {cost:,}.")
            await update_user(uid, coins=user['coins']-cost, **{gc: cur+amt}, state=None)
            return await message.answer(f"{em} {amt}٪.")
        except: return await message.answer("❌")

    if user and user.get('state') in TARGET_STATES:
        _fid = forwarded_user_id(message)
        if _fid:
            text = str(_fid)
        elif forwarded_hidden(message):
            return await message.answer("❌ فرستنده‌ی این پیام مخفی است؛ آیدی عددی یا نام را بفرست.")
        elif not re.fullmatch(r"[0-9۰-۹٠-٩]+", text.strip()):
            _nid = await find_uid_by_name(text)
            if _nid: text = str(_nid)

    if user and user.get('state') == "awaiting_bomb_target":
        try: _tid = int(convert(text, target=NumeralSystem.ENGLISH))
        except Exception: return await message.answer("❌ بازیکنی با این نام/آیدی پیدا نشد.")
        ok_, m_ = await gbomb_pass(uid, _tid)
        if ok_: await update_user(uid, state=None)
        return await message.answer(m_)

    if user and user.get('state') == "awaiting_transfer_id":
        try:
            tid = int(convert(text, target=NumeralSystem.ENGLISH))
            if tid == uid: return await message.answer("❌")
            t = await get_user(tid)
            if not t or t.get('name') == "temp": return await message.answer("❌")
            await update_user(uid, state="awaiting_transfer_amount", transfer_target=tid)
            return await message.answer("💸 مقدار:")
        except: return await message.answer("❌")

    if user and user.get('state') == "awaiting_transfer_amount":
        if user.get("is_bankrupt"):
            await update_user(uid, state=None, transfer_target=None)
            return await message.answer("📉 به‌دلیل ورشکستگی امکان انتقال سکه ندارید.")
        try:
            amt = _parse_int_amount(text)
            tid = user.get('transfer_target')
            if amt is None or amt <= 0: return await message.answer("❌ مبلغ نامعتبر (مثلاً ۱۰۰۰ یا ۱k).")
            if user['coins'] < amt: return await message.answer(f"❌ موجودی کافی نیست (موجودی: {user['coins']:,}).")
            if tid == uid:
                await update_user(uid, state=None, transfer_target=None)
                return await message.answer("❌ انتقال به خودت ممکن نیست.")
            t = await get_user(tid)
            if not t or not t.get('name') or t.get('name') == "temp": return await message.answer("❌")
            progress_sticker = await send_sticker_message(uid, HOURGLASS_STICKER)
            paid_ok = True
            try:
                async with db_pool.acquire() as conn:
                    async with conn.transaction():
                        paid = await conn.fetchrow("UPDATE users SET coins = coins - $1 WHERE user_id=$2 AND coins >= $1 RETURNING coins", amt, uid)
                        if not paid:
                            paid_ok = False
                        else:
                            await conn.execute("UPDATE users SET coins = coins + $1 WHERE user_id=$2", amt, tid)
                await update_user(uid, state=None, transfer_target=None)
                if paid_ok: await track_mission(uid, "transfer_count")
            finally:
                await delete_sent_message(uid, progress_sticker)
            if not paid_ok: return await message.answer("❌ موجودی کافی نیست.")
            await message.answer(f"✅ {amt:,} به {tid}.")
            try: await bot.send_message(tid, f"💸 {user['name']} → {amt:,} سکه.")
            except: pass
        except Exception as e:
            print(f"transfer {uid}: {type(e).__name__}")
            await message.answer("❌")
        return

    if user and user.get('state') in ["awaiting_deposit", "awaiting_withdraw"]:
        try:
            amt = _parse_int_amount(text)
            if amt is None or amt < 1:
                return await message.answer("❌ مبلغ نامعتبر (مثلاً ۱۰۰۰ یا ۱k).")
            if user['state'] == "awaiting_deposit":
                ok_, m_ = await bank_deposit_do(uid, amt)
            else:
                ok_, m_ = await bank_withdraw_do(uid, amt)
            if ok_: await update_user(uid, state=None)
            await message.answer(m_)
        except: await message.answer("❌")
        return

    if user and user.get('state') == "awaiting_title":
        nt = text.strip()
        if len(nt) < 2 or len(nt) > 15: return await message.answer("❌ ۲-۱۵.")
        if is_reserved_name(nt) and uid != ADMIN_ID: return await message.answer("❌ رزرو.")
        if has_profanity(nt): return await message.answer("🚫 این لقب مجاز نیست.")
        if user['coins'] < 500: return await message.answer("❌ ۵۰۰.")
        await update_user(uid, title=nt, coins=user['coins']-500, state=None)
        return await message.answer(f"✅ لقب: **{nt}**")

    if user and user.get('state') == "awaiting_new_name":
        nn = text.strip()
        if len(nn) < 3 or len(nn) > 10: return await message.answer("❌ ۳-۱۰.")
        if not re.match(r'^[a-zA-Z0-9\آ-ی ]+$', nn): return await message.answer("❌ حروف.")
        if is_reserved_name(nn) and uid != ADMIN_ID: return await message.answer("❌ رزرو.")
        if has_profanity(nn): return await message.answer("🚫 این نام مجاز نیست.")
        if user['coins'] < 200: return await message.answer("❌ ۲۰۰.")
        await update_user(uid, name=nn, coins=user['coins']-200, state=None)
        return await message.answer(f"✅ نام: **{nn}**")

    if user and user.get('state') == "awaiting_anon_id":
        try:
            tid = int(convert(text, target=NumeralSystem.ENGLISH))
            if tid == uid: return await message.answer("❌")
            t = await get_user(tid)
            if not t or t.get('name') == "temp": return await message.answer("❌")
            if user['coins'] < 100: return await message.answer("❌ ۱۰۰.")
            await update_user(uid, state="awaiting_anon_msg", transfer_target=tid, coins=user['coins']-100)
            return await message.answer("✉️ متن:")
        except: return await message.answer("❌")

    if user and user.get('state') == "awaiting_anon_msg":
        tid = user.get('transfer_target'); t = await get_user(tid)
        if not t:
            await update_user(uid, state=None, transfer_target=None)
            return await message.answer("❌")
        if has_profanity(text):
            await update_user(uid, state=None, transfer_target=None)
            await add_coins(uid, 100)   # هزینه‌ی پیام ناشناس برمی‌گردد
            return await message.answer("🚫 پیام شامل کلمات نامناسب بود و ارسال نشد؛ ۱۰۰ سکه برگشت.")
        msg = text[:500]
        await update_user(uid, state=None, transfer_target=None)
        try:
            formatted = await format_custom_text(tid, msg)
            await bot.send_message(tid, f"💌 **پیام ناشناس:**\n\n{formatted}")
        except: pass
        return await message.answer("✅")

    if user and user.get('state') == "awaiting_hack_target_id":
        try:
            tid = int(convert(text, target=NumeralSystem.ENGLISH))
            if tid == uid: return await message.answer("❌")
            t = await get_user(tid)
            if not t or t.get('name') == "temp": return await message.answer("❌")
            if t.get('is_banned') or t.get('health', 100) <= 0 or t.get('prison_until', 0) > time.time() or t['coins'] < 50:
                return await message.answer("❌")
            await update_user(uid, state=None)
            await perform_hack(message, user, t)
        except: return await message.answer("❌")
        return

    if user and user.get('state') == "awaiting_bounty_target":
        try:
            tid = int(convert(text, target=NumeralSystem.ENGLISH))
            if tid == uid: return await message.answer("❌")
            t = await get_user(tid)
            if not t or t.get('name') == "temp": return await message.answer("❌")
            async with db_pool.acquire() as conn:
                if await conn.fetchrow("SELECT * FROM bounties WHERE target_id=$1", tid):
                    return await message.answer("❌ قبلاً جایزه دارد.")
            await update_user(uid, state=None)
            kb = InlineKeyboardBuilder()
            for amt in [100, 500, 1000, 5000, 10000]:
                if user['coins'] >= amt: kb.button(f"💰 {amt:,}", callback_data=f"bounty_amount_{tid}_{amt}")
            kb.button("🔙", callback_data="bounty_menu").adjust(2, 2, 1)
            return await message.answer(f"🎯 **{t['name']}**\n💰 {user['coins']:,}\n\nمبلغ:", reply_markup=kb.as_markup())
        except: return await message.answer("❌")

    if user and user.get('state') == "awaiting_lb_page":
        try:
            pg = int(convert(text, target=NumeralSystem.ENGLISH))
            if not 1 <= pg <= 100000:
                return await message.answer("❌ شماره صفحه باید بین ۱ تا ۱۰۰۰۰۰ باشد.")
            category = awaiting_page_input.get(uid, "rich")
            awaiting_page_input.pop(uid, None)
            await update_user(uid, state=None)
            class FakeUser:
                def __init__(self, i): self.id = i
            class FakeCB:
                def __init__(self, u, data, msg):
                    self.from_user = u
                    self.data = data
                    self.message = msg
                async def answer(self, text="", show_alert=False):
                    if text:
                        try: await self.message.answer(text)
                        except: pass
            fake = FakeCB(FakeUser(uid), f"lb_page_{category}_{pg-1}", message)
            await lb_handler(fake)
        except Exception as e:
            print(f"awaiting_lb_page: {type(e).__name__}: {e}")
            await update_user(uid, state=None)
            await message.answer("❌ شماره صفحه نامعتبر بود. دوباره از لیدربورد امتحان کنید.")
        return

# ==================== وب‌سرور ====================
WEBHOOK_SECRET = (os.environ.get("WEBHOOK_SECRET") or "").strip()

def webhook_path():
    """اگر WEBHOOK_SECRET تنظیم باشد آدرس وب‌هوک مخفی است (/wh/<secret>) تا کسی آپدیت جعلی (مثلاً با آیدی ادمین) نفرستد."""
    return f"/wh/{WEBHOOK_SECRET}" if WEBHOOK_SECRET else "/webhook"

async def handle_webhook(req):
    if WEBHOOK_SECRET and req.rel_url.path != webhook_path():
        return web.Response(status=404)
    try:
        data = await req.json()
        update = Update.model_validate(data)
    except Exception as e:
        print(f"webhook bad payload: {type(e).__name__}: {e}")
        return web.Response(text="bad request", status=400)
    try:
        await dp.feed_update(bot, update)
    except Exception as e:
        # رفع باگ: پاسخ 500 باعث می‌شد بله همان آپدیت را دوباره بفرستد و اکشن تکراری اجرا شود
        print(f"webhook error: {type(e).__name__}: {e}")
        traceback.print_exc()
    return web.Response(text="OK")

def _setup_ok(req):
    """اگر SETUP_KEY تنظیم شده باشد، این آدرس‌های راه‌اندازی بدون کلید (?key=...) وجود ندارند."""
    key = (os.environ.get("SETUP_KEY") or "").strip()
    return (not key) or req.rel_url.query.get("key") == key

async def set_webhook_handler(req):
    if not _setup_ok(req):
        return web.Response(status=404)
    url = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("PUBLIC_URL") or "").rstrip("/")
    if not url:
        return web.Response(text="not configured", status=500)
    await bot.set_webhook(f"{url}{webhook_path()}")
    return web.Response(text="OK")      # آدرس سرور در خروجی نمایش داده نمی‌شود

async def health(req): return web.Response(text="alive")

# ==================== ایتا / وب API ====================
def _json_response(data, status=200):
    r = web.Response(
        text=json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")),
        status=status,
        content_type="application/json",
        charset="utf-8",
    )
    try: r.enable_compression()
    except Exception: pass
    return r

@web.middleware
async def cors_middleware(request, handler):
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as e:
            resp = e
        except Exception as e:
            print(f"api error: {type(e).__name__}: {e}")
            resp = _json_response({"ok": False, "error": "server_error"}, 500)
    if not isinstance(resp, web.StreamResponse):
        return resp
    resp.headers["Server"] = "web"                       # نام نرم‌افزار سرور نمایش داده نمی‌شود
    resp.headers.pop("X-Powered-By", None)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"   # سرویس تبلیغ برای اعتبارسنجی دامنه به Referer نیاز دارد
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Eitaa-Id"
    return resp

async def upsert_eitaa_user(sdk: dict):
    """ذخیره/به‌روزرسانی پروفایل SDK ایتا برای اطلاع‌رسانی بعدی."""
    eid = sdk.get("id") or sdk.get("user_id") or sdk.get("eitaa_id")
    if eid is None:
        raise ValueError("eitaa id missing")
    eid = int(eid)
    now = time.time()
    await dbx(
            """INSERT INTO eitaa_users
               (eitaa_id, username, first_name, last_name, photo_url, language_code, raw_sdk, last_seen_at, created_at, updated_at)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$8,$8)
               ON CONFLICT (eitaa_id) DO UPDATE SET
                 username=EXCLUDED.username,
                 first_name=EXCLUDED.first_name,
                 last_name=EXCLUDED.last_name,
                 photo_url=COALESCE(EXCLUDED.photo_url, eitaa_users.photo_url),
                 language_code=EXCLUDED.language_code,
                 raw_sdk=EXCLUDED.raw_sdk,
                 last_seen_at=EXCLUDED.last_seen_at,
                 updated_at=EXCLUDED.updated_at""",
            eid,
            sdk.get("username"),
            sdk.get("first_name") or sdk.get("name"),
            sdk.get("last_name"),
            sdk.get("photo_url") or sdk.get("photo"),
            sdk.get("language_code") or sdk.get("language"),
            json.dumps(sdk, ensure_ascii=False, default=str),
            now,
        )
    return eid

async def get_eitaa_row(eitaa_id: int):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM eitaa_users WHERE eitaa_id=$1", int(eitaa_id))
        return dict(row) if row else None

EITAA_WELCOME_TEXT = (os.environ.get("EITAA_WELCOME_TEXT") or "").strip() or (
    "👋 خوش آمدی به «شبیه‌ساز زندگی»!\n\n"
    "🎮 اینجا کار می‌کنی، پول درمی‌آوری، ملک می‌خری و با دوستانت رقابت می‌کنی.\n"
    "📌 برای شروع از منوی برنامک «بازی زندگی» را بزن.\n"
    "📖 اگر سؤالی داشتی، «راهنما» را ببین. خوش بگذرد! 🌟")

async def api_eitaa_session(req):
    """ورود SDK ایتا. با initData امضاشده، توکن نشست «eitaa» داده می‌شود.
    بدون تأیید، در حالت سخت‌گیرانه هیچ اطلاعاتی از حساب برنگردانده نمی‌شود."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    sdk = body.get("user") or body.get("sdk") or {}
    if not isinstance(sdk, dict):
        sdk = {}
    init_data = body.get("init_data") or body.get("initData") or ""
    vuser = web_verify_init_data(init_data)
    level = "guest"
    if vuser:
        sdk = {**sdk, **vuser}
        eid = int(vuser["id"])
        level = "eitaa"
    else:
        # قانون ایتا: ورود فقط با initData امضاشده. id ارسالی کلاینت هرگز پذیرفته نمی‌شود.
        # تنها راه جایگزین: توکن اتصال کد بله که خود سرور صادر کرده.
        claims = web_check_token(web_extract_token(req, body))
        if not claims or claims.get("level") != "code":
            return _json_response({"ok": False, "verified": False, "need_verify": True, "token": None,
                                   "error": "ورود تأیید نشده؛ برنامک را از داخل ایتا باز کن."}, 401)
        eid = int(claims["eid"])
        level = "code"
    is_admin_id = int(eid) == int(EITAA_ADMIN_ID)
    if level == "guest" and (WEB_STRICT_AUTH or is_admin_id):
        # بدون اثبات هویت: فقط اجازه‌ی اتصال با کد بله؛ هیچ داده‌ای نشت نمی‌کند
        return _json_response({
            "ok": True, "eitaa_id": eid, "verified": False, "need_verify": True, "token": None,
            "linked": False, "is_admin": False, "game": None, "platform": "eitaa",
            "features": {"group": True, "channel_bot_post": False, "heist": True},
        })
    row = await get_eitaa_row(eid)
    is_new = not row
    if level in ("eitaa", "code") or not row:
        try:
            await upsert_eitaa_user(sdk if sdk.get("id") else {**sdk, "id": eid})
        except Exception as e:
            return _json_response({"ok": False, "error": str(e)}, 400)
        row = await get_eitaa_row(eid)
    # پیام خوش‌آمد (الزام ایتا): فقط کاربر تأییدشده با initData.
    # تا ۷ روز اول اگر ارسال ناموفق بود (مثلاً هنوز اجازه‌ی پیام نداده) دوباره تلاش می‌شود؛ dedupe جلوی تکرار را می‌گیرد.
    welcome = None
    if level == "eitaa":
        _created = float((row or {}).get("created_at") or 0)
        if is_new or (_created and time.time() - _created < 7 * 86400):
            _safe_bg(send_eitaa_notification(eid, EITAA_WELCOME_TEXT, "welcome", dedupe_key="welcome"))
        if is_new:
            welcome = EITAA_WELCOME_TEXT
    game = None
    if row and row.get("bale_user_id"):
        u = await get_user(int(row["bale_user_id"]))
        if u and u.get("name") and u.get("name") != "temp":
            try:
                await apply_depletion_effects(u["user_id"])
                u = await get_user(u["user_id"]) or u
            except Exception:
                pass
            game = _user_public(u)
    strong = level in ("eitaa", "code")
    return _json_response({
        "ok": True,
        "eitaa_id": eid,
        "verified": strong,
        "welcome": welcome,
        "token": web_make_token(eid, level),
        "is_admin": bool(is_admin_id and strong),
        "linked": bool(row and row.get("bale_user_id")),
        "profile": {
            "username": row.get("username") if row else None,
            "first_name": row.get("first_name") if row else None,
            "last_name": row.get("last_name") if row else None,
        },
        "game": game,
        "platform": "eitaa",
        "features": {"group": True, "channel_bot_post": False, "heist": True},
    })


async def api_link_account(req):
    """اتصال حساب بله با کد یک‌بارمصرف به آیدی ایتا (کد = اثبات مالکیت حساب بله)."""
    try:
        body = await req.json()
    except Exception:
        return _json_response({"ok": False, "error": "json required"}, 400)
    code = str(body.get("code") or "").strip().upper()
    eitaa_id = body.get("eitaa_id") or body.get("id")
    if not code or eitaa_id is None:
        return _json_response({"ok": False, "error": "code and eitaa_id required"}, 400)
    try:
        eitaa_id = int(eitaa_id)
    except Exception:
        return _json_response({"ok": False, "error": "bad eitaa_id"}, 400)
    if not web_rate_ok(("link", eitaa_id), 6, 60):
        return _json_response({"ok": False, "error": "تلاش زیاد؛ کمی صبر کن"}, 429)
    tok_claims = web_check_token(web_extract_token(req, body), eitaa_id)
    now = time.time()
    async with db_pool.acquire() as conn:
        existing = await conn.fetchrow("SELECT bale_user_id FROM eitaa_users WHERE eitaa_id=$1", eitaa_id)
        if (WEB_STRICT_AUTH and not tok_claims and existing and existing["bale_user_id"]):
            return _json_response({"ok": False, "error": "این آیدی قبلاً وصل شده؛ از داخل برنامک ایتا وارد شو.", "auth": True}, 401)
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM link_codes WHERE code=$1 FOR UPDATE", code)
            if not row:
                return _json_response({"ok": False, "error": "کد نامعتبر"}, 400)
            if float(row["used_at"] or 0) > 0:
                return _json_response({"ok": False, "error": "کد قبلاً استفاده شده"}, 400)
            if float(row["expires_at"]) < now:
                return _json_response({"ok": False, "error": "کد منقضی شده"}, 400)
            bale_uid = int(row["bale_user_id"])
            await conn.execute(
                "UPDATE link_codes SET used_at=$1, used_by_eitaa=$2 WHERE code=$3",
                now, eitaa_id, code,
            )
            exists = await conn.fetchval("SELECT 1 FROM eitaa_users WHERE eitaa_id=$1", eitaa_id)
            if not exists:
                await conn.execute(
                    "INSERT INTO eitaa_users (eitaa_id, created_at, updated_at, last_seen_at) VALUES ($1,$2,$2,$2)",
                    eitaa_id, now,
                )
            await conn.execute(
                "UPDATE eitaa_users SET bale_user_id=$1, updated_at=$2 WHERE eitaa_id=$3",
                bale_uid, now, eitaa_id,
            )
    u = await get_user(bale_uid)
    try:
        await bot.send_message(bale_uid, f"✅ اتصال ایتا موفق شد.\nآیدی ایتا: `{eitaa_id}`\nاکنون از برنامک ایتا هم می‌توانی بازی کنی.")
    except Exception as e:
        print(f"notify link: {e}")
    level = tok_claims["level"] if tok_claims and tok_claims["level"] == "eitaa" else "code"
    local_uid = WEB_LOCAL_UID_BASE + int(eitaa_id)
    lu = await get_user(local_uid)
    has_both = bool(lu and lu.get("name") and lu.get("name") != "temp"
                    and u and u.get("name") and u.get("name") != "temp" and local_uid != bale_uid)
    def _sm(x):
        return {"name": x.get("name"), "coins": int(x.get("coins") or 0), "bank": int(x.get("bank") or 0)}
    return _json_response({
        "ok": True,
        "linked": True,
        "need_choice": has_both,
        "bale": _sm(u) if u else None,
        "eitaa": _sm(lu) if has_both else None,
        "bale_user_id": bale_uid,
        "name": (u or {}).get("name"),
        "is_admin": bool(int(eitaa_id) == int(EITAA_ADMIN_ID) and level in ("eitaa", "code")),
        "token": web_make_token(eitaa_id, level),
        "verified": True,
        "game": _user_public(u) if u else None,
    })


async def web_merge_local_into_bale(local_uid, bale_uid):
    """اطلاعات حساب محلی ایتا را روی حساب بله می‌ریزد (اتمیک)، سپس حساب محلی خالی می‌شود."""
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            lrow = await conn.fetchrow("SELECT * FROM users WHERE user_id=$1 FOR UPDATE", local_uid)
            brow = await conn.fetchrow("SELECT * FROM users WHERE user_id=$1 FOR UPDATE", bale_uid)
            if not lrow or not brow:
                raise ValueError("حساب پیدا نشد")
            skip = {"user_id", "is_banned", "state", "inviter_id", "last_active_time", "last_start_time"}
            cols = [k for k in lrow.keys() if k not in skip]
            taken = await conn.fetchval("SELECT 1 FROM users WHERE lower(name)=lower($1) AND user_id NOT IN ($2,$3)",
                                        lrow["name"], local_uid, bale_uid)
            if taken and "name" in cols:
                cols.remove("name")
            sets = ", ".join(f'"{c}" = ${i+1}' for i, c in enumerate(cols))
            await conn.execute(f"UPDATE users SET {sets} WHERE user_id = ${len(cols)+1}",
                               *[lrow[c] for c in cols], bale_uid)
            await conn.execute("UPDATE business_shops SET owner_id=$1 WHERE owner_id=$2 AND shop_type NOT IN "
                               "(SELECT shop_type FROM business_shops WHERE owner_id=$1)", bale_uid, local_uid)
            await conn.execute("UPDATE sports_cars SET owner_id=$1 WHERE owner_id=$2", bale_uid, local_uid)
            # فقط حساب محلی وب/ایتا (آیدی خیلی بزرگ) را خالی کن — نه کاربر بله
            if int(local_uid) >= 8_000_000_000_000:
                await conn.execute(
                    "UPDATE users SET name='temp', coins=0, bank=0, stocks=0, properties='[]', inventory='{}' WHERE user_id=$1",
                    local_uid,
                )
            else:
                print(f"web_merge: skip wipe for bale uid {local_uid}")


async def api_link_choose(req):
    """بعد از اتصال: choice = bale (اطلاعات بله بماند) | eitaa (اطلاعات ایتا به حساب بله بیاید)"""
    try:
        body = await req.json()
    except Exception:
        body = {}
    claims, aerr = await web_auth(req, body)
    if aerr:
        return aerr
    choice = str(body.get("choice") or "").lower()
    if choice not in ("bale", "eitaa"):
        return _json_response({"ok": False, "error": "انتخاب نامعتبر"}, 400)
    eid = int(claims["eid"])
    row = await get_eitaa_row(eid)
    if not row or not row.get("bale_user_id"):
        return _json_response({"ok": False, "error": "اول حساب بله را وصل کن"}, 400)
    bale_uid = int(row["bale_user_id"]); local_uid = WEB_LOCAL_UID_BASE + eid
    if choice == "eitaa" and local_uid != bale_uid:
        async with user_action_lock(bale_uid):
            try:
                await web_merge_local_into_bale(local_uid, bale_uid)
            except Exception as e:
                print(f"link choose merge: {type(e).__name__}: {e}")
                return _json_response({"ok": False, "error": "انتقال اطلاعات انجام نشد"}, 500)
        msg = "اطلاعات ایتا روی حساب بله شما آمد."
    else:
        msg = "اطلاعات حساب بله حفظ شد و در ایتا فعال است."
    _user_cache_invalidate(bale_uid)
    try:
        await bot.send_message(bale_uid, f"🔗 {msg}")
    except Exception:
        pass
    u = await get_user(bale_uid)
    return _json_response({"ok": True, "message": msg, "game": _user_public(u) if u else None})


async def api_unlink(req):
    """خروج از حساب — قطع اتصال ایتا از بله (از سمت وب/ایتا)."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    claims, aerr = await web_auth(req, body)
    if aerr:
        return aerr
    await unlink_bale_from_eitaa(eitaa_id=int(claims["eid"]))
    return _json_response({"ok": True, "linked": False, "message": "اتصال قطع شد. برای بازی دوباره کد بله را وارد کن."})


async def api_create_local_account(req):
    """اکانت جدید فقط ایتا / یا تکمیل نام."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    claims, aerr = await web_auth(req, body)
    if aerr:
        return aerr
    eitaa_id = int(claims["eid"])
    name = (body.get("name") or "").strip()
    if len(name) < 3 or len(name) > 10:
        return _json_response({"ok": False, "error": "نام باید ۳ تا ۱۰ کاراکتر باشد"}, 400)
    if not re.match(r'^[a-zA-Z0-9\u0600-\u06FF ]+$', name):
        return _json_response({"ok": False, "error": "فقط حروف و عدد"}, 400)
    if is_reserved_name(name) and not (eitaa_id == int(EITAA_ADMIN_ID) and web_claims_strong(claims)):
        return _json_response({"ok": False, "error": "این نام رزرو شده و قابل انتخاب نیست"}, 400)
    if has_profanity(name):
        return _json_response({"ok": False, "error": "این نام مجاز نیست"}, 400)
    local_uid = WEB_LOCAL_UID_BASE + int(eitaa_id)
    taken = await dbv(
            "SELECT 1 FROM users WHERE lower(name)=lower($1) AND user_id<>$2",
            name, local_uid,
        )
    if taken:
        return _json_response({"ok": False, "error": "این نام قبلاً گرفته شده"}, 400)
    existing = await get_user(local_uid)
    if not existing:
        await create_user(local_uid, name)
        await update_user(local_uid, name=name, state=None)
    else:
        await update_user(local_uid, name=name, state=None)
    now = time.time()
    async with db_pool.acquire() as conn:
        exists = await conn.fetchval("SELECT 1 FROM eitaa_users WHERE eitaa_id=$1", eitaa_id)
        if not exists:
            await conn.execute(
                "INSERT INTO eitaa_users (eitaa_id, first_name, bale_user_id, created_at, updated_at, last_seen_at) VALUES ($1,$2,$3,$4,$4,$4)",
                eitaa_id, name, local_uid, now,
            )
        else:
            await conn.execute(
                "UPDATE eitaa_users SET bale_user_id=$1, first_name=$2, updated_at=$3 WHERE eitaa_id=$4",
                local_uid, name, now, eitaa_id,
            )
    u = await get_user(local_uid)
    return _json_response({
        "ok": True, "linked": True, "local": True,
        "is_admin": bool(eitaa_id == int(EITAA_ADMIN_ID) and web_claims_strong(claims)),
        "game": _user_public(u) if u else None,
        "message": f"خوش آمدی {name}!",
    })


async def api_me(req):
    claims, aerr = await web_auth(req, {})
    if aerr:
        return aerr
    eitaa_id = claims["eid"]
    row = await get_eitaa_row(eitaa_id)
    if not row:
        return _json_response({"ok": False, "error": "not_registered", "hint": "POST /api/eitaa/session first"}, 404)
    game = None
    if row.get("bale_user_id"):
        u = await get_user(int(row["bale_user_id"]))
        if u:
            game = _user_public(u)
    return _json_response({
        "ok": True,
        "eitaa_id": eitaa_id,
        "is_admin": bool(int(eitaa_id) == int(EITAA_ADMIN_ID) and web_claims_strong(claims)),
        "linked": bool(row.get("bale_user_id")),
        "game": game,
        "market": dict(market_prices),
    })

async def api_market(req):
    """قیمت‌ها و حقوق مشترک با بله."""
    salaries = {}
    for job, default in JOB_DEFAULT_PAY.items():
        try:
            salaries[job] = int(await get_bot_setting(f"job_salary_{job}", str(default)))
        except Exception:
            salaries[job] = default
    return _json_response({"ok": True, "market": dict(market_prices), "salaries": salaries})

_EITAA_STATE = {"ep": None, "session": None}

def _eitaa_ok(status, body):
    """موفقیت فقط وقتی JSON با ok=true باشد (قبلاً 200 با ok=false هم موفق حساب می‌شد)."""
    try:
        j = json.loads(body)
        if isinstance(j, dict) and "ok" in j:
            return bool(j["ok"]) and str(j.get("result", "success")).lower() in ("success", "true", "ok")
    except Exception:
        pass
    return status < 400 and "unauthorized" not in str(body).lower() and "error" not in str(body).lower()

EITAA_APP_URL = "https://eitaayar.ir/api/app/sendMessage"

def _eitaa_endpoints():
    """اندپوینت اصلی: https://eitaayar.ir/api/app/sendMessage  با بدنه‌ی {token, chat_id(آیدی ایتا), text}.
    تغییر دادن آدرس: EITAA_API_URL (و EITAA_API_STYLE=app|json|form)."""
    custom = (os.environ.get("EITAA_API_URL") or "").strip()
    if custom:
        return [((os.environ.get("EITAA_API_STYLE") or "app").strip().lower(), custom.replace("{token}", EITAA_TOKEN))]
    return [("app", EITAA_APP_URL)]

async def _eitaa_post(sess, kind, url, eid, text):
    if kind == "form":
        async with sess.post(url, data={"token": EITAA_TOKEN, "chat_id": str(eid), "text": text}) as r:
            return r.status, await r.text()
    body = {"chat_id": int(eid), "text": text}
    if kind == "app":
        body["token"] = EITAA_TOKEN
    async with sess.post(url, json=body) as r:
        return r.status, await r.text()

async def eitaa_diag(eid):
    """تست ارسال به آیدی ایتا (توکن در خروجی مخفی می‌شود)."""
    if not EITAA_TOKEN:
        return "❌ EITAA_TOKEN در Render تنظیم نشده."
    out = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        for kind, url in _eitaa_endpoints():
            try:
                st, body = await _eitaa_post(s, kind, url, eid, "🔧 تست اعلان ایتا")
                ok = _eitaa_ok(st, body)
                out.append(f"{'✅' if ok else '❌'} {url.replace(EITAA_TOKEN, 'TOKEN')}\n   {st}: {body[:160].replace(EITAA_TOKEN, 'TOKEN')}")
                if not ok and "401" in body:
                    out.append("   ↳ توکن برنامک (EITAA_TOKEN) از ایتایار معتبر نیست.")
                if not ok and "chat" in body.lower():
                    out.append("   ↳ آیدی ایتا اشتباه است یا کاربر برنامک را باز نکرده.")
            except Exception as e:
                out.append(f"❌ {url.replace(EITAA_TOKEN, 'TOKEN')}\n   {type(e).__name__}: {str(e)[:100]}")
    return "\n".join(out)

def _eitaa_plain(t):
    t = re.sub(r"\*\*|__|`|~~", "", str(t or ""))
    return re.sub(r"\*([^*\n]+)\*", r"\1", t)[:3500]

async def eitaa_send_text(eid, text):
    """ارسال پیام به «آیدی ایتا»ی کاربر. بعد از ۵ خطای پیاپی ۳۰ دقیقه متوقف می‌شود."""
    if not EITAA_TOKEN or time.time() < _EITAA_STATE.get("until", 0):
        return False
    text = _eitaa_plain(text)
    if not text.strip():
        return False
    sess = _EITAA_STATE["session"]
    if sess is None or getattr(sess, "closed", False):
        sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)); _EITAA_STATE["session"] = sess
    for kind, url in _eitaa_endpoints():
        try:
            st, body = await _eitaa_post(sess, kind, url, eid, text)
            if _eitaa_ok(st, body):
                _EITAA_STATE["fail"] = 0
                return True
            print(f"eitaa send {st}: {body[:140].replace(EITAA_TOKEN, 'TOKEN')}")
        except Exception as e:
            print(f"eitaa send: {type(e).__name__}: {str(e)[:100]}")
    _EITAA_STATE["fail"] = _EITAA_STATE.get("fail", 0) + 1
    if _EITAA_STATE["fail"] >= 5:
        _EITAA_STATE["until"] = time.time() + 1800; _EITAA_STATE["fail"] = 0
        print("[EITAA] ارسال ۳۰ دقیقه متوقف شد (۵ خطای پیاپی).")
    return False


async def send_eitaa_notification(eitaa_id: int, text: str, category: str = "general", dedupe_key: str = None):
    """اطلاع‌رسانی ایتا (با جلوگیری از تکرار اختیاری)."""
    if not EITAA_TOKEN:
        return False
    if dedupe_key:
        try:
            async with db_pool.acquire() as conn:
                if await conn.fetchval("SELECT 1 FROM eitaa_notification_log WHERE eitaa_id=$1 AND dedupe_key=$2", int(eitaa_id), dedupe_key):
                    return False
        except Exception as e:
            print(f"eitaa notif dedupe: {e}")
    ok = await eitaa_send_text(eitaa_id, text)
    if ok and dedupe_key:
        try:
            await dbx("INSERT INTO eitaa_notification_log (eitaa_id, dedupe_key, category, sent_at) VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING",
                                   int(eitaa_id), dedupe_key, category, time.time())
        except Exception:
            pass
    return ok

_EITAA_MAP = {}   # uid -> (eitaa_id|None, ts)

async def eitaa_id_for_uid(uid):
    uid = int(uid)
    if uid >= WEB_LOCAL_UID_BASE:
        return uid - WEB_LOCAL_UID_BASE
    c = _EITAA_MAP.get(uid)
    if c and time.time() - c[1] < 120:
        return c[0]
    eid = None
    try:
        eid = await dbv("SELECT eitaa_id FROM eitaa_users WHERE bale_user_id=$1 LIMIT 1", uid)
    except Exception:
        pass
    _EITAA_MAP[uid] = (eid, time.time())
    if len(_EITAA_MAP) > 20000:
        for k in list(_EITAA_MAP.keys())[:10000]: _EITAA_MAP.pop(k, None)
    return eid

async def web_notif_add(eid, text, kind="n"):
    try:
        await dbx("INSERT INTO web_notifications (eid, text, ts, kind) VALUES ($1,$2,$3,$4)", int(eid), _web_text(text)[:1500], time.time(), kind)
        await dbx("DELETE FROM web_notifications WHERE eid=$1 AND id NOT IN (SELECT id FROM web_notifications WHERE eid=$1 ORDER BY id DESC LIMIT 40)", int(eid))
    except Exception as e:
        print(f"web_notif_add: {type(e).__name__}: {e}")


_EITAA_SEEN = {}

async def eitaa_mirror(uid, text):
    """هر اعلانی که ربات برای کاربر می‌فرستد (هک شدن، بمب، رویداد ناگهانی، جایزه، ...) برای حساب ایتای او هم می‌رود:
    ۱) صندوق «🔔 اعلان‌ها»ی برنامک ۲) پیام مستقیم ایتا.
    پاسخ به کار خودِ کاربر اعلان نیست؛ اگر کاربر اعلان‌ها را در تنظیمات خاموش کرده، ایتا هم نمی‌گیرد.
    (اطلاع‌رسانی ادمین جدا و غیرقابل‌خاموش‌شدن است.) خاموش‌کردن کامل ارسال ایتا: EITAA_PUSH_OFF=1"""
    try:
        eid = await eitaa_id_for_uid(uid)
        if not eid:
            return
        u = await get_user(uid)
        if not u or u.get("is_banned") or not u.get("notifications_enabled", True):
            return
        now = time.time()
        key = (eid, hash(text))
        if now - _EITAA_SEEN.get(key, 0) < 900:        # متن تکراری تا ۱۵ دقیقه ارسال نمی‌شود
            return
        _EITAA_SEEN[key] = now
        if len(_EITAA_SEEN) > 5000:
            for k in list(_EITAA_SEEN.keys())[:2500]: _EITAA_SEEN.pop(k, None)
        await web_notif_add(eid, text)
        if EITAA_TOKEN and (os.environ.get("EITAA_PUSH_OFF") or "").strip() not in ("1", "true", "yes") and web_rate_ok(("eit", eid), 20, 3600):
            await eitaa_send_text(eid, text)
    except Exception as e:
        print(f"eitaa_mirror: {type(e).__name__}: {e}")


async def eitaa_push(uid, text):
    """اعلان رسمی (با رعایت تنظیمات کاربر) → پیام ایتا؛ حداکثر ۶ پیام در ساعت برای هر کاربر."""
    try:
        eid = await eitaa_id_for_uid(uid)
        if eid and EITAA_TOKEN and web_rate_ok(("eit", eid), 6, 3600):
            await eitaa_send_text(eid, text)
    except Exception as e:
        print(f"eitaa_push: {type(e).__name__}: {e}")


async def api_web_notifs(req):
    claims, aerr = await web_auth(req, {})
    if aerr:
        return aerr
    try:
        since = int(req.rel_url.query.get("since") or 0)
    except Exception:
        since = 0
    if not web_rate_ok(("nf", claims["eid"]), 20, 60):
        return _json_response({"ok": True, "items": [], "last": since})
    try:
        rows = await dba("SELECT id, text, ts, kind FROM web_notifications WHERE eid=$1 AND id>$2 ORDER BY id LIMIT 40", int(claims["eid"]), since)
    except Exception as e:
        print(f"web notifs: {e}")
        rows = []
    items = [{"id": int(r["id"]), "text": r["text"], "ts": float(r["ts"]), "kind": r["kind"] or "n"} for r in rows]
    return _json_response({"ok": True, "items": items, "last": items[-1]["id"] if items else since})

async def api_buy_coins_info(req):
    """خرید سکه از ایتا/وب مجاز نیست — فقط از بله."""
    return _json_response({
        "ok": True,
        "allowed": False,
        "message": "🪙 خرید سکه فقط از طریق ربات بله انجام می‌شود.\nاز برنامک ایتا نمی‌توان سکه خرید.",
        "bale_bot": BOT_LINK,
        "bale_deep": bot_start_url("buying_coins"),
        "admin": eitaa_user_url(EITAA_ADMIN_USERNAME),
    })

async def api_leaderboard(req):
    """لیدربورد مشترک (سکه کیف پول)."""
    try:
        rows = await dba(
                """SELECT name, coins FROM users
                   WHERE name IS NOT NULL AND name != 'temp' AND COALESCE(is_banned,false)=false
                   ORDER BY coins DESC NULLS LAST LIMIT 15"""
            )
        lines = ["🏆 لیدربورد سکه\n"]
        for i, r in enumerate(rows, 1):
            medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}.")
            lines.append(f"{medal} {r['name']}: {int(r['coins'] or 0):,}")
        return _json_response({"ok": True, "text": "\n".join(lines)})
    except Exception as e:
        return _json_response({"ok": False, "error": str(e)}, 500)

def _user_public(u: dict) -> dict:
    now = time.time()
    prison_until = float(u.get("prison_until") or 0)
    unc = float(u.get("unconscious_until") or 0)
    dep = float(u.get("depressed_until") or 0)
    loan = int(u.get("loan_amount") or 0)
    debt = int(u.get("debt") or 0)
    in_prison = prison_until > now
    prison_left = max(0, int(prison_until - now)) if in_prison else 0
    return {
        "name": u.get("name"),
        "title": u.get("title") or "",
        "coins": int(u.get("coins") or 0),
        "bank": int(u.get("bank") or 0),
        "energy": int(u.get("energy") or 0),
        "health": int(u.get("health") or 0),
        "happiness": int(u.get("happiness") or 0),
        "miner": int(u.get("miner") or 1),
        "factory_level": int(u.get("factory_level") or 0),
        "stocks": int(u.get("stocks") or 0),
        "job1": u.get("job1"),
        "job2": u.get("job2"),
        "streak": int(u.get("streak") or 0),
        "loan": loan,
        "debt": debt,
        "has_motorcycle": bool(u.get("has_motorcycle")),
        "has_car": bool(u.get("has_car")),
        "has_computer": bool(u.get("has_computer")),
        "prison_until": prison_until,
        "unconscious_until": unc,
        "depressed_until": dep,
        # فلگ‌های منو (وب/کلاینت)
        "in_prison": in_prison,
        "prison_left_min": (prison_left // 60) + (1 if prison_left % 60 else 0) if in_prison else 0,
        "is_unconscious": unc > now,
        "is_depressed": dep > now,
        "needs_hospital": int(u.get("health") or 0) <= 0,
        "has_loan": loan > 0,
        "has_debt": debt > 0,
        "can_play": (not in_prison) and (unc <= now) and (dep <= now) and int(u.get("health") or 0) > 0,
    }

async def _web_resolve_user(eitaa_id: int):
    row = await get_eitaa_row(int(eitaa_id))
    if not row:
        return None, "اول ورود ایتا را انجام بده"
    if not row.get("bale_user_id"):
        return None, "اول حساب بله را وصل کن (کد اتصال)"
    u = await get_user(int(row["bale_user_id"]))
    if not u or not u.get("name") or u.get("name") == "temp":
        return None, "حساب بله ثبت‌نام نشده"
    if u.get("is_banned"):
        return None, "حساب مسدود است"
    await apply_depletion_effects(u["user_id"])
    u = await get_user(u["user_id"])
    return u, None

_LEGACY_MAP = {
    "rest": "life_rest", "sport": "life_sport", "fun": "life_fun", "daily": "life_daily", "hospital": "life_hospital",
    "miner": "miner_collect", "miner_collect": "miner_collect", "miner_upgrade": "miner_upgrade",
    "factory_collect": "factory_collect", "factory_upgrade": "factory_upgrade", "gift_box": "gift_box",
    "loan_take": "loan_take", "loan_500": "loan_take", "loan_1000": "loan_take", "loan_5000": "loan_take",
    "loan_pay": "loan_pay", "boss_attack": "boss_attack", "boss_status": "boss_menu",
    "prison_escape": "prison_escape", "status": "account",
}

async def api_game_action(req):
    """سازگاری با کلاینت قدیمی؛ اکشن‌ها دقیقاً از همان هندلرهای بله اجرا می‌شوند."""
    body, claims, uid, fuser, u, err = await _web_common(req)
    if err:
        return err
    cb_data = _LEGACY_MAP.get(str(body.get("action") or "").strip().lower())
    if not cb_data:
        return _json_response({"ok": False, "error": "این اکشن در رابط جدید وب (/api/web/cb) انجام می‌شود."}, 400)
    cap = await web_private_callback(uid, fuser, cb_data, None)
    texts = [e["text"] for e in cap.events if e.get("text")]
    out = cap.result()
    out.update({"ok": True, "message": texts[-1] if texts else ((cap.alert or {}).get("text") or ""),
                "game": await _web_game_snapshot(uid)})
    return _json_response(out)

# ==================== پل وب ↔ ربات بله ====================
# ایده: هر دکمه/دستوری که در بله هست، در وب دقیقاً با همان هندلرها اجرا می‌شود
# (بدون کپی‌کردن منطق). خروجی هندلر به‌جای ارسال به بله، جمع‌آوری و به وب برگردانده می‌شود.
import sys, hmac, hashlib, contextvars, itertools
import urllib.parse as _urlparse

_WEB_STRICT_ENV = os.environ.get("WEB_STRICT_AUTH", "").strip().lower()
# اگر EITAA_TOKEN تنظیم شده باشد، ورود فقط با initData امضاشده‌ی ایتا (یا کد اتصال بله) معتبر است.
WEB_STRICT_AUTH = (_WEB_STRICT_ENV in {"1", "true", "yes", "on"}) or (
    bool(EITAA_TOKEN) and _WEB_STRICT_ENV not in {"0", "false", "no", "off"})
WEB_SECRET = hashlib.sha256(
    ("web-session|" + (os.environ.get("WEB_SESSION_SECRET") or TOKEN)).encode("utf-8")).digest()
WEB_TOKEN_TTL = 7 * 24 * 3600
WEB_GROUP_CHAT_ID = -7770000000001      # شناسه‌ی ساختگی گروه وب؛ هرگز به API بله فرستاده نمی‌شود
WEB_LOCAL_UID_BASE = 8_000_000_000_000
_WEB_MID = itertools.count(1)


# ---------- توکن نشست و احراز هویت ----------
def web_make_token(eid, level="eitaa"):
    exp = int(time.time()) + WEB_TOKEN_TTL
    payload = f"{int(eid)}.{level}.{exp}"
    sig = hmac.new(WEB_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{sig}"


def web_check_token(token, eid=None):
    try:
        e, level, exp, sig = str(token).strip().split(".")
        payload = f"{e}.{level}.{exp}"
        good = hmac.new(WEB_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(good, sig):
            return None
        if int(exp) < time.time():
            return None
        if eid is not None and int(e) != int(eid):
            return None
        return {"eid": int(e), "level": level}
    except Exception:
        return None


def web_verify_init_data(init_data):
    """اعتبارسنجی initData (الگوریتم WebApp: HMAC با کلید 'WebAppData' + توکن برنامک)."""
    if not init_data or not EITAA_TOKEN:
        return None
    try:
        d = dict(_urlparse.parse_qsl(str(init_data), keep_blank_values=True))
        h = d.pop("hash", None)
        if not h:
            return None
        dcs = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
        sk = hmac.new(b"WebAppData", EITAA_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calc = hmac.new(sk, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, h):
            print("web_verify_init_data: hash mismatch")
            return None
        ad = int(d.get("auth_date") or 0)
        if ad and time.time() - ad > 3 * 86400:
            print("web_verify_init_data: auth_date too old")
            return None
        user = json.loads(d.get("user") or "{}")
        return user if isinstance(user, dict) and user.get("id") else None
    except Exception as e:
        print(f"web_verify_init_data: {type(e).__name__}: {e}")
        return None


def web_extract_token(req, body):
    h = req.headers.get("Authorization") or ""
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return (req.headers.get("X-Web-Token")
            or (body or {}).get("token")
            or req.rel_url.query.get("token"))


async def web_auth(req, body, need_strong=False):
    """-> (claims, error_response). claims = {'eid', 'level'} ؛ level: eitaa | code | guest"""
    raw = (body or {}).get("eitaa_id") or req.rel_url.query.get("eitaa_id") or req.headers.get("X-Eitaa-Id")
    try:
        eid = int(raw)
    except Exception:
        return None, _json_response({"ok": False, "error": "eitaa_id لازم است"}, 400)
    tok = web_extract_token(req, body)
    claims = web_check_token(tok, eid) if tok else None
    if claims is None:
        # هیچ‌وقت حساب را بدون اثبات هویت (initData یا توکن کد) باز نکن
        return None, _json_response(
            {"ok": False, "error": "ورود معتبر نیست؛ برنامک را دوباره باز کن.", "auth": True}, 401)
    if need_strong and claims["level"] not in ("eitaa", "code"):
        return None, _json_response({"ok": False, "error": "این کار نیاز به ورود تأییدشده دارد", "auth": True}, 401)
    return claims, None


def web_claims_strong(claims):
    return bool(claims) and claims.get("level") in ("eitaa", "code")


_WEB_RATE = {}


def web_rate_ok(key, limit, window):
    now = time.time()
    arr = [t for t in _WEB_RATE.get(key, []) if now - t < window]
    if len(arr) >= limit:
        _WEB_RATE[key] = arr
        return False
    arr.append(now)
    _WEB_RATE[key] = arr
    if len(_WEB_RATE) > 5000:
        for k in list(_WEB_RATE.keys())[:2500]:
            _WEB_RATE.pop(k, None)
    return True


# ---------- اشیای جعلی (duck-type) شبیه Message / CallbackQuery ----------
class WebUser:
    def __init__(self, uid, first_name=None, username=None, is_bot=False):
        self.id = int(uid)
        self.first_name = first_name or "کاربر"
        self.last_name = None
        self.username = username
        self.is_bot = bool(is_bot)
        self.language_code = "fa"

    @property
    def full_name(self):
        return self.first_name


class WebChat:
    def __init__(self, cid, ctype="private", title=None):
        self.id = int(cid)
        self.type = ctype
        self.title = title
        self.username = None


def web_bot_user():
    return WebUser(BOT_ID or 0, first_name="ربات شبیه‌ساز زندگی", username=BOT_USERNAME, is_bot=True)


def web_kb_json(kb):
    """تبدیل هر نوع کیبورد (dict یا مدل pydantic بله) به JSON ساده برای وب."""
    if kb is None:
        return None
    try:
        if not isinstance(kb, dict):
            if hasattr(kb, "model_dump"):
                kb = kb.model_dump(exclude_none=True)
            elif hasattr(kb, "dict"):
                kb = kb.dict()
    except Exception:
        pass

    def g(o, k):
        if isinstance(o, dict):
            return o.get(k)
        return getattr(o, k, None)

    try:
        rows = g(kb, "inline_keyboard")
        if rows:
            out = []
            for row in rows:
                r = []
                for b in (row or []):
                    ct = g(b, "copy_text")
                    if ct is not None and not isinstance(ct, str):
                        ct = g(ct, "text")
                    r.append({"t": str(g(b, "text") or "").replace("اتصال ایتا", "اتصال بله به ایتا"), "cb": g(b, "callback_data"),
                              "u": _web_url(g(b, "url")), "c": ct,
                              "s": ("hdr" if g(b, "callback_data") == "noop" else _web_style_for(g(b, "text")))})
                if r:
                    out.append(r)
            return {"k": "inline", "rows": out} if out else None
        rows = g(kb, "keyboard")
        if rows:
            out = []
            for row in rows:
                r = []
                for b in (row or []):
                    if isinstance(b, str):
                        r.append({"t": b, "s": None})
                    else:
                        r.append({"t": str(g(b, "text") or "").replace("اتصال ایتا", "اتصال بله به ایتا"), "s": _web_style_for(g(b, "text"))})
                if r:
                    out.append(r)
            return {"k": "reply", "rows": out} if out else None
    except Exception as e:
        print(f"web_kb_json: {type(e).__name__}: {e}")
    return None


class _WebCap:
    """جمع‌کننده‌ی خروجی هندلرها (پیام جدید / ویرایش / حذف / هشدار)."""

    def __init__(self, chat_id, chat_type="private"):
        self.chat_id = int(chat_id)
        self.chat_type = chat_type
        self.events = []
        self.alert = None

    def new(self, text, kb=None, reply_to=None, chat=None):
        mid = next(_WEB_MID)
        m = _WebMsg(self, mid, chat or WebChat(self.chat_id, self.chat_type), web_bot_user(), text, kb)
        self.events.append({"op": "new", "id": mid, "text": _web_text(text),
                            "kb": web_kb_json(kb), "reply_to": reply_to})
        return m

    def edit(self, mid, text, kb=None):
        self.events.append({"op": "edit", "id": mid, "text": _web_text(text),
                            "kb": web_kb_json(kb)})

    def edit_kb(self, mid, kb=None):
        self.events.append({"op": "kb", "id": mid, "kb": web_kb_json(kb)})

    def delete(self, mid):
        self.events.append({"op": "delete", "id": mid})

    def result(self):
        return {"events": self.events, "alert": self.alert}


class _WebMsg:
    def __init__(self, cap, mid, chat, from_user, text="", kb=None, reply_to_message=None):
        self._cap = cap
        self.message_id = mid
        self.chat = chat
        self.from_user = from_user
        self.text = text
        self.reply_markup = kb
        self.reply_to_message = reply_to_message
        self.date = int(time.time())

    async def answer(self, text="", reply_markup=None, **kw):
        return self._cap.new(text, reply_markup, chat=self.chat)

    async def reply(self, text="", reply_markup=None, **kw):
        return self._cap.new(text, reply_markup, reply_to=self.message_id, chat=self.chat)

    async def edit_text(self, text, reply_markup=None, **kw):
        self.text = text
        self.reply_markup = reply_markup
        self._cap.edit(self.message_id, text, reply_markup)
        return self

    async def edit_reply_markup(self, reply_markup=None, **kw):
        self.reply_markup = reply_markup
        self._cap.edit_kb(self.message_id, reply_markup)
        return self

    async def delete(self, *a, **kw):
        self._cap.delete(self.message_id)
        return True

    async def _media(self, *a, **kw):
        return self._cap.new("📎 ارسال رسانه در وب پشتیبانی نمی‌شود.", None, chat=self.chat)

    answer_photo = answer_document = answer_sticker = answer_video = _media
    answer_animation = answer_audio = answer_voice = _media
    reply_photo = reply_document = reply_sticker = reply_video = _media


class WebCB:
    """شبیه CallbackQuery؛ message همان پیامی است که دکمه روی آن زده شده."""

    def __init__(self, cap, from_user, data, message):
        self._cap = cap
        self.id = str(next(_WEB_MID))
        self.from_user = from_user
        self.data = data
        self.message = message
        self.chat_instance = "web"
        self.inline_message_id = None

    async def answer(self, text="", show_alert=False, **kw):
        if text:
            self._cap.alert = {"text": str(text), "alert": bool(show_alert)}


_WEB_CAP = contextvars.ContextVar("web_cap", default=None)
_ACTOR = contextvars.ContextVar("actor", default=None)               # کاربری که الان دستور داده (پیام‌های خودش اعلان نیست)
_MIRROR_OFF = contextvars.ContextVar("mirror_off", default=False)   # در اطلاع‌رسانی ادمین، ارسال خودش مسیر ایتا/وب را مدیریت می‌کند


# ---------- جدول هندلرها (استخراج از دکوراتورهای همین فایل با ast) ----------
_WEB_CB_ROUTES = []     # [(specs, fn)]
_WEB_MSG_ROUTES = []
_WEB_ROUTES_READY = False


def _web_specs_from_node(node):
    """دکوراتور را به لیست (field, op, values) تبدیل می‌کند؛ عملگر | یعنی «یا»."""
    import ast
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        a, b = _web_specs_from_node(node.left), _web_specs_from_node(node.right)
        return (a + b) if (a is not None and b is not None) else None

    def field_of(n):
        if (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                and n.value.id == "F" and n.attr in ("data", "text")):
            return n.attr
        return None

    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
        f = field_of(node.left)
        c = node.comparators[0]
        if f and isinstance(c, ast.Constant):
            return [(f, "eq", [c.value])]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        f = field_of(node.func.value)
        if f and node.args:
            a0 = node.args[0]
            if node.func.attr == "startswith" and isinstance(a0, ast.Constant):
                return [(f, "sw", [a0.value])]
            if node.func.attr == "in_" and isinstance(a0, (ast.Set, ast.List, ast.Tuple)):
                vals = [e.value for e in a0.elts if isinstance(e, ast.Constant)]
                return [(f, "eq", vals)]
    return None


def _web_build_routes():
    global _WEB_ROUTES_READY
    if _WEB_ROUTES_READY:
        return
    import ast
    try:
        path = globals().get("__file__") or sys.argv[0]
        with open(path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read())
    except Exception as e:
        print(f"web routes: cannot parse source: {type(e).__name__}: {e}")
        _WEB_ROUTES_READY = True
        return
    skipped = 0
    for n in tree.body:
        if not isinstance(n, ast.AsyncFunctionDef):
            continue
        for d in n.decorator_list:
            if not (isinstance(d, ast.Call) and d.args):
                continue
            fname = None
            if isinstance(d.func, ast.Attribute) and isinstance(d.func.value, ast.Name) and d.func.value.id == "dp":
                fname = d.func.attr
            elif isinstance(d.func, ast.Name) and d.func.id == "dp_private_message":
                fname = "message"
            if fname not in ("callback_query", "message"):
                continue
            specs = _web_specs_from_node(d.args[0])
            fn = globals().get(n.name)
            if specs is None or not callable(fn):
                skipped += 1
                print(f"web routes: skipped {n.name}")
                continue
            (_WEB_CB_ROUTES if fname == "callback_query" else _WEB_MSG_ROUTES).append((specs, fn))
    _WEB_ROUTES_READY = True
    print(f"[WEB] routes: {len(_WEB_CB_ROUTES)} callbacks, {len(_WEB_MSG_ROUTES)} messages, skipped {skipped}")


def _web_match(specs, value):
    value = value if isinstance(value, str) else ""
    for _field, op, vals in specs:
        if op == "eq" and value in vals:
            return True
        if op == "sw" and any(value.startswith(v) for v in vals):
            return True
    return False


def web_find_cb(data):
    _web_build_routes()
    for specs, fn in _WEB_CB_ROUTES:
        if _web_match(specs, data):
            return fn
    return None


def web_find_msg(text):
    _web_build_routes()
    for specs, fn in _WEB_MSG_ROUTES:
        if _web_match(specs, text):
            return fn
    return None


# ---------- هوک ارسال: پیام‌های همان چت به‌جای بله به وب می‌روند ----------
def _web_install_bot_hooks():
    _orig = {}

    def _cid(v):
        try:
            return int(v)
        except Exception:
            return None

    async def hooked_send(*a, **kw):
        orig_send = _orig["send_message"]
        chat_id = _cid(kw.get("chat_id", a[0] if a else None))
        text = kw.get("text", a[1] if len(a) > 1 else None)
        if chat_id is not None:
            cap = _WEB_CAP.get()
            if cap is not None and chat_id == cap.chat_id:
                return cap.new(text, kw.get("reply_markup"))
            if chat_id == WEB_GROUP_CHAT_ID:
                return _WEB_GROUP_CAP.new(text, kw.get("reply_markup"))
            if 0 < chat_id < 10**13 and text:
                if not _MIRROR_OFF.get() and _ACTOR.get() != chat_id: _safe_bg(eitaa_mirror(chat_id, text))
                if chat_id >= WEB_LOCAL_UID_BASE:   # حساب محلی ایتا: حساب بله ندارد
                    return _WebMsg(_WebCap(chat_id), next(_WEB_MID), WebChat(chat_id), web_bot_user(), text)
        return await orig_send(*a, **kw)

    async def hooked_edit(*a, **kw):
        orig_edit = _orig["edit_message_text"]
        chat_id = _cid(kw.get("chat_id"))
        if chat_id == WEB_GROUP_CHAT_ID:
            _WEB_GROUP_CAP.edit(kw.get("message_id"), kw.get("text"), kw.get("reply_markup"))
            return True
        return await orig_edit(*a, **kw)

    async def hooked_delete(*a, **kw):
        orig_del = _orig["delete_message"]
        chat_id = _cid(kw.get("chat_id", a[0] if a else None))
        mid = kw.get("message_id", a[1] if len(a) > 1 else None)
        if chat_id == WEB_GROUP_CHAT_ID:
            _WEB_GROUP_CAP.delete(mid)
            return True
        return await orig_del(*a, **kw)

    for name, fn in (("send_message", hooked_send), ("edit_message_text", hooked_edit),
                     ("delete_message", hooked_delete)):
        try:
            _orig[name] = getattr(bot, name)
            setattr(bot, name, fn)
        except Exception as e:
            _orig.pop(name, None)
            print(f"web hooks: cannot patch bot.{name}: {type(e).__name__}: {e}")


# ---------- ذخیره‌ی چت گروه وب (حافظه + فایل جدا از دیتابیس اصلی) ----------
WEB_CHAT_MAX = 600
_web_chat_msgs = []
_web_chat_loaded = False
_web_chat_dirty = False
_web_chat_rev = 0
_web_chat_deleted = []   # [(rev, id)]
_web_del_pending = []    # شناسه‌های حذف‌شده که هنوز از دیتابیس پاک نشده‌اند
_web_saved_rev = 0
_web_day_log = []        # مرجع پیام‌های امروز برای آرشیو شبانه
_TEHRAN = datetime.timezone(datetime.timedelta(hours=3, minutes=30))


def _web_rev():
    global _web_chat_rev
    _web_chat_rev += 1
    return _web_chat_rev


def _web_chat_path():
    base = os.environ.get("DATA_DIR") or os.environ.get("HOME") or "/tmp"
    p = os.path.join(base, "web_group_chat.jsonl")
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
    except Exception:
        p = "/tmp/web_group_chat.jsonl"
    return p


def web_chat_load():
    global _web_chat_loaded, _WEB_MID
    if _web_chat_loaded:
        return
    _web_chat_loaded = True
    path = _web_chat_path()
    mx = 0
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                for ln in f.readlines()[-WEB_CHAT_MAX:]:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        m = json.loads(ln)
                    except Exception:
                        continue
                    # پیام‌های قدیمی id رشته‌ای داشتند؛ به عدد جدید تبدیل می‌شوند
                    if not isinstance(m.get("id"), int):
                        mx += 1
                        m["id"] = mx
                    m.setdefault("eid", m.pop("eitaa_id", 0))
                    _web_chat_msgs.append(m)
                    mx = max(mx, m["id"])
    except Exception as e:
        print(f"web_chat_load: {type(e).__name__}: {e}")
    today = datetime.datetime.now(_TEHRAN).date()
    for m in _web_chat_msgs:
        m["_rev"] = _web_rev()
        try:
            if datetime.datetime.fromtimestamp(float(m.get("ts") or 0), _TEHRAN).date() == today:
                _web_day_log.append(m)
        except Exception:
            pass
    _WEB_MID = itertools.count(mx + 1)


def _web_chat_write_sync(lines):
    path = _web_chat_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(lines))
    os.replace(tmp, path)


async def web_chat_load_db():
    """بارگذاری چت گروه از دیتابیس؛ اگر خالی بود از فایل قدیمی."""
    global _web_chat_loaded, _WEB_MID, _web_saved_rev
    rows = []
    try:
        rows = await dba("SELECT data FROM web_group_messages ORDER BY id DESC LIMIT $1", WEB_CHAT_MAX)
    except Exception as e:
        print(f"web_chat_load_db: {type(e).__name__}: {e}")
    if not rows:
        web_chat_load()          # فایل قدیمی (در صورت وجود)
        _web_saved_rev = 0       # همه‌چیز یک‌بار در دیتابیس ذخیره می‌شود
        return
    _web_chat_loaded = True
    mx = 0
    today = datetime.datetime.now(_TEHRAN).date()
    for r in reversed(rows):
        try:
            m = json.loads(r["data"])
        except Exception:
            continue
        m["_rev"] = _web_rev()
        _web_chat_msgs.append(m)
        mx = max(mx, int(m.get("id") or 0))
        try:
            if datetime.datetime.fromtimestamp(float(m.get("ts") or 0), _TEHRAN).date() == today:
                _web_day_log.append(m)
        except Exception:
            pass
    _WEB_MID = itertools.count(mx + 1)
    _web_saved_rev = _web_chat_rev
    print(f"[WEB] group chat loaded from DB: {len(_web_chat_msgs)} messages")


async def _web_persist_db():
    global _web_saved_rev
    cur = _web_chat_rev
    batch = [(int(m["id"]), json.dumps({k: v for k, v in m.items() if k != "_rev"}, ensure_ascii=False), float(m.get("ts") or 0))
             for m in list(_web_chat_msgs) if m.get("_rev", 0) > _web_saved_rev]
    dels = list(_web_del_pending); del _web_del_pending[:len(dels)]
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            if batch:
                await conn.executemany("INSERT INTO web_group_messages (id, data, ts) VALUES ($1,$2,$3) "
                                       "ON CONFLICT (id) DO UPDATE SET data=EXCLUDED.data, ts=EXCLUDED.ts", batch)
            if dels:
                await conn.execute("DELETE FROM web_group_messages WHERE id = ANY($1::bigint[])", dels)
            await conn.execute("DELETE FROM web_group_messages WHERE id NOT IN (SELECT id FROM web_group_messages ORDER BY id DESC LIMIT $1)", WEB_CHAT_MAX)
    _web_saved_rev = cur


async def web_chat_flush():
    try:
        await _web_persist_db()
    except Exception as e:
        print(f"web_chat_flush: {type(e).__name__}: {e}")


async def web_chat_persist_loop():
    """هر ۳ دقیقه تغییرات گروه در دیتابیس (و در صورت خطا فایل) ذخیره می‌شود."""
    global _web_chat_dirty
    while True:
        await asyncio.sleep(180)
        if not _web_chat_dirty and not _web_del_pending:
            continue
        _web_chat_dirty = False
        try:
            await _web_persist_db()
        except Exception as e:
            print(f"web_chat_persist(db): {type(e).__name__}: {e}")
            try:
                lines = [json.dumps({k: v for k, v in m.items() if k != "_rev"}, ensure_ascii=False) + "\n"
                         for m in _web_chat_msgs[-WEB_CHAT_MAX:]]
                await asyncio.to_thread(_web_chat_write_sync, lines)
            except Exception as e2:
                print(f"web_chat_persist(file): {type(e2).__name__}: {e2}")


def _web_chat_add(rec):
    global _web_chat_dirty
    web_chat_load()
    rec["_rev"] = _web_rev()
    _web_chat_msgs.append(rec)
    _web_day_log.append(rec)
    if len(_web_day_log) > 50000:
        del _web_day_log[:10000]
    if len(_web_chat_msgs) > WEB_CHAT_MAX:
        del _web_chat_msgs[:len(_web_chat_msgs) - WEB_CHAT_MAX]
    _web_chat_dirty = True
    return rec


def _web_chat_find(mid):
    web_chat_load()
    for m in reversed(_web_chat_msgs):
        if m.get("id") == mid:
            return m
    return None


def web_chat_public(since=0, limit=120):
    """پیام‌های تغییرکرده بعد از revision داده‌شده (بدون uid بله)."""
    web_chat_load()
    out = [dict({k: v for k, v in m.items() if k not in ("uid", "_rev")}, lnk=bool(m.get("uid")))
           for m in _web_chat_msgs if m.get("_rev", 0) > since]
    deleted = [i for (r, i) in _web_chat_deleted if r > since]
    return out[-limit:], deleted, _web_chat_rev


class _WebGroupCap(_WebCap):
    """جمع‌کننده‌ی «زنده» برای گروه وب: خروجی هندلر مستقیم داخل چت گروه نوشته می‌شود."""

    def __init__(self):
        super().__init__(WEB_GROUP_CHAT_ID, "supergroup")

    def new(self, text, kb=None, reply_to=None, chat=None):
        mid = next(_WEB_MID)
        _web_chat_add({"id": mid, "eid": 0, "name": "ربات", "text": _web_text(text)[:3500],
                       "ts": time.time(), "bot": True, "reply_to": reply_to, "kb": web_kb_json(kb)})
        return _WebMsg(self, mid, chat or WebChat(WEB_GROUP_CHAT_ID, "supergroup", "گروه وب"), web_bot_user(), text, kb)

    def edit(self, mid, text, kb=None):
        global _web_chat_dirty
        m = _web_chat_find(mid)
        if m is not None:
            if text is not None:
                m["text"] = _web_text(text)[:3500]
            m["kb"] = web_kb_json(kb)
            m["_rev"] = _web_rev()
            _web_chat_dirty = True

    def edit_kb(self, mid, kb=None):
        global _web_chat_dirty
        m = _web_chat_find(mid)
        if m is not None:
            m["kb"] = web_kb_json(kb)
            m["_rev"] = _web_rev()
            _web_chat_dirty = True

    def delete(self, mid):
        global _web_chat_dirty
        web_chat_load()
        for i in range(len(_web_chat_msgs) - 1, -1, -1):
            if _web_chat_msgs[i].get("id") == mid:
                _web_chat_msgs[i]["deleted"] = True
                del _web_chat_msgs[i]
                _web_chat_deleted.append((_web_rev(), mid))
                _web_del_pending.append(mid)
                del _web_chat_deleted[:-200]
                _web_chat_dirty = True
                break


_WEB_GROUP_CAP = _WebGroupCap()


# ---------- هویت کاربر وب ----------
async def web_identity(claims):
    """-> (uid, fuser, game_user, error). ادمین فقط با ورود تأییدشده."""
    eid = int(claims["eid"])
    u, err = await _web_resolve_user(eid)
    if err:
        return None, None, None, err
    uid = int(u["user_id"])
    if (uid == int(ADMIN_ID) or eid == int(EITAA_ADMIN_ID)) and not web_claims_strong(claims):
        return None, None, None, "دسترسی ادمین نیاز به ورود تأییدشده دارد"
    try:
        row = await get_eitaa_row(eid)
    except Exception:
        row = None
    fuser = WebUser(uid, first_name=(u.get("name") or (row or {}).get("first_name") or "کاربر"),
                    username=(row or {}).get("username"))
    return uid, fuser, u, None


async def _web_game_snapshot(uid):
    try:
        u2 = await get_user(uid)
        return _user_public(u2) if u2 else None
    except Exception:
        return None


async def _web_run(handler, arg, cap, uid):
    """اجرای یک هندلر زیر قفل کاربر، با ثبت خروجی در cap."""
    token = _WEB_CAP.set(cap); _atok = _ACTOR.set(uid)
    try:
        async with user_action_lock(uid):
            _user_cache_invalidate(uid)
            touch_active_throttled(uid)
            await handler(arg)
    except Exception as e:
        print(f"web handler {getattr(handler, '__name__', '?')}: {type(e).__name__}: {e}")
        traceback.print_exc()
        cap.alert = {"text": f"❌ خطا: {type(e).__name__}", "alert": True}
    finally:
        _WEB_CAP.reset(token); _ACTOR.reset(_atok)


# ---------- اجرای دکمه / متن در چت خصوصی ----------
WEB_LINK_TEXTS = {"🔗 اتصال ایتا", "🔗 اتصال بله به ایتا", "اتصال ایتا", "اتصال بله به ایتا", "ایتا"}
WEB_LINK_CBS = {"eitaa_link_menu", "eitaa_get_code", "eitaa_unlink"}


def web_link_help(cap, uid):
    """در وب، «اتصال» یعنی وصل‌کردن حساب بله به ایتا؛ کد از ربات بله گرفته و اینجا وارد می‌شود."""
    linked = uid < WEB_LOCAL_UID_BASE
    cap.new("🔗 *اتصال بله به ایتا*\n\n" + ("✅ حساب بله‌ات به ایتا وصل است.\n\n" if linked else "⚠️ هنوز حساب بله‌ات وصل نیست.\n\n") +
            "۱) ربات بله را استارت کن 👇\n"
            "۲) در ربات بله «🔗 اتصال\u200c ایتا» ← «🔑 دریافت کد اتصال» را بزن\n"
            "۳) کد ۶ رقمی را اینجا با «🔑 وارد کردن کد» بفرست\n\n"
            "بعد از اتصال، سکه و پیشرفت حساب بله در ایتا هم هست. اگر در هر دو جا بازی کرده باشی، می‌پرسم اطلاعات کدام بماند.",
            {"inline_keyboard": [[{"text": "🤖 باز کردن ربات بله", "url": BOT_WEB_LINK}],
                                 [{"text": "🔑 وارد کردن کد", "callback_data": "l_code"}],
                                 [{"text": "🔙 بازگشت", "callback_data": "main_menu"}]]})


async def web_private_callback(uid, fuser, data, mid):
    cap = _WebCap(uid, "private")
    if data in WEB_LINK_CBS:
        web_link_help(cap, uid)
        return cap
    chat = WebChat(uid, "private")
    try:
        mid = int(mid)
    except Exception:
        mid = next(_WEB_MID)
    msg = _WebMsg(cap, mid, chat, web_bot_user(), "")
    cb = WebCB(cap, fuser, str(data), msg)
    fn = web_find_cb(cb.data)
    if fn is None:
        cap.alert = {"text": "❌ این دکمه معتبر نیست.", "alert": True}
    else:
        await _web_run(fn, cb, cap, uid)
    return cap


async def web_private_text(uid, fuser, text):
    cap = _WebCap(uid, "private")
    if text.strip() in WEB_LINK_TEXTS:
        web_link_help(cap, uid)
        return cap
    chat = WebChat(uid, "private")
    msg = _WebMsg(cap, next(_WEB_MID), chat, fuser, text)
    fn = web_find_msg(text) or main_handler
    await _web_run(fn, msg, cap, uid)
    return cap


# ---------- اجرای دستور / دکمه در گروه وب ----------
async def web_group_command(uid, fuser, rec, reply_rec):
    cap = _WEB_GROUP_CAP
    chat = WebChat(WEB_GROUP_CHAT_ID, "supergroup", "گروه وب")
    reply_msg = None
    if reply_rec:
        if reply_rec.get("bot"):
            ruser = web_bot_user()
        else:
            ruid = reply_rec.get("uid")
            if not ruid:
                ruser = WebUser(0, first_name=reply_rec.get("name"))
            else:
                ruser = WebUser(ruid, first_name=reply_rec.get("name"))
        reply_msg = _WebMsg(cap, reply_rec["id"], chat, ruser, reply_rec.get("text", ""))
    msg = _WebMsg(cap, rec["id"], chat, fuser, rec["text"], reply_to_message=reply_msg)
    token = _WEB_CAP.set(cap); _atok = _ACTOR.set(uid)
    try:
        async with user_action_lock(uid):
            _user_cache_invalidate(uid)
            await main_handler(msg)
    except Exception as e:
        print(f"web group command: {type(e).__name__}: {e}")
        traceback.print_exc()
    finally:
        _WEB_CAP.reset(token); _ACTOR.reset(_atok)


async def web_group_callback(uid, fuser, data, mid):
    rec = _web_chat_find(mid)
    if rec is None:
        return {"events": [], "alert": {"text": "❌ این پیام دیگر وجود ندارد.", "alert": True}}
    local = _WebCap(WEB_GROUP_CHAT_ID, "supergroup")   # فقط برای هشدار (alert)
    cap = _WEB_GROUP_CAP
    chat = WebChat(WEB_GROUP_CHAT_ID, "supergroup", "گروه وب")
    msg = _WebMsg(cap, int(mid), chat, web_bot_user(), rec.get("text", ""))
    cb = WebCB(local, fuser, str(data), msg)
    fn = web_find_cb(cb.data)
    if fn is None:
        return {"events": [], "alert": {"text": "❌ این دکمه معتبر نیست.", "alert": True}}
    if group_press_blocked(cb):
        return {"events": [], "alert": {"text": _GROUP_LOCKED_TEXT, "alert": True}}
    token = _WEB_CAP.set(cap)
    try:
        async with user_action_lock(uid):
            _user_cache_invalidate(uid)
            await fn(cb)
    except Exception as e:
        print(f"web group cb: {type(e).__name__}: {e}")
        traceback.print_exc()
        local.alert = {"text": f"❌ خطا: {type(e).__name__}", "alert": True}
    finally:
        _WEB_CAP.reset(token)
    return {"events": [], "alert": local.alert}


WEB_GROUP_COMMANDS = [
    "موجودی", "حساب", "وضعیت", "زندان", "انرژی", "شغل", "لیدر بورد", "لیدر بورد خودم",
    "واریز 100", "سرقت بانک", "ساخت بازی 100", "قبول", "شرکت", "شروع",
    "جوک", "فال", "نوسان", "ساعت", "تاریخ", "هوا", "تاس", "شیر یا خط", "عدد",
    "راهنما", "دستورات", "شناسه", "دعوت", "ربات", "کانال", "گروه", "سلام",
]


# ---------- API: دکمه‌ها، متن و چت گروه ----------
async def _web_common(req, need_body=True):
    try:
        body = await req.json() if need_body else {}
    except Exception:
        body = {}
    claims, aerr = await web_auth(req, body)
    if aerr:
        return None, None, None, None, None, aerr
    uid, fuser, u, err = await web_identity(claims)
    if err:
        return body, claims, None, None, None, _json_response({"ok": False, "error": err, "need_link": True}, 400)
    return body, claims, uid, fuser, u, None


async def api_web_cb(req):
    body, claims, uid, fuser, u, err = await _web_common(req)
    if err:
        return err
    data = str(body.get("data") or "")
    if not data or len(data) > 200:
        return _json_response({"ok": False, "error": "داده‌ی دکمه نامعتبر"}, 400)
    if not web_rate_ok(("cb", uid), 12, 5):
        return _json_response({"ok": False, "error": "کمی آرام‌تر 🙂", "alert": {"text": "کمی آرام‌تر 🙂", "alert": False}})
    cap = await web_private_callback(uid, fuser, data, body.get("mid"))
    out = cap.result()
    out.update({"ok": True, "game": await _web_game_snapshot(uid)})
    return _json_response(out)


async def api_web_text(req):
    body, claims, uid, fuser, u, err = await _web_common(req)
    if err:
        return err
    text = str(body.get("text") or "").strip()
    if not text or len(text) > 1000:
        return _json_response({"ok": False, "error": "متن نامعتبر"}, 400)
    if not web_rate_ok(("txt", uid), 12, 5):
        return _json_response({"ok": False, "error": "کمی آرام‌تر 🙂", "alert": {"text": "کمی آرام‌تر 🙂", "alert": False}})
    cap = await web_private_text(uid, fuser, text)
    out = cap.result()
    out.update({"ok": True, "game": await _web_game_snapshot(uid)})
    return _json_response(out)


async def api_web_chat_list(req):
    try:
        since = int(req.rel_url.query.get("since") or 0)
    except Exception:
        since = 0
    msgs, deleted, rev = web_chat_public(since, 120)
    return _json_response({"ok": True, "messages": msgs, "deleted": deleted, "rev": rev,
                           "commands": WEB_GROUP_COMMANDS})


async def _web_group_command_safe(uid, fuser, rec, reply_rec):
    try:
        await web_group_command(uid, fuser, rec, reply_rec)
    except Exception as e:
        print(f"web group command task: {type(e).__name__}: {e}")


async def api_web_chat_send(req):
    """پیام بلافاصله ثبت و برگردانده می‌شود؛ دستور ربات در پس‌زمینه اجرا می‌شود (دیگر چند بار زدن لازم نیست)."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    claims, aerr = await web_auth(req, body)
    if aerr:
        return aerr
    eid = claims["eid"]
    text = str(body.get("text") or "").strip()
    if not text:
        return _json_response({"ok": False, "error": "متن خالی است"}, 400)
    is_admin = int(eid) == int(EITAA_ADMIN_ID) and web_claims_strong(claims)
    if is_admin and text.strip().lower() in ("/on", "/off"):
        _on = text.strip().lower() == "/on"
        await set_setting("link_lock", "1" if _on else "0")
        _WEB_GROUP_CAP.new("🔒 قفل ارسال لینک روشن شد." if _on else "🔓 قفل ارسال لینک خاموش شد؛ همه می‌توانند لینک بفرستند.")
        return _json_response({"ok": True, "id": 0})
    if not is_admin and not web_rate_ok(("grp", eid), 1, 5):
        return _json_response({"ok": False, "error": "⏳ هر ۵ ثانیه فقط یک پیام می‌توانی بفرستی"}, 429)
    if not is_admin and link_lock_on() and (has_link(text) or "@" in text):
        return _json_response({"ok": False, "error": "🚫 ارسال لینک و @ در گروه ممنوع است"}, 400)
    if has_profanity(text):
        return _json_response({"ok": False, "error": "🚫 پیام شامل کلمات نامناسب است و ارسال نشد"}, 400)
    try:
        reply_to = int(body.get("reply_to")) if body.get("reply_to") is not None else None
    except Exception:
        reply_to = None
    name = "کاربر"
    uid, fuser, gu, ierr = await web_identity(claims)
    if ierr:
        uid = fuser = None
    else:
        name = (gu or {}).get("name") or name
    if uid is None:
        try:
            row = await get_eitaa_row(eid)
            if row and row.get("first_name"):
                name = row["first_name"]
        except Exception:
            pass
    if has_profanity(name):
        name = "کاربر"
    rec = _web_chat_add({"id": next(_WEB_MID), "eid": eid, "uid": uid, "name": name, "text": text[:1000],
                         "ts": time.time(), "bot": False, "reply_to": reply_to})
    if uid is not None:
        reply_rec = _web_chat_find(reply_to) if reply_to else None
        asyncio.get_event_loop().create_task(_web_group_command_safe(uid, fuser, rec, reply_rec))
    pub = dict({k: v for k, v in rec.items() if k not in ("uid", "_rev")}, lnk=bool(rec.get("uid")))
    return _json_response({"ok": True, "id": rec["id"], "message": pub})


async def api_web_pick(req):
    """معادل «فوروارد پیام» در بله: فرستنده‌ی پیام گروه به‌عنوان هدف مرحله‌ی فعال (انتقال/هک/ناشناس/جایزه/بمب) انتخاب می‌شود."""
    body, claims, uid, fuser, u, err = await _web_common(req)
    if err:
        return err
    try:
        rec = _web_chat_find(int(body.get("mid")))
    except Exception:
        rec = None
    if rec is None or not rec.get("uid") or int(rec["uid"]) == uid:
        return _json_response({"ok": False, "error": "این پیام قابل انتخاب نیست"}, 400)
    if (u or {}).get("state") not in TARGET_STATES:
        return _json_response({"ok": True, "events": [], "alert": {"text": "اول در چت ربات یکی از گزینه‌های انتقال، هک، پیام ناشناس، جایزه یا پاس بمب را بزن؛ بعد این گزینه را انتخاب کن.", "alert": True}})
    if not web_rate_ok(("pick", uid), 10, 10):
        return _json_response({"ok": False, "error": "کمی آرام‌تر 🙂"}, 429)
    cap = await web_private_text(uid, fuser, str(int(rec["uid"])))
    out = cap.result()
    out.update({"ok": True, "game": await _web_game_snapshot(uid)})
    return _json_response(out)


async def api_web_chat_cb(req):
    body, claims, uid, fuser, u, err = await _web_common(req)
    if err:
        return err
    data = str(body.get("data") or "")
    if not data or len(data) > 200:
        return _json_response({"ok": False, "error": "داده‌ی دکمه نامعتبر"}, 400)
    if not web_rate_ok(("gcb", uid), 12, 5):
        return _json_response({"ok": False, "error": "کمی آرام‌تر 🙂"})
    try:
        mid = int(body.get("mid"))
    except Exception:
        return _json_response({"ok": False, "error": "mid نامعتبر"}, 400)
    out = await web_group_callback(uid, fuser, data, mid)
    out.update({"ok": True, "game": await _web_game_snapshot(uid)})
    return _json_response(out)


WEB_REACTIONS = ["👍", "❤️", "😂", "😮", "😢", "🙏", "🔥", "👏", "🎉", "🤔", "💯", "👎"]
_web_reports = set()


def _web_touch(rec):
    global _web_chat_dirty
    rec["_rev"] = _web_rev()
    _web_chat_dirty = True


async def api_web_chat_action(req):
    """ویرایش/حذف (پیام خودت) · گزارش (پیام دیگران) · واکنش با ایموجی (همه)."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    claims, aerr = await web_auth(req, body)
    if aerr:
        return aerr
    eid = int(claims["eid"])
    action = str(body.get("action") or "")
    try:
        mid = int(body.get("mid"))
    except Exception:
        return _json_response({"ok": False, "error": "mid نامعتبر"}, 400)
    if not web_rate_ok(("gact", eid), 30, 10):
        return _json_response({"ok": False, "error": "کمی آرام‌تر 🙂"}, 429)
    rec = _web_chat_find(mid)
    if rec is None:
        return _json_response({"ok": False, "error": "پیام پیدا نشد"}, 404)
    own = (not rec.get("bot")) and int(rec.get("eid") or 0) == eid
    is_admin = eid == int(EITAA_ADMIN_ID) and web_claims_strong(claims)
    if action == "edit":
        text = str(body.get("text") or "").strip()[:1000]
        if not own or not text:
            return _json_response({"ok": False, "error": "فقط پیام خودت قابل ویرایش است"}, 403)
        rec["text"] = text; rec["edited"] = True; _web_touch(rec)
    elif action == "delete":
        if not (own or is_admin):
            return _json_response({"ok": False, "error": "اجازه‌ی حذف نداری"}, 403)
        _WEB_GROUP_CAP.delete(mid)
    elif action == "react":
        emo = str(body.get("emoji") or "")
        if emo not in WEB_REACTIONS:
            return _json_response({"ok": False, "error": "ایموجی نامعتبر"}, 400)
        rx = rec.setdefault("rx", {})
        prev = None
        for e_, lst in list(rx.items()):
            if eid in lst:
                prev = e_; lst.remove(eid)
            if not lst: rx.pop(e_, None)
        if prev != emo:
            rx.setdefault(emo, []).append(eid)
        if not rx: rec.pop("rx", None)
        _web_touch(rec)
    elif action == "report":
        if own:
            return _json_response({"ok": False, "error": "پیام خودت را نمی‌شود گزارش کرد"}, 400)
        key = (eid, mid)
        if key in _web_reports:
            return _json_response({"ok": True, "message": "قبلاً گزارش دادی"})
        _web_reports.add(key)
        line = json.dumps({"ts": time.time(), "reporter": eid, "mid": mid, "author": rec.get("eid"),
                           "name": rec.get("name"), "text": rec.get("text")}, ensure_ascii=False)
        try:
            with open(os.path.join(os.path.dirname(_web_chat_path()), "web_reports.jsonl"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception as e:
            print(f"report file: {e}")
        try:
            await bot.send_message(ADMIN_ID, f"⚠️ گزارش پیام گروه وب\n👤 فرستنده: {rec.get('name')} ({rec.get('eid')})\n🗣 گزارش‌دهنده: {eid}\n💬 {str(rec.get('text'))[:300]}")
        except Exception as e:
            print(f"report notify: {e}")
        return _json_response({"ok": True, "message": "گزارش ثبت شد"})
    else:
        return _json_response({"ok": False, "error": "اکشن نامعتبر"}, 400)
    return _json_response({"ok": True})


async def send_bale_file(chat_id, path, filename, caption="", content_type="text/plain"):
    try:
        with open(path, "rb") as f:
            form = aiohttp.FormData()
            form.add_field("chat_id", str(chat_id))
            form.add_field("caption", caption)
            form.add_field("document", f, filename=filename, content_type=content_type)
            async with aiohttp.ClientSession() as session:
                async with session.post(f"https://tapi.bale.ai/bot{TOKEN}/sendDocument", data=form,
                                        timeout=aiohttp.ClientTimeout(total=60)) as resp:
                    if resp.status >= 400:
                        raise RuntimeError(f"{resp.status}: {(await resp.text())[:200]}")
        return True
    except Exception as e:
        print(f"send_bale_file: {type(e).__name__}: {e}")
        return False


def _web_archive_text(recs, day):
    out = [f"گروه وب — پیام‌های {day}  (تعداد: {len(recs)})", "=" * 40]
    for m in recs:
        try:
            tm = datetime.datetime.fromtimestamp(float(m.get("ts") or 0), _TEHRAN).strftime("%H:%M:%S")
        except Exception:
            tm = "--:--:--"
        flags = (" [ویرایش‌شده]" if m.get("edited") else "") + (" [حذف‌شده]" if m.get("deleted") else "")
        rx = " ".join(f"{e}×{len(v)}" for e, v in (m.get("rx") or {}).items())
        who = "🤖 ربات" if m.get("bot") else f"{m.get('name')} ({m.get('eid')})"
        out.append(f"[{tm}] #{m.get('id')}{' ↩#'+str(m['reply_to']) if m.get('reply_to') else ''} {who}: {m.get('text')}{flags}{(' | '+rx) if rx else ''}")
    return "\n".join(out) + "\n"


async def web_chat_archive_now(day):
    recs = list(_web_day_log)
    _web_day_log.clear()
    if not recs:
        return False
    text = _web_archive_text(recs, day)
    base = os.path.join(os.path.dirname(_web_chat_path()), "web_chat_archive")
    path = os.path.join(base, f"{day}.txt")
    def _w():
        os.makedirs(base, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        await asyncio.to_thread(_w)
    except Exception as e:
        print(f"archive write: {e}")
    try:
        async with db_pool.acquire() as conn:
            await conn.execute("CREATE TABLE IF NOT EXISTS web_chat_archive (day TEXT PRIMARY KEY, content TEXT, created_at DOUBLE PRECISION)")
            await conn.execute("INSERT INTO web_chat_archive (day, content, created_at) VALUES ($1,$2,$3) "
                               "ON CONFLICT (day) DO UPDATE SET content=EXCLUDED.content, created_at=EXCLUDED.created_at",
                               day, text, time.time())
    except Exception as e:
        print(f"archive db: {e}")
    await send_bale_file(ADMIN_ID, path, f"web_group_{day}.txt", f"🗂 آرشیو پیام‌های گروه وب — {day}")
    return True


async def web_chat_archive_loop():
    """هر شب ساعت ۱۲ (به وقت ایران) همه‌ی پیام‌های گروه وب در یک فایل جداگانه ذخیره می‌شود."""
    while True:
        now = datetime.datetime.now(_TEHRAN)
        nxt = (now + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        await asyncio.sleep(max(1.0, (nxt - now).total_seconds()))
        try:
            await web_chat_archive_now((nxt - datetime.timedelta(days=1)).strftime("%Y-%m-%d"))
        except Exception as e:
            print(f"web_chat_archive_loop: {type(e).__name__}: {e}")


_web_install_bot_hooks()


EITAA_WEB_HTML = r"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no"/>
<meta name="theme-color" content="#0e1621"/>
<title>شبیه ساز زندگی</title>
<link rel="icon" href="https://raw.githubusercontent.com/fazelrahimi6470/Bale.github.io/refs/heads/main/assets/icon.ico"/>
<script src="https://developer.eitaa.com/eitaa-web-app.js"></script>
<style>
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;font-family:Tahoma,sans-serif;background:#0e1621;color:#e4eef7;height:100vh;display:flex;flex-direction:column}
.top{padding:10px 12px;background:#17212b;border-bottom:1px solid #242f3d;display:flex;gap:10px;align-items:center}
.top .t{flex:1}
.avatar{width:40px;height:40px;border-radius:50%;overflow:hidden;background:#2AABEE}
.tb{border:0;background:#232e3c;color:#fff;border-radius:10px;padding:8px 12px;cursor:pointer}
#stats{display:none;flex-wrap:wrap;gap:6px;padding:8px 10px;background:#121a24;border-bottom:1px solid #242f3d}
#stats.on{display:flex}
.pill{background:#232e3c;border-radius:999px;padding:4px 10px;font-size:12px}
.list{flex:1;overflow-y:auto;padding:12px}
.msg{max-width:94%;margin:8px 0;display:flow-root}
.msg.bot{float:right;clear:both}.msg.me{float:left;clear:both}
.bubble{display:inline-block;padding:10px 12px;border-radius:14px;line-height:1.6;font-size:14px;white-space:pre-wrap;word-break:break-word}
.bot .bubble{background:#182533;border-bottom-right-radius:4px}
.me .bubble{background:#2b5278;border-bottom-left-radius:4px}
.kb{margin-top:6px;display:flex;flex-direction:column;gap:6px}
.kb .row{display:flex;gap:6px}
.kb button,.kb a{flex:1;text-align:center;text-decoration:none;border:1px solid rgba(255,255,255,.08);background:rgba(45,55,72,.9);color:#e4eef7;padding:9px 8px;border-radius:12px;font-size:13px;cursor:pointer}
.kb .success{background:linear-gradient(135deg,#14532d,#166534);border:0;color:#ecfdf5}
.kb .primary{background:linear-gradient(135deg,#bbf7d0,#86efac);color:#052e16;border:0}
.kb .danger{background:linear-gradient(135deg,#ef4444,#b91c1c);border:0;color:#fff}
.kb button:disabled{opacity:.5}
.kb .hdr{background:transparent!important;border:0!important;box-shadow:none!important;color:#8aa4c0;font-size:12px;padding:2px 0;cursor:default;letter-spacing:.3px}
.kb .row>*:not([class]){background:rgba(71,85,105,.7)}
.kb .gold,#rkb .gold{background:linear-gradient(135deg,#f59e0b,#b45309);color:#fff;border:0}
.kb .purple,#rkb .purple{background:linear-gradient(135deg,#a855f7,#6d28d9);color:#fff;border:0}
.kb .orange,#rkb .orange{background:linear-gradient(135deg,#fb923c,#c2410c);color:#fff;border:0}
.kb .pink,#rkb .pink{background:linear-gradient(135deg,#f472b6,#be185d);color:#fff;border:0}
.kb .teal,#rkb .teal{background:linear-gradient(135deg,#2dd4bf,#0f766e);color:#042f2e;border:0}
.kb .blue,#rkb .blue{background:linear-gradient(135deg,#60a5fa,#1d4ed8);color:#fff;border:0}
.kb .indigo,#rkb .indigo{background:linear-gradient(135deg,#818cf8,#4338ca);color:#fff;border:0}
.kb button,#rkb button{box-shadow:0 2px 8px rgba(0,0,0,.35);transition:transform .08s}
.kb button:active,#rkb button:active{transform:scale(.97)}
#rkb{display:none;padding:6px;background:#121a24;border-top:1px solid #242f3d;max-height:34vh;overflow-y:auto}
#rkb.on{display:block}
#rkb .row{display:flex;gap:6px;margin:4px 0}
#rkb button{flex:1;border:0;background:#232e3c;color:#e4eef7;padding:10px 6px;border-radius:10px;font-size:13px;cursor:pointer}
#rkb .success{background:#166534;color:#ecfdf5}#rkb .primary{background:#86efac;color:#052e16}#rkb .danger{background:#b91c1c;color:#fff}
.sheet{position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:80;display:none;align-items:flex-end;justify-content:center;flex-direction:column}
.sheet.on{display:flex}
.sheet>*{width:min(480px,100%);align-self:center}
.rbar{display:flex;gap:6px;overflow-x:auto;background:#17212b;padding:10px;border-radius:16px 16px 0 0}
.rbar span{font-size:26px;cursor:pointer;padding:2px 4px}
.sheet .act{background:#17212b;color:#e4eef7;border:0;border-top:1px solid #242f3d;padding:14px;font-size:15px;text-align:right;cursor:pointer}
.sheet .act.danger{color:#f87171}
.sheet .act.cancel{background:#232e3c;text-align:center}
.gmsg.own{background:#2b5278;margin-right:auto;margin-left:0}
.gn.lnk{cursor:pointer;text-decoration:underline}
.rxs{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px}
.rxs .rx{background:#232e3c;border-radius:999px;padding:2px 8px;font-size:12px;cursor:pointer}
.rxs .rx.mine{background:#14532d}
.edt{font-size:10px;color:#8b9aab;margin-right:6px}
.bar{padding:6px 12px;background:#121a24;border-top:1px solid #242f3d;font-size:12px;color:#8b9aab;display:flex;justify-content:space-between}
a.tb{text-decoration:none;display:inline-block}
.composer{padding:8px;background:#17212b;border-top:1px solid #242f3d;display:flex;gap:8px}
.composer input{flex:1;border:0;border-radius:20px;padding:12px 14px;background:#242f3d;color:#fff;outline:none}
.composer button{border:0;background:#2AABEE;color:#fff;border-radius:50%;width:44px;height:44px;cursor:pointer}
code.copyable{background:#0b1220;padding:2px 6px;border-radius:6px;cursor:pointer;border:1px solid #334155}
.group-panel{position:fixed;inset:0 0 var(--adh,0px) 0;background:#0e1621;z-index:50;display:none;flex-direction:column}
.group-panel.on{display:flex}
.gmsg{margin:8px 0;padding:8px 10px;background:#182533;border-radius:12px;max-width:94%;display:flow-root}
.gmsg.bot{background:#14342a}
.gmsg .gn{font-size:12px;color:#7dd3a0;margin-bottom:4px}
#adwrap{flex-shrink:0;min-height:60px;max-height:38vh;overflow:auto;background:#0e1621;text-align:center}
.composer #kbBtn{background:#232e3c;font-size:18px}
.gmsg.flash{animation:fl 1.2s}
@keyframes fl{0%{box-shadow:0 0 0 3px #2AABEE}100%{box-shadow:0 0 0 0 transparent}}
.rq{display:flex;align-items:stretch;background:rgba(255,255,255,.06);border-right:3px solid #7dd3c0;border-radius:6px;padding:4px 8px;margin-bottom:6px;cursor:pointer;max-width:100%}
.rq .rb{min-width:0;display:flex;flex-direction:column;gap:2px}
.rq .rh{display:flex;align-items:center;gap:6px}
.rq .av{width:20px;height:20px;border-radius:5px;background:#9ca3af;color:#fff;font-size:11px;display:inline-flex;align-items:center;justify-content:center;flex-shrink:0}
.rq .rn{color:#7dd3c0;font-weight:bold;font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:48vw}
.rq .rt{color:#cbd5e1;font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:62vw}
.bar .rq{margin:0;flex:1;cursor:default}
.gmsg .rp{font-size:11px;color:#8b9aab;border-right:2px solid #2AABEE;padding-right:6px;margin-bottom:4px}
.chips{display:flex;gap:6px;overflow-x:auto;padding:6px 8px;background:#121a24;border-top:1px solid #242f3d}
.chips span{white-space:nowrap;background:#232e3c;border-radius:999px;padding:6px 12px;font-size:12px;cursor:pointer}
#toast{position:fixed;left:50%;top:70px;transform:translateX(-50%);background:#334155;color:#fff;padding:10px 16px;border-radius:12px;z-index:99;display:none;max-width:90%;white-space:pre-wrap;text-align:center}
.err{color:#f5a8a8}.ok{color:#7dd3a0}.muted{color:#8b9aab;font-size:12px}
</style>
</head>
<body>
<div class="top">
  <div class="avatar"><img src="https://raw.githubusercontent.com/fazelrahimi6470/Bale.github.io/refs/heads/main/assets/icon.jpg" alt="" style="width:100%;height:100%;object-fit:cover"/></div>
  <div class="t"><b>شبیه ساز زندگی</b><div class="muted" id="sub">در حال آماده سازی...</div></div>
  <button class="tb" id="grpBtn" type="button">👥 گروه</button>
  <button class="tb" id="bellBtn" type="button" style="position:relative">🔔<span id="bellBadge" style="display:none;position:absolute;top:-4px;left:-4px;background:#ef4444;color:#fff;border-radius:999px;font-size:10px;padding:1px 5px"></span></button>
  <a class="tb" href="__BOT_LINK__" target="_blank" rel="noopener">🤖 بله</a>
  <button class="tb" id="menuBtn" type="button">🏠</button>
</div>
<div id="stats"></div>
<div id="chat" class="list"></div>
<div id="rkb"></div>
<div class="composer"><button type="button" id="kbBtn" title="کیبورد ربات">⬇️</button><input id="inp" placeholder="نام / کد / دستور..."/><button type="button" id="sendBtn">➤</button></div>
<div id="adwrap"><div id="adly-container" style="min-height:60px"></div></div>
<div id="toast"></div>
<div class="sheet" id="sheet"></div>
<div class="group-panel" id="groupPanel">
  <div class="top"><button class="tb" id="grpBack" type="button">🔙</button><b class="t">گروه عمومی وب</b><span class="muted">دستورات مثل گروه بله</span></div>
  <div class="list" id="grpList"></div>
  <div class="bar" id="grpBar" style="display:none"></div>
  <div class="chips" id="chips"></div>
  <div class="composer"><input id="grpInp" placeholder="پیام یا دستور (مثلاً: موجودی)..."/><button type="button" id="grpSend">➤</button></div>
</div>
<script>
(function(){
"use strict";
var E = { id:null, token:null, linked:false, admin:false, game:null, await:null };
var chat = document.getElementById("chat");
var els = {};          // mid -> element (چت خصوصی)
var gels = {};         // mid -> element (گروه)
var grpReplyTo = null, grpRev = 0, grpTimer = null;

function sub(t){ document.getElementById("sub").textContent = t; }
function esc(s){ return String(s==null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;"); }
function md(s){
  s = esc(s);
  var LK = [];
  s = s.replace(/\[([^\]\n]{1,80})\]\((https?:\/\/[^)\s]+)\)/g, function(_, t, u){ LK.push('<a href="' + u + '" target="_blank" rel="noopener" style="color:#7dd3fc">' + t + '</a>'); return "\u0001" + (LK.length - 1) + "\u0001"; });
  s = s.replace(/`([^`\n]+)`/g, function(_,c){ return '<code class="copyable" data-copy="'+c+'">'+c+'</code>'; });
  s = s.replace(/\*\*([^*]+)\*\*/g,"<b>$1</b>").replace(/__([^_]+)__/g,"<i>$1</i>").replace(/~~([^~]+)~~/g,"<s>$1</s>");
  s = s.replace(/\*([^\s*][^*\n]*?)\*/g,"<b>$1</b>");
  s = s.replace(/\u0001(\d+)\u0001/g, function(_, i){ return LK[+i]; });
  return s;
}
function toast(t, long){
  var el = document.getElementById("toast"); el.textContent = t; el.style.display = "block";
  clearTimeout(toast._t); toast._t = setTimeout(function(){ el.style.display="none"; }, long?4500:2200);
}
function fetchJson(url, opts, ms){
  var ctrl = new AbortController(); var tm = setTimeout(function(){ try{ctrl.abort()}catch(e){} }, ms||15000);
  opts = opts || {}; opts.signal = ctrl.signal;
  opts.headers = Object.assign({"Content-Type":"application/json"}, opts.headers||{});
  if (E.token) opts.headers["Authorization"] = "Bearer " + E.token;
  return fetch(url, opts).then(function(r){ return r.json(); }).finally(function(){ clearTimeout(tm); });
}
function post(url, body, ms){ body = body||{}; body.eitaa_id = E.id; if (E.token) body.token = E.token; return fetchJson(url,{method:"POST",body:JSON.stringify(body)},ms); }

function bindCopy(root){
  var cs = root.querySelectorAll("code.copyable");
  for (var i=0;i<cs.length;i++) cs[i].onclick = function(ev){ var tx = ev.currentTarget.getAttribute("data-copy"); try{navigator.clipboard.writeText(tx);}catch(e){} toast("کپی شد"); };
}
function kbHtml(kb, onpress){
  if (!kb || kb.k !== "inline") return null;
  var box = document.createElement("div"); box.className = "kb";
  kb.rows.forEach(function(row){
    var r = document.createElement("div"); r.className = "row";
    row.forEach(function(b){
      var el;
      if (b.u){ el = document.createElement("a"); el.href = b.u; el.target = "_blank"; el.rel = "noopener"; }
      else {
        el = document.createElement("button"); el.type = "button";
        if (b.c != null){ el.onclick = function(){ try{navigator.clipboard.writeText(String(b.c));}catch(e){} toast("کپی شد"); }; }
        else if (b.cb && b.cb !== "noop"){ el.onclick = function(){ onpress(b.cb, el, box); }; }
      }
      if (b.s) el.className = b.s;
      el.textContent = b.t; r.appendChild(el);
    });
    box.appendChild(r);
  });
  return box;
}
function setReplyKb(kb){
  var p = document.getElementById("rkb");
  p.innerHTML = "";
  if (!kb || kb.k !== "reply"){ return; }
  kb.rows.forEach(function(row){
    var r = document.createElement("div"); r.className = "row";
    row.forEach(function(b){
      var el = document.createElement("button"); el.type = "button"; el.textContent = b.t; if (b.s) el.className = b.s;
      el.onclick = function(){ sendTextCmd(b.t); }; r.appendChild(el);
    });
    p.appendChild(r);
  });
  applyRkb();
}
var rkbHidden = false; try{ rkbHidden = localStorage.getItem("web_rkb_hidden") === "1"; }catch(e){}
function applyRkb(){
  var p = document.getElementById("rkb"), b = document.getElementById("kbBtn"); var has = p.children.length > 0;
  p.className = (has && !rkbHidden) ? "on" : "";
  b.textContent = rkbHidden ? "⌨️" : "⬇️"; b.style.opacity = has ? "1" : ".45";
}
function toggleRkb(){ rkbHidden = !rkbHidden; try{ localStorage.setItem("web_rkb_hidden", rkbHidden ? "1" : "0"); }catch(e){} applyRkb(); }
function render(el, text, kb, onpress){
  el.innerHTML = "";
  var b = document.createElement("div"); b.className = "bubble"; b.innerHTML = md(text); el.appendChild(b);
  var k = kbHtml(kb, onpress); if (k) el.appendChild(k);
  bindCopy(el);
}
function scrollDown(el){ el.scrollTop = el.scrollHeight; }

// ---------- اعمال رویدادهای ربات در چت خصوصی ----------
var H = [], RK = null;
function persistH(){ try{ if (E.id) localStorage.setItem("web_hist_"+E.id, JSON.stringify(H.slice(-60))); }catch(e){} }
function hFind(id){ for (var i=H.length-1;i>=0;i--) if (H[i].id===id) return H[i]; return null; }
function inl(kb){ return (kb && kb.k === "inline") ? kb : null; }
function applyEvents(events){
  (events||[]).forEach(function(ev){
    if (ev.op === "new"){
      if (ev.kb && ev.kb.k === "reply"){ RK = ev.kb; setReplyKb(ev.kb); try{ localStorage.setItem("web_rk_"+E.id, JSON.stringify(ev.kb)); }catch(e){} if (!ev.text.trim()) return; }
      var d = document.createElement("div"); d.className = "msg bot"; els[ev.id] = d; d.setAttribute("data-mid", ev.id);
      render(d, ev.text, ev.kb, function(data, btn){ press(data, ev.id, btn); });
      chat.appendChild(d);
      H.push({id:ev.id, text:ev.text, kb:inl(ev.kb)});
    } else if (ev.op === "edit"){
      var t = els[ev.id] || els["orig:"+ev.id];
      if (!t){ t = document.createElement("div"); t.className = "msg bot"; els[ev.id] = t; chat.appendChild(t); }
      render(t, ev.text, ev.kb, function(data, btn){ press(data, ev.id, btn); });
      var h1 = hFind(ev.id); if (h1){ h1.text = ev.text; h1.kb = inl(ev.kb); } else H.push({id:ev.id, text:ev.text, kb:inl(ev.kb)});
    } else if (ev.op === "kb"){
      var t2 = els[ev.id] || els["orig:"+ev.id];
      if (t2){ var old = t2.querySelector(".kb"); if (old) old.remove(); var k = kbHtml(ev.kb, function(data,btn){ press(data, ev.id, btn); }); if (k) t2.appendChild(k); }
      var h2 = hFind(ev.id); if (h2) h2.kb = inl(ev.kb);
    } else if (ev.op === "delete"){
      var t3 = els[ev.id] || els["orig:"+ev.id]; if (t3) t3.remove(); delete els[ev.id];
      for (var i=H.length-1;i>=0;i--) if (H[i].id===ev.id){ H.splice(i,1); break; }
    }
  });
  persistH(); scrollDown(chat);
}
function restoreH(){
  var raw = null; try{ raw = localStorage.getItem("web_hist_"+E.id); }catch(e){}
  if (!raw) return false;
  var arr; try{ arr = JSON.parse(raw); }catch(e){ return false; }
  if (!arr || !arr.length) return false;
  chat.innerHTML = ""; H = arr;
  arr.forEach(function(it){
    var d = document.createElement("div");
    if (it.me){ d.className = "msg me"; d.innerHTML = '<div class="bubble">'+esc(it.text)+'</div>'; }
    else { d.className = "msg bot"; els["orig:"+it.id] = d; render(d, it.text, it.kb, function(data, btn){ press(data, it.id, btn); }); }
    chat.appendChild(d);
  });
  try{ var rk = localStorage.getItem("web_rk_"+E.id); if (rk) setReplyKb(JSON.parse(rk)); }catch(e){}
  scrollDown(chat); return true;
}
function handleResult(j){
  if (!j) return;
  if (j.game){ E.game = j.game; refreshStats(); }
  if (j.alert && j.alert.text) toast(j.alert.text, j.alert.alert);
  if (!j.ok && j.error){
    toast(j.error, true);
    if (j.need_link) linkMenu();
    if (j.auth) sub("ورود نامعتبر");
  }
  applyEvents(j.events);
}
function refreshStats(){
  var g = E.game, el = document.getElementById("stats");
  if (!g){ el.className = ""; el.innerHTML = ""; return; }
  el.className = "on";
  el.innerHTML = '<span class="pill">💰 '+Number(g.coins||0).toLocaleString("fa-IR")+'</span><span class="pill">🏦 '+Number(g.bank||0).toLocaleString("fa-IR")+'</span><span class="pill">⚡ '+(g.energy||0)+'</span><span class="pill">❤️ '+(g.health||0)+'</span><span class="pill">😊 '+(g.happiness||0)+'</span>';
}
function localBot(text, kb){
  var id = "L"+Date.now()+Math.random(); var d = document.createElement("div"); d.className="msg bot";
  els[id] = d; render(d, text, kb, function(data){ localPress(data); }); chat.appendChild(d); scrollDown(chat);
}
function K(rows){ return {k:"inline", rows: rows.map(function(r){ return r.map(function(b){ return {t:b[0], cb:b[1], s:b[2]||null, u:b[3]||null}; }); })}; }
function linkMenu(){
  localBot("🔗 *اتصال بله به ایتا*\n\n۱) ربات بله را استارت کن\n۲) در ربات «🔗 اتصال\u200c ایتا» ← «دریافت کد» را بزن\n۳) کد را اینجا وارد کن\n\nیا بدون بله، مستقیم بازی را شروع کن.",
    K([[["🤖 باز کردن ربات بله",null,"primary","__BOT_LINK__"]],[["🔑 وارد کردن کد","l_code","primary"]],[["🎮 شروع بازی (بدون بله)","l_name","success"]],[["🔄 تلاش مجدد","l_retry"]]]));
}
function localPress(data){
  if (data==="l_name"){ E.await="name"; localBot("📝 نام بازی را بنویس (۳ تا ۱۰ حرف)."); }
  else if (data==="l_code"){ E.await="code"; localBot("کد ۶ رقمی را از ربات بله (دستور /link) بگیر و اینجا بفرست."); }
  else if (data==="l_retry"){ boot(); }
  else if (data==="l_keep_bale" || data==="l_keep_eitaa"){ chooseLink(data==="l_keep_eitaa" ? "eitaa" : "bale"); }
}
async function chooseLink(choice){
  try{
    var j = await post("/api/link/choose", {choice:choice});
    if (j.ok){ E.game = j.game; localBot("✅ " + j.message); afterLinked(); }
    else toast(j.error||"خطا", true);
  }catch(e){ toast("خطای شبکه", true); }
}
async function press(data, mid, btn){
  if (data === "web_open_group"){ return openGroup(); }
  if (String(data).indexOf("l_") === 0){ return localPress(data); }
  if (!E.id || !E.linked){ return linkMenu(); }
  if (btn) btn.disabled = true;
  try{
    var j = await post("/api/web/cb", {data:data, mid:mid});
    handleResult(j);
  }catch(e){ toast("اتصال سرور قطع شد.", true); }
  if (btn) btn.disabled = false;
}
async function sendTextCmd(t){
  if (!E.id || !E.linked){ return linkMenu(); }
  var d = document.createElement("div"); d.className = "msg me"; d.innerHTML = '<div class="bubble">'+esc(t)+'</div>'; chat.appendChild(d); scrollDown(chat);
  H.push({id:"m"+Date.now(), me:true, text:t}); persistH();
  try{ handleResult(await post("/api/web/text", {text:t})); }catch(e){ toast("اتصال سرور قطع شد.", true); }
}
var NF = [], nUnread = 0, nSince = 0, nTimer = null;
function nBadge(){ var b = document.getElementById("bellBadge"); b.textContent = nUnread > 99 ? "99+" : nUnread; b.style.display = nUnread ? "inline-block" : "none"; }
function loadNF(){
  try{ NF = JSON.parse(localStorage.getItem("web_nf_" + E.id) || "[]"); nSince = +(localStorage.getItem("web_nsince_" + E.id) || 0); }catch(e){ NF = []; nSince = 0; }
  nUnread = 0; nBadge();
}
async function pollNotifs(first){
  if (!E.id || !E.linked) return;
  var firstEver = (nSince === 0);
  try{
    var j = await fetchJson("/api/web/notifs?eitaa_id=" + encodeURIComponent(E.id) + "&since=" + nSince);
    if (!j || !j.ok) return;
    if (j.items && j.items.length){
      j.items.forEach(function(it){ NF.push(it); });
      NF = NF.slice(-40); nUnread += j.items.length; nBadge();
      var bcs = j.items.filter(function(it){ return it.kind === "bc"; });
      if (firstEver) bcs = bcs.slice(-1);
      bcs.forEach(function(it){ applyEvents([{op:"new", id:"bc" + it.id, text:it.text, kb:null}]); });
      if (!first) toast("🔔 " + String(j.items[j.items.length-1].text).replace(/[*_`]/g, "").slice(0, 140), true);
    }
    if (j.last > nSince){ nSince = j.last; }
    try{ localStorage.setItem("web_nf_" + E.id, JSON.stringify(NF)); localStorage.setItem("web_nsince_" + E.id, String(nSince)); }catch(e){}
  }catch(e){}
}
function openNotifs(){
  var s = document.getElementById("sheet"); s.innerHTML = "";
  var h = document.createElement("div"); h.className = "act cancel"; h.textContent = "🔔 اعلان‌ها"; s.appendChild(h);
  var box = document.createElement("div"); box.style.cssText = "background:#17212b;max-height:55vh;overflow:auto";
  if (!NF.length){ var e = document.createElement("div"); e.className = "act"; e.textContent = "اعلانی نیست."; box.appendChild(e); }
  NF.slice().reverse().forEach(function(it){
    var d = document.createElement("div"); d.className = "act"; d.style.whiteSpace = "pre-wrap";
    var t = new Date(it.ts * 1000); var tm = (t.getHours() < 10 ? "0" : "") + t.getHours() + ":" + (t.getMinutes() < 10 ? "0" : "") + t.getMinutes();
    d.innerHTML = '<div class="muted">' + tm + '</div>' + md(it.text); box.appendChild(d);
  });
  s.appendChild(box);
  var c = document.createElement("button"); c.type = "button"; c.className = "act cancel"; c.textContent = "بستن"; c.onclick = closeSheet; s.appendChild(c);
  s.className = "sheet on"; s.onclick = function(ev){ if (ev.target === s) closeSheet(); };
  nUnread = 0; nBadge();
}
function afterLinked(){
  loadNF(); pollNotifs(true); clearInterval(nTimer); nTimer = setInterval(function(){ pollNotifs(false); }, 25000);
  sub("در حال بازی" + (E.admin?" · ادمین":""));
  refreshStats();
  if (!restoreH()) sendTextCmd("/start");
}
async function createWithName(name){
  try{
    var j = await post("/api/eitaa/create", {name:name});
    if (j.ok){ E.linked = true; E.game = j.game; if (j.is_admin) E.admin = true; afterLinked(); }
    else toast(j.error||"خطا", true);
  }catch(e){ toast("خطای شبکه", true); }
}
async function linkCode(code){
  try{
    var j = await post("/api/link", {code:code});
    if (j.ok){
      E.linked = true; E.game = j.game; if (j.token){ E.token = j.token; try{localStorage.setItem("web_tok", j.token);}catch(e){} }
      if (j.is_admin) E.admin = true;
      if (j.need_choice){
        localBot("✅ اتصال موفق بود!\nهم در بله و هم در ایتا حساب بازی داری. کدام اطلاعات بماند؟\n\n🅱️ بله: " + j.bale.name + " | 💰 " + Number(j.bale.coins).toLocaleString("fa-IR") + " | 🏦 " + Number(j.bale.bank).toLocaleString("fa-IR") + "\n🅴 ایتا: " + j.eitaa.name + " | 💰 " + Number(j.eitaa.coins).toLocaleString("fa-IR") + " | 🏦 " + Number(j.eitaa.bank).toLocaleString("fa-IR"),
          K([[["🅱️ اطلاعات بله بماند (به ایتا بیاید)","l_keep_bale","success"]],[["🅴 اطلاعات ایتا به حساب بله منتقل شود","l_keep_eitaa","primary"]]]));
        return;
      }
      if (j.game && j.game.name && j.game.name !== "temp") { localBot("✅ وصل شد! اطلاعات حساب بله (" + j.game.name + ") در ایتا فعال شد."); afterLinked(); }
      else { E.await = "name"; localBot("📝 نام بازی را بنویس (۳ تا ۱۰ حرف)."); }
    } else toast(j.error||"خطا", true);
  }catch(e){ toast("خطای شبکه", true); }
}
async function sendText(){
  var el = document.getElementById("inp"); var t = (el.value||"").trim(); if (!t) return; el.value = "";
  if (E.await === "name"){ E.await = null; return createWithName(t); }
  if (E.await === "code"){ E.await = null; return linkCode(t); }
  if (/^آزمایشی\s+/.test(t)){
    var m = t.replace(/^آزمایشی\s+/,"").trim().split(/\s+/); var id = +m[0]; if (!id) return toast("فرمت: آزمایشی آیدی نام");
    E.id = id; await session({id:id, first_name:m.slice(1).join(" ")||"کاربر"}, ""); if (m[1]) await createWithName(m.slice(1).join(" ")); return;
  }
  sendTextCmd(t);
}

function readUser(){
  var init = "";
  try{
    var w = window.Eitaa && window.Eitaa.WebApp;
    if (w){
      try{ if (w.ready) w.ready(); }catch(e){} try{ if (w.expand) w.expand(); }catch(e){}
      init = w.initData || "";
      var u = w.initDataUnsafe && w.initDataUnsafe.user;
      if (u && u.id) return {user:u, init:init};
    }
  }catch(e){}
  try{
    var q = new URLSearchParams(location.search); var id = q.get("eitaa_id");
    if (id) return {user:{id:Number(id), first_name:q.get("name")||"کاربر"}, init:""};
  }catch(e){}
  try{
    var s = localStorage.getItem("eitaa_uid");
    if (s) return {user:{id:Number(s), first_name:localStorage.getItem("eitaa_name")||"کاربر"}, init:""};
  }catch(e){}
  return null;
}
async function session(user, init){
  E.id = user.id;
  try{ localStorage.setItem("eitaa_uid", String(user.id)); if (user.first_name) localStorage.setItem("eitaa_name", user.first_name); }catch(e){}
  try{ if (!E.token) E.token = localStorage.getItem("web_tok") || null; }catch(e){}
  sub("ورود...");
  try{
    var j = await fetchJson("/api/eitaa/session", {method:"POST", body:JSON.stringify({user:user, init_data:init||"", token:E.token||""})}, 20000);
    if (!j.ok){ toast(j.error||"خطا", true); return linkMenu(); }
    E.id = j.eitaa_id; E.token = j.token || null; E.linked = !!j.linked; E.admin = !!j.is_admin; E.game = j.game;
    if (j.welcome) localBot(j.welcome);
    try{ if (E.token) localStorage.setItem("web_tok", E.token); else localStorage.removeItem("web_tok"); }catch(e){}
    if (j.need_verify){ sub("ورود تأییدنشده"); localBot("هویت تو تأیید نشد. برنامک را از داخل ایتا باز کن، یا با کد اتصال بله وارد شو."); return linkMenu(); }
    if (j.linked && j.game && j.game.name && j.game.name !== "temp") afterLinked();
    else if (j.linked){ E.await = "name"; localBot("📝 نام بازی را بنویس (۳ تا ۱۰ حرف)."); }
    else { sub("نیاز به شروع"); linkMenu(); }
  }catch(e){
    sub("تاخیر سرور");
    localBot("سرور جواب نداد؛ چند ثانیه بعد دوباره تلاش کن.", K([[["🔄 تلاش مجدد","l_retry","primary"]]]));
  }
}
function boot(){
  sub("در حال شناسایی...");
  var tries = 0;
  (function tick(){
    tries++; var r = readUser();
    if (r && r.user && r.user.id){ return session(r.user, r.init); }
    if (tries < 20) return setTimeout(tick, 150);
    sub("حالت دستی"); linkMenu();
  })();
}

// ---------- گروه وب ----------
var GREACT = ["👍","❤️","😂","😮","😢","🙏","🔥","👏","🎉","🤔","💯","👎"];
var grpEditId = null;
function copyText(t){
  try{ navigator.clipboard.writeText(t); }catch(e){ var a = document.createElement("textarea"); a.value = t; document.body.appendChild(a); a.select(); try{ document.execCommand("copy"); }catch(_){} a.remove(); }
  toast("کپی شد");
}
function ask(t){ try{ return confirm(t); }catch(e){ return true; } }
function openDm(eid){
  var u = "et://openmessage?user_id=" + encodeURIComponent(eid);
  try{ window.location.href = u; }catch(e){ try{ window.open(u, "_self"); }catch(_){} }
}
function closeSheet(){ document.getElementById("sheet").className = "sheet"; }
setTimeout(function(){
  try{
    var w = window.Eitaa && window.Eitaa.WebApp, sh = document.getElementById("sheet");
    if (!w || !w.BackButton || !sh) return;
    w.BackButton.onClick(closeSheet);
    var sync = function(){ try{ if (sh.classList.contains("on")) w.BackButton.show(); else w.BackButton.hide(); }catch(e){} };
    new MutationObserver(sync).observe(sh, {attributes:true, attributeFilter:["class"]});
    sync();
  }catch(e){}
}, 0);
function quoteEl(icon, name, text){
  var q = document.createElement("div"); q.className = "rq";
  var bx = document.createElement("div"); bx.className = "rb";
  var h = document.createElement("div"); h.className = "rh";
  var av = document.createElement("span"); av.className = "av"; av.textContent = (String(name||"?").replace(/^(پاسخ به|ویرایش) ?/, "").trim().charAt(0) || "؟"); h.appendChild(av);
  var n = document.createElement("span"); n.className = "rn"; n.textContent = (icon ? icon + " " : "") + (name || ""); h.appendChild(n);
  bx.appendChild(h);
  var t = document.createElement("span"); t.className = "rt"; t.textContent = (text || "").replace(/\s+/g, " ").slice(0, 80); bx.appendChild(t);
  q.appendChild(bx); return q;
}
function setBar(txt){
  var b = document.getElementById("grpBar");
  if (!txt){ b.style.display = "none"; b.innerHTML = ""; return; }
  b.style.display = "flex"; b.innerHTML = "";
  if (typeof txt === "object") b.appendChild(quoteEl(txt.ic, txt.name, txt.text));
  else { var s = document.createElement("span"); s.textContent = txt; b.appendChild(s); }
  var x = document.createElement("span"); x.textContent = "✖"; x.style.cursor = "pointer"; x.onclick = clearCompose; b.appendChild(x);
}
function clearCompose(){ grpReplyTo = null; grpEditId = null; document.getElementById("grpInp").value = ""; document.getElementById("grpInp").placeholder = "پیام یا دستور (مثلاً: موجودی)..."; setBar(""); }
function setReply(m){ grpEditId = null; grpReplyTo = m.id; setBar({ic:"«", name:(m.name||""), text:(m.text||"")}); document.getElementById("grpInp").focus(); }
function startEdit(m){ grpReplyTo = null; grpEditId = m.id; document.getElementById("grpInp").value = m.text||""; setBar({ic:"✏️", name:"ویرایش پیام", text:(m.text||"")}); document.getElementById("grpInp").focus(); }
async function pickTarget(m){
  if (!E.id) return toast("اول وارد شو");
  try{
    var j = await post("/api/web/pick", {mid:m.id});
    closeGroup(); handleResult(j);
  }catch(e){ toast("خطای شبکه", true); }
}
async function gAct(action, mid, extra){
  if (!E.id) return toast("اول وارد شو");
  try{
    var body = Object.assign({action:action, mid:mid}, extra||{});
    var j = await post("/api/web/chat/action", body);
    if (!j.ok) toast(j.error||"خطا", true); else if (j.message) toast(j.message);
  }catch(e){ toast("خطای شبکه", true); }
  loadGroup(false);
}
function openSheet(m, own){
  var s = document.getElementById("sheet"); s.innerHTML = "";
  var bar = document.createElement("div"); bar.className = "rbar";
  GREACT.forEach(function(e){ var b = document.createElement("span"); b.textContent = e; b.onclick = function(){ closeSheet(); gAct("react", m.id, {emoji:e}); }; bar.appendChild(b); });
  s.appendChild(bar);
  var items = [["↩️ پاسخ", function(){ setReply(m); }], ["📋 کپی", function(){ copyText(m.text||""); }]];
  if (own){
    items.splice(1, 0, ["✏️ ویرایش", function(){ startEdit(m); }]);
    items.push(["🗑 حذف", function(){ if (ask("این پیام حذف شود؟")) gAct("delete", m.id); }, "danger"]);
  } else {
    if (!m.bot && m.eid) items.push(["💬 رفتن به پیوی", function(){ openDm(m.eid); }]);
    if (!m.bot && m.lnk) items.push(["🎯 انتخاب به‌عنوان هدف (انتقال/هک/ناشناس/بمب)", function(){ pickTarget(m); }]);
    if (!m.bot) items.push(["⚠️ گزارش", function(){ if (ask("این پیام گزارش شود؟")) gAct("report", m.id); }, "danger"]);
    if (E.admin) items.push(["🗑 حذف (ادمین)", function(){ gAct("delete", m.id); }, "danger"]);
  }
  items.forEach(function(it){
    var b = document.createElement("button"); b.type = "button"; b.className = "act" + (it[2] ? " " + it[2] : ""); b.textContent = it[0];
    b.onclick = function(){ closeSheet(); it[1](); }; s.appendChild(b);
  });
  var c = document.createElement("button"); c.type = "button"; c.className = "act cancel"; c.textContent = "بستن"; c.onclick = closeSheet; s.appendChild(c);
  s.className = "sheet on";
  s.onclick = function(ev){ if (ev.target === s) closeSheet(); };
}
function gRender(m){
  var d = gels[m.id];
  if (!d){ d = document.createElement("div"); gels[m.id] = d; document.getElementById("grpList").appendChild(d); }
  var own = !m.bot && E.id && Number(m.eid) === Number(E.id);
  d.className = "gmsg" + (m.bot ? " bot" : "") + (own ? " own" : "");
  d.innerHTML = "";
  d.setAttribute("data-n", m.name||""); d.setAttribute("data-t", m.text||"");
  if (m.reply_to){
    var srcEl = gels[m.reply_to];
    var rq = quoteEl("«", srcEl ? (srcEl.getAttribute("data-n")||"") : "پیام", srcEl ? (srcEl.getAttribute("data-t")||"") : "پیام قبلی");
    rq.onclick = function(ev){ ev.stopPropagation(); var t = gels[m.reply_to]; if (t){ t.scrollIntoView({block:"center", behavior:"smooth"}); t.classList.add("flash"); setTimeout(function(){ t.classList.remove("flash"); }, 1300); } };
    d.appendChild(rq);
  }
  var n = document.createElement("div"); n.className = "gn"; n.textContent = m.name||"?";
  if (!m.bot && !own && m.eid){ n.className += " lnk"; n.onclick = function(ev){ ev.stopPropagation(); openDm(m.eid); }; }
  d.appendChild(n);
  var b = document.createElement("div"); b.innerHTML = md(m.text||""); b.style.whiteSpace = "pre-wrap";
  if (m.edited){ var ed = document.createElement("span"); ed.className = "edt"; ed.textContent = "ویرایش‌شده"; b.appendChild(ed); }
  d.appendChild(b);
  var k = kbHtml(m.kb, function(data, btn){ gPress(data, m.id, btn); }); if (k) d.appendChild(k);
  var rx = m.rx || {}; var keys = Object.keys(rx);
  if (keys.length){
    var rs = document.createElement("div"); rs.className = "rxs";
    keys.forEach(function(e){
      var c = document.createElement("span"); c.className = "rx" + (rx[e].indexOf(Number(E.id)) >= 0 ? " mine" : "");
      c.textContent = e + " " + rx[e].length; c.onclick = function(ev){ ev.stopPropagation(); gAct("react", m.id, {emoji:e}); }; rs.appendChild(c);
    });
    d.appendChild(rs);
  }
  bindCopy(d);
  d.onclick = function(ev){ if (ev.target.closest(".kb") || ev.target.closest(".rxs") || ev.target.closest(".gn.lnk")) return; openSheet(m, own); };
}
async function loadGroup(full){
  if (full){ grpRev = 0; gels = {}; document.getElementById("grpList").innerHTML = ""; }
  try{
    var r = await fetchJson("/api/web/chat?since="+grpRev);
    if (!r.ok) return;
    var list = document.getElementById("grpList"); var near = list.scrollHeight - list.scrollTop - list.clientHeight < 120;
    (r.deleted||[]).forEach(function(id){ if (gels[id]){ gels[id].remove(); delete gels[id]; } });
    (r.messages||[]).forEach(gRender);
    grpRev = r.rev || grpRev;
    if (full || near) list.scrollTop = list.scrollHeight;
    var ch = document.getElementById("chips");
    if (!ch.children.length && r.commands){ r.commands.forEach(function(c){ var s = document.createElement("span"); s.textContent = c; s.onclick = function(){ document.getElementById("grpInp").value = c; document.getElementById("grpInp").focus(); }; ch.appendChild(s); }); }
  }catch(e){}
}
async function gPress(data, mid, btn){
  if (!E.id){ return toast("اول وارد شو"); }
  if (btn) btn.disabled = true;
  try{ var j = await post("/api/web/chat/cb", {data:data, mid:mid}); if (j.game){ E.game=j.game; refreshStats(); } if (j.alert && j.alert.text) toast(j.alert.text, j.alert.alert); if (j.error) toast(j.error, true); }catch(e){ toast("خطای شبکه", true); }
  if (btn) btn.disabled = false;
  loadGroup(false);
}
async function sendGroup(){
  if (!E.id){ return toast("اول وارد شو"); }
  var el = document.getElementById("grpInp"); var t = (el.value||"").trim(); if (!t) return;
  if (grpEditId){
    var id = grpEditId; clearCompose(); await gAct("edit", id, {text:t}); return;
  }
  var rt = grpReplyTo; clearCompose();
  try{
    var j = await post("/api/web/chat", {text:t, reply_to:rt}, 20000);
    if (!j.ok) toast(j.error||"خطا", true);
    else if (j.message){
      gRender(j.message);
      var lst = document.getElementById("grpList"); lst.scrollTop = lst.scrollHeight;
    }
  }catch(e){ toast("خطای گروه", true); }
  loadGroup(false);
  setTimeout(function(){ loadGroup(false); }, 700);
  setTimeout(function(){ loadGroup(false); refreshMe(); }, 1800);
}
async function refreshMe(){
  if (!E.id) return;
  try{
    var j = await fetchJson("/api/me?eitaa_id=" + encodeURIComponent(E.id));
    if (j && j.ok && j.game){ E.game = j.game; refreshStats(); }
  }catch(e){}
}
function openGroup(){ document.getElementById("groupPanel").className = "group-panel on"; loadGroup(true); clearInterval(grpTimer); grpTimer = setInterval(function(){ loadGroup(false); }, 2500); }
function closeGroup(){ closeSheet(); clearCompose(); document.getElementById("groupPanel").className = "group-panel"; clearInterval(grpTimer); }

document.getElementById("kbBtn").onclick = toggleRkb;
document.getElementById("bellBtn").onclick = openNotifs;
(function(){
  var w = document.getElementById("adwrap");
  function s(){ document.documentElement.style.setProperty("--adh", (w.offsetHeight || 0) + "px"); }
  try{ new ResizeObserver(s).observe(w); }catch(e){ setInterval(s, 1500); }
  s();
})();
document.getElementById("sendBtn").onclick = sendText;
document.getElementById("inp").addEventListener("keydown", function(ev){ if (ev.key==="Enter") sendText(); });
document.getElementById("grpBtn").onclick = openGroup;
document.getElementById("grpBack").onclick = closeGroup;
document.getElementById("grpSend").onclick = sendGroup;
document.getElementById("grpInp").addEventListener("keydown", function(ev){ if (ev.key==="Enter") sendGroup(); });
document.getElementById("menuBtn").onclick = function(){ sendTextCmd("/start"); };
try{ boot(); }catch(e){ sub("خطا"); linkMenu(); }
})();
</script>
<script src="https://myadino.ir/widget/adly-widget.js"></script>
<script>
  try {
    AdlyWidget.init({
      apiKey: '368887fa2bb9c9f9e12743c90496e6a5',
      containerId: 'adly-container',
      barnamk: 'life_simulator_app',
      appRef: 193
    });
  } catch (e) { console.log("adly:", e); }
</script>
<script>
(function(){
  function has(){ var c = document.getElementById("adly-container"); return !!(c && (c.children.length || c.textContent.trim().length)); }
  function boot(){
    try{
      if (window.AdlyWidget){
        AdlyWidget.init({ apiKey: '368887fa2bb9c9f9e12743c90496e6a5', containerId: 'adly-container', barnamk: 'life_simulator_app', appRef: 193 });
        return true;
      }
    }catch(e){ console.log("adly retry:", e); }
    return false;
  }
  window.addEventListener("load", function(){
    setTimeout(function(){
      if (has()) return;
      if (window.AdlyWidget){
        boot();
        setTimeout(function(){ if (!has()) console.log("adly: init اجرا شد ولی کادر خالی است (apiKey/appRef/دامنه‌ی ثبت‌شده را بررسی کن)"); }, 4000);
        return;
      }
      var s = document.createElement("script"); s.src = "https://myadino.ir/widget/adly-widget.js";
      s.onload = function(){ boot(); };
      s.onerror = function(){ console.log("adly: اسکریپت تبلیغ بارگذاری نشد (شبکه/فیلتر)"); };
      document.body.appendChild(s);
    }, 8000);
  });
})();
</script>
</body>
</html>
"""

async def eitaa_index(req):
    r = web.Response(text=EITAA_WEB_HTML.replace("__BOT_LINK__", BOT_WEB_LINK),
                     content_type="text/html", charset="utf-8")
    try: r.enable_compression()
    except Exception: pass
    return r

# ==================== main ====================

async def _ping_keepalive_once(url="https://star-7gz7.onrender.com"):
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                print(f"[keepalive] {url} -> {resp.status}")
                return True
    except Exception as e:
        try:
            import urllib.request
            urllib.request.urlopen(url, timeout=20).read(64)
            print(f"[keepalive] {url} -> urllib ok")
            return True
        except Exception as e2:
            print(f"[keepalive] fail: {type(e2).__name__}: {e2}")
            return False

async def external_keepalive_loop():
    """همان اول ران و بعد هر ۱۳ دقیقه به سرویس جانبی درخواست می‌زند."""
    url = "https://star-7gz7.onrender.com"
    # فوری بعد از استارت
    try:
        await _ping_keepalive_once(url)
    except Exception as e:
        print(f"external_keepalive_loop first: {e}")
    while True:
        try:
            await asyncio.sleep(13 * 60)
            await _ping_keepalive_once(url)
        except Exception as e:
            print(f"external_keepalive_loop: {e}")
            await asyncio.sleep(60)

def _loop_exception_handler(loop, context):
    exc = context.get("exception")
    print(f"[LOOP ERROR] {context.get('message')} :: {type(exc).__name__ if exc else ''}: {exc}")
    benign = (ConnectionError, asyncio.TimeoutError, TimeoutError, asyncio.CancelledError, aiohttp.ClientError)
    if exc is not None and not isinstance(exc, benign):
        try:
            _safe_bg(emergency_backup_to_admin(f"خطای کنترل‌نشده: {type(exc).__name__}: {str(exc)[:80]}"))
        except Exception:
            pass

async def main():
    global BOT_ID, RESERVE_BOTS
    try:
        asyncio.get_running_loop().set_exception_handler(_loop_exception_handler)
    except Exception as e:
        print(f"loop exception handler: {e}")
    await init_db()
    try:
        await ensure_feature_tables()
        await load_settings()
    except Exception as e:
        print(f"ensure_feature_tables: {type(e).__name__}: {e}")
    await web_chat_load_db()
    _web_build_routes()
    # keep-alive فوری (قبل از sleep حلقه)
    try:
        _track_task(asyncio.create_task(_ping_keepalive_once()), "keepalive-once")
    except Exception as e:
        print(f"startup keepalive: {e}")
    try:
        me = await bot.get_me(); BOT_ID = me.id
        print(f"[BOT] {BOT_ID} @{getattr(me, 'username', '?')}")
    except Exception as e: print(f"[BOT] {e}")

    for i, tok in enumerate(RESERVE_TOKENS, start=1):
        try:
            r_bot, r_dp = build_reserve_bot(tok, i)
            RESERVE_BOTS.append({"index": i, "bot": r_bot, "dp": r_dp})
            try:
                rme = await r_bot.get_me()
                print(f"[RESERVE {i}] {rme.id} @{getattr(rme, 'username', '?')}")
            except Exception as e:
                print(f"[RESERVE {i}] get_me failed: {type(e).__name__}: {e}")
        except Exception as e:
            print(f"[RESERVE {i}] build failed: {type(e).__name__}: {e}")

    for t in [market_hourly_loop(), market_daily_loop(), rent_check_loop(), invite_check_loop(),
              daily_leaderboard_reward(), inactivity_reminder_loop(), weather_loop(), missions_reset_loop(),
              boss_event_loop(), weekly_challenge_loop(), spam_cleanup_loop(), bounty_cleanup_loop(),
              wanted_decay_loop(), heist_cleanup_loop(), game_cleanup_loop(), auction_loop(), business_shop_income_tax_loop(),
              pet_notification_loop(), stock_market_loop(), wealth_tax_loop(), property_tax_loop(), bankruptcy_loop(), random_event_loop(),
              backup_and_health_loop(), external_keepalive_loop(), web_chat_persist_loop(), db_backup_loop(), web_chat_archive_loop(), membership_watch_loop(), invite_return_loop(), global_bomb_loop()]:
        _track_task(asyncio.create_task(t), getattr(t, "__qualname__", "loop"))


    app = web.Application(middlewares=[cors_middleware])
    app.router.add_post("/webhook", handle_webhook)
    if WEBHOOK_SECRET:
        app.router.add_post(webhook_path(), handle_webhook)
    app.router.add_get("/set_webhook", set_webhook_handler)
    app.router.add_get("/set_reserve_webhooks", set_reserve_webhooks_handler)
    # وب / ایتا
    app.router.add_get("/", eitaa_index)
    app.router.add_get("/eitaa", eitaa_index)
    app.router.add_post("/api/eitaa/session", api_eitaa_session)
    app.router.add_post("/api/link", api_link_account)
    app.router.add_post("/api/link/choose", api_link_choose)
    app.router.add_post("/api/unlink", api_unlink)
    app.router.add_post("/api/eitaa/create", api_create_local_account)
    app.router.add_get("/api/me", api_me)
    app.router.add_get("/api/market", api_market)
    app.router.add_get("/api/buy_coins", api_buy_coins_info)
    app.router.add_post("/api/buy_coins", api_buy_coins_info)
    app.router.add_get("/api/leaderboard", api_leaderboard)
    app.router.add_post("/api/game/action", api_game_action)
    app.router.add_get("/api/web/chat", api_web_chat_list)
    app.router.add_post("/api/web/chat", api_web_chat_send)
    app.router.add_post("/api/web/chat/cb", api_web_chat_cb)
    app.router.add_post("/api/web/chat/action", api_web_chat_action)
    app.router.add_post("/api/web/pick", api_web_pick)
    app.router.add_get("/api/web/notifs", api_web_notifs)
    app.router.add_post("/api/web/cb", api_web_cb)
    app.router.add_post("/api/web/text", api_web_text)
    app.router.add_route("OPTIONS", "/api/{tail:.*}", lambda r: web.Response(status=204))

    def make_handler(bot_obj, dp_obj, idx):
        async def handler(request):
            try:
                data = await request.json()
                update = Update.model_validate(data)
                await dp_obj.feed_update(bot_obj, update)
                return web.Response(text="OK")
            except Exception as e:
                print(f"reserve webhook[{idx}]: {type(e).__name__}: {e}")
                return web.Response(text="OK")
        return handler

    for entry in RESERVE_BOTS:
        path = f"/webhook/r{entry['index']}"
        app.router.add_post(path, make_handler(entry["bot"], entry["dp"], entry["index"]))
        print(f"[RESERVE ROUTE] {path}")

    app.router.add_route("GET", "/health", health)
    app.router.add_route("HEAD", "/health", health)

    runner = web.AppRunner(app); await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 10000)))
    await site.start()
    print("Server on port", os.environ.get("PORT", 10000))
    stop = asyncio.Event()
    try:
        import signal
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    except Exception as e:
        print(f"signal handlers: {e}")
    await stop.wait()
    # خاموشی (دیپلوی/ری‌استارت): آخرین پیام‌های گروه و بکاپ بازی ذخیره شود
    await web_chat_flush()
    if (os.environ.get("BACKUP_ON_SHUTDOWN", "1").strip().lower() not in ("0", "false", "no", "off")):
        try:
            await asyncio.wait_for(emergency_backup_to_admin("سرور در حال خاموش/ری‌استارت شدن (SIGTERM)", force=True), 22)
        except Exception as e:
            print(f"shutdown admin backup: {type(e).__name__}: {e}")
    try: await save_backup_to_db("shutdown")
    except Exception as e: print(f"shutdown backup: {e}")

if __name__ == "__main__":
    asyncio.run(main())
