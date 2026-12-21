"""Quellen abrufen: SEC EDGAR, whitehouse.gov, Truth Social, Google News.

Jede Quelle liefert eine Liste von Items. Fehler werden nicht geworfen,
sondern als Status zurückgegeben, damit eine kaputte Quelle den Lauf nicht stoppt.
"""

from __future__ import annotations

import hashlib
import html
import os
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from dataclasses import asdict, dataclass, field
from urllib.parse import quote_plus

import feedparser
import requests

TIMEOUT = 30
BROWSER_UA = "Mozilla/5.0 (compatible; ole-monitor/1.0; +https://github.com)"
# Die SEC verlangt einen User-Agent mit Kontaktangabe. Im Repo als Variable SEC_USER_AGENT setzen.
DEFAULT_SEC_UA = "ole-monitor admin@example.com"

# Reihenfolge = Priorität, falls das Gemini-Kontingent nicht für alles reicht.
SOURCE_PRIORITY = ["edgar_ipo", "nasdaq_ipo", "pressemitteilungen", "whitehouse",
                   "federal_register", "behoerden_news", "truth_social", "startup_news", "bluesky", "google_news", "edgar_form_d"]


@dataclass
class Item:
    id: str
    source: str
    title: str
    text: str
    url: str
    published: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SourceResult:
    name: str
    ok: bool
    count: int = 0
    error: str = ""
    items: list[Item] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # Zusatzdaten einer Quelle (z. B. Fristen für den Termin-Kalender)


def make_id(source: str, key: str) -> str:
    return hashlib.sha1(f"{source}|{key}".encode()).hexdigest()[:16]


def strip_html(text: str) -> str:
    text = re.sub(r"<br\s*/?>|</p>", "\n", text or "", flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def _get(url: str, user_agent: str = BROWSER_UA, accept: str = "*/*", headers: dict | None = None) -> requests.Response:
    resp = requests.get(url, headers={"User-Agent": user_agent, "Accept": accept, **(headers or {})}, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp


def to_iso(value: str) -> str:
    """Datum aus RSS (RFC 822) oder API (ISO 8601) einheitlich als ISO-8601 in UTC. Nicht lesbar: unverändert."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _entry_date(entry) -> str:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed") or entry.get("created_parsed")
    if parsed:
        return datetime(*parsed[:6], tzinfo=timezone.utc).isoformat(timespec="seconds")
    for key in ("published", "updated", "created"):
        if entry.get(key):
            return to_iso(entry[key])
    return ""


def parse_feed(xml: bytes | str, source: str, max_text: int = 2000) -> list[Item]:
    feed = feedparser.parse(xml)
    if feed.bozo and not feed.entries:
        raise ValueError(f"Kein gültiger Feed: {feed.bozo_exception}")
    items = []
    for e in feed.entries:
        key = e.get("id") or e.get("link") or e.get("title", "")
        title = strip_html(e.get("title", ""))
        text = strip_html(e.get("summary", "") or e.get("description", ""))
        items.append(
            Item(
                id=make_id(source, key),
                source=source,
                title=title,
                text=text[:max_text],
                url=e.get("link", ""),
                published=_entry_date(e),
            )
        )
    return items


# ---------- whitehouse.gov ----------

def fetch_whitehouse(urls: list[str]) -> SourceResult:
    return _fetch_feeds("whitehouse", urls)


# ---------- Google News (Ersatz für X) ----------

def google_news_url(query: str, days: int = 2) -> str:
    return f"https://news.google.com/rss/search?q={quote_plus(f'{query} when:{days}d')}&hl=en-US&gl=US&ceid=US:en"


def _news_rows(query: str, days: int) -> list[dict]:
    feed = feedparser.parse(_get(google_news_url(query, days)).content)
    rows = []
    for e in feed.entries:
        title = strip_html(e.get("title", ""))
        if not title:
            continue
        parsed = e.get("published_parsed")
        rows.append({
            "titel": title,
            "quelle": (e.get("source") or {}).get("title", ""),
            "datum": f"{parsed.tm_year:04d}-{parsed.tm_mon:02d}-{parsed.tm_mday:02d}" if parsed else "",
            "url": e.get("link", ""),
        })
    return rows


def fetch_company_news(name: str, ticker: str | None = None, days: int = 7, limit: int = 10, ipo_days: int = 60) -> list[dict]:
    """Aktuelle Schlagzeilen zu einer Firma (Google News, letzte `days` Tage), neueste zuerst. Eine zweite Suche
    "<Name> IPO" über `ipo_days` Tage zeigt auch ältere Börsengang-Berichte (z. B. einen Börsengang vor 3 Wochen).
    Scheitert die zweite Suche, bleiben die normalen Schlagzeilen."""
    rows = _news_rows(f'"{name}"' + (f" OR {ticker}" if ticker else ""), days)
    if ipo_days and ipo_days > days:
        try:
            rows += _news_rows(f'"{name}" IPO', ipo_days)[:5]
        except Exception:  # noqa: BLE001
            pass
    out, seen = [], set()
    for r in sorted(rows, key=lambda r: r["datum"], reverse=True):
        if r["titel"].lower() not in seen:
            seen.add(r["titel"].lower())
            out.append(r)
    return out[:limit]


def fixed_keys(cfg: dict) -> set[str]:
    from .listing import canonical_key
    return {canonical_key(f["firma"]) for f in (cfg.get("feste_firmen") or {}).get("firmen") or []}


def protected_keys(cfg: dict) -> set[str]:
    """Firmenschlüssel, deren Bewertungen und Analysen nie gelöscht werden: feste Firmen und die gesicherte Watchlist."""
    return fixed_keys(cfg) | {str(k).strip() for k in cfg.get("watchlist") or [] if str(k).strip()}


def fixed_firm_result(cfg: dict, assessments: list[dict], now: datetime, news=None) -> SourceResult | None:
    """Neueste Schlagzeilen zu fest beobachteten Firmen, deren letzte Bewertung älter als `stunden` ist. Die KI bekommt
    im Text den Hinweis, dass die Firma fest beobachtet wird (siehe system_prompt)."""
    from .listing import canonical_key
    fcfg = cfg.get("feste_firmen") or {}
    news = news or fetch_company_news
    last: dict[str, str] = {}
    for a in assessments:
        k = a.get("firma_key", "")
        last[k] = max(last.get(k, ""), a.get("bewertet_am", ""))
    cutoff = (now - timedelta(hours=float(fcfg.get("stunden", 20)))).isoformat()
    items, errors = [], []
    for f in fcfg.get("firmen") or []:
        if last.get(canonical_key(f["firma"]), "") >= cutoff:
            continue
        try:
            rows = news(f.get("suche") or f["firma"], None if f.get("suche") else f.get("ticker"), days=2, limit=3, ipo_days=0)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{f['firma']}: {exc}"[:120])
            continue
        hint = f"Fest beobachtete Firma: {f['firma']} ({f.get('ticker', '')}). Meldung zu dieser Firma bewerten."
        # ID mit Datum: bleibt eine Firma unbewertet, kommen dieselben Schlagzeilen am nächsten Tag erneut an die KI
        if not rows:
            continue
        r, more = rows[0], "; ".join(f"{x['titel']} ({x['quelle']})" for x in rows[1:])
        text = f"{hint} Quelle: {r['quelle']}" + (f". Weitere Schlagzeilen: {more}" if more else "")  # zusammen eine Bewertung
        items.append(Item(make_id("feste_firmen", f"{r['url'] or r['titel']}|{now:%Y-%m-%d}"), "google_news", r["titel"],
                          text, r["url"], r["datum"]))
    if not items and not errors:
        return None
    return SourceResult("feste_firmen", not errors, len(items), "; ".join(errors), items)


def fetch_google_news(queries: list[str]) -> SourceResult:
    # Google drosselt schnelle Serien von RSS-Abrufen (429): kurze Pause zwischen den Suchen.
    return _unique_titles(_fetch_feeds("google_news", [google_news_url(q) for q in queries], pause=1.5, max_text=500))


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_FOREIGN = re.compile(r"\b(?:le|la|les|des|du|pour|par|avec|el|los|las|para|por|con|del|su|como|und|der|die|das|für|mit|von|zum|zur|en)\b",
                      re.I)


def translated(title: str) -> bool:
    """Pressemitteilungen gibt es auch übersetzt (FR, ES, DE, ZH ...); jede Fassung zählte sonst als eigener Beleg.
    shortcut: erkennt Fremdsprachen an kleinen Wörtern; englische Titel mit zwei davon ("Banco de la ...") fallen mit raus."""
    return bool(_CJK.search(title)) or len({w.lower() for w in _FOREIGN.findall(title)}) >= 2


def _unique_titles(result: SourceResult) -> SourceResult:
    """Dieselbe Meldung steht oft in mehreren Feeds bzw. Suchen: nach Titel entdoppeln."""
    seen, unique = set(), []
    for item in result.items:
        if item.title.lower() not in seen:
            seen.add(item.title.lower())
            unique.append(item)
    result.items, result.count = unique, len(unique)
    return result


def _fetch_feeds(name: str, urls: list[str], pause: float = 0.0, max_text: int = 2000) -> SourceResult:
    items, errors = [], []
    for n, url in enumerate(urls):
        if n and pause:
            time.sleep(pause)
        for attempt in range(2):
            try:
                items.extend(parse_feed(_get(url).content, name, max_text))
                break
            except requests.HTTPError as exc:  # 429: einmal kurz warten und nochmal
                if attempt == 0 and exc.response is not None and exc.response.status_code == 429:
                    time.sleep(8)
                    continue
                errors.append(f"{url}: {exc}")
                break
            except Exception as exc:  # noqa: BLE001 – jede Quelle darf scheitern
                errors.append(f"{url}: {exc}")
                break
    ok = bool(items) or not errors
    return SourceResult(name, ok, len(items), "; ".join(errors)[:500], items)


# ---------- Bluesky (Suche ohne Konto) ----------

BLUESKY_HOSTS = ["https://api.bsky.app", "https://public.api.bsky.app"]  # öffentliche Suche: der zweite Host liefert teils 403


def parse_bluesky(payload: dict, min_likes: int) -> list[Item]:
    items = []
    for p in (payload or {}).get("posts") or []:
        rec, author = p.get("record") or {}, p.get("author") or {}
        text, handle, uri = str(rec.get("text") or "").strip(), author.get("handle", ""), p.get("uri", "")
        if not text or not uri or (p.get("likeCount") or 0) < min_likes:
            continue
        items.append(Item(id=make_id("bluesky", uri), source="bluesky", title=f"@{handle}: {text[:120]}",
                          text=f"{text[:1000]} ({p.get('likeCount', 0)} Likes, {p.get('repostCount', 0)} Reposts)",
                          url=f"https://bsky.app/profile/{handle}/post/{uri.rsplit('/', 1)[-1]}", published=to_iso(rec.get("createdAt", ""))))
    return items


def fetch_bluesky(bcfg: dict, now: datetime, get=None) -> SourceResult:
    get = get or (lambda url, params: requests.get(url, params=params, timeout=TIMEOUT,
                                                   headers={"User-Agent": BROWSER_UA, "Accept": "application/json"}))
    since = (now - timedelta(days=int(bcfg.get("tage", 2)))).strftime("%Y-%m-%dT%H:%M:%SZ")
    items, errors = [], []
    for q in bcfg.get("suchen") or []:
        params = {"q": q, "limit": 25, "sort": "top", "since": since}
        for host in BLUESKY_HOSTS:
            try:
                resp = get(f"{host}/xrpc/app.bsky.feed.searchPosts", params)
                resp.raise_for_status()
                items += parse_bluesky(resp.json(), int(bcfg.get("min_likes", 5)))
                break
            except Exception as exc:  # noqa: BLE001
                if host == BLUESKY_HOSTS[-1]:
                    errors.append(f"{q}: {str(exc)[:100]}")
    items = list({it.id: it for it in items}.values())
    return SourceResult("bluesky", bool(items) or not errors, len(items), "; ".join(errors)[:500], items)


# ---------- Truth Social ----------

def parse_truth_api(statuses: list[dict]) -> list[Item]:
    items = []
    for s in statuses:
        if s.get("reblog"):
            continue
        text = strip_html(s.get("content", ""))
        if not text:
            continue
        items.append(
            Item(
                id=make_id("truth_social", str(s.get("id"))),
                source="truth_social",
                title=text[:120],
                text=text[:2000],
                url=s.get("url", ""),
                published=to_iso(s.get("created_at", "")),
            )
        )
    return items


def fetch_truth_social(rss_urls: list[str], account_id: str) -> SourceResult:
    result = _fetch_feeds("truth_social", rss_urls)
    if result.items:
        return result
    # Zweiter Weg: öffentliche Schnittstelle von Truth Social.
    api = f"https://truthsocial.com/api/v1/accounts/{account_id}/statuses?exclude_replies=true&limit=40"
    try:
        items = parse_truth_api(_get(api, accept="application/json").json())
        return SourceResult("truth_social", True, len(items), "", items)
    except Exception as exc:  # noqa: BLE001
        error = "; ".join(filter(None, [result.error, f"API: {exc}"]))
        return SourceResult("truth_social", False, 0, error[:500], [])


# ---------- SEC EDGAR ----------

EDGAR_TITLE = re.compile(r"^(?P<form>\S+) - (?P<name>.+?) \((?P<cik>\d+)\) \((?P<role>[^)]+)\)$")


def edgar_url(form: str) -> str:
    return (
        "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
        f"&type={quote_plus(form)}&company=&dateb=&owner=include&start=0&count=100&output=atom"
    )


def keyword_match(name: str, keywords: list[str]) -> bool:
    low = name.lower()
    return any(re.search(rf"\b{re.escape(k.lower())}", low) for k in keywords)


def parse_edgar(xml: bytes | str, form: str, form_d_keywords: list[str]) -> list[Item]:
    items = []
    for item in parse_feed(xml, "edgar"):
        m = EDGAR_TITLE.match(item.title)
        if not m or m["form"] != form or m["role"] != "Filer":
            continue  # z. B. S-1/A (Änderungen) oder Einträge des Filing-Agenten
        name = m["name"].strip()
        if form == "D" and not keyword_match(name, form_d_keywords):
            continue
        label = {
            "S-1": "IPO-Antrag (S-1)",
            "F-1": "IPO-Antrag ausländischer Firma (F-1)",
            "D": "Finanzierungsrunde gemeldet (Form D)",
        }.get(form, form)
        item.source = "edgar_form_d" if form == "D" else "edgar_ipo"
        item.title = f"{label}: {name}"
        item.text = f"SEC-Formular {form} eingereicht von {name} (CIK {m['cik']}). {item.text}"
        items.append(item)
    return items


def fetch_edgar(forms: list[str], form_d_keywords: list[str]) -> SourceResult:
    ua = " ".join((os.environ.get("SEC_USER_AGENT") or DEFAULT_SEC_UA).split())  # Zeilenumbrüche entfernen
    items, errors = [], []
    for form in forms:
        try:
            xml = _get(edgar_url(form), user_agent=ua, accept="application/atom+xml").content
            items.extend(parse_edgar(xml, form, form_d_keywords))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{form}: {exc}")
    ok = bool(items) or not errors
    return SourceResult("edgar", ok, len(items), "; ".join(errors)[:500], items)


# ---------- alle zusammen ----------

def fetch_all(cfg: dict, now: datetime | None = None) -> list[SourceResult]:
    from . import gov  # Staatsaufträge und Bundesregister (eigenes Modul)

    src = cfg["sources"]
    now = now or datetime.now(timezone.utc)
    results = [
        fetch_edgar(src["edgar"]["forms"], src["edgar"].get("form_d_keywords", [])),
        fetch_whitehouse(src["whitehouse"]),
        fetch_truth_social(src["truth_social"].get("rss", []), src["truth_social"]["account_id"]),
        fetch_google_news(src["google_news"]["queries"]),
    ]
    for name in ("startup_news", "pressemitteilungen", "behoerden_news"):  # einfache RSS-Listen aus config.yaml
        if src.get(name):
            results.append(_unique_titles(_fetch_feeds(name, src[name], max_text=1200)))
    if (src.get("bluesky") or {}).get("suchen"):
        results.append(fetch_bluesky(src["bluesky"], now))
    if (src.get("federal_register") or {}).get("enabled", False):
        results.append(gov.fetch_federal_register(src["federal_register"], now))
    return results


def prioritize(items: list[Item]) -> list[Item]:
    rank = {name: i for i, name in enumerate(SOURCE_PRIORITY)}
    return sorted(items, key=lambda it: rank.get(it.source, len(rank)))


# ---------- Vorfilter: kein KI-Aufwand für Altes und Irrelevantes ----------

def item_age_days(item: Item, now: datetime) -> float | None:
    try:
        dt = datetime.fromisoformat(to_iso(item.published))
    except ValueError:
        return None
    return (now - dt).total_seconds() / 86400


def keyword_regex(words: list[str]) -> re.Pattern:
    # Kurze Wörter und Abkürzungen (AI, IPO, CHIPS) nur als ganzes Wort ("AI" soll nicht in "aim"/"airline" treffen),
    # längere als Wortanfang ("invest" trifft investment, investors).
    parts = [rf"{re.escape(w)}\b" if len(w) <= 3 or w.isupper() else re.escape(w) for w in words]
    return re.compile(r"\b(?:" + "|".join(parts) + r")", re.I)


MONEY = re.compile(r"\$\s?\d|\b\d[\d,.]*\s?(?:billion|million|trillion|bn|mn)\b|\b(?:billions?|millions?|trillions?)\b", re.I)
COMPANY_SUFFIX = re.compile(r"\b(?:Inc|Corp|Corporation|Co|LLC|Ltd|Group|Holdings|Technologies|Industries|Systems|Labs)\b\.?")


def _is_signal(text: str, topic: re.Pattern, deal: re.Pattern | None) -> bool:
    """Themenstichwort, ODER Geldbetrag, ODER Firmenzusatz (Inc, Corp ...), ODER Geschäftswort (Deal, Beteiligung ...)."""
    return bool(topic.search(text) or MONEY.search(text) or COMPANY_SUFFIX.search(text) or (deal and deal.search(text)))


def prefilter(items: list[Item], fcfg: dict, now: datetime) -> tuple[list[Item], list[Item]]:
    """Trennt Meldungen in (an die KI, übersprungen). Übersprungen werden zu alte Meldungen (z. B. beim ersten Abruf
    eines Feeds mit Archiv) und Meldungen rauschiger Quellen (Truth Social, Weißes Haus) ohne ein einziges Stichwort
    aus unseren Themen. Das spart Anfragen: ohne relevante neue Meldung wird gar nicht erst bewertet."""
    if not fcfg:
        return list(items), []
    max_age = fcfg.get("max_alter_tage")
    noisy = set(fcfg.get("nur_mit_stichwort", []))
    pattern = keyword_regex(fcfg["stichwoerter"]) if noisy and fcfg.get("stichwoerter") else None
    deal = keyword_regex(fcfg.get("deal_woerter") or []) if pattern is not None and fcfg.get("deal_woerter") else None
    # Quellen, bei denen fast jede Meldung einen Geldbetrag nennt (Finanzierungs-Ticker): nur mit echtem Themenbezug.
    topical = set(fcfg.get("nur_mit_thema", []))
    themes = keyword_regex(fcfg["themen"]) if topical and fcfg.get("themen") else None
    keep, skipped = [], []
    for it in items:
        age = item_age_days(it, now) if max_age else None
        if age is not None and age > max_age:
            skipped.append(it)
        elif themes and it.source in topical and (translated(it.title) or not themes.search(f"{it.title} {it.text}")):
            skipped.append(it)
        elif pattern and it.source in noisy and not _is_signal(f"{it.title} {it.text}", pattern, deal):
            skipped.append(it)
        else:
            keep.append(it)
    return keep, skipped


_OUTLET = re.compile(r"\s+[-–—|]\s+([^-–—|]{2,40})$")


def _title_words(title: str) -> tuple[set[str], str, set[str]]:
    m = _OUTLET.search(title)
    core = title[: m.start()] if m else title
    words = {w for w in re.findall(r"[a-z0-9$%.]{3,}", core.lower())}
    ordered = [w.lower() for w in re.findall(r"\b[A-Z][\w&.-]+", core)]  # Eigennamen: andere Firma = andere Geschichte
    return words, (m.group(1).strip() if m else ""), ordered


def dedupe_similar(items: list[Item], threshold: float = 0.7) -> tuple[list[Item], list[Item]]:
    """Dieselbe Geschichte in mehreren Medien (fast gleiche Schlagzeile) nur einmal an die KI geben. Das spart Tokens
    (und damit Minutenlimits). Die übrigen Medien stehen im Text des behaltenen Eintrags, damit die Mehrfach-Bestätigung
    nicht verloren geht. Gibt (behalten, entfernt) zurück; nur Google-News-Meldungen werden zusammengefasst."""
    kept: list[tuple[Item, set[str], list[str], list[str]]] = []
    dropped: list[Item] = []
    for it in items:
        if it.source != "google_news":
            kept.append((it, set(), [], []))
            continue
        words, outlet, names = _title_words(it.title)
        match = next((k for k in kept if k[1] and words and len(words & k[1]) / len(words | k[1]) >= threshold
                      and names and k[3] and names[0] == k[3][0]
                      and len(set(names) & set(k[3])) / len(set(names) | set(k[3])) >= 0.6), None)
        if match:
            if outlet and outlet not in match[2]:
                match[2].append(outlet)
            dropped.append(it)
        else:
            kept.append((it, words, [], names))
    out = []
    for it, _words, outlets, _names in kept:
        if outlets:
            it.text = f"{it.text}\nAuch gemeldet von: {', '.join(outlets[:6])}".strip()
        out.append(it)
    return out, dropped
