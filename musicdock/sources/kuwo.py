"""酷我音乐：公开搜索与网页播放地址。

搜索接口返回的是带单引号的伪 JSON，这里用宽松解析处理。
试听和下载优先用酷我网页播放器同一个公开接口。旧的移动端接口经常把
广告语当成歌曲返回，这类结果会丢掉，不再交给播放器。
"""

from __future__ import annotations

import math
import random
import re
import time

import httpx

from ..http import UA, FetchError, fetch, parse_json
from ..models import AudioTarget, LyricResult, Track
from ..quality import quality_from
from ..textutils import clean_text
from .base import MusicSource, SourceError

_SEARCH = "http://search.kuwo.cn/r.s"
_URL = "http://mobi.kuwo.cn/mobi.s"
_LYRIC = "https://m.kuwo.cn/newh5/singles/songinfoandlrc"
_HOME = "https://www.kuwo.cn/"
_PLAY_URL = "https://www.kuwo.cn/api/v1/www/music/playUrl"
_SOURCE_APP = "kwplayer_ar_5.1.0.0_B_jiakong_vh.apk"
_COOKIE_NAME = "Hm_Iuvt_cdb524f42f23cer9b268564v7y735ewrq2324"
_AD_MESSAGE = "这首在酷我只返回了广告，没有可公开播放的音频"
_PAID_MESSAGE = "这首在酷我是付费内容，没有可公开播放的音频"
_CACHE_TTL = 480


def _js_parse_int(text: str) -> float:
    """对齐浏览器 parseInt：遇非数字停止，超长数字按浮点精度折叠。"""
    raw = text.strip()
    sign = 1
    if raw[:1] in "+-":
        sign = -1 if raw[0] == "-" else 1
        raw = raw[1:]
    digits: list[str] = []
    for char in raw:
        if char.isdigit():
            digits.append(char)
        else:
            break
    if not digits:
        return float("nan")
    return sign * float("".join(digits))


def _js_number_string(number: float) -> str:
    if number == 0:
        return "0"
    if abs(number) < 1e21 and number == math.trunc(number):
        return str(int(number))
    return repr(number).replace("E", "e")


def kuwo_secret(cookie_value: str, key: str = _COOKIE_NAME, salt: int | None = None) -> str | None:
    """网页播放器请求头 Secret。用首页下发的公开 cookie 计算，不需要登录。"""
    if not key or not cookie_value:
        return None
    digits = "".join(str(ord(char)) for char in key)
    step = len(digits) // 5

    def at(index: int) -> str:
        return digits[index] if 0 <= index < len(digits) else ""

    seed = int(_js_parse_int(at(step) + at(2 * step) + at(3 * step) + at(4 * step) + at(5 * step)))
    if seed < 2:
        return None
    half = math.ceil(len(key) / 2)
    modulus = 2**31 - 1
    if salt is None:
        salt = math.floor(1e9 * random.random() + 0.5) % 100_000_000
    folded = digits + str(salt)
    while len(folded) > 10:
        folded = _js_number_string(_js_parse_int(folded[:10]) + _js_parse_int(folded[10:]))
    state = (float(seed) * float(folded) + half) % modulus
    pieces: list[str] = []
    for char in cookie_value:
        mixed = ord(char) ^ int(math.floor(state / modulus * 255))
        pieces.append(f"{mixed:02x}")
        state = (float(seed) * state + half) % modulus
    return "".join(pieces) + f"{salt:08x}"


def kuwo_mobi_is_ad(data: dict, song_id: str) -> bool:
    """移动端接口用替换曲目、十几秒音频或广告路径冒充正曲。"""
    url = str(data.get("url") or "")
    if not url.startswith("http"):
        return True
    returned = str(data.get("rid") or data.get("musicrid") or "").replace("MUSIC_", "")
    if returned and returned != str(song_id):
        return True
    if str(data.get("type") or "") == "1":
        return True
    try:
        bitrate = int(float(data.get("bitrate") or 0))
    except (TypeError, ValueError):
        bitrate = 0
    try:
        duration = int(float(data.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0
    if "/re/resource/" in url or "260839262" in url:
        return True
    if duration and duration <= 20 and bitrate <= 64:
        return True
    if bitrate and bitrate <= 32 and duration <= 30:
        return True
    return False


def kuwo_size_is_ad(size: int, duration: int) -> bool:
    """完整歌曲不该只有一段广告语那么小。时长不明时不靠大小判断。"""
    if size <= 0 or duration < 45:
        return False
    return size < duration * 6000


def _kuwo_text(value: object) -> str:
    """酷我接口偶尔返回字面量 \\u0026 和 HTML 实体。"""
    text = str(value or "")
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match.group(1), 16)), text)
    text = text.replace("\\&", "&").replace("\\/", "/")
    return clean_text(text)


class KuwoSource(MusicSource):
    key = "kuwo"
    name = "酷我音乐"
    short = "酷我"
    accent = "#f0a03c"
    default_enabled = True
    supports_lossless = False
    note = "试听用网页公开地址，广告片段会丢掉；带歌词与歌单"
    homepage = "https://www.kuwo.cn"

    def __init__(self) -> None:
        self._cookie = ""
        self._cookie_at = 0.0
        self._cache: dict[str, tuple[float, AudioTarget]] = {}

    async def search(
        self, client: httpx.AsyncClient, keyword: str, limit: int
    ) -> list[Track]:
        response = await fetch(
            client,
            "GET",
            _SEARCH,
            params={
                "all": keyword,
                "ft": "music",
                "itemset": "web_2013",
                "client": "kt",
                "pn": "0",
                "rn": str(limit),
                "rformat": "json",
                "encoding": "utf8",
            },
            headers={"Referer": "http://www.kuwo.cn/"},
            timeout=10.0,
        )
        if response.status_code >= 400:
            raise SourceError(f"酷我搜索失败（HTTP {response.status_code}）")
        payload = parse_json(response.text)
        items = payload.get("abslist") or payload.get("musiclist") or []
        tracks: list[Track] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            song_id = str(item.get("DC_TARGETID") or item.get("MUSICRID") or "").replace(
                "MUSIC_", ""
            )
            if not song_id:
                continue
            formats = str(item.get("FORMATS") or "")
            if "FLAC" in formats.upper():
                qualities = ["flac", "320k", "128k"]
            elif "MUS3" in formats or "MP3H" in formats or "MP3320" in formats:
                qualities = ["320k", "128k"]
            else:
                qualities = ["128k"]
            pic = str(item.get("web_albumpic_short") or item.get("PICPATH") or "")
            if pic and not pic.startswith("http"):
                pic = "https://img1.kuwo.cn/star/albumcover/" + pic.lstrip("/")
            tracks.append(
                Track(
                    source=self.key,
                    source_id=song_id,
                    title=_kuwo_text(item.get("SONGNAME") or item.get("NAME") or "未知曲目"),
                    artists=[_kuwo_text(item.get("ARTIST") or "未知艺术家")],
                    album=_kuwo_text(item.get("ALBUM") or ""),
                    duration=int(item.get("DURATION") or 0),
                    cover_url=pic,
                    qualities=qualities,
                    extra={"formats": formats, "rid": song_id},
                )
            )
        return tracks

    async def resolve(
        self,
        client: httpx.AsyncClient,
        track: Track,
        prefer_lossless: bool = True,
        target_quality: str = "",
    ) -> AudioTarget:
        tier = (target_quality or "").strip().lower()
        cache_key = f"{track.source_id}|{tier}|{int(bool(prefer_lossless))}"
        cached = self._cache.get(cache_key)
        if cached and time.time() - cached[0] < _CACHE_TTL:
            return cached[1]
        target = await self._resolve_fresh(client, track, prefer_lossless, tier)
        self._cache[cache_key] = (time.time(), target)
        return target

    async def _resolve_fresh(
        self,
        client: httpx.AsyncClient,
        track: Track,
        prefer_lossless: bool,
        tier: str,
    ) -> AudioTarget:
        saw_ad = False
        web_target: AudioTarget | None = None
        web_error = ""
        if tier != "flac":
            try:
                web_target = await self._play_url(client, track)
            except SourceError as exc:
                web_error = str(exc)
                if "付费" in web_error:
                    raise

        if tier == "flac":
            target = await self._convert(client, track.source_id, "2000kflac")
            if target is None:
                saw_ad = True
            elif target.quality == "flac":
                return target
            raise SourceError("酷我没有公开的无损文件")

        if tier == "128k":
            target = await self._convert(client, track.source_id, "128kmp3")
            if target and target.quality == "128k":
                return target
            if target is None:
                saw_ad = True
            if web_target and web_target.quality == "128k":
                return web_target
            raise SourceError(web_error or ("酷我没有公开的 128K 文件" if not saw_ad else _AD_MESSAGE))

        if tier == "320k":
            if web_target and web_target.quality == "320k":
                return web_target
            target = await self._convert(client, track.source_id, "320kmp3")
            if target and target.quality == "320k":
                return target
            raise SourceError(web_error or _AD_MESSAGE)

        if prefer_lossless:
            flac = await self._convert(client, track.source_id, "2000kflac")
            if flac and flac.quality == "flac":
                return flac
            if flac is None:
                saw_ad = True
        if web_target:
            return web_target
        for br in ("320kmp3", "128kmp3"):
            target = await self._convert(client, track.source_id, br)
            if target:
                return target
            saw_ad = True
        raise SourceError(web_error or (_AD_MESSAGE if saw_ad else "酷我暂时没有取到可播放的地址"))

    async def _play_url(self, client: httpx.AsyncClient, track: Track) -> AudioTarget:
        cookie = await self._homepage_cookie(client)
        secret = kuwo_secret(cookie)
        if not secret:
            raise SourceError("酷我网页播放地址暂时算不出来")
        response = await fetch(
            client,
            "GET",
            _PLAY_URL,
            params={
                "mid": track.source_id,
                "type": "music",
                "httpsStatus": "1",
                "reqId": f"{int(time.time() * 1000):x}",
                "plat": "web_www",
            },
            headers={
                "User-Agent": UA,
                "Referer": _HOME,
                "Secret": secret,
                "Cookie": f"{_COOKIE_NAME}={cookie}",
                "Accept": "application/json, text/plain, */*",
            },
            timeout=12.0,
        )
        try:
            payload = parse_json(response.text)
        except FetchError as exc:
            raise SourceError("酷我网页播放地址暂时不可用") from exc
        if not isinstance(payload, dict):
            raise SourceError("酷我网页播放地址暂时不可用")
        message = str(payload.get("msg") or payload.get("message") or "")
        if "付费" in message:
            raise SourceError(_PAID_MESSAGE)
        if payload.get("success") is False or int(payload.get("code") or 0) not in (0, 200):
            if "illegal" in message.lower():
                self._cookie = ""
                self._cookie_at = 0.0
            raise SourceError("酷我网页播放地址暂时不可用")
        data = payload.get("data") or {}
        url = str(data.get("url") if isinstance(data, dict) else data or "")
        if not url.startswith("http"):
            raise SourceError("酷我网页没有返回可播放地址")
        size = await self._content_length(client, url)
        duration = int(track.duration or 0)
        if kuwo_size_is_ad(size, duration) or (size and duration <= 0 and size < 220_000):
            raise SourceError(_AD_MESSAGE)
        bitrate = 0
        if size and track.duration:
            bitrate = int(size * 8 / max(track.duration, 1) / 1000)
        lower = url.lower()
        if ".flac" in lower:
            ext, quality, bitrate = "flac", "flac", bitrate
        else:
            ext = "mp3"
            quality = quality_from(ext, bitrate or (320 if "m800" in lower else 128 if "m500" in lower else 0))
            if "m800" in lower and bitrate < 256:
                bitrate = 320
                quality = "320k"
            elif "m500" in lower and not bitrate:
                bitrate = 128
                quality = "128k"
        return AudioTarget(
            url=url,
            ext=ext,
            bitrate=bitrate,
            quality=quality,
            size=size,
            provider="酷我 · 网页公开播放",
            headers={"Referer": _HOME, "User-Agent": UA},
        )

    async def _homepage_cookie(self, client: httpx.AsyncClient) -> str:
        if self._cookie and time.time() - self._cookie_at < _CACHE_TTL:
            return self._cookie
        response = await fetch(
            client,
            "GET",
            _HOME,
            headers={"User-Agent": UA, "Referer": _HOME},
            timeout=12.0,
        )
        cookie = response.cookies.get(_COOKIE_NAME, "")
        if not cookie:
            match = re.search(rf"{re.escape(_COOKIE_NAME)}=([^;]+)", response.headers.get("set-cookie", ""))
            cookie = match.group(1) if match else ""
        if not cookie:
            raise SourceError("酷我网页没有下发播放用的公开凭证")
        self._cookie = cookie
        self._cookie_at = time.time()
        return cookie

    async def _content_length(self, client: httpx.AsyncClient, url: str) -> int:
        try:
            response = await fetch(
                client,
                "HEAD",
                url,
                headers={"Referer": _HOME, "User-Agent": UA},
                timeout=8.0,
                attempts=1,
            )
        except FetchError:
            return 0
        try:
            return int(response.headers.get("content-length") or 0)
        except (TypeError, ValueError):
            return 0

    async def _convert(
        self, client: httpx.AsyncClient, song_id: str, br: str
    ) -> AudioTarget | None:
        try:
            response = await fetch(
                client,
                "GET",
                _URL,
                params={
                    "f": "web",
                    "source": _SOURCE_APP,
                    "type": "convert_url_with_sign",
                    "br": br,
                    "rid": song_id,
                },
                headers={"User-Agent": "okhttp/3.10.0"},
                timeout=10.0,
            )
        except FetchError:
            return None
        if response.status_code >= 400:
            return None
        payload = parse_json(response.text)
        data = payload.get("data") or {}
        if not isinstance(data, dict) or kuwo_mobi_is_ad(data, song_id):
            return None
        url = str(data.get("url") or "")
        fmt = str(data.get("format") or "mp3").lower()
        bitrate = int(float(data.get("bitrate") or 0))
        # 酷我偶尔返回 mgg 这类容器标记，实际内容仍是 mp3；统一成可播放扩展名
        if fmt not in {"mp3", "flac", "m4a", "aac", "ogg", "wav", "wma"}:
            fmt = "flac" if "flac" in url.lower() else "mp3"
        if bitrate > 1000:
            bitrate = 320 if fmt == "mp3" else 0
        quality = quality_from(fmt, bitrate)
        return AudioTarget(
            url=url,
            ext=fmt,
            bitrate=bitrate,
            quality=quality,
            provider="酷我 · 移动端公开接口",
            headers={"User-Agent": "okhttp/3.10.0"},
        )

    async def lyrics(
        self, client: httpx.AsyncClient, track: Track
    ) -> LyricResult | None:
        try:
            payload = await fetch(
                client,
                "GET",
                _LYRIC,
                params={"musicId": track.source_id},
                headers={"Referer": f"https://m.kuwo.cn/yinyue/{track.source_id}"},
                timeout=10.0,
            )
            data = parse_json(payload.text).get("data") or {}
        except (FetchError, SourceError):
            return None
        lines = data.get("lrclist") or []
        if not lines:
            return None
        rendered = []
        for line in lines:
            try:
                seconds = float(line.get("time") or 0)
                text = str(line.get("line") or "").strip()
            except (TypeError, ValueError):
                continue
            minutes, sec = divmod(seconds, 60)
            rendered.append(f"[{int(minutes):02d}:{sec:05.2f}]{text}")
        lrc = "\n".join(rendered)
        return LyricResult(lrc=lrc, source="酷我音乐") if lrc.strip() else None
