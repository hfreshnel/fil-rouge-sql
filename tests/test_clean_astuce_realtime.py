import gzip
from datetime import datetime, timezone

import pytest
from transform.clean_astuce_realtime import Reference, digest, iso, unix, translations, read_archive, metadata


def test_reference():
    r = Reference({'T': 'R'}, {'R': 'bus', 'R2': 'metro'}, {'A', 'B', 'C'}, [('T', 1, 'A'), ('T', 2, 'B')])
    assert r.trip({'trip_id': 'T', 'route_id': 'R'})['trip_match'] == 'exact'
    assert r.trip({'trip_id': 'T', 'route_id': 'R2'})['trip_match'] == 'route_mismatch'
    assert r.trip({'trip_id': 'X', 'route_id': 'R'})['trip_match'] == 'trip_unknown'
    assert r.stop('T', 'A', 1)['passage_match'] == 'exact'
    assert r.stop('T', 'A', 2)['passage_match'] == 'sequence_mismatch'
    assert r.stop('T', 'C', 1)['passage_match'] == 'stop_not_in_trip'
    assert r.stop('T', 'C', 1)['stop_known'] is True
    assert r.stop('T', 'A', None)['passage_match'] == 'incomplete'


def test_dates():
    assert unix('0') == datetime(1970, 1, 1, tzinfo=timezone.utc)
    assert unix(None) is None
    assert iso('2026-12-16T14:00:00+01:00').hour == 13
    with pytest.raises(ValueError):
        iso('2026-12-16T14:00:00')


def test_alert_text():
    assert translations({'translation': [{'language': 'fr', 'text': '<p>Bonjour&nbsp;!</p>'}, {'language': 'fr', 'text': 'Bonjour !'}, {'language': 'en', 'text': 'Hi'}]}) == 'Bonjour !'
    assert translations({'translation': [{'text': '<script>bad</script><p>Alerte</p>'}]}) == 'Alerte'
    assert translations({}) is None


def test_archive_hash(tmp_path):
    payload = b'test'
    sha = digest(payload)
    relative = f'raw/positions_transdev/{sha[:2]}/{sha}.pb.gz'
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(gzip.compress(b'other'))
    with pytest.raises(ValueError, match='corrompue'):
        read_archive(tmp_path, dict(source='positions_transdev', sha256=sha, raw_path=relative, raw_bytes=len(payload)))


def test_metadata():
    r = dict(source='positions_tni', provider='TNI', collected_at='2026-12-16T13:00:00+00:00', status='error')
    m = metadata(r, '25903')
    assert m['sha256'] is None
    assert m['status'] == 'error'
    assert metadata(dict(reversed(list(r.items()))), '25903')['collection_id'] == m['collection_id']


def test_parquet_pipeline(tmp_path, monkeypatch):
    pa = pytest.importorskip('pyarrow')
    pq = pytest.importorskip('pyarrow.parquet')
    pb = pytest.importorskip('google.transit.gtfs_realtime_pb2')
    from collecte.astuce_realtime_collector import archive, append_log
    from transform import clean_astuce_realtime as c
    monkeypatch.setattr(c, 'MIN_FREE', 0)
    feed = pb.FeedMessage()
    feed.header.gtfs_realtime_version = '1.0'
    feed.header.timestamp = 1797427030
    e = feed.entity.add(id='X')
    h = e.trip_update
    h.trip.trip_id = 'T'
    h.trip.route_id = 'R'
    st = h.stop_time_update.add(stop_sequence=1, stop_id='A')
    st.departure.time = 1797427030
    st.schedule_relationship = pb.TripUpdate.StopTimeUpdate.SKIPPED
    payload = feed.SerializeToString()
    sha, path, _ = archive(tmp_path, 'horaires_transdev', payload)
    record = dict(source='horaires_transdev', provider='TCAR', status='ok', sha256=sha, raw_path=path.relative_to(tmp_path).as_posix(), raw_bytes=len(payload), entities=1, collected_at='2026-12-16T13:00:00+00:00')
    append_log(tmp_path, record)
    append_log(tmp_path, dict(record, collected_at='2026-12-16T13:05:00+00:00'))
    ref = Reference({'T':'R'}, {'R':'bus'}, {'A'}, [('T',1,'A')])
    report, target = c.run(tmp_path, '2026-12-16', '25903', ref, 'abc')
    assert report['rows'] == dict(vehicle_positions=0, trip_updates=1, stop_time_updates=1, service_alerts=0, collection_metadata=2)
    row = pq.read_table(target/'stop_time_updates.parquet').to_pylist()[0]
    assert row['departure_delay'] is None
    assert row['stop_relationship'] == 'SKIPPED'
    assert row['passage_match'] == 'exact'
    assert c.run(tmp_path, '2026-12-16', '25903', ref, 'abc')[1] == target
