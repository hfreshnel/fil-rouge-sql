"""PoC RIVEO : indice local de montées simulées autour d'une occurrence."""
import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os

RADIUS_M = 800
MODES = ("BUS", "METRO")
NATURE = "synthetic_ridership"

# Fenetre pilote limitee aux occurrences recentes et courtes. Le mode
# disponible est determine par les passages GTFS, pas le nom de l'arret.
LIST_SQL = """
WITH recent AS MATERIALIZED (
    SELECT e.event_uid,e.title,v.name AS lieu,v.city,o.begin_ts,o.end_ts,v.lat,v.lon
    FROM public.event_occurrences o JOIN public.events e USING(event_uid)
    JOIN public.venues v USING(venue_id)
    WHERE e.status IS DISTINCT FROM 'annule'
      AND v.lat BETWEEN -90 AND 90 AND v.lon BETWEEN -180 AND 180
      AND o.end_ts > o.begin_ts AND o.end_ts <= o.begin_ts + interval '8 hours'
      AND (o.begin_ts AT TIME ZONE 'Europe/Paris')::date BETWEEN %s AND %s
      AND (o.end_ts AT TIME ZONE 'Europe/Paris')::date <= %s
    ORDER BY o.begin_ts DESC,e.event_uid LIMIT 200
), served AS MATERIALIZED (
    SELECT DISTINCT st.stop_id,r.mode
    FROM transport.stop_times st
    JOIN transport.trips t USING(gtfs_version,trip_id)
    JOIN transport.routes r USING(gtfs_version,route_id)
    WHERE st.gtfs_version=%s
), sites AS MATERIALIZED (
    SELECT DISTINCT s.stop_id,s.stop_lat,s.stop_lon,m.mode
    FROM transport.stops s JOIN served m USING(stop_id)
    WHERE s.gtfs_version=%s AND s.location_type=0
)
SELECT a.event_uid,a.title,a.lieu,a.city,a.begin_ts,a.end_ts,
       count(DISTINCT b.stop_id) FILTER (WHERE b.mode='bus') AS arrets_bus,
       count(DISTINCT b.stop_id) FILTER (WHERE b.mode='metro') AS arrets_metro
FROM recent a
JOIN sites b ON public.distance_m(a.lat,a.lon,b.stop_lat,b.stop_lon)<=%s
GROUP BY a.event_uid,a.title,a.lieu,a.city,a.begin_ts,a.end_ts
ORDER BY (count(DISTINCT b.stop_id) FILTER (WHERE b.mode='metro')>0) DESC,
         a.begin_ts DESC,a.event_uid
LIMIT %s
"""

EVENT_SQL = """
SELECT e.event_uid,e.title,v.name,v.city,o.begin_ts,o.end_ts,v.lat,v.lon
FROM public.events e JOIN public.event_occurrences o USING(event_uid)
LEFT JOIN public.venues v USING(venue_id)
WHERE e.event_uid=%s AND e.status IS DISTINCT FROM 'annule'
ORDER BY o.begin_ts
"""

ZONE_SQL = """
SELECT stop_id,stop_name,station_id,stop_lat,stop_lon,
       public.distance_m(%s,%s,stop_lat,stop_lon) AS distance_m
FROM transport.stops
WHERE gtfs_version=%s AND location_type=0
  AND public.distance_m(%s,%s,stop_lat,stop_lon)<=%s
ORDER BY distance_m,stop_id
"""

# Conserve la methode du fil rouge : de 1h avant le debut a 1h apres la fin,
# et 4 fenetres precedentes au meme horaire civil de Paris.
WINDOWS_SQL = """
WITH base AS (
 SELECT (%s::timestamptz - interval '1 hour') AT TIME ZONE 'Europe/Paris' AS lo,
        (%s::timestamptz + interval '1 hour') AT TIME ZONE 'Europe/Paris' AS hi
)
SELECT k, (lo-k*interval '7 days') AT TIME ZONE 'Europe/Paris' AS debut,
          (hi-k*interval '7 days') AT TIME ZONE 'Europe/Paris' AS fin,
          (lo-k*interval '7 days')::date AS debut_local,
          (hi-k*interval '7 days')::date AS fin_local
FROM base CROSS JOIN generate_series(0,4) k
ORDER BY k
"""

# Toute autre occurrence qui partage au moins un arret dans un rayon de
# 800 m et dont la fenetre +/-1h chevauche la fenetre testee.
CONFLICT_SQL = """
WITH zone AS MATERIALIZED (
    SELECT stop_lat,stop_lon FROM transport.stops
    WHERE gtfs_version=%s AND stop_id=ANY(%s::text[])
)
SELECT count(*)
FROM public.event_occurrences o
JOIN public.events e USING(event_uid)
JOIN public.venues v USING(venue_id)
WHERE e.status IS DISTINCT FROM 'annule'
  AND v.lat BETWEEN -90 AND 90 AND v.lon BETWEEN -180 AND 180
  AND (o.event_uid,o.begin_ts)<>(%s,%s::timestamptz)
  AND o.begin_ts < %s::timestamptz + interval '1 hour'
  AND o.end_ts > %s::timestamptz - interval '1 hour'
  AND public.distance_m(v.lat,v.lon,%s,%s)<= 2*%s+1
  AND EXISTS (SELECT 1 FROM zone s
              WHERE public.distance_m(v.lat,v.lon,s.stop_lat,s.stop_lon)<=%s)
"""

# Filtre explicite sur jour de service pour reduire les partitions lues.
# Le filtre final sur ts traite correctement les horaires apres 24:00.
METRICS_SQL = """
SELECT mode_transport,count(*)::bigint AS passages_planifies,
       sum(nb_montees)::bigint AS montees_simulees
FROM analytics.v_ridership_passages
WHERE dataset_id=%s AND date BETWEEN %s AND %s
  AND stop_id=ANY(%s::text[]) AND ts >= %s AND ts < %s
GROUP BY mode_transport
"""


def json_default(obj):
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError(type(obj).__name__)


def parse_begin(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("--begin doit inclure son fuseau (+01:00, +02:00 ou Z)")
    return dt.astimezone(timezone.utc)


def service_bounds(local_start, local_end, max_offset):
    # Une marge d'un jour tient compte de l'origine GTFS midi - 12 heures
    # les jours de changement d'heure. Les instants exacts sont ensuite filtres.
    return local_start-timedelta(days=max_offset+1), local_end+timedelta(days=1)


def mode_metrics(observed, references):
    """Absence de passage = référence inutilisable, jamais impute a zero."""
    good = [r for r in references if r is not None and r[0] > 0]
    n = len(good)
    ref_pass = sum(r[0] for r in good)/n if n else None
    ref_board = sum(r[1] for r in good)/n if n else None
    op, ob = observed if observed is not None else (0, None)
    if not op:
        ob = None
    index = ob/ref_board if ob is not None and ref_board is not None and ref_board > 0 else None
    norm = (ob/op)/(ref_board/ref_pass) if index is not None and ref_pass else None
    def r(value, digits=2):
        return round(value,digits) if value is not None else None
    return dict(passages_planifies_observes=op,montees_simulees_observees=ob,
                semaines_reference_valides=n,passages_planifies_reference=r(ref_pass),
                montees_simulees_reference=r(ref_board),indice_montees=r(index,4),
                variation_pct=r((index-1)*100) if index is not None else None,
                indice_montees_par_passage=r(norm,4),
                statut=("aucun_passage_observe" if not op else "reference_insuffisante" if n<2
                        else "reference_nulle" if ref_board==0 else "calculable"))


def dataset_info(cur, dataset):
    cur.execute("""SELECT simulation_id,gtfs_version,lower(period),upper(period)-1,
                       manifest->>'data_nature',manifest->>'event_influence'
                FROM simulation.ridership_datasets WHERE dataset_id=%s""", (dataset,))
    row = cur.fetchone()
    if not row or row[4] != NATURE:
        raise ValueError("Dataset synthétique introuvable")
    return dict(zip(("simulation_id","gtfs_version","debut","fin","nature","influence_evenements"),row))


def list_candidates(cur, dataset, start, end, limit):
    lo = max(dataset["debut"]+timedelta(days=31),start or dataset["debut"])
    hi = min(dataset["fin"]-timedelta(days=2),end or dataset["fin"])
    if lo > hi:
        raise ValueError("Période de recherche vide")
    version=dataset["gtfs_version"]
    cur.execute(LIST_SQL,(lo,hi,hi,version,version,RADIUS_M,limit))
    fields=("event_uid","titre","lieu","ville","begin_ts","end_ts","arrets_bus","arrets_metro")
    return dict(statut="selection_evenements",rayon_m=RADIUS_M,
                periode_recherche=[lo,hi],candidats=[dict(zip(fields,row)) for row in cur.fetchall()],
                note="Couverture GTFS statique; la desserte effective projetee reste a verifier.")


def analyse(cur, info, dataset_id, event_id, begin):
    version = info["gtfs_version"]
    cur.execute(EVENT_SQL,(event_id,))
    all_rows = cur.fetchall()
    if not all_rows:
        raise ValueError("Evenement absent ou annule")
    selected = [r for r in all_rows if r[4]==begin] if begin else all_rows
    if len(selected)!=1:
        return dict(statut="choisir_occurrence",event_uid=event_id,
                    occurrences=[dict(begin_ts=r[4],end_ts=r[5]) for r in all_rows[:50]],
                    occurrences_total=len(all_rows),note="Relancer avec --begin et un horodatage exact.")
    event_id,title,venue,city,t0,t1,lat,lon = selected[0]
    if lat is None or lon is None or not (-90<=lat<=90 and -180<=lon<=180):
        raise ValueError("Lieu sans coordonnées valides")
    if t1<=t0 or t1-t0>timedelta(hours=8):
        raise ValueError("Ce pilote accepte les occurrences de duree comprise entre 0 et 8 h")
    cur.execute(ZONE_SQL,(lat,lon,version,lat,lon,RADIUS_M))
    stops = cur.fetchall()
    if not stops:
        raise ValueError("Aucun arret GTFS dans la zone")
    ids = [r[0] for r in stops]
    cur.execute("SELECT max(departure_day_offset) FROM transport.stop_times WHERE gtfs_version=%s",(version,))
    max_offset=cur.fetchone()[0]
    if max_offset is None:
        raise ValueError("GTFS vide")
    cur.execute(WINDOWS_SQL,(t0,t1))
    windows=cur.fetchall()
    # Fenetre observee exacte meme en cas de transition DST ambigue.
    k,_,_,ld0,ld1 = windows[0]
    windows[0]=(k,t0-timedelta(hours=1),t1+timedelta(hours=1),ld0,ld1)
    duration=windows[0][2]-windows[0][1]
    result=[]
    for k,start,end,local0,local1 in windows:
        lo,hi=service_bounds(local0,local1,max_offset)
        cur.execute(CONFLICT_SQL,(version,ids,event_id,t0,end,start,lat,lon,RADIUS_M,RADIUS_M))
        conflicts=cur.fetchone()[0]
        if lo<info["debut"] or hi>info["fin"]:
            reason="hors_periode_ou_couverture_incomplete"
        elif end<=start or end-start!=duration:
            reason="duree_differente_changement_heure"
        elif k and conflicts:
            reason="autre_evenement_dans_la_zone"
        else:
            reason=None
        counts={}
        if reason is None:
            cur.execute(METRICS_SQL,(dataset_id,lo,hi,ids,start,end))
            counts={mode:(n,board) for mode,n,board in cur.fetchall()}
        result.append(dict(semaine=k,debut=start,fin=end,autres_occurrences=conflicts,
                           statut=reason or "retenue",mesures={m:dict(passages_planifies=counts[m][0],
                             montees_simulees=counts[m][1]) if m in counts else None for m in MODES}))
    summaries={}
    for m in MODES:
        def measurement(w):
            value=w["mesures"][m]
            return (value["passages_planifies"],value["montees_simulees"]) if value else None
        summaries[m]=mode_metrics(measurement(result[0]),[measurement(w) for w in result[1:] if w["statut"]=="retenue"])
    return dict(statut="analyse_terminee",data_nature=NATURE,gtfs_version=version,dataset_id=dataset_id,
                evenement=dict(event_uid=event_id,titre=title,lieu=venue,ville=city,begin_ts=t0,end_ts=t1),
                rayon_m=RADIUS_M,arrets_zone=len(stops),stations_zone=len({r[2] for r in stops}),
                arrets_proches=[dict(stop_id=r[0],nom=r[1],distance_m=round(r[5])) for r in stops[:10]],
                fenetres=result,indicateurs=summaries,
                note="Montées simulées, pas des voyageurs uniques; influence événementielle injectée au générateur. Aucune causalité réelle.")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dataset-id",type=int,default=1)
    p.add_argument("--event-uid",type=int)
    p.add_argument("--begin",type=parse_begin)
    p.add_argument("--start",type=date.fromisoformat)
    p.add_argument("--end",type=date.fromisoformat)
    p.add_argument("--limit",type=int,default=12)
    a=p.parse_args()
    if not 1<=a.limit<=30 or a.dataset_id<1 or (a.begin and a.event_uid is None):
        p.error("Arguments invalides")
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
                info=dataset_info(cur,a.dataset_id)
                result=(list_candidates(cur,info,a.start,a.end,a.limit) if a.event_uid is None
                        else analyse(cur,info,a.dataset_id,a.event_uid,a.begin))
                result["dataset_id"]=a.dataset_id
                result["dataset"]=info
        print(json.dumps(result,indent=2,ensure_ascii=False,default=json_default))
        return 0
    except Exception as exc:
        # Ne pas exposer le DSN.
        print(json.dumps(dict(statut="analyse_interrompue",type=type(exc).__name__,
                        message=str(exc) if isinstance(exc,ValueError) else
                        "Verifier les tables, la connexion et les droits."),ensure_ascii=False))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
