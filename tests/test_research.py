import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

from ole import analyze, main, market, research
from ole.store import Store

CFG = main.load_config()
# In config.yaml ist die Websuche aus (kostenlos); der Weg mit Websuche bleibt getestet.
MIT_SUCHE = dict(CFG, gemini=dict(CFG["gemini"], web_search=True), claude=dict(CFG["claude"], web_search=True))


def series(n=900, seed=0, drift=0.0005, start="2022-01-03"):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n)
    return pd.Series(100 * np.exp(np.cumsum(drift + rng.normal(0, 0.02, n))), index=idx)


# ---------- Kennzahlen ----------

def test_metrics_basic():
    s = pd.Series(np.linspace(100, 200, 400), index=pd.bdate_range("2024-01-01", periods=400))
    m = market.metrics(s)
    assert m["kurs"] == 200.0 and m["rendite_1j"] > 0 and m["trend"] == "Aufwärtstrend"
    assert m["abstand_hoch_1j"] == 0.0 and m["max_rueckgang_1j"] == 0.0 and m["rsi14"] == 100.0


def test_weekly_path_starts_at_100():
    path = market.weekly_path(series())
    assert path[0][1] == 100.0 and 50 <= len(path) <= 54
    # dritter Wert: echter Schlusskurs der Woche (für den Tooltip im Dashboard)
    s = series()
    assert path[-1][2] == round(float(s.iloc[-1]), 4)
    assert abs(path[-1][1] - path[-1][2] / path[0][2] * 100) < 0.1


def test_clean_series_drops_timezone_and_bad_values():
    idx = pd.date_range("2024-01-01", periods=40, freq="D", tz="America/New_York")
    s = pd.Series([1.0] * 39 + [None], index=idx)
    out = market.clean_frame(s)["close"]
    assert out.index.tz is None and len(out) == 39


# ---------- Mustervergleich ----------

def test_find_analogs_finds_planted_pattern():
    s = series(n=1200, seed=1)
    vals = s.values.copy()
    shape = vals[-60:] / vals[-60] * vals[300]  # aktuelles Muster früher noch einmal einbauen
    vals[300:360] = shape
    s = pd.Series(vals, index=s.index)
    res = market.find_analogs({"OWN": s}, s)
    best = res["treffer"][0]
    assert best["ticker"] == "OWN" and best["aehnlichkeit"] > 0.99
    assert best["von"] == s.index[300].strftime("%Y-%m-%d")
    assert {"median_20t", "grundrate_median_60t", "anteil_positiv_60t"} <= res.keys()


def test_find_analogs_never_overlaps_present():
    s = series(n=400, seed=2)
    res = market.find_analogs({"OWN": s}, s)
    last_allowed = s.index[len(s) - 60 - 60 - 60]
    assert all(pd.Timestamp(r["von"]) <= last_allowed for r in res["treffer"])


def test_find_analogs_too_short():
    assert market.find_analogs({"X": series(n=30)}, series(n=30)) == {}


def test_post_listing():
    s = series(n=500, start="2023-03-01")
    pl = market.post_listing(s)
    assert pl["erster_handelstag"] == "2023-03-01" and pl["rendite_12m"] is not None
    assert market.post_listing(series(n=4000, start="2005-01-03")) is None  # zu alt


def test_price_cache_falls_back_and_remembers_errors():
    calls = []

    def broken(t):
        calls.append(t)
        raise RuntimeError("rate limit")

    def ok(t):
        return series(n=100)

    cache = market.PriceCache([broken, ok])
    assert cache.get("ionq") is not None and cache.get("IONQ") is not None and calls == ["IONQ"]
    bad = market.PriceCache([broken])
    assert bad.get("XYZ") is None and "rate limit" in bad.errors["XYZ"]


def test_market_report_with_and_without_ticker():
    data = {"OWN": series(seed=3), "P1": series(seed=4, start="2024-01-02", n=400), "QQQ": series(seed=5)}
    cache = market.PriceCache([lambda t: data[t]])
    rep = market.market_report("OWN", ["P1", "MISSING"], cache)
    assert set(rep["kennzahlen"]) == {"OWN", "P1", "QQQ"} and "MISSING" in rep["fehler"]
    assert rep["muster"]["treffer"] and "P1" in rep["nach_boersengang"]
    rep2 = market.market_report(None, ["P1"], cache)
    assert rep2["muster"] == {} and "P1" in rep2["kennzahlen"]


def test_valid_ticker():
    assert market.valid_ticker("BRK-B") and market.valid_ticker("IQM.HE")
    assert not market.valid_ticker("") and not market.valid_ticker("not a ticker")


# ---------- Auswahl und Ablauf ----------

def A(firma, score, when, **kw):
    return dict({"firma": firma, "firma_key": firma.lower(), "score": score, "bewertet_am": when.isoformat(),
                 "ereignis": "IPO geplant", "sektoren": ["Quantencomputing"], "boersenkuerzel": "",
                 "vergleichsfirmen": [], "titel": "t"}, **kw)


NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
ACFG = dict(CFG["analysis"], min_score=70, max_per_run=2, refresh_hours=24, min_hours_between=3)


def test_select_companies_rules():
    rows = [A("Hoch", 90, NOW), A("Niedrig", 50, NOW), A("Mittel", 75, NOW),
            A("Politik", 99, NOW, ereignis="Politik-Signal"), A("Frisch", 95, NOW - timedelta(hours=5))]
    analyses = {"frisch": {"analysiert_am": (NOW - timedelta(hours=1)).isoformat()}}
    picked = [k for k, _ in research.select_companies(rows, analyses, ACFG, NOW)]
    assert picked == ["hoch", "mittel"]


def test_select_reanalyzes_after_refresh_or_news():
    old = {"x": {"analysiert_am": (NOW - timedelta(days=4)).isoformat()}}
    assert research.select_companies([A("X", 80, NOW - timedelta(days=5))], old, ACFG, NOW)
    news = {"x": {"analysiert_am": (NOW - timedelta(days=2)).isoformat()}}
    assert research.select_companies([A("X", 80, NOW)], news, ACFG, NOW)
    recent = {"x": {"analysiert_am": (NOW - timedelta(hours=1)).isoformat()}}
    assert not research.select_companies([A("X", 80, NOW)], recent, ACFG, NOW)  # neue Meldung, aber erst 1 h her
    day_old = {"x": {"analysiert_am": (NOW - timedelta(hours=25)).isoformat()}}
    assert research.select_companies([A("X", 80, NOW - timedelta(days=9))], day_old, ACFG, NOW)  # > 24 h: immer neu


def test_peers_for_merges_gemini_and_sector_peers():
    rows = [A("Q", 80, NOW, vergleichsfirmen=["ionq", "ABC", "bad ticker"], boersenkuerzel="ABC")]
    peers = research.peers_for(rows, "ABC", CFG)
    assert peers[0] == "IONQ" and "ABC" not in peers and "RGTI" in peers and len(peers) <= 5


class FakeAnalyzer:
    model = "fake"

    def __init__(self):
        self.contexts = []

    def analyze_company(self, context):
        self.contexts.append(context)
        return {"urteil": "positiv", "fazit": "f", "kursanalyse": "k", "mustervergleich": "m",
                "nachrichtenlage": "n", "chancen": ["c"], "risiken": ["r"], "beobachten": ["b"]}


def test_run_research_end_to_end(tmp_path):
    store = Store(tmp_path)
    store.assessments = [A("Quanta", 88, datetime.now(timezone.utc), boersenkuerzel="OWN", vergleichsfirmen=["P1"])]
    data = {"OWN": series(seed=3), "P1": series(seed=4)}
    cache = market.PriceCache([lambda t: data[t]])
    news = lambda name, ticker: [{"titel": f"{name} wächst", "quelle": "X", "datum": "2026-12-10", "url": "https://e.com"}]  # noqa: E731
    an = FakeAnalyzer()
    cfg = dict(CFG, analysis=dict(CFG["analysis"], min_score=70))
    st = research.run_research(cfg, store, an, cache=cache, news_fetcher=news, sleep=lambda s: None)
    assert st["analysen"] == 1
    saved = store.analyses["quanta"]
    assert saved["urteil"] == "positiv" and saved["news"][0]["titel"] == "Quanta wächst"
    assert "OWN" in saved["markt"]["kennzahlen"] and saved["markt"]["muster"]["treffer"]
    ctx = an.contexts[0]
    assert ctx["kurse"]["eigener_ticker"] == "OWN" and ctx["aktuelle_schlagzeilen"]
    json.dumps(saved)  # muss als JSON speicherbar sein


def test_analyze_company_cleans_output():
    reply = {"urteil": "Positiv!", "fazit": "f", "kursanalyse": "k", "mustervergleich": "m", "nachrichtenlage": "n",
             "chancen": ["a", " ", "b"], "risiken": [], "beobachten": ["x"] * 9}
    models = SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text=json.dumps(reply)))
    an = analyze.GeminiAnalyzer("k", "m", CFG, client=SimpleNamespace(models=models), sleep=lambda s: None)
    out = an.analyze_company({"firma": {}})  # einzelnes Objekt statt Liste wird auch akzeptiert
    assert out["urteil"] == "positiv" and out["chancen"] == ["a", "b"] and len(out["beobachten"]) == 5


def test_main_run_calls_research_when_enabled(tmp_path):
    class Both(FakeAnalyzer):
        def analyze(self, items):
            return []

    called = []
    status = main.run(CFG, Store(tmp_path), Both(), results=[], sleep=lambda s: None, force=True,
                      research=lambda cfg, store, an, sleep: called.append(1) or {"analysen": 2, "analyse_hinweis": ""})
    assert called and status["analysen"] == 2


def test_analyze_company_reads_current_status_and_ticker():
    reply = {"aktueller_stand": "Börsengang erfolgt", "boersenkuerzel": "anth", "urteil": "positiv", "fazit": "f",
             "kursanalyse": "k", "mustervergleich": "m", "nachrichtenlage": "n", "chancen": [], "risiken": [], "beobachten": []}
    seen = {}

    def gen(**kw):
        if kw["config"].tools:  # Faktencheck per Google-Suche
            return SimpleNamespace(text="### 1\n- seit 2026 an der Nasdaq (ANTH)", candidates=[])
        seen.update(kw)
        return SimpleNamespace(text=json.dumps({"analysen": [dict(reply, id="1")]}))

    an = analyze.GeminiAnalyzer("k", "m", MIT_SUCHE, client=SimpleNamespace(models=SimpleNamespace(generate_content=gen)),
                                sleep=lambda s: None)
    out = an.analyze_company({"firma": {"firma": "Anthropic"}})
    assert out["faktencheck"] == "- seit 2026 an der Nasdaq (ANTH)" and not out["websuche_fehler"]
    assert "ANTH" in json.loads(seen["contents"])["firmen"][0]["faktencheck_websuche"]
    assert out["aktueller_stand"] == "Börsengang erfolgt" and out["boersenkuerzel"] == "ANTH"
    assert "Heute ist der" in seen["config"].system_instruction


def test_prompts_contain_today_and_ipo_done_hint():
    p = analyze.system_prompt(CFG["sectors"])
    assert analyze.today() in p and "Börsengang erfolgt" in p and "set IPO record" in p


def test_ticker_found_by_analysis_triggers_price_analysis():
    rows = [A("Anthropic", 90, NOW - timedelta(days=1))]
    found = {"anthropic": {"analysiert_am": (NOW - timedelta(hours=2)).isoformat(), "boersenkuerzel": "ANTH",
                           "markt": {"eigener_ticker": None}}}
    assert research.select_companies(rows, found, ACFG, NOW)  # wird nachgeholt
    assert research.own_ticker(rows, found["anthropic"]) == "ANTH"
    found["anthropic"]["markt"]["eigener_ticker"] = "ANTH"
    assert not research.select_companies(rows, found, ACFG, NOW)  # danach nicht nochmal


def test_select_orders_missing_first_then_oldest():
    rows = [A("Alt", 99, NOW - timedelta(days=9)), A("Neu", 71, NOW), A("Mittel", 80, NOW - timedelta(days=9))]
    analyses = {"alt": {"analysiert_am": (NOW - timedelta(hours=30)).isoformat()},
                "mittel": {"analysiert_am": (NOW - timedelta(hours=40)).isoformat()}}
    picked = [k for k, _ in research.select_companies(rows, analyses, dict(ACFG, max_per_run=5), NOW)]
    assert picked == ["neu", "mittel", "alt"]


# ---------- Anbieter-Wahl ----------

def test_choose_provider():
    assert main.choose_provider(CFG, {}) == "gemini"
    assert main.choose_provider(CFG, {"ANTHROPIC_API_KEY": "x"}) == "claude"
    assert main.choose_provider(CFG, {"ANTHROPIC_API_KEY": "x", "LLM_PROVIDER": "gemini"}) == "gemini"
    assert main.choose_provider(CFG, {"ANTHROPIC_API_KEY": ""}) == "gemini"  # leeres Secret = nicht gesetzt


# ---------- Claude ----------

from ole import claude_llm  # noqa: E402


def test_strict_schema_inlines_refs_and_requires_everything():
    sch = claude_llm.strict_schema(analyze.Antwort)
    item = sch["properties"]["bewertungen"]["items"]
    assert "$defs" not in json.dumps(sch) and "$ref" not in json.dumps(sch)
    assert item["additionalProperties"] is False and set(item["required"]) == set(item["properties"])
    assert item["properties"]["kriterien"]["additionalProperties"] is False


def block(type_, **kw):
    return SimpleNamespace(type=type_, **kw)


class FakeClaude:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return self.responses.pop(0)


def test_claude_analyzer_assessments():
    reply = {"bewertungen": [{"item_id": "i1", "firma": "Acme Quantum", "ereignis": "IPO-Antrag", "sektoren": ["Quantencomputing"],
                              "rolle": "Hardware", "zusammenfassung": "z", "kriterien": {"markt": 8}, "eintrittswahrscheinlichkeit": 80,
                              "sicherheit": "hoch", "begruendung": "b", "risiken": "r", "boersenkuerzel": "", "vergleichsfirmen": ["IONQ"]}]}
    fake = FakeClaude([SimpleNamespace(stop_reason="end_turn", content=[block("thinking", thinking=""), block("text", text=json.dumps(reply))])])
    an = claude_llm.ClaudeAnalyzer(CFG, client=fake)
    item = analyze.Item(id="i1", source="edgar_ipo", title="t", text="x", url="")
    rows = an.analyze([item])
    assert rows[0]["firma"] == "Acme Quantum" and rows[0]["modell"] == "claude-haiku-5-5"
    call = fake.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["output_config"]["effort"] == "low"
    assert call["output_config"]["format"]["type"] == "json_schema" and "Heute ist der" in call["system"]


def test_claude_analyze_company_with_web_search():
    cite = SimpleNamespace(url="https://news.example/ipo", title="IPO done")
    search = SimpleNamespace(stop_reason="end_turn", content=[
        block("server_tool_use", name="web_search"), block("text", text="Börsengang am 2026-12-09, Ticker ANTH.", citations=[cite])])
    final = {"aktueller_stand": "Börsengang erfolgt", "boersenkuerzel": "ANTH", "urteil": "positiv", "fazit": "f", "kursanalyse": "k",
             "mustervergleich": "m", "nachrichtenlage": "n", "chancen": ["c"], "risiken": ["r"], "beobachten": ["b"]}
    fake = FakeClaude([search, SimpleNamespace(stop_reason="end_turn", content=[block("text", text=json.dumps(final))])])
    out = claude_llm.ClaudeAnalyzer(MIT_SUCHE, client=fake).analyze_company({"firma": {"firma": "Anthropic"}, "kurse": {}})
    assert out["aktueller_stand"] == "Börsengang erfolgt" and out["web_quellen"][0]["url"] == "https://news.example/ipo"
    assert fake.calls[0]["tools"][0]["type"] == "web_search_20260318"
    ctx = json.loads(fake.calls[1]["messages"][0]["content"])
    assert "Ticker ANTH" in ctx["faktencheck_websuche"]


def test_repeated_story_does_not_trigger_reanalysis_but_real_change_does():
    done = NOW - timedelta(hours=10)
    an = {"x": {"analysiert_am": done.isoformat()}}
    base = A("X", 80, done - timedelta(hours=2))
    again = A("X", 82, NOW - timedelta(hours=1))                       # gleiche Geschichte, Score fast gleich
    assert not research.select_companies([base, again], an, ACFG, NOW)
    upgrade = A("X", 82, NOW - timedelta(hours=1), ereignis="IPO-Antrag")  # Stufe gestiegen
    assert research.select_companies([base, upgrade], an, ACFG, NOW)
    jump = A("X", 90, NOW - timedelta(hours=1))
    assert research.select_companies([base, jump], an, ACFG, NOW)
    stale = {"x": {"analysiert_am": (NOW - timedelta(hours=30)).isoformat()}}
    assert research.select_companies([base, again], stale, ACFG, NOW)  # nach refresh_hours trotzdem


def test_registered_ticker_is_used_when_rows_have_none():
    assert research.own_ticker([A("X", 80, NOW)], None, "QNTM") == "QNTM"
    assert research.own_ticker([A("X", 80, NOW, boersenkuerzel="ABC")], None, "QNTM") == "ABC"
    assert research.own_ticker([A("X", 80, NOW, boersenkuerzel="ABC")], None, "QNTM", proven=True) == "QNTM"  # SEC-geprüft


def test_young_ipo_with_few_trading_days_is_analysed():
    import pandas as pd
    s = pd.Series([80.0, 83.0, 90.0, 88.0, 91.0, 95.0, 93.0], index=pd.date_range("2026-11-19", periods=7, freq="B"))
    cache = market.PriceCache(fetchers=[lambda t: s])
    rep = market.market_report("ANT", [], cache, benchmark="QQQ")
    assert rep["kennzahlen"]["ANT"]["kurs"] == 93.0 and len(rep["verlauf"]["ANT"]) >= 2


# ---------- Tageskerzen und Volumen ----------

def _ohlcv(n=120, spike_at=None):
    import pandas as pd
    idx = pd.date_range("2026-06-01", periods=n, freq="B", tz="America/New_York")
    close = [100 + i * 0.5 for i in range(n)]
    vol = [1_000_000 + (i % 5) * 10_000 for i in range(n)]
    if spike_at is not None:
        vol[spike_at] = 5_000_000
    return pd.DataFrame({"Open": [c - 1 for c in close], "High": [c + 2 for c in close], "Low": [c - 2 for c in close],
                         "Close": close, "Volume": vol}, index=idx)


def test_clean_frame_keeps_ohlcv_and_series_still_work():
    import pandas as pd
    df = market.clean_frame(_ohlcv(30))
    assert list(df.columns) == ["open", "high", "low", "close", "volume"] and df.index.tz is None
    only = market.clean_frame(pd.Series([1.0, 2.0], index=pd.date_range("2026-01-01", periods=2)))
    assert list(only.columns) == ["close"]
    rows = market.candles(only)
    assert rows[0][1:] == [1.0, 1.0, 1.0, 1.0, 0]  # ohne Hoch/Tief/Volumen: Schlusskurs bzw. 0


def test_candles_and_volume_spike():
    df = market.clean_frame(_ohlcv(120, spike_at=115))
    rows = market.candles(df, days=30)
    assert rows[-1][4] == round(100 + 119 * 0.5, 2) and rows[-1][2] >= rows[-1][4] >= rows[-1][3]
    vol = market.volume_stats(df)
    (spike,) = vol["ausreisser_90t"]
    assert spike["datum"] == df.index[115].strftime("%Y-%m-%d") and spike["faktor"] >= 4.5
    assert 0.9 <= vol["volumen_faktor"] <= 1.1  # letzter Tag normal
    assert market.volume_stats(market.clean_frame(_ohlcv(10))) is None  # zu kurz


def test_market_report_adds_volume_to_metrics():
    data = {"ABC": _ohlcv(120, spike_at=110), "QQQ": _ohlcv(120)}
    cache = market.PriceCache([lambda t: data[t]])
    rep = market.market_report("ABC", [], cache, benchmark="QQQ")
    k = rep["kennzahlen"]["ABC"]
    assert k["volumen_faktor"] is not None and k["volumen_ausreisser_90t"][0]["faktor"] >= 4


def test_quotes_update_respects_interval_and_budget(tmp_path):
    from datetime import datetime, timezone
    from ole import quotes
    from ole.store import Store
    st = Store(tmp_path)
    st.companies = {"firmen": {f"f{i}": {"boersennotiert": True, "boersenkuerzel": f"T{i}", "score": 90 - i} for i in range(4)}
                    | {"privat": {"boersennotiert": False, "boersenkuerzel": "", "score": 99}}}
    calls = []
    fetch = lambda t: calls.append(t) or _ohlcv(120, spike_at=118)  # noqa: E731
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    out = quotes.update(st, {"kurse": {"max_abrufe": 3}}, now, fetchers=[fetch], sleep=lambda s: None)
    assert out["abgerufen"] == 3 and len(calls) == 3 and set(st.quotes) == {"T0", "T1", "T2"}
    q = st.quotes["T0"]
    assert q["firma_key"] == "f0" and q["hat_volumen"] and len(q["kerzen"]) > 100
    quotes.update(st, {"kurse": {"max_abrufe": 3}}, now.replace(hour=13), fetchers=[fetch], sleep=lambda s: None)
    assert calls[-1] == "T3" and len(calls) == 4  # nur das noch fehlende Kürzel; die anderen sind frisch
    last_day = datetime.fromisoformat(st.quotes["T0"]["stand"]).replace(tzinfo=timezone.utc)
    assert quotes.signals(st.quotes, last_day)["f0"]["ausreisser"]["faktor"] >= 4  # frischer Ausreißer
    assert quotes.signals(st.quotes, now)["f0"]["ausreisser"] is None             # Wochen alt: kein Abzeichen


def test_unfinished_day_is_not_the_last_volume_day():
    from datetime import datetime, timezone
    df = market.clean_frame(_ohlcv(120))
    df.iloc[-1, df.columns.get_loc("volume")] = 200_000  # halber Tag
    last = df.index[-1]
    during = datetime(last.year, last.month, last.day, 16, 30, tzinfo=timezone.utc)
    after = datetime(last.year, last.month, last.day, 22, 0, tzinfo=timezone.utc)
    assert market.unfinished(df, during) and not market.unfinished(df, after)
    assert 0.9 <= market.volume_stats(df, now=during)["volumen_faktor"] <= 1.1  # Vortag
    assert market.volume_stats(df, now=after)["volumen_faktor"] < 0.3          # Tag fertig: wirklich wenig


def test_failing_analysis_batch_is_paused_so_others_get_their_turn(tmp_path):
    from ole.quota import QuotaBook
    from ole.store import Store
    st = Store(tmp_path)
    t = "2026-12-10T10:00:00+00:00"
    st.assessments = [{"firma": f, "firma_key": f.lower(), "ereignis": "IPO geplant", "bewertet_am": t, "score": s,
                       "sektoren": ["KI"], "titel": f} for f, s in (("Kaputt", 95), ("Gut", 85))]

    class A:
        quota, calls = QuotaBook({}), []

        def analyze_company(self, ctx):
            A.calls.append(ctx["firma"]["firma"])
            if ctx["firma"]["firma"] == "Kaputt":
                raise ValueError("kaputtes JSON")
            return {"urteil": "neutral", "fazit": "ok"}

    cfg = {"analysis": {"min_score": 70, "refresh_hours": 20, "min_hours_between": 4, "max_per_run": 5, "batch_size": 1}}
    cache = market.PriceCache([lambda t: (_ for _ in ()).throw(RuntimeError("offline"))])
    kw = dict(cache=cache, news_fetcher=lambda *a: [], sleep=lambda s: None)
    first = research.run_research(cfg, st, A(), **kw)
    assert A.calls == ["Kaputt"] and "Analyse-Fehler" in first["analyse_hinweis"]
    second = research.run_research(cfg, st, A(), **kw)  # nächster Lauf: Kaputt ruht, Gut kommt dran
    assert A.calls == ["Kaputt", "Gut"] and second["analysen"] == 1 and "gut" in st.analyses


def test_prune_analyses_and_calendar_context():
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    store = SimpleNamespace(analyses={"neu": {"analysiert_am": "2026-12-10T00:00:00+00:00"},
                                      "alt": {"analysiert_am": "2026-10-01T00:00:00+00:00"}, "kaputt": {}})
    research.prune_analyses(store, 30, now)
    assert set(store.analyses) == {"neu"}
    ev = lambda day, key, status="confirmed": {"start": day, "category": "earnings", "title": f"T {key}", "status": status,  # noqa: E731
                                                "affected": [{"firma_key": key}]}
    store.kalender = {"events": [ev("2026-12-01", "x"), ev("2027-01-14", "x", "tentative"), ev("2027-01-15T15:00:00Z", "y")]}
    assert research.kalender_termine(store, "x", now) == [
        {"datum": "2027-01-14", "art": "earnings", "titel": "T x", "geschaetzt": True}]
