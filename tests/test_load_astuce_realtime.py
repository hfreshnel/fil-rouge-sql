from pathlib import Path
import pytest
from chargement.load_astuce_realtime import validate_report, validate_row, KEYS
from transform.clean_astuce_realtime import TABLES, VERSION, digest, js


def report_fixture():
    report = dict(statut='transformation_terminee', transformation_version=VERSION,
                  gtfs_version='25903', gtfs_sha256='a'*64, journal_date_utc='2026-12-16',
                  journal_sha256='b'*64, rows={name:0 for name in TABLES},
                  files_sha256={name:'c'*64 for name in TABLES})
    report['batch_id'] = digest(js([VERSION, report['gtfs_version'], report['gtfs_sha256'], report['journal_sha256']]).encode())
    return report, Path(report['journal_date_utc']) / report['batch_id']


def test_valid_report():
    report, path = report_fixture()
    assert validate_report(report, path) == report


def test_invalid_report():
    report, path = report_fixture()
    report['journal_sha256'] = 'e'*64
    with pytest.raises(ValueError):
        validate_report(report, path)


def test_unknown_trip_not_rejected():
    report, _ = report_fixture()
    row = dict(source='positions_transdev', provider='TCAR', gtfs_version='25903',
               data_nature='official_realtime', sha256='d'*64, entity_index=0,
               trip_id='inconnu', trip_match='trip_unknown')
    validate_row(row, 'vehicle_positions', report)
    row['data_nature'] = 'synthetic_ridership'
    with pytest.raises(ValueError):
        validate_row(row, 'vehicle_positions', report)


def test_keys():
    assert KEYS['stop_time_updates'] == KEYS['trip_updates'] + ('stop_update_index',)
    assert 'collection_id' in KEYS['collection_metadata']
