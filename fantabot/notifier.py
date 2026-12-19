"""Invio dei messaggi: Telegram (Bot API) oppure console (replay / prove)."""
from __future__ import annotations

import logging
import time
from zoneinfo import ZoneInfo

from .clock import Clock
from .formatter import to_plain, when_it

log = logging.getLogger(__name__)


class NotifyError(Exception):
    pass


class TelegramNotifier:
    """Invio tramite https://api.telegram.org/bot<token>/sendMessage.

    Il bot non legge messaggi né comandi: serve solo che sia membro del gruppo.
    """

    def __init__(self, token: str, timeout: int = 20) -> None:
        from curl_cffi import requests as cffi_requests

        self._session = cffi_requests.Session()
        self._url = f"https://api.telegram.org/bot{token}/sendMessage"
        self._timeout = timeout

    def send(self, chat_id: int, text: str) -> None:
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        for attempt in range(3):
            try:
                resp = self._session.post(self._url, json=payload, timeout=self._timeout)
            except Exception as exc:
                # Il messaggio d'errore può contenere l'URL con il token: non lo propaghiamo.
                raise NotifyError(f"errore di rete verso Telegram ({type(exc).__name__})") from None
            try:
                data = resp.json()
            except ValueError:
                raise NotifyError(f"risposta Telegram non valida (HTTP {resp.status_code})") from None
            if data.get("ok"):
                return
            retry_after = (data.get("parameters") or {}).get("retry_after")
            if resp.status_code == 429 and retry_after and attempt < 2:
                log.warning("Telegram: troppe richieste, attendo %ss", retry_after)
                time.sleep(int(retry_after) + 1)
                continue
            raise NotifyError(f"Telegram HTTP {resp.status_code}: {data.get('description')}")


class ConsoleNotifier:
    """Stampa i messaggi a terminale, con l'ora (simulata) di invio."""

    def __init__(self, clock: Clock, tz: ZoneInfo, strip_html: bool = True) -> None:
        self._clock = clock
        self._tz = tz
        self._strip = strip_html
        self.sent: list[tuple[int, int, str]] = []

    def send(self, chat_id: int, text: str) -> None:
        now = self._clock.now()
        self.sent.append((now, chat_id, text))
        stamp = when_it(now, self._tz)
        body = to_plain(text) if self._strip else text
        print(f"──── [{stamp}] chat {chat_id} ────\n{body}\n", flush=True)
