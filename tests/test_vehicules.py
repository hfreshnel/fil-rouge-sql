from datetime import date
import pytest
from simulation.vehicules import charger_referentiel, candidats, affecter_vehicule

JOUR = date(2026,12,15)

def test_referentiel():
    ref = charger_referentiel()
    assert len(ref) == 16
    assert ref['CITADIS'].capacite_vehicule == 280
    assert ref['NAVETTE'].nature_capacite == 'hypothese_poc'

@pytest.mark.parametrize('route,mode,categories', [
    ('TCAR:90','METRO',{'METRO'}), ('TCAR:91','BUS',{'ARTICULE'}),
    ('TCAR:95','BUS',{'ARTICULE','STANDARD'}), ('TCAR:45','BUS',{'MINIBUS'}),
    ('TAE:101','BUS',{'AUTOCAR'}), ('TNI:26','BUS',{'INTERURBAIN'}),
    ('TCAR:01','BUS',{'STANDARD','ARTICULE'}),
])
def test_categories(route, mode, categories):
    choix = candidats(route,JOUR)
    assert all(v.mode_transport == mode and v.categorie in categories for v in choix)
    assert {v.categorie for v in choix} == categories

def test_reproductibilite():
    a = affecter_vehicule('TCAR:01','trip-42',JOUR)
    assert all(affecter_vehicule('TCAR:01','trip-42',JOUR) == a for _ in range(20))

def test_ebusco_absent_2024():
    for route in ['TCAR:01','TCAR:91','TAE:A']:
        assert all(not v.modele_id.startswith('EBUSCO') for v in candidats(route,date(2024,1,1)))

def test_t5_avant_ouverture():
    with pytest.raises(ValueError):
        candidats('TCAR:95',date(2025,11,28))

def test_exploitant_inconnu():
    with pytest.raises(ValueError):
        candidats('INCONNU:1',JOUR)
