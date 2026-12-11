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
            "url": "https://x/" + firma, "aliase": [], **kw}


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
