"""Contrôles du référentiel Astuce. Un rejet bloque le lot pour préserver ses liens."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import pandas as pd

from chargement.profilage import BBOX
from chargement.profilage_astuce import CLES, JOURS
from collecte.astuce_gtfs_collector import MODES


# Contrat des CSV produits par le collecteur Astuce, en complément des clés.
COLONNES = {
    "agency": ["agency_name", "agency_timezone"],
    "routes": ["agency_id", "route_type", "route_short_name", "route_long_name"],
    "trips": ["route_id", "service_id", "direction_id", "shape_id"],
    "stops": ["stop_name", "stop_lat", "stop_lon", "location_type", "parent_station"],
    "stop_times": ["stop_id", "arrival_time", "departure_time", "pickup_type", "drop_off_type"],
    "shapes": ["shape_pt_lat", "shape_pt_lon"],
    "transfers": ["transfer_type", "min_transfer_time"],
    "calendar_dates": ["exception_type"],
    "calendar": ["start_date", "end_date", *JOURS],
    "feed_info": ["feed_version", "feed_start_date", "feed_end_date"],
}


class ControleGTFS:
    """Conserve les index CSV d'origine, même après le tri des horaires."""

    def __init__(self):
        self.erreurs = {}
        self.avertissements = {}

    def rejeter(self, table, masque, motif):
        index = masque.index[masque.fillna(False)]
        if len(index):
            self.erreurs[table, motif] = index

    def signaler(self, motif, nombre):
        if nombre:
            self.avertissements[motif] = int(nombre)

    def verifier(self):
        if self.erreurs:
            raise ValueError("Contrôles GTFS en échec. Consulter la quarantaine.")

    def ecrire_rejets(self, sources, chemin: Path) -> dict:
        """Une entrée par enregistrement source, avec tous ses motifs."""
        bilan = {}
        with chemin.open("w", encoding="utf-8") as fichier:
            for table, source in sources.items():
                motifs = {}
                for (nom, motif), index in self.erreurs.items():
                    if nom == table:
                        for i in index:
                            motifs.setdefault(i, []).append(motif)
                if motifs:
                    rejet = source.loc[sorted(motifs)].copy()
                    rejet.insert(0, "table_source", table)
                    rejet.insert(1, "numero_enregistrement", rejet.index + 1)
                    rejet.insert(2, "motifs", [motifs[i] for i in rejet.index])
                    fichier.write(rejet.to_json(orient="records", lines=True, force_ascii=False))
                    bilan[table] = {
                        "lignes": len(rejet),
                        "par_motif": dict(Counter(m for liste in motifs.values() for m in liste)),
                    }
        return bilan


def verifier_structure(nom, df):
    manquantes = set(CLES[nom] + COLONNES[nom]) - set(df.columns)
    if manquantes:
        raise ValueError(f"{nom}.csv : colonnes absentes {sorted(manquantes)}")
    if df.empty and nom not in ("calendar_dates", "transfers"):
        raise ValueError(f"{nom}.csv est vide")
    if nom == "feed_info" and len(df) != 1:
        raise ValueError("Une seule ligne de métadonnées GTFS est attendue.")


def verifier_tables(tables, controle: ControleGTFS):
    rejeter = controle.rejeter
    for nom, df in tables.items():
        cle = CLES[nom]
        if cle:
            rejeter(nom, df[cle].isna().any(axis=1), "cle_incomplete")
            rejeter(nom, df.duplicated(cle, keep=False), "cle_dupliquee")

    agences, lignes, trajets = (tables[n] for n in ("agency", "routes", "trips"))
    arrets, traces, transferts = (tables[n] for n in ("stops", "shapes", "transfers"))
    horaires = tables["stop_times"]
    rejeter("agency", agences.agency_timezone.fillna("") != "Europe/Paris", "fuseau_inattendu")
    rejeter("agency", agences.agency_name.isna(), "nom_absent")
    rejeter("routes", ~lignes.route_type.isin(MODES), "mode_invalide")
    rejeter("routes", lignes.route_short_name.isna() & lignes.route_long_name.isna(), "nom_absent")
    rejeter("stops", arrets.stop_name.isna(), "nom_absent")
    rejeter("stops", ~arrets.location_type.isin([0, 1]), "type_arret_invalide")
    rejeter("stops", arrets.location_type.eq(1) & arrets.parent_station.notna(), "station_avec_parent")
    rejeter("trips", ~trajets.direction_id.isin([0, 1]), "direction_invalide")
    for col in ("pickup_type", "drop_off_type"):
        rejeter("stop_times", ~horaires[col].isin([0, 1, 2, 3]), f"{col}_invalide")
    rejeter("transfers", ~transferts.transfer_type.isin([0, 1, 2, 3]), "type_correspondance_invalide")
    rejeter("transfers", transferts.transfer_type.eq(2) & transferts.min_transfer_time.isna(),
            "duree_minimale_requise")

    for nom, lat, lon in (("stops", arrets.stop_lat, arrets.stop_lon),
                          ("shapes", traces.shape_pt_lat, traces.shape_pt_lon)):
        valides = (lat.between(-90, 90) & lon.between(-180, 180)).fillna(False)
        rejeter(nom, ~valides, "coordonnees_invalides")
        zone = lat.between(*BBOX["lat"]) & lon.between(*BBOX["lon"])
        controle.signaler(f"{nom}_hors_emprise", (valides & ~zone).sum())

    points = arrets.loc[arrets.location_type == 0, "stop_id"]
    stations = arrets.loc[arrets.location_type == 1, "stop_id"]
    services = set(tables["calendar_dates"].service_id)
    if "calendar" in tables:
        services.update(tables["calendar"].service_id)
    for nom, col, cibles in (
        ("routes", "agency_id", agences.agency_id),
        ("trips", "route_id", lignes.route_id),
        ("trips", "service_id", services),
        ("trips", "shape_id", traces.shape_id),
        ("stops", "parent_station", stations),
        ("stop_times", "trip_id", trajets.trip_id),
        ("stop_times", "stop_id", points),
        ("transfers", "from_stop_id", arrets.stop_id),
        ("transfers", "to_stop_id", arrets.stop_id),
    ):
        valeurs = tables[nom][col]
        invalides = ~valeurs.isin(cibles)
        if col in ("parent_station", "shape_id"):
            invalides &= valeurs.notna()
        rejeter(nom, invalides, f"{col}_inconnu")

    rejeter("routes", ~lignes.route_id.isin(trajets.route_id), "ligne_sans_course")
    passages = horaires.trip_id.value_counts()
    rejeter("trips", ~trajets.trip_id.isin(passages[passages >= 2].index), "moins_de_deux_passages")
    tailles = traces.shape_id.value_counts()
    rejeter("shapes", traces.shape_id.isin(tailles[tailles < 2].index), "trace_incomplet")
    if "shape_dist_traveled" in traces:
        delta = traces.groupby("shape_id").shape_dist_traveled.diff()
        rejeter("shapes", delta < 0, "distance_decroissante")
        controle.signaler("distances_successives_identiques", (delta == 0).sum())

    precedent = horaires.groupby("trip_id").departure_seconds.shift()
    rejeter("stop_times", horaires.departure_seconds < horaires.arrival_seconds, "depart_avant_arrivee")
    rejeter("stop_times", horaires.arrival_seconds < precedent, "chronologie_inversee")
    controle.signaler("durees_inter_arrets_nulles", (horaires.arrival_seconds == precedent).sum())
    controle.signaler("noms_lignes_partages", (lignes.route_short_name.value_counts() > 1).sum())
    controle.signaler("durees_correspondance_absentes", transferts.min_transfer_time.isna().sum())
    controle.verifier()
