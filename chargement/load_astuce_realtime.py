"""Chargement transactionnel et idempotent d'un lot CLEANED GTFS-RT."""
import argparse
import json
import os
import re
import shutil
from datetime import date
from pathlib import Path

from transform.clean_astuce_realtime import TABLES, VERSION, digest, js, file_sha, schemas
from collecte.astuce_realtime_collector import SOURCES, MIN_FREE

KEYS = {name: ('transformation_version', 'gtfs_version', 'source', 'sha256', 'entity_index')
        for name in TABLES[:-1]}
KEYS['stop_time_updates'] += ('stop_update_index',)
KEYS['collection_metadata'] = ('transformation_version', 'gtfs_version', 'collection_id')
SHA = re.compile(r'[0-9a-f]{64}')


def valid_sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def validate_report(report, path):
    if report.get('statut') != 'transformation_terminee' or report.get('transformation_version') != VERSION:
        raise ValueError('Rapport ou version de transformation non supporte')
    for key in ('batch_id', 'journal_sha256', 'gtfs_sha256'):
        if not valid_sha(report.get(key)):
            raise ValueError('Empreinte invalide : ' + key)
    day = date.fromisoformat(report['journal_date_utc']).isoformat()
    if path.name != report['batch_id'] or path.parent.name != day:
        raise ValueError('Repertoire du lot incoherent')
    expected = digest(js([VERSION, report['gtfs_version'], report['gtfs_sha256'], report['journal_sha256']]).encode())
    if expected != report['batch_id']:
        raise ValueError('Identifiant du lot incoherent')
    for field in ('rows', 'files_sha256'):
        if set(report[field]) != set(TABLES):
            raise ValueError('Tables manquantes ou inattendues : ' + field)
    for name in TABLES:
        n = report['rows'][name]
        if type(n) is not int or n < 0 or not valid_sha(report['files_sha256'][name]):
            raise ValueError('Metadonnees invalides : ' + name)
    return report


def preflight(path):
    import pyarrow.parquet as pq
    report = validate_report(json.loads((path / '_rapport_transformation.json').read_text(encoding='utf-8')), path)
    expected = schemas()
    for name in TABLES:
        file = path / (name + '.parquet')
        if file_sha(file) != report['files_sha256'][name]:
            raise ValueError('Empreinte du fichier incorrecte : ' + name)
        parquet = pq.ParquetFile(file)
        if parquet.metadata.num_rows != report['rows'][name] or not parquet.schema_arrow.equals(expected[name]):
            raise ValueError('Schema ou volume incorrect : ' + name)
    return report


def validate_row(row, name, report):
    if row['source'] not in SOURCES or row['provider'] != SOURCES[row['source']][1]:
        raise ValueError('Source/provider incoherent')
    if row['gtfs_version'] != report['gtfs_version'] or row['data_nature'] != 'official_realtime':
        raise ValueError('Version ou nature de donnees incoherente')
    if name == 'collection_metadata':
        if not valid_sha(row['collection_id']) or row['collected_at'] is None:
            raise ValueError('Metadonnee de collecte invalide')
        if row['status'] in ('ok', 'empty') and not valid_sha(row['sha256']):
            raise ValueError('Archive de collecte invalide')
    else:
        if not valid_sha(row['sha256']) or row['entity_index'] is None or row['entity_index'] < 0:
            raise ValueError('Cle observation invalide')
        if name == 'stop_time_updates' and (row['stop_update_index'] is None or row['stop_update_index'] < 0):
            raise ValueError('Cle arret invalide')


def load_table(cur, path, report, name):
    import pyarrow.parquet as pq
    from psycopg import sql
    columns = ['transformation_version'] + list(schemas()[name].names)
    cols = sql.SQL(', ').join(map(sql.Identifier, columns))
    target = sql.Identifier('realtime', name)
    stage = sql.Identifier('stage_' + name)
    keys = KEYS[name]
    keycols = sql.SQL(', ').join(map(sql.Identifier, keys))
    cur.execute(sql.SQL('CREATE TEMP TABLE {} (LIKE {} INCLUDING DEFAULTS) ON COMMIT DROP').format(stage, target))
    cur.execute(sql.SQL('ALTER TABLE {} ADD PRIMARY KEY ({})').format(stage, keycols))
    count = 0
    file = path / (name + '.parquet')
    with cur.copy(sql.SQL('COPY {} ({}) FROM STDIN').format(stage, cols)) as copy:
        for batch in pq.ParquetFile(file).iter_batches(batch_size=8192):
            for row in batch.to_pylist():
                validate_row(row, name, report)
                copy.write_row([VERSION] + [row[c] for c in columns[1:]])
                count += 1
    if count != report['rows'][name] or file_sha(file) != report['files_sha256'][name]:
        raise ValueError('Fichier modifie ou volume different : ' + name)
    cur.execute(sql.SQL('INSERT INTO {} ({}) SELECT {} FROM {} WHERE true ON CONFLICT ({}) DO NOTHING').format(target, cols, cols, stage, keycols))
    inserted = cur.rowcount
    # Une cle deja presente doit correspondre exactement a toutes les colonnes.
    left = sql.SQL(', ').join(sql.Identifier('s', c) for c in columns)
    right = sql.SQL(', ').join(sql.Identifier('t', c) for c in columns)
    cur.execute(sql.SQL('SELECT count(*) FROM {} s JOIN {} t USING ({}) WHERE ROW({}) IS NOT DISTINCT FROM ROW({})').format(stage, target, keycols, left, right))
    verified = cur.fetchone()[0]
    if verified != count:
        raise ValueError('Conflit de contenu ou lignes manquantes : ' + name)
    cur.execute(sql.SQL('DROP TABLE {}').format(stage))
    return dict(lignes_verifiees=verified, nouvelles_lignes=inserted, deja_presentes=count-inserted)


def load(path):
    import psycopg
    from psycopg.types.json import Jsonb
    from dotenv import load_dotenv
    report = preflight(path)
    if shutil.disk_usage(path).free < MIN_FREE:
        raise RuntimeError('Moins de 15 Gio libres sur le disque du lot')
    load_dotenv('.env')
    migration = Path(__file__).resolve().parents[1] / 'sql' / 'fr_08_astuce_realtime.sql'
    with psycopg.connect(os.environ['PG_DSN']) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT current_database()')
            if cur.fetchone()[0] != 'metropole':
                raise ValueError('Base attendue : metropole')
            cur.execute('SELECT pg_advisory_xact_lock(8110708)')
            cur.execute('SELECT source_sha256 FROM transport.feeds WHERE gtfs_version=%s', (report['gtfs_version'],))
            ref = cur.fetchone()
            if ref is None or ref[0] != report['gtfs_sha256']:
                raise ValueError('Referentiel GTFS absent ou empreinte differente')
            cur.execute(migration.read_text(encoding='utf-8'))
            cur.execute('SELECT report FROM realtime.import_batches WHERE batch_id=%s', (report['batch_id'],))
            old = cur.fetchone()
            if old is not None and old[0] != report:
                raise ValueError('Rapport different pour un lot deja connu')
            results = {}
            for name in TABLES:
                results[name] = load_table(cur, path, report, name)
            cur.execute('''INSERT INTO realtime.import_batches
                (batch_id, transformation_version, gtfs_version, gtfs_sha256, journal_date_utc, journal_sha256, report)
                VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (batch_id) DO NOTHING''',
                (report['batch_id'], VERSION, report['gtfs_version'], report['gtfs_sha256'],
                 date.fromisoformat(report['journal_date_utc']), report['journal_sha256'], Jsonb(report)))
    return dict(statut='lot_charge', batch_id=report['batch_id'], gtfs_version=report['gtfs_version'],
                tables=results, lignes_verifiees=sum(v['lignes_verifiees'] for v in results.values()),
                nouvelles_lignes=sum(v['nouvelles_lignes'] for v in results.values()))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', type=Path, required=True, help='Repertoire exact du lot CLEANED')
    p.add_argument('--check-only', action='store_true', help='Verifie rapport, fichiers et schemas sans connexion PostgreSQL')
    a = p.parse_args()
    if a.check_only:
        report = preflight(a.input.resolve())
        result = dict(statut='fichiers_valides', batch_id=report['batch_id'], rows=report['rows'])
    else:
        result = load(a.input.resolve())
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
