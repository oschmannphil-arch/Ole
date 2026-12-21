"""Fest beobachtete Firmen und gesicherte Watchlist: eigene Schlagzeilen, nie gelöscht."""
from datetime import datetime, timedelta, timezone

from ole import sources, store as store_mod
from ole.analyze import fixed_names, system_prompt
from ole.research import prune_analyses
from ole.store import Store

NOW = datetime(2026, 12, 19, 15, tzinfo=timezone.utc)
CFG = {"feste_firmen": {"stunden": 20, "firmen": [{"firma": "NVIDIA", "ticker": "NVDA"},
                                                    {"firma": "Alphabet", "ticker": "GOOGL", "suche": '"Alphabet" OR "Google"'}]},
       "watchlist": ["exa"]}


def test_protected_keys():
    assert sources.protected_keys(CFG) == {"nvidia", "alphabet", "exa"}


def test_fixed_firm_result_only_when_stale():
    calls = []

    def news(query, ticker, **kw):
        calls.append((query, ticker, kw["limit"]))
        return [{"titel": f"{query} news {n}", "quelle": "X", "datum": "2026-12-19", "url": f"https://x/{n}"} for n in (1, 2, 3)]

    recent = [{"firma_key": "nvidia", "bewertet_am": (NOW - timedelta(hours=2)).isoformat()}]
    r = sources.fixed_firm_result(CFG, recent, NOW, news=news)
    assert calls == [('"Alphabet" OR "Google"', None, 3)]  # NVIDIA frisch bewertet, Alphabet ohne Bewertung
    assert "news 2 (X)" in r.items[0].text and "news 3 (X)" in r.items[0].text                # drei Schlagzeilen, eine Bewertung
    assert r.count == 1 and r.items[0].source == "google_news" and "Fest beobachtete Firma: Alphabet" in r.items[0].text
    assert sources.fixed_firm_result({"feste_firmen": {"firmen": []}}, [], NOW, news=news) is None


def test_prompt_names_fixed_firms():
    assert fixed_names(CFG) == ["NVIDIA", "Alphabet"]
    assert "NVIDIA, Alphabet" in system_prompt(["KI"], fixed_names(CFG))
    assert "Fest beobachtete Firma:" in system_prompt(["KI"], ["NVIDIA"]) and "IMMER" in system_prompt(["KI"], ["NVIDIA"])
    assert "fest beobachtete Firmen" not in system_prompt(["KI"])


def test_cap_never_drops_protected(tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "MAX_ASSESSMENTS", 3)
    st = Store(tmp_path)
    st.assessments = [{"firma_key": "nvidia"}, {"firma_key": "a"}, {"firma_key": "b"}]
    st.add_assessments([{"firma_key": "c"}, {"firma_key": "d"}], {"nvidia"})
    assert [a["firma_key"] for a in st.assessments] == ["nvidia", "c", "d"]


def test_fixed_firms_keep_one_assessment_per_day(tmp_path):
    st = Store(tmp_path)
    st.assessments = [{"firma_key": k, "bewertet_am": t, "n": n} for n, (k, t) in enumerate([
        ("nvidia", "2026-12-19T01:00"), ("a", "2026-12-19T01:00"), ("nvidia", "2026-12-19T09:00"), ("a", "2026-12-19T09:00"),
        ("nvidia", "2026-12-20T01:00")])]
    st.one_per_day(sources.fixed_keys(CFG))
    assert [a["n"] for a in st.assessments] == [1, 2, 3, 4]           # andere Firmen behalten alle


def test_prune_keeps_protected():
    class S:
        analyses = {"nvidia": {"analysiert_am": "2026-01-01"}, "alt": {"analysiert_am": "2026-01-01"},
                    "neu": {"analysiert_am": NOW.isoformat()}}
    s = S()
    prune_analyses(s, 30, NOW, {"nvidia"})
    assert set(s.analyses) == {"nvidia", "neu"}
