import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from etl.retention_astuce_realtime import (
    VERSION, TABLES, canonical, digest, read_journals, raw_inventory,
    cleaned_inventory,
)

NOW = datetime(2026, 12, 17, 12, tzinfo=timezone.utc)
GTFS = "25903"
REF = "a" * 64
HASH = "b" * 64
BATCH = "c" * 64
KEY = ("positions_transdev", HASH)
RAW = Path("raw") / KEY[0] / HASH[:2] / (HASH + ".pb.gz")


class TestRetention(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for folder in ("journal", "state"):
            (self.root / folder).mkdir()

    def record(self, t):
        return dict(source=KEY[0], sha256=HASH, raw_path=RAW.as_posix(),
                    collected_at=t.isoformat(), status="ok")

    def journal(self, t, records, confirmed=None):
        day = t.date().isoformat()
        lines = [(json.dumps(r)+"\n").encode() for r in records]
        data = b"".join(lines)
        prefix = b"".join(lines if confirmed is None else lines[:confirmed])
        (self.root / "journal" / (day + ".jsonl")).write_bytes(data)
        state_path = self.root / "state/pipeline_checkpoint.json"
        state = (json.loads(state_path.read_text()) if state_path.exists() else
                 dict(format=1, transformation_version=VERSION, gtfs_version=GTFS,
                      gtfs_sha256=REF, days={}))
        state["days"][day] = dict(offset=len(prefix), prefix_sha256=digest(prefix),
                                 batch_id=BATCH)
        state_path.write_text(json.dumps(state))

    def make_raw(self):
        path = self.root / RAW
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test")

    def test_confirmed_and_pending(self):
        self.journal(NOW, [self.record(NOW), self.record(NOW+timedelta(minutes=1))], 1)
        result = read_journals(self.root, GTFS, REF)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(result["confirmed"], 1)
        self.assertTrue(result["archives"][KEY]["pending"])
        self.assertEqual(result["last_batches"], {NOW.date().isoformat(): BATCH})

    def test_tampered_prefix_blocks(self):
        self.journal(NOW, [self.record(NOW)])
        p = self.root / "journal" / (NOW.date().isoformat()+".jsonl")
        p.write_bytes(p.read_bytes().replace(b"ok", b"no"))
        with self.assertRaises(ValueError):
            read_journals(self.root, GTFS, REF)

    def test_missing_journal_blocks(self):
        self.journal(NOW, [self.record(NOW)])
        (self.root / "journal" / (NOW.date().isoformat()+".jsonl")).unlink()
        with self.assertRaises(ValueError):
            read_journals(self.root, GTFS, REF)

    def test_raw_old_confirmed_only(self):
        earlier = NOW-timedelta(days=8)
        self.journal(earlier, [self.record(earlier)])
        self.make_raw()
        a = read_journals(self.root, GTFS, REF)["archives"]
        cutoff = NOW-timedelta(days=7)
        self.assertEqual(raw_inventory(self.root, a, {KEY: earlier}, cutoff)["anciens_a_etudier"], 1)
        self.assertEqual(raw_inventory(self.root, a, {KEY: NOW}, cutoff)["anciens_a_etudier"], 0)
        self.assertEqual(raw_inventory(self.root, a, {}, cutoff)["anciens_a_etudier"], 0)
        self.assertTrue((self.root / RAW).exists())

    def test_reused_archive_protected(self):
        earlier = NOW-timedelta(days=8)
        self.journal(earlier, [self.record(earlier)])
        self.journal(NOW, [self.record(NOW)], 0)
        self.make_raw()
        a = read_journals(self.root, GTFS, REF)["archives"]
        result = raw_inventory(self.root, a, {KEY: earlier}, NOW-timedelta(days=7))
        self.assertEqual(result["anciens_a_etudier"], 0)

    def test_missing_archive_reported(self):
        self.journal(NOW, [self.record(NOW)])
        a = read_journals(self.root, GTFS, REF)["archives"]
        self.assertEqual(raw_inventory(self.root, a, {}, NOW)["archives_manquantes"], 1)

    def test_invalid_archive_path(self):
        record = self.record(NOW)
        record["raw_path"] = "../wrong.pb.gz"
        self.journal(NOW, [record])
        with self.assertRaises(ValueError):
            read_journals(self.root, GTFS, REF)

    def make_cleaned(self):
        folder = self.root / "cleaned/2026-12-01" / BATCH
        folder.mkdir(parents=True)
        report = dict(batch_id=BATCH, journal_date_utc="2026-12-01", gtfs_version=GTFS,
                      gtfs_sha256=REF, transformation_version=VERSION, files_sha256={})
        for table in TABLES[:-1]:
            (folder / (table+".parquet")).write_bytes(b"fixture")
            report["files_sha256"][table] = digest(b"fixture")
        (folder / "_rapport_transformation.json").write_text(json.dumps(report))
        return folder, report

    def test_cleaned_confirmed_and_hash_checked(self):
        folder, report = self.make_cleaned()
        batches = {BATCH: (report, NOW-timedelta(days=3), datetime(2026,12,1).date())}
        cutoff = NOW-timedelta(days=2)
        r = cleaned_inventory(self.root, batches, cutoff, GTFS, REF)
        self.assertEqual(r["anciens_a_etudier"], 1)
        self.assertEqual(cleaned_inventory(self.root, {}, cutoff, GTFS, REF)["lots_non_confirmes"], 1)
        (folder / "vehicle_positions.parquet").write_bytes(b"changed")
        r = cleaned_inventory(self.root, batches, cutoff, GTFS, REF)
        self.assertEqual(r["lots_invalides"], 1)
        self.assertEqual(r["anciens_a_etudier"], 0)
        self.assertTrue(folder.exists())

    def test_cleaned_recent_import_protected(self):
        _, report = self.make_cleaned()
        batches = {BATCH: (report, NOW, datetime(2026,12,1).date())}
        r = cleaned_inventory(self.root, batches, NOW-timedelta(days=2), GTFS, REF)
        self.assertEqual(r["anciens_a_etudier"], 0)


if __name__ == "__main__":
    unittest.main()
