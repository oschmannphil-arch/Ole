"""Staatliche Quellen ohne API-Schlüssel:
  - USAspending.gov: neue Bundesaufträge, Förderungen und Kredite (z. B. DOE-Kredite) an Firmen, nach Stichwörtern
  - Federal Register: amtliche Bekanntmachungen von Energieministerium (DOE), Atomaufsicht (NRC) und
    Handelsministerium (CHIPS, Exportkontrollen), dazu Fristen und Inkrafttreten für den Termin-Kalender
Beide liefern Meldungen für die normale KI-Bewertung. Fehler werden als Status zurückgegeben, nie geworfen."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import feedparser
import requests

from .sources import BROWSER_UA, TIMEOUT, Item, SourceResult, _entry_date, _get, keyword_regex, make_id, strip_html

USASPENDING = "https://api.usaspending.gov/api/v2/search/spending_by_award/"
# USAspending erlaubt pro Anfrage nur Arten aus EINER Gruppe. Kredite haben andere Felder (kein "Award Amount") und
# werden darum nicht abgefragt; große DOE-Kredite kommen über Federal Register und Nachrichten.
AWARD_GROUPS = {
    "Auftrag": ["A", "B", "C", "D"],
    "Förderung": ["02", "03", "04", "05"],
}
AWARD_FIELDS = ["Award ID", "Recipient Name", "Award Amount", "Description", "Awarding Agency", "Awarding Sub Agency",
                "Start Date", "generated_internal_id"]

FEDERAL_REGISTER = "https://www.federalregister.gov/api/v1/documents.json"
FR_FIELDS = ["title", "abstract", "html_url", "publication_date", "agencies", "type", "document_number",
             "effective_on", "comments_close_on"]
FR_TYPES = {"Rule": "Verordnung", "Proposed Rule": "Verordnungsentwurf", "Notice": "Bekanntmachung",
            "Presidential Document": "Präsidialdokument"}


def money(amount: float) -> str:
    if amount >= 1e9:
        return f"{amount / 1e9:.1f} Mrd. $".replace(".", ",")
    if amount >= 1e6:
        return f"{amount / 1e6:.0f} Mio. $"
    return f"{amount:,.0f} $".replace(",", ".")


# ---------- USAspending ----------

def usaspending_request(group_codes: list[str], keywords: list[str], start: str, end: str, min_amount: float) -> dict:
    return {
        "filters": {
            "keywords": keywords,
            "time_period": [{"start_date": start, "end_date": end}],
            "award_type_codes": group_codes,
            "award_amounts": [{"lower_bound": min_amount}],
        },
        "fields": AWARD_FIELDS,
        "page": 1,
        "limit": 100,
        "sort": "Start Date",
        "order": "desc",
        "subawards": False,
    }


def parse_awards(payload: dict, kind: str, new_since: str, min_amount: float, now: datetime) -> list[Item]:
    """Nur NEUE Vergaben (Laufzeitbeginn seit `new_since`): alte Großverträge tauchen sonst mit jeder Änderung wieder auf."""
    items = []
    for r in (payload or {}).get("results") or []:
        if not isinstance(r, dict):
            continue
        recipient = str(r.get("Recipient Name") or "").strip()
        start = str(r.get("Start Date") or "")[:10]
        try:
            amount = float(r.get("Award Amount") or 0)
        except (TypeError, ValueError):
            amount = 0.0
        if not recipient or amount < min_amount or not start or start < new_since:
            continue
        internal = str(r.get("generated_internal_id") or r.get("Award ID") or "")
        agency = " / ".join(x for x in (r.get("Awarding Agency"), r.get("Awarding Sub Agency")) if x)
        desc = re.sub(r"\s+", " ", str(r.get("Description") or "")).strip()
        items.append(Item(
            id=make_id("usaspending", internal or f"{recipient}|{start}|{amount}"),
            source="usaspending",
            title=f"Staats-{kind}: {recipient.title() if recipient.isupper() else recipient} erhält {money(amount)}"
                  + (f" ({agency})" if agency else ""),
            text=f"{kind} der US-Regierung über {money(amount)} an {recipient}, Beginn {start}. Vergeben von: {agency or 'k. A.'}. "
                 f"Beschreibung: {desc[:600]}",
            url=f"https://www.usaspending.gov/award/{internal}" if internal else "https://www.usaspending.gov/",
            published=now.isoformat(timespec="seconds"),  # für uns neu; der Laufzeitbeginn steht im Text
        ))
    return items


def fetch_usaspending(ucfg: dict, now: datetime, post=None) -> SourceResult:
    post = post or (lambda url, body: requests.post(url, json=body, timeout=TIMEOUT,
                                                    headers={"User-Agent": BROWSER_UA, "Accept": "application/json"}))
    keywords = list(ucfg.get("begriffe") or [])
    min_amount = float(ucfg.get("mindestbetrag", 5_000_000))
    end = now.strftime("%Y-%m-%d")
    start = (now - timedelta(days=int(ucfg.get("tage", 7)))).strftime("%Y-%m-%d")
    new_since = (now - timedelta(days=int(ucfg.get("neu_tage", 30)))).strftime("%Y-%m-%d")
    items, errors = [], []
    for kind in ucfg.get("arten") or list(AWARD_GROUPS):
        codes = AWARD_GROUPS.get(kind)
        if not codes or not keywords:
            continue
        try:
            resp = post(USASPENDING, usaspending_request(codes, keywords, start, end, min_amount))
            resp.raise_for_status()
            items += parse_awards(resp.json(), kind, new_since, min_amount, now)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{kind}: {str(exc)[:120]}")
    items = list({it.id: it for it in items}.values())
    return SourceResult("usaspending", bool(items) or not errors, len(items), "; ".join(errors)[:500], items)


# ---------- Federal Register ----------

def parse_federal_register(payload: dict, terms: re.Pattern | None, now: datetime) -> tuple[list[Item], list[dict]]:
    """Meldungen (nur mit Themenbezug) und Termine (Inkrafttreten, Ende der Kommentarfrist) für den Kalender."""
    items, dates = [], []
    today = now.strftime("%Y-%m-%d")
    for d in (payload or {}).get("results") or []:
        if not isinstance(d, dict):
            continue
        title, abstract = str(d.get("title") or "").strip(), re.sub(r"\s+", " ", str(d.get("abstract") or "")).strip()
        if not title or (terms is not None and not terms.search(f"{title} {abstract}")):
            continue
        agencies = [a.get("name") or a.get("raw_name") for a in d.get("agencies") or [] if isinstance(a, dict)]
        agency = ", ".join(a for a in agencies if a)[:120]
        kind = FR_TYPES.get(d.get("type"), d.get("type") or "Dokument")
        number, url = str(d.get("document_number") or title), str(d.get("html_url") or "")
        extra = []
        if d.get("effective_on"):
            extra.append(f"Gilt ab {d['effective_on']}")
        if d.get("comments_close_on"):
            extra.append(f"Stellungnahmen bis {d['comments_close_on']}")
        items.append(Item(
            id=make_id("federal_register", number),
            source="federal_register",
            title=f"{agency or 'US-Behörde'}: {title}"[:300],
            text=f"{kind} im Federal Register ({agency}). {abstract[:900]} {'. '.join(extra)}".strip(),
            url=url,
            published=f"{d.get('publication_date')}T00:00:00+00:00" if d.get("publication_date") else now.isoformat(timespec="seconds"),
        ))
        for field, art in (("effective_on", "Inkrafttreten"), ("comments_close_on", "Kommentarfrist")):
            if d.get(field) and str(d[field]) >= today:
                dates.append({"datum": str(d[field])[:10], "art": "Behördenfrist", "unterart": art, "titel": f"{art}: {title}"[:200],
                              "firma_key": "", "firma": agency or "US-Behörde", "quelle": "Federal Register", "url": url,
                              "dokument": number, "geschaetzt": False})
    return items, dates


def fetch_federal_register(fcfg: dict, now: datetime, get=None) -> SourceResult:
    get = get or (lambda url, params: requests.get(url, params=params, timeout=TIMEOUT,
                                                   headers={"User-Agent": BROWSER_UA, "Accept": "application/json"}))
    since = (now - timedelta(days=int(fcfg.get("tage", 3)))).strftime("%Y-%m-%d")
    items, dates, errors = [], [], []
    for search in fcfg.get("suchen") or []:
        agency, words = search.get("agentur"), search.get("begriffe") or []
        if not agency:
            continue
        params = {"per_page": 100, "order": "newest", "conditions[agencies][]": [agency],
                  "conditions[publication_date][gte]": since, "fields[]": FR_FIELDS}
        try:
            resp = get(FEDERAL_REGISTER, params)
            resp.raise_for_status()
            found, found_dates = parse_federal_register(resp.json(), keyword_regex(words) if words else None, now)
            items += found
            dates += found_dates
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{agency}: {str(exc)[:120]}")
    items = list({it.id: it for it in items}.values())
    result = SourceResult("federal_register", bool(items) or not errors, len(items), "; ".join(errors)[:500], items)
    result.extra["termine"] = dates
    return result


# ---------- Pentagon: tägliche Auftragsliste (alle Aufträge ab 7,5 Mio. $) ----------

def split_awards(text: str) -> list[str]:
    """Die Tagesmeldung ist ein langer Text mit einem Absatz je Auftrag ("Firma, Ort, was awarded $...")."""
    return [p.strip() for p in text.split("\n") if "$" in p and "award" in p.lower() and len(p.strip()) > 80]


def fetch_dod_contracts(urls: list[str], max_days: int = 3) -> SourceResult:
    items, errors = [], []
    for url in urls:
        try:
            feed = feedparser.parse(_get(url).content)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{url}: {str(exc)[:120]}")
            continue
        for e in feed.entries[:max_days]:
            body = strip_html(((e.get("content") or [{}])[0].get("value")) or e.get("summary") or "")
            link, date = e.get("link", ""), _entry_date(e)
            awards = split_awards(body)
            for para in awards:
                items.append(Item(id=make_id("dod_contracts", f"{link}|{para[:160]}"), source="dod_contracts",
                                  title=f"Pentagon-Auftrag: {para[:180]}", text=para[:1500], url=link, published=date))
            if not awards and body:  # Feed liefert nur eine Kurzfassung: dann wenigstens die
                items.append(Item(id=make_id("dod_contracts", link or body[:160]), source="dod_contracts",
                                  title=f"Pentagon-Aufträge: {strip_html(e.get('title', ''))}", text=body[:1500], url=link, published=date))
        if not feed.entries and not errors:
            errors.append(f"{url}: leerer Feed")
    return SourceResult("dod_contracts", bool(items) or not errors, len(items), "; ".join(errors)[:500], items)
