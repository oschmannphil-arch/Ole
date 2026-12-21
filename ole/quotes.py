"""Tageskerzen (Eröffnung, Hoch, Tief, Schluss, Volumen) der börsennotierten Firmen im Radar, ohne KI-Anfragen.

Jeder Lauf frischt einige Kürzel auf (data/kurse.json), damit Kerzen-Chart und Volumen-Ausreißer im Dashboard aktuell
bleiben, auch zwischen den Analysen. Yahoo liefert die laufende Tageskerze schon während des Handels."""

from __future__ import annotations

import time
from datetime import datetime, timedelta

from .market import _from_stooq, _from_yahoo, candles, clean_frame, unfinished, valid_ticker, volume_stats


def _yahoo_2y(ticker: str):
    return _from_yahoo(ticker, period="2y")  # 1 Jahr anzeigen + 50 Tage Vorlauf für den Volumen-Median


def update(store, cfg: dict, now: datetime, fetchers=None, sleep=time.sleep) -> dict:
    """Aktualisiert store.quotes. Wirft nie; Fehler stehen im Ergebnis und je Kürzel."""
    qcfg = cfg.get("kurse") or {}
    if not qcfg.get("enabled", True):
        return {"ok": True, "fehler": "aus", "abgerufen": 0}
    fetchers = fetchers or [_yahoo_2y, _from_stooq]
    firms = (store.companies or {}).get("firmen") or {}
    every = timedelta(hours=float(qcfg.get("alle_stunden", 3)))
    days = int(qcfg.get("tage", 365))
    listed = sorted(((k, f) for k, f in firms.items() if f.get("boersennotiert") and valid_ticker(f.get("boersenkuerzel", ""))
                     and f.get("score", 0) >= qcfg.get("min_score", 60)), key=lambda kf: -kf[1].get("score", 0))
    listed = listed[: int(qcfg.get("max_firmen", 40))]
    wanted = {f["boersenkuerzel"].upper(): k for k, f in listed}
    if listed and qcfg.get("benchmark"):
        wanted.setdefault(qcfg["benchmark"], "")  # Vergleichsmaßstab der Trefferquote, gehört zu keiner Firma
    data = {t: v for t, v in (store.quotes or {}).items() if t in wanted}  # Kürzel außerhalb des Radars entfernen
    budget, fetched, errors = int(qcfg.get("max_abrufe", 15)), 0, []
    # Zuerst die am längsten nicht aufgefrischten
    order = sorted(wanted, key=lambda t: (data.get(t) or {}).get("abgerufen_am", ""))
    for t in order:
        entry = data.get(t) or {}
        last = entry.get("abgerufen_am")
        if last and now - datetime.fromisoformat(last) < every:
            continue
        if budget <= 0:
            break
        budget -= 1
        errs, df = [], None
        for fetch in fetchers:
            try:
                sleep(0.3)
                got = clean_frame(fetch(t))
                if len(got) >= 2:
                    df = got
                    break
                errs.append("zu wenig Daten")
            except Exception as exc:  # noqa: BLE001
                errs.append(f"{getattr(fetch, '__name__', 'abruf')}: {str(exc)[:80]}")
        if df is None:
            errors.append(f"{t}: {'; '.join(errs)[:100]}")
            data[t] = dict(entry, firma_key=wanted[t], abgerufen_am=now.isoformat(timespec="seconds"), fehler="; ".join(errs)[:150])
            continue
        fetched += 1
        data[t] = {"firma_key": wanted[t], "abgerufen_am": now.isoformat(timespec="seconds"),
                   "stand": df.index[-1].strftime("%Y-%m-%d"), "kerzen": candles(df, days),
                   "volumen": volume_stats(df, now=now), "unfertig": unfinished(df, now),
                   "hat_volumen": "volume" in df and bool((df["volume"].fillna(0) > 0).any())}
    store.quotes = data
    return {"ok": not errors or fetched > 0, "fehler": "; ".join(errors)[:300], "abgerufen": fetched, "kuerzel": len(wanted)}


def signals(quotes: dict, now: datetime, days: int = 4) -> dict:
    """Je Firma: frischer Volumen-Ausreißer (letzte `days` Tage) für das Abzeichen in der Liste."""
    cutoff = (now - timedelta(days=days)).strftime("%Y-%m-%d")
    out = {}
    for t, q in (quotes or {}).items():
        vol = q.get("volumen") or {}
        recent = [s for s in vol.get("ausreisser_90t") or [] if s.get("datum", "") >= cutoff]
        if q.get("firma_key"):
            out[q["firma_key"]] = {"ticker": t, "stand": q.get("stand"), "volumen_faktor": vol.get("volumen_faktor"),
                                   "ausreisser": recent[-1] if recent else None}
    return out
