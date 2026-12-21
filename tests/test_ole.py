import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ole import analyze, main, sources
from ole.store import Store

FIX = Path(__file__).parent / "fixtures"
CFG = main.load_config()
# In config.yaml ist die Websuche aus (kostenlos); der Weg mit Websuche bleibt getestet.
MIT_SUCHE = dict(CFG, gemini=dict(CFG["gemini"], web_search=True), claude=dict(CFG["claude"], web_search=True))


# ---------- Quellen ----------

def test_edgar_s1_keeps_only_original_filer():
    items = sources.parse_edgar((FIX / "edgar_s1.xml").read_bytes(), "S-1", [])
    assert [it.title for it in items] == ["IPO-Antrag (S-1): Photonic Quantum Systems Inc."]
    assert items[0].source == "edgar_ipo"
    assert items[0].url.startswith("https://www.sec.gov/")


def test_edgar_form_d_keyword_filter():
    kw = CFG["sources"]["edgar"]["form_d_keywords"]
    items = sources.parse_edgar((FIX / "edgar_d.xml").read_bytes(), "D", kw)
    assert [it.title for it in items] == ["Finanzierungsrunde gemeldet (Form D): Helion Fusion Labs LLC"]
    assert items[0].source == "edgar_form_d"


def test_keyword_match_uses_word_start():
    assert sources.keyword_match("Acme AI Inc", ["ai"])
    assert not sources.keyword_match("Daily Bakery", ["ai"])  # "ai" steckt in "Daily", zählt aber nicht


def test_whitehouse_feed_strips_html():
    items = sources.parse_feed((FIX / "whitehouse.xml").read_bytes(), "whitehouse")
    assert len(items) == 1
    assert "<" not in items[0].text and "speed up reactor licensing…" in items[0].text


def test_truth_api_skips_reblogs_and_empty():
    items = sources.parse_truth_api(json.loads((FIX / "truth_api.json").read_text()))
    assert len(items) == 1 and "QUANTUM" in items[0].text


def test_ids_are_stable():
    a = sources.parse_feed((FIX / "whitehouse.xml").read_bytes(), "whitehouse")
    b = sources.parse_feed((FIX / "whitehouse.xml").read_bytes(), "whitehouse")
    assert a[0].id == b[0].id


def test_prioritize_puts_ipo_filings_first():
    mk = lambda s: sources.Item(id=s, source=s, title="", text="", url="")  # noqa: E731
    order = [it.source for it in sources.prioritize([mk("google_news"), mk("edgar_form_d"), mk("edgar_ipo")])]
    assert order == ["edgar_ipo", "google_news", "edgar_form_d"]


def test_bad_feed_raises():
    with pytest.raises(ValueError):
        sources.parse_feed("das ist kein feed <<<", "x")


# ---------- Bewertung ----------

ITEM = sources.Item(id="abc123", source="edgar_ipo", title="IPO-Antrag (S-1): Photonic Quantum Systems Inc.",
                    text="...", url="https://www.sec.gov/x", published="2026-12-10")

RAW = {
    "item_id": "abc123",
    "firma": "Photonic Quantum Systems Inc.",
    "ereignis": "IPO-Antrag",
    "sektoren": ["Quantencomputing", "Erfundener Sektor"],
    "rolle": "hardware",
    "zusammenfassung": "Hat einen IPO-Antrag eingereicht.",
    "kriterien": {"markt": 9, "technologie": 8, "wertschoepfung": 7, "team": 6, "finanzen": 4, "staat": 12},
    "eintrittswahrscheinlichkeit": 140,
    "sicherheit": "Mittel",
    "begruendung": "b",
    "risiken": "r",
    "boersenkuerzel": "pqs",
}


def test_total_score_weighting():
    assert analyze.total_score({k: 10 for k in analyze.CRITERIA}, CFG["weights"]) == 100
    assert analyze.total_score({k: 5 for k in analyze.CRITERIA}, CFG["weights"]) == 50


def test_clean_assessment_clamps_and_normalizes():
    a = analyze.clean_assessment(RAW, ITEM, CFG, "test-model")
    assert a["kriterien"]["staat"] == 10
    assert a["eintrittswahrscheinlichkeit"] == 100
    assert a["sektoren"] == ["Quantencomputing"]
    assert a["rolle"] == "Hardware" and a["sicherheit"] == "mittel"
    assert a["boersenkuerzel"] == "PQS"
    assert a["firma_key"] == "photonic quantum systems"
    assert 0 <= a["score"] <= 100 and a["url"] == ITEM.url


def test_parse_response_tolerates_partial_rows():
    rows = analyze.parse_response(json.dumps({"bewertungen": [RAW, {"item_id": "x", "firma": "Y"}, {"kaputt": 1}]}))
    assert [r["item_id"] for r in rows] == ["abc123", "x"]


def test_system_prompt_lists_sectors():
    assert "Quantencomputing" in analyze.system_prompt(CFG["sectors"])


def test_normalize_company():
    assert analyze.normalize_company("Acme Holdings, Inc.") == analyze.normalize_company("ACME")


class FakeModels:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def generate_content(self, model, contents, config):
        self.calls.append(contents)
        return SimpleNamespace(text=self.reply)


def test_gemini_analyzer_maps_results_to_items():
    reply = json.dumps({"bewertungen": [RAW, dict(RAW, item_id="unbekannt")]})
    fake = SimpleNamespace(models=FakeModels(reply))
    an = analyze.GeminiAnalyzer("k", "m", CFG, client=fake)
    rows = an.analyze([ITEM])
    assert len(rows) == 1 and rows[0]["item_id"] == "abc123"
    assert "ID: abc123" in fake.models.calls[0]


# ---------- ganzer Lauf ----------

class FakeAnalyzer:
    model = "fake"

    def __init__(self, fail_after=None):
        self.calls, self.fail_after = 0, fail_after

    def analyze(self, items):
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise analyze.QuotaExhausted("tageslimit")
        return [analyze.clean_assessment(dict(RAW, item_id=it.id), it, CFG, "fake") for it in items[:1]]


def _results(n):
    items = [sources.Item(id=f"id{i}", source="google_news", title=f"t{i}", text="", url="") for i in range(n)]
    return [sources.SourceResult("google_news", True, n, "", items),
            sources.SourceResult("edgar", False, 0, "403 Forbidden", [])]


def test_run_marks_seen_and_skips_next_time(tmp_path):
    cfg = dict(CFG, llm=dict(CFG["llm"], batch_size=10, max_calls_per_run=5))
    store = Store(tmp_path)
    status = main.run(cfg, store, FakeAnalyzer(), results=_results(25), sleep=lambda s: None, force=True)
    assert status["verarbeitet"] == 25 and status["ki_anfragen"] == 3 and status["neue_bewertungen"] == 3
    assert status["quellen"][1] == {"name": "edgar", "ok": False, "anzahl": 0, "fehler": "403 Forbidden"}
    for name in ("seen.json", "assessments.json", "status.json"):
        assert (tmp_path / name).exists()

    store2 = Store(tmp_path)
    status2 = main.run(cfg, store2, FakeAnalyzer(), results=_results(25), sleep=lambda s: None, force=True)
    assert status2["neue_meldungen"] == 0 and status2["ki_anfragen"] == 0


def test_run_stops_on_quota_and_keeps_rest_for_later(tmp_path):
    cfg = dict(CFG, llm=dict(CFG["llm"], batch_size=10, max_calls_per_run=5))
    store = Store(tmp_path)
    status = main.run(cfg, store, FakeAnalyzer(fail_after=1), results=_results(25), sleep=lambda s: None, force=True)
    assert status["verarbeitet"] == 10 and status["offen"] == 15
    assert "Kontingent leer oder überlastet" in status["hinweis"]
    assert len(store.seen) == 10


def test_run_respects_call_limit(tmp_path):
    cfg = dict(CFG, llm=dict(CFG["llm"], batch_size=5, max_calls_per_run=2))
    status = main.run(cfg, Store(tmp_path), FakeAnalyzer(), results=_results(25), sleep=lambda s: None, force=True)
    assert status["ki_anfragen"] == 2 and status["offen"] == 15


def test_build_site(tmp_path):
    from ole import build_site

    store = Store(tmp_path / "data")
    main.run(CFG, store, FakeAnalyzer(), results=_results(3), sleep=lambda s: None, force=True)
    out = build_site.build(tmp_path / "data", tmp_path / "site")
    data = json.loads((out / "data.json").read_text())
    assert data["bewertungen"] and data["status"]["letzter_lauf"]
    assert (out / "index.html").read_text().startswith("<!DOCTYPE html>")


# ---------- Modellwahl ----------

MODELS = ["models/gemini-2.0-flash", "models/gemini-2.0-flash-lite-001", "models/gemini-2.5-flash",
          "models/gemini-2.5-flash-lite", "models/gemini-3.0-flash-lite-preview", "models/gemini-2.5-flash-preview-tts",
          "models/text-embedding-004"]


def test_pick_model_prefers_newest_stable_flash_lite():
    assert analyze.pick_model(MODELS, "auto") == "gemini-2.5-flash-lite"
    assert analyze.pick_model(MODELS, "gibt-es-nicht") == "gemini-2.5-flash-lite"


def test_pick_model_keeps_wanted_if_available():
    assert analyze.pick_model(MODELS, "gemini-2.5-flash") == "gemini-2.5-flash"


def test_pick_model_falls_back_to_flash():
    assert analyze.pick_model(["models/gemini-2.5-flash", "models/gemini-2.5-flash-preview-tts"], "auto") == "gemini-2.5-flash"


def test_analyzer_resolves_model_via_list():
    fake_models = FakeModels(json.dumps({"bewertungen": []}))
    fake_models.list = lambda: [SimpleNamespace(name=n, supported_actions=["generateContent"]) for n in MODELS]
    an = analyze.GeminiAnalyzer("k", "auto", CFG, client=SimpleNamespace(models=fake_models))
    an.analyze([ITEM])
    assert an.model == "gemini-2.5-flash-lite"


# ---------- Gemini-Modellkette ----------

from google.genai import errors as gerrors  # noqa: E402

ALL = ["models/gemini-4-hydrogen", "models/gemini-4-carbon"] + MODELS


def test_model_chain():
    assert analyze.model_chain(["gemini-4-hydrogen", "auto"], ALL) == ["gemini-4-hydrogen", "gemini-2.5-flash-lite"]
    assert analyze.model_chain(["gemini-4-hydrogen", "auto"], MODELS) == ["gemini-2.5-flash-lite"]  # Hydrogen fehlt
    assert analyze.model_chain(["gemini-4-hydrogen", "auto"], None) == ["gemini-4-hydrogen"]  # Liste nicht abrufbar


class ChainModels:
    """Fake-Client: pro Modell eine Liste von Antworten/Fehlern."""

    def __init__(self, plan):
        self.plan, self.calls = plan, []

    def list(self):
        return [SimpleNamespace(name=n, supported_actions=["generateContent"]) for n in ALL]

    def generate_content(self, model, contents, config):
        self.calls.append(model)
        step = self.plan[model].pop(0)
        if isinstance(step, Exception):
            raise step
        return SimpleNamespace(text=step)


def chain_analyzer(plan):
    cfg = dict(CFG, gemini=dict(CFG["gemini"], web_search=False))
    fake = ChainModels(plan)
    return analyze.GeminiAnalyzer("k", ["gemini-4-hydrogen", "auto"], cfg, client=SimpleNamespace(models=fake)), fake


def busy():
    return gerrors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})


def quota_day():
    return gerrors.ClientError(429, {"error": {"code": 429, "message": "Quota exceeded: GenerateRequestsPerDay", "status": "RESOURCE_EXHAUSTED"}})


def test_uses_hydrogen_first():
    an, fake = chain_analyzer({"gemini-4-hydrogen": [json.dumps({"bewertungen": [RAW]})]})
    rows = an.analyze([ITEM])
    assert fake.calls == ["gemini-4-hydrogen"] and rows[0]["modell"] == "gemini-4-hydrogen"


def test_overload_falls_back_at_once_without_second_try():
    ok = json.dumps({"bewertungen": [RAW]})
    an, fake = chain_analyzer({"gemini-4-hydrogen": [busy()], "gemini-2.5-flash-lite": [ok]})
    rows = an.analyze([ITEM])
    assert fake.calls == ["gemini-4-hydrogen", "gemini-2.5-flash-lite"]  # kein sofortiger Zweitversuch
    assert an.quota.used("gemini-4-hydrogen") == 1 and an.quota.used("gemini-2.5-flash-lite") == 1  # jeder Versuch zählt
    assert rows[0]["modell"] == "gemini-2.5-flash-lite" and "überlastet" in an.fehler[0]


def test_quota_falls_back_and_remembers():
    ok = json.dumps({"bewertungen": []})
    an, fake = chain_analyzer({"gemini-4-hydrogen": [quota_day()], "gemini-2.5-flash-lite": [ok, ok]})
    an.analyze([ITEM])
    an.analyze([ITEM])  # Hydrogen wird in diesem Lauf nicht mehr versucht
    assert fake.calls == ["gemini-4-hydrogen", "gemini-2.5-flash-lite", "gemini-2.5-flash-lite"]


def test_all_quotas_gone_raises_quota_exhausted():
    an, _ = chain_analyzer({"gemini-4-hydrogen": [quota_day()], "gemini-2.5-flash-lite": [quota_day()]})
    with pytest.raises(analyze.QuotaExhausted):
        an.analyze([ITEM])


# ---------- Kontingent sparen ----------

from datetime import datetime as _dt, timezone as _tz  # noqa: E402

from ole import quota as qmod  # noqa: E402

DAY_429 = ("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota. "
           "Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, "
           "limit: 20, model: gemini-4-hydrogen', 'status': 'RESOURCE_EXHAUSTED', 'details': [{'@type': "
           "'type.googleapis.com/google.rpc.QuotaFailure', 'violations': [{'quotaId': "
           "'GenerateRequestsPerDayPerProjectPerModel-FreeTier', 'quotaValue': '20'}]}, {'@type': "
           "'type.googleapis.com/google.rpc.RetryInfo', 'retryDelay': '33s'}]}}")


def test_parse_quota_error():
    info = qmod.parse_quota_error(DAY_429)
    assert info["per_day"] and info["limit"] == 20 and not info["search"]
    minute = qmod.parse_quota_error("429 {'quotaId': 'GenerateRequestsPerMinutePerProjectPerModel-FreeTier', 'retryDelay': '12s'}")
    assert not minute["per_day"]


def test_quota_book_blocks_until_pacific_midnight_and_resets():
    now = _dt(2026, 12, 11, 12, 0, tzinfo=_tz.utc)  # 04:00 in Kalifornien
    assert qmod.next_reset(now) == _dt(2026, 12, 12, 8, 5, tzinfo=_tz.utc)
    book = qmod.QuotaBook({}, now)
    book.count("m")
    book.data["gesperrt"]["m"] = "2999-01-01T00:00+00:00"
    assert book.blocked("m") and book.used("m") == 1
    old = qmod.QuotaBook({"tag": "2026-12-10", "anfragen": {"m": 9}, "gesperrt": {"x": "2026-12-11T08:05+00:00"}}, now)
    assert old.used("m") == 0 and not old.blocked("x")  # neuer Tag, alte Sperre abgelaufen


def test_day_quota_blocks_model_for_later_runs():
    ok = json.dumps({"bewertungen": []})
    day = gerrors.ClientError(429, {"error": {"code": 429, "message": DAY_429, "status": "RESOURCE_EXHAUSTED"}})
    an, fake = chain_analyzer({"gemini-4-hydrogen": [day], "gemini-2.5-flash-lite": [ok]})
    an.analyze([ITEM])
    assert an.quota.blocked("gemini-4-hydrogen") and an.quota.used("gemini-2.5-flash-lite") == 1
    assert "Limit 20/Tag" in an.fehler[0]
    # Nächster Lauf mit gespeichertem Kontingent: Hydrogen wird gar nicht erst gefragt.
    cfg = dict(CFG, gemini=dict(CFG["gemini"], web_search=False))
    fake2 = ChainModels({"gemini-2.5-flash-lite": [ok]})
    an2 = analyze.GeminiAnalyzer("k", ["gemini-4-hydrogen", "auto"], cfg, client=SimpleNamespace(models=fake2),
                                 quota=qmod.QuotaBook(an.quota.to_json()))
    an2.analyze([ITEM])
    assert fake2.calls == ["gemini-2.5-flash-lite"]


def test_everything_blocked_makes_no_request():
    fake = ChainModels({})
    book = qmod.QuotaBook({})
    for m in ("gemini-4-hydrogen", "gemini-2.5-flash-lite"):
        book.data["gesperrt"][m] = "2999-01-01T00:00+00:00"
    an = analyze.GeminiAnalyzer("k", ["gemini-4-hydrogen", "auto"], CFG, client=SimpleNamespace(models=fake), quota=book)
    with pytest.raises(analyze.QuotaExhausted):
        an.analyze([ITEM])
    assert fake.calls == []


def test_thinking_low_for_assessment_and_dropped_if_rejected():
    seen = []

    class M(ChainModels):
        def generate_content(self, model, contents, config):
            seen.append(config.thinking_config)
            if config.thinking_config is not None:
                raise gerrors.ClientError(400, {"error": {"code": 400, "message": "Thinking level is not supported", "status": "INVALID_ARGUMENT"}})
            return SimpleNamespace(text=json.dumps({"bewertungen": []}))

    cfg = dict(CFG, gemini=dict(CFG["gemini"], thinking={"bewertung": "low"}, web_search=False))
    an = analyze.GeminiAnalyzer("k", ["gemini-4-hydrogen"], cfg, client=SimpleNamespace(models=M({})))
    an.analyze([ITEM])
    assert seen[0].thinking_level.value == "LOW" and seen[1] is None and not an.fehler


def test_split_sections_and_sources():
    text = "Einleitung\n### 1\n- A ist börsennotiert\n### 2\n- B plant IPO\n"
    assert analyze.split_sections(text, 2) == {1: "- A ist börsennotiert", 2: "- B plant IPO"}
    chunk = lambda u: SimpleNamespace(web=SimpleNamespace(uri=u, title=u))  # noqa: E731
    sup = lambda t, i: SimpleNamespace(segment=SimpleNamespace(text=t), grounding_chunk_indices=i)  # noqa: E731
    meta = SimpleNamespace(grounding_chunks=[chunk("https://a"), chunk("https://b")],
                           grounding_supports=[sup("- A ist börsennotiert", [0]), sup("- B plant IPO", [1, 0])])
    resp = SimpleNamespace(candidates=[SimpleNamespace(grounding_metadata=meta)])
    out = analyze.sources_by_section(resp, text, 2)
    assert [q["url"] for q in out[1]] == ["https://a"] and [q["url"] for q in out[2]] == ["https://b", "https://a"]


def test_analyze_companies_two_requests_for_many_firms():
    calls = []

    def gen(model, contents, config):
        calls.append("suche" if config.tools else "analyse")
        if config.tools:
            return SimpleNamespace(text="### 1\n- A neu\n### 2\n- B neu", candidates=[])
        firmen = json.loads(contents)["firmen"]
        return SimpleNamespace(text=json.dumps({"analysen": [
            {"id": f["id"], "urteil": "positiv", "fazit": f["faktencheck_websuche"], "kursanalyse": "", "mustervergleich": "",
             "nachrichtenlage": "", "aktueller_stand": "", "boersenkuerzel": "", "chancen": [], "risiken": [], "beobachten": []}
            for f in reversed(firmen)]}))

    models = SimpleNamespace(generate_content=gen, list=lambda: [])
    an = analyze.GeminiAnalyzer("k", ["m"], MIT_SUCHE, client=SimpleNamespace(models=models), sleep=lambda s: None)
    out = an.analyze_companies([{"firma": {"firma": "A"}}, {"firma": {"firma": "B"}}])
    assert calls == ["suche", "analyse"]
    assert [o["fazit"] for o in out] == ["- A neu", "- B neu"] and out[1]["faktencheck"] == "- B neu"


def test_assess_due_bundles_until_slot():
    lcfg = {"batch_size": 150, "bewerten_alle_stunden": 3, "sofort_quellen": ["edgar_ipo"]}
    news = [sources.Item(id="n", source="google_news", title="t", text="", url="")]
    at = lambda h: _dt(2026, 12, 11, h, 17, tzinfo=_tz.utc)  # noqa: E731
    assert main.assess_due(news, lcfg, at(12)) and not main.assess_due(news, lcfg, at(13))
    assert main.assess_due(news, lcfg, at(13), force=True)
    ipo = sources.Item(id="x", source="edgar_ipo", title="S-1", text="", url="")
    assert main.assess_due([ipo], lcfg, at(13)) and not main.assess_due([], lcfg, at(12))


def test_run_collects_news_between_slots(tmp_path):
    off_slot = _dt(2026, 12, 11, 13, 17, tzinfo=_tz.utc)
    an = FakeAnalyzer()
    status = main.run(CFG, Store(tmp_path), an, results=_results(4), sleep=lambda s: None, now=off_slot,
                      research=lambda *a, **k: {"analysen": 0, "analyse_hinweis": ""})
    assert an.calls == 0 and status["offen"] == 4 and "gesammelt" in status["hinweis"]


def test_failed_slot_is_caught_up_next_hour(tmp_path):
    class Flaky(FakeAnalyzer):
        def __init__(self):
            super().__init__()
            self.quota = qmod.QuotaBook({})

        def analyze(self, items):
            self.calls += 1
            raise RuntimeError("503 überlastet")

        def analyze_company(self, context):
            raise RuntimeError("503 überlastet")

    an, st = Flaky(), Store(tmp_path)
    research_calls = []
    research = lambda *a, **k: research_calls.append(1) or {"analysen": 0, "analyse_hinweis": "Analyse-Fehler: 503"}  # noqa: E731
    main.run(CFG, st, an, results=_results(3), sleep=lambda s: None, research=research,
             now=_dt(2026, 12, 11, 12, 17, tzinfo=_tz.utc))  # Zeitfenster: Bewertung und Analyse scheitern
    assert an.quota.catch_up("bewertung") and an.quota.catch_up("analyse")
    main.run(CFG, st, an, results=_results(3), sleep=lambda s: None, research=research,
             now=_dt(2026, 12, 11, 13, 17, tzinfo=_tz.utc))  # außerhalb des Fensters: wird nachgeholt
    assert an.calls == 2 and len(research_calls) == 2


def test_search_quota_pauses_search_but_analysis_continues():
    body = {"error": {"code": 429, "message": "You exceeded your current quota, please check your plan and billing details.",
                      "status": "RESOURCE_EXHAUSTED", "details": [{"@type": "type.googleapis.com/google.rpc.Help", "links": []}]}}
    calls = []

    def gen(model, contents, config):
        calls.append("suche" if config.tools else "analyse")
        if config.tools:
            raise gerrors.ClientError(429, body)
        return SimpleNamespace(text=json.dumps({"analysen": [{"id": "1", "urteil": "neutral", "fazit": "f", "kursanalyse": "",
            "mustervergleich": "", "nachrichtenlage": "", "aktueller_stand": "", "boersenkuerzel": "", "chancen": [],
            "risiken": [], "beobachten": []}]}))

    an = analyze.GeminiAnalyzer("k", ["m"], MIT_SUCHE, client=SimpleNamespace(models=SimpleNamespace(generate_content=gen, list=lambda: [])),
                                quota=qmod.QuotaBook({}), sleep=lambda s: None)
    out = an.analyze_companies([{"firma": {"firma": "A"}}])
    assert calls == ["suche", "analyse"] and out[0]["fazit"] == "f"
    assert an.quota.blocked(qmod.SUCHE) and not an.quota.blocked("m") and "Google-Suche" in out[0]["websuche_fehler"]
    assert "You exceeded your current quota" in an.details[0] and "links" not in an.details[0]
    an.analyze_companies([{"firma": {"firma": "A"}}])  # nächster Aufruf: Suche wird gar nicht erst versucht
    assert calls == ["suche", "analyse", "analyse"]


def test_model_day_quota_during_search_switches_model_not_search():
    body = {"error": {"code": 429, "message": "You exceeded your current quota", "status": "RESOURCE_EXHAUSTED",
                      "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
                          {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "20"}]}]}}
    calls = []

    def gen(model, contents, config):
        calls.append((model, "suche" if config.tools else "analyse"))
        if model == "m1":
            raise gerrors.ClientError(429, body)
        if config.tools:
            return SimpleNamespace(text="### 1\nbörsennotiert seit gestern", candidates=[])
        return SimpleNamespace(text=json.dumps({"analysen": [{"id": "1", "urteil": "neutral", "fazit": "f", "kursanalyse": "",
            "mustervergleich": "", "nachrichtenlage": "", "aktueller_stand": "", "boersenkuerzel": "", "chancen": [],
            "risiken": [], "beobachten": []}]}))

    an = analyze.GeminiAnalyzer("k", ["m1", "m2"], MIT_SUCHE, client=SimpleNamespace(models=SimpleNamespace(generate_content=gen, list=lambda: [])),
                                quota=qmod.QuotaBook({}), sleep=lambda s: None)
    out = an.analyze_companies([{"firma": {"firma": "A"}}])
    assert calls == [("m1", "suche"), ("m2", "suche"), ("m2", "analyse")]
    assert an.quota.blocked("m1") and not an.quota.blocked(qmod.SUCHE)
    assert "börsennotiert" in out[0]["faktencheck"]


def test_rating_gives_up_smallest_batch_after_repeated_failures(tmp_path):
    from datetime import datetime, timezone
    from ole.quota import QuotaBook, quota_day

    class Broken:  # heute schon viermal gescheitert, Paket ist am kleinsten
        quota = QuotaBook({"tag": quota_day(datetime.now(timezone.utc)), "bewertung_fehler": 4})

        def analyze(self, batch):
            raise ValueError("kaputtes JSON")

    st = Store(tmp_path)
    cfg = dict(CFG, llm=dict(CFG["llm"], batch_size=150), analysis=dict(CFG["analysis"], enabled=False))
    status = main.run(cfg, st, Broken(), results=_results(25), sleep=lambda s: None, force=True)
    assert "übersprungen" in status["hinweis"] and len(st.seen) == 10 and Broken.quota.data["bewertung_fehler"] == 0


def test_overload_is_no_broken_batch_and_is_asked_once_per_run(tmp_path):
    from datetime import datetime, timezone
    an, fake = chain_analyzer({"gemini-4-hydrogen": [busy()], "gemini-2.5-flash-lite": [busy()]})
    st = Store(tmp_path)
    cfg = dict(CFG, analysis=dict(CFG["analysis"], enabled=False))
    status = main.run(cfg, st, an, results=_results(5), sleep=lambda s: None, force=True)
    assert "überlastet" in status["hinweis"] and fake.calls == ["gemini-4-hydrogen", "gemini-2.5-flash-lite"]
    assert not an.quota.data.get("bewertung_fehler") and an.quota.catch_up("bewertung") and st.seen == {}
    with pytest.raises(analyze.QuotaExhausted):  # im selben Lauf wird kein überlastetes Modell erneut gefragt
        an.analyze([ITEM])
    assert len(fake.calls) == 2


def test_analysis_window_is_caught_up_after_overload(tmp_path):
    from datetime import datetime, timezone
    an, _ = chain_analyzer({"gemini-4-hydrogen": [busy()], "gemini-2.5-flash-lite": [busy()]})
    an.analyze_company = lambda ctx: {}
    calls = []
    research = lambda *a, **k: calls.append(1) or {"analysen": 0, "analyse_hinweis": ""}  # noqa: E731
    main.run(CFG, Store(tmp_path), an, results=_results(3), sleep=lambda s: None, research=research,
             now=datetime(2026, 12, 15, 12, 29, tzinfo=timezone.utc))  # Analyse-Fenster, Bewertung scheitert
    assert calls == [] and an.quota.catch_up("analyse")  # übersprungen, aber zum Nachholen vorgemerkt


def test_default_config_never_calls_the_web_search():
    """Kostenlos: keine Suchanfrage, die Analyse läuft trotzdem."""
    calls = []

    def gen(model, contents, config):
        calls.append(bool(config.tools))
        return SimpleNamespace(text=json.dumps({"analysen": [{"id": "1", "urteil": "neutral", "fazit": "f", "kursanalyse": "",
            "mustervergleich": "", "nachrichtenlage": "", "aktueller_stand": "", "boersenkuerzel": "", "chancen": [],
            "risiken": [], "beobachten": []}]}))
    an = analyze.GeminiAnalyzer("k", ["m"], CFG, client=SimpleNamespace(models=SimpleNamespace(generate_content=gen, list=lambda: [])),
                                sleep=lambda s: None)
    out = an.analyze_companies([{"firma": {"firma": "A"}}])
    assert calls == [False] and out[0]["fazit"] == "f" and out[0]["websuche_fehler"] == "Websuche ausgeschaltet"
