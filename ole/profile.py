"""Exposure-Profile je Firma und Relevanz-Scoring (Event x Firma -> Score 0-100 mit Begründung im Klartext).

Profile:
  - automatisch für jede Firma im Firmenregister (Name, Aliase, Börsenkürzel, Sektoren aus den Bewertungen);
    Behörden und Stichwörter kommen dann aus kalender.sektoren in config.yaml
  - ausführlich in profile/<TICKER>.yaml (Fertigung, Absatzmärkte mit Umsatzanteil, Behörden, Partner, Personen),
    jede Zahl mit Quelle; nicht Belegtes steht dort als "TODO: prüfen" und zählt nicht
Gewichte und Schwellen: config.yaml -> kalender.relevanz.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PROFILE_DIR = ROOT / "profile"
EU = {"AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL",
      "PL", "PT", "RO", "SK", "SI", "ES", "SE"}
LAND = {"US": "USA", "CN": "China", "TW": "Taiwan", "JP": "Japan", "KR": "Südkorea", "DE": "Deutschland", "EU": "EU",
        "NL": "Niederlande", "GB": "Großbritannien", "IN": "Indien", "SG": "Singapur", "MX": "Mexiko", "TH": "Thailand",
        "MY": "Malaysia", "VN": "Vietnam", "IL": "Israel", "FR": "Frankreich", "CA": "Kanada"}
TODO = "TODO"


def _todo(value) -> bool:
    return value is None or (isinstance(value, str) and value.strip().upper().startswith(TODO))


def _num(value) -> float | None:
    return None if _todo(value) else float(value)


# ---------- Profile laden ----------

def load_detailed(directory: Path = PROFILE_DIR) -> list[dict]:
    out = []
    for path in sorted(Path(directory).glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if data.get("ticker") or data.get("firma_key"):
            out.append(data)
    return out


def _sectors_by_firm(assessments: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for a in sorted(assessments or [], key=lambda a: a.get("bewertet_am", "")):
        key = a.get("firma_key") or a.get("firma")
        if key and a.get("ereignis") != "Politik-Signal":
            out[key] = list(a.get("sektoren") or [])
    return out


def _clean_ticker(t: str) -> str:
    t = str(t or "").strip().upper()
    return t if re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,11}", t) else ""


def build_profiles(store, cfg: dict, detailed: list[dict] | None = None) -> dict[str, dict]:
    """Ein Profil je Firma im Register plus ausführliche Profile. Schlüssel: Börsenkürzel, sonst firma_key."""
    kcfg = cfg.get("kalender") or {}
    sector_cfg = kcfg.get("sektoren") or {}
    peers_by_sector = ((cfg.get("analysis") or {}).get("peers")) or {}
    sectors = _sectors_by_firm(getattr(store, "assessments", None) or [])
    firms = ((getattr(store, "companies", None) or {}).get("firmen")) or {}
    out: dict[str, dict] = {}
    for key, f in firms.items():
        ticker = _clean_ticker(f.get("boersenkuerzel")) if f.get("boersennotiert") else ""
        secs = sectors.get(key, [])
        p = {"id": ticker or key, "ticker": ticker, "firma_key": key, "name": f.get("name") or key, "detailliert": False, "cik": f.get("cik"),
             "boersennotiert": bool(f.get("boersennotiert")), "sektoren": secs,
             "namen": [f.get("name") or key] + list(f.get("aliase") or []), "personen": [], "stichwoerter": [],
             "behoerden": [], "gremien": [], "produktion": [], "absatz": [], "partner": []}
        for s in secs:
            sc = sector_cfg.get(s) or {}
            p["stichwoerter"] += [{"wort": w, "sektor": s} for w in sc.get("stichwoerter") or []]
            p["behoerden"] += [{"name": b, "match": [b], "grund": f"Sektor {s}", "sektor": True} for b in sc.get("behoerden") or []]
            if ticker:  # Quartalszahlen der Sektor-Vergleichsfirmen nur für börsennotierte Firmen
                p["partner"] += [{"ticker": t, "name": t, "rolle": f"Vergleichsfirma im Sektor {s}", "sektor": True}
                                 for t in peers_by_sector.get(s) or [] if t != ticker]
        out[p["id"]] = p
    for d in detailed if detailed is not None else load_detailed():
        ticker = _clean_ticker(d.get("ticker"))
        key = d.get("firma_key") or next((k for k, p in out.items() if ticker and p["ticker"] == ticker), "")
        base = out.pop(ticker or key, None) or (out.pop(key, None) if key else None) or {}
        p = {**base, "id": ticker or key, "ticker": ticker, "firma_key": base.get("firma_key") or d.get("firma_key", ""),
             "name": d.get("name") or base.get("name") or ticker, "detailliert": True, "boersennotiert": bool(ticker),
             "sektoren": d.get("sektoren") or base.get("sektoren") or [],
             "namen": list(dict.fromkeys((d.get("namen") or []) + (base.get("namen") or []))),
             "personen": d.get("personen") or [],
             "stichwoerter": [{"wort": w} for w in d.get("stichwoerter") or []] + [x for x in base.get("stichwoerter", [])],
             "behoerden": [dict(b, match=b.get("match") or [b["name"]]) for b in d.get("behoerden") or [] if not _todo(b.get("name"))],
             "gremien": [dict(g, match=g.get("match") or [g["name"]]) for g in d.get("gremien") or []],
             "produktion": [x for x in d.get("produktion") or [] if not _todo(x.get("land")) and _num(x.get("gewicht")) is not None],
             "absatz": [x for x in d.get("absatz") or [] if not _todo(x.get("land")) and _num(x.get("anteil")) is not None],
             "partner": [x for x in d.get("partner") or [] if _clean_ticker(x.get("ticker"))] + [x for x in base.get("partner", [])],
             "quelle": d.get("quelle", ""), "news_suchen": d.get("news_suchen") or [], "cik": d.get("cik") or base.get("cik")}
        out[p["id"]] = p
    return out


def public(p: dict) -> dict:
    """Was das Dashboard vom Profil zeigt."""
    return {k: p.get(k) for k in ("ticker", "firma_key", "name", "produktion", "absatz", "behoerden", "gremien", "partner", "personen", "quelle")}


def earnings_tickers(profiles: dict) -> list[str]:
    """Für diese Kürzel werden Quartalszahlen geholt: börsennotierte Firmen, ausführliche Profile und deren Partner."""
    own = [p["ticker"] for p in sorted(profiles.values(), key=lambda p: not p["detailliert"]) if p["ticker"]]
    partners = [x["ticker"] for p in profiles.values() for x in p["partner"] if p["ticker"] or p["detailliert"]]
    return list(dict.fromkeys(_clean_ticker(t) for t in own + partners if _clean_ticker(t)))


# ---------- Scoring ----------

DEFAULT = {"eigener_termin": 100, "direkt": 90, "behoerde": 60, "gremium_zuschlag": 15, "stichwort": 45,
           "sektor_behoerde": 25, "sektor_stichwort": 35, "partner": 40, "sektor_partner": 30, "makro_global": 50,
           "makro_land": 60, "land": 50, "land_zuschlag": 20}


def _rx(words: list[str], case: bool = False) -> re.Pattern | None:
    words = [w for w in words if w and len(w) >= 3]
    if not words:
        return None
    return re.compile(r"(?<![\w])(?:" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")(?![\w])",
                      0 if case else re.I)


def _country_factor(p: dict, land: str, full: float) -> tuple[float, str]:
    """Wie stark hängt die Firma an diesem Land? max(Fertigungsgewicht, Umsatzanteil / voll_ab). Mit Begründung."""
    if not land:
        return 0.0, ""
    lands = {land} | (EU if land == "EU" else set())
    best, why = 0.0, ""
    for x in p.get("produktion") or []:
        if x["land"] in lands or (x["land"] in EU and land == "EU"):
            f = max(0.0, min(1.0, float(x["gewicht"])))
            if f > best:
                best, why = f, f"Fertigung {x.get('beschreibung') or ''}, {LAND.get(x['land'], x['land'])}".replace(" ,", ",")
    for x in p.get("absatz") or []:
        if x["land"] in lands:
            f = max(0.0, min(1.0, float(x["anteil"]) / full))
            if f > best:
                pct = f"{float(x['anteil']) * 100:.1f}".replace(".", ",")
                best, why = f, f"Absatzmarkt {LAND.get(x['land'], x['land'])} ({pct} % Umsatz{', ' + x['stichtag'] if x.get('stichtag') else ''})"
    return best, why


def score(ev: dict, p: dict, cfg: dict) -> tuple[int, str]:
    """Score 0-100 und Begründung. Der stärkste Grund trägt, Zuschläge (Gremium, Land bei Politik) kommen dazu,
    dann Gewicht des Event-Typs und des Status (bestätigt > tentativ)."""
    rcfg = (cfg.get("kalender") or {}).get("relevanz") or {}
    w = {**DEFAULT, **(rcfg.get("gewichte") or {})}
    full = float(rcfg.get("voll_ab_anteil", 0.25))
    tag = p["ticker"] or p["name"]
    desc = ev.get("description", "")
    for part in ev.get("body", "").split(" – "):  # der Name des Ausschusses ("... Artificial Intelligence ...") sagt nichts über das Thema
        desc = desc.replace(part, " ") if part else desc
    text = " ".join([ev["title"], desc, " ".join(ev.get("actors") or [])])
    base: list[tuple[float, str]] = []   # Gründe, von denen der stärkste zählt
    bonus: list[tuple[float, str]] = []  # Zuschläge
    cat = ev["category"]

    # 1. direkte Nennung: Firma (Name, Aliase, Produkte) oder Personen (CEO, CFO, General Counsel)
    names = _rx(p["namen"], case=not p["detailliert"])  # automatische Profile: Großschreibung zählt ("Conduct" ≠ "conduct")
    ignore = {n.lower() for n in (cfg.get("kalender") or {}).get("namen_ignorieren") or []}
    m = names.search(text) if names else None
    if m and m.group(0).lower() not in ignore:
        base.append((w["direkt"], f"direkt genannt: {m.group(0)}"))
    for person in p.get("personen") or []:
        pr = _rx([person["name"]] + list(person.get("varianten") or []))
        if pr and pr.search(text):
            base.append((w["direkt"], f"{person.get('rolle', 'Person')} {person['name']} beteiligt"))
            break

    # 2. Behörden, Branchenbegriffe, Gremien (Gremium nur als Zuschlag: nicht jede Sitzung eines Ausschusses betrifft die Firma)
    if cat in ("policy", "hearing", "corporate"):
        body = ev.get("body", "")
        for b in p.get("behoerden") or []:
            if any(x.lower() in body.lower() for x in b["match"]):
                pts = w["sektor_behoerde"] if b.get("sektor") else w["behoerde"]
                base.append((pts, f"zuständige Behörde: {b['name']}{' (' + b['bereich'] + ')' if b.get('bereich') else ''}"
                                  f"{' – ' + b['grund'] if b.get('grund') else ''}"))
                break
        kw = p.get("stichwoerter") or []
        own_kw = _rx([x["wort"] for x in kw if not x.get("sektor")])
        sec_kw = _rx([x["wort"] for x in kw if x.get("sektor")])
        if own_kw and (m2 := own_kw.search(text)):
            base.append((w["stichwort"], f"Branchenbegriff: {m2.group(0)}"))
        elif sec_kw and (m3 := sec_kw.search(text)):
            sek = next((x.get("sektor") for x in kw if x["wort"].lower() == m3.group(0).lower()), "")
            base.append((w["sektor_stichwort"], f"Branchenbegriff: {m3.group(0)}{' (Sektor ' + sek + ')' if sek else ''}"))
        if base:
            for g in p.get("gremien") or []:
                if any(same_body_text(body, x) for x in g["match"]):
                    bonus.append((w["gremium_zuschlag"], f"Gremium {g['name']}{' – ' + g['grund'] if g.get('grund') else ''}"))
                    break

    # 3. Länder: Fertigung (Gewicht) und Absatzmärkte (Umsatzanteil)
    factor, why = _country_factor(p, ev.get("jurisdiction", ""), full)
    if cat == "macro":
        if ev.get("extra", {}).get("global") and p["boersennotiert"]:
            base.append((w["makro_global"], f"globaler Taktgeber ({ev.get('body') or 'Zentralbank'})"))
        if factor:
            base.append((w["makro_land"] * factor, why))
    elif cat == "policy" and factor:
        if base:
            bonus.append((w["land_zuschlag"] * factor, why))
        elif ev.get("importance", 2) >= 3:  # große Entscheidung im Land (Zölle, Wahl): auch ohne Stichwort relevant
            base.append((w["land"] * factor, why))

    # 4. Quartalszahlen: eigene oder von Partnern (Kunden, Zulieferer, Wettbewerber) mit niedrigerem Gewicht
    t = ev.get("extra", {}).get("ticker", "")
    if cat in ("earnings", "corporate") and t and t == p["ticker"]:
        base.append((w["eigener_termin"], "eigene Quartalszahlen" if cat == "earnings" else "eigener Termin"))
    elif cat == "earnings":
        for x in p.get("partner") or []:
            if t and x["ticker"].upper() == t:
                base.append((w["sektor_partner"] if x.get("sektor") else w["partner"],
                             f"{x.get('rolle', 'Partner')}: {x.get('name') or t} ({t})"))
                break

    if not base:
        return 0, ""
    typ = float((rcfg.get("typ") or {}).get(cat, 1.0))
    sub = float((rcfg.get("untertyp") or {}).get(ev.get("subtype", ""), 1.0))
    st = float((rcfg.get("status") or {}).get(ev["status"], 1.0))
    total = int(round(min(100.0, (max(x for x, _ in base) + sum(x for x, _ in bonus)) * typ * sub * st)))
    reasons = " · ".join(dict.fromkeys(r for _x, r in sorted(base, key=lambda xr: -xr[0]) + bonus if r))
    return total, f"{tag} – {reasons}"


def same_body_text(body: str, name: str) -> bool:
    from .kalender import same_body
    return same_body(body, name)


def score_all(events: list[dict], profiles: dict, cfg: dict) -> None:
    """Hängt an jedes Event die betroffenen Firmen (Score ≥ min_score), stärkste zuerst. Feste Zuordnungen der Quelle
    (eigene Quartalszahlen, manuell eingetragene Firmen) bleiben erhalten."""
    rcfg = (cfg.get("kalender") or {}).get("relevanz") or {}
    min_score, limit = int(rcfg.get("min_score", 30)), int(rcfg.get("max_betroffene", 30))
    by_ticker = {p["ticker"]: p for p in profiles.values() if p["ticker"]}
    for ev in events:
        fixed = {}
        for a in ev.get("affected") or []:
            if not a.get("berechnet"):  # von der Quelle fest zugeordnet (z. B. manuell)
                p = by_ticker.get(a.get("ticker", "")) or profiles.get(a.get("firma_key", ""))
                fixed[(p or {}).get("id") or a.get("ticker") or a.get("firma_key")] = {
                    **a, "ticker": a.get("ticker") or (p or {}).get("ticker", ""),
                    "firma_key": a.get("firma_key") or (p or {}).get("firma_key", ""), "name": a.get("name") or (p or {}).get("name", "")}
        out = dict(fixed)
        for pid, p in profiles.items():
            s, why = score(ev, p, cfg)
            if s >= min_score and (pid not in out or s > out[pid]["score"]):
                out[pid] = {"ticker": p["ticker"], "firma_key": p["firma_key"], "name": p["name"], "score": s,
                            "relevance_reason": why, "berechnet": True,
                            **({"zusatz": out[pid]["relevance_reason"]} if pid in out else {})}
            elif pid in out and s and why and not out[pid].get("berechnet"):
                out[pid].setdefault("zusatz", why)
        ev["affected"] = sorted(out.values(), key=lambda a: -a["score"])[:limit]
