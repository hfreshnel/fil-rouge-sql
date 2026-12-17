import io
import json
import zipfile

import pandas as pd
import pytest

from collecte import astuce_gtfs_collector as astuce


def creer_archive(chemin, arret_bus="01"):
    fichiers = {
        "agency": "agency_id\nA\nF\n",
        "routes": "route_id,agency_id,route_type\nB,A,3\nM,A,1\nF,F,4\n",
        "trips": "route_id,service_id,trip_id,shape_id\nB,S,001,T\nM,S,002,T\nF,X,003,U\n",
        "stop_times": (
            "trip_id,stop_id,arrival_time,stop_sequence\n"
            "001,02,25:30:00,10\n"
            f"001,{arret_bus},25:15:00,2\n002,02,08:00:00,1\n003,03,12:00:00,1\n"
        ),
        "stops": (
            "stop_id,location_type,parent_station\n"
            "01,0,P\n02,0,P\n03,0,Q\nP,1,\nQ,1,\n"
        ),
        "calendar_dates": "service_id,date,exception_type\nS,20261215,1\nX,20261216,1\n",
        "shapes": "shape_id,shape_pt_sequence\nT,1\nT,2\nU,1\n",
        "transfers": "from_stop_id,to_stop_id\n01,02\n01,03\n03,02\n",
        "feed_info": "feed_version\n0001\n",
    }
    with zipfile.ZipFile(chemin, "w") as archive:
        for nom, texte in fichiers.items():
            archive.writestr(f"{nom}.txt", texte.encode("utf-8-sig"))


def test_extraction_bus_metro(tmp_path):
    archive = tmp_path / "astuce.zip"
    creer_archive(archive)
    sortie = tmp_path / "bus_metro"
    rapport = astuce.extraire(archive, sortie)

    def lire(nom):
        return pd.read_csv(sortie / f"{nom}.csv", dtype=str, na_filter=False)

    assert rapport["lignes_par_mode"] == {"bus": 1, "metro": 1}
    assert rapport["volumes"]["stop_times"] == {"source": 4, "extrait": 3}
    assert rapport["version_gtfs"] == "0001"
    assert rapport == json.loads((sortie / "rapport_extraction.json").read_text(encoding="utf-8"))
    assert lire("routes").route_id.tolist() == ["B", "M"]
    assert lire("trips").trip_id.tolist() == ["001", "002"]
    assert lire("stop_times").arrival_time.tolist() == ["25:15:00", "25:30:00", "08:00:00"]
    assert lire("stops").stop_id.tolist() == ["01", "02", "P"]
    assert lire("transfers").values.tolist() == [["01", "02"]]
    assert lire("calendar_dates").service_id.tolist() == ["S"]
    assert lire("agency").agency_id.tolist() == ["A"]
    assert lire("shapes").shape_id.tolist() == ["T", "T"]


def test_arret_manquant_bloque_extraction(tmp_path):
    archive = tmp_path / "astuce.zip"
    creer_archive(archive, arret_bus="inconnu")
    sortie = tmp_path / "bus_metro"
    with pytest.raises(ValueError, match="inconnu"):
        astuce.extraire(archive, sortie)
    assert not sortie.exists()


def test_rang_duplique_dans_une_course(tmp_path):
    archive = tmp_path / "astuce.zip"
    creer_archive(archive)
    tables = astuce.lire_gtfs(archive)
    tables["stop_times"].loc[0, "stop_sequence"] = "02"
    with pytest.raises(ValueError, match="même rang"):
        astuce.filtrer_bus_metro(tables)


def test_telechargement_preserve_les_versions(tmp_path, monkeypatch):
    archive = tmp_path / "astuce.zip"
    creer_archive(archive)
    original = archive.read_bytes()

    def ouvrir(url, timeout):
        return io.BytesIO(archive.read_bytes())

    monkeypatch.setattr(astuce.urllib.request, "urlopen", ouvrir)
    dossier = tmp_path / "raw"
    premiere = astuce.telecharger(dossier)
    assert astuce.telecharger(dossier) == premiere

    with zipfile.ZipFile(archive, "a") as source:
        source.writestr("calendar.txt", "service_id\nS\n")
    seconde = astuce.telecharger(dossier)
    assert premiere != seconde
    assert premiere.read_bytes() == original
    assert seconde.read_bytes() == archive.read_bytes()
