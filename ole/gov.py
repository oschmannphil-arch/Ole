"""Staatliche Quelle ohne API-Schlüssel:
  - Federal Register: amtliche Bekanntmachungen von Energieministerium (DOE), Atomaufsicht (NRC) und
    Handelsministerium (CHIPS, Exportkontrollen), dazu Fristen und Inkrafttreten für den Termin-Kalender
Liefert Meldungen für die normale KI-Bewertung. Fehler werden als Status zurückgegeben, nie geworfen."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

import requests

from .sources import BROWSER_UA, TIMEOUT, Item, SourceResult, keyword_regex, make_id

FEDERAL_REGISTER = "https://www.federalregister.gov/api/v1/documents.json"
FR_FIELDS = ["title", "abstract", "html_url", "publication_date", "agencies", "type", "document_number",
             "effective_on", "comments_close_on"]
FR_TYPES = {"Rule": "Verordnung", "Proposed Rule": "Verordnungsentwurf", "Notice": "Bekanntmachung",
            "Presidential Document": "Präsidialdokument"}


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
