"""Charge le référentiel des véhicules RIVEO de façon additive et transactionnelle."""
import csv
import os
from datetime import date
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from simulation.vehicules import charger_referentiel

ROOT = Path(__file__).resolve().parents[1]
CSV = ROOT / 'data/astuce/referentiels/capacite_vehicules.csv'
DDL = ROOT / 'sql/fr_06_vehicle_models.sql'
COLS = ('modele_id', 'modele_vehicule', 'mode_transport', 'categorie',
        'capacite_vehicule', 'capacite_assise', 'capacite_debout',
        'admissible_depuis', 'nature_capacite', 'url_source')


def main():
    ref = charger_referentiel(CSV)
    with CSV.open(encoding='utf-8-sig', newline='') as f:
        rows = []
        for r in csv.DictReader(f):
            v = ref[r['modele_id']]
            rows.append((v.modele_id, v.modele_vehicule, v.mode_transport,
                         v.categorie, v.capacite_vehicule,
                         int(r['capacite_assise']) if r['capacite_assise'] else None,
                         int(r['capacite_debout']) if r['capacite_debout'] else None,
                         v.admissible_depuis, v.nature_capacite, v.url_source or None))
    if len({r[1] for r in rows}) != len(rows):
        raise ValueError('Noms de modèles dupliqués')
    load_dotenv(ROOT / '.env')
    with psycopg.connect(os.environ['PG_DSN'], connect_timeout=8) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT current_database()')
            if cur.fetchone()[0] != 'metropole':
                raise RuntimeError('La base cible doit être metropole')
            cur.execute("SELECT to_regclass('simulation.calendar_days'), to_regclass('transport.feeds')")
            if not all(cur.fetchone()):
                raise RuntimeError('GTFS ou calendrier non initialisé')
            cur.execute('SELECT count(*) FROM simulation.calendar_days')
            if cur.fetchone()[0] == 0:
                raise RuntimeError('Calendrier historique vide')
            cur.execute(DDL.read_text(encoding='utf-8'))
            cols = ', '.join(COLS)
            placeholders = ', '.join(['%s'] * len(COLS))
            cur.executemany(f'INSERT INTO simulation.vehicle_models ({cols}) VALUES ({placeholders}) ON CONFLICT (modele_id) DO NOTHING', rows)
            cur.execute(f'SELECT {cols} FROM simulation.vehicle_models WHERE modele_id = ANY(%s)', ([r[0] for r in rows],))
            if set(cur.fetchall()) != set(rows):
                raise RuntimeError('Référentiel existant différent du CSV : transaction annulée')
            cur.execute('SELECT mode_transport, count(*), min(capacite_vehicule), max(capacite_vehicule) FROM simulation.vehicle_models GROUP BY mode_transport ORDER BY mode_transport')
            stats = cur.fetchall()
    print(f'{len(rows)} modèles/profils validés et chargés dans simulation.vehicle_models.')
    for mode, count, minimum, maximum in stats:
        print(f'{mode}: {count} modèles/profils | capacité min={minimum} | max={maximum}')


if __name__ == '__main__':
    main()
