"""Nettoyage hors ligne du GTFS Astuce. Lancer python -m transform.clean_gtfs."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from chargement.profilage_astuce import CLES, JOURS, jours_service
from collecte.astuce_gtfs_collector import DATA, MODES, URL
from etl.quality_gtfs import ControleGTFS, verifier_structure, verifier_tables


LIBELLES = {
    "agency": ["agency_name"],
    "routes": ["route_short_name", "route_long_name", "route_desc"],
    "stops": ["stop_name", "stop_desc"],
    "trips": ["trip_headsign", "trip_short_name"],
    "stop_times": ["stop_headsign"],
}
ENTIERS = {
    "stops": ["location_type", "wheelchair_boarding"],
    "trips": ["direction_id", "wheelchair_accessible", "bikes_allowed"],
    "stop_times": ["stop_sequence", "pickup_type", "drop_off_type", "timepoint"],
    "shapes": ["shape_pt_sequence"],
    "transfers": ["transfer_type", "min_transfer_time"],
}
DECIMAUX = {
    "stops": ["stop_lat", "stop_lon"],
    "shapes": ["shape_pt_lat", "shape_pt_lon", "shape_dist_traveled"],
    "stop_times": ["shape_dist_traveled"],
}
REFERENTIELS = {"agencies", "routes", "stops", "shapes", "transfers", "feed_info"}


def empreinte(chemin: Path) -> str:
    with chemin.open("rb") as fichier:
        return hashlib.file_digest(fichier, "sha256").hexdigest()


def lire_extraction(dossier: Path) -> tuple[dict, dict]:
    meta = json.loads((dossier / "rapport_extraction.json").read_text(encoding="utf-8"))
    archive = meta.get("archive")
    if not archive or Path(archive).name != archive or not meta.get("version_gtfs"):
        raise ValueError("Provenance ou version GTFS absente du rapport d'extraction.")
    if empreinte(dossier.parent.parent / "raw" / archive) != meta.get("sha256"):
        raise ValueError("L'empreinte du ZIP diffère de celle du rapport d'extraction.")
    sources = {}
    hashes = {}
    for nom in CLES:
        fichier = dossier / f"{nom}.csv"
        if nom == "calendar" and nom not in meta["volumes"]:
            continue
        df = pd.read_csv(fichier, dtype="string", na_filter=False, encoding="utf-8-sig")
        verifier_structure(nom, df)
        if len(df) != meta["volumes"][nom]["extrait"]:
            raise ValueError(f"{nom}.csv : volume différent du rapport d'extraction.")
        sources[nom] = df
        hashes[nom] = empreinte(fichier)
    if sources["feed_info"].feed_version.iloc[0] != meta["version_gtfs"]:
        raise ValueError("Version GTFS incohérente entre feed_info et le rapport d'extraction.")
    return sources, {"archive": archive, "sha256": meta["sha256"],
                     "version_gtfs": meta["version_gtfs"], "csv_sha256": hashes}


def secondes_gtfs(heures: pd.Series) -> pd.Series:
    """Durée depuis l'origine du jour de service, sans réduction modulo 24 h."""
    valides = heures.str.fullmatch(r"[0-9]{1,2}:[0-5][0-9]:[0-5][0-9]")
    durees = pd.to_timedelta(heures.where(valides), errors="coerce")
    return durees.dt.total_seconds().astype("Int32")


def origine_utc(dates: pd.Series) -> pd.Series:
    """Convention GTFS, midi local moins douze heures écoulées, y compris au changement d'heure."""
    midi = pd.to_datetime(dates) + pd.Timedelta(hours=12)
    return midi.dt.tz_localize("Europe/Paris").dt.tz_convert("UTC") - pd.Timedelta(hours=12)


def famille_ligne(mode: str, exploitant: str, nom: str) -> str:
    if mode == "metro":
        return "metro"
    if nom in {"T1", "T2", "T3", "T4", "T5"}:
        return "teor"
    if nom in {f"F{i}" for i in range(1, 10)}:
        return "fast"
    # Liste publiée par Astuce pour TAE. Le numéro 311 existe aussi chez TCAR.
    if exploitant == "TAE" and nom in {"100", "101", "102", "103", "104", "106", "107", "311"}:
        return "scolaire"
    if nom.startswith("Filo'r "):
        return "filor"
    if nom in {"Noctambus", "Astuce Pro"}:
        return nom.lower().replace(" ", "_")
    return "bus_autre"


def normaliser(nom: str, source: pd.DataFrame, controle: ControleGTFS) -> pd.DataFrame:
    df = source.copy()
    for col in df:
        df[col] = df[col].mask(df[col].str.strip().eq(""))
    for col in LIBELLES.get(nom, ()):
        if col in df:
            df[f"{col}_raw"] = source[col]
            texte = df[col].str.replace("\u00a0", " ", regex=False)
            df[col] = texte.str.replace(r"\s+", " ", regex=True).str.strip()
            controle.signaler(f"libelles_normalises_{nom}_{col}", df[col].ne(source[col]).sum())

    for col in ENTIERS.get(nom, ()):
        if col not in df:
            continue
        valeur = pd.to_numeric(df[col], errors="coerce")
        valide = df[col].str.fullmatch(r"[0-9]+") & valeur.between(0, 2**31 - 1)
        controle.rejeter(nom, df[col].notna() & ~valide.fillna(False), f"{col}_invalide")
        df[col] = valeur.where(valide).astype("Int32")
    for col in DECIMAUX.get(nom, ()):
        if col not in df:
            continue
        valeur = pd.to_numeric(df[col], errors="coerce").astype("Float64")
        if col == "shape_dist_traveled":
            valide = valeur.ge(0) & valeur.lt(float("inf"))
            controle.rejeter(nom, df[col].notna() & ~valide.fillna(False), "distance_invalide")
        df[col] = valeur

    if nom == "stops":
        df["location_type"] = df.location_type.fillna(0)
        df["station_id"] = df.parent_station.fillna(df.stop_id)
    elif nom == "routes":
        df["mode"] = df.route_type.map(MODES).astype("string")
        df["route_family"] = [
            famille_ligne(mode, agence, libelle)
            for mode, agence, libelle in zip(
                df["mode"].fillna(""), df.agency_id.fillna(""), df.route_short_name.fillna("")
            )
        ]
    elif nom == "shapes":
        df = df.sort_values(["shape_id", "shape_pt_sequence"])
    elif nom == "stop_times":
        for col in ("pickup_type", "drop_off_type"):
            df[col] = df[col].fillna(0)
        for prefixe in ("arrival", "departure"):
            secondes = secondes_gtfs(df[f"{prefixe}_time"])
            controle.rejeter(nom, secondes.isna(), f"{prefixe}_time_invalide")
            df[f"{prefixe}_seconds"] = secondes
            df[f"{prefixe}_day_offset"] = (secondes // 86400).astype("Int8")
            df[f"{prefixe}_clock"] = pd.to_datetime(secondes % 86400, unit="s").dt.time
        df = df.sort_values(["trip_id", "stop_sequence"])
    return df


def calendrier_service(tables, controle: ControleGTFS) -> pd.DataFrame:
    exceptions = tables["calendar_dates"]
    calendrier = tables.get("calendar")
    for nom, colonnes in (("calendar_dates", ["date"]), ("calendar", ["start_date", "end_date"]),
                          ("feed_info", ["feed_start_date", "feed_end_date"])):
        if nom not in tables:
            continue
        for col in colonnes:
            texte = tables[nom][col]
            dates = pd.to_datetime(texte, format="%Y%m%d", errors="coerce")
            controle.rejeter(nom, dates.isna() | ~texte.str.fullmatch(r"[0-9]{8}"), f"{col}_invalide")
            if nom == "feed_info":
                tables[nom][col] = dates.dt.date
    info = tables["feed_info"]
    controle.rejeter("feed_info", info.feed_start_date > info.feed_end_date, "periode_inversee")
    controle.rejeter("calendar_dates", ~exceptions.exception_type.isin(["1", "2"]), "exception_invalide")
    if calendrier is not None:
        controle.rejeter("calendar", calendrier.start_date > calendrier.end_date, "periode_inversee")
        controle.rejeter("calendar", ~calendrier[list(JOURS)].isin(["0", "1"]).all(axis=1), "jour_invalide")
    controle.verifier()

    jours, invalides = jours_service(exceptions, calendrier)
    if invalides:
        raise ValueError("Calendrier GTFS invalide.")
    actifs = pd.DataFrame([(service, jour) for service, dates in jours.items() for jour in dates],
                          columns=["service_id", "service_date"])
    modifs = exceptions[["service_id", "date", "exception_type"]].copy()
    modifs["service_date"] = pd.to_datetime(modifs.pop("date"), format="%Y%m%d").dt.date
    dates = actifs.merge(modifs, how="outer", on=["service_id", "service_date"], validate="1:1")
    dates["exception_type"] = dates.exception_type.astype("Int8")
    dates["is_active"] = dates.exception_type.fillna(1).ne(2)
    dt = pd.to_datetime(dates.service_date)
    dates["day_of_week"] = (dt.dt.day_of_week + 1).astype("int8")
    dates["is_weekend"] = dates.day_of_week >= 6
    dates["month"] = dt.dt.month.astype("int8")
    dates["year"] = dt.dt.year.astype("int16")
    return dates.sort_values(["service_id", "service_date"])


def caracteristiques(tables, dates):
    """Agrège les horaires avant toute jointure avec les dates de service."""
    trajets = tables["trips"]
    arrets = tables["stops"]
    horaires = tables["stop_times"]
    liens = tables["transfers"]
    stats = horaires.groupby("trip_id").agg(
        stop_count=("stop_id", "size"), distinct_stops=("stop_id", "nunique"),
        first_departure_seconds=("departure_seconds", "first"),
        last_arrival_seconds=("arrival_seconds", "last"),
    )
    stats["duration_seconds"] = stats.last_arrival_seconds - stats.first_departure_seconds
    trajets = trajets.join(stats, on="trip_id", validate="1:1")
    tables["trips"] = trajets

    appels = horaires[["trip_id", "stop_id", "departure_seconds"]].join(
        trajets.set_index("trip_id")[["service_id", "route_id", "direction_id"]], on="trip_id"
    )
    station = arrets.set_index("stop_id").station_id
    lignes = appels.groupby(appels.stop_id.map(station)).route_id.nunique()
    correspondances = liens[liens.transfer_type != 3].from_stop_id.map(station).value_counts()
    arrets["station_route_count"] = arrets.station_id.map(lignes).fillna(0).astype("int32")
    arrets["station_outgoing_transfers"] = arrets.station_id.map(correspondances).fillna(0).astype("int32")

    appels["service_hour"] = (appels.departure_seconds // 3600).astype("int8")
    appels["pickup"] = horaires.pickup_type.eq(0)
    appels["drop_off"] = horaires.drop_off_type.eq(0)
    cles = ["service_id", "route_id", "direction_id", "stop_id", "service_hour"]
    profils = appels.groupby(cles, as_index=False).agg(
        scheduled_calls=("trip_id", "size"), scheduled_trips=("trip_id", "nunique"),
        regular_pickups=("pickup", "sum"), regular_drop_offs=("drop_off", "sum"),
        first_departure_seconds=("departure_seconds", "min"),
        last_departure_seconds=("departure_seconds", "max"),
    )
    profils["station_id"] = profils.stop_id.map(station)
    profils["day_offset"] = profils.service_hour // 24
    profils["clock_hour"] = profils.service_hour % 24

    # Plusieurs services peuvent desservir une même ligne le même jour.
    offre = trajets.groupby(["route_id", "service_id"], as_index=False).agg(
        scheduled_trips=("trip_id", "size"), first_departure_seconds=("first_departure_seconds", "min"),
        last_arrival_seconds=("last_arrival_seconds", "max"),
    )
    actifs = dates.loc[dates.is_active, ["service_id", "service_date"]]
    journalier = offre.merge(actifs, on="service_id").groupby(["route_id", "service_date"], as_index=False).agg(
        scheduled_trips=("scheduled_trips", "sum"), first_departure_seconds=("first_departure_seconds", "min"),
        last_arrival_seconds=("last_arrival_seconds", "max"),
    )
    journalier["amplitude_seconds"] = journalier.last_arrival_seconds - journalier.first_departure_seconds
    origine = origine_utc(journalier.service_date)
    for col in ("first_departure", "last_arrival"):
        journalier[f"{col}_utc"] = origine + pd.to_timedelta(journalier[f"{col}_seconds"], unit="s")
    return profils, journalier


def transformer(sources: dict, controle: ControleGTFS) -> dict:
    tables = {nom: normaliser(nom, df, controle) for nom, df in sources.items()}
    verifier_tables(tables, controle)
    dates = calendrier_service(tables, controle)
    actifs = dates.loc[dates.is_active, "service_id"]
    controle.rejeter("trips", ~tables["trips"].service_id.isin(actifs), "service_sans_date_active")
    controle.verifier()

    profils, journalier = caracteristiques(tables, dates)
    if profils.scheduled_calls.sum() != len(tables["stop_times"]):
        raise ValueError("Le profil horaire ne restitue pas tous les passages.")
    total = tables["trips"].service_id.map(actifs.value_counts()).sum()
    if journalier.scheduled_trips.sum() != total:
        raise ValueError("Le calendrier par ligne ne restitue pas toutes les courses.")

    tables.pop("calendar_dates")
    tables.pop("calendar", None)
    tables["agencies"] = tables.pop("agency")
    tables["routes"]["route_type"] = tables["routes"].route_type.astype("int8")
    tables["service_dates"] = dates
    tables["service_profiles"] = profils
    tables["line_calendar"] = journalier
    return tables


def exporter(tables, sortie: Path, rapport: dict):
    """Prépare et vérifie tous les Parquet avant de remplacer les résultats précédents."""
    sortie.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=sortie) as tmp:
        dossier = Path(tmp)
        rapport["fichiers"] = {}
        for nom, df in tables.items():
            nature = "official_reference" if nom in REFERENTIELS else "scheduled"
            table = pa.Table.from_pandas(df, preserve_index=False)
            table = table.append_column("data_nature", pa.repeat(nature, len(df)))
            table = table.append_column("gtfs_version", pa.repeat(rapport["version_gtfs"], len(df)))
            table = table.replace_schema_metadata({
                **(table.schema.metadata or {}),
                b"source_sha256": rapport["sha256"].encode("ascii"),
            })
            fichier = dossier / f"{nom}.parquet"
            pq.write_table(table, fichier, compression="zstd")
            if pq.read_metadata(fichier).num_rows != len(df):
                raise ValueError(f"{nom} : volume incorrect après export.")
            rapport["fichiers"][nom] = {"lignes": len(df), "data_nature": nature}
        bilan = dossier / "cleaning_report.json"
        bilan.write_text(json.dumps(rapport, indent=2, ensure_ascii=False), encoding="utf-8")
        for chemin in dossier.glob("*.parquet"):
            chemin.replace(sortie / chemin.name)
        bilan.replace(sortie / bilan.name)


def executer(dossier: Path, racine: Path = DATA) -> dict:
    lot = dossier.resolve().name
    quarantaine = racine / "quarantaine" / lot
    quarantaine.mkdir(parents=True, exist_ok=True)
    rapport = {
        "extraction": lot, "statut": "echec",
        "date_execution_utc": datetime.now(timezone.utc).isoformat(),
        "fuseau": "Europe/Paris", "simulation": False, "url_collecteur": URL,
    }
    controle = ControleGTFS()
    sources = {}
    try:
        sources, origine = lire_extraction(dossier)
        rapport.update(origine)
        rapport["entrees"] = {nom: len(df) for nom, df in sources.items()}
        tables = transformer(sources, controle)
        horaires = tables["stop_times"]
        journalier = tables["line_calendar"]
        rapport["indicateurs"] = {
            "lignes_par_mode": tables["routes"]["mode"].value_counts().to_dict(),
            "familles": tables["routes"].route_family.value_counts().to_dict(),
            "arrivees_apres_minuit": int((horaires.arrival_day_offset > 0).sum()),
            "courses_avec_retour": int((tables["trips"].distinct_stops < tables["trips"].stop_count).sum()),
            "jours_service": journalier.service_date.nunique(),
            "premier_jour": journalier.service_date.min().isoformat(),
            "dernier_jour": journalier.service_date.max().isoformat(),
            "courses_planifiees": int(journalier.scheduled_trips.sum()),
        }
        rapport["avertissements"] = controle.avertissements
        rapport["rejets"] = {}
        rapport["statut"] = "succes"
        exporter(tables, racine / "cleaned" / lot, rapport)
    except Exception as erreur:
        rapport.update(statut="echec", erreur=str(erreur), avertissements=controle.avertissements)
        raise
    finally:
        rapport["rejets"] = controle.ecrire_rejets(sources, quarantaine / "rejets.jsonl")
        (quarantaine / "controle.json").write_text(
            json.dumps(rapport, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    return rapport


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Dossier CSV produit par le collecteur Astuce")
    dossier = parser.parse_args().input
    if dossier is None:
        rapports = (DATA / "bus_metro").glob("*/rapport_extraction.json")
        dernier = max(rapports, key=lambda p: p.stat().st_mtime_ns, default=None)
        if dernier is None:
            parser.error("Aucune extraction Astuce trouvée.")
        dossier = dernier.parent
    try:
        rapport = executer(dossier)
    except (OSError, ValueError, KeyError) as erreur:
        print(f"Échec du nettoyage Astuce : {erreur}", file=sys.stderr)
        return 1
    print(json.dumps(rapport["indicateurs"], indent=2, ensure_ascii=False))
    print("Résultats :", DATA / "cleaned" / rapport["extraction"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
