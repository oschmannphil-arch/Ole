"""Trefferquote: Wie lief der Kurs einer Firma nach ihrer ersten Bewertung, verglichen mit dem Nasdaq-100 (QQQ)?

Start ist der erste Schlusskurs NACH dem Tag der ersten Bewertung (bei späterem Börsengang der erste Handelstag), damit
nichts zählt, was Ole noch nicht wissen konnte. Nach `handelstage` Tagen wird das Ergebnis festgeschrieben."""

from __future__ import annotations

from datetime import datetime
from statistics import median


def _closes(quote: dict) -> list[tuple[str, float]]:
    rows = [(c[0], c[4]) for c in quote.get("kerzen") or [] if c[4]]
    return rows[:-1] if quote.get("unfertig") else rows  # laufender Handelstag zählt noch nicht


def update(store, cfg: dict, now: datetime) -> dict:
    tcfg = cfg.get("trefferquote") or {}
    horizon, firms = int(tcfg.get("handelstage", 60)), (store.companies or {}).get("firmen") or {}
    data = store.treffer
    for old, new in ((store.companies or {}).get("zuordnung") or {}).items():  # zusammengeführte Firmen: frühester Eintrag
        if old in data and old != new:
            entry = data.pop(old)
            data[new] = min(entry, data.get(new, entry), key=lambda e: e["datum"])
    for a in sorted(store.assessments, key=lambda a: a.get("bewertet_am", "")):
        if a.get("firma_key") in firms:
            data.setdefault(a["firma_key"], {"datum": a["bewertet_am"][:10], "score": a["score"]})

    quotes = {q.get("firma_key"): (t, q) for t, q in (store.quotes or {}).items()}
    bench = _closes((store.quotes or {}).get((cfg.get("kurse") or {}).get("benchmark", "QQQ")) or {})

    def market(day):
        return next((c for d, c in reversed(bench) if d <= day), None)

    for key, e in data.items():
        if e.get("fertig") or key not in quotes or not (firms.get(key) or {}).get("boersennotiert"):
            continue
        ticker, quote = quotes[key]
        after = [r for r in _closes(quote) if r[0] > e["datum"]][: horizon + 1]
        if len(after) < 2:
            continue
        (start, p0), (end, p1) = after[0], after[-1]
        m0, m1 = market(start), market(end)
        if not m0 or not m1 or bench[0][0] > start:
            continue
        r, m = (p1 / p0 - 1) * 100, (m1 / m0 - 1) * 100
        e.update(ticker=ticker, start=start, ende=end, tage=len(after) - 1, rendite=round(r, 1), markt=round(m, 1),
                 mehr=round(r - m, 1), fertig=len(after) > horizon)
    return {"ok": True, "gemessen": sum("mehr" in e for e in data.values())}


def summary(data: dict, firms: dict, cfg: dict) -> dict:
    """Für das Dashboard: hohe gegen niedrige Scores, dazu jede gemessene Firma."""
    tcfg = cfg.get("trefferquote") or {}
    limit = tcfg.get("grenze_score", 75)
    rows = [{"key": k, "firma": (firms.get(k) or {}).get("name") or k, **{f: e[f] for f in
             ("ticker", "score", "start", "tage", "rendite", "markt", "mehr")}}
            for k, e in data.items() if "mehr" in e and e["tage"] >= tcfg.get("min_tage", 5)]
    groups = []
    for name, part in ((f"Score ab {limit}", [r for r in rows if r["score"] >= limit]),
                       (f"Score unter {limit}", [r for r in rows if r["score"] < limit])):
        if part:
            groups.append({"name": name, "anzahl": len(part), "median_rendite": round(median(r["rendite"] for r in part), 1),
                           "median_mehr": round(median(r["mehr"] for r in part), 1),
                           "anteil_besser": round(100 * sum(r["mehr"] > 0 for r in part) / len(part))})
    return {"gruppen": groups, "zeilen": sorted(rows, key=lambda r: -r["mehr"]), "min_firmen": tcfg.get("min_firmen", 30),
            "handelstage": tcfg.get("handelstage", 60)}
