"""Automatischer XSS-Test des Dashboards: lädt eine Variante, in der jedes Textfeld eine Angriffs-Nutzlast ist,
und prüft im echten Browser, dass nichts ausgeführt wird. Wird übersprungen, wenn Node/Playwright fehlen."""

import functools
import http.server
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from ole import build_site
import xss_variant

HERE = Path(__file__).parent
PLAYWRIGHT_DIRS = [os.environ.get("OLE_PLAYWRIGHT", ""), "/opt/node-tools/node_modules/playwright"]


def _playwright():
    return next((p for p in PLAYWRIGHT_DIRS if p and Path(p).exists()), None)


@pytest.mark.skipif(not shutil.which("node") or not _playwright(), reason="Node oder Playwright nicht vorhanden")
@pytest.mark.parametrize("modus", ["keep", "all"])
def test_dashboard_fuehrt_keine_nutzlast_aus(tmp_path, modus):
    site = build_site.build(out_dir=tmp_path / "site")
    _add_sample_agenda(site / "data.json")
    variant = tmp_path / "variant"
    xss_variant.make_variant(site, variant, keep=modus == "keep")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(variant))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        env = {**os.environ, "OLE_PLAYWRIGHT": _playwright(), "OLE_XSS_WIDTHS": "360"}
        res = subprocess.run(["node", str(HERE / "xss_audit.js"), str(srv.server_address[1]), modus],
                             capture_output=True, text=True, timeout=240, env=env)
    finally:
        srv.shutdown()
    assert res.returncode == 0, res.stdout + res.stderr
    assert "AUDIT OK" in res.stdout


def _add_sample_agenda(path: Path):
    """Termine und SEC-Meldungen zu echten Firmen ergänzen, damit der Termin-Tab und die Detail-Abschnitte mitgeprüft werden."""
    import json
    from datetime import date, datetime, timedelta, timezone

    data = json.loads(path.read_text(encoding="utf-8"))
    keys = [f["key"] for f in data.get("firmen", [])][:3] or ["x"]
    soon = lambda d: (date.today() + timedelta(days=d)).isoformat()  # noqa: E731
    data["termine"] = [
        {"datum": soon(3), "art": "Börsengang", "titel": "Erster Handelstag erwartet", "quelle": "Nasdaq-IPO-Kalender",
         "firma_key": keys[0], "firma": "Firma A", "url": "https://www.nasdaq.com/x", "geschaetzt": False},
        {"datum": soon(40), "art": "Lock-up-Ende", "titel": "Haltefrist endet", "quelle": "berechnet", "firma_key": keys[-1],
         "firma": "Firma B", "url": "", "geschaetzt": True},
        {"datum": soon(10), "art": "Behördenfrist", "unterart": "Kommentarfrist", "titel": "Kommentarfrist: Regel",
         "quelle": "Federal Register", "firma_key": "", "firma": "NRC", "url": "https://www.federalregister.gov/d/1",
         "dokument": "2026-1", "geschaetzt": False}]
    now = datetime.now(timezone.utc)
    iso = lambda h: (now + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    aff = [{"ticker": "ABC", "firma_key": keys[0], "name": "Firma A", "score": 95, "relevance_reason": "ABC – direkt genannt", "zusatz": "x"},
           {"ticker": "", "firma_key": keys[-1], "name": "Firma B", "score": 40, "relevance_reason": "Firma B – Sektor"}]
    data["kalender"] = [
        {"id": "e1", "category": "hearing", "subtype": "classified_briefing", "title": "Anhörung", "description": "d", "start": iso(5),
         "end": "", "all_day": False, "time_known": True, "status": "confirmed", "jurisdiction": "US", "body": "House Committee",
         "actors": ["CEO"], "affected": aff, "importance": 3, "source": "house", "source_url": "https://docs.house.gov/x",
         "sources": [{"source": "house", "url": "https://docs.house.gov/x"}], "outcome": "", "notes": "verlegt", "vorschlag": False,
         "extra": {}, "aenderungen": [{"zeit": iso(-1), "feld": "start", "alt": iso(-30), "neu": iso(5), "quelle": "house"}]},
        {"id": "e2", "category": "earnings", "subtype": "earnings", "title": "Quartalszahlen", "description": "", "start": soon(9),
         "end": "", "all_day": True, "time_known": False, "status": "tentative", "jurisdiction": "", "body": "", "actors": [],
         "affected": aff[:1], "importance": 3, "source": "yahoo", "source_url": "https://finance.yahoo.com/quote/ABC",
         "sources": [{"source": "yahoo", "url": "https://finance.yahoo.com/quote/ABC"}], "outcome": "", "notes": "", "vorschlag": True,
         "extra": {"zeitpunkt": "AMC", "eps_konsens": 1.2, "umsatz_konsens": 2e9}},
        {"id": "e3", "category": "macro", "subtype": "cpi", "title": "CPI", "start": soon(-5), "all_day": True, "time_known": False,
         "status": "done", "jurisdiction": "US", "body": "BLS", "affected": aff[:1], "importance": 2, "source": "bls",
         "sources": [{"source": "bls", "url": ""}], "outcome": "2,9 %", "extra": {"vorwert": 3.0, "ist": 2.9, "einheit": "%"}}]
    data["kalender_quellen"] = {"house": {"ok": True, "anzahl": 1, "abgerufen_am": iso(-1)}, "fred": {"ok": False, "inaktiv": True, "fehler": "kein Key"}}
    data["kalender_erinnerungen"] = [1440, 60]
    data["sec_ereignisse"] = {keys[0]: [
        {"datum": date.today().isoformat(), "form": "4", "art": "insider", "titel": "Insider-Kauf: X", "acc": "1", "signal": "kauf",
         "url": "https://www.sec.gov/a", "dokument": "a.xml", "details": {"insider": "X", "rolle": "CEO", "kauf_stueck": 1,
                                                                            "kauf_usd": 1, "verkauf_stueck": 0, "verkauf_usd": 0}},
        {"datum": date.today().isoformat(), "form": "8-K", "art": "ereignis", "titel": "Wichtige Mitteilung (8-K)", "acc": "2",
         "url": "https://www.sec.gov/b", "dokument": "b.htm"}]}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # Tageskerzen mit einem Volumen-Ausreißer für die erste Firma
    rows, price = [], 20.0
    for n in range(80):
        day = (date.today() - timedelta(days=80 - n)).isoformat()
        vol = 9_000_000 if n == 75 else 1_000_000 + n * 1000
        rows.append([day, price, price * 1.03, price * 0.97, price * (1.02 if n % 3 else 0.98), vol])
        price *= 1.02 if n % 3 else 0.98
    (path.parent / "kurse.json").write_text(json.dumps({"ABC": {
        "firma_key": keys[0], "stand": rows[-1][0], "kerzen": rows, "hat_volumen": True,
        "volumen": {"volumen": 1, "volumen_median_50t": 1, "volumen_faktor": 1.0,
                    "ausreisser_90t": [{"datum": rows[75][0], "faktor": 8.4, "veraenderung": 2.0}]}}}), encoding="utf-8")
    data["kurs_signale"] = {keys[0]: {"ticker": "ABC", "stand": rows[-1][0], "volumen_faktor": 1.0,
                                      "ausreisser": {"datum": rows[-1][0], "faktor": 8.4, "veraenderung": 2.0}}}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_index_html_hat_nur_bekannte_tags():
    """Fängt kaputte Vorlagen ab (z. B. versehentlich verschluckte '>'): nur bekannte HTML-Tags im statischen Teil."""
    from html.parser import HTMLParser

    seen = set()

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            seen.add(tag)

    html = (HERE.parent / "web" / "index.html").read_text(encoding="utf-8")
    P().feed(html.split("<script>")[0])
    known = {"html", "head", "meta", "title", "style", "body", "header", "h1", "span", "div", "main", "h2", "small", "details", "summary",
             "button", "input", "select", "option", "label", "section", "aside", "footer", "script", "b", "p", "textarea"}
    assert seen <= known, seen - known
