"""Kostenlose, deterministische Belege dafür, ob eine Firma schon an der Börse ist oder ihr IPO terminiert ist.
Keine KI, kein API-Schlüssel:
  - SEC-Tickerliste (alle US-börsennotierten Firmen): https://www.sec.gov/files/company_tickers_exchange.json
  - Nasdaq-IPO-Kalender (erfolgt / bevorstehend / beantragt / zurückgezogen): https://api.nasdaq.com/api/ipo/calendar
Fällt eine Quelle aus, läuft alles weiter (die Quelle meldet dann ok=False im Dashboard-Status)."""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta

from .entities import canonical_key
from .sources import DEFAULT_SEC_UA, _get

SEC_TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
NASDAQ_IPO = "https://api.nasdaq.com/api/ipo/calendar?date={month}"


def parse_sec_tickers(data) -> dict[str, dict]:
    """Normalisierter Firmenname -> {name, ticker, boerse}. Verträgt beide Formate der SEC."""
    rows = []
    if isinstance(data, dict) and "data" in data:  # {"fields": [...], "data": [[cik, name, ticker, exchange], ...]}
        fields = data.get("fields") or ["cik", "name", "ticker", "exchange"]
        rows = [dict(zip(fields, r)) for r in data["data"] if isinstance(r, list)]
    elif isinstance(data, dict):  # {"0": {"cik_str":..., "ticker":..., "title":...}}
        rows = [dict(r, name=r.get("title") or r.get("name")) for r in data.values() if isinstance(r, dict)]
    index: dict[str, dict] = {}
    for r in rows:
        name, ticker = str(r.get("name") or ""), str(r.get("ticker") or "").upper()
        key = canonical_key(name)
        if key and ticker and key not in index:
            index[key] = {"name": name, "ticker": ticker, "boerse": r.get("exchange") or ""}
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


def fetch_listings(cfg: dict, now: datetime) -> dict:
    """{"sec": {"ok", "fehler", "index"}, "nasdaq": {"ok", "fehler", "zeilen"}} – nie eine Ausnahme."""
    lcfg = cfg.get("listen") or {}
    ua = " ".join((os.environ.get("SEC_USER_AGENT") or DEFAULT_SEC_UA).split())
    out = {"sec": {"ok": False, "fehler": "aus", "index": {}}, "nasdaq": {"ok": False, "fehler": "aus", "zeilen": []}}
    if lcfg.get("sec_tickerliste", True):
        try:
            index = parse_sec_tickers(_get(SEC_TICKERS, user_agent=ua, accept="application/json").json())
            out["sec"] = {"ok": bool(index), "fehler": "" if index else "leere Liste", "index": index,
                          "tickers": sorted({v["ticker"] for v in index.values()})}
        except Exception as exc:  # noqa: BLE001
            out["sec"] = {"ok": False, "fehler": str(exc)[:150], "index": {}}
    if lcfg.get("nasdaq_ipo_kalender", True):
        rows, errors = [], []
        months = {(now + timedelta(days=d)).strftime("%Y-%m") for d in (-31, 0, 31)}
        for month in sorted(months):
            try:
                resp = _get(NASDAQ_IPO.format(month=month), accept="application/json, text/plain, */*")
                rows += parse_nasdaq_calendar(resp.json())
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{month}: {str(exc)[:80]}")
        out["nasdaq"] = {"ok": bool(rows) or not errors, "fehler": "; ".join(errors)[:200], "zeilen": rows}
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
