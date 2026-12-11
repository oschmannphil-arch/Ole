"""Begründete Analyse für die stärksten Firmen: Kurse, ähnliche Muster, Vergleichsfirmen, aktuelle News."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from .analyze import QuotaExhausted
from .market import PriceCache, market_report, valid_ticker
from .sources import fetch_company_news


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
            news_since = _ts(latest["bewertet_am"]) > _ts(old["analysiert_am"])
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


def own_ticker(rows: list[dict], old_analysis: dict | None = None) -> str | None:
    for r in reversed(rows):
        if valid_ticker(r.get("boersenkuerzel", "")):
            return r["boersenkuerzel"]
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


def build_context(rows: list[dict], report: dict, news: list[dict]) -> dict:
    latest = rows[-1]
    keep = ("firma", "ereignis", "sektoren", "rolle", "score", "eintrittswahrscheinlichkeit", "sicherheit",
            "zusammenfassung", "begruendung", "risiken", "boersenkuerzel")
    return {
        "heute": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "firma": {k: latest.get(k) for k in keep},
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
    }


def run_research(cfg: dict, store, analyzer, cache: PriceCache | None = None,
                 news_fetcher=fetch_company_news, sleep=time.sleep) -> dict:
    acfg = cfg["analysis"]
    cache = cache or PriceCache()
    now = datetime.now(timezone.utc)
    done, note = 0, ""
    for n, (key, rows) in enumerate(select_companies(store.assessments, store.analyses, acfg, now)):
        if n:
            sleep(getattr(analyzer, "pause_seconds", 0))
        latest = rows[-1]
        own = own_ticker(rows, store.analyses.get(key))
        report = market_report(own, peers_for(rows, own, cfg), cache, acfg.get("benchmark", "QQQ"))
        try:
            news = news_fetcher(latest["firma"], own)
        except Exception as exc:  # noqa: BLE001
            news, report["fehler"]["news"] = [], str(exc)[:120]
        try:
            analysis = analyzer.analyze_company(build_context(rows, report, news))
        except QuotaExhausted:
            note = "Gemini-Tageskontingent aufgebraucht – Analysen folgen später"
            break
        except Exception as exc:  # noqa: BLE001
            note = f"Analyse-Fehler: {exc}"[:300]
            break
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
        done += 1
    return {"analysen": done, "analyse_hinweis": note}
