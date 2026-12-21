"""Datenablage als JSON-Dateien im Repo (GitHub Actions speichert sonst nichts zwischen Läufen)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

SEEN_DAYS = 45          # so lange merken wir uns bereits verarbeitete Meldungen
MAX_ASSESSMENTS = 5000  # ältere Bewertungen werden abgeschnitten


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.warnings: list[str] = []
        self.seen: dict[str, str] = self._load("seen.json", {})
        self.assessments: list[dict] = self._load("assessments.json", [])
        self.analyses: dict[str, dict] = self._load("analyses.json", {})
        self.companies: dict = self._load("firmen.json", {})  # Firmenregister (ole/registry.py)
        self.quota: dict = self._load("quota.json", {})  # KI-Kontingent: Anfragen heute, gesperrte Modelle
        # Gesammelte, noch nicht bewertete Meldungen: sie können vor dem nächsten Bewertungsfenster aus dem Feed fallen
        self.pending: list[dict] = self._load("pending.json", [])
        self.events: dict = self._load("ereignisse.json", {})  # SEC-Pflichtmeldungen je Firma (ole/events.py)
        self.agenda: dict = self._load("termine.json", {})     # Termin-Kalender (ole/agenda.py)
        self.quotes: dict = self._load("kurse.json", {})       # Tageskerzen mit Volumen (ole/quotes.py)
        self.kalender: dict = self._load("kalender.json", {})  # Ereigniskalender (ole/kalender.py)
        self.meldungen: dict = self._load("meldungen.json", {})   # wichtige Ereignisse, Tagesmail (ole/meldungen.py)
        self.treffer: dict = self._load("trefferquote.json", {})  # Kurs seit der ersten Bewertung (ole/trefferquote.py)

    def _load(self, name: str, default):
        path = self.dir / name
        if not path.exists():
            return default
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, type(default)):
                return data
            reason = f"unerwarteter Inhalt ({type(data).__name__})"
        except (ValueError, OSError) as exc:  # kaputte Datei (z. B. abgebrochener Lauf) darf nicht jeden Lauf stoppen
            reason = str(exc)[:100]
        self.warnings.append(f"{name} unlesbar, neu begonnen: {reason}")
        try:
            path.replace(path.with_suffix(".defekt"))  # zur Diagnose aufheben statt überschreiben
        except OSError:
            pass
        return default

    def _save(self, name: str, data, compact: bool = False) -> None:
        path = self.dir / name
        tmp = path.with_suffix(".tmp")
        # Kursdaten kompakt (eine Zeile je Kürzel statt eine Zeile je Zahl), alles andere gut lesbar
        if compact and isinstance(data, dict):
            text = "{\n" + ",\n".join(json.dumps(k, ensure_ascii=False) + ":" + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                                       for k, v in data.items()) + "\n}"
        else:
            text = json.dumps(data, ensure_ascii=False, indent=1)
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)

    def is_new(self, item_id: str) -> bool:
        return item_id not in self.seen

    def mark_seen(self, item_ids) -> None:
        stamp = now_iso()
        for item_id in item_ids:
            self.seen[item_id] = stamp

    def add_assessments(self, rows: list[dict], keep: set[str] | frozenset = frozenset()) -> None:
        """Neue Bewertungen anhängen; über MAX_ASSESSMENTS fallen die ältesten weg, nie aber die von `keep`
        (feste Firmen, gesicherte Watchlist)."""
        self.assessments.extend(rows)
        drop = len(self.assessments) - MAX_ASSESSMENTS
        if drop > 0:
            out = []
            for a in self.assessments:
                if drop > 0 and a.get("firma_key") not in keep:
                    drop -= 1
                    continue
                out.append(a)
            self.assessments = out

    def one_per_day(self, keys: set[str]) -> None:
        """Von den festen Firmen bleibt je Tag nur die neueste Bewertung: Sie werden täglich bewertet und nie gelöscht."""
        newest = {(a["firma_key"], a["bewertet_am"][:10]): i for i, a in enumerate(self.assessments) if a.get("firma_key") in keys}
        self.assessments = [a for i, a in enumerate(self.assessments)
                            if a.get("firma_key") not in keys or newest[a["firma_key"], a["bewertet_am"][:10]] == i]

    def prune_seen(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=SEEN_DAYS)
        self.seen = {k: v for k, v in self.seen.items() if datetime.fromisoformat(v) >= cutoff}

    def save(self, status: dict) -> None:
        self.prune_seen()
        self._save("seen.json", self.seen)
        self._save("assessments.json", self.assessments)
        self._save("analyses.json", self.analyses)
        self._save("quota.json", self.quota)
        self._save("pending.json", self.pending)
        self._save("ereignisse.json", self.events)
        self._save("termine.json", self.agenda)
        self._save("kalender.json", self.kalender)
        self._save("meldungen.json", self.meldungen)
        self._save("trefferquote.json", self.treffer, compact=True)
        self._save("kurse.json", self.quotes, compact=True)
        self._save("firmen.json", self.companies)
        self._save("status.json", status)
