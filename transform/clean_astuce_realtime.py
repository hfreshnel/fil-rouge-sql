"""Transformation offline d'une journee UTC du journal GTFS-RT (RIVEO)."""
import argparse
import gzip
import hashlib
import json
import os
import shutil
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from collecte.astuce_realtime_collector import MAX_BYTES, MIN_FREE, SOURCES, decode

VERSION = 'realtime-clean-1'
TABLES = ('vehicle_positions', 'trip_updates', 'stop_time_updates',
          'service_alerts', 'collection_metadata')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def js(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def unix(value):
    return None if value is None else datetime.fromtimestamp(int(value), tz=timezone.utc)


def iso(value):
    if value is None:
        return None
    t = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if t.tzinfo is None:
        raise ValueError('Horodatage sans fuseau')
    return t.astimezone(timezone.utc)


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        elif tag in ('p', 'br', 'div', 'li'):
            self.parts.append(' ')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ('p', 'div', 'li'):
            self.parts.append(' ')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def translations(message):
    """Texte pour affichage, preferer le francais, sans supprimer le brut."""
    rows = (message or {}).get('translation', [])
    fr = [r for r in rows if r.get('language', '').lower().split('-')[0] == 'fr']
    texts = []
    for r in fr or rows:
        p = PlainText()
        p.feed(r.get('text', ''))
        p.close()
        text = ' '.join(''.join(p.parts).split())
        if text and text not in texts:
            texts.append(text)
    return '\n'.join(texts) or None


class Reference:
    def __init__(self, trips, routes, stops, passages):
        self.trips, self.routes, self.stops = trips, routes, stops
        self.passages = defaultdict(dict)
        self.itineraries = defaultdict(set)
        for tid, seq, sid in passages:
            self.passages[tid][seq] = sid
            self.itineraries[tid].add(sid)

    def trip(self, t):
        tid, rid = t.get('trip_id'), t.get('route_id')
        static = self.trips.get(tid)
        if not tid:
            match = 'trip_missing'
        elif static is None:
            match = 'trip_unknown'
        elif not rid:
            match = 'route_missing'
        elif rid != static:
            match = 'route_mismatch'
        else:
            match = 'exact'
        return dict(trip_id=tid, route_id=rid, route_id_static=static,
                    mode_transport=self.routes.get(rid), trip_match=match,
                    direction_id=t.get('direction_id'), start_date=t.get('start_date'),
                    start_time=t.get('start_time'), trip_relationship=t.get('schedule_relationship'))

    def stop(self, tid, sid, seq):
        if not tid or tid not in self.trips:
            match = 'trip_unknown' if tid else 'trip_missing'
        elif not sid or seq is None:
            match = 'incomplete'
        elif self.passages[tid].get(seq) == sid:
            match = 'exact'
        elif sid in self.itineraries[tid]:
            match = 'sequence_mismatch'
        else:
            match = 'stop_not_in_trip'
        return dict(stop_id=sid, stop_sequence=seq,
                    stop_known=(sid in self.stops) if sid else None, passage_match=match)


def reference_from_db(version):
    import psycopg
    from dotenv import load_dotenv
    load_dotenv('.env')
    with psycopg.connect(os.environ['PG_DSN']) as conn:
        with conn.cursor() as cur:
            cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            cur.execute('SELECT current_database()')
            if cur.fetchone()[0] != 'metropole':
                raise ValueError('Base attendue : metropole')
            cur.execute('SELECT source_sha256 FROM transport.feeds WHERE gtfs_version=%s', (version,))
            row = cur.fetchone()
            if row is None:
                raise ValueError('Version GTFS absente : ' + version)
            sha = row[0]
            cur.execute('SELECT trip_id, route_id FROM transport.trips WHERE gtfs_version=%s', (version,))
            trips = dict(cur.fetchall())
            cur.execute('SELECT route_id, mode FROM transport.routes WHERE gtfs_version=%s', (version,))
            routes = dict(cur.fetchall())
            cur.execute('SELECT stop_id FROM transport.stops WHERE gtfs_version=%s', (version,))
            stops = {r[0] for r in cur.fetchall()}
            cur.execute('SELECT trip_id, stop_sequence, stop_id FROM transport.stop_times WHERE gtfs_version=%s', (version,))
            ref = Reference(trips, routes, stops, cur)
    return ref, sha


def read_archive(root, record):
    source, sha = record['source'], record['sha256']
    if source not in SOURCES or len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
        raise ValueError('Source ou SHA-256 invalide')
    relative = Path('raw') / source / sha[:2] / (sha + '.pb.gz')
    if Path(record['raw_path']) != relative:
        raise ValueError('Chemin archive incoherent')
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Archive hors de la racine')
    with gzip.open(path, 'rb') as f:
        payload = f.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES or len(payload) != record['raw_bytes'] or digest(payload) != sha:
        raise ValueError('Archive corrompue : ' + str(path))
    feed = decode(payload)
    if len(feed.entity) != record['entities']:
        raise ValueError('Nombre d entites incoherent')
    return feed


def common(record, version):
    return dict(source=record['source'], provider=record['provider'],
                sha256=record.get('sha256'), gtfs_version=version,
                feed_timestamp=iso(record.get('feed_timestamp')),
                data_nature='official_realtime')


def transform_feed(feed, record, version, ref):
    from google.protobuf.json_format import MessageToDict
    out = {name: [] for name in TABLES[:-1]}
    base = common(record, version)
    for index, entity in enumerate(feed.entity):
        e = MessageToDict(entity, preserving_proto_field_name=True)
        b = dict(base, entity_index=index, entity_id=e.get('id'), is_deleted=e.get('is_deleted', False))
        if 'vehicle' in e:
            v = e['vehicle']
            t = ref.trip(v.get('trip', {}))
            p = v.get('position', {})
            lat, lon = p.get('latitude'), p.get('longitude')
            valid = (isinstance(lat, (int, float)) and isinstance(lon, (int, float))
                     and -90 <= lat <= 90 and -180 <= lon <= 180)
            out['vehicle_positions'].append(dict(b, **t,
                **ref.stop(t['trip_id'], v.get('stop_id'), v.get('current_stop_sequence')),
                vehicle_id=v.get('vehicle', {}).get('id'), vehicle_timestamp=unix(v.get('timestamp')),
                latitude=lat if isinstance(lat, (int, float)) else None,
                longitude=lon if isinstance(lon, (int, float)) else None,
                coordinates_valid=valid, bearing=p.get('bearing') if isinstance(p.get('bearing'), (int, float)) else None,
                speed=p.get('speed') if isinstance(p.get('speed'), (int, float)) else None,
                current_status=v.get('current_status'), occupancy_status=v.get('occupancy_status')))
        if 'trip_update' in e:
            h = e['trip_update']
            t = ref.trip(h.get('trip', {}))
            trip = dict(b, **t, vehicle_id=h.get('vehicle', {}).get('id'),
                        update_timestamp=unix(h.get('timestamp')), trip_delay=h.get('delay'))
            out['trip_updates'].append(dict(trip, stop_update_count=len(h.get('stop_time_update', []))))
            for i, s in enumerate(h.get('stop_time_update', [])):
                a, d = s.get('arrival', {}), s.get('departure', {})
                out['stop_time_updates'].append(dict(trip, stop_update_index=i,
                    **ref.stop(t['trip_id'], s.get('stop_id'), s.get('stop_sequence')),
                    stop_relationship=s.get('schedule_relationship'),
                    arrival_time=unix(a.get('time')), departure_time=unix(d.get('time')),
                    arrival_delay=a.get('delay'), departure_delay=d.get('delay'),
                    arrival_uncertainty=a.get('uncertainty'), departure_uncertainty=d.get('uncertainty')))
        if 'alert' in e:
            a = e['alert']
            out['service_alerts'].append(dict(b, title=translations(a.get('header_text')),
                description=translations(a.get('description_text')), cause=a.get('cause'), effect=a.get('effect'),
                active_period_json=js(a.get('active_period', [])),
                active_period_utc_json=js([{k: unix(v).isoformat() for k, v in period.items() if k in ('start', 'end')} for period in a.get('active_period', [])]),
                informed_entity_json=js(a.get('informed_entity', [])), alert_json=js(a)))
    return out


def schemas():
    import pyarrow as pa
    S, I, F, B, T = pa.string(), pa.int64(), pa.float64(), pa.bool_(), pa.timestamp('us', tz='UTC')
    base = [('source', S), ('provider', S), ('sha256', S), ('gtfs_version', S), ('feed_timestamp', T), ('data_nature', S)]
    entity = base + [('entity_index', I), ('entity_id', S), ('is_deleted', B)]
    trip = [('trip_id', S), ('route_id', S), ('route_id_static', S), ('mode_transport', S), ('trip_match', S),
            ('direction_id', I), ('start_date', S), ('start_time', S), ('trip_relationship', S)]
    stop = [('stop_id', S), ('stop_sequence', I), ('stop_known', B), ('passage_match', S)]
    update = [('vehicle_id', S), ('update_timestamp', T), ('trip_delay', I)]
    fields = {
        'vehicle_positions': entity + trip + stop + [('vehicle_id', S), ('vehicle_timestamp', T),
            ('latitude', F), ('longitude', F), ('coordinates_valid', B), ('bearing', F), ('speed', F),
            ('current_status', S), ('occupancy_status', S)],
        'trip_updates': entity + trip + update + [('stop_update_count', I)],
        'stop_time_updates': entity + trip + update + stop + [('stop_update_index', I), ('stop_relationship', S),
            ('arrival_time', T), ('departure_time', T), ('arrival_delay', I), ('departure_delay', I),
            ('arrival_uncertainty', I), ('departure_uncertainty', I)],
        'service_alerts': entity + [('title', S), ('description', S), ('cause', S), ('effect', S),
            ('active_period_json', S), ('active_period_utc_json', S), ('informed_entity_json', S), ('alert_json', S)],
        'collection_metadata': base + [('collection_id', S), ('collected_at', T), ('status', S),
            ('http_status', I), ('raw_bytes', I), ('compressed_bytes', I), ('raw_path', S), ('entities', I),
            ('incrementality', I), ('deleted_entities', I), ('feed_age_seconds', F), ('error', S),
            ('record_json', S)],
    }
    return {k: pa.schema(v) for k, v in fields.items()}


def metadata(record, version):
    names = ('status', 'http_status', 'raw_bytes', 'compressed_bytes', 'raw_path', 'entities',
             'incrementality', 'deleted_entities', 'feed_age_seconds', 'error')
    return dict(common(record, version), **{k: record.get(k) for k in names},
                collection_id=digest(js(record).encode()), collected_at=iso(record['collected_at']),
                record_json=js(record))


def file_sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def run(root, day, version, ref, ref_sha, *, content=None):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from contextlib import ExitStack
    journal = root / 'journal' / (day + '.jsonl')
    # Le pipeline peut fournir un lot de lignes completes du journal.
    if content is None:
        content = journal.read_bytes()
    if not content.endswith(b'\n'):
        raise ValueError('Journal incomplet : relancer apres la collecte')
    journal_sha = digest(content)
    batch = digest(js([VERSION, version, ref_sha, journal_sha]).encode())
    parent = root / 'cleaned' / day
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / batch
    if target.exists():
        report = json.loads((target / '_rapport_transformation.json').read_text(encoding='utf-8'))
        for name in TABLES:
            path = target / (name + '.parquet')
            if file_sha(path) != report['files_sha256'][name] or pq.ParquetFile(path).metadata.num_rows != report['rows'][name]:
                raise ValueError('Lot CLEANED existant invalide : ' + str(path))
        return report, target
    tmp = Path(tempfile.mkdtemp(prefix='.tmp-', dir=parent))
    rows = Counter({k: 0 for k in TABLES})
    statuses, trip_matches, passage_matches = Counter(), Counter(), Counter()
    seen, seen_logs = set(), set()
    ignored = 0
    try:
        schema = schemas()
        with ExitStack() as stack:
            writers = {k: stack.enter_context(pq.ParquetWriter(tmp / (k + '.parquet'), v, compression='zstd')) for k, v in schema.items()}
            def write(name, values):
                if values:
                    writers[name].write_table(pa.Table.from_pylist(values, schema=schema[name]))
                    rows[name] += len(values)
            for line in content.splitlines():
                if shutil.disk_usage(root).free < MIN_FREE:
                    raise RuntimeError('Moins de 15 Gio disponibles')
                record = json.loads(line)
                if record['source'] not in SOURCES or record['provider'] != SOURCES[record['source']][1]:
                    raise ValueError('Source/provider inattendu')
                m = metadata(record, version)
                if m['collection_id'] not in seen_logs:
                    write('collection_metadata', [m])
                    seen_logs.add(m['collection_id'])
                    statuses[record['status']] += 1
                if record['status'] not in ('ok', 'empty'):
                    ignored += 1
                    continue
                key = (record['source'], record['sha256'])
                if key in seen:
                    continue
                feed = read_archive(root, record)
                out = transform_feed(feed, record, version, ref)
                for name, values in out.items():
                    write(name, values)
                    if name in ('vehicle_positions', 'trip_updates'):
                        trip_matches.update(r['trip_match'] for r in values)
                    if name in ('vehicle_positions', 'stop_time_updates'):
                        passage_matches.update(r['passage_match'] for r in values)
                seen.add(key)
        report = dict(statut='transformation_terminee', transformation_version=VERSION,
                      gtfs_version=version, gtfs_sha256=ref_sha, journal_date_utc=day,
                      journal_sha256=journal_sha, batch_id=batch, archives_distinctes=len(seen),
                      collectes_par_statut=dict(statuses), journal_lignes_non_transformees=ignored,
                      rows=dict(rows), trip_matches=dict(trip_matches), passage_matches=dict(passage_matches),
                      files_sha256={k: file_sha(tmp / (k + '.parquet')) for k in TABLES})
        (tmp / '_rapport_transformation.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.rename(target)
        return report, target
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path('data/astuce/realtime'))
    p.add_argument('--date', help='Jour UTC du journal, par defaut le plus recent')
    p.add_argument('--gtfs-version', default='25903')
    a = p.parse_args()
    root = a.root.resolve()
    journals = sorted((root / 'journal').glob('????-??-??.jsonl'))
    if not journals and not a.date:
        p.error('Aucun journal trouve')
    day = date.fromisoformat(a.date or journals[-1].stem).isoformat()
    ref, sha = reference_from_db(a.gtfs_version)
    report, path = run(root, day, a.gtfs_version, ref, sha)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print('Sortie :', path)


if __name__ == '__main__':
    main()
