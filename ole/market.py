"""Kursdaten holen und auswerten: Kennzahlen, ähnliche Kursmuster, Entwicklung nach dem Börsengang.

Alle Zahlen werden hier in Python berechnet – Gemini bekommt nur fertige Werte und erfindet keine Kurse.
"""

from __future__ import annotations

import io
import re
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")


def valid_ticker(t: str) -> bool:
    return bool(TICKER_RE.match((t or "").strip().upper()))


# ---------- Kurse holen ----------

def _from_yahoo(ticker: str) -> pd.Series:
    import yfinance as yf

    df = yf.Ticker(ticker).history(period="max", auto_adjust=True)
    if df is None or df.empty or "Close" not in df:
        raise ValueError("keine Daten von Yahoo")
    return df["Close"]


def _from_stooq(ticker: str) -> pd.Series:
    symbol = ticker.lower() if "." in ticker else f"{ticker.lower()}.us"
    resp = requests.get(f"https://stooq.com/q/d/l/?s={symbol}&i=d", timeout=30,
                        headers={"User-Agent": "Mozilla/5.0 (compatible; ole-monitor/1.0)"})
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text))
    if "Close" not in df or df.empty:
        raise ValueError("keine Daten von Stooq")
    return df.set_index(pd.to_datetime(df["Date"]))["Close"]


def clean_series(s: pd.Series) -> pd.Series:
    s = pd.to_numeric(s, errors="coerce").dropna()
    s = s[s > 0]
    idx = pd.to_datetime(s.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    s.index = idx.normalize()
    return s[~s.index.duplicated(keep="last")].sort_index()


class PriceCache:
    """Holt jeden Ticker höchstens einmal pro Lauf; Fehler werden gemerkt statt geworfen."""

    def __init__(self, fetchers=None):
        self.fetchers = fetchers or [_from_yahoo, _from_stooq]
        self.data: dict[str, pd.Series | None] = {}
        self.errors: dict[str, str] = {}

    def get(self, ticker: str) -> pd.Series | None:
        ticker = ticker.strip().upper()
        if ticker in self.data:
            return self.data[ticker]
        series, errs = None, []
        for fetch in self.fetchers:
            try:
                s = clean_series(fetch(ticker))
                if len(s) >= 5:  # auch frische Börsengänge (wenige Handelstage) auswerten
                    series = s
                    break
                errs.append(f"{fetch.__name__}: zu wenig Daten")
            except Exception as exc:  # noqa: BLE001
                errs.append(f"{fetch.__name__}: {str(exc)[:80]}")
        self.data[ticker] = series
        if series is None:
            self.errors[ticker] = "; ".join(errs)
        return series


# ---------- Kennzahlen ----------

def _ret(s: pd.Series, days: int) -> float | None:
    """Rendite über die letzten `days` Kalendertage in Prozent."""
    start = s.index[-1] - timedelta(days=days)
    past = s[s.index <= start]
    if past.empty:
        return None
    return round((s.iloc[-1] / past.iloc[-1] - 1) * 100, 1)


def rsi(s: pd.Series, n: int = 14) -> float | None:
    if len(s) <= n:
        return None
    d = s.diff().dropna()
    gain = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    loss = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    if loss == 0:
        return 100.0
    return round(100 - 100 / (1 + gain / loss), 1)


def metrics(s: pd.Series) -> dict:
    last_year = s[s.index >= s.index[-1] - timedelta(days=365)]
    log_ret = np.log(s).diff().dropna()
    vol = log_ret.tail(60).std() * np.sqrt(252) * 100 if len(log_ret) >= 20 else None
    peak = last_year.cummax()
    drawdown = ((last_year / peak - 1).min() * 100) if len(last_year) else None
    sma50 = s.tail(50).mean() if len(s) >= 50 else None
    sma200 = s.tail(200).mean() if len(s) >= 200 else None
    if sma50 is not None and sma200 is not None:
        trend = "Aufwärtstrend" if s.iloc[-1] > sma50 > sma200 else "Abwärtstrend" if s.iloc[-1] < sma50 < sma200 else "seitwärts/gemischt"
    else:
        trend = "zu kurze Historie"
    ytd_start = s[s.index < pd.Timestamp(s.index[-1].year, 1, 1)]
    return {
        "kurs": round(float(s.iloc[-1]), 2),
        "stand": s.index[-1].strftime("%Y-%m-%d"),
        "rendite_1m": _ret(s, 30),
        "rendite_3m": _ret(s, 91),
        "rendite_6m": _ret(s, 182),
        "rendite_1j": _ret(s, 365),
        "rendite_ytd": round((s.iloc[-1] / ytd_start.iloc[-1] - 1) * 100, 1) if len(ytd_start) else None,
        "volatilitaet": round(float(vol), 1) if vol is not None else None,
        "max_rueckgang_1j": round(float(drawdown), 1) if drawdown is not None else None,
        "abstand_hoch_1j": round((s.iloc[-1] / last_year.max() - 1) * 100, 1) if len(last_year) else None,
        "trend": trend,
        "rsi14": rsi(s),
        "erster_handelstag": s.index[0].strftime("%Y-%m-%d"),
    }


def weekly_path(s: pd.Series, days: int = 365) -> list[list]:
    """Kursverlauf der letzten `days` Tage, wöchentlich: [Datum, Wert normiert auf 100, Schlusskurs]."""
    part = s[s.index >= s.index[-1] - timedelta(days=days)]
    if part.empty:
        return []
    weekly = part.resample("W-FRI").last().dropna()
    base = weekly.iloc[0]
    return [[d.strftime("%Y-%m-%d"), round(float(v / base * 100), 1), round(float(v), 4)] for d, v in weekly.items()]


# ---------- Ähnliche Kursmuster ----------

def _shape(values: np.ndarray) -> np.ndarray | None:
    logp = np.log(values)
    std = logp.std()
    if std == 0 or not np.isfinite(std):
        return None
    return (logp - logp.mean()) / std


def find_analogs(series_by_ticker: dict[str, pd.Series], target: pd.Series, window: int = 60,
                 horizons=(20, 60), top: int = 5, step: int = 3) -> dict:
    """Sucht in den Kursen (eigene Historie + Vergleichsfirmen) Zeitfenster, deren Verlauf dem aktuellen
    Verlauf des Ziels ähnelt, und wertet aus, wie es danach weiterging.

    Vergleichswert: die durchschnittliche Entwicklung aller Zeitfenster (Grundrate).
    """
    if target is None or len(target) < window + 5:
        return {}
    cur = _shape(target.values[-window:].astype(float))
    if cur is None:
        return {}
    h_max = max(horizons)
    candidates, base = [], {h: [] for h in horizons}
    for ticker, s in series_by_ticker.items():
        vals = s.values.astype(float)
        dates = s.index
        own = s is target
        last_start = len(vals) - window - h_max
        if own:
            last_start = min(last_start, len(vals) - window - h_max - window)  # nicht mit der Gegenwart überlappen
        for i in range(0, max(0, last_start + 1), step):
            end = i + window
            for h in horizons:
                base[h].append(vals[end - 1 + h] / vals[end - 1] - 1)
            shp = _shape(vals[i:end])
            if shp is None:
                continue
            corr = float(np.dot(shp, cur) / window)
            candidates.append((corr, ticker, i, end, dates[i], dates[end - 1], vals))

    candidates.sort(key=lambda c: -c[0])
    chosen, used = [], []
    for corr, ticker, i, end, d0, d1, vals in candidates:
        if any(t == ticker and abs(i - j) < window for t, j in used):
            continue  # keine fast identischen Fenster doppelt
        used.append((ticker, i))
        row = {"ticker": ticker, "von": d0.strftime("%Y-%m-%d"), "bis": d1.strftime("%Y-%m-%d"),
               "aehnlichkeit": round(corr, 2)}
        for h in horizons:
            row[f"danach_{h}t"] = round((vals[end - 1 + h] / vals[end - 1] - 1) * 100, 1)
        chosen.append(row)
        if len(chosen) >= top:
            break
    if not chosen:
        return {}

    summary = {"fenster_tage": window, "treffer": chosen}
    for h in horizons:
        outs = [r[f"danach_{h}t"] for r in chosen]
        summary[f"median_{h}t"] = round(float(np.median(outs)), 1)
        summary[f"anteil_positiv_{h}t"] = round(sum(o > 0 for o in outs) / len(outs) * 100)
        if base[h]:
            summary[f"grundrate_median_{h}t"] = round(float(np.median(base[h])) * 100, 1)
            summary[f"grundrate_positiv_{h}t"] = round(float(np.mean(np.array(base[h]) > 0)) * 100)
    return summary


# ---------- Entwicklung nach dem Börsengang (für Firmen ohne Kurs) ----------

def post_listing(s: pd.Series, max_age_years: int = 8) -> dict | None:
    """Wie hat sich der Kurs ab dem ersten Handelstag entwickelt? Nur für junge Börsengänge sinnvoll."""
    first = s.index[0]
    if first < s.index[-1] - timedelta(days=365 * max_age_years) or first.year < 2000:
        return None
    out = {"erster_handelstag": first.strftime("%Y-%m-%d"), "erster_kurs": round(float(s.iloc[0]), 2)}
    for label, days in (("1m", 30), ("3m", 91), ("6m", 182), ("12m", 365)):
        later = s[s.index >= first + timedelta(days=days)]
        out[f"rendite_{label}"] = round((later.iloc[0] / s.iloc[0] - 1) * 100, 1) if len(later) else None
    out["rendite_bis_heute"] = round((s.iloc[-1] / s.iloc[0] - 1) * 100, 1)
    return out


# ---------- alles für eine Firma ----------

def market_report(own_ticker: str | None, peers: list[str], cache: PriceCache, benchmark: str = "QQQ") -> dict:
    report = {"eigener_ticker": own_ticker or None, "kennzahlen": {}, "verlauf": {}, "nach_boersengang": {},
              "muster": {}, "fehler": {}}
    tickers = ([own_ticker] if own_ticker else []) + [p for p in peers if p != own_ticker] + [benchmark]
    series = {}
    for t in dict.fromkeys(tickers):
        s = cache.get(t)
        if s is None:
            report["fehler"][t] = cache.errors.get(t, "keine Daten")
            continue
        series[t] = s
        report["kennzahlen"][t] = metrics(s)
        report["verlauf"][t] = weekly_path(s)
        if t != benchmark and t != own_ticker:
            pl = post_listing(s)
            if pl:
                report["nach_boersengang"][t] = pl

    own = series.get(own_ticker) if own_ticker else None
    if own is not None:
        cutoff = own.index[-1] - timedelta(days=365 * 10)  # nur die letzten 10 Jahre vergleichen
        pool = {t: (s if t == own_ticker else s[s.index >= cutoff]) for t, s in series.items() if t != benchmark}
        pool[own_ticker] = own[own.index >= cutoff]
        report["muster"] = find_analogs(pool, pool[own_ticker])
    report["stand"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return report
