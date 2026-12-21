"""Ereigniskalender: Zeitzonen, Parser je Quelle (echte, gekürzte Antworten in tests/fixtures/), Zusammenführen,
Scoring und der NVIDIA-Fall vom Dezember 2026 als Integrationstest."""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ole import kalender, kalender_quellen as kq, profile
from ole.main import load_config
from ole.sources import Item

FIX = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
CFG = load_config()
KCFG = CFG["kalender"]


def nvda_profiles():
    return profile.build_profiles(SimpleNamespace(assessments=[], companies={}), CFG,
                                  detailed=[yaml.safe_load((ROOT / "profile" / "NVDA.yaml").read_text(encoding="utf-8"))])


# ---------- Zeit ----------

def test_to_utc_handles_daylight_saving():
    assert kalender.to_utc("2026-12-03", "10:00") == "2026-12-03T15:00:00Z"   # Winterzeit Washington: UTC-5
    assert kalender.to_utc("2027-07-01", "10:00") == "2027-07-01T14:00:00Z"   # Sommerzeit: UTC-4
    assert kalender.to_utc("2027-02-04", None) == "2027-02-04"                # ohne Uhrzeit: ganztägig
    assert kalender.day_of("2026-12-10T23:30:00Z") == "2026-12-11"            # gruppiert wird nach Berliner Tag


# ---------- Parser ----------

def test_house_feed_parses_closed_rescheduled_intelligence_session():
    evs = kq.parse_house_feed((FIX / "house_ig00.xml").read_text(), "IG00", NOW, KCFG)
    (ev,) = [e for e in evs if "119632" in e["key"]]
    assert ev["start"] == "2026-12-10T19:00:00Z" and ev["time_known"]          # 2:00 PM ET
    assert ev["subtype"] == "classified_briefing" and ev["status"] == "confirmed" and "verlegt" in ev["notes"]
    assert ev["body"] == "House Permanent Select Committee on Intelligence" and ev["importance"] == 3


def test_house_feed_maps_status_and_subcommittee():
    evs = kq.parse_house_feed((FIX / "house_fa00.xml").read_text(), "FA00", NOW, KCFG)
    assert evs and all(e["body"].startswith("House Committee on Foreign Affairs") for e in evs)
    assert any(" – " in e["body"] and "Subcommittee" in e["body"] for e in evs)
    assert {e["status"] for e in evs} <= {"confirmed", "postponed", "cancelled"}


def test_senate_xml_skips_placeholder_and_reads_hearing():
    assert kq.parse_senate((FIX / "senate_leer.xml").read_bytes()) == []
    # Aufbau wie die echte Datei (senate_leer.xml), Inhalt der Anhörung vom 03.12.2026
    xml = """<?xml version="1.0" encoding="UTF-8"?><css_meetings_scheduled><meeting><cmte_code>SSBK00</cmte_code>
      <committee>Banking, Housing, and Urban Affairs</committee><type/><date>03-DEC-2026</date>
      <date_iso_8601>2026-12-03</date_iso_8601><time>10:00:00</time><room>SH-216</room>
      <matter>Oversight hearings to examine United States export controls.</matter><video_url/></meeting></css_meetings_scheduled>"""
    (ev,) = kq.parse_senate(xml, KCFG)
    assert ev["start"] == "2026-12-03T15:00:00Z" and ev["body"] == "Senate Banking, Housing, and Urban Affairs"
    assert ev["subtype"] == "public_hearing" and ev["importance"] == 3


def test_congress_meeting_detail():
    ev = kq.parse_congress_meeting(json.loads((FIX / "congress_338900.json").read_text()), KCFG)
    assert ev["start"] == "2026-12-03T15:00:00Z" and ev["body"] == "Senate Banking, Housing, and Urban Affairs"
    assert ev["source_url"] == "https://www.congress.gov/event/119th-Congress/senate-event/338900"
    house = kq.parse_congress_meeting(json.loads((FIX / "congress_119553.json").read_text()), KCFG)
    assert house["key"] == "house|119553" and any("Karen Bass" in a for a in house["actors"])   # Zeugen als Akteure
    assert kq.congress_number(NOW.date()) == 119


def test_congress_without_key_is_inactive():
    try:
        kq.fetch_congress(KCFG, NOW, "")
        raise AssertionError("ohne Key muss die Quelle inaktiv sein")
    except kq.Inactive as exc:
        assert "API-Key" in str(exc)


def test_bls_page_covers_next_year_and_converts_eastern_time():
    spec = next(m for m in KCFG["makro"] if m["key"] == "cpi")
    evs = kq.parse_bls_page((FIX / "bls_cpi.htm").read_text(), spec, "2026-12-21")
    assert len(evs) == 12 and evs[0]["start"] == "2027-01-13T13:30:00Z"          # 8:30 ET, Winterzeit
    assert next(e for e in evs if e["start"].startswith("2027-07"))["start"] == "2027-07-14T12:30:00Z"  # Sommerzeit


class _Resp:
    def __init__(self, text="", data=None):
        self.text, self._data, self.status_code, self.headers = text, data, 200, {}

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


def test_bls_without_dates_is_an_error_not_silence():
    with pytest.raises(RuntimeError, match="keine Termine"):
        kq.fetch_bls(KCFG, NOW, "ua", {}, get=lambda *a, **k: _Resp("<html>Access Denied</html>"), sleep=lambda s: None)


def test_bea_dates_and_moved_release_is_marked():
    payload = json.loads((FIX / "bea_release_dates.json").read_text())
    evs = kq.parse_bea(payload, KCFG["makro"], "2026-12-21")
    assert {e["extra"]["makro_key"] for e in evs} == {"gdp", "pce"} and len(evs) == 26
    assert evs[0]["start"] == "2026-12-23T13:30:00Z" and evs[0]["status"] == "confirmed"
    spec = next(m for m in KCFG["makro"] if m["key"] == "gdp")
    moved = kq.macro_event("bea", spec, "2027-01-20T13:30:00Z", "")
    same = next(e for e in evs if e["start"].startswith("2027-01-28") and e["extra"]["makro_key"] == "gdp")
    later = kq.macro_event("bea", spec, "2028-02-01T13:30:00Z", "")               # hinter dem Ende der Liste: keine Aussage
    kq.mark_moved({"a": moved, "b": same, "c": later}, evs, "bea", "2026-12-21")
    assert (moved["status"], same["status"], later["status"]) == ("postponed", "confirmed", "confirmed")


def test_federal_register_deadlines_skip_paperwork():
    evs = kq.parse_fr_deadlines(json.loads((FIX / "fr_fristen.json").read_text()), "2026-12-18", KCFG)
    assert evs and not any("Information Collection" in e["title"] for e in evs)
    q = [e for e in evs if "Quantum and Semiconductor" in e["title"]]
    assert q and q[0]["subtype"] == "comment_deadline" and q[0]["start"] == "2027-02-16"
    assert "Industry and Security Bureau" in q[0]["body"]


def test_fred_asks_per_release_and_skips_what_official_sources_cover():
    calls = []

    def get(url, params, headers):
        calls.append((url.rsplit("/fred/", 1)[1], params))
        if url.endswith("/releases"):
            return _Resp(data={"releases": [{"id": 9, "name": "Advance Monthly Sales for Retail and Food Services"},
                                            {"id": 10, "name": "Consumer Price Index"}]})
        if url.endswith("release/dates"):
            return _Resp(data={"release_dates": [{"release_id": 9, "date": "2027-01-15"}, {"release_id": 9, "date": "2026-11-17"}]})
        return _Resp(data={"observations": []})

    cpi = kq.macro_event("bls", next(m for m in KCFG["makro"] if m["key"] == "cpi"), "2027-01-13T13:30:00Z", "")
    evs = kq.fetch_fred(KCFG, NOW, "k", {"x": cpi}, get=get, sleep=lambda s: None)
    assert [(e["start"], e["extra"]["makro_key"]) for e in evs] == [("2027-01-15", "retail")]
    assert [p["release_id"] for u, p in calls if u == "release/dates"] == [9]
    with pytest.raises(RuntimeError, match="kein künftiger Termin, letzter 2027-01-15"):     # sichtbar statt still leer
        kq.fetch_fred(KCFG, NOW.replace(year=2028), "k", {"x": dict(cpi, start="2028-12-20")}, get=get, sleep=lambda s: None)


def test_fred_dates_and_values():
    payload = {"release_dates": [{"release_id": 10, "release_name": "Consumer Price Index", "date": "2027-01-13"},
                                 {"release_id": 1, "release_name": "Something Else", "date": "2027-01-13"}]}
    (ev,) = kq.parse_fred_dates(payload, KCFG["makro"], "2026-12-18")
    assert ev["start"] == "2027-01-13" and ev["all_day"] and ev["extra"]["makro_key"] == "cpi"
    assert kq.fred_values({"observations": [{"date": "2026-11-01", "value": "2.9"}, {"date": "2026-10-01", "value": "3.0"}]}) == (2.9, 3.0, "2026-11-01")


def test_curated_central_banks_and_country_filter():
    entries = kq.load_curated()
    evs = kq.curated_macro(entries, "2026-12-18")
    fomc = [e for e in evs if e["extra"]["makro_key"] == "fomc"]
    assert len(fomc) == 8 and fomc[0]["start"] == "2027-01-27" and fomc[0]["status"] == "tentative"
    kept = kq.only_relevant_countries(evs, nvda_profiles())
    assert any(e["extra"]["makro_key"] == "ezb" for e in kept)          # global
    assert not any(e["extra"]["makro_key"] == "boj" for e in kept)      # Japan: kein NVDA-Standort/Absatzmarkt im Profil


def test_earnings_from_yahoo_data():
    d = {"termine": ["2027-02-24"], "geschaetzt": True, "eps_konsens": 2.86706, "umsatz_konsens": 130265250480,
         "ex_dividende": "2026-12-02", "quartale": [
             {"zeit": "2027-02-24T16:00:00-05:00", "eps_konsens": 2.87, "eps_ist": None, "ueberraschung": None},
             {"zeit": "2026-11-17T16:00:00-05:00", "eps_konsens": 2.48, "eps_ist": 2.68, "ueberraschung": 8.28}],
         "umsatz": [("2026-10-31", 115844000000.0), ("2026-07-31", 96221000000.0)]}
    evs = kq.earnings_events("NVDA", "NVIDIA", d, NOW)
    nxt = next(e for e in evs if e["start"] == "2027-02-24")
    assert nxt["status"] == "tentative" and nxt["extra"]["zeitpunkt"] == "AMC" and "130,27 Mrd. $" in nxt["description"]
    past = next(e for e in evs if e["start"] == "2026-11-17")
    assert past["status"] == "done" and "2,68 $" in past["outcome"] and "+8,28 %" in past["outcome"]
    assert "Umsatz 115,84 Mrd. $" in past["outcome"] and past["extra"]["umsatz_ist"] == 115844000000.0
    assert any(e["subtype"] == "ex_dividend" for e in evs)


def test_news_suggestion_needs_hearing_word_name_and_date():
    p = nvda_profiles()["NVDA"]
    items = [Item("1", "google_news", "Nvidia CEO Jensen Huang to testify before Senate on Jan. 14", "", "u1", "2027-01-05T10:00:00+00:00"),
             Item("2", "google_news", "Jensen Huang hearing set for January 14, closed-door", "", "u2", "2027-01-06T10:00:00+00:00"),
             Item("3", "google_news", "Nvidia shares rise", "", "u3", "2027-01-05T10:00:00+00:00")]
    evs = kq.news_suggestions(items, p, {})
    assert {e["start"] for e in evs} == {"2027-01-14"} and all(e["vorschlag"] and e["status"] == "tentative" for e in evs)
    assert kq.find_date("hearing on January 5", "2026-12-20T00:00:00Z") == "2027-01-05"  # ohne Jahr: nächstes passendes
    assert kq.find_date("Huang to testify Dec. 3", "2026-12-16T00:00:00Z") == ""         # Rückblick, kein Termin 2027
    assert kq.find_date("trial on December 3, 2027", "2026-12-16T00:00:00Z") == "2027-12-03"


def test_same_story_from_many_outlets_becomes_one_event():
    def ev(day, title, body="MOEA (Taiwan)"):
        return kalender.event("politik_news", title, day, category="policy", body=body, status="done", source_url=title, key=title)
    old = [ev("2026-12-17", "Taiwan Studies New Export Controls for Advanced Chips and Other Goods"),
           ev("2026-12-19", "Taiwan To Probe Local Firms Blacklisted By US Over AI Chip Diversion"),
           ev("2026-12-19", "Taiwan to investigate U.S.-blacklisted firms over alleged AI chip smuggling")]
    events = {e["id"]: e for e in old}
    new = [ev("2026-12-21", "Taiwan will probe firms blacklisted by U.S. for AI chip smuggling"),
           ev("2026-12-21", "Taiwan approves subsidies for semiconductor packaging plants"),
           ev("2026-12-21", "Taiwan To Probe Local Firms Blacklisted By US Over AI Chip Diversion", "MOFCOM")]
    out = kq.merge_stories(events, new)
    assert len(events) == 2 and {e["title"][:15] for e in out} == {"Taiwan approves", "Taiwan To Probe"}  # andere Geschichte, andere Behörde
    assert len(next(e for e in events.values() if "Probe" in e["title"])["sources"]) == 3


def test_committee_name_is_not_a_topic():
    body = "House Committee on the Judiciary – Subcommittee on Courts, Intellectual Property, Artificial Intelligence, and the Internet"
    def hearing(title):
        return kalender.event("house", title, "2026-12-01", category="hearing", body=body, description=body.split(" – ")[1] + " · Meeting Date: x")
    p = dict(nvda_profiles()["NVDA"], stichwoerter=[{"wort": "artificial intelligence", "sektor": "KI"}])
    assert profile.score(hearing("Renewal of USPTO Fee Setting Authority"), p, CFG)[0] == 0
    assert profile.score(hearing("The Current State of Artificial Intelligence Policy"), p, CFG)[0] > 0


# ---------- Zusammenführen ----------

def test_merge_logs_reschedule_and_dedupes_across_sources():
    events, log = {}, []
    a = kalender.event("house", "Hearing X", "2026-12-09T15:00:00Z", category="hearing", body="House Committee on Foreign Affairs", key="house|1")
    kalender.merge(events, [a], {}, NOW, log)
    b = kalender.event("house", "Hearing X", "2026-12-10T19:00:00Z", category="hearing", body="House Committee on Foreign Affairs", key="house|1")
    kalender.merge(events, [b], {}, NOW, log)
    (ev,) = events.values()
    assert ev["start"] == "2026-12-10T19:00:00Z" and ev["aenderungen"][-1]["alt"] == "2026-12-09T15:00:00Z"
    # gleiche Sitzung aus anderer Quelle: zusammenführen, höhere Priorität gewinnt beim Titel, Quellen werden gesammelt
    c = kalender.event("manuell", "Mein Titel", "2026-12-10T19:00:00Z", category="hearing", body="House Foreign Affairs Committee",
                       source_url="https://x", key="manuell|m")
    kalender.merge(events, [c], {"manuell": 0, "house": 1}, NOW, log)
    (ev,) = events.values()
    assert ev["title"] == "Mein Titel" and ev["source"] == "manuell" and len(ev["sources"]) == 2


def test_lower_priority_conflict_is_noted_not_applied():
    events, log = {}, []
    kalender.merge(events, [kalender.event("manuell", "T", "2027-01-05", category="corporate", key="m")], {"manuell": 0, "yahoo": 4}, NOW, log)
    kalender.merge(events, [kalender.event("yahoo", "T", "2027-01-05", category="corporate", key="m", status="cancelled")],
                   {"manuell": 0, "yahoo": 4}, NOW, log)
    (ev,) = events.values()
    assert ev["status"] == "confirmed" and "Konflikt: yahoo" in ev["notes"]


def test_earnings_series_detects_postponement():
    events, log = {}, []
    mk = lambda day: kalender.event("yahoo", "Q", day, category="earnings", key=f"earnings|X|{day}", serie="earnings|X", fenster_tage=30)  # noqa: E731
    kalender.merge(events, [mk("2027-02-24")], {}, NOW, log)
    kalender.merge(events, [mk("2027-02-26")], {}, NOW, log)
    (ev,) = events.values()
    assert ev["start"] == "2027-02-26" and ev["aenderungen"][0]["feld"] == "start"


# ---------- Scoring ----------

def test_scoring_reasons_for_nvda():
    p = nvda_profiles()["NVDA"]
    rule = kalender.event("federal_register", "Ende der Kommentarfrist: Controls on Critical Quantum and Semiconductor Technologies",
                          "2027-02-16", category="policy", body="Commerce Department, Industry and Security Bureau", jurisdiction="US")
    s, why = profile.score(rule, p, CFG)
    assert s >= 60 and "US Commerce / BIS" in why and "Absatzmarkt USA (69,3 % Umsatz" in why
    cn = kalender.event("makro_liste", "China PMI", "2027-01-31", category="macro", jurisdiction="CN")
    s, why = profile.score(cn, p, CFG)
    assert 0 < s < 60 and "Absatzmarkt China (9,1 % Umsatz, GJ 2026)" in why
    tw = kalender.event("makro_liste", "Taiwan Exportaufträge", "2027-01-20", category="macro", jurisdiction="TW")
    assert "Fertigung via TSMC" in profile.score(tw, p, CFG)[1]
    tsm = kalender.event("yahoo", "Quartalszahlen TSMC (TSM)", "2027-01-15", category="earnings", extra={"ticker": "TSM"})
    s, why = profile.score(tsm, p, CFG)
    assert s == 40 and "Zulieferer (Foundry): TSMC" in why
    unrelated = kalender.event("house", "Homelessness Services", "2027-01-15", category="hearing", body="House Committee on Oversight")
    assert profile.score(unrelated, p, CFG)[0] == 0
    tentative = dict(rule, status="tentative")
    assert profile.score(tentative, p, CFG)[0] < profile.score(rule, p, CFG)[0]


def test_auto_profile_case_sensitive_names_and_sector():
    store = SimpleNamespace(companies={"firmen": {"conduct": {"name": "Conduct"}, "oklo": {"name": "Oklo", "boersenkuerzel": "OKLO", "boersennotiert": True}}},
                            assessments=[{"firma_key": "oklo", "sektoren": ["Energie"], "bewertet_am": "1"}])
    profs = profile.build_profiles(store, CFG, detailed=[])
    ev = kalender.event("house", "Rules of conduct for nuclear reactor licensing", "2027-01-15", category="hearing", body="House X")
    assert profile.score(ev, profs["conduct"], CFG)[0] == 0
    s, why = profile.score(ev, profs["OKLO"], CFG)
    assert s >= 30 and "Sektor Energie" in why


# ---------- NVIDIA, Dezember 2026 ----------

def test_nvidia_december_2026_all_four_events():
    """Alle vier Termine erscheinen bei NVDA mit Datum, Gremium, Format und Begründung; Feeds und manuelle Einträge
    werden zu je einem Termin zusammengeführt."""
    store = SimpleNamespace(kalender={}, agenda={}, assessments=[], companies={})
    fetchers = {
        "house": (24, lambda now, ev, pr: kq.parse_house_feed((FIX / "house_ig00.xml").read_text(), "IG00", now, KCFG)),
        "congress": (24, lambda now, ev, pr: [kq.parse_congress_meeting(json.loads((FIX / "congress_338900.json").read_text()), KCFG)]),
    }
    out = kalender.update(store, CFG, NOW, fetchers=fetchers, manual=kalender.load_manual(), profiles=nvda_profiles())
    assert out["ok"]
    nvda = [e for e in store.kalender["events"] if any(a["ticker"] == "NVDA" for a in e["affected"])]
    by_day = {kalender.day_of(e["start"]): e for e in nvda if e["category"] == "hearing"}
    assert set(by_day) >= {"2026-12-01", "2026-12-02", "2026-12-03", "2026-12-10"}
    exp = {"2026-12-01": ("closed_door_interview", "House Committee on Foreign Affairs"),
           "2026-12-02": ("closed_door_interview", "House Committee on Foreign Affairs"),
           "2026-12-03": ("public_hearing", "Senate Banking"),
           "2026-12-10": ("classified_briefing", "House Permanent Select Committee on Intelligence")}
    for day, (sub, body) in exp.items():
        ev = by_day[day]
        assert ev["subtype"] == sub and body in ev["body"] and ev["status"] == "done"
        a = next(a for a in ev["affected"] if a["ticker"] == "NVDA")
        assert a["score"] >= 90 and a["relevance_reason"].startswith("NVDA – ")
        assert all(s["url"].startswith("https://") for s in ev["sources"])
    assert by_day["2026-12-03"]["start"] == "2026-12-03T15:00:00Z"            # 10:00 Washington
    assert by_day["2026-12-10"]["start"] == "2026-12-10T19:00:00Z"            # 14:00 Washington
    # zusammengeführt: Feed-Termin und manueller Termin sind ein Event mit beiden Quellen
    assert {s["source"] for s in by_day["2026-12-10"]["sources"]} == {"manuell", "house"}
    assert {s["source"] for s in by_day["2026-12-03"]["sources"]} == {"manuell", "congress"}
    assert sum(1 for e in store.kalender["events"] if kalender.day_of(e["start"]) == "2026-12-10" and e["category"] == "hearing") == 1
    # zweiter Lauf am selben Tag: Quellen nicht erneut abgefragt, nichts doppelt
    n = len(store.kalender["events"])
    kalender.update(store, CFG, NOW.replace(hour=13), fetchers={"house": (24, lambda *a: 1 / 0)},
                    manual=kalender.load_manual(), profiles=nvda_profiles())
    assert len(store.kalender["events"]) == n and store.kalender["quellen"]["house"]["ok"]


def test_source_error_and_inactive_do_not_stop_the_rest():
    store = SimpleNamespace(kalender={}, agenda={}, assessments=[], companies={})
    out = kalender.update(store, CFG, NOW, fetchers={"kaputt": (24, lambda *a: 1 / 0), "ohne_key": (24, None)},
                          manual=kalender.load_manual(), profiles=nvda_profiles())
    q = store.kalender["quellen"]
    assert not out["ok"] and not q["kaputt"]["ok"] and q["ohne_key"]["inaktiv"]
    assert len(store.kalender["events"]) == len(kalender.manual_events(kalender.load_manual()))


def test_manual_suggestion_decisions():
    store = SimpleNamespace(kalender={}, agenda={}, assessments=[], companies={})
    sug = kalender.event("google_news", "Vorschlag: X", "2027-01-14", category="hearing", status="tentative", key="news|NVDA|x", vorschlag=True)
    kalender.update(store, CFG, NOW, fetchers={"news": (24, lambda *a: [dict(sug)])}, manual={"termine": []}, profiles={})
    kalender.update(store, CFG, NOW, fetchers={}, manual={"termine": [], "vorschlaege": {sug["id"]: "bestaetigt"}}, profiles={})
    (ev,) = store.kalender["events"]
    assert ev["status"] == "confirmed" and not ev["vorschlag"]
    kalender.update(store, CFG, NOW, fetchers={}, manual={"termine": [], "vorschlaege": {sug["id"]: "verworfen"}}, profiles={})
    assert store.kalender["events"] == []


def test_cli_new_status_delete(tmp_path, monkeypatch):
    from ole import kalender_cli
    path = tmp_path / "manuell.yaml"
    monkeypatch.setattr(kalender_cli, "MANUELL", path)
    assert kalender_cli.main(["neu", "--titel", "Investor Day", "--datum", "2027-03-02", "--uhrzeit", "09:00",
                              "--kategorie", "corporate", "--ticker", "nvda", "--quelle", "https://example.com"]) == 0
    (t,) = kalender.load_manual(path)["termine"]
    assert t["betroffen"][0]["ticker"] == "NVDA" and t["quellen"] == ["https://example.com"]
    kalender_cli.main(["status", t["id"], "postponed"])
    (ev,) = kalender.manual_events(kalender.load_manual(path))
    assert ev["status"] == "postponed" and ev["start"] == "2027-03-02T14:00:00Z"
    kalender_cli.main(["loeschen", "abc123"])
    kalender_cli.main(["loeschen", t["id"]])
    data = kalender.load_manual(path)
    assert data["termine"] == [] and data["ausgeblendet"] == ["abc123"]


def test_ics_feed_per_company(tmp_path):
    from ole import build_site
    ev = kalender.event("house", "Anhörung, mit; Sonderzeichen", "2026-12-03T15:00:00Z", category="hearing", body="Senate Banking",
                        affected=[{"ticker": "NVDA", "firma_key": "", "name": "NVIDIA", "score": 95, "relevance_reason": "NVDA – direkt"},
                                  {"ticker": "AMD", "firma_key": "", "name": "AMD", "score": 40, "relevance_reason": "AMD – Sektor"}])
    day = kalender.event("makro_liste", "FOMC", "2027-01-27", category="macro", status="tentative",
                         affected=[{"ticker": "NVDA", "firma_key": "", "name": "NVIDIA", "score": 38, "relevance_reason": "NVDA – global"}])
    assert build_site.write_calendars({"events": [ev, day]}, tmp_path, [1440, 60]) == 2
    text = (tmp_path / "kalender" / "nvda.ics").read_bytes().decode()
    assert "DTSTART:20261203T150000Z" in text and "DTSTART;VALUE=DATE:20270127" in text and "STATUS:TENTATIVE" in text
    assert "Anhörung\\, mit\\; Sonderzeichen" in text and "AMD – Sektor" not in text and text.count("TRIGGER:-PT60M") == 2
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    assert (tmp_path / "kalender" / "amd.ics").exists() and (tmp_path / "kalender.ics").exists()


def test_nbs_china_calendar_with_beijing_times():
    page = (FIX / "nbs_kalender_2026.html").read_text(encoding="utf-8")
    evs = kq.parse_nbs_calendar(page, 2026, KCFG["makro"], "2026-12-18")
    pmi = [e for e in evs if e["extra"]["makro_key"] == "cn_pmi"]
    assert [e["start"] for e in pmi] == ["2026-12-31T01:30:00Z"]           # 9:30 Peking
    assert all(e["jurisdiction"] == "CN" for e in evs) and not any(e["start"] < "2026-12-18" for e in evs)
    links = kq.nbs_calendar_links('<a href="./202512/t1.html">1.Regular Press Release Calendar of NBS in 2026</a>')
    assert links == {2026: kq.NBS + "202512/t1.html"}


def test_sec_proxy_gives_annual_meeting_date():
    sub = json.loads((FIX / "sec_submissions_nvda.json").read_text())
    (ev,) = kq.parse_sec_meetings(sub, "NVDA", "NVIDIA", "2026-01-01")
    assert ev["start"] == "2026-06-24" and ev["subtype"] == "agm" and ev["source_url"].startswith("https://www.sec.gov/Archives/")
    assert kq.parse_sec_meetings(sub, "NVDA", "NVIDIA", "2026-12-18") == []   # vorbei: nichts Neues


def test_every_profile_number_has_a_source():
    """Regel der Profile: keine Zahl ohne Quelle; Unbelegtes steht als 'TODO: prüfen' und zählt nicht."""
    for path in sorted((ROOT / "profile").glob("*.yaml")):
        d = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert d.get("ticker") and d.get("quelle"), path.name
        for x in (d.get("produktion") or []) + (d.get("absatz") or []):
            assert x.get("quelle"), f"{path.name}: {x}"
            for f in ("gewicht", "anteil"):
                v = x.get(f)
                assert v is None or isinstance(v, (int, float)) and 0 <= v <= 1 or str(v).startswith("TODO"), f"{path.name}: {x}"
        if d.get("absatz"):
            assert abs(sum(x["anteil"] for x in d["absatz"] if isinstance(x.get("anteil"), (int, float))) - 1) < 0.02, path.name


def test_profiles_have_no_split_yaml_entries():
    """Ein Komma in {kurzschreibweise} zerteilt Werte still: nur bekannte Felder erlaubt."""
    known = {"produktion": {"land", "beschreibung", "gewicht", "quelle"}, "absatz": {"land", "anteil", "betrag_mio_usd", "stichtag", "quelle"},
             "behoerden": {"name", "match", "bereich", "grund"}, "gremien": {"name", "match", "grund"},
             "partner": {"ticker", "name", "rolle"}, "personen": {"name", "varianten", "rolle"}}
    for path in sorted((ROOT / "profile").glob("*.yaml")):
        d = yaml.safe_load(path.read_text(encoding="utf-8"))
        for sec, keys in known.items():
            for x in d.get(sec) or []:
                assert set(x) <= keys, f"{path.name} {sec}: {x}"


def test_regulations_gov_merges_with_federal_register():
    evs = kq.parse_regulations(json.loads((FIX / "regulations_gov.json").read_text()), KCFG)
    assert evs and not any("Information Collection" in e["title"] for e in evs)
    nrc = next(e for e in evs if e["body"] == "Nuclear Regulatory Commission")
    assert nrc["key"].startswith("fr|") and nrc["start"] == "2026-12-21"   # 04:59:59Z = 23:59 Washington am Vortag
    fr = kalender.event("federal_register", nrc["title"], nrc["start"], category="policy", key=nrc["key"])
    events, log = {}, []
    kalender.merge(events, [fr, nrc], {"federal_register": 2, "regulations_gov": 3}, NOW, log)
    (ev,) = events.values()
    assert {s["source"] for s in ev["sources"]} == {"federal_register", "regulations_gov"}
    try:
        kq.fetch_regulations(KCFG, NOW, "")
        raise AssertionError
    except kq.Inactive:
        pass


def test_multi_day_manual_event_and_ics_end(tmp_path):
    from ole import build_site
    (ev,) = kalender.manual_events({"termine": [{"id": "x", "titel": "Messe", "datum": "2027-01-06", "ende_datum": "2027-01-09",
                                                 "kategorie": "corporate", "betroffen": [{"ticker": "NVDA", "grund": "NVDA – Messe"}]}]})
    assert ev["start"] == "2027-01-06" and ev["end"] == "2027-01-09"
    build_site.write_calendars({"events": [ev]}, tmp_path, [])
    text = (tmp_path / "kalender" / "nvda.ics").read_bytes().decode()
    assert "DTSTART;VALUE=DATE:20270106" in text and "DTEND;VALUE=DATE:20270110" in text


def test_rule_based_dates_are_tentative():
    assert kq.rule_dates("erster_werktag", "2026-12-18", 2)[:2] == ["2027-01-04", "2027-02-01"]
    assert kq.rule_dates("tag:20", "2027-02-01", 1)[0] == "2027-02-22"         # 20.02.2027 ist Samstag -> Montag
    assert kq.rule_dates("jaehrlich:03-05", "2026-12-18") == ["2027-03-05"]
    evs = kq.curated_macro(kq.load_curated(), "2026-12-18")
    npc = next(e for e in evs if e["extra"]["makro_key"] == "cn_npc")
    assert npc["status"] == "tentative" and npc["category"] == "policy" and "Regel" in npc["notes"]
    ism = next(e for e in evs if e["extra"]["makro_key"] == "ism")
    assert ism["start"] == "2027-01-04T15:00:00Z" and ism["status"] == "tentative"


def test_bills_only_with_profile_terms():
    payload = json.loads((FIX / "congress_bills.json").read_text())
    p = {"CRWV": {"namen": ["CoreWeave"], "stichwoerter": [{"wort": "data center"}, {"wort": "data centers"}]}}
    evs = kq.parse_bills(payload, kq.profile_terms(p), "2026-12-18")
    assert {e["extra"]["gesetz"] for e in evs} == {"HR 11568", "S 5962"}
    titles = " ".join(e["title"] for e in evs)
    assert "USCP Empowerment" not in titles and evs                         # ohne Bezug: nicht übernommen
    assert all(e["source_url"].startswith("https://www.congress.gov/bill/119th-congress/") for e in evs)
    assert all(e["status"] == "done" for e in evs)                           # letzter Schritt liegt in der Vergangenheit


def test_europarl_plenary_grouped_and_bundestag_weeks():
    evs = kq.parse_ep_plenary(json.loads((FIX / "europarl_meetings.json").read_text()), "2026-01-01")
    assert evs and evs[0]["jurisdiction"] == "EU" and evs[0]["category"] == "policy"
    assert all(e["end"] == "" or e["end"] > e["start"] for e in evs)
    bt = [e for e in kq.curated_macro(kq.load_curated(), "2026-12-18") if e["extra"]["makro_key"] == "bundestag"]
    assert len(bt) == 21 and bt[0]["start"] == "2027-01-11" and bt[0]["end"] == "2027-01-15"


def test_policy_news_needs_decision_word_and_profile_term():
    terms = kq.profile_terms(nvda_profiles())
    items = [Item("1", "google_news", "China's SAMR fines Nvidia over Mellanox conditions", "", "u1", "2026-12-17T08:00:00+00:00"),
             Item("2", "google_news", "MOFCOM export controls on gallium take effect Jan. 15, semiconductor makers brace", "", "u2", "2026-12-17T08:00:00+00:00"),
             Item("3", "google_news", "Nvidia shares rise", "", "u3", "2026-12-17T08:00:00+00:00")]
    evs = kq.policy_news(items, "MOFCOM", "CN", terms, NOW)
    by = {e["source_url"]: e for e in evs}
    assert set(by) == {"u1", "u2"}
    assert by["u1"]["status"] == "done" and by["u1"]["start"] == "2026-12-17"
    assert by["u2"]["status"] == "tentative" and by["u2"]["start"] == "2027-01-15"


def test_failed_source_retries_next_run_and_user_agent_is_cleaned():
    store = SimpleNamespace(kalender={}, agenda={}, assessments=[], companies={})
    calls = []
    kalender.update(store, CFG, NOW, fetchers={"x": (24, lambda *a: calls.append(1) or 1 / 0)}, manual={"termine": []}, profiles={})
    kalender.update(store, CFG, NOW.replace(hour=13), fetchers={"x": (24, lambda *a: calls.append(1) or [])}, manual={"termine": []}, profiles={})
    assert len(calls) == 2 and store.kalender["quellen"]["x"]["ok"]
    seen = {}
    fetchers = kq.default_fetchers(CFG, {"SEC_USER_AGENT": "Ole-Monitor \n x@example.com"}, SimpleNamespace(agenda={}, companies={}), {})
    import ole.kalender_quellen as m
    orig = m.fetch_bls
    m.fetch_bls = lambda cfg, now, ua, ev, **k: seen.setdefault("ua", ua) and []
    try:
        fetchers["bls"][1](NOW, {}, {})
    finally:
        m.fetch_bls = orig
    assert seen["ua"] == "Ole-Monitor x@example.com"


def test_old_failed_state_is_retried():
    store = SimpleNamespace(kalender={"quellen": {"x": {"ok": False, "inaktiv": False, "fehler": "alt", "abgerufen_am": NOW.isoformat()}}},
                            agenda={}, assessments=[], companies={})
    kalender.update(store, CFG, NOW.replace(hour=13), fetchers={"x": (24, lambda *a: [])}, manual={"termine": []}, profiles={})
    assert store.kalender["quellen"]["x"]["ok"] and store.kalender["quellen"]["x"]["fehler"] == ""


def test_errors_never_store_keys_or_emails():
    err = RuntimeError("404 for url: https://api.stlouisfed.org/fred/x?api_key=GEHEIM123&file_type=json, header 'Ole x@example.com'")
    store = SimpleNamespace(kalender={}, agenda={}, assessments=[], companies={})
    out = kalender.update(store, CFG, NOW, fetchers={"fred": (24, lambda *a: (_ for _ in ()).throw(err))}, manual={"termine": []}, profiles={})
    text = store.kalender["quellen"]["fred"]["fehler"] + out["fehler"]
    assert "GEHEIM123" not in text and "example.com" not in text and "api_key=***" in text


def test_bad_manual_entry_is_skipped_and_cli_rejects_it(tmp_path, monkeypatch):
    import pytest
    from ole import kalender_cli
    store = SimpleNamespace(kalender={}, agenda={}, assessments=[], companies={})
    manual = {"termine": [{"id": "kaputt", "titel": "T", "datum": "2027-3-2", "kategorie": "corporate"},
                          {"id": "gut", "titel": "U", "datum": "2027-03-02", "kategorie": "corporate"}]}
    kalender.update(store, CFG, NOW, fetchers={}, manual=manual, profiles={})
    assert [e["manuell_id"] for e in store.kalender["events"]] == ["gut"]
    assert not store.kalender["quellen"]["manuell"]["ok"] and "kaputt" in store.kalender["quellen"]["manuell"]["fehler"]
    monkeypatch.setattr(kalender_cli, "MANUELL", tmp_path / "m.yaml")
    with pytest.raises(SystemExit):
        kalender_cli.main(["neu", "--titel", "X", "--datum", "2027-3-2", "--kategorie", "corporate"])
    with pytest.raises(SystemExit):
        kalender_cli.main(["neu", "--titel", "X", "--datum", "2027-03-02", "--uhrzeit", "9 Uhr", "--kategorie", "corporate"])
    assert not (tmp_path / "m.yaml").exists()
    # später kaputt gespeicherter Eintrag: vorhandener Termin bleibt stehen
    kalender.update(store, CFG, NOW, fetchers={}, manual={"termine": [{"id": "gut", "titel": "U", "datum": "2027-3-2", "kategorie": "corporate"}]}, profiles={})
    assert [e["manuell_id"] for e in store.kalender["events"]] == ["gut"]


def test_profile_terms_ignore_auto_profile_names():
    r = kq.profile_terms({"conduct": {"namen": ["Conduct"], "detailliert": False, "stichwoerter": [{"wort": "reactor", "sektor": "Energie"}]},
                          "NVDA": {"namen": ["NVIDIA"], "detailliert": True, "stichwoerter": []}})
    assert not r.search("A bill to conduct a study") and r.search("new reactor rules") and r.search("Nvidia export")


def test_curated_retail_dates_are_kept_and_fred_is_not_asked_for_them():
    entries = yaml.safe_load((Path(__file__).parent.parent / "kalender" / "makro.yaml").read_text(encoding="utf-8"))["termine"]
    retail = [e for e in kq.curated_macro(entries, "2026-12-21") if e["extra"]["makro_key"] == "retail"]
    assert retail[0]["start"] == "2027-01-15T13:30:00Z" and retail[0]["status"] == "tentative"      # 8:30 Uhr New York
    calls = []

    def get(url, params, headers):
        calls.append(url)
        return _Resp(data={"observations": []})

    spec = next(m for m in KCFG["makro"] if m["key"] == "retail")
    assert kq.fetch_fred(dict(KCFG, makro=[spec]), NOW, "k", {"r": retail[-1]}, get=get, sleep=lambda s: None) == []
    assert calls and not any("release" in u for u in calls)
