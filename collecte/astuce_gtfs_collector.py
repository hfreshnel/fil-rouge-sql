"""Extrait les données GTFS des bus et du métro du réseau Astuce de Rouen.

    python -m collecte.astuce_gtfs_collector
    python -m collecte.astuce_gtfs_collector --file data/astuce/raw/astuce_gtfs_2026-12-15.zip
"""
from __future__ import annotations

import argparse
import hashlib
import json
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

URL = (
    "https://api.mrn.cityway.fr/dataflow/offre-tc/download"
    "?dataFormat=gtfs&dataProfil=ASTUCE&provider=ASTUCE"
)
DATA = Path(__file__).resolve().parents[1] / "data" / "astuce"
MODES = {"1": "metro", "3": "bus"}


def telecharger(dossier: Path) -> Path:
    """Conserve le ZIP source, y compris si plusieurs versions paraissent le même jour."""
    with urllib.request.urlopen(URL, timeout=60) as reponse:
        contenu = reponse.read()

    dossier.mkdir(parents=True, exist_ok=True)
    jour = datetime.now(timezone.utc).date().isoformat()
    chemin = dossier / f"astuce_gtfs_{jour}.zip"
    if chemin.exists() and chemin.read_bytes() != contenu:
        version = hashlib.sha256(contenu).hexdigest()[:12]
        chemin = dossier / f"astuce_gtfs_{jour}_{version}.zip"
    if not chemin.exists():
        with TemporaryDirectory(dir=dossier) as tmp:
            fichier = Path(tmp) / chemin.name
            fichier.write_bytes(contenu)
            with zipfile.ZipFile(fichier) as archive:
                erreur = archive.testzip()
                if erreur:
                    raise ValueError(f"Fichier GTFS corrompu : {erreur}")
            fichier.replace(chemin)
    return chemin


def lire_gtfs(chemin: Path) -> dict[str, pd.DataFrame]:
    tables = {}
    with zipfile.ZipFile(chemin) as archive:
        noms = ["agency", "routes", "trips", "stop_times", "stops", "calendar_dates",
                "shapes", "transfers", "feed_info"]
        if "calendar.txt" in archive.namelist():
            noms.append("calendar")
        for nom in noms:
            with archive.open(f"{nom}.txt") as fichier:
                # Préserver les identifiants, les champs vides et les horaires après 24 h.
                tables[nom] = pd.read_csv(fichier, dtype=str, na_filter=False, encoding="utf-8-sig")
    return tables


def verifier_liens(nom: str, references: pd.Series, cles: pd.Series) -> None:
    absentes = set(references) - set(cles)
    if absentes:
        raise ValueError(f"{nom} : {len(absentes)} références absentes, dont {min(absentes)!r}")


def filtrer_bus_metro(source: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    lignes = source["routes"]
    lignes = lignes[lignes.route_type.isin(MODES)]
    if set(lignes.route_type) != set(MODES):
        raise ValueError("Le fichier Astuce doit contenir les deux modes bus et métro.")

    trajets = source["trips"]
    trajets = trajets[trajets.route_id.isin(lignes.route_id)]
    horaires = source["stop_times"]
    horaires = horaires[horaires.trip_id.isin(trajets.trip_id)]
    verifier_liens("Lignes sans trajet", lignes.route_id, trajets.route_id)
    verifier_liens("Trajets sans horaire", trajets.trip_id, horaires.trip_id)

    # L'ordre des lignes du ZIP ne suit pas toujours l'ordre des arrêts d'une course.
    horaires = horaires.assign(_ordre=pd.to_numeric(horaires.stop_sequence))
    if horaires.duplicated(["trip_id", "_ordre"]).any():
        raise ValueError("Plusieurs horaires pour une même course et un même rang d'arrêt.")
    horaires = horaires.sort_values(["trip_id", "_ordre"]).drop(columns="_ordre")

    # Les horaires référencent les quais. Garder aussi les stations qui les regroupent.
    arrets = source["stops"]
    quais = arrets[arrets.stop_id.isin(horaires.stop_id)]
    parents = quais.parent_station[quais.parent_station != ""]
    arrets = arrets[arrets.stop_id.isin(quais.stop_id) | arrets.stop_id.isin(parents)]
    verifier_liens("Arrêts", horaires.stop_id, arrets.stop_id)
    verifier_liens("Stations parentes", parents, arrets.stop_id)

    correspondances = source["transfers"]
    resultat = {
        "agency": source["agency"][source["agency"].agency_id.isin(lignes.agency_id)],
        "routes": lignes,
        "trips": trajets,
        "stop_times": horaires,
        "stops": arrets,
        "shapes": source["shapes"][source["shapes"].shape_id.isin(trajets.shape_id)],
        "transfers": correspondances[
            correspondances.from_stop_id.isin(arrets.stop_id)
            & correspondances.to_stop_id.isin(arrets.stop_id)
        ],
        "feed_info": source["feed_info"],
    }
    calendriers = []
    for nom in ("calendar_dates", "calendar"):
        if nom in source:
            calendrier = source[nom]
            resultat[nom] = calendrier[calendrier.service_id.isin(trajets.service_id)]
            calendriers.append(resultat[nom].service_id)

    verifier_liens("Services", trajets.service_id, pd.concat(calendriers))
    verifier_liens("Exploitants", lignes.agency_id, resultat["agency"].agency_id)
    verifier_liens("Tracés", trajets.shape_id[trajets.shape_id != ""], resultat["shapes"].shape_id)
    return resultat


def extraire(chemin: Path, sortie: Path) -> dict:
    source = lire_gtfs(chemin)
    tables = filtrer_bus_metro(source)
    rapport = {
        "archive": chemin.name,
        "sha256": hashlib.sha256(chemin.read_bytes()).hexdigest(),
        "version_gtfs": tables["feed_info"].iloc[0].get("feed_version"),
        "lignes_par_mode": tables["routes"].route_type.map(MODES).value_counts().to_dict(),
        "points_arret": int(tables["stops"].location_type.isin(["", "0"]).sum()),
        "stations_parentes": int((tables["stops"].location_type == "1").sum()),
        "volumes": {
            nom: {"source": len(source[nom]), "extrait": len(table)}
            for nom, table in tables.items()
        },
    }
    sortie.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=sortie) as tmp:
        for nom, table in tables.items():
            table.to_csv(Path(tmp) / f"{nom}.csv", index=False, encoding="utf-8")
        bilan = Path(tmp) / "rapport_extraction.json"
        bilan.write_text(json.dumps(rapport, ensure_ascii=False, indent=2), encoding="utf-8")
        for nom in tables:
            (Path(tmp) / f"{nom}.csv").replace(sortie / f"{nom}.csv")
        bilan.replace(sortie / bilan.name)
    return rapport


def main() -> None:
    parser = argparse.ArgumentParser(description="Extraction GTFS bus et métro du réseau Astuce")
    parser.add_argument("--file", type=Path, help="Archive GTFS locale pour une extraction hors ligne")
    args = parser.parse_args()
    chemin = args.file or telecharger(DATA / "raw")
    sortie = DATA / "bus_metro" / chemin.stem
    rapport = extraire(chemin, sortie)
    print(f"Archive : {chemin}")
    print(f"Extraction : {sortie}")
    print(json.dumps(rapport, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
