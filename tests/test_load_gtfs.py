import json
import os
from pathlib import Path
import secrets
import subprocess
import time

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from chargement import load_gtfs
from transform.clean_gtfs import executer


@pytest.fixture
def lot(extraction_astuce, tmp_path):
    executer(extraction_astuce, tmp_path)
    return tmp_path / "cleaned" / extraction_astuce.name


def test_preparation_et_repertoires(lot):
    rapport, tables = load_gtfs.preparer(lot)
    assert len(tables) == 13
    assert tables["feeds"]["source_sha256"].to_pylist() == [rapport["sha256"]]
    assert tables["feeds"]["gtfs_version"].to_pylist() == ["0007"]
    assert tables["shape_ids"].to_pylist() == [{"gtfs_version": "0007", "shape_id": "Z"}]
    assert tables["services"]["service_id"].to_pylist() == ["S", "T"]
    assert "venue_stops" not in tables


@pytest.mark.parametrize("champ,valeur", [("simulation", True), ("statut", "echec"), ("rejets", {"stops": 1})])
def test_refus_rapport_invalide(lot, champ, valeur):
    fichier = lot / "cleaning_report.json"
    rapport = json.loads(fichier.read_text(encoding="utf-8"))
    rapport[champ] = valeur
    fichier.write_text(json.dumps(rapport), encoding="utf-8")
    with pytest.raises(ValueError, match="Rapport incompatible"):
        load_gtfs.preparer(lot)


@pytest.mark.parametrize("fichier,motif", [
    ("raw/test.zip", "SHA-256"),
    ("bus_metro/test/trips.csv", "modifié"),
    ("quarantaine/test/controle.json", "dernier contrôle"),
])
def test_refus_provenance_modifiee(lot, tmp_path, fichier, motif):
    (tmp_path / fichier).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match=motif):
        load_gtfs.preparer(lot)


@pytest.mark.parametrize("col,valeur", [("gtfs_version", "0008"), ("data_nature", "synthetic")])
def test_refus_ligne_etrangere(lot, col, valeur):
    chemin = lot / "routes.parquet"
    table = pq.read_table(chemin)
    valeurs = table[col].to_pylist()
    valeurs[-1] = valeur
    pq.write_table(table.set_column(table.schema.get_field_index(col), col, pa.array(valeurs)), chemin)
    with pytest.raises(ValueError, match=col):
        load_gtfs.preparer(lot)


def test_refus_parquet_incomplet(lot):
    chemin = lot / "stop_times.parquet"
    pq.write_table(pq.read_table(chemin).slice(0, 3), chemin)
    with pytest.raises(ValueError, match="Volume incohérent"):
        load_gtfs.preparer(lot)


def test_refus_metadonnees_parquet(lot):
    chemin = lot / "shapes.parquet"
    pq.write_table(pq.read_table(chemin).replace_schema_metadata({}), chemin)
    with pytest.raises(ValueError, match="autre archive"):
        load_gtfs.preparer(lot)


def test_controle_hors_ligne(lot, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["load_gtfs", "--input", str(lot), "--check-only"])
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: pytest.fail("Connexion inattendue"))
    assert load_gtfs.main() == 0
    assert json.loads(capsys.readouterr().out)["statut"] == "fichiers_valides"


@pytest.fixture
def postgres_jetable():
    """Un serveur indépendant du PG_DSN, sur un port aléatoire de la boucle locale."""
    if os.getenv("RIVEO_TEST_POSTGRES") != "1":
        pytest.skip("Le test d'import nécessite Docker et RIVEO_TEST_POSTGRES=1")
    mdp = secrets.token_hex(24)
    conteneur = subprocess.check_output([
        "docker", "run", "--rm", "-d", "--pull=never", "-p", "127.0.0.1::5432",
        "--tmpfs", "/var/lib/postgresql/data:rw,size=1200m", "-e", "POSTGRES_PASSWORD",
        "postgres:17", "postgres", "-F", "-c", "wal_level=minimal", "-c", "max_wal_senders=0",
    ], text=True, env={**os.environ, "POSTGRES_PASSWORD": mdp}).strip()
    try:
        adresse = subprocess.check_output(["docker", "port", conteneur, "5432/tcp"], text=True).strip()
        hote, port = adresse.split(":")
        assert hote == "127.0.0.1"
        for _ in range(60):
            try:
                conn = psycopg.connect(host=hote, port=port, dbname="postgres", user="postgres",
                                       password=mdp, connect_timeout=2, autocommit=True)
                break
            except psycopg.OperationalError:
                time.sleep(0.5)
        else:
            pytest.fail("PostgreSQL de test indisponible")
        with conn:
            conn.execute((load_gtfs.RACINE / "sql/fr_01_schema.sql").read_text(encoding="utf-8"))
            conn.execute("INSERT INTO public.venues (name, name_norm, source) VALUES ('Test', 'test', 'test')")
            yield conn
    finally:
        subprocess.run(["docker", "stop", "--time", "3", conteneur], check=True, capture_output=True)


def test_transaction_et_idempotence(postgres_jetable, lot):
    conn = postgres_jetable
    rapport, tables = load_gtfs.preparer(lot)
    with pytest.raises(ValueError, match="Schéma transport absent"):
        load_gtfs.charger(conn, rapport, tables)

    # L'échec intervient après le dernier COPY. Même la migration doit être annulée.
    calendrier = tables["line_calendar"]
    pos = calendrier.schema.get_field_index("scheduled_trips")
    invalide = calendrier.set_column(pos, "scheduled_trips", pa.repeat(5, len(calendrier)))
    with pytest.raises(ValueError, match="divergent"):
        load_gtfs.charger(conn, rapport, {**tables, "line_calendar": invalide}, initialiser=True)
    assert conn.execute("SELECT to_regclass('transport.feeds')").fetchone() == (None,)

    premier = load_gtfs.charger(conn, rapport, tables, initialiser=True)
    assert premier["statut"] == "charge"
    assert premier["offre_planifiee"]["bus"]["courses"] == 3
    assert premier["offre_planifiee"]["metro"]["courses"] == 2
    date = conn.execute("SELECT imported_at FROM transport.feeds").fetchone()
    assert load_gtfs.charger(conn, rapport, tables) == {**premier, "statut": "deja_charge"}
    assert conn.execute("SELECT imported_at FROM transport.feeds").fetchone() == date
    with pytest.raises(ValueError, match="Conflit"):
        load_gtfs.charger(conn, {**rapport, "sha256": "a" * 64}, tables)
    assert conn.execute("SELECT count(*) FROM public.venues").fetchone() == (1,)
    assert conn.execute("SELECT count(*) FROM simulation.runs").fetchone() == (0,)
    assert conn.execute("SELECT route_long_name_raw FROM transport.routes WHERE route_id = '01'").fetchone() == (
        "  Gare  de\nRouen  ",
    )
    with conn.transaction(force_rollback=True):
        conn.execute("DELETE FROM transport.line_calendar WHERE route_id = '01'")
        with pytest.raises(ValueError, match="Volume en base"):
            load_gtfs.charger(conn, rapport, tables)
    with conn.transaction(force_rollback=True):
        conn.execute("UPDATE transport.service_profiles SET scheduled_calls = scheduled_calls + 1")
        with pytest.raises(ValueError, match="profils horaires"):
            load_gtfs.charger(conn, rapport, tables)


@pytest.mark.skipif(not os.getenv("RIVEO_TEST_PARQUET"), reason="Lot Astuce local facultatif")
def test_import_complet_et_relance(postgres_jetable):
    rapport, tables = load_gtfs.preparer(Path(os.environ["RIVEO_TEST_PARQUET"]))
    premier = load_gtfs.charger(postgres_jetable, rapport, tables, initialiser=True)
    assert premier["statut"] == "charge"
    assert premier["volumes"]["stop_times"] == rapport["fichiers"]["stop_times"]["lignes"]
    assert load_gtfs.charger(postgres_jetable, rapport, tables) == {**premier, "statut": "deja_charge"}
