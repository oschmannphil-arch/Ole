"""Ein Lauf: Quellen abrufen → neue Meldungen → Gemini-Bewertung → speichern.

Aufruf:  python -m ole.main            (braucht GEMINI_API_KEY)
         python -m ole.main --dry-run  (nur Quellen abrufen, ohne Gemini)
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import agenda, entities, events, kalender, listing, meldungen, quotes, registry, trefferquote
from .analyze import GeminiAnalyzer, QuotaExhausted
from .quota import QuotaBook
from .research import run_research
from .sources import Item, SourceResult, dedupe_similar, fetch_all, fixed_firm_result, fixed_keys, prefilter, prioritize, protected_keys
from .store import Store, now_iso

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Lokal: Schlüssel aus .env (KEY=wert), ohne bereits gesetzte Umgebungsvariablen zu überschreiben."""
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def load_config(path: str | Path = ROOT / "config.yaml") -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def choose_provider(cfg: dict, env=os.environ) -> str:
    provider = (env.get("LLM_PROVIDER") or cfg["llm"].get("provider") or "auto").strip().lower()
    if provider == "auto":
        provider = "claude" if env.get("ANTHROPIC_API_KEY") else "gemini"
    return provider


def make_analyzer(cfg: dict, env=os.environ, quota: QuotaBook | None = None):
    provider = choose_provider(cfg, env)
    if provider == "claude":
        if not env.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("ANTHROPIC_API_KEY fehlt (Settings → Secrets → Actions).")
        from .claude_llm import ClaudeAnalyzer

        return ClaudeAnalyzer(cfg)
    key = env.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY fehlt (Settings → Secrets → Actions).")
    models = list(cfg["gemini"]["models"])
    if env.get("GEMINI_MODEL"):
        models.insert(0, env["GEMINI_MODEL"])
    return GeminiAnalyzer(key, models, cfg, quota=quota)


def _fetch_listings(cfg: dict, now: datetime) -> dict:
    return listing.fetch_listings(cfg, now)


def sec_events(store, cfg: dict, listings: dict, now: datetime) -> dict:
    return events.update(store, cfg, listings, now)


def build_agenda(store, cfg: dict, listings: dict, now: datetime, results) -> dict:
    return agenda.build(store, cfg, listings, now, results)


def update_kalender(store, cfg: dict, now: datetime) -> dict:
    return kalender.update(store, cfg, now)


def update_quotes(store, cfg: dict, now: datetime) -> dict:
    return quotes.update(store, cfg, now)


def chunks(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i : i + size]


def assess_due(new_items: list, lcfg: dict, now: datetime, force: bool = False) -> bool:
    """Bewerten kostet KI-Anfragen. Darum sammeln wir Meldungen und bewerten sie gebündelt alle paar Stunden –
    sofort nur bei wichtigen Quellen (z. B. IPO-Anträge), vollen Paketen oder einem Lauf von Hand."""
    if not new_items:
        return False
    every = int(lcfg.get("bewerten_alle_stunden", 1) or 1)
    if force or every <= 1 or now.hour % every == 0 or len(new_items) >= lcfg["batch_size"]:
        return True
    sofort = set(lcfg.get("sofort_quellen", []))
    return any(it.source in sofort for it in new_items)


def run(cfg: dict, store: Store, analyzer=None, results=None, sleep=time.sleep, research=run_research,
        now: datetime | None = None, force: bool = False, listings: dict | None = None) -> dict:
    started = now_iso()
    now = now or datetime.now(timezone.utc)
    fetch_fixed = results is None
    results = list(results if results is not None else fetch_all(cfg, now))
    # Kostenlose Prüflisten (SEC-Tickerliste, Nasdaq-IPO-Kalender): für Status-Prüfung und als zusätzliche Quelle.
    try:  # Prüflisten sind nur Zusatz: ein Ausfall (403, HTML statt JSON, Timeout, Programmfehler) stoppt nichts
        listings = listings if listings is not None else _fetch_listings(cfg, now)
        calendar = listing.calendar_result(listings, cfg, now)
    except Exception as exc:  # noqa: BLE001
        listings = {"sec": {"ok": False, "fehler": str(exc)[:150], "index": {}},
                    "nasdaq": {"ok": False, "fehler": str(exc)[:150], "zeilen": []}}
        calendar = SourceResult("nasdaq_ipo", False, 0, str(exc)[:150], [])
    if calendar is not None:
        results.append(calendar)
    if fetch_fixed:  # fest beobachtete Firmen: eigene Schlagzeilen, wenn die letzte Bewertung alt ist
        try:
            fixed = fixed_firm_result(cfg, store.assessments, now)
        except Exception as exc:  # noqa: BLE001
            fixed = SourceResult("feste_firmen", False, 0, str(exc)[:150], [])
        if fixed is not None:
            results.append(fixed)
    new_items = [it for r in results for it in r.items if store.is_new(it.id)]
    # Gespeicherte, noch offene Meldungen früherer Läufe (inzwischen evtl. nicht mehr im Feed) wieder aufnehmen.
    fields = set(Item.__dataclass_fields__)
    new_items += [Item(**{k: v for k, v in d.items() if k in fields}) for d in getattr(store, "pending", None) or []
                  if isinstance(d, dict) and d.get("id") and store.is_new(d["id"])]
    new_items = prioritize(new_items)
    # Dieselbe Meldung kann in mehreren Quellen stehen: nach ID entdoppeln.
    new_items = list({it.id: it for it in new_items}.values())
    # Altes und Irrelevantes gar nicht erst der KI zeigen (spart Anfragen), aber als gesehen merken.
    new_items, skipped = prefilter(new_items, cfg.get("filter") or {}, now)
    new_items, doubles = dedupe_similar(new_items)
    skipped = skipped + doubles
    if analyzer is not None:
        store.mark_seen(it.id for it in skipped)

    lcfg = cfg["llm"]
    book = getattr(analyzer, "quota", None)  # merkt sich gescheiterte Zeitfenster (nur Gemini)
    pause = getattr(analyzer, "pause_seconds", 0)
    processed, added, calls, note, quota_gone = 0, 0, 0, "", False
    if analyzer is None:
        note = "Probelauf ohne Gemini"
    elif not new_items:
        if book is not None:
            book.set_catch_up("bewertung", False)  # nichts nachzuholen
    elif not assess_due(new_items, lcfg, now, force or bool(book and book.catch_up("bewertung"))):
        if new_items:
            note = (f"{len(new_items)} neue Meldungen werden gesammelt und spätestens in "
                    f"{lcfg.get('bewerten_alle_stunden', 1)} Std. gebündelt bewertet")
    else:
        # Kam eine Antwort zuletzt kaputt zurück (z. B. abgeschnitten), werden die Pakete kleiner statt dasselbe
        # große Paket jede Stunde erneut scheitern zu lassen.
        fails = int((book.data.get("bewertung_fehler") or 0)) if book is not None else 0
        size = max(min(10, lcfg["batch_size"]), lcfg["batch_size"] >> min(fails, 4))
        for batch in chunks(new_items, size):
            if calls >= lcfg["max_calls_per_run"]:
                note = "Anfragen-Limit pro Lauf erreicht – Rest folgt im nächsten Lauf"
                break
            if calls:
                sleep(pause)
            calls += 1
            try:
                rows = analyzer.analyze(batch)
            except QuotaExhausted:
                note = "Gemini nicht verfügbar (Kontingent leer oder überlastet) – Rest folgt nächste Stunde"
                quota_gone = True
                break
            except Exception as exc:  # noqa: BLE001 – Batch bleibt unmarkiert und wird (kleiner) erneut versucht
                note = f"Gemini-Fehler: {exc}"[:300]
                if book is not None:
                    book.data["bewertung_fehler"] = fails + 1
                    if fails >= 4:  # schon das kleinste Paket scheitert immer wieder: diese Meldungen aufgeben
                        store.mark_seen(it.id for it in batch)
                        book.data["bewertung_fehler"] = 0
                        note += f" – {len(batch)} Meldungen nach wiederholten Fehlern übersprungen"
                break
            if book is not None:
                book.data["bewertung_fehler"] = 0
            store.add_assessments(rows, protected_keys(cfg))
            store.mark_seen(it.id for it in batch)
            processed += len(batch)
            added += len(rows)
        if book is not None:
            book.set_catch_up("bewertung", processed < len(new_items))

    if analyzer is not None:
        # Vor der Analyse: Firmen zusammenführen und belegte Börsennotierungen (SEC-Liste) eintragen, damit
        # die Kursanalyse schon in diesem Lauf mit dem richtigen Kürzel läuft.
        try:
            registry.build(store, cfg, listings, now)
        except Exception:  # noqa: BLE001
            entities.apply(store, cfg.get("firmen_aliase"), known=(store.companies or {}).get("zuordnung"))
        store.one_per_day(fixed_keys(cfg))

    research_status = {"analysen": 0, "analyse_hinweis": ""}
    acfg = cfg.get("analysis", {})
    every = int(acfg.get("alle_stunden", 1) or 1)
    analysis_due = analyzer is not None and acfg.get("enabled") and hasattr(analyzer, "analyze_company") \
        and (force or every <= 1 or now.hour % every == 0 or bool(book and book.catch_up("analyse")))
    if analysis_due and quota_gone and book is not None:
        book.set_catch_up("analyse", True)  # Gemini gerade weg (leer/überlastet): Fenster nächste Stunde nachholen
    if analysis_due and not quota_gone:
        # Analysen gebündelt in festen Zeitfenstern; ist eins gescheitert, wird stündlich nachgeholt.
        if calls:
            sleep(pause)
        try:
            research_status = research(cfg, store, analyzer, sleep=sleep)
        except Exception as exc:  # noqa: BLE001 – ein Fehler hier darf die schon bezahlten Bewertungen nicht verlieren
            research_status = {"analysen": 0, "analyse_hinweis": f"Analyse-Fehler: {exc}"[:300]}
        if book is not None:
            book.set_catch_up("analyse", bool(research_status.get("analyse_hinweis")))

    freshness, extras = {}, {}
    if analyzer is not None:
        # SEC-Pflichtmeldungen der wichtigsten Firmen (8-K, Insider, 424B4 ...): kostenlos, ohne KI.
        try:
            extras["sec_ereignisse"] = sec_events(store, cfg, listings, now)
        except Exception as exc:  # noqa: BLE001
            extras["sec_ereignisse"] = {"ok": False, "fehler": str(exc)[:200]}
        # IPO-Status gegen kostenlose Listen prüfen, Register und Signale aktualisieren (ohne KI-Anfragen).
        try:
            registry.build(store, cfg, listings, now, results)
            freshness = registry.freshness(store, cfg, now)
        except Exception as exc:  # noqa: BLE001 – das Register darf den Lauf nie stoppen
            note = (note + " " if note else "") + f"Firmenregister-Fehler: {exc}"[:200]
        # Tageskerzen mit Volumen für Kerzen-Chart und Volumen-Ausreißer
        try:
            extras["kurse"] = update_quotes(store, cfg, now)
        except Exception as exc:  # noqa: BLE001
            extras["kurse"] = {"ok": False, "fehler": str(exc)[:200]}
        # Termin-Kalender (Börsengänge, Haltefristen, Quartalszahlen, Behördenfristen)
        try:
            extras["termine"] = build_agenda(store, cfg, listings, now, results)
        except Exception as exc:  # noqa: BLE001
            extras["termine"] = {"ok": False, "fehler": str(exc)[:200]}
        # Ereigniskalender je Firma (Quellen einmal am Tag, manuelle Einträge jeden Lauf)
        try:
            extras["kalender"] = update_kalender(store, cfg, now)
        except Exception as exc:  # noqa: BLE001
            extras["kalender"] = {"ok": False, "fehler": str(exc)[:200]}
        # Trefferquote, wichtige Ereignisse und die Tagesmail (den Versand übernimmt der Workflow)
        for name, step in (("trefferquote", trefferquote.update), ("meldungen", meldungen.update), ("mail", write_mail)):
            try:
                extras[name] = step(store, cfg, now)
            except Exception as exc:  # noqa: BLE001
                extras[name] = {"ok": False, "fehler": str(exc)[:200]}

    status = {
        "letzter_lauf": started,
        "ende": now_iso(),
        "modell": getattr(analyzer, "model", None),
        "neue_meldungen": len(new_items),
        "uebersprungen": len(skipped),
        "verarbeitet": processed,
        "offen": len(new_items) - processed,
        "neue_bewertungen": added,
        "anbieter": getattr(analyzer, "provider", None),
        "modell_fehler": sorted(set(getattr(analyzer, "fehler", []) or [])),
        "modell_fehler_text": (getattr(analyzer, "details", []) or [])[-4:],
        "ki_anfragen": getattr(analyzer, "requests", calls),
        "ki_kontingent": analyzer.quota.to_json() if hasattr(analyzer, "quota") else {},
        "hinweis": note,
        "datei_warnungen": store.warnings,
        "frische": freshness,
        "quellen_ausfall": sorted(n for n, h in ((store.companies or {}).get("quellen_gesundheit") or {}).items()
                                  if h.get("fehler_in_folge", 0) >= 3),  # seit 3+ Läufen in Folge ausgefallen
        "listen": (store.companies or {}).get("listen", {}),
        **extras,
        **research_status,
        "quellen": [{"name": r.name, "ok": r.ok, "anzahl": r.count, "fehler": r.error} for r in results],
    }
    if analyzer is not None:
        if hasattr(analyzer, "quota"):
            store.quota = analyzer.quota.to_json()
        if hasattr(store, "pending"):
            store.pending = [it.to_dict() for it in new_items if store.is_new(it.id)][:1500]
        store.save(status)
    return status


def write_mail(store, cfg: dict, now: datetime) -> dict:
    """Schreibt die fällige Tagesmail in die Datei aus OLE_MAIL. Ohne die Variable (lokal) passiert nichts."""
    path = os.environ.get("OLE_MAIL")
    text = meldungen.digest(store, cfg, now) if path else ""
    if text:
        Path(path).write_text(text, encoding="utf-8")
    return {"ok": True, "faellig": bool(text)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ole – IPO- und Zukunftsfirmen-Monitor")
    parser.add_argument("--dry-run", action="store_true", help="nur Quellen abrufen, nichts speichern")
    parser.add_argument("--data-dir", default=str(ROOT / "data"))
    args = parser.parse_args(argv)
    load_dotenv()

    cfg = load_config()
    store = Store(args.data_dir)
    analyzer = None
    if not args.dry_run:
        try:
            analyzer = make_analyzer(cfg, quota=QuotaBook(store.quota))
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
            return 1

    # Nur ein Lauf mit Häkchen "sofort" bewertet und analysiert außerhalb der Zeitfenster. Die stündlichen Läufe
    # von cron-job.org sind technisch auch "workflow_dispatch" und dürfen das Kontingent nicht stündlich verbrauchen.
    status = run(cfg, store, analyzer, force=os.environ.get("OLE_SOFORT", "").strip().lower() == "true")
    for q in status["quellen"]:
        mark = "OK " if q["ok"] else "FEHLER"
        print(f"[{mark}] {q['name']}: {q['anzahl']} Meldungen {q['fehler']}")
    print(
        f"Neu: {status['neue_meldungen']}, verarbeitet: {status['verarbeitet']}, "
        f"Bewertungen: {status['neue_bewertungen']}, KI-Anfragen: {status['ki_anfragen']} ({status['anbieter']}). {status['hinweis']}"
    )
    print(f"Analysen: {status['analysen']}. {status['analyse_hinweis']}")
    for line in status["modell_fehler"] + status["modell_fehler_text"]:
        print("Gemini:", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
