"""Collecte GTFS-RT brute, bornée, sans modification de PostgreSQL."""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

BASE = 'https://api.mrn.cityway.fr/dataflow'
SOURCES = {
    'positions_transdev': ('vehicle-tc-tr', 'TCAR', 'vehicle'),
    'positions_tni': ('vehicule-tc-tr', 'TNI', 'vehicle'),
    'horaires_transdev': ('horaire-tc-tr', 'TCAR', 'trip_update'),
    'horaires_tae': ('horaire-tc-tr', 'TAE', 'trip_update'),
    'horaires_tni': ('horaire-tc-tr', 'TNI', 'trip_update'),
    'alertes_astuce': ('info-transport', 'ASTUCE', 'alert'),
}
MAX_BYTES = 10 * 1024**2
MIN_FREE = 15 * 1024**3


def utc_now():
    return datetime.now(timezone.utc)


def decode(payload):
    from google.transit import gtfs_realtime_pb2
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.ParseFromString(payload)
    if not feed.IsInitialized():
        raise ValueError('GTFS-RT incomplet')
    return feed


def archive(root, source, payload):
    digest = hashlib.sha256(payload).hexdigest()
    target = root / 'raw' / source / digest[:2] / (digest + '.pb.gz')
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        # Verifier que le fichier deja present represente bien les memes octets.
        with gzip.open(target, 'rb') as f:
            if hashlib.sha256(f.read(MAX_BYTES + 1)).hexdigest() != digest:
                raise ValueError('Archive existante corrompue : ' + str(target))
        return digest, target, False
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(gzip.compress(payload, mtime=0))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return digest, target, True


def append_log(root, record):
    path = root / 'journal' / (record['collected_at'][:10] + '.jsonl')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False) + '\n')
        f.flush()
        os.fsync(f.fileno())


def collect_one(session, root, source):
    endpoint, provider, expected = SOURCES[source]
    url = f'{BASE}/{endpoint}/download?dataFormat=gtfs-rt&provider={provider}'
    record = {'source': source, 'provider': provider, 'url': url,
              'collected_at': utc_now().isoformat(), 'data_nature': 'official_realtime'}
    started = time.monotonic()
    try:
        with session.get(url, timeout=(10, 30), stream=True) as response:
            record['http_status'] = response.status_code
            response.raise_for_status()
            payload = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                payload.extend(chunk)
                if len(payload) > MAX_BYTES:
                    raise ValueError('Reponse trop volumineuse')
        payload = bytes(payload)
        record['collected_at'] = utc_now().isoformat()
        record['raw_bytes'] = len(payload)
        # Conserver aussi les reponses HTTP 2xx non decodables, avec statut erreur.
        digest, path, new = archive(root, source, payload)
        record.update(sha256=digest, raw_path=path.relative_to(root).as_posix(),
                      new_archive=new, compressed_bytes=path.stat().st_size)
        feed = decode(payload)
        counts = {name: sum(e.HasField(name) for e in feed.entity)
                  for name in ('vehicle', 'trip_update', 'alert')}
        record.update(gtfs_rt_version=feed.header.gtfs_realtime_version,
                      entities=len(feed.entity), counts=counts,
                      deleted_entities=sum(e.HasField('is_deleted') and e.is_deleted for e in feed.entity))
        record['incrementality'] = feed.header.incrementality
        if feed.header.HasField('timestamp'):
            ts = datetime.fromtimestamp(feed.header.timestamp, tz=timezone.utc)
            record['feed_timestamp'] = ts.isoformat()
            record['feed_age_seconds'] = round((datetime.fromisoformat(record['collected_at']) - ts).total_seconds(), 2)
        else:
            record['feed_timestamp'] = None
            record['feed_age_seconds'] = None
        unexpected = sum(n for k, n in counts.items() if k != expected)
        record['status'] = 'unexpected_content' if unexpected else ('empty' if not feed.entity else 'ok')
    except (requests.RequestException, ValueError, OSError, OverflowError) as exc:
        record.update(status='error', error=str(exc))
    except Exception as exc:
        # Le decodeur protobuf peut lever DecodeError selon sa version.
        record.update(status='error', error=f'{type(exc).__name__}: {exc}')
    record['duration_seconds'] = round(time.monotonic() - started, 3)
    append_log(root, record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('data/astuce/realtime'))
    parser.add_argument('--cycles', type=int, default=1)
    parser.add_argument('--interval', type=int, default=60, help='Pause entre deux cycles de test, en secondes')
    args = parser.parse_args()
    if not 1 <= args.cycles <= 20 or args.interval < 60:
        parser.error('cycles: 1 a 20; interval: au moins 60 secondes')
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    summary = {'cycles': 0, 'requests': 0, 'ok': 0, 'empty': 0, 'error': 0,
               'unexpected_content': 0, 'new_archives': 0, 'reused_archives': 0,
               'new_compressed_bytes': 0, 'downloaded_bytes': 0}
    with requests.Session() as session:
        session.headers['User-Agent'] = 'RIVEO-student-project/1.0'
        for cycle in range(args.cycles):
            for source in SOURCES:
                if shutil.disk_usage(root).free < MIN_FREE:
                    print('Arret preventif : moins de 15 Gio disponibles.', flush=True)
                    print(json.dumps(summary, indent=2))
                    return 2
                r = collect_one(session, root, source)
                summary['requests'] += 1
                summary[r['status']] += 1
                summary['downloaded_bytes'] += r.get('raw_bytes', 0)
                if r.get('new_archive') is True:
                    summary['new_archives'] += 1
                    summary['new_compressed_bytes'] += r['compressed_bytes']
                elif r.get('new_archive') is False:
                    summary['reused_archives'] += 1
                print(json.dumps(r, ensure_ascii=False), flush=True)
            summary['cycles'] += 1
            if cycle + 1 < args.cycles:
                time.sleep(args.interval)
    print('\nBILAN :')
    print(json.dumps(summary, indent=2))
    return int(bool(summary['error'] or summary['unexpected_content']))


if __name__ == '__main__':
    raise SystemExit(main())
