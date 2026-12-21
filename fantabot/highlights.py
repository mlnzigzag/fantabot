"""Highlights su YouTube (YouTube Data API v3, chiave in YOUTUBE_API_KEY).

Per risparmiare quota non si usa la ricerca (search.list: 100 unità a chiamata) ma l'elenco degli
ultimi caricamenti dei canali ufficiali (playlistItems.list: 1 unità a canale), poi si cerca la
partita nei titoli. Quota gratuita: 10.000 unità al giorno; il bot ne usa poche centinaia.

  /channels?part=contentDetails&forHandle=@skysport   -> playlist "uploads" del canale (una volta sola)
  /playlistItems?part=snippet,contentDetails&playlistId=UU...  -> 50 video a pagina: titolo, data, videoId
  /videos?part=contentDetails&id=...                -> regionRestriction, solo per i video abbinati a una partita

Titoli tipici: "LAZIO-INTER 0-3 | EXTENDED HIGHLIGHTS | SERIE A 2025/26" (Lega Serie A),
"Milan-Atalanta 3-2: gol e highlights" (Sky Sport, circa 3 ore dopo il fischio finale).
La chiave viaggia nell'header X-Goog-Api-Key: non compare mai negli URL né nei log.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .models import Fixture

log = logging.getLogger(__name__)

API = "https://www.googleapis.com/youtube/v3"
# @seriea (Lega Serie A) resta fuori: i suoi highlights non sono visibili dall'Italia.
DEFAULT_CHANNELS = ("@skysport", "@daznit")
REGION = "IT"  # i video bloccati in questo Paese vengono scartati
_KEYWORDS = {"highlight", "highlights", "sintesi"}
_EXCLUDE = {"primavera", "femminile", "women", "u19", "u20", "under", "short", "shorts", "futuro"}
_NOISE = {"ac", "as", "ssc", "ss", "us", "fc", "cfc", "afc", "acf", "calcio", "hellas", "sc", "1907", "1909", "1913"}
_ALIASES = {"juventus": "(?:juventus|juve)"}
_SCORE = re.compile(r"(?<![\d/-])(\d)\s*[-–]\s*(\d)(?![\d/-])")
MAX_PAGES = 10  # 50 video a pagina


class HighlightsError(Exception):
    """YouTube non raggiungibile o risposta inattesa (il messaggio non contiene mai la chiave)."""


@dataclass
class Video:
    video_id: str
    title: str
    published: int  # epoch UTC
    channel: str

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " " + " ".join(re.split(r"[^a-z0-9]+", text)) + " "


def _team_regex(name: str) -> str:
    words = [w for w in _norm(name).split() if w not in _NOISE] or _norm(name).split()
    return " ".join(_ALIASES.get(w, re.escape(w)) for w in words)


def matches(fx: Fixture, video: Video) -> bool:
    """Il video sono gli highlights di questa partita?

    Pubblicato dopo il calcio d'inizio, casa subito prima della trasferta ("Inter-Torino", "Inter 3-3 Torino")
    e, se il titolo riporta un risultato, dev'essere quello giusto.
    """
    if video.published < fx.start_ts:
        return False
    title = _norm(video.title)
    words = set(title.split())
    if words & _EXCLUDE or not words & _KEYWORDS:
        return False
    if not re.search(rf" {_team_regex(fx.home)} (?:.{{0,11}} )?{_team_regex(fx.away)} ", title):
        return False
    scores = _SCORE.findall(video.title)
    return not scores or (str(fx.home_score), str(fx.away_score)) in scores


def find(fx: Fixture, videos: list[Video], channels: list[str]) -> Video | None:
    """Il primo video adatto, preferendo l'ordine dei canali in YOUTUBE_CHANNELS."""
    found = [v for v in videos if matches(fx, v)]
    if not found:
        return None
    order = {c: i for i, c in enumerate(channels)}
    return min(found, key=lambda v: (order.get(v.channel, 99), v.published))


def _ts(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


class YouTubeClient:
    def __init__(self, api_key: str, channels: tuple[str, ...] = DEFAULT_CHANNELS, timeout: int = 20,
                 cache: Any = None) -> None:
        from curl_cffi import requests as cffi_requests

        self._session = cffi_requests.Session()
        self._key = api_key
        self.channels = list(channels)
        self._timeout = timeout
        self._cache = cache  # DB (meta): playlist uploads già risolte, per non spendere quota a ogni avvio
        self._uploads: dict[str, str] = {}

    def _get(self, path: str, **params) -> dict:
        try:
            resp = self._session.get(f"{API}/{path}", params=params, headers={"X-Goog-Api-Key": self._key},
                                     timeout=self._timeout)
        except Exception as exc:
            raise HighlightsError(f"YouTube {path}: errore di rete ({type(exc).__name__})") from None
        try:
            data = resp.json()
        except ValueError:
            raise HighlightsError(f"YouTube {path}: risposta non valida (HTTP {resp.status_code})") from None
        if resp.status_code >= 400:
            reason = ((data.get("error") or {}).get("message") or "").replace(self._key, "***")
            raise HighlightsError(f"YouTube {path}: HTTP {resp.status_code} {reason}".strip())
        return data

    def uploads_playlist(self, handle: str) -> str | None:
        if handle.startswith("UC"):  # id del canale: la playlist dei caricamenti si ricava dall'id
            return "UU" + handle[2:]
        if handle in self._uploads:
            return self._uploads[handle]
        cached = self._cache.meta_get(f"yt_uploads:{handle}") if self._cache else None
        if cached:
            self._uploads[handle] = cached
            return cached
        items = self._get("channels", part="contentDetails", forHandle=handle).get("items") or []
        if not items:
            log.warning("YouTube: canale %s non trovato (controlla YOUTUBE_CHANNELS)", handle)
            return None
        playlist = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        self._uploads[handle] = playlist
        if self._cache:
            self._cache.meta_set(f"yt_uploads:{handle}", playlist)
        return playlist

    def channel_videos(self, handle: str, since: int | None = None) -> list[Video]:
        """Ultimi caricamenti del canale: una pagina, oppure tutte quelle necessarie per arrivare a since."""
        playlist = self.uploads_playlist(handle)
        if not playlist:
            return []
        out: list[Video] = []
        page: dict = {}
        for _ in range(MAX_PAGES):
            data = self._get("playlistItems", part="snippet,contentDetails", playlistId=playlist, maxResults=50, **page)
            for item in data.get("items") or []:
                sn, cd = item.get("snippet") or {}, item.get("contentDetails") or {}
                vid = cd.get("videoId") or (sn.get("resourceId") or {}).get("videoId")
                when = cd.get("videoPublishedAt") or sn.get("publishedAt")
                if vid and when and sn.get("title"):
                    out.append(Video(vid, sn["title"], _ts(when), handle))
            token = data.get("nextPageToken")
            if since is None or not token or not out or out[-1].published < since:
                break
            page = {"pageToken": token}
        return out

    def viewable(self, videos: list[Video]) -> list[Video]:
        """Solo i video visibili in Italia (regionRestriction) e ancora online. 1 unità ogni 50 video."""
        ok = set()
        for i in range(0, len(videos), 50):
            ids = ",".join(v.video_id for v in videos[i:i + 50])
            for item in self._get("videos", part="contentDetails", id=ids).get("items") or []:
                rule = (item.get("contentDetails") or {}).get("regionRestriction") or {}
                if REGION in rule.get("blocked", []) or ("allowed" in rule and REGION not in rule["allowed"]):
                    continue
                ok.add(item["id"])
        return [v for v in videos if v.video_id in ok]

    def recent_videos(self, since: int | None = None) -> list[Video]:
        """Ultimi caricamenti di tutti i canali. Un canale in errore non blocca gli altri."""
        videos, errors = [], []
        for handle in self.channels:
            try:
                videos.extend(self.channel_videos(handle, since))
            except HighlightsError as exc:
                errors.append(str(exc))
        if errors and not videos:
            raise HighlightsError(errors[0])
        for e in errors:
            log.warning("%s", e)
        return videos
