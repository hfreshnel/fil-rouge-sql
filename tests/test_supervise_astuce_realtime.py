import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from etl.supervise_astuce_realtime import (
    expected_sources, summarize, cooldown_seconds, check_audit, audit_delta,
    supervise, run_module, MIN_FREE,
)


def events(cycles, fail=False):
    result = []
    for i in range(cycles):
        sources = [s for s, n in expected_sources(1).items()
                   if s.startswith("positions_") or i % 5 == 0]
        for s in sources:
            result.append(dict(event="collecte", source=s,
                               statut="error" if fail and i == 0 and s == "positions_transdev"
                               else "empty" if s == "positions_tni" else "ok"))
        result.append(dict(event="cycle", numero=i+1, requetes=len(sources),
                           collectes=len(sources), erreurs_cumulees=int(fail),
                           nouvelles_lignes=100))
    return result


def audit(n):
    return dict(statut="audit_termine", mode="lecture_seule", anomalies_bloquantes=False,
                purge_autorisee=False, journaux=dict(collectes_confirmees=n, collectes_en_attente=0),
                raw=dict(octets=n*100), cleaned=dict(octets=n*200),
                octets_total_tables_realtime=n*1000,
                postgresql=dict(collection_metadata=dict(lignes=n), vehicle_positions=dict(lignes=n*10)))


def phase(data=None, ev=None, rc=0):
    return dict(code_retour=rc, duree_s=0, erreur=None,
                resultat=data or {}, evenements=ev or [])


class TestSupervision(unittest.TestCase):
    def test_schedule(self):
        for cycles, total in [(1, 6), (5, 14), (6, 20), (15, 42), (60, 168)]:
            self.assertEqual(sum(expected_sources(cycles).values()), total)

    def test_good_summary_including_empty(self):
        result = summarize(events(6), 6)
        self.assertEqual(result["anomalies"], [])
        self.assertEqual(result["requetes_effectuees"], 20)
        self.assertEqual(result["statuts"]["empty"], 6)
        self.assertEqual(result["nouvelles_lignes"], 600)

    def test_error_and_incomplete(self):
        self.assertIn("erreurs_collecte_ou_pipeline", summarize(events(1, True), 1)["anomalies"])
        self.assertIn("cycles_incomplets", summarize(events(1), 6)["anomalies"])

    def test_missing_confirmation(self):
        e = events(1)
        e[-1]["collectes"] = 5
        self.assertIn("collectes_non_confirmees", summarize(e, 1)["anomalies"])

    def test_audit_and_delta(self):
        self.assertTrue(check_audit(audit(20)))
        a = audit(20)
        a["journaux"]["collectes_en_attente"] = 1
        self.assertFalse(check_audit(a))
        self.assertEqual(audit_delta(audit(10), audit(20))["collectes"], 10)

    def test_cooldown(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            j = root/"journal"
            j.mkdir()
            now = datetime(2026, 12, 17, 0, 0, 20, tzinfo=timezone.utc)
            stamp = now-timedelta(seconds=40)
            (j/(stamp.date().isoformat()+".jsonl")).write_text(json.dumps(
                dict(source="horaires_tae", collected_at=stamp.isoformat()))+"\n")
            self.assertEqual(cooldown_seconds(root, now), 260)
            self.assertEqual(cooldown_seconds(root, now+timedelta(minutes=5)), 0)

    def test_future_timestamp(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); (root/"journal").mkdir()
            now = datetime(2026, 12, 17, tzinfo=timezone.utc)
            (root/"journal"/"2026-12-17.jsonl").write_text(json.dumps(
                dict(source="horaires_tae", collected_at=(now+timedelta(seconds=5)).isoformat()))+"\n")
            with self.assertRaises(ValueError):
                cooldown_seconds(root, now)

    def run_mock(self, *, mismatch=False, fail=False, backlog=False, low_disk=False):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder = root/"monitoring"; folder.mkdir()
            calls = []
            def runner(module, args, folder, name, timeout, stream):
                calls.append(name)
                return {
                    "01_reprise": phase(ev=[dict(event="reprise", lots=0)]),
                    "02_audit_avant": phase(audit(38)),
                    "03_collecte_etl": phase(ev=events(6, fail), rc=int(fail)),
                    "04_audit_apres": phase(audit(57 if mismatch else 58)),
                    "05_agregation": phase(dict(statut="agregation_terminee", volumes_conformes=True,
                                                 archives_restantes=int(backlog), purge=False)),
                }[name]
            with patch("etl.supervise_astuce_realtime.shutil.disk_usage") as disk:
                disk.return_value.free = MIN_FREE - 1 if low_disk else MIN_FREE + 1024**3
                report = supervise(root, "25903", 6, folder, runner=runner, sleep=lambda _: None)
            self.assertEqual(report, json.loads((folder/"rapport.json").read_text(encoding="utf-8")))
            return report, calls

    def test_complete_run(self):
        report, calls = self.run_mock()
        self.assertEqual(report["statut"], "test_valide")
        self.assertEqual(len(calls), 5)
        self.assertFalse(report["purge"])

    def test_mismatch_blocks_aggregation(self):
        report, calls = self.run_mock(mismatch=True)
        self.assertEqual(report["statut"], "test_non_valide")
        self.assertIn("ecart_journal_vers_postgresql", report["anomalies"])
        self.assertNotIn("05_agregation", calls)

    def test_error_still_audits(self):
        report, calls = self.run_mock(fail=True)
        self.assertIn("04_audit_apres", calls)
        self.assertNotIn("05_agregation", calls)
        self.assertEqual(report["statut"], "test_non_valide")

    def test_backlog(self):
        report, _ = self.run_mock(backlog=True)
        self.assertEqual(report["statut"], "test_non_valide")

    def test_low_disk(self):
        report, calls = self.run_mock(low_disk=True)
        self.assertFalse(calls)
        self.assertEqual(report["statut"], "test_non_valide")

    def test_real_subprocess_reading_json(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            # "json.tool" lit un fichier JSON sans dependance.
            data = root/"input.json"; data.write_text('{"statut":"ok"}')
            res = run_module("json.tool", [str(data)], root, "test", 15)
            self.assertEqual(res["resultat"], {"statut":"ok"})
            self.assertEqual(res["code_retour"], 0)


if __name__ == "__main__":
    unittest.main()
