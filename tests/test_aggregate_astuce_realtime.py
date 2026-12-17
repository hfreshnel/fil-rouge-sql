import json
from datetime import datetime, timedelta, timezone
import unittest

from etl.aggregate_astuce_realtime import (
    aggregate_rows, add_metrics, hour_utc, read_expected, UPSERT, FIELDS,
)
from collections import defaultdict


def row(*, mode="bus", route="TCAR:08", stop="S1", deleted=False,
        trip_match="exact", passage_match="exact", coords=True,
        trip=None, arrival=None, departure=None, stop_count=None, kind="position"):
    result = (mode,route,stop,deleted,trip_match,passage_match,coords,trip,arrival,departure)
    return result+(stop_count,) if kind == "course" else result


def aggregate(data, vehicle=0, trip_update=0):
    return aggregate_rows(lambda k: iter(data.get(k, [])),
                          dict(vehicle=vehicle,trip_update=trip_update))


class TestAggregate(unittest.TestCase):
    def test_hour_utc_with_offset(self):
        t = datetime(2026,12,17,15,12,33,tzinfo=timezone(timedelta(hours=1)))
        self.assertEqual(hour_utc(t), datetime(2026,12,17,14,tzinfo=timezone.utc))

    def test_empty_archive(self):
        groups, totals = aggregate({})
        self.assertFalse(groups)
        self.assertEqual(sum(totals.values()),0)

    def test_positions_group_and_deleted(self):
        rows = [row(),row(coords=False),row(deleted=True),row(stop=None)]
        groups, totals = aggregate({"position": rows},vehicle=4)
        self.assertEqual(totals["position"],4)
        self.assertEqual(groups[("position","bus","TCAR:08","S1")][:5],[3,1,2,2,1])
        self.assertIn(("position","bus","TCAR:08",None),groups)

    def test_route_mismatch_not_exact_even_if_stop_exact(self):
        groups,_ = aggregate({"position":[row(trip_match="route_mismatch")]},vehicle=1)
        self.assertEqual(next(iter(groups.values()))[:5],[1,0,0,0,1])

    def test_delay_null_zero_negative(self):
        data = {"course":[row(kind="course",stop=None,trip=-20,stop_count=4)],
                "passage":[row(arrival=None,departure=0),row(arrival=-5,departure=10),
                          row(arrival=15,departure=None),row(deleted=True,arrival=100)]}
        groups, totals = aggregate(data,trip_update=1)
        self.assertEqual(totals,dict(position=0,course=1,passage=4))
        self.assertEqual(groups[("course","bus","TCAR:08",None)][5:7],[1,-20])
        self.assertEqual(groups[("passage","bus","TCAR:08","S1")][7:],[2,10,2,10])

    def test_missing_position_blocks(self):
        with self.assertRaises(ValueError):
            aggregate({"position":[row()]},vehicle=2)

    def test_missing_stop_blocks(self):
        with self.assertRaises(ValueError):
            aggregate({"course":[row(kind="course",stop_count=2)],
                       "passage":[row()]},trip_update=1)

    def test_unknown_dimensions_kept(self):
        g,_ = aggregate({"position":[row(mode=None,route=None,stop=None,
                                        trip_match="trip_unknown",passage_match="trip_unknown")]},vehicle=1)
        self.assertEqual(list(g),[("position",None,None,None)])

    def test_expected_metadata(self):
        record = dict(source="positions_transdev",sha256="a"*64,status="ok",
                      counts=dict(vehicle=1,trip_update=0,alert=0))
        self.assertEqual(read_expected(json.dumps(record),record["source"],record["sha256"])["vehicle"],1)
        record["counts"]["trip_update"] = 1
        with self.assertRaises(ValueError):
            read_expected(json.dumps(record),record["source"],record["sha256"])

    def test_upsert_shape_and_additive_metrics(self):
        self.assertEqual(UPSERT.count("%s"),8+len(FIELDS))
        self.assertIn("ON CONFLICT",UPSERT)
        for field in FIELDS:
            self.assertIn(f"{field}=h.{field}+EXCLUDED.{field}",UPSERT)


if __name__ == "__main__":
    unittest.main()
