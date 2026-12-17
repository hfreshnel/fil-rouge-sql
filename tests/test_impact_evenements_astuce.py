import unittest
from datetime import date, datetime, timezone
from analyses.impact_evenements_astuce import (
    mode_metrics, parse_begin, service_bounds, METRICS_SQL, LIST_SQL,
    CONFLICT_SQL, WINDOWS_SQL,
)


class TestImpact(unittest.TestCase):
    def test_reference_and_change(self):
        r=mode_metrics((120,180),[(100,100),(100,100),(100,100),(100,100)])
        self.assertEqual(r["indice_montees"],1.8)
        self.assertEqual(r["variation_pct"],80)
        self.assertEqual(r["indice_montees_par_passage"],1.5)
        self.assertEqual(r["statut"],"calculable")

    def test_average_weighted_by_supply(self):
        r=mode_metrics((100,200),[(100,100),(300,600)])
        self.assertEqual(r["passages_planifies_reference"],200)
        self.assertEqual(r["montees_simulees_reference"],350)
        self.assertAlmostEqual(r["indice_montees_par_passage"],2/1.75,places=4)

    def test_missing_reference_excluded(self):
        r=mode_metrics((10,20),[None,(0,0),(10,10)])
        self.assertEqual(r["semaines_reference_valides"],1)
        self.assertEqual(r["statut"],"reference_insuffisante")

    def test_zero_boardings_observed(self):
        r=mode_metrics((10,0),[(10,10),(10,10)])
        self.assertEqual(r["indice_montees"],0)
        self.assertEqual(r["variation_pct"],-100)

    def test_no_passages_observed(self):
        r=mode_metrics(None,[(10,10),(10,10)])
        self.assertIsNone(r["montees_simulees_observees"])
        self.assertIsNone(r["indice_montees"])
        self.assertEqual(r["statut"],"aucun_passage_observe")

    def test_zero_reference(self):
        r=mode_metrics((10,2),[(10,0),(10,0)])
        self.assertIsNone(r["indice_montees"])
        self.assertEqual(r["statut"],"reference_nulle")

    def test_no_usable_reference(self):
        r=mode_metrics((10,2),[])
        self.assertIsNone(r["montees_simulees_reference"])
        self.assertEqual(r["statut"],"reference_insuffisante")

    def test_time_offset(self):
        self.assertEqual(parse_begin("2026-12-10T20:00:00+01:00"),
                         datetime(2026,12,10,19,tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            parse_begin("2026-12-10T20:00:00")

    def test_service_day_bounds_after_midnight(self):
        self.assertEqual(service_bounds(date(2026,12,10),date(2026,12,11),1),
                         (date(2026,12,8),date(2026,12,12)))

    def test_sql_parameter_counts_and_filters(self):
        self.assertEqual(METRICS_SQL.count("%s"),6)
        self.assertEqual(LIST_SQL.count("%s"),7)
        self.assertEqual(CONFLICT_SQL.count("%s"),10)
        self.assertEqual(WINDOWS_SQL.count("%s"),2)
        self.assertIn("date BETWEEN",METRICS_SQL)
        self.assertIn("ts >= %s AND ts < %s",METRICS_SQL)


if __name__=="__main__":
    unittest.main()
