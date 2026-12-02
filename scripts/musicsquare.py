#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""musicsquare — 皮卡丘的音乐站（Pikachu Music）能力封装 CLI。

设计目标：
  * 不依赖网页 DOM / 浏览器，直接复用站点背后的公开音乐接口；
  * 所有命令输出统一 JSON envelope，便于 Agent / 脚本稳定消费；
  * 单源失败不影响整体（partial success），并对签名直链、音质标签做校验；
  * 仅使用 Python 标准库；ffprobe 为可选增强。

站点：https://charlespikachu.github.io/musicsquare/
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as _dt
import difflib
import hashlib
import json
import os
import re
import shutil
import socket
import ssl as _ssl
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

SKILL_NAME = "musicsquare"
VERSION = "1.0.0"

SITE_URL = "https://charlespikachu.github.io/musicsquare/"
# 仓库不内置第三方 token。JOOX 源需要你自行提供站点前端使用的公开 token：
#   export MUSICSQUARE_JOOX_TOKEN="..."
# 未配置时 JOOX 会明确报 E_CONFIG，不影响酷我/网易云等其它源。
DEFAULT_JOOX_TOKEN = ""
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)

SOURCE_ORDER = ["netease", "qq", "kuwo", "joox"]
SOURCE_LABELS = {
    "netease": "网易云",
    "qq": "QQ音乐",
    "kuwo": "酷我",
    "joox": "JOOX",
}
# qq 在当前网络实测 TLS 握手失败；默认不放进搜索源，--source all 可强制探测。
DEFAULT_SEARCH_SOURCES = ["netease", "kuwo", "joox"]
DEFAULT_DOWNLOAD_SOURCES = ["kuwo", "joox"]
MAX_PER_SOURCE = 30
LOSSLESS_FORMATS = {"flac", "wav", "ape", "alac", "aiff"}

QUALITY_CHOICES = ["best", "lossless", "320", "128"]

EXIT_CODES = {
    "E_USAGE": 2,
    "E_NOT_FOUND": 3,
    "E_SOURCE_UNAVAILABLE": 4,
    "E_DOWNLOAD_FAILED": 5,
    "E_UNSUPPORTED": 6,
    "E_RATE_LIMITED": 7,
    "E_TRACK_UNAVAILABLE": 8,
    "E_LYRICS_UNAVAILABLE": 9,
    "E_VERIFY_FAILED": 10,
    "E_CONFIG": 11,
    "E_INTERNAL": 1,
}

DEFAULTS: Dict[str, Any] = {
    "joox_token": DEFAULT_JOOX_TOKEN,
    "timeout": 15.0,
    "min_interval": 0.35,
    "out_dir": None,
    "max_bytes": 512 * 1024 * 1024,
    "ffprobe": None,
    "insecure_tls": False,
}

LICENSE_NOTE = (
    "仅限个人学习、试听与创作参考；音乐版权归各平台与权利人所有。"
    "不得再分发、商用或用于绕过平台付费/版权限制。"
)


# ---------------------------------------------------------------------------
# 错误与工具
# ---------------------------------------------------------------------------


class SkillError(Exception):
    """带稳定错误码的业务异常。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        hint: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.hint = hint
        self.details = details or {}

    @property
    def exit_code(self) -> int:
        return EXIT_CODES.get(self.code, 1)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.hint:
            out["hint"] = self.hint
        if self.details:
            out["details"] = self.details
        return out


class TransportError(SkillError):
    def __init__(self, kind: str, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(
            "E_SOURCE_UNAVAILABLE",
            message,
            retryable=kind in {"TIMEOUT", "NETWORK_ERROR", "TLS_HANDSHAKE_FAILED"},
            hint="稍后重试；若持续失败，先运行 doctor 查看各源状态。",
            details={"transport": kind, **(details or {})},
        )
        self.kind = kind


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def format_duration(seconds: Any) -> str:
    try:
        total = int(float(seconds or 0))
    except (TypeError, ValueError):
        return "--:--"
    if total <= 0:
        return "--:--"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def parse_duration(value: Any) -> int:
    """支持 267 / '267' / '04:47' / '1:02:03'。"""
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value).strip()
    if not text:
        return 0
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return max(0, int(float(text)))
    parts = text.split(":")
    try:
        nums = [int(float(x)) for x in parts]
    except ValueError:
        return 0
    if len(nums) == 2:
        return max(0, nums[0] * 60 + nums[1])
    if len(nums) == 3:
        return max(0, nums[0] * 3600 + nums[1] * 60 + nums[2])
    return 0


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)


def titles_match(expected: str, actual: str) -> bool:
    a, b = normalize_text(expected), normalize_text(actual)
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.72


def add_warning(
    warnings: List[Dict[str, Any]],
    code: str,
    message: str,
    *,
    source: Optional[str] = None,
    hint: Optional[str] = None,
) -> None:
    item: Dict[str, Any] = {"code": code, "message": message}
    if source:
        item["source"] = source
    if hint:
        item["hint"] = hint
    warnings.append(item)


def truncate(text: Any, width: int) -> str:
    value = str(text or "")
    return value if len(value) <= width else value[: max(0, width - 1)] + "…"


def display_width(text: str) -> int:
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in {"W", "F"} else 1
    return width


def pad_display(text: str, width: int) -> str:
    return text + " " * max(0, width - display_width(text))


def render_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    cells = [[str(c) for c in row] for row in rows]
    widths = [display_width(h) for h in headers]
    for row in cells:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], display_width(cell))
    lines = ["  ".join(pad_display(h, widths[i]) for i, h in enumerate(headers))]
    lines.append("  ".join("-" * w for w in widths))
    for row in cells:
        lines.append("  ".join(pad_display(c, widths[i]) for i, c in enumerate(row)))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def _config_path(explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    if os.environ.get("MUSICSQUARE_CONFIG"):
        return os.environ["MUSICSQUARE_CONFIG"]
    home = os.path.expanduser("~")
    candidate = os.path.join(home, ".musicsquare", "config.json")
    return candidate if os.path.isfile(candidate) else None


def load_config(explicit: Optional[str] = None) -> Tuple[Dict[str, Any], str]:
    cfg = dict(DEFAULTS)
    source = "defaults"
    path = _config_path(explicit)
    if path:
        if not os.path.isfile(path):
            raise SkillError("E_CONFIG", f"配置文件不存在：{path}")
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise SkillError("E_CONFIG", f"配置文件读取失败：{path}: {exc}") from exc
        if not isinstance(data, dict):
            raise SkillError("E_CONFIG", f"配置文件必须是 JSON 对象：{path}")
        for key in DEFAULTS:
            if key in data:
                cfg[key] = data[key]
        source = path

    env_map = {
        "MUSICSQUARE_JOOX_TOKEN": "joox_token",
        "MUSICSQUARE_TIMEOUT": "timeout",
        "MUSICSQUARE_MIN_INTERVAL": "min_interval",
        "MUSICSQUARE_OUT": "out_dir",
        "MUSICSQUARE_MAX_BYTES": "max_bytes",
        "MUSICSQUARE_FFPROBE": "ffprobe",
    }
    for env_key, cfg_key in env_map.items():
        if os.environ.get(env_key):
            cfg[cfg_key] = os.environ[env_key]
            source = f"env:{env_key}"
    if os.environ.get("MUSICSQUARE_INSECURE_TLS") == "1":
        cfg["insecure_tls"] = True

    try:
        cfg["timeout"] = float(cfg["timeout"])
        cfg["min_interval"] = float(cfg["min_interval"])
        cfg["max_bytes"] = int(cfg["max_bytes"])
    except (TypeError, ValueError) as exc:
        raise SkillError("E_CONFIG", f"配置项类型错误：{exc}") from exc
    if cfg["timeout"] <= 0 or cfg["min_interval"] < 0 or cfg["max_bytes"] <= 0:
        raise SkillError("E_CONFIG", "timeout/min_interval/max_bytes 必须为正数")
    if not str(cfg.get("joox_token") or "").strip():
        cfg["joox_token"] = ""
    return cfg, source


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


class Response:
    def __init__(self, status: int, headers: Dict[str, str], body: bytes, url: str):
        self.status = status
        self.headers = headers
        self.body = body
        self.url = url

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> Any:
        text = self.body.decode("utf-8-sig", errors="replace")
        try:
            return json.loads(text)
        except ValueError as exc:
            host = urllib.parse.urlsplit(self.url).netloc
            raise SkillError(
                "E_SOURCE_UNAVAILABLE",
                f"{host} 返回了非 JSON 内容（HTTP {self.status}）",
                retryable=True,
                details={"status": self.status, "body_preview": text[:200]},
            ) from exc


class HttpClient:
    def __init__(self, cfg: Dict[str, Any]):
        self.timeout = float(cfg["timeout"])
        self.min_interval = float(cfg["min_interval"])
        self.max_bytes = int(cfg["max_bytes"])
        self._last: Dict[str, float] = {}
        self._lock = threading.Lock()
        self.ctx = _ssl.create_default_context()
        if cfg.get("insecure_tls"):
            self.ctx.check_hostname = False
            self.ctx.verify_mode = _ssl.CERT_NONE

    def _throttle(self, host: str) -> None:
        with self._lock:
            now = time.monotonic()
            last = self._last.get(host, 0.0)
            wait = max(0.0, self.min_interval - (now - last))
            self._last[host] = now + wait
        if wait > 0:
            time.sleep(wait)

    def request(
        self,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
        max_body: int = 4 * 1024 * 1024,
        retries: int = 1,
    ) -> Response:
        host = urllib.parse.urlsplit(url).netloc
        merged = {"User-Agent": DEFAULT_UA, "Accept": "*/*"}
        if headers:
            merged.update(headers)
        last_error: Optional[TransportError] = None

        for attempt in range(retries + 1):
            self._throttle(host)
            req = urllib.request.Request(url, headers=merged)
            try:
                with urllib.request.urlopen(
                    req, timeout=timeout or self.timeout, context=self.ctx
                ) as resp:
                    body = resp.read(max_body + 1)
                    if len(body) > max_body:
                        raise SkillError(
                            "E_SOURCE_UNAVAILABLE",
                            f"{host} 响应体超过 {max_body} 字节",
                            details={"url_host": host},
                        )
                    return Response(
                        resp.status,
                        {k.lower(): v for k, v in resp.headers.items()},
                        body,
                        resp.geturl() or url,
                    )
            except urllib.error.HTTPError as exc:
                try:
                    body = exc.read(max_body)
                except Exception:
                    body = b""
                if exc.code in (429, 502, 503, 504) and attempt < retries:
                    wait = 0.8 * (attempt + 1)
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    if retry_after and retry_after.isdigit():
                        wait = min(float(retry_after), 5.0)
                    time.sleep(wait)
                    continue
                if exc.code == 429:
                    raise SkillError(
                        "E_RATE_LIMITED",
                        f"{host} 触发限流（HTTP 429）",
                        retryable=True,
                        hint="降低频率或稍后重试。",
                    )
                return Response(
                    exc.code,
                    {k.lower(): v for k, v in (exc.headers or {}).items()},
                    body,
                    exc.geturl() or url,
                )
            except (urllib.error.URLError, TimeoutError, socket.timeout) as exc:
                last_error = self._classify_transport(host, exc)
                if attempt < retries:
                    time.sleep(0.8 * (attempt + 1))
                    continue
                raise last_error

        raise last_error or TransportError("NETWORK_ERROR", f"{host} 请求失败")

    @staticmethod
    def _classify_transport(host: str, exc: BaseException) -> TransportError:
        reason = getattr(exc, "reason", exc)
        text = str(reason)
        upper = text.upper()
        if isinstance(reason, _ssl.SSLError) or "SSL" in upper or "CERTIFICATE" in upper:
            kind = "TLS_HANDSHAKE_FAILED"
            hint = "目标站点 TLS 不可达（可能是域名/网络封锁或服务端故障）。"
        elif isinstance(reason, (TimeoutError, socket.timeout)) or "TIMED OUT" in upper:
            kind = "TIMEOUT"
            hint = "网络超时，可调大 --timeout 或稍后重试。"
        else:
            kind = "NETWORK_ERROR"
            hint = "网络不可达，检查代理/DNS 后重试。"
        return TransportError(
            kind,
            f"{host} 连接失败：{text}",
            details={"url_host": host, "hint": hint},
        )

    def download(
        self,
        url: str,
        dest: str,
        *,
        max_bytes: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        host = urllib.parse.urlsplit(url).netloc
        limit = int(max_bytes or self.max_bytes)
        req = urllib.request.Request(
            url, headers={"User-Agent": DEFAULT_UA, "Accept": "*/*"}
        )
        total = 0
        digest = hashlib.sha256()
        head = b""
        content_type = ""
        status = 0
        try:
            with urllib.request.urlopen(
                req, timeout=timeout or self.timeout, context=self.ctx
            ) as resp:
                status = resp.status
                content_type = (resp.headers.get("Content-Type") or "").lower()
                if status not in (200, 206):
                    raise SkillError(
                        "E_DOWNLOAD_FAILED",
                        f"下载返回 HTTP {status}",
                        retryable=status >= 500,
                        details={"status": status, "url_host": host},
                    )
                length = resp.headers.get("Content-Length")
                if length and length.isdigit() and int(length) > limit:
                    raise SkillError(
                        "E_DOWNLOAD_FAILED",
                        f"文件大小 {int(length)} 超过上限 {limit}",
                        details={"bytes": int(length), "max_bytes": limit},
                    )
                with open(dest, "wb") as fh:
                    while True:
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > limit:
                            raise SkillError(
                                "E_DOWNLOAD_FAILED",
                                f"下载超过大小上限 {limit} 字节",
                                details={"bytes": total, "max_bytes": limit},
                            )
                        if len(head) < 64:
                            head += chunk[: 64 - len(head)]
                        digest.update(chunk)
                        fh.write(chunk)
        except Exception:
            try:
                if os.path.exists(dest):
                    os.remove(dest)
            except OSError:
                pass
            raise
        return {
            "status": status,
            "content_type": content_type,
            "bytes": total,
            "sha256": digest.hexdigest(),
            "head": head,
            "host": host,
        }


# ---------------------------------------------------------------------------
# 曲目模型
# ---------------------------------------------------------------------------


def make_track(
    source: str,
    track_id: Any,
    title: Any,
    artist: Any,
    *,
    album: Any = "",
    duration_sec: Any = 0,
    cover_url: Optional[str] = None,
    quality_hint: Optional[str] = None,
    quality_label: Optional[str] = None,
    keyword: str = "",
    index: int = 1,
    lyrics_available: Optional[bool] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    tid = str(track_id or "").strip()
    uid = f"{source}-{tid}" if tid else f"{source}-{normalize_text(title)}-{index}"
    track: Dict[str, Any] = {
        "uid": uid,
        "source": source,
        "source_label": SOURCE_LABELS.get(source, source),
        "track_id": tid or None,
        "title": str(title or "").strip(),
        "artist": str(artist or "").strip(),
        "album": str(album or "").strip(),
        "duration_sec": parse_duration(duration_sec),
        "cover_url": cover_url or None,
        "quality_hint": quality_hint,
        "quality_label": quality_label,
        "quality_verified": False,
        "playable": "unknown",
        "lyrics_available": lyrics_available,
        "locator": {"keyword": keyword, "index": int(index)},
        "extra": extra or {},
    }
    return track


def parse_uid(uid: str) -> Optional[Tuple[str, str]]:
    for source in SOURCE_ORDER:
        prefix = source + "-"
        if uid.startswith(prefix) and len(uid) > len(prefix):
            return source, uid[len(prefix):]
    return None


def track_from_site(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """把站点导出的 track（serializeTrack 格式）转成内部结构。"""
    if not isinstance(raw, dict):
        return None
    source = str(raw.get("source") or "")
    if source not in SOURCE_ORDER:
        return None
    track_id = raw.get("songid") or raw.get("songMid") or raw.get("qqId") or raw.get("jooxSongId")
    if not track_id:
        uid = str(raw.get("uid") or "")
        parsed = parse_uid(uid)
        if parsed:
            source, track_id = parsed
    if not track_id:
        return None
    index = raw.get("displayIndex") or raw.get("qqIndex") or raw.get("jooxIndex") or 1
    keyword = raw.get("keyword") or raw.get("qqSearchKey") or ""
    if not keyword:
        keyword = f"{raw.get('title') or ''} {raw.get('artist') or ''}".strip()
    track = make_track(
        source,
        track_id,
        raw.get("title"),
        raw.get("artist"),
        album=raw.get("album") or "",
        duration_sec=raw.get("duration_sec") or raw.get("time") or 0,
        cover_url=raw.get("cover"),
        quality_hint=raw.get("quality"),
        quality_label=raw.get("qualityLabel"),
        keyword=keyword,
        index=int(index or 1),
        lyrics_available=raw.get("lyrics_available"),
        extra={"pay": raw.get("pay")} if raw.get("pay") else {},
    )
    if raw.get("uid"):
        track["uid"] = raw["uid"]
    if raw.get("pageUrl"):
        track["extra"]["page_url"] = raw["pageUrl"]
    return track


def tracks_from_payload(payload: Any) -> List[Dict[str, Any]]:
    """接受 search envelope / track list / site library JSON。"""
    tracks: List[Dict[str, Any]] = []
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("data"), dict) and isinstance(payload["data"].get("results"), list):
            items = payload["data"]["results"]
        elif isinstance(payload.get("results"), list):
            items = payload["results"]
        elif isinstance(payload.get("tracks"), list):
            items = payload["tracks"]
        elif isinstance(payload.get("favorites"), list) or isinstance(payload.get("playlists"), list):
            items = list(payload.get("favorites") or [])
            for pl in payload.get("playlists") or []:
                if isinstance(pl, dict) and isinstance(pl.get("tracks"), list):
                    items.extend(pl["tracks"])
        elif isinstance(payload.get("data"), list):
            items = payload["data"]
        else:
            items = []
    else:
        items = []

    for raw in items:
        if not isinstance(raw, dict):
            continue
        if raw.get("locator") and raw.get("source") in SOURCE_ORDER:
            tracks.append(raw)
            continue
        converted = track_from_site(raw)
        if converted:
            tracks.append(converted)
    return tracks


def load_tracks_file(path: str) -> List[Dict[str, Any]]:
    if not os.path.isfile(path):
        raise SkillError("E_USAGE", f"文件不存在：{path}")
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            payload = json.load(fh)
    except (OSError, ValueError) as exc:
        raise SkillError("E_USAGE", f"JSON 读取失败：{path}: {exc}") from exc
    tracks = tracks_from_payload(payload)
    if not tracks:
        raise SkillError("E_NOT_FOUND", f"文件中没有可识别的曲目：{path}")
    return tracks


def find_track(tracks: Sequence[Dict[str, Any]], uid: str) -> Optional[Dict[str, Any]]:
    for track in tracks:
        if track.get("uid") == uid:
            return track
    return None


# ---------------------------------------------------------------------------
# 各源搜索
# ---------------------------------------------------------------------------


def _qijieya_search(keyword: str, limit: int, http: HttpClient) -> List[Dict[str, Any]]:
    url = (
        "https://api.qijieya.cn/meting/?type=search"
        f"&id={urllib.parse.quote(keyword)}&limit={limit}&server=netease"
    )
    resp = http.request(url, timeout=min(http.timeout, 12))
    data = resp.json()
    if not isinstance(data, list):
        return []
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(data[:limit]):
        if not isinstance(item, dict):
            continue
        song_url = str(item.get("url") or "")
        song_id = ""
        if song_url:
            try:
                song_id = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(song_url).query
                ).get("id", [""])[0]
            except ValueError:
                song_id = ""
        song_id = song_id or f"{normalize_text(keyword)}-{idx + 1}"
        ext = os.path.splitext(urllib.parse.urlsplit(song_url).path)[1].lstrip(".").lower()
        out.append(
            make_track(
                "netease",
                song_id,
                item.get("name"),
                item.get("artist"),
                cover_url=item.get("pic"),
                quality_hint=ext or None,
                quality_label="LOSSLESS" if ext in LOSSLESS_FORMATS else None,
                keyword=keyword,
                index=idx + 1,
                lyrics_available=bool(item.get("lrc")),
                extra={"via": "qijieya"},
            )
        )
    return out


def _netease_official_search(keyword: str, limit: int, http: HttpClient) -> List[Dict[str, Any]]:
    url = (
        "https://music.163.com/api/search/get/web?s="
        f"{urllib.parse.quote(keyword)}&type=1&limit={limit}&offset=0"
    )
    resp = http.request(
        url,
        headers={"Referer": "https://music.163.com/", "Accept": "application/json"},
        timeout=min(http.timeout, 12),
    )
    data = resp.json()
    if not isinstance(data, dict):
        return []
    songs = ((data.get("result") or {}).get("songs") or [])
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(songs[:limit]):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        album = item.get("album") or {}
        artists = item.get("artists") or []
        artist = "/".join(
            str(a.get("name") or "").strip() for a in artists if isinstance(a, dict)
        ).strip("/")
        out.append(
            make_track(
                "netease",
                item.get("id"),
                item.get("name"),
                artist,
                album=album.get("name") or "",
                duration_sec=(item.get("duration") or 0) / 1000.0,
                cover_url=album.get("picUrl"),
                keyword=keyword,
                index=idx + 1,
                lyrics_available=True,
                extra={"via": "netease-web", "fee": item.get("fee")},
            )
        )
    return out


def search_netease(keyword: str, limit: int, http: HttpClient) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    meta: Dict[str, Any] = {"via": "qijieya", "warnings": []}
    try:
        tracks = _qijieya_search(keyword, limit, http)
        if tracks:
            return tracks, meta
        add_warning(
            meta["warnings"],
            "SOURCE_DEGRADED",
            "网易云主搜索接口返回空列表，已切换官方 web 搜索。",
            source="netease",
        )
    except SkillError as exc:
        add_warning(
            meta["warnings"],
            "SOURCE_DEGRADED",
            f"网易云主搜索接口失败，已切换官方 web 搜索：{exc.message}",
            source="netease",
        )
    tracks = _netease_official_search(keyword, limit, http)
    meta["via"] = "netease-web"
    return tracks, meta


def search_qq(keyword: str, limit: int, http: HttpClient) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    url = (
        "https://tang.api.s01s.cn/music_open_api.php?msg="
        f"{urllib.parse.quote(keyword)}&type=json"
    )
    resp = http.request(url, timeout=min(http.timeout, 6), retries=0)
    data = resp.json()
    if isinstance(data, dict):
        data = data.get("data") if isinstance(data.get("data"), list) else []
    if not isinstance(data, list):
        data = []
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(data[:limit]):
        if not isinstance(item, dict):
            continue
        mid = item.get("song_mid")
        if not mid:
            continue
        out.append(
            make_track(
                "qq",
                mid,
                item.get("song_title"),
                item.get("singer_name"),
                keyword=keyword,
                index=idx + 1,
                lyrics_available=None,
                extra={"pay": item.get("pay"), "via": "tang"},
            )
        )
    return out, {"via": "tang", "warnings": []}


def search_kuwo(keyword: str, limit: int, http: HttpClient) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    url = (
        "https://oiapi.net/api/Kuwo?msg="
        f"{urllib.parse.quote(keyword)}&page=1&limit={limit}"
    )
    resp = http.request(url, timeout=min(http.timeout, 12))
    data = resp.json()
    items = ((data or {}).get("data") or {}).get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        items = []
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(items[:limit]):
        if not isinstance(item, dict):
            continue
        rid = item.get("rid") or item.get("id")
        if not rid:
            continue
        types = item.get("types") if isinstance(item.get("types"), list) else []
        best = _best_kuwo_type(types)
        out.append(
            make_track(
                "kuwo",
                rid,
                item.get("song"),
                item.get("singer"),
                album=item.get("album") or "",
                duration_sec=item.get("time") or 0,
                cover_url=item.get("picture"),
                quality_hint=best.get("format") if best else None,
                quality_label=_quality_label(best.get("format"), best.get("bitrate")) if best else None,
                keyword=keyword,
                index=idx + 1,
                lyrics_available=False,
                extra={"available_qualities": types, "via": "oiapi"},
            )
        )
    return out, {"via": "oiapi", "warnings": []}


def _best_kuwo_type(types: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    best: Optional[Dict[str, Any]] = None
    best_score = -1
    for item in types:
        if not isinstance(item, dict):
            continue
        fmt = str(item.get("format") or "").lower()
        try:
            bitrate = int(float(item.get("bitrate") or 0))
        except (TypeError, ValueError):
            bitrate = 0
        score = (3 if fmt in LOSSLESS_FORMATS else 2 if bitrate >= 320 else 1)
        score = score * 10000 + bitrate
        if score > best_score:
            best_score = score
            best = item
    return best


def _quality_label(fmt: Any, bitrate: Any) -> Optional[str]:
    fmt_text = str(fmt or "").lower()
    try:
        br = int(float(bitrate or 0))
    except (TypeError, ValueError):
        br = 0
    if fmt_text in LOSSLESS_FORMATS:
        return "LOSSLESS"
    if br >= 999:
        return "LOSSLESS"
    if br > 0:
        return f"{br}K"
    return None


def search_joox(keyword: str, limit: int, http: HttpClient, token: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if not str(token or "").strip():
        raise SkillError(
            "E_CONFIG",
            "JOOX 源需要 token，但当前未配置",
            hint="设置 MUSICSQUARE_JOOX_TOKEN（或配置文件 joox_token）后重试；不使用 JOOX 时可用 --source kuwo,netease。",
        )
    url = (
        "https://apicx.asia/api/joox_music?msg="
        f"{urllib.parse.quote(keyword)}&token={urllib.parse.quote(token)}&br=4"
    )
    resp = http.request(url, timeout=min(http.timeout, 12))
    try:
        data = resp.json()
    except SkillError:
        data = {}
    if isinstance(data, dict) and data.get("code") == 500:
        return [], {"via": "apicx", "warnings": [], "note": data.get("msg") or "未搜索到相关歌曲"}
    if not isinstance(data, dict) or data.get("code") != 200:
        raise SkillError(
            "E_SOURCE_UNAVAILABLE",
            f"JOOX 搜索失败：{data.get('msg') if isinstance(data, dict) else '响应异常'}",
            retryable=True,
        )
    songs = ((data.get("data") or {}).get("songs") or [])
    if not isinstance(songs, list):
        songs = []
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(songs[:limit]):
        if not isinstance(item, dict):
            continue
        mid = item.get("songmid") or item.get("歌曲ID")
        if not mid:
            continue
        out.append(
            make_track(
                "joox",
                mid,
                item.get("歌曲名称"),
                item.get("歌手"),
                album=item.get("专辑") or "",
                duration_sec=parse_duration(item.get("时长")),
                keyword=keyword,
                index=int(item.get("序号") or idx + 1),
                lyrics_available=None,
                extra={"joox_song_id": item.get("歌曲ID"), "via": "apicx"},
            )
        )
    return out, {"via": "apicx", "warnings": []}


SEARCHERS = {
    "netease": search_netease,
    "qq": search_qq,
    "kuwo": search_kuwo,
    "joox": search_joox,
}


def parse_sources(value: Optional[str], default: Sequence[str]) -> List[str]:
    if not value:
        return list(default)
    raw = [part.strip().lower() for part in str(value).split(",") if part.strip()]
    if not raw or "all" in raw:
        return list(SOURCE_ORDER)
    out: List[str] = []
    for name in raw:
        if name not in SOURCE_ORDER:
            raise SkillError(
                "E_USAGE",
                f"未知音乐源：{name}",
                hint=f"可选：{', '.join(SOURCE_ORDER)} 或 all",
            )
        if name not in out:
            out.append(name)
    return out


def run_search(
    keyword: str,
    sources: Sequence[str],
    limit: int,
    http: HttpClient,
    cfg: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    keyword = keyword.strip()
    if not keyword:
        raise SkillError("E_USAGE", "搜索关键词不能为空")
    requested_limit = int(limit)
    limit = max(1, min(requested_limit, MAX_PER_SOURCE))

    tracks: List[Dict[str, Any]] = []
    reports: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    if requested_limit > MAX_PER_SOURCE:
        add_warning(
            warnings,
            "LIMIT_CLAMPED",
            f"每源最多 {MAX_PER_SOURCE} 条，已从 {requested_limit} 收敛。",
        )

    def worker(source: str) -> Tuple[str, List[Dict[str, Any]], Dict[str, Any], int]:
        started = time.monotonic()
        try:
            if source == "joox":
                found, meta = search_joox(keyword, limit, http, str(cfg["joox_token"]))
            else:
                found, meta = SEARCHERS[source](keyword, limit, http)
            return source, found, meta, int((time.monotonic() - started) * 1000)
        except SkillError as exc:
            return source, [], {"error": exc, "warnings": []}, int((time.monotonic() - started) * 1000)
        except Exception as exc:  # noqa: BLE001
            wrapped = SkillError(
                "E_SOURCE_UNAVAILABLE",
                f"{SOURCE_LABELS.get(source, source)}搜索异常：{exc}",
                retryable=True,
                details={"exception": type(exc).__name__},
            )
            return source, [], {"error": wrapped, "warnings": []}, int((time.monotonic() - started) * 1000)

    max_workers = max(1, min(len(sources), 4))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(worker, source): source for source in sources}
        for future in concurrent.futures.as_completed(futures):
            source, found, meta, elapsed_ms = future.result()
            error = meta.get("error")
            if isinstance(error, SkillError):
                status = "down"
                add_warning(
                    warnings,
                    "SOURCE_UNAVAILABLE",
                    f"{SOURCE_LABELS.get(source, source)}不可用：{error.message}",
                    source=source,
                    hint=error.hint,
                )
                reports.append(
                    {
                        "source": source,
                        "label": SOURCE_LABELS.get(source, source),
                        "status": status,
                        "count": 0,
                        "elapsed_ms": elapsed_ms,
                        "via": meta.get("via"),
                        "error": error.to_dict(),
                    }
                )
                continue
            for item in meta.get("warnings") or []:
                warnings.append(item)
            status = "ok" if found else "empty"
            if not found and meta.get("note"):
                add_warning(
                    warnings,
                    "SOURCE_EMPTY",
                    f"{SOURCE_LABELS.get(source, source)}：{meta['note']}",
                    source=source,
                )
            reports.append(
                {
                    "source": source,
                    "label": SOURCE_LABELS.get(source, source),
                    "status": status,
                    "count": len(found),
                    "elapsed_ms": elapsed_ms,
                    "via": meta.get("via"),
                    "note": meta.get("note"),
                }
            )
            tracks.extend(found)

    reports.sort(key=lambda r: SOURCE_ORDER.index(r["source"]) if r["source"] in SOURCE_ORDER else 99)
    return tracks, reports, warnings


def interleave_tracks(tracks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, List[Dict[str, Any]]] = {source: [] for source in SOURCE_ORDER}
    for track in tracks:
        grouped.setdefault(track.get("source", ""), []).append(track)
    for source, items in grouped.items():
        items.sort(key=lambda t: int((t.get("locator") or {}).get("index") or 0))
    out: List[Dict[str, Any]] = []
    cursor = {source: 0 for source in grouped}
    while True:
        added = False
        for source in SOURCE_ORDER:
            items = grouped.get(source) or []
            idx = cursor.get(source, 0)
            if idx < len(items):
                out.append(items[idx])
                cursor[source] = idx + 1
                added = True
        if not added:
            break
    return out


def dedupe_tracks(tracks: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    seen = set()
    out: List[Dict[str, Any]] = []
    removed = 0
    for track in tracks:
        key = (normalize_text(track.get("title")), normalize_text(track.get("artist")))
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        out.append(track)
    return out, removed


# ---------------------------------------------------------------------------
# 音频探测 / 音质
# ---------------------------------------------------------------------------


def detect_format(head: bytes, content_type: str = "", url: str = "") -> Optional[str]:
    if not head:
        return None
    stripped = head.lstrip()
    if stripped[:1] in {b"<", b"{", b"["} or stripped[:9].lower() == b"<!doctype":
        return None
    if head[:4] == b"fLaC":
        return "flac"
    if head[:3] == b"ID3":
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        # ADTS AAC 与 MPEG 帧同步都以 0xFFE 开头；优先按 ADTS 判定
        if len(head) >= 2 and (head[1] & 0xF6) == 0xF0:
            return "aac"
        return "mp3"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"RIFF" and len(head) >= 12 and head[8:12] == b"WAVE":
        return "wav"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "m4a"
    ctype = (content_type or "").lower()
    if "flac" in ctype:
        return "flac"
    if "mpeg" in ctype or "mp3" in ctype:
        return "mp3"
    if "ogg" in ctype:
        return "ogg"
    if "mp4" in ctype or "m4a" in ctype:
        return "m4a"
    if "wav" in ctype:
        return "wav"
    ext = os.path.splitext(urllib.parse.urlsplit(url or "").path)[1].lstrip(".").lower()
    if ext in {"flac", "mp3", "ogg", "wav", "m4a", "aac", "ape", "wv"}:
        return ext
    return None


def probe_audio(url: str, http: HttpClient) -> Dict[str, Any]:
    try:
        resp = http.request(
            url,
            headers={"Range": "bytes=0-2047", "Accept": "*/*"},
            timeout=min(http.timeout, 8),
            max_body=8192,
            retries=0,
        )
    except SkillError as exc:
        return {"ok": False, "error": exc.to_dict()}
    if resp.status not in (200, 206):
        return {"ok": False, "status": resp.status, "content_type": resp.headers.get("content-type")}
    fmt = detect_format(resp.body[:64], resp.headers.get("content-type", ""), resp.url)
    return {
        "ok": fmt is not None,
        "status": resp.status,
        "content_type": resp.headers.get("content-type"),
        "format": fmt,
        "magic": resp.body[:4].hex(),
    }


# ---------------------------------------------------------------------------
# 歌词
# ---------------------------------------------------------------------------


LRC_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
LRC_OFFSET_RE = re.compile(r"\[offset:([+-]?\d+)\]", re.IGNORECASE)


def parse_lrc(text: str) -> List[Dict[str, Any]]:
    if not text:
        return []
    offset_ms = 0
    match = LRC_OFFSET_RE.search(text)
    if match:
        try:
            offset_ms = int(match.group(1))
        except ValueError:
            offset_ms = 0
    lines: List[Dict[str, Any]] = []
    for raw in text.splitlines():
        tags = list(LRC_TIME_RE.finditer(raw))
        if not tags:
            continue
        content = LRC_TIME_RE.sub("", raw).strip()
        if not content:
            continue
        for tag in tags:
            minutes = int(tag.group(1))
            seconds = int(tag.group(2))
            frac = tag.group(3) or ""
            millis = int(frac.ljust(3, "0")[:3]) if frac else 0
            t = minutes * 60 + seconds + millis / 1000.0
            t += offset_ms / 1000.0
            lines.append({"time": max(0.0, round(t, 3)), "text": content})
    lines.sort(key=lambda item: item["time"])
    deduped: List[Dict[str, Any]] = []
    seen = set()
    for item in lines:
        key = (round(item["time"], 2), item["text"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def lrc_to_srt(text: str, max_caption: float = 6.0) -> str:
    lines = parse_lrc(text)
    if not lines:
        return ""
    out: List[str] = []
    for idx, item in enumerate(lines):
        start = item["time"]
        if idx + 1 < len(lines):
            end = min(lines[idx + 1]["time"], start + max_caption)
        else:
            end = start + 4.0
        if end <= start:
            end = start + 1.0

        def stamp(value: float) -> str:
            total_ms = int(round(value * 1000))
            h, rem = divmod(total_ms, 3600_000)
            m, rem = divmod(rem, 60_000)
            s, ms = divmod(rem, 1000)
            return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

        out.append(str(idx + 1))
        out.append(f"{stamp(start)} --> {stamp(end)}")
        out.append(item["text"])
        out.append("")
    return "\n".join(out)


def lyrics_to_text(text: str, fmt: str) -> str:
    if fmt == "lrc":
        return text or ""
    if fmt == "srt":
        return lrc_to_srt(text)
    lines = parse_lrc(text)
    return "\n".join(item["text"] for item in lines)


def fetch_netease_lyrics(track: Dict[str, Any], http: HttpClient) -> Optional[str]:
    track_id = track.get("track_id")
    if not track_id:
        return None
    # 官方接口优先
    try:
        url = f"https://music.163.com/api/song/lyric?id={urllib.parse.quote(str(track_id))}&lv=1&kv=1&tv=-1"
        resp = http.request(
            url,
            headers={"Referer": "https://music.163.com/", "Accept": "application/json"},
            timeout=min(http.timeout, 10),
            retries=0,
        )
        data = resp.json()
        lyric = ((data or {}).get("lrc") or {}).get("lyric")
        if lyric and str(lyric).strip():
            return str(lyric)
    except SkillError:
        pass
    # 站点同款 qijieya 兜底
    try:
        url = (
            "https://api.qijieya.cn/meting/?server=netease&type=lrc&id="
            f"{urllib.parse.quote(str(track_id))}"
        )
        resp = http.request(url, timeout=min(http.timeout, 10), retries=0)
        text = resp.body.decode("utf-8-sig", errors="replace").strip()
        if text.startswith("{"):
            data = resp.json()
            if isinstance(data, dict):
                text = (
                    data.get("lrc")
                    or data.get("lyric")
                    or (data.get("data") or {}).get("lrc")
                    or ""
                )
                if not isinstance(text, str):
                    text = ""
        return text or None
    except SkillError:
        return None


def fetch_lyrics_only(
    track: Dict[str, Any], http: HttpClient, cfg: Dict[str, Any]
) -> Dict[str, Any]:
    """只取歌词，不解析/试听音频。"""
    source = track.get("source")
    text: Optional[str] = None
    if source == "netease":
        text = fetch_netease_lyrics(track, http)
    elif source == "joox":
        if not str(cfg.get("joox_token") or "").strip():
            raise SkillError(
                "E_CONFIG",
                "JOOX 源需要 token，但当前未配置",
                hint="设置 MUSICSQUARE_JOOX_TOKEN（或配置文件 joox_token）后重试。",
            )
        keyword, index = _require_locator(track)
        url = (
            "https://apicx.asia/api/joox_music?msg="
            f"{urllib.parse.quote(keyword)}&n={index}"
            f"&token={urllib.parse.quote(str(cfg['joox_token']))}&br=4"
        )
        data = http.request(url, timeout=min(http.timeout, 15)).json()
        if isinstance(data, dict) and data.get("code") == 200:
            text = (data.get("data") or {}).get("歌词内容")
    elif source == "qq":
        keyword, index = _require_locator(track)
        mid = track.get("track_id")
        url = (
            "https://tang.api.s01s.cn/music_open_api.php?msg="
            f"{urllib.parse.quote(keyword)}&type=json&mid={urllib.parse.quote(str(mid))}"
        )
        data = http.request(url, timeout=min(http.timeout, 6), retries=0).json()
        if isinstance(data, dict):
            text = data.get("song_lyric") or data.get("lyric")
    elif source == "kuwo":
        raise SkillError(
            "E_LYRICS_UNAVAILABLE",
            "酷我开放接口不返回歌词（站点同样无歌词）",
            hint="换 netease 或 joox。",
        )
    else:
        raise SkillError("E_UNSUPPORTED", f"不支持的源：{source}")

    if not isinstance(text, str) or not text.strip():
        raise SkillError(
            "E_LYRICS_UNAVAILABLE",
            f"{SOURCE_LABELS.get(source, source)} 未返回歌词",
            hint="该曲可能为纯音乐/版权受限；换一首或换源。",
        )
    return {"text": text, "source": source}


def _locator(track: Dict[str, Any]) -> Tuple[str, int]:
    loc = track.get("locator") or {}
    keyword = str(loc.get("keyword") or "").strip()
    try:
        index = int(loc.get("index") or 0)
    except (TypeError, ValueError):
        index = 0
    return keyword, index


def _require_locator(track: Dict[str, Any]) -> Tuple[str, int]:
    keyword, index = _locator(track)
    if not keyword or index < 1:
        raise SkillError(
            "E_USAGE",
            f"{SOURCE_LABELS.get(track.get('source'), track.get('source'))}解析需要 keyword + index",
            hint="使用 search --json-out 保存结果后通过 --from 传入，或显式提供 --keyword 与 --index。",
        )
    return keyword, index


def _match_meta(track: Dict[str, Any], resolved_title: Any) -> Dict[str, Any]:
    expected = str(track.get("title") or "")
    actual = str(resolved_title or "")
    if not normalize_text(expected):
        confidence = "unknown"
    elif titles_match(expected, actual):
        confidence = "high"
    else:
        confidence = "low"
    return {"confidence": confidence, "expected_title": expected, "resolved_title": actual}


def _quality_fallback_warning(requested: str, stream: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    declared = str(stream.get("declared_quality") or "").upper()
    if not declared or declared == "UNKNOWN":
        return None
    if requested == "lossless" and declared != "LOSSLESS":
        return {
            "code": "QUALITY_FALLBACK",
            "message": f"请求 lossless，但该源只返回 {declared}；已按实际可用音质解析。",
        }
    if requested in {"320", "128"}:
        if not declared.startswith(requested):
            return {
                "code": "QUALITY_FALLBACK",
                "message": f"请求 {requested}K，但该源返回 {declared}。",
            }
    return None


def _netease_song_detail(track_id: Any, http: HttpClient) -> Dict[str, Any]:
    try:
        url = (
            "https://music.163.com/api/song/detail?ids=["
            f"{urllib.parse.quote(str(track_id))}]"
        )
        data = http.request(
            url,
            headers={"Referer": "https://music.163.com/", "Accept": "application/json"},
            timeout=min(http.timeout, 10),
            retries=0,
        ).json()
        songs = (data or {}).get("songs") or []
        if songs and isinstance(songs[0], dict):
            return songs[0]
    except SkillError:
        pass
    return {}


def resolve_netease(
    track: Dict[str, Any], quality: str, http: HttpClient, with_lyrics: bool
) -> Tuple[Dict[str, Any], Optional[str], Dict[str, Any]]:
    track_id = track.get("track_id")
    if not track_id:
        raise SkillError("E_USAGE", "netease 曲目缺少 track_id")
    bitrate = 128000 if quality == "128" else 320000
    url = (
        "https://music.163.com/api/song/enhance/player/url?ids=["
        f"{urllib.parse.quote(str(track_id))}]&br={bitrate}"
    )
    resp = http.request(
        url,
        headers={"Referer": "https://music.163.com/", "Accept": "application/json"},
        timeout=min(http.timeout, 12),
    )
    data = resp.json()
    if not isinstance(data, dict):
        raise SkillError(
            "E_SOURCE_UNAVAILABLE",
            "网易云取流接口返回了非对象 JSON",
            retryable=True,
            details={"body_type": type(data).__name__},
        )
    items = data.get("data") or []
    item = items[0] if items and isinstance(items[0], dict) else {}
    stream_url = item.get("url")
    if not stream_url:
        code = item.get("code")
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            f"网易云未返回可播放地址（上游 code={code}，通常是 VIP/版权受限）",
            retryable=False,
            hint="换一个源（kuwo/joox）或换一首歌。",
            details={"upstream_code": code, "track_id": str(track_id)},
        )
    resolved_title = track.get("title") or ""
    resolved_artist = track.get("artist") or ""
    resolved_album = track.get("album") or ""
    resolved_duration = track.get("duration_sec") or 0
    if not resolved_title or not resolved_artist:
        detail = _netease_song_detail(track_id, http)
        if detail:
            artists = detail.get("artists") or []
            resolved_title = detail.get("name") or resolved_title
            resolved_artist = "/".join(
                str(a.get("name") or "").strip() for a in artists if isinstance(a, dict)
            ).strip("/") or resolved_artist
            album = detail.get("album") or {}
            resolved_album = album.get("name") or resolved_album
            resolved_duration = (detail.get("duration") or 0) / 1000.0 or resolved_duration
            if album.get("picUrl"):
                track["cover_url"] = album["picUrl"]
            track["title"] = resolved_title
            track["artist"] = resolved_artist
            track["album"] = resolved_album
            if resolved_duration:
                track["duration_sec"] = int(resolved_duration)
    fmt = str(item.get("type") or "").lower() or detect_format(b"", "", stream_url)
    actual_br = int(item.get("br") or bitrate)
    label = "LOSSLESS" if fmt in LOSSLESS_FORMATS or actual_br >= 999000 else f"{round(actual_br / 1000)}K"
    stream = {
        "url": stream_url,
        "host": urllib.parse.urlsplit(stream_url).netloc,
        "format": fmt,
        "bitrate_kbps": round(actual_br / 1000) if actual_br else None,
        "declared_quality": label,
        "quality_verified": False,
        "expires_hint": "网易云直链带时效签名，解析后应立即使用。",
        "size_bytes": item.get("size") or None,
    }
    lyrics = fetch_netease_lyrics(track, http) if with_lyrics else None
    meta = {
        "match": _match_meta(track, resolved_title or track.get("title")),
        "resolved_title": resolved_title,
        "resolved_artist": resolved_artist,
        "resolved_album": resolved_album,
        "duration_sec": int(resolved_duration) if resolved_duration else None,
    }
    return stream, lyrics, meta


def resolve_kuwo(
    track: Dict[str, Any], quality: str, http: HttpClient, with_lyrics: bool
) -> Tuple[Dict[str, Any], Optional[str], Dict[str, Any]]:
    keyword, index = _require_locator(track)
    br_map = {"best": 1, "lossless": 1, "320": 0, "128": 6}
    br = br_map.get(quality, 1)
    url = (
        "https://oiapi.net/api/Kuwo?msg="
        f"{urllib.parse.quote(keyword)}&n={index}&br={br}"
    )
    resp = http.request(url, timeout=min(http.timeout, 15))
    data = resp.json()
    payload = (data or {}).get("data") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        message = data.get("message") if isinstance(data, dict) else "响应异常"
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            f"酷我解析失败：{message}",
            retryable=True,
            hint="确认 keyword/index 与搜索结果一致；或重新搜索。",
            details={"keyword": keyword, "index": index},
        )
    stream_url = payload.get("url")
    if not stream_url:
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            "酷我未返回播放地址（可能是版权/会员限制）",
            hint="换一个源或换一首歌。",
            details={"keyword": keyword, "index": index},
        )
    fmt = str(payload.get("format") or "").lower() or detect_format(b"", "", stream_url)
    try:
        bitrate = int(float(payload.get("bitrate") or 0))
    except (TypeError, ValueError):
        bitrate = 0
    label = _quality_label(fmt, bitrate) or "UNKNOWN"
    stream = {
        "url": stream_url,
        "host": urllib.parse.urlsplit(stream_url).netloc,
        "format": fmt,
        "bitrate_kbps": bitrate or None,
        "declared_quality": label,
        "quality_verified": False,
        "expires_hint": "酷我直链带签名与时效，解析后应立即使用。",
        "size_bytes": payload.get("size") or None,
        "level": payload.get("level") or None,
    }
    meta = {
        "match": _match_meta(track, payload.get("song")),
        "resolved_title": payload.get("song"),
        "resolved_artist": payload.get("singer"),
        "resolved_album": payload.get("album"),
        "duration_sec": parse_duration(payload.get("time")) or track.get("duration_sec"),
    }
    return stream, None, meta


JOOX_QUALITY_ORDER = [
    "无损FLAC",
    "母带无损",
    "Hi-Res无损",
    "Atmos全景声",
    "OGG 320",
    "MP3 320",
    "AAC 192",
    "OGG 192",
    "MP3 128",
    "AAC 96",
    "AAC 48",
]


def _joox_candidates(links: Dict[str, Any], quality: str) -> List[str]:
    available = [name for name in JOOX_QUALITY_ORDER if links.get(name)]
    extras = [name for name in links if name not in JOOX_QUALITY_ORDER and links.get(name)]
    available.extend(extras)
    if quality == "best":
        return available
    if quality == "lossless":
        chosen = [n for n in available if re.search(r"无损|母带|Hi-Res|FLAC|Atmos", n, re.I)]
    elif quality == "320":
        chosen = [n for n in available if "320" in n or "192" in n]
    else:
        chosen = [n for n in available if re.search(r"128|96|48", n)]
    # 首选档位全部探活失败时，继续尝试其余档位，避免“明明有 320K 却报不可用”
    return chosen + [n for n in available if n not in chosen]


def resolve_joox(
    track: Dict[str, Any], quality: str, http: HttpClient, with_lyrics: bool
) -> Tuple[Dict[str, Any], Optional[str], Dict[str, Any]]:
    keyword, index = _require_locator(track)
    token = http.cfg_token if hasattr(http, "cfg_token") else DEFAULT_JOOX_TOKEN
    if not str(token or "").strip():
        raise SkillError(
            "E_CONFIG",
            "JOOX 源需要 token，但当前未配置",
            hint="设置 MUSICSQUARE_JOOX_TOKEN（或配置文件 joox_token）后重试。",
        )
    url = (
        "https://apicx.asia/api/joox_music?msg="
        f"{urllib.parse.quote(keyword)}&n={index}"
        f"&token={urllib.parse.quote(token)}&br=4"
    )
    resp = http.request(url, timeout=min(http.timeout, 15))
    try:
        data = resp.json()
    except SkillError:
        data = {}
    if not isinstance(data, dict) or data.get("code") != 200:
        message = data.get("msg") if isinstance(data, dict) else f"HTTP {resp.status}"
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            f"JOOX 解析失败：{message}",
            retryable=True,
            hint="确认 keyword/index 与搜索结果一致，或检查 JOOX token。",
            details={"keyword": keyword, "index": index, "http_status": resp.status},
        )
    payload = data.get("data") or {}
    if not isinstance(payload, dict):
        payload = {}
    links = payload.get("播放链接") or {}
    if not isinstance(links, dict):
        links = {}
    attempts: List[Dict[str, Any]] = []
    chosen_name = ""
    chosen_url = ""
    probe: Dict[str, Any] = {}
    for name in _joox_candidates(links, quality):
        candidate = links.get(name)
        if not candidate:
            continue
        probe = probe_audio(str(candidate), http)
        attempts.append({"name": name, "ok": probe.get("ok"), "format": probe.get("format"), "status": probe.get("status")})
        if probe.get("ok"):
            chosen_name, chosen_url = name, str(candidate)
            break
    if not chosen_url:
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            "JOOX 所有播放链接均不可用（可能已过期或地区受限）",
            retryable=True,
            hint="稍后重试或换 kuwo。",
            details={"attempts": attempts},
        )
    fmt = probe.get("format") or detect_format(b"", "", chosen_url)
    label = _quality_label(fmt, 0) or "UNKNOWN"
    digits = re.search(r"(\d{3})", chosen_name)
    if digits and fmt not in LOSSLESS_FORMATS:
        label = f"{digits.group(1)}K"
    elif chosen_name and fmt not in LOSSLESS_FORMATS:
        label = chosen_name
    stream = {
        "url": chosen_url,
        "host": urllib.parse.urlsplit(chosen_url).netloc,
        "format": fmt,
        "bitrate_kbps": int(digits.group(1)) if digits and fmt not in LOSSLESS_FORMATS else None,
        "declared_quality": label,
        "quality_verified": False,
        "expires_hint": "JOOX 直链带 vkey 签名，通常数分钟内失效，解析后应立即下载。",
        "quality_name": chosen_name,
        "attempts": attempts,
    }
    lyrics = payload.get("歌词内容") if with_lyrics else None
    if lyrics is not None and not isinstance(lyrics, str):
        lyrics = str(lyrics)
    meta = {
        "match": _match_meta(track, payload.get("歌曲名称")),
        "resolved_title": payload.get("歌曲名称"),
        "resolved_artist": payload.get("歌手"),
        "resolved_album": payload.get("专辑"),
        "duration_sec": parse_duration(payload.get("时长")) or track.get("duration_sec"),
    }
    return stream, lyrics or None, meta


def _pick_qq_url(payload: Dict[str, Any], quality: str) -> Tuple[str, str, Optional[int], str]:
    if quality in {"best", "lossless"}:
        order = [
            ("song_play_url_sq", "SQ", "kbps_sq"),
            ("song_play_url_pq", "PQ", "kbps_pq"),
            ("song_play_url_accom", "ACCOM", "kbps_accom"),
            ("song_play_url_hq", "HQ", "kbps_hq"),
            ("song_play_url_standard", "STD", "kbps_standard"),
            ("song_play_url_fq", "LOW", "kbps_fq"),
            ("song_play_url", "UNKNOWN", None),
        ]
    elif quality == "320":
        order = [
            ("song_play_url_hq", "HQ", "kbps_hq"),
            ("song_play_url_accom", "ACCOM", "kbps_accom"),
            ("song_play_url_standard", "STD", "kbps_standard"),
            ("song_play_url_sq", "SQ", "kbps_sq"),
            ("song_play_url", "UNKNOWN", None),
        ]
    else:
        order = [
            ("song_play_url_fq", "LOW", "kbps_fq"),
            ("song_play_url_standard", "STD", "kbps_standard"),
            ("song_play_url", "UNKNOWN", None),
        ]
    for key, label, kbps_key in order:
        value = payload.get(key)
        if not value:
            continue
        bitrate: Optional[int] = None
        if kbps_key and payload.get(kbps_key):
            try:
                bitrate = int(float(payload[kbps_key]))
            except (TypeError, ValueError):
                bitrate = None
        return str(value), label, bitrate, key
    return "", "", None, ""


def resolve_qq(
    track: Dict[str, Any], quality: str, http: HttpClient, with_lyrics: bool
) -> Tuple[Dict[str, Any], Optional[str], Dict[str, Any]]:
    keyword, index = _require_locator(track)
    mid = track.get("track_id")
    if not mid:
        raise SkillError("E_USAGE", "qq 曲目缺少 song_mid")
    url = (
        "https://tang.api.s01s.cn/music_open_api.php?msg="
        f"{urllib.parse.quote(keyword)}&type=json&mid={urllib.parse.quote(str(mid))}"
    )
    resp = http.request(url, timeout=min(http.timeout, 6), retries=0)
    payload = resp.json()
    if not isinstance(payload, dict) or not payload.get("song_mid"):
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            "QQ 音乐解析失败（接口未返回有效 song_mid）",
            retryable=True,
            details={"keyword": keyword, "index": index, "mid": str(mid)},
        )
    stream_url, label, bitrate, _ = _pick_qq_url(payload, quality)
    if not stream_url:
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            "QQ 音乐未返回可播放地址（可能是 VIP/版权限制）",
            hint="换 kuwo/joox。",
        )
    fmt = detect_format(b"", "", stream_url)
    stream = {
        "url": stream_url,
        "host": urllib.parse.urlsplit(stream_url).netloc,
        "format": fmt,
        "bitrate_kbps": bitrate,
        "declared_quality": label,
        "quality_verified": False,
        "expires_hint": "QQ 直链带时效签名，解析后应立即使用。",
    }
    lyrics = payload.get("song_lyric") or payload.get("lyric") if with_lyrics else None
    meta = {
        "match": _match_meta(track, payload.get("song_title") or payload.get("song_name")),
        "resolved_title": payload.get("song_title") or payload.get("song_name"),
        "resolved_artist": payload.get("singer_name"),
        "resolved_album": payload.get("album_name") or payload.get("album_title"),
        "page_url": payload.get("song_h5_url"),
    }
    return stream, lyrics if isinstance(lyrics, str) else None, meta


RESOLVERS = {
    "netease": resolve_netease,
    "qq": resolve_qq,
    "kuwo": resolve_kuwo,
    "joox": resolve_joox,
}


def resolve_track(
    track: Dict[str, Any],
    quality: str,
    http: HttpClient,
    *,
    with_lyrics: bool = True,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    source = track.get("source")
    if source not in RESOLVERS:
        raise SkillError("E_UNSUPPORTED", f"不支持的源：{source}")
    if quality not in QUALITY_CHOICES:
        raise SkillError("E_USAGE", f"不支持的音质：{quality}")
    # joox resolver 需要 token；挂在 client 上避免层层传参
    if cfg:
        setattr(http, "cfg_token", str(cfg["joox_token"]))
    stream, lyrics, meta = RESOLVERS[source](track, quality, http, with_lyrics)

    resolved = dict(track)
    for key in ("resolved_title", "resolved_artist", "resolved_album"):
        value = meta.get(key)
        if value:
            resolved[key.replace("resolved_", "")] = value
    if meta.get("duration_sec"):
        resolved["duration_sec"] = int(meta["duration_sec"])
    if meta.get("page_url"):
        resolved["extra"] = {**(resolved.get("extra") or {}), "page_url": meta["page_url"]}
    resolved["playable"] = "yes"
    resolved["quality_hint"] = stream.get("format")
    resolved["quality_label"] = stream.get("declared_quality")

    return {
        "track": resolved,
        "stream": stream,
        "lyrics": {"format": "lrc", "text": lyrics, "source": source} if lyrics else None,
        "match": meta.get("match"),
    }


# ---------------------------------------------------------------------------
# 下载
# ---------------------------------------------------------------------------


INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_filename(value: str, max_length: int = 120) -> str:
    text = INVALID_FILENAME.sub("_", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip().rstrip(". ")
    if not text:
        text = "untitled"
    if text.upper() in WINDOWS_RESERVED:
        text = "_" + text
    return text[:max_length].rstrip(". ")


def build_basename(template: Optional[str], track: Dict[str, Any], stream: Dict[str, Any], ext: str) -> str:
    ctx = {
        "artist": track.get("artist") or "未知艺术家",
        "title": track.get("title") or "未命名",
        "album": track.get("album") or "",
        "source": track.get("source") or "",
        "source_label": track.get("source_label") or "",
        "quality": stream.get("declared_quality") or "",
        "format": stream.get("format") or ext,
        "ext": ext,
        "track_id": track.get("track_id") or "",
        "uid": track.get("uid") or "",
    }
    if template:
        try:
            base = template.format(**ctx)
        except KeyError as exc:
            raise SkillError(
                "E_USAGE",
                f"文件名模板含未知占位符：{exc}",
                hint="可用占位符：" + ", ".join("{" + k + "}" for k in ctx),
            ) from exc
    else:
        base = f"{ctx['artist']} - {ctx['title']}"
    return safe_filename(base)


def unique_path(directory: str, base: str, ext: str, overwrite: bool) -> str:
    candidate = os.path.join(directory, f"{base}.{ext}")
    if overwrite or not os.path.exists(candidate):
        return candidate
    for idx in range(2, 1000):
        candidate = os.path.join(directory, f"{base} ({idx}).{ext}")
        if not os.path.exists(candidate):
            return candidate
    raise SkillError("E_DOWNLOAD_FAILED", "同名文件过多，无法生成唯一文件名")


def ffprobe_info(path: str, cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    exe = cfg.get("ffprobe") or shutil.which("ffprobe")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [
                str(exe), "-v", "error",
                "-show_entries", "format=format_name,duration,bit_rate",
                "-of", "json", path,
            ],
            capture_output=True,
            timeout=25,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    fmt = data.get("format") or {}
    try:
        duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        bitrate = int(float(fmt.get("bit_rate") or 0))
    except (TypeError, ValueError):
        bitrate = 0
    return {
        "format_name": fmt.get("format_name") or "",
        "duration_sec": round(duration, 2) if duration else None,
        "bit_rate_kbps": round(bitrate / 1000) if bitrate else None,
    }


def inspect_download(
    path: str,
    stream: Dict[str, Any],
    track: Dict[str, Any],
    cfg: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    warnings: List[Dict[str, Any]] = []
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        head = fh.read(64)
    fmt = detect_format(head, "", stream.get("url") or "")
    if fmt is None:
        raise SkillError(
            "E_VERIFY_FAILED",
            "下载内容不是可识别的音频（可能是 HTML/JSON 错误页或签名已过期）",
            hint="重新解析获取新直链；若持续失败，换一个源。",
            details={"bytes": size, "magic": head[:8].hex()},
        )
    ff = ffprobe_info(path, cfg)
    declared = str(stream.get("declared_quality") or "")
    verified_label = declared
    quality_verified = False
    if ff:
        actual_fmt = str(ff.get("format_name") or "")
        actual_kbps = ff.get("bit_rate_kbps")
        if declared == "LOSSLESS" and fmt not in LOSSLESS_FORMATS:
            add_warning(
                warnings, "QUALITY_MISMATCH",
                f"接口声明 LOSSLESS，实际容器为 {fmt}，已按实际格式记录。",
            )
            verified_label = f"{actual_kbps}K" if actual_kbps else "UNKNOWN"
        elif declared.endswith("K") and actual_kbps:
            try:
                declared_kbps = int(declared[:-1])
            except ValueError:
                declared_kbps = 0
            if declared_kbps and abs(actual_kbps - declared_kbps) > 48:
                add_warning(
                    warnings, "QUALITY_MISMATCH",
                    f"接口声明 {declared}，ffprobe 实测 {actual_kbps}K。",
                )
                verified_label = f"{actual_kbps}K"
        quality_verified = True
    else:
        add_warning(
            warnings, "FFPROBE_MISSING",
            "未找到 ffprobe，仅完成容器头校验，未验证实际码率/时长。",
        )

    meta_duration = int(track.get("duration_sec") or 0)
    actual_duration = (ff or {}).get("duration_sec")
    if meta_duration and actual_duration and abs(float(actual_duration) - meta_duration) > max(8, meta_duration * 0.1):
        add_warning(
            warnings, "DURATION_MISMATCH",
            f"元数据时长 {meta_duration}s，文件实测 {actual_duration}s，可能解析到了现场版/不同版本。",
        )

    return {
        "format": fmt,
        "bytes": size,
        "duration_sec": actual_duration,
        "bit_rate_kbps": (ff or {}).get("bit_rate_kbps"),
        "declared_quality": declared or None,
        "verified_quality": verified_label or None,
        "quality_verified": quality_verified,
        "ffprobe": ff,
    }, warnings


def download_resolved(
    resolved: Dict[str, Any],
    *,
    out_dir: str,
    name_template: Optional[str],
    overwrite: bool,
    with_lyrics: bool,
    cfg: Dict[str, Any],
    http: HttpClient,
) -> Dict[str, Any]:
    stream = resolved["stream"]
    track = resolved["track"]
    url = stream.get("url")
    if not url:
        raise SkillError("E_DOWNLOAD_FAILED", "解析结果没有可用直链")
    os.makedirs(out_dir, exist_ok=True)
    if not os.access(out_dir, os.W_OK):
        raise SkillError("E_CONFIG", f"输出目录不可写：{out_dir}")

    ext = str(stream.get("format") or "").lower() or "bin"
    ext = {"mpeg": "mp3", "x-flac": "flac"}.get(ext, ext)
    base = build_basename(name_template, track, stream, ext)
    final_path = unique_path(out_dir, base, ext, overwrite)
    part_path = final_path + f".part-{os.getpid()}"

    result = http.download(url, part_path, max_bytes=int(cfg["max_bytes"]))
    try:
        info, warnings = inspect_download(part_path, stream, track, cfg)
    except Exception:
        try:
            os.remove(part_path)
        except OSError:
            pass
        raise
    os.replace(part_path, final_path)

    sidecar = {
        "skill": SKILL_NAME,
        "version": VERSION,
        "downloaded_at": now_iso(),
        "source": track.get("source"),
        "uid": track.get("uid"),
        "track": {
            "title": track.get("title"),
            "artist": track.get("artist"),
            "album": track.get("album"),
            "duration_sec": track.get("duration_sec"),
            "track_id": track.get("track_id"),
        },
        "file": {
            "name": os.path.basename(final_path),
            "bytes": info["bytes"],
            "sha256": result["sha256"],
            "content_type": result.get("content_type"),
        },
        "quality": {
            "declared": info.get("declared_quality"),
            "verified": info.get("verified_quality"),
            "format": info.get("format"),
            "bit_rate_kbps": info.get("bit_rate_kbps"),
            "quality_verified": info.get("quality_verified"),
        },
        "stream": {
            "host": stream.get("host"),
            "resolved_at": now_iso(),
            "expires_hint": stream.get("expires_hint"),
        },
        "license": LICENSE_NOTE,
    }
    sidecar_path = final_path + ".musicsquare.json"
    with open(sidecar_path, "w", encoding="utf-8") as fh:
        json.dump(sidecar, fh, ensure_ascii=False, indent=2)

    lyrics_path = None
    lyrics = resolved.get("lyrics") or {}
    if with_lyrics and lyrics.get("text"):
        lyrics_path = os.path.splitext(final_path)[0] + ".lrc"
        with open(lyrics_path, "w", encoding="utf-8") as fh:
            fh.write(str(lyrics["text"]))
    elif with_lyrics:
        warnings.append(
            {
                "code": "LYRICS_UNAVAILABLE",
                "message": f"{SOURCE_LABELS.get(track.get('source'), track.get('source'))}未返回歌词，未生成 .lrc。",
            }
        )

    return {
        "file": os.path.abspath(final_path),
        "sidecar": os.path.abspath(sidecar_path),
        "lyrics_file": os.path.abspath(lyrics_path) if lyrics_path else None,
        "bytes": info["bytes"],
        "sha256": result["sha256"],
        "content_type": result.get("content_type"),
        "format": info["format"],
        "duration_sec": info.get("duration_sec"),
        "bit_rate_kbps": info.get("bit_rate_kbps"),
        "declared_quality": info.get("declared_quality"),
        "verified_quality": info.get("verified_quality"),
        "quality_verified": info.get("quality_verified"),
        "track": track,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 歌单
# ---------------------------------------------------------------------------


def serialize_track(track: Dict[str, Any]) -> Dict[str, Any]:
    keyword, index = _locator(track)
    source = track.get("source")
    out: Dict[str, Any] = {
        "uid": track.get("uid"),
        "source": source,
        "displayIndex": index,
        "keyword": keyword,
        "songid": track.get("track_id"),
        "title": track.get("title"),
        "artist": track.get("artist"),
        "album": track.get("album") or "",
        "cover": track.get("cover_url"),
        "quality": track.get("quality_hint"),
        "qualityLabel": track.get("quality_label"),
        "duration_sec": int(track.get("duration_sec") or 0) or None,
    }
    if source == "qq":
        out["songMid"] = track.get("track_id")
        out["qqId"] = track.get("track_id")
        out["qqSearchKey"] = keyword
        out["qqIndex"] = index
    if source == "joox":
        out["songMid"] = track.get("track_id")
        out["jooxIndex"] = index
        out["jooxSongId"] = (track.get("extra") or {}).get("joox_song_id")
    out = {k: v for k, v in out.items() if v not in (None, "")}
    out["detailsLoaded"] = False
    out["audioUrl"] = None
    out["lrc"] = None
    out["lrcUrl"] = None
    return out


def make_library(tracks: Sequence[Dict[str, Any]], name: str, favorite: bool = False) -> Dict[str, Any]:
    serialized = [serialize_track(t) for t in tracks]
    serialized = [t for t in serialized if t.get("uid")]
    if favorite:
        favorites, playlists = serialized, []
    else:
        favorites = []
        playlists = [
            {
                "id": f"pl-{int(time.time() * 1000)}-{os.urandom(2).hex()}",
                "name": name or "未命名歌单",
                "tracks": serialized,
            }
        ]
    return {"version": 1, "savedAt": now_iso(), "favorites": favorites, "playlists": playlists}


def read_json_file(path: str) -> Any:
    if not os.path.isfile(path):
        raise SkillError("E_USAGE", f"文件不存在：{path}")
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise SkillError("E_USAGE", f"JSON 读取失败：{path}: {exc}") from exc


def write_json_file(path: str, payload: Any) -> str:
    target = os.path.abspath(os.path.expanduser(path))
    parent = os.path.dirname(target)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise SkillError("E_USAGE", f"无法创建输出目录：{parent}: {exc}") from exc
    try:
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except OSError as exc:
        raise SkillError("E_DOWNLOAD_FAILED", f"写入失败：{target}: {exc}") from exc
    return target


# ---------------------------------------------------------------------------
# 命令行实现
# ---------------------------------------------------------------------------


def envelope(
    command: str,
    data: Any = None,
    *,
    error: Optional[SkillError] = None,
    warnings: Optional[List[Dict[str, Any]]] = None,
    started: Optional[float] = None,
) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "skill": SKILL_NAME,
        "version": VERSION,
        "site": SITE_URL,
        "generated_at": now_iso(),
        "elapsed_ms": int((time.monotonic() - started) * 1000) if started else None,
    }
    return {
        "ok": error is None,
        "command": command,
        "data": data,
        "error": error.to_dict() if error else None,
        "warnings": warnings or [],
        "meta": meta,
    }


def emit(env: Dict[str, Any], args: argparse.Namespace) -> None:
    if getattr(args, "json_out", None):
        try:
            write_json_file(args.json_out, env)
        except SkillError as exc:
            env.setdefault("warnings", []).append(
                {"code": "JSON_OUT_FAILED", "message": exc.message}
            )
            print(f"[musicsquare] 无法写入 --json-out：{exc.message}", file=sys.stderr)
    if getattr(args, "format", "json") == "table":
        print(render_human(env))
    else:
        indent = None if getattr(args, "compact", False) else 2
        print(json.dumps(env, ensure_ascii=False, indent=indent))


def render_human(env: Dict[str, Any]) -> str:
    command = env.get("command")
    data = env.get("data") or {}
    if not env.get("ok"):
        err = env.get("error") or {}
        lines = [f"❌ {err.get('code')}: {err.get('message')}"]
        if err.get("hint"):
            lines.append(f"   {err['hint']}")
        return "\n".join(lines)

    if command == "search":
        rows = []
        for idx, track in enumerate(data.get("results") or [], 1):
            rows.append(
                [
                    idx,
                    track.get("source_label"),
                    truncate(track.get("title"), 36),
                    truncate(track.get("artist"), 20),
                    format_duration(track.get("duration_sec")),
                    track.get("quality_label") or "-",
                    track.get("uid"),
                ]
            )
        header = f"关键词：{data.get('keyword')}  共 {data.get('count')} 条"
        source_line = "  ".join(
            f"{s.get('label')}:{s.get('status')}({s.get('count')})" for s in data.get("sources") or []
        )
        return "\n".join(
            [header, source_line, "", render_table(["#", "SOURCE", "TITLE", "ARTIST", "DUR", "QUALITY", "UID"], rows)]
        )

    if command == "doctor":
        rows = []
        for item in data.get("sources") or []:
            rows.append(
                [
                    item.get("label"),
                    item.get("status"),
                    "✓" if item.get("search_ok") else "✗",
                    "✓" if item.get("resolve_ok") else "✗",
                    "✓" if item.get("audio_ok") else "✗",
                    item.get("elapsed_ms"),
                    truncate(item.get("note"), 44),
                ]
            )
        env_info = data.get("environment") or {}
        return "\n".join(
            [
                f"整体：{data.get('overall')}    ffprobe：{env_info.get('ffprobe') or '未找到'}",
                "",
                render_table(["SOURCE", "STATUS", "SEARCH", "RESOLVE", "AUDIO", "MS", "NOTE"], rows),
            ]
        )

    if command == "sources":
        rows = [
            [i.get("label"), i.get("search"), i.get("stream"), i.get("lyrics"), truncate(i.get("note"), 50)]
            for i in data.get("sources") or []
        ]
        return render_table(["SOURCE", "SEARCH", "STREAM", "LYRICS", "NOTE"], rows)

    if command == "resolve":
        track = data.get("track") or {}
        stream = data.get("stream") or {}
        lines = [
            f"{track.get('title')} - {track.get('artist')}",
            f"来源：{track.get('source_label')}   音质：{stream.get('declared_quality')}   格式：{stream.get('format')}",
            f"直链主机：{stream.get('host')}   歌词：{'有' if data.get('lyrics') else '无'}",
        ]
        match = data.get("match") or {}
        if match.get("confidence") == "low":
            lines.append(f"⚠ 解析结果与搜索标题不一致：{match.get('resolved_title')}")
        for warning in env.get("warnings") or []:
            lines.append(f"⚠ {warning.get('message')}")
        return "\n".join(lines)

    if command == "download":
        if data.get("dry_run"):
            return f"DRY-RUN 将保存到：{data.get('planned_file')}"
        lines = [
            f"已保存：{data.get('file')}",
            f"大小：{data.get('bytes')} 字节   SHA256：{data.get('sha256')}",
            f"格式：{data.get('format')}   音质：{data.get('verified_quality') or data.get('declared_quality')}",
        ]
        for warning in data.get("warnings") or []:
            lines.append(f"⚠ {warning.get('message')}")
        return "\n".join(lines)

    if command == "lyrics":
        meta = data.get("lyrics") or {}
        if data.get("out"):
            return f"{meta.get('format', 'lrc').upper()} 歌词已写入：{data.get('out')}（{len(meta.get('text') or '')} 字符）"
        return str(meta.get("text") or "")

    if command == "playlist":
        if "urls_included" in data:
            mode = "含实时直链" if data.get("urls_included") else "仅元数据"
            return (
                f"M3U8 已写入：{data.get('out')}\n"
                f"曲目 {data.get('count')} 首，已解析 {data.get('resolved')} 首，{mode}"
            )
        if "favorites" in data:
            return (
                f"导入完成：收藏 {len(data.get('favorites') or [])} 首，"
                f"歌单 {len(data.get('playlists') or [])} 个，合计 {data.get('count')} 首"
                + (f"\n归一化输出：{data.get('out')}" if data.get("out") else "")
            )
        if data.get("out"):
            kind = "收藏" if data.get("favorite") else "歌单"
            return f"已写入{kind}：{data.get('out')}（{data.get('count')} 首，站点兼容 JSON）"
        return f"完成：{json.dumps(data, ensure_ascii=False)}"

    return json.dumps(data, ensure_ascii=False, indent=2)


def cmd_search(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    sources = parse_sources(args.source, DEFAULT_SEARCH_SOURCES)
    if not args.source and not str(cfg.get("joox_token") or "").strip():
        sources = [s for s in sources if s != "joox"]
    tracks, reports, warnings = run_search(args.keyword, sources, args.limit, http, cfg)
    if not tracks:
        config_errors = [
            r for r in reports
            if (r.get("error") or {}).get("code") == "E_CONFIG"
        ]
        if config_errors:
            err = config_errors[0]["error"]
            raise SkillError(
                "E_CONFIG",
                err.get("message") or "音乐源配置缺失",
                hint=err.get("hint"),
                details={"sources": reports},
            )
        raise SkillError(
            "E_SOURCE_UNAVAILABLE",
            "所有已选音乐源均未返回结果",
            retryable=True,
            hint="运行 doctor 查看源状态；或换关键词/换源。",
            details={"sources": reports},
        )
    ordered = interleave_tracks(tracks)
    removed = 0
    if args.dedupe:
        ordered, removed = dedupe_tracks(ordered)
        if removed:
            add_warning(warnings, "DEDUPED", f"按标题+歌手去重移除 {removed} 条。")
    data = {
        "keyword": args.keyword.strip(),
        "count": len(ordered),
        "results": ordered,
        "sources": reports,
        "deduped": removed,
    }
    return envelope("search", data, warnings=warnings, started=started)


def _track_from_args(args: argparse.Namespace, http: HttpClient, cfg: Dict[str, Any]) -> Dict[str, Any]:
    if getattr(args, "from_file", None):
        tracks = load_tracks_file(args.from_file)
        if getattr(args, "uid", None):
            found = find_track(tracks, args.uid)
            if not found:
                raise SkillError("E_NOT_FOUND", f"文件中找不到 uid：{args.uid}")
            track = found
        elif getattr(args, "index", None) and getattr(args, "source", None):
            wanted = set(parse_sources(args.source, SOURCE_ORDER))
            candidates = [t for t in tracks if t.get("source") in wanted]
            if not (1 <= args.index <= len(candidates)):
                raise SkillError("E_NOT_FOUND", f"{args.source} 第 {args.index} 条不存在")
            track = candidates[args.index - 1]
        else:
            track = tracks[0]
        track = dict(track)
        if getattr(args, "keyword", None):
            track["locator"] = {
                "keyword": args.keyword,
                "index": args.index or (track.get("locator") or {}).get("index") or 1,
            }
        return track

    source = args.source
    if not source and getattr(args, "uid", None):
        parsed = parse_uid(args.uid)
        if not parsed:
            raise SkillError("E_USAGE", f"无法从 uid 推断来源：{args.uid}")
        source, track_id = parsed
        source = source
    elif getattr(args, "uid", None):
        parsed = parse_uid(args.uid)
        track_id = parsed[1] if parsed else args.uid
    else:
        track_id = getattr(args, "id", None)

    if not source:
        raise SkillError("E_USAGE", "需要 --source（或提供可推断来源的 --uid）")
    if "," in str(source):
        raise SkillError("E_USAGE", "resolve/download 的 --source 只能指定单个音乐源")
    if source not in SOURCE_ORDER:
        raise SkillError("E_USAGE", f"未知音乐源：{source}")

    keyword = getattr(args, "keyword_opt", None) or getattr(args, "keyword", "") or ""
    index = getattr(args, "index", None) or 1
    if not track_id:
        # kuwo/joox 的解析只依赖 keyword+index；允许无 id 的轻量查询（lyrics/resolve）
        if source in {"kuwo", "joox"} and keyword:
            track_id = ""
        else:
            raise SkillError("E_USAGE", "需要 --id 或 --uid")

    return make_track(
        source,
        track_id,
        "",
        "",
        keyword=keyword,
        index=index,
        lyrics_available=None,
    )


def cmd_resolve(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    track = _track_from_args(args, http, cfg)
    if not track.get("title") and not getattr(args, "from_file", None):
        # 允许纯 id 解析，但标题未知时 match 无意义
        track["title"] = ""
    resolved = resolve_track(
        track,
        args.quality,
        http,
        with_lyrics=not args.no_lyrics,
        cfg=cfg,
    )
    if args.strict_match and (resolved.get("match") or {}).get("confidence") == "low":
        raise SkillError(
            "E_TRACK_UNAVAILABLE",
            "解析结果与搜索标题不匹配（strict-match）",
            hint="检查 keyword/index；或去掉 --strict-match 接受该结果。",
            details={"match": resolved.get("match")},
        )
    warnings: List[Dict[str, Any]] = []
    quality_warning = _quality_fallback_warning(args.quality, resolved.get("stream") or {})
    if quality_warning:
        warnings.append(quality_warning)
    if (resolved.get("match") or {}).get("confidence") == "low":
        add_warning(
            warnings, "RESOLUTION_MISMATCH",
            f"解析结果标题为「{(resolved.get('match') or {}).get('resolved_title')}」，与搜索标题不一致。",
        )
    return envelope("resolve", resolved, warnings=warnings, started=started)


def _download_targets(
    args: argparse.Namespace, http: HttpClient, cfg: Dict[str, Any]
) -> List[Dict[str, Any]]:
    query = (getattr(args, "keyword_opt", None) or args.keyword or "").strip()
    if getattr(args, "from_file", None):
        tracks = load_tracks_file(args.from_file)
        if getattr(args, "uid", None):
            found = find_track(tracks, args.uid)
            if not found:
                raise SkillError("E_NOT_FOUND", f"文件中找不到 uid：{args.uid}")
            tracks = [found]
        if getattr(args, "source", None):
            wanted = set(parse_sources(args.source, SOURCE_ORDER))
            tracks = [t for t in tracks if t.get("source") in wanted]
        if query:
            for track in tracks:
                track["locator"] = {
                    "keyword": query,
                    "index": args.index or (track.get("locator") or {}).get("index") or 1,
                }
        if not getattr(args, "uid", None):
            tracks = tracks[max(0, args.pick - 1):]
        return tracks

    if getattr(args, "uid", None):
        track = _track_from_args(args, http, cfg)
        return [track]

    if getattr(args, "source", None) and getattr(args, "id", None):
        track = _track_from_args(args, http, cfg)
        return [track]

    keyword = query
    if not keyword:
        raise SkillError("E_USAGE", "download 需要关键词，或使用 --uid / --from")
    sources = parse_sources(args.source, DEFAULT_DOWNLOAD_SOURCES)
    if not args.source and not str(cfg.get("joox_token") or "").strip():
        sources = [s for s in sources if s != "joox"]
    tracks, reports, warnings = run_search(keyword, sources, args.limit, http, cfg)
    if not tracks:
        config_errors = [
            r for r in reports
            if (r.get("error") or {}).get("code") == "E_CONFIG"
        ]
        if config_errors:
            err = config_errors[0]["error"]
            raise SkillError(
                "E_CONFIG",
                err.get("message") or "音乐源配置缺失",
                hint=err.get("hint"),
                details={"sources": reports},
            )
        raise SkillError(
            "E_SOURCE_UNAVAILABLE",
            "没有搜到任何可下载曲目",
            retryable=True,
            details={"sources": reports},
        )
    ordered = interleave_tracks(tracks)
    if args.source:
        ordered = [t for t in ordered if t.get("source") in sources]
    start = max(0, args.pick - 1)
    return ordered[start:]


def cmd_download(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    targets = _download_targets(args, http, cfg)
    if not targets:
        raise SkillError("E_NOT_FOUND", "没有符合条件的曲目")
    out_dir = args.out_dir or cfg.get("out_dir") or os.path.join(os.getcwd(), "musicsquare-downloads")
    out_dir = os.path.abspath(os.path.expanduser(str(out_dir)))

    attempts: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    last_error: Optional[SkillError] = None

    for track in targets:
        label = f"{track.get('title') or track.get('uid')} - {track.get('artist') or ''}".strip(" -")
        try:
            resolved = resolve_track(
                track,
                args.quality,
                http,
                with_lyrics=args.with_lyrics,
                cfg=cfg,
            )
            if args.strict_match and (resolved.get("match") or {}).get("confidence") == "low":
                raise SkillError(
                    "E_TRACK_UNAVAILABLE",
                    f"《{label}》解析结果与标题不匹配（strict-match）",
                    details={"match": resolved.get("match")},
                )
            quality_warning = _quality_fallback_warning(args.quality, resolved.get("stream") or {})
            if quality_warning:
                warnings.append(quality_warning)
            if (resolved.get("match") or {}).get("confidence") == "low":
                add_warning(
                    warnings, "RESOLUTION_MISMATCH",
                    f"《{label}》解析到「{(resolved.get('match') or {}).get('resolved_title')}」。",
                )
            if args.dry_run:
                stream = resolved["stream"]
                ext = str(stream.get("format") or "bin")
                base = build_basename(args.name, resolved["track"], stream, ext)
                planned = unique_path(out_dir, base, ext, args.overwrite)
                return envelope(
                    "download",
                    {
                        "dry_run": True,
                        "planned_file": os.path.abspath(planned),
                        "track": resolved["track"],
                        "stream": {k: v for k, v in stream.items() if k != "url"},
                        "attempts": attempts,
                    },
                    warnings=warnings,
                    started=started,
                )
            result = download_resolved(
                resolved,
                out_dir=out_dir,
                name_template=args.name,
                overwrite=args.overwrite,
                with_lyrics=args.with_lyrics,
                cfg=cfg,
                http=http,
            )
            result["attempts"] = attempts
            result["warnings"] = warnings + (result.get("warnings") or [])
            return envelope("download", result, warnings=result["warnings"], started=started)
        except SkillError as exc:
            last_error = exc
            attempts.append(
                {
                    "uid": track.get("uid"),
                    "title": track.get("title"),
                    "source": track.get("source"),
                    "error": exc.to_dict(),
                }
            )
            if args.no_fallback or exc.code in {"E_USAGE", "E_CONFIG", "E_UNSUPPORTED"}:
                break
            continue

    if last_error is None:
        last_error = SkillError("E_NOT_FOUND", "没有可尝试的曲目")
    last_error.details = {**(last_error.details or {}), "attempts": attempts}
    raise last_error


def _lyrics_target(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    track = _track_from_args(args, http, cfg)
    lyrics = fetch_lyrics_only(track, http, cfg)
    text = lyrics_to_text(lyrics["text"], args.lyric_format)
    if not text.strip():
        raise SkillError("E_LYRICS_UNAVAILABLE", "歌词内容为空或无法解析")
    out_path = None
    if args.out:
        parent = os.path.dirname(os.path.abspath(args.out))
        if parent and not os.path.isdir(parent):
            raise SkillError("E_USAGE", f"输出目录不存在：{parent}")
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        out_path = os.path.abspath(args.out)
    return {
        "track": track,
        "lyrics": {
            "format": args.lyric_format,
            "text": text,
            "line_count": len(parse_lrc(lyrics["text"])) if args.lyric_format != "txt" else len(text.splitlines()),
            "source": lyrics.get("source"),
        },
        "out": out_path,
    }


def cmd_lyrics(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    data = _lyrics_target(args, cfg, http)
    return envelope("lyrics", data, started=started)


def cmd_playlist_export(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    tracks = load_tracks_file(args.from_file)
    library = make_library(tracks, args.name, favorite=args.favorite)
    path = write_json_file(args.out, library)
    data = {
        "out": path,
        "name": args.name,
        "favorite": bool(args.favorite),
        "count": len(tracks),
        "version": 1,
        "site_compatible": True,
    }
    return envelope("playlist", data, started=started)


def cmd_playlist_import(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    payload = read_json_file(args.input_file)
    if not isinstance(payload, dict):
        raise SkillError("E_USAGE", "歌单文件必须是 JSON 对象（站点导出格式）")
    warnings: List[Dict[str, Any]] = []
    favorites = tracks_from_payload({"favorites": payload.get("favorites") or []})
    raw_favorites = payload.get("favorites") or []
    skipped = max(0, len(raw_favorites) - len(favorites))
    playlists: List[Dict[str, Any]] = []
    for raw_pl in payload.get("playlists") or []:
        if not isinstance(raw_pl, dict):
            skipped += 1
            continue
        tracks = tracks_from_payload(raw_pl)
        raw_tracks = raw_pl.get("tracks") or []
        skipped += max(0, len(raw_tracks) - len(tracks))
        playlists.append(
            {
                "id": raw_pl.get("id") or f"pl-{len(playlists) + 1}",
                "name": raw_pl.get("name") or "未命名歌单",
                "tracks": tracks,
            }
        )
    total = len(favorites) + sum(len(p["tracks"]) for p in playlists)
    if total == 0:
        raise SkillError(
            "E_NOT_FOUND",
            "文件中没有可导入的曲目（需要站点导出的 favorites/playlists 结构）",
        )
    if skipped:
        add_warning(warnings, "TRACKS_SKIPPED", f"跳过 {skipped} 条无法识别的曲目。")
    data: Dict[str, Any] = {
        "favorites": favorites,
        "playlists": playlists,
        "count": total,
        "warning_count": skipped,
    }
    if args.out:
        data["out"] = write_json_file(args.out, {"version": 1, "importedAt": now_iso(), **data})
    return envelope("playlist", data, warnings=warnings, started=started)


def cmd_playlist_m3u(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    payload = read_json_file(args.input_file)
    tracks = tracks_from_payload(payload)
    if not tracks:
        raise SkillError("E_NOT_FOUND", "输入文件中没有可识别的曲目")
    lines = ["#EXTM3U"]
    warnings: List[Dict[str, Any]] = []
    resolved_count = 0
    for idx, track in enumerate(tracks, 1):
        duration = int(track.get("duration_sec") or -1)
        label = f"{track.get('artist') or '未知'} - {track.get('title') or '未命名'}"
        lines.append(f"#EXTINF:{duration},{label}")
        if args.resolve:
            try:
                result = resolve_track(track, args.quality, http, with_lyrics=False, cfg=cfg)
                lines.append(result["stream"]["url"])
                resolved_count += 1
            except SkillError as exc:
                add_warning(warnings, "RESOLVE_FAILED", f"第 {idx} 首解析失败：{exc.message}", source=track.get("source"))
                lines.append(f"# UNRESOLVED {track.get('uid')}")
        else:
            lines.append(f"# UID:{track.get('uid')} (use --resolve to write playable URLs)")
    path = args.out
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        raise SkillError("E_USAGE", f"输出目录不存在：{parent}")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    data = {
        "out": os.path.abspath(path),
        "count": len(tracks),
        "resolved": resolved_count,
        "urls_included": bool(args.resolve),
        "expires_hint": "M3U 中的直链会过期，建议播放前重新生成。" if args.resolve else None,
    }
    return envelope("playlist", data, warnings=warnings, started=started)


def cmd_doctor(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    sources = parse_sources(args.source, SOURCE_ORDER)
    keyword = args.keyword or "林俊杰"
    items: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    for source in sources:
        source_started = time.monotonic()
        search_ok = False
        resolve_ok = False
        audio_ok = False
        note = ""
        count = 0
        error: Optional[SkillError] = None
        tracks: List[Dict[str, Any]] = []
        try:
            if source == "joox":
                tracks, meta = search_joox(keyword, 3, http, str(cfg["joox_token"]))
            else:
                tracks, meta = SEARCHERS[source](keyword, 3, http)
            count = len(tracks)
            search_ok = count > 0
            if not count:
                note = meta.get("note") or "搜索无结果"
        except SkillError as exc:
            error = exc
            note = exc.message

        if search_ok and not args.quick:
            for track in tracks[:3]:
                try:
                    result = resolve_track(track, "best", http, with_lyrics=False, cfg=cfg)
                    probe = probe_audio(result["stream"]["url"], http)
                    resolve_ok = True
                    audio_ok = bool(probe.get("ok"))
                    if audio_ok:
                        note = f"{track.get('title')} / {result['stream'].get('declared_quality')}"
                        break
                    note = f"解析成功但试听失败（HTTP {probe.get('status')}）"
                except SkillError as exc:
                    note = exc.message
                    continue
        elif search_ok and args.quick:
            note = "quick：仅验证搜索"

        if args.quick:
            status = "ok" if search_ok else "down"
        elif audio_ok:
            status = "ok"
        elif search_ok:
            status = "degraded"
        else:
            status = "down"
        if error:
            add_warning(
                warnings,
                "SOURCE_UNAVAILABLE",
                f"{SOURCE_LABELS.get(source, source)}：{error.message}",
                source=source,
            )
        items.append(
            {
                "source": source,
                "label": SOURCE_LABELS.get(source, source),
                "status": status,
                "search_ok": search_ok,
                "resolve_ok": resolve_ok,
                "audio_ok": audio_ok,
                "count": count,
                "elapsed_ms": int((time.monotonic() - source_started) * 1000),
                "note": note,
                "error": error.to_dict() if error else None,
            }
        )

    ok_count = sum(1 for item in items if item["status"] == "ok")
    if args.quick:
        search_ok_count = sum(1 for item in items if item["search_ok"])
        if search_ok_count and search_ok_count == len(items):
            overall = "healthy"
        elif search_ok_count:
            overall = "degraded"
        else:
            overall = "down"
    elif ok_count and ok_count == len(items):
        overall = "healthy"
    elif ok_count:
        overall = "degraded"
    else:
        overall = "down"

    ffprobe = cfg.get("ffprobe") or shutil.which("ffprobe")
    out_dir = cfg.get("out_dir") or os.path.join(os.getcwd(), "musicsquare-downloads")
    out_dir_abs = os.path.abspath(os.path.expanduser(str(out_dir)))
    try:
        writable = os.access(out_dir_abs, os.W_OK) if os.path.isdir(out_dir_abs) else os.access(
            os.path.dirname(out_dir_abs) or ".", os.W_OK
        )
    except OSError:
        writable = False

    data = {
        "overall": overall,
        "mode": "quick" if args.quick else "full",
        "keyword": keyword,
        "sources": items,
        "environment": {
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "ffprobe": ffprobe or None,
            "ffprobe_version": _ffprobe_version(ffprobe) if ffprobe else None,
            "out_dir": out_dir_abs,
            "out_dir_writable": writable,
            "joox_token_source": (
                "env" if os.environ.get("MUSICSQUARE_JOOX_TOKEN")
                else "config" if str(cfg.get("joox_token") or "").strip()
                else "none"
            ),
        },
    }
    return envelope("doctor", data, warnings=warnings, started=started)


def _ffprobe_version(exe: str) -> Optional[str]:
    try:
        proc = subprocess.run(
            [str(exe), "-version"], capture_output=True, timeout=10, check=False
        )
        first = proc.stdout.decode("utf-8", errors="replace").splitlines()
        return first[0][:80] if first else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def cmd_sources(args: argparse.Namespace, cfg: Dict[str, Any], http: HttpClient) -> Dict[str, Any]:
    started = time.monotonic()
    data = {
        "sources": [
            {
                "source": "netease",
                "label": "网易云",
                "search": "yes",
                "stream": "conditional",
                "lyrics": "yes",
                "note": "搜索优先站点同款 qijieya，空结果时回退官方 web 搜索；大量歌曲受 VIP/版权限制返回空直链。",
            },
            {
                "source": "qq",
                "label": "QQ音乐",
                "search": "conditional",
                "stream": "conditional",
                "lyrics": "yes",
                "note": "依赖 tang.api.s01s.cn；本机实测 TLS 握手失败，默认不作为下载源。",
            },
            {
                "source": "kuwo",
                "label": "酷我",
                "search": "yes",
                "stream": "yes",
                "lyrics": "no",
                "note": "站点的主力可用源；详情接口按 keyword+序号重新搜索，序号必须与搜索结果一致。",
            },
            {
                "source": "joox",
                "label": "JOOX",
                "search": "yes",
                "stream": "yes",
                "lyrics": "yes",
                "note": "依赖站点内置 token；直链为短时效 vkey，解析后应立即下载。",
            },
        ],
        "default_search_sources": DEFAULT_SEARCH_SOURCES,
        "default_download_sources": DEFAULT_DOWNLOAD_SOURCES,
        "max_per_source": MAX_PER_SOURCE,
    }
    return envelope("sources", data, started=started)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--format", choices=["json", "table"], default="json", help="输出格式（默认 json）")
    parser.add_argument("--compact", action="store_true", help="JSON 单行输出")
    parser.add_argument("--verbose", action="store_true", help="把调试信息打到 stderr")
    parser.add_argument("--timeout", type=float, default=None, help="单请求超时秒数（覆盖配置）")
    parser.add_argument("--config", default=None, help="配置文件路径")
    parser.add_argument("--json-out", default=None, help="把完整 JSON envelope 另存到文件")


def add_track_locator(parser: argparse.ArgumentParser, *, positional_keyword: bool = False) -> None:
    if positional_keyword:
        parser.add_argument("keyword", nargs="?", help="搜索关键词（歌名/歌手）")
    else:
        parser.add_argument("--keyword", default="", help="搜索关键词（解析 kuwo/joox/qq 时必填）")
    parser.add_argument("--uid", default=None, help="曲目 uid（如 kuwo-MUSIC_93157）")
    parser.add_argument("--source", default=None, help="音乐源：netease,qq,kuwo,joox（可逗号分隔）")
    parser.add_argument("--id", dest="id", default=None, help="源内 track id")
    parser.add_argument("--index", type=int, default=None, help="源内搜索结果序号（1-based）")
    parser.add_argument("--from", dest="from_file", default=None, help="search --json-out 生成的结果文件")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="musicsquare",
        description="皮卡丘的音乐站能力封装：多源搜索、直链解析、下载、歌词、歌单转换。",
        epilog="所有命令输出 JSON envelope；退出码见 SKILL.md。",
    )
    parser.add_argument("--version", action="version", version=f"{SKILL_NAME} {VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("search", help="多源搜索歌曲")
    add_common(p)
    p.add_argument("keyword", help="歌名/歌手")
    p.add_argument("--source", default=None, help="源列表，默认 netease,kuwo,joox；all=全部")
    p.add_argument("--limit", type=int, default=10, help=f"每源条数 1-{MAX_PER_SOURCE}（默认 10）")
    p.add_argument("--dedupe", action="store_true", help="按标题+歌手去重")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("resolve", help="把搜索结果解析为可播放直链（含歌词）")
    add_common(p)
    add_track_locator(p)
    p.add_argument("--quality", choices=QUALITY_CHOICES, default="best", help="音质偏好（默认 best）")
    p.add_argument("--no-lyrics", action="store_true", help="不获取歌词")
    p.add_argument("--strict-match", action="store_true", help="标题不匹配时直接失败")
    p.set_defaults(func=cmd_resolve)

    p = sub.add_parser("download", help="搜索/解析/下载/校验一站式")
    add_common(p)
    add_track_locator(p, positional_keyword=True)
    p.add_argument("--keyword", dest="keyword_opt", default=None, help="精确模式下的搜索词（也可用位置参数）")
    p.add_argument("--pick", type=int, default=1, help="从聚合结果第 N 条开始尝试（默认 1）")
    p.add_argument("--limit", type=int, default=10, help=f"每源条数 1-{MAX_PER_SOURCE}")
    p.add_argument("--quality", choices=QUALITY_CHOICES, default="best")
    p.add_argument("--out-dir", default=None, help="输出目录（默认 ./musicsquare-downloads）")
    p.add_argument("--name", default=None, help="文件名模板，如 '{artist} - {title}'")
    p.add_argument("--overwrite", action="store_true", help="覆盖同名文件")
    p.add_argument("--dry-run", action="store_true", help="只解析并给出计划路径，不下载")
    p.add_argument("--with-lyrics", action="store_true", help="同时保存 .lrc")
    p.add_argument("--no-fallback", action="store_true", help="首条失败即停止，不尝试后续结果")
    p.add_argument("--strict-match", action="store_true", help="标题不匹配时跳过该条")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("lyrics", help="获取歌词并转换 lrc/srt/txt")
    add_common(p)
    add_track_locator(p)
    p.add_argument("--lyric-format", choices=["lrc", "srt", "txt"], default="lrc")
    p.add_argument("--out", default=None, help="写入文件（UTF-8）")
    p.set_defaults(func=cmd_lyrics)

    pl = sub.add_parser("playlist", help="站点兼容歌单导入/导出/M3U8")
    plsub = pl.add_subparsers(dest="playlist_command", required=True)

    p = plsub.add_parser("export", help="把搜索结果导出为站点兼容 JSON")
    add_common(p)
    p.add_argument("--from", dest="from_file", required=True, help="search 结果或 track list JSON")
    p.add_argument("--name", default="未命名歌单")
    p.add_argument("--out", required=True, help="输出 JSON 路径")
    p.add_argument("--favorite", action="store_true", help="导出为 favorites 而不是自建歌单")
    p.set_defaults(func=cmd_playlist_export)

    p = plsub.add_parser("import", help="读取站点导出 JSON 并归一化")
    add_common(p)
    p.add_argument("--in", dest="input_file", required=True, help="站点导出的 JSON")
    p.add_argument("--out", default=None, help="归一化结果输出路径")
    p.set_defaults(func=cmd_playlist_import)

    p = plsub.add_parser("m3u", help="转 M3U8（可选写入实时直链）")
    add_common(p)
    p.add_argument("--in", dest="input_file", required=True)
    p.add_argument("--out", required=True, help="输出 .m3u8 路径")
    p.add_argument("--resolve", action="store_true", help="解析并写入直链（会过期）")
    p.add_argument("--quality", choices=QUALITY_CHOICES, default="best")
    p.set_defaults(func=cmd_playlist_m3u)

    p = sub.add_parser("doctor", help="体检各源搜索/解析/试听与运行环境")
    add_common(p)
    p.add_argument("--quick", action="store_true", help="只测搜索，不做解析/试听")
    p.add_argument("--keyword", default="林俊杰", help="体检用关键词")
    p.add_argument("--source", default=None, help="只测指定源（默认全部）")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("sources", help="打印源能力矩阵（不联网）")
    add_common(p)
    p.set_defaults(func=cmd_sources)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    parser = build_parser()
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        cfg, cfg_source = load_config(args.config)
        if args.timeout is not None:
            if args.timeout <= 0:
                raise SkillError("E_USAGE", "--timeout 必须为正数")
            cfg["timeout"] = float(args.timeout)
        http = HttpClient(cfg)
        env = args.func(args, cfg, http)
        env["meta"]["config_source"] = cfg_source
        emit(env, args)
        return 0 if env.get("ok") else EXIT_CODES.get((env.get("error") or {}).get("code", ""), 1)
    except SkillError as exc:
        env = envelope(args.command, None, error=exc, started=started)
        emit(env, args)
        if args.verbose:
            print(f"[musicsquare] {exc.code}: {exc.message}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        env = envelope(args.command, None, error=SkillError("E_INTERNAL", "用户中断"), started=started)
        emit(env, args)
        return 130
    except Exception as exc:  # noqa: BLE001
        if args.verbose:
            import traceback

            traceback.print_exc()
        wrapped = SkillError(
            "E_INTERNAL",
            f"未预期异常：{type(exc).__name__}: {exc}",
            hint="加 --verbose 重跑以查看堆栈。",
        )
        env = envelope(args.command, None, error=wrapped, started=started)
        emit(env, args)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
