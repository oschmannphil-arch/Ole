"""Termine von Hand pflegen (schreibt kalender/manuell.yaml; der nächste Lauf übernimmt sie ins Dashboard).

  python -m ole.kalender_cli liste [--ticker NVDA] [--tage 30]
  python -m ole.kalender_cli neu --titel "..." --datum 2027-01-14 [--uhrzeit 10:00] [--zeitzone America/New_York]
                                 --kategorie hearing [--art public_hearing] [--gremium "..."] [--land US]
                                 [--ticker NVDA --grund "..."] [--quelle URL] [--wichtigkeit 3]
  python -m ole.kalender_cli aendern <id> --feld wert ...      (gleiche Felder wie neu, z. B. --ergebnis "...")
  python -m ole.kalender_cli status <id> postponed|cancelled|confirmed|tentative
  python -m ole.kalender_cli loeschen <id>                     (manuell: entfernen, sonst ausblenden)
  python -m ole.kalender_cli bestaetigen|verwerfen <id>        (Vorschläge aus Nachrichten)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone

import yaml

from .kalender import CATEGORIES, MANUELL, ROOT, STATUS, load_manual, manual_event, moment

HEADER = (MANUELL.read_text(encoding="utf-8").split("termine:")[0] if MANUELL.exists() else "")
FIELDS = ["titel", "datum", "uhrzeit", "zeitzone", "ende_uhrzeit", "kategorie", "art", "gremium", "land", "beschreibung",
          "wichtigkeit", "ergebnis", "notiz", "status"]


def save(data: dict) -> None:
    MANUELL.parent.mkdir(exist_ok=True)
    MANUELL.write_text(HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=140), encoding="utf-8")


def check(ap, entry: dict) -> None:
    """Datum, Uhrzeit, Kategorie und Status vor dem Speichern prüfen (sonst bliebe der Eintrag bei jedem Lauf hängen)."""
    try:
        manual_event(entry)
    except Exception as exc:  # noqa: BLE001
        ap.error(f"ungültiger Termin: {exc} (Datum JJJJ-MM-TT, Uhrzeit HH:MM)")


def events() -> list[dict]:
    path = ROOT / "data" / "kalender.json"
    return json.loads(path.read_text(encoding="utf-8")).get("events", []) if path.exists() else []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ole.kalender_cli", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("befehl", choices=["liste", "neu", "aendern", "status", "loeschen", "bestaetigen", "verwerfen"])
    ap.add_argument("id", nargs="?")
    ap.add_argument("wert", nargs="?")
    for f in FIELDS:
        ap.add_argument(f"--{f}")
    ap.add_argument("--ticker")
    ap.add_argument("--grund", default="manuell zugeordnet")
    ap.add_argument("--quelle", action="append", default=[])
    ap.add_argument("--akteur", action="append", default=[])
    ap.add_argument("--tage", type=int, default=30)
    a = ap.parse_args(argv)
    data = load_manual(MANUELL)
    own = {t["id"]: t for t in data["termine"]}

    if a.befehl == "liste":
        now = datetime.now(timezone.utc)
        for e in events():
            if not (now - timedelta(days=1) <= moment(e["start"]) <= now + timedelta(days=a.tage)):
                continue
            hit = [x for x in e["affected"] if not a.ticker or x.get("ticker") == a.ticker.upper()]
            if a.ticker and not hit:
                continue
            when = e["start"] if e["all_day"] else moment(e["start"]).astimezone().strftime("%Y-%m-%d %H:%M")
            print(f"{when:16} {e['id']} [{e['category']}/{e['status']}] {e['title'][:90]}")
            for x in hit[:3]:
                print(f"{'':18}{x['score']:>3}  {x['relevance_reason'][:110]}")
        return 0

    if a.befehl == "neu":
        if not (a.titel and a.datum and a.kategorie in CATEGORIES):
            ap.error(f"neu braucht --titel, --datum und --kategorie ({', '.join(CATEGORIES)})")
        tid = re.sub(r"[^a-z0-9]+", "-", f"{a.datum} {a.titel}".lower()).strip("-")[:60]
        entry = {f: getattr(a, f) for f in FIELDS if getattr(a, f) is not None}
        entry = {"id": tid, **entry, "quellen": a.quelle, "akteure": a.akteur}
        if a.ticker:
            entry["betroffen"] = [{"ticker": a.ticker.upper(), "score": 100, "grund": f"{a.ticker.upper()} – {a.grund}"}]
        check(ap, entry)
        data["termine"].append(entry)
        save(data)
        print(f"angelegt: {tid}")
        return 0

    if not a.id:
        ap.error("ID fehlt (siehe: liste)")
    if a.befehl in ("bestaetigen", "verwerfen"):
        data["vorschlaege"][a.id] = "bestaetigt" if a.befehl == "bestaetigen" else "verworfen"
    elif a.befehl == "loeschen":
        if a.id in own:
            data["termine"] = [t for t in data["termine"] if t["id"] != a.id]
        else:
            data["ausgeblendet"] = sorted(set(data["ausgeblendet"]) | {a.id})
    elif a.befehl == "status":
        if a.wert not in STATUS:
            ap.error(f"Status: {', '.join(STATUS)}")
        if a.id not in own:
            ap.error("Status ändern geht nur für manuelle Termine; andere: als manuellen Termin anlegen oder ausblenden")
        own[a.id]["status"] = a.wert
        check(ap, own[a.id])
    elif a.befehl == "aendern":
        if a.id not in own:
            ap.error(f"kein manueller Termin mit ID {a.id}")
        own[a.id].update({f: getattr(a, f) for f in FIELDS if getattr(a, f) is not None})
        own[a.id]["quellen"] = own[a.id].get("quellen", []) + a.quelle
        check(ap, own[a.id])
    save(data)
    print(f"{a.befehl}: {a.id} (wirkt beim nächsten Lauf)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
