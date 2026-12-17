"""RIVEO : analyses multi-événements et sauvegarde idempotente PostgreSQL."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

from analyses.impact_evenements_astuce import (
    NATURE, MODES, RADIUS_M, analyse, dataset_info, json_default, mode_metrics, parse_begin,
)

VERSION = "astuce-impact-batch-1"
DEFAULT_SELECTION = Path(__file__).resolve().with_name("selection_pilote_astuce.json")
METHOD = dict(rayon_m=RADIUS_M, marge_avant_minutes=60, marge_apres_minutes=60,
              reference_semaines=[1,2,3,4], reference_heure="Europe/Paris",
              exclusion_autres_evenements=True, min_reference_robuste=2,
              total_reference="semaines communes BUS et METRO",
              data_nature=NATURE, historical_network_reconstructed=True)


def canonical(obj):
    return json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(",",":"),
                      allow_nan=False,default=json_default)


def normalize(obj):
    return json.loads(canonical(obj))


def sha(obj):
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def read_selection(path):
    payload=json.loads(path.read_text(encoding="utf-8-sig"))
    ds=payload.get("dataset_id")
    version=payload.get("gtfs_version")
    candidates=payload.get("candidats")
    if type(ds) is not int or ds<1 or not isinstance(version,str) or not version:
        raise ValueError("Identite du dataset absente dans la selection")
    if not isinstance(candidates,list) or not 1<=len(candidates)<=30:
        raise ValueError("La selection doit contenir 1 a 30 occurrences")
    normalized=[]
    for c in candidates:
        uid=c.get("event_uid")
        if type(uid) is not int or uid<1:
            raise ValueError("Identifiant evenement invalide")
        when=parse_begin(c["begin_ts"]).isoformat()
        normalized.append(dict(event_uid=uid,begin_ts=when))
    keys={(c["event_uid"],c["begin_ts"]) for c in normalized}
    if len(keys)!=len(normalized):
        raise ValueError("Occurrence dupliquee dans la selection")
    return ds,version,sorted(normalized,key=lambda c:(c["event_uid"],c["begin_ts"]))


def total_measurement(measures):
    # Ne pas assimiler une mesure absente d'un mode a zero.
    parts=[measures.get(m) for m in MODES]
    if any(v is None or v["passages_planifies"]<=0 for v in parts):
        return None
    return dict(passages_planifies=sum(v["passages_planifies"] for v in parts),
                montees_simulees=sum(v["montees_simulees"] for v in parts))


def add_total(report):
    """Le total utilise uniquement les fenêtres conjointement disponibles."""
    windows=report["fenetres"]
    if [w["semaine"] for w in windows]!=[0,1,2,3,4]:
        raise ValueError("Fenêtres attendues manquantes")
    if set(report["indicateurs"])!=set(MODES):
        raise ValueError("Modes attendus manquants")
    for w in windows:
        if set(w["mesures"])!=set(MODES):
            raise ValueError("Mesures inattendues")
        w["mesures"]["TOTAL"]=total_measurement(w["mesures"])
    def measurement(w):
        item=w["mesures"]["TOTAL"]
        return (item["passages_planifies"],item["montees_simulees"]) if item is not None else None
    report["indicateurs"]["TOTAL"]=mode_metrics(
        measurement(windows[0]),
        [measurement(w) for w in windows[1:] if w["statut"]=="retenue"])
    return report


def checked_report(report, candidate, dataset_id, version):
    if (report.get("statut")!="analyse_terminee" or report.get("data_nature")!=NATURE
            or report.get("dataset_id")!=dataset_id or report.get("gtfs_version")!=version
            or report.get("rayon_m")!=RADIUS_M):
        raise ValueError("Rapport d'analyse incomplet ou incompatible")
    e=report["evenement"]
    if e["event_uid"]!=candidate["event_uid"] or parse_begin(
            json_default(e["begin_ts"]) if isinstance(e["begin_ts"],datetime) else e["begin_ts"]
            ).isoformat()!=candidate["begin_ts"]:
        raise ValueError("Occurrence differente de la selection")
    return normalize(add_total(report))


def source_snapshot(cur, ds, version, info):
    cur.execute("""SELECT manifest_sha256, f.source_sha256
                FROM simulation.ridership_datasets d
                JOIN transport.feeds f USING(gtfs_version)
                WHERE d.dataset_id=%s AND d.gtfs_version=%s""",(ds,version))
    row=cur.fetchone()
    if not row:
        raise ValueError("Version source du dataset introuvable")
    return normalize(dict(dataset_id=ds,**info,manifest_sha256=row[0],gtfs_sha256=row[1]))


def session_settings(cur, read_only):
    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + (", READ ONLY" if read_only else ""))
    cur.execute("SET LOCAL statement_timeout='180s'")
    cur.execute("SET LOCAL work_mem='32MB'")
    cur.execute("SET LOCAL TIME ZONE 'UTC'")
    cur.execute("SELECT current_database()")
    if cur.fetchone()[0]!="metropole":
        raise ValueError("Base attendue : metropole")


def compute(conn, ds, version, selection):
    with conn.cursor() as cur:
        session_settings(cur,True)
        info=dataset_info(cur,ds)
        if info["gtfs_version"]!=version:
            raise ValueError("GTFS de la sélection différent du dataset")
        source=source_snapshot(cur,ds,version,info)
        reports=[]
        for i,c in enumerate(selection,1):
            print(f"Analyse {i}/{len(selection)} — event_uid={c['event_uid']}",flush=True)
            result=analyse(cur,info,ds,c["event_uid"],parse_begin(c["begin_ts"]))
            reports.append(checked_report(result,c,ds,version))
        return source,reports


def manifest(source,selection,reports):
    return normalize(dict(analysis_version=VERSION,source=source,method=METHOD,
                          selection=selection,reports=reports))


def summary_rows(reports):
    rows=[]
    for report in reports:
        e=report["evenement"]
        for mode in (*MODES,"TOTAL"):
            m=report["indicateurs"][mode]
            rows.append(dict(event_uid=e["event_uid"],titre=e["titre"],begin_ts=e["begin_ts"],
                             mode_transport=mode,montees_simulees=m["montees_simulees_observees"],
                             reference=m["montees_simulees_reference"],semaines=m["semaines_reference_valides"],
                             indice=m["indice_montees"],variation_pct=m["variation_pct"],
                             statut=m["statut"],autres_occurrences=report["fenetres"][0]["autres_occurrences"]))
    return rows


def persist(conn, ds, version, selection, source, reports):
    from psycopg.types.json import Jsonb
    sql_path=Path(__file__).resolve().parents[1]/"sql/fr_10_astuce_impact_evenements.sql"
    result_sha=sha(manifest(source,selection,reports))
    selection_sha=sha(selection)
    with conn.cursor() as cur:
        session_settings(cur,False)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('riveo.astuce.impact.batch'))")
        current=source_snapshot(cur,ds,version,dataset_info(cur,ds))
        if current!=source:
            raise ValueError("Dataset ou referentiel modifie pendant le calcul")
        cur.execute(sql_path.read_text(encoding="utf-8"))
        cur.execute("""INSERT INTO analytics.astuce_impact_runs
                    (dataset_id,gtfs_version,analysis_version,result_sha256,selection_sha256,
                     source_snapshot,selection,method,event_count)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(result_sha256) DO NOTHING RETURNING run_id""",
                    (ds,version,VERSION,result_sha,selection_sha,Jsonb(source),Jsonb(selection),
                     Jsonb(METHOD),len(reports)))
        row=cur.fetchone()
        created=row is not None
        if created:
            run_id=row[0]
            values=[]
            for report in reports:
                e=report["evenement"]
                values.append((run_id,e["event_uid"],e["begin_ts"],e["end_ts"],Jsonb(report)))
            cur.executemany("""INSERT INTO analytics.astuce_impact_occurrences
                (run_id,event_uid,begin_ts,end_ts,report) VALUES (%s,%s,%s,%s,%s)""",values)
        else:
            cur.execute("SELECT run_id FROM analytics.astuce_impact_runs WHERE result_sha256=%s",(result_sha,))
            run_id=cur.fetchone()[0]
        # Verification du manifeste et de chaque rapport, meme en rejeu.
        cur.execute("""SELECT dataset_id,gtfs_version,analysis_version,selection_sha256,
                        source_snapshot,selection,method,event_count
                    FROM analytics.astuce_impact_runs WHERE run_id=%s""",(run_id,))
        if cur.fetchone()!=(ds,version,VERSION,selection_sha,source,selection,METHOD,len(reports)):
            raise ValueError("Metadonnees stockees divergentes")
        cur.execute("""SELECT event_uid,begin_ts,end_ts,report FROM analytics.astuce_impact_occurrences
                        WHERE run_id=%s ORDER BY event_uid,begin_ts""",(run_id,))
        stored=cur.fetchall()
        expected=[(r["evenement"]["event_uid"],parse_begin(r["evenement"]["begin_ts"]),
                   parse_begin(r["evenement"]["end_ts"]),r) for r in reports]
        if stored!=expected:
            raise ValueError("Rapports stockes divergents")
        cur.execute("SELECT count(*) FROM analytics.v_astuce_event_impact WHERE run_id=%s",(run_id,))
        metrics=cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM analytics.v_astuce_event_windows WHERE run_id=%s",(run_id,))
        windows=cur.fetchone()[0]
        if metrics!=3*len(reports) or windows!=15*len(reports):
            raise ValueError("Nombre de lignes des vues inattendu")
    return dict(run_id=run_id,empreinte_resultat=result_sha,nouveau_lot=created,
                occurrences_nouvelles=len(reports) if created else 0,
                lignes_indicateurs=metrics,lignes_fenetres=windows)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--selection",type=Path,default=DEFAULT_SELECTION)
    p.add_argument("--dry-run",action="store_true",help="Calcul uniquement, sans écriture SQL")
    a=p.parse_args()
    import psycopg
    from dotenv import load_dotenv
    load_dotenv(".env")
    try:
        # Garde-fou commun au projet. Ne mesure pas un disque Docker externe.
        if shutil.disk_usage(Path.cwd()).free<15*1024**3:
            raise ValueError("Moins de 15 Gio libres sur le disque du projet")
        ds,version,selection=read_selection(a.selection)
        with psycopg.connect(os.environ["PG_DSN"]) as conn:
            source,reports=compute(conn,ds,version,selection)
        output=dict(statut="analyses_terminees",data_nature=NATURE,dataset_id=ds,gtfs_version=version,
                    occurrences_analysees=len(reports),dry_run=a.dry_run,resultats=summary_rows(reports))
        if not a.dry_run:
            with psycopg.connect(os.environ["PG_DSN"]) as conn:
                output.update(persist(conn,ds,version,selection,source,reports))
        print(json.dumps(output,ensure_ascii=False,indent=2,default=json_default))
        return 0
    except Exception as exc:
        # Ne pas afficher un DSN. Les ecritures sont atomiques et annulees
        # si une exception survient avant le COMMIT.
        print(json.dumps(dict(statut="batch_interrompu",type=type(exc).__name__,
             message=str(exc) if isinstance(exc,ValueError) else
             "Verifier PostgreSQL, les droits et la selection; aucun lot partiel valide.",
             sqlstate=getattr(exc,"sqlstate",None)),
             ensure_ascii=False))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
