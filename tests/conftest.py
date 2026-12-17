import zipfile

import pytest


@pytest.fixture
def extraction_astuce(tmp_path):
    """Mini-réseau de test avec boucle, terminus, deux services le même jour et passage de nuit."""
    from collecte.astuce_gtfs_collector import extraire

    fichiers = {
        "agency": "agency_id,agency_name,agency_timezone\nA,Astuce,Europe/Paris\n",
        "feed_info": "feed_version,feed_start_date,feed_end_date\n0007,20260328,20260330\n",
        "routes": (
            "route_id,agency_id,route_type,route_short_name,route_long_name\n"
            '01,A,3,F1,"  Gare  de\nRouen  "\n'
            "02,A,1,Métro,Université\n"
        ),
        "trips": (
            "trip_id,route_id,service_id,direction_id,shape_id\n"
            "001,01,S,0,Z\n002,01,T,1,Z\n003,02,S,0,Z\n"
        ),
        "stops": (
            "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n"
            "P,Gare,49.41,1.1,1,\n"
            "01,Gare,49.41,1.1,0,P\n02,Gare,49.41,1.1,0,P\n"
            "03,Université,49.42,1.2,0,\n"
        ),
        "stop_times": (
            "trip_id,stop_id,stop_sequence,arrival_time,departure_time,pickup_type,drop_off_type\n"
            "001,01,1,08:00:00,08:00:00,0,1\n001,03,2,08:00:00,08:00:00,0,0\n"
            "001,01,10,08:25:00,08:25:00,1,0\n"
            "002,03,1,23:50:00,23:50:00,0,1\n002,01,2,25:10:00,25:10:00,1,0\n"
            "003,02,1,6:00:00,06:00:00,0,1\n003,03,2,06:30:00,06:30:00,1,0\n"
        ),
        "calendar_dates": "service_id,date,exception_type\nS,20260328,1\nS,20260329,1\nT,20260328,1\n",
        "shapes": (
            "shape_id,shape_pt_sequence,shape_pt_lat,shape_pt_lon,shape_dist_traveled\n"
            "Z,10,49.42,1.2,100\nZ,2,49.41,1.1,0\n"
        ),
        "transfers": "from_stop_id,to_stop_id,transfer_type,min_transfer_time\n01,02,0,\n02,01,2,90\n",
    }
    archive = tmp_path / "raw" / "test.zip"
    archive.parent.mkdir()
    with zipfile.ZipFile(archive, "w") as fichier:
        for nom, texte in fichiers.items():
            fichier.writestr(f"{nom}.txt", texte.encode("utf-8-sig"))
    dossier = tmp_path / "bus_metro" / "test"
    extraire(archive, dossier)
    return dossier
