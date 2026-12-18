"""Ereigniskalender (data/kalender.json): ein einheitliches Event-Modell für alle Quellen, ohne KI-Anfragen.

Ein Event:
  id, dedupe_key (Quelle | Gremium | Datum | normalisierter Titel), category (earnings|macro|hearing|policy|corporate),
  subtype, title, description, start/end (UTC: "YYYY-MM-DDTHH:MM:SSZ", ganztägig: "YYYY-MM-DD"), all_day, time_known,
  status (tentative|confirmed|postponed|cancelled|done), jurisdiction (ISO-Land oder "EU"), body, actors,
  affected [{ticker, firma_key, name, score, relevance_reason}], importance (1-3), source, source_url, sources,
  retrieved_at, last_changed, aenderungen, outcome, notes, extra (Konsens, Ist-Werte ...), vorschlag (unbestätigt aus News)

Gespeichert werden Events, nicht Rohdaten: Jede Quelle wird höchstens alle N Stunden abgefragt (Standard: einmal am Tag),
neue Termine kommen dazu, Änderungen (verschoben, abgesagt, neue Uhrzeit) werden je Event protokolliert.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
BERLIN = ZoneInfo("Europe/Berlin")
CATEGORIES = ("earnings", "macro", "hearing", "policy", "corporate")
STATUS = ("tentative", "confirmed", "postponed", "cancelled", "done")
TRACKED = ("start", "end", "all_day", "time_known", "status", "title", "body")  # Änderungen dieser Felder werden protokolliert
FILL = ("description", "actors", "source_url", "jurisdiction", "outcome", "end")    # aus niedriger priorisierten Quellen ergänzen
MAX_LOG = 20


# ---------- Zeit ----------

def to_utc(day: str, clock: str | None = None, tz: str = "America/New_York") -> str:
    """Ortszeit (Datum + Uhrzeit in tz) -> "YYYY-MM-DDTHH:MM:SSZ". Ohne Uhrzeit: ganztägig "YYYY-MM-DD".
    Sommerzeit rechnet zoneinfo (z. B. 10:00 in Washington = 15:00 UTC im Winter, 14:00 UTC im Sommer)."""
    day = str(day)[:10]
    date.fromisoformat(day)
    if not clock:
        return day
    hh, mm = (int(x) for x in str(clock).split(":")[:2])
    local = datetime.fromisoformat(day).replace(hour=hh, minute=mm, tzinfo=ZoneInfo(tz))
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_start(value) -> tuple[str, bool]:
    """Beliebiger Zeitpunkt -> (UTC-Text, ganztägig?)."""
    if isinstance(value, datetime):
        value = value.isoformat()
    text = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        date.fromisoformat(text)
        return text, True
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), False


def day_of(start: str) -> str:
    """Kalendertag in Berlin (danach wird gruppiert und entdoppelt)."""
    if len(start) == 10:
        return start
    return datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(BERLIN).strftime("%Y-%m-%d")


def moment(start: str) -> datetime:
    if len(start) == 10:
        return datetime.fromisoformat(start).replace(tzinfo=BERLIN)
    return datetime.fromisoformat(start.replace("Z", "+00:00"))


# ---------- Event ----------

_STOP = {"the", "of", "on", "and", "a", "an", "to", "for", "in", "at", "with", "der", "die", "das", "und", "vor", "zu"}


def norm(text: str) -> str:
    return " ".join(w for w in re.findall(r"[a-z0-9äöüß]+", str(text or "").lower()) if w not in _STOP)


def _words(text: str) -> set[str]:
    return set(norm(text).split())


def similarity(a: str, b: str) -> float:
    wa, wb = _words(a), _words(b)
    return len(wa & wb) / len(wa | wb) if wa and wb else 0.0


_BODY_STOP = {"committee", "subcommittee", "select", "permanent", "house", "senate", "us", "u", "s", "united", "states",
              "special", "full", "joint", "representatives", "ausschuss"}


def same_body(a: str, b: str) -> bool:
    """Gleiches Gremium? Kammer muss passen, dazu mindestens ein gemeinsames Sachwort ("Senate Banking Committee" =
    "Senate Banking, Housing, and Urban Affairs")."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    for chamber in ("house", "senate"):
        if (chamber in na.split()) != (chamber in nb.split()):
            return False
    return bool((set(na.split()) - _BODY_STOP) & (set(nb.split()) - _BODY_STOP))


def make_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def event(source: str, title: str, start, *, category: str, subtype: str = "", body: str = "", jurisdiction: str = "",
          end="", status: str = "confirmed", time_known: bool | None = None, description: str = "", actors=None,
          affected=None, importance: int = 2, source_url: str = "", outcome: str = "", notes: str = "", extra=None,
          key: str = "", serie: str = "", fenster_tage: int = 0, vorschlag: bool = False) -> dict:
    """Baut ein Event im einheitlichen Format. key: stabiler Schlüssel der Quelle (z. B. Sitzungs-ID); serie + fenster_tage:
    dasselbe Ereignis trotz neuem Datum wiedererkennen (Quartalszahlen eines Tickers, die sich verschieben)."""
    if category not in CATEGORIES:
        raise ValueError(f"unbekannte Kategorie: {category}")
    if status not in STATUS:
        raise ValueError(f"unbekannter Status: {status}")
    start_s, all_day = parse_start(start)
    end_s = parse_start(end)[0] if end else ""
    day = day_of(start_s)
    dedupe = f"{source}|{norm(body)}|{day}|{norm(title)}"
    return {
        "id": make_id(key or dedupe), "dedupe_key": dedupe, "key": key, "serie": serie, "fenster_tage": fenster_tage,
        "category": category, "subtype": subtype, "title": str(title).strip()[:300], "description": str(description or "").strip()[:2000],
        "start": start_s, "end": end_s, "all_day": all_day, "time_known": (not all_day) if time_known is None else bool(time_known),
        "status": status, "jurisdiction": jurisdiction, "body": body, "actors": list(actors or []),
        "affected": list(affected or []), "importance": max(1, min(3, int(importance or 2))),
        "source": source, "source_url": source_url, "sources": [{"source": source, "url": source_url}] if source_url else [{"source": source, "url": ""}],
        "outcome": outcome, "notes": notes, "extra": dict(extra or {}), "vorschlag": vorschlag,
    }


# ---------- Zusammenführen ----------

def _match(events: dict, ev: dict) -> dict | None:
    """Gleiches Ereignis schon bekannt? 1. gleicher Quellen-Schlüssel, 2. gleiche Serie im Zeitfenster (Quartalszahlen),
    3. quellenübergreifend: gleicher Tag, gleiches Gremium und gleiche Uhrzeit oder ähnlicher Titel."""
    for old in events.values():
        if old["id"] == ev["id"] or old["dedupe_key"] == ev["dedupe_key"] or (ev.get("key") and ev["key"] in old.get("keys", ())):
            return old
    if ev.get("serie"):
        for old in events.values():
            if old.get("serie") == ev["serie"] and old["status"] != "done" and \
                    abs((moment(old["start"]) - moment(ev["start"])).days) <= ev.get("fenster_tage", 0):
                return old
    day = day_of(ev["start"])
    for old in events.values():
        if old["category"] != ev["category"] or day_of(old["start"]) != day or old["source"] == ev["source"]:
            continue
        if not same_body(old["body"], ev["body"]):
            continue
        same_time = old["time_known"] and ev["time_known"] and old["start"] == ev["start"]
        if same_time or similarity(old["title"], ev["title"]) >= 0.5:
            return old
    return None


def _log(old: dict, field: str, before, after, source: str, now: str, log: list) -> None:
    entry = {"zeit": now, "feld": field, "alt": before, "neu": after, "quelle": source}
    old.setdefault("aenderungen", []).append(entry)
    old["aenderungen"] = old["aenderungen"][-MAX_LOG:]
    log.append({"id": old["id"], "titel": old["title"][:120], **entry})


def merge(events: dict, incoming: list[dict], prio: dict, now: datetime, log: list) -> int:
    """Neue Events aufnehmen, bekannte aktualisieren. Bei Widersprüchen gewinnt die Quelle mit höherer Priorität
    (kleinere Zahl in config: kalender.prioritaet); die niedrigere wird als Konflikt notiert. Gibt Anzahl neuer Events zurück."""
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rank = lambda s: prio.get(s, 50)  # noqa: E731
    added = 0
    for ev in incoming:
        old = _match(events, ev)
        if old is None:
            ev = dict(ev, retrieved_at=stamp, last_changed=stamp, aenderungen=[], keys=[ev["key"]] if ev.get("key") else [])
            events[ev["id"]] = ev
            added += 1
            continue
        old["retrieved_at"] = stamp
        if ev.get("key") and ev["key"] not in old.setdefault("keys", []):
            old["keys"].append(ev["key"])  # Schlüssel aller zusammengeführten Quellen: nächster Lauf findet das Event wieder
        if ev.get("manuell_id"):
            old["manuell_id"] = ev["manuell_id"]
        known = {(s["source"], s["url"]) for s in old.get("sources", [])}
        old["sources"] = old.get("sources", []) + [s for s in ev["sources"] if (s["source"], s["url"]) not in known]
        if rank(ev["source"]) <= rank(old["source"]):
            takeover = ev["source"] != old["source"]
            for f in TRACKED:
                if ev[f] != old[f] and not (f == "status" and old[f] == "done"):
                    if not (takeover and f in ("title", "body")):  # andere Quelle benennt nur um: keine Änderung am Termin
                        _log(old, f, old[f], ev[f], ev["source"], stamp, log)
                        old["last_changed"] = stamp
                    old[f] = ev[f]
            for f in FILL + ("notes",):
                if ev.get(f):
                    old[f] = ev[f]
            if rank(ev["source"]) < rank(old["source"]):
                old["source"] = ev["source"]
            for f in ("category", "subtype", "importance", "vorschlag", "serie", "fenster_tage"):
                old[f] = ev[f]
            if ev.get("affected"):
                old["affected"] = ev["affected"]
        else:
            for f in ("start", "status"):
                if ev[f] != old[f] and old[f] != "done":
                    note = f"Konflikt: {ev['source']} meldet {f}={ev[f]}"
                    if note not in old.get("notes", ""):
                        old["notes"] = (old.get("notes", "") + " · " if old.get("notes") else "") + note
        for f in FILL:
            if ev.get(f) and not old.get(f):
                old[f] = ev[f]
        old["extra"] = {**old.get("extra", {}), **{k: v for k, v in ev.get("extra", {}).items() if v not in (None, "")}}
        if not old.get("affected") and ev.get("affected"):
            old["affected"] = ev["affected"]
    return added


def housekeeping(events: dict, now: datetime, keep_days: int) -> None:
    """Vergangene bestätigte Termine auf "done", sehr alte entfernen (manuelle bleiben)."""
    cutoff = now - timedelta(days=keep_days)
    for k in list(events):
        ev = events[k]
        last = ev["end"] or ev["start"]
        end = moment(last) + (timedelta(days=1) if len(last) == 10 else timedelta(hours=2))
        if end < now and ev["status"] == "confirmed":
            ev["status"] = "done"
        if moment(ev["start"]) < cutoff and ev["source"] != "manuell":
            del events[k]


# ---------- Manuelle Einträge (kalender/manuell.yaml) ----------

MANUELL = ROOT / "kalender" / "manuell.yaml"


def load_manual(path: Path = MANUELL) -> dict:
    if not Path(path).exists():
        return {"termine": [], "vorschlaege": {}, "ausgeblendet": []}
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return {"termine": data.get("termine") or [], "vorschlaege": data.get("vorschlaege") or {},
            "ausgeblendet": data.get("ausgeblendet") or []}


def manual_event(t: dict) -> dict:
    """Ein Eintrag aus manuell.yaml -> Event. Wirft bei ungültigem Datum, Uhrzeit, Kategorie oder Status."""
    tz = t.get("zeitzone") or "America/New_York"
    start = to_utc(str(t["datum"]), t.get("uhrzeit"), tz)
    end = to_utc(str(t.get("ende_datum") or t["datum"]), t.get("ende_uhrzeit"), tz) if t.get("ende_uhrzeit") or t.get("ende_datum") else ""
    affected = [{"ticker": a.get("ticker", ""), "firma_key": a.get("firma_key", ""), "name": a.get("name", ""),
                 "score": int(a.get("score", 100)), "relevance_reason": a.get("grund", "manuell zugeordnet")}
                for a in t.get("betroffen") or []]
    quellen = t.get("quellen") or []
    ev = event("manuell", t["titel"], start, end=end, category=t.get("kategorie", "corporate"), subtype=t.get("art", ""),
               body=t.get("gremium", ""), jurisdiction=t.get("land", ""), status=t.get("status", "confirmed"),
               description=t.get("beschreibung", ""), actors=t.get("akteure"), affected=affected,
               importance=t.get("wichtigkeit", 2), source_url=(quellen[0] if quellen else ""), outcome=t.get("ergebnis", ""),
               notes=t.get("notiz", ""), key=f"manuell|{t['id']}")
    ev["sources"] = [{"source": "manuell", "url": u} for u in quellen] or ev["sources"]
    ev["manuell_id"] = t["id"]
    return ev


def manual_events(data: dict, errors: list | None = None) -> list[dict]:
    """Alle Einträge aus manuell.yaml. Ein kaputter Eintrag wird übersprungen (Fehler in errors), damit ein Tippfehler
    nicht den ganzen Kalender anhält."""
    out = []
    for t in data.get("termine") or []:
        try:
            out.append(manual_event(t))
        except Exception as exc:  # noqa: BLE001
            if errors is None:
                raise
            errors.append(f"{t.get('id', '?')}: {str(exc)[:120]}")
    return out


# ---------- ein Lauf ----------

def clean_error(exc) -> str:
    """Fehlertext ohne API-Keys und E-Mail-Adressen: er landet in data/ und damit im öffentlichen Repo."""
    text = re.sub(r"(api_key=)[^&\s'\"]+", r"\1***", str(exc))
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "***@***", text)


def _due(state: dict, hours: float, now: datetime) -> bool:
    if state.get("ok") is False and not state.get("inaktiv"):
        return True  # zuletzt fehlgeschlagen: im nächsten Lauf erneut versuchen
    last = state.get("abgerufen_am")
    return not last or now - datetime.fromisoformat(last) >= timedelta(hours=hours) - timedelta(minutes=5)


def update(store, cfg: dict, now: datetime, fetchers: dict | None = None, manual: dict | None = None,
           env=os.environ, profiles: dict | None = None) -> dict:
    """Ruft fällige Quellen ab (Standard einmal am Tag), führt zusammen, bewertet die Relevanz je Firma.
    Wirft nie: Fehler einer Quelle stehen in kalender.quellen und im Ergebnis."""
    from . import kalender_quellen, profile

    kcfg = cfg.get("kalender") or {}
    if not kcfg.get("enabled", True):
        return {"ok": True, "fehler": "aus", "eintraege": 0}
    data = dict(getattr(store, "kalender", None) or {})
    events: dict = {e["id"]: e for e in data.get("events") or []}
    states: dict = dict(data.get("quellen") or {})
    log: list = list(data.get("log") or [])
    prio = kcfg.get("prioritaet") or {}
    manual = manual if manual is not None else load_manual()
    profiles = profiles if profiles is not None else profile.build_profiles(store, cfg)
    fetchers = fetchers if fetchers is not None else kalender_quellen.default_fetchers(cfg, env, store, data)
    errors, added = [], 0

    for name, (hours, fetch) in fetchers.items():
        st = dict(states.get(name) or {})
        if fetch is None:  # Quelle ohne Schlüssel: inaktiv, alles andere läuft weiter
            states[name] = {**st, "ok": False, "inaktiv": True, "fehler": st.get("fehler") or "kein API-Key"}
            continue
        if not _due(st, hours, now):
            continue
        try:
            found = fetch(now, events, profiles)
            added += merge(events, found, prio, now, log)
            states[name] = {"ok": True, "inaktiv": False, "fehler": "", "anzahl": len(found),
                            "abgerufen_am": now.isoformat(timespec="seconds")}
        except kalender_quellen.Inactive as exc:
            states[name] = {"ok": False, "inaktiv": True, "fehler": clean_error(exc)[:200], "anzahl": 0,
                            "abgerufen_am": now.isoformat(timespec="seconds")}
        except Exception as exc:  # noqa: BLE001 – eine kaputte Quelle stoppt nichts
            errors.append(f"{name}: {clean_error(exc)[:120]}")
            states[name] = {**st, "ok": False, "inaktiv": False, "fehler": clean_error(exc)[:200]}  # ohne Zeitstempel: nächster Lauf versucht es erneut

    # Manuelle Einträge jeden Lauf (sie haben Vorrang), gelöschte manuelle Einträge verschwinden wieder.
    bad: list = []
    own = manual_events(manual, bad)
    states["manuell"] = {"ok": not bad, "inaktiv": False, "fehler": "; ".join(bad)[:300], "anzahl": len(own),
                         "abgerufen_am": now.isoformat(timespec="seconds")}
    keep = {e["manuell_id"] for e in own} | {str(t.get("id")) for t in manual.get("termine") or []}  # kaputte Einträge nicht löschen
    for k in [k for k, e in events.items() if e.get("manuell_id") and e["manuell_id"] not in keep]:
        del events[k]
    added += merge(events, own, prio, now, log)

    # Vorschläge aus News: bestätigt -> confirmed, verworfen/ausgeblendet -> raus
    decisions = {str(k): str(v).lower() for k, v in (manual.get("vorschlaege") or {}).items()}
    hidden = {str(x) for x in manual.get("ausgeblendet") or []}
    for k in list(events):
        ev = events[k]
        d = decisions.get(k)
        if k in hidden or d == "verworfen":
            del events[k]
        elif d == "bestaetigt" and ev.get("vorschlag"):
            ev["vorschlag"] = False
            if ev["status"] == "tentative":
                _log(ev, "status", "tentative", "confirmed", "manuell", now.strftime("%Y-%m-%dT%H:%M:%SZ"), log)
                ev["status"] = "confirmed"

    housekeeping(events, now, int(kcfg.get("vergangene_tage", 120)))
    profile.score_all(list(events.values()), profiles, cfg)
    ordered = sorted(events.values(), key=lambda e: (e["start"], e["title"]))
    store.kalender = {**data, "aktualisiert": now.isoformat(timespec="seconds"), "events": ordered, "quellen": states,
                      "log": log[-200:], "profile": {t: profile.public(p) for t, p in profiles.items() if p.get("detailliert")}}
    return {"ok": not errors, "fehler": "; ".join(errors)[:300], "eintraege": len(ordered), "neu": added}
