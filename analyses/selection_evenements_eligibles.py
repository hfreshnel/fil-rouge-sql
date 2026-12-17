"""Présélection de cas RIVEO selon la qualité de leurs références."""
import argparse
from datetime import date, timedelta
import json
import os

from analyses.impact_evenements_astuce import (
    RADIUS_M, ZONE_SQL, WINDOWS_SQL, CONFLICT_SQL, service_bounds,
    dataset_info, json_default, analyse,
)

# Repartir la recherche entre mois et communes pour ne pas tester uniquement
# des occurrences recentres d'expositions repetitives en centre-ville.
# Les modes doivent etre presents dans le GTFS statique de la zone.
POOL_SQL = """
WITH scoped AS MATERIALIZED (
 SELECT e.event_uid,e.title,v.venue_id,v.name AS lieu,v.city,o.begin_ts,o.end_ts,v.lat,v.lon
 FROM public.event_occurrences o JOIN public.events e USING(event_uid)
 JOIN public.venues v USING(venue_id)
 WHERE e.status IS DISTINCT FROM 'annule'
   AND v.lat BETWEEN -90 AND 90 AND v.lon BETWEEN -180 AND 180
   AND o.end_ts > o.begin_ts AND o.end_ts <= o.begin_ts + interval '8 hours'
   AND (o.begin_ts AT TIME ZONE 'Europe/Paris')::date BETWEEN %s AND %s
   AND (o.end_ts AT TIME ZONE 'Europe/Paris')::date <= %s
), venues_in_scope AS MATERIALIZED (
 SELECT DISTINCT venue_id,lat,lon FROM scoped
), served AS MATERIALIZED (
 SELECT DISTINCT st.stop_id,r.mode
 FROM transport.stop_times st
 JOIN transport.trips t USING(gtfs_version,trip_id)
 JOIN transport.routes r USING(gtfs_version,route_id)
 WHERE st.gtfs_version=%s
), sites AS MATERIALIZED (
 SELECT s.stop_id,s.stop_lat,s.stop_lon,m.mode
 FROM transport.stops s JOIN served m USING(stop_id)
 WHERE s.gtfs_version=%s AND s.location_type=0
), coverage AS MATERIALIZED (
 SELECT v.venue_id,
        count(DISTINCT b.stop_id) FILTER (WHERE b.mode='bus') AS arrets_bus,
        count(DISTINCT b.stop_id) FILTER (WHERE b.mode='metro') AS arrets_metro
 FROM venues_in_scope v
 JOIN sites b ON public.distance_m(v.lat,v.lon,b.stop_lat,b.stop_lon)<=%s
 GROUP BY v.venue_id
 HAVING bool_or(b.mode='bus') AND bool_or(b.mode='metro')
), ranked AS (
 SELECT a.*,c.arrets_bus,c.arrets_metro,
        row_number() OVER (
            PARTITION BY date_trunc('month',a.begin_ts AT TIME ZONE 'Europe/Paris'),a.city
            ORDER BY a.begin_ts DESC,a.event_uid
        ) AS rn
 FROM scoped a JOIN coverage c USING(venue_id)
)
SELECT event_uid,title,lieu,city,begin_ts,end_ts,lat,lon,arrets_bus,arrets_metro
FROM ranked
ORDER BY rn,begin_ts DESC,event_uid
LIMIT %s
"""


def eligible_weeks(windows, dataset, max_offset, conflicts):
    """Reference stricte : mêmes 4 semaines, durée égale et sans événement."""
    duration = windows[0][2] - windows[0][1]
    result = []
    observed_ok = False
    for k, start, end, local0, local1 in windows:
        lo, hi = service_bounds(local0, local1, max_offset)
        if lo < dataset["debut"] or hi > dataset["fin"] or end <= start or end-start != duration:
            continue
        if k == 0:
            observed_ok = True
        elif conflicts[k] == 0:
            result.append(k)
    return observed_ok, result


def screen_one(cur, dataset, event, max_offset):
    uid,title,venue,city,t0,t1,lat,lon,bus,metro = event
    version=dataset["gtfs_version"]
    cur.execute(ZONE_SQL,(lat,lon,version,lat,lon,RADIUS_M))
    ids=[r[0] for r in cur.fetchall()]
    if not ids:
        return None
    cur.execute(WINDOWS_SQL,(t0,t1))
    windows=cur.fetchall()
    if len(windows)!=5:
        raise ValueError("Nombre de fenetres inattendu")
    k,_,_,ld0,ld1 = windows[0]
    windows[0]=(k,t0-timedelta(hours=1),t1+timedelta(hours=1),ld0,ld1)
    conflicts={}
    for k,start,end,_,_ in windows:
        cur.execute(CONFLICT_SQL,(version,ids,uid,t0,end,start,lat,lon,RADIUS_M,RADIUS_M))
        conflicts[k]=cur.fetchone()[0]
    observed_ok,weeks=eligible_weeks(windows,dataset,max_offset,conflicts)
    if not observed_ok:
        return None
    return dict(event_uid=uid,titre=title,lieu=venue,ville=city,begin_ts=t0,end_ts=t1,
                arrets_bus=bus,arrets_metro=metro,autres_occurrences_observees=conflicts[0],
                semaines_reference_potentielles=len(weeks),semaines_sans_conflit=weeks,
                conflits_par_semaine={str(k):conflicts[k] for k in range(1,5)})


def sort_candidates(candidates, min_ref, limit):
    """Classement indépendant des valeurs de fréquentation."""
    valid=[r for r in candidates if r is not None
           and r["autres_occurrences_observees"]==0 and r["semaines_reference_potentielles"]>=min_ref]
    return sorted(valid,key=lambda r:(-r["semaines_reference_potentielles"],
                 -r["begin_ts"].timestamp(),r["event_uid"]))[:limit]


def run(cur, dataset_id, start, end, scan_limit, min_ref, limit, analyse_best):
    data=dataset_info(cur,dataset_id)
    version=data["gtfs_version"]
    lo=max(data["debut"]+timedelta(days=31),start or data["debut"])
    hi=min(data["fin"]-timedelta(days=2),end or data["fin"])
    if lo>hi:
        raise ValueError("Periode de recherche vide")
    cur.execute("SELECT max(departure_day_offset) FROM transport.stop_times WHERE gtfs_version=%s",(version,))
    max_offset=cur.fetchone()[0]
    if max_offset is None:
        raise ValueError("GTFS vide")
    cur.execute(POOL_SQL,(lo,hi,hi,version,version,RADIUS_M,scan_limit))
    pool=cur.fetchall()
    tested=[]
    for event in pool:
        tested.append(screen_one(cur,data,event,max_offset))
    result=sort_candidates(tested,min_ref,limit)
    output=dict(statut="preselection_terminee",dataset_id=dataset_id,gtfs_version=version,
                periode_recherche=[lo,hi],rayon_m=RADIUS_M,occurrences_testees=len(tested),
                minimum_semaines_reference=min_ref,candidats=result,
                note="Références potentielles : la présence de passages simulés reste à vérifier.")
    if analyse_best and result:
        best=result[0]
        output["analyse_pilote"]=analyse(cur,data,dataset_id,best["event_uid"],best["begin_ts"])
    return output


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset-id",type=int,default=1)
    p.add_argument("--start",type=date.fromisoformat)
    p.add_argument("--end",type=date.fromisoformat)
    p.add_argument("--scan-limit",type=int,default=100)
    p.add_argument("--min-reference",type=int,default=2)
    p.add_argument("--limit",type=int,default=8)
    p.add_argument("--analyse-best",action="store_true")
    a=p.parse_args()
    if not 1<=a.scan_limit<=200 or not 1<=a.min_reference<=4 or not 1<=a.limit<=30 or a.dataset_id<1:
        p.error("Bornes invalides")
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(".env")
    try:
        with psycopg.connect(os.environ["PG_DSN"]) as conn:
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cur.execute("SET LOCAL statement_timeout='180s'")
                cur.execute("SET LOCAL work_mem='32MB'")
                cur.execute("SET LOCAL TIME ZONE 'UTC'")
                cur.execute("SELECT current_database()")
                if cur.fetchone()[0]!="metropole":
                    raise ValueError("Base attendue : metropole")
                output=run(cur,a.dataset_id,a.start,a.end,a.scan_limit,a.min_reference,a.limit,a.analyse_best)
        print(json.dumps(output,indent=2,ensure_ascii=False,default=json_default))
        return 0
    except Exception as exc:
        print(json.dumps(dict(statut="preselection_interrompue",type=type(exc).__name__,
                        message=str(exc) if isinstance(exc,ValueError) else
                        "Verifier les tables, la connexion et les droits."),ensure_ascii=False))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
