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
    from datetime import date, timedelta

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
