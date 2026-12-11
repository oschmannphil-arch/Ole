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
