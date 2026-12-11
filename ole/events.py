"""SEC-Pflichtmeldungen der beobachteten Firmen (kostenlos, ohne Schlüssel, ohne KI-Anfrage):
8-K (wichtige Ereignisse), Form 4 (Insiderkäufe und -verkäufe), S-1/A (IPO-Antrag aktualisiert),
424B4 (Börsengang: Preis festgelegt), RW (Antrag zurückgezogen), 13D/13G (Großaktionäre), Quartals- und Jahresberichte.

Quelle: https://data.sec.gov/submissions/CIK##########.json – die Liste aller Einreichungen einer Firma.
Jede Firma wird höchstens alle paar Stunden abgefragt; die SEC erlaubt 10 Anfragen pro Sekunde."""

from __future__ import annotations

import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from .sources import DEFAULT_SEC_UA, _get

SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"

# Formular -> (Art, Bezeichnung)
FORMS = {
    "8-K": ("ereignis", "Wichtige Mitteilung (8-K)"),
    "4": ("insider", "Insider-Meldung (Form 4)"),
    "S-1": ("ipo", "IPO-Antrag eingereicht (S-1)"),
    "F-1": ("ipo", "IPO-Antrag eingereicht (F-1)"),
    "S-1/A": ("ipo", "IPO-Antrag aktualisiert (S-1/A)"),
    "F-1/A": ("ipo", "IPO-Antrag aktualisiert (F-1/A)"),
    "424B4": ("ipo", "Börsengang: endgültiger Prospekt, Preis festgelegt (424B4)"),
    "RW": ("ipo", "Registrierung zurückgezogen (RW)"),
    "424B5": ("kapital", "Wertpapier-Angebot / Kapitalerhöhung (424B5)"),
    "D": ("kapital", "Finanzierungsrunde gemeldet (Form D)"),
    "SC 13D": ("grossaktionaer", "Großaktionär über 5 %, aktiv (13D)"),
    "SCHEDULE 13D": ("grossaktionaer", "Großaktionär über 5 %, aktiv (13D)"),
    "SC 13G": ("grossaktionaer", "Großaktionär über 5 %, passiv (13G)"),
    "SCHEDULE 13G": ("grossaktionaer", "Großaktionär über 5 %, passiv (13G)"),
    "10-Q": ("bericht", "Quartalsbericht (10-Q)"),
    "10-K": ("bericht", "Jahresbericht (10-K)"),
    "20-F": ("bericht", "Jahresbericht ausländische Firma (20-F)"),
}
ITEMS_8K = {
    "1.01": "wesentlicher Vertrag", "1.02": "Vertrag beendet", "1.03": "Insolvenz", "1.05": "Cyber-Vorfall",
    "2.01": "Kauf/Verkauf abgeschlossen", "2.02": "Geschäftszahlen", "2.03": "neue Verbindlichkeit",
    "2.05": "Restrukturierung", "2.06": "Wertminderung", "3.01": "Börsen-Hinweis (Delisting-Risiko)",
    "3.02": "Aktien ohne Registrierung verkauft", "5.01": "Kontrollwechsel", "5.02": "Wechsel in Vorstand/Aufsichtsrat",
    "5.03": "Satzungsänderung", "5.07": "Hauptversammlung", "7.01": "Mitteilung an Investoren", "8.01": "sonstiges Ereignis",
}
TX_CODES = {"P": "Kauf am Markt", "S": "Verkauf am Markt"}
SIGNAL_USD = 100_000  # kleinere Käufe (z. B. Mitarbeiter-Sparpläne) sind kein Signal


def _ua() -> str:
    return " ".join((os.environ.get("SEC_USER_AGENT") or DEFAULT_SEC_UA).split())


def label_8k(items: str) -> str:
    names = [ITEMS_8K[c.strip()] for c in (items or "").split(",") if c.strip() in ITEMS_8K]
    return "Wichtige Mitteilung (8-K): " + ", ".join(names) if names else FORMS["8-K"][1]


def parse_submissions(sub: dict, cik: int, since: str) -> list[dict]:
    """Relevante Einreichungen seit `since` (YYYY-MM-DD), neueste zuerst."""
    recent = ((sub or {}).get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    out = []
    for i, form in enumerate(forms):
        if form not in FORMS:
            continue

        def col(name, default=""):
            values = recent.get(name) or []
            return values[i] if i < len(values) and values[i] is not None else default

        date, acc, doc = str(col("filingDate")), str(col("accessionNumber")), str(col("primaryDocument"))
        if not date or date < since or not acc:
            continue
        art, label = FORMS[form]
        out.append({
            "datum": date,
            "form": form,
            "art": art,
            "titel": label_8k(str(col("items"))) if form == "8-K" else label,
            "acc": acc,
            "url": ARCHIVE.format(cik=cik, acc=acc.replace("-", ""), doc=doc) if doc
                   else f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}",
            "dokument": doc,
        })
    out.sort(key=lambda e: e["datum"], reverse=True)
    return out


def _text(node, path: str) -> str:
    found = node.find(path) if node is not None else None
    return (found.text or "").strip() if found is not None and found.text else ""


def _num(text: str) -> float:
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def parse_form4(xml_text: str) -> dict:
    """Wer hat was am Markt gekauft oder verkauft? Zuteilungen, Optionsausübungen, Steuern zählen nicht als Signal."""
    root = ET.fromstring(xml_text)
    owner = root.find("reportingOwner")
    name = _text(owner, "reportingOwnerId/rptOwnerName")
    rel = owner.find("reportingOwnerRelationship") if owner is not None else None
    roles = []
    if _text(rel, "officerTitle"):
        roles.append(_text(rel, "officerTitle"))
    elif _text(rel, "isOfficer") in ("1", "true"):
        roles.append("Manager")
    if _text(rel, "isDirector") in ("1", "true"):
        roles.append("Aufsichtsrat")
    if _text(rel, "isTenPercentOwner") in ("1", "true"):
        roles.append("Großaktionär >10 %")
    totals = {"P": [0.0, 0.0], "S": [0.0, 0.0]}
    for tx in root.iter("nonDerivativeTransaction"):
        code = _text(tx, "transactionCoding/transactionCode")
        if code in totals:
            shares = _num(_text(tx, "transactionAmounts/transactionShares/value"))
            price = _num(_text(tx, "transactionAmounts/transactionPricePerShare/value"))
            totals[code][0] += shares
            totals[code][1] += shares * price
    return {"insider": name, "rolle": ", ".join(roles), "kauf_stueck": round(totals["P"][0]), "kauf_usd": round(totals["P"][1]),
            "verkauf_stueck": round(totals["S"][0]), "verkauf_usd": round(totals["S"][1])}


def _usd(v: float) -> str:
    return f"{v / 1e6:.1f} Mio. $".replace(".", ",") if v >= 1e6 else f"{v:,.0f} $".replace(",", ".")


def _stk(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def form4_title(d: dict) -> tuple[str, str]:
    who = d["insider"] + (f" ({d['rolle']})" if d.get("rolle") else "")
    if d["kauf_stueck"] and d["kauf_stueck"] >= d["verkauf_stueck"]:
        return (f"Insider-Kauf: {who}, {_stk(d['kauf_stueck'])} Aktien für {_usd(d['kauf_usd'])}",
                "kauf" if d["kauf_usd"] >= SIGNAL_USD else "")
    if d["verkauf_stueck"]:
        return (f"Insider-Verkauf: {who}, {_stk(d['verkauf_stueck'])} Aktien für {_usd(d['verkauf_usd'])}",
                "verkauf" if d["verkauf_usd"] >= SIGNAL_USD else "")
    return f"Insider-Meldung: {who} (keine Käufe/Verkäufe am Markt)", ""


def form4_xml_url(event: dict, cik: int) -> str:
    """Die SEC verlinkt die gerenderte Fassung ("xslF345X05/datei.xml"); die Rohdaten liegen ohne den xsl-Ordner daneben."""
    doc = event.get("dokument") or ""
    raw = doc.split("/", 1)[1] if doc.startswith("xsl") and "/" in doc else doc
    return ARCHIVE.format(cik=cik, acc=event["acc"].replace("-", ""), doc=raw)


def firm_ciks(store, listings: dict) -> dict[str, int]:
    """CIK (SEC-Nummer) je Firma: über das Börsenkürzel (SEC-Liste) oder aus dem Link einer SEC-Meldung (S-1, Form D)."""
    ciks_by_ticker = ((listings or {}).get("sec") or {}).get("ciks") or {}
    out = {}
    for key, firm in ((store.companies or {}).get("firmen") or {}).items():
        cik = ciks_by_ticker.get(str(firm.get("boersenkuerzel") or "").upper()) or firm.get("cik")
        if cik:
            out[key] = int(cik)
    for a in store.assessments:
        key = a.get("firma_key") or a.get("firma")
        m = re.search(r"/edgar/data/(\d+)/", a.get("url") or "")
        if key and m and key not in out and a.get("quelle", "").startswith("edgar"):
            out[key] = int(m.group(1))
    return out


def update(store, cfg: dict, listings: dict, now: datetime, fetch_json=None, fetch_text=None, sleep=time.sleep) -> dict:
    """Holt neue SEC-Meldungen der wichtigsten Firmen und legt sie in store.events ab. Wirft nie."""
    ecfg = cfg.get("sec_ereignisse") or {}
    if not ecfg.get("enabled", True):
        return {"ok": True, "fehler": "aus", "abgerufen": 0}
    fetch_json = fetch_json or (lambda url: _get(url, user_agent=_ua(), accept="application/json").json())
    fetch_text = fetch_text or (lambda url: _get(url, user_agent=_ua(), accept="application/xml").text)
    firms = (store.companies or {}).get("firmen") or {}
    ciks = firm_ciks(store, listings)
    min_score, max_firms = ecfg.get("min_score", 60), ecfg.get("max_firmen", 40)
    every = timedelta(hours=float(ecfg.get("alle_stunden", 3)))
    since = (now - timedelta(days=int(ecfg.get("tage", 90)))).strftime("%Y-%m-%d")
    wanted = sorted((k for k in ciks if (firms.get(k) or {}).get("score", 0) >= min_score),
                    key=lambda k: -(firms.get(k) or {}).get("score", 0))[:max_firms]
    data = store.events
    fetched, errors, form4_left = 0, [], int(ecfg.get("form4_max", 15))
    max_requests = int(ecfg.get("max_abrufe", 20))
    for key in wanted:
        entry = data.get(key) or {}
        last = entry.get("abgerufen_am")
        due = not last or now - datetime.fromisoformat(last) >= every or entry.get("cik") != ciks[key]
        if due and fetched < max_requests:
            try:
                sleep(0.15)
                found = parse_submissions(fetch_json(SUBMISSIONS.format(cik=ciks[key])), ciks[key], since)
                fetched += 1
                known = {e["acc"]: e for e in entry.get("ereignisse") or []}
                # Bereits ausgewertete Insider-Details behalten
                entry = {"cik": ciks[key], "abgerufen_am": now.isoformat(timespec="seconds"),
                         "ereignisse": [dict(e, **{k: v for k, v in known.get(e["acc"], {}).items()
                                                   if k in ("details", "signal", "titel") and e["form"] == "4"})
                                        for e in found][: int(ecfg.get("max_je_firma", 40))]}
            except Exception as exc:  # noqa: BLE001 – eine Firma darf die anderen nicht aufhalten
                errors.append(f"{key}: {str(exc)[:80]}")
                entry = dict(entry, fehler=str(exc)[:120])
        # Insider-Meldungen im Detail auswerten (wenige pro Lauf, der Rest folgt)
        for e in entry.get("ereignisse") or []:
            if e["form"] == "4" and "insider" in (e.get("details") or {}):
                e["titel"], e["signal"] = form4_title(e["details"])  # Regeln können sich ändern: immer neu ableiten
            if e["form"] == "4" and "details" not in e and form4_left > 0:
                form4_left -= 1
                try:
                    sleep(0.15)
                    e["details"] = parse_form4(fetch_text(form4_xml_url(e, entry["cik"])))
                    e["titel"], e["signal"] = form4_title(e["details"])
                except Exception as exc:  # noqa: BLE001
                    e["details"] = {"fehler": str(exc)[:80]}
        if entry:
            data[key] = entry
    # Firmen, die nicht mehr beobachtet werden, und alte Ereignisse aufräumen
    for key in list(data):
        events = [e for e in data[key].get("ereignisse") or [] if e.get("datum", "") >= since]
        if key not in firms or (not events and key not in wanted):
            del data[key]
        else:
            data[key]["ereignisse"] = events
    return {"ok": not errors or fetched > 0, "fehler": "; ".join(errors)[:300], "abgerufen": fetched,
            "firmen": len(wanted)}
