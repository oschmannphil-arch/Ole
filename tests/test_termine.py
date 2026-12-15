"""Neue Quellen (USAspending, Federal Register, Startup-News), SEC-Pflichtmeldungen und Termin-Kalender."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

from ole import agenda, events, gov, main, registry
from ole.sources import Item, prefilter
from ole.store import Store

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


class Resp:
    def __init__(self, data, status=200):
        self.data, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.data


# ---------- USAspending ----------

AWARDS = {"results": [
    {"Award ID": "89243", "Recipient Name": "ATOMIC STARTUP INC", "Award Amount": 45_000_000, "Description": "HALEU fuel line",
     "Awarding Agency": "Department of Energy", "Awarding Sub Agency": "Office of Nuclear Energy", "Start Date": "2026-12-03",
     "generated_internal_id": "CONT_AWD_89243_8900"},
    {"Award ID": "old", "Recipient Name": "UT-BATTELLE LLC", "Award Amount": 9_000_000_000, "Description": "ORNL M&O quantum",
     "Awarding Agency": "Department of Energy", "Start Date": "2000-04-01", "generated_internal_id": "CONT_AWD_OLD"},
    {"Award ID": "small", "Recipient Name": "Small Co", "Award Amount": 50_000, "Start Date": "2026-12-05", "generated_internal_id": "X"},
]}


def test_usaspending_keeps_only_new_large_awards_and_queries_each_group():
    bodies = []

    def post(url, body):
        bodies.append(body)
        return Resp(AWARDS if body["filters"]["award_type_codes"] == ["A", "B", "C", "D"] else {"results": []})

    res = gov.fetch_usaspending({"begriffe": ["HALEU"], "mindestbetrag": 10_000_000}, NOW, post=post)
    assert res.ok and res.count == 1
    it = res.items[0]
    assert it.source == "usaspending" and "Atomic Startup Inc" in it.title and "45 Mio. $" in it.title
    assert it.url.endswith("/award/CONT_AWD_89243_8900")
    assert len(bodies) == 2 and all(b["filters"]["keywords"] == ["HALEU"] for b in bodies)  # Auftrag, Förderung


def test_usaspending_error_is_reported_not_raised():
    res = gov.fetch_usaspending({"begriffe": ["x"]}, NOW, post=lambda url, body: Resp({}, 422))
    assert not res.ok and "HTTP 422" in res.error


# ---------- Federal Register ----------

FR = {"results": [
    {"title": "Construction Permit for Advanced Reactor X", "abstract": "The NRC is issuing ...", "document_number": "2026-123",
     "html_url": "https://www.federalregister.gov/d/2026-123", "publication_date": "2026-12-10", "type": "Notice",
     "agencies": [{"name": "Nuclear Regulatory Commission"}], "effective_on": None, "comments_close_on": "2027-01-15"},
    {"title": "Vogtle Unit 3 license amendment", "abstract": "routine", "document_number": "2026-124",
     "html_url": "https://www.federalregister.gov/d/2026-124", "publication_date": "2026-12-10", "type": "Notice",
     "agencies": [{"name": "Nuclear Regulatory Commission"}]},
]}


def test_federal_register_filters_by_terms_and_collects_deadlines():
    seen = {}

    def get(url, params):
        seen.update(params)
        return Resp(FR)

    res = gov.fetch_federal_register({"tage": 3, "suchen": [{"agentur": "nuclear-regulatory-commission",
                                                              "begriffe": ["advanced reactor"]}]}, NOW, get=get)
    assert res.count == 1 and res.items[0].title.startswith("Nuclear Regulatory Commission: Construction Permit")
    assert seen["conditions[agencies][]"] == ["nuclear-regulatory-commission"] and seen["conditions[publication_date][gte]"] == "2026-12-08"
    (d,) = res.extra["termine"]
    assert d["datum"] == "2027-01-15" and d["art"] == "Behördenfrist" and d["unterart"] == "Kommentarfrist"


def test_startup_news_needs_a_real_topic():
    cfg = {"nur_mit_thema": ["startup_news"], "themen": ["AI", "quantum", "chip"]}
    a = Item("1", "startup_news", "Fintech raises $40M Series B", "payments app", "", NOW.isoformat())
    b = Item("2", "startup_news", "Chipmaker raises $40M", "", "", NOW.isoformat())
    c = Item("3", "startup_news", "Airline startup aims high", "", "", NOW.isoformat())  # "AI" nur als ganzes Wort
    keep, skipped = prefilter([a, b, c], cfg, NOW)
    assert [i.id for i in keep] == ["2"] and {i.id for i in skipped} == {"1", "3"}


# ---------- SEC-Pflichtmeldungen ----------

SUB = {"cik": "1234567", "filings": {"recent": {
    "accessionNumber": ["0001-26-000003", "0001-26-000002", "0001-26-000001", "0001-25-000009", "0001-26-000004"],
    "filingDate": ["2026-12-10", "2026-12-09", "2026-12-01", "2025-01-01", "2026-12-08"],
    "form": ["4", "8-K", "424B4", "8-K", "6-K"],
    "items": ["", "1.01,9.01", "", "2.02", ""],
    "primaryDocument": ["xslF345X05/form4.xml", "ev8k.htm", "prospectus.htm", "old.htm", "x.htm"],
}}}
FORM4 = """<?xml version="1.0"?><ownershipDocument>
<reportingOwner><reportingOwnerId><rptOwnerName>Jane Doe</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>0</isDirector><isOfficer>1</isOfficer><officerTitle>CEO</officerTitle></reportingOwnerRelationship></reportingOwner>
<nonDerivativeTable>
<nonDerivativeTransaction><transactionCoding><transactionCode>P</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>10000</value></transactionShares><transactionPricePerShare><value>12.5</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><transactionCoding><transactionCode>F</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>500</value></transactionShares><transactionPricePerShare><value>12</value></transactionPricePerShare></transactionAmounts></nonDerivativeTransaction>
</nonDerivativeTable></ownershipDocument>"""


def test_parse_submissions_and_form4():
    ev = events.parse_submissions(SUB, 1234567, "2026-09-12")
    assert [e["form"] for e in ev] == ["4", "8-K", "424B4"]  # alt und 6-K fallen weg
    assert ev[1]["titel"] == "Wichtige Mitteilung (8-K): wesentlicher Vertrag"
    assert ev[2]["url"] == "https://www.sec.gov/Archives/edgar/data/1234567/000126000001/prospectus.htm"
    assert events.form4_xml_url(ev[0], 1234567).endswith("/000126000003/form4.xml")
    d = events.parse_form4(FORM4)
    assert d == {"insider": "Jane Doe", "rolle": "CEO", "kauf_stueck": 10000, "kauf_usd": 125000, "verkauf_stueck": 0, "verkauf_usd": 0}
    title, signal = events.form4_title(d)
    assert signal == "kauf" and title == "Insider-Kauf: Jane Doe (CEO), 10.000 Aktien für 125.000 $"
    small = dict(d, kauf_stueck=43, kauf_usd=3016)
    assert events.form4_title(small) == ("Insider-Kauf: Jane Doe (CEO), 43 Aktien für 3.016 $", "")  # Sparplan, kein Signal


def _store(tmp_path, firms, assessments=None):
    st = Store(tmp_path)
    st.companies = {"firmen": firms}
    st.assessments = assessments or []
    return st


def test_update_fetches_due_firms_parses_insiders_and_respects_interval(tmp_path):
    st = _store(tmp_path, {"atom": {"name": "Atom", "score": 80, "boersenkuerzel": "ATOM"},
                           "klein": {"name": "Klein", "score": 20, "boersenkuerzel": "KLN"}})
    listings = {"sec": {"ciks": {"ATOM": 1234567, "KLN": 999}}}
    calls = []
    fetch_json = lambda url: calls.append(url) or SUB  # noqa: E731
    fetch_text = lambda url: calls.append(url) or FORM4  # noqa: E731
    out = events.update(st, {"sec_ereignisse": {"min_score": 60}}, listings, NOW, fetch_json, fetch_text, sleep=lambda s: None)
    assert out["abgerufen"] == 1 and calls[0].endswith("CIK0001234567.json") and calls[1].endswith("form4.xml")
    ev = st.events["atom"]["ereignisse"]
    assert ev[0]["signal"] == "kauf" and "klein" not in st.events
    # eine Stunde später: noch nicht wieder fällig, Details bleiben erhalten
    later = NOW.replace(hour=13)
    events.update(st, {"sec_ereignisse": {"min_score": 60}}, listings, later, fetch_json, fetch_text, sleep=lambda s: None)
    assert len(calls) == 2 and st.events["atom"]["ereignisse"][0]["signal"] == "kauf"


def test_cik_from_edgar_link_for_private_ipo_candidate(tmp_path):
    st = _store(tmp_path, {"neu": {"name": "Neu", "score": 90}},
                [{"firma_key": "neu", "firma": "Neu", "quelle": "edgar_ipo",
                  "url": "https://www.sec.gov/Archives/edgar/data/7654321/000165/0001-index.htm"}])
    assert events.firm_ciks(st, {}) == {"neu": 7654321}


def test_424b4_marks_ipo_done_and_rw_withdrawn():
    assert registry.filing_evidence({"ereignisse": [{"form": "424B4", "datum": "2026-12-01", "url": "u"}]})["status"] == "erfolgt"
    assert registry.filing_evidence({"ereignisse": [{"form": "RW", "datum": "2026-12-02"},
                                                    {"form": "424B4", "datum": "2026-12-01"}]})["status"] == "zurueckgezogen"
    assert registry.filing_evidence({"ereignisse": [{"form": "8-K", "datum": "2026-12-02"}]}) is None


# ---------- Termin-Kalender ----------

def test_agenda_collects_ipo_lockup_earnings_and_deadlines(tmp_path):
    firms = {
        "plan": {"name": "Plan AI", "score": 85, "status": "IPO geplant", "ipo_zeitraum": "Q2 2027", "ipo_zeitraum_bis": "2027-06-30"},
        "ant": {"name": "Anthropic", "score": 95, "status": "Börsengang erfolgt", "boersennotiert": True, "boersenkuerzel": "ANT",
                "ipo": {"status": "erfolgt", "datum": "2026-11-19"}},
        "alt": {"name": "Alt", "score": 90, "boersennotiert": True, "boersenkuerzel": "ALT", "ipo": {"status": "erfolgt", "datum": "2015-01-01"}},
    }
    st = _store(tmp_path, firms)
    listings = {"nasdaq": {"zeilen": [
        {"name": "Quantum Leap Inc", "key": "quantum leap", "ticker": "QLP", "status": "bevorstehend", "datum": "2026-12-15", "preis": "16-18", "boerse": "NASDAQ"},
        {"name": "Boring Bank Corp", "key": "boring bank", "ticker": "BBC", "status": "bevorstehend", "datum": "2026-12-16", "preis": "", "boerse": ""},
    ]}}
    fr = SimpleNamespace(extra={"termine": [{"datum": "2027-01-15", "art": "Behördenfrist", "unterart": "Kommentarfrist",
                                             "titel": "Kommentarfrist: X", "firma": "NRC", "quelle": "Federal Register",
                                             "url": "https://x", "dokument": "2026-123", "geschaetzt": False}]})
    asked = []
    earnings = lambda t: asked.append(t) or {"ANT": "2027-02-20", "ALT": "2026-12-01"}[t]  # noqa: E731
    cfg = {"termine": {"min_score": 60}, "sources": {"edgar": {"form_d_keywords": ["quantum"]}}}
    out = agenda.build(st, cfg, listings, NOW, [fr], earnings=earnings)
    got = [(e["datum"], e["art"], e["firma"]) for e in st.agenda["eintraege"]]
    assert ("2026-12-15", "Börsengang", "Quantum Leap Inc") in got
    assert not any(e[2] == "Boring Bank Corp" for e in got)  # ohne Themenbezug
    assert ("2027-06-30", "Börsengang", "Plan AI") in got
    assert ("2027-05-18", "Lock-up-Ende", "Anthropic") in got   # 19.11.2026 + 180 Tage
    assert ("2027-02-20", "Quartalszahlen", "Anthropic") in got
    assert not any(e[2] == "Alt" for e in got)                # Termin vorbei, alte Haltefrist
    assert ("2027-01-15", "Behördenfrist", "NRC") in got
    assert out["ok"] and sorted(asked) == ["ALT", "ANT"]
    # Quartalszahlen werden nur einmal am Tag abgefragt, Behördenfristen bleiben ohne neue Quelle erhalten
    agenda.build(st, cfg, listings, NOW.replace(hour=15), [], earnings=earnings)
    assert sorted(asked) == ["ALT", "ANT"] and any(e["art"] == "Behördenfrist" for e in st.agenda["eintraege"])


def test_run_writes_events_and_agenda_files(tmp_path):
    cfg = main.load_config()
    cfg = dict(cfg, analysis=dict(cfg["analysis"], enabled=False))

    class A:
        def analyze(self, batch):
            return []
    status = main.run(cfg, Store(tmp_path), A(), results=[], now=NOW, listings={"sec": {"ok": False, "index": {}}, "nasdaq": {"zeilen": []}})
    assert "termine" in status and "sec_ereignisse" in status
    st = Store(tmp_path)
    assert isinstance(st.agenda.get("eintraege"), list) and st.events == {}
    assert json.loads((tmp_path / "termine.json").read_text())["eintraege"] == []


# ---------- Pentagon-Aufträge und Bluesky ----------

DOD_RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title>Contracts For Dec. 12, 2026</title><link>https://www.war.gov/News/Contracts/Contract/Article/1/</link>
<pubDate>Fri, 12 Dec 2026 22:00:00 GMT</pubDate><content:encoded><![CDATA[<p>ARMY</p>
<p>Anduril Industries Inc., Costa Mesa, California, was awarded a $99,000,000 firm-fixed-price contract for counter-drone systems with artificial intelligence.</p>
<p>Lockheed Martin Corp., Grand Prairie, Texas, was awarded a $12,500,000 modification for missile spare parts and related logistics support.</p>
<p>*Small business</p>]]></content:encoded></item>
<item><title>Contracts For Dec. 11, 2026</title><link>https://www.war.gov/x/2</link><description>Short summary only.</description></item>
</channel></rss>"""


def test_dod_contracts_one_item_per_award(monkeypatch):
    from ole import sources
    monkeypatch.setattr(gov, "_get", lambda url: SimpleNamespace(content=DOD_RSS))
    res = gov.fetch_dod_contracts(["https://x"])
    titles = [it.title for it in res.items]
    assert res.ok and len(titles) == 3 and titles[0].startswith("Pentagon-Auftrag: Anduril Industries")
    assert titles[2] == "Pentagon-Aufträge: Contracts For Dec. 11, 2026"  # nur Kurzfassung: ein Sammeleintrag
    keep, _ = sources.prefilter(res.items, {"nur_mit_thema": ["dod_contracts"], "themen": ["drone", "AI"]}, NOW)
    assert [it.title[:30] for it in keep] == ["Pentagon-Auftrag: Anduril Indu"]  # Ersatzteile ohne Thema fallen raus


def test_bluesky_needs_likes_and_falls_back_to_second_host():
    from ole import sources
    post = lambda uri, likes: {"uri": uri, "likeCount": likes, "repostCount": 1, "author": {"handle": "vc.bsky.social"},  # noqa: E731
                               "record": {"text": "Quantum startup files for IPO", "createdAt": "2026-12-11T10:00:00Z"}}
    hosts = []

    def get(url, params):
        hosts.append(url.split("/xrpc")[0])
        if "public" not in url:
            return Resp({}, 403)
        return Resp({"posts": [post("at://did:plc:a/app.bsky.feed.post/3kxyz", 12), post("at://did:plc:a/app.bsky.feed.post/3kq", 1)]})

    res = sources.fetch_bluesky({"suchen": ["IPO quantum"], "min_likes": 5}, NOW, get=get)
    assert res.ok and res.count == 1 and hosts == ["https://api.bsky.app", "https://public.api.bsky.app"]
    assert res.items[0].url == "https://bsky.app/profile/vc.bsky.social/post/3kxyz" and "12 Likes" in res.items[0].text
