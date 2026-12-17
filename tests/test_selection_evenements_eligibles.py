from datetime import date, datetime, timedelta, timezone
import unittest

from analyses.selection_evenements_eligibles import eligible_weeks, sort_candidates, POOL_SQL

NOW=datetime(2026,12,12,12,tzinfo=timezone.utc)
DATASET=dict(debut=date(2024,1,1),fin=date(2026,12,15))


def windows():
    return [(k,NOW-timedelta(weeks=k),NOW+timedelta(hours=6)-timedelta(weeks=k),
             (NOW-timedelta(weeks=k)).date(),(NOW-timedelta(weeks=k)).date())
            for k in range(5)]


def candidate(uid,n,overlap=0,days=0):
    return dict(event_uid=uid,semaines_reference_potentielles=n,
                autres_occurrences_observees=overlap,begin_ts=NOW-timedelta(days=days))


class TestSelection(unittest.TestCase):
    def test_all_blocked(self):
        self.assertEqual(eligible_weeks(windows(),DATASET,1,{0:0,1:1,2:1,3:2,4:2}),(True,[]))

    def test_two_clean_weeks(self):
        self.assertEqual(eligible_weeks(windows(),DATASET,1,{0:0,1:0,2:1,3:0,4:2}),(True,[1,3]))

    def test_duration_mismatch_excluded(self):
        w=windows()
        k,s,e,d0,d1=w[2]
        w[2]=(k,s,e+timedelta(hours=1),d0,d1)
        self.assertEqual(eligible_weeks(w,DATASET,1,dict.fromkeys(range(5),0)),(True,[1,3,4]))

    def test_out_of_dataset_excluded(self):
        data=dict(DATASET,debut=date(2026,11,25))
        self.assertEqual(eligible_weeks(windows(),data,1,dict.fromkeys(range(5),0)),(True,[1,2]))

    def test_rank_only_by_reference_and_recency(self):
        result=sort_candidates([candidate(1,2),candidate(2,4,days=10),
                         candidate(3,4,overlap=1),candidate(4,4),
                         candidate(5,1),None],2,10)
        self.assertEqual([x["event_uid"] for x in result],[4,2,1])

    def test_pool_query_shape(self):
        self.assertEqual(POOL_SQL.count("%s"),7)
        self.assertIn("row_number()",POOL_SQL)
        self.assertNotIn("ridership_passages",POOL_SQL)


if __name__=="__main__":
    unittest.main()
