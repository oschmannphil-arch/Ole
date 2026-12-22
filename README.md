# Ole · Zukunftsfirmen-Radar

Überwacht stündlich öffentliche Quellen nach **Börsengängen (IPOs), Neugründungen, Finanzierungsrunden und
staatlicher Unterstützung** von Firmen in **KI, Quantencomputing und Energie** – inklusive der Firmen, die dafür
Hardware, Software oder Infrastruktur liefern. Jede Meldung wird von **Gemini (kostenloses Kontingent)** bewertet
und auf einem Dashboard (GitHub Pages) angezeigt.

**Dashboard:** https://oschmannphil-arch.github.io/Ole/

> Keine Anlageberatung. Alle Bewertungen sind automatische KI-Einschätzungen und können falsch sein.

## Quellen

| Quelle | Was | Weg |
|---|---|---|
| SEC EDGAR | S-1/F-1 (IPO-Anträge), Form D (Finanzierungsrunden, nach Stichwörtern gefiltert) | offizieller Atom-Feed |
| Weißes Haus | Executive Orders, Fact Sheets, News | RSS |
| Truth Social (Trump) | Trumps Posts | Archiv-RSS, sonst öffentliche Schnittstelle |
| Google News | Nachrichten zu IPOs, Startups, Finanzierungen (Ersatz für X, dessen API nicht kostenlos ist) | RSS-Suche |
| Startup-News | Finanzierungsrunden (TechCrunch Venture, Crunchbase News), nur mit Themenbezug | RSS |
| Federal Register | amtliche Bekanntmachungen von Energieministerium, Atomaufsicht (NRC), Handelsministerium (CHIPS, Exportkontrollen) | offene API, ohne Schlüssel |
| Pressemitteilungen | PR Newswire, Business Wire: Firmen melden Finanzierungen, Aufträge, IPO-Preise selbst | RSS, nur mit Themenbezug |
| Energieministerium | Pressemitteilungen des DOE (Pentagon-Aufträge und Atomaufsicht über Google News: deren Seiten sperren GitHub) | RSS, nur mit Themenbezug |
| Bluesky | Posts der letzten 2 Tage zu IPOs und Finanzierungen, ab 5 Likes | öffentliche Suche, ohne Konto |
| SEC (je Firma) | Pflichtmeldungen der beobachteten Firmen: 8-K, Insiderkäufe/-verkäufe (Form 4), 424B4, Rückzug, 13D/13G | data.sec.gov, ohne KI |

Ob jede Quelle funktioniert, zeigt das Dashboard oben rechts (grün/rot).

## Bewertung

Gemini vergibt pro Kriterium 0–10 Punkte, daraus wird ein **Potenzial-Score 0–100** (Gewichte in `config.yaml`):

| Kriterium | Gewicht |
|---|---|
| Markt und Rückenwind | 20 % |
| Technologie und Burggraben | 20 % |
| Rolle in der Wertschöpfungskette | 15 % |
| Team und Geldgeber | 15 % |
| Finanzen und Bewertung | 15 % |
| Staat und Großkunden | 15 % |

Dazu: **Eintrittswahrscheinlichkeit** (findet der IPO wirklich statt?), **Sicherheit** der Einschätzung,
Begründung, Risiken und Quellenlinks. „Top“ = Score ≥ 75 und Sicherheit mindestens „mittel“.

## Begründete Analyse

Für Firmen mit Score ≥ 70 (höchstens 3 pro Lauf, alle 3 Tage oder bei neuen Meldungen erneuert) erstellt Ole
eine ausführliche Analyse, sichtbar in der Detailansicht des Dashboards:

- **Kurse:** Kennzahlen (Rendite 1 M / 3 M / 1 J, Volatilität, Abstand vom Jahreshoch, Trend, RSI) der Firma –
  falls börsennotiert – und ihrer Vergleichsfirmen sowie des Nasdaq-100 (QQQ), mit 1-Jahres-Chart.
  Kursdaten kommen kostenlos von Yahoo Finance (Ersatz: Stooq).
- **Ähnliche Muster:** Ole sucht in den letzten 10 Jahren der Firma und der Vergleichsfirmen die 60-Tage-Verläufe,
  die dem aktuellen Verlauf am meisten ähneln, und zeigt, wie es danach (20 / 60 Handelstage) weiterging –
  immer neben der Grundrate (Durchschnitt aller Zeiträume), damit Zufall erkennbar bleibt.
- **Nach dem Börsengang:** Für nicht börsennotierte Firmen zeigt Ole, wie sich junge Vergleichsfirmen ab ihrem
  ersten Handelstag entwickelt haben.
- **Aktuelle News:** Schlagzeilen der letzten 7 Tage (Google News).
- **Live-Faktencheck (aus):** Eine Websuche vor jeder Analyse. Die Google-Suche lieferte im Gratis-Kontingent nie ein
  Ergebnis, die Claude-Websuche kostet Geld. Einschalten: `web_search: true` in `config.yaml`.
- **Aktualität:** Jede Analyse ist höchstens 24 Stunden alt; bei neuen Meldungen wird nach 3 Stunden neu analysiert.
- **Gemini** fasst alles zu Urteil (positiv/neutral/negativ), Fazit, Kursanalyse, Mustervergleich,
  Nachrichtenlage, Chancen, Risiken und „Worauf achten“ zusammen. Alle Zahlen rechnet Python, nicht die KI.

Vergleichsfirmen: Gemini schlägt pro Meldung 2–4 vor, dazu kommen feste Listen je Sektor in `config.yaml`.

## Firmenregister und Aktualität (ohne KI-Anfragen)

Jeder Lauf prüft nach der Bewertung rein mit Python (`data/firmen.json`):

- **Eine Firma, ein Eintrag:** „Exa“ und „Exa Labs“, „Open AI“ und „OpenAI“ werden zusammengeführt
  (`ole/entities.py`; Sonderfälle unter `firmen_aliase` in `config.yaml`, Töchter wie TSMC Arizona unter `firmen_umbenennen`).
- **IPO-Status gegen Belege prüfen:** SEC-Tickerliste, Nasdaq-IPO-Kalender (erfolgt / bevorstehend / beantragt /
  zurückgezogen, inkl. Termin und Preisspanne) und Schlagzeilen („shares soar in debut“). Ein erfolgter Börsengang ist
  „klebrig“: ein späterer, älterer Bericht macht ihn nicht rückgängig. Die neueste Bewertung wird korrigiert, das
  Original steht in `ereignis_modell`.
- **Ersatz für Nasdaq:** Antwortet Nasdaq nicht, kommen künftige Börsentermine aus dem Yahoo-IPO-Kalender (ohne ETFs, Mäntel
  und Börsenwechsel; ohne Preisspanne). Erfolgte Börsengänge belegen dann nur SEC-Liste und 424B4.
- **IPO-Kalender als Quelle:** Themenbezogene Einträge des Nasdaq-Kalenders (Name enthält z. B. quantum, AI, energy)
  gehen als Meldungen in die Bewertung – oft früher als Nachrichten. Jede Statusänderung ist eine neue Meldung.
- **Frühwarn-Signal:** Neuheit, Erwähnungen und unabhängige Quellen der letzten 7 Tage, Aufstieg in der IPO-Leiter
  (Gerücht → geplant → Antrag → erfolgt), Score-Trend, daraus `signal.staerke` (0-100). Dazu ein Sektor-Puls.
- **Nichts veraltet unbemerkt:** `status.json` meldet in `frische`, welche Analysen älter als erlaubt oder noch offen sind;
  überfällige IPO-Zeiträume und ruhende Gerüchte (45 Tage ohne Meldung) sind markiert; ausgefallene Quellen werden gezählt.
- **Sparsam:** Alte Meldungen und reiner Schnack (Truth Social, Weißes Haus: weder Themenstichwort, Firmenname, Geldbetrag,
  Firmenzusatz noch Geschäftswort) gehen gar nicht erst an die KI; im Zweifel wird eine Meldung behalten;
  eine neue Analyse gibt es nur bei wesentlicher Änderung (andere Stufe, Score ±5, S-1/F-1, neues Börsenkürzel).

## KI: Gemini (gratis) oder Claude Haiku (günstig)

| | Gemini | Claude Haiku 5.5 |
|---|---|---|
| Kosten | 0 € (Gratis-Kontingent) | ca. 0,10 $ / 0,50 $ pro Mio. Token + 10 $ pro 1.000 Websuchen |
| Live-Faktencheck (Standard: aus) | Google-Suche, im Gratis-Kontingent bisher ohne Ergebnis | Claude-Websuche (kostet extra) |
| Einschalten | Secret `GEMINI_API_KEY` | Secret `ANTHROPIC_API_KEY` (Claude Console, nicht im Claude-Abo enthalten) |

Standard ist `auto`: Ist `ANTHROPIC_API_KEY` gesetzt, arbeitet Claude Haiku auf der günstigsten Stufe („low“),
sonst Gemini. Mit der Repo-Variable `LLM_PROVIDER` (`gemini` oder `claude`) lässt sich das fest einstellen.

## Einrichtung (einmalig)

1. **Gemini-Schlüssel holen:** In [Google AI Studio](https://aistudio.google.com/apikey) „Create API key“.
2. **Schlüssel im Repo hinterlegen:** Settings → Secrets and variables → Actions → *New repository secret*
   Name `GEMINI_API_KEY`, Wert = der Schlüssel. (Niemals in Dateien oder Chats einfügen.)
3. **SEC-Kontakt angeben:** Gleiche Seite, Reiter *Variables* → *New repository variable*
   Name `SEC_USER_AGENT`, Wert z. B. `Ole-Monitor deinname@example.com` (die SEC verlangt eine Kontaktangabe).
4. **GitHub Pages einschalten:** Settings → Pages → Source: **GitHub Actions**.
5. **Ersten Lauf starten:** Actions → *monitor* → *Run workflow*. Danach läuft alles stündlich von selbst.

**Modelle:** Standard ist **Gemini 4 Hydrogen** (`gemini-4-hydrogen`), das einzige Gemini-4-Modell mit
Gratis-Kontingent; Carbon, Argon und Neon kosten Geld. Ist Hydrogen überlastet, sein Tageskontingent aufgebraucht oder das Modell
für den Schlüssel nicht verfügbar, springt sofort das neueste Flash-Lite ein (`auto`); scheitern beide, holt der
nächste stündliche Lauf es nach. Die Reihenfolge steht in `config.yaml` unter `gemini.models`.
Optional: Variable `GEMINI_MODEL`, um ein bestimmtes Modell an die erste Stelle zu setzen.

**Sparsam mit dem Gratis-Kontingent** (das Limit sind Anfragen pro Tag, nicht Tokens). Eine Simulation von
zwei Tagen mit dem echten Code ergibt **etwa 16–18 Gemini-Anfragen pro Tag**:
- Quellen werden stündlich abgerufen. Neue Meldungen werden gesammelt und alle 2 Stunden in **einer** Anfrage
  bewertet (bis 150 Meldungen, das große Kontextfenster macht's möglich): 8 Anfragen am Tag.
  Läufe von Hand bewerten sofort. Mit `sofort_quellen: [edgar_ipo]` auch IPO-Anträge (ca. 5 Anfragen mehr).
- Analysen laufen gebündelt alle 6 Stunden: bis zu 12 Firmen mit **1 Anfrage** (mit eingeschaltetem Faktencheck: 2). Keine Analyse ist älter als 24 Stunden.
- Die Bewertung läuft mit niedriger Denktiefe (`thinking: bewertung: low`), Faktencheck und Analyse mit voller.
- Ist das Tageskontingent eines Modells leer, merkt sich die App das in `data/quota.json` und fragt das Modell
  bis zum Reset (Mitternacht pazifische Zeit, 9 Uhr deutscher Winterzeit) nicht mehr. Das Dashboard zeigt oben,
  wie viele Anfragen heute verbraucht sind und welches Modell gesperrt ist (Maus über die Zeile).

## Anpassen

Alles in `config.yaml`: Suchbegriffe für Google News, Stichwörter für Form D, Sektoren, Gewichte,
Top-Schwelle und wie viele Gemini-Anfragen pro Lauf erlaubt sind. Reicht das Kontingent nicht,
bleiben Meldungen einfach für den nächsten Lauf liegen.

## Lokal ausführen

```bash
pip install -r requirements.txt
python -m ole.main --dry-run          # nur Quellen abrufen, ohne Gemini
GEMINI_API_KEY=... python -m ole.main # ein echter Lauf, schreibt nach data/
python -m ole.build_site              # Dashboard nach site/ bauen
python -m http.server -d site         # → http://localhost:8000
python -m pytest                      # Tests (laufen auf GitHub bei jedem Push, Workflow „tests“)
```

## Tageskerzen und Volumen (ohne KI-Anfragen)

- Für die börsennotierten Firmen im Radar holt jeder Lauf Tageskerzen (Eröffnung, Hoch, Tief, Schluss, Volumen) von
  Yahoo (Ersatz: Stooq), je Kürzel höchstens alle 3 Stunden (`data/kurse.json`, Einstellungen unter `kurse`).
- Detailansicht: Kerzen-Chart mit Volumen, Zeitraum 1M/3M/6M/1J, Werte beim Überfahren/Antippen.
- **Volumen-Ausreißer:** Tage mit mindestens dreifachem Volumen (gegenüber dem Median der 50 Tage davor) sind im Chart
  markiert; ein frischer Ausreißer zeigt in der Liste „Vol ×N“. Die Analyse bekommt Volumen-Faktor und Ausreißer als Kontext.

## Tagesüberblick, Mail und Trefferquote (ohne KI-Anfragen)

- **Heute im Überblick** (oben im Dashboard): wichtige Ereignisse der letzten 48 Stunden, neue Firmen, Termine heute und morgen.
  Als wichtig gelten IPO-Antrag, Börsengang, Insiderkauf ab 1 Mio. $ und Handelsvolumen ab dem Fünffachen des Üblichen.
- **Mail einmal am Tag (ausgeschaltet, `meldungen.mail: true` schaltet sie ein):** Der erste Lauf ab 5 Uhr UTC schreibt denselben Überblick als Kommentar in das Issue „Ole: Tagesüberblick“.
  Es ist dem Besitzer des Repos zugewiesen, deshalb schickt GitHub ihm eine Mail. Ist nichts los, kommt keine. Das Issue ist
  öffentlich wie das Repo. Schwellen: `meldungen` in `config.yaml`.
- **Trefferquote:** Kurs seit der ersten Bewertung gegen den Nasdaq-100 (QQQ), getrennt nach hohen und niedrigen Scores
  (`data/trefferquote.json`). Start ist der erste Schlusskurs nach dem Tag der Bewertung, nach 60 Handelstagen steht das Ergebnis fest.
- **Geglätteter Score:** Liste und Chancen-Wert nutzen das Mittel der letzten höchstens 5 Bewertungen aus 14 Tagen.

## Feste Firmen und Watchlist

- **Fest beobachtet** (`feste_firmen` in `config.yaml`, aktuell NVIDIA, Alphabet, Palantir): Ist die letzte KI-Bewertung
  älter als 20 Stunden, holt der Lauf die 3 neuesten Schlagzeilen und lässt sie zusammen bewerten (eine Bewertung pro Tag). Die KI wird angewiesen, diese
  Firmen immer zu bewerten, auch als großer Konzern. Ihre Bewertungen und Analysen werden nie gelöscht.
- **Watchlist (★)**: liegt im Browser. Fällt eine Watchlist-Firma aus den Daten, zeigt das Dashboard sie weiter mit
  ihrem letzten Stand, markiert als „archiviert“. Damit sie auch auf dem Server nie gelöscht wird (und auf allen
  Geräten erhalten bleibt): Schlüssel aus „Watchlist → Export“ unter `watchlist:` in `config.yaml` eintragen.

## Ereigniskalender (Tab „Termine“, ohne KI-Anfragen)

Für jede Firma im Radar (und jede mit eigenem Profil, z. B. NVIDIA) zeigt der Kalender die kursrelevanten Termine:
Quartalszahlen, Wirtschaftsdaten, Anhörungen und Entscheidungen aus Politik und Regulierung. Jeder Termin nennt die
betroffenen Firmen mit **Score 0–100 und Begründung** („NVDA – Absatzmarkt China (9,1 % Umsatz, GJ 2026)“).
Die Quellen werden **einmal am Tag** abgefragt (stündlicher Lauf, je Quelle `alle_stunden: 24`), neue Termine kommen
dazu, Verschiebungen und Absagen werden je Termin protokolliert und im Dashboard markiert.

**Bedienen:** Zeitraum (Heute / Woche / Monat / alle kommenden / vergangene), Kategorie (Farbe), Filter nach Firma,
Land, Gremium, Wichtigkeit, „nur bestätigte“, „nur Watchlist“. Antippen öffnet die Details: Beschreibung, Akteure,
Konsens und Ist-Werte, Ergebnis, betroffene Firmen mit Begründung, Quellen, Änderungsverlauf. Die Detailansicht jeder Firma
zeigt ihren Kalender. Uhrzeiten in Berliner Zeit, gespeichert wird in UTC.

**Kalender abonnieren:** `kalender.ics` (alle Termine mit Firmenbezug) und `kalender/<ticker>.ics` je Firma, z. B.
`https://oschmannphil-arch.github.io/Ole/kalender/nvda.ics`. In Google/Apple/Outlook als **Abo-Adresse** eintragen,
dann aktualisiert er sich selbst; Erinnerungen 1 Tag und 1 Stunde vorher (`kalender.erinnerungen_minuten`).
Termine in den nächsten 24 Stunden (wichtig oder Watchlist) stehen zusätzlich oben im Dashboard.

| Quelle | Was | Schlüssel |
|---|---|---|
| Yahoo Finance | Quartalszahlen: Termin, vor/nach Börse, Konsens EPS/Umsatz, Ist-Werte, Überraschung; Ex-Dividende | – |
| docs.house.gov | Sitzungen der wichtigsten House-Ausschüsse (Status, verlegt, geschlossen/klassifiziert) | – |
| senate.gov | Anhörungsplan des Senats | – |
| Congress.gov API | Ausschusssitzungen mit Zeugenlisten | `CONGRESS_API_KEY` oder `DATA_GOV_API_KEY` (kostenlos, api.data.gov) |
| Federal Register | Kommentarfristen, Inkrafttreten, Public Inspection (BIS, USTR, FTC, DOJ, NRC, DOE, FERC) | – |
| BLS | Terminseiten für CPI, Arbeitsmarkt, PPI, bis Ende des Folgejahrs | – (`SEC_USER_AGENT` als Kontaktangabe) |
| BEA | Termine für BIP und Konsumausgaben/PCE, bis Ende des Folgejahrs | – |
| FRED/ALFRED | Termine für Einzelhandel (und alles, was BLS/BEA gerade nicht liefern), Vorwert und Ist-Wert | `FRED_API_KEY` (kostenlos) |
| `kalender/makro.yaml` | Zentralbanken (Fed, EZB, BoJ), ifo, ZEW, Euroraum-Inflation – gepflegt, mit Quellenlink | – |
| Statistikamt China (NBS) | PMI, CPI, PPI, Konjunkturdaten mit Uhrzeit; Jahreskalender, das neue Jahr automatisch, sobald veröffentlicht | – |
| SEC (DEF 14A) | Hauptversammlungen der börsennotierten Firmen (Datum aus der Einladung) | – |
| Google News | Vorschläge für nicht-öffentliche Befragungen (tentativ, unbestätigt) | – |
| Börsengänge, Lock-up-Ende | Nasdaq-IPO-Kalender (Ersatz: Yahoo) bzw. Zeitraum aus Meldungen; Haltefrist üblich 180 Tage (geschätzt) | – |
| `kalender/manuell.yaml` | eigene Termine (Vorrang vor allen Quellen), Konferenzen (GTC, CES, Computex, SEMICON West), DFARS-Stichtag | – |
| Congress.gov (Gesetze) | Gesetzesvorhaben mit Profil-Bezug: letzter Schritt (Überweisung, Abstimmung, Gesetz) | `DATA_GOV_API_KEY` |
| EU-Parlament (Open Data) | Plenartagungen (Folgejahr automatisch, sobald veröffentlicht) | – |
| Bundestag | Sitzungswochen 2027 (Beschluss Ältestenrat), in `kalender/makro.yaml` | – |
| Regeln (vorläufig) | Korea-Exporte (1. Werktag), Taiwan-Exportaufträge (~20.), ISM (1. Werktag), Volkskongress China (5. März) – nach veröffentlichter Praxis berechnet, immer „vorläufig“ | – |
| Politik-Meldungen (Google News) | Entscheidungen von MOFCOM, SAMR, Zollkommission China, EU-Kommission (DG COMP, DG TRADE), METI, MOEA, MOTIE, Niederlande, USTR, Weißes Haus – nur mit Entscheidungswort, genannter Behörde und Profil-Bezug; künftiges Datum im Text = vorläufiger Termin (`kalender.politik_suchen`) | – |
| FOMC-Protokolle | drei Wochen nach jedem Zinsentscheid (Regel der Fed, vorläufig) | – |
| Regulations.gov | Kommentarfristen (mit dem Federal Register zusammengeführt, Link zur Stellungnahme) | `DATA_GOV_API_KEY` |

Fehlt ein Schlüssel, ist die Quelle grau („inaktiv“), alles andere läuft weiter. Schlüssel als Repository-Secret anlegen
(Settings → Secrets → Actions), lokal in `.env`. Konsens-Prognosen für Wirtschaftsdaten gibt es nicht kostenlos
von offizieller Seite; das Feld bleibt leer.

**Termine von Hand** (schreibt `kalender/manuell.yaml`, wirkt beim nächsten Lauf): per Formular auch vom Handy
(Actions → **termin** → *Run workflow*), direkt in der Datei auf github.com oder lokal:

```bash
python -m ole.kalender_cli liste --ticker NVDA --tage 60
python -m ole.kalender_cli neu --titel "Investor Day" --datum 2027-03-02 --uhrzeit 09:00 --kategorie corporate --ticker NVDA --quelle https://…
python -m ole.kalender_cli status <id> postponed      # verschoben / cancelled / confirmed / tentative
python -m ole.kalender_cli aendern <id> --ergebnis "EPS 2,90 $"
python -m ole.kalender_cli loeschen <id>              # manuelle löschen, andere ausblenden
python -m ole.kalender_cli bestaetigen <id>           # Vorschlag aus Nachrichten übernehmen (oder: verwerfen)
```

**Relevanz:** Direkte Nennung (Firma, Produkt, CEO/CFO/General Counsel) > zuständige Behörde > Branchenbegriff;
dazu Fertigungsländer (gewichtet) und Absatzmärkte (nach Umsatzanteil), Gewicht des Termintyps, bestätigt > vorläufig.
Gewichte und Schwellen: `kalender.relevanz` in `config.yaml`.

**Profile pflegen:** Jede Firma im Register hat automatisch ein Profil (Name, Aliase, Kürzel, Sektor → Behörden und
Stichwörter aus `kalender.sektoren`). Genauer wird es mit `profile/<TICKER>.yaml` (vorhanden: NVDA, AMD, INTC, TSM, GFS, ORCL, CRWV, ANT, XE, SMR, FRVO, SMCI, LIS, USAR, UUUU, LPTH, LAES; Vorlage: `profile/NVDA.yaml`):
Fertigung mit Gewicht, Absatzmärkte mit Umsatzanteil aus dem letzten 10-K/20-F, Behörden, Ausschüsse, Partner (deren
Quartalszahlen erscheinen mit niedrigerem Score), Personen, Nachrichtensuchen. **Nur belegte Zahlen mit Quelle eintragen**,
Unbelegtes als `"TODO: prüfen"` – das zählt dann nicht. Wirtschaftsdaten anderer Länder erscheinen nur, wenn ein Profil
dort Fertigung oder Absatz hat.

**Offen:** PMI von S&P Global (Kalender blockt automatische Abrufe), Euroraum-Inflation nach Januar 2027, Legislativ-Yuan
(Sitzungsbeginn wird kurzfristig ausgehandelt) – bei Bedarf als Liste in `kalender/makro.yaml` ergänzen. EU-Parlament (Open-Data-API
liefert Sitzungstage, für 2027 noch nichts, und ohne Themen), Bundestag, Legislativ-Yuan: bisher manuell. Investor Days und
Keynotes: manuell. Automatische Profile ordnen Politik-Termine nur nach Sektor zu.

## Aufbau

```
ole/sources.py     Quellen abrufen (EDGAR, Weißes Haus, Truth Social, Google News)
ole/analyze.py     Prompts, JSON-Schemas, Score – und die Gemini-Anbindung
ole/claude_llm.py  Claude-Haiku-Anbindung (inkl. Websuche)
ole/market.py      Kursdaten, Kennzahlen, ähnliche Muster, Entwicklung nach Börsengang
ole/research.py    begründete Analyse: Auswahl der Firmen, Daten sammeln, Gemini
ole/entities.py    Firmen unter verschiedenen Namen zusammenführen
ole/listing.py     SEC-Tickerliste und Nasdaq-IPO-Kalender (kostenlos, ohne Schlüssel)
ole/gov.py         Federal Register (DOE, NRC, Handelsministerium)
ole/events.py      SEC-Pflichtmeldungen je Firma (8-K, Form 4, 424B4 ...)
ole/agenda.py      Börsengänge, Lock-up, Behördenfristen – Quelle für den Ereigniskalender
ole/kalender.py    Ereigniskalender: Event-Modell, Zusammenführen, Änderungsprotokoll, ein Lauf
ole/kalender_quellen.py  Quellen des Kalenders (Yahoo, House, Senat, Congress.gov, Federal Register, BLS, BEA, FRED, NBS, SEC, News)
ole/profile.py     Exposure-Profile je Firma und Relevanz-Scoring
ole/kalender_cli.py  Termine von Hand pflegen
profile/           ausführliche Profile (17 Firmen)
kalender/          manuelle Termine, Zentralbank-Termine
ole/meldungen.py   wichtige Ereignisse und Tagesmail
ole/trefferquote.py  Kurs seit der ersten Bewertung gegen den Nasdaq-100
ole/quotes.py      Tageskerzen mit Volumen, Volumen-Ausreißer
ole/registry.py    Firmenregister: geprüfter Status, IPO-Termin, Signalstärke, Sektor-Puls, Quellen-Gesundheit
ole/store.py       Daten als JSON in data/ (GitHub Actions speichert sonst nichts)
ole/main.py        ein Lauf von Anfang bis Ende
ole/build_site.py  Dashboard bauen
web/index.html     das Dashboard
.github/workflows/monitor.yml  stündlicher Lauf + Veröffentlichung
.github/workflows/termin.yml   Formular für manuelle Termine
.github/workflows/tests.yml    Tests bei jeder Code-Änderung
```

## Hinweise

- Im kostenlosen Gemini-Kontingent darf Google die Eingaben zur Verbesserung seiner Produkte nutzen
  (hier nur öffentliche Meldungen). Die Limits ändern sich gelegentlich – aktuelle Werte in AI Studio.
- Truth Social blockt Server-Zugriffe teilweise; dann steht die Quelle im Dashboard auf rot.
- Die Watchlist (★) wird nur im eigenen Browser gespeichert.
