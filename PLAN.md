# Plan: Ole – Frühwarnsystem für Zukunftsfirmen und IPOs

## Ziel

Automatisch erkennen, welche Firmen durch Börsengang, Gründung, Finanzierungsrunde oder staatliche
Unterstützung künftig große wirtschaftliche Bedeutung haben könnten – mit Fokus auf KI, Quantencomputing
und Energie samt Zulieferern (Hardware, Software, Infrastruktur). Jede Meldung bekommt eine Bewertung:
wie groß das Potenzial ist und wie sicher die Einschätzung.

## Entscheidungen

| Frage | Entscheidung |
|---|---|
| X / Twitter | Entfällt – die X API ist nicht kostenlos lesbar. Ersatz: Google-News-Suchen. |
| Trump | Truth Social **und** whitehouse.gov |
| Ausgabe | Dashboard (GitHub Pages) |
| Betrieb | GitHub Actions, stündlich, öffentliches Repo (unbegrenzte Minuten, Pages gratis) |
| KI | Gemini 4 Hydrogen (Gratis-Kontingent), bei Überlastung oder leerem Kontingent automatisch Flash-Lite; austauschbar über Konfiguration |
| Kosten | 0 € |

## Ablauf

```
GitHub Actions (stündlich)
  → EDGAR (S-1/F-1, Form D), whitehouse.gov, Truth Social, Google News
  → nur neue Meldungen (data/seen.json)
  → Gemini: Relevanz + Bewertung als JSON in einem Schritt (bis zu 25 Meldungen pro Anfrage)
  → data/assessments.json committen → Dashboard bauen → GitHub Pages
```

## Bewertung

- Sechs Kriterien je 0–10, gewichtet zu einem Potenzial-Score 0–100 (siehe README).
- Eintrittswahrscheinlichkeit orientiert sich am Stand: Gerücht 10–35, Medienbericht 30–60,
  offizielle Ankündigung 60–80, S-1/F-1 eingereicht 70–90, Preisspanne 90+.
- Sicherheit niedrig/mittel/hoch, dazu Begründung, Risiken, Quellen.
- Alle Bewertungen werden gespeichert; der Score-Verlauf je Firma ist im Dashboard sichtbar.

## Phasen

1. **MVP (fertig):** alle vier Quellen, Gemini-Bewertung, Dashboard mit Filtern, Watchlist,
   Politik-Signalen, Quellen-Status und Score-Verlauf.
2. **Begründete Analyse (fertig):** Kurskennzahlen, Vergleich ähnlicher Kursmuster (eigene Firma und
   Vergleichsfirmen, gegen Grundrate), Entwicklung vergleichbarer Firmen nach dem Börsengang, aktuelle News,
   von Gemini zu Urteil, Chancen und Risiken zusammengefasst.
3. **Kalibrierung:** Nach einigen Monaten prüfen, welche Bewertungen gestimmt haben
   (Kurs nach 6/12 Monaten, Folgefinanzierungen), und die Gewichte anpassen.
4. **Optional:** Benachrichtigung bei neuen Top-Treffern (z. B. E-Mail oder Telegram).

## Risiken

- Scores sind Einschätzungen eines Sprachmodells, keine geeichten Wahrscheinlichkeiten. Keine Anlageberatung.
- Gratis-Limits von Gemini können sich ändern; überzählige Meldungen warten auf den nächsten Lauf.
- Truth Social blockt Server teilweise; Feeds können ihre Adresse ändern – das Dashboard zeigt den Status jeder Quelle.
