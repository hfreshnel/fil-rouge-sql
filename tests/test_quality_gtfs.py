import json

import pandas as pd
import pytest

from etl.quality_gtfs import ControleGTFS, verifier_structure
from transform.clean_gtfs import executer, lire_extraction, transformer


@pytest.mark.parametrize("table,colonne,index,valeur,motif", [
    ("routes", "agency_id", 0, "X", "agency_id_inconnu"),
    ("routes", "route_type", 0, "4", "mode_invalide"),
    ("trips", "trip_id", 1, "001", "cle_dupliquee"),
    ("trips", "service_id", 0, "absent", "service_id_inconnu"),
    ("stops", "stop_id", 0, " ", "cle_incomplete"),
    ("stops", "stop_lat", 2, "92", "coordonnees_invalides"),
    ("stops", "stop_lon", 1, "illisible", "coordonnees_invalides"),
    ("stops", "parent_station", 1, "02", "parent_station_inconnu"),
    ("stop_times", "stop_id", 1, "P", "stop_id_inconnu"),
    ("stop_times", "stop_sequence", 1, "01", "cle_dupliquee"),
    ("stop_times", "arrival_time", 0, "08:80:00", "arrival_time_invalide"),
    ("stop_times", "departure_time", 0, "07:59:59", "depart_avant_arrivee"),
    ("stop_times", "arrival_time", 1, "07:00:00", "chronologie_inversee"),
    ("stop_times", "pickup_type", 0, "5", "pickup_type_invalide"),
    ("shapes", "shape_dist_traveled", 0, "0.5", "distance_decroissante"),
    ("transfers", "min_transfer_time", 1, "", "duree_minimale_requise"),
    ("calendar_dates", "date", 1, "20260230", "date_invalide"),
])
def test_anomalie_bloque_le_lot(extraction_astuce, table, colonne, index, valeur, motif):
    sources, _ = lire_extraction(extraction_astuce)
    if table == "shapes":
        sources["shapes"].loc[1, "shape_dist_traveled"] = "1"
    sources[table].loc[index, colonne] = valeur
    controle = ControleGTFS()
    with pytest.raises(ValueError, match="quarantaine"):
        transformer(sources, controle)
    assert index in controle.erreurs[table, motif]


def test_suppression_du_seul_jour_rejette_la_course_sans_service(extraction_astuce):
    sources, _ = lire_extraction(extraction_astuce)
    sources["calendar_dates"].loc[2, "exception_type"] = "2"
    controle = ControleGTFS()
    with pytest.raises(ValueError, match="quarantaine"):
        transformer(sources, controle)
    index = controle.erreurs["trips", "service_sans_date_active"]
    assert sources["trips"].loc[index, "trip_id"].tolist() == ["002"]


def test_structure_et_provenance(extraction_astuce, tmp_path):
    with pytest.raises(ValueError, match="colonnes absentes"):
        verifier_structure("stop_times", pd.DataFrame({"trip_id": ["1"]}))
    with pytest.raises(ValueError, match="vide"):
        verifier_structure("agency", pd.DataFrame(columns=["agency_id", "agency_name", "agency_timezone"]))
    (tmp_path / "raw" / "test.zip").write_bytes(b"autre contenu")
    with pytest.raises(ValueError, match="empreinte"):
        executer(extraction_astuce, tmp_path)
    assert not (tmp_path / "cleaned").exists()


def test_quarantaine_ligne_source_et_dernier_lot_preserve(extraction_astuce, tmp_path):
    executer(extraction_astuce, tmp_path)
    sortie = tmp_path / "cleaned" / "test"
    avant = {f.name: f.read_bytes() for f in sortie.iterdir()}
    chemin = extraction_astuce / "stops.csv"
    df = pd.read_csv(chemin, dtype=str, na_filter=False)
    df.loc[1, ["stop_lat", "stop_name"]] = ["??", ""]
    df.to_csv(chemin, index=False)
    with pytest.raises(ValueError, match="quarantaine"):
        executer(extraction_astuce, tmp_path)
    dossier = tmp_path / "quarantaine" / "test"
    rejet = json.loads((dossier / "rejets.jsonl").read_text(encoding="utf-8"))
    assert rejet["table_source"] == "stops"
    assert rejet["numero_enregistrement"] == 2
    assert rejet["stop_lat"] == "??"
    assert set(rejet["motifs"]) == {"nom_absent", "coordonnees_invalides"}
    bilan = json.loads((dossier / "controle.json").read_text(encoding="utf-8"))
    assert bilan["statut"] == "echec"
    assert bilan["rejets"]["stops"]["lignes"] == 1
    assert {f.name: f.read_bytes() for f in sortie.iterdir()} == avant
