"""Bewertung der Meldungen mit Gemini (kostenloses Kontingent)."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

from pydantic import BaseModel, Field, ValidationError

from .market import valid_ticker
from .sources import Item

EVENT_TYPES = [
    "Börsengang erfolgt",
    "IPO-Antrag",
    "IPO geplant",
    "IPO-Gerücht",
    "Neugründung",
    "Finanzierungsrunde",
    "Staatsbeteiligung/-auftrag",
    "Politik-Signal",
    "Sonstiges",
]
ROLES = ["Hardware", "Software", "Infrastruktur", "Rohstoffe/Energieversorgung", "Anwender", "Sonstiges"]
CONFIDENCE = ["niedrig", "mittel", "hoch"]
CRITERIA = {
    "markt": "Markt und Rückenwind",
    "technologie": "Technologie und Burggraben",
    "wertschoepfung": "Rolle in der Wertschöpfungskette",
    "team": "Team und Geldgeber",
    "finanzen": "Finanzen und Bewertung",
    "staat": "Staat und Großkunden",
}


class Kriterien(BaseModel):
    markt: int = Field(description="0-10: Wächst der Markt (Rechenzentren, Strombedarf, Quanten)? Politischer Rückenwind?")
    technologie: int = Field(description="0-10: Echte, schwer kopierbare Technik? Patente? Vorsprung?")
    wertschoepfung: int = Field(description="0-10: Liefert die Firma Hardware/Software/Infrastruktur, die viele andere brauchen?")
    team: int = Field(description="0-10: Erfolgreiche Gründer, Top-Investoren, strategische Partner?")
    finanzen: int = Field(description="0-10: Umsatz, Wachstum, plausible Bewertung?")
    staat: int = Field(description="0-10: Regierungsaufträge, Staatsbeteiligung, große Lieferverträge?")


class Bewertung(BaseModel):
    item_id: str = Field(description="Die ID der Meldung, genau wie angegeben")
    firma: str = Field(description="Name der Firma. Bei Politik-Signal: kurzer Name der Maßnahme")
    ereignis: str = Field(description="Einer von: " + ", ".join(EVENT_TYPES))
    sektoren: list[str]
    rolle: str = Field(description="Einer von: " + ", ".join(ROLES))
    zusammenfassung: str = Field(description="1-2 Sätze auf Deutsch: Was ist passiert?")
    kriterien: Kriterien
    eintrittswahrscheinlichkeit: int = Field(description="0-100, siehe Anleitung")
    sicherheit: str = Field(description="niedrig, mittel oder hoch")
    begruendung: str = Field(description="2-4 Sätze auf Deutsch")
    risiken: str = Field(description="1-3 Sätze auf Deutsch")
    boersenkuerzel: str = Field(description="Ticker, falls die Firma schon börsennotiert ist, sonst leer")
    vergleichsfirmen: list[str] = Field(
        description="2-4 Börsenkürzel ähnlicher, bereits börsennotierter Firmen (z. B. IONQ, OKLO, NVDA); nur echte Ticker"
    )


class Antwort(BaseModel):
    bewertungen: list[Bewertung]


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


AKTUALITAET = """WICHTIG zur Aktualität: Heute ist der {heute}. Dein eigenes Wissen endet früher und kann veraltet sein.
Was in den gelieferten Meldungen und Schlagzeilen steht, hat immer Vorrang vor deinem Wissen.
Lies Schlagzeilen genau: Formulierungen wie "set IPO record", "shares jump/soar in debut", "began trading",
"priced its IPO", "now public", "listed on" bedeuten, dass der Börsengang BEREITS ERFOLGT ist
(Ereignis "Börsengang erfolgt"). Nur Pläne, Berichte über Vorbereitungen oder Gerüchte sind "IPO geplant"/"IPO-Gerücht"."""


def system_prompt(sectors: list[str]) -> str:
    return f"""Du bist ein nüchterner Analyst für Wagniskapital und Börsengänge.
Du bekommst eine Liste neuer Meldungen (SEC-Formulare, Weißes Haus, Posts von Donald Trump auf Truth Social, Nachrichten).

Aufgabe: Finde Meldungen über konkrete Firmen, die durch einen Börsengang (IPO), eine Neugründung,
eine Finanzierungsrunde oder staatliche Unterstützung künftig große wirtschaftliche Bedeutung haben könnten,
vor allem in KI, Quantencomputing und Energie – ausdrücklich auch Firmen, die dafür Hardware, Software
oder Infrastruktur liefern (Chips, Rechenzentren, Kühlung, Netze, Reaktoren, Speicher, Laser, Kryotechnik ...).
Politische Maßnahmen (Executive Orders, Förderprogramme), die diesen Sektoren klar Rückenwind geben,
bewertest du als Ereignis "Politik-Signal".

Sei streng: Die meisten Meldungen sind irrelevant. Gib NUR relevante Meldungen zurück, irrelevante lässt du weg.
Eine leere Liste ist ein gültiges Ergebnis. Erfinde keine Fakten; was du nicht weißt, bewertest du vorsichtig
und setzt die Sicherheit auf "niedrig".

Sektoren (nur diese Namen verwenden): {", ".join(sectors)}

Kriterien, jeweils 0-10 (0 = sehr schwach, 5 = durchschnittlich, 10 = herausragend):
- markt: Marktgröße und Rückenwind
- technologie: Technologie und Burggraben
- wertschoepfung: Rolle in der Wertschöpfungskette (liefert sie etwas, das alle brauchen?)
- team: Gründer, Investoren, Partner
- finanzen: Umsatz, Wachstum, Bewertung
- staat: Staatliche Aufträge, Beteiligungen, Großkunden

eintrittswahrscheinlichkeit (0-100): Wie wahrscheinlich findet der Börsengang bzw. das gemeldete Ereignis
tatsächlich statt? Börsengang bereits erfolgt = 100. Sonst Orientierung: Gerücht 10-35, Bericht seriöser Medien 30-60, offizielle Ankündigung 60-80,
S-1/F-1 eingereicht 70-90, Preisspanne festgelegt 90+. Bei bereits erfolgten Ereignissen (Gründung,
Finanzierungsrunde): Wahrscheinlichkeit eines Börsengangs innerhalb von 3 Jahren.

sicherheit: Wie gut ist deine Einschätzung belegt? niedrig = wenig bekannt, mittel = einige Fakten, hoch = gut dokumentiert.

vergleichsfirmen: 2-4 börsennotierte Firmen mit ähnlichem Geschäft (Börsenkürzel), damit ihre Kurse als Vergleich dienen.

Schreibe alle Texte auf Deutsch. Firmennamen ohne Rechtsform-Zusatz (ohne Inc., Corp., Ltd.).

""" + AKTUALITAET.format(heute=today())


def render_items(items: list[Item]) -> str:
    parts = []
    for it in items:
        parts.append(
            f"### ID: {it.id}\nQuelle: {it.source}\nDatum: {it.published}\nTitel: {it.title}\n"
            f"Text: {it.text}\nLink: {it.url}"
        )
    return "Neue Meldungen:\n\n" + "\n\n".join(parts)


def _clamp(value, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(round(float(value)))))
    except (TypeError, ValueError):
        return low


def _pick(value: str, allowed: list[str], default: str) -> str:
    low = (value or "").strip().lower()
    for option in allowed:
        if option.lower() == low:
            return option
    for option in allowed:  # tolerant: "IPO geplant (Bericht)" -> "IPO geplant"
        if option.lower() in low or (low and low in option.lower()):
            return option
    return default


def total_score(kriterien: dict, weights: dict) -> int:
    total_weight = sum(weights.values()) or 1
    weighted = sum(kriterien.get(k, 0) * w for k, w in weights.items())
    return round(weighted / total_weight * 10)


def normalize_company(name: str) -> str:
    key = name.lower()
    key = re.sub(r"[.,()&'’]", " ", key)
    key = re.sub(r"\b(inc|corp|corporation|ltd|llc|plc|ag|gmbh|holdings?|co|company|sa|nv|se)\b", " ", key)
    return re.sub(r"\s+", " ", key).strip()


def clean_assessment(raw: dict, item: Item, cfg: dict, model: str) -> dict:
    """Modell-Ausgabe säubern und mit Score und Quellen-Infos anreichern."""
    kriterien = {k: _clamp((raw.get("kriterien") or {}).get(k), 0, 10) for k in CRITERIA}
    sectors = [s for s in raw.get("sektoren") or [] if s in cfg["sectors"]] or ["Sonstige Technik"]
    ticker = (raw.get("boersenkuerzel") or "").strip().upper()
    firma = (raw.get("firma") or "").strip() or item.title[:80]
    return {
        "item_id": item.id,
        "firma": firma,
        "firma_key": normalize_company(firma),
        "ereignis": _pick(raw.get("ereignis", ""), EVENT_TYPES, "Sonstiges"),
        "sektoren": sectors,
        "rolle": _pick(raw.get("rolle", ""), ROLES, "Sonstiges"),
        "zusammenfassung": (raw.get("zusammenfassung") or "").strip(),
        "kriterien": kriterien,
        "score": total_score(kriterien, cfg["weights"]),
        "eintrittswahrscheinlichkeit": _clamp(raw.get("eintrittswahrscheinlichkeit"), 0, 100),
        "sicherheit": _pick(raw.get("sicherheit", ""), CONFIDENCE, "niedrig"),
        "begruendung": (raw.get("begruendung") or "").strip(),
        "risiken": (raw.get("risiken") or "").strip(),
        "boersenkuerzel": ticker if valid_ticker(ticker) else "",
        "vergleichsfirmen": [t.strip().upper() for t in raw.get("vergleichsfirmen") or [] if valid_ticker(t)][:4],
        "quelle": item.source,
        "titel": item.title,
        "url": item.url,
        "veroeffentlicht": item.published,
        "bewertet_am": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "modell": model,
    }


def parse_response(text: str) -> list[dict]:
    """Antwort von Gemini lesen; einzelne kaputte Einträge werden übersprungen."""
    data = json.loads(text)
    rows = data.get("bewertungen", []) if isinstance(data, dict) else data
    good = []
    for row in rows if isinstance(rows, list) else []:
        try:
            good.append(Bewertung.model_validate(row).model_dump())
        except ValidationError:
            if isinstance(row, dict) and row.get("item_id"):
                good.append(row)  # unvollständig, aber clean_assessment füllt Lücken
    return good


class Analyse(BaseModel):
    aktueller_stand: str = Field(description="Aktueller Stand laut den neuesten Schlagzeilen, einer von: " + ", ".join(EVENT_TYPES))
    boersenkuerzel: str = Field(description="Börsenkürzel, falls die Firma laut Daten oder Schlagzeilen inzwischen börsennotiert ist, sonst leer")
    urteil: str = Field(description="positiv, neutral oder negativ")
    fazit: str = Field(description="2-3 Sätze: Gesamteinschätzung mit Begründung")
    kursanalyse: str = Field(description="Was zeigen Kurs und Kennzahlen der Firma bzw. der Vergleichsfirmen? Mit konkreten Zahlen aus den Daten")
    mustervergleich: str = Field(description="Was ergab der Vergleich ähnlicher Kursmuster bzw. die Entwicklung vergleichbarer Firmen nach dem Börsengang – im Vergleich zur Grundrate")
    nachrichtenlage: str = Field(description="Was sagen die aktuellen Schlagzeilen? Gibt es Neuigkeiten, die die Bewertung ändern?")
    chancen: list[str] = Field(description="2-4 kurze Punkte")
    risiken: list[str] = Field(description="2-4 kurze Punkte")
    beobachten: list[str] = Field(description="1-3 Dinge, auf die man als Nächstes achten sollte")


URTEILE = ["positiv", "neutral", "negativ"]

ANALYSE_PROMPT = """Du bist ein sorgfältiger Aktien- und Wagniskapital-Analyst. Du bekommst zu einer Firma:
die bisherige KI-Bewertung, berechnete Kurskennzahlen (der Firma, falls börsennotiert, und vergleichbarer Firmen),
einen Vergleich ähnlicher historischer Kursmuster, die Entwicklung vergleichbarer Firmen nach ihrem Börsengang
und aktuelle Schlagzeilen.

Schreibe eine begründete Analyse auf Deutsch. Regeln:
- Verwende NUR die gelieferten Zahlen und Schlagzeilen. Erfinde keine Kurse, Daten oder Ereignisse.
- Fehlen Daten (z. B. weil die Firma nicht börsennotiert ist oder Kurse nicht abrufbar waren), sag das klar.
- Ähnliche Kursmuster sind kein Beweis. Vergleiche ihr Ergebnis immer mit der Grundrate und nenne die geringe Fallzahl.
- Renditen sind in Prozent, "danach_20t"/"danach_60t" = Entwicklung 20 bzw. 60 Handelstage nach dem Muster.
- Bei nicht börsennotierten Firmen: Ordne über die Vergleichsfirmen ein (Bewertungsniveau, Entwicklung nach dem Börsengang).
- urteil: positiv, neutral oder negativ – bezogen auf das wirtschaftliche Potenzial und die aktuelle Lage.
- aktueller_stand: Prüfe anhand der Schlagzeilen, ob sich der Stand seit der bisherigen Bewertung geändert hat
  (z. B. Börsengang inzwischen erfolgt). Die bisherige Bewertung kann veraltet oder falsch sein.
- "faktencheck_websuche" ist eine Websuche von heute. Sie ist die aktuellste Quelle und hat Vorrang vor allem anderen
  (auch vor der bisherigen Bewertung). Ist sie "nicht verfügbar", stütze dich auf die Schlagzeilen.
- Keine Anlageberatung, keine Kauf-/Verkaufsempfehlung.

"""

FAKTENCHECK_PROMPT = """Heute ist der {heute}. Recherchiere per Websuche den AKTUELLEN Stand zu "{firma}"{ticker_hint}.
Beantworte knapp in Stichpunkten auf Deutsch, jeweils mit Datum der Quelle:
1. Ist die Firma börsennotiert? Wenn ja: seit wann, an welcher Börse, Börsenkürzel, Ausgabepreis und aktueller Kurs.
   Wenn nein: Gibt es einen eingereichten IPO-Antrag oder konkrete IPO-Pläne (Zeitpunkt, Bewertung)?
2. Die wichtigsten Neuigkeiten der letzten 14 Tage (Finanzierung, Aufträge, Staatsbeteiligung, Produkte, Probleme).
3. Letzte bekannte Bewertung bzw. Marktkapitalisierung.
Nur belegte Fakten aus der Suche, nichts aus dem Gedächtnis. Wenn du etwas nicht findest, schreib "nicht gefunden"."""


def faktencheck_prompt(firma: str, ticker: str | None) -> str:
    hint = f" (Börsenkürzel vermutlich {ticker})" if ticker else ""
    return FAKTENCHECK_PROMPT.format(heute=today(), firma=firma, ticker_hint=hint)


def analysis_system() -> str:
    return ANALYSE_PROMPT + AKTUALITAET.format(heute=today())


def finish_analysis(raw: dict) -> dict:
    """Analyse-Antwort (egal von welchem Modell) säubern."""
    try:
        data = Analyse.model_validate(raw).model_dump()
    except ValidationError:
        data = {k: raw.get(k, [] if k in ("chancen", "risiken", "beobachten") else "") for k in Analyse.model_fields}
    data["urteil"] = _pick(data.get("urteil", ""), URTEILE, "neutral")
    data["aktueller_stand"] = _pick(data.get("aktueller_stand", ""), EVENT_TYPES, "")
    ticker = str(data.get("boersenkuerzel") or "").strip().upper()
    data["boersenkuerzel"] = ticker if valid_ticker(ticker) else ""
    for k in ("chancen", "risiken", "beobachten"):
        data[k] = [str(x).strip() for x in data.get(k) or [] if str(x).strip()][:5]
    return data


def map_results(text: str, items: list[Item], cfg: dict, model: str) -> list[dict]:
    """Bewertungs-Antwort den Meldungen zuordnen und säubern."""
    by_id = {it.id: it for it in items}
    results = []
    for raw in parse_response(text):
        item = by_id.get(str(raw.get("item_id", "")).strip())
        if item:
            results.append(clean_assessment(raw, item, cfg, model))
    return results


def with_faktencheck(context: dict, text: str, quellen: list[dict], fehler: str) -> dict:
    return dict(context, faktencheck_websuche=text.strip() or f"nicht verfügbar ({fehler or 'keine Ergebnisse'})",
                faktencheck_quellen=[q["url"] for q in quellen][:8])


class QuotaExhausted(Exception):
    """Gratis-Kontingent für heute aufgebraucht."""


_SKIP_MODELS = ("tts", "image", "audio", "live", "embedding", "vision", "thinking", "learnlm", "robotics")


def pick_model(available: list[str], wanted: str) -> str:
    """Wählt das Modell: das gewünschte, falls vorhanden, sonst das neueste stabile Flash-Lite (größtes Gratis-Kontingent)."""
    names = [n.removeprefix("models/") for n in available]
    if wanted and wanted != "auto" and wanted in names:
        return wanted

    def key(name: str):
        m = re.match(r"gemini-(\d+(?:\.\d+)?)", name)
        version = float(m.group(1)) if m else 0.0
        stable = not any(t in name for t in ("preview", "exp"))
        return (stable, version, -len(name))

    for family in ("flash-lite", "flash"):
        candidates = [
            n for n in names
            if n.startswith("gemini-") and family in n and not any(s in n for s in _SKIP_MODELS)
            and (family != "flash" or "flash-lite" not in n)
        ]
        if candidates:
            return max(candidates, key=key)
    return wanted


def model_chain(preferred: list[str], available: list[str] | None) -> list[str]:
    """Reihenfolge der Modelle: die gewünschten (sofern vorhanden), "auto" = neuestes stabiles Flash-Lite."""
    names = [n.removeprefix("models/") for n in available] if available else None
    chain = []
    for want in preferred:
        if want == "auto":
            if names is None:
                continue  # ohne Modell-Liste lässt sich "auto" nicht auflösen
            want = pick_model(names, "auto")
            if want == "auto":
                continue
        elif names is not None and want not in names:
            continue
        if want not in chain:
            chain.append(want)
    return chain or [m for m in preferred if m != "auto"] or ["gemini-4-hydrogen"]


class GeminiAnalyzer:
    """Gemini mit Ausweich-Kette: zuerst das neueste Gratis-Modell (Gemini 4 Hydrogen), bei Überlastung
    oder aufgebrauchtem Kontingent automatisch das nächste (Flash-Lite)."""

    provider = "gemini"

    def __init__(self, api_key: str, models, cfg: dict, client=None):
        if client is None:
            from google import genai

            client = genai.Client(api_key=api_key)
        self.client = client
        self.cfg = cfg
        gcfg = cfg.get("gemini", {})
        self.preferred = [models] if isinstance(models, str) else list(models)
        self.model = self.preferred[0]
        self.pause_seconds = gcfg.get("pause_seconds", 6)
        self.web_search = gcfg.get("web_search", True)
        self.retry_wait = gcfg.get("retry_seconds", 20)
        self.chain: list[str] | None = None
        self.exhausted: set[str] = set()  # Modelle, deren Kontingent in diesem Lauf aufgebraucht ist
        self.fehler: list[str] = []

    def resolve_chain(self) -> list[str]:
        """Fragt einmal pro Lauf bei Google ab, welche Modelle es gibt (Modellnamen ändern sich oft)."""
        if self.chain is None:
            try:
                available = [m.name for m in self.client.models.list()
                             if not m.supported_actions or "generateContent" in m.supported_actions]
            except Exception:  # noqa: BLE001
                available = None
            self.chain = model_chain(self.preferred, available)
            self.model = self.chain[0]
        return self.chain

    def resolve_model(self) -> str:
        return self.resolve_chain()[0]

    def _with_fallback(self, request):
        """Führt request(model) mit dem ersten verfügbaren Modell aus. 503 = kurz warten und nochmal,
        429/404 = nächstes Modell. Sind alle Kontingente weg: QuotaExhausted."""
        from google.genai import errors

        last = None
        for model in self.resolve_chain():
            if model in self.exhausted:
                continue
            for attempt in range(3):
                try:
                    result = request(model)
                    self.model = model
                    return result
                except errors.ServerError as exc:  # 500/503: überlastet
                    last = exc
                    if attempt < 2:
                        time.sleep(self.retry_wait * (attempt + 1))
                        continue
                    self.fehler.append(f"{model}: überlastet")
                    break
                except errors.ClientError as exc:
                    last = exc
                    if exc.code == 429:
                        if "day" not in str(exc).lower() and attempt == 0:
                            time.sleep(60)  # Minutenlimit: warten, einmal neu versuchen
                            continue
                        self.exhausted.add(model)
                        self.fehler.append(f"{model}: Kontingent aufgebraucht")
                        break
                    if exc.code in (403, 404):  # Modell (nicht mehr) verfügbar
                        self.exhausted.add(model)
                        self.fehler.append(f"{model}: nicht verfügbar")
                        break
                    raise
        if all(m in self.exhausted for m in self.resolve_chain()):
            raise QuotaExhausted(str(last))
        raise RuntimeError(f"Alle Gemini-Modelle überlastet: {last}")

    def _call(self, contents: str, system: str, schema) -> str:
        from google.genai import types

        def request(model):
            response = self.client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    response_schema=schema,
                    temperature=0.2,
                ),
            )
            return response.text or "{}"

        return self._with_fallback(request)

    def faktencheck(self, firma: str, ticker: str | None) -> tuple[str, list[dict], str]:
        """Live-Recherche über die Google-Suche (Grounding). Scheitert sie, geht es ohne weiter."""
        if not self.web_search:
            return "", [], "Websuche ausgeschaltet"
        from google.genai import types

        def request(model):
            resp = self.client.models.generate_content(
                model=model,
                contents=faktencheck_prompt(firma, ticker),
                config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())], temperature=0.2),
            )
            quellen = []
            meta = resp.candidates[0].grounding_metadata if resp.candidates else None
            for chunk in (getattr(meta, "grounding_chunks", None) or []):
                web = getattr(chunk, "web", None)
                if web and web.uri:
                    quellen.append({"url": web.uri, "titel": web.title or web.uri})
            return resp.text or "", quellen

        try:
            text, quellen = self._with_fallback(request)
            return text, quellen, ""
        except QuotaExhausted:
            raise
        except Exception as exc:  # noqa: BLE001
            return "", [], f"Google-Suche nicht verfügbar: {str(exc)[:150]}"

    def analyze_company(self, context: dict) -> dict:
        """Begründete Analyse: erst Live-Faktencheck, dann Auswertung aller Daten."""
        firma = (context.get("firma") or {}).get("firma", "")
        text, quellen, fehler = self.faktencheck(firma, (context.get("kurse") or {}).get("eigener_ticker"))
        if text:
            time.sleep(self.pause_seconds)
        ctx = with_faktencheck(context, text, quellen, fehler)
        data = finish_analysis(json.loads(self._call(json.dumps(ctx, ensure_ascii=False, default=str), analysis_system(), Analyse)))
        return dict(data, faktencheck=text.strip(), web_quellen=quellen[:8], websuche_fehler=fehler)

    def analyze(self, items: list[Item]) -> list[dict]:
        text = self._call(render_items(items), system_prompt(self.cfg["sectors"]), Antwort)
        return map_results(text, items, self.cfg, self.model)
