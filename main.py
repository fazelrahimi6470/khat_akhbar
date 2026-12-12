#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Botino (باتینو) - ربات‌ساز پیام‌رسان بله
تمام منطق برنامه در همین فایل است. اجرا: python main.py
"""
from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import random
import re
import signal
import sys
import time
import traceback
from collections import deque
from datetime import datetime, timedelta, timezone

import aiohttp
import asyncpg
from aiohttp import web
from cryptography.fernet import Fernet

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("botino")

# ───────────────────────── تنظیمات ─────────────────────────
BUILDER_TOKEN = os.getenv("BUILDER_BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "1369192211"))
BUILDER_USERNAME = os.getenv("BUILDER_USERNAME", "Botino_roBot").lstrip("@")
SALES_CONTACT = os.getenv("SALES_CONTACT", "fazelrahimii").lstrip("@")
API_BASE = os.getenv("BALE_API_BASE", "https://tapi.bale.ai").rstrip("/")
PORT = int(os.getenv("PORT", "8080"))
BACKUP_HOURS = float(os.getenv("BACKUP_INTERVAL_HOURS", "24"))
BROADCAST_DELAY = float(os.getenv("BROADCAST_DELAY", "0.1"))
MIN_CALL_INTERVAL = float(os.getenv("MIN_CALL_INTERVAL", "0.05"))
LOCK_BASE = 7_400_000

FREE_MAIN_BUTTONS = 5
FREE_SUBMENUS = 2
FREE_SUB_BUTTONS = 5
FREE_VARIABLES = 3
FREE_BROADCAST = 50
PREMIUM_BROADCAST = 20000
FREE_OPEN_TICKETS = 2
PREMIUM_DEFAULT_BOTS = 10

WELCOME = ("🎉 به ربات خوش آمدید!\n\n"
           "این ربات با ربات‌ساز باتینو (Botino) ساخته شده است.\n\n"
           "🤖 سازنده: @Botino_roBot\n\n"
           "🔹 آیدی این ربات: @BOT_USERNAME")

_DIG = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def now():
    return datetime.now(timezone.utc)


def tehran_today():
    return (now() + timedelta(hours=3, minutes=30)).date()


def fmt_dt(d):
    return (d + timedelta(hours=3, minutes=30)).strftime("%Y-%m-%d %H:%M") if d else "—"


def is_premium(u):
    return bool(u and u["plan_until"] and u["plan_until"] > now())


def bot_limit(u):
    return int(u["bot_limit"] or PREMIUM_DEFAULT_BOTS) if is_premium(u) else 1


def kb(rows):
    return {"inline_keyboard": rows}


def B(text, data):
    return {"text": text, "callback_data": data}


def U(text, url):
    return {"text": text, "url": url}


def pairs(btns, n=2):
    return [btns[i:i + n] for i in range(0, len(btns), n)]


class Ctx(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


# ───────────────────────── رمزنگاری ─────────────────────────
def _make_fernet():
    key = os.getenv("ENCRYPTION_KEY", "")
    if not key:
        raise RuntimeError("ENCRYPTION_KEY تنظیم نشده است")
    try:
        Fernet(key.encode())
        k = key.encode()
    except Exception:
        k = base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest())
    return Fernet(k)


FERNET = None


def enc(s: str) -> str:
    return FERNET.encrypt(s.encode()).decode()


def dec(s: str) -> str:
    return FERNET.decrypt(s.encode()).decode()


# ───────────────────────── کلاینت API بله ─────────────────────────
class BaleError(Exception):
    def __init__(self, code, desc, retry_after=None):
        super().__init__(f"{code}: {desc}")
        self.code, self.desc, self.retry_after = code, desc, retry_after


class BaleAPI:
    def __init__(self):
        self.session = None
        self._th = {}

    async def _throttle(self, token):
        st = self._th.setdefault(token, [asyncio.Lock(), 0.0])
        async with st[0]:
            wait = st[1] + MIN_CALL_INTERVAL - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            st[1] = time.monotonic()

    async def call(self, token, method, payload=None, files=None, timeout=35, retries=3):
        url = f"{API_BASE}/bot{token}/{method}"
        for attempt in range(retries):
            await self._throttle(token)
            try:
                if files:
                    form = aiohttp.FormData()
                    for k, v in (payload or {}).items():
                        form.add_field(k, v if isinstance(v, str) else json.dumps(v))
                    for name, (fname, content) in files.items():
                        form.add_field(name, content, filename=fname)
                    kw = {"data": form}
                else:
                    kw = {"json": payload or {}}
                async with self.session.post(url, timeout=aiohttp.ClientTimeout(total=timeout), **kw) as r:
                    status = r.status
                    try:
                        data = await r.json(content_type=None)
                    except Exception:
                        data = {"ok": False, "error_code": status, "description": (await r.text())[:200]}
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                if attempt == retries - 1:
                    raise BaleError(0, f"network: {e!r}")
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            if data.get("ok"):
                return data.get("result")
            code = data.get("error_code", status)
            ra = (data.get("parameters") or {}).get("retry_after")
            if code == 429 and attempt < retries - 1:
                await asyncio.sleep(min(float(ra or 2), 30))
                continue
            raise BaleError(code, data.get("description", ""), ra)

    async def safe(self, token, method, payload=None, **kw):
        try:
            return await self.call(token, method, payload, **kw)
        except BaleError:
            return None

    async def send(self, token, chat_id, text, rows=None):
        p = {"chat_id": chat_id, "text": (text or "—")[:4000]}
        if rows:
            p["reply_markup"] = kb(rows)
        return await self.call(token, "sendMessage", p)

    async def safe_send(self, token, chat_id, text, rows=None):
        try:
            return await self.send(token, chat_id, text, rows)
        except BaleError as e:
            log.warning("send failed %s", e)
            return None


API = BaleAPI()

# ───────────────────────── دیتابیس ─────────────────────────
DB = None
LOCKCONN = None
TABLE_PREFIX = re.sub(r"[^A-Za-z0-9_]", "", os.getenv("DB_PREFIX", "botino_")) or "botino_"
_ALL_TABLES = ["users", "purchase_requests", "bots", "menu_items", "bot_commands", "bot_variables", "child_users",
               "transactions", "tickets", "ticket_messages", "notes", "user_state", "broadcasts", "broadcast_log",
               "daily_stats", "error_log", "backups"]
_TBL_RE = re.compile(r"\b(" + "|".join(_ALL_TABLES) + r")\b")


def sq(sql):
    """نام جدول‌ها را با پیشوند اختصاصی باتینو جایگزین می‌کند تا با جدول‌های پروژه‌های دیگر در همان دیتابیس قاطی نشود."""
    return _TBL_RE.sub(lambda m: TABLE_PREFIX + m.group(1), sql)


class _Conn:
    def __init__(self, c):
        self.c = c

    async def fetch(self, q, *a):
        return await self.c.fetch(sq(q), *a)

    async def fetchrow(self, q, *a):
        return await self.c.fetchrow(sq(q), *a)

    async def fetchval(self, q, *a):
        return await self.c.fetchval(sq(q), *a)

    async def execute(self, q, *a):
        return await self.c.execute(sq(q), *a)

    async def executemany(self, q, args):
        return await self.c.executemany(sq(q), args)

    def transaction(self):
        return self.c.transaction()


class _Acquire:
    def __init__(self, pool):
        self.pool, self.raw = pool, None

    async def __aenter__(self):
        self.raw = await self.pool.acquire()
        return _Conn(self.raw)

    async def __aexit__(self, *exc):
        await self.pool.release(self.raw)


class _Pool(_Conn):
    def __init__(self, pool):
        self.c = pool
        self.pool = pool

    def acquire(self):
        return _Acquire(self.pool)

    async def close(self):
        await self.pool.close()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
 user_id BIGINT PRIMARY KEY, first_name TEXT DEFAULT '', username TEXT DEFAULT '',
 banned BOOLEAN DEFAULT FALSE, coins BIGINT DEFAULT 0,
 plan_until TIMESTAMPTZ, bot_limit INT DEFAULT 1, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS purchase_requests(
 id SERIAL PRIMARY KEY, user_id BIGINT, status TEXT DEFAULT 'pending', created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS bots(
 id SERIAL PRIMARY KEY, owner_id BIGINT NOT NULL, token_enc TEXT NOT NULL,
 bot_id BIGINT UNIQUE NOT NULL, name TEXT, username TEXT,
 active BOOLEAN DEFAULT FALSE, status TEXT DEFAULT 'stopped', last_ok TIMESTAMPTZ, last_error TEXT,
 start_text TEXT DEFAULT 'سلام {first_name}! به ربات من خوش آمدید.',
 daily_reward INT DEFAULT 10, referral_reward INT DEFAULT 20,
 template TEXT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS menu_items(
 id SERIAL PRIMARY KEY, bot_pk INT REFERENCES bots(id) ON DELETE CASCADE,
 parent_id INT REFERENCES menu_items(id) ON DELETE CASCADE,
 label TEXT, kind TEXT DEFAULT 'text', response TEXT DEFAULT '', pos INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS bot_commands(
 bot_pk INT REFERENCES bots(id) ON DELETE CASCADE, command TEXT, response TEXT,
 PRIMARY KEY(bot_pk, command));
CREATE TABLE IF NOT EXISTS bot_variables(
 bot_pk INT REFERENCES bots(id) ON DELETE CASCADE, name TEXT, value TEXT,
 PRIMARY KEY(bot_pk, name));
CREATE TABLE IF NOT EXISTS child_users(
 bot_pk INT REFERENCES bots(id) ON DELETE CASCADE, user_id BIGINT,
 first_name TEXT DEFAULT '', username TEXT DEFAULT '', banned BOOLEAN DEFAULT FALSE,
 coins BIGINT DEFAULT 0, score INT DEFAULT 0, referral_count INT DEFAULT 0, referred_by BIGINT,
 welcomed BOOLEAN DEFAULT FALSE, unreachable BOOLEAN DEFAULT FALSE, streak INT DEFAULT 0,
 last_daily DATE, joined_at TIMESTAMPTZ DEFAULT now(), last_seen TIMESTAMPTZ DEFAULT now(),
 PRIMARY KEY(bot_pk, user_id));
CREATE TABLE IF NOT EXISTS transactions(
 id BIGSERIAL PRIMARY KEY, bot_pk INT, from_id BIGINT, to_id BIGINT, amount BIGINT, kind TEXT,
 created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS tickets(
 id SERIAL PRIMARY KEY, bot_pk INT NOT NULL DEFAULT 0, user_id BIGINT, subject TEXT,
 status TEXT DEFAULT 'open', priority TEXT DEFAULT 'normal',
 created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS ticket_messages(
 id BIGSERIAL PRIMARY KEY, ticket_id INT REFERENCES tickets(id) ON DELETE CASCADE,
 sender TEXT, text TEXT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS notes(
 id SERIAL PRIMARY KEY, bot_pk INT, user_id BIGINT, text TEXT, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS user_state(
 scope INT, user_id BIGINT, state TEXT, data JSONB DEFAULT '{}'::jsonb, PRIMARY KEY(scope, user_id));
CREATE TABLE IF NOT EXISTS broadcasts(
 id SERIAL PRIMARY KEY, scope INT, owner_id BIGINT, text TEXT, text_hash TEXT,
 status TEXT DEFAULT 'running', total INT DEFAULT 0, sent INT DEFAULT 0, failed INT DEFAULT 0,
 skipped INT DEFAULT 0, created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS broadcast_log(
 bc_id INT, bot_pk INT, user_id BIGINT, ok BOOLEAN, text_hash TEXT, created_at TIMESTAMPTZ DEFAULT now(),
 PRIMARY KEY(bc_id, bot_pk, user_id));
CREATE TABLE IF NOT EXISTS daily_stats(
 bot_pk INT, day DATE, messages INT DEFAULT 0, new_users INT DEFAULT 0, PRIMARY KEY(bot_pk, day));
CREATE TABLE IF NOT EXISTS error_log(
 id BIGSERIAL PRIMARY KEY, ts TIMESTAMPTZ DEFAULT now(), source TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS backups(
 id SERIAL PRIMARY KEY, created_at TIMESTAMPTZ DEFAULT now(), size INT, data TEXT);
"""

BACKUP_TABLES = ["users", "purchase_requests", "bots", "menu_items", "bot_commands", "bot_variables",
                 "child_users", "transactions", "tickets", "ticket_messages", "notes", "daily_stats"]
SERIAL_TABLES = ["purchase_requests", "bots", "menu_items", "transactions", "tickets",
                 "ticket_messages", "notes"]


async def _init_conn(conn):
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def log_error(source, msg):
    log.error("%s: %s", source, msg)
    try:
        await DB.execute("INSERT INTO error_log(source,message) VALUES($1,$2)", str(source)[:100], str(msg)[:3000])
    except Exception:
        pass


async def get_state(scope, uid):
    r = await DB.fetchrow("SELECT state,data FROM user_state WHERE scope=$1 AND user_id=$2", scope, uid)
    return (r["state"], r["data"] or {}) if r else (None, {})


async def set_state(scope, uid, state, data=None):
    await DB.execute("""INSERT INTO user_state(scope,user_id,state,data) VALUES($1,$2,$3,$4)
        ON CONFLICT(scope,user_id) DO UPDATE SET state=EXCLUDED.state,data=EXCLUDED.data""",
                     scope, uid, state, data or {})


async def clear_state(scope, uid):
    await DB.execute("DELETE FROM user_state WHERE scope=$1 AND user_id=$2", scope, uid)


# ───────────────────────── ماشین‌حساب امن ─────────────────────────
def _root(x, n):
    if n == 0:
        raise ValueError("n")
    if x < 0 and int(n) % 2 == 1:
        return -((-x) ** (1 / n))
    return x ** (1 / n)


_CALC_FUNCS = {"sqrt": math.sqrt, "root": _root, "abs": abs,
               "round": lambda x, n=0: round(x, int(n)),
               "mod": lambda a, b: a % b, "pct": lambda a, b: a / 100 * b}
_CALC_CONST = {"pi": math.pi, "e": math.e}


def _ev(node, depth=0):
    if depth > 30:
        raise ValueError("deep")
    if isinstance(node, ast.Expression):
        return _ev(node.body, depth + 1)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CALC_CONST:
        return _CALC_CONST[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        v = _ev(node.operand, depth + 1)
        return v if isinstance(node.op, ast.UAdd) else -v
    if isinstance(node, ast.BinOp):
        a, b, op = _ev(node.left, depth + 1), _ev(node.right, depth + 1), node.op
        if isinstance(op, ast.Add):
            return a + b
        if isinstance(op, ast.Sub):
            return a - b
        if isinstance(op, ast.Mult):
            return a * b
        if isinstance(op, ast.Div):
            return a / b
        if isinstance(op, ast.Mod):
            return a % b
        if isinstance(op, ast.Pow):
            if abs(b) > 1000:
                raise ValueError("exp")
            return float(a) ** b
        raise ValueError("op")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _CALC_FUNCS \
            and not node.keywords and len(node.args) <= 2:
        return _CALC_FUNCS[node.func.id](*[_ev(x, depth + 1) for x in node.args])
    raise ValueError("bad")


def calc(expr: str) -> str:
    e = expr.translate(_DIG).replace("×", "*").replace("÷", "/").replace("^", "**") \
        .replace("٫", ".").replace("٪", "%").replace("،", ",")
    if len(e) > 100:
        return "❌ عبارت خیلی طولانی است."
    num = r"(\d+(?:\.\d+)?)"
    e = re.sub(num + r"\s*%\s*(?:of|از)\s*" + num, r"(\1/100*\2)", e)
    e = re.sub(num + r"\s*%", r"(\1/100)", e)
    e = re.sub(r"√\s*\(", "sqrt(", e)
    e = re.sub(r"√\s*" + num, r"sqrt(\1)", e)
    try:
        v = _ev(ast.parse(e.strip(), mode="eval"))
        if isinstance(v, complex):
            raise ValueError("complex")
        if isinstance(v, float):
            if math.isnan(v) or math.isinf(v):
                raise ValueError("nan")
            s = str(int(v)) if v == int(v) and abs(v) < 1e15 else f"{v:.10g}"
        else:
            s = str(v)
        if len(s) > 60:
            s = f"{float(v):.6e}"
        return f"✅ {s}"
    except ZeroDivisionError:
        return "❌ تقسیم بر صفر ممکن نیست."
    except (ValueError, SyntaxError, OverflowError, RecursionError, TypeError):
        return "❌ عبارت نامعتبر است. مثال: 2+3*4 ، 2^10 ، sqrt(16) ، root(27,3) ، mod(10,3) ، 20% از 150"


# ───────────────────────── محتوای آزمون و قالب‌ها ─────────────────────────
QUIZ = [
    ("پایتخت ایران کدام شهر است؟", ["تهران", "اصفهان", "شیراز", "تبریز"], 0),
    ("بزرگ‌ترین سیاره منظومه شمسی کدام است؟", ["مشتری", "زحل", "زمین", "مریخ"], 0),
    ("حاصل ۷ × ۸ چند است؟", ["۵۴", "۵۶", "۶۴", "۴۹"], 1),
    ("بلندترین قله جهان کدام است؟", ["دماوند", "اورست", "کی‌تو", "مون‌بلان"], 1),
    ("فرمول شیمیایی آب کدام است؟", ["H2O", "CO2", "O2", "NaCl"], 0),
    ("یک دقیقه چند ثانیه است؟", ["۳۰", "۶۰", "۹۰", "۱۰۰"], 1),
    ("بزرگ‌ترین اقیانوس جهان کدام است؟", ["اطلس", "هند", "آرام", "منجمد شمالی"], 2),
    ("سراینده شاهنامه کیست؟", ["سعدی", "حافظ", "فردوسی", "مولوی"], 2),
    ("بر پایه تقسیم‌بندی رایج، جهان چند قاره دارد؟", ["۵", "۶", "۷", "۸"], 2),
    ("نزدیک‌ترین ستاره به زمین کدام است؟", ["شعرای یمانی", "خورشید", "پروکسیما", "آلفاقنطورس"], 1),
]

FEATURES = {
    "calc": "🧮 ماشین‌حساب", "dice": "🎲 تاس", "coin": "🪙 شیر یا خط", "guess": "🔢 حدس عدد",
    "rps": "✂️ سنگ‌کاغذقیچی (ویژه)", "slot": "🎰 اسلات (ویژه)", "quiz": "❓ آزمون",
    "quiz_top": "🏆 رتبه آزمون", "note_add": "📝 یادداشت جدید", "note_list": "📒 یادداشت‌ها",
    "note_clear": "🗑 حذف همه یادداشت‌ها", "tk_new": "🎫 تیکت جدید", "tk_list": "📋 پیگیری تیکت",
    "tk_msg": "✉️ پیام به مدیر", "wallet": "👛 کیف پول", "daily": "🎁 جایزه روزانه",
    "referral": "🔗 دعوت دوستان", "top": "🥇 برترین‌ها (سکه)", "ref_top": "👥 برترین دعوت‌کنندگان",
}
PREMIUM_FEATURES = {"rps", "slot"}


def _f(k):
    return {"label": FEATURES[k], "kind": "f:" + k}


TEMPLATES = {
    "calc": {"title": "🧮 ماشین‌حساب", "start": "سلام {first_name}! 🧮 به ماشین‌حساب خوش آمدید.",
             "items": [_f("calc"), {"label": "ℹ️ راهنما", "kind": "text",
                                    "response": "چهار عمل اصلی: + - * /\nدرصد: 20% از 150\nتوان: 2^10\nریشه: sqrt(81) یا root(27,3)"}]},
    "dice": {"title": "🎲 تاس و سرگرمی", "start": "سلام {first_name}! 🎲 بیا بازی کنیم.",
             "items": [_f("dice"), _f("coin"), _f("guess")], "premium_items": [_f("rps"), _f("slot")]},
    "quiz": {"title": "❓ آزمون و اطلاعات عمومی", "start": "سلام {first_name}! ❓ آماده آزمون هستی؟",
             "items": [_f("quiz"), _f("quiz_top"), _f("wallet")]},
    "notes": {"title": "📝 یادداشت‌برداری", "start": "سلام {first_name}! 📝 یادداشت‌هایت را اینجا نگه دار.",
              "items": [_f("note_add"), _f("note_list"), _f("note_clear")]},
    "support": {"title": "🎧 پشتیبانی", "start": "سلام {first_name}! 🎧 چطور می‌توانیم کمک کنیم؟",
                "items": [_f("tk_new"), _f("tk_list"), _f("tk_msg")]},
}

BUILTIN_VARS = {"user_id", "first_name", "username", "coins", "balance", "level", "rank", "referral_count"}
VAR_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
TK_SUBJECTS = ["عمومی", "فنی", "مالی", "سایر"]
TK_STATUS = {"open": "🟢 باز", "answered": "🔵 پاسخ داده شد", "closed": "⚫ بسته"}

POLLERS: dict = {}
START_LOCK = asyncio.Lock()
SPAM: dict = {}
BC_TASKS: dict = {}


def display_name(r):
    return r["first_name"] or (("@" + r["username"]) if r["username"] else str(r["user_id"]))


# ───────────────────────── متغیرها ─────────────────────────
async def render(text, ctx):
    if not text:
        return text or ""
    names = set(VAR_RE.findall(text))
    if not names:
        return text
    bot_pk, uid = ctx.bot["id"], ctx.uid
    cu = await DB.fetchrow("SELECT * FROM child_users WHERE bot_pk=$1 AND user_id=$2", bot_pk, uid)
    coins = cu["coins"] if cu else 0
    vals = {"user_id": uid, "first_name": (ctx.frm or {}).get("first_name") or "",
            "username": (ctx.frm or {}).get("username") or "", "coins": coins, "balance": coins,
            "level": coins // 100 + 1, "referral_count": cu["referral_count"] if cu else 0}
    if "rank" in names:
        vals["rank"] = 1 + await DB.fetchval(
            "SELECT count(*) FROM child_users WHERE bot_pk=$1 AND NOT banned AND coins>$2", bot_pk, coins)
    for r in await DB.fetch("SELECT name,value FROM bot_variables WHERE bot_pk=$1", bot_pk):
        vals.setdefault(r["name"], r["value"])
    return VAR_RE.sub(lambda m: str(vals.get(m.group(1), m.group(0))), text)


# ───────────────────────── اقتصاد ─────────────────────────
async def adjust_coins(bot_pk, uid, amount, kind, from_id=None):
    r = await DB.fetchrow("""UPDATE child_users SET coins=GREATEST(coins+$3,0) WHERE bot_pk=$1 AND user_id=$2
                             RETURNING coins""", bot_pk, uid, amount)
    if r is not None:
        await DB.execute("INSERT INTO transactions(bot_pk,from_id,to_id,amount,kind) VALUES($1,$2,$3,$4,$5)",
                         bot_pk, from_id, uid, amount, kind)
    return r["coins"] if r else None


async def do_transfer(bot_pk, a, b, amount):
    async with DB.acquire() as c:
        async with c.transaction():
            rows = await c.fetch("SELECT user_id,coins,banned FROM child_users WHERE bot_pk=$1 AND user_id=ANY($2) "
                                 "ORDER BY user_id FOR UPDATE", bot_pk, [a, b])
            m = {r["user_id"]: r for r in rows}
            if b not in m or m[b]["banned"]:
                return "❌ کاربر گیرنده در این ربات پیدا نشد."
            if m[a]["coins"] < amount:
                return "❌ موجودی کافی نیست."
            await c.execute("UPDATE child_users SET coins=coins-$3 WHERE bot_pk=$1 AND user_id=$2", bot_pk, a, amount)
            await c.execute("UPDATE child_users SET coins=coins+$3 WHERE bot_pk=$1 AND user_id=$2", bot_pk, b, amount)
            await c.execute("INSERT INTO transactions(bot_pk,from_id,to_id,amount,kind) VALUES($1,$2,$3,$4,'transfer')",
                            bot_pk, a, b, amount)
    return None


async def leaderboard(ctx, col, title, unit):
    rows = await DB.fetch(f"SELECT user_id,first_name,username,{col} AS v FROM child_users "
                          f"WHERE bot_pk=$1 AND NOT banned AND {col}>0 ORDER BY {col} DESC LIMIT 10", ctx.bot["id"])
    if not rows:
        return await c_send(ctx, f"{title}\n\nهنوز کسی در جدول نیست.")
    lines = [f"{i}. {display_name(r)} — {r['v']} {unit}" for i, r in enumerate(rows, 1)]
    await c_send(ctx, f"{title}\n\n" + "\n".join(lines))


# ───────────────────────── تیکت (مشترک بین باتینو و ربات‌ها) ─────────────────────────
async def tk_history(tid, limit=15):
    t = await DB.fetchrow("SELECT * FROM tickets WHERE id=$1", tid)
    if not t:
        return None, None
    msgs = await DB.fetch("SELECT sender,text,created_at FROM ticket_messages WHERE ticket_id=$1 "
                          "ORDER BY id DESC LIMIT $2", tid, limit)
    lines = [f"{'👤' if m['sender'] == 'user' else '🛠'} {fmt_dt(m['created_at'])}\n{m['text']}" for m in reversed(msgs)]
    head = f"🎫 تیکت #{t['id']} | {t['subject']} | {TK_STATUS.get(t['status'], t['status'])}\n\n"
    return t, (head + "\n\n".join(lines))[:3900]


async def deliver(scope, user_id, text):
    if scope == 0:
        return await API.safe_send(BUILDER_TOKEN, user_id, text)
    r = await DB.fetchval("SELECT token_enc FROM bots WHERE id=$1", scope)
    if r:
        return await API.safe_send(dec(r), user_id, text)


async def notify_staff(scope, tid, user_label, text, new):
    if scope == 0:
        target, where = ADMIN_ID, "باتینو"
    else:
        b = await DB.fetchrow("SELECT owner_id,username FROM bots WHERE id=$1", scope)
        if not b:
            return
        target, where = b["owner_id"], "ربات @" + (b["username"] or "")
    head = "🆕 تیکت جدید" if new else "💬 پیام جدید در تیکت"
    await API.safe_send(BUILDER_TOKEN, target, f"{head} #{tid} ({where})\n👤 {user_label}\n\n{text[:1500]}",
                        [[B("🎫 مشاهده و پاسخ", f"sv:{tid}")]])


async def ticket_user_ui(ctx, k, p):
    scope, uid = ctx.scope, ctx.uid
    send = ctx.send
    if k == "tn":
        limit = 3 if scope == 0 else (None if ctx.prem else FREE_OPEN_TICKETS)
        n = await DB.fetchval("SELECT count(*) FROM tickets WHERE bot_pk=$1 AND user_id=$2 AND status<>'closed'",
                              scope, uid)
        if limit and n >= limit:
            return await send(f"⚠️ حداکثر {limit} تیکت باز مجاز است. ابتدا تیکت‌های قبلی را ببندید.")
        return await send("موضوع تیکت را انتخاب کنید:", [[B(s, f"ts:{i}")] for i, s in enumerate(TK_SUBJECTS)])
    if k == "ts":
        await set_state(scope, uid, "tk_msg", {"subject": TK_SUBJECTS[int(p[0])], "tid": None})
        return await send("✍️ پیام خود را بنویسید. می‌توانید چند پیام بفرستید؛ در پایان «✅ پایان» را بزنید.",
                          [[B("✅ پایان", "tdone")]])
    if k == "tdone":
        await clear_state(scope, uid)
        return await send("✅ ثبت شد. پاسخ از همین‌جا برایتان ارسال می‌شود. پیگیری: بخش «پیگیری تیکت».")
    if k == "tl":
        rows = await DB.fetch("SELECT id,subject,status FROM tickets WHERE bot_pk=$1 AND user_id=$2 "
                              "ORDER BY id DESC LIMIT 10", scope, uid)
        if not rows:
            return await send("شما تیکتی ندارید.")
        return await send("تیکت‌های شما:", [[B(f"#{r['id']} {r['subject']} · {TK_STATUS[r['status']]}", f"tv:{r['id']}")]
                                           for r in rows])
    tid = int(p[0])
    t = await DB.fetchrow("SELECT * FROM tickets WHERE id=$1 AND bot_pk=$2 AND user_id=$3", tid, scope, uid)
    if not t:
        return await send("⚠️ تیکت پیدا نشد.")
    if k == "tv":
        _, txt = await tk_history(tid)
        rows = [[B("✍️ افزودن پیام", f"ta:{tid}")], [B("🔒 بستن", f"tc:{tid}")]] if t["status"] != "closed" \
            else [[B("🔓 بازکردن", f"to:{tid}")]]
        return await send(txt, rows)
    if k == "ta":
        if t["status"] == "closed":
            return await send("این تیکت بسته است؛ ابتدا آن را باز کنید.")
        await set_state(scope, uid, "tk_msg", {"tid": tid, "subject": t["subject"]})
        return await send("✍️ پیام خود را بفرستید:", [[B("✅ پایان", "tdone")]])
    if k in ("tc", "to"):
        await DB.execute("UPDATE tickets SET status=$2,updated_at=now() WHERE id=$1", tid, "closed" if k == "tc" else "open")
        return await send("🔒 تیکت بسته شد." if k == "tc" else "🔓 تیکت دوباره باز شد.")


async def ticket_user_state(ctx, data, text):
    scope, uid = ctx.scope, ctx.uid
    tid, new = data.get("tid"), False
    label = f"{(ctx.frm or {}).get('first_name', '')} ({uid})"
    if not tid:
        tid = await DB.fetchval("INSERT INTO tickets(bot_pk,user_id,subject) VALUES($1,$2,$3) RETURNING id",
                                scope, uid, data.get("subject", "عمومی"))
        new = True
    else:
        t = await DB.fetchrow("SELECT status FROM tickets WHERE id=$1 AND bot_pk=$2 AND user_id=$3", tid, scope, uid)
        if not t or t["status"] == "closed":
            await clear_state(scope, uid)
            return await ctx.send("⚠️ این تیکت بسته است.")
    await DB.execute("INSERT INTO ticket_messages(ticket_id,sender,text) VALUES($1,'user',$2)", tid, text[:3000])
    await DB.execute("UPDATE tickets SET status='open',updated_at=now() WHERE id=$1", tid)
    await set_state(scope, uid, "tk_msg", {"tid": tid, "subject": data.get("subject", "عمومی")})
    await notify_staff(scope, tid, label, text, new)
    await ctx.send(f"✅ پیام در تیکت #{tid} ثبت شد. پیام دیگری بفرستید یا «✅ پایان» را بزنید.",
                   [[B("✅ پایان", "tdone")]])


# ───────────────────────── منو و ویژگی‌ها در ربات‌های ساخته‌شده ─────────────────────────
async def c_send(ctx, text, rows=None):
    return await API.safe_send(ctx.token, ctx.chat, text, rows)


async def show_child_menu(ctx, parent, header=None):
    rows = await DB.fetch("SELECT id,label FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2 "
                          "ORDER BY pos,id", ctx.bot["id"], parent)
    keyboard = pairs([B(r["label"][:60], f"m:{r['id']}") for r in rows])
    if parent:
        pp = await DB.fetchval("SELECT parent_id FROM menu_items WHERE id=$1", parent)
        keyboard.append([B("🔙 بازگشت", f"m:{pp or 0}")])
    text = header or ("منوی اصلی:" if not parent else "زیرمنو:")
    if not rows and not parent:
        text = (header + "\n\n" if header else "") + "این ربات هنوز منویی ندارد."
    await c_send(ctx, text, keyboard or None)


async def child_start(ctx, cu, payload):
    bot = ctx.bot
    await clear_state(bot["id"], ctx.uid)
    if cu["inserted"] and payload.startswith("ref_"):
        await handle_referral(ctx, payload[4:])
    if not cu["welcomed"]:
        if not ctx.prem:
            await c_send(ctx, WELCOME.replace("@BOT_USERNAME", "@" + (bot["username"] or "")))
        await DB.execute("UPDATE child_users SET welcomed=TRUE WHERE bot_pk=$1 AND user_id=$2", bot["id"], ctx.uid)
    await show_child_menu(ctx, None, await render(bot["start_text"], ctx))


async def handle_referral(ctx, raw):
    try:
        inviter = int(raw)
    except ValueError:
        return
    bot, uid = ctx.bot, ctx.uid
    if inviter == uid:
        return
    ok = await DB.fetchval("SELECT 1 FROM child_users WHERE bot_pk=$1 AND user_id=$2 AND NOT banned", bot["id"], inviter)
    if not ok:
        return
    done = await DB.fetchval("UPDATE child_users SET referred_by=$3 WHERE bot_pk=$1 AND user_id=$2 AND referred_by IS NULL "
                             "RETURNING 1", bot["id"], uid, inviter)
    if not done:
        return
    await DB.execute("UPDATE child_users SET referral_count=referral_count+1 WHERE bot_pk=$1 AND user_id=$2",
                     bot["id"], inviter)
    reward = bot["referral_reward"] or 0
    if reward:
        await adjust_coins(bot["id"], inviter, reward, "referral", uid)
        if ctx.prem:  # رفرال پیشرفته: پاداش به دعوت‌شده هم می‌رسد
            await adjust_coins(bot["id"], uid, max(reward // 2, 1), "referral_bonus", inviter)
    await API.safe_send(ctx.token, inviter, f"🎉 یک نفر با لینک شما عضو شد! +{reward} سکه")


async def child_callback(ctx, data):
    p = data.split(":")
    k = p[0]
    bot, pk, uid = ctx.bot, ctx.bot["id"], ctx.uid
    if k == "m":
        iid = int(p[1])
        if iid == 0:
            return await show_child_menu(ctx, None, "منوی اصلی:")
        item = await DB.fetchrow("SELECT * FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
        if not item:
            return await c_send(ctx, "⚠️ این گزینه دیگر وجود ندارد.")
        if item["kind"] == "submenu":
            return await show_child_menu(ctx, item["id"], await render(item["response"] or item["label"], ctx))
        if item["kind"].startswith("f:"):
            return await run_feature(ctx, item["kind"][2:], None)
        return await c_send(ctx, await render(item["response"], ctx) or "—",
                            [[B("🔙 بازگشت", f"m:{item['parent_id'] or 0}")]])
    if k == "f":
        return await run_feature(ctx, p[1], p[2] if len(p) > 2 else None)
    if k == "q":
        return await quiz_answer(ctx, int(p[1]), int(p[2]))
    if k in ("tn", "ts", "tl", "tv", "ta", "tc", "to", "tdone"):
        return await ticket_user_ui(ctx, k, p[1:])
    if k == "nd":
        await DB.execute("DELETE FROM notes WHERE id=$1 AND bot_pk=$2 AND user_id=$3", int(p[1]), pk, uid)
        return await c_send(ctx, "🗑 یادداشت حذف شد.")


async def quiz_answer(ctx, qid, opt):
    pk, uid = ctx.bot["id"], ctx.uid
    st, data = await get_state(pk, uid)
    if st != "quiz" or data.get("qid") != qid:
        return await c_send(ctx, "این سؤال قبلاً پاسخ داده شده است.", [[B("❓ سؤال بعدی", "f:quiz")]])
    await clear_state(pk, uid)
    q = QUIZ[qid]
    if opt == q[2]:
        await DB.execute("UPDATE child_users SET score=score+1 WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        await adjust_coins(pk, uid, 5, "quiz")
        msg = "✅ درست بود! +۱ امتیاز و +۵ سکه"
    else:
        msg = f"❌ نادرست. پاسخ درست: {q[1][q[2]]}"
    await c_send(ctx, msg, [[B("❓ سؤال بعدی", "f:quiz"), B("🏆 رتبه‌ها", "f:quiz_top")]])


async def run_feature(ctx, feat, arg):
    bot, pk, uid = ctx.bot, ctx.bot["id"], ctx.uid
    if feat in PREMIUM_FEATURES and not ctx.prem:
        return await c_send(ctx, "💎 این بازی فقط در ربات‌های دارای پلن ویژه فعال است.")
    if feat == "calc":
        await set_state(pk, uid, "calc")
        return await c_send(ctx, "🧮 عبارت خود را بفرستید (خروج: /cancel)\nمثال: 2+3*4 ، 20% از 150 ، 2^10 ، sqrt(81) ، root(27,3)")
    if feat == "dice":
        return await c_send(ctx, f"🎲 نتیجه: {random.randint(1, 6)}", [[B("🎲 دوباره", "f:dice")]])
    if feat == "coin":
        return await c_send(ctx, random.choice(["🪙 شیر", "🪙 خط"]), [[B("🔄 دوباره", "f:coin")]])
    if feat == "guess":
        if arg is None:
            return await c_send(ctx, "🔢 عددی بین ۱ تا ۶ را انتخاب کنید:",
                                pairs([B(str(i), f"f:guess:{i}") for i in range(1, 7)], 3))
        n = random.randint(1, 6)
        if int(arg) == n:
            await adjust_coins(pk, uid, 3, "game")
            return await c_send(ctx, f"🎉 درست حدس زدی ({n})! +۳ سکه", [[B("🔄 دوباره", "f:guess")]])
        return await c_send(ctx, f"😅 عدد {n} بود.", [[B("🔄 دوباره", "f:guess")]])
    if feat == "rps":
        names = {"r": "🪨 سنگ", "p": "📄 کاغذ", "s": "✂️ قیچی"}
        if arg not in names:
            return await c_send(ctx, "انتخاب کنید:", [[B(v, f"f:rps:{k}") for k, v in names.items()]])
        bot_c = random.choice(list(names))
        win = {("r", "s"), ("p", "r"), ("s", "p")}
        if arg == bot_c:
            res = "🤝 مساوی"
        elif (arg, bot_c) in win:
            res = "🎉 بردی! +۲ سکه"
            await adjust_coins(pk, uid, 2, "game")
        else:
            res = "😅 باختی"
        return await c_send(ctx, f"تو: {names[arg]}\nربات: {names[bot_c]}\n{res}", [[B("🔄 دوباره", "f:rps")]])
    if feat == "slot":
        sy = ["🍒", "🍋", "🔔", "⭐", "7️⃣"]
        r = [random.choice(sy) for _ in range(3)]
        if len(set(r)) == 1:
            await adjust_coins(pk, uid, 20, "game")
            res = "🎉 جکپات! +۲۰ سکه"
        elif len(set(r)) == 2:
            await adjust_coins(pk, uid, 3, "game")
            res = "👍 دو تا یکی! +۳ سکه"
        else:
            res = "😅 بدشانسی"
        return await c_send(ctx, " ".join(r) + "\n" + res, [[B("🎰 دوباره", "f:slot")]])
    if feat == "quiz":
        st, d = await get_state(pk, uid)
        qid = random.choice([i for i in range(len(QUIZ)) if i != (d or {}).get("qid")])
        await set_state(pk, uid, "quiz", {"qid": qid})
        q = QUIZ[qid]
        return await c_send(ctx, "❓ " + q[0], [[B(o, f"q:{qid}:{i}")] for i, o in enumerate(q[1])])
    if feat == "quiz_top":
        return await leaderboard(ctx, "score", "🏆 رتبه‌بندی آزمون", "امتیاز")
    if feat == "top":
        return await leaderboard(ctx, "coins", "🥇 ثروتمندترین‌ها", "سکه")
    if feat == "ref_top":
        return await leaderboard(ctx, "referral_count", "👥 برترین دعوت‌کنندگان", "دعوت")
    if feat == "wallet":
        cu = await DB.fetchrow("SELECT * FROM child_users WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        rank = 1 + await DB.fetchval("SELECT count(*) FROM child_users WHERE bot_pk=$1 AND NOT banned AND coins>$2",
                                     pk, cu["coins"])
        return await c_send(ctx, f"👛 کیف پول\n\n🪙 موجودی: {cu['coins']}\n⭐ سطح: {cu['coins'] // 100 + 1}\n"
                                 f"🏅 رتبه: {rank}\n🆔 شناسه شما: {uid}",
                            [[B("🎁 جایزه روزانه", "f:daily"), B("💸 انتقال", "f:transfer")], [B("📜 تاریخچه", "f:history")]])
    if feat == "daily":
        cu = await DB.fetchrow("SELECT * FROM child_users WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        today = tehran_today()
        if cu["last_daily"] == today:
            return await c_send(ctx, "⏳ جایزه امروز را قبلاً گرفته‌اید. فردا دوباره بیایید.")
        streak = cu["streak"] + 1 if cu["last_daily"] == today - timedelta(days=1) else 1
        reward = bot["daily_reward"] or 0
        if ctx.prem:  # اقتصاد پیشرفته: پاداش پله‌ای برای روزهای پیاپی
            reward += min(streak - 1, 6) * max(reward // 5, 1)
        await DB.execute("UPDATE child_users SET streak=$3,last_daily=$4 WHERE bot_pk=$1 AND user_id=$2",
                         pk, uid, streak, today)
        bal = await adjust_coins(pk, uid, reward, "daily")
        return await c_send(ctx, f"🎁 +{reward} سکه دریافت کردید!\n🔥 روز پیاپی: {streak}\n🪙 موجودی: {bal}")
    if feat == "transfer":
        await set_state(pk, uid, "transfer")
        return await c_send(ctx, "💸 شناسه عددی گیرنده و مقدار را بفرستید.\nمثال: 123456 50\n(خروج: /cancel)")
    if feat == "history":
        n = 20 if ctx.prem else 5
        rows = await DB.fetch("SELECT * FROM transactions WHERE bot_pk=$1 AND (from_id=$2 OR to_id=$2) "
                              "ORDER BY id DESC LIMIT $3", pk, uid, n)
        if not rows:
            return await c_send(ctx, "تراکنشی ثبت نشده است.")
        lines = []
        for r in rows:
            sign = "-" if r["from_id"] == uid and r["kind"] == "transfer" else "+"
            lines.append(f"{fmt_dt(r['created_at'])} | {sign}{abs(r['amount'])} | {r['kind']}")
        return await c_send(ctx, "📜 تاریخچه تراکنش‌ها:\n" + "\n".join(lines))
    if feat == "referral":
        cu = await DB.fetchrow("SELECT referral_count FROM child_users WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        link = f"https://ble.ir/{bot['username']}?start=ref_{uid}"
        return await c_send(ctx, f"🔗 لینک دعوت اختصاصی شما:\n{link}\n\n👥 دعوت‌های موفق: {cu['referral_count']}\n"
                                 f"🎁 پاداش هر دعوت: {bot['referral_reward']} سکه",
                            [[B("👥 جدول رتبه‌بندی", "f:ref_top")]])
    if feat == "note_add":
        await set_state(pk, uid, "note_add")
        return await c_send(ctx, "📝 متن یادداشت را بفرستید (لغو: /cancel):")
    if feat == "note_list":
        rows = await DB.fetch("SELECT id,text FROM notes WHERE bot_pk=$1 AND user_id=$2 ORDER BY id DESC LIMIT 20", pk, uid)
        if not rows:
            return await c_send(ctx, "یادداشتی ندارید.")
        return await c_send(ctx, "📒 یادداشت‌های شما:\n\n" + "\n\n".join(f"#{r['id']}: {r['text'][:200]}" for r in rows),
                            pairs([B(f"🗑 #{r['id']}", f"nd:{r['id']}") for r in rows], 4))
    if feat == "note_clear":
        await DB.execute("DELETE FROM notes WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        return await c_send(ctx, "🗑 همه یادداشت‌ها حذف شدند.")
    if feat == "tk_new":
        return await ticket_user_ui(ctx, "tn", [])
    if feat == "tk_list":
        return await ticket_user_ui(ctx, "tl", [])
    if feat == "tk_msg":
        await set_state(pk, uid, "contact")
        return await c_send(ctx, "✉️ پیام خود برای مدیر را بنویسید (لغو: /cancel):")
    await c_send(ctx, "⚠️ این قابلیت پشتیبانی نمی‌شود.")


async def child_state_input(ctx, st, data, text):
    bot, pk, uid = ctx.bot, ctx.bot["id"], ctx.uid
    if st == "calc":
        return await c_send(ctx, calc(text))
    if st == "note_add":
        n = await DB.fetchval("SELECT count(*) FROM notes WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        await clear_state(pk, uid)
        if n >= (200 if ctx.prem else 20):
            return await c_send(ctx, "⚠️ به سقف تعداد یادداشت رسیده‌اید.")
        await DB.execute("INSERT INTO notes(bot_pk,user_id,text) VALUES($1,$2,$3)", pk, uid, text[:1000])
        return await c_send(ctx, "✅ یادداشت ذخیره شد.")
    if st == "contact":
        await clear_state(pk, uid)
        name = (ctx.frm or {}).get("first_name", "")
        await API.safe_send(BUILDER_TOKEN, bot["owner_id"],
                            f"📨 پیام از کاربر {name} ({uid}) در ربات @{bot['username']}:\n\n{text[:2000]}",
                            [[B("↩️ پاسخ", f"rp:{pk}:{uid}")]])
        return await c_send(ctx, "✅ پیام شما برای مدیر ارسال شد.")
    if st == "transfer":
        await clear_state(pk, uid)
        parts = text.translate(_DIG).split()
        if len(parts) != 2 or not all(x.isdigit() for x in parts):
            return await c_send(ctx, "❌ قالب نادرست. مثال: 123456 50")
        to, amt = int(parts[0]), int(parts[1])
        if to == uid or amt <= 0 or amt > 1_000_000:
            return await c_send(ctx, "❌ مقدار یا گیرنده نامعتبر است.")
        err = await do_transfer(pk, uid, to, amt)
        if err:
            return await c_send(ctx, err)
        await API.safe_send(ctx.token, to, f"💸 {amt} سکه از کاربر {uid} دریافت کردید.")
        return await c_send(ctx, f"✅ {amt} سکه منتقل شد.")
    if st == "tk_msg":
        return await ticket_user_state(ctx, data, text)
    await clear_state(pk, uid)
    await show_child_menu(ctx, None)


def spam_hit(key):
    dq = SPAM.setdefault(key, deque(maxlen=12))
    t = time.monotonic()
    dq.append(t)
    return len(dq) >= 12 and t - dq[0] < 10


async def bump_stats(bot_pk, msgs, new):
    await DB.execute("""INSERT INTO daily_stats(bot_pk,day,messages,new_users) VALUES($1,$2,$3,$4)
        ON CONFLICT(bot_pk,day) DO UPDATE SET messages=daily_stats.messages+$3,new_users=daily_stats.new_users+$4""",
                     bot_pk, tehran_today(), msgs, new)


async def child_handler(bot_pk, token, upd):
    bot = await DB.fetchrow("SELECT * FROM bots WHERE id=$1", bot_pk)
    if not bot or not bot["active"]:
        return
    owner = await DB.fetchrow("SELECT * FROM users WHERE user_id=$1", bot["owner_id"])
    if not owner or owner["banned"]:
        return
    cq, msg = upd.get("callback_query"), upd.get("message")
    text = data = None
    if cq:
        frm = cq.get("from") or {}
        m = cq.get("message") or {}
        chat_id = (m.get("chat") or {}).get("id") or frm.get("id")
        data = cq.get("data") or ""
    elif msg:
        frm = msg.get("from") or {}
        if (msg.get("chat") or {}).get("type") not in (None, "private"):
            return
        chat_id = msg["chat"]["id"]
        text = msg.get("text")
    else:
        return
    uid = frm.get("id")
    if not uid or frm.get("is_bot") or spam_hit((bot_pk, uid)):
        return
    cu = await DB.fetchrow("""INSERT INTO child_users(bot_pk,user_id,first_name,username) VALUES($1,$2,$3,$4)
        ON CONFLICT(bot_pk,user_id) DO UPDATE SET first_name=EXCLUDED.first_name,username=EXCLUDED.username,
        last_seen=now(),unreachable=FALSE RETURNING *, (xmax = 0) AS inserted""",
                           bot_pk, uid, frm.get("first_name") or "", frm.get("username") or "")
    await bump_stats(bot_pk, 1, 1 if cu["inserted"] else 0)
    if cu["banned"]:
        return
    ctx = Ctx(bot=bot, owner=owner, prem=is_premium(owner), token=token, chat=chat_id, uid=uid, frm=frm, scope=bot_pk)
    ctx.send = lambda t, rows=None: c_send(ctx, t, rows)
    if cq:
        await API.safe(token, "answerCallbackQuery", {"callback_query_id": cq.get("id")})
        return await child_callback(ctx, data)
    if text is None:
        st, _ = await get_state(bot_pk, uid)
        if st:
            await c_send(ctx, "⚠️ فقط پیام متنی پشتیبانی می‌شود.")
        return
    text = text.strip()
    if text.startswith("/"):
        parts = text.split(None, 1)
        cmd = parts[0][1:].split("@")[0].lower()
        arg = parts[1] if len(parts) > 1 else ""
        if cmd == "start":
            return await child_start(ctx, cu, arg)
        if cmd == "cancel":
            await clear_state(bot_pk, uid)
            return await show_child_menu(ctx, None, "❎ لغو شد.")
        r = await DB.fetchval("SELECT response FROM bot_commands WHERE bot_pk=$1 AND command=$2", bot_pk, cmd)
        if r is not None:
            return await c_send(ctx, await render(r, ctx))
        if cmd == "menu":
            return await show_child_menu(ctx, None)
        if cmd in ("wallet", "daily", "top", "referral"):
            return await run_feature(ctx, cmd, None)
        return await c_send(ctx, "❔ دستور نامعتبر است. /menu")
    st, sd = await get_state(bot_pk, uid)
    if st:
        return await child_state_input(ctx, st, sd, text)
    await show_child_menu(ctx, None)


# ───────────────────────── اجرای هم‌زمان ربات‌ها (Poller) ─────────────────────────
async def poll_loop(key, token, handler):
    offset, backoff = None, 1
    await API.safe(token, "deleteWebhook", {})
    while True:
        try:
            p = {"timeout": 25, "limit": 50}
            if offset is not None:
                p["offset"] = offset
            ups = await API.call(token, "getUpdates", p, timeout=45)
            backoff = 1
            if isinstance(key, int):
                await DB.execute("UPDATE bots SET status='running',last_ok=now(),last_error=NULL WHERE id=$1", key)
            for u in ups or []:
                offset = u["update_id"] + 1
                try:
                    await handler(key, token, u)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await log_error(f"handler:{key}", traceback.format_exc())
        except asyncio.CancelledError:
            raise
        except BaleError as e:
            if e.code in (401, 403, 404) and isinstance(key, int):
                await DB.execute("UPDATE bots SET active=FALSE,status='invalid_token',last_error=$2 WHERE id=$1", key, str(e)[:200])
                ow = await DB.fetchval("SELECT owner_id FROM bots WHERE id=$1", key)
                await API.safe_send(BUILDER_TOKEN, ow, f"⚠️ توکن ربات شماره {key} نامعتبر شد و ربات خاموش شد.")
                return
            if e.code in (401, 404):
                await log_error("builder", f"توکن ربات‌ساز نامعتبر است: {e}")
                return
            if isinstance(key, int):
                await DB.execute("UPDATE bots SET status='reconnecting',last_error=$2 WHERE id=$1", key, str(e)[:200])
            await log_error(f"poll:{key}", str(e))
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)
        except Exception:
            await log_error(f"poll:{key}", traceback.format_exc())
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)


async def _runner(key, token, handler, lock_id):
    try:
        await poll_loop(key, token, handler)
    finally:
        try:
            await LOCKCONN.execute("SELECT pg_advisory_unlock($1)", lock_id)
        except Exception:
            pass
        POLLERS.pop(key, None)


async def start_poller(key):
    async with START_LOCK:
        t = POLLERS.get(key)
        if t and not t.done():
            return True
        lock_id = LOCK_BASE + (0 if key == "builder" else int(key))
        if not await LOCKCONN.fetchval("SELECT pg_try_advisory_lock($1)", lock_id):
            return False
        if key == "builder":
            token, handler = BUILDER_TOKEN, builder_handler
        else:
            row = await DB.fetchrow("SELECT token_enc FROM bots WHERE id=$1", key)
            if not row:
                await LOCKCONN.execute("SELECT pg_advisory_unlock($1)", lock_id)
                return False
            token = dec(row["token_enc"])

            async def handler(k, tk, u, _pk=key):
                await child_handler(_pk, tk, u)
        POLLERS[key] = asyncio.create_task(_runner(key, token, handler, lock_id))
        return True


async def stop_poller(key):
    t = POLLERS.get(key)
    if t:
        t.cancel()
        try:
            await t
        except BaseException:
            pass
    POLLERS.pop(key, None)
    if isinstance(key, int):
        await DB.execute("UPDATE bots SET status='stopped' WHERE id=$1 AND NOT active", key)


async def ensure_pollers():
    await start_poller("builder")
    for r in await DB.fetch("SELECT b.id FROM bots b JOIN users u ON u.user_id=b.owner_id WHERE b.active AND NOT u.banned"):
        await start_poller(r["id"])


# ───────────────────────── رابط ربات‌ساز (باتینو) ─────────────────────────
def main_rows(admin):
    r = [[B("🤖 ربات‌های من", "bots"), B("➕ افزودن ربات", "add")],
         [B("💎 اشتراک", "sub"), B("👤 حساب من", "acc")],
         [B("🎫 پشتیبانی باتینو", "sup"), B("📚 راهنما", "help")]]
    if admin:
        r.append([B("🛠 پنل مدیریت", "ad")])
    return r


async def show(ctx, text, rows=None):
    mk = kb(rows) if rows else {"inline_keyboard": []}
    if ctx.mid:
        try:
            await API.call(ctx.token, "editMessageText",
                           {"chat_id": ctx.chat, "message_id": ctx.mid, "text": (text or "—")[:4000], "reply_markup": mk})
            return
        except BaleError:
            pass
    await API.safe_send(ctx.token, ctx.chat, text, rows)


async def home(ctx, note=None):
    await clear_state(0, ctx.uid)
    await show(ctx, (note + "\n\n" if note else "") +
               "🤖 به باتینو خوش آمدید!\nاینجا می‌توانید بدون کدنویسی برای پیام‌رسان بله ربات بسازید.",
               main_rows(ctx.admin))


async def ask(ctx, state, data, prompt, back="home"):
    await set_state(0, ctx.uid, state, data)
    await show(ctx, prompt + "\n\n(لغو: /cancel)", [[B("❌ لغو", back)]])


async def own_bot(ctx, pk):
    b = await DB.fetchrow("SELECT * FROM bots WHERE id=$1", pk)
    if not b or (b["owner_id"] != ctx.uid and not ctx.admin):
        await show(ctx, "⚠️ ربات پیدا نشد یا دسترسی ندارید.", [[B("🏠 خانه", "home")]])
        return None
    return b


async def owner_row(b):
    return await DB.fetchrow("SELECT * FROM users WHERE user_id=$1", b["owner_id"])


async def builder_handler(key, token, upd):
    cq, msg = upd.get("callback_query"), upd.get("message")
    text = data = mid = document = None
    if cq:
        frm = cq.get("from") or {}
        m = cq.get("message") or {}
        chat_id = (m.get("chat") or {}).get("id") or frm.get("id")
        data, mid = cq.get("data") or "", m.get("message_id")
    elif msg:
        if (msg.get("chat") or {}).get("type") not in (None, "private"):
            return
        frm, chat_id, text, document = msg.get("from") or {}, msg["chat"]["id"], msg.get("text"), msg.get("document")
    else:
        return
    uid = frm.get("id")
    if not uid or frm.get("is_bot"):
        return
    user = await DB.fetchrow("""INSERT INTO users(user_id,first_name,username) VALUES($1,$2,$3)
        ON CONFLICT(user_id) DO UPDATE SET first_name=EXCLUDED.first_name,username=EXCLUDED.username RETURNING *""",
                             uid, frm.get("first_name") or "", frm.get("username") or "")
    admin = uid == ADMIN_ID
    if user["banned"] and not admin:
        if text:
            await API.safe_send(token, chat_id, "⛔ حساب شما مسدود شده است.")
        return
    if spam_hit(("b", uid)):
        return
    ctx = Ctx(token=token, chat=chat_id, uid=uid, frm=frm, scope=0, mid=mid, user=user,
              prem=is_premium(user), admin=admin, msg=msg, document=document)
    ctx.send = lambda t, rows=None: API.safe_send(token, chat_id, t, rows)
    if cq:
        await API.safe(token, "answerCallbackQuery", {"callback_query_id": cq.get("id")})
        return await builder_callback(ctx, data)
    await builder_text(ctx, (text or "").strip())


async def builder_text(ctx, text):
    uid = ctx.uid
    if text.startswith("/"):
        parts = text.split(None, 1)
        cmd, arg = parts[0][1:].split("@")[0].lower(), (parts[1] if len(parts) > 1 else "")
        if cmd in ("start", "menu", "help"):
            return await (help_screen(ctx) if cmd == "help" else home(ctx))
        if cmd == "cancel":
            return await home(ctx, "❎ لغو شد.")
        if ctx.admin:
            r = await admin_command(ctx, cmd, arg)
            if r is not False:
                return
        return await ctx.send("❔ دستور نامعتبر. /menu")
    st, data = await get_state(0, uid)
    if st:
        return await builder_state_input(ctx, st, data, text)
    await home(ctx)


async def help_screen(ctx):
    await show(ctx, "📚 راهنما\n\n1️⃣ «افزودن ربات» → توکن ربات خود را از @botfather بله بگیرید و بفرستید.\n"
                    "2️⃣ از «ربات‌های من» ربات را باز کنید؛ منو، دستورات و متغیرها را بسازید یا یک قالب آماده بگذارید.\n"
                    "3️⃣ با «پیش‌نمایش و بررسی» تنظیمات را آزمایش کنید و سپس ربات را روشن کنید.\n\n"
                    "متغیرهای قابل استفاده در متن‌ها:\n{user_id} {first_name} {username} {coins} {balance} {level} {rank} {referral_count}",
               [[B("🏠 خانه", "home")]])


# ───────────── لیست و پنل ربات ─────────────
async def bots_list(ctx):
    rows = await DB.fetch("SELECT * FROM bots WHERE owner_id=$1 ORDER BY id", ctx.uid)
    if not rows:
        return await show(ctx, "هنوز رباتی ندارید.", [[B("➕ افزودن ربات", "add")], [B("🏠 خانه", "home")]])
    btns = [[B(f"{'🟢' if r['active'] else '🔴'} @{r['username']}", f"b:{r['id']}")] for r in rows]
    await show(ctx, f"🤖 ربات‌های شما ({len(rows)}):", btns + [[B("🏠 خانه", "home")]])


async def bot_panel(ctx, pk):
    b = await own_bot(ctx, pk)
    if not b:
        return
    running = pk in POLLERS and not POLLERS[pk].done()
    users = await DB.fetchval("SELECT count(*) FROM child_users WHERE bot_pk=$1", pk)
    conn = "✅ متصل" if running and b["status"] == "running" else f"⚠️ {b['status']}"
    txt = (f"🤖 {b['name']}\n🆔 شناسه عددی: {b['bot_id']}\n🔗 @{b['username']}\n"
           f"وضعیت: {'🟢 روشن' if b['active'] else '🔴 خاموش'}\nاتصال: {conn}\n"
           f"آخرین ارتباط موفق: {fmt_dt(b['last_ok'])}\n👥 کاربران: {users}")
    if b["last_error"]:
        txt += f"\nآخرین خطا: {b['last_error'][:120]}"
    rows = [[B("🔴 خاموش کردن" if b["active"] else "🟢 روشن کردن", f"bt:{pk}")],
            [B("🧩 منوساز", f"mb:{pk}:0"), B("📦 قالب‌ها", f"tp:{pk}")],
            [B("⌨️ دستورات", f"cm:{pk}"), B("🧮 متغیرها", f"vr:{pk}")],
            [B("✏️ ویرایش", f"be:{pk}"), B("🧪 پیش‌نمایش و بررسی", f"pv:{pk}:0")],
            [B("📢 پیام همگانی", f"bc:{pk}"), B("📊 آمار", f"st:{pk}")],
            [B("💰 مدیریت سکه", f"co:{pk}"), B("🎫 تیکت‌ها", f"sl:{pk}:0")],
            [B("🔄 بروزرسانی اطلاعات", f"bi:{pk}"), B("🗑 حذف", f"bd:{pk}")],
            [B("🔙 بازگشت", "bots" if not ctx.admin or b["owner_id"] == ctx.uid else "adbl:0")]]
    await show(ctx, txt, rows)


async def validate_bot(b):
    errs, warns = [], []
    owner = await owner_row(b)
    if not (b["start_text"] or "").strip():
        errs.append("متن شروع خالی است.")
    try:
        await API.call(dec(b["token_enc"]), "getMe")
    except BaleError as e:
        errs.append(f"اتصال/توکن: {e.desc or e.code}")
    items = await DB.fetch("SELECT * FROM menu_items WHERE bot_pk=$1", b["id"])
    parents = {i["parent_id"] for i in items}
    custom = {r["name"] for r in await DB.fetch("SELECT name FROM bot_variables WHERE bot_pk=$1", b["id"])}
    known = BUILTIN_VARS | custom
    seen = set()
    texts = [b["start_text"] or ""] + [r["response"] for r in await DB.fetch(
        "SELECT response FROM bot_commands WHERE bot_pk=$1", b["id"])]
    for i in items:
        lab = (i["label"] or "").strip()
        if not lab:
            errs.append(f"دکمه #{i['id']} برچسب ندارد.")
        if (i["parent_id"], lab) in seen:
            warns.append(f"برچسب تکراری: «{lab}»")
        seen.add((i["parent_id"], lab))
        if i["kind"] == "submenu" and i["id"] not in parents:
            errs.append(f"زیرمنوی «{lab}» هیچ دکمه‌ای ندارد.")
        if i["kind"] == "text" and not (i["response"] or "").strip():
            errs.append(f"دکمه «{lab}» پاسخ ندارد.")
        if i["kind"].startswith("f:"):
            f = i["kind"][2:]
            if f not in FEATURES:
                errs.append(f"دکمه «{lab}» ویژگی ناشناخته دارد.")
            elif f in PREMIUM_FEATURES and not is_premium(owner):
                warns.append(f"«{lab}» فقط با پلن ویژه کار می‌کند.")
        texts.append(i["response"] or "")
    for t in texts:
        for v in VAR_RE.findall(t):
            if v not in known:
                warns.append(f"متغیر ناشناخته {{{v}}}")
    if not any(i["parent_id"] is None for i in items):
        warns.append("منوی اصلی خالی است.")
    return errs, sorted(set(warns))


SAMPLE = {"user_id": "123456", "first_name": "کاربر نمونه", "username": "sample", "coins": "50",
          "balance": "50", "level": "1", "rank": "1", "referral_count": "0"}


async def sample_render(text, pk):
    vals = dict(SAMPLE)
    for r in await DB.fetch("SELECT name,value FROM bot_variables WHERE bot_pk=$1", pk):
        vals.setdefault(r["name"], r["value"])
    return VAR_RE.sub(lambda m: str(vals.get(m.group(1), m.group(0))), text or "")


async def preview(ctx, pk, iid):
    b = await own_bot(ctx, pk)
    if not b:
        return
    if iid == 0:
        errs, warns = await validate_bot(b)
        head = "🧪 پیش‌نمایش (دکمه‌ها را آزمایش کنید)\n\n" + await sample_render(b["start_text"], pk)
        head += ("\n\n❌ خطاها:\n" + "\n".join("• " + e for e in errs)) if errs else "\n\n✅ خطایی پیدا نشد."
        if warns:
            head += "\n\n⚠️ هشدارها:\n" + "\n".join("• " + w for w in warns)
        parent = None
    else:
        item = await DB.fetchrow("SELECT * FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
        if not item:
            return await show(ctx, "⚠️ پیدا نشد.", [[B("🔙", f"pv:{pk}:0")]])
        back = [[B("🔙 بازگشت", f"pv:{pk}:{item['parent_id'] or 0}")]]
        if item["kind"] == "text":
            return await show(ctx, "🧪 پاسخ این دکمه:\n\n" + (await sample_render(item["response"], pk) or "— خالی —"), back)
        if item["kind"].startswith("f:"):
            return await show(ctx, f"🧪 این دکمه ویژگی «{FEATURES.get(item['kind'][2:], 'نامعلوم')}» را اجرا می‌کند؛ "
                                   "آزمایش کامل آن از داخل خود ربات انجام می‌شود.", back)
        head, parent = "🧪 زیرمنو: " + await sample_render(item["response"] or item["label"], pk), iid
    items = await DB.fetch("SELECT id,label FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2 "
                           "ORDER BY pos,id", pk, parent)
    rows = pairs([B(i["label"][:40], f"pv:{pk}:{i['id']}") for i in items])
    if parent:
        pp = await DB.fetchval("SELECT parent_id FROM menu_items WHERE id=$1", parent)
        rows.append([B("🔙 بازگشت", f"pv:{pk}:{pp or 0}")])
    else:
        rows.append([B("🔙 پنل ربات", f"b:{pk}")])
    await show(ctx, head, rows)


async def toggle_bot(ctx, pk):
    b = await own_bot(ctx, pk)
    if not b:
        return
    owner = await owner_row(b)
    if b["active"]:
        await DB.execute("UPDATE bots SET active=FALSE,status='stopped' WHERE id=$1", pk)
        await stop_poller(pk)
        return await bot_panel(ctx, pk)
    n = await DB.fetchval("SELECT count(*) FROM bots WHERE owner_id=$1 AND active", b["owner_id"])
    if n >= bot_limit(owner):
        return await show(ctx, f"⚠️ سقف ربات فعال شما {bot_limit(owner)} است. برای افزایش سقف اشتراک ویژه تهیه کنید.",
                          [[B("💎 اشتراک", "sub")], [B("🔙", f"b:{pk}")]])
    if owner["banned"]:
        return await show(ctx, "⛔ صاحب این ربات مسدود است.", [[B("🔙", f"b:{pk}")]])
    errs, _ = await validate_bot(b)
    if errs:
        return await show(ctx, "❌ ربات را نمی‌توان روشن کرد:\n" + "\n".join("• " + e for e in errs),
                          [[B("🔙", f"b:{pk}")]])
    await DB.execute("UPDATE bots SET active=TRUE,status='starting' WHERE id=$1", pk)
    await start_poller(pk)
    await bot_panel(ctx, pk)


async def delete_bot_data(pk):
    await stop_poller(pk)
    await DB.execute("DELETE FROM ticket_messages WHERE ticket_id IN (SELECT id FROM tickets WHERE bot_pk=$1)", pk)
    for t in ("tickets", "notes", "transactions", "daily_stats", "user_state", "broadcast_log"):
        col = "scope" if t == "user_state" else "bot_pk"
        await DB.execute(f"DELETE FROM {t} WHERE {col}=$1", pk)
    await DB.execute("DELETE FROM bots WHERE id=$1", pk)


# ───────────── منوساز ─────────────
async def menu_builder(ctx, pk, parent):
    b = await own_bot(ctx, pk)
    if not b:
        return
    par = parent or None
    items = await DB.fetch("SELECT id,label,kind FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2 "
                           "ORDER BY pos,id", pk, par)
    rows = []
    for i in items:
        r = [B(("📂 " if i["kind"] == "submenu" else "⚙️ " if i["kind"].startswith("f:") else "🔘 ") + i["label"][:30],
               f"mi:{pk}:{i['id']}")]
        if i["kind"] == "submenu":
            r.append(B("باز کردن ▶️", f"mb:{pk}:{i['id']}"))
        rows.append(r)
    rows += [[B("➕ دکمه متنی", f"ma:{pk}:{parent}:t"), B("➕ زیرمنو", f"ma:{pk}:{parent}:s")],
             [B("⚙️ دکمه ویژگی (بازی/تیکت/...)", f"mf:{pk}:{parent}")]]
    if parent:
        pp = await DB.fetchval("SELECT parent_id FROM menu_items WHERE id=$1", parent)
        rows.append([B("🔙 بازگشت", f"mb:{pk}:{pp or 0}")])
    else:
        rows.append([B("🔙 پنل ربات", f"b:{pk}")])
    where = "منوی اصلی" if not parent else "زیرمنو"
    await show(ctx, f"🧩 منوساز | {where}\nتعداد دکمه‌ها: {len(items)}\nروی هر دکمه بزنید تا ویرایش شود.", rows)


async def check_add_limit(b, parent, kind):
    owner = await owner_row(b)
    if is_premium(owner):
        return None
    par = parent or None
    n = await DB.fetchval("SELECT count(*) FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2",
                          b["id"], par)
    if par is None and n >= FREE_MAIN_BUTTONS:
        return f"پلن رایگان: حداکثر {FREE_MAIN_BUTTONS} دکمه در منوی اصلی."
    if par is not None and n >= FREE_SUB_BUTTONS:
        return f"پلن رایگان: حداکثر {FREE_SUB_BUTTONS} دکمه در هر زیرمنو."
    if kind == "s":
        subs = await DB.fetchval("SELECT count(*) FROM menu_items WHERE bot_pk=$1 AND kind='submenu'", b["id"])
        if subs >= FREE_SUBMENUS:
            return f"پلن رایگان: حداکثر {FREE_SUBMENUS} زیرمنو."
    return None


async def add_item(pk, parent, label, kind, response=""):
    par = parent or None
    pos = await DB.fetchval("SELECT COALESCE(max(pos),0)+1 FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2",
                            pk, par)
    return await DB.fetchval("INSERT INTO menu_items(bot_pk,parent_id,label,kind,response,pos) VALUES($1,$2,$3,$4,$5,$6) RETURNING id",
                             pk, par, label[:60], kind, response, pos)


async def item_editor(ctx, pk, iid):
    b = await own_bot(ctx, pk)
    if not b:
        return
    i = await DB.fetchrow("SELECT * FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
    if not i:
        return await show(ctx, "⚠️ دکمه پیدا نشد.", [[B("🔙", f"mb:{pk}:0")]])
    kind = {"text": "متنی", "submenu": "زیرمنو"}.get(i["kind"], "ویژگی: " + FEATURES.get(i["kind"][2:], "؟"))
    txt = f"🔘 {i['label']}\nنوع: {kind}\n"
    if i["kind"] in ("text", "submenu"):
        txt += f"\n{'پاسخ' if i['kind'] == 'text' else 'متن سرفصل'}:\n{i['response'] or '—'}"
    rows = [[B("✏️ برچسب", f"ml:{pk}:{iid}")]]
    if i["kind"] in ("text", "submenu"):
        rows[0].append(B("✏️ پاسخ/متن", f"mr:{pk}:{iid}"))
    rows += [[B("⬆️", f"mu:{pk}:{iid}"), B("⬇️", f"mdn:{pk}:{iid}"), B("🗑 حذف", f"md:{pk}:{iid}")],
             [B("🔙 بازگشت", f"mb:{pk}:{i['parent_id'] or 0}")]]
    await show(ctx, txt, rows)


async def move_item(pk, iid, d):
    i = await DB.fetchrow("SELECT parent_id FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
    if not i:
        return
    ids = [r["id"] for r in await DB.fetch("SELECT id FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2 "
                                           "ORDER BY pos,id", pk, i["parent_id"])]
    x = ids.index(iid)
    y = x + d
    if 0 <= y < len(ids):
        ids[x], ids[y] = ids[y], ids[x]
    await DB.executemany("UPDATE menu_items SET pos=$2 WHERE id=$1", [(v, n) for n, v in enumerate(ids)])


# ───────────── دستورات، متغیرها، قالب‌ها ─────────────
async def commands_screen(ctx, pk):
    if not await own_bot(ctx, pk):
        return
    rows = await DB.fetch("SELECT command FROM bot_commands WHERE bot_pk=$1 ORDER BY command", pk)
    btns = [[B(f"🗑 /{r['command']}", f"cmd:{pk}:{r['command']}")] for r in rows]
    await show(ctx, "⌨️ دستورات اختصاصی (برای حذف روی دستور بزنید):\n" + ("\n".join("/" + r["command"] for r in rows) or "— خالی —"),
               btns + [[B("➕ افزودن دستور", f"cma:{pk}")], [B("🔙", f"b:{pk}")]])


async def variables_screen(ctx, pk):
    b = await own_bot(ctx, pk)
    if not b:
        return
    rows = await DB.fetch("SELECT name,value FROM bot_variables WHERE bot_pk=$1 ORDER BY name", pk)
    prem = is_premium(await owner_row(b))
    cap = "نامحدود" if prem else str(FREE_VARIABLES)
    txt = f"🧮 متغیرهای سفارشی ({len(rows)}/{cap})\nدر متن‌ها با {{name}} استفاده می‌شوند.\n\n"
    txt += "\n".join(f"{{{r['name']}}} = {r['value'][:40]}" for r in rows) or "— خالی —"
    btns = [[B(f"🗑 {r['name']}", f"vrd:{pk}:{r['name']}")] for r in rows]
    await show(ctx, txt, btns + [[B("➕ افزودن/ویرایش متغیر", f"vra:{pk}")], [B("🔙", f"b:{pk}")]])


async def apply_template(pk, key, prem):
    t = TEMPLATES[key]
    await DB.execute("DELETE FROM menu_items WHERE bot_pk=$1", pk)
    for it in t["items"] + (t.get("premium_items", []) if prem else []):
        await add_item(pk, None, it["label"], it["kind"], it.get("response", ""))
    await DB.execute("UPDATE bots SET start_text=$2,template=$3 WHERE id=$1", pk, t["start"], key)


async def bot_stats(ctx, pk):
    b = await own_bot(ctx, pk)
    if not b:
        return
    prem = is_premium(await owner_row(b))
    total = await DB.fetchval("SELECT count(*) FROM child_users WHERE bot_pk=$1", pk)
    today = tehran_today()
    msgs_today = await DB.fetchval("SELECT COALESCE(sum(messages),0) FROM daily_stats WHERE bot_pk=$1 AND day=$2", pk, today) or 0
    txt = f"📊 آمار @{b['username']}\n\n👥 کل کاربران: {total}\n💬 پیام‌های امروز: {msgs_today}"
    if prem:
        w = await DB.fetch("SELECT day,messages,new_users FROM daily_stats WHERE bot_pk=$1 AND day>$2 ORDER BY day DESC",
                           pk, today - timedelta(days=7))
        txt += (f"\n🆕 کاربران جدید امروز: {sum(r['new_users'] for r in w if r['day'] == today)}"
                f"\n💬 پیام‌ها (۷ روز): {sum(r['messages'] for r in w)}"
                f"\n🆕 کاربران جدید (۷ روز): {sum(r['new_users'] for r in w)}"
                f"\n🎫 تیکت‌های باز: {await DB.fetchval('SELECT count(*) FROM tickets WHERE bot_pk=$1 AND status<>$2', pk, 'closed')}"
                f"\n📝 یادداشت‌ها: {await DB.fetchval('SELECT count(*) FROM notes WHERE bot_pk=$1', pk)}"
                f"\n🪙 مجموع سکه‌ها: {await DB.fetchval('SELECT COALESCE(sum(coins),0) FROM child_users WHERE bot_pk=$1', pk)}"
                f"\n👥 مجموع دعوت‌ها: {await DB.fetchval('SELECT COALESCE(sum(referral_count),0) FROM child_users WHERE bot_pk=$1', pk)}"
                "\n\n📅 گزارش روزانه:\n" + "\n".join(f"{r['day']}: {r['messages']} پیام / {r['new_users']} کاربر جدید" for r in w))
    else:
        txt += "\n\n💎 گزارش کامل در پلن ویژه فعال است."
    await show(ctx, txt, [[B("🔙", f"b:{pk}")]])


# ───────────── تیکت: سمت مدیر ─────────────
async def staff_ok(ctx, scope):
    if ctx.admin:
        return True
    if scope == 0:
        return False
    return bool(await DB.fetchval("SELECT 1 FROM bots WHERE id=$1 AND owner_id=$2", scope, ctx.uid))


async def staff_list(ctx, scope, page):
    if not await staff_ok(ctx, scope):
        return
    size = 8
    total = await DB.fetchval("SELECT count(*) FROM tickets WHERE bot_pk=$1", scope)
    rows = await DB.fetch("SELECT id,subject,status FROM tickets WHERE bot_pk=$1 ORDER BY (status='closed'),updated_at DESC "
                          "LIMIT $2 OFFSET $3", scope, size, page * size)
    nav = []
    if page > 0:
        nav.append(B("◀️", f"sl:{scope}:{page - 1}"))
    if (page + 1) * size < total:
        nav.append(B("▶️", f"sl:{scope}:{page + 1}"))
    back = "ad" if scope == 0 else f"b:{scope}"
    await show(ctx, f"🎫 تیکت‌ها ({total})", [[B(f"#{r['id']} {r['subject']} · {TK_STATUS[r['status']]}", f"sv:{r['id']}")] for r in rows]
               + ([nav] if nav else []) + [[B("🔙", back)]])


async def staff_view(ctx, tid):
    t = await DB.fetchrow("SELECT * FROM tickets WHERE id=$1", tid)
    if not t or not await staff_ok(ctx, t["bot_pk"]):
        return await show(ctx, "⚠️ تیکت پیدا نشد.", [[B("🏠", "home")]])
    _, txt = await tk_history(tid)
    rows = [[B("↩️ پاسخ", f"sr:{tid}")],
            [B("🔓 بازکردن", f"sp:{tid}") if t["status"] == "closed" else B("🔒 بستن", f"sx:{tid}")],
            [B("🔙", f"sl:{t['bot_pk']}:0")]]
    await show(ctx, txt, rows)


# ───────────── کال‌بک‌ها ─────────────
async def builder_callback(ctx, data):
    p = data.split(":")
    k, uid = p[0], ctx.uid
    if k == "home":
        return await home(ctx)
    if k == "help":
        return await help_screen(ctx)
    if k == "bots":
        return await bots_list(ctx)
    if k == "acc":
        u = ctx.user
        n = await DB.fetchval("SELECT count(*) FROM bots WHERE owner_id=$1", uid)
        plan = f"💎 ویژه تا {fmt_dt(u['plan_until'])}" if ctx.prem else "🆓 رایگان"
        return await show(ctx, f"👤 {u['first_name']}\n🆔 {uid}\nپلن: {plan}\nسقف ربات: {bot_limit(u)}\n🤖 ربات‌ها: {n}",
                          [[B("🏠", "home")]])
    if k == "sub":
        return await show(ctx, "💎 پلن ویژه\n\n• تا ۱۰ ربات فعال\n• دکمه، زیرمنو و متغیر نامحدود\n• پیام همگانی گسترده\n"
                               "• بازی‌های بیشتر، اقتصاد/رفرال/تیکت پیشرفته\n• گزارش‌گیری کامل و تنظیمات پیشرفته\n\n"
                               f"🛒 برای خرید به @{SALES_CONTACT} پیام دهید. پس از تأیید مدیر، اشتراک فعال می‌شود.",
                          [[U("💬 ارتباط با فروش", f"https://ble.ir/{SALES_CONTACT}")],
                           [B("✅ درخواست خرید ثبت کن", "subreq")], [B("🏠", "home")]])
    if k == "subreq":
        pend = await DB.fetchval("SELECT id FROM purchase_requests WHERE user_id=$1 AND status='pending'", uid)
        if pend:
            return await show(ctx, "درخواست قبلی شما در انتظار تأیید است.", [[B("🏠", "home")]])
        rid = await DB.fetchval("INSERT INTO purchase_requests(user_id) VALUES($1) RETURNING id", uid)
        await API.safe_send(BUILDER_TOKEN, ADMIN_ID, f"🛒 درخواست خرید #{rid}\nکاربر: {ctx.user['first_name']} ({uid}) @{ctx.user['username']}",
                            [[B("✅ ۳۰ روز", f"adpa:{rid}:30"), B("✅ ۹۰ روز", f"adpa:{rid}:90"), B("✅ ۳۶۵ روز", f"adpa:{rid}:365")],
                             [B("❌ رد", f"adpr:{rid}")]])
        return await show(ctx, f"✅ درخواست #{rid} ثبت شد. پس از پرداخت و تأیید مدیر فعال می‌شود.", [[B("🏠", "home")]])
    if k == "sup":
        return await show(ctx, "🎫 پشتیبانی باتینو", [[B("➕ تیکت جدید", "tn"), B("📋 تیکت‌های من", "tl")], [B("🏠", "home")]])
    if k in ("tn", "ts", "tl", "tv", "ta", "tc", "to", "tdone"):
        return await ticket_user_ui(ctx, k, p[1:])
    if k == "add":
        n = await DB.fetchval("SELECT count(*) FROM bots WHERE owner_id=$1", uid)
        if n >= bot_limit(ctx.user):
            return await show(ctx, f"⚠️ به سقف ربات ({bot_limit(ctx.user)}) رسیده‌اید. برای ساخت ربات بیشتر اشتراک ویژه لازم است.",
                              [[B("💎 اشتراک", "sub")], [B("🏠", "home")]])
        return await ask(ctx, "add_token", {}, "🔑 توکن ربات بله خود را بفرستید (از @botfather). توکن رمزنگاری و ذخیره می‌شود.")
    if k == "addok":
        st, d = await get_state(0, uid)
        if st != "add_confirm":
            return await home(ctx)
        n = await DB.fetchval("SELECT count(*) FROM bots WHERE owner_id=$1", uid)
        if n >= bot_limit(ctx.user):
            return await home(ctx, "⚠️ به سقف ربات رسیده‌اید.")
        try:
            pk = await DB.fetchval("INSERT INTO bots(owner_id,token_enc,bot_id,name,username) VALUES($1,$2,$3,$4,$5) RETURNING id",
                                   uid, d["tok"], d["bot_id"], d["name"], d["username"])
        except asyncpg.UniqueViolationError:
            return await home(ctx, "⚠️ این ربات قبلاً ثبت شده است.")
        await clear_state(0, uid)
        return await show(ctx, "✅ ربات اضافه شد (خاموش). منو را بسازید یا قالب بگذارید، پیش‌نمایش را ببینید و سپس روشن کنید.",
                          [[B("🤖 پنل ربات", f"b:{pk}")]])
    if k == "rp":
        pk_, target = int(p[1]), int(p[2])
        if not await staff_ok(ctx, pk_):
            return
        return await ask(ctx, "own_dm", {"pk": pk_, "uid": target}, f"✍️ پاسخ به کاربر {target} را بنویسید:", "home")
    if k in ("sl", "sv", "sr", "sx", "sp"):
        if k == "sl":
            return await staff_list(ctx, int(p[1]), int(p[2]))
        tid = int(p[1])
        t = await DB.fetchrow("SELECT * FROM tickets WHERE id=$1", tid)
        if not t or not await staff_ok(ctx, t["bot_pk"]):
            return
        if k == "sv":
            return await staff_view(ctx, tid)
        if k == "sr":
            return await ask(ctx, "staff_reply", {"tid": tid}, f"✍️ پاسخ تیکت #{tid} را بنویسید:", f"sv:{tid}")
        await DB.execute("UPDATE tickets SET status=$2,updated_at=now() WHERE id=$1", tid, "closed" if k == "sx" else "open")
        await deliver(t["bot_pk"], t["user_id"], f"{'🔒 تیکت' if k == 'sx' else '🔓 تیکت'} #{tid} {'بسته' if k == 'sx' else 'دوباره باز'} شد.")
        return await staff_view(ctx, tid)
    if k == "adbcgo":
        return await confirm_broadcast(ctx)
    if k == "bcx":
        return await cancel_broadcast(ctx, int(p[1]))
    if k.startswith("ad"):
        if not ctx.admin:
            return
        return await admin_callback(ctx, k, p)
    # ───── ربات مشخص: p[1] = شناسه ربات ─────
    pk = int(p[1])
    if k == "b":
        return await bot_panel(ctx, pk)
    b = await own_bot(ctx, pk)
    if not b:
        return
    owner = await owner_row(b)
    prem = is_premium(owner)
    if k == "bt":
        return await toggle_bot(ctx, pk)
    if k == "bi":
        try:
            r = await API.call(dec(b["token_enc"]), "getMe")
            await DB.execute("UPDATE bots SET name=$2,username=$3 WHERE id=$1", pk, r.get("first_name") or b["name"], r.get("username") or b["username"])
        except BaleError as e:
            await DB.execute("UPDATE bots SET last_error=$2 WHERE id=$1", pk, str(e)[:200])
        return await bot_panel(ctx, pk)
    if k == "bd":
        return await show(ctx, f"⚠️ ربات @{b['username']} با همه منوها و داده‌هایش حذف شود؟",
                          [[B("✅ بله، حذف", f"bdy:{pk}"), B("❌ خیر", f"b:{pk}")]])
    if k == "bdy":
        await delete_bot_data(pk)
        return await home(ctx, "🗑 ربات حذف شد.")
    if k == "be":
        return await show(ctx, f"✏️ ویرایش\n\nمتن شروع:\n{b['start_text']}\n\n🎁 جایزه روزانه: {b['daily_reward']}\n🔗 پاداش دعوت: {b['referral_reward']}",
                          [[B("✏️ متن شروع", f"bes:{pk}")], [B("🎁 جایزه روزانه 💎", f"ber:{pk}:d"), B("🔗 پاداش دعوت 💎", f"ber:{pk}:r")],
                           [B("🔑 تغییر توکن", f"bet:{pk}")], [B("🔙", f"b:{pk}")]])
    if k == "bes":
        return await ask(ctx, "bes", {"pk": pk}, "✏️ متن شروع جدید را بفرستید (متغیرها مجازند):", f"b:{pk}")
    if k == "ber":
        if not prem:
            return await show(ctx, "💎 تنظیم پاداش‌ها (تنظیمات پیشرفته) فقط در پلن ویژه است.", [[B("🔙", f"be:{pk}")]])
        return await ask(ctx, "ber", {"pk": pk, "w": p[2]}, "عدد جدید پاداش را بفرستید (۰ تا ۱۰۰۰۰):", f"be:{pk}")
    if k == "bet":
        return await ask(ctx, "bet", {"pk": pk}, "🔑 توکن جدید همین ربات را بفرستید:", f"be:{pk}")
    if k == "mb":
        return await menu_builder(ctx, pk, int(p[2]))
    if k == "ma":
        parent, kind = int(p[2]), p[3]
        lim = await check_add_limit(b, parent, kind)
        if lim:
            return await show(ctx, "⚠️ " + lim + "\nبرای رفع محدودیت اشتراک ویژه تهیه کنید.", [[B("💎 اشتراک", "sub")], [B("🔙", f"mb:{pk}:{parent}")]])
        return await ask(ctx, "ma_label", {"pk": pk, "parent": parent, "kind": kind}, "🏷 برچسب (متن) دکمه را بفرستید:", f"mb:{pk}:{parent}")
    if k == "mf":
        parent = int(p[2])
        return await show(ctx, "یک ویژگی انتخاب کنید:", pairs([B(v, f"mfa:{pk}:{parent}:{f}") for f, v in FEATURES.items()])
                          + [[B("🔙", f"mb:{pk}:{parent}")]])
    if k == "mfa":
        parent = int(p[2])
        lim = await check_add_limit(b, parent, "f")
        if lim:
            return await show(ctx, "⚠️ " + lim, [[B("💎 اشتراک", "sub")], [B("🔙", f"mb:{pk}:{parent}")]])
        await add_item(pk, parent, FEATURES[p[3]], "f:" + p[3])
        return await menu_builder(ctx, pk, parent)
    if k in ("mi", "ml", "mr", "mu", "mdn", "md", "mdy"):
        iid = int(p[2])
        item = await DB.fetchrow("SELECT parent_id FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
        if not item:
            return await menu_builder(ctx, pk, 0)
        if k == "mi":
            return await item_editor(ctx, pk, iid)
        if k == "ml":
            return await ask(ctx, "ml", {"pk": pk, "id": iid}, "🏷 برچسب جدید:", f"mi:{pk}:{iid}")
        if k == "mr":
            return await ask(ctx, "mr", {"pk": pk, "id": iid}, "✏️ متن جدید:", f"mi:{pk}:{iid}")
        if k in ("mu", "mdn"):
            await move_item(pk, iid, -1 if k == "mu" else 1)
            return await menu_builder(ctx, pk, item["parent_id"] or 0)
        if k == "md":
            return await show(ctx, "این دکمه (و زیرمجموعه‌اش) حذف شود؟", [[B("✅ حذف", f"mdy:{pk}:{iid}"), B("❌", f"mi:{pk}:{iid}")]])
        await DB.execute("DELETE FROM menu_items WHERE id=$1", iid)
        return await menu_builder(ctx, pk, item["parent_id"] or 0)
    if k == "cm":
        return await commands_screen(ctx, pk)
    if k == "cma":
        return await ask(ctx, "cm_name", {"pk": pk}, "نام دستور را بفرستید (فقط حروف انگلیسی/عدد/_ ؛ بدون /):", f"cm:{pk}")
    if k == "cmd":
        await DB.execute("DELETE FROM bot_commands WHERE bot_pk=$1 AND command=$2", pk, p[2])
        return await commands_screen(ctx, pk)
    if k == "vr":
        return await variables_screen(ctx, pk)
    if k == "vra":
        return await ask(ctx, "vr_name", {"pk": pk}, "نام متغیر را بفرستید (انگلیسی/عدد/_):", f"vr:{pk}")
    if k == "vrd":
        await DB.execute("DELETE FROM bot_variables WHERE bot_pk=$1 AND name=$2", pk, p[2])
        return await variables_screen(ctx, pk)
    if k == "tp":
        return await show(ctx, "📦 قالب‌های آماده (پس از اعمال، همه‌چیز قابل ویرایش است):",
                          [[B(t["title"], f"tpa:{pk}:{key}")] for key, t in TEMPLATES.items()] + [[B("🔙", f"b:{pk}")]])
    if k == "tpa":
        t = TEMPLATES[p[2]]
        names = "، ".join(i["label"] for i in t["items"])
        return await show(ctx, f"{t['title']}\nدکمه‌ها: {names}\n\n⚠️ منوی فعلی جایگزین می‌شود.",
                          [[B("✅ اعمال", f"tpy:{pk}:{p[2]}"), B("❌", f"tp:{pk}")]])
    if k == "tpy":
        await apply_template(pk, p[2], prem)
        return await menu_builder(ctx, pk, 0)
    if k == "pv":
        return await preview(ctx, pk, int(p[2]))
    if k == "st":
        return await bot_stats(ctx, pk)
    if k == "bc":
        lim = PREMIUM_BROADCAST if prem else FREE_BROADCAST
        return await ask(ctx, "bc_text", {"scope": pk}, f"📢 متن پیام همگانی را بفرستید.\nسقف هر نوبت: {lim} کاربر", f"b:{pk}")
    if k == "co":
        return await ask(ctx, "co_in", {"pk": pk}, "💰 «شناسه‌عددی‌کاربر مقدار» را بفرستید (مقدار منفی = کسر).\nمثال: 123456 50", f"b:{pk}")


async def builder_state_input(ctx, st, data, text):
    uid = ctx.uid
    pk = data.get("pk")
    if st == "tk_msg":
        return await ticket_user_state(ctx, data, text)
    if st == "add_token":
        if ctx.msg and ctx.msg.get("message_id"):
            await API.safe(ctx.token, "deleteMessage", {"chat_id": ctx.chat, "message_id": ctx.msg["message_id"]})
        tok = text.strip()
        if not re.fullmatch(r"\d{3,}:[A-Za-z0-9_\-:]{10,}", tok):
            return await ctx.send("❌ قالب توکن نادرست است. دوباره بفرستید یا /cancel")
        try:
            me = await API.call(tok, "getMe")
        except BaleError as e:
            return await ctx.send(f"❌ توکن معتبر نیست ({e.desc or e.code}). دوباره بفرستید یا /cancel")
        if not me or not me.get("id") or not me.get("username"):
            return await ctx.send("❌ پاسخ ناقص از بله. دوباره تلاش کنید.")
        if await DB.fetchval("SELECT 1 FROM bots WHERE bot_id=$1", me["id"]):
            return await home(ctx, "⚠️ این ربات قبلاً در باتینو ثبت شده است.")
        await set_state(0, uid, "add_confirm", {"tok": enc(tok), "bot_id": me["id"], "name": me.get("first_name") or me["username"],
                                                "username": me["username"]})
        return await ctx.send(f"✅ توکن معتبر است.\n\n🤖 نام: {me.get('first_name')}\n🔗 @{me['username']}\n🆔 {me['id']}\n\nاضافه شود؟",
                              [[B("✅ تأیید و افزودن", "addok"), B("❌ لغو", "home")]])
    if st == "own_dm":
        if not await staff_ok(ctx, data["pk"]):
            return
        r = await DB.fetchval("SELECT token_enc FROM bots WHERE id=$1", data["pk"])
        await clear_state(0, uid)
        if r and await API.safe_send(dec(r), data["uid"], "📩 پیام مدیر:\n\n" + text[:3000]):
            return await ctx.send("✅ ارسال شد.")
        return await ctx.send("❌ ارسال نشد.")
    if st == "staff_reply":
        t = await DB.fetchrow("SELECT * FROM tickets WHERE id=$1", data["tid"])
        if not t or not await staff_ok(ctx, t["bot_pk"]):
            return
        await DB.execute("INSERT INTO ticket_messages(ticket_id,sender,text) VALUES($1,'admin',$2)", t["id"], text[:3000])
        await DB.execute("UPDATE tickets SET status='answered',updated_at=now() WHERE id=$1", t["id"])
        await deliver(t["bot_pk"], t["user_id"], f"📩 پاسخ به تیکت #{t['id']}:\n\n{text[:3000]}")
        await clear_state(0, uid)
        return await ctx.send(f"✅ پاسخ تیکت #{t['id']} ارسال شد.", [[B("🎫 مشاهده", f"sv:{t['id']}")]])
    if st.startswith("ad_"):
        if not ctx.admin:
            return
        return await admin_state_input(ctx, st, data, text)
    # حالت‌های مربوط به یک ربات
    b = await own_bot(ctx, pk) if pk else None
    if st == "bc_text" and data.get("scope", 0) <= 0:
        pass
    elif st == "bc_text":
        b = await own_bot(ctx, data["scope"])
    if pk is None and st != "bc_text":
        return await home(ctx)
    if st == "bes" and b:
        await DB.execute("UPDATE bots SET start_text=$2 WHERE id=$1", pk, text[:3000])
        await clear_state(0, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙 پنل ربات", f"b:{pk}")]])
    if st == "ber" and b:
        if not text.translate(_DIG).isdigit() or int(text.translate(_DIG)) > 10000:
            return await ctx.send("❌ عدد بین ۰ تا ۱۰۰۰۰ بفرستید.")
        col = "daily_reward" if data["w"] == "d" else "referral_reward"
        await DB.execute(f"UPDATE bots SET {col}=$2 WHERE id=$1", pk, int(text.translate(_DIG)))
        await clear_state(0, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙", f"be:{pk}")]])
    if st == "bet" and b:
        tok = text.strip()
        if ctx.msg and ctx.msg.get("message_id"):
            await API.safe(ctx.token, "deleteMessage", {"chat_id": ctx.chat, "message_id": ctx.msg["message_id"]})
        try:
            me = await API.call(tok, "getMe")
        except BaleError as e:
            return await ctx.send(f"❌ توکن معتبر نیست ({e.desc or e.code}).")
        if me.get("id") != b["bot_id"]:
            return await ctx.send("❌ این توکن متعلق به ربات دیگری است.")
        await DB.execute("UPDATE bots SET token_enc=$2 WHERE id=$1", pk, enc(tok))
        await clear_state(0, uid)
        if b["active"]:
            await stop_poller(pk)
            await start_poller(pk)
        return await ctx.send("✅ توکن بروزرسانی شد.", [[B("🔙", f"b:{pk}")]])
    if st == "ma_label" and b:
        label = text.strip()[:60]
        if not label:
            return await ctx.send("❌ برچسب خالی است.")
        if data["kind"] == "s":
            await add_item(pk, data["parent"], label, "submenu", "")
            await clear_state(0, uid)
            return await ctx.send("✅ زیرمنو ساخته شد. حالا داخل آن دکمه اضافه کنید.", [[B("🧩 منوساز", f"mb:{pk}:{data['parent']}")]])
        await set_state(0, uid, "ma_resp", {**data, "label": label})
        return await ctx.send("✍️ متن پاسخ این دکمه را بفرستید (متغیرها مجازند):")
    if st == "ma_resp" and b:
        await add_item(pk, data["parent"], data["label"], "text", text[:3500])
        await clear_state(0, uid)
        return await ctx.send("✅ دکمه ساخته شد.", [[B("🧩 منوساز", f"mb:{pk}:{data['parent']}")]])
    if st in ("ml", "mr") and b:
        col = "label" if st == "ml" else "response"
        await DB.execute(f"UPDATE menu_items SET {col}=$3 WHERE id=$1 AND bot_pk=$2", data["id"], pk, text[:60] if st == "ml" else text[:3500])
        await clear_state(0, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙", f"mi:{pk}:{data['id']}")]])
    if st == "cm_name" and b:
        name = text.strip().lstrip("/").lower()
        if not re.fullmatch(r"[a-z0-9_]{1,32}", name) or name in ("start", "cancel", "menu"):
            return await ctx.send("❌ نام نامعتبر یا رزروشده است. فقط a-z, 0-9, _")
        await set_state(0, uid, "cm_resp", {"pk": pk, "name": name})
        return await ctx.send(f"✍️ پاسخ دستور /{name} را بفرستید:")
    if st == "cm_resp" and b:
        await DB.execute("""INSERT INTO bot_commands(bot_pk,command,response) VALUES($1,$2,$3)
            ON CONFLICT(bot_pk,command) DO UPDATE SET response=EXCLUDED.response""", pk, data["name"], text[:3500])
        await clear_state(0, uid)
        return await ctx.send("✅ دستور ذخیره شد.", [[B("🔙", f"cm:{pk}")]])
    if st == "vr_name" and b:
        name = text.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,31}", name) or name in BUILTIN_VARS:
            return await ctx.send("❌ نام نامعتبر یا رزروشده است.")
        exists = await DB.fetchval("SELECT 1 FROM bot_variables WHERE bot_pk=$1 AND name=$2", pk, name)
        n = await DB.fetchval("SELECT count(*) FROM bot_variables WHERE bot_pk=$1", pk)
        if not exists and n >= FREE_VARIABLES and not is_premium(await owner_row(b)):
            await clear_state(0, uid)
            return await ctx.send(f"⚠️ پلن رایگان: حداکثر {FREE_VARIABLES} متغیر.", [[B("💎 اشتراک", "sub")]])
        await set_state(0, uid, "vr_val", {"pk": pk, "name": name})
        return await ctx.send(f"مقدار {{{name}}} را بفرستید:")
    if st == "vr_val" and b:
        await DB.execute("""INSERT INTO bot_variables(bot_pk,name,value) VALUES($1,$2,$3)
            ON CONFLICT(bot_pk,name) DO UPDATE SET value=EXCLUDED.value""", pk, data["name"], text[:500])
        await clear_state(0, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙", f"vr:{pk}")]])
    if st == "co_in" and b:
        parts = text.translate(_DIG).split()
        try:
            target, amt = int(parts[0]), int(parts[1])
        except (ValueError, IndexError):
            return await ctx.send("❌ قالب: 123456 50")
        bal = await adjust_coins(pk, target, amt, "owner_adjust", ctx.uid)
        await clear_state(0, uid)
        return await ctx.send("❌ کاربر در این ربات نیست." if bal is None else f"✅ موجودی جدید: {bal}", [[B("🔙", f"b:{pk}")]])
    if st == "bc_text":
        scope = data["scope"]
        if scope > 0 and not b:
            return
        if scope <= 0 and not ctx.admin:
            return
        prem = ctx.admin and scope <= 0 or (b and is_premium(await owner_row(b)))
        limit = 1_000_000 if scope <= 0 else (PREMIUM_BROADCAST if prem else FREE_BROADCAST)
        th = hashlib.sha256(text.encode()).hexdigest()
        n = len(await bc_targets(scope, th, limit))
        await set_state(0, uid, "bc_confirm", {"scope": scope, "text": text[:3500], "limit": limit})
        return await ctx.send(f"📢 پیش‌نمایش:\n\n{text[:1500]}\n\n👥 گیرندگان این نوبت: {n} (سقف {limit})\nارسال شود؟",
                              [[B("✅ ارسال", "adbcgo"), B("❌ لغو", "home")]])
    await home(ctx)


# ───────────────────────── پیام همگانی ─────────────────────────
async def bc_targets(scope, th, limit):
    out = []
    if scope > 0:
        r = await DB.fetchval("SELECT token_enc FROM bots WHERE id=$1", scope)
        if not r:
            return out
        tok = dec(r)
        rows = await DB.fetch("""SELECT user_id FROM child_users c WHERE bot_pk=$1 AND NOT banned AND NOT unreachable
            AND NOT EXISTS(SELECT 1 FROM broadcast_log l WHERE l.bot_pk=c.bot_pk AND l.user_id=c.user_id
                           AND l.text_hash=$2 AND l.ok) ORDER BY joined_at LIMIT $3""", scope, th, limit)
        return [(scope, tok, x["user_id"]) for x in rows]
    if scope == 0:
        rows = await DB.fetch("""SELECT user_id FROM users u WHERE NOT banned AND NOT EXISTS(SELECT 1 FROM broadcast_log l
            WHERE l.bot_pk=0 AND l.user_id=u.user_id AND l.text_hash=$1 AND l.ok) ORDER BY created_at LIMIT $2""", th, limit)
        return [(0, BUILDER_TOKEN, x["user_id"]) for x in rows]
    for b in await DB.fetch("SELECT b.id,b.token_enc FROM bots b JOIN users u ON u.user_id=b.owner_id WHERE b.active AND NOT u.banned"):
        tok = dec(b["token_enc"])
        for x in await DB.fetch("""SELECT user_id FROM child_users c WHERE bot_pk=$1 AND NOT banned AND NOT unreachable
            AND NOT EXISTS(SELECT 1 FROM broadcast_log l WHERE l.bot_pk=c.bot_pk AND l.user_id=c.user_id
                           AND l.text_hash=$2 AND l.ok) LIMIT $3""", b["id"], th, limit - len(out)):
            out.append((b["id"], tok, x["user_id"]))
        if len(out) >= limit:
            break
    return out


async def confirm_broadcast(ctx):
    st, d = await get_state(0, ctx.uid)
    if st != "bc_confirm":
        return await home(ctx)
    scope = d["scope"]
    if (scope > 0 and not await staff_ok(ctx, scope)) or (scope <= 0 and not ctx.admin):
        return
    if await DB.fetchval("SELECT id FROM broadcasts WHERE scope=$1 AND status='running'", scope):
        return await show(ctx, "⚠️ یک ارسال در حال اجراست. صبر کنید یا آن را لغو کنید.", [[B("🏠", "home")]])
    th = hashlib.sha256(d["text"].encode()).hexdigest()
    bid = await DB.fetchval("INSERT INTO broadcasts(scope,owner_id,text,text_hash) VALUES($1,$2,$3,$4) RETURNING id",
                            scope, ctx.uid, d["text"], th)
    BC_TASKS[bid] = asyncio.create_task(run_broadcast(bid, d["limit"]))
    await clear_state(0, ctx.uid)
    await show(ctx, f"📢 ارسال #{bid} شروع شد؛ گزارش پایان برایتان فرستاده می‌شود.", [[B("⛔ لغو ارسال", f"bcx:{bid}")]])


async def cancel_broadcast(ctx, bid):
    r = await DB.fetchval("UPDATE broadcasts SET status='cancelled' WHERE id=$1 AND status='running' AND (owner_id=$2 OR $3) RETURNING id",
                          bid, ctx.uid, ctx.admin)
    await show(ctx, "⛔ ارسال لغو شد." if r else "ارسال در حال اجرا نیست.", [[B("🏠", "home")]])


async def run_broadcast(bid, limit):
    sent = failed = 0
    try:
        bc = await DB.fetchrow("SELECT * FROM broadcasts WHERE id=$1", bid)
        targets = await bc_targets(bc["scope"], bc["text_hash"], limit)
        await DB.execute("UPDATE broadcasts SET total=$2 WHERE id=$1", bid, len(targets))
        for i, (pk, tok, uid) in enumerate(targets):
            if i % 5 == 0 and await DB.fetchval("SELECT status FROM broadcasts WHERE id=$1", bid) != "running":
                break
            ok = False
            try:
                await API.send(tok, uid, bc["text"])
                ok, sent = True, sent + 1
            except BaleError as e:
                failed += 1
                if e.code == 403 and pk > 0:
                    await DB.execute("UPDATE child_users SET unreachable=TRUE WHERE bot_pk=$1 AND user_id=$2", pk, uid)
            await DB.execute("INSERT INTO broadcast_log(bc_id,bot_pk,user_id,ok,text_hash) VALUES($1,$2,$3,$4,$5) "
                             "ON CONFLICT DO NOTHING", bid, pk, uid, ok, bc["text_hash"])
            if i % 10 == 0:
                await DB.execute("UPDATE broadcasts SET sent=$2,failed=$3 WHERE id=$1", bid, sent, failed)
            await asyncio.sleep(BROADCAST_DELAY)
        st = await DB.fetchval("SELECT status FROM broadcasts WHERE id=$1", bid)
        await DB.execute("UPDATE broadcasts SET sent=$2,failed=$3,status=CASE WHEN status='running' THEN 'done' ELSE status END WHERE id=$1",
                         bid, sent, failed)
        await API.safe_send(BUILDER_TOKEN, bc["owner_id"],
                            f"📢 ارسال #{bid} {'لغو شد' if st == 'cancelled' else 'تمام شد'}\n✅ موفق: {sent}\n❌ ناموفق: {failed}")
    except Exception:
        await log_error(f"broadcast:{bid}", traceback.format_exc())
        await DB.execute("UPDATE broadcasts SET status='error',sent=$2,failed=$3 WHERE id=$1", bid, sent, failed)
    finally:
        BC_TASKS.pop(bid, None)


# ───────────────────────── مدیریت اشتراک و کاربران ─────────────────────────
async def enforce_limits(uid):
    u = await DB.fetchrow("SELECT * FROM users WHERE user_id=$1", uid)
    if not u:
        return
    rows = await DB.fetch("SELECT id FROM bots WHERE owner_id=$1 AND active ORDER BY id", uid)
    extra = rows[bot_limit(u):]
    for r in extra:
        await DB.execute("UPDATE bots SET active=FALSE,status='stopped' WHERE id=$1", r["id"])
        await stop_poller(r["id"])
    if extra:
        await API.safe_send(BUILDER_TOKEN, uid, f"ℹ️ {len(extra)} ربات اضافه به‌خاطر سقف پلن خاموش شد (حذف نشده‌اند).")


async def do_grant(uid, days, limit):
    await DB.execute("INSERT INTO users(user_id) VALUES($1) ON CONFLICT DO NOTHING", uid)
    await DB.execute("""UPDATE users SET plan_until=GREATEST(COALESCE(plan_until,now()),now())+make_interval(days=>$2),
                        bot_limit=$3 WHERE user_id=$1""", uid, days, limit)
    u = await DB.fetchrow("SELECT plan_until FROM users WHERE user_id=$1", uid)
    await API.safe_send(BUILDER_TOKEN, uid, f"💎 اشتراک ویژه فعال شد!\nتا: {fmt_dt(u['plan_until'])}\nسقف ربات: {limit}")
    return u["plan_until"]


async def do_revoke(uid):
    await DB.execute("UPDATE users SET plan_until=NULL,bot_limit=1 WHERE user_id=$1", uid)
    await enforce_limits(uid)
    await API.safe_send(BUILDER_TOKEN, uid, "ℹ️ اشتراک ویژه شما پایان یافت و به پلن رایگان بازگشتید.")


async def set_ban(uid, banned):
    await DB.execute("UPDATE users SET banned=$2 WHERE user_id=$1", uid, banned)
    if banned:
        for r in await DB.fetch("SELECT id FROM bots WHERE owner_id=$1", uid):
            await stop_poller(r["id"])
    else:
        await ensure_pollers()


def _int(s):
    return int(str(s).translate(_DIG))


async def admin_command(ctx, cmd, arg):
    a = arg.split()
    try:
        if cmd == "admin":
            return await admin_home(ctx)
        if cmd == "grant":
            u, d = _int(a[0]), _int(a[1])
            lim = _int(a[2]) if len(a) > 2 else PREMIUM_DEFAULT_BOTS
            if d <= 0 or not 1 <= lim <= 100:
                raise ValueError
            until = await do_grant(u, d, lim)
            return await ctx.send(f"✅ اشتراک {u} تا {fmt_dt(until)} با سقف {lim} ربات فعال شد.")
        if cmd == "revoke":
            await do_revoke(_int(a[0]))
            return await ctx.send("✅ اشتراک لغو شد.")
        if cmd in ("ban", "unban"):
            await set_ban(_int(a[0]), cmd == "ban")
            return await ctx.send("✅ انجام شد.")
        if cmd == "addcoins":
            u, n = _int(a[0]), _int(a[1])
            r = await DB.fetchval("UPDATE users SET coins=GREATEST(coins+$2,0) WHERE user_id=$1 RETURNING coins", u, n)
            return await ctx.send("❌ کاربر نیست." if r is None else f"✅ موجودی کیف پول باتینو: {r}")
        if cmd == "botcoins":
            r = await adjust_coins(_int(a[0]), _int(a[1]), _int(a[2]), "admin", ctx.uid)
            return await ctx.send("❌ کاربر/ربات پیدا نشد." if r is None else f"✅ موجودی جدید: {r}")
        if cmd == "user":
            return await admin_user(ctx, _int(a[0]), new=True)
        if cmd == "stats":
            return await admin_stats(ctx)
        if cmd == "errors":
            return await admin_errors(ctx)
        if cmd == "backup":
            return await send_backup(manual=True)
        if cmd == "restore":
            await ctx.send("♻️ در حال بازیابی...")
            await restore_backup(_int(a[0]))
            return await ctx.send("✅ بازیابی انجام شد.")
    except (ValueError, IndexError):
        return await ctx.send("❌ پارامتر نامعتبر.\n/grant USER_ID DAYS BOT_LIMIT\n/revoke USER_ID\n/ban|/unban USER_ID\n"
                              "/addcoins USER_ID AMOUNT\n/botcoins BOT_PK USER_ID AMOUNT\n/user USER_ID\n/stats /errors /backup /restore ID")
    return False


async def admin_home(ctx):
    await show(ctx, "🛠 پنل مدیریت باتینو",
               [[B("👥 کاربران", "adu:0"), B("🤖 ربات‌ها", "adbl:0")], [B("🛒 خریدها", "adp"), B("💰 سکه‌ها", "adc")],
                [B("📊 آمار", "ads"), B("🎫 تیکت‌ها", "sl:0:0")], [B("📢 پیام همگانی", "adbc"), B("⚠️ خطاها", "ader")],
                [B("💾 پشتیبان‌گیری", "adbk"), B("♻️ بازیابی", "adrs")], [B("🏠", "home")]])


async def admin_user(ctx, uid, new=False):
    u = await DB.fetchrow("SELECT * FROM users WHERE user_id=$1", uid)
    if not u:
        return await show(ctx, "❌ کاربر پیدا نشد.", [[B("🔙", "adu:0")]])
    nb = await DB.fetchval("SELECT count(*) FROM bots WHERE owner_id=$1", uid)
    plan = f"💎 تا {fmt_dt(u['plan_until'])} (سقف {u['bot_limit']})" if is_premium(u) else "🆓 رایگان"
    txt = (f"👤 {u['first_name']} @{u['username']}\n🆔 {uid}\nپلن: {plan}\n🤖 ربات‌ها: {nb}\n🪙 سکه: {u['coins']}\n"
           f"وضعیت: {'⛔ مسدود' if u['banned'] else '✅ آزاد'}\nعضویت: {fmt_dt(u['created_at'])}")
    rows = [[B("✅ رفع مسدودی" if u["banned"] else "⛔ مسدود", f"adb:{uid}")],
            [B("💎 ۳۰ روز ویژه", f"adg:{uid}"), B("❎ لغو اشتراک", f"adr:{uid}")],
            [B("✉️ ارسال پیام", f"adm:{uid}"), B("🤖 ربات‌ها", f"adub:{uid}")], [B("🔙", "adu:0")]]
    if new:
        ctx.mid = None
    await show(ctx, txt, rows)


async def admin_stats(ctx):
    q = DB.fetchval
    d1, d7 = tehran_today(), tehran_today() - timedelta(days=7)
    new_users = await q("SELECT count(*) FROM users WHERE created_at>now()-interval '1 day'")
    errs = await q("SELECT count(*) FROM error_log WHERE ts>now()-interval '1 day'")
    running = len([1 for k, t in POLLERS.items() if k != "builder" and not t.done()])
    txt = ("📊 آمار باتینو\n\n"
           f"👥 کاربران: {await q('SELECT count(*) FROM users')} (مسدود: {await q('SELECT count(*) FROM users WHERE banned')})\n"
           f"🆕 کاربران جدید ۲۴ساعت: {new_users}\n"
           f"💎 اشتراک فعال: {await q('SELECT count(*) FROM users WHERE plan_until>now()')}\n"
           f"🤖 ربات‌ها: {await q('SELECT count(*) FROM bots')} | فعال: {await q('SELECT count(*) FROM bots WHERE active')} | در حال اجرا: {running}\n"
           f"👥 کاربران ربات‌ها: {await q('SELECT count(*) FROM child_users')}\n"
           f"💬 پیام‌ها امروز: {await q('SELECT COALESCE(sum(messages),0) FROM daily_stats WHERE day=$1', d1)} | ۷ روز: {await q('SELECT COALESCE(sum(messages),0) FROM daily_stats WHERE day>$1', d7)}\n"
           f"🎫 تیکت باز: {await q('SELECT count(*) FROM tickets WHERE status<>$1', 'closed')}\n"
           f"🛒 خرید در انتظار: {await q('SELECT count(*) FROM purchase_requests WHERE status=$1', 'pending')}\n"
           f"⚠️ خطاهای ۲۴ساعت: {errs}")
    await show(ctx, txt, [[B("🔙", "ad")]])


async def admin_errors(ctx):
    rows = await DB.fetch("SELECT ts,source,message FROM error_log ORDER BY id DESC LIMIT 10")
    txt = "⚠️ آخرین خطاها:\n\n" + ("\n\n".join(f"{fmt_dt(r['ts'])} | {r['source']}\n{r['message'][-300:]}" for r in rows) or "— خالی —")
    await show(ctx, txt[:3900], [[B("🔙", "ad")]])


async def admin_callback(ctx, k, p):
    if k == "ad":
        return await admin_home(ctx)
    if k == "adu":
        page, size = int(p[1]), 8
        total = await DB.fetchval("SELECT count(*) FROM users")
        rows = await DB.fetch("SELECT user_id,first_name,banned FROM users ORDER BY created_at DESC LIMIT $1 OFFSET $2", size, page * size)
        nav = ([B("◀️", f"adu:{page - 1}")] if page else []) + ([B("▶️", f"adu:{page + 1}")] if (page + 1) * size < total else [])
        return await show(ctx, f"👥 کاربران ({total})", [[B(f"{'⛔' if r['banned'] else '👤'} {r['first_name'] or '—'} ({r['user_id']})", f"adun:{r['user_id']}")] for r in rows]
                          + ([nav] if nav else []) + [[B("🔙", "ad")]])
    if k == "adun":
        return await admin_user(ctx, int(p[1]))
    if k == "adb":
        u = await DB.fetchval("SELECT banned FROM users WHERE user_id=$1", int(p[1]))
        if int(p[1]) == ADMIN_ID:
            return await show(ctx, "ادمین اصلی را نمی‌توان مسدود کرد.", [[B("🔙", "adu:0")]])
        await set_ban(int(p[1]), not u)
        return await admin_user(ctx, int(p[1]))
    if k == "adg":
        await do_grant(int(p[1]), 30, PREMIUM_DEFAULT_BOTS)
        return await admin_user(ctx, int(p[1]))
    if k == "adr":
        await do_revoke(int(p[1]))
        return await admin_user(ctx, int(p[1]))
    if k == "adm":
        return await ask(ctx, "ad_msg", {"uid": int(p[1])}, "✉️ متن پیام برای کاربر:", "ad")
    if k == "adub":
        rows = await DB.fetch("SELECT id,username,active FROM bots WHERE owner_id=$1", int(p[1]))
        return await show(ctx, "🤖 ربات‌های کاربر:", [[B(f"{'🟢' if r['active'] else '🔴'} @{r['username']}", f"b:{r['id']}")] for r in rows]
                          + [[B("🔙", f"adun:{p[1]}")]])
    if k == "adbl":
        page, size = int(p[1]), 8
        total = await DB.fetchval("SELECT count(*) FROM bots")
        rows = await DB.fetch("SELECT id,username,active,owner_id FROM bots ORDER BY id DESC LIMIT $1 OFFSET $2", size, page * size)
        nav = ([B("◀️", f"adbl:{page - 1}")] if page else []) + ([B("▶️", f"adbl:{page + 1}")] if (page + 1) * size < total else [])
        return await show(ctx, f"🤖 همه ربات‌ها ({total})", [[B(f"{'🟢' if r['active'] else '🔴'} @{r['username']} · {r['owner_id']}", f"b:{r['id']}")] for r in rows]
                          + ([nav] if nav else []) + [[B("🔙", "ad")]])
    if k == "adp":
        rows = await DB.fetch("SELECT id,user_id FROM purchase_requests WHERE status='pending' ORDER BY id")
        return await show(ctx, f"🛒 درخواست‌های خرید ({len(rows)})\nبرای مدت دلخواه از /grant استفاده کنید.",
                          [[B(f"#{r['id']} · {r['user_id']}", f"adun:{r['user_id']}"), B("✅۳۰", f"adpa:{r['id']}:30"),
                            B("❌", f"adpr:{r['id']}")] for r in rows] + [[B("🔙", "ad")]])
    if k == "adpa":
        r = await DB.fetchrow("UPDATE purchase_requests SET status='approved' WHERE id=$1 AND status='pending' RETURNING user_id", int(p[1]))
        if not r:
            return await show(ctx, "این درخواست قبلاً بررسی شده.", [[B("🔙", "adp")]])
        until = await do_grant(r["user_id"], int(p[2]), PREMIUM_DEFAULT_BOTS)
        return await show(ctx, f"✅ تأیید شد. {r['user_id']} تا {fmt_dt(until)}", [[B("🔙", "adp")]])
    if k == "adpr":
        r = await DB.fetchrow("UPDATE purchase_requests SET status='rejected' WHERE id=$1 AND status='pending' RETURNING user_id", int(p[1]))
        if r:
            await API.safe_send(BUILDER_TOKEN, r["user_id"], "❌ درخواست خرید شما تأیید نشد. با پشتیبانی در تماس باشید.")
        return await show(ctx, "❌ رد شد.", [[B("🔙", "adp")]])
    if k == "adc":
        return await ask(ctx, "ad_coins", {}, "💰 مدیریت سکه\n«USER_ID AMOUNT» = کیف پول باتینو\n«BOT_PK USER_ID AMOUNT» = کاربر یک ربات\n(مقدار منفی = کسر)", "ad")
    if k == "ads":
        return await admin_stats(ctx)
    if k == "ader":
        return await admin_errors(ctx)
    if k == "adbc":
        return await show(ctx, "📢 پیام همگانی به چه کسانی؟",
                          [[B("کاربران باتینو", "adbt:0")], [B("کاربران همه ربات‌های ساخته‌شده", "adbt:-1")], [B("🔙", "ad")]])
    if k == "adbt":
        return await ask(ctx, "bc_text", {"scope": int(p[1])}, "📢 متن پیام را بفرستید:", "ad")
    if k == "adbk":
        await send_backup(manual=True)
        return await show(ctx, "💾 پشتیبان ساخته و برای شما ارسال شد.", [[B("🔙", "ad")]])
    if k == "adrs":
        rows = await DB.fetch("SELECT id,created_at,size FROM backups ORDER BY id DESC LIMIT 5")
        return await show(ctx, "♻️ بازیابی از آخرین پشتیبان‌ها (داده‌های فعلی جایگزین می‌شوند):",
                          [[B(f"#{r['id']} · {fmt_dt(r['created_at'])} · {r['size'] // 1024}KB", f"adrsc:{r['id']}")] for r in rows]
                          + [[B("📎 بازیابی از فایل JSON", "adrsf")], [B("🔙", "ad")]])
    if k == "adrsc":
        return await show(ctx, f"⚠️ بازیابی پشتیبان #{p[1]}؟ همه داده‌های فعلی جایگزین می‌شود.",
                          [[B("✅ بله", f"adrsy:{p[1]}"), B("❌ خیر", "adrs")]])
    if k == "adrsy":
        await show(ctx, "♻️ در حال بازیابی...")
        await restore_backup(int(p[1]))
        return await show(ctx, "✅ بازیابی انجام شد.", [[B("🔙", "ad")]])
    if k == "adrsf":
        return await ask(ctx, "ad_restore_file", {}, "📎 فایل JSON پشتیبان را به‌صورت فایل بفرستید.", "adrs")


async def admin_state_input(ctx, st, data, text):
    if st == "ad_msg":
        await clear_state(0, ctx.uid)
        ok = await API.safe_send(BUILDER_TOKEN, data["uid"], "📩 پیام از مدیریت باتینو:\n\n" + text[:3000])
        return await ctx.send("✅ ارسال شد." if ok else "❌ ارسال نشد.", [[B("🛠", "ad")]])
    if st == "ad_coins":
        a = text.translate(_DIG).split()
        try:
            if len(a) == 2:
                r = await DB.fetchval("UPDATE users SET coins=GREATEST(coins+$2,0) WHERE user_id=$1 RETURNING coins", int(a[0]), int(a[1]))
            elif len(a) == 3:
                r = await adjust_coins(int(a[0]), int(a[1]), int(a[2]), "admin", ctx.uid)
            else:
                raise ValueError
        except ValueError:
            return await ctx.send("❌ قالب نادرست.")
        await clear_state(0, ctx.uid)
        return await ctx.send("❌ پیدا نشد." if r is None else f"✅ موجودی جدید: {r}", [[B("🛠", "ad")]])
    if st == "ad_restore_file":
        if not ctx.document:
            return await ctx.send("❌ فایل بفرستید (یا /cancel).")
        try:
            fi = await API.call(BUILDER_TOKEN, "getFile", {"file_id": ctx.document["file_id"]})
            url = f"{API_BASE}/file/bot{BUILDER_TOKEN}/{fi['file_path']}"
            async with API.session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as r:
                payload = json.loads(await r.read())
            await clear_state(0, ctx.uid)
            await ctx.send("♻️ در حال بازیابی...")
            await do_restore(payload)
            return await ctx.send("✅ بازیابی انجام شد.")
        except Exception as e:
            return await ctx.send(f"❌ بازیابی از فایل ناموفق: {e!r}\n(دریافت فایل از API بله مستندسازی/آزمایش نشده؛ از /restore ID استفاده کنید.)")


# ───────────────────────── پشتیبان‌گیری ─────────────────────────
async def make_backup():
    tables = {}
    async with DB.acquire() as c:
        for t in BACKUP_TABLES:
            tables[t] = await c.fetchval(f"SELECT COALESCE(jsonb_agg(to_jsonb(x)),'[]'::jsonb) FROM {t} x")
    payload = json.dumps({"version": 1, "created": now().isoformat(), "tables": tables}, ensure_ascii=False)
    bid = await DB.fetchval("INSERT INTO backups(size,data) VALUES($1,$2) RETURNING id", len(payload.encode()), payload)
    await DB.execute("DELETE FROM backups WHERE id NOT IN (SELECT id FROM backups ORDER BY id DESC LIMIT 10)")
    return bid, payload


async def send_backup(manual=False):
    bid, payload = await make_backup()
    name = f"botino-backup-{bid}-{now().strftime('%Y%m%d-%H%M')}.json"
    try:
        await API.call(BUILDER_TOKEN, "sendDocument", {"chat_id": ADMIN_ID, "caption": f"💾 پشتیبان #{bid} (توکن‌ها رمزنگاری‌شده‌اند)"},
                       files={"document": (name, payload.encode())}, timeout=120)
    except BaleError as e:
        await log_error("backup-send", str(e))
        await API.safe_send(BUILDER_TOKEN, ADMIN_ID, f"💾 پشتیبان #{bid} در دیتابیس ذخیره شد اما ارسال فایل ناموفق بود: {e.desc or e.code}")


async def do_restore(payload):
    tables = payload["tables"]
    for key in list(POLLERS):
        await stop_poller(key)
    async with DB.acquire() as c:
        async with c.transaction():
            for t in reversed(BACKUP_TABLES):
                await c.execute(f"DELETE FROM {t}")
            for t in BACKUP_TABLES:
                rows = tables.get(t) or []
                if rows:
                    await c.execute(f"INSERT INTO {t} SELECT * FROM jsonb_populate_recordset(NULL::{t}, $1::jsonb)", rows)
            for t in SERIAL_TABLES:
                await c.execute(f"SELECT setval(pg_get_serial_sequence('{t}','id'), COALESCE((SELECT max(id) FROM {t}),1), "
                                f"(SELECT max(id) FROM {t}) IS NOT NULL)")
    await ensure_pollers()


async def restore_backup(bid):
    raw = await DB.fetchval("SELECT data FROM backups WHERE id=$1", bid)
    if not raw:
        raise ValueError("backup not found")
    await do_restore(json.loads(raw))


# ───────────────────────── حلقه‌های پس‌زمینه، وب‌سرور، اجرا ─────────────────────────
async def maintenance_loop():
    n = 0
    while True:
        try:
            await ensure_pollers()
            if n % 20 == 0:
                for u in await DB.fetch("SELECT user_id FROM users WHERE plan_until IS NOT NULL AND plan_until<now()"):
                    await do_revoke(u["user_id"])
                await DB.execute("DELETE FROM error_log WHERE ts<now()-interval '30 days'")
                await DB.execute("DELETE FROM broadcast_log WHERE created_at<now()-interval '90 days'")
        except asyncio.CancelledError:
            raise
        except Exception:
            await log_error("maintenance", traceback.format_exc())
        n += 1
        await asyncio.sleep(30)


async def backup_loop():
    if BACKUP_HOURS <= 0:
        return
    while True:
        await asyncio.sleep(BACKUP_HOURS * 3600)
        try:
            await send_backup()
        except asyncio.CancelledError:
            raise
        except Exception:
            await log_error("backup", traceback.format_exc())


async def web_index(request):
    return web.Response(text="Botino is running ✅")


async def web_health(request):
    ok = [k for k, t in POLLERS.items() if not t.done()]
    return web.json_response({"status": "ok", "pollers": len(ok), "builder": "builder" in ok})


async def main():
    global DB, LOCKCONN, FERNET
    if not BUILDER_TOKEN or not DATABASE_URL:
        print("BUILDER_BOT_TOKEN و DATABASE_URL باید تنظیم شوند.", file=sys.stderr, flush=True)
        sys.exit(1)
    FERNET = _make_fernet()
    API.session = aiohttp.ClientSession()
    dsn = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    ssl = "require" if os.getenv("DB_SSL", "0") == "1" else None
    DB = _Pool(await asyncpg.create_pool(dsn, min_size=1, max_size=int(os.getenv("DB_POOL_MAX", "10")),
                                         init=_init_conn, ssl=ssl))
    LOCKCONN = await asyncpg.connect(dsn, ssl=ssl)
    log.info("table prefix: %s", TABLE_PREFIX)
    async with DB.acquire() as c:
        await c.execute(SCHEMA)
    app = web.Application()
    app.router.add_get("/", web_index)
    app.router.add_get("/health", web_health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("web server on :%s", PORT)
    await ensure_pollers()
    bg = [asyncio.create_task(maintenance_loop()), asyncio.create_task(backup_loop())]
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    await stop.wait()
    log.info("shutting down")
    for t in bg:
        t.cancel()
    for key in list(POLLERS):
        await stop_poller(key)
    await runner.cleanup()
    await API.session.close()
    await DB.close()


if __name__ == "__main__":
    print("Botino starting | BUILDER_BOT_TOKEN:", "set" if BUILDER_TOKEN else "MISSING",
          "| DATABASE_URL:", "set" if DATABASE_URL else "MISSING",
          "| ENCRYPTION_KEY:", "set" if os.getenv("ENCRYPTION_KEY") else "MISSING", flush=True)
    try:
        asyncio.run(main())
    except SystemExit:
        raise
    except BaseException:
        traceback.print_exc()
        sys.stderr.flush()
        sys.exit(1)
