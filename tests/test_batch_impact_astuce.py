import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from analyses.batch_impact_astuce import (
    DEFAULT_SELECTION, add_total, checked_report, manifest, read_selection,
    sha, summary_rows, total_measurement,
)

def fixture():
    # Valeurs du pilote TRUST, sans dépendance à PostgreSQL.
    bus=[63,61,80,88,84]
    metro=[395,337,378,298,369]
    return dict(statut="analyse_terminee",data_nature="synthetic_ridership",
                dataset_id=1,gtfs_version="25903",rayon_m=800,
                evenement=dict(event_uid=98686320,titre="TRUST",begin_ts="2026-07-04T17:00:00+00:00",
                                end_ts="2026-07-04T19:30:00+00:00"),
                indicateurs={"BUS":{},"METRO":{}},
                fenetres=[dict(semaine=k,statut="retenue",autres_occurrences=0,
                    mesures={"BUS":dict(passages_planifies=138,montees_simulees=bus[k]),
                             "METRO":dict(passages_planifies=169,montees_simulees=metro[k])})
                          for k in range(5)])


class TestBatch(unittest.TestCase):
    def test_exact_pilot_selection(self):
        ds,version,items=read_selection(DEFAULT_SELECTION)
        self.assertEqual((ds,version,len(items)),(1,"25903",8))
        self.assertIn(dict(event_uid=98686320,begin_ts="2026-07-04T17:00:00+00:00"),items)

    def test_duplicate_selection_refused(self):
        item=dict(event_uid=1,begin_ts="2026-07-04T17:00:00+00:00")
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"selection.json"
            p.write_text(json.dumps(dict(dataset_id=1,gtfs_version="25903",candidats=[item,item])))
            with self.assertRaises(ValueError):
                read_selection(p)

    def test_total_trust(self):
        r=add_total(fixture())
        t=r["indicateurs"]["TOTAL"]
        self.assertEqual(t["montees_simulees_observees"],458)
        self.assertEqual(t["montees_simulees_reference"],423.75)
        self.assertEqual(t["variation_pct"],8.08)
        self.assertEqual(t["semaines_reference_valides"],4)
        self.assertEqual(t["passages_planifies_observes"],307)

    def test_missing_mode_not_imputed(self):
        self.assertIsNone(total_measurement({"BUS":None,"METRO":dict(passages_planifies=1,montees_simulees=2)}))
        r=fixture()
        r["fenetres"][1]["mesures"]["BUS"]=None
        t=add_total(r)["indicateurs"]["TOTAL"]
        self.assertEqual(t["semaines_reference_valides"],3)
        self.assertNotEqual(t["montees_simulees_reference"],423.75)

    def test_conflict_window_not_used(self):
        r=fixture()
        r["fenetres"][1]["statut"]="autre_evenement_dans_la_zone"
        self.assertEqual(add_total(r)["indicateurs"]["TOTAL"]["semaines_reference_valides"],3)

    def test_checked_occurrence(self):
        c=dict(event_uid=98686320,begin_ts="2026-07-04T17:00:00+00:00")
        r=fixture()
        r["evenement"]["begin_ts"]=datetime(2026,7,4,17,tzinfo=timezone.utc)
        self.assertEqual(checked_report(r,c,1,"25903")["evenement"]["begin_ts"],c["begin_ts"])
        with self.assertRaises(ValueError):
            checked_report(fixture(),dict(c,event_uid=4),1,"25903")

    def test_result_identity(self):
        r=add_total(fixture())
        s={"dataset_id":1}
        sel=[dict(event_uid=98686320,begin_ts="2026-07-04T17:00:00+00:00")]
        m=manifest(s,sel,[r])
        self.assertEqual(sha(m),sha(json.loads(json.dumps(m))))
        modified=copy.deepcopy(m)
        modified["reports"][0]["indicateurs"]["TOTAL"]["montees_simulees_observees"]=459
        self.assertNotEqual(sha(m),sha(modified))

    def test_summary_three_modes(self):
        r=add_total(fixture())
        for m in ("BUS","METRO"):
            r["indicateurs"][m]=dict(r["indicateurs"]["TOTAL"])
        self.assertEqual([x["mode_transport"] for x in summary_rows([r])],["BUS","METRO","TOTAL"])


if __name__=="__main__":
    unittest.main()
