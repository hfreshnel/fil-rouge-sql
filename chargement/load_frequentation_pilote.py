"""Import pilote (7 jours seulement) depuis le dataset final RIVEO, sans toucher à public."""
from pathlib import Path
from datetime import date
import hashlib
import json
import os
from collections import Counter

import psycopg
from psycopg.types.json import Jsonb
from dotenv import load_dotenv
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'data/astuce/simulation/frequentation_transports'
DDL = ROOT / 'sql/fr_07_ridership_passages.sql'
START, END = date(2024, 1, 1), date(2024, 1, 7)
COLS = ['passage_id','date','heure','trip_id','route_id','stop_id','stop_sequence','mode_transport','modele_vehicule','capacite_vehicule','nb_montees']


def main():
    raw = (BASE / '_manifest.json').read_bytes()
    m = json.loads(raw)
    q = json.loads((BASE / '_rapport_qualite.json').read_text(encoding='utf-8'))
    if (m['data_nature'] != 'synthetic_ridership' or m['generator_version'] != 'frequentation-1'
        or m['debut'] != '2024-01-01' or m['fin'] != '2026-12-15'
        or q['validation'] is not True or q['nombre_lignes'] != m['passages_generes']):
        raise ValueError('Dataset final ou rapport qualité incompatible')
    cal = ROOT / 'data/astuce/simulation/astuce_gtfs_2026-12-15/calendrier-1_2024-01-01_2026-12-15'
    for key, expected in m['calendar_sha256'].items():
        if hashlib.sha256((cal / (key + '.parquet')).read_bytes()).hexdigest() != expected:
            raise ValueError('Empreinte calendrier divergente')
    ref = ROOT / 'data/astuce/referentiels/capacite_vehicules.csv'
    if hashlib.sha256(ref.read_bytes()).hexdigest() != m['referentiel_sha256']:
        raise ValueError('Empreinte véhicules divergente')
    report = json.loads((cal / 'projection_report.json').read_text(encoding='utf-8'))
    load_dotenv(ROOT / '.env')
    with psycopg.connect(os.environ['PG_DSN'], connect_timeout=8) as conn:
        with conn.cursor() as c:
            c.execute('SELECT current_database()')
            if c.fetchone()[0] != 'metropole':
                raise ValueError('Base cible différente de metropole')
            c.execute("SELECT pg_advisory_xact_lock(hashtext('riveo.ridership.import'))")
            c.execute('''SELECT r.simulation_id FROM simulation.runs r JOIN transport.feeds f USING(gtfs_version)
                WHERE r.gtfs_version=%s AND f.source_sha256=%s AND r.parameters=%s
                AND r.period=daterange(%s::date,%s::date,'[]')''',
                (m['gtfs_version'], m['source_sha256'], Jsonb(report), m['debut'], m['fin']))
            runs = c.fetchall()
            if len(runs) != 1:
                raise ValueError('Calendrier chargé absent ou ambigu')
            run = runs[0][0]
            c.execute(DDL.read_text(encoding='utf-8'))
            c.execute('''INSERT INTO simulation.ridership_datasets(simulation_id,gtfs_version,period,manifest_sha256,manifest)
                SELECT simulation_id,gtfs_version,period,%s,%s FROM simulation.runs WHERE simulation_id=%s
                ON CONFLICT(manifest_sha256) DO NOTHING''', (hashlib.sha256(raw).hexdigest(), Jsonb(m),run))
            c.execute('SELECT dataset_id FROM simulation.ridership_datasets WHERE manifest_sha256=%s', (hashlib.sha256(raw).hexdigest(),))
            ds = c.fetchone()[0]
            # Python trie les identifiants par points de code. Collation C reproduit ce tri en UTF-8.
            c.execute('''INSERT INTO simulation.passage_templates(dataset_id,template_id,gtfs_version,trip_id,stop_sequence)
                SELECT %s,(row_number() OVER (ORDER BY trip_id COLLATE "C",stop_sequence)-1)::integer,
                    gtfs_version,trip_id,stop_sequence FROM transport.stop_times WHERE gtfs_version=%s
                ON CONFLICT DO NOTHING''',(ds,m['gtfs_version']))
            c.execute('SELECT count(*) FROM simulation.passage_templates WHERE dataset_id=%s',(ds,))
            if c.fetchone()[0] != 609875:
                raise ValueError('Nombre de passages types inattendu')
            c.execute("""CREATE TABLE IF NOT EXISTS simulation.ridership_passages_2024_01
                PARTITION OF simulation.ridership_passages FOR VALUES FROM ('2024-01-01') TO ('2024-02-01')""")
            c.execute('''CREATE TEMP TABLE stage_ridership (
                passage_id bigint NOT NULL, service_date date NOT NULL, heure text NOT NULL,
                trip_id text NOT NULL, route_id text NOT NULL, stop_id text NOT NULL,
                stop_sequence integer NOT NULL, mode_transport text NOT NULL, modele_vehicule text NOT NULL,
                capacite_vehicule integer NOT NULL, nb_montees integer NOT NULL
            ) ON COMMIT DROP''')
            path = BASE/'annee=2024/mois=01/part-000.parquet'
            pf = pq.ParquetFile(path)
            if pf.schema_arrow.names != COLS:
                raise ValueError('Colonnes Parquet inattendues')
            expected = Counter(); boardings = Counter()
            for i in range(pf.num_row_groups):
                df = pf.read_row_group(i).to_pandas()
                df = df.loc[df['date'].between(START,END)]
                if df.empty: continue
                if df.isna().any().any(): raise ValueError('Valeurs manquantes')
                expected.update(df.mode_transport.value_counts().to_dict())
                boardings.update(df.groupby('mode_transport').nb_montees.sum().to_dict())
                with c.copy('COPY stage_ridership FROM STDIN') as cp:
                    for row in df.itertuples(index=False,name=None): cp.write_row(row)
                print(f'{df.date.iloc[0]} : {len(df):,} passages lus',flush=True)
            if dict(expected) != {'BUS':573944,'METRO':45149} or dict(boardings) != {'BUS':516071,'METRO':106021}:
                raise ValueError('Le pilote extrait ne correspond pas au pilote validé')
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
            if c.fetchone()[0]: raise ValueError('Doublons dans le pilote')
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
                WHERE dataset_id=%s AND date BETWEEN %s AND %s GROUP BY mode_transport''',(ds,START,END))
            rows=c.fetchall()
            if {r[0]:r[1] for r in rows} != dict(expected) or {r[0]:r[2] for r in rows} != dict(boardings):
                raise ValueError('Volumes en base divergents')
            c.execute("SELECT pg_total_relation_size('simulation.ridership_passages_2024_01'), pg_total_relation_size('simulation.passage_templates')")
            partition, templates=c.fetchone()
    print(json.dumps({'statut':'pilote_charge','dataset_id':ds,'simulation_id':run,
        'passages_par_mode':dict(expected),'montees_par_mode':dict(boardings),
        'lignes':sum(expected.values()),'octets_partition_janvier':partition,'octets_referentiel_passages':templates},indent=2,default=int))

if __name__ == '__main__':
    main()
