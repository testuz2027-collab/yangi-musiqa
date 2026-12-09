"""
Musiqa manbalari (provayderlar) va avtomatik zaxira zanjiri.

Tartib (SOURCES o'zgaruvchisi bilan o'zgartiriladi):
    1. youtube     - yt-dlp (ko'p client bilan)         -> to'liq qo'shiq + video
    2. soundcloud  - yt-dlp scsearch                     -> to'liq qo'shiq
    3. audius      - ochiq Audius API                    -> to'liq qo'shiq
    4. deezer      - ochiq Deezer API                    -> faqat 30 soniyalik parcha (oxirgi chora)

Qidiruv: birinchi manba natija bermasa (yoki xato bersa) keyingisiga o'tadi.
Yuklash: tanlangan manba yuklab bera olmasa, shu qo'shiq nomi boshqa manbalardan
qidirilib, mos kelgani yuklanadi.
"""

import glob
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

import yt_dlp

log = logging.getLogger("providers")

MAX_DURATION = 10 * 60
MAX_FILE_MB = 48
PREVIEW_SUFFIX = " (30s)"
DEFAULT_SOURCES = "youtube,soundcloud,audius,deezer"
COOLDOWN_SECONDS = 180          # xato bergan manba shu vaqtga qidiruvda o'tkazib yuboriladi
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

YT_CLIENTS = [
    None,
    ["android_vr"],
    ["tv"],
    ["web_safari"],
    ["web_embedded"],
    ["tv_simply"],
    ["ios"],
    ["mweb"],
    ["android_sdkless"],
]
_good_client = 0


class TrackExpired(Exception):
    """Tugma eskirgan (bot qayta ishga tushgan) - qaytadan qidirish kerak."""


# ============================================================================
# Umumiy yordamchilar
# ============================================================================
_cookie_copy = None


def cookies_file():
    """COOKIES_FILE (fayl yo'li) yoki YT_COOKIES (matn) -> yozish mumkin bo'lgan nusxa.

    Render'dagi Secret File (/etc/secrets/...) faqat o'qish uchun, yt-dlp esa cookie'ni
    qayta yozmoqchi bo'ladi, shuning uchun nusxa ko'chiriladi.
    """
    global _cookie_copy
    if _cookie_copy and os.path.exists(_cookie_copy):
        return _cookie_copy
    dst = os.path.join(tempfile.gettempdir(), "yt_cookies.txt")
    raw = os.getenv("YT_COOKIES")
    src = os.getenv("COOKIES_FILE")
    try:
        if raw and raw.strip():
            with open(dst, "w", encoding="utf-8") as f:
                f.write(raw.strip() + "\n")
        elif src and os.path.exists(src):
            shutil.copyfile(src, dst)
        else:
            return None
    except OSError as e:
        log.warning("Cookie faylini tayyorlab bo'lmadi: %s", e)
        return src if src and os.path.exists(src) else None
    _cookie_copy = dst
    return dst


def _common_opts(folder: str) -> dict:
    opts = {
        "outtmpl": os.path.join(folder, "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "max_filesize": MAX_FILE_MB * 1024 * 1024,
        "concurrent_fragment_downloads": 4,
        "http_chunk_size": 10 * 1024 * 1024,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 1,
        "socket_timeout": 30,
        "http_headers": {"User-Agent": UA},
    }
    opts["js_runtimes"] = {"deno": {}}
    opts["remote_components"] = ["ejs:github"]
    cf = cookies_file()
    if cf:
        opts["cookiefile"] = cf
    return opts


def _find_file(folder: str, pattern: str):
    files = [
        f
        for f in glob.glob(os.path.join(folder, pattern))
        if not f.endswith((".part", ".ytdl", ".temp", ".json", ".jpg", ".png", ".webp"))
    ]
    if not files:
        raise FileNotFoundError("Fayl topilmadi")
    return max(files, key=os.path.getsize)


def _clean_folder(folder: str):
    for f in glob.glob(os.path.join(folder, "*")):
        try:
            os.remove(f)
        except OSError:
            pass


def _client_order():
    order = list(range(len(YT_CLIENTS)))
    if _good_client in order:
        order.remove(_good_client)
        order.insert(0, _good_client)
    return order


def _extract(url: str, folder: str, opts: dict, max_clients: int | None = None):
    """yt-dlp bilan yuklaydi. YouTube bo'lsa turli client'larni ketma-ket sinaydi."""
    global _good_client
    is_youtube = "youtube" in url.lower() or "youtu.be" in url.lower()
    last_err = None
    order = _client_order()
    if max_clients:
        order = order[:max_clients]
    for idx in order:
        clients = YT_CLIENTS[idx]
        _clean_folder(folder)
        o = dict(opts)
        if clients:
            o["extractor_args"] = {"youtube": {"player_client": clients}}
        try:
            with yt_dlp.YoutubeDL(o) as ydl:
                result = ydl.extract_info(url, download=True)
            if is_youtube:
                _good_client = idx
            return result
        except Exception as e:
            last_err = e
            log.warning("Client %s ishlamadi: %s", clients, e)
            if not is_youtube:
                break
    raise last_err


def _http_json(url: str, timeout: int = 15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _http_download(url: str, dest: str, timeout: int = 60, min_bytes: int = 20_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    limit = MAX_FILE_MB * 1024 * 1024
    size = 0
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, "wb") as f:
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                raise ValueError(f"Fayl {MAX_FILE_MB} MB dan katta")
            f.write(chunk)
    if size < min_bytes:
        raise ValueError("Yuklangan fayl juda kichik (audio emas)")
    return dest


def _to_mp3_if_needed(path: str) -> str:
    if path.lower().endswith((".m4a", ".mp3")):
        return path
    out = os.path.splitext(path)[0] + "_c.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-i", path, "-vn", "-b:a", "128k", out],
        capture_output=True,
        check=True,
    )
    return out


def _ytdlp_search(prefix: str, query: str, limit: int, youtube: bool):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "socket_timeout": 20,
        "http_headers": {"User-Agent": UA},
    }
    if youtube:
        cf = cookies_file()
        if cf:
            opts["cookiefile"] = cf
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"{prefix}{limit + 5}:{query}", download=False)
    return [e for e in (info or {}).get("entries", []) if e]


def _ytdlp_fetch(url: str, folder: str, fmt: str, max_clients: int | None = None) -> dict:
    opts = _common_opts(folder)
    opts["format"] = fmt
    opts["match_filter"] = yt_dlp.utils.match_filter_func(f"duration <? {MAX_DURATION}")
    info = _extract(url, folder, opts, max_clients)
    path = _to_mp3_if_needed(_find_file(folder, "*"))
    return {
        "path": path,
        "title": info.get("title") or "Qo'shiq",
        "artist": info.get("uploader") or "",
        "duration": info.get("duration"),
        "preview": False,
    }


# ============================================================================
# Treklar reyestri: tugma ichiga faqat qisqa "token" yoziladi
# ============================================================================
TRACKS: dict = {}
_CODES = {"youtube": "yt", "soundcloud": "sc", "audius": "au", "deezer": "dz"}


def _register(provider: str, ident, title: str, artist: str, duration, url: str | None = None) -> dict:
    ident = str(ident)
    if provider == "youtube":
        token = ident          # eski file_cache.json bilan mos qoladi
    else:
        h = hashlib.sha1(f"{provider}:{ident}".encode()).hexdigest()[:10]
        token = f"{_CODES[provider]}~{h}"
    tr = {
        "token": token,
        "provider": provider,
        "id": ident,
        "url": url,
        "title": (title or "Noma'lum").strip(),
        "artist": (artist or "").strip(),
        "duration": duration,
    }
    TRACKS[token] = tr
    if len(TRACKS) > 5000:
        for k in list(TRACKS)[:1000]:
            TRACKS.pop(k, None)
    return tr


def get_track(token: str):
    tr = TRACKS.get(token)
    if tr:
        return tr
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", token or ""):
        # YouTube ID (bot qayta ishga tushgandan keyin ham eski tugmalar ishlaydi)
        return {
            "token": token,
            "provider": "youtube",
            "id": token,
            "url": f"https://www.youtube.com/watch?v={token}",
            "title": "",
            "artist": "",
            "duration": None,
        }
    return None


def has_video(token: str) -> bool:
    tr = get_track(token)
    return bool(tr and tr["provider"] == "youtube")


def _public(tr: dict) -> dict:
    p = PROVIDERS[tr["provider"]]
    title = f"{tr['artist']} — {tr['title']}" if tr["artist"] and tr["provider"] != "youtube" else tr["title"]
    if p.tag:
        title = f"{title} {p.tag}"
    return {"id": tr["token"], "title": title, "duration": tr["duration"]}


# ============================================================================
# Provayderlar
# ============================================================================
class Provider:
    name = ""
    tag = ""

    def find(self, query: str, limit: int, suffix: str) -> list:
        raise NotImplementedError

    def fetch(self, track: dict, folder: str, max_clients: int | None = None) -> dict:
        raise NotImplementedError


class YouTube(Provider):
    name = "youtube"
    tag = ""

    def find(self, query, limit, suffix):
        out = []
        for e in _ytdlp_search("ytsearch", f"{query}{suffix}", limit, youtube=True):
            if not e.get("id"):
                continue
            dur = e.get("duration")
            if dur and dur > MAX_DURATION:
                continue
            out.append(
                _register(
                    "youtube", e["id"], e.get("title"), e.get("channel") or e.get("uploader") or "",
                    dur, f"https://www.youtube.com/watch?v={e['id']}",
                )
            )
            if len(out) == limit:
                break
        return out

    def fetch(self, track, folder, max_clients=None):
        return _ytdlp_fetch(
            track["url"] or f"https://www.youtube.com/watch?v={track['id']}",
            folder,
            "bestaudio[ext=m4a]/bestaudio/18/b/best",
            max_clients,
        )


class SoundCloud(Provider):
    name = "soundcloud"
    tag = "[SC]"

    def find(self, query, limit, suffix):
        out = []
        for e in _ytdlp_search("scsearch", query, limit, youtube=False):
            url = e.get("url") or e.get("webpage_url")
            if not url or not str(url).startswith("http"):
                continue
            dur = e.get("duration")
            if dur and (dur > MAX_DURATION or dur < 35):   # <35s = ko'pincha pullik trekning parchasi
                continue
            out.append(_register("soundcloud", url, e.get("title"), e.get("uploader") or "", dur, url))
            if len(out) == limit:
                break
        return out

    def fetch(self, track, folder, max_clients=None):
        r = _ytdlp_fetch(track["url"], folder, "bestaudio/best")
        if r["duration"] and r["duration"] <= 45 and (track.get("duration") or 0) > 60:
            raise RuntimeError("SoundCloud faqat 30 soniyalik parcha beryapti")
        return r


_AUDIUS = {"t": 0.0, "hosts": []}


def _audius_hosts() -> list:
    if _AUDIUS["hosts"] and time.time() - _AUDIUS["t"] < 3600:
        return _AUDIUS["hosts"]
    hosts = []
    try:
        data = _http_json("https://api.audius.co", timeout=10)
        hosts = [h for h in data.get("data", []) if isinstance(h, str) and h.startswith("http")]
    except Exception as e:
        log.warning("Audius host ro'yxati olinmadi: %s", e)
    hosts.append("https://api.audius.co")
    hosts = list(dict.fromkeys(hosts))
    _AUDIUS.update(t=time.time(), hosts=hosts)
    return hosts


class Audius(Provider):
    name = "audius"
    tag = "[Audius]"
    APP = "musicbot"

    def find(self, query, limit, suffix):
        q = urllib.parse.quote(query)
        last = None
        for host in _audius_hosts()[:4]:
            try:
                data = _http_json(
                    f"{host}/v1/tracks/search?query={q}&limit={limit + 5}&app_name={self.APP}", timeout=12
                )
            except Exception as e:
                last = e
                continue
            out = []
            for it in data.get("data", []):
                if not it.get("id") or it.get("is_streamable") is False:
                    continue
                dur = it.get("duration")
                if dur and dur > MAX_DURATION:
                    continue
                out.append(
                    _register("audius", it["id"], it.get("title"), (it.get("user") or {}).get("name", ""), dur)
                )
                if len(out) == limit:
                    break
            return out
        raise last or RuntimeError("Audius javob bermadi")

    def fetch(self, track, folder, max_clients=None):
        last = None
        for host in _audius_hosts()[:4]:
            try:
                dest = os.path.join(folder, f"{track['id']}.mp3")
                _http_download(f"{host}/v1/tracks/{track['id']}/stream?app_name={self.APP}", dest)
                return {
                    "path": dest,
                    "title": track["title"],
                    "artist": track["artist"],
                    "duration": track["duration"],
                    "preview": False,
                }
            except Exception as e:
                last = e
        raise last or RuntimeError("Audius yuklab bermadi")


class Deezer(Provider):
    name = "deezer"
    tag = "[Deezer 30s]"

    def find(self, query, limit, suffix):
        q = urllib.parse.quote(query)
        data = _http_json(f"https://api.deezer.com/search?q={q}&limit={limit + 5}", timeout=12)
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(f"Deezer: {data['error']}")
        out = []
        for it in data.get("data", []):
            if not it.get("id") or not it.get("preview"):
                continue
            out.append(
                _register("deezer", it["id"], it.get("title"), (it.get("artist") or {}).get("name", ""), it.get("duration"))
            )
            if len(out) == limit:
                break
        return out

    def fetch(self, track, folder, max_clients=None):
        # preview havolasi vaqtincha bo'ladi -> yuklashdan oldin yangisini olamiz
        data = _http_json(f"https://api.deezer.com/track/{track['id']}", timeout=12)
        url = data.get("preview")
        if not url:
            raise RuntimeError("Deezer: preview yo'q")
        dest = os.path.join(folder, f"dz_{track['id']}.mp3")
        _http_download(url, dest)
        return {"path": dest, "title": track["title"], "artist": track["artist"], "duration": 30, "preview": True}


PROVIDERS = {p.name: p for p in (YouTube(), SoundCloud(), Audius(), Deezer())}


def _active_order() -> list:
    raw = os.getenv("SOURCES") or DEFAULT_SOURCES
    names = [x.strip().lower() for x in raw.split(",")]
    names = [n for n in names if n in PROVIDERS]
    return list(dict.fromkeys(names)) or list(PROVIDERS)


# ============================================================================
# Qidirish (zaxira zanjiri bilan)
# ============================================================================
_search_cache: dict = {}
_cool: dict = {}


def search(query: str, limit: int = 10, suffix: str = " qo'shiq") -> list:
    key = f"{query.lower()}|{limit}|{suffix}"
    hit = _search_cache.get(key)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]

    now = time.time()
    order = _active_order()
    candidates = [n for n in order if _cool.get(n, 0) <= now] or order
    last_err = None
    answered = False

    for name in candidates:
        try:
            tracks = PROVIDERS[name].find(query, limit, suffix if name == "youtube" else "")
        except Exception as e:
            last_err = e
            _cool[name] = time.time() + COOLDOWN_SECONDS
            log.warning("[%s] qidiruv xato: %s", name, e)
            continue
        answered = True
        _cool.pop(name, None)
        if tracks:
            log.info("[%s] %d ta natija: %s", name, len(tracks), query)
            songs = [_public(t) for t in tracks]
            if len(_search_cache) > 500:
                _search_cache.clear()
            _search_cache[key] = (time.time(), songs)
            return songs
        log.info("[%s] natija yo'q, keyingi manbaga o'tamiz: %s", name, query)

    if last_err and not answered:
        raise last_err
    return []


# ============================================================================
# Yuklash (zaxira zanjiri bilan)
# ============================================================================
_NOISE = {
    "official", "video", "audio", "mp3", "lyrics", "lyric", "clip", "klip", "music", "hd", "4k",
    "new", "yangi", "full", "hq", "premyera", "premiera", "uzbek", "qoshiq", "qo", "shiq", "song",
    "feat", "ft", "remix", "cover", "tekst", "matn", "official", "mv", "mp4",
}


def _words(s: str) -> set:
    return {w for w in re.findall(r"\w+", (s or "").lower()) if w not in _NOISE and len(w) > 1}


def _match(src: dict, cand: dict) -> bool:
    base = src["title"] if src["provider"] == "youtube" else f"{src['artist']} {src['title']}"
    s = _words(base)
    if not s:
        return False
    c = _words(f"{cand['title']} {cand['artist']}")
    if len(s & c) / len(s) < 0.6:
        return False
    d1, d2 = src.get("duration"), cand.get("duration")
    if cand["provider"] != "deezer" and d1 and d2 and abs(d1 - d2) > max(30, 0.25 * d1):
        return False
    return True


def download_audio(track: dict, folder: str) -> dict:
    """Tanlangan manbadan yuklaydi, bo'lmasa qolgan manbalardan shu qo'shiqni qidirib yuklaydi."""
    primary = track["provider"]
    order = [primary] + [n for n in _active_order() if n != primary]
    errors = []
    now = time.time()

    for name in order:
        prov = PROVIDERS[name]
        cooled = _cool.get(name, 0) > now
        _clean_folder(folder)
        try:
            if name == primary:
                cand_list = [track]
            else:
                if cooled or not track["title"]:
                    continue
                q = track["title"] if primary == "youtube" else f"{track['artist']} {track['title']}"
                found = prov.find(q.strip(), 5, " audio" if name == "youtube" else "")
                cand_list = [c for c in found if _match(track, c)][:3]
                if not cand_list:
                    errors.append(f"{name}: mos natija topilmadi")
                    continue
        except Exception as e:
            errors.append(f"{name}: {str(e)[:120]}")
            continue

        # YouTube bloklangan bo'lsa ortiqcha client'larni sinab vaqt yo'qotmaymiz
        max_clients = 3 if (name == "youtube" and (cooled or name != primary)) else None
        for cand in cand_list:
            try:
                _clean_folder(folder)
                res = prov.fetch(cand, folder, max_clients) if name == "youtube" else prov.fetch(cand, folder)
                log.info("[%s] yuklandi: %s", name, cand["title"])
                if not res.get("title") or res["title"] == "Qo'shiq":
                    res["title"] = cand["title"] or track["title"] or "Qo'shiq"
                return res
            except Exception as e:
                errors.append(f"{name}: {str(e)[:120]}")
                log.warning("[%s] yuklash xato: %s", name, e)

    msg = " | ".join(errors) or "manbalar javob bermadi"
    raise RuntimeError(f"Hech bir manbadan yuklab bo'lmadi: {msg}")


# ============================================================================
# Admin uchun: manbalar holatini tekshirish
# ============================================================================
def self_test(query: str = "Shahzoda") -> list:
    rows = []
    for name in _active_order():
        t0 = time.time()
        try:
            n = len(PROVIDERS[name].find(query, 3, ""))
            rows.append((name, n > 0, f"{n} ta natija, {time.time() - t0:.1f}s"))
        except Exception as e:
            rows.append((name, False, str(e)[:150]))
    return rows
