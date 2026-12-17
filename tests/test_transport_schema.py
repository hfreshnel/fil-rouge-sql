"""Vérification optionnelle en PostgreSQL 17 jetable, sans connexion à la base du projet."""
import json
import os
from pathlib import Path
import subprocess

import pyarrow as pa
import pyarrow.csv as csv
import pyarrow.parquet as pq
import pytest

from transform.clean_gtfs import executer


pytestmark = pytest.mark.skipif(
    os.getenv("RIVEO_TEST_POSTGRES") != "1", reason="Docker local requis, activer RIVEO_TEST_POSTGRES=1"
)
SQL = Path(__file__).resolve().parents[1] / "sql"
TABLES = (
    "feed_info", "agencies", "routes", "stops", "shapes", "transfers", "service_dates",
    "trips", "stop_times", "service_profiles", "line_calendar",
)


def copier(nom, table):
    """COPY avec les colonnes du Parquet, sans les colonnes générées par PostgreSQL."""
    assert all(c.isidentifier() and c.isascii() for c in table.column_names)
    colonnes = ", ".join(table.column_names)
    flux = pa.BufferOutputStream()
    csv.write_csv(table, flux, write_options=csv.WriteOptions(include_header=False))
    return b"".join([
        f"COPY transport.{nom} ({colonnes}) FROM STDIN WITH (FORMAT CSV);\n".encode(),
        flux.getvalue(), b"\\.\n",
    ])


def verifier_lot(dossier, cas_particulier=b""):
    rapport = json.loads((dossier / "cleaning_report.json").read_text(encoding="utf-8"))
    assert rapport["statut"] == "succes" and rapport["simulation"] is False
    assert set(rapport["fichiers"]) == set(TABLES)
    migration = (SQL / "fr_04_transport_schema.sql").read_bytes()
    # Les scripts 01-03 s'exécutent uniquement dans une instance vierge sans volume hôte.
    script = [
        b"SET client_min_messages = warning; SET TIME ZONE 'UTC'; SET plpgsql.check_asserts = on;",
        (SQL / "fr_01_schema.sql").read_bytes(),
        b"""
        INSERT INTO venues(name, name_norm, source, lat, lon) VALUES ('Test', 'test', 'test', 49.41, 1.1);
        INSERT INTO events(event_uid, venue_id, title) VALUES (10, 1, 'Test');
        INSERT INTO event_occurrences VALUES (10, '2024-01-29 08:00Z', '2024-01-29 09:00Z');
        INSERT INTO counters VALUES ('C', 'Test', 49.41, 1.1);
        INSERT INTO counts_hourly(counter_id, ts, passages)
        SELECT 'C', t, CASE WHEN t >= '2024-01-29' THEN 20 ELSE 10 END
        FROM generate_series('2024-01-01 00:00Z'::timestamptz, '2024-01-29 23:00Z', '1 hour') t;
        """,
        (SQL / "fr_02_requetes_metier.sql").read_bytes(),
        (SQL / "fr_03_indice.sql").read_bytes(),
        b"CREATE TEMP TABLE avant AS SELECT * FROM public.v_indice_evenement;",
        migration, b"BEGIN;",
    ]
    controles = []
    for nom in TABLES:
        table = pq.read_table(dossier / f"{nom}.parquet")
        assert table.schema.metadata[b"source_sha256"].decode() == rapport["sha256"]
        cible = nom
        if nom == "feed_info":
            cible = "feeds"
            for col, cle in (("source_archive", "archive"), ("source_sha256", "sha256"),
                             ("source_url", "url_collecteur")):
                table = table.append_column(col, pa.array([rapport[cle]]))
        if nom in ("service_dates", "shapes"):
            repertoire, cle = ("services", "service_id") if nom == "service_dates" else ("shape_ids", "shape_id")
            uniques = table[cle].unique()
            script.append(copier(repertoire, pa.table({
                "gtfs_version": pa.repeat(rapport["version_gtfs"], len(uniques)), cle: uniques,
            })))
        script.append(copier(cible, table))
        lignes = int(rapport["fichiers"][nom]["lignes"])
        controles.append(f"ASSERT (SELECT count(*) FROM transport.{cible}) = {lignes}, '{cible}';")

    indicateurs = rapport["indicateurs"]
    controles.extend([
        "ASSERT (SELECT sum(scheduled_calls) FROM transport.service_profiles) = "
        "(SELECT count(*) FROM transport.stop_times);",
        f"ASSERT (SELECT sum(scheduled_trips) FROM transport.line_calendar) = {int(indicateurs['courses_planifiees'])};",
        "ASSERT (SELECT count(*) FROM transport.stop_times WHERE arrival_seconds >= 86400) = "
        f"{int(indicateurs['arrivees_apres_minuit'])};",
        """ASSERT NOT EXISTS (
            WITH recalcule AS (
                SELECT gtfs_version, route_id, service_date, count(*) AS courses
                FROM transport.trips JOIN transport.service_dates USING (gtfs_version, service_id)
                WHERE is_active GROUP BY gtfs_version, route_id, service_date
            )
            SELECT FROM recalcule FULL JOIN transport.line_calendar USING (gtfs_version, route_id, service_date)
            WHERE courses IS DISTINCT FROM scheduled_trips
        ), 'Calendrier par ligne';""",
        "ASSERT (SELECT indice = 2 AND nb_semaines = 4 FROM avant);",
        "ASSERT NOT EXISTS ((TABLE avant EXCEPT ALL TABLE public.v_indice_evenement) UNION ALL "
        "(TABLE public.v_indice_evenement EXCEPT ALL TABLE avant));",
        "ASSERT NOT EXISTS (SELECT FROM simulation.runs);",
        "ASSERT NOT EXISTS (SELECT FROM analytics.v_ridership_hourly);",
    ])
    script.extend([
        b"COMMIT;", migration,
        ("DO $$ BEGIN\n" + "\n".join(controles) + "\nEND $$;").encode(),
        cas_particulier, b"SELECT 'RIVEO_OK';",
    ])
    resultat = subprocess.run(
        [
            "docker", "run", "--rm", "-i", "--network", "none", "--pull=never",
            "--user", "postgres", "--tmpfs", "/tmp:rw,size=1200m", "postgres:17", "sh", "-ec",
            """initdb -D /tmp/pg -A trust -E UTF8 --locale=C >/dev/null
            pg_ctl -D /tmp/pg -l /tmp/server.log -o "-F -c wal_level=minimal -c max_wal_senders=0 -c jit=off" -w start >/dev/null
            psql -X -q -v ON_ERROR_STOP=1 -f -
            pg_ctl -D /tmp/pg -m fast -w stop >/dev/null""",
        ],
        input=b"\n".join(script), capture_output=True, timeout=300,
    )
    assert resultat.returncode == 0, resultat.stderr.decode(errors="replace")
    assert b"RIVEO_OK" in resultat.stdout


def test_schema_et_simulation(extraction_astuce, tmp_path):
    executer(extraction_astuce, tmp_path)
    verifier_lot(tmp_path / "cleaned" / extraction_astuce.name,
                 (Path(__file__).parent / "transport_controles.sql").read_bytes())


@pytest.mark.skipif(not os.getenv("RIVEO_TEST_PARQUET"), reason="Lot Astuce local facultatif")
def test_schema_lot_complet():
    verifier_lot(Path(os.environ["RIVEO_TEST_PARQUET"]))
