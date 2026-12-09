import static_ffmpeg

static_ffmpeg.add_paths()

"""
Telegram musiqa bot (O'zbekcha / Русский)

- /start -> til tanlash (🇺🇿 / 🇷🇺), keyin hamma narsa shu tilda
- /lang -> tilni keyin ham o'zgartirish mumkin
- Artist yoki qo'shiq nomi -> ro'yxat -> raqam -> [🎵 Audio] [🎬 Video]
- Ovozli xabar / audio -> Shazam aniqlaydi -> [🎵 Audio] [🎬 Video]
- YouTube / Instagram / TikTok havolasi -> [🎵 Musiqa] [🎬 Video] [❌]
- Oddiy video yuborilsa -> dumaloq (round) video
- /bass, /top, /round, /contact
- Admin: /xabar, /users, /bekor

Talab: aiogram >= 3.4
"""

import asyncio
import contextlib
import glob
import html
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time

import yt_dlp
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    ChatMemberUpdated,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReactionTypeEmoji,
)
import hashlib
import hmac
import struct
import uuid

import providers
from providers import (
    MAX_DURATION,
    MAX_FILE_MB,
    PREVIEW_SUFFIX,
    _common_opts,
    _extract,
    _find_file,
)

# ============================================================================
# .env faylini o'qish (qo'shimcha kutubxona kerak emas)
# ============================================================================
def _load_env(path: str):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# ============================================================================
# SOZLAMALAR
# ============================================================================
YOUTUBE_URL = "https://www.youtube.com/@baxaaff"
OWNER_USERNAME = "bahodir_184"
OWNER_NAME = "Bahodir"
FREE_SONGS = 1
MIN_GATE_SECONDS = 10
SHOW_ERRORS = os.getenv("SHOW_ERRORS", "1") == "1"
ADMIN_IDS = set()   # .env faylidagi ADMIN_IDS dan olinadi
ADMIN_IDS |= {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
UPLOAD_TIMEOUT = 300
REACTION = "⚡"
DEFAULT_LANG = "uz"

BASS_QUERY = "uzbek bass mashina musiqa"
TOP_QUERY = "uzbek top qo'shiqlar 2026"

VIDEO_HEIGHTS = [720, 480, 360]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(BASE_DIR, "users.json")
CACHE_FILE = os.path.join(BASE_DIR, "file_cache.json")


def _read_tokens():
    """BOT_TOKENS (vergul bilan) yoki token.txt (har qatorga bittadan) -> tokenlar ro'yxati."""
    raw = os.getenv("BOT_TOKENS") or os.getenv("BOT_TOKEN") or ""
    tf = os.path.join(BASE_DIR, "token.txt")
    if not raw and os.path.exists(tf):
        raw = open(tf, encoding="utf-8").read()
    toks = [x.strip() for x in re.split(r"[,\s]+", raw) if x.strip()]
    return list(dict.fromkeys(toks))


TOKENS = _read_tokens()

dp = Dispatcher()


# ============================================================================
# Shazam API (shazamio o'rniga — Python 3.13 bilan muvofiqligi uchun)
# ============================================================================
class Shazam:
    """Shazam APIga to'g'ridan-to'g'ri HTTP so'rov yuboradi."""

    _URL = "https://api.shazam.com/discovery/v5/recognizeByFile"
    _HEADERS = {
        "Content-Type": "application/octet-stream",
        "User-Agent": "Shazam/3.44.0 CFNetwork/1240.0.4 Darwin/20.6.0",
    }

    @staticmethod
    def _build_query() -> dict:
        return {
            "referrer": "https://www.shazam.com/",
            "test": "false",
            "nsid": str(uuid.uuid4()),
            "songc": "5",
            "timezone": "Europe/Moscow",
        }

    async def recognize(self, path: str):
        """Fayl yo'lini qabul qilib, Shazam natijasini qaytaradi."""
        import aiohttp
        with open(path, "rb") as f:
            data = f.read()
        params = self._build_query()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    self._URL,
                    params=params,
                    data=data,
                    headers=self._HEADERS,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as resp:
                    return await resp.json(content_type=None)
        except Exception as e:
            logging.warning("Shazam so'rovida xato: %s", e)
            return None


shazam = Shazam()


# ============================================================================
# TILLAR (uz / ru)
# ============================================================================
STR = {
    "uz": {
        "hello": "Salom, <b>{name}</b>! ✨\n\n",
        "help": (
            "🎧 <b>Musiqa olami sizni kutmoqda...</b>\n\n"
            "🎤 Artist ismini yoki qo'shiq nomini yozing — audio yoki video qilib beraman\n\n"
            "🎙 Qulog'ingizga chalingan, lekin nomini bilmagan kuyingiz bormi? "
            "Ovozli xabar yuboring — men uni topaman\n\n"
            "🔗 YouTube, Instagram yoki TikTok havolasini tashlang — musiqa yoki video tanlaysiz\n\n"
            "🔊 /bass — o'zbekcha bass qo'shiqlar\n"
            "🔥 /top — o'zbek top qo'shiqlar\n\n"
            "🔮 Oddiy videoni yuboring — u dumaloq bo'lib qaytadi\n\n"
            "🌐 /lang — tilni o'zgartirish\n\n"
            "🎁 Birinchi yuklash — sovg'a. Keyingisi uchun kanalimizga obuna bo'ling 😉"
        ),
        "lang_saved": "✅ Til: O'zbekcha 🇺🇿",
        "gate_text": (
            "🎁 Birinchi yuklash sovg'a edi!\n\n"
            "Davom etish uchun avval YouTube kanalimizga <b>obuna bo'ling</b> 🙏\n"
            "Obuna bo'lgach, <b>«✅ Davom etish»</b> ni bosing."
        ),
        "btn_youtube": "▶️ YouTube kanalga kirish",
        "btn_continue": "✅ Davom etish",
        "btn_audio": "🎵 Audio",
        "btn_video": "🎬 Video",
        "btn_music": "🎵 Musiqa",
        "btn_cancel": "❌ Bekor qilish",
        "btn_contact": "💬 Dasturchiga yozish",
        "prep_video": "⏳ Video tayyorlanmoqda...",
        "prep_song": "⏳ Qo'shiq tayyorlanmoqda...",
        "prep": "⏳ Tayyorlanmoqda...",
        "loading": "⏳ Yuklanmoqda...",
        "dl_fail_other": "Yuklab bo'lmadi 😕 Boshqasini tanlang.\n",
        "dl_fail_search": "Yuklab bo'lmadi 😕 Qaytadan qidirib ko'ring.\n",
        "not_recognized": "😕 Qo'shiq aniqlanmadi. Musiqa aniqroq eshitiladigan 10–20 soniyalik parcha yuboring.",
        "found": "✅ Topildi: <b>{artist} — {title}</b>",
        "searching_song": "\n🔎 Qo'shiq izlanmoqda...",
        "no_full": "\nLekin to'liq faylni topa olmadim.",
        "how": "Qanday yuklab beray?",
        "how_nl": "\n\nQanday yuklab beray?",
        "loading_nl": "\n⏳ Yuklanmoqda...",
        "nothing": "Hech narsa topilmadi 😕",
        "pick_number": "\n\nRaqamni bosing 🎶",
        "bass_wait": "🔊 Bass qo'shiqlar qidirilmoqda...",
        "top_wait": "🔥 Top qo'shiqlar qidirilmoqda...",
        "bass_head": "🔊 <b>O'zbekcha bass qo'shiqlar</b>",
        "top_head": "🔥 <b>O'zbek top qo'shiqlar</b>",
        "err": "Xatolik yuz berdi, keyinroq urinib ko'ring.",
        "searching": "🔎 Qidiryapman...",
        "round_info": (
            "🔮 <b>Dumaloq video</b>\n\n"
            "Menga oddiy videoni yuboring — men uni dumaloq (round) qilib qaytaraman.\n"
            "Video 60 soniyagacha va 20 MB dan kichik bo'lsin."
        ),
        "contact": "👨‍💻 Dasturchi bilan bog'lanish:\n\nBot yaratuvchisi: <b>{name}</b>\nTelegram: @{user}",
        "round_wait": "🔄 Dumaloq video tayyorlanmoqda...",
        "round_fail": "Videoni aylantirib bo'lmadi 😕 Video 20 MB dan kichik bo'lishi kerak.",
        "round_note": "ℹ️ Dumaloq video uzog'i bilan 60 soniya bo'lgani uchun boshidagi 60 soniya olindi.",
        "listening": "🎧 Tinglayapman...",
        "media_fail": "Xatolik yuz berdi. Fayl 20 MB dan kichik bo'lishi kerak.",
        "link_ok": "🔗 Havola qabul qilindi. Nima kerak?",
        "link_old": "Havola eskirgan, qaytadan yuboring.",
        "video_fail": "Videoni yuklab bo'lmadi 😕\n",
        "music_fail": "Musiqani aniqlab bo'lmadi 😕\n",
        "cancelled": "Bekor qilindi",
        "gate_warn": "❗ Avval YouTube kanalga kirib, obuna bo'ling!\nKeyin «Davom etish» ni bosing.",
        "thanks_alert": "✅ Rahmat!",
        "thanks_msg": "✅ Rahmat! Davom etamiz 🎶",
        "caption_music": "🎵 {artist} — {title}",
        "h_notfound": "Video 10 daqiqadan uzun yoki 48 MB dan katta bo'lishi mumkin.",
        "h_403": "YouTube vaqtincha bloklayapti. Birozdan keyin qayta urinib ko'ring.",
        "h_insta": "Instagram kirish (login) talab qilyapti. Serverga cookies.txt qo'shish kerak.",
        "h_login": "Video yopiq yoki kirish (login) talab qilinyapti.",
        "h_ffmpeg": "ffmpeg bilan muammo bor.",
        "h_unsupported": "Bu havola qo'llab-quvvatlanmaydi.",
        "h_format": (
            "Bu video uchun mos format topilmadi. "
            "yt-dlp ni yangilang: pip install -U \"yt-dlp[default]\" va deno o'rnating."
        ),
        "h_timeout": "Telegramga yuklash sekin bo'ldi (internet). Qayta urinib ko'ring.",
        "h_net": "Internet yoki sayt bilan muammo, birozdan keyin qayta urinib ko'ring.",
        "h_expired": "Bu natija eskirgan. Qo'shiqni qaytadan qidiring.",
        "reset_ok": "♻️ Hisobingiz tiklandi (sinov uchun).",
    },
    "ru": {
        "hello": "Привет, <b>{name}</b>! ✨\n\n",
        "help": (
            "🎧 <b>Мир музыки ждёт вас...</b>\n\n"
            "🎤 Напишите имя исполнителя или название песни — пришлю аудио или видео\n\n"
            "🎙 Есть мелодия, название которой вы не знаете? "
            "Отправьте голосовое сообщение — я её найду\n\n"
            "🔗 Отправьте ссылку на YouTube, Instagram или TikTok — выберете музыку или видео\n\n"
            "🔊 /bass — узбекские басовые песни\n"
            "🔥 /top — топ узбекских песен\n\n"
            "🔮 Отправьте обычное видео — я верну его круглым\n\n"
            "🌐 /lang — сменить язык\n\n"
            "🎁 Первая загрузка — в подарок. Для следующей подпишитесь на наш канал 😉"
        ),
        "lang_saved": "✅ Язык: Русский 🇷🇺",
        "gate_text": (
            "🎁 Первая загрузка была в подарок!\n\n"
            "Чтобы продолжить, сначала <b>подпишитесь</b> на наш YouTube-канал 🙏\n"
            "После подписки нажмите <b>«✅ Продолжить»</b>."
        ),
        "btn_youtube": "▶️ Перейти на YouTube-канал",
        "btn_continue": "✅ Продолжить",
        "btn_audio": "🎵 Аудио",
        "btn_video": "🎬 Видео",
        "btn_music": "🎵 Музыка",
        "btn_cancel": "❌ Отмена",
        "btn_contact": "💬 Написать разработчику",
        "prep_video": "⏳ Видео готовится...",
        "prep_song": "⏳ Песня готовится...",
        "prep": "⏳ Готовится...",
        "loading": "⏳ Загружается...",
        "dl_fail_other": "Не удалось загрузить 😕 Выберите другое.\n",
        "dl_fail_search": "Не удалось загрузить 😕 Попробуйте найти заново.\n",
        "not_recognized": "😕 Песня не распознана. Отправьте фрагмент 10–20 секунд, где музыка слышна чётче.",
        "found": "✅ Найдено: <b>{artist} — {title}</b>",
        "searching_song": "\n🔎 Ищу песню...",
        "no_full": "\nНо полный файл найти не удалось.",
        "how": "Как загрузить?",
        "how_nl": "\n\nКак загрузить?",
        "loading_nl": "\n⏳ Загружается...",
        "nothing": "Ничего не найдено 😕",
        "pick_number": "\n\nНажмите на номер 🎶",
        "bass_wait": "🔊 Ищу басовые песни...",
        "top_wait": "🔥 Ищу топ песни...",
        "bass_head": "🔊 <b>Узбекские басовые песни</b>",
        "top_head": "🔥 <b>Топ узбекских песен</b>",
        "err": "Произошла ошибка, попробуйте позже.",
        "searching": "🔎 Ищу...",
        "round_info": (
            "🔮 <b>Круглое видео</b>\n\n"
            "Отправьте мне обычное видео — я верну его круглым.\n"
            "Видео должно быть до 60 секунд и меньше 20 МБ."
        ),
        "contact": "👨‍💻 Связь с разработчиком:\n\nСоздатель бота: <b>{name}</b>\nTelegram: @{user}",
        "round_wait": "🔄 Круглое видео готовится...",
        "round_fail": "Не удалось преобразовать видео 😕 Видео должно быть меньше 20 МБ.",
        "round_note": "ℹ️ Круглое видео — максимум 60 секунд, поэтому взяты первые 60 секунд.",
        "listening": "🎧 Слушаю...",
        "media_fail": "Произошла ошибка. Файл должен быть меньше 20 МБ.",
        "link_ok": "🔗 Ссылка принята. Что нужно?",
        "link_old": "Ссылка устарела, отправьте заново.",
        "video_fail": "Не удалось загрузить видео 😕\n",
        "music_fail": "Не удалось распознать музыку 😕\n",
        "cancelled": "Отменено",
        "gate_warn": "❗ Сначала зайдите на YouTube-канал и подпишитесь!\nЗатем нажмите «Продолжить».",
        "thanks_alert": "✅ Спасибо!",
        "thanks_msg": "✅ Спасибо! Продолжаем 🎶",
        "caption_music": "🎵 {artist} — {title}",
        "h_notfound": "Видео может быть длиннее 10 минут или больше 48 МБ.",
        "h_403": "YouTube временно блокирует. Попробуйте чуть позже.",
        "h_insta": "Instagram требует вход (login). Нужно добавить cookies.txt на сервер.",
        "h_login": "Видео закрыто или требует входа (login).",
        "h_ffmpeg": "Проблема с ffmpeg.",
        "h_unsupported": "Эта ссылка не поддерживается.",
        "h_format": (
            "Для этого видео не найден подходящий формат. "
            "Обновите yt-dlp: pip install -U \"yt-dlp[default]\" и установите deno."
        ),
        "h_timeout": "Загрузка в Telegram прошла медленно (интернет). Попробуйте ещё раз.",
        "h_net": "Проблема с интернетом или сайтом, попробуйте чуть позже.",
        "h_expired": "Этот результат устарел. Найдите песню заново.",
        "reset_ok": "♻️ Ваш аккаунт сброшен (для теста).",
    },
}

COMMANDS = {
    "uz": [
        ("start", "Botni boshlash"),
        ("help", "Yordam va qo'llanma"),
        ("bass", "O'zbekcha bass qo'shiqlar"),
        ("top", "O'zbek top qo'shiqlar"),
        ("round", "Videoni dumaloq qilish"),
        ("lang", "Tilni o'zgartirish"),
        ("contact", "Dasturchi bilan bog'lanish"),
    ],
    "ru": [
        ("start", "Запустить бота"),
        ("help", "Помощь и инструкция"),
        ("bass", "Узбекские басовые песни"),
        ("top", "Топ узбекских песен"),
        ("round", "Сделать видео круглым"),
        ("lang", "Сменить язык"),
        ("contact", "Связь с разработчиком"),
    ],
}

LANG_PROMPT = "🌐 Tilni tanlang / Выберите язык"


def build_commands(lang: str, admin: bool = False):
    cmds = [BotCommand(command=c, description=d) for c, d in COMMANDS[lang]]
    if admin:
        cmds += [
            BotCommand(command="xabar", description="📣 Hammaga xabar yuborish"),
            BotCommand(command="users", description="👥 Foydalanuvchilar soni"),
            BotCommand(command="manba", description="🔌 Musiqa manbalari holati"),
        ]
    return cmds


# ============================================================================
# Vaqtinchalik papka
# ============================================================================
_stale_dirs: list = []


@contextlib.contextmanager
def work_dir():
    for d in _stale_dirs[:]:
        shutil.rmtree(d, ignore_errors=True)
        if not os.path.exists(d):
            _stale_dirs.remove(d)

    folder = tempfile.mkdtemp(prefix="musiqabot_")
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        if os.path.exists(folder):
            _stale_dirs.append(folder)


def _remove_dir(folder: str):
    shutil.rmtree(folder, ignore_errors=True)
    if os.path.exists(folder):
        _stale_dirs.append(folder)


# ============================================================================
# Ma'lumotlar
# ============================================================================
def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_json(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        logging.exception("Faylga yozishda xato: %s", path)


users = load_json(USERS_FILE)          # {user_id: {"used": n, "subscribed": bool, "lang": "uz"/"ru"/None}}
file_cache = load_json(CACHE_FILE)
search_cache = {}
pending = {}
link_store = {}
gate_state = {}
prefetch = {}
list_origin = {}


def _trim(d: dict, limit: int = 500):
    if len(d) > limit:
        d.clear()


def get_user(uid: int) -> dict:
    u = users.setdefault(str(uid), {"used": 0, "subscribed": False, "lang": None})
    u.setdefault("lang", None)
    return u


def lang_of(uid: int) -> str:
    u = users.get(str(uid)) or {}
    lg = u.get("lang")
    return lg if lg in STR else DEFAULT_LANG


def t(uid: int, key: str, **kw) -> str:
    s = STR[lang_of(uid)][key]
    return s.format(**kw) if kw else s


def is_allowed(uid: int) -> bool:
    u = get_user(uid)
    return u["subscribed"] or u["used"] < FREE_SONGS


def lang_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🇺🇿 O'zbekcha", callback_data="lang:uz"),
                InlineKeyboardButton(text="🇷🇺 Русский", callback_data="lang:ru"),
            ]
        ]
    )


def gate_keyboard(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t(uid, "btn_youtube"), url=YOUTUBE_URL)],
            [InlineKeyboardButton(text=t(uid, "btn_continue"), callback_data="go")],
        ]
    )


def close_keyboard(origin_id: int = 0) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌", callback_data=f"x:{origin_id or 0}")]]
    )


def choice_keyboard(uid: int, video_id: str, origin_id: int = 0, list_id: int = 0) -> InlineKeyboardMarkup:
    tail = f":{origin_id or 0}:{list_id or 0}"
    row = [InlineKeyboardButton(text=t(uid, "btn_audio"), callback_data=f"au:{video_id}{tail}")]
    if providers.has_video(video_id):      # video faqat YouTube'dan
        row.append(InlineKeyboardButton(text=t(uid, "btn_video"), callback_data=f"vd:{video_id}{tail}"))
    return InlineKeyboardMarkup(inline_keyboard=[row])


async def ask_subscribe(message: Message, uid: int, video_id: str, kind: str = "au", origin_id: int = 0):
    pending[uid] = (kind, video_id, origin_id)
    gate_state[uid] = {"t": time.time(), "tries": 0}
    await message.answer(t(uid, "gate_text"), reply_markup=gate_keyboard(uid))


# ============================================================================
# Reaksiya
# ============================================================================
_bg_tasks: set = set()


async def _react(bot: Bot, chat_id: int, message_id: int):
    try:
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(emoji=REACTION)],
        )
    except Exception as e:
        logging.debug("Reaksiya qo'yilmadi: %s", e)


def _is_blocked(u: dict, bot_id: int) -> bool:
    return bot_id in u.get("blocked_bots", [])


def touch_user(uid: int, bot_id: int):
    """Foydalanuvchi yozganini/bosganini eslab qoladi (oxirgi faollik vaqti, qaysi botdan)."""
    u = get_user(uid)
    now = int(time.time())
    dirty = False
    bots_used = u.setdefault("bots", [])
    if bot_id not in bots_used:
        bots_used.append(bot_id)
        dirty = True
    blocked = u.setdefault("blocked_bots", [])
    if bot_id in blocked:      # yozyapti -> demak blokdan chiqargan
        blocked.remove(bot_id)
        dirty = True
    if now - u.get("last", 0) > 300:
        dirty = True
    u["last"] = now
    if dirty:
        save_json(USERS_FILE, users)


class TouchMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user and not user.is_bot:
            touch_user(user.id, data["bot"].id)
        return await handler(event, data)


class ReactMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        if isinstance(event, Message) and event.from_user and not event.from_user.is_bot:
            if event.chat.type == "private":
                touch_user(event.from_user.id, data["bot"].id)
            task = asyncio.create_task(_react(data["bot"], event.chat.id, event.message_id))
            _bg_tasks.add(task)
            task.add_done_callback(_bg_tasks.discard)
        return await handler(event, data)


dp.message.outer_middleware(ReactMiddleware())
dp.callback_query.outer_middleware(TouchMiddleware())


# ============================================================================
# Yuklash va qidirish
# ============================================================================
def fmt_duration(seconds):
    if not seconds:
        return ""
    m, s = divmod(int(seconds), 60)
    return f" ({m}:{s:02d})"


def search_songs(query: str, limit: int = 10, suffix: str = " qo'shiq"):
    """YouTube -> SoundCloud -> Audius -> Deezer zanjiri (providers.py)."""
    return providers.search(query, limit, suffix)


def download_audio(video_id: str, folder: str):
    """video_id aslida 'token': YouTube ID yoki boshqa manba tokeni."""
    track = providers.get_track(video_id)
    if not track:
        raise providers.TrackExpired("Tugma eskirgan")
    r = providers.download_audio(track, folder)
    title = r["title"] + (PREVIEW_SUFFIX if r.get("preview") else "")
    return r["path"], title, r["artist"], r["duration"]


def _prefetch_sync(video_id: str):
    folder = tempfile.mkdtemp(prefix="musiqabot_")
    try:
        path, title, uploader, duration = download_audio(video_id, folder)
    except Exception:
        _remove_dir(folder)
        raise
    return folder, path, title, uploader, duration


async def _discard_prefetch(task):
    try:
        res = await task
    except Exception:
        return
    _remove_dir(res[0])


async def _expire_prefetch(video_id: str, task, delay: int = 600):
    await asyncio.sleep(delay)
    if prefetch.get(video_id) is task:
        prefetch.pop(video_id, None)
        await _discard_prefetch(task)


def start_prefetch(video_id: str, bot_id: int = 0):
    if f"{bot_id}:{video_id}" in file_cache or video_id in prefetch:
        return
    task = asyncio.create_task(asyncio.to_thread(_prefetch_sync, video_id))
    prefetch[video_id] = task
    asyncio.create_task(_expire_prefetch(video_id, task))


def download_video(url: str, folder: str):
    last_err = None

    for h in VIDEO_HEIGHTS:
        opts = _common_opts(folder)
        opts.update(
            {
                "format": f"bv*[height<={h}]+ba/b[height<={h}]/18/b[ext=mp4]/b/best/worst",
                "merge_output_format": "mp4",
                "match_filter": yt_dlp.utils.match_filter_func(f"duration <? {MAX_DURATION}"),
            }
        )
        try:
            info = _extract(url, folder, opts)
            path = _find_file(folder, "*")
        except FileNotFoundError as e:
            last_err = e
            continue

        if not path.lower().endswith(".mp4"):
            out = os.path.splitext(path)[0] + "_converted.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-i", path,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                    "-c:a", "aac", "-b:a", "128k",
                    "-movflags", "+faststart",
                    out,
                ],
                capture_output=True,
                check=True,
            )
            path = out

        if os.path.getsize(path) <= MAX_FILE_MB * 1024 * 1024:
            return path, info or {}
        last_err = ValueError(f"Video {MAX_FILE_MB} MB dan katta!")

    raise last_err or FileNotFoundError("Fayl topilmadi")


def download_from_link(url: str, folder: str) -> str:
    opts = _common_opts(folder)
    opts["format"] = "bestaudio/best/b"
    opts["match_filter"] = yt_dlp.utils.match_filter_func(f"duration <? {MAX_DURATION}")
    _extract(url, folder, opts)
    return _find_file(folder, "*")


def short_reason(e: Exception, uid: int | None = None) -> str:
    """Xatoning sababini foydalanuvchi tilida qaytaradi."""
    text = str(e)
    low = text.lower()
    k = None
    if isinstance(e, providers.TrackExpired):
        k = "h_expired"
    elif isinstance(e, FileNotFoundError):
        k = "h_notfound"
    elif "403" in low or "forbidden" in low:
        k = "h_403"
    elif "instagram" in low and any(w in low for w in ("login", "cookie", "rate-limit", "empty media", "not available")):
        k = "h_insta"
    elif any(w in low for w in ("login", "cookie", "sign in", "private", "age")):
        k = "h_login"
    elif "ffmpeg" in low or "ffprobe" in low:
        k = "h_ffmpeg"
    elif "unsupported url" in low:
        k = "h_unsupported"
    elif "requested format" in low:
        k = "h_format"
    elif "request timeout" in low or "telegram" in low:
        k = "h_timeout"
    elif "http error" in low or "unable to download" in low or "timed out" in low:
        k = "h_net"
    hint = STR[lang_of(uid) if uid else DEFAULT_LANG][k] if k else ""
    if SHOW_ERRORS:
        hint += f"\n\n<code>{html.escape(text[:300])}</code>"
    return hint


async def recognize(path: str):
    out = await shazam.recognize(path)
    # shazam.com yangi formatda javob beradi: {"matches": [...], "track": {...}}
    if not out:
        return None
    track = out.get("track")
    if not track:
        return None
    return track.get("subtitle", ""), track.get("title", "")


async def send_song_cached(
    message: Message, video_id: str, caption: str | None = None, origin_id: int = 0
):
    await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VOICE)
    kb = close_keyboard(origin_id)

    ck = f"{message.bot.id}:{video_id}"
    fid = file_cache.get(ck)
    if fid:
        try:
            await message.answer_audio(fid, caption=caption, reply_markup=kb)
            return
        except Exception:
            logging.warning("Kesh file_id ishlamadi, qayta yuklanadi")

    async def _upload(path, title, uploader, duration):
        return await message.answer_audio(
            FSInputFile(path),
            title=title,
            performer=uploader,
            duration=duration,
            caption=caption,
            reply_markup=kb,
        )

    res = None
    task = prefetch.pop(video_id, None)
    if task:
        try:
            res = await task
        except Exception:
            logging.warning("Oldindan yuklash ishlamadi, qayta yuklanadi")

    if res:
        folder, path, title, uploader, duration = res
        try:
            sent = await _upload(path, title, uploader, duration)
        finally:
            _remove_dir(folder)
    else:
        with work_dir() as folder:
            path, title, uploader, duration = await asyncio.to_thread(download_audio, video_id, folder)
            sent = await _upload(path, title, uploader, duration)
    if sent.audio and not (title or "").endswith(PREVIEW_SUFFIX):
        file_cache[ck] = sent.audio.file_id
        save_json(CACHE_FILE, file_cache)


async def send_video_cached(message: Message, video_id: str, origin_id: int = 0):
    await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VIDEO)
    kb = close_keyboard(origin_id)

    key = f"{message.bot.id}:v:{video_id}"
    fid = file_cache.get(key)
    if fid:
        try:
            await message.answer_video(fid, supports_streaming=True, reply_markup=kb)
            return
        except Exception:
            logging.warning("Video kesh file_id ishlamadi, qayta yuklanadi")

    if not providers.has_video(video_id):
        raise providers.TrackExpired("Video faqat YouTube manbasida bor")
    url = f"https://www.youtube.com/watch?v={video_id}"
    with work_dir() as folder:
        path, info = await asyncio.to_thread(download_video, url, folder)
        title = (info.get("title") or "").strip()
        sent = await message.answer_video(
            FSInputFile(path),
            caption=html.escape(title[:200]) if title else None,
            duration=int(info["duration"]) if info.get("duration") else None,
            width=info.get("width"),
            height=info.get("height"),
            supports_streaming=True,
            reply_markup=kb,
        )
    if sent.video:
        file_cache[key] = sent.video.file_id
        save_json(CACHE_FILE, file_cache)


async def deliver_kind(
    message: Message,
    uid: int,
    video_id: str,
    kind: str,
    caption: str | None = None,
    origin_id: int = 0,
) -> bool:
    if not is_allowed(uid):
        await ask_subscribe(message, uid, video_id, kind, origin_id)
        return False
    if kind == "vd":
        await send_video_cached(message, video_id, origin_id)
    else:
        await send_song_cached(message, video_id, caption, origin_id)
    u = get_user(uid)
    u["used"] += 1
    save_json(USERS_FILE, users)
    return True


async def start_download(message: Message, uid: int, video_id: str, kind: str, origin_id: int = 0):
    if not is_allowed(uid):
        return await ask_subscribe(message, uid, video_id, kind, origin_id)

    status = await message.answer(t(uid, "prep_video" if kind == "vd" else "prep_song"))
    try:
        await deliver_kind(message, uid, video_id, kind, origin_id=origin_id)
        await status.delete()
    except Exception as e:
        logging.exception("Yuklashda xato")
        await status.edit_text(t(uid, "dl_fail_other") + short_reason(e, uid))


async def identify_and_send(
    message: Message,
    uid: int,
    audio_path: str,
    status: Message,
    choose: bool = True,
    origin_id: int | None = None,
):
    origin = origin_id if origin_id is not None else message.message_id

    result = await recognize(audio_path)
    if not result:
        return await status.edit_text(t(uid, "not_recognized"))

    artist, title = result
    found = t(uid, "found", artist=html.escape(artist), title=html.escape(title))
    await status.edit_text(found + t(uid, "searching_song"))

    songs = await asyncio.to_thread(search_songs, f"{artist} {title}", 1, " audio")
    if not songs:
        return await status.edit_text(found + t(uid, "no_full"))

    video_id = songs[0]["id"]

    if choose:
        if is_allowed(uid):
            start_prefetch(video_id, message.bot.id)
        return await status.edit_text(
            found + t(uid, "how_nl"), reply_markup=choice_keyboard(uid, video_id, origin)
        )

    if not is_allowed(uid):
        await status.edit_text(found)
        return await ask_subscribe(message, uid, video_id, "au", origin)

    await status.edit_text(found + t(uid, "loading_nl"))
    await deliver_kind(
        message,
        uid,
        video_id,
        "au",
        caption=t(uid, "caption_music", artist=html.escape(artist), title=html.escape(title)),
        origin_id=origin,
    )
    await status.delete()


def make_round(src: str, dst: str):
    cmd = [
        "ffmpeg", "-y", "-i", src,
        "-t", "60",
        "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=640:640",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart",
        dst,
    ]
    subprocess.run(cmd, capture_output=True, check=True)


# ============================================================================
# Ro'yxat ko'rsatish
# ============================================================================
async def show_song_list(wait: Message, uid: int, heading: str, songs: list, origin_id: int = 0):
    if not songs:
        return await wait.edit_text(t(uid, "nothing"))

    lines = [f"{heading}\n"]
    buttons = []
    for i, s in enumerate(songs, 1):
        lines.append(f"{i}. {html.escape(s['title'])}{fmt_duration(s['duration'])}")
        buttons.append(InlineKeyboardButton(text=str(i), callback_data=f"dl:{s['id']}"))

    rows = [buttons[i : i + 5] for i in range(0, len(buttons), 5)]
    await wait.edit_text(
        "\n".join(lines) + t(uid, "pick_number"),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )

    _trim(list_origin)
    list_origin[(wait.bot.id, wait.chat.id, wait.message_id)] = origin_id


# ============================================================================
# Admin
# ============================================================================
broadcast_mode: set = set()


def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS


@dp.message(Command("xabar"))
async def cmd_broadcast(message: Message):
    if not is_admin(message.from_user.id):
        return
    broadcast_mode.add(message.from_user.id)
    await message.answer(
        "📣 Hammaga yuboriladigan xabarni yuboring (matn, rasm, video, audio, ...).\n"
        "Yuborishingiz bilan u <b>barcha foydalanuvchilarga</b> ketadi.\n\n"
        "Bekor qilish: /bekor"
    )


@dp.message(Command("bekor"))
async def cmd_broadcast_cancel(message: Message):
    if not is_admin(message.from_user.id):
        return
    broadcast_mode.discard(message.from_user.id)
    await message.answer("❌ Bekor qilindi.")


@dp.my_chat_member()
async def on_my_chat_member(event: ChatMemberUpdated):
    """Foydalanuvchi botni bloklasa / blokdan chiqarsa Telegram shu yerga xabar beradi."""
    if event.chat.type != "private":
        return
    u = get_user(event.chat.id)
    bid = event.bot.id
    bots_used = u.setdefault("bots", [])
    if bid not in bots_used:
        bots_used.append(bid)
    blocked = u.setdefault("blocked_bots", [])
    status = event.new_chat_member.status
    if status == "kicked" and bid not in blocked:
        blocked.append(bid)
    elif status == "member" and bid in blocked:
        blocked.remove(bid)
    save_json(USERS_FILE, users)


def _bot_users(bot_id: int) -> list:
    """Shu botga tegishli foydalanuvchilar (eski yozuvlarda 'bots' yo'q -> hammasiga tegishli)."""
    return [u for u in users.values() if not u.get("bots") or bot_id in u["bots"]]


@dp.message(Command("users", "stat"))
async def cmd_users(message: Message, bot: Bot):
    if not is_admin(message.from_user.id):
        return
    mine = _bot_users(bot.id)
    blocked = sum(1 for u in mine if _is_blocked(u, bot.id))
    alive = len(mine) - blocked    # jami: bloklaganlar kirmaydi
    await message.answer(
        "👥 <b>Bot foydalanuvchilari</b>\n\n"
        f"Jami: <b>{alive}</b>\n"
        f"Bloklaganlar: <b>{blocked}</b>"
    )


@dp.message(Command("manba", "sources"))
async def cmd_sources(message: Message):
    if not is_admin(message.from_user.id):
        return
    wait = await message.answer("🔌 Manbalar tekshirilmoqda...")
    rows = await asyncio.to_thread(providers.self_test)
    lines = ["🔌 <b>Musiqa manbalari</b>\n"]
    for name, ok, info in rows:
        lines.append(f"{'✅' if ok else '❌'} <b>{name}</b> — {html.escape(info)}")
    await wait.edit_text("\n".join(lines))


def _in_broadcast_mode(message: Message) -> bool:
    if not message.from_user or message.from_user.id not in broadcast_mode:
        return False
    return not (message.text and message.text.startswith("/"))


@dp.message(_in_broadcast_mode)
async def admin_broadcast(message: Message, bot: Bot):
    broadcast_mode.discard(message.from_user.id)
    targets = [
        int(k) for k, u in users.items()
        if int(k) != message.chat.id
        and (not u.get("bots") or bot.id in u["bots"])
        and not _is_blocked(u, bot.id)
    ]
    if not targets:
        return await message.answer(
            "ℹ️ Hozircha botda sizdan boshqa foydalanuvchi yo'q, shuning uchun hech kimga yuborilmadi.\n"
            "Boshqa odam botga /start yozgach, xabaringiz unga ham yetadi."
        )
    status = await message.answer(f"📤 Yuborilmoqda... 0/{len(targets)}")

    ok = fail = 0
    for i, chat_id in enumerate(targets, 1):
        try:
            await bot.copy_message(chat_id, message.chat.id, message.message_id)
            ok += 1
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after)
            try:
                await bot.copy_message(chat_id, message.chat.id, message.message_id)
                ok += 1
            except Exception:
                fail += 1
        except TelegramForbiddenError:
            fail += 1   # foydalanuvchi botni bloklagan -> belgilab qo'yamiz
            bl = get_user(chat_id).setdefault("blocked_bots", [])
            if bot.id not in bl:
                bl.append(bot.id)
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
        if i % 50 == 0:
            try:
                await status.edit_text(f"📤 Yuborilmoqda... {i}/{len(targets)}")
            except Exception:
                pass

    save_json(USERS_FILE, users)
    await status.edit_text(
        f"✅ Tayyor!\nFoydalanuvchilar: <b>{len(targets)}</b>\n"
        f"Yetkazildi: <b>{ok}</b>\nYetmadi: <b>{fail}</b> (botni bloklaganlar)"
    )


# ============================================================================
# Buyruqlar + TIL TANLASH
# ============================================================================
def _welcome(uid: int, first_name: str | None) -> str:
    name = html.escape(first_name or ("do'stim" if lang_of(uid) == "uz" else "друг"))
    return t(uid, "hello", name=name) + t(uid, "help")


@dp.message(CommandStart())
async def cmd_start(message: Message):
    uid = message.from_user.id
    u = get_user(uid)
    if not u.get("lang"):
        # birinchi marta -> til so'raymiz
        return await message.answer(LANG_PROMPT, reply_markup=lang_keyboard())
    await message.answer(_welcome(uid, message.from_user.first_name))


@dp.message(Command("lang"))
async def cmd_lang(message: Message):
    await message.answer(LANG_PROMPT, reply_markup=lang_keyboard())


@dp.callback_query(F.data.startswith("lang:"))
async def cb_lang(call: CallbackQuery, bot: Bot):
    uid = call.from_user.id
    lang = call.data.split(":", 1)[1]
    if lang not in STR:
        return await call.answer()

    first_time = not get_user(uid).get("lang")
    get_user(uid)["lang"] = lang
    save_json(USERS_FILE, users)

    await call.answer(STR[lang]["lang_saved"])

    # menyuni tanlangan tilda ko'rsatamiz
    try:
        await bot.set_my_commands(
            build_commands(lang, is_admin(uid)),
            scope=BotCommandScopeChat(chat_id=call.message.chat.id),
        )
    except Exception as e:
        logging.debug("Menyu tili o'rnatilmadi: %s", e)

    text = _welcome(uid, call.from_user.first_name) if first_time else STR[lang]["lang_saved"]
    try:
        await call.message.edit_text(text)
    except Exception:
        await call.message.answer(text)


@dp.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(t(message.from_user.id, "help"))


@dp.message(Command("bass"))
async def cmd_bass(message: Message):
    uid = message.from_user.id
    wait = await message.answer(t(uid, "bass_wait"))
    try:
        songs = await asyncio.to_thread(search_songs, BASS_QUERY, 10, "")
    except Exception:
        logging.exception("/bass xato")
        return await wait.edit_text(t(uid, "err"))
    await show_song_list(wait, uid, t(uid, "bass_head"), songs, message.message_id)


@dp.message(Command("top"))
async def cmd_top(message: Message):
    uid = message.from_user.id
    wait = await message.answer(t(uid, "top_wait"))
    try:
        songs = await asyncio.to_thread(search_songs, TOP_QUERY, 10, "")
    except Exception:
        logging.exception("/top xato")
        return await wait.edit_text(t(uid, "err"))
    await show_song_list(wait, uid, t(uid, "top_head"), songs, message.message_id)


@dp.message(Command("round"))
async def cmd_round(message: Message):
    await message.answer(t(message.from_user.id, "round_info"))


@dp.message(Command("contact"))
async def cmd_contact(message: Message):
    uid = message.from_user.id
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t(uid, "btn_contact"), url=f"https://t.me/{OWNER_USERNAME}")]
        ]
    )
    await message.answer(t(uid, "contact", name=OWNER_NAME, user=OWNER_USERNAME), reply_markup=kb)


@dp.message(Command("reset"))
async def cmd_reset(message: Message):
    if (message.from_user.username or "").lower() != OWNER_USERNAME.lower():
        return
    lang = lang_of(message.from_user.id)
    users[str(message.from_user.id)] = {"used": 0, "subscribed": False, "lang": lang}
    gate_state.pop(message.from_user.id, None)
    save_json(USERS_FILE, users)
    await message.answer(t(message.from_user.id, "reset_ok"))


# ============================================================================
# Stiker
# ============================================================================
@dp.message(F.sticker)
async def ignore_sticker(message: Message):
    return


# ============================================================================
# Video -> dumaloq video
# ============================================================================
@dp.message(F.video)
async def video_to_round(message: Message, bot: Bot):
    uid = message.from_user.id
    status = await message.answer(t(uid, "round_wait"))
    try:
        with work_dir() as folder:
            src = os.path.join(folder, "in.mp4")
            dst = os.path.join(folder, "round.mp4")
            await bot.download(message.video, destination=src)
            await asyncio.to_thread(make_round, src, dst)
            await bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VIDEO_NOTE)
            await message.answer_video_note(
                FSInputFile(dst), length=640, reply_markup=close_keyboard(message.message_id)
            )
        await status.delete()
        if (message.video.duration or 0) > 60:
            await message.answer(t(uid, "round_note"))
    except Exception:
        logging.exception("Dumaloq video qilishda xato")
        await status.edit_text(t(uid, "round_fail"))


# ============================================================================
# Ovoz / audio -> Shazam
# ============================================================================
@dp.message(F.voice | F.audio | F.video_note)
async def handle_media(message: Message, bot: Bot):
    uid = message.from_user.id
    status = await message.answer(t(uid, "listening"))
    media = message.voice or message.audio or message.video_note
    ext = ".ogg" if message.voice else (".mp3" if message.audio else ".mp4")

    try:
        with work_dir() as folder:
            path = os.path.join(folder, f"input{ext}")
            await bot.download(media, destination=path)
            await identify_and_send(message, uid, path, status, choose=True)
    except Exception:
        logging.exception("Media aniqlashda xato")
        await status.edit_text(t(uid, "media_fail"))


# ============================================================================
# Havola
# ============================================================================
@dp.message(F.text.contains("http"))
async def handle_link(message: Message):
    uid = message.from_user.id
    m = re.search(r"https?://\S+", message.text)
    if not m:
        return
    url = m.group(0)

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=t(uid, "btn_music"), callback_data="lm"),
                InlineKeyboardButton(text=t(uid, "btn_video"), callback_data="lv"),
            ],
            [InlineKeyboardButton(text=t(uid, "btn_cancel"), callback_data=f"cx:{message.message_id}")],
        ]
    )
    sent = await message.answer(t(uid, "link_ok"), reply_markup=kb)
    _trim(link_store)
    link_store[(sent.bot.id, sent.chat.id, sent.message_id)] = (url, message.message_id)


@dp.callback_query(F.data == "lv")
async def cb_link_video(call: CallbackQuery, bot: Bot):
    uid = call.from_user.id
    item = link_store.get((call.bot.id, call.message.chat.id, call.message.message_id))
    if not item:
        return await call.answer(t(uid, "link_old"), show_alert=True)
    url, origin = item

    await call.answer(t(uid, "prep_video"))
    await call.message.edit_text(t(uid, "prep_video"))
    try:
        with work_dir() as folder:
            path, info = await asyncio.to_thread(download_video, url, folder)
            await bot.send_chat_action(call.message.chat.id, ChatAction.UPLOAD_VIDEO)
            title = (info.get("title") or "").strip()
            await call.message.answer_video(
                FSInputFile(path),
                caption=html.escape(title[:200]) if title else None,
                duration=int(info["duration"]) if info.get("duration") else None,
                width=info.get("width"),
                height=info.get("height"),
                supports_streaming=True,
                reply_markup=close_keyboard(origin),
            )
        link_store.pop((call.bot.id, call.message.chat.id, call.message.message_id), None)
        await call.message.delete()
    except Exception as e:
        logging.exception("Havoladan video xato")
        await call.message.edit_text(t(uid, "video_fail") + short_reason(e, uid))


@dp.callback_query(F.data == "lm")
async def cb_link_music(call: CallbackQuery):
    uid = call.from_user.id
    item = link_store.get((call.bot.id, call.message.chat.id, call.message.message_id))
    if not item:
        return await call.answer(t(uid, "link_old"), show_alert=True)
    url, origin = item

    await call.answer(t(uid, "listening"))
    await call.message.edit_text(t(uid, "listening"))
    try:
        with work_dir() as folder:
            path = await asyncio.to_thread(download_from_link, url, folder)
            await identify_and_send(
                call.message, uid, path, call.message, choose=False, origin_id=origin
            )
        link_store.pop((call.bot.id, call.message.chat.id, call.message.message_id), None)
    except Exception as e:
        logging.exception("Musiqani aniqlashda xato")
        await call.message.edit_text(t(uid, "music_fail") + short_reason(e, uid))


@dp.callback_query(F.data.startswith("cx:"))
async def cb_cancel(call: CallbackQuery, bot: Bot):
    chat_id = call.message.chat.id
    link_msg_id = int(call.data.split(":", 1)[1])
    link_store.pop((call.bot.id, chat_id, call.message.message_id), None)

    await call.answer(t(call.from_user.id, "cancelled"))
    for mid in (link_msg_id, call.message.message_id):
        try:
            await bot.delete_message(chat_id, mid)
        except Exception:
            pass


@dp.callback_query(F.data.startswith("x:"))
async def cb_close(call: CallbackQuery, bot: Bot):
    await call.answer()
    try:
        await bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass


# ============================================================================
# Qidirish
# ============================================================================
@dp.message(F.text & ~F.text.startswith("/"))
async def find_music(message: Message):
    uid = message.from_user.id
    artist = message.text.strip()
    if not re.search(r"\w", artist):
        return

    wait = await message.answer(t(uid, "searching"))

    try:
        songs = await asyncio.to_thread(search_songs, artist)
    except Exception:
        logging.exception("Qidiruvda xato")
        return await wait.edit_text(t(uid, "err"))

    await show_song_list(wait, uid, f"🎤 <b>{html.escape(artist)}</b>", songs, message.message_id)


@dp.callback_query(F.data.startswith("dl:"))
async def cb_pick(call: CallbackQuery):
    uid = call.from_user.id
    video_id = call.data.split(":", 1)[1]
    list_id = call.message.message_id
    origin = list_origin.get((call.bot.id, call.message.chat.id, list_id), 0)

    if is_allowed(uid):
        start_prefetch(video_id, call.bot.id)

    await call.answer()
    await call.message.answer(
        t(uid, "how"), reply_markup=choice_keyboard(uid, video_id, origin, list_id)
    )


@dp.callback_query(F.data.startswith(("au:", "vd:")))
async def cb_download(call: CallbackQuery):
    uid = call.from_user.id
    parts = call.data.split(":")
    kind, video_id = parts[0], parts[1]
    origin = int(parts[2]) if len(parts) > 2 else 0

    if not is_allowed(uid):
        await call.answer()
        return await ask_subscribe(call.message, uid, video_id, kind, origin)

    await call.answer(t(uid, "loading"))
    try:
        await call.message.delete()
    except Exception:
        pass
    await start_download(call.message, uid, video_id, kind, origin)


@dp.callback_query(F.data == "go")
async def cb_go(call: CallbackQuery):
    uid = call.from_user.id
    st = gate_state.setdefault(uid, {"t": time.time(), "tries": 0})
    st["tries"] += 1

    if st["tries"] == 1 or time.time() - st["t"] < MIN_GATE_SECONDS:
        return await call.answer(t(uid, "gate_warn"), show_alert=True)

    gate_state.pop(uid, None)
    get_user(uid)["subscribed"] = True
    save_json(USERS_FILE, users)

    await call.answer(t(uid, "thanks_alert"))
    try:
        await call.message.edit_text(t(uid, "thanks_msg"))
    except Exception:
        pass

    item = pending.pop(uid, None)
    if item:
        kind, video_id, origin = item
        status = await call.message.answer(t(uid, "prep"))
        try:
            await deliver_kind(call.message, uid, video_id, kind, origin_id=origin)
            await status.delete()
        except Exception as e:
            logging.exception("Kutilayotgan yuklashda xato")
            await status.edit_text(t(uid, "dl_fail_search") + short_reason(e, uid))


# ============================================================================
async def setup_bot(bot: Bot):
    await bot.set_my_commands(build_commands("uz"))
    await bot.set_my_commands(build_commands("ru"), language_code="ru")
    for aid in ADMIN_IDS:
        if aid <= 0:
            continue
        try:
            await bot.set_my_commands(
                build_commands(lang_of(aid), admin=True), scope=BotCommandScopeChat(chat_id=aid)
            )
        except Exception as e:
            logging.warning("Admin menyusi o'rnatilmadi (avval botga /start yuboring): %s", e)
    await bot.delete_webhook(drop_pending_updates=True)


async def start_health_check_server():
    """Back4app va boshqa hostinglar health check portini tekshirganda javob berish uchun HTTP server."""
    port_str = os.getenv("PORT") or "8080"
    try:
        from aiohttp import web

        port = int(port_str)
        app = web.Application()

        async def ping_handler(request):
            return web.Response(text="OK - Music Bot is running!")

        app.router.add_get("/", ping_handler)
        app.router.add_get("/health", ping_handler)

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "0.0.0.0", port)
        await site.start()
        logging.info("Health check server 0.0.0.0:%d portda ishga tushdi", port)
    except Exception as e:
        logging.warning("Health check server ishga tushmadi (bot ishlashda davom etadi): %s", e)


async def main():
    await start_health_check_server()
    tokens = _read_tokens() or TOKENS
    if not tokens:
        raise SystemExit(
            "Token topilmadi! Server sozlamalarida (Environment Variables) BOT_TOKENS yoki BOT_TOKEN ni qo'ying, "
            "yoki token.txt fayliga yozing."
        )
    bots = []
    for tok in tokens:
        session = AiohttpSession(timeout=UPLOAD_TIMEOUT)
        bots.append(Bot(tok, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML)))
    for b in bots:
        try:
            await setup_bot(b)
        except Exception:
            logging.exception("Botni sozlashda xato")
    logging.info("%d ta bot ishga tushdi", len(bots))
    await dp.start_polling(*bots)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
