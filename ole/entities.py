"""Firmen-Auflösung: dieselbe Firma unter verschiedenen Namen ("Exa" / "Exa Labs", "Deepseek" / "DeepSeek AI")
bekommt EINEN Schlüssel. Rein deterministisch, ohne KI-Anfragen.

Zusammengeführt wird, wenn
  - die Namen nach Entfernen von Rechtsform und Allerweltswörtern (Labs, Solutions, Technologies ...) gleich sind,
  - sie sich nur durch Leerzeichen/Bindestriche unterscheiden ("deep seek" = "deepseek"),
  - dasselbe Börsenkürzel genannt wird,
  - ein Alias aus der Konfiguration oder aus der KI-Antwort ("aliase") passt.
Bewusst NICHT zusammengeführt: Namen, die nur mit demselben Wort beginnen ("Atom Computing" vs. "Atom Energy").
"""

from __future__ import annotations

import re

LEGAL = {"inc", "corp", "corporation", "ltd", "limited", "llc", "plc", "ag", "gmbh", "holding", "holdings", "co",
         "company", "sa", "nv", "se", "lp", "llp", "pbc", "bv", "ab", "oy", "srl", "spa", "pte", "the"}
GENERIC = {"labs", "lab", "solutions", "technologies", "technology", "tech", "group", "ai", "ventures", "incorporated"}


def tokens(name: str) -> list[str]:
    low = (name or "").lower().replace("&", " ")
    low = re.sub(r"[^\w\s\-]", " ", low)
    return [t for t in re.split(r"[\s\-_]+", low) if t]


def canonical_key(name: str) -> str:
    """Schlüssel für eine Firma: Kleinbuchstaben, ohne Rechtsform und Allerweltswörter. Bleibt nichts übrig
    (z. B. "AI Labs"), werden nur die Rechtsform-Wörter entfernt."""
    toks = [t for t in tokens(name) if t not in LEGAL]
    core = [t for t in toks if t not in GENERIC]
    return " ".join(core or toks)


def compact(key: str) -> str:
    return key.replace(" ", "")


class _Groups:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def resolve(assessments: list[dict], analyses: dict | None = None, config_aliases: dict | None = None,
            known: dict | None = None) -> dict[str, str]:
    """Ordnet jedem vorkommenden Firmenschlüssel den gemeinsamen Schlüssel zu.

    known: bisherige Zuordnung (aus data/firmen.json) – schon gewählte Schlüssel bleiben stabil, damit sich
    Merkliste und Analysen im Dashboard nicht plötzlich ändern."""
    groups = _Groups()
    members: dict[str, int] = {}  # Schlüssel -> Häufigkeit
    by_compact: dict[str, str] = {}
    by_ticker: dict[str, str] = {}

    def add(raw_key: str, name: str, ticker: str = "", aliases=()) -> None:
        key = canonical_key(name) or raw_key
        if not key:
            return
        members[key] = members.get(key, 0) + 1
        groups.find(key)
        if raw_key and raw_key != key:
            groups.union(key, raw_key)
            members.setdefault(raw_key, 0)
        full = "".join(t for t in tokens(name) if t not in LEGAL)  # "Open AI" = "OpenAI"
        for c in {compact(key), full}:
            if c in by_compact:
                groups.union(key, by_compact[c])
            by_compact.setdefault(c, key)
        if ticker:
            other = by_ticker.get(ticker)
            if other and (set(key.split()) <= set(other.split()) or set(other.split()) <= set(key.split())):
                groups.union(key, other)  # gleiches Kürzel UND ein Name steckt im anderen ("TSMC" / "TSMC Arizona")
            by_ticker.setdefault(ticker, key)
        for alias in aliases or ():
            ak = canonical_key(alias)
            if ak and ak != key:
                groups.union(key, ak)
                members.setdefault(ak, 0)
                by_compact.setdefault(compact(ak), ak)

    for row in assessments:
        if row.get("ereignis") == "Politik-Signal":
            continue
        add(row.get("firma_key", ""), row.get("firma", ""), (row.get("boersenkuerzel") or "").upper(),
            row.get("aliase") or ())
    for key, an in (analyses or {}).items():
        add(key, an.get("firma", "") or key, (an.get("boersenkuerzel") or "").upper())
    for key, aliases in (config_aliases or {}).items():
        ck = canonical_key(key)
        for alias in aliases:
            ak = canonical_key(alias)
            a, b = by_compact.get(compact(ck)), by_compact.get(compact(ak))
            if a and b:  # beide Namen kommen in den Daten vor
                groups.union(a, b)
    for old, new in (known or {}).items():  # bisherige Zuordnung stabil halten
        if old in members or new in members:
            groups.union(new, old)

    clusters: dict[str, list[str]] = {}
    for key in list(groups.parent):
        clusters.setdefault(groups.find(key), []).append(key)
    mapping: dict[str, str] = {}
    previous = set((known or {}).values())
    for keys in clusters.values():
        # Vorrang: bereits früher gewählter Schlüssel, sonst der häufigste, dann der ausführlichste
        best = sorted(keys, key=lambda k: (k not in previous, -members.get(k, 0), -len(compact(k)), k))[0]
        for k in keys:
            mapping[k] = best
    return mapping


def apply(store, config_aliases: dict | None = None, known: dict | None = None) -> dict[str, str]:
    """Schreibt die gemeinsamen Schlüssel in Bewertungen und Analysen. Gibt die Zuordnung zurück
    (nur die Einträge, bei denen Schlüssel und Ergebnis verschieden sind)."""
    mapping = resolve(store.assessments, store.analyses, config_aliases, known)
    for row in store.assessments:
        if row.get("ereignis") == "Politik-Signal":
            continue
        raw = row.get("firma_key") or ""
        key = mapping.get(canonical_key(row.get("firma", "")) or raw) or mapping.get(raw)
        if key:
            row["firma_key"] = key
    moved: dict[str, dict] = {}
    for old, an in store.analyses.items():
        new = mapping.get(old, old)
        if new not in moved or an.get("analysiert_am", "") > moved[new].get("analysiert_am", ""):
            moved[new] = an  # bei Doppelten die neuere Analyse behalten
    store.analyses = moved
    return {k: v for k, v in mapping.items() if k != v}


def rename(store, names: dict | None) -> None:
    """Töchter und Projekte unter dem Namen der Firma führen (config: firmen_umbenennen). Der alte Name bleibt als Alias."""
    names = {canonical_key(k): v for k, v in (names or {}).items()}
    for row in store.assessments:
        old = row.get("firma") or ""
        if canonical_key(old) in names and row.get("ereignis") != "Politik-Signal":
            row["firma"], row["aliase"] = names[canonical_key(old)], [*(row.get("aliase") or []), old]
    for an in store.analyses.values():
        an["firma"] = names.get(canonical_key(an.get("firma") or ""), an.get("firma"))


def display_name(rows: list[dict]) -> str:
    """Schönster Name einer Firma: der häufigste, bei Gleichstand der kürzeste (ohne Zusätze)."""
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["firma"]] = counts.get(r["firma"], 0) + 1
    return sorted(counts, key=lambda n: (-counts[n], len(n), n))[0]
