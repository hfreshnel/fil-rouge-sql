"""Agrégation horaire incrémentale et durable du GTFS-RT. Aucune purge."""
import argparse
from collections import defaultdict
from datetime import timezone
import json
import os
from pathlib import Path
import shutil

VERSION = "realtime-clean-1"
SOURCES = ("positions_transdev", "positions_tni", "horaires_transdev",
           "horaires_tae", "horaires_tni")
KINDS = ("position", "course", "passage")
FIELDS = ("observations", "deleted_count", "trip_exact_count",
          "passage_exact_count", "coordinate_valid_count",
          "trip_delay_count", "trip_delay_sum", "arrival_delay_count",
          "arrival_delay_sum", "departure_delay_count", "departure_delay_sum")
KEY = "transformation_version,gtfs_version,source,hour_utc,kind,mode_transport,route_id,stop_id"
UPSERT = (
    "INSERT INTO realtime.hourly_metrics AS h (" + KEY + "," + ",".join(FIELDS)
    + ") VALUES (" + ",".join(["%s"] * (8 + len(FIELDS))) + ") "
    + "ON CONFLICT (" + KEY + ") DO UPDATE SET "
    + ",".join(f"{name}=h.{name}+EXCLUDED.{name}" for name in FIELDS)
)
QUERIES = {
    # Cols communes: mode, route RT, arret RT, deleted, correspondance course,
    # correspondance passage, coordonnees valides, delai course/arrivee/depart.
    "position": """SELECT mode_transport,route_id,stop_id,is_deleted,trip_match,
                    passage_match,coordinates_valid,NULL::bigint,NULL::bigint,NULL::bigint
                   FROM realtime.vehicle_positions
                   WHERE transformation_version=%s AND gtfs_version=%s AND source=%s AND sha256=%s""",
    "course": """SELECT mode_transport,route_id,NULL::text,is_deleted,trip_match,
                  NULL::text,NULL::boolean,trip_delay,NULL::bigint,NULL::bigint,stop_update_count
                 FROM realtime.trip_updates
                 WHERE transformation_version=%s AND gtfs_version=%s AND source=%s AND sha256=%s""",
    "passage": """SELECT mode_transport,route_id,stop_id,is_deleted,trip_match,
                   passage_match,NULL::boolean,NULL::bigint,arrival_delay,departure_delay
                  FROM realtime.stop_time_updates
                  WHERE transformation_version=%s AND gtfs_version=%s AND source=%s AND sha256=%s""",
}


def hour_utc(dt):
    if dt.tzinfo is None:
        raise ValueError("Horodatage sans fuseau")
    return dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def add_metrics(groups, kind, row):
    mode, route, stop, deleted, trip_match, passage_match, coords, trip, arrival, departure = row[:10]
    v = groups[(kind, mode, route, stop)]
    v[0] += 1
    if deleted:
        v[1] += 1
        return
    exact = trip_match == "exact"
    v[2] += int(exact)
    v[3] += int(exact and passage_match == "exact")
    v[4] += int(coords is True)
    # Les NULL restent inconnus; les valeurs negatives et zero sont valides.
    # Les retards RT sont publies tels quels, y compris si course non appariée.
    for i, delay in ((5, trip), (7, arrival), (9, departure)):
        if delay is not None:
            v[i] += 1
            v[i+1] += delay


def aggregate_rows(rows_by_kind, expected):
    groups = defaultdict(lambda: [0]*len(FIELDS))
    totals = dict.fromkeys(KINDS, 0)
    expected_stops = 0
    for kind in KINDS:
        for row in rows_by_kind(kind):
            totals[kind] += 1
            if kind == "course":
                n = row[10]
                if type(n) is not int or n < 0:
                    raise ValueError("Nombre de passages par course invalide")
                expected_stops += n
            add_metrics(groups, kind, row)
    if (totals["position"] != expected["vehicle"] or totals["course"] != expected["trip_update"]
            or totals["passage"] != expected_stops):
        raise ValueError("Archive incomplète : volumes source/détails incohérents")
    if sum(v[0] for v in groups.values()) != sum(totals.values()):
        raise ValueError("Total des agrégats incohérent")
    return groups, totals


def read_expected(record_json, source, sha):
    record = json.loads(record_json)
    expected = record["counts"]
    if (record["source"] != source or record["sha256"] != sha
            or record["status"] not in ("ok", "empty")
            or any(type(expected.get(k)) is not int or expected[k] < 0
                   for k in ("vehicle", "trip_update", "alert"))
            or expected["alert"] != 0
            or (source.startswith("positions_") and expected["trip_update"] != 0)
            or (source.startswith("horaires_") and expected["vehicle"] != 0)):
        raise ValueError("Metadonnee de publication incoherente")
    return expected


def iter_rows(cur, kind, key):
    cur.execute(QUERIES[kind], key)
    while True:
        batch = cur.fetchmany(8192)
        if not batch:
            break
        yield from batch


def run(root, version, max_archives):
    import psycopg
    from dotenv import load_dotenv
    from etl.retention_astuce_realtime import read_journals
    if shutil.disk_usage(root).free < 15*1024**3:
        raise ValueError("Moins de 15 Gio libres sur le disque du projet")
    load_dotenv(".env")
    migration = Path(__file__).resolve().parents[1] / "sql/fr_09_astuce_realtime_aggregates.sql"
    with psycopg.connect(os.environ["PG_DSN"]) as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '120s'")
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "metropole":
                raise ValueError("Base attendue : metropole")
            # Verrou commun au chargeur realtime, jusqu'au COMMIT.
            cur.execute("SELECT pg_advisory_xact_lock(8110708)")
            cur.execute("SELECT source_sha256 FROM transport.feeds WHERE gtfs_version=%s", (version,))
            ref = cur.fetchone()
            if not ref:
                raise ValueError("Version GTFS absente")
            journal = read_journals(root, version, ref[0])
            if journal["pending"]:
                raise ValueError("Des collectes restent a importer : lancer le replay")
            # Confirmer les collectes dans la base avant toute agregation.
            records = journal["records"]
            ids = list(records)
            for i in range(0, len(ids), 2000):
                group = ids[i:i+2000]
                cur.execute("""SELECT collection_id,record_json FROM realtime.collection_metadata
                     WHERE transformation_version=%s AND gtfs_version=%s AND collection_id=ANY(%s::text[])""",
                            (VERSION, version, group))
                actual = dict(cur.fetchall())
                if any(actual.get(rid) != records[rid][0] for rid in group):
                    raise ValueError("Collecte non confirmee dans PostgreSQL")
            cur.execute(migration.read_text(encoding="utf-8"))
            # Une publication recue tardivement avec une date anterieure au
            # bucket deja enregistre impose une reconciliation explicite.
            cur.execute("""SELECT count(*) FROM realtime.aggregation_archives a
                JOIN realtime.collection_metadata m USING (transformation_version,gtfs_version,source,sha256)
                WHERE a.transformation_version=%s AND a.gtfs_version=%s
                  AND m.status IN ('ok','empty') AND m.collected_at < a.first_collected_at""", (VERSION, version))
            if cur.fetchone()[0]:
                raise ValueError("Collecte anterieure au registre : reconciliation requise")
            # Premier instant de collecte par archive, non l'heure d'arrivee
            # estimee du vehicule. DISTINCT ON choisit une preuve deterministe.
            cur.execute("""WITH candidates AS (
                  SELECT DISTINCT ON (m.source,m.sha256)
                         m.source,m.sha256,m.collected_at,m.record_json
                  FROM realtime.collection_metadata m
                  WHERE m.transformation_version=%s AND m.gtfs_version=%s
                    AND m.source=ANY(%s::text[]) AND m.sha256 IS NOT NULL AND m.status IN ('ok','empty')
                    AND NOT EXISTS (SELECT 1 FROM realtime.aggregation_archives a
                        WHERE a.transformation_version=m.transformation_version AND a.gtfs_version=m.gtfs_version
                          AND a.source=m.source AND a.sha256=m.sha256)
                  ORDER BY m.source,m.sha256,m.collected_at,m.collection_id
                )
                SELECT * FROM candidates ORDER BY collected_at,source,sha256 LIMIT %s""",
                (VERSION, version, list(SOURCES), max_archives))
            candidates = cur.fetchall()
            added = dict.fromkeys(KINDS, 0)
            for source, sha, collected_at, record in candidates:
                key = (VERSION, version, source, sha)
                expected = read_expected(record, source, sha)
                groups, totals = aggregate_rows(lambda k: iter_rows(cur, k, key), expected)
                # Enregistrement et upsert dans la meme transaction : aucune
                # contribution ne peut etre rejouee deux fois apres une coupure.
                cur.execute("""INSERT INTO realtime.aggregation_archives
                    (transformation_version,gtfs_version,source,sha256,first_collected_at,positions,courses,passages)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (*key, collected_at, *(totals[k] for k in KINDS)))
                if cur.rowcount != 1:
                    raise ValueError("Conflit registre : transaction annulee")
                if groups:
                    cur.executemany(UPSERT, [(*key[:3], hour_utc(collected_at), *group, *metrics)
                                             for group, metrics in groups.items()])
                for kind in KINDS:
                    added[kind] += totals[kind]
            cur.execute("""SELECT count(*),coalesce(sum(positions),0),coalesce(sum(courses),0),coalesce(sum(passages),0)
                     FROM realtime.aggregation_archives WHERE transformation_version=%s AND gtfs_version=%s""", (VERSION, version))
            registered, *counts = cur.fetchone()
            totals_registered = dict(zip(KINDS, map(int,counts)))
            cur.execute("""SELECT kind,sum(observations),count(*) FROM realtime.hourly_metrics
                        WHERE transformation_version=%s AND gtfs_version=%s GROUP BY kind""", (VERSION, version))
            sums = dict.fromkeys(KINDS, 0)
            n_groups = 0
            for kind, n, groups_n in cur:
                sums[kind] = int(n)
                n_groups += groups_n
            if sums != totals_registered:
                raise ValueError("Registre et agrégats différents : transaction annulee")
            cur.execute("""SELECT count(*) FROM (
                      SELECT DISTINCT m.source,m.sha256 FROM realtime.collection_metadata m
                      WHERE m.transformation_version=%s AND m.gtfs_version=%s
                        AND m.source=ANY(%s::text[]) AND m.status IN ('ok','empty') AND m.sha256 IS NOT NULL
                        AND NOT EXISTS (SELECT 1 FROM realtime.aggregation_archives a
                          WHERE a.transformation_version=m.transformation_version AND a.gtfs_version=m.gtfs_version
                            AND a.source=m.source AND a.sha256=m.sha256)) r""", (VERSION, version, list(SOURCES)))
            pending = cur.fetchone()[0]
            cur.execute("""SELECT pg_total_relation_size('realtime.aggregation_archives')
                         + pg_total_relation_size('realtime.hourly_metrics')""")
            size = cur.fetchone()[0]
            # Verification exacte avec les details encore presents lors de ce
            # pilote sans purge. Les archives deja agregees pourront etre purgees
            # seulement dans une prochaine etape avec un controle adapte.
            actual_details = {}
            for kind, table in zip(KINDS, ("vehicle_positions","trip_updates","stop_time_updates")):
                cur.execute(f"""SELECT count(*) FROM realtime.{table} t
                    JOIN realtime.aggregation_archives a USING (transformation_version,gtfs_version,source,sha256)
                    WHERE t.transformation_version=%s AND t.gtfs_version=%s""", (VERSION, version))
                actual_details[kind] = cur.fetchone()[0]
                if pending == 0:
                    cur.execute(f"""SELECT count(*) FROM realtime.{table}
                              WHERE transformation_version=%s AND gtfs_version=%s""", (VERSION, version))
                    if cur.fetchone()[0] != actual_details[kind]:
                        raise ValueError("Des details ne sont rattaches a aucune archive agregee")
            if actual_details != totals_registered:
                raise ValueError("Details et registre differents : transaction annulee")
    return dict(statut="agregation_terminee",gtfs_version=version,archives_nouvelles=len(candidates),
                archives_agregees_total=registered,archives_restantes=pending,
                observations_nouvelles=added,observations_agregees=sums,
                details_verifies=actual_details,groupes_horaires=n_groups,
                octets_agregats=size,volumes_conformes=True,purge=False)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("data/astuce/realtime"))
    p.add_argument("--gtfs-version", default="25903")
    p.add_argument("--max-archives", type=int, default=100)
    args = p.parse_args()
    if not 1 <= args.max_archives <= 500:
        p.error("max-archives : 1 a 500")
    from etl.run_astuce_realtime import exclusive
    try:
        with exclusive(args.root.resolve()):
            result = run(args.root.resolve(), args.gtfs_version, args.max_archives)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except Exception as exc:
        # Ne pas afficher de DSN ou de mot de passe.
        print(json.dumps(dict(statut="aggregation_interrompue",type=type(exc).__name__,
             message=str(exc) if isinstance(exc, (ValueError, KeyError, FileNotFoundError)) else
             "Verifier PostgreSQL, les droits et le verrou; transaction annulee si non confirmee.",
             purge=False), ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
