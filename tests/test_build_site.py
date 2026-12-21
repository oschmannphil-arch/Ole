import json

from ole import build_site as bs


def _a(firma, score, prob=70, sich="mittel", ereignis="Finanzierungsrunde", quelle="google_news",
       url=None, pub="Thu, 10 Dec 2026 10:00:00 GMT", bewertet="2026-12-11T10:00:00+00:00", sektoren=("KI",)):
    return {"firma": firma, "firma_key": firma.lower(), "score": score, "eintrittswahrscheinlichkeit": prob,
            "sicherheit": sich, "ereignis": ereignis, "quelle": quelle, "url": url or f"https://x.test/{firma}{score}",
            "veroeffentlicht": pub, "bewertet_am": bewertet, "sektoren": list(sektoren)}


def test_parse_zeit_rfc_iso_und_muell():
    assert bs.parse_zeit("Thu, 10 Dec 2026 10:47:29 GMT").isoformat() == "2026-12-10T10:47:29+00:00"
    assert bs.parse_zeit("2026-12-11T11:49:06+00:00").hour == 11
    assert bs.parse_zeit("2026-12-11T11:49:06Z").hour == 11
    assert bs.parse_zeit("kein datum") is None and bs.parse_zeit("") is None and bs.parse_zeit(None) is None


def test_chancen_wert_gewichtet_nach_sicherheit_und_klemmt():
    assert bs.chancen_wert(80, 50, "hoch") == 40
    assert bs.chancen_wert(80, 50, "mittel") == 34
    assert bs.chancen_wert(80, 50, "niedrig") < bs.chancen_wert(80, 50, "mittel")
    assert bs.chancen_wert(150, 150, "hoch") == 100 and bs.chancen_wert(-5, 50, "hoch") == 0
    assert bs.chancen_wert(80, 50, "unbekannt") == bs.chancen_wert(80, 50, "niedrig")


def test_phase_nutzt_aktuellen_stand_aus_analyse():
    assert bs.phase_von("IPO-Antrag") == "IPO-Pipeline"
    assert bs.phase_von("IPO-Antrag", {"aktueller_stand": "Börsengang erfolgt"}) == "Börse"
    assert bs.phase_von("Sonstiges") == "" and bs.phase_von("Staatsbeteiligung/-auftrag") == ""


def test_firmen_kennzahlen_gruppiert_und_trend():
    rows = [
        _a("Acme", 60, bewertet="2026-12-10T10:00:00+00:00", pub="Wed, 09 Dec 2026 10:00:00 GMT"),
        _a("Acme", 72, quelle="edgar_ipo", ereignis="IPO-Antrag"),
        _a("Solo", 50),
        _a("Regierung", 90, ereignis="Politik-Signal"),
    ]
    out = {f["key"]: f for f in bs.firmen_kennzahlen(rows, {})}
    assert set(out) == {"acme", "solo"}  # Politik-Signale zählen nicht als Firma
    acme = out["acme"]
    assert acme["meldungen"] == 2 and acme["quellen"] == 2 and acme["bestaetigt"] is True
    assert acme["score"] == 66 and acme["score_basis"] == 2       # Mittel aus 60 und 72
    assert acme["score_trend"] == 6 and acme["score_start"] == 60
    assert acme["phase"] == "IPO-Pipeline"
    assert acme["erste_meldung"].startswith("2026-12-09") and acme["neueste_meldung"].startswith("2026-12-10")
    assert out["solo"]["bestaetigt"] is False and out["solo"]["score_trend"] == 0


def test_firmen_sortiert_nach_chancen_wert():
    rows = [_a("Klein", 40), _a("Gross", 90, prob=90, sich="hoch")]
    assert [f["key"] for f in bs.firmen_kennzahlen(rows, {})] == ["gross", "klein"]


def test_sektor_uebersicht():
    rows = [_a("A", 80, sektoren=("KI", "Energie")), _a("B", 60, sektoren=("KI",))]
    firmen = bs.firmen_kennzahlen(rows, {})
    ue = {s["sektor"]: s for s in bs.sektor_uebersicht(rows, firmen, ["KI", "Energie", "Robotik"])}
    assert ue["KI"]["anzahl"] == 2 and ue["KI"]["schnitt_score"] == 70 and ue["KI"]["beste"] == "A"
    assert ue["Energie"]["anzahl"] == 1
    assert ue["Robotik"]["anzahl"] == 0 and ue["Robotik"]["beste"] == ""


def test_build_schreibt_neue_felder(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "assessments.json").write_text(json.dumps([_a("Acme", 77)]))
    out = bs.build(data, tmp_path / "site")
    d = json.loads((out / "data.json").read_text())
    assert d["firmen"][0]["key"] == "acme" and d["sektor_uebersicht"]
    assert (out / "index.html").exists()


def test_fehlende_felder_brechen_den_build_nicht():
    assert bs.chancen_wert(None, None, None) == 0
    rows = [{"firma": "Lücke", "ereignis": "Sonstiges", "bewertet_am": "2026-12-11T10:00:00+00:00"}]
    out = bs.firmen_kennzahlen(rows, {})
    assert out[0]["key"] == "Lücke" and out[0]["chancen_wert"] == 0 and out[0]["erste_meldung"].startswith("2026-12-11")


def test_build_gibt_firmenregister_und_zuordnung_weiter(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "firmen.json").write_text(json.dumps({
        "zuordnung": {"exa labs": "exa"},
        "firmen": {"anthropic": {"name": "Anthropic", "boersenkuerzel": "ANT", "boersennotiert": True,
                                 "status": "Börsengang erfolgt", "status_quelle": "sec_tickerliste",
                                 "ipo": {"status": "erfolgt", "ticker": "ANT"}, "signal": {"staerke": 70},
                                 "aliase": [], "intern": "nicht ausliefern"}}}), encoding="utf-8")
    out = json.loads((bs.build(data, tmp_path / "site") / "data.json").read_text(encoding="utf-8"))
    assert out["zuordnung"] == {"exa labs": "exa"}
    assert out["register"]["anthropic"]["ipo"]["ticker"] == "ANT" and "intern" not in out["register"]["anthropic"]


def test_listed_company_is_boerse_whatever_the_last_event():
    row = {"firma": "Intel", "firma_key": "intel", "ereignis": "Staatsbeteiligung/-auftrag", "score": 80,
           "eintrittswahrscheinlichkeit": 90, "sicherheit": "hoch", "bewertet_am": "2026-12-18T10:00:00+00:00", "url": "u", "quelle": "q"}
    out = bs.firmen_kennzahlen([row], {})[0]
    assert out["phase"] == "" and out["staat"]                     # Staat ist ein Merkmal, keine Phase
    out = bs.firmen_kennzahlen([row], {}, {"intel": {"boersennotiert": True}})[0]
    assert out["phase"] == "Börse" and out["staat"]


def test_register_overrides_ai_claim_of_listing():
    row = {"firma": "SB Energy", "firma_key": "sbe", "ereignis": "Börsengang erfolgt", "score": 70,
           "eintrittswahrscheinlichkeit": 90, "sicherheit": "hoch", "bewertet_am": "2026-12-18T10:00:00+00:00", "url": "u", "quelle": "q"}
    assert bs.firmen_kennzahlen([row], {})[0]["phase"] == "Börse"                                   # ohne Register: wie bisher
    assert bs.firmen_kennzahlen([row], {}, {"sbe": {"boersennotiert": False}})[0]["phase"] == "IPO-Pipeline"


def test_manual_status_sets_phase():
    row = {"firma": "Nscale", "firma_key": "nscale", "ereignis": "Sonstiges", "score": 50,
           "eintrittswahrscheinlichkeit": 50, "sicherheit": "mittel", "bewertet_am": "2026-12-18T10:00:00+00:00", "url": "u", "quelle": "q"}
    reg = {"nscale": {"boersennotiert": False, "status": "IPO geplant", "status_quelle": "manuell"}}
    assert bs.firmen_kennzahlen([row], {}, reg)[0]["phase"] == "IPO-Pipeline"


def test_phase_falls_back_to_last_phase_event_and_staat_flag():
    base = {"firma": "X", "firma_key": "x", "score": 70, "eintrittswahrscheinlichkeit": 50, "sicherheit": "mittel", "url": "u", "quelle": "q"}
    rows = [dict(base, ereignis="Finanzierungsrunde", bewertet_am="2026-12-01T00:00:00+00:00"),
            dict(base, ereignis="Staatsbeteiligung/-auftrag", bewertet_am="2026-12-10T00:00:00+00:00", url="u2")]
    out = bs.firmen_kennzahlen(rows, {}, {"x": {"boersennotiert": False}})[0]
    assert out["phase"] == "Frühphase" and out["staat"]           # Staatsauftrag ändert die Phase nicht
    only = [dict(base, ereignis="Sonstiges", bewertet_am="2026-12-10T00:00:00+00:00")]
    out = bs.firmen_kennzahlen(only, {}, {"x": {"boersennotiert": False}})[0]
    assert out["phase"] == "" and not out["staat"]                # ohne Phase: eigene Liste im Dashboard


def test_side_news_does_not_sink_the_chance_value():
    base = {"firma": "Anthropic", "firma_key": "a", "score": 82, "url": "u", "quelle": "q"}
    rows = [dict(base, ereignis="Börsengang erfolgt", eintrittswahrscheinlichkeit=100, sicherheit="hoch", bewertet_am="2026-12-16T00:00:00+00:00"),
            dict(base, ereignis="Finanzierungsrunde", eintrittswahrscheinlichkeit=45, sicherheit="niedrig", bewertet_am="2026-12-17T00:00:00+00:00")]
    out = bs.firmen_kennzahlen(rows, {}, {"a": {"boersennotiert": True}})[0]
    assert (out["chancen_wert"], out["wahrscheinlichkeit"], out["sicherheit"]) == (82, 100, "hoch")
    rows[0]["bewertet_am"] = "2026-10-01T00:00:00+00:00"                                      # älter als 30 Tage: zählt nicht mehr
    assert bs.firmen_kennzahlen(rows, {}, {"a": {"boersennotiert": True}})[0]["sicherheit"] == "niedrig"
    rows = [dict(base, ereignis="Finanzierungsrunde", eintrittswahrscheinlichkeit=60, sicherheit="hoch", bewertet_am="2026-12-10T00:00:00+00:00"),
            dict(base, ereignis="Sonstiges", eintrittswahrscheinlichkeit=10, sicherheit="niedrig", bewertet_am="2026-12-17T00:00:00+00:00")]
    assert bs.firmen_kennzahlen(rows, {}, {"a": {"boersennotiert": False}})[0]["chancen_wert"] == 49


def test_analyses_are_split_into_files(tmp_path):
    an = {"a/b ö": {"urteil": "positiv", "fazit": "lang", "analysiert_am": "2026-12-20",
                    "markt": {"eigener_ticker": "AB", "kennzahlen": {"AB": {"kurs": 5}, "QQQ": {"kurs": 1}}}},
          "ohne": {"urteil": "neutral", "analysiert_am": "2026-12-20"}}
    light = bs.write_analyses(an, tmp_path)
    assert light["a/b ö"]["kennzahlen"] == {"kurs": 5} and "fazit" not in light["a/b ö"] and light["ohne"]["kennzahlen"] is None
    assert json.loads((tmp_path / "analysen" / f"{light['a/b ö']['datei']}.json").read_text(encoding="utf-8")) == an["a/b ö"]


def test_score_is_smoothed_over_recent_ratings_only():
    r = lambda s, day: {"score": s, "bewertet_am": f"2026-12-{day:02d}T10:00:00+00:00"}  # noqa: E731
    assert bs.score_glatt([r(54, 17), r(73, 18), r(72, 19), r(60, 20), r(64, 21)]) == (65, 5)
    assert bs.score_glatt([r(10, 1), r(80, 20)]) == (80, 1)                            # älter als 14 Tage zählt nicht
    assert bs.score_glatt([r(0, 15)] + [r(50, 16 + n) for n in range(5)]) == (50, 5)   # höchstens 5
