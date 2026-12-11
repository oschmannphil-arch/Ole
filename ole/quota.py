"""Merkt sich über Läufe hinweg, wie viele Gemini-Anfragen heute verbraucht sind und welches Modell
bis zum nächsten Reset gesperrt ist. So verschwendet ein Lauf keine Anfragen und Wartezeit an einem
Modell, dessen Tageskontingent schon weg ist. Google setzt die Gratis-Kontingente um Mitternacht
pazifischer Zeit zurück."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
SUCHE = "google-suche"  # eigener Eintrag: die Websuche kann ein eigenes Kontingent haben


def quota_day(now: datetime) -> str:
    return now.astimezone(PACIFIC).date().isoformat()


def next_reset(now: datetime) -> datetime:
    local = now.astimezone(PACIFIC)
    midnight = datetime.combine(local.date() + timedelta(days=1), time(0, 5), tzinfo=PACIFIC)
    return midnight.astimezone(timezone.utc)


def parse_quota_error(message: str) -> dict:
    """Liest aus einer 429-Meldung von Google, welches Kontingent betroffen ist."""
    quota_id = re.search(r"quotaId['\"]?:\s*['\"]([^'\"]+)", message)
    value = re.search(r"quotaValue['\"]?:\s*['\"]?(\d+)", message) or re.search(r"limit:\s*(\d+)", message)
    delay = re.search(r"retryDelay['\"]?:\s*['\"]?(\d+(?:\.\d+)?)s", message) or re.search(
        r"retry in (\d+(?:\.\d+)?)s", message)
    qid = quota_id.group(1) if quota_id else ""
    text = (qid + " " + message).lower()
    return {
        "quota_id": qid,
        "limit": int(value.group(1)) if value else None,
        "retry_seconds": float(delay.group(1)) if delay else None,
        "per_day": "perday" in text.replace("_", "").replace(" ", "") or "per day" in text,
        "search": any(w in text for w in ("search", "grounding")),
    }


class QuotaBook:
    def __init__(self, data: dict | None = None, now: datetime | None = None):
        data = dict(data or {})
        self.now = now or datetime.now(timezone.utc)
        today = quota_day(self.now)
        if data.get("tag") != today:  # neuer Kontingent-Tag: Zähler zurücksetzen
            data = {"tag": today, "anfragen": {}, "limits": data.get("limits", {}), "gesperrt": data.get("gesperrt", {}),
                    "nachholen": data.get("nachholen", {})}
        self.data = data
        self.data.setdefault("anfragen", {})
        self.data.setdefault("limits", {})
        self.data.setdefault("nachholen", {})
        self.data["gesperrt"] = {m: t for m, t in self.data.get("gesperrt", {}).items()
                                 if datetime.fromisoformat(t) > self.now}

    def blocked(self, name: str) -> bool:
        until = self.data["gesperrt"].get(name)
        return bool(until) and datetime.fromisoformat(until) > datetime.now(timezone.utc)

    def block(self, name: str, limit: int | None = None, hours: float | None = None) -> None:
        now = datetime.now(timezone.utc)
        until = now + timedelta(hours=hours) if hours else next_reset(now)
        self.data["gesperrt"][name] = until.isoformat(timespec="minutes")
        if limit is not None:
            self.data["limits"][name] = limit

    def count(self, name: str) -> None:
        self.data["anfragen"][name] = self.data["anfragen"].get(name, 0) + 1

    def used(self, name: str) -> int:
        return self.data["anfragen"].get(name, 0)

    def catch_up(self, task: str) -> bool:
        """Ist eine Aufgabe im letzten Zeitfenster gescheitert (z. B. Gemini überlastet)? Dann im nächsten
        stündlichen Lauf nachholen, statt bis zum nächsten Zeitfenster zu warten."""
        return bool(self.data["nachholen"].get(task))

    def set_catch_up(self, task: str, value: bool) -> None:
        self.data["nachholen"][task] = bool(value)

    def to_json(self) -> dict:
        return self.data
