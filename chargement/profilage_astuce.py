"""Profilage hors ligne d'une extraction du GTFS Astuce, sans modifier les CSV."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import date
from pathlib import Path

import pandas as pd

from chargement.profilage import BBOX
from collecte.astuce_gtfs_collector import DATA, MODES


CLES = {
    "agency": ["agency_id"],
    "routes": ["route_id"],
    "trips": ["trip_id"],
    "stops": ["stop_id"],
    "stop_times": ["trip_id", "stop_sequence"],
    "shapes": ["shape_id", "shape_pt_sequence"],
    "transfers": ["from_stop_id", "to_stop_id"],
    "calendar_dates": ["service_id", "date"],
    "calendar": ["service_id"],
    "feed_info": [],
}
JOURS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def profil_table(df: pd.DataFrame, cle: list[str]) -> dict:
    colonnes = {}
    incompletes = pd.Series(False, index=df.index)
    for nom, valeurs in df.items():
        vides = valeurs.str.strip().eq("")
        if nom in cle:
            incompletes |= vides
        colonnes[nom] = {"vides": int(vides.sum()), "distincts_non_vides": valeurs[~vides].nunique()}
    return {
        "lignes": len(df),
        "doublons_exacts": int(df.duplicated().sum()),
        "cle": cle,
        "cles_incompletes": int(incompletes.sum()),
        "doublons_cle": int(df.duplicated(cle).sum()) if cle else None,
        "colonnes": colonnes,
    }


def coordonnees(lat: pd.Series, lon: pd.Series) -> dict:
    lat = pd.to_numeric(lat, errors="coerce")
    lon = pd.to_numeric(lon, errors="coerce")
    valides = lat.between(-90, 90) & lon.between(-180, 180)
    dans_zone = lat.between(*BBOX["lat"]) & lon.between(*BBOX["lon"])
    return {
        "absentes_ou_invalides": int((~valides).sum()),
        "hors_emprise_projet": int((valides & ~dans_zone).sum()),
    }


def references(tables: dict[str, pd.DataFrame]) -> dict:
    lignes, trajets = tables["routes"], tables["trips"]
    horaires, arrets, transferts = tables["stop_times"], tables["stops"], tables["transfers"]
    services = set(tables["calendar_dates"].service_id)
    if "calendar" in tables:
        services.update(tables["calendar"].service_id)
    parents = arrets.loc[arrets.location_type == "1", "stop_id"]
    points = arrets.loc[arrets.location_type.isin(["", "0"]), "stop_id"]
    controles = {
        "routes.agency_id": (lignes.agency_id, tables["agency"].agency_id),
        "trips.route_id": (trajets.route_id, lignes.route_id),
        "trips.service_id": (trajets.service_id, services),
        "trips.shape_id": (trajets.shape_id[trajets.shape_id != ""], tables["shapes"].shape_id),
        "stop_times.trip_id": (horaires.trip_id, trajets.trip_id),
        "stop_times.stop_id": (horaires.stop_id, points),
        "stops.parent_station": (arrets.parent_station[arrets.parent_station != ""], parents),
        "transfers.from_stop_id": (transferts.from_stop_id, arrets.stop_id),
        "transfers.to_stop_id": (transferts.to_stop_id, arrets.stop_id),
    }
    return {nom: int((~colonne.isin(cibles)).sum()) for nom, (colonne, cibles) in controles.items()}


def profil_horaires(horaires: pd.DataFrame, trajets: pd.Series) -> dict:
    def durees(heures):
        # Un horaire GTFS est relatif au jour de service et peut dépasser 24 h.
        valides = heures.str.fullmatch(r"[0-9]{1,2}:[0-5][0-9]:[0-5][0-9]")
        return pd.to_timedelta(heures.where(valides), errors="coerce")

    rang = pd.to_numeric(horaires.stop_sequence, errors="coerce")
    h = horaires.assign(rang=rang).sort_values(["trip_id", "rang"])
    arrivee = durees(h.arrival_time)
    depart = durees(h.departure_time)
    precedent = depart.groupby(h.trip_id).shift()
    nuit = arrivee >= pd.Timedelta(days=1)
    retours = h.duplicated(["trip_id", "stop_id"])
    passages = h.trip_id.value_counts().reindex(trajets.unique(), fill_value=0)
    return {
        "rangs_invalides": int((~h.stop_sequence.str.fullmatch(r"[0-9]+")).sum()),
        "arrivees_manquantes_ou_invalides": int(arrivee.isna().sum()),
        "departs_manquants_ou_invalides": int(depart.isna().sum()),
        "depart_avant_arrivee": int((depart < arrivee).sum()),
        "arrivee_avant_depart_precedent": int((arrivee < precedent).sum()),
        "meme_heure_que_depart_precedent": int((arrivee == precedent).sum()),
        "arrivees_a_partir_de_24h": int(nuit.sum()),
        "courses_a_partir_de_24h": h.loc[nuit, "trip_id"].nunique(),
        "derniere_arrivee_gtfs": h.at[arrivee.idxmax(), "arrival_time"] if arrivee.notna().any() else None,
        "courses_repassant_par_un_arret": h.loc[retours, "trip_id"].nunique(),
        "courses_avec_moins_de_deux_passages": int((passages < 2).sum()),
    }


def date_gtfs(valeur: str) -> date:
    if len(valeur) != 8 or not valeur.isdigit():
        raise ValueError(f"Date GTFS invalide : {valeur!r}")
    return date.fromisoformat(valeur)


def jours_service(exceptions: pd.DataFrame, calendrier: pd.DataFrame | None = None) -> tuple[dict, int]:
    """Un ensemble de dates par service, sans multiplier les lignes de stop_times."""
    actifs = defaultdict(set)
    invalides = 0
    if calendrier is not None:
        for ligne in calendrier.itertuples():
            try:
                debut = date_gtfs(ligne.start_date)
                fin = date_gtfs(ligne.end_date)
            except ValueError:
                invalides += 1
                continue
            if debut > fin or any(getattr(ligne, j) not in ("0", "1") for j in JOURS):
                invalides += 1
                continue
            for jour in pd.date_range(debut, fin):
                if getattr(ligne, JOURS[jour.weekday()]) == "1":
                    actifs[ligne.service_id].add(jour.date())

    for ligne in exceptions.itertuples():
        try:
            jour = date_gtfs(ligne.date)
        except ValueError:
            invalides += 1
            continue
        if ligne.exception_type == "1":
            actifs[ligne.service_id].add(jour)
        elif ligne.exception_type == "2":
            actifs[ligne.service_id].discard(jour)
        else:
            invalides += 1
    return dict(actifs), invalides


def profil_lignes(tables: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, dict]:
    jours, invalides = jours_service(tables["calendar_dates"], tables.get("calendar"))
    lignes, trajets, horaires = (tables[k] for k in ("routes", "trips", "stop_times"))
    courses = trajets.drop_duplicates("trip_id").set_index("trip_id")
    par_ligne = courses.groupby(["route_id", "service_id"]).size()
    passages = horaires.groupby(horaires.trip_id.map(courses.route_id)).stop_id.agg(["size", "nunique"])
    dates_mode = defaultdict(set)
    resultats = []
    for ligne in lignes.drop_duplicates("route_id").itertuples():
        ident = ligne.route_id
        mode = MODES.get(ligne.route_type, "autre")
        services = par_ligne.loc[ident].to_dict() if ident in par_ligne.index else {}
        dates = set()
        planifiees = 0
        for service, nb in services.items():
            calendrier = jours.get(service, set())
            dates.update(calendrier)
            planifiees += nb * len(calendrier)
        dates_mode[mode].update(dates)
        resultats.append({
            "route_id": ident, "ligne": ligne.route_short_name, "mode": mode,
            "exploitant": ligne.agency_id, "libelle": ligne.route_long_name,
            "courses_types": sum(services.values()),
            "horaires": int(passages.at[ident, "size"]) if ident in passages.index else 0,
            "points_arret": int(passages.at[ident, "nunique"]) if ident in passages.index else 0,
            "premier_jour": min(dates).isoformat() if dates else None,
            "dernier_jour": max(dates).isoformat() if dates else None,
            "jours_service": len(dates), "courses_planifiees": planifiees,
        })
    profil = pd.DataFrame(resultats)
    tous = set().union(*dates_mode.values())
    periode = pd.date_range(min(tous), max(tous)) if tous else []
    bilan = {
        "lignes_calendrier_invalides": invalides,
        "jours_service": len(tous),
        "jours_sans_service_dans_la_periode": [j.date().isoformat() for j in periode if j.date() not in tous],
        "lignes_sans_service": profil.loc[profil.jours_service == 0, "route_id"].tolist(),
        "par_mode": {},
    }
    for mode, groupe in profil.groupby("mode"):
        dates = dates_mode[mode]
        bilan["par_mode"][mode] = {
            "lignes": len(groupe),
            "premier_jour": min(dates).isoformat() if dates else None,
            "dernier_jour": max(dates).isoformat() if dates else None,
            "jours_service": len(dates),
            "courses_types": int(groupe.courses_types.sum()),
            "horaires": int(groupe.horaires.sum()),
            "courses_planifiees": int(groupe.courses_planifiees.sum()),
        }
    return profil, bilan


def profiler(dossier: Path, sortie: Path) -> dict:
    tables = {}
    for nom in CLES:
        fichier = dossier / f"{nom}.csv"
        if nom == "calendar" and not fichier.exists():
            continue
        tables[nom] = pd.read_csv(fichier, dtype=str, na_filter=False, encoding="utf-8-sig")
    lignes, bilan = profil_lignes(tables)
    arrets, traces = tables["stops"], tables["shapes"]
    quais = arrets[arrets.location_type.isin(["0", ""])]
    stations = arrets[arrets.location_type == "1"]
    noms = lignes.groupby("ligne").route_id.agg(list)
    rapport = {
        "extraction": dossier.name,
        "version_gtfs": tables["feed_info"].iloc[0].get("feed_version"),
        "fichiers": {nom: profil_table(df, CLES[nom]) for nom, df in tables.items()},
        "references_invalides": references(tables),
        "horaires": profil_horaires(tables["stop_times"], tables["trips"].trip_id),
        "calendrier": bilan,
        "noms_lignes_partages": noms[noms.map(len) > 1].to_dict(),
        "geographie": {
            "points_arret": len(quais),
            "stations_parentes": len(stations),
            "noms_de_stations_partages": int((stations.stop_name.value_counts() > 1).sum()),
            "coordonnees_partagees_par_plusieurs_quais": int(
                (quais.groupby(["stop_lat", "stop_lon"]).size() > 1).sum()
            ),
            "arrets": coordonnees(arrets.stop_lat, arrets.stop_lon),
            "traces": coordonnees(traces.shape_pt_lat, traces.shape_pt_lon),
        },
    }
    sortie.mkdir(parents=True, exist_ok=True)
    lignes.to_csv(sortie / "profil_lignes.csv", index=False, encoding="utf-8-sig")
    (sortie / "rapport_profilage.json").write_text(
        json.dumps(rapport, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return rapport


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Dossier contenant les CSV du collecteur Astuce")
    dossier = parser.parse_args().input
    if dossier is None:
        rapports = (DATA / "bus_metro").glob("*/rapport_extraction.json")
        dernier = max(rapports, key=lambda p: p.stat().st_mtime_ns, default=None)
        if dernier is None:
            parser.error("Aucune extraction trouvée. Exécuter python -m collecte.astuce_gtfs_collector.")
        dossier = dernier.parent
    sortie = DATA / "profilage" / dossier.resolve().name
    rapport = profiler(dossier, sortie)
    print(f"Source : {dossier}")
    print(json.dumps(rapport["calendrier"], indent=2, ensure_ascii=False))
    print(f"Profil par ligne et rapport détaillé : {sortie}")


if __name__ == "__main__":
    main()
