"""Wichtige Ereignisse der beobachteten Firmen (IPO-Antrag, Börsengang, großer Insiderkauf, Volumen-Ausreißer), ohne KI.

Sie stehen im Dashboard unter „Heute im Überblick“ und einmal am Tag in einer Mail, die GitHub über ein Issue verschickt
(Schritt „Tagesüberblick verschicken“ in .github/workflows/monitor.yml)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .kalender import day_of

BEHALTEN_TAGE = 30


def update(store, cfg: dict, now: datetime) -> dict:
    """Ergänzt store.meldungen["liste"] um neue Ereignisse. Der erste Lauf merkt sich nur den Stand."""
    mcfg = cfg.get("meldungen") or {}
    data, firms = store.meldungen, (store.companies or {}).get("firmen") or {}
    rows, stand = data.setdefault("liste", []), data.get("stand")
    known = {r["id"] for r in rows}
    added = 0

    def add(mid, art, key, text, url=""):
        nonlocal added
        if mid not in known:
            known.add(mid)
            added += 1
            rows.append({"id": mid, "zeit": now.isoformat(timespec="seconds"), "art": art, "firma_key": key,
                         "firma": (firms.get(key) or {}).get("name") or key, "text": text, "url": url})

    for key, f in firms.items():
        if stand is None:
            break
        ticker = f" ({f['boersenkuerzel']})" if f.get("boersenkuerzel") else ""
        if f.get("boersennotiert"):
            if stand.get(key, "Börse") != "Börse":
                add(f"boerse|{key}", "boerse", key, f"wird jetzt als börsennotiert geführt{ticker}")
        elif f.get("status") == "IPO-Antrag" and stand.get(key) != "IPO-Antrag":
            add(f"antrag|{key}", "antrag", key, "hat einen Börsengang beantragt")
    data["stand"] = {k: "Börse" if f.get("boersennotiert") else f.get("status", "") for k, f in firms.items()}

    week = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    for key, v in (store.events or {}).items():
        for e in v.get("ereignisse") or []:
            usd = (e.get("details") or {}).get("kauf_usd") or 0
            if key in firms and e.get("signal") == "kauf" and e.get("datum", "") >= week and usd >= mcfg.get("insider_usd", 1_000_000):
                add(f"insider|{e.get('acc')}", "insider", key, e.get("titel", ""), e.get("url", ""))

    recent = (now - timedelta(days=3)).strftime("%Y-%m-%d")
    pause = (now - timedelta(days=5)).isoformat()
    for q in (store.quotes or {}).values():
        key = q.get("firma_key")
        hits = [s for s in (q.get("volumen") or {}).get("ausreisser_90t") or []
                if s.get("datum", "") >= recent and s.get("faktor", 0) >= mcfg.get("volumen_faktor", 5)]
        # Hält der Rummel an, zählt er als ein Ereignis
        if key in firms and hits and not any(r["art"] == "volumen" and r["firma_key"] == key and r["zeit"] >= pause for r in rows):
            s = hits[-1]
            add(f"volumen|{key}|{s['datum']}", "volumen", key,
                f"Handelsvolumen am {s['datum'][8:]}.{s['datum'][5:7]}. {s['faktor']:.0f}-mal so hoch wie üblich, "
                + f"Kurs {s.get('veraenderung') or 0:+.1f} %".replace(".", ","))

    cutoff = (now - timedelta(days=BEHALTEN_TAGE)).isoformat()
    data["liste"] = [r for r in rows if r["zeit"] >= cutoff]
    return {"ok": True, "neu": added}


def _md(text) -> str:
    """Fremder Text im Issue: keine Links, Erwähnungen (@name) oder Formatierung."""
    return re.sub(r"[\[\]<>@#*_`|\\]", "", re.sub(r"\s+", " ", str(text or ""))).strip()[:200]


def digest(store, cfg: dict, now: datetime) -> str:
    """Text der Tagesmail, wenn sie fällig ist, sonst "". Vermerkt den Versand in store.meldungen["mail_am"]."""
    from .build_site import firmen_kennzahlen  # hier, weil build_site selbst main lädt

    mcfg = cfg.get("meldungen") or {}
    last = store.meldungen.get("mail_am", "")
    if not mcfg.get("mail") or now.hour < mcfg.get("ab_stunde_utc", 5) or last[:10] == now.strftime("%Y-%m-%d"):
        return ""
    since = last or (now - timedelta(days=1)).isoformat()
    firms = (store.companies or {}).get("firmen") or {}
    parts = []

    news = [r for r in store.meldungen.get("liste") or [] if r["zeit"] > since]
    if news:
        parts.append("### Wichtig\n" + "\n".join(f"- **{_md(r['firma'])}**: {_md(r['text'])}" 
                                              for r in sorted(news, key=lambda r: r["art"] == "volumen")[:15]))

    fresh = [f for f in firmen_kennzahlen(store.assessments, store.analyses, firms)
             if f["erste_bewertung"] > since and f["chancen_wert"] >= mcfg.get("min_chance", 60)]
    if fresh:
        parts.append("### Neu im Radar\n" + "\n".join(
            f"- **{_md((firms.get(f['key']) or {}).get('name') or f['key'])}**: Chancen-Wert {f['chancen_wert']}"
            f"{', ' + f['phase'] if f['phase'] else ''}" for f in fresh[:8]))

    days = {day_of(now.strftime("%Y-%m-%dT%H:%M:%SZ")): "heute",
            day_of((now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")): "morgen"}
    events = [e for e in store.kalender.get("events") or [] if day_of(e["start"]) in days and e.get("affected")
              and e.get("importance", 0) >= 2 and e.get("status") not in ("cancelled", "done")]
    if events:
        parts.append("### Termine\n" + "\n".join(
            f"- {days[day_of(e['start'])]}: {_md(e['title'])}{' (vorläufig)' if e['status'] == 'tentative' else ''}"
            for e in sorted(events, key=lambda e: (day_of(e["start"]), -e["importance"], e["start"]))[:12]))

    if not parts:
        return ""
    store.meldungen["mail_am"] = now.isoformat(timespec="seconds")
    return "\n\n".join([*parts, f"[Zum Dashboard]({mcfg.get('dashboard', '')}) · Automatisch erstellt, keine Anlageberatung."]) + "\n"
