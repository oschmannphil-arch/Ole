"""Kostenlose, deterministische Belege dafür, ob eine Firma schon an der Börse ist oder ihr IPO terminiert ist.
Keine KI, kein API-Schlüssel:
  - SEC-Tickerliste (alle US-börsennotierten Firmen): https://www.sec.gov/files/company_tickers_exchange.json
  - Nasdaq-IPO-Kalender (erfolgt / bevorstehend / beantragt / zurückgezogen): https://api.nasdaq.com/api/ipo/calendar
Fällt eine Quelle aus, läuft alles weiter (die Quelle meldet dann ok=False im Dashboard-Status)."""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta

import requests

from .entities import canonical_key
from .sources import DEFAULT_SEC_UA, Item, SourceResult, _get, keyword_match, make_id

SEC_TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
SEC_TICKERS_FALLBACK = "https://www.sec.gov/files/company_tickers.json"  # ohne Börsenangabe
# Die öffentliche Nasdaq-Schnittstelle antwortet nur auf browserähnliche Anfragen.
NASDAQ_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
NASDAQ_IPO = "https://api.nasdaq.com/api/ipo/calendar?date={month}"


def _sec_rows(data) -> list[dict]:
    """Zeilen der SEC-Liste; verträgt beide Formate der SEC."""
    if isinstance(data, dict) and "data" in data:  # {"fields": [...], "data": [[cik, name, ticker, exchange], ...]}
        fields = data.get("fields") or ["cik", "name", "ticker", "exchange"]
        return [dict(zip(fields, r)) for r in data["data"] if isinstance(r, list)]
    if isinstance(data, dict):  # {"0": {"cik_str":..., "ticker":..., "title":...}}
        return [dict(r, name=r.get("title") or r.get("name")) for r in data.values() if isinstance(r, dict)]
    return []


def sec_ticker_info(data) -> dict[str, dict]:
    """Börsenkürzel -> {name, cik} aus ALLEN Zeilen der SEC-Liste (der Namens-Index unten verliert Kürzel, wenn sich
    zwei Firmennamen gleich normalisieren). Bei mehreren Einträgen gewinnt der an einer echten Börse vor OTC."""
    info: dict[str, tuple[bool, dict]] = {}
    for r in _sec_rows(data):
        ticker, name = str(r.get("ticker") or "").strip().upper(), str(r.get("name") or "").strip()
        if not ticker or not name:
            continue
        otc = str(r.get("exchange") or "").upper() in ("OTC", "")
        try:
            cik = int(r.get("cik") or r.get("cik_str") or 0)
        except (TypeError, ValueError):
            cik = 0
        if ticker not in info or (info[ticker][0] and not otc):
            info[ticker] = (otc, {"name": name, "cik": cik})
    return {t: v for t, (_otc, v) in info.items()}



def parse_sec_tickers(data) -> dict[str, dict]:
    """Normalisierter Firmenname -> {name, ticker, boerse}. Verträgt beide Formate der SEC."""
    rows = _sec_rows(data)
    index: dict[str, dict] = {}
    for r in rows:
        name, ticker = str(r.get("name") or ""), str(r.get("ticker") or "").upper()
        key = canonical_key(name)
        boerse = r.get("exchange") or ""
        old = index.get(key)
        if key and ticker and (old is None or (old["boerse"] in ("", "OTC") and boerse not in ("", "OTC"))):
            index[key] = {"name": name, "ticker": ticker, "boerse": boerse}
    return index


def _rows(section) -> list[dict]:
    """Zeilen eines Abschnitts des Nasdaq-Kalenders (die Verschachtelung wechselt je Abschnitt)."""
    if isinstance(section, list):
        return [r for r in section if isinstance(r, dict)]
    if isinstance(section, dict):
        if isinstance(section.get("rows"), list):
            return [r for r in section["rows"] if isinstance(r, dict)]
        for value in section.values():
            if isinstance(value, dict):
                found = _rows(value)
                if found:
                    return found
    return []


def _us_date(text: str) -> str:
    text = (text or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def parse_nasdaq_calendar(payload: dict) -> list[dict]:
    data = (payload or {}).get("data") or {}
    out = []
    for section, status, date_field in (("priced", "erfolgt", "pricedDate"), ("upcoming", "bevorstehend", "expectedPriceDate"),
                                        ("filed", "beantragt", "filedDate"), ("withdrawn", "zurueckgezogen", "withdrawDate")):
        for r in _rows(data.get(section)):
            name = str(r.get("companyName") or "").strip()
            if not name:
                continue
            out.append({
                "name": name,
                "key": canonical_key(name),
                "ticker": str(r.get("proposedTickerSymbol") or "").strip().upper(),
                "status": status,
                "datum": _us_date(str(r.get(date_field) or "")),
                "preis": str(r.get("proposedSharePrice") or "").strip(),
                "boerse": str(r.get("proposedExchange") or "").strip(),
            })
    return out


_KEIN_IPO = re.compile(r"\b(ETFs?|ETN|Trust|Funds?|SPDR|Portfolio|Acquisition|SPAC|Units?|Warrants?|Rights?)\b", re.I)
_AKTIENART = re.compile(r"\s+(?:Class [A-Z]\b.*|Common (?:Stock|Shares?)|Ordinary Shares?|American Depositary Shares?)\s*$", re.I)


def _yahoo_ipo(now: datetime) -> list[dict]:
    """Zeilen des Yahoo-IPO-Kalenders der nächsten 60 Tage (höchstens 300)."""
    import yfinance as yf

    cal, out = yf.Calendars(start=now, end=now + timedelta(days=60)), []
    for offset in (0, 100, 200):
        df = cal.get_ipo_info_calendar(limit=100, offset=offset)
        out += df.reset_index().to_dict("records")
        if len(df) < 100:
            break
    return out


def parse_yahoo_ipo(records: list[dict], sec_index: dict, now: datetime) -> list[dict]:
    """Nur künftige Börsengänge. Yahoo führt auch ETFs, Mäntel (SPACs) und Firmen, die bloß die Börse wechseln: alle raus.
    Vergangene Einträge bleiben bei Yahoo auf "Expected" stehen und belegen keinen erfolgten Börsengang."""
    listed = {r["ticker"] for r in sec_index.values() if r.get("boerse")}
    out = []
    for r in records:
        name, ticker = str(r.get("Company") or "").strip(), str(r.get("Symbol") or "").strip().upper()
        datum = str(r.get("Date") or "")[:10]
        if str(r.get("Action")) != "Expected" or not name or _KEIN_IPO.search(name) or ticker in listed \
                or not re.fullmatch(r"\d{4}-\d\d-\d\d", datum) or datum < now.strftime("%Y-%m-%d"):
            continue
        name = _AKTIENART.sub("", name)
        out.append({"name": name, "key": canonical_key(name), "ticker": ticker, "status": "bevorstehend", "datum": datum, "preis": "",
                    "boerse": str(r["Exchange"]) if isinstance(r.get("Exchange"), str) else "", "kalender": "Yahoo"})
    return out


def fetch_listings(cfg: dict, now: datetime) -> dict:
    """{"sec": {"ok", "fehler", "index"}, "nasdaq": {"ok", "fehler", "zeilen"}} – nie eine Ausnahme."""
    lcfg = cfg.get("listen") or {}
    ua = " ".join((os.environ.get("SEC_USER_AGENT") or DEFAULT_SEC_UA).split())
    out = {"sec": {"ok": False, "fehler": "aus", "index": {}}, "nasdaq": {"ok": False, "fehler": "aus", "zeilen": []}}
    if lcfg.get("sec_tickerliste", True):
        try:
            try:
                raw = _get(SEC_TICKERS, user_agent=ua, accept="application/json").json()
            except Exception:  # noqa: BLE001 – zweite Liste der SEC mit gleichem Inhalt versuchen
                raw = _get(SEC_TICKERS_FALLBACK, user_agent=ua, accept="application/json").json()
            index, info = parse_sec_tickers(raw), sec_ticker_info(raw)
            out["sec"] = {"ok": bool(index), "fehler": "" if index else "leere Liste", "index": index,
                          "mit_boerse": any(v["boerse"] for v in index.values()),  # Ersatzliste ohne Börsenangabe: False
                          "namen": {t: v["name"] for t, v in info.items()},
                          "ciks": {t: v["cik"] for t, v in info.items() if v["cik"]}, "tickers": sorted(info)}
        except Exception as exc:  # noqa: BLE001
            out["sec"] = {"ok": False, "fehler": str(exc)[:150], "index": {}}
    if lcfg.get("nasdaq_ipo_kalender", True):
        rows, errors = [], []
        months = {(now + timedelta(days=d)).strftime("%Y-%m") for d in (-31, 0, 31)}
        for month in sorted(months):
            try:
                resp = _get(NASDAQ_IPO.format(month=month), user_agent=NASDAQ_UA, accept="application/json, text/plain, */*",
                            headers={"Referer": "https://www.nasdaq.com/", "Origin": "https://www.nasdaq.com"})
                rows += parse_nasdaq_calendar(resp.json())
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{month}: {str(exc)[:80]}")
                if isinstance(exc, (requests.Timeout, requests.ConnectionError)):
                    break  # Server nicht erreichbar: nicht noch zweimal 30 Sekunden warten
        rows = list({(r["key"], r["status"], r["datum"]): r for r in rows}.values())
        out["nasdaq"] = {"ok": bool(rows) or not errors, "fehler": "; ".join(errors)[:200], "zeilen": rows}
        if errors and not rows and lcfg.get("yahoo_ipo_kalender", True):
            try:
                rows = parse_yahoo_ipo(_yahoo_ipo(now), out["sec"]["index"], now)
                out["nasdaq"] = {"ok": True, "fehler": "Nasdaq antwortet nicht, Ersatz: Yahoo (nur künftige Termine)", "zeilen": rows}
            except Exception as exc:  # noqa: BLE001 – dann bleibt der Nasdaq-Fehler stehen
                out["nasdaq"]["fehler"] = f"{out['nasdaq']['fehler']}; Yahoo: {str(exc)[:60]}"
    return out


# Schlagzeilen, die einen BEREITS erfolgten Börsengang belegen (Vergangenheitsform; "set to debut" zählt nicht).
LISTED_HEADLINE = re.compile(
    r"(?:\bdebut(?:s|ed)?\b.{0,40}\b(?:nasdaq|nyse|stock market|trading)\b|\b(?:shares|stock)\b.{0,60}"
    r"\b(?:jump|jumps|jumped|soar|soars|soared|surge|surges|surged|pop|pops|popped|rise|rises|rose|fall|falls|fell|"
    r"slump|slumps|slumped|drop|drops|dropped|climb|climbs|climbed)\b.{0,40}\b(?:debut|trading debut|first day)\b|"
    r"\bbegan trading\b|\bstarted trading\b|\bwent public\b|\bnow public\b|\bpriced (?:its|their) "
    r"(?:initial public offering|ipo)\b|\b(?:completes|completed|closes|closed) (?:its |their )?(?:ipo|initial public offering)\b|"
    r"\brings? (?:the )?(?:opening |closing )?bell\b|\bipo (?:priced|raises|raised)\b|\bmakes? (?:its )?(?:stock market|"
    r"nasdaq|nyse) debut\b|\bfirst day of trading\b)",
    re.I)
PLANNED_HINT = re.compile(r"\b(?:set to|plans? to|expected to|could|may|might|will|aims? to|ahead of|before|prepar\w+|"
                          r"files? for|eyes?|considering|weighs?|reportedly)\b", re.I)


def headline_says_listed(title: str) -> bool:
    """Belegt die Schlagzeile einen erfolgten Börsengang? Vorsichtig: Zukunftsformen ("set to debut") zählen nicht."""
    if not LISTED_HEADLINE.search(title or ""):
        return False
    m = LISTED_HEADLINE.search(title)
    return not PLANNED_HINT.search(title[: m.start()])


# ---------- Nasdaq-IPO-Kalender als Quelle für neue Kandidaten ----------

IPO_URL = {"Nasdaq": "https://www.nasdaq.com/market-activity/ipos", "Yahoo": "https://finance.yahoo.com/calendar/ipo"}
STATUS_TEXT = {"bevorstehend": "IPO angesetzt", "beantragt": "IPO beantragt", "erfolgt": "Börsengang erfolgt (zu Kurs festgelegt)"}


def calendar_items(listings: dict, keywords: list[str], now: datetime) -> list[Item]:
    """IPO-Kalender-Einträge mit Themenbezug (Stichwörter im Firmennamen) als Meldungen. Der Kalender kennt Börsengänge,
    bevor Nachrichten darüber berichten; jede Statusänderung (beantragt -> angesetzt -> erfolgt) ist eine neue Meldung."""
    items = []
    for r in (listings.get("nasdaq") or {}).get("zeilen", []):
        if r["status"] not in STATUS_TEXT or not keyword_match(r["name"], keywords):
            continue
        if r["datum"] and not (now - timedelta(days=7)).strftime("%Y-%m-%d") <= r["datum"] <= (now + timedelta(days=60)).strftime("%Y-%m-%d"):
            continue
        details = ", ".join(x for x in (f"Kürzel {r['ticker']}" if r["ticker"] else "", f"Börse {r['boerse']}" if r["boerse"] else "",
                                        f"Preis/Spanne {r['preis']} USD" if r["preis"] else "",
                                        f"Termin {r['datum']}" if r["datum"] else "") if x)
        items.append(Item(
            id=make_id("nasdaq_ipo", f"{r['key']}|{r['status']}|{r['datum']}"), source="nasdaq_ipo",
            title=f"IPO-Kalender ({r.get('kalender', 'Nasdaq')}): {r['name']} – {STATUS_TEXT[r['status']]}",
            text=f"Der {r.get('kalender', 'Nasdaq')}-IPO-Kalender führt {r['name']} mit Status \"{STATUS_TEXT[r['status']]}\". {details}.",
            url=IPO_URL[r.get("kalender", "Nasdaq")], published=(r["datum"] + "T00:00:00+00:00") if r["datum"] else now.isoformat(timespec="seconds")))
    return items


def calendar_result(listings: dict, cfg: dict, now: datetime) -> SourceResult | None:
    nasdaq = (listings or {}).get("nasdaq")
    if not nasdaq:
        return None
    keywords = (cfg.get("sources", {}).get("edgar") or {}).get("form_d_keywords", [])
    items = calendar_items(listings, keywords, now)
    return SourceResult("nasdaq_ipo", nasdaq.get("ok", False), len(items), nasdaq.get("fehler", ""), items)
