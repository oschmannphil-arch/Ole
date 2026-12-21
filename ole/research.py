"""Begründete Analyse für die stärksten Firmen: Kurse, ähnliche Muster, Vergleichsfirmen, aktuelle News."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from .analyze import QuotaExhausted
from .market import PriceCache, market_report, valid_ticker
from .sources import fetch_company_news, protected_keys


def _ts(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def group_companies(assessments: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for a in assessments:
        if a.get("ereignis") == "Politik-Signal":
            continue
        groups.setdefault(a.get("firma_key") or a["firma"], []).append(a)
    for rows in groups.values():
        rows.sort(key=lambda r: r["bewertet_am"])
    return groups


def material_news(rows: list[dict], analysed_at: str) -> bool:
    """Ändert sich durch die Meldungen seit der letzten Analyse etwas Wesentliches? Dieselbe Geschichte noch einmal
    (gleiches Ereignis, ähnlicher Score) ist kein Grund für eine neue Analyse – das spart Gemini-Zeitfenster."""
    stamp = _ts(analysed_at)
    before = [r for r in rows if _ts(r["bewertet_am"]) <= stamp]
    new = [r for r in rows if _ts(r["bewertet_am"]) > stamp]
    if not new or not before:
        return bool(new)
    base = before[-1]
    for r in new:
        if (r["ereignis"] != base["ereignis"] or abs(r["score"] - base["score"]) >= 5 or r.get("quelle") == "edgar_ipo"
                or (r.get("boersenkuerzel") and not base.get("boersenkuerzel"))):
            return True
    return False


def select_companies(assessments: list[dict], analyses: dict, acfg: dict, now: datetime) -> list[tuple[str, list[dict]]]:
    """Welche Firmen sind dran? Score hoch genug und noch keine (oder eine veraltete) Analyse."""
    due = []
    for key, rows in group_companies(assessments).items():
        latest = rows[-1]
        if latest["score"] < acfg["min_score"]:
            continue
        old = analyses.get(key)
        # Analyse hat inzwischen ein Börsenkürzel gefunden, aber die Kurse wurden noch nicht ausgewertet: nachholen
        if old and old.get("boersenkuerzel") and not (old.get("markt") or {}).get("eigener_ticker"):
            old = None
        if old:
            age = now - _ts(old["analysiert_am"])
            news_since = _ts(latest["bewertet_am"]) > _ts(old["analysiert_am"]) and material_news(rows, old["analysiert_am"])
            stale = age >= timedelta(hours=acfg["refresh_hours"])
            news = news_since and age >= timedelta(hours=acfg["min_hours_between"])
            if not (stale or news):
                continue
        due.append((key, rows))
    # Zuerst Firmen ohne Analyse, dann die mit der ältesten Analyse; bei Gleichstand der höhere Score
    def order(kr):
        old = analyses.get(kr[0])
        return (old is not None, old["analysiert_am"] if old else "", -kr[1][-1]["score"])

    due.sort(key=order)
    return due[: acfg["max_per_run"]]


def own_ticker(rows: list[dict], old_analysis: dict | None = None, registered: str = "", proven: bool = False) -> str | None:
    if proven and valid_ticker(registered):  # gegen die SEC-Liste geprüft: geht dem Kürzel der KI vor
        return registered
    for r in reversed(rows):
        if valid_ticker(r.get("boersenkuerzel", "")):
            return r["boersenkuerzel"]
    if registered and valid_ticker(registered):  # vom Firmenregister belegt (SEC-Liste/Nasdaq-Kalender)
        return registered
    if old_analysis and valid_ticker(old_analysis.get("boersenkuerzel", "")):
        return old_analysis["boersenkuerzel"]
    return None


def peers_for(rows: list[dict], own: str | None, cfg: dict, limit: int = 5) -> list[str]:
    peers: list[str] = []
    for r in reversed(rows):
        peers += r.get("vergleichsfirmen") or []
    sector_peers = cfg.get("analysis", {}).get("peers", {})
    for sector in rows[-1].get("sektoren", []):
        peers += sector_peers.get(sector, [])[:3]
    out = []
    for p in peers:
        p = p.strip().upper()
        if valid_ticker(p) and p != own and p not in out:
            out.append(p)
    return out[:limit]


def listing_fact(entry: dict | None) -> dict | None:
    """Belegte Börsennotierung (SEC-Liste, Nasdaq-Kalender, Schlagzeile) als Tatsache für die Analyse."""
    ipo = (entry or {}).get("ipo") or {}
    if ipo.get("status") != "erfolgt":
        return None
    quelle = {"sec_tickerliste": "SEC company_tickers.json", "nasdaq_ipo_kalender": "Nasdaq-IPO-Kalender", "yahoo_ipo_kalender": "Yahoo-IPO-Kalender",
              "schlagzeile": "Schlagzeile"}.get(ipo.get("quelle", ""), ipo.get("quelle", ""))
    fact = {"ticker": (entry or {}).get("boersenkuerzel") or ipo.get("ticker", ""), "quelle": quelle}
    for k in ("boerse", "datum", "beleg"):
        if ipo.get(k):
            fact[k] = ipo[k]
    return fact


def build_context(rows: list[dict], report: dict, news: list[dict], entry: dict | None = None,
                  filings: dict | None = None, termine: list[dict] | None = None) -> dict:
    latest = rows[-1]
    keep = ("firma", "ereignis", "sektoren", "rolle", "score", "eintrittswahrscheinlichkeit", "sicherheit",
            "zusammenfassung", "begruendung", "risiken", "boersenkuerzel")
    fact = listing_fact(entry)
    return {
        "heute": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "firma": {k: latest.get(k) for k in keep},
        **({"boersennotiert_laut_sec" if fact["quelle"].startswith("SEC") else "boersennotiert_belegt": fact} if fact else {}),
        "bisherige_meldungen": [
            {"datum": r["bewertet_am"][:10], "ereignis": r["ereignis"], "titel": r.get("titel", "")} for r in rows[-6:]
        ],
        "kurse": {
            "eigener_ticker": report.get("eigener_ticker"),
            "kennzahlen": report.get("kennzahlen"),
            "aehnliche_muster": report.get("muster"),
            "vergleichsfirmen_nach_boersengang": report.get("nach_boersengang"),
            "nicht_abrufbar": report.get("fehler"),
        },
        "aktuelle_schlagzeilen": [{k: n[k] for k in ("datum", "quelle", "titel")} for n in news],
        # Pflichtmeldungen bei der SEC (8-K, Insiderkäufe/-verkäufe, IPO-Prospekt ...) und kommende Termine
        "sec_meldungen": [{k: e.get(k) for k in ("datum", "form", "titel")} for e in (filings or {}).get("ereignisse", [])[:12]],
        "kommende_termine": [{k: t.get(k) for k in ("datum", "art", "titel", "geschaetzt")} for t in (termine or [])[:6]],
    }


def prune_analyses(store, days: int, now: datetime, keep: set[str] | frozenset = frozenset()) -> None:
    """Analysen, die seit `days` Tagen nicht erneuert wurden, löschen: sonst wächst analyses.json (und data.json) ohne Ende.
    Analysen von `keep` (feste Firmen, gesicherte Watchlist) bleiben."""
    cutoff = (now - timedelta(days=days)).isoformat()
    store.analyses = {k: a for k, a in store.analyses.items() if k in keep or str(a.get("analysiert_am", "")) >= cutoff}


def kalender_termine(store, key: str, now: datetime) -> list[dict]:
    """Kommende Termine dieser Firma aus dem Ereigniskalender (Quartalszahlen, Börsengang, Anhörungen ...), als Kontext."""
    today = now.strftime("%Y-%m-%d")
    events = ((getattr(store, "kalender", None) or {}).get("events")) or []
    return [{"datum": e["start"][:10], "art": e["category"], "titel": e["title"], "geschaetzt": e["status"] == "tentative"}
            for e in events if e["start"][:10] >= today and any(a.get("firma_key") == key for a in e.get("affected") or [])]


def _store_analysis(store, key: str, rows: list[dict], analysis: dict, own: str | None, report: dict,
                    news: list[dict], analyzer, now: datetime) -> None:
    latest = rows[-1]
    if own and not analysis.get("boersenkuerzel"):
        analysis["boersenkuerzel"] = own
    store.analyses[key] = {
        **analysis,
        "firma": latest["firma"],
        "score_bei_analyse": latest["score"],
        "analysiert_am": now.isoformat(timespec="seconds"),
        "modell": getattr(analyzer, "model", None),
        "markt": report,
        "news": news,
    }


def run_research(cfg: dict, store, analyzer, cache: PriceCache | None = None,
                 news_fetcher=fetch_company_news, sleep=time.sleep, clock=time.monotonic) -> dict:
    acfg = cfg["analysis"]
    # Zeitbudget: der Lauf muss vor dem Job-Limit von GitHub seine Daten speichern. Was nicht passt, folgt im nächsten Lauf.
    deadline = clock() + float(acfg.get("max_minuten", 12)) * 60
    cache = cache or PriceCache()
    now = datetime.now(timezone.utc)
    prune_analyses(store, int(acfg.get("aufbewahren_tage", 30)), now, protected_keys(cfg))
    if hasattr(analyzer, "usable") and not analyzer.usable():  # Kontingent schon weg: nichts vorbereiten
        daily = any(analyzer.quota.blocked(m) for m in analyzer.resolve_chain()) if hasattr(analyzer, "quota") else True
        return {"analysen": 0, "analyse_hinweis": "Gemini-Tageskontingent aufgebraucht – Analysen folgen später" if daily
                else "Gemini gerade ausgelastet (Minutenlimit/Überlastung) – Analysen folgen im nächsten Lauf"}

    # Firmen, deren Analyse zuletzt scheiterte, ruhen einige Stunden: sonst blockiert ein kaputter Stapel jede Stunde alle anderen
    book = getattr(analyzer, "quota", None)
    paused = book.data.setdefault("analyse_pause", {}) if book is not None else {}

    # 1. Daten sammeln (Kurse, News) – kostet keine KI-Anfragen.
    jobs = []
    firms = (getattr(store, "companies", None) or {}).get("firmen", {})
    for key, rows in select_companies(store.assessments, store.analyses, acfg, now):
        if clock() > deadline:
            break
        if paused.get(key, "") > now.isoformat():
            continue
        reg = (getattr(store, "companies", None) or {}).get("firmen", {}).get(key) or {}
        own = own_ticker(rows, store.analyses.get(key), reg.get("boersenkuerzel", ""),
                         bool(reg.get("ticker_belegt")) or (reg.get("ipo") or {}).get("quelle") == "liste_ausland")
        try:
            report = market_report(own, peers_for(rows, own, cfg), cache, acfg.get("benchmark", "QQQ"))
        except Exception as exc:  # noqa: BLE001 – seltsame Kursdaten dürfen nicht alle Analysen verhindern
            report = {"eigener_ticker": own, "kennzahlen": {}, "verlauf": {}, "nach_boersengang": {}, "muster": {},
                      "fehler": {"kurse": f"Auswertung fehlgeschlagen: {str(exc)[:100]}"}}
        try:
            news = news_fetcher(rows[-1]["firma"], own)
        except Exception as exc:  # noqa: BLE001
            news, report["fehler"]["news"] = [], str(exc)[:120]
        termine = kalender_termine(store, key, now)
        jobs.append((key, rows, own, report, news, build_context(rows, report, news, firms.get(key),
                                                                 (getattr(store, "events", None) or {}).get(key), termine)))

    # 2. KI: mehrere Firmen pro Anfrage, wenn der Anbieter das kann (Gemini), sonst einzeln.
    batch = acfg.get("batch_size", 1) if hasattr(analyzer, "analyze_companies") else 1
    done, note = 0, ""
    for n in range(0, len(jobs), batch):
        group = jobs[n : n + batch]
        if clock() > deadline:
            note = "Zeitbudget des Laufs erreicht – restliche Analysen folgen im nächsten Lauf"
            break
        if n:
            sleep(getattr(analyzer, "pause_seconds", 0))
        try:
            if batch > 1:
                results = analyzer.analyze_companies([job[-1] for job in group])
            else:
                results = [analyzer.analyze_company(group[0][-1])]
        except QuotaExhausted:
            note = "Gemini nicht verfügbar (Kontingent leer oder überlastet) – Analysen folgen nächste Stunde"
            break
        except Exception as exc:  # noqa: BLE001
            note = f"Analyse-Fehler: {exc}"[:300]
            paused.update({job[0]: (now + timedelta(hours=6)).isoformat(timespec="seconds") for job in group})
            break
        for (key, rows, own, report, news, _ctx), analysis in zip(group, results):
            if analysis:
                _store_analysis(store, key, rows, analysis, own, report, news, analyzer, now)
                done += 1
        missing = sum(1 for a in results if not a)
        if missing:
            note = f"{missing} Analyse(n) ohne Antwort – nächster Lauf versucht es erneut"
    return {"analysen": done, "analyse_hinweis": note}
