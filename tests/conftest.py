import pytest


@pytest.fixture(autouse=True)
def _no_network_listings(monkeypatch):
    """Tests rufen nie SEC/Nasdaq ab."""
    from ole import main

    monkeypatch.setattr(main, "_fetch_listings", lambda cfg, now: {})
