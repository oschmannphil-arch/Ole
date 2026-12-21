"""Quellen des Ereigniskalenders. Jede liefert Events im Format von ole/kalender.py; Parser sind getrennt vom Abruf,
damit Tests mit gespeicherten Beispielantworten laufen (tests/fixtures/).

  Quartalszahlen   Yahoo Finance (yfinance): Termin, vor/nach Börse, Konsens EPS/Umsatz, Ist-Werte, Überraschung, Ex-Dividende
  Anhörungen       House: docs.house.gov (Feed je Ausschuss, ohne Key) · Senat: senate.gov (XML, ohne Key)
                   Congress.gov API (Zeugenlisten; Key CONGRESS_API_KEY bzw. DATA_GOV_API_KEY, sonst inaktiv)
                   Google News: Vorschläge für nicht-öffentliche Befragungen (tentativ, unbestätigt)
  Politik          Federal Register: Kommentarfristen und Inkrafttreten, Public Inspection (ohne Key)
  Makro            BLS-Releasekalender (.ics), FRED Release-Termine und Werte (Key FRED_API_KEY, sonst inaktiv),
                   Zentralbanken aus kalender/makro.yaml (gepflegt, mit Quellenlink)
"""

from __future__ import annotations

import html
import math
import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yaml

from .kalender import ROOT, day_of, event, norm, to_utc
from .sources import BROWSER_UA, DEFAULT_SEC_UA, google_news_url, parse_feed, strip_html

TIMEOUT = 30
ET_ZONE = "America/New_York"
MAKRO_YAML = ROOT / "kalender" / "makro.yaml"


class Inactive(Exception):
    """Quelle bewusst aus (z. B. kein API-Key): im Dashboard grau statt rot."""


def request(url: str, params=None, headers=None, tries: int = 3, sleep=time.sleep, get=None):
    """GET mit Wiederholung und wachsender Pause (2 s, 4 s) bei Netzfehlern, 429 und 5xx."""
    get = get or (lambda u, p, h: requests.get(u, params=p, headers=h, timeout=TIMEOUT))
    last = None
    for i in range(tries):
        try:
            resp = get(url, params, {"User-Agent": BROWSER_UA, **(headers or {})})
            if resp.status_code == 429 or resp.status_code >= 500:
                raise RuntimeError(f"HTTP {resp.status_code}")
            resp.raise_for_status()
            return resp
        except Exception as exc:  # noqa: BLE001
            last = exc
            if i < tries - 1:
                sleep(2 ** (i + 1))
    raise last


# ---------- House: docs.house.gov ----------

HOUSE_FEED = "https://docs.house.gov/Committee/RSS.ashx?Code={code}"
_HOUSE_DATE = re.compile(r"Meeting Date:\s*\w+,\s*([A-Za-z]+ \d{1,2}, \d{4})(?:\s+(\d{1,2}:\d{2}\s*[AP]M))?", re.I)
_HOUSE_STATUS = re.compile(r"Status:\s*([A-Za-z ]+?)\s*\)", re.I)
STATUS_MAP = {"scheduled": "confirmed", "rescheduled": "confirmed", "postponed": "postponed", "cancelled": "cancelled",
              "canceled": "cancelled"}


def hearing_subtype(title: str, kind: str = "", classified: bool = False) -> str:
    t = f"{title} {kind}".lower()
    if "business meeting" in t or "markup" in t:
        return "markup"
    if "closed" in t:
        return "classified_briefing" if classified else "closed_hearing"
    return "public_hearing"


def parse_house_feed(xml: str | bytes, code: str, now: datetime, cfg: dict | None = None) -> list[dict]:
    """Ein Ausschuss-Feed -> Anhörungen. Zeiten stehen in Washingtoner Ortszeit."""
    cfg = cfg or {}
    text = xml.decode("utf-8", "replace") if isinstance(xml, bytes) else xml
    m = re.search(r"<title>U\.S\. House of Representatives - (.+?) Meeting Feed</title>", text)
    committee = html.unescape(m.group(1)) if m else code
    since = (now - timedelta(days=int(cfg.get("vergangene_tage", 30)))).strftime("%Y-%m-%d")
    out = []
    for it in parse_feed(text, "house"):
        desc = it.text
        dm = _HOUSE_DATE.search(desc)
        if not dm:
            continue
        day = datetime.strptime(dm.group(1), "%B %d, %Y").strftime("%Y-%m-%d")
        if day < since:
            continue
        clock = datetime.strptime(dm.group(2).upper().replace(" ", ""), "%I:%M%p").strftime("%H:%M") if dm.group(2) else None
        sm = _HOUSE_STATUS.search(desc)
        raw_status = (sm.group(1).strip().lower() if sm else "scheduled")
        sub = desc.split("\n")[0].split("Meeting Date:")[0].strip()
        body = f"House {committee}" + (f" – {sub}" if sub and sub.lower() != committee.lower() else "")
        event_id = (it.url.rsplit("EventID=", 1)[-1] if "EventID=" in it.url else it.id)
        notes = "verlegt (neuer Termin laut Ausschuss)" if raw_status == "rescheduled" else ""
        out.append(event(
            "house", it.title, to_utc(day, clock, ET_ZONE), category="hearing",
            subtype=hearing_subtype(it.title, classified=code in set(cfg.get("klassifiziert", ["IG00"]))),
            body=body, jurisdiction="US", status=STATUS_MAP.get(raw_status, "confirmed"),
            description=re.sub(r"\s*\(Status:.*$", "", desc.replace("\n", " · ")).strip(),
            importance=3 if code in set(cfg.get("wichtig", [])) else 2, source_url=it.url.replace("http://", "https://"),
            notes=notes, key=f"house|{event_id}", extra={"ausschuss_code": code, "status_quelle": raw_status}))
    return out


def fetch_house(cfg: dict, now: datetime, get=None, sleep=time.sleep) -> list[dict]:
    out, errors = [], []
    for code in cfg.get("house_ausschuesse") or []:
        try:
            out += parse_house_feed(request(HOUSE_FEED.format(code=code), get=get, sleep=sleep).text, code, now, cfg)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{code}: {str(exc)[:60]}")
    if errors and not out:
        raise RuntimeError("; ".join(errors))
    return out


# ---------- Senat: senate.gov ----------

SENATE_XML = "https://www.senate.gov/general/committee_schedules/hearings.xml"


def _clock(value: str) -> str | None:
    value = (value or "").strip().upper()
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M%p"):
        try:
            return datetime.strptime(value, fmt).strftime("%H:%M")
        except ValueError:
            pass
    return None


def parse_senate(xml: str | bytes, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or {}
    root = ET.fromstring(xml if isinstance(xml, bytes) else xml.encode("utf-8"))
    out = []
    for m in root.iter("meeting"):
        get = lambda tag: (m.findtext(tag) or "").strip()  # noqa: E731
        matter, day, committee = get("matter"), get("date_iso_8601"), get("committee")
        if not matter or not day or not committee or matter.lower().startswith("no committee hearings"):
            continue
        sub = get("sub_cmte")
        body = ("" if committee.lower().startswith("senate") else "Senate ") + committee + (f" – {sub}" if sub else "")
        code = get("cmte_code")
        out.append(event(
            "senate", matter, to_utc(day, _clock(get("time")), ET_ZONE), category="hearing",
            subtype=hearing_subtype(matter, get("type")), body=body, jurisdiction="US",
            description=" · ".join(x for x in (get("room") and f"Raum {get('room')}", get("type")) if x),
            importance=3 if code[:4].upper() in {c[:4].upper() for c in cfg.get("senate_wichtig", [])} else 2,
            source_url=get("video_url") or "https://www.senate.gov/committees/hearings_meetings.htm",
            key=f"senate|{code}|{day}|{norm(matter)[:60]}", extra={"ausschuss_code": code}))
    return out


def fetch_senate(cfg: dict, now: datetime, get=None, sleep=time.sleep) -> list[dict]:
    return parse_senate(request(SENATE_XML, get=get, sleep=sleep).content, cfg)


# ---------- Congress.gov API (Zeugenlisten) ----------

CONGRESS_API = "https://api.congress.gov/v3"


def congress_number(day: date) -> int:
    """Kongress-Periode: beginnt am 3. Januar ungerader Jahre (119. = 2025/26)."""
    year = day.year - (1 if day.month == 1 and day.day < 3 else 0)
    return (year - 1789) // 2 + 1


def parse_congress_meeting(payload: dict, cfg: dict | None = None) -> dict | None:
    cfg = cfg or {}
    m = (payload or {}).get("committeeMeeting") or {}
    if not m.get("date") or not m.get("title"):
        return None
    chamber = (m.get("chamber") or "").lower()
    committees = [c.get("name", "") for c in m.get("committees") or []]
    body = committees[0] if committees else chamber.title()
    witnesses = [", ".join(x for x in (w.get("name"), w.get("position"), w.get("organization")) if x) for w in m.get("witnesses") or []]
    links = [v.get("url") for v in m.get("videos") or [] if "congress.gov/event" in (v.get("url") or "")]
    eid, congress = m.get("eventId"), m.get("congress")
    url = links[0] if links else f"https://www.congress.gov/event/{congress}th-Congress/{chamber}-event/{eid}"
    title = html.unescape(m["title"]).strip().strip("“”\"")
    codes = {c.get("systemCode", "")[:4].lower() for c in m.get("committees") or []}
    return event(
        "congress", title, m["date"], category="hearing", subtype=hearing_subtype(title, m.get("type", ""),
                                                                                    classified="hlig" in codes or "slin" in codes),
        body=body, jurisdiction="US", status=STATUS_MAP.get((m.get("meetingStatus") or "").lower(), "confirmed"),
        description=" · ".join(x for x in (m.get("type"), " / ".join(committees[1:])) if x), actors=witnesses,
        importance=3 if codes & {c.lower() for c in cfg.get("congress_wichtig", [])} else 2, source_url=url,
        key=f"{chamber}|{eid}" if chamber == "house" else f"congress|{chamber}|{eid}",
        extra={"zeugen": len(witnesses)})


def fetch_congress(cfg: dict, now: datetime, key: str, last: str = "", get=None, sleep=time.sleep) -> list[dict]:
    if not key:
        raise Inactive("kein API-Key: Secret CONGRESS_API_KEY oder DATA_GOV_API_KEY (kostenlos bei api.data.gov)")
    since = last or (now - timedelta(days=int(cfg.get("congress_erstabruf_tage", 21)))).isoformat(timespec="seconds")
    since = datetime.fromisoformat(since).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    congress = congress_number(now.date())
    out, budget = [], int(cfg.get("congress_max_details", 80))
    for chamber in ("house", "senate"):
        resp = request(f"{CONGRESS_API}/committee-meeting/{congress}/{chamber}", get=get, sleep=sleep,
                       params={"api_key": key, "format": "json", "limit": 250, "fromDateTime": since,
                               "toDateTime": now.strftime("%Y-%m-%dT%H:%M:%SZ")})
        for row in resp.json().get("committeeMeetings") or []:
            if budget <= 0:
                break
            budget -= 1
            detail = request(f"{CONGRESS_API}/committee-meeting/{congress}/{chamber}/{row['eventId']}", get=get, sleep=sleep,
                             params={"api_key": key, "format": "json"}).json()
            ev = parse_congress_meeting(detail, cfg)
            if ev and day_of(ev["start"]) >= (now - timedelta(days=30)).strftime("%Y-%m-%d"):
                out.append(ev)
    return out


BILL_PATH = {"HR": "house-bill", "S": "senate-bill", "HRES": "house-resolution", "SRES": "senate-resolution",
             "HJRES": "house-joint-resolution", "SJRES": "senate-joint-resolution", "HCONRES": "house-concurrent-resolution",
             "SCONRES": "senate-concurrent-resolution"}


def profile_terms(profiles: dict) -> re.Pattern | None:
    """Alle Firmennamen und Branchenbegriffe der Profile als ein Suchmuster (ganze Wörter)."""
    # Namen nur aus ausführlichen Profilen: automatische Namen sind oft Alltagswörter ("Conduct" trifft "to conduct a study")
    words = {w for p in profiles.values() for w in [*(p.get("namen", []) if p.get("detailliert", True) else []),
                                                     *(x["wort"] for x in p.get("stichwoerter", []))] if len(w) >= 3}
    return re.compile(r"(?<![\w])(?:" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")(?![\w])", re.I) if words else None


def parse_bills(payload: dict, terms: re.Pattern | None, today: str) -> list[dict]:
    """Gesetzesvorhaben mit Bezug zu einem Profil: letzter Schritt (Überweisung, Abstimmung, Gesetz) als Termin."""
    out = []
    for b in (payload or {}).get("bills") or []:
        title, act = str(b.get("title") or ""), b.get("latestAction") or {}
        day = str(act.get("actionDate") or "")[:10]
        if not day or not terms or not terms.search(title):
            continue
        kind, num, congress = str(b.get("type") or "").upper(), b.get("number"), b.get("congress")
        text = str(act.get("text") or "")
        big = re.search(r"Became Public Law|Passed|Agreed to in (the )?(Senate|House)|Signed by President|Vetoed", text, re.I)
        out.append(event(
            "congress_bills", f"{kind} {num}: {title[:180]} – {text[:120]}", day, category="policy", subtype="bill_action",
            body="US-Kongress", jurisdiction="US", status="done" if day < today else "confirmed", importance=3 if big else 2,
            description=f"Letzter Schritt: {text}", key=f"bill|{congress}|{kind}|{num}|{day}",
            source_url=f"https://www.congress.gov/bill/{congress}th-congress/{BILL_PATH.get(kind, kind.lower())}/{num}",
            extra={"gesetz": f"{kind} {num}"}))
    return out


def fetch_bills(cfg: dict, now: datetime, key: str, profiles: dict, last: str = "", get=None, sleep=time.sleep) -> list[dict]:
    if not key:
        raise Inactive("kein API-Key: Secret DATA_GOV_API_KEY (kostenlos bei api.data.gov)")
    since = last or (now - timedelta(days=int(cfg.get("congress_erstabruf_tage", 21)))).isoformat(timespec="seconds")
    since = datetime.fromisoformat(since).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = request(f"{CONGRESS_API}/bill/{congress_number(now.date())}", get=get, sleep=sleep, params={
        "api_key": key, "format": "json", "limit": 250, "sort": "updateDate+desc", "fromDateTime": since})
    return parse_bills(payload.json(), profile_terms(profiles), now.strftime("%Y-%m-%d"))


# ---------- EU-Parlament: Plenarsitzungen (Open-Data-API) ----------

EP_MEETINGS = "https://data.europarl.europa.eu/api/v2/meetings"


def parse_ep_plenary(payload: dict, today: str) -> list[dict]:
    """Sitzungstage des Plenums (MTG-PL-JJJJ-MM-TT) -> eine Sitzungswoche je zusammenhängender Tagesfolge."""
    days = sorted({str(x.get("activity_date") or "")[:10] for x in (payload or {}).get("data") or []
                   if str(x.get("activity_id", "")).startswith("MTG-PL-") and str(x.get("activity_date") or "")[:10] >= today})
    out, block = [], []
    for d in days + [""]:
        if block and (not d or (date.fromisoformat(d) - date.fromisoformat(block[-1])).days > 1):
            out.append(event("europarl", "Plenartagung des Europäischen Parlaments", block[0], end=block[-1] if len(block) > 1 else "",
                             category="policy", subtype="plenary", body="Europäisches Parlament (Plenum)", jurisdiction="EU",
                             importance=1, source_url="https://www.europarl.europa.eu/plenary/en/home.html", key=f"ep|{block[0]}"))
            block = []
        if d:
            block.append(d)
    return out


def fetch_ep(cfg: dict, now: datetime, get=None, sleep=time.sleep) -> list[dict]:
    out = []
    for year in (now.year, now.year + 1):  # der Plenarkalender des Folgejahres erscheint im Laufe des Jahres
        resp = request(EP_MEETINGS, get=get, sleep=sleep, params={"year": year, "format": "application/ld+json", "limit": 500})
        if resp.status_code == 200 and resp.content:
            out += parse_ep_plenary(resp.json(), now.strftime("%Y-%m-%d"))
    return out


# ---------- Federal Register: Fristen, Inkrafttreten, Public Inspection ----------

FR_DOCS = "https://www.federalregister.gov/api/v1/documents.json"
FR_PI = "https://www.federalregister.gov/api/v1/public-inspection-documents/current.json"
FR_FIELDS = ["title", "abstract", "html_url", "publication_date", "agencies", "type", "document_number",
             "effective_on", "comments_close_on"]


def _skip_title(title: str, cfg: dict) -> bool:
    return any(x.lower() in title.lower() for x in cfg.get("fr_ausschliessen") or [])


def parse_fr_deadlines(payload: dict, today: str, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or {}
    out = []
    for d in (payload or {}).get("results") or []:
        title = str(d.get("title") or "").strip()
        if not title or _skip_title(title, cfg):
            continue
        agencies = [a.get("name") or a.get("raw_name") for a in d.get("agencies") or [] if isinstance(a, dict)]
        body = ", ".join(a for a in agencies if a)[:160] or "US-Behörde"
        for field, subtype, label in (("comments_close_on", "comment_deadline", "Ende der Kommentarfrist"),
                                      ("effective_on", "rule_effective", "Inkrafttreten")):
            day = str(d.get(field) or "")[:10]
            if day and day >= today:
                out.append(event(
                    "federal_register", f"{label}: {title}", day, category="policy", subtype=subtype, body=body,
                    jurisdiction="US", description=re.sub(r"\s+", " ", str(d.get("abstract") or ""))[:900],
                    importance=2, source_url=str(d.get("html_url") or ""), key=f"fr|{d.get('document_number')}|{subtype}",
                    extra={"dokument": d.get("document_number"), "dokumenttyp": d.get("type")}))
    return out


def parse_fr_inspection(payload: dict, agencies: list[str], cfg: dict | None = None) -> list[dict]:
    """Public Inspection: Dokumente, die morgen im Federal Register erscheinen (Vorab-Einblick)."""
    cfg = cfg or {}
    wanted = [a.lower() for a in agencies]
    out = []
    for d in (payload or {}).get("results") or []:
        names = [str(a.get("name") or "") for a in d.get("agencies") or []] or list(d.get("agency_names") or [])
        title = str(d.get("title") or "").strip()
        if not title or _skip_title(title, cfg) or not any(w in n.lower() or n.lower() in w for n in names for w in wanted):
            continue
        day = str(d.get("publication_date") or "")[:10]
        if not day:
            continue
        out.append(event(
            "federal_register", f"Veröffentlichung im Federal Register: {title}", day, category="policy", subtype="publication",
            body=", ".join(names)[:160], jurisdiction="US", importance=1, source_url=str(d.get("html_url") or ""),
            key=f"frpi|{d.get('document_number')}", extra={"dokument": d.get("document_number"), "dokumenttyp": d.get("type")}))
    return out


def fetch_federal_register(cfg: dict, now: datetime, get=None, sleep=time.sleep) -> list[dict]:
    today = now.strftime("%Y-%m-%d")
    slugs = cfg.get("fr_behoerden") or []
    out = []
    for cond in ("comment_date", "effective_date"):
        params = {"per_page": 200, "order": "oldest", f"conditions[{cond}][gte]": today,
                  "conditions[agencies][]": slugs, "fields[]": FR_FIELDS}
        out += parse_fr_deadlines(request(FR_DOCS, params=params, get=get, sleep=sleep).json(), today, cfg)
    try:
        names = [s.replace("-", " ").replace(" department", "") for s in slugs]
        out += parse_fr_inspection(request(FR_PI, get=get, sleep=sleep).json(), names, cfg)
    except Exception:  # noqa: BLE001 – Vorab-Einblick ist nur Zusatz
        pass
    return out


# ---------- Regulations.gov: Kommentarfristen (gleicher Schlüssel wie Federal Register -> wird zusammengeführt) ----------

REGS = "https://api.regulations.gov/v4/documents"
REGS_NAMES = {"BIS": "Commerce Department, Industry and Security Bureau", "NRC": "Nuclear Regulatory Commission",
              "DOE": "Energy Department", "FERC": "Federal Energy Regulatory Commission", "FTC": "Federal Trade Commission",
              "USTR": "Trade Representative, Office of United States", "ATR": "Justice Department, Antitrust Division",
              "DOD": "Defense Department", "BLM": "Interior Department, Land Management Bureau"}  # Namen wie im Federal Register


def parse_regulations(payload: dict, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or {}
    out = []
    for d in (payload or {}).get("data") or []:
        a = d.get("attributes") or {}
        title, end = str(a.get("title") or "").strip(), a.get("commentEndDate")
        if not title or not end or a.get("withdrawn") or _skip_title(title, cfg):
            continue
        # Frist endet um 23:59 Washingtoner Zeit; als Tag zählt der Tag in Washington
        day = datetime.fromisoformat(end.replace("Z", "+00:00")).astimezone(ZoneInfo(ET_ZONE)).strftime("%Y-%m-%d")
        doc = a.get("frDocNum") or d.get("id")
        out.append(event(
            "regulations_gov", f"Ende der Kommentarfrist: {title}", day, category="policy", subtype="comment_deadline",
            body=REGS_NAMES.get(a.get("agencyId"), str(a.get("agencyId") or "")), jurisdiction="US", importance=2,
            source_url=f"https://www.regulations.gov/document/{d.get('id')}",
            key=f"fr|{doc}|comment_deadline" if a.get("frDocNum") else f"regs|{d.get('id')}",
            extra={"dokument": doc, "dokumenttyp": a.get("documentType"), "docket": a.get("docketId")}))
    return out


def fetch_regulations(cfg: dict, now: datetime, key: str, get=None, sleep=time.sleep) -> list[dict]:
    if not key:
        raise Inactive("kein API-Key: Secret DATA_GOV_API_KEY (kostenlos bei api.data.gov)")
    params = {"api_key": key, "filter[commentEndDate][ge]": now.strftime("%Y-%m-%d"), "page[size]": 250, "sort": "commentEndDate",
              "filter[agencyId]": ",".join(cfg.get("regs_behoerden") or [])}
    return parse_regulations(request(REGS, params=params, get=get, sleep=sleep).json(), cfg)


# ---------- Makro: BLS, BEA, FRED, Zentralbanken ----------

BLS_PAGE = "https://www.bls.gov/schedule/news_release/{page}.htm"
BEA_JSON = "https://apps.bea.gov/API/signup/release_dates.json"
_BLS_ROW = re.compile(r"<td>[^<]*</td>\s*<td>\s*([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}), (\d{4})\s*</td>\s*<td>\s*(\d{1,2}:\d{2} [AP]M)\s*</td>")


def parse_bls_page(text: str, spec: dict, today: str) -> list[dict]:
    """Terminseite einer Statistik (reicht bis Ende des Folgejahrs; die Kalenderdatei bls.ics endet am Jahresende)."""
    out = []
    for month, day, year, clock in _BLS_ROW.findall(text):
        d = date(int(year), _MONTHS[month.lower()], int(day)).isoformat()
        if d >= today:
            at = datetime.strptime(clock, "%I:%M %p").strftime("%H:%M")
            out.append(macro_event("bls", spec, to_utc(d, at, ET_ZONE), BLS_PAGE.format(page=spec["bls"])))
    return out


def parse_bea(payload: dict, makro: list[dict], today: str) -> list[dict]:
    """Offizielle Terminliste des Bureau of Economic Analysis (BIP, Konsumausgaben), Zeiten mit UTC-Versatz."""
    out = []
    for spec in [m for m in makro if m.get("bea")]:
        for stamp in sorted(set((payload.get(spec["bea"]) or {}).get("release_dates") or [])):
            if stamp[:10] >= today:
                start = datetime.fromisoformat(stamp).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                out.append(macro_event("bea", spec, start, "https://www.bea.gov/news/schedule"))
    return out


def mark_moved(events: dict, found: list[dict], source: str, today: str) -> None:
    """Steht ein gemerkter Termin nicht mehr in der amtlichen Liste, wurde er verlegt (z. B. Shutdown): als verschoben markieren."""
    last, keys = {}, {e["key"] for e in found}
    for e in found:
        mk = e["extra"]["makro_key"]
        last[mk] = max(last.get(mk, ""), day_of(e["start"]))
    for e in events.values():
        mk = (e.get("extra") or {}).get("makro_key")
        if e["source"] == source and e["status"] == "confirmed" and today <= day_of(e["start"]) <= last.get(mk, "") \
                and not keys & set(e.get("keys") or [e.get("key")]):
            e["status"], e["notes"] = "postponed", "Steht nicht mehr in der amtlichen Terminliste (verlegt)."


def macro_event(source: str, spec: dict, start: str, url: str, status: str = "confirmed") -> dict:
    day = start[:10]
    return event(source, spec["titel"], start, category="macro", subtype=spec.get("art", ""), body=spec.get("gremium", ""),
                 jurisdiction=spec.get("land", "US"), status=status, importance=spec.get("wichtigkeit", 2), source_url=url,
                 description=spec.get("beschreibung", ""), notes=spec.get("hinweis", ""),
                 key=f"makro|{spec['key']}|{day}", serie=f"makro|{spec['key']}",
                 extra={"global": bool(spec.get("global")), "makro_key": spec["key"], "einheit": spec.get("einheit", "")})


def fetch_bls(cfg: dict, now: datetime, user_agent: str, events: dict, get=None, sleep=time.sleep) -> list[dict]:
    today, out = now.strftime("%Y-%m-%d"), []
    for spec in [m for m in cfg.get("makro") or [] if m.get("bls")]:
        text = request(BLS_PAGE.format(page=spec["bls"]), headers={"User-Agent": user_agent}, get=get, sleep=sleep).text
        found = parse_bls_page(text, spec, today)
        if not found:  # laut melden statt still ohne Termine weiterlaufen
            raise RuntimeError(f"BLS: keine Termine für {spec['titel']} (Zugriff gesperrt oder Seite geändert?)")
        out += found
    mark_moved(events, out, "bls", today)
    return out


def fetch_bea(cfg: dict, now: datetime, events: dict, get=None, sleep=time.sleep) -> list[dict]:
    today = now.strftime("%Y-%m-%d")
    out = parse_bea(request(BEA_JSON, get=get, sleep=sleep).json(), cfg.get("makro") or [], today)
    if not out:
        raise RuntimeError("BEA: keine künftigen Termine in der Liste")
    mark_moved(events, out, "bea", today)
    return out


FRED = "https://api.stlouisfed.org/fred"


def parse_fred_dates(payload: dict, makro: list[dict], today: str) -> list[dict]:
    wanted = {m["fred"].lower(): m for m in makro if m.get("fred")}
    out = []
    for r in (payload or {}).get("release_dates") or []:
        spec = wanted.get(str(r.get("release_name", "")).lower())
        if spec and str(r.get("date", "")) >= today:
            out.append(macro_event("fred", spec, str(r["date"])[:10],
                                   f"https://fred.stlouisfed.org/releases/calendar?rid={r.get('release_id', '')}"))
    return out


def fred_values(observations: dict) -> tuple[float | None, float | None, str]:
    """(letzter Wert, vorheriger Wert, Stichtag) aus FRED series/observations (neueste zuerst)."""
    vals = [(o.get("date"), o.get("value")) for o in (observations or {}).get("observations") or []]
    nums = [(d, float(v)) for d, v in vals if v not in (None, ".", "")]
    if not nums:
        return None, None, ""
    return nums[0][1], (nums[1][1] if len(nums) > 1 else None), nums[0][0]


def fetch_fred(cfg: dict, now: datetime, key: str, events: dict, get=None, sleep=time.sleep) -> list[dict]:
    if not key:
        raise Inactive("kein API-Key: Secret FRED_API_KEY (kostenlos bei fred.stlouisfed.org)")
    today = now.strftime("%Y-%m-%d")
    makro = cfg.get("makro") or []
    def call(path, **params):
        return request(f"{FRED}/{path}", get=get, sleep=sleep, params={"api_key": key, "file_type": "json", **params}).json()

    # Termine nur für Statistiken, die weder BLS, BEA noch die gepflegte Liste (kalender/makro.yaml) schon liefern
    covered = {(e.get("extra") or {}).get("makro_key") for e in events.values()
               if e["source"] in ("bls", "bea", "makro_liste") and day_of(e["start"]) >= today}
    open_specs = [m for m in makro if m.get("fred") and m["key"] not in covered]
    ids = {r["name"].lower(): r["id"] for r in call("releases", limit=1000).get("releases") or []} if open_specs else {}
    out, missing = [], []
    for spec in open_specs:
        rid = ids.get(spec["fred"].lower())
        if rid is None:
            missing.append(f"„{spec['fred']}“ nicht unter {len(ids)} Veröffentlichungen gefunden")
            continue
        rows = call("release/dates", release_id=rid, sort_order="desc", limit=60,
                    include_release_dates_with_no_data="true").get("release_dates") or []
        found = parse_fred_dates({"release_dates": [dict(r, release_name=spec["fred"]) for r in rows]}, [spec], today)
        if not found:
            missing.append(f"{spec['titel']}: kein künftiger Termin, letzter {rows[0]['date'] if rows else 'keiner'}")
        out += found
    # Vorwert und Ist-Wert je Reihe: einmal abrufen, an die Termine dieser Reihe hängen (vor dem Termin: nur Vorwert)
    for spec in [m for m in makro if m.get("fred_serie")]:
        try:
            obs = request(f"{FRED}/series/observations", get=get, sleep=sleep, params={
                "api_key": key, "file_type": "json", "series_id": spec["fred_serie"], "units": spec.get("fred_einheit", "lin"),
                "sort_order": "desc", "limit": 2}).json()
        except Exception:  # noqa: BLE001
            continue
        latest, before, stamp = fred_values(obs)
        if latest is None:
            continue
        for ev in list(events.values()) + out:
            if ev.get("extra", {}).get("makro_key") != spec["key"]:
                continue
            published = ev["status"] == "done" or day_of(ev["start"]) <= today
            ev["extra"].update({"vorwert": before if published else latest, "ist": latest if published else None,
                                "werte_stand": stamp, "werte_quelle": f"FRED {spec['fred_serie']}"})
    if missing and not out:  # Werte oben sind schon eingetragen; fehlende Termine sichtbar melden statt still 0 Einträge
        raise RuntimeError("FRED: " + "; ".join(missing))
    return out


NBS = "https://www.stats.gov.cn/english/PressRelease/ReleaseCalendar/"
NBS_ROWS = {"purchasing managers": "cn_pmi", "consumer price index": "cn_cpi", "producer price index": "cn_ppi",
            "national economic performance": "cn_wirtschaft"}


def nbs_calendar_links(index_html: str) -> dict[int, str]:
    """Jahr -> Link des "Regular Press Release Calendar of NBS in <Jahr>" von der Übersichtsseite."""
    return {int(y): NBS + href.lstrip("./") for href, y in
            re.findall(r'href="([^"]+)"[^>]*>\s*\d+\.\s*Regular Press Release Calendar of NBS in (\d{4})', index_html)}


def parse_nbs_calendar(page: str, year: int, makro: list[dict], today: str) -> list[dict]:
    """Jahrestabelle des chinesischen Statistikamts: Zeile = Veröffentlichung, Spalten = Monate ("31/Thu"),
    die Zeile darunter nennt die Uhrzeiten (Peking) in derselben Reihenfolge."""
    specs = {m["key"]: m for m in makro}
    cells = lambda row: [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()  # noqa: E731
                         for c in re.findall(r"<t[dh][^>]*>.*?</t[dh]>", row, re.S)]
    rows = [cells(r) for r in re.findall(r"<tr.*?</tr>", page, re.S)]
    out = []
    for i, row in enumerate(rows):
        if len(row) < 14 or not row[0].isdigit():
            continue
        key = next((k for name, k in NBS_ROWS.items() if name in row[1].lower()), None)
        if not key or key not in specs:
            continue
        days = [(month, m.group(1)) for month, c in enumerate(row[2:14], 1) if (m := re.match(r"(\d{1,2})/", c))]
        times = rows[i + 1] if i + 1 < len(rows) and all(re.fullmatch(r"\d{1,2}:\d{2}", c) for c in rows[i + 1]) else []
        for n, (month, day) in enumerate(days):
            iso = f"{year}-{month:02d}-{int(day):02d}"
            if iso >= today:
                clock = times[n] if n < len(times) else None
                ev = macro_event("nbs", specs[key], to_utc(iso, clock, "Asia/Shanghai"), NBS)
                ev["notes"] = "Termine laut NBS vorläufig, können sich verschieben"
                out.append(ev)
    return out


def fetch_nbs(cfg: dict, now: datetime, get=None, sleep=time.sleep) -> list[dict]:
    links = nbs_calendar_links(request(NBS, get=get, sleep=sleep).text)
    out = []
    for year in (now.year, now.year + 1):  # der Kalender fürs Folgejahr erscheint meist Ende Dezember
        if year in links:
            out += parse_nbs_calendar(request(links[year], get=get, sleep=sleep).text, year, cfg.get("makro") or [],
                                      now.strftime("%Y-%m-%d"))
    return out


# ---------- Hauptversammlungen: SEC (DEF 14A nennt das Datum der Versammlung) ----------

def parse_sec_meetings(sub: dict, ticker: str, name: str, today: str) -> list[dict]:
    """data.sec.gov/submissions: bei DEF 14A steht im reportDate das Datum der Hauptversammlung."""
    r = ((sub or {}).get("filings") or {}).get("recent") or {}
    out = []
    for form, filed, meeting, acc, doc in zip(r.get("form", []), r.get("filingDate", []), r.get("reportDate", []),
                                              r.get("accessionNumber", []), r.get("primaryDocument", [])):
        if form != "DEF 14A" or not meeting or meeting < today:
            continue
        cik = str(sub.get("cik", "")).lstrip("0")
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}"
        out.append(event("sec", f"Hauptversammlung {name} ({ticker})", meeting, category="corporate", subtype="agm",
                         description=f"Einladung (DEF 14A) eingereicht am {filed}", importance=2, source_url=url,
                         key=f"agm|{ticker}|{meeting}", extra={"ticker": ticker}))
    return out


def fetch_sec_meetings(profiles: dict, now: datetime, user_agent: str, get=None, sleep=time.sleep) -> list[dict]:
    out, today = [], now.strftime("%Y-%m-%d")
    for p in profiles.values():
        cik = str(p.get("cik") or "").strip()
        if not (p["ticker"] and cik.isdigit()):
            continue
        sub = request(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", headers={"User-Agent": user_agent},
                      get=get, sleep=sleep).json()
        out += parse_sec_meetings(sub, p["ticker"], p["name"], today)
        sleep(0.2)  # SEC: höchstens 10 Anfragen pro Sekunde
    return out


def load_curated(path: Path = MAKRO_YAML) -> list[dict]:
    if not Path(path).exists():
        return []
    return (yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}).get("termine") or []


def rule_dates(rule: str, today: str, months: int = 12) -> list[str]:
    """Termine nach veröffentlichter Regel: "erster_werktag" (Mo–Fr) oder "tag:N" (Tag N, am Wochenende der nächste Montag)
    oder "jaehrlich:MM-TT". Feiertage kennt die Regel nicht – darum sind solche Termine immer vorläufig."""
    start = date.fromisoformat(today)
    out = []
    if rule.startswith("jaehrlich:"):
        mm, dd = (int(x) for x in rule.split(":")[1].split("-"))
        return [d.isoformat() for y in (start.year, start.year + 1) if (d := date(y, mm, dd)) >= start]
    for i in range(months + 1):
        y, m = start.year + (start.month - 1 + i) // 12, (start.month - 1 + i) % 12 + 1
        d = date(y, m, 1) if rule == "erster_werktag" else date(y, m, int(rule.split(":")[1]))
        while d.weekday() >= 5 or (d.month, d.day) in ((1, 1), (12, 25)):  # Wochenende, Neujahr, Weihnachten
            d += timedelta(days=1)
        if d >= start:
            out.append(d.isoformat())
    return out


def curated_macro(entries: list[dict], today: str) -> list[dict]:
    out = []
    for spec in entries:
        if spec.get("regel"):
            spec = {**spec, "status": "tentative", "daten": rule_dates(spec["regel"], today),
                    "hinweis": (spec.get("hinweis", "") + " · " if spec.get("hinweis") else "") + "nach Regel berechnet, unbestätigt"}
        for d in spec.get("daten") or []:
            day = str(d)[:10]
            if day >= today:
                ev = macro_event("makro_liste", spec, to_utc(day, spec.get("uhrzeit"), spec.get("zeitzone", ET_ZONE)),
                                 spec.get("quelle", ""), status=spec.get("status", "confirmed"))
                if spec.get("kategorie"):  # z. B. politische Termine aus derselben Liste
                    ev["category"] = spec["kategorie"]
                if spec.get("dauer_tage"):
                    ev["end"] = (date.fromisoformat(day) + timedelta(days=int(spec["dauer_tage"]) - 1)).isoformat()
                ev["extra"]["stand"] = str(spec.get("stand", ""))
                out.append(ev)
    return out


def countries(profiles: dict) -> set[str]:
    """Länder aus den Profilen (Fertigung und Absatzmärkte): nur dort zählen Wirtschaftsdaten (plus globale Taktgeber)."""
    from .profile import EU
    lands = {x["land"] for p in profiles.values() for x in (p.get("produktion") or []) + (p.get("absatz") or [])}
    return lands | ({"EU"} if lands & EU else set())


def only_relevant_countries(found: list[dict], profiles: dict) -> list[dict]:
    lands = countries(profiles)
    return [e for e in found if e["extra"].get("global") or e["jurisdiction"] in lands]


# ---------- Quartalszahlen: Yahoo Finance ----------

def _nan(x):
    try:
        return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)
    except (TypeError, ValueError):
        return None


def yahoo_details(ticker: str) -> dict:
    """Rohdaten von Yahoo: nächster Termin (+ ob geschätzt), Konsens, Ex-Dividende, letzte Quartale mit Ist-Werten."""
    import yfinance as yf

    t = yf.Ticker(ticker)
    cal = t.calendar or {}
    if hasattr(cal, "to_dict") and not isinstance(cal, dict):
        cal = cal.to_dict()
    rows = []
    try:
        df = t.get_earnings_dates(limit=6)
        for ts, r in (df.iterrows() if df is not None else []):
            rows.append({"zeit": ts.isoformat(), "eps_konsens": _nan(r.get("EPS Estimate")),
                         "eps_ist": _nan(r.get("Reported EPS")), "ueberraschung": _nan(r.get("Surprise(%)"))})
    except Exception:  # noqa: BLE001 – ältere/neuere yfinance-Versionen: dann nur der Kalender
        pass
    revenue = []
    try:  # Ist-Umsatz je Quartal (Quartalsende -> Umsatz); Yahoo liefert keinen historischen Umsatz-Konsens
        q = t.quarterly_income_stmt
        if q is not None and "Total Revenue" in q.index:
            revenue = [(c.strftime("%Y-%m-%d"), _nan(v)) for c, v in q.loc["Total Revenue"].items() if _nan(v) is not None]
    except Exception:  # noqa: BLE001
        pass
    dates = cal.get("Earnings Date") or []
    dates = dates if isinstance(dates, (list, tuple)) else [dates]
    return {"termine": [str(d)[:10] for d in dates if d], "geschaetzt": bool(cal.get("Is Earnings Date Estimate", False)),
            "eps_konsens": _nan(cal.get("Earnings Average")), "umsatz_konsens": _nan(cal.get("Revenue Average")),
            "ex_dividende": str(cal.get("Ex-Dividend Date") or "")[:10], "quartale": rows, "umsatz": revenue}


def _when(iso: str) -> str:
    """Yahoo-Uhrzeit (Ortszeit Börse) -> BMO/AMC. Yahoo nennt meist nur 16:00 oder 08:00 als Richtwert."""
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return ""
    h = dt.hour + dt.minute / 60
    if h == 0:
        return ""
    return "AMC" if h >= 16 else "BMO" if h < 9.5 else "während des Handels"


def _fmt(x: float | None, unit: str = "") -> str:
    if x is None:
        return "?"
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + unit


def earnings_events(ticker: str, name: str, d: dict, now: datetime, keep_days: int = 120) -> list[dict]:
    today = now.strftime("%Y-%m-%d")
    cutoff = (now - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    url = f"https://finance.yahoo.com/quote/{ticker}"
    title = f"Quartalszahlen {name} ({ticker})" if name and name.upper() != ticker else f"Quartalszahlen {ticker}"
    out = []
    by_day = {r["zeit"][:10]: r for r in d.get("quartale") or []}
    upcoming = sorted(x for x in d.get("termine") or [] if x >= today)
    if upcoming:
        day = upcoming[0]
        when = _when((by_day.get(day) or {}).get("zeit", ""))
        konsens = [f"EPS {_fmt(d.get('eps_konsens'), ' $')}" if d.get("eps_konsens") is not None else "",
                   f"Umsatz {_fmt((d.get('umsatz_konsens') or 0) / 1e9, ' Mrd. $')}" if d.get("umsatz_konsens") else ""]
        out.append(event(
            "yahoo", title, day, category="earnings", subtype="earnings", time_known=False,
            status="tentative" if d.get("geschaetzt") else "confirmed",
            description=" · ".join(x for x in [f"Konsens: {', '.join(k for k in konsens if k)}" if any(konsens) else "",
                                               {"AMC": "nach Börsenschluss", "BMO": "vor Börsenbeginn"}.get(when, when),
                                               "Termin geschätzt (vom Unternehmen noch nicht bestätigt)" if d.get("geschaetzt") else ""] if x),
            importance=3, source_url=url, key=f"earnings|{ticker}|{day}", serie=f"earnings|{ticker}", fenster_tage=30,
            extra={"ticker": ticker, "zeitpunkt": when, "eps_konsens": d.get("eps_konsens"), "umsatz_konsens": d.get("umsatz_konsens")}))
    for day, r in sorted(by_day.items()):
        if not (cutoff <= day < today) or r.get("eps_ist") is None:
            continue
        surprise = r.get("ueberraschung")
        # Umsatz des Quartals, das höchstens 100 Tage vor dem Termin endete
        rev = max(((end, v) for end, v in d.get("umsatz") or [] if 0 < (date.fromisoformat(day) - date.fromisoformat(end)).days <= 100),
                  default=(None, None))[1]
        outcome = (f"EPS {_fmt(r['eps_ist'], ' $')} (Konsens {_fmt(r.get('eps_konsens'), ' $')}"
                   + (f", Überraschung {'+' if surprise >= 0 else ''}{_fmt(surprise, ' %')}" if surprise is not None else "") + ")"
                   + (f" · Umsatz {_fmt(rev / 1e9, ' Mrd. $')}" if rev else ""))
        out.append(event(
            "yahoo", title, day, category="earnings", subtype="earnings", time_known=False, status="done", outcome=outcome,
            importance=3, source_url=url, key=f"earnings|{ticker}|{day}", serie=f"earnings|{ticker}", fenster_tage=30,
            extra={"ticker": ticker, "zeitpunkt": _when(r["zeit"]), "eps_konsens": r.get("eps_konsens"),
                   "eps_ist": r["eps_ist"], "ueberraschung": surprise, "umsatz_ist": rev}))
    ex = d.get("ex_dividende") or ""
    if ex and ex >= cutoff:
        out.append(event("yahoo", f"Ex-Dividende {name or ticker} ({ticker})", ex, category="corporate", subtype="ex_dividend",
                         importance=1, source_url=url, key=f"exdiv|{ticker}|{ex}", extra={"ticker": ticker}))
    return out


def fetch_yahoo(state: dict, tickers: list[str], names: dict, now: datetime, cfg: dict, details=yahoo_details,
                sleep=time.sleep) -> list[dict]:
    """Je Kürzel höchstens alle N Stunden (Standard 24), höchstens max_abrufe pro Lauf; der Rest folgt im nächsten Lauf."""
    every = timedelta(hours=float(cfg.get("yahoo_alle_stunden", 24)))
    budget = int(cfg.get("yahoo_max_abrufe", 15))
    out, errors = [], []
    stale = [t for t in tickers if not state.get(t) or now - datetime.fromisoformat(state[t]) >= every]
    for t in stale[:budget]:
        try:
            out += earnings_events(t, names.get(t, ""), details(t), now, int(cfg.get("vergangene_tage", 120)))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{t}: {str(exc)[:60]}")
        state[t] = now.isoformat(timespec="seconds")
        sleep(float(cfg.get("yahoo_pause", 1)))
    if errors and not out and len(errors) == len(stale[:budget]):
        raise RuntimeError("; ".join(errors)[:300])
    return out


# ---------- Vorschläge aus News (nicht-öffentliche Befragungen) ----------

_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?", re.I)
HEARING_WORDS = re.compile(r"\b(testif\w*|testimony|hearing|closed[- ]door|transcribed interview|classified (?:briefing|hearing|session)"
                           r"|deposition|appear before|questioned by|subpoena\w*)\b", re.I)


def news_subtype(text: str) -> str:
    t = text.lower()
    if "classified" in t:
        return "classified_briefing"
    if "closed-door" in t or "closed door" in t or "transcribed interview" in t or "deposition" in t:
        return "closed_door_interview"
    return "public_hearing" if "hearing" in t or "testif" in t else "hearing"


def find_date(text: str, published: str) -> str:
    """Erstes Datum im Text, das nicht vor der Meldung liegt. Fehlt das Jahr, zählt das nächste solche Datum, aber höchstens
    270 Tage voraus: "Dec. 3" in einer Meldung vom 16. Dezember ist ein Rückblick und kein Termin im nächsten Jahr."""
    try:
        pub = datetime.fromisoformat(published.replace("Z", "+00:00")).date()
    except ValueError:
        return ""
    for m in _DATE.finditer(text):
        month, day = _MONTHS[m.group(1)[:3].lower()], int(m.group(2))
        for year in ([int(m.group(3))] if m.group(3) else [pub.year, pub.year + 1]):
            try:
                d = date(year, month, day)
            except ValueError:
                break
            if d >= pub and (m.group(3) or (d - pub).days <= 270):
                return d.isoformat()
    return ""


def news_suggestions(items, profile: dict, existing: dict) -> list[dict]:
    """Meldungen mit Anhörungs-Wort und Datum -> Vorschlag (tentativ, unbestätigt) je Firma, Tag und Format."""
    out: dict[str, dict] = {}
    names = re.compile("|".join(re.escape(n) for n in profile["namen"] + [x["name"] for x in profile.get("personen") or []]), re.I)
    known_days = {day_of(e["start"]) for e in existing.values() if e["category"] == "hearing"
                  and any(a.get("ticker") == profile["ticker"] for a in e.get("affected") or []) and not e.get("vorschlag")}
    for it in items:
        text = f"{it.title}. {it.text}"
        if not HEARING_WORDS.search(text) or not names.search(text):
            continue
        day = find_date(text, it.published)
        if not day or day in known_days:
            continue
        sub = news_subtype(text)
        key = f"news|{profile['ticker']}|{day}|{sub}"
        if key in out:
            out[key]["sources"].append({"source": "google_news", "url": it.url})
            continue
        ev = event("google_news", f"Vorschlag: {strip_html(it.title)[:200]}", day, category="hearing", subtype=sub,
                   jurisdiction="US", status="tentative", description="Aus Nachrichten erkannt, unbestätigt. Bestätigen oder verwerfen: "
                   "python -m ole.kalender_cli bestaetigen|verwerfen <id>", importance=2, source_url=it.url, key=key, vorschlag=True,
                   affected=[{"ticker": profile["ticker"], "firma_key": profile.get("firma_key", ""), "name": profile["name"],
                              "score": 60, "relevance_reason": f"{profile['ticker']} – in Nachrichten genannt (unbestätigt)"}])
        out[key] = ev
    return list(out.values())


def fetch_news(profiles: dict, now: datetime, existing: dict, cfg: dict, fetch_items=None) -> list[dict]:
    def default(q):
        return parse_feed(request(google_news_url(q, int(cfg.get("news_tage", 7)))).content, "google_news")
    fetch_items = fetch_items or default
    out = []
    for p in profiles.values():
        items = []
        for q in p.get("news_suchen") or []:
            try:
                items += fetch_items(q)
            except Exception:  # noqa: BLE001
                continue
        out += news_suggestions(items, p, existing)
    return out


# ---------- Politik-Entscheidungen aus Nachrichten (Länder und Behörden ohne API) ----------

DECISION_WORDS = re.compile(r"\b(decid\w+|decision|approv\w+|fine[sd]?|ban\w*|impos\w+|sanction\w*|tariff\w*|export control\w*|"
                            r"license\w*|investigat\w+|probe|ruling|blocks?|restrict\w*|announc\w+)\b", re.I)


def policy_news(items, body: str, land: str, terms: re.Pattern | None, now: datetime, must: str = "") -> list[dict]:
    """Meldung über eine Entscheidung (Wort wie "approves", "fines", "export control") mit Profil-Bezug -> Politik-Termin.
    Nennt die Meldung ein künftiges Datum (Frist, Inkrafttreten), zählt dieses (vorläufig), sonst der Tag der Meldung."""
    from .kalender import similarity

    out: dict[str, dict] = {}
    need = re.compile(must, re.I) if must else None
    for it in items:
        text = f"{it.title}. {it.text}"
        if not terms or not terms.search(text) or not DECISION_WORDS.search(text) or (need and not need.search(text)):
            continue  # need: die Behörde selbst muss genannt sein, sonst gehört die Meldung nicht zu dieser Suche
        future = find_date(text, it.published)
        day = future or str(it.published)[:10]
        if not day:
            continue
        title = re.sub(r"\s+-\s+[^-]{2,40}$", "", strip_html(it.title))  # " - Medium" am Ende weg
        same = next((e for e in out.values() if e["start"] == day and similarity(e["title"], title) >= 0.3), None)
        if same:  # dieselbe Nachricht aus einem anderen Medium: nur als weitere Quelle
            same["sources"].append({"source": "politik_news", "url": it.url})
            continue
        key = f"politik|{norm(body)}|{day}|{norm(title)[:60]}"
        out[key] = event("politik_news", title[:220], day, category="policy", subtype="decision", body=body,
                         jurisdiction=land, status="tentative" if future else "done", importance=2, source_url=it.url,
                         description="Aus Nachrichten erkannt" + (" (genanntes künftiges Datum)" if future else " (Tag der Meldung)"),
                         key=key, vorschlag=bool(future))
    return list(out.values())


_STORY_SYNONYMS = {"probe": "investi", "investigate": "investi", "reviews": "weigh", "review": "weigh", "studies": "weigh", "weighs": "weigh"}
_STORY_STOP = set("the of on and a an to for in at with over as after by from its amid new will other us taiwan taiwanese china "
                  "chinese eu european commission korea korean japan japanese dutch netherlands".split())


def _stems(title: str) -> set[str]:
    return {_STORY_SYNONYMS.get(w, w)[:7].rstrip("s") for w in re.findall(r"[a-z0-9]+", title.lower())
            if len(w) > 1 and w not in _STORY_STOP}


def same_story(a: dict, b: dict) -> bool:
    """Dieselbe Nachricht in anderen Worten: gleiche Behörde, höchstens 5 Tage auseinander, mindestens 3 gemeinsame Wortstämme."""
    if a["body"] != b["body"] or a["status"] != b["status"] or \
            abs((date.fromisoformat(day_of(a["start"])) - date.fromisoformat(day_of(b["start"]))).days) > 5:
        return False
    x, y = _stems(a["title"]), _stems(b["title"])
    return x == y or (len(x & y) >= 3 and len(x & y) / min(len(x), len(y)) >= 0.4)


def merge_stories(events: dict, found: list[dict]) -> list[dict]:
    """Fasst gleiche Politik-Meldungen zusammen, auch schon gespeicherte. Die früheste bleibt, die anderen werden ihre Quellen."""
    kept: list[dict] = []

    def absorb(ev):
        old = next((k for k in kept if same_story(k, ev)), None)
        if old is None:
            kept.append(ev)
            return False
        known = {x["url"] for x in old["sources"]}
        old["sources"] += [x for x in ev["sources"] if x["url"] not in known]
        return True

    stored = [e for e in events.values() if e["source"] == "politik_news"]
    for ev in sorted(stored, key=lambda e: (e["start"], e["title"])):
        if absorb(ev):
            del events[ev["id"]]
    return [ev for ev in sorted(found, key=lambda e: (e["start"], e["title"])) if not absorb(ev)]


def fetch_policy_news(cfg: dict, now: datetime, profiles: dict, events: dict, fetch_items=None) -> list[dict]:
    def default(q):
        return parse_feed(request(google_news_url(q, int(cfg.get("news_tage", 7)))).content, "google_news")
    fetch_items = fetch_items or default
    terms, out = profile_terms(profiles), []
    for src in cfg.get("politik_suchen") or []:
        try:
            out += policy_news(fetch_items(src["suche"]), src["gremium"], src["land"], terms, now, src.get("muss", ""))
        except Exception:  # noqa: BLE001 – eine Suche darf die anderen nicht stoppen
            continue
    return merge_stories(events, out)


# ---------- Zusammenstellung ----------

def default_fetchers(cfg: dict, env, store, data: dict) -> dict:
    """name -> (Abrufintervall in Stunden, Funktion(now, events, profiles) -> Events | None wenn inaktiv)."""
    from .profile import earnings_tickers

    kcfg = cfg.get("kalender") or {}
    q = kcfg.get("quellen") or {}
    hours = lambda name, default=24: float((q.get(name) or {}).get("alle_stunden", default))  # noqa: E731
    on = lambda name: (q.get(name) or {}).get("aktiv", True)  # noqa: E731
    congress_key = env.get("CONGRESS_API_KEY") or env.get("DATA_GOV_API_KEY") or ""
    fred_key = env.get("FRED_API_KEY") or ""
    ua = " ".join((env.get("SEC_USER_AGENT") or DEFAULT_SEC_UA).split())  # Zeilenumbrüche aus der Repo-Variable entfernen
    agenda = getattr(store, "agenda", None) or {}
    out = {}

    def yahoo(now, events, profiles):
        names = {p["ticker"]: p["name"] for p in profiles.values() if p["ticker"]}
        return fetch_yahoo(data.setdefault("yahoo_stand", {}), earnings_tickers(profiles), names, now, kcfg)

    def agenda_events(now, events, profiles):
        """Termine des bisherigen Kalenders (Börsengänge, Lock-up-Ende) übernehmen."""
        found = []
        firms = ((getattr(store, "companies", None) or {}).get("firmen")) or {}
        for e in agenda.get("eintraege") or []:
            if e.get("art") not in ("Börsengang", "Lock-up-Ende") or not e.get("datum"):
                continue
            ticker = ((firms.get(e.get("firma_key")) or {}).get("boersenkuerzel") or "") if e.get("firma_key") else ""
            found.append(event(
                "termine", f"{e['art']}: {e.get('firma', '')}", e["datum"], category="corporate",
                subtype="ipo" if e["art"] == "Börsengang" else "lockup_end", description=e.get("titel", ""),
                status="tentative" if e.get("geschaetzt") else "confirmed", importance=2, source_url=e.get("url", ""),
                key=f"agenda|{e['art']}|{e.get('firma_key') or e.get('firma')}", serie=f"agenda|{e['art']}|{e.get('firma_key') or e.get('firma')}",
                fenster_tage=400, affected=[{"ticker": ticker, "firma_key": e.get("firma_key", ""), "name": e.get("firma", ""), "score": 100,
                                             "relevance_reason": f"{e.get('firma', '')} – eigener Termin ({e['art']}, Quelle: {e.get('quelle', '')})"}]
                if e.get("firma_key") else []))
        return found

    out["termine"] = (1, agenda_events)
    if on("yahoo"):
        out["yahoo"] = (0, yahoo)  # Takt steuert fetch_yahoo je Kürzel
    if on("house"):
        out["house"] = (hours("house"), lambda now, ev, pr: fetch_house(kcfg, now))
    if on("senate"):
        out["senate"] = (hours("senate"), lambda now, ev, pr: fetch_senate(kcfg, now))
    if on("congress"):
        out["congress"] = (hours("congress"), (lambda now, ev, pr: fetch_congress(
            kcfg, now, congress_key, ((data.get("quellen") or {}).get("congress") or {}).get("abgerufen_am", ""))) if congress_key else None)
    if on("congress_bills"):
        out["congress_bills"] = (hours("congress_bills"), (lambda now, ev, pr: fetch_bills(
            kcfg, now, congress_key, pr, ((data.get("quellen") or {}).get("congress_bills") or {}).get("abgerufen_am", "")))
            if congress_key else None)
    if on("regulations_gov"):
        out["regulations_gov"] = (hours("regulations_gov"), (lambda now, ev, pr: fetch_regulations(kcfg, now, congress_key))
                                  if congress_key else None)
    if on("federal_register"):
        out["federal_register"] = (hours("federal_register"), lambda now, ev, pr: fetch_federal_register(kcfg, now))
    if on("bls"):
        out["bls"] = (hours("bls"), lambda now, ev, pr: only_relevant_countries(fetch_bls(kcfg, now, ua, ev), pr))
    if on("bea"):
        out["bea"] = (hours("bea"), lambda now, ev, pr: only_relevant_countries(fetch_bea(kcfg, now, ev), pr))
    if on("makro_liste"):
        out["makro_liste"] = (hours("makro_liste"), lambda now, ev, pr: only_relevant_countries(
            curated_macro(load_curated(), now.strftime("%Y-%m-%d")), pr))
    if on("fred"):
        out["fred"] = (hours("fred"), (lambda now, ev, pr: only_relevant_countries(fetch_fred(kcfg, now, fred_key, ev), pr))
                       if fred_key else None)
    if on("europarl"):
        out["europarl"] = (hours("europarl"), lambda now, ev, pr: fetch_ep(kcfg, now))
    if on("nbs"):
        out["nbs"] = (hours("nbs"), lambda now, ev, pr: only_relevant_countries(fetch_nbs(kcfg, now), pr))
    if on("sec"):
        out["sec"] = (hours("sec"), lambda now, ev, pr: fetch_sec_meetings(pr, now, ua))
    if on("politik_news"):
        out["politik_news"] = (hours("politik_news"), lambda now, ev, pr: fetch_policy_news(kcfg, now, pr, ev))
    if on("news"):
        out["news"] = (hours("news"), lambda now, ev, pr: fetch_news(pr, now, ev, kcfg))
    return out
