"""Robustheit: kaputte Dateien, Datumsformate, Vorfilter, Firmen-Auflösung."""
import json
from datetime import datetime, timezone

from ole import analyze, entities, main, sources
from ole.store import Store

CFG = main.load_config()
NOW = datetime(2026, 12, 11, 12, 17, tzinfo=timezone.utc)


def item(i, source="google_news", title="t", text="", published=""):
    return sources.Item(id=i, source=source, title=title, text=text, url="", published=published)


# ---------- Store ----------

def test_corrupt_json_does_not_stop_the_run(tmp_path):
    (tmp_path / "seen.json").write_text('{"abc": "2026-12-1')       # abgebrochen geschrieben
    (tmp_path / "assessments.json").write_text('{"falscher": "typ"}')  # Liste erwartet
    store = Store(tmp_path)
    assert store.seen == {} and store.assessments == []
    assert len(store.warnings) == 2
    assert (tmp_path / "seen.defekt").exists()


# ---------- Datum ----------

def test_dates_are_normalized_to_iso_utc():
    assert sources.to_iso("Fri, 11 Dec 2026 08:06:12 GMT") == "2026-12-11T08:06:12+00:00"
    assert sources.to_iso("2026-12-11T10:00:00.000Z") == "2026-12-11T10:00:00+00:00"
    assert sources.to_iso("Fri, 11 Dec 2026 09:00:00 -0500") == "2026-12-11T14:00:00+00:00"
    assert sources.to_iso("gestern") == "gestern" and sources.to_iso("") == ""


def test_feed_dates_are_iso():
    items = sources.parse_feed((__import__("pathlib").Path(__file__).parent / "fixtures" / "whitehouse.xml").read_bytes(),
                               "whitehouse")
    assert items[0].published == "" or items[0].published[4] == "-"


# ---------- Vorfilter ----------

def test_prefilter_drops_old_and_noise_but_keeps_ipo_filings():
    f = CFG["filter"]
    items = [
        item("alt", published="2026-11-01T00:00:00+00:00", title="IPO AI"),                        # zu alt
        item("rauschen", "truth_social", title="Happy Thanksgiving everyone", published="2026-12-11T10:00:00+00:00"),
        item("trump", "truth_social", title="Quantum computing deal", published="2026-12-11T10:00:00+00:00"),
        item("sec", "edgar_ipo", title="IPO-Antrag (S-1): Boring Bakery", published="2026-12-11T10:00:00+00:00"),
        item("undatiert", "google_news", title="x"),
    ]
    keep, skipped = sources.prefilter(items, f, NOW)
    assert [i.id for i in keep] == ["trump", "sec", "undatiert"]
    assert [i.id for i in skipped] == ["alt", "rauschen"]
    assert sources.prefilter(items, {}, NOW) == (items, [])


def test_run_skips_noise_without_ai_request(tmp_path):
    class Never:
        model = "fake"

        def analyze(self, items):
            raise AssertionError("keine KI-Anfrage erwartet")

    noise = [item(f"n{i}", "truth_social", title="Have a great weekend", published="2026-12-11T10:00:00+00:00")
             for i in range(5)]
    res = [sources.SourceResult("truth_social", True, 5, "", noise)]
    store = Store(tmp_path)
    status = main.run(CFG, store, Never(), results=res, sleep=lambda s: None, now=NOW, force=True,
                      research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert status["uebersprungen"] == 5 and status["neue_meldungen"] == 0
    assert len(store.seen) == 5  # nicht noch einmal anfassen


# ---------- Firmen-Auflösung ----------

def test_canonical_key_merges_name_variants():
    k = entities.canonical_key
    assert k("Exa") == k("Exa Labs") == "exa"
    assert k("Havuja Solutions") == k("Havuja") == "havuja"
    assert k("DeepSeek AI") == k("Deepseek") == "deepseek"
    assert k("AI Labs") != ""                                  # nichts übrig: Rechtsform-Rest bleibt
    assert k("Acme Holdings, Inc.") == "acme"


def row(firma, key=None, ticker="", aliase=(), t="2026-12-11T10:00:00+00:00"):
    return {"firma": firma, "firma_key": key or analyze.normalize_company(firma), "boersenkuerzel": ticker,
            "aliase": list(aliase), "ereignis": "Finanzierungsrunde", "bewertet_am": t, "score": 70}


def test_resolve_merges_variants_spaces_ticker_and_aliases_but_not_siblings():
    rows = [row("Exa"), row("Exa Labs"), row("Exa"), row("Deep Seek"), row("DeepSeek"),
            row("TSMC", ticker="TSM"), row("TSMC Arizona", ticker="TSM"),
            row("Atom Computing"), row("Atom Energy"),
            row("Mistral AI", aliase=["Mistral SAS"]), row("Mistral SAS"),
            row("Nvidia", ticker="NVDA"), row("Rando Startup", ticker="NVDA")]  # gleiches Kürzel, aber fremder Name
    m = entities.resolve(rows)
    assert m["exa"] == m["exa labs"] == "exa"
    assert m["deep seek"] == m["deepseek"]
    assert m["tsmc"] == m["tsmc arizona"]
    assert m["atom computing"] != m["atom energy"]
    assert m["mistral"] == m["mistral sas"]
    assert m["nvidia"] != m["rando startup"]


def test_apply_rekeys_rows_and_moves_analyses(tmp_path):
    store = Store(tmp_path)
    store.assessments = [row("Exa", "exa"), row("Exa Labs", "exa labs"), row("Havuja Solutions", "havuja solutions")]
    store.analyses = {"exa": {"firma": "Exa", "analysiert_am": "2026-12-10T00:00:00+00:00"},
                      "exa labs": {"firma": "Exa Labs", "analysiert_am": "2026-12-11T00:00:00+00:00"}}
    entities.apply(store)
    assert {r["firma_key"] for r in store.assessments[:2]} == {"exa"}
    assert store.assessments[2]["firma_key"] == "havuja"
    assert list(store.analyses) == ["exa"] and store.analyses["exa"]["firma"] == "Exa Labs"  # neuere gewinnt
    before = json.dumps(store.assessments)
    entities.apply(store)  # idempotent
    assert json.dumps(store.assessments) == before


def test_known_mapping_keeps_chosen_key_stable():
    rows = [row("Exa Labs", "exa labs"), row("Exa Labs", "exa labs"), row("Exa", "exa")]
    assert entities.resolve(rows, known={"exa labs": "exa labs", "exa": "exa labs"})["exa"] == "exa labs"


def test_clean_assessment_piggyback_fields():
    it = item("i1", title="X raises")
    raw = {"firma": "Exa Labs", "ereignis": "Finanzierungsrunde", "aliase": ["Exa"], "ipo_zeitraum": "Q2 2027",
           "bewertung_mrd_usd": "3.0", "finanzierung_mio_usd": 0}
    a = analyze.clean_assessment(raw, it, CFG, "m")
    assert a["firma_key"] == "exa" and a["aliase"] == ["Exa"] and a["ipo_zeitraum"] == "Q2 2027"
    assert a["bewertung_mrd_usd"] == 3.0 and a["finanzierung_mio_usd"] is None


def test_open_ai_spelling_merges_into_openai():
    rows = [row("OpenAI"), row("Open AI")]
    m = entities.resolve(rows, config_aliases=CFG["firmen_aliase"])
    assert m["open"] == m["openai"] == "openai"


def test_catch_up_flag_is_cleared_when_nothing_is_open(tmp_path):
    from ole import quota as qmod

    class An:
        model = "fake"

        def __init__(self):
            self.quota = qmod.QuotaBook({})

        def analyze(self, items):
            raise AssertionError("nichts zu bewerten")

    an = An()
    an.quota.set_catch_up("bewertung", True)
    main.run(CFG, Store(tmp_path), an, results=[sources.SourceResult("google_news", True, 0, "", [])], now=NOW,
             sleep=lambda s: None, research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert not an.quota.catch_up("bewertung")


def test_research_crash_keeps_paid_assessments(tmp_path):
    from ole import quota as qmod

    class An:
        model = "fake"

        def __init__(self):
            self.quota = qmod.QuotaBook({})

        def analyze(self, items):
            return [analyze.clean_assessment({"firma": "Foo Quantum", "ereignis": "Finanzierungsrunde"}, items[0], CFG, "f")]

        def analyze_company(self, c):
            raise AssertionError

    def boom(*a, **k):
        raise ZeroDivisionError("kaputte Kursdaten")

    store = Store(tmp_path)
    status = main.run(CFG, store, An(), results=[sources.SourceResult("google_news", True, 1, "", [item("z")])], now=NOW,
                      sleep=lambda s: None, force=True, research=boom)
    assert "Analyse-Fehler" in status["analyse_hinweis"] and status["neue_bewertungen"] == 1
    assert (tmp_path / "assessments.json").exists() and len(Store(tmp_path).assessments) == 1


def test_bad_market_data_for_one_company_does_not_block_others(tmp_path, monkeypatch):
    from ole import research as rs

    calls = []

    def fake_report(own, peers, cache, bench):
        calls.append(own)
        if len(calls) == 1:
            raise ValueError("NaN im Kurs")
        return {"eigener_ticker": own, "kennzahlen": {}, "verlauf": {}, "nach_boersengang": {}, "muster": {}, "fehler": {}}

    monkeypatch.setattr(rs, "market_report", fake_report)

    class An:
        model = "fake"

        def analyze_company(self, ctx):
            return {"urteil": "neutral"}

    store = Store(tmp_path)
    mk = lambda f, k: {"firma": f, "firma_key": k, "score": 80, "bewertet_am": "2026-12-11T10:00:00+00:00",  # noqa: E731
                       "ereignis": "IPO geplant", "sektoren": ["KI"], "boersenkuerzel": "", "vergleichsfirmen": [], "titel": "t"}
    store.assessments = [mk("Aaa", "aaa"), mk("Bbb", "bbb")]
    out = rs.run_research(dict(CFG, analysis=dict(CFG["analysis"], batch_size=1)), store, An(), cache=object(),
                          news_fetcher=lambda *a: [], sleep=lambda s: None)
    assert out["analysen"] == 2


def test_keyword_filter_matches_whole_acronyms_only():
    rx = sources.keyword_regex(CFG["filter"]["stichwoerter"])
    assert rx.search("We will win with AI chips") and rx.search("big investment in nuclear") and rx.search("IPO soon")
    assert not rx.search("I aim to be fair on this airline") and not rx.search("Happy Thanksgiving, great weekend")


def test_same_story_from_several_outlets_is_sent_once():
    gn = lambda i, t: item(i, title=t)  # noqa: E731
    items = [gn("1", "Atom Computing raises $200M Series B led by Acme Capital - Reuters"),
             gn("2", "Atom Computing raises $200M Series B, led by Acme Capital - TechCrunch"),
             gn("3", "Atom Computing raises $200M in Series B led by Acme Capital - The Verge"),
             gn("4", "Helion starts building fusion plant for Microsoft - Reuters"),
             item("5", "edgar_ipo", title="IPO-Antrag (S-1): Atom Computing raises $200M Series B led by Acme Capital")]
    kept, dropped = sources.dedupe_similar(items)
    assert [i.id for i in kept] == ["1", "4", "5"] and [i.id for i in dropped] == ["2", "3"]
    assert "TechCrunch" in kept[0].text and "The Verge" in kept[0].text
    assert kept[1].text == ""  # andere Geschichte bleibt unberührt


def test_run_marks_duplicate_stories_as_seen(tmp_path):
    seen_ids = []

    class An:
        model = "fake"

        def analyze(self, items):
            seen_ids.extend(i.id for i in items)
            return []

    dup = [item("a", title="PsiQuantum raises $1B for quantum computers - Reuters", published="2026-12-11T10:00:00+00:00"),
           item("b", title="PsiQuantum raises $1B for quantum computers - CNBC", published="2026-12-11T10:00:00+00:00")]
    store = Store(tmp_path)
    status = main.run(CFG, store, An(), results=[sources.SourceResult("google_news", True, 2, "", dup)], now=NOW,
                      sleep=lambda s: None, force=True, research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert seen_ids == ["a"] and status["uebersprungen"] == 1 and set(store.seen) == {"a", "b"}


def test_source_floor_keeps_status_right_even_if_model_is_vague():
    sec = sources.Item(id="s", source="edgar_ipo", title="IPO-Antrag (S-1): Foo", text="", url="")
    a = analyze.clean_assessment({"firma": "Foo", "ereignis": "Sonstiges", "eintrittswahrscheinlichkeit": 20}, sec, CFG, "m")
    assert a["ereignis"] == "IPO-Antrag" and a["eintrittswahrscheinlichkeit"] == 70
    rumor = analyze.clean_assessment({"firma": "Foo", "ereignis": "IPO-Gerücht", "eintrittswahrscheinlichkeit": 30}, sec, CFG, "m")
    assert rumor["ereignis"] == "IPO-Antrag"
    done = analyze.clean_assessment({"firma": "Foo", "ereignis": "IPO geplant"}, sources.Item(
        id="n", source="nasdaq_ipo", title="IPO-Kalender (Nasdaq): Foo – Börsengang erfolgt (zu Kurs festgelegt)", text="", url=""),
        CFG, "m")
    assert done["ereignis"] == "Börsengang erfolgt" and done["eintrittswahrscheinlichkeit"] == 100
    # nicht überschreiben, was höher ist oder kein IPO-Thema war
    up = analyze.clean_assessment({"firma": "Foo", "ereignis": "Börsengang erfolgt", "eintrittswahrscheinlichkeit": 100}, sec, CFG, "m")
    assert up["ereignis"] == "Börsengang erfolgt"
    fin = analyze.clean_assessment({"firma": "Foo", "ereignis": "Finanzierungsrunde", "eintrittswahrscheinlichkeit": 15}, sec, CFG, "m")
    assert fin["ereignis"] == "Finanzierungsrunde"


def test_prefilter_does_not_drop_realistic_trump_and_white_house_posts():
    f, now = CFG["filter"], NOW
    mk = lambda i, src, t: item(i, src, title=t, text="", published="2026-12-11T10:00:00+00:00")  # noqa: E731
    must_pass = [
        mk("p1", "truth_social", "Intel is doing great, the United States now owns 10%. Big win for America!"),
        mk("p2", "truth_social", "Just signed a deal with MP Materials. Rare earths are back in the USA."),
        mk("p3", "truth_social", "$500 BILLION investment into the USA, many thousands of jobs. Thank you SoftBank!"),
        mk("p4", "truth_social", "Stargate will build data centers all over Texas. Congratulations to Sam and Larry."),
        mk("p5", "whitehouse", "Fact Sheet: President Donald J. Trump Unleashes American Nuclear Energy"),
        mk("p6", "truth_social", "Westinghouse to build 10 large reactors, a great agreement."),
        mk("p7", "truth_social", "Acme Robotics Inc. will invest heavily in Ohio. Congratulations!"),
        mk("p8", "truth_social", "Nvidia chips will be sold with a 15% cut to the US. Tim Cook of Apple is coming to the Oval."),
    ]
    must_drop = [
        mk("d1", "truth_social", "Happy Thanksgiving to ALL! Have a great day with your families."),
        mk("d2", "truth_social", "Thank you to the great people of Pennsylvania! MAGA!"),
        mk("d3", "whitehouse", "Nominations Sent to the Senate"),
        mk("d4", "whitehouse", "Presidential Message on the Anniversary of Veterans Day"),
        mk("d5", "truth_social", "Watch Fox News tonight at 9 PM. Should be a very good interview!"),
    ]
    keep, skipped = sources.prefilter(must_pass + must_drop, f, now)
    assert {i.id for i in keep} == {i.id for i in must_pass}, [i.title for i in skipped if i in must_pass]
    assert {i.id for i in skipped} == {i.id for i in must_drop}


def test_dedupe_never_merges_different_companies_with_similar_headlines():
    a = item("a", title="Exa raises $50M in Series B funding led by Acme Capital - Reuters")
    b = item("b", title="Rogo raises $50M in Series B funding led by Acme Capital - Reuters")
    kept, dropped = sources.dedupe_similar([a, b])
    assert [i.id for i in kept] == ["a", "b"] and dropped == []


# ---------- Review-Korrekturen ----------

def test_force_only_with_sofort_input(monkeypatch):
    from ole import main as m
    seen = {}
    monkeypatch.setattr(m, "load_config", lambda: {"llm": {}, "gemini": {"models": ["x"]}})
    monkeypatch.setattr(m, "make_analyzer", lambda cfg, quota=None: None)
    monkeypatch.setattr(m, "Store", lambda d: type("S", (), {"quota": {}})())

    def fake_run(cfg, store, analyzer, force=False):
        seen["force"] = force
        return {"quellen": [], "neue_meldungen": 0, "verarbeitet": 0, "neue_bewertungen": 0, "ki_anfragen": 0,
                "anbieter": None, "hinweis": "", "analysen": 0, "analyse_hinweis": "", "modell_fehler": [],
                "modell_fehler_text": []}
    monkeypatch.setattr(m, "run", fake_run)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.delenv("OLE_SOFORT", raising=False)
    m.main(["--dry-run"])
    assert seen["force"] is False  # stündlicher Anstoß über cron-job.org
    monkeypatch.setenv("OLE_SOFORT", "true")
    m.main(["--dry-run"])
    assert seen["force"] is True


def test_pending_items_survive_until_rated(tmp_path):
    from datetime import datetime, timezone
    from ole import main as m
    from ole.sources import Item, SourceResult
    from ole.store import Store
    cfg = m.load_config()
    cfg = dict(cfg, llm=dict(cfg["llm"], bewerten_alle_stunden=3), analysis=dict(cfg["analysis"], enabled=False), filter={})
    now = datetime(2026, 12, 11, 10, 29, tzinfo=timezone.utc)  # 10 % 3 != 0: nur sammeln
    item = Item("abc", "edgar_form_d", "Finanzierungsrunde gemeldet (Form D): Q Quantum Inc", "t", "", now.isoformat())

    class A:
        calls = 0
        def analyze(self, batch):
            A.calls += 1
            return []
    no_listings = {"sec": {"ok": False, "index": {}}, "nasdaq": None}
    m.run(cfg, Store(tmp_path), A(), results=[SourceResult("edgar", True, 1, "", [item])], now=now, listings=no_listings)
    assert A.calls == 0 and Store(tmp_path).pending[0]["id"] == "abc"
    # Zwei Stunden später ist die Meldung nicht mehr im Feed, wird aber trotzdem bewertet
    later = now.replace(hour=12)
    m.run(cfg, Store(tmp_path), A(), results=[SourceResult("edgar", True, 0, "", [])], now=later, listings=no_listings)
    st = Store(tmp_path)
    assert A.calls == 1 and "abc" in st.seen and st.pending == []
