import json
from datetime import date, time

import pandas as pd
import pyarrow.parquet as pq
import pytest

from etl.quality_gtfs import ControleGTFS
from transform.clean_gtfs import (
    calendrier_service, executer, famille_ligne, lire_extraction, origine_utc, secondes_gtfs, transformer,
)


@pytest.fixture
def tables(extraction_astuce):
    sources, _ = lire_extraction(extraction_astuce)
    return transformer(sources, ControleGTFS())


def test_secondes_gtfs():
    valeurs = secondes_gtfs(pd.Series(["9:00:00", "24:00:00", "28:58:00", "12:60:00", ""]))
    assert valeurs.iloc[:3].tolist() == [32400, 86400, 104280]
    assert valeurs.iloc[3:].isna().all()


def test_familles_distinctes_selon_exploitant():
    assert famille_ligne("bus", "TAE", "311") == "scolaire"
    assert famille_ligne("bus", "TCAR", "311") == "bus_autre"
    assert famille_ligne("bus", "TCAR", "T5") == "teor"
    assert famille_ligne("bus", "TAE", "F9") == "fast"


def test_origine_gtfs_aux_changements_heure():
    # Midi de Paris moins douze heures écoulées, même les dimanches de transition.
    jours = pd.Series([date(2026, 3, 29), date(2026, 10, 25)])
    utc = origine_utc(jours)
    assert utc.iloc[0] == pd.Timestamp("2026-03-28 22:00:00Z")
    assert utc.iloc[1] == pd.Timestamp("2026-10-24 23:00:00Z")


def test_referentiels_et_correspondances(tables):
    lignes = tables["routes"].set_index("route_id")
    assert lignes.loc["01", "route_long_name"] == "Gare de Rouen"
    assert lignes.loc["01", "route_long_name_raw"] == "  Gare  de\nRouen  "
    assert lignes.loc["01", "route_family"] == "fast"
    assert lignes.loc["02", "mode"] == "metro"
    arrets = tables["stops"].set_index("stop_id")
    assert arrets.loc["P", "station_route_count"] == 2
    assert arrets.loc["P", "station_outgoing_transfers"] == 2
    assert arrets.loc["03", "station_id"] == "03"
    assert arrets.loc["01", "station_id"] == arrets.loc["02", "station_id"]
    assert pd.isna(tables["transfers"].iloc[0].min_transfer_time)
    assert tables["shapes"].shape_pt_sequence.tolist() == [2, 10]


def test_horaires_boucle_et_nuit(tables):
    trajets = tables["trips"].set_index("trip_id")
    assert trajets.loc["001", "stop_count"] == 3
    assert trajets.loc["001", "distinct_stops"] == 2
    assert trajets.loc["002", "duration_seconds"] == 80 * 60
    nuit = tables["stop_times"].query("trip_id == '002'").iloc[-1]
    assert nuit.arrival_time == "25:10:00"
    assert nuit.arrival_day_offset == 1
    assert nuit.arrival_clock == time(1, 10)


def test_profils_par_heure_et_par_jour(tables):
    profils = tables["service_profiles"]
    assert profils.scheduled_calls.sum() == 7
    boucle = profils.query("stop_id == '01' and service_hour == 8").iloc[0]
    assert (boucle.scheduled_calls, boucle.scheduled_trips) == (2, 1)
    assert (boucle.regular_pickups, boucle.regular_drop_offs) == (1, 1)
    assert profils.loc[profils.service_hour == 25, "clock_hour"].tolist() == [1]
    calendrier = tables["line_calendar"]
    assert calendrier.scheduled_trips.sum() == 5
    bus = calendrier[calendrier.route_id == "01"]
    assert bus.scheduled_trips.tolist() == [2, 1]
    assert bus.amplitude_seconds.tolist() == [17 * 3600 + 600, 1500]
    assert bus.iloc[0].last_arrival_utc == pd.Timestamp("2026-03-29 00:10:00Z")
    assert bus.iloc[1].first_departure_utc == pd.Timestamp("2026-03-29 06:00:00Z")


def test_services_hebdomadaires_modifies_par_exceptions(extraction_astuce):
    sources, _ = lire_extraction(extraction_astuce)
    sources["calendar"] = pd.DataFrame([{
        "service_id": "S", "start_date": "20260328", "end_date": "20260330",
        "monday": "1", "tuesday": "0", "wednesday": "0", "thursday": "0",
        "friday": "0", "saturday": "1", "sunday": "0",
    }])
    sources["calendar_dates"].loc[0, "exception_type"] = "2"
    dates = calendrier_service(sources, ControleGTFS())
    service = dates[dates.service_id == "S"]
    assert service.is_active.tolist() == [False, True, True]
    assert service.day_of_week.tolist() == [6, 7, 1]
    assert service.is_weekend.tolist() == [True, True, False]


def test_export_parquet_reproductible_et_source_preservee(extraction_astuce, tmp_path):
    avant = {f.name: f.read_bytes() for f in extraction_astuce.iterdir()}
    rapport = executer(extraction_astuce, tmp_path)
    sortie = tmp_path / "cleaned" / "test"
    assert rapport["statut"] == "succes" and not rapport["simulation"]
    assert rapport["rejets"] == {}
    assert rapport["avertissements"]["durees_inter_arrets_nulles"] == 1
    assert len(rapport["fichiers"]) == 11
    assert json.loads((sortie / "cleaning_report.json").read_text(encoding="utf-8")) == rapport
    original = pq.read_table(sortie / "stop_times.parquet")
    assert original["gtfs_version"].to_pylist() == ["0007"] * 7
    assert original["data_nature"].to_pylist() == ["scheduled"] * 7
    assert original.schema.metadata[b"source_sha256"].decode() == rapport["sha256"]
    assert pq.read_table(sortie / "routes.parquet")["data_nature"][0].as_py() == "official_reference"
    executer(extraction_astuce, tmp_path)
    assert pq.read_table(sortie / "stop_times.parquet").equals(original)
    assert {f.name: f.read_bytes() for f in extraction_astuce.iterdir()} == avant
