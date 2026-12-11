import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ole import analyze, main, sources
from ole.store import Store

FIX = Path(__file__).parent / "fixtures"
CFG = main.load_config()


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
    status = main.run(cfg, store, FakeAnalyzer(), results=_results(25), sleep=lambda s: None)
    assert status["verarbeitet"] == 25 and status["ki_anfragen"] == 3 and status["neue_bewertungen"] == 3
    assert status["quellen"][1] == {"name": "edgar", "ok": False, "anzahl": 0, "fehler": "403 Forbidden"}
    for name in ("seen.json", "assessments.json", "status.json"):
        assert (tmp_path / name).exists()

    store2 = Store(tmp_path)
    status2 = main.run(cfg, store2, FakeAnalyzer(), results=_results(25), sleep=lambda s: None)
    assert status2["neue_meldungen"] == 0 and status2["ki_anfragen"] == 0


def test_run_stops_on_quota_and_keeps_rest_for_later(tmp_path):
    cfg = dict(CFG, llm=dict(CFG["llm"], batch_size=10, max_calls_per_run=5))
    store = Store(tmp_path)
    status = main.run(cfg, store, FakeAnalyzer(fail_after=1), results=_results(25), sleep=lambda s: None)
    assert status["verarbeitet"] == 10 and status["offen"] == 15
    assert "Tageskontingent" in status["hinweis"]
    assert len(store.seen) == 10


def test_run_respects_call_limit(tmp_path):
    cfg = dict(CFG, llm=dict(CFG["llm"], batch_size=5, max_calls_per_run=2))
    status = main.run(cfg, Store(tmp_path), FakeAnalyzer(), results=_results(25), sleep=lambda s: None)
    assert status["ki_anfragen"] == 2 and status["offen"] == 15


def test_build_site(tmp_path):
    from ole import build_site

    store = Store(tmp_path / "data")
    main.run(CFG, store, FakeAnalyzer(), results=_results(3), sleep=lambda s: None)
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
    cfg = dict(CFG, gemini=dict(CFG["gemini"], retry_seconds=0, web_search=False))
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


def test_retries_then_falls_back_when_overloaded():
    ok = json.dumps({"bewertungen": [RAW]})
    an, fake = chain_analyzer({"gemini-4-hydrogen": [busy(), busy(), busy()], "gemini-2.5-flash-lite": [ok]})
    rows = an.analyze([ITEM])
    assert fake.calls == ["gemini-4-hydrogen"] * 3 + ["gemini-2.5-flash-lite"]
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
