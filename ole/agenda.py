"""Termin-Kalender (data/termine.json), ohne KI-Anfragen:
  - Börsengänge: Termin laut Nasdaq-IPO-Kalender, sonst der genannte Zeitraum ("Q2 2027", geschätzt)
  - Ende der Haltefrist (Lock-up) nach dem Börsengang: üblich 180 Tage (geschätzt; die genaue Frist steht im Prospekt)
  - Quartalszahlen der börsennotierten Firmen (Yahoo Finance, einmal am Tag abgefragt)
  - Behördenfristen aus dem Federal Register: Inkrafttreten und Ende der Kommentarfrist
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from .market import valid_ticker
from .sources import keyword_match

IPO_OFFEN = {"IPO-Gerücht", "IPO geplant", "IPO-Antrag"}


def _day(value) -> str:
    """Datum/Zeitpunkt (date, datetime, pandas.Timestamp, Text) -> YYYY-MM-DD oder leer."""
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        try:
            return value.strftime("%Y-%m-%d")
        except ValueError:
            return ""
    text = str(value)[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def yahoo_earnings(ticker: str) -> str:
    """Nächster Termin für Quartalszahlen laut Yahoo Finance (leer, wenn unbekannt)."""
    import yfinance as yf

    cal = yf.Ticker(ticker).calendar
    if cal is None:
        return ""
    if hasattr(cal, "to_dict") and not isinstance(cal, dict):  # ältere yfinance-Versionen: DataFrame
        cal = {k: list(v.values()) for k, v in cal.to_dict().items()} if hasattr(cal, "columns") else cal.to_dict()
    dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
    if not isinstance(dates, (list, tuple)):
        dates = [dates]
    days = sorted(d for d in (_day(x) for x in dates) if d)
    return days[0] if days else ""


def _entry(datum: str, art: str, titel: str, quelle: str, firma_key: str = "", firma: str = "", url: str = "",
           geschaetzt: bool = False, **extra) -> dict:
    return {"datum": datum, "art": art, "titel": titel, "quelle": quelle, "firma_key": firma_key, "firma": firma,
            "url": url, "geschaetzt": geschaetzt, **extra}


def build(store, cfg: dict, listings: dict, now: datetime, results=None, earnings=yahoo_earnings) -> dict:
    """Baut den Kalender neu und legt ihn in store.agenda ab. Wirft nie (Fehler stehen im Ergebnis)."""
    tcfg = cfg.get("termine") or {}
    agenda = dict(store.agenda or {})
    if not tcfg.get("enabled", True):
        return {"ok": True, "fehler": "aus", "eintraege": 0}
    today = now.strftime("%Y-%m-%d")
    horizon = (now + timedelta(days=int(tcfg.get("horizont_tage", 550)))).strftime("%Y-%m-%d")
    firms = (store.companies or {}).get("firmen") or {}
    by_ticker = {f.get("boersenkuerzel"): k for k, f in firms.items() if f.get("boersenkuerzel")}
    keywords = (cfg.get("sources", {}).get("edgar") or {}).get("form_d_keywords", [])
    entries, errors = [], []

    # 1. Börsengänge mit Termin (Nasdaq)
    for r in (listings or {}).get("nasdaq", {}).get("zeilen", []) or []:
        if r.get("status") != "bevorstehend" or not r.get("datum") or not today <= r["datum"] <= horizon:
            continue
        key = r["key"] if r["key"] in firms else by_ticker.get(r.get("ticker"), "")
        if not key and not keyword_match(r["name"], keywords):
            continue  # Kalender ist voller SPACs und Banken: nur Firmen aus dem Radar oder mit Themenbezug
        details = ", ".join(x for x in (f"Kürzel {r['ticker']}" if r.get("ticker") else "",
                                        f"Spanne {r['preis']} $" if r.get("preis") else "", r.get("boerse") or "") if x)
        entries.append(_entry(r["datum"], "Börsengang", f"Erster Handelstag erwartet{f' ({details})' if details else ''}",
                              "Nasdaq-IPO-Kalender", key, (firms.get(key) or {}).get("name") or r["name"],
                              "https://www.nasdaq.com/market-activity/ipos"))
    dated_ipo = {e["firma_key"] for e in entries if e["firma_key"]}

    # 2. Börsengang im genannten Zeitraum (aus den Meldungen, geschätzt) und Ende der Haltefrist
    lockup_days = int(tcfg.get("lockup_tage", 180))
    for key, f in firms.items():
        if f.get("status") in IPO_OFFEN and not f.get("boersennotiert") and key not in dated_ipo:
            until = f.get("ipo_zeitraum_bis") or ""
            if today <= until <= horizon:
                entries.append(_entry(until, "Börsengang", f"Börsengang erwartet: {f.get('ipo_zeitraum')} (spätestes Datum des Zeitraums)",
                                      "Meldungen", key, f.get("name", key), geschaetzt=True))
        ipo = f.get("ipo") or {}
        first = ipo.get("datum") if ipo.get("status") == "erfolgt" else ""
        if not first and f.get("boersennotiert"):
            own = ((store.analyses.get(key) or {}).get("markt") or {})
            first = ((own.get("kennzahlen") or {}).get(own.get("eigener_ticker") or "") or {}).get("erster_handelstag", "")
        if first and _day(first):
            end = (date.fromisoformat(_day(first)) + timedelta(days=lockup_days)).isoformat()
            if (now - timedelta(days=3)).strftime("%Y-%m-%d") <= end <= horizon:
                entries.append(_entry(end, "Lock-up-Ende", f"Haltefrist der Altaktionäre endet (üblich {lockup_days} Tage nach "
                                      f"dem Börsengang am {_day(first)}) – oft Verkaufsdruck", "berechnet", key, f.get("name", key),
                                      geschaetzt=True))

    # 3. Quartalszahlen (Yahoo, höchstens einmal pro Tag je Ticker)
    cache = dict(agenda.get("quartalszahlen") or {})
    if tcfg.get("quartalszahlen", True):
        every = timedelta(hours=float(tcfg.get("quartalszahlen_alle_stunden", 24)))
        listed = sorted(((k, f) for k, f in firms.items() if f.get("boersennotiert") and valid_ticker(f.get("boersenkuerzel", ""))
                         and f.get("score", 0) >= tcfg.get("min_score", 60)), key=lambda kf: -kf[1].get("score", 0))
        budget = int(tcfg.get("max_abrufe", 15))
        for key, f in listed[: int(tcfg.get("max_firmen", 40))]:
            t = f["boersenkuerzel"]
            c = cache.get(t) or {}
            stale = not c.get("abgerufen_am") or now - datetime.fromisoformat(c["abgerufen_am"]) >= every
            if stale and budget > 0:
                budget -= 1
                try:
                    c = {"datum": earnings(t), "abgerufen_am": now.isoformat(timespec="seconds")}
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{t}: {str(exc)[:60]}")
                    c = dict(c, abgerufen_am=now.isoformat(timespec="seconds"))
                cache[t] = c
            if c.get("datum") and today <= c["datum"] <= horizon:
                entries.append(_entry(c["datum"], "Quartalszahlen", f"Quartalszahlen ({t})", "Yahoo Finance", key,
                                      f.get("name", key), f"https://finance.yahoo.com/quote/{t}"))
        cache = {t: c for t, c in cache.items() if t in {f["boersenkuerzel"] for _k, f in listed}}

    # 4. Behördenfristen (Federal Register): über Läufe hinweg merken, bis das Datum vorbei ist
    fr = {k: v for k, v in (agenda.get("behoerden") or {}).items() if v.get("datum", "") >= today}
    for r in results or []:
        for d in (getattr(r, "extra", None) or {}).get("termine") or []:
            fr[f"{d.get('dokument')}|{d.get('unterart')}"] = d
    entries += [dict(v, firma_key=v.get("firma_key", "")) for v in fr.values() if v.get("datum", "") <= horizon]

    entries = sorted({(e["datum"], e["art"], e["firma_key"] or e["firma"], e["titel"]): e for e in entries}.values(),
                     key=lambda e: (e["datum"], e["art"], e["firma"]))
    store.agenda = {"aktualisiert": now.isoformat(timespec="seconds"), "eintraege": entries,
                    "quartalszahlen": cache, "behoerden": fr}
    return {"ok": not errors, "fehler": "; ".join(errors)[:300], "eintraege": len(entries)}
