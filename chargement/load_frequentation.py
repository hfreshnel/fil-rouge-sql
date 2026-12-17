"""Import mensuel transactionnel du jeu de données final RIVEO.
Le pilote doit avoir été chargé au préalable. Aucun changement de schéma existant.
"""
import argparse
from collections import Counter
from datetime import date
import hashlib
import io
import json
import os
import shutil

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from dotenv import load_dotenv
import pyarrow.parquet as pq

from chargement.load_frequentation_pilote import ROOT, BASE, COLS

MIN_FREE = 15 * 1024**3


def mois_iter(debut, fin):
    start = date.fromisoformat(debut + '-01')
    last = date.fromisoformat(fin + '-01')
    if not date(2024,1,1) <= start <= last <= date(2026,12,1):
        raise ValueError('Mois hors période 2024-01 à 2026-12')
    while start <= last:
        nxt = date(start.year+int(start.month==12), start.month%12+1, 1)
        yield start, nxt
        start = nxt


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def controle_sources():
    raw = (BASE / '_manifest.json').read_bytes()
    m = json.loads(raw)
    q = json.loads((BASE / '_rapport_qualite.json').read_text(encoding='utf-8'))
    if (m['data_nature'] != 'synthetic_ridership' or m['generator_version'] != 'frequentation-1'
        or m['debut'] != '2024-01-01' or m['fin'] != '2026-12-15'
        or m['passages_generes'] != 121626745 or m['passages_attendus'] != m['passages_generes']
        or q['validation'] is not True or q['nombre_lignes'] != m['passages_generes']
        or q['passages_par_mode'] != m['passages_par_mode']
        or q['montees_par_mode'] != m['montees_simulees_par_mode']):
        raise ValueError('Dataset final ou rapport qualité incompatible')
    cal = ROOT / 'data/astuce/simulation/astuce_gtfs_2026-12-15/calendrier-1_2024-01-01_2026-12-15'
    for key, expected in m['calendar_sha256'].items():
        if sha(cal / (key + '.parquet')) != expected:
            raise ValueError('Empreinte calendrier divergente')
    if sha(ROOT / 'data/astuce/referentiels/capacite_vehicules.csv') != m['referentiel_sha256']:
        raise ValueError('Empreinte véhicules divergente')
    report = json.loads((cal / 'projection_report.json').read_text(encoding='utf-8'))
    parts = {x['fichier']: x for x in m['fichiers']}
    expected_paths = {f'annee={s.year}/mois={s.month:02}/part-000.parquet' for s,_ in mois_iter('2024-01','2026-12')}
    if len(m['fichiers']) != 36 or set(parts) != expected_paths:
        raise ValueError('Partitions inattendues')
    if sum(x['lignes'] for x in parts.values()) != m['passages_generes']:
        raise ValueError('Total des partitions divergent')
    for rel, item in parts.items():
        path = BASE / rel
        if path.stat().st_size != item['octets'] or pq.ParquetFile(path).metadata.num_rows != item['lignes']:
            raise ValueError(f'Partition incompatible : {rel}')
    return m, report, hashlib.sha256(raw).hexdigest(), parts


def charger_mois(dsn, m, report, digest, parts, start, nxt):
    from datetime import timedelta
    end = min(nxt - timedelta(days=1), date.fromisoformat(m['fin']))
    rel = f'annee={start.year}/mois={start.month:02}/part-000.parquet'
    pf = pq.ParquetFile(BASE / rel)
    if pf.schema_arrow.names != COLS:
        raise ValueError(f'Colonnes inattendues : {rel}')
    if shutil.disk_usage(ROOT).free < MIN_FREE:
        raise RuntimeError('Moins de 15 Gio libres sur le disque du projet : arrêt préventif')
    expected = Counter(); boardings = Counter()
    with psycopg.connect(dsn, connect_timeout=8) as conn, conn.cursor() as c:
        c.execute('SELECT current_database()')
        if c.fetchone()[0] != 'metropole':
            raise ValueError('Base cible différente de metropole')
        c.execute("SELECT pg_advisory_xact_lock(hashtext('riveo.ridership.import'))")
        c.execute('''SELECT d.dataset_id,d.simulation_id FROM simulation.ridership_datasets d
            JOIN simulation.runs r USING(simulation_id)
            JOIN transport.feeds f ON f.gtfs_version=d.gtfs_version
            WHERE d.manifest_sha256=%s AND d.manifest=%s AND r.parameters=%s
            AND f.source_sha256=%s AND d.gtfs_version=%s
            AND d.period=daterange(%s::date,%s::date,'[]')''',
            (digest,Jsonb(m),Jsonb(report),m['source_sha256'],m['gtfs_version'],m['debut'],m['fin']))
        runs = c.fetchall()
        if len(runs)!=1:
            raise ValueError('Dataset pilote absent ou ambigu')
        ds,run = runs[0]
        c.execute('SELECT count(*) FROM simulation.passage_templates WHERE dataset_id=%s',(ds,))
        if c.fetchone()[0]!=609875:
            raise ValueError('Référentiel passages incompatible')
        name = f'ridership_passages_{start.year}_{start.month:02}'
        c.execute(sql.SQL('CREATE TABLE IF NOT EXISTS simulation.{} PARTITION OF simulation.ridership_passages FOR VALUES FROM ({}) TO ({})').format(sql.Identifier(name),sql.Literal(start),sql.Literal(nxt)))
        c.execute('''CREATE TEMP TABLE stage_ridership (
            passage_id bigint NOT NULL, service_date date NOT NULL, heure text NOT NULL,
            trip_id text NOT NULL, route_id text NOT NULL, stop_id text NOT NULL,
            stop_sequence integer NOT NULL, mode_transport text NOT NULL, modele_vehicule text NOT NULL,
            capacite_vehicule integer NOT NULL, nb_montees integer NOT NULL
        ) ON COMMIT DROP''')
        for i in range(pf.num_row_groups):
            df = pf.read_row_group(i).to_pandas()
            if df.empty: continue
            if df.isna().any().any() or not df['date'].between(start,end).all():
                raise ValueError(f'Valeur manquante ou date hors partition : {rel}')
            if not df['mode_transport'].isin(['BUS','METRO']).all():
                raise ValueError(f'Mode invalide : {rel}')
            expected.update(df.mode_transport.value_counts().to_dict())
            boardings.update(df.groupby('mode_transport').nb_montees.sum().to_dict())
            # COPY CSV par groupe de lignes (un jour) : pas de matérialisation de tout le mois en RAM.
            buf = io.StringIO()
            df.to_csv(buf,index=False,header=False,lineterminator='\n')
            with c.copy('COPY stage_ridership FROM STDIN WITH (FORMAT CSV)') as cp:
                cp.write(buf.getvalue().encode('utf-8'))
        if sum(expected.values()) != parts[rel]['lignes']:
            raise ValueError('Nombre de lignes source divergent')
        c.execute('ANALYZE stage_ridership')
        # Validation des 11 champs contre les tables de référence et le calendrier.
        c.execute('''SELECT count(*) FROM stage_ridership a
            LEFT JOIN simulation.passage_templates k ON k.dataset_id=%s AND k.template_id=a.passage_id %% 1000000000
            LEFT JOIN transport.stop_times s ON (s.gtfs_version,s.trip_id,s.stop_sequence)=(k.gtfs_version,k.trip_id,k.stop_sequence)
            LEFT JOIN transport.trips t ON (t.gtfs_version,t.trip_id)=(s.gtfs_version,s.trip_id)
            LEFT JOIN transport.routes r ON (r.gtfs_version,r.route_id)=(t.gtfs_version,t.route_id)
            LEFT JOIN simulation.service_dates j ON j.simulation_id=%s AND j.gtfs_version=t.gtfs_version
              AND j.service_id=t.service_id AND j.service_date=a.service_date
            LEFT JOIN simulation.vehicle_models v ON v.modele_vehicule=a.modele_vehicule
            WHERE k.template_id IS NULL OR j.service_id IS NULL OR v.modele_id IS NULL
              OR a.passage_id / 1000000000 <> a.service_date - DATE '0001-01-01' + 1
              OR (a.trip_id,a.stop_sequence,a.stop_id,a.heure,a.route_id,a.mode_transport)
                   IS DISTINCT FROM (s.trip_id,s.stop_sequence,s.stop_id,s.departure_time,t.route_id,upper(r.mode))
              OR (a.capacite_vehicule,a.mode_transport) IS DISTINCT FROM (v.capacite_vehicule,v.mode_transport)
              OR a.service_date<v.admissible_depuis OR a.nb_montees NOT BETWEEN 0 AND a.capacite_vehicule
              OR (s.pickup_type<>0 AND a.nb_montees<>0)
              OR a.service_date < coalesce((%s::jsonb->'route_start_dates'->>a.route_id)::date,'-infinity'::date)''',
            (ds,run,Jsonb(report)))
        if c.fetchone()[0]: raise ValueError('Passages incompatibles avec les référentiels')
        c.execute('SELECT count(*)-count(DISTINCT passage_id) FROM stage_ridership')
        if c.fetchone()[0]: raise ValueError('Doublons dans le mois')
        c.execute('''INSERT INTO simulation.ridership_passages(dataset_id,service_date,template_id,modele_id,nb_montees)
            SELECT %s,a.service_date,(a.passage_id %% 1000000000)::integer,v.modele_id,a.nb_montees
            FROM stage_ridership a JOIN simulation.vehicle_models v USING(modele_vehicule)
            ON CONFLICT DO NOTHING''',(ds,))
        c.execute('''SELECT count(*) FROM stage_ridership a LEFT JOIN simulation.ridership_passages p
            ON p.dataset_id=%s AND p.service_date=a.service_date AND p.template_id=a.passage_id %% 1000000000
            JOIN simulation.vehicle_models v ON v.modele_vehicule=a.modele_vehicule
            WHERE p.template_id IS NULL OR (p.modele_id,p.nb_montees) IS DISTINCT FROM (v.modele_id,a.nb_montees)''',(ds,))
        if c.fetchone()[0]: raise ValueError('Données existantes divergentes')
        c.execute('''SELECT mode_transport,count(*),sum(nb_montees) FROM analytics.v_ridership_passages
            WHERE dataset_id=%s AND date BETWEEN %s AND %s GROUP BY mode_transport''',(ds,start,end))
        rows=c.fetchall()
        if {r[0]:r[1] for r in rows} != dict(expected) or {r[0]:r[2] for r in rows} != dict(boardings):
            raise ValueError('Volumes en base divergents')

        c.execute('SELECT count(*) FROM simulation.ridership_passages WHERE dataset_id=%s AND service_date >= %s AND service_date < %s',(ds,start,nxt))
        if c.fetchone()[0] != sum(expected.values()):
            raise ValueError('Nombre physique de lignes divergent pour la partition')
        c.execute('SELECT pg_total_relation_size(%s::regclass)',('simulation.'+name,))
        size = c.fetchone()[0]
    result = {'mois':start.strftime('%Y-%m'),'dataset_id':ds,'simulation_id':run,
              'lignes':sum(expected.values()),'passages_par_mode':dict(expected),
              'montees_par_mode':dict(boardings),'octets_partition':size}
    print(json.dumps(result,ensure_ascii=False,default=int),flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start-month',default='2024-01')
    parser.add_argument('--end-month',default='2026-12')
    args = parser.parse_args()
    months = list(mois_iter(args.start_month,args.end_month))
    m,report,digest,parts = controle_sources()
    load_dotenv(ROOT / '.env')
    dsn=os.environ['PG_DSN']
    results=[]
    for start,nxt in months:
        print(f'Chargement et contrôle {start:%Y-%m} ...',flush=True)
        results.append(charger_mois(dsn,m,report,digest,parts,start,nxt))
    passages=Counter(); montees=Counter()
    for r in results:
        passages.update(r['passages_par_mode']); montees.update(r['montees_par_mode'])
    full = len(months)==36
    if full and (dict(passages)!=m['passages_par_mode'] or dict(montees)!=m['montees_simulees_par_mode']):
        raise ValueError('Totaux globaux divergents du manifeste')
    result={'statut':'charge_complet' if full else 'periode_chargee',
            'dataset_id':results[0]['dataset_id'],'mois_valides':len(months),
            'lignes_verifiees':sum(passages.values()),'passages_par_mode':dict(passages),
            'montees_par_mode':dict(montees),'octets_partitions':sum(r['octets_partition'] for r in results),
            'details':results}
    dest=BASE/f"_rapport_import_{args.start_month}_{args.end_month}.json"
    dest.write_text(json.dumps(result,ensure_ascii=False,indent=2,default=int),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='details'},ensure_ascii=False,indent=2,default=int))
    print('Rapport :',dest)


if __name__=='__main__':
    main()
