import json
import pytest
from etl import run_astuce_realtime as p


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(p, 'MIN_FREE', 0)
    calls = []
    def transform(root, day, version, ref, ref_sha, *, content):
        calls.append(content)
        batch = p.sha(content)
        return {'batch_id': batch, 'rows': {'collection_metadata': len(content.splitlines())}}, (batch, len(content.splitlines()))
    def load(target):
        batch, n = target
        return {'statut': 'lot_charge', 'batch_id': batch, 'lignes_verifiees': n, 'nouvelles_lignes': n}
    def run(loader=load):
        return p.pending(tmp_path, '25903', None, 'a'*64, transformer=transform, loader=loader)
    journal = tmp_path / 'journal' / '2026-12-16.jsonl'
    journal.parent.mkdir()
    journal.write_bytes(b'{"a":1}\r\n')
    return tmp_path, journal, calls, run


def test_incremental(setup):
    root, journal, calls, run = setup
    assert run()['collectes'] == 1
    assert run()['collectes'] == 0
    with journal.open('ab') as f:
        f.write(b'{"a":2}\r\n')
    assert run()['collectes'] == 1
    assert calls == [b'{"a":1}\r\n', b'{"a":2}\r\n']
    assert p.read_state(root, '25903', 'a'*64)['days'][journal.stem]['offset'] == journal.stat().st_size


def test_failed_load(setup):
    root, journal, calls, run = setup
    def fail(target):
        raise RuntimeError('database unavailable')
    with pytest.raises(RuntimeError):
        run(fail)
    assert not p.checkpoint_path(root).exists()
    assert run()['collectes'] == 1
    assert calls[0] == calls[1]


def test_modified_journal(setup):
    root, journal, calls, run = setup
    run()
    journal.write_bytes(b'{"a":9}\r\n')
    with pytest.raises(ValueError, match='modifie'):
        run()


def test_partial_line(setup):
    root, journal, calls, run = setup
    journal.write_bytes(b'{"a":1}')
    with pytest.raises(ValueError, match='incomplet'):
        run()
    assert not calls


def test_chunks_and_next_day(setup):
    root, journal, calls, run = setup
    journal.write_bytes(b'{}\n'*13)
    (journal.parent/'2026-12-17.jsonl').write_bytes(b'{"b":1}\n')
    assert run()['collectes'] == 14
    assert [len(c.splitlines()) for c in calls] == [6, 6, 1, 1]


def test_schedule():
    assert len(p.cycle_sources(0)) == 6
    for i in range(1, 5):
        assert p.cycle_sources(i) == ['positions_transdev', 'positions_tni']
    assert len(p.cycle_sources(5)) == 6
    assert p.INTERVALS['positions_transdev'] == 60
    assert p.INTERVALS['horaires_tae'] == 300


def test_incompatible_state(setup):
    root, journal, calls, run = setup
    run()
    with pytest.raises(ValueError, match='incompatible'):
        p.read_state(root, 'new', 'a'*64)
