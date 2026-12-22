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
import gzip
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import secrets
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
SALES_CONTACT = os.getenv("SALES_CONTACT", "fazellrahimii").lstrip("@")
API_BASE = os.getenv("BALE_API_BASE", "https://tapi.bale.ai").rstrip("/")
PORT = int(os.getenv("PORT", "8080"))
BACKUP_HOURS = float(os.getenv("BACKUP_INTERVAL_HOURS", "1"))
BACKUP_CHAT_ID = int(os.getenv("BACKUP_CHAT_ID", "5801092981"))
BAD_WORDS_URL = os.getenv(
    "BAD_WORDS_URL",
    "https://raw.githubusercontent.com/fazelrahimi6470/bot-to-bale/refs/heads/main/data.json"
    "?token=GHSAT0AAAAAAESTWA6NZSW77SVBHLGSKP5A2ZDYCIA",
)
BROADCAST_DELAY = float(os.getenv("BROADCAST_DELAY", "0.08"))
MIN_CALL_INTERVAL = float(os.getenv("MIN_CALL_INTERVAL", "0.03"))
LOCK_BASE = 7_400_000
DB_HEALTH_OK = True
EMERGENCY_BACKUP = False
# کش‌های حافظه برای سرعت
BOT_CACHE: dict = {}          # bot_pk -> (ts, row)
OWNER_CACHE: dict = {}        # user_id -> (ts, row)
MENU_CACHE: dict = {}         # (bot_pk, parent) -> (ts, rows)
VAR_CACHE: dict = {}          # bot_pk -> (ts, {name:value})
STATS_BUF: dict = {}          # bot_pk -> [msgs, new]
CACHE_TTL = 30.0
MENU_TTL = 15.0

FREE_MAIN_BUTTONS = 10
FREE_SUBMENUS = 2
FREE_SUB_BUTTONS = 10
FREE_VARIABLES = 3
FREE_BROADCAST = 50
PREMIUM_BROADCAST = 20000
FREE_OPEN_TICKETS = 2
PREMIUM_DEFAULT_BOTS = 10

# لیست فحش‌ها (از URL هنگام استارت بارگذاری می‌شود)
BAD_WORDS: list[str] = []
BAD_WORDS_RE: re.Pattern | None = None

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


def plan_label(u):
    if not is_premium(u):
        return "🆓 رایگان"
    # اگر بیش از ۵۰ سال مانده باشد = همیشگی
    if u["plan_until"] and u["plan_until"] > now() + timedelta(days=365 * 50):
        return "💎 ویژه همیشگی ♾️"
    return f"💎 ویژه تا {fmt_dt(u['plan_until'])}"


def bot_limit(u):
    return int(u["bot_limit"] or PREMIUM_DEFAULT_BOTS) if is_premium(u) else 1


def kb(rows):
    return {"inline_keyboard": rows}


def B(text, data, style=None):
    """دکمه اینلاین. style: success=سبز | danger=قرمز | primary=آبی"""
    btn = {"text": text, "callback_data": data}
    if style in ("success", "danger", "primary"):
        btn["style"] = style
    return btn


def U(text, url, style=None):
    btn = {"text": text, "url": url}
    if style in ("success", "danger", "primary"):
        btn["style"] = style
    return btn


def C(text, copy_text, style=None):
    """دکمه کپی متن (copy_text) — در کلاینت‌های پشتیبانی‌کننده مستقیم کپی می‌شود."""
    btn = {"text": text, "copy_text": {"text": str(copy_text)[:256]}}
    if style in ("success", "danger", "primary"):
        btn["style"] = style
    return btn


def KB(text, style=None):
    """دکمه کیبورد معمولی (پایین صفحه). style مثل B."""
    btn = {"text": text}
    if style in ("success", "danger", "primary"):
        btn["style"] = style
    return btn


def pairs(btns, n=2):
    return [btns[i:i + n] for i in range(0, len(btns), n)]


def _compile_bad_words(words: list[str]):
    global BAD_WORDS, BAD_WORDS_RE
    cleaned = []
    for w in words:
        w = str(w).strip().lower()
        if w and len(w) >= 2:
            cleaned.append(w)
    BAD_WORDS = sorted(set(cleaned), key=len, reverse=True)
    if BAD_WORDS:
        # مرز کلمه برای فارسی/انگلیسی؛ فحش‌های ترکیبی هم پوشش داده شوند
        parts = [re.escape(w) for w in BAD_WORDS]
        BAD_WORDS_RE = re.compile("|".join(parts), re.IGNORECASE)
    else:
        BAD_WORDS_RE = None
    log.info("bad words loaded: %d", len(BAD_WORDS))


def contains_bad_word(text: str) -> bool:
    if not text or not BAD_WORDS_RE:
        return False
    return bool(BAD_WORDS_RE.search(text.lower().translate(_DIG)))


async def load_bad_words():
    """بارگذاری لیست فحش از GitHub هنگام دیپلوی/استارت."""
    global BAD_WORDS, BAD_WORDS_RE
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.get(BAD_WORDS_URL) as r:
                if r.status != 200:
                    log.warning("bad words URL status %s", r.status)
                    return
                raw = await r.text()
        data = json.loads(raw)
        words = []
        if isinstance(data, list):
            words = data
        elif isinstance(data, dict):
            for key in ("words", "bad_words", "insults", "swear", "data", "list"):
                if key in data and isinstance(data[key], list):
                    words = data[key]
                    break
            if not words:
                # هر مقدار رشته‌ای در دیکشنری
                for v in data.values():
                    if isinstance(v, list):
                        words.extend(v)
                    elif isinstance(v, str):
                        words.append(v)
        _compile_bad_words(words)
    except Exception as e:
        log.warning("load_bad_words failed: %s", e)


def reject_bad(text: str) -> str | None:
    """اگر متن فحش داشت پیام خطا برمی‌گرداند؛ وگرنه None."""
    if contains_bad_word(text):
        return "🚫 استفاده از کلمات نامناسب مجاز نیست. لطفاً متن را اصلاح کنید."
    return None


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
                        form.add_field(str(k), v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
                    for field, info in files.items():
                        # (filename, bytes|BytesIO) یا (filename, bytes|BytesIO, content_type)
                        if len(info) == 3:
                            fname, content, ctype = info
                        else:
                            fname, content = info
                            ctype = "application/octet-stream"
                        if isinstance(content, (bytes, bytearray)):
                            content = io.BytesIO(content)
                        form.add_field(field, content, filename=fname, content_type=ctype)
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
            desc = data.get("description", "") or ""
            # آپلود فایل گاهی موقتاً fail می‌شود؛ دوباره تلاش کن
            if attempt < retries - 1 and (
                code == 429 or code >= 500 or "upload" in desc.lower() or "file" in desc.lower()
            ):
                await asyncio.sleep(min(float(ra or (2 * (attempt + 1))), 30))
                continue
            raise BaleError(code, desc, ra)

    async def safe(self, token, method, payload=None, **kw):
        try:
            return await self.call(token, method, payload, **kw)
        except BaleError:
            return None

    async def send(self, token, chat_id, text, rows=None):
        p = {"chat_id": chat_id, "text": (text or "—")[:4000]}
        if rows:
            p["reply_markup"] = rows if isinstance(rows, dict) else kb(rows)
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
_ALL_TABLES = ["user_quizzes", "quiz_answers", "users", "purchase_requests", "bots", "menu_items", "bot_commands", "bot_variables", "child_users",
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

# اسکیما فشرده + مهاجرت ستون‌ها + ایندکس‌های مسیر داغ
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(user_id BIGINT PRIMARY KEY,first_name TEXT DEFAULT '',username TEXT DEFAULT '',banned BOOLEAN DEFAULT FALSE,coins BIGINT DEFAULT 0,plan_until TIMESTAMPTZ,bot_limit INT DEFAULT 1,created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS purchase_requests(id SERIAL PRIMARY KEY,user_id BIGINT,status TEXT DEFAULT 'pending',created_at TIMESTAMPTZ DEFAULT now(),days INT DEFAULT 30);
CREATE TABLE IF NOT EXISTS bots(id SERIAL PRIMARY KEY,owner_id BIGINT NOT NULL,token_enc TEXT NOT NULL,bot_id BIGINT UNIQUE NOT NULL,name TEXT,username TEXT,active BOOLEAN DEFAULT FALSE,status TEXT DEFAULT 'stopped',last_ok TIMESTAMPTZ,last_error TEXT,start_text TEXT DEFAULT 'سلام {first_name}! به ربات من خوش آمدید.',daily_reward INT DEFAULT 10,referral_reward INT DEFAULT 20,template TEXT,created_at TIMESTAMPTZ DEFAULT now(),force_join BOOLEAN DEFAULT FALSE,force_channel TEXT DEFAULT '',force_text TEXT DEFAULT '',antispam BOOLEAN DEFAULT TRUE,ticket_subjects TEXT DEFAULT E'عمومی\nفنی\nمالی\nسایر',min_withdraw INT DEFAULT 10000);
CREATE TABLE IF NOT EXISTS menu_items(id SERIAL PRIMARY KEY,bot_pk INT REFERENCES bots(id) ON DELETE CASCADE,parent_id INT REFERENCES menu_items(id) ON DELETE CASCADE,label TEXT,kind TEXT DEFAULT 'text',response TEXT DEFAULT '',pos INT DEFAULT 0,glass BOOLEAN DEFAULT FALSE,color TEXT DEFAULT '',send_mode TEXT DEFAULT 'all');
CREATE TABLE IF NOT EXISTS bot_commands(bot_pk INT REFERENCES bots(id) ON DELETE CASCADE,command TEXT,response TEXT,PRIMARY KEY(bot_pk,command));
CREATE TABLE IF NOT EXISTS bot_variables(bot_pk INT REFERENCES bots(id) ON DELETE CASCADE,name TEXT,value TEXT,PRIMARY KEY(bot_pk,name));
CREATE TABLE IF NOT EXISTS child_users(bot_pk INT REFERENCES bots(id) ON DELETE CASCADE,user_id BIGINT,first_name TEXT DEFAULT '',username TEXT DEFAULT '',banned BOOLEAN DEFAULT FALSE,coins BIGINT DEFAULT 0,score INT DEFAULT 0,referral_count INT DEFAULT 0,referred_by BIGINT,welcomed BOOLEAN DEFAULT FALSE,unreachable BOOLEAN DEFAULT FALSE,streak INT DEFAULT 0,last_daily DATE,joined_at TIMESTAMPTZ DEFAULT now(),last_seen TIMESTAMPTZ DEFAULT now(),cur_menu INT DEFAULT 0,PRIMARY KEY(bot_pk,user_id));
CREATE TABLE IF NOT EXISTS transactions(id BIGSERIAL PRIMARY KEY,bot_pk INT,from_id BIGINT,to_id BIGINT,amount BIGINT,kind TEXT,created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS tickets(id SERIAL PRIMARY KEY,bot_pk INT NOT NULL DEFAULT 0,user_id BIGINT,subject TEXT,status TEXT DEFAULT 'open',priority TEXT DEFAULT 'normal',created_at TIMESTAMPTZ DEFAULT now(),updated_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS ticket_messages(id BIGSERIAL PRIMARY KEY,ticket_id INT REFERENCES tickets(id) ON DELETE CASCADE,sender TEXT,text TEXT,created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS notes(id SERIAL PRIMARY KEY,bot_pk INT,user_id BIGINT,text TEXT,created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS user_state(scope INT,user_id BIGINT,state TEXT,data JSONB DEFAULT '{}'::jsonb,PRIMARY KEY(scope,user_id));
CREATE TABLE IF NOT EXISTS broadcasts(id SERIAL PRIMARY KEY,scope INT,owner_id BIGINT,text TEXT,text_hash TEXT,status TEXT DEFAULT 'running',total INT DEFAULT 0,sent INT DEFAULT 0,failed INT DEFAULT 0,skipped INT DEFAULT 0,created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS broadcast_log(bc_id INT,bot_pk INT,user_id BIGINT,ok BOOLEAN,text_hash TEXT,created_at TIMESTAMPTZ DEFAULT now(),PRIMARY KEY(bc_id,bot_pk,user_id));
CREATE TABLE IF NOT EXISTS daily_stats(bot_pk INT,day DATE,messages INT DEFAULT 0,new_users INT DEFAULT 0,PRIMARY KEY(bot_pk,day));
CREATE TABLE IF NOT EXISTS error_log(id BIGSERIAL PRIMARY KEY,ts TIMESTAMPTZ DEFAULT now(),source TEXT,message TEXT);
CREATE TABLE IF NOT EXISTS backups(id SERIAL PRIMARY KEY,created_at TIMESTAMPTZ DEFAULT now(),size INT,data TEXT);
CREATE TABLE IF NOT EXISTS user_quizzes(id SERIAL PRIMARY KEY,bot_pk INT,creator_id BIGINT,title TEXT,questions JSONB DEFAULT '[]'::jsonb,status TEXT DEFAULT 'draft',created_at TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS quiz_answers(id SERIAL PRIMARY KEY,quiz_id INT,user_id BIGINT,name TEXT,answers JSONB DEFAULT '[]'::jsonb,score INT DEFAULT 0,total INT DEFAULT 0,created_at TIMESTAMPTZ DEFAULT now(),UNIQUE(quiz_id,user_id));
CREATE TABLE IF NOT EXISTS withdrawals(id SERIAL PRIMARY KEY,bot_pk INT REFERENCES bots(id) ON DELETE CASCADE,user_id BIGINT,amount BIGINT,method TEXT,details TEXT,status TEXT DEFAULT 'pending',created_at TIMESTAMPTZ DEFAULT now());
ALTER TABLE bots ADD COLUMN IF NOT EXISTS force_join BOOLEAN DEFAULT FALSE;
ALTER TABLE bots ADD COLUMN IF NOT EXISTS force_channel TEXT DEFAULT '';
ALTER TABLE bots ADD COLUMN IF NOT EXISTS force_text TEXT DEFAULT '';
ALTER TABLE bots ADD COLUMN IF NOT EXISTS antispam BOOLEAN DEFAULT TRUE;
ALTER TABLE bots ADD COLUMN IF NOT EXISTS ticket_subjects TEXT DEFAULT E'عمومی\nفنی\nمالی\nسایر';
ALTER TABLE bots ADD COLUMN IF NOT EXISTS min_withdraw INT DEFAULT 10000;
ALTER TABLE menu_items ADD COLUMN IF NOT EXISTS glass BOOLEAN DEFAULT FALSE;
ALTER TABLE menu_items ADD COLUMN IF NOT EXISTS color TEXT DEFAULT '';
ALTER TABLE menu_items ADD COLUMN IF NOT EXISTS send_mode TEXT DEFAULT 'all';
ALTER TABLE child_users ADD COLUMN IF NOT EXISTS cur_menu INT DEFAULT 0;
ALTER TABLE purchase_requests ADD COLUMN IF NOT EXISTS days INT DEFAULT 30;
CREATE INDEX IF NOT EXISTS idx_menu_bot_parent ON menu_items(bot_pk,parent_id);
CREATE INDEX IF NOT EXISTS idx_child_bot_user ON child_users(bot_pk,user_id);
CREATE INDEX IF NOT EXISTS idx_child_bot_coins ON child_users(bot_pk,coins DESC) WHERE NOT banned;
CREATE INDEX IF NOT EXISTS idx_state_scope_user ON user_state(scope,user_id);
CREATE INDEX IF NOT EXISTS idx_tickets_bot_user ON tickets(bot_pk,user_id);
CREATE INDEX IF NOT EXISTS idx_tickets_bot_status ON tickets(bot_pk,status);
CREATE INDEX IF NOT EXISTS idx_tx_bot ON transactions(bot_pk,created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notes_bot_user ON notes(bot_pk,user_id);
CREATE INDEX IF NOT EXISTS idx_bots_owner_active ON bots(owner_id) WHERE active;
CREATE INDEX IF NOT EXISTS idx_wd_bot_status ON withdrawals(bot_pk,status);
CREATE INDEX IF NOT EXISTS idx_daily_bot_day ON daily_stats(bot_pk,day);
"""

BACKUP_TABLES = ["users", "purchase_requests", "bots", "menu_items", "bot_commands", "bot_variables",
                 "child_users", "transactions", "tickets", "ticket_messages", "notes", "daily_stats",
                 "user_quizzes", "quiz_answers", "withdrawals"]
SERIAL_TABLES = ["purchase_requests", "bots", "menu_items", "transactions", "tickets",
                 "ticket_messages", "notes", "user_quizzes", "quiz_answers", "withdrawals"]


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
    await DB.execute(
        "INSERT INTO user_state(scope,user_id,state,data) VALUES($1,$2,$3,$4) "
        "ON CONFLICT(scope,user_id) DO UPDATE SET state=$3,data=$4",
        scope, uid, state, data or {})


async def clear_state(scope, uid):
    await DB.execute("DELETE FROM user_state WHERE scope=$1 AND user_id=$2", scope, uid)


def cache_invalidate_bot(pk):
    BOT_CACHE.pop(pk, None)
    for k in list(MENU_CACHE):
        if k[0] == pk:
            MENU_CACHE.pop(k, None)
    VAR_CACHE.pop(pk, None)


async def get_bot_cached(pk):
    t = time.monotonic()
    hit = BOT_CACHE.get(pk)
    if hit and t - hit[0] < CACHE_TTL:
        return hit[1]
    row = await DB.fetchrow("SELECT * FROM bots WHERE id=$1", pk)
    if row:
        BOT_CACHE[pk] = (t, row)
    return row


async def get_owner_cached(uid):
    t = time.monotonic()
    hit = OWNER_CACHE.get(uid)
    if hit and t - hit[0] < CACHE_TTL:
        return hit[1]
    row = await DB.fetchrow("SELECT * FROM users WHERE user_id=$1", uid)
    if row:
        OWNER_CACHE[uid] = (t, row)
    return row


async def get_menu_cached(pk, parent):
    key = (pk, parent or 0)
    t = time.monotonic()
    hit = MENU_CACHE.get(key)
    if hit and t - hit[0] < MENU_TTL:
        return hit[1]
    rows = await DB.fetch(
        "SELECT * FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2 ORDER BY pos,id",
        pk, parent)
    MENU_CACHE[key] = (t, rows)
    return rows


async def get_vars_cached(pk):
    t = time.monotonic()
    hit = VAR_CACHE.get(pk)
    if hit and t - hit[0] < CACHE_TTL:
        return hit[1]
    d = {r["name"]: r["value"] for r in await DB.fetch("SELECT name,value FROM bot_variables WHERE bot_pk=$1", pk)}
    VAR_CACHE[pk] = (t, d)
    return d


def bump_stats_buf(bot_pk, msgs=0, new=0):
    b = STATS_BUF.setdefault(bot_pk, [0, 0])
    b[0] += msgs
    b[1] += new


async def flush_stats_buf():
    items = list(STATS_BUF.items())
    STATS_BUF.clear()
    day = tehran_today()
    for pk, (msgs, neu) in items:
        if not (msgs or neu):
            continue
        try:
            await DB.execute(
                "INSERT INTO daily_stats(bot_pk,day,messages,new_users) VALUES($1,$2,$3,$4) "
                "ON CONFLICT(bot_pk,day) DO UPDATE SET messages=daily_stats.messages+$3,new_users=daily_stats.new_users+$4",
                pk, day, msgs, neu)
        except Exception as e:
            await log_error("stats-flush", str(e))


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
    "account": "👤 حساب کاربری", "calc": "🧮 ماشین‌حساب", "dice": "🎲 تاس", "coin": "🪙 شیر یا خط",
    "guess": "🔢 حدس عدد", "rps": "✂️ سنگ‌کاغذقیچی (ویژه)", "slot": "🎰 اسلات (ویژه)",
    "quiz": "❓ آزمون", "quiz_top": "🏆 رتبه آزمون", "make_quiz": "🧩 ساخت آزمون من", "my_quizzes": "📋 آزمون‌های من",
    "font": "🔤 فونت‌ساز", "date": "📅 تاریخ و ساعت", "random": "🎯 عدد تصادفی", "counter": "🔢 شمارنده متن",
    "password": "🔐 رمزساز", "quote": "💬 جمله انگیزشی", "bot_info": "📊 آمار ربات",
    "note_add": "📝 یادداشت جدید", "note_list": "📒 یادداشت‌ها", "note_clear": "🗑 حذف همه یادداشت‌ها",
    "tk_new": "🎫 تیکت جدید", "tk_list": "📋 پیگیری تیکت", "tk_msg": "✉️ پیام به مدیر",
    "wallet": "👛 کیف پول", "daily": "🎁 جایزه روزانه", "referral": "🔗 دعوت دوستان",
    "top": "🥇 برترین‌ها (سکه)", "ref_top": "👥 برترین دعوت‌کنندگان", "other_bots": "🤖 ربات‌های دیگر ما",
    "earn": "💰 کسب درآمد", "withdraw": "💸 درخواست برداشت",
    "myid": "🆔 نمایش آیدی من", "shuffle": "🔀 بهم‌ریختن متن", "b64": "📦 Base64",
}
PREMIUM_FEATURES = {"rps", "slot"}


def _f(k, color=""):
    d = {"label": FEATURES[k], "kind": "f:" + k}
    if color:
        d["color"] = color
    return d


TEMPLATES = {
    "calc": {"title": "🧮 ماشین‌حساب", "start": "سلام {first_name}! 🧮 به ماشین‌حساب خوش آمدید.",
             "items": [_f("calc", "g"), {"label": "ℹ️ راهنما", "kind": "text", "color": "b",
                                    "response": "چهار عمل اصلی: + - * /\nدرصد: 20% از 150\nتوان: 2^10\nریشه: sqrt(81) یا root(27,3)"},
                       _f("account", "b")]},
    "dice": {"title": "🎲 تاس و سرگرمی", "start": "سلام {first_name}! 🎲 بیا بازی کنیم.",
             "items": [_f("dice", "g"), _f("coin", "b"), _f("guess", "g"), _f("account", "b")],
             "premium_items": [_f("rps", "r"), _f("slot", "r")]},
    "quiz": {"title": "❓ آزمون و اطلاعات عمومی", "start": "سلام {first_name}! ❓ آماده آزمون هستی؟",
             "items": [_f("quiz", "g"), _f("quiz_top", "b"), _f("make_quiz", "g"), _f("my_quizzes", "b"), _f("account", "b")]},
    "notes": {"title": "📝 یادداشت‌برداری", "start": "سلام {first_name}! 📝 یادداشت‌هایت را اینجا نگه دار.",
              "items": [_f("note_add", "g"), _f("note_list", "b"), _f("note_clear", "r"), _f("account", "b")]},
    "support": {"title": "🎧 پشتیبانی", "start": "سلام {first_name}! 🎧 چطور می‌توانیم کمک کنیم؟",
                "items": [_f("tk_new", "g"), _f("tk_list", "b"), _f("tk_msg", "b"), _f("account", "b")]},
    "font": {"title": "🔤 فونت‌ساز", "start": "سلام {first_name}! 🔤 متنت را به فونت‌های زیبا تبدیل کن.",
             "items": [_f("font", "g"), _f("account", "b")]},
    "earn": {"title": "💰 کسب درآمد", "start": "سلام {first_name}! 💰 با دعوت دوستان درآمد کسب کنید.\n\nهر دعوت موفق: {referral_reward} تومان",
             "items": [_f("earn", "g"), _f("referral", "b"), _f("withdraw", "r"), _f("ref_top", "b"), _f("account", "b")],
             "defaults": {"referral_reward": 1000, "min_withdraw": 10000, "daily_reward": 0}},
    "tools": {"title": "🛠 جعبه‌ابزار", "start": "سلام {first_name}! 🛠 ابزارهای کاربردی در اختیار شماست.",
              "items": [_f("calc", "g"), _f("font", "b"), _f("password", "g"), _f("counter", "b"),
                        _f("random", "g"), _f("date", "b"), _f("myid", "g"), _f("shuffle", "b"),
                        _f("b64", "g"), _f("account", "b")]},
    "fun": {"title": "🎉 سرگرمی کامل", "start": "سلام {first_name}! 🎉 آماده تفریح هستی؟",
            "items": [_f("dice", "g"), _f("coin", "b"), _f("guess", "g"), _f("quote", "b"),
                      _f("quiz", "g"), _f("account", "b")],
            "premium_items": [_f("rps", "r"), _f("slot", "r")]},
    "channel": {"title": "📢 ربات کانال/عضویت", "start": "سلام {first_name}!\nبرای دسترسی کامل عضو کانال شو و دکمه زیر را بزن.",
                "items": [
                    {"label": "✅ عضو شدم", "kind": "text", "color": "g",
                     "response": "عالی! حالا می‌تونی از منو استفاده کنی 🌟"},
                    {"label": "ℹ️ درباره ما", "kind": "text", "color": "b",
                     "response": "به ربات رسمی ما خوش آمدید.\nبرای ارتباط از پشتیبانی استفاده کنید."},
                    _f("tk_new", "b"), _f("account", "b")],
                "defaults": {}},
    "shop": {"title": "🛒 فروشگاهی ساده", "start": "سلام {first_name}! 🛒 به فروشگاه خوش آمدید.",
             "items": [
                 {"label": "🛍 محصولات", "kind": "text", "color": "g",
                  "response": "لیست محصولات:\n۱) محصول نمونه — قیمت توافقی\n۲) برای سفارش به پشتیبانی پیام دهید"},
                 {"label": "💳 نحوه پرداخت", "kind": "text", "color": "b",
                  "response": "پرداخت از طریق پاکت هدیه یا کارت‌به‌کارت انجام می‌شود.\nپس از پرداخت رسید را به پشتیبانی بفرستید."},
                 _f("tk_new", "r"), _f("tk_list", "b"), _f("account", "b")]},
    "motivation": {"title": "💬 انگیزشی", "start": "سلام {first_name}! 💬 یک جمله انگیزشی بگیر و روزت را بساز.",
                   "items": [_f("quote", "g"), _f("daily", "b"), _f("account", "b")],
                   "defaults": {"daily_reward": 5}},
}

BUILTIN_VARS = {"user_id", "first_name", "username", "coins", "balance", "level", "rank", "referral_count", "score",
                "streak", "bot_users", "bot_messages", "bot_today_messages", "bot_new_today", "bot_name",
                "bot_username", "date", "time", "jdate", "referral_link", "daily_reward", "referral_reward",
                "open_tickets", "notes_count"}
VAR_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
TK_SUBJECTS = ["عمومی", "فنی", "مالی", "سایر"]
TK_STATUS = {"open": "🟢 باز", "answered": "🔵 پاسخ داده شد", "closed": "⚫ بسته"}

POLLERS: dict = {}
START_LOCK = asyncio.Lock()
SPAM: dict = {}
BC_TASKS: dict = {}


def display_name(r):
    return r["first_name"] or (("@" + r["username"]) if r["username"] else str(r["user_id"]))


# ───────────────────────── ابزارهای جدید ─────────────────────────
# days=0 یعنی همیشگی (lifetime)
PRICES = [
    (30, "۱ ماهه", "۱۵,۰۰۰"),
    (90, "۳ ماهه", "۴۵,۰۰۰"),
    (365, "۱ ساله", "۱۷۵,۰۰۰"),
    (0, "همیشگی ♾️", "۵۰۰,۰۰۰"),
]
MSG_SEP = "\n⸻\n"
PAYMENT_GUIDE = (
    "💳 روش پرداخت:\n"
    "۱) پاکت هدیه به @{contact}\n"
    "۲) کارت‌به‌کارت (جزئیات را از @{contact} بگیرید)\n\n"
    "پس از پرداخت، درخواست را ثبت کنید یا به @{contact} رسید بفرستید."
)
BACK_LABEL, HOME_LABEL, PANEL_LABEL = "🔙 بازگشت", "🏠 منوی اصلی", "🛠 پنل مدیریت"
# فقط سه رنگ: قرمز / سبز / آبی
COLOR_PREFIX = {"r": "🔴 ", "g": "🟢 ", "b": "🔵 "}
COLOR_STYLE = {"r": "danger", "g": "success", "b": "primary", "": None}
COLOR_NAMES = {
    "r": "🔴 قرمز", "g": "🟢 سبز", "b": "🔵 آبی", "": "⚪ پیش‌فرض",
}
DEFAULT_FORCE_TEXT = "برای استفاده از ربات ابتدا در کانال ما عضو شوید و سپس دکمه «✅ عضو شدم» را بزنید."
OTHER_BOTS = ("🤖 *ربات‌های دیگر ما*\n\n⭐ *دکمه شیشه ای ساز استار*\n@Glass_star_bot\n\n"
              "🧮 *ماشین حساب مهندسی*\n@Calculator5bot\n\n✊ *سنگ کاغذ قیچی*\n@MyGameTest_bot\n\n"
              "🧬*شبیه‌ساز زندگی*\n@Shabihsaz_zendegi_bot")
RATE_LINKS = {
    "bazoo": "https://ble.ir/BazooStoreBot?start=rate_Botino_roBot",
    "dumbbell": "https://ble.ir/dumbbellbot?start=kit_Botino_roBot",
}
QUOTES = ["هر روز یک قدم کوچک، در پایان سال یک مسیر بزرگ است.", "شکست یعنی یک تجربه‌ی تازه، نه پایان راه.",
          "امروز را بساز؛ فردا از آن تشکر می‌کند.", "پیشرفت یعنی هر روز کمی بهتر از دیروز.",
          "آرام ولی بی‌وقفه برو؛ مهم ادامه دادن است.", "کار بزرگ با شروعی کوچک و ادامه‌ای مداوم ساخته می‌شود.",
          "به خودت فرصت بده؛ هیچ‌کس یک‌شبه استاد نشده است.", "تمرکز کن روی کاری که امروز می‌توانی انجام دهی.",
          "سختی‌ها موقتی‌اند، ولی چیزی که یاد می‌گیری می‌ماند.", "شروع کن؛ کامل شدنش را بعداً درست می‌کنی."]
MEMBER_CACHE: dict = {}
FJ_WARNED: set = set()
SPAMS: dict = {}


def disp(i):
    """برچسب دکمه با ایموجی رنگی."""
    return COLOR_PREFIX.get(i["color"] or "", "") + i["label"]


def item_style(i):
    """style واقعی API برای دکمه منو."""
    return COLOR_STYLE.get(i.get("color") or "", None)


def split_msgs(r):
    return [m for m in (r or "").split(MSG_SEP) if m.strip()]


def spam_state(key, limit=8, window=10.0, ban=30.0):
    """None = عادی ، 'warn' = اولین بار محدود شد (یک بار پیام بده) ، 'drop' = ۳۰ ثانیه سکوت کامل"""
    if len(SPAMS) > 20000:
        SPAMS.clear()
    st = SPAMS.setdefault(key, {"dq": deque(maxlen=limit), "until": 0.0})
    t = time.monotonic()
    if t < st["until"]:
        return "drop"
    st["dq"].append(t)
    if len(st["dq"]) >= limit and t - st["dq"][0] < window:
        st["until"] = t + ban
        st["dq"].clear()
        return "warn"
    return None


def g2j(gy, gm, gd):
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + (365 * gy) + ((gy2 + 3) // 4) - ((gy2 + 99) // 100) + ((gy2 + 399) // 400) + gd + g_d_m[gm - 1]
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd


def tehran_now():
    return now() + timedelta(hours=3, minutes=30)


def norm_channel(t):
    t = t.strip()
    m = re.search(r"(?:ble\.ir|bale\.ai)/([A-Za-z0-9_]+)", t)
    if m:
        return "@" + m.group(1)
    if re.fullmatch(r"-?\d{5,}", t):
        return t
    t = t.lstrip("@")
    return "@" + t if re.fullmatch(r"[A-Za-z0-9_]{3,}", t) else ""


def parse_channels(raw):
    """لیست کانال‌ها از متن (هر خط یا جدا با کاما/فاصله)."""
    out, seen = [], set()
    for part in re.split(r"[\n,،]+", raw or ""):
        ch = norm_channel(part)
        if ch and ch not in seen:
            seen.add(ch)
            out.append(ch)
    return out


def channels_text(bot):
    return "\n".join(parse_channels(bot.get("force_channel") or ""))


async def get_subjects(scope):
    if scope == 0:
        return TK_SUBJECTS
    r = await DB.fetchval("SELECT ticket_subjects FROM bots WHERE id=$1", scope)
    return [x.strip() for x in (r or "").split("\n") if x.strip()] or TK_SUBJECTS


# ----- فونت‌ساز -----
def _shift(s, up, low, dig=None, exc=None):
    out = []
    for ch in s:
        if exc and ch in exc:
            out.append(exc[ch])
        elif "A" <= ch <= "Z" and up:
            out.append(chr(up + ord(ch) - 65))
        elif "a" <= ch <= "z" and low:
            out.append(chr(low + ord(ch) - 97))
        elif "0" <= ch <= "9" and dig:
            out.append(chr(dig + ord(ch) - 48))
        else:
            out.append(ch)
    return "".join(out)


_DS = {"C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ", "R": "ℝ", "Z": "ℤ"}
_IT = {"h": "ℎ"}
_SC = dict(zip("abcdefghijklmnopqrstuvwxyz", "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ"))
_UD = dict(zip("abcdefghijklmnopqrstuvwxyz", "ɐqɔpǝɟƃɥᴉɾʞlɯuodbɹsʇnʌʍxʎz"))
_NOJOIN = set("اآأإدذرزژوءةۀ")
_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _circled(s):
    out = []
    for ch in s:
        if "A" <= ch <= "Z":
            out.append(chr(0x24B6 + ord(ch) - 65))
        elif "a" <= ch <= "z":
            out.append(chr(0x24D0 + ord(ch) - 97))
        elif "1" <= ch <= "9":
            out.append(chr(0x2460 + ord(ch) - 49))
        elif ch == "0":
            out.append("⓪")
        else:
            out.append(ch)
    return "".join(out)


def _kashida(s):
    out = []
    for i, ch in enumerate(s):
        out.append(ch)
        nx = s[i + 1] if i + 1 < len(s) else ""
        if "\u0600" <= ch <= "\u06FF" and ch.isalpha() and ch not in _NOJOIN and nx and nx.isalpha() \
                and "\u0600" <= nx <= "\u06FF":
            out.append("ـ")
    return "".join(out)


FONT_STYLES = [
    lambda s: _shift(s, 0x1D400, 0x1D41A, 0x1D7CE),
    lambda s: _shift(s, 0x1D434, 0x1D44E, None, _IT),
    lambda s: _shift(s, 0x1D5D4, 0x1D5EE, 0x1D7EC),
    lambda s: _shift(s, 0x1D608, 0x1D622),
    lambda s: _shift(s, 0x1D63C, 0x1D656),
    lambda s: _shift(s, 0x1D4D0, 0x1D4EA),
    lambda s: _shift(s, 0x1D56C, 0x1D586),
    lambda s: _shift(s, 0x1D538, 0x1D552, 0x1D7D8, _DS),
    lambda s: _shift(s, 0x1D670, 0x1D68A, 0x1D7F6),
    _circled,
    lambda s: _shift(s, 0xFF21, 0xFF41, 0xFF10),
    lambda s: "".join(_SC.get(c, c) for c in s.lower()),
    lambda s: "".join(_UD.get(c, c) for c in reversed(s.lower())),
    lambda s: "".join(c + "\u0336" for c in s),
    lambda s: "".join(c + "\u0332" for c in s),
    lambda s: "".join(c + "\u0489" for c in s) if False else s,
]
PERSIAN_STYLES = [
    _kashida,
    lambda s: _kashida(s).translate(_FA),
    lambda s: "✨ " + s + " ✨",
    lambda s: "『" + s + "』",
    lambda s: "꧁" + s + "꧂",
    lambda s: "「" + " ".join(s) + "」",
    lambda s: "•°¤*(¯`★´¯)*¤° " + s + " °¤*(¯´★`¯)*¤°•",
    lambda s: "🌹 " + s + " 🌹",
]


def font_all(text):
    text = text.strip()[:60]
    res, seen = [], set()
    has_lat = bool(re.search(r"[A-Za-z0-9]", text))
    has_fa = bool(re.search(r"[\u0600-\u06FF]", text))
    fns = (FONT_STYLES if has_lat else []) + (PERSIAN_STYLES if has_fa or not has_lat else [])
    for fn in fns:
        try:
            r = fn(text)
        except Exception:
            continue
        if r and r != text and r not in seen:
            seen.add(r)
            res.append(r)
    return "🔤 نتیجه (روی هر خط بزنید و کپی کنید):\n\n" + "\n\n".join(res) if res else "❌ متنی برای تبدیل پیدا نشد."


async def missing_channels(bot, token, uid):
    """کانال‌هایی که کاربر عضو نیست. خالی = همه اوکی. از کش استفاده می‌کند."""
    chs = parse_channels(bot.get("force_channel") or "")
    if not chs:
        return []
    ck = (bot["id"], uid)
    if time.monotonic() - MEMBER_CACHE.get(ck, -1e9) < 120:
        return []
    miss = []
    for ch in chs:
        try:
            r = await API.call(token, "getChatMember", {"chat_id": ch, "user_id": uid}, retries=1)
            if not r or r.get("status") not in ("member", "administrator", "creator", "owner"):
                miss.append(ch)
        except BaleError as e:
            warn_key = (bot["id"], ch)
            if warn_key not in FJ_WARNED:
                FJ_WARNED.add(warn_key)
                await API.safe_send(token, bot["owner_id"],
                                    f"⚠️ بررسی عضویت در {ch} ناموفق بود. ربات را ادمین آن کانال کنید. — {e.desc or e.code}")
            await log_error(f"forcejoin:{bot['id']}:{ch}", str(e))
    if not miss:
        MEMBER_CACHE[ck] = time.monotonic()
    return miss


async def is_member(bot, token, uid):
    return not await missing_channels(bot, token, uid)


async def check_bot_admin(token, bot_id, ch):
    """آیا ربات ادمین کانال است؟"""
    try:
        r = await API.call(token, "getChatMember", {"chat_id": ch, "user_id": bot_id}, retries=1)
        return bool(r and r.get("status") in ("administrator", "creator", "owner"))
    except BaleError:
        return False


# ───────────────────────── متغیرها ─────────────────────────
async def render(text, ctx):
    if not text:
        return text or ""
    names = set(VAR_RE.findall(text))
    if not names:
        return text
    bot = ctx.bot
    bot_pk, uid = bot["id"], ctx.uid
    cu = getattr(ctx, "cu", None)
    if cu is None:
        cu = await DB.fetchrow("SELECT coins,referral_count,score,streak FROM child_users WHERE bot_pk=$1 AND user_id=$2", bot_pk, uid)
    coins = cu["coins"] if cu else 0
    t = tehran_now()
    jy, jm, jd = g2j(t.year, t.month, t.day)
    vals = {
        "user_id": uid, "first_name": (ctx.frm or {}).get("first_name") or "",
        "username": (ctx.frm or {}).get("username") or "", "coins": coins, "balance": coins,
        "level": coins // 100 + 1, "referral_count": cu["referral_count"] if cu else 0,
        "score": cu["score"] if cu else 0, "streak": cu["streak"] if cu else 0,
        "bot_name": bot["name"], "bot_username": bot["username"], "date": t.strftime("%Y-%m-%d"),
        "time": t.strftime("%H:%M"), "jdate": f"{jy}/{jm:02d}/{jd:02d}",
        "daily_reward": bot["daily_reward"], "referral_reward": bot["referral_reward"],
        "referral_link": f"https://ble.ir/{bot['username']}?start=ref_{uid}",
    }
    if "rank" in names:
        vals["rank"] = 1 + await DB.fetchval(
            "SELECT count(*) FROM child_users WHERE bot_pk=$1 AND NOT banned AND coins>$2", bot_pk, coins)
    if "bot_users" in names:
        vals["bot_users"] = await DB.fetchval("SELECT count(*) FROM child_users WHERE bot_pk=$1", bot_pk)
    if "bot_messages" in names:
        vals["bot_messages"] = await DB.fetchval("SELECT COALESCE(sum(messages),0) FROM daily_stats WHERE bot_pk=$1", bot_pk)
    if "bot_today_messages" in names or "bot_new_today" in names:
        r = await DB.fetchrow("SELECT messages,new_users FROM daily_stats WHERE bot_pk=$1 AND day=$2", bot_pk, tehran_today())
        vals["bot_today_messages"] = r["messages"] if r else 0
        vals["bot_new_today"] = r["new_users"] if r else 0
    if "open_tickets" in names:
        vals["open_tickets"] = await DB.fetchval(
            "SELECT count(*) FROM tickets WHERE bot_pk=$1 AND user_id=$2 AND status<>'closed'", bot_pk, uid)
    if "notes_count" in names:
        vals["notes_count"] = await DB.fetchval("SELECT count(*) FROM notes WHERE bot_pk=$1 AND user_id=$2", bot_pk, uid)
    for k, v in (await get_vars_cached(bot_pk)).items():
        vals.setdefault(k, v)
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
    head = "🆕 تیکت جدید" if new else "💬 پیام جدید در تیکت"
    if scope == 0:
        await API.safe_send(BUILDER_TOKEN, ADMIN_ID, f"{head} #{tid} (باتینو)\n👤 {user_label}\n\n{text[:1500]}",
                            [[B("🎫 مشاهده و پاسخ", f"sv:{tid}")]])
        return
    b = await DB.fetchrow("SELECT owner_id,username,token_enc FROM bots WHERE id=$1", scope)
    if not b:
        return
    # تیکت‌ها در پیوی همان ربات برای مدیر ارسال می‌شود
    await API.safe_send(dec(b["token_enc"]), b["owner_id"], f"{head} #{tid}\n👤 {user_label}\n\n{text[:1500]}",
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
        subs = await get_subjects(scope)
        return await send("موضوع تیکت را انتخاب کنید:", [[B(x[:40], f"ts:{i}")] for i, x in enumerate(subs)])
    if k == "ts":
        subs = await get_subjects(scope)
        await set_state(scope, uid, "tk_msg", {"subject": subs[min(int(p[0]), len(subs) - 1)], "tid": None})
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
    bad = reject_bad(text)
    if bad:
        return await ctx.send(bad)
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
    parent = parent or None
    pk = ctx.bot["id"]
    items = await get_menu_cached(pk, parent)
    normal_items = [i for i in items if not i["glass"] and i["kind"] != "url"]
    glass = [i for i in items if i["glass"] or i["kind"] == "url"]
    rows = pairs([KB(disp(i)[:60], item_style(i)) for i in normal_items])
    if parent:
        rows.append([KB(BACK_LABEL, "danger"), KB(HOME_LABEL, "primary")])
    elif ctx.is_owner:
        rows.append([KB(PANEL_LABEL, "primary")])
    if not rows:
        rows = [[KB(HOME_LABEL, "primary")]]
    # cur_menu را در پس‌زمینه بنویس تا پاسخ کند نشود
    asyncio.create_task(DB.execute(
        "UPDATE child_users SET cur_menu=$3 WHERE bot_pk=$1 AND user_id=$2", pk, ctx.uid, parent or 0))
    text = header or "👇 یکی از گزینه‌ها را انتخاب کنید:"
    if not items and not parent:
        text = (header + "\n\n" if header else "") + "این ربات هنوز منویی ندارد."
    await c_send(ctx, text, {"keyboard": rows, "resize_keyboard": True})
    if glass:
        g = []
        for i in glass:
            st = item_style(i)
            if i["kind"] == "url":
                g.append([U(disp(i), i["response"], st)])
            else:
                g.append([B(disp(i), f"m:{i['id']}", st)])
        await c_send(ctx, "🔘 دکمه‌های شیشه‌ای:", g)


async def find_item(pk, cur, text):
    # اول منوی جاری از کش، بعد ریشه
    for parent in (cur or None, None):
        for r in await get_menu_cached(pk, parent):
            if not r["glass"] and r["kind"] != "url" and disp(r) == text:
                return r
    return None


async def open_item(ctx, item):
    kind = item["kind"]
    if kind == "url":
        return await c_send(ctx, f"🔗 {item['label']}\n{item['response']}")
    if kind.startswith("f:"):
        return await run_feature(ctx, kind[2:], None)
    raw_parts = split_msgs(item["response"])
    mode = (item.get("send_mode") or "all").lower()
    if mode == "random" and raw_parts:
        raw_parts = [random.choice(raw_parts)]
    parts = [await render(m, ctx) for m in raw_parts]
    # زیرمنو؟
    n = await DB.fetchval("SELECT count(*) FROM menu_items WHERE parent_id=$1", item["id"])
    if n:
        for t in parts[:-1]:
            await c_send(ctx, t)
        return await show_child_menu(ctx, item["id"], parts[-1] if parts else None)
    for t in parts or ["—"]:
        await c_send(ctx, t)


def panel_ctx(ctx, mid=None, msg=None):
    p = Ctx(token=ctx.token, chat=ctx.chat, uid=ctx.uid, frm=ctx.frm, scope=0, mid=mid, user=ctx.owner, prem=ctx.prem,
            admin=False, msg=msg, document=None, ss=-ctx.bot["id"], panel=ctx.bot["id"])
    p.send = lambda t, rows=None: API.safe_send(p.token, p.chat, t, rows)
    return p


async def child_start(ctx, cu, payload):
    bot = ctx.bot
    await clear_state(bot["id"], ctx.uid)
    if cu["inserted"] and payload.startswith("ref_"):
        await handle_referral(ctx, payload[4:])
    if not ctx.prem:  # پلن رایگان: در هر /start آیدی سازنده نمایش داده می‌شود
        await c_send(ctx, WELCOME.replace("@BOT_USERNAME", "@" + (bot["username"] or "")))
    await DB.execute("UPDATE child_users SET welcomed=TRUE WHERE bot_pk=$1 AND user_id=$2", bot["id"], ctx.uid)
    await show_child_menu(ctx, None, await render(bot["start_text"], ctx))
    if payload.startswith("quiz_") and payload[5:].isdigit():
        await uq_begin(ctx, int(payload[5:]))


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
    await API.safe_send(ctx.token, inviter, f"🎉 یک نفر با لینک شما عضو شد! +{reward} تومان")


async def child_callback(ctx, data):
    p = data.split(":")
    k = p[0]
    bot, pk, uid = ctx.bot, ctx.bot["id"], ctx.uid
    if k == "m":
        iid = int(p[1])
        if iid == 0:
            return await show_child_menu(ctx, None, "🏠 منوی اصلی")
        item = await DB.fetchrow("SELECT * FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
        if not item:
            return await c_send(ctx, "⚠️ این گزینه دیگر وجود ندارد.")
        return await open_item(ctx, item)
    if k == "fj":
        MEMBER_CACHE.pop((bot["id"], uid), None)
        if bot["force_join"] and parse_channels(bot.get("force_channel") or "") and not await is_member(bot, ctx.token, uid):
            miss = await missing_channels(bot, ctx.token, uid) or parse_channels(bot["force_channel"])
            rows = []
            for ch in miss:
                if ch.startswith("@"):
                    rows.append([U(f"📢 عضویت در {ch}", f"https://ble.ir/{ch[1:]}", "success")])
            rows.append([B("✅ عضو شدم — بررسی مجدد", "fj", "success")])
            return await c_send(ctx, "⚠️ هنوز در همه کانال‌ها عضو نشده‌اید:\n" + "\n".join(f"• {c}" for c in miss), rows)
        return await show_child_menu(ctx, None, await render(bot["start_text"], ctx))
    if k == "pclose" and ctx.is_owner:
        return await show_child_menu(ctx, None, "🏠 منوی اصلی")
    if k == "f":
        return await run_feature(ctx, p[1], p[2] if len(p) > 2 else None)
    if k == "q":
        return await quiz_answer(ctx, int(p[1]), int(p[2]))
    if k.startswith("uq"):
        return await uq_callback(ctx, k, p)
    if k in ("tn", "ts", "tl", "tv", "ta", "tc", "to", "tdone"):
        return await ticket_user_ui(ctx, k, p[1:])
    if k == "nd":
        await DB.execute("DELETE FROM notes WHERE id=$1 AND bot_pk=$2 AND user_id=$3", int(p[1]), pk, uid)
        return await c_send(ctx, "🗑 یادداشت حذف شد.")
    if ctx.is_owner:  # پنل مدیریت داخل خود ربات
        return await builder_callback(panel_ctx(ctx, mid=ctx.mid), data)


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
                                 f"🎁 پاداش هر دعوت: {bot['referral_reward']} تومان",
                            [[B("👥 جدول رتبه‌بندی", "f:ref_top", "primary")]])
    if feat == "earn":
        cu = await DB.fetchrow("SELECT * FROM child_users WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        link = f"https://ble.ir/{bot['username']}?start=ref_{uid}"
        min_w = bot.get("min_withdraw") or 10000
        return await c_send(ctx,
                            f"💰 پنل کسب درآمد\n\n"
                            f"💵 موجودی: {cu['coins']} تومان\n"
                            f"👥 دعوت‌های موفق: {cu['referral_count']}\n"
                            f"🎁 پاداش هر دعوت: {bot['referral_reward']} تومان\n"
                            f"💸 حداقل برداشت: {min_w} تومان\n\n"
                            f"🔗 لینک دعوت شما:\n{link}",
                            [[B("🔗 کپی لینک / دعوت", "f:referral", "success"),
                              B("💸 درخواست برداشت", "f:withdraw", "danger")],
                             [B("👥 برترین دعوت‌کنندگان", "f:ref_top", "primary")]])
    if feat == "withdraw":
        cu = await DB.fetchrow("SELECT coins FROM child_users WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        min_w = bot.get("min_withdraw") or 10000
        if (cu["coins"] or 0) < min_w:
            return await c_send(ctx, f"❌ موجودی شما ({cu['coins']} تومان) کمتر از حداقل برداشت ({min_w} تومان) است.")
        return await c_send(ctx,
                            f"💸 درخواست برداشت\nموجودی: {cu['coins']} تومان\nحداقل: {min_w} تومان\n\n"
                            "روش دریافت را انتخاب کنید:",
                            [[B("💳 کارت‌به‌کارت", "f:wd_card", "success"),
                              B("🎁 پاکت هدیه", "f:wd_gift", "primary")],
                             [B("🔙", "f:earn", "primary")]])
    if feat == "wd_card":
        await set_state(pk, uid, "wd_card")
        return await c_send(ctx, "💳 شماره کارت و نام صاحب کارت را بفرستید.\nمثال:\n6037999...\nعلی محمدی\n\n(لغو: /cancel)")
    if feat == "wd_gift":
        await set_state(pk, uid, "wd_gift")
        return await c_send(ctx, "🎁 آیدی کاربری که پاکت هدیه برای او ارسال شود را بفرستید "
                                 "(یوزرنیم یا شناسه عددی).\n\n(لغو: /cancel)")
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
    if feat == "account":
        cu = await DB.fetchrow("SELECT * FROM child_users WHERE bot_pk=$1 AND user_id=$2", pk, uid)
        rank = 1 + await DB.fetchval("SELECT count(*) FROM child_users WHERE bot_pk=$1 AND NOT banned AND coins>$2",
                                     pk, cu["coins"])
        fr = ctx.frm or {}
        un = "@" + fr["username"] if fr.get("username") else "—"
        return await c_send(ctx, "👤 حساب کاربری\n\n"
                                 f"نام: {fr.get('first_name', '')}\nیوزرنیم: {un}\n🆔 شناسه: {uid}\n"
                                 f"🪙 سکه: {cu['coins']}\n⭐ سطح: {cu['coins'] // 100 + 1}\n🏅 رتبه: {rank}\n"
                                 f"🏆 امتیاز آزمون: {cu['score']}\n👥 دعوت‌ها: {cu['referral_count']}\n"
                                 f"📅 عضویت: {fmt_dt(cu['joined_at'])}",
                            [[B("🎁 جایزه روزانه", "f:daily"), B("💸 انتقال", "f:transfer")],
                             [B("📜 تاریخچه", "f:history"), B("🔗 دعوت دوستان", "f:referral")]])
    if feat == "font":
        await set_state(pk, uid, "font")
        return await c_send(ctx, "🔤 متن خود را بفرستید (فارسی یا انگلیسی). برای خروج یکی از دکمه‌های منو یا /cancel:")
    if feat == "date":
        t = tehran_now()
        jy, jm, jd = g2j(t.year, t.month, t.day)
        return await c_send(ctx, f"📅 شمسی: {jy}/{jm:02d}/{jd:02d}\n🗓 میلادی: {t.strftime('%Y-%m-%d')}\n🕒 ساعت (تهران): {t.strftime('%H:%M')}")
    if feat == "random":
        await set_state(pk, uid, "rand")
        return await c_send(ctx, "🎯 کمترین و بیشترین عدد را بفرستید. مثال: 1 100")
    if feat == "counter":
        await set_state(pk, uid, "count")
        return await c_send(ctx, "🔢 متن را بفرستید تا حروف، کلمات و خطوط آن شمرده شود:")
    if feat == "password":
        al = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#$%&*"
        pw = ["".join(secrets.choice(al) for _ in range(n)) for n in (10, 14, 18)]
        return await c_send(ctx, "🔐 رمزهای پیشنهادی:\n\n" + "\n".join(pw), [[B("🔄 دوباره", "f:password")]])
    if feat == "quote":
        return await c_send(ctx, "💬 " + random.choice(QUOTES), [[B("🔄 بعدی", "f:quote")]])
    if feat == "bot_info":
        return await c_send(ctx, await render("📊 آمار ربات {bot_name} (@{bot_username})\n👥 کاربران: {bot_users}\n"
                                              "💬 پیام‌ها: {bot_messages}\n📈 پیام امروز: {bot_today_messages}\n"
                                              "🆕 کاربر جدید امروز: {bot_new_today}", ctx))
    if feat == "other_bots":
        return await c_send(ctx, OTHER_BOTS)
    if feat == "myid":
        fr = ctx.frm or {}
        name = (fr.get("first_name") or "") + ((" " + fr["last_name"]) if fr.get("last_name") else "")
        name = name.strip() or "—"
        un = ("@" + fr["username"]) if fr.get("username") else "—"
        kind = "🤖 ربات" if fr.get("is_bot") else "👤 کاربر"
        await set_state(pk, uid, "myid")
        rows = [
            [C("📋 کپی آیدی", str(uid), "success"), C("📋 کپی نام", name, "primary")],
        ]
        if fr.get("username"):
            rows.append([C("📋 کپی یوزرنیم", fr["username"], "primary")])
        rows.append([B("❌ لغو", "f:account", "danger")])
        return await c_send(ctx,
                            f"🆔 اطلاعات شما\n"
                            f"نوع: {kind}\n"
                            f"آیدی: `{uid}`\n"
                            f"نام: {name}\n"
                            f"یوزرنیم: {un}\n\n"
                            "📩 پیام هر کاربر، ربات یا کانال را فوروارد کنید تا مشخصاتش را بگویم.\n"
                            "(لغو: /cancel)",
                            rows)
    if feat == "shuffle":
        await set_state(pk, uid, "shuffle")
        return await c_send(ctx, "🔀 متن خود را بفرستید تا حروف/کلمات آن به‌هم ریخته شود:")
    if feat == "b64":
        await set_state(pk, uid, "b64")
        return await c_send(ctx, "📦 متن را بفرستید:\n• اگر متن عادی باشد → Base64 می‌شود\n• اگر Base64 باشد → رمزگشایی می‌شود")
    if feat == "make_quiz":
        return await uq_new(ctx)
    if feat == "my_quizzes":
        return await uq_list(ctx)
    await c_send(ctx, "⚠️ این قابلیت پشتیبانی نمی‌شود.")


async def finish_withdraw(ctx, method, details):
    """ثبت درخواست برداشت و کسر موجودی."""
    bot, pk, uid = ctx.bot, ctx.bot["id"], ctx.uid
    await clear_state(pk, uid)
    cu = await DB.fetchrow("SELECT coins FROM child_users WHERE bot_pk=$1 AND user_id=$2", pk, uid)
    min_w = bot.get("min_withdraw") or 10000
    amount = cu["coins"] or 0
    if amount < min_w:
        return await c_send(ctx, f"❌ موجودی کمتر از حداقل برداشت ({min_w} تومان) است.")
    # کسر موجودی تا زمان تأیید/رد ادمین
    await adjust_coins(pk, uid, -amount, "withdraw_hold")
    wid = await DB.fetchval(
        "INSERT INTO withdrawals(bot_pk,user_id,amount,method,details) VALUES($1,$2,$3,$4,$5) RETURNING id",
        pk, uid, amount, method, details[:500])
    name = (ctx.frm or {}).get("first_name") or ""
    un = (ctx.frm or {}).get("username") or ""
    await API.safe_send(ctx.token, bot["owner_id"],
                        f"💸 درخواست برداشت #{wid}\n👤 {name} (@{un})\n🆔 {uid}\n"
                        f"💰 {amount} تومان\nروش: {method}\n{details}",
                        [[B("👁 مشاهده", f"wdv:{pk}:{wid}", "primary")]])
    return await c_send(ctx, f"✅ درخواست برداشت #{wid} ثبت شد.\nمبلغ: {amount} تومان\nروش: {method}\n"
                             "پس از بررسی مدیر نتیجه اعلام می‌شود.")


def extract_forward_info(msg):
    """
    از پیام فورواردشده مشخصات مبدأ را برمی‌گرداند:
    {kind, id, name, username, text} یا None
    """
    if not msg:
        return None

    def pack(kind, eid, name, username=None):
        name = (name or "").strip() or "—"
        un = ("@" + username) if username else "—"
        lines = [
            "🔎 مشخصات مبدأ فوروارد",
            f"نوع: {kind}",
            f"آیدی: `{eid}`" if eid is not None else "آیدی: — (در دسترس نیست)",
            f"نام: {name}",
            f"یوزرنیم: {un}",
        ]
        return {
            "kind": kind,
            "id": str(eid) if eid is not None else None,
            "name": name if name != "—" else None,
            "username": username,
            "text": "\n".join(lines),
        }

    # API کلاسیک — کاربر / ربات
    ff = msg.get("forward_from")
    if ff and ff.get("id"):
        kind = "🤖 ربات" if ff.get("is_bot") else "👤 کاربر"
        name = f"{ff.get('first_name') or ''} {ff.get('last_name') or ''}".strip()
        return pack(kind, ff["id"], name, ff.get("username"))

    # API کلاسیک — کانال / گروه
    fc = msg.get("forward_from_chat")
    if fc and fc.get("id"):
        ctype = {"channel": "📢 کانال", "supergroup": "👥 سوپرگروه",
                 "group": "👥 گروه", "private": "👤 خصوصی"}.get(fc.get("type"), "💬 چت")
        return pack(ctype, fc["id"], fc.get("title") or "", fc.get("username"))

    # API جدید forward_origin
    fo = msg.get("forward_origin") or msg.get("forward_from_origin") or {}
    otype = fo.get("type")
    if otype == "user" and (fo.get("sender_user") or {}).get("id"):
        u = fo["sender_user"]
        kind = "🤖 ربات" if u.get("is_bot") else "👤 کاربر"
        name = f"{u.get('first_name') or ''} {u.get('last_name') or ''}".strip()
        return pack(kind, u["id"], name, u.get("username"))
    if otype == "channel" and (fo.get("chat") or {}).get("id"):
        ch = fo["chat"]
        return pack("📢 کانال", ch["id"], ch.get("title") or "", ch.get("username"))
    if otype == "chat":
        ch = fo.get("sender_chat") or fo.get("chat") or {}
        if ch.get("id"):
            ctype = {"channel": "📢 کانال", "supergroup": "👥 سوپرگروه",
                     "group": "👥 گروه"}.get(ch.get("type"), "💬 چت")
            return pack(ctype, ch["id"], ch.get("title") or "", ch.get("username"))
    if otype == "hidden_user" or msg.get("forward_sender_name"):
        name = fo.get("sender_user_name") or msg.get("forward_sender_name") or "ناشناس"
        return pack("👤 کاربر (مخفی)", None, name, None)
    if msg.get("forward_date") or msg.get("is_automatic_forward"):
        return pack("❓ فوروارد (محدود)", None, "نامشخص", None)
    return None


def myid_copy_rows(info):
    """دکمه‌های کپی آیدی / نام / یوزرنیم."""
    rows = []
    row = []
    if info.get("id"):
        row.append(C("📋 کپی آیدی", info["id"], "success"))
    if info.get("name"):
        row.append(C("📋 کپی نام", info["name"], "primary"))
    if row:
        rows.append(row)
    if info.get("username"):
        rows.append([C("📋 کپی یوزرنیم", info["username"], "primary")])
    rows.append([B("🔁 فوروارد بعدی", "f:myid", "success")])
    return rows


async def child_state_input(ctx, st, data, text):
    bot, pk, uid = ctx.bot, ctx.bot["id"], ctx.uid
    # فیلتر فحش برای ورودی‌های آزاد کاربر
    if st in ("note_add", "contact", "uq_title", "uq_q", "tk_msg") and text:
        bad = reject_bad(text)
        if bad:
            return await c_send(ctx, bad)
    if st == "myid":
        info = extract_forward_info(ctx.msg)
        if info:
            return await c_send(ctx,
                                info["text"] + "\n\n📩 پیام دیگری فوروارد کنید یا /cancel",
                                myid_copy_rows(info))
        # اگر خودش پیام داد (فوروارد نبود) باز هم آیدی خودش را با دکمه کپی بده
        fr = ctx.frm or {}
        name = f"{fr.get('first_name') or ''} {fr.get('last_name') or ''}".strip() or "—"
        self_info = {
            "kind": "🤖 ربات" if fr.get("is_bot") else "👤 کاربر",
            "id": str(uid),
            "name": name if name != "—" else None,
            "username": fr.get("username"),
            "text": (f"⚠️ این پیام فوروارد نبود — مشخصات خود شما:\n"
                     f"نوع: {'🤖 ربات' if fr.get('is_bot') else '👤 کاربر'}\n"
                     f"آیدی: `{uid}`\nنام: {name}\n"
                     f"یوزرنیم: {'@' + fr['username'] if fr.get('username') else '—'}"),
        }
        return await c_send(ctx,
                            self_info["text"] + "\n\n📩 برای گرفتن آیدی دیگران، پیامشان را فوروارد کنید.",
                            myid_copy_rows(self_info))
    if st == "wd_card":
        lines = [x.strip() for x in text.split("\n") if x.strip()]
        card = re.sub(r"\D", "", text.translate(_DIG))
        if len(card) < 12:
            return await c_send(ctx, "❌ شماره کارت معتبر بفرستید (همراه نام صاحب کارت).\nمثال:\n6037...1234\nعلی محمدی")
        name = ""
        for ln in lines:
            if re.search(r"[آ-یA-Za-z]", ln) and not re.fullmatch(r"[\d\s\-]+", ln.translate(_DIG)):
                name = ln
                break
        if not name:
            parts = text.translate(_DIG).split()
            name = " ".join(p for p in parts if not re.fullmatch(r"\d+", p))
        if not name:
            return await c_send(ctx, "❌ نام صاحب کارت را هم بنویسید.")
        return await finish_withdraw(ctx, "کارت‌به‌کارت", f"کارت: {card}\nصاحب کارت: {name}")
    if st == "wd_gift":
        target = text.strip().lstrip("@")
        if not target or len(target) < 3:
            return await c_send(ctx, "❌ یک آیدی معتبر بفرستید (مثلاً username یا شناسه عددی).")
        detail = f"آیدی گیرنده پاکت: {target}" if target.isdigit() else f"آیدی گیرنده پاکت: @{target}"
        return await finish_withdraw(ctx, "پاکت هدیه", detail)
    if st == "shuffle":
        words = text.split()
        if len(words) > 1:
            random.shuffle(words)
            out = " ".join(words)
        else:
            chars = list(text)
            random.shuffle(chars)
            out = "".join(chars)
        return await c_send(ctx, f"🔀 نتیجه:\n{out}")
    if st == "b64":
        t = text.strip()
        try:
            # اگر base64 معتبر بود رمزگشایی کن
            pad = "=" * (-len(t) % 4)
            decoded = base64.b64decode(t + pad, validate=False).decode("utf-8")
            if decoded and all(c.isprintable() or c in "\n\r\t" for c in decoded):
                return await c_send(ctx, f"📦 رمزگشایی:\n{decoded[:3500]}")
        except Exception:
            pass
        enc = base64.b64encode(t.encode("utf-8")).decode("ascii")
        return await c_send(ctx, f"📦 Base64:\n{enc}")
    if st == "calc":
        return await c_send(ctx, calc(text))
    if st == "font":
        return await c_send(ctx, font_all(text))
    if st == "rand":
        a = text.translate(_DIG).split()
        try:
            lo, hi = int(a[0]), int(a[1])
            if lo > hi or hi - lo > 10 ** 12:
                raise ValueError
        except (ValueError, IndexError):
            return await c_send(ctx, "❌ مثال: 1 100")
        return await c_send(ctx, f"🎯 {random.randint(lo, hi)}")
    if st == "count":
        nospace = len(re.sub(r"\s", "", text))
        return await c_send(ctx, "🔢 حروف: %d\nبدون فاصله: %d\nکلمات: %d\nخطوط: %d"
                            % (len(text), nospace, len(text.split()), len(text.splitlines())))
    if st in ("uq_title", "uq_q"):
        return await uq_state(ctx, st, data, text)
    if st in ("quiz", "uq_take"):
        return await c_send(ctx, "👆 با دکمه‌های زیر سؤال پاسخ بدهید.")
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
        await API.safe_send(ctx.token, bot["owner_id"],
                            f"📨 پیام از کاربر {name} ({uid}):\n\n{text[:2000]}",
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
    bump_stats_buf(bot_pk, msgs, new)


async def child_text(ctx, text, cu):
    bot, pk, uid = ctx.bot, ctx.bot["id"], ctx.uid
    if text.startswith("/"):
        parts = text.split(None, 1)
        cmd = parts[0][1:].split("@")[0].lower()
        arg = parts[1] if len(parts) > 1 else ""
        if cmd == "start":
            return await child_start(ctx, cu, arg)
        if cmd == "cancel":
            await clear_state(pk, uid)
            if ctx.is_owner:
                await clear_state(-pk, uid)
            return await show_child_menu(ctx, cu["cur_menu"] or None, "❎ لغو شد.")
        if cmd == "admin" and ctx.is_owner:
            await clear_state(-pk, uid)
            return await bot_panel(panel_ctx(ctx), pk)
        r = await DB.fetchval("SELECT response FROM bot_commands WHERE bot_pk=$1 AND command=$2", pk, cmd)
        if r is not None:
            for m in split_msgs(r) or ["—"]:
                await c_send(ctx, await render(m, ctx))
            return
        if cmd == "menu":
            return await show_child_menu(ctx, None)
        if cmd in ("wallet", "daily", "top", "referral"):
            return await run_feature(ctx, cmd, None)
        return await c_send(ctx, "❔ دستور نامعتبر است. /menu")
    cur = cu["cur_menu"] or 0
    special = None
    if text == BACK_LABEL:
        special = await DB.fetchval("SELECT parent_id FROM menu_items WHERE id=$1", cur) if cur else None
    elif text == HOME_LABEL:
        special = None
    elif text == PANEL_LABEL and ctx.is_owner:
        await clear_state(pk, uid)
        await clear_state(-pk, uid)
        return await bot_panel(panel_ctx(ctx), pk)
    else:
        item = await find_item(pk, cur, text)
        if item:
            await clear_state(pk, uid)
            if ctx.is_owner:
                await clear_state(-pk, uid)
            return await open_item(ctx, item)
        special = -1
    if special != -1:  # دکمه بازگشت / منوی اصلی
        await clear_state(pk, uid)
        return await show_child_menu(ctx, special)
    if ctx.is_owner:
        pst, pdata = await get_state(-pk, uid)
        if pst:
            return await builder_state_input(panel_ctx(ctx, msg=ctx.msg), pst, pdata, text)
    st, sd = await get_state(pk, uid)
    if st:
        return await child_state_input(ctx, st, sd, text)
    await show_child_menu(ctx, cur or None)


async def child_handler(bot_pk, token, upd):
    bot = await get_bot_cached(bot_pk)
    # اگر کش قدیمی active=False بود، یک‌بار از DB تازه بخوان
    if bot and not bot["active"]:
        bot = await DB.fetchrow("SELECT * FROM bots WHERE id=$1", bot_pk)
        if bot:
            BOT_CACHE[bot_pk] = (time.monotonic(), bot)
    if not bot or not bot["active"]:
        return
    owner = await get_owner_cached(bot["owner_id"])
    if not owner or owner["banned"]:
        return
    cq, msg = upd.get("callback_query"), upd.get("message")
    text = data = mid = None
    if cq:
        frm = cq.get("from") or {}
        m = cq.get("message") or {}
        chat_id = (m.get("chat") or {}).get("id") or frm.get("id")
        data, mid = cq.get("data") or "", m.get("message_id")
    elif msg:
        frm = msg.get("from") or {}
        if (msg.get("chat") or {}).get("type") not in (None, "private"):
            return
        chat_id = msg["chat"]["id"]
        text = msg.get("text")
    else:
        return
    uid = frm.get("id")
    if not uid or frm.get("is_bot"):
        return
    is_owner = uid == bot["owner_id"]
    if bot["antispam"] and not is_owner:
        r = spam_state((bot_pk, uid))
        if r == "drop":
            return
        if r == "warn":
            await API.safe_send(token, chat_id, "⏳ تعداد پیام‌های شما زیاد است؛ تا ۳۰ ثانیه ربات پاسخی نمی‌دهد.")
            return
    cu = await DB.fetchrow(
        "INSERT INTO child_users(bot_pk,user_id,first_name,username) VALUES($1,$2,$3,$4) "
        "ON CONFLICT(bot_pk,user_id) DO UPDATE SET first_name=EXCLUDED.first_name,"
        "username=EXCLUDED.username,last_seen=now(),unreachable=FALSE "
        "RETURNING *, (xmax = 0) AS inserted",
        bot_pk, uid, frm.get("first_name") or "", frm.get("username") or "")
    bump_stats_buf(bot_pk, 1, 1 if cu["inserted"] else 0)
    if cu["banned"]:
        return
    ctx = Ctx(bot=bot, owner=owner, prem=is_premium(owner), token=token, chat=chat_id, uid=uid, frm=frm,
              scope=bot_pk, is_owner=is_owner, mid=mid, msg=msg)
    ctx.cu = cu
    ctx.send = lambda t, rows=None: c_send(ctx, t, rows)
    # جواب کال‌بک را هم‌زمان با پردازش بفرست
    ans_task = None
    if cq:
        ans_task = asyncio.create_task(API.safe(token, "answerCallbackQuery", {"callback_query_id": cq.get("id")}))
    if bot["force_join"] and parse_channels(bot.get("force_channel") or "") and not is_owner:
        if not (cq and (data or "").startswith("fj")):
            miss = await missing_channels(bot, token, uid)
            if miss:
                rows = []
                for ch in miss:
                    if ch.startswith("@"):
                        rows.append([U(f"📢 عضویت در {ch}", f"https://ble.ir/{ch[1:]}", "success")])
                rows.append([B("✅ عضو شدم — بررسی مجدد", "fj", "success")])
                txt = (bot["force_text"] or DEFAULT_FORCE_TEXT) + "\n\n📌 کانال‌های لازم:\n" + "\n".join(f"• {c}" for c in miss)
                if ans_task:
                    await ans_task
                return await c_send(ctx, txt, rows)
            MEMBER_CACHE[(bot["id"], uid)] = time.monotonic()
    if cq:
        if ans_task:
            await ans_task
        return await child_callback(ctx, data)
    if text is None:
        st, sd = await get_state(bot_pk, uid)
        # حالت نمایش آیدی: فوروارد عکس/فایل/بدون متن هم قبول شود
        if st == "myid":
            return await child_state_input(ctx, st, sd, "")
        if st:
            await c_send(ctx, "⚠️ فقط پیام متنی پشتیبانی می‌شود.")
        return
    await child_text(ctx, text.strip(), cu)


# ───────────────────────── آزمون‌ساز کاربری ─────────────────────────
MAX_Q = 30


async def uq_new(ctx):
    pk, uid = ctx.bot["id"], ctx.uid
    n = await DB.fetchval("SELECT count(*) FROM user_quizzes WHERE bot_pk=$1 AND creator_id=$2", pk, uid)
    if n >= (20 if ctx.prem else 5):
        return await c_send(ctx, "⚠️ به سقف تعداد آزمون رسیده‌اید. از «آزمون‌های من» یکی را حذف کنید.")
    await set_state(pk, uid, "uq_title")
    await c_send(ctx, "🧩 ساخت آزمون\n\nعنوان آزمون را بفرستید (لغو: /cancel):")


async def uq_state(ctx, st, data, text):
    pk, uid = ctx.bot["id"], ctx.uid
    if st == "uq_title":
        qid = await DB.fetchval("INSERT INTO user_quizzes(bot_pk,creator_id,title) VALUES($1,$2,$3) RETURNING id",
                                pk, uid, text[:100])
        await set_state(pk, uid, "uq_q", {"qz": qid, "step": "text"})
        return await c_send(ctx, "❓ متن سؤال ۱ را بفرستید:")
    qid, step = data.get("qz"), data.get("step")
    z = await DB.fetchrow("SELECT * FROM user_quizzes WHERE id=$1 AND creator_id=$2 AND bot_pk=$3", qid, uid, pk)
    if not z:
        await clear_state(pk, uid)
        return await c_send(ctx, "⚠️ آزمون پیدا نشد.")
    if step == "text":
        await set_state(pk, uid, "uq_q", {"qz": qid, "step": "opts", "q": text[:300]})
        return await c_send(ctx, "گزینه‌ها را بفرستید؛ هر گزینه در یک خط (۲ تا ۶ گزینه):")
    if step == "opts":
        opts = [o.strip()[:60] for o in text.split("\n") if o.strip()]
        if not 2 <= len(opts) <= 6:
            return await c_send(ctx, "❌ بین ۲ تا ۶ گزینه، هر کدام در یک خط بفرستید.")
        await set_state(pk, uid, "uq_q", {"qz": qid, "step": "correct", "q": data["q"], "o": opts})
        return await c_send(ctx, "✅ شماره گزینه‌ی درست را بفرستید (از 1 تا " + str(len(opts)) + "):")
    if step == "correct":
        v = text.translate(_DIG).strip()
        if not v.isdigit() or not 1 <= int(v) <= len(data["o"]):
            return await c_send(ctx, "❌ شماره نامعتبر است.")
        qs = list(z["questions"]) + [{"q": data["q"], "o": data["o"], "c": int(v) - 1}]
        await DB.execute("UPDATE user_quizzes SET questions=$2 WHERE id=$1", qid, qs)
        await clear_state(pk, uid)
        rows = ([[B("➕ سؤال بعدی", f"uqn:{qid}")]] if len(qs) < MAX_Q else []) + [[B("✅ پایان و انتشار", f"uqf:{qid}")]]
        return await c_send(ctx, f"✅ سؤال {len(qs)} ثبت شد.", rows)


def uq_link(ctx, qid):
    return f"https://ble.ir/{ctx.bot['username']}?start=quiz_{qid}"


async def uq_list(ctx):
    rows = await DB.fetch("SELECT id,title,status FROM user_quizzes WHERE bot_pk=$1 AND creator_id=$2 ORDER BY id DESC LIMIT 20",
                          ctx.bot["id"], ctx.uid)
    if not rows:
        return await c_send(ctx, "هنوز آزمونی نساخته‌اید.", [[B("🧩 ساخت آزمون", "f:make_quiz")]])
    st = {"open": "🟢", "closed": "🔴", "draft": "📝"}
    await c_send(ctx, "📋 آزمون‌های شما:", [[B(f"{st.get(r['status'], '')} #{r['id']} {r['title'][:30]}", f"uqv:{r['id']}")] for r in rows]
                 + [[B("🧩 ساخت آزمون جدید", "f:make_quiz")]])


async def uq_own(ctx, qid):
    return await DB.fetchrow("SELECT * FROM user_quizzes WHERE id=$1 AND creator_id=$2 AND bot_pk=$3", qid, ctx.uid, ctx.bot["id"])


async def uq_ask(ctx, z, i):
    q = z["questions"][i]
    await c_send(ctx, f"❓ سؤال {i + 1} از {len(z['questions'])}\n\n{q['q']}",
                 [[B(o, f"uqa:{z['id']}:{i}:{j}")] for j, o in enumerate(q["o"])])


async def uq_begin(ctx, qid):
    pk, uid = ctx.bot["id"], ctx.uid
    z = await DB.fetchrow("SELECT * FROM user_quizzes WHERE id=$1 AND bot_pk=$2", qid, pk)
    if not z or z["status"] != "open" or not z["questions"]:
        return await c_send(ctx, "⚠️ این آزمون وجود ندارد یا بسته شده است.")
    if z["creator_id"] == uid:
        return await c_send(ctx, f"این آزمون خودتان است. لینک را برای دیگران بفرستید:\n{uq_link(ctx, qid)}")
    done = await DB.fetchrow("SELECT score,total FROM quiz_answers WHERE quiz_id=$1 AND user_id=$2", qid, uid)
    if done:
        return await c_send(ctx, f"شما قبلاً در این آزمون شرکت کرده‌اید: {done['score']} از {done['total']}")
    await set_state(pk, uid, "uq_take", {"qz": qid, "i": 0, "a": []})
    await c_send(ctx, f"📝 آزمون «{z['title']}» شروع شد. موفق باشید!")
    await uq_ask(ctx, z, 0)


async def uq_callback(ctx, k, p):
    pk, uid = ctx.bot["id"], ctx.uid
    qid = int(p[1])
    if k == "uqt":
        return await uq_begin(ctx, qid)
    if k == "uqa":
        i, opt = int(p[2]), int(p[3])
        st, d = await get_state(pk, uid)
        if st != "uq_take" or d.get("qz") != qid or d.get("i") != i:
            return await c_send(ctx, "این سؤال قبلاً پاسخ داده شده است.")
        z = await DB.fetchrow("SELECT * FROM user_quizzes WHERE id=$1 AND bot_pk=$2", qid, pk)
        if not z:
            return
        qs = z["questions"]
        a = d["a"] + [opt]
        if i + 1 < len(qs):
            await set_state(pk, uid, "uq_take", {"qz": qid, "i": i + 1, "a": a})
            return await uq_ask(ctx, z, i + 1)
        score = sum(1 for n, q in enumerate(qs) if a[n] == q["c"])
        name = (ctx.frm or {}).get("first_name") or (ctx.frm or {}).get("username") or str(uid)
        await DB.execute("INSERT INTO quiz_answers(quiz_id,user_id,name,answers,score,total) VALUES($1,$2,$3,$4,$5,$6) "
                         "ON CONFLICT DO NOTHING", qid, uid, name, a, score, len(qs))
        await clear_state(pk, uid)
        review = "\n".join(f"{n + 1}. {'✅' if a[n] == q['c'] else '❌'} {q['o'][q['c']]}" for n, q in enumerate(qs))
        await c_send(ctx, f"🏁 پایان آزمون!\nامتیاز شما: {score} از {len(qs)}\n\nپاسخ‌های درست:\n{review}"[:3900])
        await API.safe_send(ctx.token, z["creator_id"],
                            f"📥 پاسخ جدید در آزمون «{z['title']}»\n👤 {name} ({uid})\n🏁 {score} از {len(qs)}\n"
                            f"پاسخ‌ها: {', '.join(str(x + 1) for x in a)}", [[B("📊 همه نتایج", f"uqr:{qid}:0")]])
        return
    z = await uq_own(ctx, qid)
    if not z:
        return await c_send(ctx, "⚠️ آزمون پیدا نشد.")
    if k == "uqn":
        if len(z["questions"]) >= MAX_Q:
            return await c_send(ctx, "به سقف تعداد سؤال رسیده‌اید.")
        await set_state(pk, uid, "uq_q", {"qz": qid, "step": "text"})
        return await c_send(ctx, f"❓ متن سؤال {len(z['questions']) + 1} را بفرستید:")
    if k == "uqf":
        if not z["questions"]:
            return await c_send(ctx, "⚠️ حداقل یک سؤال لازم است.")
        await DB.execute("UPDATE user_quizzes SET status='open' WHERE id=$1", qid)
        return await c_send(ctx, f"🎉 آزمون «{z['title']}» منتشر شد!\n\nلینک شرکت در آزمون:\n{uq_link(ctx, qid)}\n\n"
                                 "نتیجه‌ی همه شرکت‌کنندگان در «آزمون‌های من» برای شما جمع می‌شود.",
                            [[B("📊 نتایج", f"uqr:{qid}:0")]])
    if k == "uqv":
        n = await DB.fetchval("SELECT count(*) FROM quiz_answers WHERE quiz_id=$1", qid)
        return await c_send(ctx, f"📋 {z['title']}\nوضعیت: {z['status']}\nسؤال‌ها: {len(z['questions'])}\nشرکت‌کنندگان: {n}\n"
                                 f"🔗 {uq_link(ctx, qid)}",
                            [[B("📊 نتایج", f"uqr:{qid}:0"), B("📄 فایل نتایج", f"uqd:{qid}")],
                             [B("🔒 بستن/باز کردن", f"uqc:{qid}"), B("🗑 حذف", f"uqx:{qid}")]])
    if k == "uqc":
        await DB.execute("UPDATE user_quizzes SET status=CASE WHEN status='open' THEN 'closed' ELSE 'open' END WHERE id=$1", qid)
        return await c_send(ctx, "✅ وضعیت آزمون تغییر کرد.", [[B("🔙", f"uqv:{qid}")]])
    if k == "uqx":
        await DB.execute("DELETE FROM quiz_answers WHERE quiz_id=$1", qid)
        await DB.execute("DELETE FROM user_quizzes WHERE id=$1", qid)
        return await c_send(ctx, "🗑 آزمون حذف شد.")
    if k == "uqr":
        page, size = int(p[2]), 10
        tot = await DB.fetchval("SELECT count(*) FROM quiz_answers WHERE quiz_id=$1", qid)
        rows = await DB.fetch("SELECT * FROM quiz_answers WHERE quiz_id=$1 ORDER BY score DESC, id LIMIT $2 OFFSET $3",
                              qid, size, page * size)
        lines = [f"{page * size + n + 1}. {r['name']} ({r['user_id']}) — {r['score']}/{r['total']} | " +
                 ",".join(str(x + 1) for x in r["answers"]) for n, r in enumerate(rows)]
        nav = ([B("◀️", f"uqr:{qid}:{page - 1}")] if page else []) + ([B("▶️", f"uqr:{qid}:{page + 1}")] if (page + 1) * size < tot else [])
        return await c_send(ctx, f"📊 نتایج «{z['title']}» ({tot} نفر)\n(نام — امتیاز | شماره گزینه‌های انتخابی)\n\n" +
                            ("\n".join(lines) or "هنوز کسی شرکت نکرده."), ([nav] if nav else []) + [[B("📄 فایل نتایج", f"uqd:{qid}")]])
    if k == "uqd":
        rows = await DB.fetch("SELECT * FROM quiz_answers WHERE quiz_id=$1 ORDER BY score DESC, id", qid)
        q = lambda x: '"' + str(x).replace('"', '""') + '"'
        csv = "user_id,name,score,total,answers\n" + "\n".join(
            f"{r['user_id']},{q(r['name'])},{r['score']},{r['total']},{q('-'.join(str(x + 1) for x in r['answers']))}" for r in rows)
        try:
            await API.call(ctx.token, "sendDocument", {"chat_id": ctx.chat, "caption": z["title"]},
                           files={"document": (f"quiz-{qid}.csv", ("\ufeff" + csv).encode("utf-8"), "text/csv")},
                           timeout=60)
        except BaleError as e:
            await c_send(ctx, f"❌ ارسال فایل ناموفق بود ({e.desc or e.code}). از لیست نتایج استفاده کنید.")


# ───────────────────────── اجرای هم‌زمان ربات‌ها (Poller) ─────────────────────────
async def poll_loop(key, token, handler):
    offset, backoff = None, 1
    last_ok_write = 0.0
    await API.safe(token, "deleteWebhook", {})
    while True:
        try:
            p = {"timeout": 25, "limit": 50}
            if offset is not None:
                p["offset"] = offset
            ups = await API.call(token, "getUpdates", p, timeout=45)
            backoff = 1
            # وضعیت ربات را هر ۶۰ ثانیه یک‌بار بنویس (نه در هر پول)
            if isinstance(key, int) and time.monotonic() - last_ok_write > 60:
                last_ok_write = time.monotonic()
                asyncio.create_task(DB.execute(
                    "UPDATE bots SET status='running',last_ok=now(),last_error=NULL WHERE id=$1", key))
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
                cache_invalidate_bot(key)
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
    """پولر را روشن می‌کند. True=موفق/درحال‌اجرا، False=شکست."""
    async with START_LOCK:
        t = POLLERS.get(key)
        if t and not t.done():
            return True
        # تسک مرده را پاک کن
        if t and t.done():
            POLLERS.pop(key, None)
        lock_id = LOCK_BASE + (0 if key == "builder" else int(key))
        got = await LOCKCONN.fetchval("SELECT pg_try_advisory_lock($1)", lock_id)
        if not got:
            # قفل دست نمونهٔ دیگر است — در استقرار چندنسخه‌ای طبیعی است
            log.info("poller lock busy for %s (peer may be running)", key)
            return True
        if key == "builder":
            token, handler = BUILDER_TOKEN, builder_handler
        else:
            row = await DB.fetchrow("SELECT token_enc FROM bots WHERE id=$1", key)
            if not row:
                await LOCKCONN.execute("SELECT pg_advisory_unlock($1)", lock_id)
                return False
            try:
                token = dec(row["token_enc"])
            except Exception as e:
                await LOCKCONN.execute("SELECT pg_advisory_unlock($1)", lock_id)
                log.error("decrypt token %s: %s", key, e)
                return False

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
        cache_invalidate_bot(key)


async def ensure_pollers():
    await start_poller("builder")
    for r in await DB.fetch("SELECT b.id FROM bots b JOIN users u ON u.user_id=b.owner_id WHERE b.active AND NOT u.banned"):
        await start_poller(r["id"])


# ───────────────────────── رابط ربات‌ساز (باتینو) ─────────────────────────
def main_rows(admin):
    # ترتیب منطقی: ساخت → حساب → پشتیبانی → راهنما
    r = [
        [B("🤖 ربات‌های من", "bots", "success"), B("➕ افزودن ربات", "add", "primary")],
        [B("👤 حساب من", "acc", "success"), B("💎 اشتراک", "sub", "primary")],
        [B("🎫 پشتیبانی", "sup", "primary"), B("⭐ ثبت نظر", "rate", "success")],
        [B("📚 راهنما", "help", "primary"), B("🤖 ربات‌های دیگر", "others", "success")],
    ]
    if admin:
        r.append([B("🛠 پنل مدیریت", "ad", "danger")])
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


def builder_kb(admin):
    # کیبورد پایین — همان ترتیب اینلاین
    rows = [
        [KB("🤖 ربات‌های من", "success"), KB("➕ افزودن ربات", "primary")],
        [KB("👤 حساب من", "success"), KB("💎 اشتراک", "primary")],
        [KB("🎫 پشتیبانی", "primary"), KB("⭐ ثبت نظر", "success")],
        [KB("📚 راهنما", "primary"), KB("🤖 ربات‌های دیگر", "success")],
    ]
    if admin:
        rows.append([KB("🛠 پنل مدیریت", "danger")])
    return {"keyboard": rows, "resize_keyboard": True}


BUILDER_BTNS = {
    "🤖 ربات‌های من": "bots", "➕ افزودن ربات": "add", "💎 اشتراک": "sub", "👤 حساب من": "acc",
    "🎫 پشتیبانی": "sup", "🎫 پشتیبانی باتینو": "sup", "⭐ ثبت نظر": "rate",
    "🤖 ربات‌های دیگر": "others", "🤖 ربات‌های دیگر ما": "others",
    "📚 راهنما": "help", "🛠 پنل مدیریت": "ad",
    # سازگاری با برچسب‌های قدیمی
    "🟢 ربات‌های من": "bots", "🔵 افزودن ربات": "add", "🟣 اشتراک": "sub", "🟡 حساب من": "acc",
    "🟠 پشتیبانی باتینو": "sup", "⚪ راهنما": "help", "🔴 پنل مدیریت": "ad",
}


async def home(ctx, note=None):
    await clear_state(ctx.ss, ctx.uid)
    if ctx.panel:
        return await bot_panel(ctx, ctx.panel)
    text = (note + "\n\n" if note else "") + (
        "🤖 به *باتینو* خوش آمدید!\n"
        "بدون کدنویسی برای پیام‌رسان بله ربات بسازید.\n\n"
        "👇 از منوی زیر شروع کنید:"
    )
    await API.safe_send(ctx.token, ctx.chat, text, builder_kb(ctx.admin))


async def ask(ctx, state, data, prompt, back="home"):
    await set_state(ctx.ss, ctx.uid, state, data)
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
    admin = uid == ADMIN_ID
    if not admin:  # ضداسپم ربات اصلی: ۳۰ ثانیه سکوت کامل، فقط یک بار اعلام می‌شود
        r = spam_state(("b", uid))
        if r == "drop":
            return
        if r == "warn":
            await API.safe_send(token, chat_id, "⏳ تعداد پیام‌های شما زیاد است؛ تا ۳۰ ثانیه ربات پاسخی نمی‌دهد.")
            return
    user = await DB.fetchrow("""INSERT INTO users(user_id,first_name,username) VALUES($1,$2,$3)
        ON CONFLICT(user_id) DO UPDATE SET first_name=EXCLUDED.first_name,username=EXCLUDED.username RETURNING *""",
                             uid, frm.get("first_name") or "", frm.get("username") or "")
    if user["banned"] and not admin:
        if text:
            await API.safe_send(token, chat_id, "⛔ حساب شما مسدود شده است.")
        return
    ctx = Ctx(token=token, chat=chat_id, uid=uid, frm=frm, scope=0, mid=mid, user=user,
              prem=is_premium(user), admin=admin, msg=msg, document=document, ss=0, panel=None)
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
        if ctx.admin:  # /admin و دستورات مدیریتی فقط برای آیدی ادمین
            r = await admin_command(ctx, cmd, arg)
            if r is not False:
                return
        return await ctx.send("❔ دستور نامعتبر. /menu")
    if text in BUILDER_BTNS:
        if BUILDER_BTNS[text] == "ad" and not ctx.admin:
            return
        await clear_state(ctx.ss, uid)
        return await builder_callback(ctx, BUILDER_BTNS[text])
    st, data = await get_state(ctx.ss, uid)
    if st:
        return await builder_state_input(ctx, st, data, text)
    await home(ctx)


async def help_screen(ctx):
    await show(ctx, "📚 راهنما\n\n1️⃣ «افزودن ربات» → توکن ربات خود را از @botfather بله بگیرید و بفرستید.\n"
                    "2️⃣ از «ربات‌های من» ربات را باز کنید؛ منو، دستورات و متغیرها را بسازید یا یک قالب آماده بگذارید.\n"
                    "3️⃣ با «پیش‌نمایش و بررسی» تنظیمات را آزمایش کنید و سپس ربات را روشن کنید.\n"
                    "4️⃣ پس از روشن‌شدن، داخل خود ربات با /admin (یا دکمه «🛠 پنل مدیریت») همه‌چیز را مدیریت کنید.\n\n"
                    "متغیرهای قابل استفاده در متن‌ها:\n{user_id} {first_name} {username} {coins} {balance} {level} {rank} {referral_count} {score} {streak} {bot_users} {bot_messages} {bot_today_messages} {bot_new_today} {bot_name} {bot_username} {date} {time} {jdate} {referral_link} {daily_reward} {referral_reward} {open_tickets} {notes_count}",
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
    rows = []
    # ردیف ۱: وضعیت روشن/خاموش
    if not ctx.panel:
        rows.append([B("🔴 خاموش کردن" if b["active"] else "🟢 روشن کردن", f"bt:{pk}",
                       "danger" if b["active"] else "success")])
    # ردیف ۲–۳: ساخت محتوا
    rows += [
        [B("🧩 منوساز", f"mb:{pk}:0", "success"), B("📦 قالب‌ها", f"tp:{pk}", "primary")],
        [B("⌨️ دستورات", f"cm:{pk}", "primary"), B("🧮 متغیرها", f"vr:{pk}", "primary")],
        # ردیف ۴: تنظیمات و آزمایش
        [B("⚙️ تنظیمات", f"be:{pk}", "primary"), B("🧪 پیش‌نمایش", f"pv:{pk}:0", "success")],
        # ردیف ۵: عملیات روزانه
        [B("📢 اطلاع‌رسانی", f"bc:{pk}", "primary"), B("📊 آمار", f"st:{pk}", "success")],
        [B("💰 مدیریت سکه", f"co:{pk}", "success"), B("🎫 تیکت‌ها", f"sl:{pk}:0", "primary")],
    ]
    if not ctx.panel:
        rows.append([B("🔄 بروزرسانی", f"bi:{pk}", "primary"), B("🗑 حذف ربات", f"bd:{pk}", "danger")])
        rows.append([B("🔙 بازگشت", "bots" if not ctx.admin or b["owner_id"] == ctx.uid else "adbl:0")])
    else:
        rows.append([B("🏠 بستن پنل", "pclose", "danger")])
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
        if i["kind"] == "text" and not (i["response"] or "").strip() and i["id"] not in parents:
            errs.append(f"دکمه «{lab}» پاسخ ندارد.")
        if i["kind"] == "url" and not (i["response"] or "").startswith("http"):
            errs.append(f"لینک دکمه «{lab}» نامعتبر است.")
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
          "balance": "50", "level": "1", "rank": "1", "referral_count": "0", "score": "3", "streak": "2",
          "bot_users": "120", "bot_messages": "3400", "bot_today_messages": "85", "bot_new_today": "7",
          "bot_name": "ربات نمونه", "bot_username": "sample_bot", "date": "2026-01-01", "time": "12:00",
          "jdate": "1404/10/11", "referral_link": "https://ble.ir/sample_bot?start=ref_123456",
          "daily_reward": "10", "referral_reward": "20", "open_tickets": "0", "notes_count": "2"}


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
        n = await DB.fetchval("SELECT count(*) FROM menu_items WHERE parent_id=$1", iid)
        if item["kind"] == "url":
            return await show(ctx, f"🧪 دکمه لینک: {item['response']}", back)
        if item["kind"].startswith("f:"):
            return await show(ctx, f"🧪 این دکمه ویژگی «{FEATURES.get(item['kind'][2:], 'نامعلوم')}» را اجرا می‌کند؛ "
                                   "آزمایش کامل آن از داخل خود ربات انجام می‌شود.", back)
        msgs = [await sample_render(m, pk) for m in split_msgs(item["response"])]
        body = "\n— پیام بعدی —\n".join(msgs) or "— خالی —"
        if not n:
            return await show(ctx, "🧪 پاسخ این دکمه:\n\n" + body, back)
        head, parent = "🧪 " + body, iid
    items = await DB.fetch("SELECT * FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2 "
                           "ORDER BY pos,id", pk, parent)
    rows = pairs([B(disp(i)[:40], f"pv:{pk}:{i['id']}") for i in items])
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
        cache_invalidate_bot(pk)
        await stop_poller(pk)
        await show(ctx, f"🔴 ربات @{b['username']} خاموش شد.", [[B("🔙 پنل ربات", f"b:{pk}")]])
        return await bot_panel(ctx, pk)
    n = await DB.fetchval("SELECT count(*) FROM bots WHERE owner_id=$1 AND active", b["owner_id"])
    if n >= bot_limit(owner):
        return await show(ctx, f"⚠️ سقف ربات فعال شما {bot_limit(owner)} است. برای افزایش سقف اشتراک ویژه تهیه کنید.",
                          [[B("💎 اشتراک", "sub")], [B("🔙", f"b:{pk}")]])
    if owner["banned"]:
        return await show(ctx, "⛔ صاحب این ربات مسدود است.", [[B("🔙", f"b:{pk}")]])
    errs, warns = await validate_bot(b)
    if errs:
        return await show(ctx, "❌ ربات را نمی‌توان روشن کرد:\n" + "\n".join("• " + e for e in errs),
                          [[B("🔙", f"b:{pk}")]])
    # توکن را همین‌جا یک‌بار تست کن
    try:
        me = await API.call(dec(b["token_enc"]), "getMe", timeout=15, retries=2)
    except BaleError as e:
        await DB.execute("UPDATE bots SET last_error=$2,status='invalid_token' WHERE id=$1", pk, str(e)[:200])
        cache_invalidate_bot(pk)
        return await show(ctx, f"❌ توکن ربات معتبر نیست یا به API وصل نشد:\n{e.desc or e.code}",
                          [[B("🔑 تغییر توکن", f"bet:{pk}")], [B("🔙", f"b:{pk}")]])
    await DB.execute(
        "UPDATE bots SET active=TRUE,status='starting',name=COALESCE($2,name),username=COALESCE($3,username),last_error=NULL WHERE id=$1",
        pk, me.get("first_name"), me.get("username"))
    cache_invalidate_bot(pk)
    ok = await start_poller(pk)
    if not ok:
        await DB.execute("UPDATE bots SET active=FALSE,status='start_failed' WHERE id=$1", pk)
        cache_invalidate_bot(pk)
        return await show(ctx, "❌ روشن‌کردن ربات ناموفق بود. چند ثانیه بعد دوباره تلاش کنید.",
                          [[B("🔄 تلاش مجدد", f"bt:{pk}")], [B("🔙", f"b:{pk}")]])
    await DB.execute("UPDATE bots SET status='running',last_ok=now() WHERE id=$1", pk)
    cache_invalidate_bot(pk)
    note = "✅ ربات روشن شد. الان در خود ربات /start بزنید."
    if warns:
        note += "\n\n⚠️ هشدارها:\n" + "\n".join("• " + w for w in warns[:5])
    await show(ctx, note, [[B("🔙 پنل ربات", f"b:{pk}")]])
    return await bot_panel(ctx, pk)


async def delete_bot_data(pk):
    await stop_poller(pk)
    await DB.execute("DELETE FROM ticket_messages WHERE ticket_id IN (SELECT id FROM tickets WHERE bot_pk=$1)", pk)
    for t in ("tickets", "notes", "transactions", "daily_stats", "user_state", "broadcast_log", "withdrawals"):
        col = "scope" if t == "user_state" else "bot_pk"
        await DB.execute(f"DELETE FROM {t} WHERE {col}=$1", pk)
    await DB.execute("DELETE FROM user_state WHERE scope=$1", -pk)
    await DB.execute("DELETE FROM quiz_answers WHERE quiz_id IN (SELECT id FROM user_quizzes WHERE bot_pk=$1)", pk)
    await DB.execute("DELETE FROM user_quizzes WHERE bot_pk=$1", pk)
    await DB.execute("DELETE FROM bots WHERE id=$1", pk)


# ───────────── منوساز ─────────────
async def menu_builder(ctx, pk, parent):
    b = await own_bot(ctx, pk)
    if not b:
        return
    par = parent or None
    items = await DB.fetch("SELECT m.*,(SELECT count(*) FROM menu_items c WHERE c.parent_id=m.id) AS n FROM menu_items m "
                           "WHERE m.bot_pk=$1 AND m.parent_id IS NOT DISTINCT FROM $2 ORDER BY m.pos,m.id", pk, par)
    rows = []
    for i in items:
        icon = "🔗" if i["kind"] == "url" else "⚙️" if i["kind"].startswith("f:") else "🪟" if i["glass"] else "🔘"
        r = [B(f"{icon} {disp(i)[:30]}", f"mi:{pk}:{i['id']}")]
        if i["n"]:
            r.append(B(f"▶️ زیرمجموعه ({i['n']})", f"mb:{pk}:{i['id']}"))
        rows.append(r)
    rows += [[B("➕ دکمه متنی", f"ma:{pk}:{parent}:t"), B("➕ دکمه لینک", f"ma:{pk}:{parent}:u")],
             [B("⚙️ دکمه ویژگی (بازی/تیکت/فونت/...)", f"mf:{pk}:{parent}")]]
    if parent:
        pp = await DB.fetchval("SELECT parent_id FROM menu_items WHERE id=$1", parent)
        rows.append([B("🔙 بازگشت", f"mb:{pk}:{pp or 0}")])
        lab = await DB.fetchval("SELECT label FROM menu_items WHERE id=$1", parent)
        where = f"زیرمجموعه «{lab}»"
    else:
        rows.append([B("🔙 پنل ربات", f"b:{pk}")])
        where = "منوی اصلی"
    await show(ctx, f"🧩 منوساز | {where}\nتعداد دکمه‌ها: {len(items)}\n"
                    "روی هر دکمه بزنید تا ویرایش شود؛ داخل هر دکمه می‌توانید دکمه‌های زیرمجموعه بسازید.", rows)


async def check_add_limit(b, parent, kind):
    owner = await owner_row(b)
    if is_premium(owner):
        return None
    par = parent or None
    n = await DB.fetchval("SELECT count(*) FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2",
                          b["id"], par)
    if par is None and n >= FREE_MAIN_BUTTONS:
        return f"پلن رایگان: حداکثر {FREE_MAIN_BUTTONS} دکمه در منوی اصلی."
    if par is not None:
        if n >= FREE_SUB_BUTTONS:
            return f"پلن رایگان: حداکثر {FREE_SUB_BUTTONS} دکمه در هر زیرمجموعه."
        if n == 0:
            subs = await DB.fetchval("SELECT count(DISTINCT parent_id) FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT NULL",
                                     b["id"])
            if subs >= FREE_SUBMENUS:
                return f"پلن رایگان: حداکثر {FREE_SUBMENUS} دکمه می‌توانند زیرمجموعه داشته باشند."
    return None


async def add_item(pk, parent, label, kind, response="", glass=False, color=""):
    par = parent or None
    pos = await DB.fetchval(
        "SELECT COALESCE(max(pos),0)+1 FROM menu_items WHERE bot_pk=$1 AND parent_id IS NOT DISTINCT FROM $2", pk, par)
    iid = await DB.fetchval(
        "INSERT INTO menu_items(bot_pk,parent_id,label,kind,response,pos,glass,color) "
        "VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING id",
        pk, par, label[:60], kind, response, pos, bool(glass or kind == "url"), color)
    cache_invalidate_bot(pk)
    return iid


async def item_editor(ctx, pk, iid):
    b = await own_bot(ctx, pk)
    if not b:
        return
    i = await DB.fetchrow("SELECT * FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
    if not i:
        return await show(ctx, "⚠️ دکمه پیدا نشد.", [[B("🔙", f"mb:{pk}:0")]])
    n = await DB.fetchval("SELECT count(*) FROM menu_items WHERE parent_id=$1", iid)
    kind = i["kind"]
    is_text = kind == "text"
    kd = "متنی" if is_text else ("لینک" if kind == "url" else "ویژگی: " + FEATURES.get(kind[2:], "؟"))
    shape = "🪟 شیشه‌ای" if (i["glass"] or kind == "url") else "⌨️ کیبوردی"
    mode = (i.get("send_mode") or "all").lower()
    mode_label = "🎲 رندوم (یکی از پیام‌ها)" if mode == "random" else "📜 همه پیام‌ها به‌ترتیب"
    txt = (f"🔘 {disp(i)}\nنوع: {kd}\nنمایش: {shape}\nرنگ: {COLOR_NAMES.get(i['color'] or '', '⚪ بدون رنگ')}\n"
           f"ارسال: {mode_label}\nدکمه‌های زیرمجموعه: {n}\n")
    msgs = split_msgs(i["response"]) if is_text else []
    if is_text:
        txt += "\n📨 پیام‌ها:\n" + ("\n".join(f"{k}. {m[:70]}" for k, m in enumerate(msgs, 1)) or "— خالی —")
    if kind == "url":
        txt += f"\n🔗 {i['response']}"
    top = [B("✏️ برچسب", f"ml:{pk}:{iid}")]
    if kind != "url":
        top.append(B("🪟/⌨️ تغییر نمایش", f"mg:{pk}:{iid}"))
    rows = [top] + pairs([B(v, f"mc:{pk}:{iid}:{k or 'n'}") for k, v in COLOR_NAMES.items()])
    if is_text:
        rows.append([B(
            "🎲 حالت: رندوم" if mode != "random" else "📜 حالت: همه پیام‌ها",
            f"msm:{pk}:{iid}", "primary")])
        rows.append([B("➕ افزودن پیام", f"mpa:{pk}:{iid}", "success")])
        for k in range(len(msgs)):
            rows.append([B(f"✏️ پیام {k + 1}", f"mpe:{pk}:{iid}:{k}"), B(f"🗑 پیام {k + 1}", f"mpd:{pk}:{iid}:{k}", "danger")])
        rows.append([B(f"➕ دکمه‌های زیرمجموعه ({n})", f"mb:{pk}:{iid}")])
    if kind == "url":
        rows.append([B("✏️ ویرایش لینک", f"mr:{pk}:{iid}")])
    rows += [[B("⬆️", f"mu:{pk}:{iid}"), B("⬇️", f"mdn:{pk}:{iid}"), B("🗑 حذف", f"md:{pk}:{iid}", "danger")],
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
        await add_item(pk, None, it["label"], it["kind"], it.get("response", ""),
                       glass=False, color=it.get("color", ""))
    defs = t.get("defaults") or {}
    await DB.execute("UPDATE bots SET start_text=$2,template=$3 WHERE id=$1", pk, t["start"], key)
    if "referral_reward" in defs:
        await DB.execute("UPDATE bots SET referral_reward=$2 WHERE id=$1", pk, int(defs["referral_reward"]))
    if "min_withdraw" in defs:
        await DB.execute("UPDATE bots SET min_withdraw=$2 WHERE id=$1", pk, int(defs["min_withdraw"]))
    if "daily_reward" in defs:
        await DB.execute("UPDATE bots SET daily_reward=$2 WHERE id=$1", pk, int(defs["daily_reward"]))
    cache_invalidate_bot(pk)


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
        return await show(ctx, f"👤 {u['first_name']}\n🆔 {uid}\nپلن: {plan_label(u)}\nسقف ربات: {bot_limit(u)}\n🤖 ربات‌ها: {n}",
                          [[B("🏠", "home")]])
    if k == "sub":
        plans = "\n".join(f"• {name}: {price} تومان" for _, name, price in PRICES)
        pay = PAYMENT_GUIDE.format(contact=SALES_CONTACT)
        return await show(ctx,
                          "💎 پلن ویژه\n\n"
                          "• تا ۱۰ ربات فعال\n• دکمه، زیرمجموعه و متغیر نامحدود\n"
                          "• اطلاع‌رسانی گسترده\n• بازی‌ها، اقتصاد، رفرال و تیکت پیشرفته\n"
                          "• گزارش‌گیری کامل و تنظیمات پیشرفته\n\n"
                          f"💰 تعرفه:\n{plans}\n\n{pay}",
                          [[U("💬 ارتباط با فروش", f"https://ble.ir/{SALES_CONTACT}", "success")]] +
                          [[B(f"✅ درخواست {name} ({price})", f"subreq:{days}",
                              "danger" if days == 0 else "primary")] for days, name, price in PRICES] +
                          [[B("🏠", "home")]])
    if k == "subreq":
        allowed = {d for d, _, _ in PRICES}
        days = int(p[1]) if len(p) > 1 and p[1].isdigit() and int(p[1]) in allowed else 30
        pend = await DB.fetchval("SELECT id FROM purchase_requests WHERE user_id=$1 AND status='pending'", uid)
        if pend:
            return await show(ctx, "درخواست قبلی شما در انتظار تأیید است.", [[B("🏠", "home")]])
        rid = await DB.fetchval("INSERT INTO purchase_requests(user_id,days) VALUES($1,$2) RETURNING id", uid, days)
        plan = next((f"{n} ({pr} تومان)" for d, n, pr in PRICES if d == days), str(days))
        label = "همیشگی" if days == 0 else f"{days} روز"
        await API.safe_send(BUILDER_TOKEN, ADMIN_ID,
                            f"🛒 درخواست خرید #{rid}\nپلن: {plan}\n"
                            f"کاربر: {ctx.user['first_name']} ({uid}) @{ctx.user['username']}",
                            [[B(f"✅ تأیید {label}", f"adpa:{rid}:{days}", "success")],
                             [B("❌ رد", f"adpr:{rid}", "danger")]])
        return await show(ctx,
                          f"✅ درخواست #{rid} ({plan}) ثبت شد.\n\n"
                          + PAYMENT_GUIDE.format(contact=SALES_CONTACT) +
                          "\n\nپس از پرداخت و تأیید مدیر فعال می‌شود.",
                          [[U("💬 ارسال رسید", f"https://ble.ir/{SALES_CONTACT}", "success")],
                           [B("🏠", "home")]])
    if k == "others":
        return await show(ctx, OTHER_BOTS, [[B("🏠", "home")]])
    if k == "rate":
        return await show(ctx,
                          "⭐ ثبت نظر و امتیاز به باتینو\n\n"
                          "با ثبت نظر در فروشگاه‌های زیر از ما حمایت کنید 🙏",
                          [[U("🛒 بازو استور", RATE_LINKS["bazoo"], "success")],
                           [U("🏋️ دامبل", RATE_LINKS["dumbbell"], "primary")],
                           [B("🏠 خانه", "home")]])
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
        st, d = await get_state(ctx.ss, uid)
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
        await clear_state(ctx.ss, uid)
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
        b = await DB.fetchrow("SELECT * FROM bots WHERE id=$1", pk)
        subs = len(await get_subjects(pk))
        chs = parse_channels(b.get("force_channel") or "")
        ch_line = "، ".join(chs) if chs else "—"
        txt = (f"⚙️ تنظیمات @{b['username']}\n\n✏️ متن شروع:\n{(b['start_text'] or '')[:300]}\n\n"
               f"🎁 جایزه روزانه: {b['daily_reward']}\n🔗 پاداش هر دعوت: {b['referral_reward']} تومان\n"
               f"💸 حداقل برداشت: {b.get('min_withdraw') or 10000} تومان\n"
               f"🛡 ضداسپم: {'روشن' if b['antispam'] else 'خاموش'}\n"
               f"📢 عضویت اجباری: {'روشن' if b['force_join'] else 'خاموش'}\n"
               f"📡 کانال‌ها ({len(chs)}): {ch_line}\n"
               f"🎫 بخش‌های تیکت: {subs}")
        rows = [[B("✏️ متن شروع", f"bes:{pk}")],
                [B("🎁 جایزه روزانه", f"ber:{pk}:d"), B("🔗 پاداش دعوت", f"ber:{pk}:r")],
                [B("💸 حداقل برداشت", f"bmw:{pk}")],
                [B(f"🛡 ضداسپم: {'خاموش کن' if b['antispam'] else 'روشن کن'}", f"bas:{pk}")],
                [B(f"📢 عضویت اجباری: {'خاموش کن' if b['force_join'] else 'روشن کن'}", f"bfj:{pk}")],
                [B("📡 مدیریت کانال‌ها", f"bfc:{pk}"), B("📝 متن عضویت", f"bft:{pk}")],
                [B("🎫 بخش‌های تیکت", f"tsb:{pk}")],
                [B("💸 درخواست‌های برداشت", f"wdl:{pk}:0")]]
        if not ctx.panel:
            rows.append([B("🔑 تغییر توکن", f"bet:{pk}")])
        rows.append([B("🔙", f"b:{pk}")])
        return await show(ctx, txt, rows)
    if k == "bes":
        return await ask(ctx, "bes", {"pk": pk}, "✏️ متن شروع جدید را بفرستید (متغیرها مجازند):", f"be:{pk}")
    if k == "ber":
        return await ask(ctx, "ber", {"pk": pk, "w": p[2]},
                         "عدد جدید را بفرستید (۰ تا ۱۰٬۰۰۰٬۰۰۰).\nبرای پاداش دعوت واحد تومان است.", f"be:{pk}")
    if k == "bmw":
        return await ask(ctx, "bmw", {"pk": pk}, "حداقل مبلغ قابل برداشت (تومان) را بفرستید:", f"be:{pk}")
    if k == "bet":
        if ctx.panel:
            return
        return await ask(ctx, "bet", {"pk": pk}, "🔑 توکن جدید همین ربات را بفرستید:", f"be:{pk}")
    if k == "bas":
        await DB.execute("UPDATE bots SET antispam=NOT antispam WHERE id=$1", pk)
        return await builder_callback(ctx, f"be:{pk}")
    if k == "bfj":
        cur = await DB.fetchrow("SELECT force_join,force_channel FROM bots WHERE id=$1", pk)
        if not cur["force_join"] and not parse_channels(cur.get("force_channel") or ""):
            return await show(ctx, "ابتدا حداقل یک کانال اضافه کنید.",
                              [[B("📡 مدیریت کانال‌ها", f"bfc:{pk}")], [B("🔙", f"be:{pk}")]])
        await DB.execute("UPDATE bots SET force_join=NOT force_join WHERE id=$1", pk)
        return await builder_callback(ctx, f"be:{pk}")
    if k == "bfc":
        b = await DB.fetchrow("SELECT force_channel FROM bots WHERE id=$1", pk)
        chs = parse_channels(b.get("force_channel") or "")
        txt = "📡 کانال‌های عضویت اجباری\nربات باید در هر کانال ادمین باشد.\n\n"
        txt += ("\n".join(f"• {c}" for c in chs) if chs else "— هنوز کانالی نیست —")
        rows = [[B(f"🗑 {c}", f"bfd:{pk}:{i}")] for i, c in enumerate(chs)]
        rows += [[B("➕ افزودن کانال", f"bfa:{pk}")], [B("🔙", f"be:{pk}")]]
        return await show(ctx, txt, rows)
    if k == "bfa":
        return await ask(ctx, "bfc", {"pk": pk},
                         "📡 آیدی کانال را بفرستید (مثلاً @mychannel).\nچند کانال: هر کدام در یک خط.\nربات باید ادمین باشد.", f"bfc:{pk}")
    if k == "bfd":
        b = await DB.fetchrow("SELECT force_channel FROM bots WHERE id=$1", pk)
        chs = parse_channels(b.get("force_channel") or "")
        idx = int(p[2])
        if 0 <= idx < len(chs):
            chs.pop(idx)
            await DB.execute("UPDATE bots SET force_channel=$2 WHERE id=$1", pk, "\n".join(chs))
        return await builder_callback(ctx, f"bfc:{pk}")
    if k == "bft":
        return await ask(ctx, "bft", {"pk": pk}, "📝 متن پیام عضویت اجباری را بفرستید:", f"be:{pk}")
    if k == "wdl":
        page = int(p[2]) if len(p) > 2 else 0
        size = 8
        total = await DB.fetchval("SELECT count(*) FROM withdrawals WHERE bot_pk=$1 AND status='pending'", pk)
        rows = await DB.fetch("SELECT * FROM withdrawals WHERE bot_pk=$1 AND status='pending' ORDER BY id DESC LIMIT $2 OFFSET $3",
                              pk, size, page * size)
        nav = ([B("◀️", f"wdl:{pk}:{page - 1}")] if page else []) + (
            [B("▶️", f"wdl:{pk}:{page + 1}")] if (page + 1) * size < total else [])
        btns = [[B(f"#{r['id']} · {r['user_id']} · {r['amount']} · {r['method']}", f"wdv:{pk}:{r['id']}")] for r in rows]
        return await show(ctx, f"💸 درخواست‌های برداشت در انتظار ({total})",
                          btns + ([nav] if nav else []) + [[B("🔙", f"be:{pk}")]])
    if k == "wdv":
        wid = int(p[2])
        w = await DB.fetchrow("SELECT * FROM withdrawals WHERE id=$1 AND bot_pk=$2", wid, pk)
        if not w:
            return await show(ctx, "پیدا نشد.", [[B("🔙", f"wdl:{pk}:0")]])
        txt = (f"💸 برداشت #{w['id']}\n👤 کاربر: {w['user_id']}\n💰 مبلغ: {w['amount']} تومان\n"
               f"روش: {w['method']}\nجزئیات:\n{w['details']}\nوضعیت: {w['status']}\n{fmt_dt(w['created_at'])}")
        rows = []
        if w["status"] == "pending":
            rows.append([B("✅ پرداخت شد", f"wdo:{pk}:{wid}"), B("❌ رد", f"wdx:{pk}:{wid}")])
        rows.append([B("🔙", f"wdl:{pk}:0")])
        return await show(ctx, txt, rows)
    if k in ("wdo", "wdx"):
        wid = int(p[2])
        st = "paid" if k == "wdo" else "rejected"
        w = await DB.fetchrow("UPDATE withdrawals SET status=$3 WHERE id=$1 AND bot_pk=$2 AND status='pending' RETURNING *",
                             wid, pk, st)
        if w:
            msg = (f"✅ درخواست برداشت #{wid} به مبلغ {w['amount']} تومان تأیید و پرداخت شد."
                   if st == "paid" else f"❌ درخواست برداشت #{wid} رد شد. مبلغ به موجودی شما برگشت.")
            tok_row = await DB.fetchval("SELECT token_enc FROM bots WHERE id=$1", pk)
            if tok_row:
                await API.safe_send(dec(tok_row), w["user_id"], msg)
            if st == "rejected":
                await adjust_coins(pk, w["user_id"], w["amount"], "withdraw_refund")
        return await builder_callback(ctx, f"wdv:{pk}:{wid}")
    if k == "tsb":
        subs = await get_subjects(pk)
        return await show(ctx, "🎫 بخش‌های تیکت (کاربر هنگام ثبت تیکت یکی را انتخاب می‌کند):\n" + "\n".join("• " + x for x in subs),
                          [[B(f"🗑 {x[:30]}", f"tsd:{pk}:{n}")] for n, x in enumerate(subs)] +
                          [[B("➕ افزودن بخش", f"tsa:{pk}")], [B("🔙", f"be:{pk}")]])
    if k == "tsa":
        return await ask(ctx, "tsa", {"pk": pk}, "نام بخش جدید تیکت را بفرستید (هر چه خواستید):", f"tsb:{pk}")
    if k == "tsd":
        subs = await get_subjects(pk)
        idx = int(p[2])
        if len(subs) > 1 and 0 <= idx < len(subs):
            subs.pop(idx)
            await DB.execute("UPDATE bots SET ticket_subjects=$2 WHERE id=$1", pk, "\n".join(subs))
        return await builder_callback(ctx, f"tsb:{pk}")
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
    if k in ("mi", "ml", "mr", "mu", "mdn", "md", "mdy", "mg", "mc", "mpa", "mpe", "mpd"):
        iid = int(p[2])
        item = await DB.fetchrow("SELECT * FROM menu_items WHERE id=$1 AND bot_pk=$2", iid, pk)
        if not item:
            return await menu_builder(ctx, pk, 0)
        if k == "mi":
            return await item_editor(ctx, pk, iid)
        if k == "ml":
            return await ask(ctx, "ml", {"pk": pk, "id": iid}, "🏷 برچسب جدید:", f"mi:{pk}:{iid}")
        if k == "mr":
            return await ask(ctx, "mr", {"pk": pk, "id": iid}, "🔗 لینک جدید:", f"mi:{pk}:{iid}")
        if k == "mg":
            if item["kind"] != "url":
                await DB.execute("UPDATE menu_items SET glass=NOT COALESCE(glass,FALSE) WHERE id=$1", iid)
                cache_invalidate_bot(pk)
            return await item_editor(ctx, pk, iid)
        if k == "mc":
            await DB.execute("UPDATE menu_items SET color=$2 WHERE id=$1", iid, "" if p[3] == "n" else p[3])
            cache_invalidate_bot(pk)
            return await item_editor(ctx, pk, iid)
        if k == "msm":
            cur = (item.get("send_mode") or "all").lower()
            nxt = "random" if cur != "random" else "all"
            await DB.execute("UPDATE menu_items SET send_mode=$2 WHERE id=$1", iid, nxt)
            cache_invalidate_bot(pk)
            return await item_editor(ctx, pk, iid)
        if k == "mpa":
            if len(split_msgs(item["response"])) >= 10:
                return await show(ctx, "⚠️ حداکثر ۱۰ پیام برای هر دکمه.", [[B("🔙", f"mi:{pk}:{iid}")]])
            return await ask(ctx, "mp_add", {"pk": pk, "id": iid}, "✍️ متن پیام جدید را بفرستید:", f"mi:{pk}:{iid}")
        if k == "mpe":
            return await ask(ctx, "mp_edit", {"pk": pk, "id": iid, "k": int(p[3])}, "✏️ متن جدید این پیام را بفرستید:", f"mi:{pk}:{iid}")
        if k == "mpd":
            ms = split_msgs(item["response"])
            idx = int(p[3])
            if 0 <= idx < len(ms):
                ms.pop(idx)
            await DB.execute("UPDATE menu_items SET response=$2 WHERE id=$1", iid, MSG_SEP.join(ms))
            cache_invalidate_bot(pk)
            return await item_editor(ctx, pk, iid)
        if k in ("mu", "mdn"):
            await move_item(pk, iid, -1 if k == "mu" else 1)
            cache_invalidate_bot(pk)
            return await menu_builder(ctx, pk, item["parent_id"] or 0)
        if k == "md":
            return await show(ctx, "این دکمه (و زیرمجموعه‌اش) حذف شود؟", [[B("✅ حذف", f"mdy:{pk}:{iid}"), B("❌", f"mi:{pk}:{iid}")]])
        await DB.execute("DELETE FROM menu_items WHERE id=$1", iid)
        cache_invalidate_bot(pk)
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
        return await ask(ctx, "bc_text", {"scope": pk}, f"📢 اطلاع‌رسانی: پیامی را که می‌خواهید برای همه کاربران ربات ارسال شود بفرستید.\nسقف هر نوبت: {lim} کاربر", f"b:{pk}")
    if k == "co":
        return await ask(ctx, "co_in", {"pk": pk}, "💰 «شناسه‌عددی‌کاربر مقدار» را بفرستید (مقدار منفی = کسر).\nمثال: 123456 50", f"b:{pk}")


async def builder_state_input(ctx, st, data, text):
    uid = ctx.uid
    pk = data.get("pk")
    # فیلتر فحش برای متن‌های آزاد (تیکت، پیام، اطلاع‌رسانی، منو و ...)
    free_text_states = {
        "tk_msg", "own_dm", "staff_reply", "bc_text", "bes", "bft", "ma_resp",
        "mp_add", "mp_edit", "ml", "cm_resp", "vr_val", "ad_msg", "tsa",
    }
    if st in free_text_states or st.startswith("ad_"):
        bad = reject_bad(text)
        if bad:
            return await ctx.send(bad)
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
        await set_state(ctx.ss, uid, "add_confirm", {"tok": enc(tok), "bot_id": me["id"], "name": me.get("first_name") or me["username"],
                                                "username": me["username"]})
        return await ctx.send(f"✅ توکن معتبر است.\n\n🤖 نام: {me.get('first_name')}\n🔗 @{me['username']}\n🆔 {me['id']}\n\nاضافه شود؟",
                              [[B("✅ تأیید و افزودن", "addok"), B("❌ لغو", "home")]])
    if st == "own_dm":
        if not await staff_ok(ctx, data["pk"]):
            return
        r = await DB.fetchval("SELECT token_enc FROM bots WHERE id=$1", data["pk"])
        await clear_state(ctx.ss, uid)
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
        await clear_state(ctx.ss, uid)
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
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙 پنل ربات", f"b:{pk}")]])
    if st == "ber" and b:
        v = text.translate(_DIG).strip().replace(",", "").replace("،", "")
        if not v.isdigit() or int(v) > 10_000_000:
            return await ctx.send("❌ عدد بین ۰ تا ۱۰٬۰۰۰٬۰۰۰ بفرستید.")
        col = "daily_reward" if data["w"] == "d" else "referral_reward"
        await DB.execute(f"UPDATE bots SET {col}=$2 WHERE id=$1", pk, int(v))
        await clear_state(ctx.ss, uid)
        unit = "تومان" if data["w"] == "r" else ""
        return await ctx.send(f"✅ ذخیره شد{(' — ' + v + ' تومان') if unit else ''}.", [[B("🔙", f"be:{pk}")]])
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
        await clear_state(ctx.ss, uid)
        if b["active"]:
            await stop_poller(pk)
            await start_poller(pk)
        return await ctx.send("✅ توکن بروزرسانی شد.", [[B("🔙", f"b:{pk}")]])
    if st == "ma_label" and b:
        label = text.strip()[:60]
        if not label:
            return await ctx.send("❌ برچسب خالی است.")
        if data["kind"] == "u":
            await set_state(ctx.ss, uid, "ma_url", {**data, "label": label})
            return await ctx.send("🔗 آدرس لینک را بفرستید (مثلاً https://ble.ir/...):")
        await set_state(ctx.ss, uid, "ma_resp", {**data, "label": label})
        return await ctx.send("✍️ متن پاسخ این دکمه را بفرستید (پیام‌های بیشتر را بعداً از ویرایش دکمه اضافه کنید؛ متغیرها مجازند):")
    if st == "ma_resp" and b:
        await add_item(pk, data["parent"], data["label"], "text", text[:3500])
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ دکمه ساخته شد.", [[B("🧩 منوساز", f"mb:{pk}:{data['parent']}")]])
    if st == "ma_url" and b:
        url = text.strip()
        if not re.match(r"^https?://", url):
            url = "https://" + url
        if len(url) < 10 or " " in url:
            return await ctx.send("❌ لینک نامعتبر است.")
        await add_item(pk, data["parent"], data["label"], "url", url, glass=True)
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ دکمه لینک (شیشه‌ای) ساخته شد.", [[B("🧩 منوساز", f"mb:{pk}:{data['parent']}")]])
    if st in ("mp_add", "mp_edit") and b:
        item = await DB.fetchrow("SELECT response FROM menu_items WHERE id=$1 AND bot_pk=$2", data["id"], pk)
        if not item:
            return await home(ctx)
        ms = split_msgs(item["response"])
        if st == "mp_add":
            ms.append(text[:3500])
        elif 0 <= data["k"] < len(ms):
            ms[data["k"]] = text[:3500]
        await DB.execute("UPDATE menu_items SET response=$2 WHERE id=$1", data["id"], MSG_SEP.join(ms))
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙", f"mi:{pk}:{data['id']}")]])
    if st == "ml" and b:
        await DB.execute("UPDATE menu_items SET label=$3 WHERE id=$1 AND bot_pk=$2", data["id"], pk, text.strip()[:60])
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙", f"mi:{pk}:{data['id']}")]])
    if st == "mr" and b:
        url = text.strip()
        if not re.match(r"^https?://", url):
            url = "https://" + url
        await DB.execute("UPDATE menu_items SET response=$3 WHERE id=$1 AND bot_pk=$2", data["id"], pk, url[:500])
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙", f"mi:{pk}:{data['id']}")]])
    if st == "bfc" and b:
        new_chs = parse_channels(text)
        if not new_chs:
            return await ctx.send("❌ آیدی نامعتبر است. مثال: @mychannel\nچند کانال: هر کدام در یک خط")
        tok = dec(b["token_enc"])
        ok_list, fail_list = [], []
        for ch in new_chs:
            if await check_bot_admin(tok, b["bot_id"], ch):
                ok_list.append(ch)
            else:
                fail_list.append(ch)
        if not ok_list and fail_list:
            return await ctx.send(
                "❌ ربات در هیچ‌کدام از کانال‌ها ادمین نیست.\n"
                "ابتدا ربات را ادمین کانال کنید، سپس دوباره آیدی را بفرستید.\n"
                + "\n".join(fail_list))
        existing = parse_channels(b.get("force_channel") or "")
        merged = existing[:]
        for ch in ok_list:
            if ch not in merged:
                merged.append(ch)
        await DB.execute("UPDATE bots SET force_channel=$2 WHERE id=$1", pk, "\n".join(merged))
        await clear_state(ctx.ss, uid)
        msg = "✅ کانال‌های اضافه‌شده:\n" + "\n".join(ok_list)
        if fail_list:
            msg += "\n\n⚠️ این‌ها به‌خاطر نبودن ادمین اضافه نشدند:\n" + "\n".join(fail_list)
        return await ctx.send(msg, [[B("📡 مدیریت کانال‌ها", f"bfc:{pk}")], [B("🔙 تنظیمات", f"be:{pk}")]])
    if st == "bft" and b:
        await DB.execute("UPDATE bots SET force_text=$2 WHERE id=$1", pk, text[:1000])
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ متن عضویت اجباری ذخیره شد.", [[B("🔙 تنظیمات", f"be:{pk}")]])
    if st == "bmw" and b:
        v = text.translate(_DIG).strip().replace(",", "").replace("،", "")
        if not v.isdigit() or int(v) < 0 or int(v) > 100_000_000:
            return await ctx.send("❌ عدد معتبر بین ۰ تا ۱۰۰٬۰۰۰٬۰۰۰ بفرستید.")
        await DB.execute("UPDATE bots SET min_withdraw=$2 WHERE id=$1", pk, int(v))
        await clear_state(ctx.ss, uid)
        return await ctx.send(f"✅ حداقل برداشت: {int(v)} تومان", [[B("🔙", f"be:{pk}")]])
    if st == "tsa" and b:
        subs = await get_subjects(pk)
        name = text.strip()[:30]
        if not name or name in subs:
            return await ctx.send("❌ نام خالی یا تکراری است.")
        if len(subs) >= 20:
            return await ctx.send("❌ حداکثر ۲۰ بخش.")
        await DB.execute("UPDATE bots SET ticket_subjects=$2 WHERE id=$1", pk, "\n".join(subs + [name]))
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ بخش اضافه شد.", [[B("🔙", f"tsb:{pk}")]])
    if st == "cm_name" and b:
        name = text.strip().lstrip("/").lower()
        if not re.fullmatch(r"[a-z0-9_]{1,32}", name) or name in ("start", "cancel", "menu"):
            return await ctx.send("❌ نام نامعتبر یا رزروشده است. فقط a-z, 0-9, _")
        await set_state(ctx.ss, uid, "cm_resp", {"pk": pk, "name": name})
        return await ctx.send(f"✍️ پاسخ دستور /{name} را بفرستید:")
    if st == "cm_resp" and b:
        await DB.execute("""INSERT INTO bot_commands(bot_pk,command,response) VALUES($1,$2,$3)
            ON CONFLICT(bot_pk,command) DO UPDATE SET response=EXCLUDED.response""", pk, data["name"], text[:3500])
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ دستور ذخیره شد.", [[B("🔙", f"cm:{pk}")]])
    if st == "vr_name" and b:
        name = text.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,31}", name) or name in BUILTIN_VARS:
            return await ctx.send("❌ نام نامعتبر یا رزروشده است.")
        exists = await DB.fetchval("SELECT 1 FROM bot_variables WHERE bot_pk=$1 AND name=$2", pk, name)
        n = await DB.fetchval("SELECT count(*) FROM bot_variables WHERE bot_pk=$1", pk)
        if not exists and n >= FREE_VARIABLES and not is_premium(await owner_row(b)):
            await clear_state(ctx.ss, uid)
            return await ctx.send(f"⚠️ پلن رایگان: حداکثر {FREE_VARIABLES} متغیر.", [[B("💎 اشتراک", "sub")]])
        await set_state(ctx.ss, uid, "vr_val", {"pk": pk, "name": name})
        return await ctx.send(f"مقدار {{{name}}} را بفرستید:")
    if st == "vr_val" and b:
        await DB.execute("""INSERT INTO bot_variables(bot_pk,name,value) VALUES($1,$2,$3)
            ON CONFLICT(bot_pk,name) DO UPDATE SET value=EXCLUDED.value""", pk, data["name"], text[:500])
        await clear_state(ctx.ss, uid)
        return await ctx.send("✅ ذخیره شد.", [[B("🔙", f"vr:{pk}")]])
    if st == "co_in" and b:
        parts = text.translate(_DIG).split()
        try:
            target, amt = int(parts[0]), int(parts[1])
        except (ValueError, IndexError):
            return await ctx.send("❌ قالب: 123456 50")
        bal = await adjust_coins(pk, target, amt, "owner_adjust", ctx.uid)
        await clear_state(ctx.ss, uid)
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
        await set_state(ctx.ss, uid, "bc_confirm", {"scope": scope, "text": text[:3500], "limit": limit})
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
    st, d = await get_state(ctx.ss, ctx.uid)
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
    await clear_state(ctx.ss, ctx.uid)
    await show(ctx, f"📢 ارسال #{bid} شروع شد؛ گزارش پایان برایتان فرستاده می‌شود.", [[B("⛔ لغو ارسال", f"bcx:{bid}")]])


async def cancel_broadcast(ctx, bid):
    r = await DB.fetchval("UPDATE broadcasts SET status='cancelled' WHERE id=$1 AND status='running' AND (owner_id=$2 OR $3) RETURNING id",
                          bid, ctx.uid, ctx.admin)
    await show(ctx, "⛔ ارسال لغو شد." if r else "ارسال در حال اجرا نیست.", [[B("🏠", "home")]])


async def run_broadcast(bid, limit):
    sent = failed = 0
    try:
        bc = await DB.fetchrow("SELECT * FROM broadcasts WHERE id=$1", bid)
        report_token = BUILDER_TOKEN
        if bc["scope"] > 0:
            rt = await DB.fetchval("SELECT token_enc FROM bots WHERE id=$1", bc["scope"])
            if rt:
                report_token = dec(rt)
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
        await API.safe_send(report_token, bc["owner_id"],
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
    if days <= 0:
        # همیشگی ≈ ۱۰۰ سال
        await DB.execute(
            "UPDATE users SET plan_until=now()+interval '100 years', bot_limit=$2 WHERE user_id=$1", uid, limit)
        label = "همیشگی ♾️"
    else:
        await DB.execute(
            "UPDATE users SET plan_until=GREATEST(COALESCE(plan_until,now()),now())+make_interval(days=>$2), "
            "bot_limit=$3 WHERE user_id=$1", uid, days, limit)
        label = None
    u = await DB.fetchrow("SELECT plan_until FROM users WHERE user_id=$1", uid)
    until_txt = label or fmt_dt(u["plan_until"])
    await API.safe_send(BUILDER_TOKEN, uid, f"💎 اشتراک ویژه فعال شد!\nتا: {until_txt}\nسقف ربات: {limit}")
    OWNER_CACHE.pop(uid, None)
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
        rows = await DB.fetch("SELECT id,user_id,days FROM purchase_requests WHERE status='pending' ORDER BY id")
        return await show(ctx, f"🛒 درخواست‌های خرید ({len(rows)})\nبرای مدت دلخواه از /grant استفاده کنید.",
                          [[B(f"#{r['id']} · {r['user_id']}", f"adun:{r['user_id']}"),
                            B(f"✅{r['days']}", f"adpa:{r['id']}:{r['days']}"), B("❌", f"adpr:{r['id']}")] for r in rows]
                          + [[B("🔙", "ad")]])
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
        await clear_state(ctx.ss, ctx.uid)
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
        await clear_state(ctx.ss, ctx.uid)
        return await ctx.send("❌ پیدا نشد." if r is None else f"✅ موجودی جدید: {r}", [[B("🛠", "ad")]])
    if st == "ad_restore_file":
        if not ctx.document:
            return await ctx.send("❌ فایل بفرستید (یا /cancel).")
        try:
            fi = await API.call(BUILDER_TOKEN, "getFile", {"file_id": ctx.document["file_id"]})
            url = f"{API_BASE}/file/bot{BUILDER_TOKEN}/{fi['file_path']}"
            async with API.session.get(url, timeout=aiohttp.ClientTimeout(total=60)) as r:
                payload = json.loads(await r.read())
            await clear_state(ctx.ss, ctx.uid)
            await ctx.send("♻️ در حال بازیابی...")
            await do_restore(payload)
            return await ctx.send("✅ بازیابی انجام شد.")
        except Exception as e:
            return await ctx.send(f"❌ بازیابی از فایل ناموفق: {e!r}\n(دریافت فایل از API بله مستندسازی/آزمایش نشده؛ از /restore ID استفاده کنید.)")


# ───────────────────────── پشتیبان‌گیری ─────────────────────────
# جداول سنگین/غیرضروری برای فایل ارسالی (در DB کامل می‌ماند)
_BACKUP_SKIP_SEND = {"error_log", "broadcast_log"}


async def make_backup():
    tables = {}
    async with DB.acquire() as c:
        for t in BACKUP_TABLES:
            tables[t] = await c.fetchval(
                f"SELECT COALESCE(jsonb_agg(to_jsonb(x)),'[]'::jsonb) FROM {t} x")
    payload = json.dumps({"version": 1, "created": now().isoformat(), "tables": tables}, ensure_ascii=False)
    raw = payload.encode("utf-8")
    bid = await DB.fetchval(
        "INSERT INTO backups(size,data) VALUES($1,$2) RETURNING id", len(raw), payload)
    await DB.execute(
        "DELETE FROM backups WHERE id NOT IN (SELECT id FROM backups ORDER BY id DESC LIMIT 10)")
    return bid, payload


def _gzip_bytes(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9) as gz:
        gz.write(data)
    return buf.getvalue()


def _zip_bytes(filename: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with __import__("zipfile").ZipFile(buf, "w", compression=__import__("zipfile").ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr(filename, data)
    return buf.getvalue()


async def send_backup(manual=False):
    """بکاپ → فقط کانال با #باتینو. آپلود با zip (سازگارتر با API بله)."""
    bid, payload = await make_backup()
    # فایل ارسالی سبک‌تر: جداول لاگ حذف شوند
    try:
        obj = json.loads(payload)
        for t in _BACKUP_SKIP_SEND:
            obj.get("tables", {}).pop(t, None)
        send_payload = json.dumps(obj, ensure_ascii=False)
    except Exception:
        send_payload = payload
    raw = send_payload.encode("utf-8")
    inner = f"botino-backup-{bid}.json"
    # اول zip (معمولاً API بله با zip بهتر کار می‌کند)
    zdata = _zip_bytes(inner, raw)
    name = f"botino-backup-{bid}-{now().strftime('%Y%m%d-%H%M')}.zip"
    caption = (
        f"#باتینو 💾 پشتیبان #{bid}\n"
        f"📦 خام: {len(raw) // 1024}KB → فشرده: {len(zdata) // 1024}KB\n"
        f"{'دستی' if manual else 'خودکار'} | توکن‌ها رمزنگاری‌شده\n"
        f"#باتینو"
    )
    chat = BACKUP_CHAT_ID
    try:
        await API.call(
            BUILDER_TOKEN, "sendDocument",
            {"chat_id": str(chat), "caption": caption},
            files={"document": (name, zdata, "application/zip")},
            timeout=180, retries=4,
        )
        return
    except BaleError as e1:
        await log_error("backup-send-zip", f"{chat}: {e1}")
    # fallback: gzip
    try:
        gz = _gzip_bytes(raw)
        gname = f"botino-backup-{bid}.json.gz"
        await API.call(
            BUILDER_TOKEN, "sendDocument",
            {"chat_id": str(chat), "caption": caption},
            files={"document": (gname, gz, "application/gzip")},
            timeout=180, retries=3,
        )
        return
    except BaleError as e2:
        await log_error("backup-send-gz", f"{chat}: {e2}")
    # fallback: json خام اگر کوچک باشد (< 4MB)
    try:
        if len(raw) < 4_000_000:
            jname = f"botino-backup-{bid}.json"
            await API.call(
                BUILDER_TOKEN, "sendDocument",
                {"chat_id": str(chat), "caption": caption},
                files={"document": (jname, raw, "application/json")},
                timeout=180, retries=2,
            )
            return
    except BaleError as e3:
        await log_error("backup-send-json", f"{chat}: {e3}")
        await API.safe_send(
            BUILDER_TOKEN, ADMIN_ID,
            f"⚠️ ارسال بکاپ #{bid} ناموفق بود (zip/gz/json).\nآخرین خطا: {e3.desc or e3.code}\n"
            f"حجم خام: {len(raw) // 1024}KB — بکاپ در دیتابیس ذخیره شد.")
        return
    await API.safe_send(
        BUILDER_TOKEN, ADMIN_ID,
        f"⚠️ ارسال بکاپ #{bid} ناموفق بود. حجم {len(raw) // 1024}KB — در دیتابیس ذخیره شد.")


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
async def check_db_health() -> bool:
    """بررسی سلامت دیتابیس؛ فقط ارور (و رفع آن) به ادمین اطلاع داده می‌شود."""
    global DB_HEALTH_OK, EMERGENCY_BACKUP
    try:
        await DB.fetchval("SELECT 1")
        if not DB_HEALTH_OK:
            DB_HEALTH_OK = True
            EMERGENCY_BACKUP = False
            await API.safe_send(BUILDER_TOKEN, ADMIN_ID, "✅ ارتباط با دیتابیس برقرار شد.")
        return True
    except Exception as e:
        if DB_HEALTH_OK:
            DB_HEALTH_OK = False
            EMERGENCY_BACKUP = True
            msg = (f"🚨 مشکل دیتابیس!\n{type(e).__name__}: {e}\n"
                   "تا برطرف شدن مشکل هر ۱۰ دقیقه بکاپ اضطراری ارسال می‌شود.")
            await API.safe_send(BUILDER_TOKEN, ADMIN_ID, msg)
            await log_error("db-health", str(e))
        return False


async def maintenance_loop():
    n = 0
    while True:
        try:
            await flush_stats_buf()
            await check_db_health()
            if DB_HEALTH_OK:
                await ensure_pollers()
                if n % 20 == 0:
                    for u in await DB.fetch("SELECT user_id FROM users WHERE plan_until IS NOT NULL AND plan_until<now()"):
                        await do_revoke(u["user_id"])
                    await DB.execute("DELETE FROM error_log WHERE ts<now()-interval '30 days'")
                    await DB.execute("DELETE FROM broadcast_log WHERE created_at<now()-interval '90 days'")
                if n % 120 == 0 and n > 0:
                    await load_bad_words()
                # پاکسازی کش‌های قدیمی
                if n % 10 == 0:
                    cut = time.monotonic() - CACHE_TTL * 3
                    for d in (BOT_CACHE, OWNER_CACHE, VAR_CACHE):
                        for k in [k for k, v in d.items() if v[0] < cut]:
                            d.pop(k, None)
                    for k in [k for k, v in MENU_CACHE.items() if v[0] < cut]:
                        MENU_CACHE.pop(k, None)
        except asyncio.CancelledError:
            raise
        except Exception:
            await log_error("maintenance", traceback.format_exc())
        n += 1
        await asyncio.sleep(15)


async def backup_loop():
    """بکاپ عادی هر BACKUP_HOURS ساعت؛ در حالت اضطراری هر ۱۰ دقیقه."""
    if BACKUP_HOURS <= 0:
        return
    # اولین بکاپ کمی بعد از استارت
    await asyncio.sleep(60)
    while True:
        try:
            await send_backup()
        except asyncio.CancelledError:
            raise
        except Exception:
            await log_error("backup", traceback.format_exc())
        # فاصله بعدی
        interval = 600 if EMERGENCY_BACKUP else max(BACKUP_HOURS * 3600, 300)
        await asyncio.sleep(interval)


async def web_index(request):
    return web.Response(text="Botino is running ✅")


async def web_health(request):
    ok = [k for k, t in POLLERS.items() if not t.done()]
    return web.json_response({
        "status": "ok" if DB_HEALTH_OK else "db_error",
        "pollers": len(ok),
        "builder": "builder" in ok,
        "db_ok": DB_HEALTH_OK,
        "emergency_backup": EMERGENCY_BACKUP,
        "bad_words": len(BAD_WORDS),
    })


async def main():
    global DB, LOCKCONN, FERNET
    if not BUILDER_TOKEN or not DATABASE_URL:
        print("BUILDER_BOT_TOKEN و DATABASE_URL باید تنظیم شوند.", file=sys.stderr, flush=True)
        sys.exit(1)
    FERNET = _make_fernet()
    API.session = aiohttp.ClientSession()
    # بارگذاری لیست فحش‌ها هنگام دیپلوی
    await load_bad_words()
    dsn = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    ssl = "require" if os.getenv("DB_SSL", "0") == "1" else None
    DB = _Pool(await asyncpg.create_pool(
        dsn,
        min_size=int(os.getenv("DB_POOL_MIN", "2")),
        max_size=int(os.getenv("DB_POOL_MAX", "20")),
        max_inactive_connection_lifetime=300,
        command_timeout=30,
        init=_init_conn,
        ssl=ssl,
    ))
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
