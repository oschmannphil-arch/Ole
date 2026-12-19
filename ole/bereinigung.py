"""Firmenliste bereinigen: Firmen unter einer Score-Grenze entfernen, ohne dass eine Kategorie leer wird.

Regeln (in dieser Reihenfolge):
  1. Jede Kategorie, die es vorher gibt, behält mindestens eine Firma.
  2. Hat eine Kategorie keine Firma mit Wert ≥ Grenze, bleibt die mit dem höchsten Wert (bei Gleichstand die zuerst gelistete).
  3. Alle anderen Firmen unter der Grenze werden entfernt.
  4. Eine Firma in mehreren Kategorien zählt für jede; wird sie für eine behalten, bleibt sie.
  5. Firmen ohne oder mit ungültigem Wert werden nie entfernt, nur gemeldet.
Kategorien = was das Terminal als Chip zeigt und filtert: Sektoren, Ereignis, Phase.

  python -m ole.bereinigung                       Probelauf (ändert nichts)
  python -m ole.bereinigung --feld chancen_wert   Probelauf mit dem Chancen-Wert statt dem Score
  python -m ole.bereinigung --ausfuehren          entfernt die Firmen aus data/ (nur nach Bestätigung)
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def valid(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isnan(value)


def plan(companies: list[dict], threshold: float = 30, field: str = "score") -> dict:
    """companies: [{key, name, <field>, categories: [...]}] in Listen-Reihenfolge. Ändert nichts, liefert den Plan."""
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for c in companies:
        for cat in dict.fromkeys(c.get("categories") or []):
            by_cat[cat].append(c)
    invalid = [c for c in companies if not valid(c.get(field))]
    keep_for: dict[str, list[str]] = defaultdict(list)  # key -> Kategorien, für die eine Firma unter der Grenze bleibt
    for cat, members in by_cat.items():
        scored = [c for c in members if valid(c.get(field))]
        if not scored or any(c[field] >= threshold for c in scored) or any(not valid(c.get(field)) for c in members):
            continue  # Kategorie bleibt ohnehin besetzt
        best = max(scored, key=lambda c: c[field])  # max() nimmt bei Gleichstand das zuerst gelistete
        keep_for[best["key"]].append(cat)
    remove = [c for c in companies if valid(c.get(field)) and c[field] < threshold and c["key"] not in keep_for]
    gone = {c["key"] for c in remove}
    before = {cat: len(m) for cat, m in by_cat.items()}
    after = {cat: sum(1 for c in m if c["key"] not in gone) for cat, m in by_cat.items()}
    assert all(after[cat] >= 1 for cat in before), "Regel 1 verletzt"
    return {"remove": remove, "exceptions": [{**c, "kategorien_grund": keep_for[c["key"]]} for c in companies if c["key"] in keep_for],
            "invalid": invalid, "before": before, "after": after, "field": field, "threshold": threshold}


def companies_from_data(data_dir: Path = ROOT / "data") -> list[dict]:
    """Firmen so, wie das Terminal sie zeigt: neueste Bewertung je Firma, Sektoren aller Bewertungen,
    Reihenfolge wie die Standardsortierung (Chancen-Wert absteigend)."""
    from .build_site import firmen_kennzahlen

    assessments = json.loads((data_dir / "assessments.json").read_text(encoding="utf-8"))
    analyses = json.loads((data_dir / "analyses.json").read_text(encoding="utf-8")) if (data_dir / "analyses.json").exists() else {}
    rows: dict[str, list[dict]] = defaultdict(list)
    for a in assessments:
        if a.get("ereignis") != "Politik-Signal":
            rows[a.get("firma_key") or a.get("firma", "")].append(a)
    out = []
    for m in firmen_kennzahlen(assessments, analyses):
        hist = sorted(rows[m["key"]], key=lambda a: a.get("bewertet_am", ""))
        latest = hist[-1]
        an = analyses.get(m["key"]) or {}
        event = an.get("aktueller_stand") if an.get("analysiert_am", "") >= latest.get("bewertet_am", "") and an.get("aktueller_stand") \
            else latest.get("ereignis")
        sectors = list(dict.fromkeys(s for a in hist for s in a.get("sektoren") or []))
        out.append({"key": m["key"], "name": latest.get("firma", m["key"]), "score": latest.get("score"),
                    "chancen_wert": m["chancen_wert"],
                    "categories": [f"Sektor: {s}" for s in sectors] + [f"Ereignis: {event}", f"Phase: {m['phase']}"]})
    return out


def apply(result: dict, data_dir: Path = ROOT / "data") -> dict:
    """Entfernt die Firmen aus allen Dateien in data/, die Firmen enthalten. Gibt zurück, was wo entfernt wurde."""
    gone = {c["key"] for c in result["remove"]}
    names = {c["name"] for c in result["remove"]}
    removed = {}

    def load(name):
        p = data_dir / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def save(name, data):
        (data_dir / name).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    a = load("assessments.json")
    if a is not None:
        keep = [x for x in a if (x.get("firma_key") or x.get("firma", "")) not in gone]
        removed["assessments.json"] = len(a) - len(keep)
        save("assessments.json", keep)
    for name in ("analyses.json", "ereignisse.json"):
        d = load(name)
        if d is not None:
            removed[name] = sum(1 for k in d if k in gone)
            save(name, {k: v for k, v in d.items() if k not in gone})
    reg = load("firmen.json")
    if reg is not None:
        firms = reg.get("firmen") or {}
        removed["firmen.json"] = sum(1 for k in firms if k in gone)
        reg["firmen"] = {k: v for k, v in firms.items() if k not in gone}
        # Umleitungen alter Namen auf entfernte Firmen weg (sonst zeigt die Watchlist ins Leere)
        reg["zuordnung"] = {k: v for k, v in (reg.get("zuordnung") or {}).items() if v not in gone and k not in gone}
        save("firmen.json", reg)
    q = load("kurse.json")
    if q is not None:
        removed["kurse.json"] = sum(1 for v in q.values() if v.get("firma_key") in gone)
        (data_dir / "kurse.json").write_text("{\n" + ",\n".join(
            json.dumps(t, ensure_ascii=False) + ":" + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            for t, v in q.items() if v.get("firma_key") not in gone) + "\n}", encoding="utf-8")
    t = load("termine.json")
    if t is not None:
        n = len(t.get("eintraege") or [])
        t["eintraege"] = [e for e in t.get("eintraege") or [] if e.get("firma_key") not in gone]
        removed["termine.json"] = n - len(t["eintraege"])
        save("termine.json", t)
    k = load("kalender.json")
    if k is not None:  # Firma aus den Betroffenen streichen; eigene Termine der Firma (Börsengang, Lock-up) ganz entfernen
        n_aff, events = 0, []
        for e in k.get("events") or []:
            aff = [x for x in e.get("affected") or [] if x.get("firma_key") not in gone]
            n_aff += len(e.get("affected") or []) - len(aff)
            if e.get("source") == "termine" and e.get("affected") and not aff:
                continue
            events.append(dict(e, affected=aff))
        removed["kalender.json"] = n_aff
        k["events"] = events
        save("kalender.json", k)
    p = load("pending.json")
    if isinstance(p, list):  # noch nicht bewertete Meldungen enthalten keine firma_key: nichts zu tun
        pass
    removed["namen"] = sorted(names)
    return removed


def report(r: dict) -> str:
    lines = [f"Probelauf: Grenze {r['threshold']} auf '{r['field']}'",
             f"Entfernt: {len(r['remove'])} · als Ausnahme behalten: {len(r['exceptions'])} · ohne/ungültiger Wert: {len(r['invalid'])}", ""]
    lines.append("ENTFERNT:")
    lines += [f"  {c['name']:<36} {r['field']} {c[r['field']]:>3}  {', '.join(c['categories'])}" for c in r["remove"]] or ["  (keine)"]
    lines.append("TROTZ WERT < GRENZE BEHALTEN:")
    lines += [f"  {c['name']:<36} {r['field']} {c[r['field']]:>3}  letzte Firma für: {', '.join(c['kategorien_grund'])}"
              for c in r["exceptions"]] or ["  (keine)"]
    lines.append("OHNE ODER MIT UNGÜLTIGEM WERT (nicht gelöscht):")
    lines += [f"  {c['name']} ({c.get(r['field'])!r})" for c in r["invalid"]] or ["  (keine)"]
    lines.append("ABDECKUNG JE KATEGORIE (vorher -> nachher):")
    lines += [f"  {cat:<42} {r['before'][cat]:>3} -> {r['after'][cat]:>3}" for cat in sorted(r["before"])]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Firmenliste bereinigen (Standard: Probelauf ohne Änderungen)")
    ap.add_argument("--schwelle", type=float)
    ap.add_argument("--feld", choices=["score", "chancen_wert"])
    ap.add_argument("--ausfuehren", action="store_true", help="wirklich aus data/ entfernen")
    a = ap.parse_args(argv)
    from .main import load_config
    bcfg = load_config().get("bereinigung") or {}
    r = plan(companies_from_data(), a.schwelle if a.schwelle is not None else bcfg.get("schwelle", 30), a.feld or bcfg.get("feld", "score"))
    print(report(r))
    if a.ausfuehren:
        print("\nENTFERNT AUS DATEIEN:", json.dumps(apply(r), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
