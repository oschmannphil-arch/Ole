"""Frische des IPO-Status (Listen, Schlagzeilen), klebriger Status, Signale, Quellen-Gesundheit."""
import json
from datetime import datetime, timezone
from pathlib import Path

from ole import analyze, listing, main, registry, sources
from ole.store import Store

FIX = Path(__file__).parent / "fixtures"
CFG = main.load_config()
NOW = datetime(2026, 12, 11, 12, 17, tzinfo=timezone.utc)


def listings():
    return {"sec": {"ok": True, "fehler": "", "index": listing.parse_sec_tickers(json.loads((FIX / "sec_tickers.json").read_text()))},
            "nasdaq": {"ok": True, "fehler": "", "zeilen": listing.parse_nasdaq_calendar(json.loads((FIX / "nasdaq_ipo.json").read_text()))}}


def row(firma, ereignis="IPO geplant", t="2026-12-10T10:00:00+00:00", score=80, titel="", ticker="", quelle="google_news", **kw):
    from ole.entities import canonical_key
    return {"firma": firma, "firma_key": canonical_key(firma), "ereignis": ereignis, "bewertet_am": t, "score": score,
            "titel": titel or f"{firma} news", "boersenkuerzel": ticker, "eintrittswahrscheinlichkeit": 60, "quelle": quelle,
            "url": "https://x/" + firma, "aliase": [], "sektoren": ["KI"], **kw}


def build(tmp_path, rows, lst=None, analyses=None):
    store = Store(tmp_path)
    store.assessments, store.analyses = rows, analyses or {}
    registry.build(store, CFG, lst if lst is not None else listings(), NOW)
    return store


# ---------- Quellen ----------

def test_parse_sec_tickers_both_formats():
    idx = listing.parse_sec_tickers(json.loads((FIX / "sec_tickers.json").read_text()))
    assert idx["quantum forge"]["ticker"] == "QNTM" and idx["oracle"]["ticker"] == "ORCL"
    old = listing.parse_sec_tickers({"0": {"cik_str": 1, "ticker": "nvda", "title": "NVIDIA CORP"}})
    assert old["nvidia"]["ticker"] == "NVDA"


def test_parse_nasdaq_calendar():
    rows = listing.parse_nasdaq_calendar(json.loads((FIX / "nasdaq_ipo.json").read_text()))
    by = {r["name"]: r for r in rows}
    assert by["Quantum Forge Inc."]["status"] == "erfolgt" and by["Quantum Forge Inc."]["datum"] == "2026-12-09"
    assert by["Helion Fusion Labs"]["status"] == "bevorstehend" and by["Helion Fusion Labs"]["preis"] == "14.00-16.00"
    assert by["Photonic Quantum Systems Inc."]["status"] == "beantragt"
    assert by["Old Idea Corp"]["status"] == "zurueckgezogen"
    assert listing.parse_nasdaq_calendar({}) == [] and listing.parse_nasdaq_calendar({"data": None}) == []


def test_fetch_listings_survives_network_errors(monkeypatch):
    def boom(*a, **k):
        raise OSError("kein Netz")
    monkeypatch.setattr(listing, "_get", boom)
    out = listing.fetch_listings(CFG, NOW)
    assert out["sec"]["ok"] is False and "kein Netz" in out["sec"]["fehler"]
    assert out["nasdaq"]["ok"] is False and out["nasdaq"]["zeilen"] == []


def test_headline_detection_ignores_future_forms():
    yes = listing.headline_says_listed
    assert yes("Quantum Forge shares soar in Nasdaq debut")
    assert yes("Acme began trading on the NYSE today")
    assert not yes("SpaceX set to debut on Nasdaq next week")
    assert not yes("Anthropic plans IPO, could debut in 2027")
    assert not yes("Anthropic raises $5B")


# ---------- Status ----------

def test_ipo_already_happened_is_corrected_from_nasdaq_priced(tmp_path):
    store = build(tmp_path, [row("Quantum Forge", "IPO geplant")])
    a = store.assessments[0]
    assert a["ereignis"] == "Börsengang erfolgt" and a["ereignis_modell"] == "IPO geplant"
    assert a["eintrittswahrscheinlichkeit"] == 100 and a["boersenkuerzel"] == "QNTM"
    c = store.companies["firmen"]["quantum forge"]
    assert c["status"] == "Börsengang erfolgt" and c["boersennotiert"] and c["ipo"]["quelle"] == "nasdaq_ipo_kalender"
    assert c["ipo"]["datum"] == "2026-12-09" and c["ipo"]["boerse"].startswith("NASDAQ")


def test_listed_status_is_sticky_and_new_stale_rows_are_corrected(tmp_path):
    store = build(tmp_path, [row("Quantum Forge", "IPO geplant")])
    # nächster Lauf: Nasdaq liefert nichts mehr, aber eine alte Meldung wird neu bewertet
    store.assessments.append(row("Quantum Forge", "IPO geplant", t="2026-12-11T11:00:00+00:00"))
    registry.build(store, CFG, {"sec": {"ok": False, "index": {}}, "nasdaq": {"ok": False, "zeilen": []}}, NOW)
    assert [a["ereignis"] for a in store.assessments] == ["IPO geplant", "Börsengang erfolgt"]
    assert store.companies["firmen"]["quantum forge"]["status"] == "Börsengang erfolgt"


def test_calendar_dates_for_upcoming_and_withdrawn_are_not_sticky(tmp_path):
    store = build(tmp_path, [row("Helion Fusion", "IPO-Gerücht"), row("Old Idea", "IPO geplant")])
    h = store.companies["firmen"]["helion fusion"]
    assert h["status"] == "IPO geplant" and h["ipo"]["status"] == "bevorstehend" and h["ipo"]["datum"] == "2026-12-17"
    assert store.companies["firmen"]["old idea"]["ipo"]["status"] == "zurueckgezogen"
    assert store.companies["firmen"]["old idea"]["status"] == "IPO geplant"  # kein Downgrade ohne Beleg
    registry.build(store, CFG, {}, NOW)  # Termin fällt aus der Liste: Korrektur wird zurückgenommen
    assert store.assessments[0]["ereignis"] == "IPO-Gerücht" and "ereignis_modell" not in store.assessments[0]
    assert store.companies["firmen"]["helion fusion"]["ipo"] == {}


def test_sec_list_only_changes_pending_ipos(tmp_path):
    rows = [row("Oracle", "Staatsbeteiligung/-auftrag"), row("Orbit Dynamics", "IPO-Gerücht"), row("Exa", "IPO-Gerücht")]
    store = build(tmp_path, rows, {"sec": listings()["sec"]})
    assert store.assessments[0]["ereignis"] == "Staatsbeteiligung/-auftrag"          # kein IPO-Thema: unverändert
    assert store.companies["firmen"]["oracle"]["boersennotiert"]
    assert store.companies["firmen"]["oracle"]["boersenkuerzel"] == "ORCL"
    assert store.assessments[1]["ereignis"] == "Börsengang erfolgt"                  # "Orbit Dynamics Corp" ist gelistet
    assert store.assessments[2]["ereignis"] == "IPO-Gerücht"                         # sehr kurzer Name ("Exa"): zu unsicher


def test_headline_evidence_requires_company_name(tmp_path):
    rows = [row("Acme Quantum", "IPO geplant", titel="Acme Quantum shares soar in Nasdaq debut"),
            row("Beta Fusion", "IPO geplant", titel="Gamma Corp shares soar in Nasdaq debut")]
    store = build(tmp_path, rows, {})
    assert store.assessments[0]["ereignis"] == "Börsengang erfolgt"
    assert store.companies["firmen"]["acme quantum"]["ipo"]["quelle"] == "schlagzeile"
    assert store.assessments[1]["ereignis"] == "IPO geplant"


def test_analysis_status_is_used_when_newer(tmp_path):
    an = {"exa": {"aktueller_stand": "IPO-Antrag", "analysiert_am": "2026-12-11T00:00:00+00:00", "firma": "Exa"}}
    store = build(tmp_path, [row("Exa", "Finanzierungsrunde")], {}, an)
    c = store.companies["firmen"]["exa"]
    assert c["status"] == "IPO-Antrag" and c["status_quelle"] == "analyse"


# ---------- Signal, Gesundheit, Frische ----------

def test_signal_rewards_new_multi_source_escalating_companies(tmp_path):
    hot = [row("Hot AI", "IPO-Gerücht", t="2026-12-10T08:00:00+00:00", score=78, quelle="google_news"),
           row("Hot AI", "IPO-Antrag", t="2026-12-11T08:00:00+00:00", score=84, quelle="edgar_ipo")]
    cold = [row("Cold Corp", "Finanzierungsrunde", t="2026-10-01T08:00:00+00:00", score=60)]
    store = build(tmp_path, hot + cold, {})
    h, c = store.companies["firmen"]["hot"]["signal"], store.companies["firmen"]["cold"]["signal"]
    assert h["eskalation"] == "IPO-Gerücht → IPO-Antrag" and h["neu"] and h["erwaehnungen_7d"] == 2
    assert h["quellen_7d"] == ["edgar_ipo", "google_news"] and h["staerke"] > c["staerke"] and c["erwaehnungen_7d"] == 0


def test_source_health_counts_consecutive_failures(tmp_path):
    store = Store(tmp_path)
    bad = [sources.SourceResult("edgar", False, 0, "403"), sources.SourceResult("whitehouse", True, 3)]
    registry.build(store, CFG, {}, NOW, bad)
    registry.build(store, CFG, {}, NOW, bad)
    h = store.companies["quellen_gesundheit"]
    assert h["edgar"]["fehler_in_folge"] == 2 and h["edgar"]["letzter_fehler"] == "403"
    assert h["whitehouse"]["fehler_in_folge"] == 0 and h["whitehouse"]["letzter_erfolg"]


def test_freshness_reports_outdated_and_missing_analyses(tmp_path):
    rows = [row("Fresh Co"), row("Old Co"), row("New Co"), row("Low Co", score=40)]
    an = {"fresh": {"analysiert_am": "2026-12-11T06:00:00+00:00"}, "old": {"analysiert_am": "2026-12-09T06:00:00+00:00"}}
    store = build(tmp_path, rows, {}, an)
    f = registry.freshness(store, CFG, NOW)
    assert f["firmen_mit_analyse_pflicht"] == 3 and f["ohne_analyse"] == ["new"]
    assert f["analysen_veraltet"] == ["old"] and f["aelteste_analyse_stunden"] > 40


def test_run_writes_registry_and_status(tmp_path):
    class An:
        model = "fake"

        def analyze(self, items):
            return [analyze.clean_assessment({"firma": "Quantum Forge", "ereignis": "IPO geplant", "aliase": []}, items[0], CFG, "fake")]

    items = [sources.Item(id="a", source="google_news", title="Quantum Forge IPO", text="", url="")]
    store = Store(tmp_path)
    status = main.run(CFG, store, An(), results=[sources.SourceResult("google_news", True, 1, "", items)], now=NOW,
                      sleep=lambda s: None, force=True, listings=listings(), research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert store.assessments[0]["ereignis"] == "Börsengang erfolgt"
    assert (tmp_path / "firmen.json").exists() and status["listen"]["nasdaq"]["anzahl"] == 4
    assert status["frische"]["firmen_mit_analyse_pflicht"] == 0


def test_period_end_parsing():
    pe = registry.period_end
    assert pe("Q2 2027") == "2027-06-30" and pe("H1 2027") == "2027-06-30" and pe("noch 2026") == "2026-12-31"
    assert pe("Juni 2027") == "2027-06-30" and pe("early 2027") == "2027-12-31" and pe("bald") == "" and pe("") == ""
    assert pe("Marktstart 2027") == "2027-12-31"  # "Markt" ist kein März
    assert pe("Q4 2026") == "2026-12-31" and pe("February 2027") == "2027-02-28"


def test_overdue_and_dormant_flags(tmp_path):
    rows = [row("Late Co", "IPO geplant", ipo_zeitraum="Q3 2026"), row("Fresh Co", "IPO geplant", ipo_zeitraum="2027"),
            row("Quiet Co", "IPO-Gerücht", t="2026-09-01T10:00:00+00:00")]
    store = build(tmp_path, rows, {})
    f = store.companies["firmen"]
    assert f["late"]["ipo_ueberfaellig"] and not f["fresh"]["ipo_ueberfaellig"]
    assert f["quiet"]["ruhend"] and not f["late"]["ruhend"] and f["quiet"]["tage_seit_meldung"] > 45


def test_company_mention_needs_whole_words():
    assert registry._mentions_company("Exa raises $50M", "exa") and not registry._mentions_company("Example Corp soars in debut", "exa")


def test_ticker_check_against_sec_list(tmp_path):
    lst = listings()
    lst["sec"]["tickers"] = ["QNTM", "ORCL", "ORBT", "EXAC", "AI"]
    assert registry.ticker_known("ORCL", lst) is True and registry.ticker_known("ZZZZ", lst) is False
    assert registry.ticker_known("IQM.HE", lst) is None and registry.ticker_known("", lst) is None
    assert registry.ticker_known("ZZZZ", {}) is None  # Liste nicht geladen: nicht behaupten
    store = build(tmp_path, [row("Oracle", "Sonstiges", ticker="ORCL"), row("Phantom Co", "IPO geplant", ticker="ZZZZ")], lst)
    assert store.companies["firmen"]["oracle"]["ticker_belegt"] is True
    assert store.companies["firmen"]["phantom"]["ticker_belegt"] is False


def test_sector_pulse(tmp_path):
    rows = [row("A Quantum", score=90, sektoren=["Quantencomputing"]), row("B Quantum", "Finanzierungsrunde", score=70,
            sektoren=["Quantencomputing"], t="2026-10-01T00:00:00+00:00"), row("C Grid", score=60, sektoren=["Energie"])]
    store = build(tmp_path, rows, {})
    p = store.companies["sektor_puls"]
    assert p["Quantencomputing"]["firmen"] == 2 and p["Quantencomputing"]["neu_7d"] == 1
    assert p["Quantencomputing"]["durchschnitt_score"] == 80 and p["Quantencomputing"]["ipo_aktiv"] == 1
    assert p["Quantencomputing"]["staerkste"][0]["name"] == "A Quantum" and p["Energie"]["firmen"] == 1


def test_calendar_items_become_a_source_for_new_candidates():
    kw = CFG["sources"]["edgar"]["form_d_keywords"]
    items = listing.calendar_items(listings(), kw, NOW)
    titles = sorted(i.title for i in items)
    assert titles == ["IPO-Kalender (Nasdaq): Helion Fusion Labs – IPO angesetzt",
                      "IPO-Kalender (Nasdaq): Photonic Quantum Systems Inc. – IPO beantragt",
                      "IPO-Kalender (Nasdaq): Quantum Forge Inc. – Börsengang erfolgt (zu Kurs festgelegt)"]
    helion = next(i for i in items if "Helion" in i.title)
    assert "14.00-16.00" in helion.text and "2026-12-17" in helion.text and helion.source == "nasdaq_ipo"
    # Statuswechsel = neue Meldung, derselbe Status = gleiche ID
    assert listing.calendar_items(listings(), kw, NOW)[0].id == items[0].id
    assert listing.calendar_items({}, kw, NOW) == [] and listing.calendar_result({}, CFG, NOW) is None


def test_calendar_source_flows_into_run_and_failure_is_visible(tmp_path):
    seen = []

    class An:
        model = "fake"

        def analyze(self, items):
            seen.extend(i.source for i in items)
            return []

    status = main.run(CFG, Store(tmp_path), An(), results=[], now=NOW, sleep=lambda s: None, force=True, listings=listings(),
                      research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert set(seen) == {"nasdaq_ipo"} and status["neue_meldungen"] == 3
    assert status["quellen"][-1]["name"] == "nasdaq_ipo" and status["quellen"][-1]["ok"]
    bad = {"sec": {"ok": False, "fehler": "x", "index": {}}, "nasdaq": {"ok": False, "fehler": "503", "zeilen": []}}
    status = main.run(CFG, Store(tmp_path / "b"), An(), results=[], now=NOW, sleep=lambda s: None, listings=bad,
                      research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert status["quellen"][-1] == {"name": "nasdaq_ipo", "ok": False, "anzahl": 0, "fehler": "503"}


def test_otc_shell_with_same_name_is_not_taken_as_listing(tmp_path):
    lst = {"sec": {"ok": True, "index": listing.parse_sec_tickers({"fields": ["cik", "name", "ticker", "exchange"],
           "data": [[9, "Plaidco Inc", "PLDC", "OTC"]]}), "tickers": ["PLDC"]}}
    store = build(tmp_path, [row("Plaidco", "IPO geplant")], lst)
    assert store.assessments[0]["ereignis"] == "IPO geplant"


def test_fetch_listings_parses_responses_and_survives_partial_failure(monkeypatch):
    class Resp:
        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    calls = []

    def fake_get(url, **kw):
        calls.append((url, kw.get("headers")))
        if "sec.gov" in url:
            return Resp(json.loads((FIX / "sec_tickers.json").read_text()))
        if "2026-11" in url:
            raise OSError("429")
        return Resp(json.loads((FIX / "nasdaq_ipo.json").read_text()))

    monkeypatch.setattr(listing, "_get", fake_get)
    out = listing.fetch_listings(CFG, NOW)
    assert out["sec"]["ok"] and "QNTM" in out["sec"]["tickers"]
    assert out["nasdaq"]["ok"] and len(out["nasdaq"]["zeilen"]) == 4 and "2026-11" in out["nasdaq"]["fehler"]
    assert any(h and h.get("Referer") for u, h in calls if "nasdaq" in u)


# ---------- Anthropic-Fall: börsennotiert laut SEC, Analyse sagt noch "IPO geplant" ----------

def sec_only():
    idx = listing.parse_sec_tickers(json.loads((FIX / "company_tickers.json").read_text()))
    return {"sec": {"ok": True, "fehler": "", "index": idx, "tickers": sorted(v["ticker"] for v in idx.values())},
            "nasdaq": {"ok": False, "fehler": "", "zeilen": []}}


def test_sec_company_tickers_exact_match_only():
    idx = listing.parse_sec_tickers(json.loads((FIX / "company_tickers.json").read_text()))
    assert idx["anthropic"]["ticker"] == "ANT" and idx["exact sciences"]["ticker"] == "EXAS"
    store = Store(__import__("tempfile").mkdtemp())
    store.assessments = [row("Exa", "IPO geplant"), row("Anthropic", "IPO geplant")]
    registry.build(store, CFG, sec_only(), NOW)
    assert store.assessments[0]["ereignis"] == "IPO geplant"            # "Exa" ist nicht "Exact Sciences"
    assert store.assessments[1]["ereignis"] == "Börsengang erfolgt" and store.assessments[1]["boersenkuerzel"] == "ANT"


def test_fallback_to_company_tickers_json(monkeypatch):
    class Resp:
        def __init__(self, p):
            self.p = p

        def json(self):
            return self.p

    def fake_get(url, **kw):
        if "exchange" in url:
            raise OSError("404")
        return Resp(json.loads((FIX / "company_tickers.json").read_text()))

    monkeypatch.setattr(listing, "_get", fake_get)
    out = listing.fetch_listings(dict(CFG, listen={"sec_tickerliste": True, "nasdaq_ipo_kalender": False}), NOW)
    assert out["sec"]["ok"] and "ANT" in out["sec"]["tickers"]


def test_research_uses_sec_ticker_and_tells_gemini(tmp_path):
    from ole import research
    captured = {}

    class An:
        model = "fake"
        quota = None

        def analyze_company(self, ctx):
            captured["ctx"] = ctx
            return {"aktueller_stand": "IPO geplant", "boersenkuerzel": "", "urteil": "neutral"}  # Modell widerspricht

    class Cache:
        errors = {}
        asked = []

        def get(self, t):
            self.asked.append(t)
            return None

    store = Store(tmp_path)
    store.assessments = [row("Anthropic", "IPO geplant", t="2026-12-11T10:00:00+00:00")]
    registry.build(store, CFG, sec_only(), NOW)                       # wie vor der Analyse im Lauf
    cache = Cache()
    out = research.run_research(dict(CFG, analysis=dict(CFG["analysis"], batch_size=1)), store, An(), cache=cache,
                                news_fetcher=lambda *a: [], sleep=lambda s: None)
    assert out["analysen"] == 1 and "ANT" in cache.asked              # Kursanalyse läuft mit dem SEC-Kürzel
    assert captured["ctx"]["boersennotiert_laut_sec"] == {"ticker": "ANT", "quelle": "SEC company_tickers.json"}
    assert store.analyses["anthropic"]["markt"]["eigener_ticker"] == "ANT"
    registry.build(store, CFG, sec_only(), NOW)                       # nach der Analyse: Anzeige-Stand korrigiert
    assert store.analyses["anthropic"]["aktueller_stand"] == "Börsengang erfolgt"
    assert store.analyses["anthropic"]["aktueller_stand_modell"] == "IPO geplant"
    assert store.analyses["anthropic"]["boersenkuerzel"] == "ANT"


def test_company_news_adds_ipo_search_over_60_days(monkeypatch):
    from ole import sources as s
    seen_queries = []

    def fake_rows(query, days):
        seen_queries.append((query, days))
        if "IPO" in query:
            return [{"titel": "Anthropic debuts on Nasdaq", "quelle": "X", "datum": "2026-11-19", "url": "u"}]
        return [{"titel": "Anthropic news", "quelle": "Y", "datum": "2026-12-10", "url": "v"}]

    monkeypatch.setattr(s, "_news_rows", fake_rows)
    news = s.fetch_company_news("Anthropic", None)
    assert [n["titel"] for n in news] == ["Anthropic news", "Anthropic debuts on Nasdaq"]
    assert seen_queries == [('"Anthropic"', 7), ('"Anthropic" IPO', 60)]

    def failing(query, days):
        if "IPO" in query:
            raise OSError("429")
        return [{"titel": "t", "quelle": "", "datum": "2026-12-10", "url": ""}]

    monkeypatch.setattr(s, "_news_rows", failing)
    assert len(s.fetch_company_news("Anthropic", None)) == 1


def test_status_lists_sources_down_for_three_runs(tmp_path):
    class An:
        model = "fake"

        def analyze(self, items):
            return []

    store = Store(tmp_path)
    bad = [sources.SourceResult("edgar", False, 0, "403"), sources.SourceResult("whitehouse", True, 0)]
    for n in range(3):
        status = main.run(CFG, store, An(), results=list(bad), now=NOW, sleep=lambda s: None, listings={},
                          research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
        assert status["quellen_ausfall"] == (["edgar"] if n == 2 else [])


def test_registry_is_idempotent_across_runs(tmp_path):
    rows = [row("Quantum Forge", "IPO geplant"), row("Helion Fusion", "IPO-Gerücht"), row("Exa"), row("Exa Labs")]
    store = build(tmp_path, rows)
    snap = json.dumps([store.assessments, store.companies["firmen"], store.companies["zuordnung"]], sort_keys=True)
    for _ in range(3):
        registry.build(store, CFG, listings(), NOW)
    assert json.dumps([store.assessments, store.companies["firmen"], store.companies["zuordnung"]], sort_keys=True) == snap
    saved = Store(tmp_path)
    store.save({})
    assert Store(tmp_path).companies["firmen"].keys() == store.companies["firmen"].keys() and saved is not None


# ---------- Ausfall des Nasdaq-Kalenders darf nie den Lauf stören ----------

import pytest  # noqa: E402
import requests  # noqa: E402


class _Html:
    status_code = 200

    def json(self):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")  # HTML statt JSON


def _http_403(url, **kw):
    resp = requests.Response()
    resp.status_code = 403
    raise requests.HTTPError("403 Forbidden", response=resp)


def _timeout(url, **kw):
    raise requests.Timeout("timed out")


@pytest.mark.parametrize("failure", [_http_403, lambda u, **k: _Html(), _timeout,
                                     lambda u, **k: type("R", (), {"json": lambda s: {"data": "kaputt"}})()])
def test_nasdaq_failure_modes_never_raise_and_are_reported(monkeypatch, failure):
    monkeypatch.setattr(listing, "_get", failure)
    out = listing.fetch_listings(CFG, NOW)
    assert out["nasdaq"]["zeilen"] == [] and out["sec"]["index"] == {}
    assert out["sec"]["ok"] is False
    assert listing.calendar_result(out, CFG, NOW).count == 0


@pytest.mark.parametrize("failure", [_http_403, lambda u, **k: _Html(), _timeout])
def test_run_continues_with_other_sources_when_listings_fail(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(listing, "_get", failure)
    monkeypatch.setattr(main, "_fetch_listings", lambda cfg, now: listing.fetch_listings(cfg, now))  # echter Abruf
    rated = []

    class An:
        model = "fake"

        def analyze(self, items):
            rated.extend(i.id for i in items)
            return []

    ok_items = [sources.Item(id="n1", source="google_news", title="PsiQuantum raises $1B", text="", url="",
                             published="2026-12-11T10:00:00+00:00")]
    status = main.run(CFG, Store(tmp_path), An(), results=[sources.SourceResult("google_news", True, 1, "", ok_items)],
                      now=NOW, sleep=lambda s: None, force=True,
                      research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert rated == ["n1"] and status["neue_meldungen"] == 1
    names = {q["name"]: q for q in status["quellen"]}
    assert names["google_news"]["ok"] and names["nasdaq_ipo"]["ok"] is False and names["nasdaq_ipo"]["fehler"]


def test_run_survives_listing_code_raising_unexpectedly(tmp_path, monkeypatch):
    def boom(cfg, now):
        raise RuntimeError("unerwartet")

    monkeypatch.setattr(main, "_fetch_listings", boom)

    class An:
        model = "fake"

        def analyze(self, items):
            return []

    status = main.run(CFG, Store(tmp_path), An(), results=[], now=NOW, sleep=lambda s: None,
                      research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert status["quellen"][-1]["name"] == "nasdaq_ipo" and not status["quellen"][-1]["ok"]


def test_nasdaq_timeout_stops_after_first_month(monkeypatch):
    calls = []

    def slow(url, **kw):
        calls.append(url)
        raise requests.Timeout("timed out")

    monkeypatch.setattr(listing, "_get", slow)
    listing.fetch_listings(dict(CFG, listen={"sec_tickerliste": False, "nasdaq_ipo_kalender": True}), NOW)
    assert len(calls) == 1


def test_ticker_names_from_sec_list_and_funds():
    from types import SimpleNamespace
    store = SimpleNamespace(analyses={"x": {"markt": {"kennzahlen": {"VRT": {}, "QQQ": {}, "ZZZZ": {}},
                                                       "verlauf": {"VRT": []}, "muster": {"treffer": [{"ticker": "VRT"}]}}}})
    listings = {"sec": {"index": {"vertiv": {"name": "Vertiv Holdings Co", "ticker": "VRT"}}}}
    names = registry.ticker_names(store, listings, {"ZZZZ": "Alte Firma", "OLD": "weg"})
    assert names == {"VRT": "Vertiv Holdings Co", "QQQ": "Invesco QQQ (Nasdaq-100)", "ZZZZ": "Alte Firma"}


def test_sec_ticker_names_keep_every_ticker_and_prefer_exchange():
    raw = {"fields": ["cik", "name", "ticker", "exchange"], "data": [
        [1, "ALTER MANTEL CORP", "ABC", "OTC"],
        [2, "ECHTE FIRMA CO", "ABC", "NYSE"],
        [3, "NVIDIA CORP", "NVDA", "Nasdaq"]]}
    names = {t: v["name"] for t, v in listing.sec_ticker_info(raw).items()}
    assert names == {"ABC": "ECHTE FIRMA CO", "NVDA": "NVIDIA CORP"}
    idx = listing.parse_sec_tickers({"data": [[1, "ACME HOLDINGS INC", "ACMEF", "OTC"], [2, "Acme Holdings Corp", "ACME", "Nasdaq"]]})
    assert idx["acme"]["ticker"] == "ACME"  # echte Börse verdrängt den früheren OTC-Eintrag
    from types import SimpleNamespace
    store = SimpleNamespace(analyses={"x": {"markt": {"kennzahlen": {"ABC": {}, "NVDA": {}}}}})
    out = registry.ticker_names(store, {"sec": {"namen": names, "index": {}}}, {"ABC": "Alter Mantel Corp"})
    assert out == {"ABC": "Echte Firma Co", "NVDA": "Nvidia Corp"}


def test_sec_filings_count_as_ipo_evidence_only_without_ticker(tmp_path):
    rw = {"ereignisse": [{"form": "RW", "datum": "2026-12-01", "url": "u"}]}
    b4 = {"ereignisse": [{"form": "424B4", "datum": "2026-12-01", "url": "u"}]}
    store = Store(tmp_path)
    store.assessments = [row("Alt Chip", "Finanzierungsrunde", ticker="ALTC"), row("Neu Quantum", "IPO-Antrag")]
    store.analyses, store.events = {}, {"alt chip": rw, "neu quantum": b4}
    registry.build(store, CFG, {"sec": {"ok": False, "index": {}}, "nasdaq": {"ok": False, "zeilen": []}}, NOW)
    f = store.companies["firmen"]
    assert f["alt chip"]["ipo"] == {}                                   # Rückzug eines Shelf-Antrags: kein IPO-Ereignis
    assert f["neu quantum"]["ipo"]["status"] == "erfolgt" and f["neu quantum"]["status"] == "Börsengang erfolgt"


def test_sec_listing_found_via_alias():
    """SEC führt SpaceX als "Space Exploration Technologies Corp": ohne Alias bliebe die Firma fälschlich in der IPO-Pipeline."""
    from ole import listing, registry
    index = listing.parse_sec_tickers({"0": {"cik_str": 1181412, "ticker": "SPCX", "title": "SPACE EXPLORATION TECHNOLOGIES CORP"}})
    listings = {"sec": {"index": index}}
    assert registry.listing_evidence("spacex", "SpaceX", "", listings) is None
    ev = registry.listing_evidence("spacex", "SpaceX", "", listings, ["space exploration technologies"])
    assert ev["status"] == "erfolgt" and ev["ticker"] == "SPCX"


def test_ticker_from_assessment_confirmed_by_sec_name():
    from ole import listing, registry
    index = listing.parse_sec_tickers({"0": {"ticker": "AMD", "title": "ADVANCED MICRO DEVICES INC"},
                                       "1": {"ticker": "DJT", "title": "Trump Media & Technology Group Corp."}})
    listings = {"sec": {"index": index}}
    assert registry.listing_evidence("amd", "AMD", "AMD", listings)["status"] == "erfolgt"
    assert registry.listing_evidence("tae", "TAE", "DJT", listings) is None   # fremdes Kürzel: Name passt nicht


def test_sec_ticker_without_exchange_is_not_listed():
    """Reserviertes Kürzel ohne Börse (SPAC-Fusion, verschobener Börsengang) ist kein Börsengang."""
    from ole import listing, registry
    raw = {"fields": ["cik", "name", "ticker", "exchange"],
           "data": [[1, "Prologium Holding Inc.", "PRLG", None], [2, "Our Bond, Inc.", "OBAI", "Nasdaq"]]}
    index = listing.parse_sec_tickers(raw)
    listings = {"sec": {"ok": True, "index": index, "mit_boerse": True}}
    assert registry.listing_evidence("prologium", "ProLogium", "PRLG", listings) is None
    assert registry.listing_evidence("our bond", "Our Bond", "OBAI", listings)["status"] == "erfolgt"


# ---------- Ersatzkalender (Yahoo) und falsche Kürzel ----------

def _yahoo_row(company, symbol, day, exchange="Nasdaq", action="Expected"):
    return {"Symbol": symbol, "Company": company, "Exchange": exchange, "Date": f"{day} 05:00:00+00:00", "Action": action}


def test_yahoo_steps_in_when_nasdaq_is_down(monkeypatch):
    rows = [_yahoo_row("Helion Power Inc. Class A Common Stock", "HLNP", "2026-12-20"),
            _yahoo_row("AI Power Infrastructure ETF", "AIPW", "2026-12-20"),               # kein Börsengang einer Firma
            _yahoo_row("Fusion Acquisition Corp. Units", "FUSEU", "2026-12-20"),            # Mantel
            _yahoo_row("Oracle Corp", "ORCL", "2026-12-20", "NYSE"),                        # wechselt nur die Börse
            _yahoo_row("LIS Technologies Inc. Common Stock", "LIS", "2026-12-08"),          # vergangen: belegt nichts
            _yahoo_row("Trinzic Robotics, Inc.", "TZIC", "2027-01-04", float("nan"))]
    monkeypatch.setattr(listing, "_yahoo_ipo", lambda now: rows)
    sec = json.loads((FIX / "sec_tickers.json").read_text())

    def get(url, **k):
        if "nasdaq" in url:
            raise RuntimeError("timed out")
        return type("R", (), {"json": lambda s: sec})()
    monkeypatch.setattr(listing, "_get", get)
    out = listing.fetch_listings(CFG, NOW)["nasdaq"]
    assert [(r["name"], r["ticker"], r["status"], r["boerse"]) for r in out["zeilen"]] == [
        ("Helion Power Inc.", "HLNP", "bevorstehend", "Nasdaq"), ("Trinzic Robotics, Inc.", "TZIC", "bevorstehend", "")]
    assert out["ok"] and "Yahoo" in out["fehler"]                                          # im Dashboard sichtbar, dass Ersatz läuft
    item = listing.calendar_items({"nasdaq": out}, ["power"], NOW)[0]
    assert "Yahoo" in item.title and "Nasdaq-IPO" not in item.text and "yahoo" in item.url


def test_unknown_ticker_is_replaced_by_the_one_the_sec_lists(tmp_path):
    index = {"fiserv": {"name": "FISERV INC", "ticker": "FISV", "boerse": "Nasdaq"},
             "lis": {"name": "LIS Technologies Inc", "ticker": "LIS", "boerse": "Nasdaq"}}
    sec = {"ok": True, "fehler": "", "index": index, "mit_boerse": True, "tickers": ["FISV", "LIS"],
           "namen": {"FISV": "FISERV INC", "LIS": "LIS Technologies Inc"}}
    rows = [row("Fiserv", "Sonstiges", ticker="FI"),
            row("LIS Technologies", "Börsengang erfolgt", t="2026-12-09T10:00:00+00:00", ticker="LIS"),
            row("LIS Technologies", "Börsengang erfolgt", ticker="LIST")]
    firms = build(tmp_path, rows, {"sec": sec, "nasdaq": {"ok": True, "zeilen": []}}).companies["firmen"]
    assert firms["fiserv"]["boersenkuerzel"] == "FISV" and firms["fiserv"]["ticker_belegt"]
    assert firms["lis"]["boersenkuerzel"] == "LIS" and firms["lis"]["boersennotiert"]
    assert registry.pick_ticker("Foo", ["XXXX", "LIS"], {"sec": sec}) == "XXXX"             # fremdes Kürzel wird nicht übernommen


def test_subsidiary_runs_under_the_listed_parent(tmp_path):
    sec = {"ok": True, "fehler": "", "mit_boerse": True, "tickers": ["TSM"], "namen": {"TSM": "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD"},
           "index": listing.parse_sec_tickers({"fields": ["cik", "name", "ticker", "exchange"],
                                               "data": [[1046179, "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD", "TSM", "NYSE"]]})}
    old = row("TSMC Arizona", "Staatsbeteiligung/-auftrag", ticker="TSM")
    del old["aliase"]                                                    # ältere Bewertungen haben das Feld nicht
    store = build(tmp_path, [old], {"sec": sec, "nasdaq": {"ok": True, "zeilen": []}},
                  {"tsmc arizona": {"firma": "TSMC Arizona", "analysiert_am": "2026-12-10T00:00:00+00:00"}})
    firm = store.companies["firmen"]["tsmc"]
    assert firm["name"] == "TSMC" and firm["boersennotiert"] and "TSMC Arizona" in firm["aliase"]
    assert set(store.analyses) == {"tsmc"} and store.companies["zuordnung"]["tsmc arizona"] == "tsmc"   # Watchlist zieht mit um


def test_listing_claimed_only_by_the_analysis_is_ignored(tmp_path):
    an = {"natrium": {"firma": "Natrium", "analysiert_am": "2026-12-11T00:00:00+00:00", "aktueller_stand": "Börsengang erfolgt", "news": []}}
    store = build(tmp_path, [row("Natrium", "Staatsbeteiligung/-auftrag")], analyses=an)
    for _ in range(2):                                                   # bleibt über mehrere Läufe stabil
        firm = store.companies["firmen"]["natrium"]
        assert firm["status"] == "Staatsbeteiligung/-auftrag" and not firm["boersennotiert"]
        assert store.analyses["natrium"]["aktueller_stand"] == "Staatsbeteiligung/-auftrag"
        registry.build(store, CFG, listings(), NOW)
