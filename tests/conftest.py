import pytest


@pytest.fixture(autouse=True)
def _no_network_listings(monkeypatch):
    """Tests rufen nie SEC, Nasdaq oder Yahoo ab (eigene Tests für events/agenda geben Abruf-Funktionen mit)."""
    from ole import agenda, events, kalender, listing, main, quotes

    monkeypatch.setattr(listing, "_yahoo_ipo", lambda now: _offline("yahoo"))
    monkeypatch.setattr(main, "_fetch_listings", lambda cfg, now: {})
    monkeypatch.setattr(main, "sec_events", lambda store, cfg, listings, now: events.update(
        store, cfg, listings, now, fetch_json=_offline, fetch_text=_offline, sleep=lambda s: None))
    monkeypatch.setattr(main, "update_quotes", lambda store, cfg, now: quotes.update(
        store, cfg, now, fetchers=[_offline], sleep=lambda s: None))
    monkeypatch.setattr(main, "build_agenda", lambda store, cfg, listings, now, results: agenda.build(
        store, cfg, listings, now, results))
    monkeypatch.setattr(main, "update_kalender", lambda store, cfg, now: kalender.update(
        store, cfg, now, fetchers={}, manual={"termine": []}, profiles={}))


def _offline(url):
    raise RuntimeError(f"offline: {url}")
