"""RIVEO : fréquentation synthétique par passage, à partir du calendrier projeté."""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from simulation.vehicules import affecter_vehicule, REFERENTIEL

VERSION = 'frequentation-1'
PARIS = ZoneInfo('Europe/Paris')
COLONNES = ['passage_id','date','heure','trip_id','route_id','stop_id','stop_sequence',
            'mode_transport','modele_vehicule','capacite_vehicule','nb_montees']
RACINE = Path(__file__).resolve().parents[1]
DEFAULT_GTFS = RACINE / 'data/astuce/cleaned/astuce_gtfs_2026-12-15'
DEFAULT_CAL = RACINE / 'data/astuce/simulation/astuce_gtfs_2026-12-15/calendrier-1_2024-01-01_2026-12-15'

def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda: f.read(1024*1024), b''): h.update(b)
    return h.hexdigest()

def origine(jour):
    return int((datetime.combine(jour, time(12), PARIS).astimezone(timezone.utc)-timedelta(hours=12)).timestamp())

def preparer(trips, routes, calls, stops):
    t = trips[['trip_id','route_id','service_id']].merge(routes[['route_id','mode']], on='route_id', validate='m:1')
    if t.trip_id.duplicated().any(): raise ValueError('Course type dupliquée')
    p = calls[['trip_id','stop_id','stop_sequence','departure_time','departure_seconds','pickup_type','drop_off_type']].merge(t, on='trip_id', validate='m:1', how='left')
    if p[['route_id','mode','service_id']].isna().any().any() or p.duplicated(['trip_id','stop_sequence']).any():
        raise ValueError('Passages GTFS invalides')
    if not p['mode'].isin(['bus','metro']).all(): raise ValueError('Mode inconnu')
    p = p.sort_values(['trip_id','stop_sequence']).reset_index(drop=True)
    p['template_id'] = np.arange(len(p), dtype=np.int64)
    p['rang'] = p.groupby('trip_id').cumcount()
    p['longueur'] = p.groupby('trip_id').trip_id.transform('size')
    s = stops[['stop_id','stop_lat','stop_lon']].copy().reset_index(drop=True)
    if s.stop_id.duplicated().any(): raise ValueError('Arrêt dupliqué')
    p['stop_idx'] = p.stop_id.map(pd.Series(s.index,index=s.stop_id))
    if p.stop_idx.isna().any(): raise ValueError('Arrêt inconnu')
    # Importance relative estimée par la desserte dans le GTFS, pas par comptage réel.
    freq = p.groupby('stop_id').size()
    p['attractivite'] = (np.log1p(p.stop_id.map(freq))/np.log1p(freq.quantile(.9))).clip(.20,1.5)
    return p, s

def index_evenements(events, occurrences, stops, seed):
    """Influence hypothétique après la fin; événements annulés exclus, rayon 800 m."""
    ev = events.loc[events.status.fillna('').ne('annule'), ['event_uid','lat','lon']].dropna()
    occ = occurrences[['event_uid','begin_ts','end_ts']].drop_duplicates().merge(ev, on='event_uid', validate='m:1')
    lat = np.radians(stops.stop_lat.to_numpy(dtype=float)); lon = np.radians(stops.stop_lon.to_numpy(dtype=float))
    proches = {}; effets = defaultdict(dict)
    rng = np.random.default_rng(seed + 891)
    for r in occ.sort_values(['event_uid','begin_ts','end_ts']).itertuples(index=False):
        fin = pd.Timestamp(r.end_ts); debut = pd.Timestamp(r.begin_ts)
        if pd.isna(fin) or pd.isna(debut) or fin <= debut: continue
        if fin.tzinfo is None or debut.tzinfo is None: raise ValueError('Horodatage événement sans fuseau')
        if r.event_uid not in proches:
            a = np.radians(float(r.lat)); b = np.radians(float(r.lon))
            h = np.sin((lat-a)/2)**2 + np.cos(a)*np.cos(lat)*np.sin((lon-b)/2)**2
            dist = 6371000 * 2 * np.arcsin(np.sqrt(np.clip(h,0,1)))
            ix = np.flatnonzero(dist <= 800)
            proches[r.event_uid] = (ix, 1 - dist[ix]/1000)
        ix, poids = proches[r.event_uid]
        if rng.random() < .30: continue  # Certains événements n'ont pas d'effet simulé.
        intensite = rng.uniform(.25, 2.0)
        heure = int(fin.timestamp())//3600
        for offset, profil in [(-1,.35),(0,1.),(1,.55)]:
            m = effets[heure+offset]
            for k,v in zip(ix, poids*intensite*profil): m[int(k)] = min(3.,m.get(int(k),0.)+float(v))
    return effets

def generer_jour(p, jour, services, ouvertures, attendus, flags, effets, n_stops, seed=42):
    d = p.loc[p.service_id.isin(services)].copy()
    for route, debut in ouvertures.items():
        if jour < date.fromisoformat(debut): d = d.loc[d.route_id.ne(route)]
    d = d.reset_index(drop=True)
    courses = d[['trip_id','route_id','mode']].drop_duplicates('trip_id').reset_index(drop=True)
    compte = courses.groupby('route_id').size().to_dict()
    if compte != attendus: raise ValueError(f'Courses divergentes du calendrier : {jour}')
    if d.empty: return pd.DataFrame(columns=COLONNES)
    vs = [affecter_vehicule(r.route_id,r.trip_id,jour,seed) for r in courses.itertuples(index=False)]
    cap = np.array([v.capacite_vehicule for v in vs],dtype=np.int32)
    modeles = np.array([v.modele_vehicule for v in vs],dtype=object)
    if any(v.mode_transport != m.upper() for v,m in zip(vs,courses['mode'])): raise ValueError('Mode véhicule incorrect')
    ti = d.trip_id.map(pd.Series(courses.index,index=courses.trip_id)).to_numpy(dtype=np.int64)
    rang = d.rang.to_numpy(dtype=int); longueur = d.longueur.to_numpy(dtype=int)
    sec = d.departure_seconds.to_numpy(dtype=np.int64); stop = d.stop_idx.to_numpy(dtype=int)
    pickup = d.pickup_type.to_numpy(dtype=int); drop = d.drop_off_type.to_numpy(dtype=int)
    rng = np.random.default_rng(np.random.SeedSequence([seed,jour.toordinal()]))
    # Temps GTFS : origine UTC midi local moins 12 h (comme clean_gtfs).
    utc_hours = (origine(jour)+sec)//3600
    boost = np.zeros(len(d)); anomaly = np.ones(n_stops)
    # Quelques anomalies indépendantes des événements, par jour et arrêt.
    ix = rng.choice(n_stops,size=max(1,n_stops//100),replace=False); anomaly[ix] = rng.uniform(1.3,2.3,len(ix))
    for h in np.unique(utc_hours):
        if h not in effets: continue
        w = np.zeros(n_stops)
        for k,v in effets[h].items(): w[k]=v
        mask = utc_hours==h; boost[mask]=w[stop[mask]]
    heures = (sec % 86400)/3600
    pointe = .28 + .85*np.exp(-((heures-8)/1.9)**2) + .80*np.exp(-((heures-17.5)/2.5)**2)
    facteur = .70 if jour.weekday()>=5 or flags[0] else (.85 if flags[1] else 1.)
    taux = .015*pointe*facteur*d.attractivite.to_numpy(float)*(1+boost)*anomaly[stop]
    taux *= rng.lognormal(0,.35,len(d)); taux = np.clip(taux,0,.8)
    charge = np.zeros(len(courses),dtype=np.int32); monte = np.zeros(len(d),dtype=np.int32)
    # État latent uniquement en mémoire; aucune descente ni charge exportée.
    for k in range(int(rang.max())+1):
        idx = np.flatnonzero(rang==k); t = ti[idx]; terminal = rang[idx]==longueur[idx]-1
        proba = np.where(drop[idx]==0, np.where(terminal,1.,.12),0.)
        charge[t] -= rng.binomial(charge[t],proba).astype(np.int32)
        demande = rng.poisson(cap[t]*taux[idx]); demande[(pickup[idx]!=0)|terminal] = 0
        m = np.minimum(demande,cap[t]-charge[t]).astype(np.int32)
        charge[t] += m; monte[idx] = m
        if np.any(charge[t]>cap[t]) or np.any(charge[t]<0): raise AssertionError('Charge incohérente')
    # ID stable pour ce lot : date ordinale + numéro de passage type, même en mode pilote.
    out = pd.DataFrame({'passage_id':jour.toordinal()*1_000_000_000+d.template_id.to_numpy(np.int64),
        'date':jour, 'heure':d.departure_time, 'trip_id':d.trip_id, 'route_id':d.route_id,
        'stop_id':d.stop_id, 'stop_sequence':d.stop_sequence.astype('int32'), 'mode_transport':d['mode'].str.upper(),
        'modele_vehicule':modeles[ti], 'capacite_vehicule':cap[ti], 'nb_montees':monte})
    if out.passage_id.duplicated().any() or not out.nb_montees.between(0,out.capacite_vehicule).all():
        raise ValueError('Contrôle qualité du passage échoué')
    return out[COLONNES]

def executer(gtfs, calendrier, sortie, debut, fin, seed, events_dir):
    import pyarrow as pa
    import pyarrow.parquet as pq
    if sortie.exists(): raise FileExistsError(f'Sortie déjà existante : {sortie}. Choisir un autre dossier.')
    if debut>fin or seed<0: raise ValueError('Période ou seed invalide')
    rapport = json.loads((calendrier/'projection_report.json').read_text(encoding='utf-8'))
    clean = json.loads((gtfs/'cleaning_report.json').read_text(encoding='utf-8'))
    if rapport['source_sha256'] != clean['sha256'] or rapport['version_gtfs'] != clean['version_gtfs']:
        raise ValueError('GTFS et calendrier incompatibles')
    if not date.fromisoformat(rapport['debut'])<=debut<=fin<=date.fromisoformat(rapport['fin']): raise ValueError('Hors période du calendrier')
    read=lambda directory,name: pd.read_parquet(directory/f'{name}.parquet')
    p,stops=preparer(read(gtfs,'trips'),read(gtfs,'routes'),read(gtfs,'stop_times'),read(gtfs,'stops'))
    if len(p)>=1_000_000_000: raise ValueError('Trop de passages types pour la règle des identifiants')
    jours=read(calendrier,'calendar_days'); services=read(calendrier,'service_dates'); lignes=read(calendrier,'line_calendar')
    for df in (jours,services,lignes):
        if not df.gtfs_version.eq(rapport['version_gtfs']).all(): raise ValueError('Version calendrier divergente')
        df['service_date']=pd.to_datetime(df.service_date).dt.date
    if jours.service_date.duplicated().any() or services.duplicated(['service_date','service_id']).any() or lignes.duplicated(['service_date','route_id']).any(): raise ValueError('Calendrier dupliqué')
    jours=jours.set_index('service_date'); actifs=services.groupby('service_date').service_id.agg(set).to_dict()
    attendus={j:g.set_index('route_id').projected_trips.astype(int).to_dict() for j,g in lignes.groupby('service_date')}
    dates=[debut+timedelta(days=i) for i in range((fin-debut).days+1)]
    if not set(dates)<=set(jours.index): raise ValueError('Jours manquants')
    effets=index_evenements(read(events_dir,'events'),read(events_dir,'occurrences'),stops,seed) if events_dir else {}
    # Calcul du volume exact à partir des services actifs (sans matérialiser tous les passages).
    tailles=p.groupby(['service_id','route_id']).size().to_dict()
    par_service=defaultdict(list)
    for (s,r),n in tailles.items(): par_service[s].append((r,n))
    ouvertures=rapport['route_start_dates']
    volume={j:sum(n for s in actifs.get(j,set()) for r,n in par_service[s] if r not in ouvertures or j>=date.fromisoformat(ouvertures[r])) for j in dates}
    print(f'Passages attendus : {sum(volume.values()):,}',flush=True)
    sortie.parent.mkdir(parents=True,exist_ok=True)
    schema=pa.schema([('passage_id',pa.int64()),('date',pa.date32()),('heure',pa.string()),('trip_id',pa.string()),('route_id',pa.string()),('stop_id',pa.string()),('stop_sequence',pa.int32()),('mode_transport',pa.string()),('modele_vehicule',pa.string()),('capacite_vehicule',pa.int32()),('nb_montees',pa.int32())],metadata={b'data_nature':b'synthetic_ridership',b'gtfs_version':rapport['version_gtfs'].encode(),b'generator_version':VERSION.encode()})
    stats=Counter(); board=Counter(); fichiers=[]
    with TemporaryDirectory(dir=sortie.parent) as tmp:
        stage=Path(tmp)/'dataset'; stage.mkdir(); writer=None; mois=None
        try:
            for j in dates:
                flags=(bool(jours.loc[j,'is_holiday']),bool(jours.loc[j,'is_school_break']))
                out=generer_jour(p,j,actifs.get(j,set()),ouvertures,attendus.get(j,{}),flags,effets,len(stops),seed)
                if len(out)!=volume[j]: raise ValueError(f'Volume divergent : {j}')
                if out.empty: continue
                if mois!=(j.year,j.month):
                    if writer is not None: writer.close(); writer=None
                    mois=(j.year,j.month); rel=Path(f'annee={j.year}')/f'mois={j.month:02}'/'part-000.parquet'; path=stage/rel; path.parent.mkdir(parents=True,exist_ok=True)
                    writer=pq.ParquetWriter(path,schema,compression='zstd'); fichiers.append(rel)
                writer.write_table(pa.Table.from_pandas(out,schema=schema,preserve_index=False),row_group_size=len(out))
                stats.update(out['mode_transport'].value_counts().to_dict()); board.update(out.groupby('mode_transport').nb_montees.sum().astype(int).to_dict())
                if j.day==1 or j==dates[-1]: print(j, sum(stats.values()), 'passages cumulés',flush=True)
        finally:
            if writer is not None: writer.close()
        if sum(stats.values())!=sum(volume.values()): raise ValueError('Volume final divergent')
        parts=[{'fichier':f.as_posix(),'lignes':pq.ParquetFile(stage/f).metadata.num_rows,'octets':(stage/f).stat().st_size} for f in fichiers]
        if sum(x['lignes'] for x in parts)!=sum(stats.values()): raise ValueError('Métadonnées Parquet divergentes')
        manifest={'generator_version':VERSION,'data_nature':'synthetic_ridership','gtfs_version':rapport['version_gtfs'],'source_sha256':rapport['source_sha256'],'seed':seed,'debut':str(debut),'fin':str(fin),'date_semantics':'jour de service GTFS; heure peut dépasser 24:00:00','historical_network_reconstructed':True,'vehicle_assignment':'simulated','event_influence':'simulated' if events_dir else 'disabled','events_sha256':{n:sha(events_dir/f'{n}.parquet') for n in ('events','occurrences')} if events_dir else {},'referentiel_sha256':sha(REFERENTIEL),'calendar_sha256':{n:sha(calendrier/f'{n}.parquet') for n in ('calendar_days','service_dates','line_calendar')},'passages_attendus':sum(volume.values()),'passages_generes':sum(stats.values()),'passages_par_mode':dict(stats),'montees_simulees_par_mode':dict(board),'octets_parquet':sum(x['octets'] for x in parts),'fichiers':parts}
        (stage/'_manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        if sortie.exists(): raise FileExistsError(sortie)
        stage.rename(sortie)
    print(json.dumps({k:v for k,v in manifest.items() if k!='fichiers'},indent=2,ensure_ascii=False)); print('Résultats',sortie)

def main():
    a=argparse.ArgumentParser(description=__doc__); a.add_argument('--gtfs',type=Path,default=DEFAULT_GTFS); a.add_argument('--calendar',type=Path,default=DEFAULT_CAL); a.add_argument('--start',type=date.fromisoformat,required=True); a.add_argument('--end',type=date.fromisoformat,required=True); a.add_argument('--output',type=Path,required=True); a.add_argument('--seed',type=int,default=42); a.add_argument('--events-dir',type=Path,default=RACINE/'data/hub_export'); a.add_argument('--without-events',action='store_true'); args=a.parse_args()
    executer(args.gtfs,args.calendar,args.output,args.start,args.end,args.seed,None if args.without_events else args.events_dir)

if __name__=='__main__': main()
