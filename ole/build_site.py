"""Baut das statische Dashboard: site/index.html + site/data.json."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import re

from . import trefferquote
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
}
# Staat ist keine Phase, sondern ein Merkmal neben der Phase: Firma ist Empfänger einer Staatsbeteiligung oder eines Staatsauftrags
STAAT = "Staatsbeteiligung/-auftrag"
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
    """Phase aus dem aktuellen Stand; "" wenn er keine Phase ergibt (Staatsauftrag, Sonstiges)."""
    stand = (analyse or {}).get("aktueller_stand")
    return PHASEN.get(stand or ereignis, "")


def phase_firma(liste: list[dict], analyse: dict | None, reg: dict | None) -> str:
    """Börse / IPO-Pipeline / Frühphase oder "" (ohne Phase: nicht börsennotiert, kein Börsengang geplant, keine
    Finanzierung oder Gründung bekannt). Das Register (SEC-Liste, Belege, Korrekturen von Hand) geht der KI vor."""
    if reg and reg.get("boersennotiert"):
        return "Börse"
    if reg and reg.get("status_quelle") == "manuell":  # von Hand nachgeprüft (config.yaml: status_manuell)
        phase = PHASEN.get(reg.get("status", ""), "")
    else:
        phase = phase_von(liste[-1].get("ereignis", ""), analyse)
        for a in reversed(liste):  # letzte Meldung ohne Phase (Staatsauftrag, Sonstiges): die davor zählt
            if phase:
                break
            phase = PHASEN.get(a.get("ereignis", ""), "")
    return "IPO-Pipeline" if phase == "Börse" and reg is not None else phase  # "erfolgt" ohne Beleg im Register


def score_glatt(liste: list[dict]) -> tuple[int, int]:
    """(Score, Anzahl): Mittel der letzten höchstens 5 Bewertungen aus 14 Tagen. Die KI bewertet fast gleiche Meldungen
    sonst mal mit 54, mal mit 74."""
    ende = parse_zeit(liste[-1].get("bewertet_am"))
    teil = [a for a in liste[-5:] if ende and (t := parse_zeit(a.get("bewertet_am"))) and ende - t <= timedelta(days=14)] or liste[-1:]
    return round(sum(a.get("score") or 0 for a in teil) / len(teil)), len(teil)


def chance_basis(liste: list[dict], phase: str) -> tuple[float, str]:
    """(Wahrscheinlichkeit, Sicherheit) für den Chancen-Wert. Eine Nebenmeldung (Kredit-Gerücht) soll ihn nicht kippen:
    börsennotiert = 100 % (der Börsengang ist erfolgt) und die beste Sicherheit der letzten 30 Tage; sonst zählt die
    neueste Meldung, die eine Phase ergibt (Börsengang, Finanzierung, Gründung)."""
    neu = liste[-1]
    if phase == "Börse":
        ende = parse_zeit(neu.get("bewertet_am"))
        frisch = [a for a in liste if ende and (t := parse_zeit(a.get("bewertet_am"))) and ende - t <= timedelta(days=30)] or [neu]
        return 100, max((a.get("sicherheit") or "" for a in frisch), key=lambda s: SICHERHEIT_FAKTOR.get(s, 0))
    basis = next((a for a in reversed(liste) if PHASEN.get(a.get("ereignis", ""))), neu)
    return basis.get("eintrittswahrscheinlichkeit") or 0, basis.get("sicherheit") or ""


def firmen_kennzahlen(bewertungen: list[dict], analysen: dict, register: dict | None = None) -> list[dict]:
    """Pro Firma: Chancen-Wert, Phase, Frische, Score-Entwicklung, Bestätigung durch mehrere Quellen."""
    gruppen: dict[str, list[dict]] = defaultdict(list)
    for a in bewertungen:
        if a.get("ereignis") == "Politik-Signal":
            continue
        gruppen[a.get("firma_key") or a.get("firma", "")].append(a)

    out = []
    for key, liste in gruppen.items():
        liste = sorted(liste, key=lambda a: a.get("bewertet_am", ""))
        zeiten = [parse_zeit(a.get("veroeffentlicht")) or parse_zeit(a.get("bewertet_am")) for a in liste]
        zeiten = [t for t in zeiten if t]
        bewertet = [t for t in (parse_zeit(a.get("bewertet_am")) for a in liste) if t]
        analyse = analysen.get(key)
        urls = {a.get("url") for a in liste if a.get("url")}
        quellen = {a.get("quelle") for a in liste if a.get("quelle")}
        phase = phase_firma(liste, analyse, (register or {}).get(key) if register is not None else None)
        wahrscheinlich, sicher = chance_basis(liste, phase)
        score, basis = score_glatt(liste)
        out.append({
            "key": key,
            "chancen_wert": chancen_wert(score, wahrscheinlich, sicher),
            "score": score,
            "score_basis": basis,
            "wahrscheinlichkeit": wahrscheinlich,
            "sicherheit": sicher,
            "phase": phase,
            "staat": any(STAAT in (a.get("ereignis"), a.get("ereignis_modell")) for a in liste) or (analyse or {}).get("aktueller_stand") == STAAT,
            "erste_meldung": min(zeiten).isoformat() if zeiten else "",
            "neueste_meldung": max(zeiten).isoformat() if zeiten else "",
            "erste_bewertung": min(bewertet).isoformat() if bewertet else "",
            "meldungen": len(liste),
            "quellen": len(quellen),
            "bestaetigt": len(urls) >= 2,
            "score_trend": score - score_glatt(liste[:-1])[0] if len(liste) > 1 else 0,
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
    score = {f["key"]: f.get("score") for f in firmen}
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
            "schnitt_score": round(sum(score.get(k) or neueste[k].get("score", 0) for k in mitglieder) / len(mitglieder)),
            "schnitt_chance": round(sum(wert.get(k, 0) for k in mitglieder) / len(mitglieder)),
            "beste": neueste[beste].get("firma", ""),
            "beste_key": beste,
        })
    return out


def _ics_text(s) -> str:
    return str(s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> str:
    out = []
    while len(line.encode()) > 74:  # RFC 5545: höchstens 75 Bytes je Zeile
        cut = 73
        while len(line[:cut].encode()) > 73:
            cut -= 1
        out.append(line[:cut])
        line = " " + line[cut:]
    return "\r\n".join(out + [line])


ICS_STATUS = {"tentative": "TENTATIVE", "postponed": "TENTATIVE", "cancelled": "CANCELLED"}


def ics(events: list[dict], name: str, alarms: list[int], stamp: str, firm: str = "") -> str:
    """Kalenderdatei (RFC 5545) zum Abonnieren: Zeiten in UTC, ganztägige Termine als DATE, Erinnerungen als VALARM."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Ole Zukunftsfirmen-Radar//Kalender//DE", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", _fold(f"X-WR-CALNAME:{_ics_text(name)}"), "REFRESH-INTERVAL;VALUE=DURATION:PT12H"]
    for e in events:
        start = str(e["start"])
        if len(start) == 10:
            last = e["end"] if len(e.get("end") or "") == 10 else start  # mehrtägig: DTEND ist der Tag nach dem letzten Tag
            nxt = (datetime.fromisoformat(last) + timedelta(days=1)).strftime("%Y%m%d")
            when = [f"DTSTART;VALUE=DATE:{start.replace('-', '')}", f"DTEND;VALUE=DATE:{nxt}"]
        else:
            s = datetime.fromisoformat(start.replace("Z", "+00:00"))
            end = datetime.fromisoformat(e["end"].replace("Z", "+00:00")) if len(e.get("end") or "") > 10 else s + timedelta(hours=1)
            when = [f"DTSTART:{s.strftime('%Y%m%dT%H%M%SZ')}", f"DTEND:{end.strftime('%Y%m%dT%H%M%SZ')}"]
        why = "\n".join(a["relevance_reason"] for a in e.get("affected") or []
                        if not firm or firm in (a.get("ticker"), a.get("firma_key")))[:1500]
        desc = "\n".join(x for x in (e.get("description"), e.get("body"), why, e.get("outcome") and "Ergebnis: " + e["outcome"],
                                      "Quellen: " + " ".join(x["url"] for x in e.get("sources") or [] if x.get("url"))) if x)
        lines += ["BEGIN:VEVENT", f"UID:{e['id']}@ole-radar", f"DTSTAMP:{stamp}", *when,
                  _fold(f"SUMMARY:{_ics_text(('★ ' if e.get('importance', 0) >= 3 else '') + e['title'])}"),
                  _fold(f"DESCRIPTION:{_ics_text(desc)}"), f"STATUS:{ICS_STATUS.get(e['status'], 'CONFIRMED')}"]
        if e.get("source_url", "").startswith("https://"):
            lines.append(_fold(f"URL:{e['source_url']}"))
        if e["status"] not in ("cancelled", "done"):
            for m in alarms:
                lines += ["BEGIN:VALARM", "ACTION:DISPLAY", _fold(f"DESCRIPTION:{_ics_text(e['title'])}"), f"TRIGGER:-PT{int(m)}M", "END:VALARM"]
        lines.append("END:VEVENT")
    return "\r\n".join(lines + ["END:VCALENDAR"]) + "\r\n"


def write_calendars(kal: dict, out_dir: Path, alarms: list[int]) -> int:
    """site/kalender.ics (alle Termine mit Firmenbezug) und site/kalender/<firma>.ics (je betroffene Firma)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    events = [e for e in kal.get("events") or [] if e.get("affected")]
    (out_dir / "kalender").mkdir(parents=True, exist_ok=True)
    (out_dir / "kalender.ics").write_text(ics(events, "Ole Kalender", alarms, stamp), encoding="utf-8")
    by_firm: dict[str, tuple[str, list]] = {}
    for e in events:
        for a in e["affected"]:
            fid = a.get("ticker") or a.get("firma_key")
            if fid:
                by_firm.setdefault(fid, (a.get("name") or fid, []))[1].append(e)
    for fid, (name, evs) in by_firm.items():
        slug = re.sub(r"[^a-z0-9]+", "-", fid.lower()).strip("-")
        (out_dir / "kalender" / f"{slug}.ics").write_text(ics(evs, f"Ole · {name}", alarms, stamp, fid), encoding="utf-8")
    return len(by_firm)


def write_analyses(analysen: dict, out_dir: Path) -> dict:
    """Jede Analyse in eine eigene Datei (lädt erst beim Öffnen der Firma). Zurück kommt das Wenige, das Liste und
    Vergleich brauchen; `datei` ist ein Hash, weil Firmenschlüssel beliebige Zeichen enthalten können."""
    folder = out_dir / "analysen"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    light = {}
    for key, an in analysen.items():
        datei = hashlib.sha1(key.encode()).hexdigest()[:16]
        (folder / f"{datei}.json").write_text(json.dumps(an, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        markt = an.get("markt") or {}
        light[key] = {**{k: an.get(k) for k in ("urteil", "analysiert_am", "aktueller_stand", "boersenkuerzel")}, "datei": datei,
                      "kennzahlen": (markt.get("kennzahlen") or {}).get(markt.get("eigener_ticker"))}
    return light


def build(data_dir: Path = ROOT / "data", out_dir: Path = ROOT / "site") -> Path:
    cfg = load_config()
    out_dir.mkdir(parents=True, exist_ok=True)

    def load(name, default):
        path = data_dir / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default

    bewertungen = load("assessments.json", [])
    analysen = load("analyses.json", {})
    register = load("firmen.json", {})
    kalender = load("kalender.json", {})  # Firmenregister: IPO-Belege, Frühwarn-Signal, zusammengeführte Namen
    firmen = firmen_kennzahlen(bewertungen, analysen, register.get("firmen") or {})
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    # Version der Seite: Ein schon geöffnetes Dashboard lädt nur data.json nach. Passt die Version nicht mehr,
    # lädt es sich einmal komplett neu, damit neue Funktionen auch ohne manuelles Neuladen ankommen.
    version = hashlib.sha1(page.encode()).hexdigest()[:12]
    data = {
        "erstellt": now_iso(),
        "app_version": version,
        "status": load("status.json", {}),
        "bewertungen": bewertungen,
        "analysen": write_analyses(analysen, out_dir),
        "firmen": firmen,
        "sektor_uebersicht": sektor_uebersicht(bewertungen, firmen, cfg["sectors"]),
        "kriterien": CRITERIA,
        "gewichte": cfg["weights"],
        "top": cfg["top"],
        "sektoren": cfg["sectors"],
        # Alte Firmenschlüssel -> neue (nach dem Zusammenführen von Namen), damit die Merkliste erhalten bleibt
        "zuordnung": register.get("zuordnung", {}),
        "ticker_namen": register.get("ticker_namen", {}),
        # SEC-Pflichtmeldungen je Firma (ohne KI)
        "sec_ereignisse": {k: v.get("ereignisse", []) for k, v in load("ereignisse.json", {}).items()},
        # Ereigniskalender: Termine mit betroffenen Firmen, Score und Begründung; Zustand der Quellen; Erinnerungen
        "kalender": [{k: v for k, v in e.items() if k not in ("dedupe_key", "keys", "key", "serie", "fenster_tage")}
                     for e in kalender.get("events", [])],
        "kalender_quellen": kalender.get("quellen", {}),
        "meldungen": load("meldungen.json", {}).get("liste", []),
        "trefferquote": trefferquote.summary(load("trefferquote.json", {}), register.get("firmen") or {}, cfg),
        "kalender_erinnerungen": (cfg.get("kalender") or {}).get("erinnerungen_minuten", [1440, 60]),
        # Volumen-Ausreißer je Firma (Abzeichen in der Liste); die Kerzen selbst stehen in kurse.json (lädt erst bei Bedarf)
        "kurs_signale": quote_signals(load("kurse.json", {})),
        "register": {k: {f: v.get(f) for f in ("ipo", "signal", "status", "status_quelle", "boersenkuerzel",
                                                "boersennotiert", "aliase")}
                     for k, v in (register.get("firmen") or {}).items()},
    }
    (out_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out_dir / "kurse.json").write_text(json.dumps({t: {k: q.get(k) for k in ("firma_key", "stand", "kerzen", "volumen", "hat_volumen", "unfertig")}
                                                    for t, q in load("kurse.json", {}).items() if q.get("kerzen")},
                                                   ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out_dir / "index.html").write_text(page.replace("__APP_VERSION__", version), encoding="utf-8")
    (out_dir / ".nojekyll").write_text("")
    write_calendars(kalender, out_dir, (cfg.get("kalender") or {}).get("erinnerungen_minuten", [1440, 60]))
    return out_dir


if __name__ == "__main__":
    data_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data"
    print(f"Dashboard gebaut: {build(data_dir)}")
