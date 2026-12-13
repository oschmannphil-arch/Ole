"""Baut das statische Dashboard: site/index.html + site/data.json."""

from __future__ import annotations

import hashlib
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from .analyze import CRITERIA
from .main import load_config
from .quotes import signals as _quote_signals


def quote_signals(quotes: dict) -> dict:
    return _quote_signals(quotes, datetime.now(timezone.utc))
from .store import now_iso

ROOT = Path(__file__).resolve().parent.parent

# Phase einer Firma auf dem Weg an die Börse (nur aus vorhandenen Daten abgeleitet, keine KI-Anfrage).
PHASEN = {
    "Börsengang erfolgt": "Börse",
    "IPO-Antrag": "IPO-Pipeline",
    "IPO geplant": "IPO-Pipeline",
    "IPO-Gerücht": "IPO-Pipeline",
    "Neugründung": "Frühphase",
    "Finanzierungsrunde": "Frühphase",
    "Staatsbeteiligung/-auftrag": "Staat",
}
# Abschlag je nach Sicherheit der KI-Einschätzung (unsichere Einschätzungen zählen weniger).
SICHERHEIT_FAKTOR = {"hoch": 1.0, "mittel": 0.85, "niedrig": 0.65}


def parse_zeit(value: str | None) -> datetime | None:
    """RFC-822 (RSS) oder ISO-8601 -> aware datetime (UTC); None bei Müll."""
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def chancen_wert(score: float, wahrscheinlichkeit: float, sicherheit: str) -> int:
    """Potenzial x Eintrittswahrscheinlichkeit x Sicherheit, 0-100. Je höher, desto lohnender der Blick."""
    faktor = SICHERHEIT_FAKTOR.get(sicherheit, 0.65)
    score, wahrscheinlichkeit = score or 0, wahrscheinlichkeit or 0  # fehlende Werte (None) zählen als 0
    return round(max(0, min(100, score)) * max(0, min(100, wahrscheinlichkeit)) / 100 * faktor)


def phase_von(ereignis: str, analyse: dict | None = None) -> str:
    stand = (analyse or {}).get("aktueller_stand")
    return PHASEN.get(stand or ereignis, "Sonstige")


def firmen_kennzahlen(bewertungen: list[dict], analysen: dict) -> list[dict]:
    """Pro Firma: Chancen-Wert, Phase, Frische, Score-Entwicklung, Bestätigung durch mehrere Quellen."""
    gruppen: dict[str, list[dict]] = defaultdict(list)
    for a in bewertungen:
        if a.get("ereignis") == "Politik-Signal":
            continue
        gruppen[a.get("firma_key") or a.get("firma", "")].append(a)

    out = []
    for key, liste in gruppen.items():
        liste = sorted(liste, key=lambda a: a.get("bewertet_am", ""))
        neu = liste[-1]
        zeiten = [parse_zeit(a.get("veroeffentlicht")) or parse_zeit(a.get("bewertet_am")) for a in liste]
        zeiten = [t for t in zeiten if t]
        bewertet = [t for t in (parse_zeit(a.get("bewertet_am")) for a in liste) if t]
        analyse = analysen.get(key)
        urls = {a.get("url") for a in liste if a.get("url")}
        quellen = {a.get("quelle") for a in liste if a.get("quelle")}
        out.append({
            "key": key,
            "chancen_wert": chancen_wert(neu.get("score", 0), neu.get("eintrittswahrscheinlichkeit", 0), neu.get("sicherheit", "")),
            "phase": phase_von(neu.get("ereignis", ""), analyse),
            "erste_meldung": min(zeiten).isoformat() if zeiten else "",
            "neueste_meldung": max(zeiten).isoformat() if zeiten else "",
            "erste_bewertung": min(bewertet).isoformat() if bewertet else "",
            "meldungen": len(liste),
            "quellen": len(quellen),
            "bestaetigt": len(urls) >= 2,
            "score_trend": (neu.get("score", 0) - liste[-2].get("score", 0)) if len(liste) > 1 else 0,
            "score_start": liste[0].get("score", 0),
        })
    return sorted(out, key=lambda f: -f["chancen_wert"])


def sektor_uebersicht(bewertungen: list[dict], firmen: list[dict], sektoren: list[str]) -> list[dict]:
    """Pro Sektor: Anzahl Firmen, Durchschnitts-Score, bester Kandidat. Eine Firma zählt in jedem ihrer Sektoren."""
    neueste: dict[str, dict] = {}
    sek_je_firma: dict[str, set] = defaultdict(set)
    for a in sorted(bewertungen, key=lambda a: a.get("bewertet_am", "")):
        if a.get("ereignis") == "Politik-Signal":
            continue
        key = a.get("firma_key") or a.get("firma", "")
        neueste[key] = a
        sek_je_firma[key].update(a.get("sektoren") or [])
    wert = {f["key"]: f["chancen_wert"] for f in firmen}
    out = []
    for sektor in sektoren:
        mitglieder = [k for k, s in sek_je_firma.items() if sektor in s]
        if not mitglieder:
            out.append({"sektor": sektor, "anzahl": 0, "schnitt_score": 0, "schnitt_chance": 0, "beste": "", "beste_key": ""})
            continue
        beste = max(mitglieder, key=lambda k: (wert.get(k, 0), neueste[k].get("score", 0)))
        out.append({
            "sektor": sektor,
            "anzahl": len(mitglieder),
            "schnitt_score": round(sum(neueste[k].get("score", 0) for k in mitglieder) / len(mitglieder)),
            "schnitt_chance": round(sum(wert.get(k, 0) for k in mitglieder) / len(mitglieder)),
            "beste": neueste[beste].get("firma", ""),
            "beste_key": beste,
        })
    return out


def build(data_dir: Path = ROOT / "data", out_dir: Path = ROOT / "site") -> Path:
    cfg = load_config()
    out_dir.mkdir(parents=True, exist_ok=True)

    def load(name, default):
        path = data_dir / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

    bewertungen = load("assessments.json", [])
    analysen = load("analyses.json", {})
    register = load("firmen.json", {})  # Firmenregister: IPO-Belege, Frühwarn-Signal, zusammengeführte Namen
    firmen = firmen_kennzahlen(bewertungen, analysen)
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    # Version der Seite: Ein schon geöffnetes Dashboard lädt nur data.json nach. Passt die Version nicht mehr,
    # lädt es sich einmal komplett neu, damit neue Funktionen auch ohne manuelles Neuladen ankommen.
    version = hashlib.sha1(page.encode()).hexdigest()[:12]
    data = {
        "erstellt": now_iso(),
        "app_version": version,
        "status": load("status.json", {}),
        "bewertungen": bewertungen,
        "analysen": analysen,
        "firmen": firmen,
        "sektor_uebersicht": sektor_uebersicht(bewertungen, firmen, cfg["sectors"]),
        "kriterien": CRITERIA,
        "gewichte": cfg["weights"],
        "top": cfg["top"],
        "sektoren": cfg["sectors"],
        # Alte Firmenschlüssel -> neue (nach dem Zusammenführen von Namen), damit die Merkliste erhalten bleibt
        "zuordnung": register.get("zuordnung", {}),
        "ticker_namen": register.get("ticker_namen", {}),
        # SEC-Pflichtmeldungen je Firma und Termin-Kalender (ohne KI)
        "sec_ereignisse": {k: v.get("ereignisse", []) for k, v in load("ereignisse.json", {}).items()},
        "termine": load("termine.json", {}).get("eintraege", []),
        # Volumen-Ausreißer je Firma (Abzeichen in der Liste); die Kerzen selbst stehen in kurse.json (lädt erst bei Bedarf)
        "kurs_signale": quote_signals(load("kurse.json", {})),
        "register": {k: {f: v.get(f) for f in ("ipo", "signal", "status", "status_quelle", "boersenkuerzel",
                                                "boersennotiert", "aliase")}
                     for k, v in (register.get("firmen") or {}).items()},
    }
    (out_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (out_dir / "kurse.json").write_text(json.dumps({t: {k: q.get(k) for k in ("firma_key", "stand", "kerzen", "volumen", "hat_volumen", "unfertig")}
                                                    for t, q in load("kurse.json", {}).items() if q.get("kerzen")},
                                                   ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out_dir / "index.html").write_text(page.replace("__APP_VERSION__", version), encoding="utf-8")
    (out_dir / ".nojekyll").write_text("")
    return out_dir


if __name__ == "__main__":
    data_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data"
    print(f"Dashboard gebaut: {build(data_dir)}")
