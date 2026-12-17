"""Référentiel de capacités et affectation déterministe (hypothétique) par course."""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
import hashlib
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
REFERENTIEL = RACINE / 'data/astuce/referentiels/capacite_vehicules.csv'

@dataclass(frozen=True)
class Vehicule:
    modele_id: str
    modele_vehicule: str
    mode_transport: str
    categorie: str
    capacite_vehicule: int
    admissible_depuis: date
    nature_capacite: str
    url_source: str

@lru_cache(maxsize=4)
def charger_referentiel(chemin: Path = REFERENTIEL) -> dict[str, Vehicule]:
    resultat = {}
    with chemin.open(encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            v = Vehicule(r['modele_id'], r['modele_vehicule'], r['mode_transport'],
                         r['categorie'], int(r['capacite_vehicule']),
                         date.fromisoformat(r['admissible_depuis']), r['nature_capacite'], r['url_source'])
            if not v.modele_id or v.modele_id in resultat or not 0 < v.capacite_vehicule <= 500:
                raise ValueError(f'Capacité ou identifiant invalide : {v}')
            if v.mode_transport not in ('BUS', 'METRO'):
                raise ValueError(f'Mode invalide : {v}')
            a, d = r['capacite_assise'], r['capacite_debout']
            if bool(a) != bool(d) or (a and (min(int(a), int(d)) < 0 or int(a) + int(d) != v.capacite_vehicule)):
                raise ValueError(f'Places incohérentes : {v}')
            if v.nature_capacite != 'hypothese_poc' and not v.url_source.startswith('https://'):
                raise ValueError(f'Source manquante : {v}')
            resultat[v.modele_id] = v
    if not resultat:
        raise ValueError('Référentiel vide')
    return resultat


def candidats(route_id: str, jour: date) -> tuple[Vehicule, ...]:
    """Règles PoC pour le lot GTFS 25903; aucune affectation historique certifiée."""
    ref = charger_referentiel()
    if route_id == 'TCAR:90':
        ids = ('CITADIS',)
    elif route_id == 'TCAR:95':
        if jour < date(2025, 11, 29):
            raise ValueError('T5 avant son ouverture')
        ids = ('EBUSCO12', 'EBUSCO18')
    elif route_id in ('TCAR:91','TCAR:92','TCAR:93','TCAR:94'):
        ids = ('CREALIS','CITELIS18','GX437','EBUSCO18')
    elif route_id in tuple(f'TCAR:{n}' for n in range(45, 52)) + ('TCAR:60',):
        ids = ('NAVETTE',)
    elif route_id.startswith('TNI:'):
        ids = ('CROSSWAY',)
    elif route_id.startswith('TAE:'):
        suffixe = route_id.split(':', 1)[1]
        if suffixe.isdigit() and int(suffixe) >= 100:
            ids = ('CAR',)
        else:
            ids = ('GX137','TAE_STD','EBUSCO12')
    elif route_id.startswith('TCAR:'):
        suffixe = route_id.split(':',1)[1]
        if not suffixe.isdigit():
            raise ValueError(f'Ligne non reconnue : {route_id}')
        numero = int(suffixe)
        if 1 <= numero <= 8:
            ids = ('C2','GX337','ECITARO','SCANIA','CITAROG','EBUSCO12')
        elif 200 <= numero < 400:
            ids = ('CAR','CROSSWAY')
        elif numero >= 500:
            ids = ('CROSSWAY',)
        else:
            ids = ('GX137','C2','GX337','ECITARO','SCANIA','EBUSCO12')
    else:
        raise ValueError(f'Exploitant inconnu : {route_id}')
    choix = tuple(ref[i] for i in ids if ref[i].admissible_depuis <= jour)
    if not choix:
        raise ValueError(f'Aucun modèle admissible : {route_id} {jour}')
    return choix


def affecter_vehicule(route_id: str, trip_id: str, service_date: date, seed: int = 42) -> Vehicule:
    """Même date de service + course + ligne + seed = même véhicule type à chaque arrêt."""
    choix = candidats(route_id, service_date)
    cle = f'{seed}|{service_date.isoformat()}|{route_id}|{trip_id}'.encode('utf-8')
    indice = int.from_bytes(hashlib.blake2b(cle, digest_size=8).digest(), 'big') % len(choix)
    return choix[indice]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--routes', type=Path, help='routes.csv du GTFS brut (facultatif)')
    args = parser.parse_args()
    ref = charger_referentiel()
    print(f'{len(ref)} modèles/profils validés.')
    if args.routes:
        with args.routes.open(encoding='utf-8-sig', newline='') as f:
            routes = list(csv.DictReader(f))
        for r in routes:
            for v in candidats(r['route_id'], date(2026,12,15)):
                attendu = 'METRO' if r['route_type'] == '1' else 'BUS'
                if v.mode_transport != attendu:
                    raise ValueError(f'Mode incohérent : {r["route_id"]}')
        print(f'{len(routes)} lignes GTFS couvertes par les règles du PoC.')
    for r in ('TCAR:90','TCAR:91','TCAR:95','TCAR:01','TCAR:45','TAE:A','TNI:26'):
        v = affecter_vehicule(r, 'EXEMPLE', date(2026,12,15))
        print(f'{r:10} {v.modele_vehicule:35} {v.capacite_vehicule:3} places | {v.nature_capacite}')

if __name__ == '__main__':
    main()
