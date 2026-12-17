import gzip
import hashlib
import json
from collecte.astuce_realtime_collector import archive, append_log, SOURCES


def test_archive_deduplication(tmp_path):
    payload = b'protobuf test\x00' * 100
    digest, path, new = archive(tmp_path, 'positions_transdev', payload)
    assert new
    assert digest == hashlib.sha256(payload).hexdigest()
    assert gzip.decompress(path.read_bytes()) == payload
    assert archive(tmp_path, 'positions_transdev', payload) == (digest, path, False)
    assert archive(tmp_path, 'positions_tni', payload)[2]


def test_journal_preserves_attempts(tmp_path):
    r = {'collected_at': '2026-12-16T13:00:00+00:00', 'status': 'empty'}
    append_log(tmp_path, r)
    append_log(tmp_path, r)
    lines = (tmp_path / 'journal/2026-12-16.jsonl').read_text().splitlines()
    assert [json.loads(x) for x in lines] == [r, r]


def test_sources():
    assert len(SOURCES) == 6
