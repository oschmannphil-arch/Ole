"""Firmenregister (data/firmen.json): ein Eintrag pro Firma mit geprüftem Status, IPO-Termin, Signalstärke.

Alles deterministisch (kein KI-Aufruf). Zwei Aufgaben:
1. Status nie veralten lassen: Ein erfolgter Börsengang wird aus kostenlosen Belegen erkannt (SEC-Tickerliste,
   Nasdaq-IPO-Kalender, Schlagzeilen) und ist "klebrig" – ein späterer, älterer Bericht ("IPO geplant") macht ihn
   nicht rückgängig. Die jeweils neueste Bewertung der Firma wird entsprechend korrigiert (Original in `ereignis_modell`).
2. Frühwarn-Signal: Wie neu, wie oft und aus wie vielen unabhängigen Quellen wird eine Firma gemeldet, und steigt sie
   in der IPO-Leiter (Gerücht -> geplant -> Antrag -> erfolgt)?
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import entities
from .listing import headline_says_listed

RANG = {"Sonstiges": 0, "Politik-Signal": 0, "Neugründung": 1, "Finanzierungsrunde": 1, "Staatsbeteiligung/-auftrag": 1,
        "IPO-Gerücht": 2, "IPO geplant": 3, "IPO-Antrag": 4, "Börsengang erfolgt": 5}
IPO_OFFEN = {"IPO-Gerücht", "IPO geplant", "IPO-Antrag"}
ERFOLGT = "Börsengang erfolgt"


def _ts(iso: str) -> datetime:
    try:
        dt = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _mentions_company(title: str, key: str) -> bool:
    low = (title or "").lower()
    return bool(key) and all(tok in low for tok in key.split())


def listing_evidence(key: str, name: str, ticker: str, listings: dict) -> dict | None:
    """Stärkster Beleg zu IPO/Börsennotierung aus den kostenlosen Listen: {"status", "quelle", "ticker", ...}."""
    best = None
    for r in (listings.get("nasdaq") or {}).get("zeilen", []):
        if r["key"] != key and (not ticker or r["ticker"] != ticker or entities.compact(r["key"]) != entities.compact(key)):
            continue
        order = {"erfolgt": 3, "bevorstehend": 2, "beantragt": 1, "zurueckgezogen": 0}
        cur = {"status": r["status"], "quelle": "nasdaq_ipo_kalender", "ticker": r["ticker"], "datum": r["datum"],
               "preis": r["preis"], "boerse": r["boerse"], "gefunden_als": r["name"]}
        if best is None or (order[r["status"]], r["datum"]) > (order[best["status"]], best["datum"]):
            best = cur
    if best and best["status"] == "erfolgt":
        return best
    hit = (listings.get("sec") or {}).get("index", {}).get(key)
    if hit and len(entities.compact(key)) >= 4:
        return {"status": "erfolgt", "quelle": "sec_tickerliste", "ticker": hit["ticker"], "datum": "", "preis": "",
                "boerse": hit.get("boerse", ""), "gefunden_als": hit["name"]}
    return best


def signal(rows: list[dict], now: datetime) -> dict:
    week = now - timedelta(days=7)
    recent = [r for r in rows if _ts(r["bewertet_am"]) >= week]
    sources = {r.get("quelle") for r in recent if r.get("quelle")}
    ranks = [RANG.get(r["ereignis"], 0) for r in rows]
    escalation = ""
    if len(rows) > 1 and ranks[-1] > min(ranks[:-1]) and ranks[-1] >= 2:
        low = next(r["ereignis"] for r in rows if RANG.get(r["ereignis"], 0) == min(ranks[:-1]))
        escalation = f"{low} → {rows[-1]['ereignis']}"
    first = _ts(rows[0]["bewertet_am"])
    is_new = now - first <= timedelta(days=3)
    scores = [r["score"] for r in rows]
    trend = scores[-1] - round(sum(scores[:-1]) / len(scores[:-1])) if len(scores) > 1 else 0
    strength = (0.6 * scores[-1] + 4 * min(len(recent), 5) + 4 * min(len(sources), 3) + (10 if escalation else 0)
                + (8 if is_new and scores[-1] >= 70 else 0) + max(-5, min(5, trend)))
    return {"erwaehnungen_7d": len(recent), "quellen_7d": sorted(sources), "score_trend": trend,
            "eskalation": escalation, "neu": is_new, "staerke": max(0, min(100, round(strength)))}


def build(store, cfg: dict, listings: dict, now: datetime, results=None) -> dict:
    """Aktualisiert store.companies (Register) und korrigiert veraltete Status in store.assessments."""
    old = store.companies or {}
    registry = {"aktualisiert": now.isoformat(timespec="seconds"), "firmen": {}, "zuordnung": {}, "quellen_gesundheit": {},
                "listen": {k: {"ok": v.get("ok"), "fehler": v.get("fehler", ""), "anzahl": len(v.get("index") or v.get("zeilen") or [])}
                           for k, v in listings.items()}}
    for a in store.assessments:  # frühere Korrekturen zurücknehmen und aus den aktuellen Belegen neu ableiten
        if "ereignis_modell" in a:
            a["ereignis"] = a.pop("ereignis_modell")
            a["eintrittswahrscheinlichkeit"] = a.pop("wahrscheinlichkeit_modell", a["eintrittswahrscheinlichkeit"])
            a.pop("status_quelle", None)
            if a.pop("ticker_ergaenzt", False):
                a["boersenkuerzel"] = ""
    mapping = entities.apply(store, cfg.get("firmen_aliase"), known=old.get("zuordnung"))
    registry["zuordnung"] = {**(old.get("zuordnung") or {}), **mapping}

    groups: dict[str, list[dict]] = {}
    for a in store.assessments:
        if a.get("ereignis") != "Politik-Signal":
            groups.setdefault(a.get("firma_key") or a["firma"], []).append(a)
    for rows in groups.values():
        rows.sort(key=lambda r: r["bewertet_am"])

    for key, rows in groups.items():
        latest, prev = rows[-1], (old.get("firmen") or {}).get(key, {})
        name = entities.display_name(rows)
        ticker = next((r["boersenkuerzel"] for r in reversed(rows) if r.get("boersenkuerzel")), "")
        analysis = store.analyses.get(key) or {}
        ticker = ticker or analysis.get("boersenkuerzel", "")

        status, quelle, stamp = latest["ereignis"], "bewertung", latest["bewertet_am"]
        if analysis.get("aktueller_stand") and _ts(analysis["analysiert_am"]) >= _ts(latest["bewertet_am"]):
            status, quelle, stamp = analysis["aktueller_stand"], "analyse", analysis["analysiert_am"]

        # Nur "erfolgt" bleibt über Läufe erhalten (klebrig); Termine aus dem Kalender werden jedes Mal neu belegt.
        ipo = dict(prev.get("ipo") or {}) if (prev.get("ipo") or {}).get("status") == "erfolgt" else {}
        ev = listing_evidence(key, name, ticker, listings)
        if ev and (ev["status"] == "erfolgt" or ipo.get("status") != "erfolgt"):
            ipo = {k: v for k, v in ev.items() if v}
        if ipo.get("status") != "erfolgt":
            cutoff = now - timedelta(days=14)
            for r in reversed(rows):  # Schlagzeilen der Firma als weiterer Beleg
                if _ts(r["bewertet_am"]) >= cutoff and _mentions_company(r.get("titel", ""), key) and headline_says_listed(r.get("titel", "")):
                    ipo = {"status": "erfolgt", "quelle": "schlagzeile", "beleg": r["titel"][:160], "url": r.get("url", ""),
                           "datum": r["bewertet_am"][:10]}
                    break
            for n in analysis.get("news") or []:
                if ipo.get("status") != "erfolgt" and _mentions_company(n.get("titel", ""), key) and headline_says_listed(n.get("titel", "")) \
                        and n.get("datum", "") >= cutoff.strftime("%Y-%m-%d"):
                    ipo = {"status": "erfolgt", "quelle": "schlagzeile", "beleg": n["titel"][:160], "url": n.get("url", ""),
                           "datum": n["datum"]}

        # Status ableiten. Börsengang erfolgt ist klebrig; Kalender-Status werden nur nach oben übernommen.
        if ipo.get("status") == "erfolgt" and (RANG.get(status, 0) < RANG[ERFOLGT]) and (status in IPO_OFFEN or latest["ereignis"] in IPO_OFFEN):
            status, quelle, stamp = ERFOLGT, ipo.get("quelle", quelle), now.isoformat(timespec="seconds")
        elif ipo.get("status") == "bevorstehend" and RANG.get(status, 0) < RANG["IPO geplant"]:
            status, quelle, stamp = "IPO geplant", ipo["quelle"], now.isoformat(timespec="seconds")
        elif ipo.get("status") == "beantragt" and RANG.get(status, 0) < RANG["IPO-Antrag"]:
            status, quelle, stamp = "IPO-Antrag", ipo["quelle"], now.isoformat(timespec="seconds")
        if ipo.get("ticker") and not ticker:
            ticker = ipo["ticker"]

        corrected = status != latest["ereignis"] and quelle not in ("bewertung", "analyse")
        if corrected:  # neueste Bewertung korrigieren, damit auch die Tabelle im Dashboard stimmt
            latest["ereignis_modell"] = latest["ereignis"]
            latest["wahrscheinlichkeit_modell"] = latest["eintrittswahrscheinlichkeit"]
            latest["ereignis"] = status
            latest["status_quelle"] = quelle
            if status == ERFOLGT:
                latest["eintrittswahrscheinlichkeit"] = 100
            if ticker and not latest.get("boersenkuerzel") and ipo.get("status") == "erfolgt":
                latest["boersenkuerzel"] = ticker
                latest["ticker_ergaenzt"] = True

        aliases = sorted({r["firma"] for r in rows} - {name} | {a for r in rows for a in r.get("aliase") or []} - {name})[:8]
        registry["firmen"][key] = {
            "name": name,
            "aliase": aliases,
            "boersenkuerzel": ticker,
            "boersennotiert": ipo.get("status") == "erfolgt" or bool(ticker and latest["ereignis"] == ERFOLGT),
            "score": latest["score"],
            "status": status,
            "status_quelle": quelle,
            "status_stand": stamp,
            "status_geprueft_am": now.isoformat(timespec="seconds"),
            "ipo": ipo,
            "ipo_zeitraum": next((r["ipo_zeitraum"] for r in reversed(rows) if r.get("ipo_zeitraum")), ""),
            "bewertung_mrd_usd": next((r["bewertung_mrd_usd"] for r in reversed(rows) if r.get("bewertung_mrd_usd")), None),
            "finanzierung_mio_usd": next((r["finanzierung_mio_usd"] for r in reversed(rows) if r.get("finanzierung_mio_usd")), None),
            "erste_meldung": rows[0]["bewertet_am"],
            "letzte_meldung": latest["bewertet_am"],
            "meldungen": len(rows),
            "signal": signal(rows, now),
        }

    # Gesundheit der Quellen: wie oft in Folge ausgefallen?
    health_old = old.get("quellen_gesundheit") or {}
    for r in results or []:
        h = dict(health_old.get(r.name) or {"letzter_erfolg": "", "fehler_in_folge": 0, "letzter_fehler": ""})
        if r.ok:
            h.update(letzter_erfolg=now.isoformat(timespec="seconds"), fehler_in_folge=0)
        else:
            h.update(fehler_in_folge=h.get("fehler_in_folge", 0) + 1, letzter_fehler=r.error[:150])
        registry["quellen_gesundheit"][r.name] = h
    if not results:
        registry["quellen_gesundheit"] = health_old
    store.companies = registry
    return registry


def freshness(store, cfg: dict, now: datetime) -> dict:
    """Wie aktuell sind die Analysen? Für das Dashboard: nichts darf unbemerkt veralten."""
    acfg = cfg.get("analysis", {})
    wanted = [k for k, c in store.companies.get("firmen", {}).items() if c["score"] >= acfg.get("min_score", 70)]
    ages = {k: (now - _ts(store.analyses[k]["analysiert_am"])).total_seconds() / 3600 for k in wanted if k in store.analyses}
    limit = acfg.get("refresh_hours", 20) + acfg.get("alle_stunden", 6)
    return {
        "firmen_mit_analyse_pflicht": len(wanted),
        "ohne_analyse": sorted(k for k in wanted if k not in store.analyses),
        "aelteste_analyse_stunden": round(max(ages.values()), 1) if ages else None,
        "analysen_veraltet": sorted(k for k, h in ages.items() if h > limit),
        "grenze_stunden": limit,
    }
