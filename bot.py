# -*- coding: utf-8 -*-
"""
منصة توأم الحساب — نسخة احترافية مُصلحة
المبرمج: عبدالمجيد حجره
"""
import asyncio
import json
import os
import re
import time
import logging
from typing import Any, Dict, Optional

import aiohttp
from pyrogram import Client, filters, errors
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("twin")

# ─────────────────────────── الإعدادات ───────────────────────────
OWNER_ID = int(os.getenv("OWNER_ID", "5607476519"))
BOT_TOKEN = os.getenv("BOT_TOKEN", "8882477893:AAHoPuLrcxE_wFNwCUTPVw4S5Durbc4OWEs").strip()
API_ID = int(os.getenv("TG_API_ID", "34146081"))
API_HASH = os.getenv("TG_API_HASH", "75b07b10f6c2d50aed849080ca9c8e38").strip()

DATA_FILE = os.getenv("DATA_FILE", "bot_data.json")
SESSIONS_DIR = os.getenv("SESSIONS_DIR", "user_sessions")
os.makedirs(SESSIONS_DIR, exist_ok=True)

STATE_TTL = 900          # صلاحية حالة الإدخال (15 دقيقة)
DEFAULT_WELCOME = "أهلاً بك! تم استلام رسالتك."
DEFAULT_FALLBACK = "تم استلام رسالتك، سأرد عليك قريباً."

DEFAULT_AI = {
    "enabled": False,
    "base_url": "https://api.openai.com/v1/chat/completions",
    "api_key": "",
    "model": "gpt-4o-mini",
    "system_prompt": "أنت مساعد شخصي عربي مختصر ولطيف يرد نيابة عن صاحب الحساب.",
}

DEFAULT_DATA = {
    "users": [],
    "banned": [],
    "user_creds": {},
    "replies": {},
    "seen": {},
    "ai": dict(DEFAULT_AI),
}

SMART = [
    (["كيف حالك", "كيفك", "شلونك", "عامل ايه", "كيف الحال"], "الحمد لله دامك بخير 🙏 وأنت؟"),
    (["من وين", "وين اصلك", "منين"], "من عالم رقمي 🤖 وقلبي مع الطيبين 😄"),
    (["اسمك", "مين انت", "من انت"], "توأم الحساب 🤖 حاضر ومستعد!"),
    (["هلا", "مرحبا", "هاي", "السلام عليكم"], "هلا والله 🌹 نورت!"),
    (["مشتاق", "وينك", "وين غايب"], "هنا معك دايماً 💙"),
]

# ─────────────────────────── التخزين الآمن ───────────────────────────
class Store:
    """تخزين JSON مع قفل وكتابة ذرّية لمنع التلف."""

    def __init__(self, path: str):
        self.path = path
        self._lock = asyncio.Lock()
        self.data: Dict[str, Any] = self._load()

    @staticmethod
    def _default() -> Dict[str, Any]:
        return json.loads(json.dumps(DEFAULT_DATA, ensure_ascii=False))

    def _load(self) -> Dict[str, Any]:
        base = self._default()
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict):
                return base
            for k, v in base.items():
                d.setdefault(k, v)
            if not isinstance(d.get("ai"), dict):
                d["ai"] = base["ai"]
            else:
                for k, v in base["ai"].items():
                    d["ai"].setdefault(k, v)
            for k in ("users", "banned"):
                if not isinstance(d.get(k), list):
                    d[k] = []
            for k in ("user_creds", "replies", "seen"):
                if not isinstance(d.get(k), dict):
                    d[k] = {}
            return d
        except Exception:
            return base

    async def save(self) -> None:
        async with self._lock:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except Exception:
                pass


store = Store(DATA_FILE)

# ─────────────────────────── الحالات ───────────────────────────
states: Dict[int, Dict[str, Any]] = {}      # حالة موحّدة لكل مستخدم
active_clients: Dict[int, Client] = {}      # جلسات التوأم النشطة

# ─────────────────────────── أدوات مساعدة ───────────────────────────
def is_owner(user) -> bool:
    return bool(user and user.id == OWNER_ID)


def is_banned(uid: int, data: dict) -> bool:
    return str(uid) in {str(x) for x in data.get("banned", [])}


async def safe_reply(target, text: str, kb: Optional[InlineKeyboardMarkup] = None, md: bool = True):
    """إرسال رسالة مع Markdown آمن + fallback بدون تنسيق."""
    pm = ParseMode.MARKDOWN if md else None
    try:
        return await target.reply(text, parse_mode=pm, reply_markup=kb,
                                  disable_web_page_preview=True)
    except Exception:
        return await target.reply(text, parse_mode=None, reply_markup=kb,
                                  disable_web_page_preview=True)


async def safe_send(chat_id: int, text: str, kb: Optional[InlineKeyboardMarkup] = None, md: bool = True):
    pm = ParseMode.MARKDOWN if md else None
    try:
        return await bot.send_message(chat_id, text, parse_mode=pm, reply_markup=kb,
                                      disable_web_page_preview=True)
    except Exception:
        return await bot.send_message(chat_id, text, parse_mode=None, reply_markup=kb,
                                      disable_web_page_preview=True)


async def clear_state(uid: int) -> None:
    st = states.pop(uid, None)
    if st and st.get("client"):
        cli = st["client"]
        try:
            if cli.is_connected:
                await cli.stop()
        except Exception:
            pass


def state_expired(st: dict) -> bool:
    return (time.time() - float(st.get("ts", 0))) > STATE_TTL


def mask_key(k: str) -> str:
    k = (k or "").strip()
    if not k:
        return "غير مضبوط"
    if len(k) <= 8:
        return "*" * len(k)
    return k[:4] + "…" + k[-4:]


def smart_reply(text: str) -> Optional[str]:
    t = text.lower()
    for words, reply in SMART:
        for w in words:
            if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", t):
                return reply
    return None


# ─────────────────────────── الذكاء الاصطناعي ───────────────────────────
def ai_edit_target(data: dict, uid: int) -> dict:
    """المالك يعدّل الإعداد العام، والمستخدم يعدّل إعداده الشخصي."""
    if uid == OWNER_ID:
        return data.setdefault("ai", dict(DEFAULT_AI))
    creds = data.setdefault("user_creds", {}).setdefault(str(uid), {})
    return creds.setdefault("ai", {})


def resolve_ai(data: dict, uid: int) -> dict:
    g = data.get("ai") or {}
    u = {} if uid == OWNER_ID else (((data.get("user_creds") or {}).get(str(uid)) or {}).get("ai") or {})

    def pick(key: str, default: str) -> str:
        v = u.get(key)
        if v in (None, ""):
            v = g.get(key)
        if v in (None, ""):
            v = default
        return str(v)

    return {
        "enabled": bool(u.get("enabled", g.get("enabled", False))),
        "base_url": pick("base_url", DEFAULT_AI["base_url"]),
        "api_key": pick("api_key", ""),
        "model": pick("model", DEFAULT_AI["model"]),
        "system_prompt": pick("system_prompt", DEFAULT_AI["system_prompt"]),
    }


async def call_ai(text: str, cfg: dict, timeout: int = 30):
    """يرجع (الإجابة، الخطأ)."""
    if not cfg.get("enabled"):
        return None, "الذكاء الاصطناعي متوقف ⏸️"
    key = (cfg.get("api_key") or "").strip()
    if not key:
        return None, "لا يوجد مفتاح API محفوظ 🔑"
    url = (cfg.get("base_url") or DEFAULT_AI["base_url"]).strip()
    if not url.endswith("/chat/completions"):
        url = url.rstrip("/") + "/chat/completions"
    model = (cfg.get("model") or DEFAULT_AI["model"]).strip()
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": cfg.get("system_prompt") or DEFAULT_AI["system_prompt"]},
            {"role": "user", "content": text},
        ],
        "max_tokens": 300,
    }
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.post(url, headers=headers, json=payload) as resp:
                body = await resp.text()
                if resp.status != 200:
                    return None, f"HTTP {resp.status}: {body[:200]}"
                res = json.loads(body)
                choices = res.get("choices") or []
                if choices:
                    content = (choices[0].get("message") or {}).get("content")
                    if content and content.strip():
                        return content.strip(), None
                return None, "رد فارغ من الخدمة"
    except asyncio.TimeoutError:
        return None, "انتهت مهلة الاتصال"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


async def ask_external_ai(text: str, data: dict, uid: int) -> Optional[str]:
    ans, _ = await call_ai(text, resolve_ai(data, uid))
    return ans


# ─────────────────────────── توأم الحساب ───────────────────────────
def attach_twin_handlers(client: Client, owner_uid: int) -> None:
    @client.on_message(filters.private & filters.incoming & filters.text & ~filters.bot)
    async def twin_private_handler(cli, message):
        if not message.from_user:
            return
        sender_id = str(message.from_user.id)
        owner_key = str(owner_uid)
        text = (message.text or "").strip()

        data = store.data
        creds = (data.get("user_creds") or {}).get(owner_key) or {}
        welcome = (creds.get("welcome") or DEFAULT_WELCOME).strip()

        seen_map = data.setdefault("seen", {})
        seen_list = seen_map.setdefault(owner_key, [])
        if sender_id not in seen_list:
            seen_list.append(sender_id)
            await store.save()
            await safe_reply(message, welcome, md=False)

        if not text:
            return

        # 1) الردود المخصصة
        replies_map = (data.get("replies") or {}).get(owner_key) or {}
        low = text.lower()
        for key, reply in replies_map.items():
            if key and key.lower() in low:
                await safe_reply(message, reply, md=False)
                return

        # 2) الذكاء الاصطناعي الخارجي
        ai_ans = await ask_external_ai(text, data, owner_uid)
        if ai_ans:
            await safe_reply(message, ai_ans, md=False)
            return

        # 3) الردود الذكية الجاهزة
        s = smart_reply(text)
        if s:
            await safe_reply(message, s, md=False)
            return

        # 4) الرد الافتراضي
        await safe_reply(message, DEFAULT_FALLBACK, md=False)


# ─────────────────────────── لوحات المفاتيح ───────────────────────────
def welcome_start_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 بدء الاستخدام", callback_data="begin_use")],
        [InlineKeyboardButton("🔗 ربط حسابي الآن", callback_data="start_link")],
    ])


def user_panel_kb(uid: int) -> InlineKeyboardMarkup:
    connected = uid in active_clients
    status_btn = InlineKeyboardButton(
        "🟢 الحساب متصل" if connected else "🔗 ربط حسابك (API_ID/HASH)",
        callback_data="start_link",
    )
    return InlineKeyboardMarkup([
        [status_btn],
        [InlineKeyboardButton("✉️ تعديل الترحيب", callback_data="set_welcome"),
         InlineKeyboardButton("🤖 إعدادات الذكاء", callback_data="ai_menu")],
        [InlineKeyboardButton("➕ إضافة رد", callback_data="u_add_reply"),
         InlineKeyboardButton("🗑️ حذف رد", callback_data="u_del_reply")],
        [InlineKeyboardButton("📋 ردودي", callback_data="u_list_replies"),
         InlineKeyboardButton("🔌 فصل الجلسة", callback_data="u_disconnect")],
        [InlineKeyboardButton("❌ إلغاء العملية", callback_data="cancel_op")],
    ])


def owner_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 إذاعة للجميع", callback_data="broadcast"),
         InlineKeyboardButton("📊 الإحصائيات", callback_data="stats")],
        [InlineKeyboardButton("🚫 حظر عضو", callback_data="ban_user"),
         InlineKeyboardButton("✅ فك حظر عضو", callback_data="unban_user")],
        [InlineKeyboardButton("🤖 إعدادات AI العامة", callback_data="ai_menu"),
         InlineKeyboardButton("🎛️ لوحة حسابي", callback_data="begin_use")],
    ])


def ai_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 تعيين مفتاح API", callback_data="ai_key")],
        [InlineKeyboardButton("🆔 تعيين الموديل", callback_data="ai_model")],
        [InlineKeyboardButton("🌐 تعيين رابط الخدمة", callback_data="ai_url")],
        [InlineKeyboardButton("📝 تعيين توجيه النظام", callback_data="ai_prompt")],
        [InlineKeyboardButton("🔄 تفعيل / تعطيل", callback_data="ai_toggle")],
        [InlineKeyboardButton("🧪 اختبار الاتصال", callback_data="ai_test")],
        [InlineKeyboardButton("⬅️ رجوع", callback_data="begin_use")],
    ])


# ─────────────────────────── إنشاء البوت ───────────────────────────
def build_bot_client() -> Client:
    if not BOT_TOKEN or ":" not in BOT_TOKEN:
        raise SystemExit("❌ BOT_TOKEN غير صالح. عيّن المتغير BOT_TOKEN.")
    if not API_ID or not API_HASH:
        raise SystemExit("❌ يجب تعيين TG_API_ID و TG_API_HASH.")
    return Client("twin_platform_bot", bot_token=BOT_TOKEN,
                  api_id=API_ID, api_hash=API_HASH, sleep_threshold=30)


bot = build_bot_client()


async def notify_owner_on_join(user) -> None:
    uname = "@" + user.username if user.username else "لا يوجد"
    full_name = ((user.first_name or "") + " " + (user.last_name or "")).strip() or "بدون اسم"
    try:
        await safe_send(
            OWNER_ID,
            "🔔 **دخول مستخدم جديد للبوت**\n"
            "• الاسم: " + full_name + "\n"
            "• اليوزر: " + uname + "\n"
            "• الآيدي: `" + str(user.id) + "`",
        )
    except Exception:
        pass


# ─────────────────────────── تسلسل الربط ───────────────────────────
async def start_link_flow(uid: int, reply_target) -> None:
    await clear_state(uid)
    states[uid] = {"type": "link", "step": "api_id", "ts": time.time()}
    await safe_reply(reply_target,
                     "🔢 أرسل **API_ID** الخاص بحسابك (أرقام فقط):\n"
                     "💡 يمكنك إلغاء العملية في أي وقت بالأمر /cancel")


async def finalize_link(uid: int, user_cli: Client, st: dict, message) -> None:
    data = store.data
    creds_map = data.setdefault("user_creds", {})
    prev = creds_map.get(str(uid)) or {}
    creds_map[str(uid)] = {
        "api_id": st["api_id"],
        "api_hash": st["api_hash"],
        "welcome": prev.get("welcome", DEFAULT_WELCOME),
        "ai": prev.get("ai", {}),
    }
    await store.save()

    old = active_clients.pop(uid, None)
    if old and old is not user_cli:
        try:
            if old.is_connected:
                await old.stop()
        except Exception:
            pass

    attach_twin_handlers(user_cli, uid)
    try:
        if not getattr(user_cli, "is_initialized", False):
            await user_cli.initialize()
    except Exception as e:
        log.warning("initialize فشل: %s", e)

    active_clients[uid] = user_cli
    states.pop(uid, None)
    await safe_reply(message, "✅ تم ربط حسابك وتفعيل التوأم بنجاح!", kb=user_panel_kb(uid))


# ─────────────────────────── الأوامر ───────────────────────────
@bot.on_message(filters.private & filters.command("start"))
async def on_start(client, message):
    user = message.from_user
    if not user:
        return
    uid = user.id
    await clear_state(uid)
    data = store.data

    if not is_owner(user) and is_banned(uid, data):
        await safe_reply(message, "🚫 تم حظرك من استخدام هذا البوت.")
        return

    users = data.setdefault("users", [])
    if uid not in users:
        users.append(uid)
        await store.save()
        if not is_owner(user):
            await notify_owner_on_join(user)

    welcome_text = (
        "👋 أهلاً بك في منصة *توأم حسابك*.\n"
        "يمكنك إدخال بياناتك (`API_ID` و `API_HASH` ورقم الهاتف) ورسالة الترحيب والردود "
        "مباشرة من داخل البوت والتحكم بحسابك بسهولة.\n\n"
        "━━━━━━━━━━━━━━\n"
        "🧑‍💻 المبرمج: *عبدالمجيد حجره*"
    )
    await safe_reply(message, welcome_text, kb=welcome_start_kb())


@bot.on_message(filters.private & filters.command("login"))
async def on_login_cmd(client, message):
    user = message.from_user
    if not user:
        return
    if not is_owner(user) and is_banned(user.id, store.data):
        await safe_reply(message, "🚫 تم حظرك من استخدام هذا البوت.")
        return
    await start_link_flow(user.id, message)


@bot.on_message(filters.private & filters.command("cancel"))
async def on_cancel_cmd(client, message):
    user = message.from_user
    if not user:
        return
    await clear_state(user.id)
    await safe_reply(message, "✅ تم إلغاء العملية الحالية.")


# ─────────────────────────── الأزرار ───────────────────────────
@bot.on_callback_query()
async def on_callback(client, q: CallbackQuery):
    user = q.from_user
    if not user:
        return
    uid = user.id
    cb = q.data or ""
    data = store.data

    if not is_owner(user) and is_banned(uid, data):
        return await q.answer("🚫 أنت محظور من استخدام البوت.", show_alert=True)

    msg = q.message
    if msg is None:
        return await q.answer("انتهت صلاحية الرسالة.", show_alert=True)

    # ── لوحة المستخدم ──
    if cb == "begin_use":
        if is_owner(user):
            await safe_reply(
                msg,
                "👑 *لوحة تحكم المالك*\n"
                "• المستخدمون: `" + str(len(data.get("users", []))) + "`\n"
                "• المحظورون: `" + str(len(data.get("banned", []))) + "`\n"
                "• الجلسات النشطة: `" + str(len(active_clients)) + "`",
                kb=owner_panel_kb(),
            )
        else:
            creds = (data.get("user_creds") or {}).get(str(uid)) or {}
            w_msg = creds.get("welcome") or "غير مضبوطة"
            connected = "🟢 متصل" if uid in active_clients else "🔴 غير متصل"
            await safe_reply(
                msg,
                "🎛️ *لوحة تحكم حسابك*\n"
                "• الحالة: " + connected + "\n"
                "• API_ID: `" + str(creds.get("api_id") or "غير مضبوط") + "`\n"
                "• رسالة الترحيب: `" + str(w_msg) + "`",
                kb=user_panel_kb(uid),
            )
        return await q.answer()

    if cb == "cancel_op":
        await clear_state(uid)
        await safe_reply(msg, "✅ تم إلغاء العملية الحالية.")
        return await q.answer()

    if cb == "start_link":
        await start_link_flow(uid, msg)
        return await q.answer()

    if cb == "set_welcome":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "set_welcome", "ts": time.time()}
        await safe_reply(msg, "✉️ أرسل رسالة الترحيب التي ستُرسل للجدد في حسابك:")
        return await q.answer()

    if cb == "u_add_reply":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "add_reply", "ts": time.time()}
        await safe_reply(msg, "➕ أرسل الرد بهذا الشكل:\n`الكلمة => الرد`")
        return await q.answer()

    if cb == "u_del_reply":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "del_reply", "ts": time.time()}
        await safe_reply(msg, "🗑️ أرسل الكلمة المراد حذفها:")
        return await q.answer()

    if cb == "u_list_replies":
        rmap = (data.get("replies") or {}).get(str(uid), {})
        if not rmap:
            await safe_reply(msg, "لا توجد ردود مضافة لحسابك.")
        else:
            lines = ["🔑 " + str(k) + " ➜ " + str(v) for k, v in rmap.items()]
            chunk = ""
            for line in lines:
                if len(chunk) + len(line) + 1 > 3500:
                    await safe_reply(msg, chunk, md=False)
                    chunk = ""
                chunk += line + "\n"
            if chunk:
                await safe_reply(msg, chunk, md=False)
        return await q.answer()

    if cb == "u_disconnect":
        cli = active_clients.pop(uid, None)
        if cli and cli.is_connected:
            try:
                await cli.stop()
            except Exception:
                pass
        await safe_reply(msg, "🔌 تم فصل جلستك النشطة.")
        return await q.answer()

    # ── إعدادات الذكاء (متاحة للجميع — المالك = عام، المستخدم = شخصي) ──
    if cb == "ai_menu":
        cfg = resolve_ai(data, uid)
        scope = "العامة" if is_owner(user) else "الشخصية"
        await safe_reply(
            msg,
            "🤖 *إعدادات الذكاء الاصطناعي " + scope + "*\n"
            "• الحالة: " + ("مفعّل ✅" if cfg["enabled"] else "متوقف ⏸️") + "\n"
            "• الموديل: `" + cfg["model"] + "`\n"
            "• الرابط: `" + cfg["base_url"] + "`\n"
            "• المفتاح: `" + mask_key(cfg["api_key"]) + "`",
            kb=ai_menu_kb(),
        )
        return await q.answer()

    if cb == "ai_key":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "ai_key", "ts": time.time()}
        await safe_reply(msg, "🔑 أرسل مفتاح API الخارجي (سيُفعّل تلقائياً بعد الحفظ):")
        return await q.answer()

    if cb == "ai_model":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "ai_model", "ts": time.time()}
        await safe_reply(msg, "🆔 أرسل اسم/آيدي الموديل (مثال: `gpt-4o-mini` أو `llama-3.1-70b-versatile`):")
        return await q.answer()

    if cb == "ai_url":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "ai_url", "ts": time.time()}
        await safe_reply(
            msg,
            "🌐 أرسل رابط خدمة الذكاء (OpenAI-compatible):\n"
            "• OpenAI: `https://api.openai.com/v1/chat/completions`\n"
            "• Groq: `https://api.groq.com/openai/v1/chat/completions`\n"
            "• OpenRouter: `https://openrouter.ai/api/v1/chat/completions`\n"
            "• Together: `https://api.together.xyz/v1/chat/completions`\n"
            "💡 يكفي إرسال الرابط الأساسي وسأكمل المسار تلقائياً.",
        )
        return await q.answer()

    if cb == "ai_prompt":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "ai_prompt", "ts": time.time()}
        await safe_reply(msg, "📝 أرسل توجيه النظام (System Prompt) الذي يحدد شخصية التوأم:")
        return await q.answer()

    if cb == "ai_toggle":
        target = ai_edit_target(data, uid)
        target["enabled"] = not bool(target.get("enabled", False))
        await store.save()
        cfg = resolve_ai(data, uid)
        await safe_reply(msg, "🤖 تم " + ("تفعيل ✅" if cfg["enabled"] else "تعطيل ⏸️") + " الذكاء الاصطناعي.",
                         kb=ai_menu_kb())
        return await q.answer()

    if cb == "ai_test":
        cfg = resolve_ai(data, uid)
        await q.answer("⏳ جارٍ الاختبار...")
        ans, err = await call_ai("قل: تم الاختبار بنجاح", cfg, timeout=25)
        if ans:
            await safe_reply(msg, "🧪 *نتيجة الاختبار:*\n`" + ans[:500] + "`")
        else:
            await safe_reply(msg, "❌ *فشل الاختبار:*\n`" + str(err)[:400] + "`", md=False)
        return

    # ── أزرار المالك فقط ──
    if not is_owner(user):
        return await q.answer("هذا الزر مخصص للمالك فقط.", show_alert=True)

    if cb == "broadcast":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "broadcast", "ts": time.time()}
        await safe_reply(msg, "📢 أرسل نص الإذاعة ليتم إرساله إلى جميع المستخدمين:")
    elif cb == "stats":
        await safe_reply(
            msg,
            "📊 *إحصائيات المنصة*\n"
            "• المستخدمون: `" + str(len(data.get("users", []))) + "`\n"
            "• المحظورون: `" + str(len(data.get("banned", []))) + "`\n"
            "• الجلسات النشطة: `" + str(len(active_clients)) + "`",
        )
    elif cb == "ban_user":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "ban_user", "ts": time.time()}
        await safe_reply(msg, "🚫 أرسل **ID العضو** لحظره من استخدام البوت:")
    elif cb == "unban_user":
        await clear_state(uid)
        states[uid] = {"type": "admin", "mode": "unban_user", "ts": time.time()}
        await safe_reply(msg, "✅ أرسل **ID العضو** لفك الحظر عنه:")

    return await q.answer()


# ─────────────────────────── معالجة النصوص ───────────────────────────
@bot.on_message(filters.private & filters.text & ~filters.command(["start", "login", "cancel"]))
async def on_text(client, message):
    user = message.from_user
    if not user:
        return
    uid = user.id
    text = (message.text or "").strip()
    data = store.data

    if not is_owner(user) and is_banned(uid, data):
        return

    st = states.get(uid)
    if st and state_expired(st):
        await clear_state(uid)
        st = None

    # ══════════ تسلسل الربط ══════════
    if st and st.get("type") == "link":
        step = st.get("step")

        if step == "api_id":
            if not text.isdigit() or len(text) < 3:
                await safe_reply(message, "❌ أرسل **API_ID** أرقاماً صحيحة فقط.")
                return
            st["api_id"] = int(text)
            st["step"] = "api_hash"
            st["ts"] = time.time()
            await safe_reply(message, "🔑 ممتاز. الآن أرسل **API_HASH** الخاص بحسابك:")
            return

        if step == "api_hash":
            if len(text) < 10:
                await safe_reply(message, "❌ **API_HASH** غير صالح، أرسله بشكل صحيح.")
                return
            st["api_hash"] = text
            st["step"] = "phone"
            st["ts"] = time.time()
            await safe_reply(message, "📱 أرسل **رقم هاتفك** بصيغة دولية (مثال: `+967711000771`):")
            return

        if step == "phone":
            phone = text.replace(" ", "")
            if not phone.startswith("+"):
                phone = "+" + phone.lstrip("+")
            session_path = os.path.join(SESSIONS_DIR, "user_" + str(uid))
            user_cli = Client(session_path, api_id=st["api_id"], api_hash=st["api_hash"])
            try:
                await user_cli.connect()
                sent = await user_cli.send_code(phone)
            except Exception as e:
                try:
                    if user_cli.is_connected:
                        await user_cli.disconnect()
                except Exception:
                    pass
                await clear_state(uid)
                await safe_reply(message, "❌ تعذر إرسال الكود: `" + str(e)[:300] + "`")
                return

            st["phone"] = phone
            st["phone_code_hash"] = sent.phone_code_hash
            st["client"] = user_cli
            st["step"] = "code"
            st["ts"] = time.time()
            await safe_reply(message, "📩 تم إرسال الكود وإنشاء ملف الجلسة. أرسل كود التحقق الآن:")
            return

        if step == "code":
            code = text.replace(" ", "").replace("-", "")
            user_cli = st["client"]
            try:
                await user_cli.sign_in(st["phone"], st["phone_code_hash"], code)
            except errors.SessionPasswordNeeded:
                st["step"] = "password"
                st["ts"] = time.time()
                await safe_reply(message, "🔐 الحساب محمي بكلمة مرور (2FA). أرسل كلمة المرور:")
                return
            except Exception as e:
                try:
                    if user_cli.is_connected:
                        await user_cli.disconnect()
                except Exception:
                    pass
                await clear_state(uid)
                await safe_reply(message, "❌ خطأ في الكود: `" + str(e)[:300] + "`")
                return

            await finalize_link(uid, user_cli, st, message)
            return

        if step == "password":
            user_cli = st["client"]
            try:
                await user_cli.check_password(text)
            except Exception as e:
                try:
                    if user_cli.is_connected:
                        await user_cli.disconnect()
                except Exception:
                    pass
                await clear_state(uid)
                await safe_reply(message, "❌ كلمة المرور خاطئة: `" + str(e)[:300] + "`")
                return

            await finalize_link(uid, user_cli, st, message)
            return

    # ══════════ أوضاع الإدارة ══════════
    mode = st.get("mode") if st and st.get("type") == "admin" else None

    if mode == "set_welcome":
        creds_map = data.setdefault("user_creds", {})
        entry = creds_map.setdefault(str(uid), {"api_id": 0, "api_hash": "", "welcome": ""})
        entry["welcome"] = text
        await store.save()
        states.pop(uid, None)
        await safe_reply(message, "✅ تم حفظ رسالة الترحيب الخاصة بحسابك.")
        return

    if mode == "add_reply":
        if "=>" not in text:
            await safe_reply(message, "❌ الصيغة غير صحيحة. أرسل: `الكلمة => الرد`")
            return
        k, r = [x.strip() for x in text.split("=>", 1)]
        if not k or not r:
            await safe_reply(message, "❌ الكلمة والرد لا يجب أن يكونا فارغين.")
            return
        rmap = data.setdefault("replies", {}).setdefault(str(uid), {})
        rmap[k] = r
        await store.save()
        states.pop(uid, None)
        await safe_reply(message, "✅ تم حفظ الرد:\n🔑 " + k + " ➜ " + r, md=False)
        return

    if mode == "del_reply":
        rmap = data.setdefault("replies", {}).setdefault(str(uid), {})
        if text in rmap:
            del rmap[text]
            await store.save()
            await safe_reply(message, "🗑️ تم حذف: " + text, md=False)
        else:
            await safe_reply(message, "لم أجد هذه الكلمة.")
        states.pop(uid, None)
        return

    if mode in ("ai_key", "ai_model", "ai_url", "ai_prompt"):
        target = ai_edit_target(data, uid)
        if mode == "ai_key":
            target["api_key"] = text
            target["enabled"] = True
            note = "🔑 تم حفظ مفتاح AI وتفعيله."
        elif mode == "ai_model":
            target["model"] = text
            note = "🆔 تم حفظ الموديل: `" + text + "`"
        elif mode == "ai_url":
            url = text
            if not url.endswith("/chat/completions"):
                url = url.rstrip("/") + "/chat/completions"
            target["base_url"] = url
            note = "🌐 تم حفظ رابط الخدمة: `" + url + "`"
        else:
            target["system_prompt"] = text
            note = "📝 تم حفظ توجيه النظام."
        await store.save()
        states.pop(uid, None)
        await safe_reply(message, note, kb=ai_menu_kb())
        return

    if not is_owner(user):
        return

    if mode == "ban_user":
        if text.isdigit():
            target_id = int(text)
            if target_id == OWNER_ID:
                await safe_reply(message, "❌ لا يمكن حظر المالك.")
            else:
                banned = {int(x) for x in data.get("banned", []) if str(x).isdigit()}
                banned.add(target_id)
                data["banned"] = sorted(banned)
                await store.save()
                cli = active_clients.pop(target_id, None)
                if cli and cli.is_connected:
                    try:
                        await cli.stop()
                    except Exception:
                        pass
                await safe_reply(message, "🚫 تم حظر العضو `" + str(target_id) + "` من استخدام البوت.")
        else:
            await safe_reply(message, "❌ أرسل ID رقمياً صحيحاً.")
        states.pop(uid, None)
        return

    if mode == "unban_user":
        if text.isdigit():
            target_id = int(text)
            data["banned"] = [x for x in data.get("banned", []) if str(x) != str(target_id)]
            await store.save()
            await safe_reply(message, "✅ تم فك الحظر عن العضو `" + str(target_id) + "`.")
        else:
            await safe_reply(message, "❌ أرسل ID رقمياً صحيحاً.")
        states.pop(uid, None)
        return

    if mode == "broadcast":
        users = [int(x) for x in data.get("users", []) if str(x).isdigit()]
        banned = {int(x) for x in data.get("banned", []) if str(x).isdigit()}
        sent_ok = 0
        sent_fail = 0
        for target_id in users:
            if target_id in banned:
                continue
            try:
                await bot.send_message(target_id, "📢 **إذاعة عامة:**\n\n" + text,
                                       parse_mode=ParseMode.MARKDOWN)
                sent_ok += 1
            except errors.FloodWait as fw:
                await asyncio.sleep(fw.value + 1)
                try:
                    await bot.send_message(target_id, "📢 **إذاعة عامة:**\n\n" + text,
                                           parse_mode=ParseMode.MARKDOWN)
                    sent_ok += 1
                except Exception:
                    sent_fail += 1
            except Exception:
                sent_fail += 1
            await asyncio.sleep(0.3)
        states.pop(uid, None)
        await safe_reply(message,
                         "✅ اكتملت الإذاعة.\n• نجح: `" + str(sent_ok) + "`\n• فشل: `" + str(sent_fail) + "`")
        return


# ─────────────────────────── استعادة الجلسات ───────────────────────────
async def restore_saved_sessions() -> None:
    data = store.data
    creds_map = data.get("user_creds") or {}
    banned = {str(x) for x in data.get("banned", [])}

    for fname in sorted(os.listdir(SESSIONS_DIR)):
        if not fname.endswith(".session"):
            continue
        base = fname[:-len(".session")]
        if not base.startswith("user_"):
            continue
        uid_str = base[len("user_"):]
        if not uid_str.isdigit() or uid_str in banned:
            continue
        uid = int(uid_str)
        if uid in active_clients:
            continue
        creds = creds_map.get(uid_str) or {}
        api_id = creds.get("api_id")
        api_hash = creds.get("api_hash")
        if not api_id or not api_hash:
            continue
        spath = os.path.join(SESSIONS_DIR, base)
        cli = Client(spath, api_id=int(api_id), api_hash=str(api_hash))
        try:
            attach_twin_handlers(cli, uid)
            await cli.start()
            active_clients[uid] = cli
            log.info("✅ استعادة جلسة المستخدم: %s", uid)
        except Exception as e:
            log.warning("⚠️ تعذر استعادة جلسة %s: %s", uid, e)
            try:
                if cli.is_connected:
                    await cli.stop()
            except Exception:
                pass


async def stop_all_clients() -> None:
    for uid, cli in list(active_clients.items()):
        try:
            if cli and cli.is_connected:
                await cli.stop()
        except Exception:
            pass
    active_clients.clear()
    for uid in list(states.keys()):
        await clear_state(uid)
    try:
        if bot.is_connected:
            await bot.stop()
    except Exception:
        pass


# ─────────────────────────── التشغيل ───────────────────────────
async def main() -> None:
    log.info("🚀 تشغيل منصة توأم الحساب...")
    await bot.start()
    await restore_saved_sessions()
    log.info("✅ البوت جاهز ويعمل.")
    try:
        await asyncio.Event().wait()
    finally:
        await stop_all_clients()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n⏹️ تم إيقاف البوت.")
    except Exception as e:
        log.exception("خطأ قاتل: %s", e)
    finally:
        print("🔒 تم إنهاء حلقة التشغيل.")
