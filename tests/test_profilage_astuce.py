import json
from datetime import date

import pandas as pd

from chargement.profilage_astuce import (
    JOURS, coordonnees, jours_service, profil_horaires, profil_table, profiler,
)


def test_cles_et_champs_vides():
    df = pd.DataFrame({"id": ["001", "001", "1", " "], "nom": ["A", "B", "B", ""]})
    bilan = profil_table(df, ["id"])
    assert bilan["doublons_exacts"] == 0
    assert bilan["doublons_cle"] == 1
    assert bilan["cles_incompletes"] == 1
    assert bilan["colonnes"]["id"] == {"vides": 1, "distincts_non_vides": 2}


def test_coordonnees_absentes_invalides_et_hors_zone():
    bilan = coordonnees(pd.Series(["49.4", "", "92", "48.9"]), pd.Series(["1.1"] * 4))
    assert bilan == {"absentes_ou_invalides": 2, "hors_emprise_projet": 1}


def test_trajet_de_nuit_en_boucle_et_rangs_numeriques():
    horaires = pd.DataFrame({
        "trip_id": ["a", "a", "a", "b"],
        "stop_sequence": ["10", "1", "2", "1"],
        "stop_id": ["A", "A", "B", "A"],
        "arrival_time": ["25:05:00", "23:59:00", "24:00:00", "8:00:00"],
        "departure_time": ["25:05:00", "24:00:00", "24:01:00", "8:00:00"],
    })
    bilan = profil_horaires(horaires, pd.Series(["a", "b", "sans_horaire"]))
    assert bilan["arrivees_a_partir_de_24h"] == 2
    assert bilan["courses_a_partir_de_24h"] == 1
    assert bilan["derniere_arrivee_gtfs"] == "25:05:00"
    assert bilan["courses_repassant_par_un_arret"] == 1
    assert bilan["meme_heure_que_depart_precedent"] == 1
    assert bilan["arrivee_avant_depart_precedent"] == 0
    assert bilan["courses_avec_moins_de_deux_passages"] == 2


def test_horaires_incoherents():
    horaires = pd.DataFrame({
        "trip_id": ["a"] * 3, "stop_sequence": ["1", "2", "3"], "stop_id": ["A", "B", "C"],
        "arrival_time": ["10:00:00", "09:59:00", "10:60:00"],
        "departure_time": ["10:01:00", "09:58:00", ""],
    })
    bilan = profil_horaires(horaires, pd.Series(["a"]))
    assert bilan["arrivees_manquantes_ou_invalides"] == 1
    assert bilan["departs_manquants_ou_invalides"] == 1
    assert bilan["depart_avant_arrivee"] == 1
    assert bilan["arrivee_avant_depart_precedent"] == 1


def test_calendrier_hebdomadaire_et_exceptions():
    calendrier = pd.DataFrame([{
        "service_id": "S", "start_date": "20261214", "end_date": "20261221",
        **{jour: "1" if jour == "monday" else "0" for jour in JOURS},
    }])
    exceptions = pd.DataFrame({
        "service_id": ["S"] * 4, "exception_type": ["2", "1", "1", "3"],
        "date": ["20261214", "20261215", "20260230", "20261216"],
    })
    jours, erreurs = jours_service(exceptions, calendrier)
    assert jours["S"] == {date(2026, 12, 15), date(2026, 12, 21)}
    assert erreurs == 2


def test_profil_complet_sans_calendrier_hebdomadaire(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    fichiers = {
        "agency": "agency_id\nA\n",
        "feed_info": "feed_version\n0001\n",
        "routes": "route_id,agency_id,route_type,route_short_name,route_long_name\n"
                  "B,A,3,26,Bus\nM,A,1,26,Metro\n",
        "trips": "trip_id,route_id,service_id,shape_id\n001,B,X,P\n002,B,Y,P\n003,M,Y,P\n",
        "stops": "stop_id,location_type,parent_station,stop_name,stop_lat,stop_lon\n"
                 "A,0,S,Quai,49.4,1.1\nS,1,,Station,49.4,1.1\n",
        "stop_times": "trip_id,stop_id,stop_sequence,arrival_time,departure_time\n"
                      "001,A,1,12:00:00,12:00:00\n002,A,1,12:30:00,12:30:00\n"
                      "003,S,1,12:55:00,12:55:00\n",
        "calendar_dates": "service_id,date,exception_type\nX,20261215,1\nX,20261217,1\nY,20261215,1\n",
        "shapes": "shape_id,shape_pt_sequence,shape_pt_lat,shape_pt_lon\nP,1,49.4,1.1\n",
        "transfers": "from_stop_id,to_stop_id\nA,inconnu\n",
    }
    for nom, texte in fichiers.items():
        (source / f"{nom}.csv").write_text(texte, encoding="utf-8")
    sortie = tmp_path / "resultat"
    bilan = profiler(source, sortie)
    assert json.loads((sortie / "rapport_profilage.json").read_text(encoding="utf-8")) == bilan
    assert bilan["version_gtfs"] == "0001"
    assert bilan["references_invalides"]["stop_times.stop_id"] == 1
    assert bilan["references_invalides"]["transfers.to_stop_id"] == 1
    assert bilan["noms_lignes_partages"] == {"26": ["B", "M"]}
    assert bilan["calendrier"]["jours_sans_service_dans_la_periode"] == ["2026-12-16"]
    bus = bilan["calendrier"]["par_mode"]["bus"]
    assert (bus["jours_service"], bus["courses_types"], bus["courses_planifiees"]) == (2, 2, 3)
    lignes = pd.read_csv(sortie / "profil_lignes.csv").set_index("route_id")
    assert lignes.at["M", "dernier_jour"] == "2026-12-15"
    assert lignes.at["B", "dernier_jour"] == "2026-12-17"
