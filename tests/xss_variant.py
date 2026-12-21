"""Baut eine XSS-Variante von site/: jeder String wird zur Nutzlast (deterministisch, damit Schlüssel verbunden bleiben).

Aufruf: python tests/xss_variant.py <site> <ziel> keep|all   (keep = Datumsfelder bleiben gültig)
"""
import json, re, shutil, sys, zlib
from pathlib import Path

keep_dates = True  # wird in make_variant gesetzt
PAY = ['<img src=x onerror=window.__xss=1>', '"><script>window.__xss=1</script>', "'-window.__xss=1-'",
       '</td><svg onload=window.__xss=1>', '" onmouseover="window.__xss=1" x="']
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(T|$)|GMT$|\+0000$")
def pay(s, url=False):
    n = zlib.crc32(s.encode()) % 9973
    return (f"javascript:window.__xss=1#{n}" if url else PAY[n % len(PAY)] + f"#{n}")
def walk(o, url=False):
    if isinstance(o, dict):
        return {(pay(k) if k not in STRUKTUR else k): v if k == "datei" else walk(v, k in ("url", "source_url")) for k, v in o.items()}
    if isinstance(o, list): return [walk(v, url) for v in o]
    if isinstance(o, str):
        if keep_dates and DATE.search(o): return o
        return pay(o, url)
    return o
STRUKTUR = {"erstellt","status","bewertungen","analysen","firmen","sektor_uebersicht","kriterien","gewichte","top","sektoren",
  "firma","firma_key","key","titel","url","ereignis","sektoren","rolle","zusammenfassung","begruendung","risiken","sicherheit","boersenkuerzel","quelle",
  "kriterien","score","eintrittswahrscheinlichkeit","bewertet_am","veroeffentlicht","item_id","modell","vergleichsfirmen","phase","urteil","fazit",
  "kursanalyse","mustervergleich","nachrichtenlage","chancen","beobachten","markt","news","eigener_ticker","kennzahlen","verlauf","muster","treffer","nach_boersengang",
  "min_score","min_confidence","faktencheck","web_quellen","aktueller_stand","analysiert_am","score_bei_analyse","datum","quelle","fehler","letzter_lauf","hinweis","analyse_hinweis",
  "quellen","name","ok","anzahl","ki_kontingent","anfragen","gesperrt","modell_fehler","chancen_wert","erste_meldung","neueste_meldung","erste_bewertung","meldungen","bestaetigt","score_trend","score_start",
  "sektor","schnitt_score","schnitt_chance","beste","beste_key","kurs","stand","rendite_1m","rendite_3m","rendite_1j","volatilitaet","abstand_hoch_1j","rsi14","ticker","von","bis","aehnlichkeit","danach_20t","danach_60t","erster_handelstag","rendite_6m","rendite_12m","rendite_bis_heute","websuche_fehler","fenster_tage",
  "median_20t","median_60t","grundrate_median_20t","grundrate_median_60t","anteil_positiv_20t","anteil_positiv_60t","grundrate_positiv_20t","grundrate_positiv_60t","trend","limits","tag","schnitt",
  "termine","sec_ereignisse","art","geschaetzt","unterart","dokument","form","acc","details","signal","insider","rolle",
  "kauf_stueck","kauf_usd","verkauf_stueck","verkauf_usd","ticker_namen","app_version",
  "kurs_signale","kerzen","volumen","hat_volumen","ausreisser","faktor","veraenderung","volumen_faktor","volumen_median_50t",
  "ausreisser_90t","volumen_ausreisser_90t",
  "kalender","kalender_quellen","kalender_erinnerungen","id","category","subtype","title","description","start","end","all_day","time_known",
  "jurisdiction","body","actors","affected","importance","source","source_url","sources","retrieved_at","last_changed","aenderungen",
  "outcome","notes","extra","vorschlag","relevance_reason","zusatz","berechnet","inaktiv","abgerufen_am","zeit","feld","alt","neu",
  "zeitpunkt","eps_konsens","umsatz_konsens","eps_ist","ueberraschung","vorwert","ist","einheit","werte_quelle","werte_stand","manuell_id",
  "global","makro_key","prognose","datei",
  "meldungen","text","trefferquote","gruppen","zeilen","min_firmen","handelstage","median_rendite","median_mehr","anteil_besser","rendite","markt","mehr","tage","score_basis"}


def make_variant(src, dst, keep=True):
    global keep_dates
    keep_dates = keep
    shutil.copytree(src, dst, dirs_exist_ok=True)
    for name in ("data.json", "kurse.json", *(f"analysen/{p.name}" for p in Path(src, "analysen").glob("*.json"))):
        try:
            d = json.load(open(f"{src}/{name}", encoding="utf-8"))
        except FileNotFoundError:
            continue
        json.dump(walk(d), open(f"{dst}/{name}", "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    make_variant(sys.argv[1], sys.argv[2], sys.argv[3] == "keep")
