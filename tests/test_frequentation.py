from datetime import date
import numpy as np
import pandas as pd
import pytest
from simulation.frequentation import COLONNES, preparer, generer_jour, index_evenements, origine

@pytest.fixture
def lot():
    trips = pd.DataFrame({'trip_id':['A','B','C'],'route_id':['TCAR:90','TCAR:91','TCAR:95'],'service_id':['X']*3})
    routes = pd.DataFrame({'route_id':['TCAR:90','TCAR:91','TCAR:95'],'mode':['metro','bus','bus']})
    stops = pd.DataFrame({'stop_id':['S1','S2'],'stop_lat':[49.44,49.441],'stop_lon':[1.09,1.091]})
    calls = pd.DataFrame([(t,s,k,h,sec,p,d) for t in trips.trip_id for s,k,h,sec,p,d in [('S1',1,'08:00:00',28800,0,1),('S2',3,'08:05:00',29100,1,0),('S1',5,'25:05:00',90300,0,0)]],columns=['trip_id','stop_id','stop_sequence','departure_time','departure_seconds','pickup_type','drop_off_type'])
    return preparer(trips,routes,calls,stops)

def sim(lot,jour=date(2024,1,8),seed=42,attendus=None):
    p,s=lot
    return generer_jour(p,jour,{'X'},{'TCAR:95':'2025-11-29'},attendus if attendus is not None else {'TCAR:90':1,'TCAR:91':1},(False,False),{},len(s),seed)

def test_schema_et_passages(lot):
    d=sim(lot)
    assert list(d)==COLONNES and len(d)==6 and d.passage_id.is_unique
    assert d.groupby('trip_id').size().eq(3).all()
    assert d.query('stop_id == "S1"').shape[0]==4

def test_capacites(lot):
    d=sim(lot)
    assert d.nb_montees.between(0,d.capacite_vehicule).all()
    assert d.groupby('trip_id').capacite_vehicule.nunique().eq(1).all()
    assert d.query('mode_transport == "METRO"').capacite_vehicule.eq(280).all()

def test_montee_interdite_et_terminus(lot):
    d=sim(lot)
    assert d.loc[d.stop_sequence.isin([3,5]),'nb_montees'].eq(0).all()

def test_reproductibilite(lot):
    pd.testing.assert_frame_equal(sim(lot),sim(lot))

def test_apres_minuit(lot):
    d=sim(lot)
    assert d.heure.eq('25:05:00').sum()==2
    assert d.date.eq(date(2024,1,8)).all()

def test_t5(lot):
    assert 'TCAR:95' not in sim(lot).route_id.values
    assert 'TCAR:95' in sim(lot,date(2025,11,29),attendus={'TCAR:90':1,'TCAR:91':1,'TCAR:95':1}).route_id.values

def test_calendrier_divergent(lot):
    with pytest.raises(ValueError,match='divergentes'): sim(lot,attendus={'TCAR:90':1})

def test_jour_sans_service(lot):
    p,s=lot
    assert generer_jour(p,date(2024,5,1),set(),{},{},(True,False),{},len(s)).empty

def test_ids_distincts_entre_jours(lot):
    assert set(sim(lot).passage_id).isdisjoint(sim(lot,date(2024,1,9)).passage_id)

def test_evenements_annules(lot):
    _,stops=lot
    ev=pd.DataFrame({'event_uid':['x'],'status':['annule'],'lat':[49.44],'lon':[1.09]})
    occ=pd.DataFrame({'event_uid':['x'],'begin_ts':['2024-01-08T16:00:00Z'],'end_ts':['2024-01-08T17:00:00Z']})
    assert not index_evenements(ev,occ,stops,42)

def test_origine_gtfs_dst():
    assert origine(date(2024,4,1))-origine(date(2024,3,31))==86400
    assert origine(date(2024,3,31))-origine(date(2024,3,30))==82800

def test_evenements_proximite(lot):
    _,stops=lot
    ev=pd.DataFrame({'event_uid':['x'],'status':['confirme'],'lat':[49.44],'lon':[1.09]})
    occ=pd.DataFrame({'event_uid':['x'],'begin_ts':['2024-01-08T16:00:00Z'],'end_ts':['2024-01-08T17:00:00Z']})
    effets=[index_evenements(ev,occ,stops,i) for i in range(10)]
    assert any(e for e in effets) and any(not e for e in effets)
    for e in effets:
        for h, weights in e.items():
            assert all(0<=v<=3 for v in weights.values())
