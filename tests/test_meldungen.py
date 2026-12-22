"""Wichtige Ereignisse, Tagesmail und Trefferquote."""
from datetime import datetime, timedelta, timezone

from ole import main, meldungen, trefferquote
from ole.store import Store

CFG = main.load_config()
CFG["meldungen"]["mail"] = True  # im Betrieb ausgeschaltet
NOW = datetime(2026, 12, 22, 6, 30, tzinfo=timezone.utc)


def firm(name, status="IPO geplant", listed=False, ticker=""):
    return {"name": name, "status": status, "boersennotiert": listed, "boersenkuerzel": ticker}


def make(tmp_path):
    st = Store(tmp_path)
    st.companies = {"firmen": {"a": firm("Alpha"), "b": firm("Beta"), "c": firm("Gamma", "Börsengang erfolgt", True, "GAM")}}
    return st


def test_first_run_only_learns_then_reports_changes_once(tmp_path):
    st = make(tmp_path)
    assert meldungen.update(st, CFG, NOW)["neu"] == 0
    st.companies["firmen"].update(a=firm("Alpha", "IPO-Antrag"), b=firm("Beta", "Börsengang erfolgt", True, "BET"),
                                  d=firm("Delta", "Börsengang erfolgt", True, "DEL"))  # neu im Radar, längst notiert: kein Ereignis
    st.events = {"c": {"ereignisse": [
        {"acc": "1", "signal": "kauf", "datum": "2026-12-20", "titel": "Insider-Kauf: X", "details": {"kauf_usd": 2_000_000}},
        {"acc": "2", "signal": "kauf", "datum": "2026-12-20", "titel": "klein", "details": {"kauf_usd": 20_000}},
        {"acc": "3", "signal": "kauf", "datum": "2026-10-01", "titel": "alt", "details": {"kauf_usd": 9_000_000}}]}}
    st.quotes = {"GAM": {"firma_key": "c", "volumen": {"ausreisser_90t": [{"datum": "2026-12-21", "faktor": 12.3, "veraenderung": 2.5}]}},
                 "QQQ": {"firma_key": "", "volumen": {"ausreisser_90t": [{"datum": "2026-12-21", "faktor": 9, "veraenderung": 1}]}}}
    assert meldungen.update(st, CFG, NOW)["neu"] == 4
    assert {(r["art"], r["firma"]) for r in st.meldungen["liste"]} == {
        ("antrag", "Alpha"), ("boerse", "Beta"), ("insider", "Gamma"), ("volumen", "Gamma")}
    assert "12-mal so hoch wie üblich, Kurs +2,5 %" in st.meldungen["liste"][-1]["text"]
    st.quotes["GAM"]["volumen"]["ausreisser_90t"].append({"datum": "2026-12-22", "faktor": 8, "veraenderung": 1})
    assert meldungen.update(st, CFG, NOW + timedelta(hours=1))["neu"] == 0      # derselbe Rummel zählt einmal


def test_digest_once_a_day_and_without_foreign_markup(tmp_path):
    st = make(tmp_path)
    st.meldungen = {"liste": [{"id": "x", "zeit": NOW.isoformat(), "art": "insider", "firma_key": "a", "firma": "@evil [x](http://e)",
                               "text": "<img src=x> #1", "url": ""}]}
    st.kalender = {"events": [
        {"title": "US-Verbraucherpreise", "start": "2026-12-23T13:30:00Z", "importance": 3, "status": "tentative", "affected": [{}]},
        {"title": "Übermorgen", "start": "2026-12-24", "importance": 3, "status": "confirmed", "affected": [{}]},
        {"title": "Ohne Firma", "start": "2026-12-22", "importance": 3, "status": "confirmed", "affected": []}]}
    assert meldungen.digest(st, CFG, NOW.replace(hour=3)) == ""                  # nachts keine Mail
    text = meldungen.digest(st, CFG, NOW)
    assert "morgen: US-Verbraucherpreise (vorläufig)" in text and "Übermorgen" not in text and "Ohne Firma" not in text
    assert "@" not in text and "<img" not in text and "[x]" not in text
    assert meldungen.digest(st, CFG, NOW + timedelta(hours=2)) == ""             # heute schon verschickt
    st.meldungen["liste"], st.kalender = [], {}
    assert meldungen.digest(st, CFG, NOW + timedelta(days=1)) == ""              # nichts los: keine Mail
    st.meldungen["mail_am"] = ""
    assert meldungen.digest(st, dict(CFG, meldungen=dict(CFG["meldungen"], mail=False)), NOW) == ""


def days(n, start=(2026, 12, 14)):
    d, out = datetime(*start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    return out


def quote(key, closes, **kw):
    return {"firma_key": key, "kerzen": [[d, c, c, c, c, 1] for d, c in zip(days(len(closes)), closes)], **kw}


def test_hit_rate_starts_after_the_rating_and_freezes(tmp_path):
    st = make(tmp_path)
    for f in st.companies["firmen"].values():
        f["boersennotiert"] = True
    st.assessments = [{"firma_key": "a", "bewertet_am": "2026-12-14T09:00:00+00:00", "score": 80},
                      {"firma_key": "a", "bewertet_am": "2026-12-16T09:00:00+00:00", "score": 40},
                      {"firma_key": "b", "bewertet_am": "2026-12-14T09:00:00+00:00", "score": 60}]
    st.quotes = {"A": quote("a", [50, 100, 100, 100, 100, 100, 100, 110, 999], unfertig=True),   # Kurs vom Bewertungstag zählt nicht
                 "B": quote("b", [100, 100, 100, 90]), "QQQ": quote("", [100, 100, 100, 100, 100, 100, 100, 104, 104])}
    trefferquote.update(st, CFG, NOW)
    a = st.treffer["a"]
    assert (a["score"], a["start"], a["rendite"], a["markt"], a["mehr"], a["tage"], a["fertig"]) == (80, "2026-12-15", 10.0, 4.0, 6.0, 6, False)
    s = trefferquote.summary(st.treffer, st.companies["firmen"], CFG)
    assert [g["anzahl"] for g in s["gruppen"]] == [1] and s["zeilen"][0]["firma"] == "Alpha"     # Beta erst 2 Tage: zählt noch nicht
    st.quotes = {"A": quote("a", [100] * 62 + [500]), "QQQ": quote("", [100] * 63)}
    trefferquote.update(st, CFG, NOW)
    assert st.treffer["a"]["fertig"] and st.treffer["a"]["rendite"] == 0.0                       # nach 60 Tagen festgeschrieben
    st.companies["zuordnung"] = {"a": "neu"}
    trefferquote.update(st, CFG, NOW)
    assert st.treffer["neu"]["score"] == 80
