"""Firmenregister (data/firmen.json): ein Eintrag pro Firma mit geprüftem Status, IPO-Termin, Signalstärke.

Alles deterministisch (kein KI-Aufruf). Zwei Aufgaben:
1. Status nie veralten lassen: Ein erfolgter Börsengang wird aus kostenlosen Belegen erkannt (SEC-Tickerliste,
   Nasdaq-IPO-Kalender, Schlagzeilen) und ist "klebrig" – ein späterer, älterer Bericht ("IPO geplant") macht ihn
   nicht rückgängig. Die jeweils neueste Bewertung der Firma wird entsprechend korrigiert (Original in `ereignis_modell`).
2. Frühwarn-Signal: Wie neu, wie oft und aus wie vielen unabhängigen Quellen wird eine Firma gemeldet, und steigt sie
   in der IPO-Leiter (Gerücht -> geplant -> Antrag -> erfolgt)?
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import entities
from .listing import headline_says_listed

RANG = {"Sonstiges": 0, "Politik-Signal": 0, "Neugründung": 1, "Finanzierungsrunde": 1, "Staatsbeteiligung/-auftrag": 1,
        "IPO-Gerücht": 2, "IPO geplant": 3, "IPO-Antrag": 4, "Börsengang erfolgt": 5}
IPO_OFFEN = {"IPO-Gerücht", "IPO geplant", "IPO-Antrag"}
ERFOLGT = "Börsengang erfolgt"
RUHEND_TAGE = 45  # IPO-Gerücht/-Plan ohne neue Meldung so lange: im Dashboard als ruhend/veraltet kennzeichnen


def _ts(iso: str) -> datetime:
    try:
        dt = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


MONATE = {}
for _n, _names in enumerate(["jan januar january", "feb februar february", "mär märz mar march", "apr april", "mai may",
                             "jun juni june", "jul juli july", "aug august", "sep sept september", "okt oct oktober october",
                             "nov november", "dez dec dezember december"], 1):
    for _name in _names.split():
        MONATE[_name] = _n


def period_end(text: str) -> str:
    """Ende eines genannten Zeitraums als ISO-Datum: "Q2 2027" -> 2027-06-30, "H1 2027" -> 2027-06-30,
    "Juni 2027" -> 2027-06-30, "2026" -> 2026-12-31. Nicht lesbar: leer."""
    low = (text or "").lower()
    year = re.search(r"\b(20\d\d)\b", low)
    if not year:
        return ""
    y = int(year.group(1))
    q = re.search(r"\bq([1-4])\b", low)
    h = re.search(r"\bh([12])\b", low)
    month = next((n for k, n in MONATE.items() if re.search(rf"\b{k}\b", low)), None)
    m = 3 * int(q.group(1)) if q else 6 * int(h.group(1)) if h else month or 12
    last = (datetime(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).strftime("%Y-%m-%d")
    return last


def _mentions_company(title: str, key: str) -> bool:
    low = (title or "").lower()
    return bool(key) and all(re.search(rf"\b{re.escape(tok)}\b", low) for tok in key.split())


def traded(row: dict, listings: dict) -> bool:
    """Handelt die Aktie? OTC-Mäntel zählen nicht; ohne Börse steht nur ein reserviertes Kürzel (SPAC-Fusion, verschobener
    Börsengang), solange die Liste überhaupt Börsen angibt."""
    boerse = str(row.get("boerse", "")).upper()
    return boerse != "OTC" and (bool(boerse) or not (listings.get("sec") or {}).get("mit_boerse"))


def names_match(name: str, sec_name: str) -> bool:
    """Gleiche Firma? "Supermicro" ~ "Super Micro Computer", "AMD" ~ "Advanced Micro Devices", "Ondas" ~ "Ondas Holdings".
    Kurze Namen nur über die Abkürzung (sonst passt "TAE" in fast alles)."""
    mine = entities.compact(entities.canonical_key(name)) or entities.compact(name.lower())
    words = [t for t in entities.tokens(sec_name) if t not in entities.LEGAL]
    if not mine:
        return False
    if mine == "".join(w[0] for w in words if w not in ("and", "of", "the")) or (words and words[0] == mine):
        return True
    # ganze Wörter von vorn: "supermicro" = "super" + "micro", aber "kara" ≠ "karat"
    return any(mine == "".join(words[:n]) for n in range(1, len(words) + 1))


def listing_evidence(key: str, name: str, ticker: str, listings: dict, aliases=()) -> dict | None:
    """Stärkster Beleg zu IPO/Börsennotierung aus den kostenlosen Listen: {"status", "quelle", "ticker", ...}."""
    best = None
    for r in (listings.get("nasdaq") or {}).get("zeilen", []):
        if r["key"] != key and not (ticker and r["ticker"] == ticker):
            continue
        order = {"erfolgt": 3, "bevorstehend": 2, "beantragt": 1, "zurueckgezogen": 0}
        cur = {"status": r["status"], "quelle": f"{r.get('kalender', 'Nasdaq').lower()}_ipo_kalender", "ticker": r["ticker"], "datum": r["datum"],
               "preis": r["preis"], "boerse": r["boerse"], "gefunden_als": r["name"]}
        if best is None or (order[r["status"]], r["datum"]) > (order[best["status"]], best["datum"]):
            best = cur
    if best and best["status"] == "erfolgt":
        return best
    index = (listings.get("sec") or {}).get("index", {})
    # Kürzel aus der Bewertung: zählt, wenn die SEC es kennt UND der Name dort passt (sonst zufälliges fremdes Kürzel)
    base = (ticker or "").split(".")[0].upper()
    by_ticker = next((r for r in index.values() if base and r["ticker"] == base), None)
    if by_ticker and traded(by_ticker, listings) and names_match(name, by_ticker["name"]):
        return {"status": "erfolgt", "quelle": "sec_tickerliste", "ticker": ticker, "datum": "", "preis": "",
                "boerse": by_ticker.get("boerse", ""), "gefunden_als": by_ticker["name"]}
    # SEC-Name kann anders lauten ("SpaceX" = "Space Exploration Technologies"): Aliase aus config.yaml mitprüfen
    hit = next((index[k] for k in [key, *(entities.canonical_key(a) for a in aliases)] if k in index), None)
    # OTC-Mäntel und sehr kurze Namen sind zu unsicher (zufällige Namensgleichheit mit einem Startup)
    if hit and len(entities.compact(key)) >= 4 and traded(hit, listings):
        return {"status": "erfolgt", "quelle": "sec_tickerliste", "ticker": hit["ticker"], "datum": "", "preis": "",
                "boerse": hit.get("boerse", ""), "gefunden_als": hit["name"]}
    return best


def filing_evidence(entry: dict | None) -> dict | None:
    """IPO-Beleg aus den eigenen SEC-Meldungen der Firma (ole/events.py): 424B4 = Preis festgelegt, Börsengang erfolgt;
    RW = Registrierung zurückgezogen. Die neueste der beiden Meldungen zählt."""
    for e in (entry or {}).get("ereignisse") or []:  # neueste zuerst
        if e.get("form") == "424B4":
            return {"status": "erfolgt", "quelle": "sec_424b4", "datum": e["datum"], "url": e.get("url", "")}
        if e.get("form") == "RW":
            return {"status": "zurueckgezogen", "quelle": "sec_rw", "datum": e["datum"], "url": e.get("url", "")}
    return None


def ticker_known(ticker: str, listings: dict) -> bool | None:
    """Gibt es das Börsenkürzel wirklich? True/False nur, wenn die SEC-Liste geladen ist und es ein US-Kürzel ist
    (Kürzel mit Börsen-Endung wie ".HE" oder ".NS" kann sie nicht prüfen -> None)."""
    sec = listings.get("sec") or {}
    if not ticker:
        return None
    if any(r["ticker"] == ticker for r in (listings.get("nasdaq") or {}).get("zeilen", [])):
        return True
    if not sec.get("ok") or "." in ticker:
        return None
    all_tickers = sec.get("tickers") or [v["ticker"] for v in sec.get("index", {}).values()]
    return ticker in set(all_tickers)


def pick_ticker(name: str, candidates: list, listings: dict) -> str:
    """Das neueste genannte Kürzel. Kennt die SEC es nicht, zählt ein anderes genanntes, das dort zu dieser Firma gehört
    (LIS Technologies: einmal als "LIST" gemeldet, richtig ist "LIS")."""
    found = [t for t in candidates if t]
    if not found or ticker_known(found[0], listings) is not False:
        return found[0] if found else ""
    names = (listings.get("sec") or {}).get("namen") or {}
    return next((t for t in found[1:] if t in names and names_match(name, names[t])), found[0])


def sector_pulse(firms: dict, assessments: list[dict], now: datetime) -> dict:
    """Wie heiß ist ein Sektor? Anzahl Firmen, neue Firmen der letzten 7 Tage, Durchschnitts-Score, stärkste Firmen."""
    sectors: dict[str, list[tuple[str, dict]]] = {}
    latest = {}
    for a in sorted(assessments, key=lambda r: r["bewertet_am"]):
        if a.get("ereignis") != "Politik-Signal":
            latest[a.get("firma_key") or a["firma"]] = a
    for key, a in latest.items():
        for sec in a.get("sektoren") or []:
            sectors.setdefault(sec, []).append((key, firms[key]))
    out = {}
    for sec, items in sectors.items():
        top = sorted(items, key=lambda kv: -kv[1]["signal"]["staerke"])[:3]
        out[sec] = {
            "firmen": len(items),
            "neu_7d": sum(1 for _, f in items if now - _ts(f["erste_meldung"]) <= timedelta(days=7)),
            "durchschnitt_score": round(sum(f["score"] for _, f in items) / len(items)),
            "ipo_aktiv": sum(1 for _, f in items if f["status"] in IPO_OFFEN),
            "staerkste": [{"key": k, "name": f["name"], "staerke": f["signal"]["staerke"]} for k, f in top],
        }
    return out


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
    for an in store.analyses.values():
        if "aktueller_stand_modell" in an:
            an["aktueller_stand"] = an.pop("aktueller_stand_modell")
            if an.pop("ticker_ergaenzt", False):
                an["boersenkuerzel"] = ""
    entities.rename(store, cfg.get("firmen_umbenennen"))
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
        analysis = store.analyses.get(key) or {}
        ticker = pick_ticker(name, [*(r.get("boersenkuerzel") for r in reversed(rows)), analysis.get("boersenkuerzel"),
                                    prev.get("boersenkuerzel")], listings)

        status, quelle, stamp = latest["ereignis"], "bewertung", latest["bewertet_am"]
        if analysis.get("aktueller_stand") and _ts(analysis["analysiert_am"]) >= _ts(latest["bewertet_am"]):
            status, quelle, stamp = analysis["aktueller_stand"], "analyse", analysis["analysiert_am"]

        # Nur "erfolgt" bleibt über Läufe erhalten (klebrig); Termine aus dem Kalender werden jedes Mal neu belegt.
        ipo = dict(prev.get("ipo") or {}) if (prev.get("ipo") or {}).get("status") == "erfolgt" else {}
        if ipo.get("quelle") == "sec_tickerliste" and (listings.get("sec") or {}).get("ok"):
            ipo = {}  # Beleg aus der SEC-Liste wird jeden Lauf neu geprüft (die Liste ist ja da), nicht festgehalten
        ev = listing_evidence(key, name, ticker, listings, (cfg.get("firmen_aliase") or {}).get(key, ()))
        if ev and ev["quelle"] == "sec_tickerliste" and ticker_known(ticker, listings) is False:
            ticker = ev["ticker"]  # Kürzel der KI gibt es nicht (mehr), die SEC nennt das richtige (Fiserv: FI -> FISV)
        ausland = (cfg.get("boersennotiert_ausland") or {}).get(key)
        if ausland and not (ev and ev["status"] == "erfolgt"):  # Nicht-US-Börse: die SEC-Liste kennt sie nicht
            ticker = ausland
            ev = {"status": "erfolgt", "quelle": "liste_ausland", "ticker": ausland, "gefunden_als": name}
        # 424B4/RW gibt es auch bei alten Börsenfirmen (Folgeangebot, Rückzug eines Shelf-Antrags): nur ohne Kürzel ein IPO-Beleg
        sec_ev = None if ticker else filing_evidence((getattr(store, "events", None) or {}).get(key))
        if sec_ev and (not ev or (sec_ev["status"] == "erfolgt" and ev["status"] != "erfolgt")
                       or (sec_ev["status"] == "zurueckgezogen" and ev["status"] in ("beantragt", "bevorstehend"))):
            ev = sec_ev  # eigene SEC-Meldung der Firma (424B4 = Preis festgelegt, RW = zurückgezogen)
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
        fix = (cfg.get("status_manuell") or {}).get(key)
        if fix and fix.get("status") in RANG and ipo.get("status") != "erfolgt":  # nachgeprüft, mit Beleg in config.yaml
            status, quelle, stamp = fix["status"], "manuell", str(fix.get("stand") or now.isoformat(timespec="seconds"))
        # KI sagt "erfolgt", die SEC kennt das Kürzel aber nur ohne Börse (reserviert: SPAC, Antrag): noch nicht gehandelt
        sec = listings.get("sec") or {}
        reserved = next((r for r in (sec.get("index") or {}).values() if ticker and r["ticker"] == ticker.split(".")[0].upper()), None)
        if status == ERFOLGT and ipo.get("status") != "erfolgt" and reserved and sec.get("mit_boerse") and not reserved.get("boerse"):
            status, quelle, stamp = "IPO-Antrag", "sec_tickerliste", now.isoformat(timespec="seconds")
        if ipo.get("ticker") and not ticker:
            ticker = ipo["ticker"]
        # Nur die Analyse sagt "erfolgt", ohne Kürzel und ohne Beleg (Natrium, Hermeus): es gilt der Stand der letzten Meldung
        if status == ERFOLGT and quelle == "analyse" and ipo.get("status") != "erfolgt" and not ticker and latest["ereignis"] != ERFOLGT:
            analysis["aktueller_stand_modell"], analysis["aktueller_stand"] = ERFOLGT, latest["ereignis"]
            status, quelle, stamp = latest["ereignis"], "bewertung", latest["bewertet_am"]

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

        zeitraum = next((r["ipo_zeitraum"] for r in reversed(rows) if r.get("ipo_zeitraum")), "")
        if status == ERFOLGT and analysis and quelle not in ("analyse", "bewertung"):
            # Auch die Analyse zeigt den belegten Stand (das Dashboard bevorzugt aktueller_stand der Analyse)
            if analysis.get("aktueller_stand") != ERFOLGT:
                analysis["aktueller_stand_modell"] = analysis.get("aktueller_stand", "")
                analysis["aktueller_stand"] = ERFOLGT
            if ticker and not analysis.get("boersenkuerzel"):
                analysis["boersenkuerzel"] = ticker
                analysis["ticker_ergaenzt"] = True
        aliases = sorted({r["firma"] for r in rows} - {name} | {a for r in rows for a in r.get("aliase") or []} - {name})[:8]
        registry["firmen"][key] = {
            "name": name,
            "cik": ((getattr(store, "events", None) or {}).get(key) or {}).get("cik") or prev.get("cik"),
            "aliase": aliases,
            "boersenkuerzel": ticker,
            "ticker_belegt": ticker_known(ticker, listings),
            "boersennotiert": ipo.get("status") == "erfolgt" or bool(ticker and latest["ereignis"] == ERFOLGT),
            "score": latest["score"],
            "status": status,
            "status_quelle": quelle,
            "status_stand": stamp,
            "status_geprueft_am": now.isoformat(timespec="seconds"),
            "ipo": ipo,
            "ipo_zeitraum": zeitraum,
            "ipo_zeitraum_bis": period_end(zeitraum),
            "ipo_ueberfaellig": bool(period_end(zeitraum)) and period_end(zeitraum) < now.strftime("%Y-%m-%d")
                                and ipo.get("status") != "erfolgt" and status != ERFOLGT,
            "tage_seit_meldung": (now - _ts(latest["bewertet_am"])).days,
            "ruhend": status in IPO_OFFEN and (now - _ts(latest["bewertet_am"])).days > RUHEND_TAGE,
            "bewertung_mrd_usd": next((r["bewertung_mrd_usd"] for r in reversed(rows) if r.get("bewertung_mrd_usd")), None),
            "finanzierung_mio_usd": next((r["finanzierung_mio_usd"] for r in reversed(rows) if r.get("finanzierung_mio_usd")), None),
            "erste_meldung": rows[0]["bewertet_am"],
            "letzte_meldung": latest["bewertet_am"],
            "meldungen": len(rows),
            "signal": signal(rows, now),
        }

    registry["sektor_puls"] = sector_pulse(registry["firmen"], store.assessments, now)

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
    registry["ticker_namen"] = ticker_names(store, listings, old.get("ticker_namen"))
    store.companies = registry
    return registry


# Fonds und Indizes, die nicht in der SEC-Firmenliste stehen, aber als Vergleich im Chart auftauchen.
FONDS = {"QQQ": "Invesco QQQ (Nasdaq-100)", "SPY": "SPDR S&P 500 ETF", "IWM": "iShares Russell 2000 ETF",
         "DIA": "SPDR Dow Jones ETF", "SMH": "VanEck Halbleiter-ETF", "SOXX": "iShares Halbleiter-ETF",
         "ICLN": "iShares Clean Energy ETF", "TAN": "Invesco Solar ETF", "URA": "Global X Uran-ETF",
         "QTUM": "Defiance Quanten-ETF", "BOTZ": "Global X Robotik & KI ETF", "ARKK": "ARK Innovation ETF",
         "XLK": "Technology Select Sector ETF", "XLE": "Energy Select Sector ETF", "HYDR": "Global X Wasserstoff-ETF"}


def ticker_names(store, listings: dict, old: dict | None) -> dict:
    """Ticker -> Firmenname für alle Ticker in den Analysen (Legende und Tabellen im Dashboard)."""
    wanted = set()
    for an in (store.analyses or {}).values():
        m = an.get("markt") or {}
        wanted |= set(m.get("kennzahlen") or {}) | set(m.get("verlauf") or {}) | set(m.get("nach_boersengang") or {})
        wanted |= {r.get("ticker") for r in (m.get("muster") or {}).get("treffer") or [] if r.get("ticker")}
    sec = (listings or {}).get("sec") or {}
    by_ticker = dict(sec.get("namen") or {})
    if not by_ticker:  # ältere Listen-Struktur ohne "namen"
        for row in (sec.get("index") or {}).values():
            if row.get("ticker"):
                by_ticker.setdefault(row["ticker"].upper(), row.get("name") or "")
    names = dict(old or {})
    for t in wanted:
        name = FONDS.get(t.upper()) or by_ticker.get(t.upper())
        if name:
            names[t] = name.title() if name.isupper() else name  # "NVIDIA CORP" -> "Nvidia Corp"
    return {t: n for t, n in names.items() if t in wanted}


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
