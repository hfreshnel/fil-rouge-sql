"""Audit en lecture seule de la retention GTFS-RT (RIVEO). Aucune purge."""
import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil

VERSION = "realtime-clean-1"
TABLES = ("vehicle_positions", "trip_updates", "stop_time_updates",
          "service_alerts", "collection_metadata", "import_batches")
DETAILS = TABLES[:3]
SOURCES = {"positions_transdev", "positions_tni", "horaires_transdev",
           "horaires_tae", "horaires_tni", "alertes_astuce"}
SHA = re.compile(r"[0-9a-f]{64}")


def digest(content):
    return hashlib.sha256(content).hexdigest()


def canonical(record):
    return json.dumps(record, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def utc(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Horodatage sans fuseau")
    return dt.astimezone(timezone.utc)


def archive_key(record):
    source, sha = record.get("source"), record.get("sha256")
    if source not in SOURCES or not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("Identifiant d archive invalide")
    path = Path("raw") / source / sha[:2] / (sha + ".pb.gz")
    if Path(record["raw_path"]) != path:
        raise ValueError("Chemin RAW inattendu")
    return (source, sha), path


def read_journals(root, version, ref_sha):
    """Verifie le prefixe exact confirme; ne modifie ni journal ni checkpoint."""
    state = json.loads((root / "state/pipeline_checkpoint.json").read_text(encoding="utf-8"))
    expected = dict(format=1, transformation_version=VERSION,
                    gtfs_version=version, gtfs_sha256=ref_sha)
    if any(state.get(k) != v for k, v in expected.items()) or not isinstance(state.get("days"), dict):
        raise ValueError("Checkpoint incompatible")
    paths = sorted((root / "journal").glob("????-??-??.jsonl"))
    if set(state["days"]) - {p.stem for p in paths}:
        raise ValueError("Journal checkpoint manquant")
    records, archives, pending, last_batches = {}, {}, 0, {}
    journal_bytes = 0
    confirmed = 0
    for p in paths:
        day = date.fromisoformat(p.stem)
        data = p.read_bytes()
        journal_bytes += len(data)
        prev = state["days"].get(p.stem, {"offset": 0, "prefix_sha256": digest(b"")})
        offset = prev["offset"]
        if (type(offset) is not int or not 0 <= offset <= len(data)
                or digest(data[:offset]) != prev["prefix_sha256"]
                or (offset and data[offset-1:offset] != b"\n")
                or (data and not data.endswith(b"\n"))):
            raise ValueError("Journal modifie, tronque ou incomplet : " + p.stem)
        if offset:
            batch = prev.get("batch_id", "")
            if not SHA.fullmatch(batch):
                raise ValueError("Lot checkpoint invalide : " + p.stem)
            last_batches[p.stem] = batch
        pos = 0
        for line in data.splitlines(keepends=True):
            pos += len(line)
            rec = json.loads(line)
            when = utc(rec["collected_at"])
            if when.date() != day or rec["source"] not in SOURCES:
                raise ValueError("Jour UTC ou source incoherente : " + p.stem)
            done = pos <= offset
            pending += int(not done)
            confirmed += int(done)
            rid = digest(canonical(rec).encode("utf-8"))
            records[rid] = (canonical(rec), done or records.get(rid, (None, False))[1])
            if rec["status"] in ("ok", "empty"):
                key, path = archive_key(rec)
                item = archives.setdefault(key, dict(path=path, last=when, pending=False))
                item["last"] = max(item["last"], when)
                item["pending"] |= not done
    return dict(records=records, archives=archives, pending=pending,
                confirmed=confirmed, last_batches=last_batches, journal_bytes=journal_bytes)


def raw_inventory(root, archives, db_last, cutoff):
    """Les caches inconnus et les references non confirmees restent proteges."""
    result = dict(fichiers=0, octets=0, anciens_a_etudier=0, octets_anciens=0,
                  fichiers_non_references=0, archives_manquantes=0)
    found = set()
    for path in (root / "raw").rglob("*.pb.gz"):
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            continue
        n = path.stat().st_size
        result["fichiers"] += 1
        result["octets"] += n
        rel = path.relative_to(root)
        key = (rel.parts[1], path.name[:-6]) if len(rel.parts) == 4 else None
        item = archives.get(key)
        if not item or item["path"] != rel:
            result["fichiers_non_references"] += 1
            continue
        found.add(key)
        last_db = db_last.get(key)
        if last_db is not None and not item["pending"] and max(item["last"], last_db) < cutoff:
            result["anciens_a_etudier"] += 1
            result["octets_anciens"] += n
    result["archives_manquantes"] = len(set(archives) - found)
    return result


def file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def cleaned_inventory(root, batches, cutoff, version, ref_sha):
    result = dict(lots=0, octets=0, anciens_a_etudier=0, octets_anciens=0,
                  lots_non_confirmes=0, lots_invalides=0)
    expected_tables = set(TABLES[:-1])
    for day in sorted((root / "cleaned").glob("????-??-??")):
        if not day.is_dir() or day.is_symlink():
            continue
        for folder in day.iterdir():
            if not folder.is_dir() or folder.is_symlink():
                continue
            result["lots"] += 1
            files = [p for p in folder.iterdir() if p.is_file() and not p.is_symlink()]
            n = sum(p.stat().st_size for p in files)
            result["octets"] += n
            try:
                report = json.loads((folder / "_rapport_transformation.json").read_text(encoding="utf-8"))
                batch = batches.get(folder.name)
                if (report["batch_id"] != folder.name or report["journal_date_utc"] != day.name
                        or report["gtfs_version"] != version
                        or report["gtfs_sha256"] != ref_sha
                        or report["transformation_version"] != VERSION
                        or set(report["files_sha256"]) != expected_tables):
                    raise ValueError("Lot non conforme")
                if batch is None or batch[0] != report:
                    result["lots_non_confirmes"] += 1
                    continue
                if batch[1] >= cutoff:
                    continue
                if set(p.name for p in files) != {"_rapport_transformation.json"} | {t + ".parquet" for t in expected_tables} or len(list(folder.iterdir())) != len(files):
                    raise ValueError("Contenu de lot inattendu")
                if any(file_hash(folder / (t + ".parquet")) != report["files_sha256"][t] for t in expected_tables):
                    raise ValueError("Empreinte fichier invalide")
                result["anciens_a_etudier"] += 1
                result["octets_anciens"] += n
            except (OSError, KeyError, ValueError, TypeError):
                result["lots_invalides"] += 1
    return result


def db_snapshot(cur, version, ref_sha, journal, cutoff):
    """Requetes exclusivement SELECT, dans une transaction READ ONLY."""
    cur.execute("SELECT current_database()")
    if cur.fetchone()[0] != "metropole":
        raise ValueError("Base attendue : metropole")
    cur.execute("SELECT source_sha256 FROM transport.feeds WHERE gtfs_version=%s", (version,))
    row = cur.fetchone()
    if not row or row[0] != ref_sha:
        raise ValueError("Referentiel GTFS incompatible")
    cur.execute("""SELECT batch_id, report, imported_at, journal_date_utc
                   FROM realtime.import_batches WHERE transformation_version=%s
                     AND gtfs_version=%s AND gtfs_sha256=%s""", (VERSION, version, ref_sha))
    batches = {b: (r, t, d) for b, r, t, d in cur}
    absent = sum(b not in batches or str(batches[b][2]) != day
                 for day, b in journal["last_batches"].items())
    # Controle exact des collectes confirmees dans les journaux.
    missing, different = 0, 0
    records = journal["records"]
    ids = [rid for rid, (_, done) in records.items() if done]
    for i in range(0, len(ids), 2000):
        group = ids[i:i+2000]
        cur.execute("""SELECT collection_id, record_json FROM realtime.collection_metadata
                     WHERE transformation_version=%s AND gtfs_version=%s
                       AND collection_id=ANY(%s::text[])""", (VERSION, version, group))
        actual = dict(cur.fetchall())
        missing += sum(rid not in actual for rid in group)
        different += sum(rid in actual and actual[rid] != records[rid][0] for rid in group)
    cur.execute("""SELECT source, sha256, max(collected_at)
                   FROM realtime.collection_metadata WHERE sha256 IS NOT NULL
                     AND status IN ('ok','empty') GROUP BY source, sha256""")
    last = {(s, h): t for s, h, t in cur}
    stats = {}
    for table in TABLES:  # Noms exclusivement issus de la constante interne.
        cur.execute(f"SELECT count(*), pg_total_relation_size('realtime.{table}') FROM realtime.{table}")
        count, n = cur.fetchone()
        stat = dict(lignes=count, octets=n)
        if table in DETAILS:
            cur.execute(f"""WITH last_collection AS (
                         SELECT transformation_version, gtfs_version, source, sha256,
                                max(collected_at) AS collected_at
                         FROM realtime.collection_metadata
                         WHERE status IN ('ok','empty') AND sha256 IS NOT NULL
                         GROUP BY transformation_version, gtfs_version, source, sha256
                       )
                       SELECT count(*) FILTER (WHERE m.collected_at < %s),
                              count(*) FILTER (WHERE m.collected_at IS NULL)
                       FROM realtime.{table} t
                       LEFT JOIN last_collection m USING
                         (transformation_version,gtfs_version,source,sha256)
                       WHERE t.transformation_version=%s AND t.gtfs_version=%s""",
                        (cutoff, VERSION, version))
            stat["anciennes_a_etudier"], stat["sans_collecte"] = cur.fetchone()
        stats[table] = stat
    return batches, last, stats, dict(lots_checkpoint_absents=absent,
                                      collectes_confirmees_absentes=missing,
                                      collectes_confirmees_differentes=different)


def audit(root, version, now, raw_days=7, cleaned_days=2, sql_hours=48):
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(".env")
    with psycopg.connect(os.environ["PG_DSN"]) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '120s'")
            cur.execute("SELECT current_database()")
            if cur.fetchone()[0] != "metropole":
                raise ValueError("Base attendue : metropole")
            cur.execute("SELECT source_sha256 FROM transport.feeds WHERE gtfs_version=%s", (version,))
            row = cur.fetchone()
            if not row:
                raise ValueError("Version GTFS absente")
            ref_sha = row[0]
            journal = read_journals(root, version, ref_sha)
            batches, last, stats, checks = db_snapshot(cur, version, ref_sha, journal, now-timedelta(hours=sql_hours))
    raw = raw_inventory(root, journal["archives"], last, now-timedelta(days=raw_days))
    cleaned = cleaned_inventory(root, batches, now-timedelta(days=cleaned_days), version, ref_sha)
    blockers = (journal["pending"] or any(checks.values()) or raw["archives_manquantes"]
                or cleaned["lots_invalides"] or cleaned["lots_non_confirmes"]
                or any(stats[t]["sans_collecte"] for t in DETAILS))
    return dict(statut="audit_termine", mode="lecture_seule", date_utc=now.isoformat(),
                gtfs_version=version, seuils=dict(raw_jours=raw_days, cleaned_jours=cleaned_days, sql_heures=sql_hours),
                disque_libre_gio=round(shutil.disk_usage(root).free / 1024**3, 2),
                journaux=dict(octets=journal["journal_bytes"], collectes_confirmees=journal["confirmed"],
                              collectes_en_attente=journal["pending"], **checks),
                raw=raw, cleaned=cleaned, postgresql=stats,
                octets_total_tables_realtime=sum(s["octets"] for s in stats.values()),
                anomalies_bloquantes=bool(blockers),
                purge_autorisee=False, lignes_supprimees=0, fichiers_supprimes=0,
                note="Volumes indicatifs ; archivage et strategie de rejeu a valider avant toute purge.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("data/astuce/realtime"))
    p.add_argument("--gtfs-version", default="25903")
    p.add_argument("--raw-days", type=int, default=7)
    p.add_argument("--cleaned-days", type=int, default=2)
    p.add_argument("--sql-hours", type=int, default=48)
    args = p.parse_args()
    if min(args.raw_days, args.cleaned_days, args.sql_hours) < 1:
        p.error("Seuils strictement positifs")
    root = args.root.resolve()
    # Meme verrou que l'orchestrateur; ne pas lancer les modules manuels en parallele.
    from etl.run_astuce_realtime import exclusive
    try:
        with exclusive(root):
            result = audit(root, args.gtfs_version, datetime.now(timezone.utc),
                           args.raw_days, args.cleaned_days, args.sql_hours)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return int(result["anomalies_bloquantes"])
    except Exception as exc:
        # Ne pas afficher un DSN ou un mot de passe par inadvertance.
        print(json.dumps({"statut": "audit_interrompu", "type": type(exc).__name__,
                          "message": str(exc) if isinstance(exc, (ValueError, KeyError, FileNotFoundError)) else
                          "Verifier la connexion, les droits et l'arret du pipeline.",
                          "purge_autorisee": False}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
