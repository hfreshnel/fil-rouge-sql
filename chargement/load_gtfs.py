"""Import transactionnel du GTFS Astuce nettoyé. Lancer python -m chargement.load_gtfs."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv
import psycopg
from psycopg import sql
import pyarrow as pa
import pyarrow.csv as csv
import pyarrow.parquet as pq

from chargement.profilage_astuce import CLES
from collecte.astuce_gtfs_collector import DATA, URL
from transform.clean_gtfs import REFERENTIELS, empreinte


RACINE = Path(__file__).resolve().parents[1]
MIGRATION = RACINE / "sql" / "fr_04_transport_schema.sql"
FICHIERS = (
    "feed_info", "agencies", "routes", "stops", "shapes", "transfers", "service_dates",
    "trips", "stop_times", "service_profiles", "line_calendar",
)


def dernier_lot() -> Path:
    rapports = (DATA / "cleaned").glob("*/cleaning_report.json")
    dernier = max(rapports, key=lambda p: p.stat().st_mtime_ns, default=None)
    if dernier is None:
        raise ValueError("Aucun lot nettoyé. Lancer python -m transform.clean_gtfs.")
    return dernier.parent


def lire_rapport(dossier: Path) -> dict:
    racine = dossier.parent.parent
    rapport = json.loads((dossier / "cleaning_report.json").read_text(encoding="utf-8"))
    if (not isinstance(rapport, dict) or rapport.get("statut") != "succes" or rapport.get("simulation") is not False
            or rapport.get("rejets") != {} or rapport.get("extraction") != dossier.name
            or rapport.get("url_collecteur") != URL or rapport.get("fuseau") != "Europe/Paris"):
        raise ValueError("Rapport incompatible avec un lot officiel Astuce validé.")
    # Un nettoyage en échec laisse en place le dernier export valide.
    controle = racine / "quarantaine" / dossier.name / "controle.json"
    if json.loads(controle.read_text(encoding="utf-8")) != rapport:
        raise ValueError("Le dernier contrôle de nettoyage ne correspond pas au lot. Relancer le nettoyage.")
    archive = rapport["archive"]
    if Path(archive).name != archive or empreinte(racine / "raw" / archive) != rapport["sha256"]:
        raise ValueError("Archive GTFS absente ou empreinte SHA-256 incohérente.")
    sources = rapport["csv_sha256"]
    if not isinstance(sources, dict) or set(sources) not in (set(CLES), set(CLES) - {"calendar"}):
        raise ValueError("Inventaire des CSV source incohérent.")
    for nom, sha in sources.items():
        if empreinte(racine / "bus_metro" / dossier.name / f"{nom}.csv") != sha:
            raise ValueError(f"{nom}.csv modifié depuis le nettoyage.")
    if not isinstance(rapport["fichiers"], dict) or set(rapport["fichiers"]) != set(FICHIERS):
        raise ValueError("Le rapport doit décrire les onze Parquet attendus.")
    return rapport


def preparer(dossier: Path) -> tuple[dict, dict[str, pa.Table]]:
    """Valide les fichiers avant la connexion et conserve les mêmes données pour COPY."""
    dossier = dossier.resolve()
    rapport = lire_rapport(dossier)
    version = rapport["version_gtfs"]
    if not isinstance(version, str) or not version.strip():
        raise ValueError("Version GTFS manquante ou invalide.")
    tables = {}
    for nom in FICHIERS:
        fichier = dossier / f"{nom}.parquet"
        entree = rapport["fichiers"][nom]
        nature = "official_reference" if nom in REFERENTIELS else "scheduled"
        with pq.ParquetFile(fichier) as parquet:
            table = parquet.read()
        if (table.schema.metadata or {}).get(b"source_sha256") != rapport["sha256"].encode("ascii"):
            raise ValueError(f"{nom} issu d'une autre archive.")
        if len(table) != entree["lignes"] or (not len(table) and nom != "transfers"):
            raise ValueError(f"Volume incohérent pour {nom}.")
        if entree["data_nature"] != nature:
            raise ValueError(f"Nature incorrecte pour {nom}.")
        for col, valeur in (("gtfs_version", version), ("data_nature", nature)):
            if col not in table.column_names or (len(table) and table[col].unique().to_pylist() != [valeur]):
                raise ValueError(f"{nom} contient une valeur {col} incohérente.")
        if nom == "feed_info":
            if table["feed_version"].to_pylist() != [version]:
                raise ValueError("Version du producteur incohérente.")
            for col, cle in (("source_archive", "archive"), ("source_sha256", "sha256"),
                             ("source_url", "url_collecteur")):
                table = table.append_column(col, pa.array([rapport[cle]]))
            nom = "feeds"
        elif nom in ("shapes", "service_dates"):
            repertoire, cle = ("shape_ids", "shape_id") if nom == "shapes" else ("services", "service_id")
            uniques = table[cle].unique()
            tables[repertoire] = pa.table({"gtfs_version": pa.repeat(version, len(uniques)), cle: uniques})
        tables[nom] = table
    return rapport, tables


def copier(cur: psycopg.Cursor, nom: str, table: pa.Table) -> None:
    colonnes = sql.SQL(", ").join(map(sql.Identifier, table.column_names))
    requete = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT CSV, ENCODING 'UTF8')").format(
        sql.Identifier("transport", nom), colonnes
    )
    with cur.copy(requete) as copie:
        for bloc in table.to_batches(max_chunksize=32768):
            flux = pa.BufferOutputStream()
            csv.write_csv(bloc, flux, write_options=csv.WriteOptions(include_header=False))
            copie.write(memoryview(flux.getvalue()))


def verifier_base(cur: psycopg.Cursor, rapport: dict, tables: dict[str, pa.Table]) -> dict:
    version = rapport["version_gtfs"]
    volumes = {}
    for nom, table in tables.items():
        cur.execute(sql.SQL("SELECT count(*) FROM {} WHERE gtfs_version = %s").format(
            sql.Identifier("transport", nom)), (version,))
        volumes[nom] = cur.fetchone()[0]
        if volumes[nom] != len(table):
            raise ValueError(f"Volume en base incohérent pour transport.{nom} et la version {version}.")

    cur.execute("""
        SELECT sum(scheduled_calls) FROM transport.service_profiles WHERE gtfs_version = %s
    """, (version,))
    if cur.fetchone()[0] != volumes["stop_times"]:
        raise ValueError("Le total des profils horaires diffère du nombre de passages.")

    attendu = rapport["indicateurs"]
    cur.execute("""
        SELECT count(*) FROM transport.stop_times WHERE gtfs_version = %s AND arrival_day_offset > 0
    """, (version,))
    if cur.fetchone()[0] != attendu["arrivees_apres_minuit"]:
        raise ValueError("Le nombre de passages après minuit diffère du rapport de nettoyage.")

    cur.execute("""
        WITH recalcule AS (
            SELECT route_id, service_date, count(*) AS courses
            FROM transport.trips JOIN transport.service_dates USING (gtfs_version, service_id)
            WHERE gtfs_version = %s AND is_active GROUP BY route_id, service_date
        ), publie AS (
            SELECT route_id, service_date, scheduled_trips FROM transport.line_calendar WHERE gtfs_version = %s
        )
        SELECT count(*) FROM recalcule FULL JOIN publie USING (route_id, service_date)
        WHERE courses IS DISTINCT FROM scheduled_trips
    """, (version, version))
    if cur.fetchone()[0]:
        raise ValueError("Les courses planifiées par ligne et par jour divergent du calendrier.")

    cur.execute("""
        SELECT mode, count(DISTINCT route_id), sum(scheduled_trips), min(service_date), max(service_date)
        FROM transport.line_calendar JOIN transport.routes USING (gtfs_version, route_id)
        WHERE gtfs_version = %s GROUP BY mode ORDER BY mode
    """, (version,))
    offre = {mode: {"lignes": lignes, "courses": courses, "debut": debut.isoformat(), "fin": fin.isoformat()}
             for mode, lignes, courses, debut, fin in cur.fetchall()}
    if ({m: o["lignes"] for m, o in offre.items()} != attendu["lignes_par_mode"]
            or sum(o["courses"] for o in offre.values()) != attendu["courses_planifiees"]
            or min(o["debut"] for o in offre.values()) != attendu["premier_jour"]
            or max(o["fin"] for o in offre.values()) != attendu["dernier_jour"]):
        raise ValueError("L'offre chargée diffère des indicateurs de nettoyage.")
    return {"volumes": volumes, "offre_planifiee": offre}


def charger(conn: psycopg.Connection, rapport: dict, tables: dict[str, pa.Table],
            initialiser: bool = False) -> dict:
    """Une transaction pour toute la version, sans écrasement des données déjà présentes."""
    version, sha = rapport["version_gtfs"], rapport["sha256"]
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '15s'")
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('riveo.transport.import'))")
        cur.execute("SELECT to_regclass('public.venues'), to_regclass('transport.feeds')")
        lieux, flux = cur.fetchone()
        if not lieux:
            raise ValueError("La base cible ne contient pas public.venues. Vérifier PG_DSN.")
        if not flux:
            if not initialiser:
                raise ValueError("Schéma transport absent. Utiliser --init-schema pour appliquer la migration 04.")
            # La migration autonome encadre son DDL par BEGIN et COMMIT. Ici le
            # contexte psycopg englobe aussi les COPY et les contrôles finaux.
            lignes = MIGRATION.read_text(encoding="utf-8").splitlines()
            bornes = [i for i, ligne in enumerate(lignes) if ligne.strip() in {"BEGIN;", "COMMIT;"}]
            if len(bornes) != 2 or [lignes[i].strip() for i in bornes] != ["BEGIN;", "COMMIT;"]:
                raise ValueError("Délimiteurs de transaction de la migration 04 invalides.")
            cur.execute("\n".join(lignes[bornes[0] + 1:bornes[1]]))
        cur.execute("""
            SELECT gtfs_version, source_sha256 FROM transport.feeds
            WHERE gtfs_version = %s OR source_sha256 = %s
        """, (version, sha))
        existants = cur.fetchall()
        if existants and existants != [(version, sha)]:
            raise ValueError("Conflit entre la version GTFS et le SHA-256 déjà enregistré. Aucun remplacement.")
        if not existants:
            for nom, table in tables.items():
                copier(cur, nom, table)
            cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        bilan = verifier_base(cur, rapport, tables)
    return {"statut": "deja_charge" if existants else "charge", "version_gtfs": version,
            "sha256": sha, "simulation": False, **bilan}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Dossier du lot nettoyé, par défaut le dernier export")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-only", action="store_true", help="Vérifier uniquement les fichiers, hors ligne")
    mode.add_argument("--init-schema", action="store_true", help="Appliquer la migration 04 si nécessaire")
    args = parser.parse_args()
    try:
        rapport, tables = preparer(args.input or dernier_lot())
        if args.check_only:
            bilan = {"statut": "fichiers_valides", "version_gtfs": rapport["version_gtfs"],
                     "simulation": False, "volumes": {nom: len(t) for nom, t in tables.items()}}
        else:
            load_dotenv(RACINE / ".env")
            dsn = os.getenv("PG_DSN")
            if not dsn:
                raise ValueError("PG_DSN absent de l'environnement et du fichier .env.")
            with psycopg.connect(dsn, connect_timeout=8) as conn:
                bilan = charger(conn, rapport, tables, args.init_schema)
    except psycopg.Error as erreur:
        motif = erreur.diag.message_primary or "Vérifier le serveur, le port et les identifiants de PG_DSN."
        print(f"Échec PostgreSQL ({type(erreur).__name__}). {motif}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, pa.ArrowException) as erreur:
        print(f"Échec du chargement GTFS. {erreur}", file=sys.stderr)
        return 1
    print(json.dumps(bilan, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
