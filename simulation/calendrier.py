"""Projection quotidienne du GTFS Astuce. Lancer python -m simulation.calendrier."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

import pandas as pd
from psycopg import sql
import pyarrow as pa

from chargement.load_gtfs import RACINE, dernier_lot, preparer
from collecte.astuce_gtfs_collector import DATA
from transform.clean_gtfs import origine_utc


VERSION = "calendrier-1"
DEBUT = date(2024, 1, 1)
OUVERTURE_T5 = date(2025, 11, 29)
NATURE = "simulated_schedule"

# Zone B, premier jour inclus et reprise exclue. Les ponts scolaires sont inclus.
# Sources et conventions dans docs/calendrier_astuce.md.
VACANCES = tuple((date.fromisoformat(a), date.fromisoformat(b)) for a, b in (
    ("2023-12-23", "2024-01-08"), ("2024-02-24", "2024-03-11"), ("2024-04-20", "2024-05-06"),
    ("2024-05-10", "2024-05-12"), ("2024-07-06", "2024-09-02"), ("2024-10-19", "2024-11-04"),
    ("2024-12-21", "2025-01-06"), ("2025-02-08", "2025-02-24"), ("2025-04-05", "2025-04-22"),
    ("2025-05-30", "2025-06-01"), ("2025-07-05", "2025-09-01"), ("2025-10-18", "2025-11-03"),
    ("2025-12-20", "2026-01-05"), ("2026-02-14", "2026-03-02"), ("2026-04-11", "2026-04-27"),
    ("2026-05-15", "2026-05-17"), ("2026-07-04", "2026-09-01"), ("2026-10-17", "2026-11-02"),
    ("2026-12-19", "2027-01-04"), ("2027-02-20", "2027-03-08"), ("2027-04-17", "2027-05-03"),
    ("2027-05-07", "2027-05-08"), ("2027-07-03", "2027-09-01"),
))
LUNDI_PAQUES = {2024: date(2024, 4, 1), 2025: date(2025, 4, 21),
                2026: date(2026, 4, 6), 2027: date(2027, 3, 29)}


def vacances(jour: date) -> bool:
    if not DEBUT <= jour < date(2027, 9, 1):
        raise ValueError(f"Calendrier scolaire zone B à actualiser pour {jour}.")
    return any(debut <= jour < reprise for debut, reprise in VACANCES)


def ferie(jour: date) -> bool:
    return ((jour.month, jour.day) in {(1, 1), (5, 1), (5, 8), (7, 14), (8, 15), (11, 1), (11, 11), (12, 25)}
            or (jour - LUNDI_PAQUES[jour.year]).days in (0, 38, 49))


def references(offre: pd.DataFrame) -> dict[date, tuple]:
    """Un jour source doit couvrir chaque couple exploitant-mode du lot."""
    groupes = offre.groupby(["agency_id", "mode"]).ngroups
    choix = {}
    for jour, lignes in offre.groupby("service_date"):
        if lignes.groupby(["agency_id", "mode"]).ngroups == groupes:
            choix[jour] = tuple(sorted(zip(lignes.route_id, lignes.scheduled_trips)))
    if not choix:
        raise ValueError("Aucune date commune à tous les exploitants et modes.")
    return choix


def choisir(jour: date, modeles: dict[date, tuple]) -> tuple[date | None, str]:
    """Conserve ensemble les services du même jour, y compris les services partagés."""
    if jour in modeles:
        return jour, "same_date"
    if (jour.month, jour.day) == (5, 1):
        return None, "may_day_no_service"
    if ferie(jour):
        candidats = [d for d in modeles if ferie(d) and (d.month, d.day) != (5, 1)]
        if candidats:
            return min(candidats, key=lambda d: ((d.month, d.day) != (jour.month, jour.day), d)), "holiday"
        candidats = [d for d in modeles if d.weekday() == 6]
        methode = "holiday_sunday"
    else:
        ordinaires = [d for d in modeles if not ferie(d) and vacances(d) == vacances(jour)]
        candidats = [d for d in ordinaires if d.weekday() == jour.weekday()]
        methode = "same_weekday"
        if not candidats and jour.weekday() < 5:
            candidats = [d for d in ordinaires if d.weekday() < 5]
            methode = "other_workday"
    if not candidats:
        raise ValueError(f"Aucun jour de référence compatible pour {jour}.")
    frequence = Counter(modeles[d] for d in candidats)
    return min(candidats, key=lambda d: (-frequence[modeles[d]], -len(modeles[d]),
                                         -sum(n for _, n in modeles[d]), d)), methode


def projeter(rapport: dict, tables: dict[str, pa.Table], debut: date, fin: date) -> tuple[dict, dict]:
    if debut > fin:
        raise ValueError("La fin précède le début du calendrier.")
    vacances(debut)
    vacances(fin)
    version = rapport["version_gtfs"]
    routes = tables["routes"].to_pandas()
    calendrier = tables["line_calendar"].to_pandas()
    offre = calendrier.merge(routes[["route_id", "mode", "agency_id"]], on="route_id", validate="m:1")
    modeles = references(offre)
    t5 = routes.loc[(routes.agency_id == "TCAR") & (routes.route_short_name == "T5"), "route_id"]
    ouvertures = {ident: OUVERTURE_T5.isoformat() for ident in t5}

    jours = []
    for i in range((fin - debut).days + 1):
        jour = debut + timedelta(days=i)
        source, methode = choisir(jour, modeles)
        jours.append({"service_date": jour, "source_service_date": source, "method": methode,
                      "is_holiday": ferie(jour), "is_school_break": vacances(jour)})
    grille = pd.DataFrame(jours)
    paires = grille.loc[grille.source_service_date.notna(), ["service_date", "source_service_date"]]
    dates = tables["service_dates"].to_pandas()
    actifs = dates.loc[dates.is_active, ["service_id", "service_date"]]
    services = paires.merge(actifs.rename(columns={"service_date": "source_service_date"}))
    lignes = paires.merge(offre.rename(columns={"service_date": "source_service_date"}))
    avant_ouverture = lignes.route_id.isin(t5) & (lignes.service_date < OUVERTURE_T5)
    retraites = int(lignes.loc[avant_ouverture, "scheduled_trips"].sum())
    lignes = lignes.loc[~avant_ouverture].copy()
    lignes = lignes.rename(columns={"scheduled_trips": "projected_trips"})
    # Recalcul sur la date cible pour les changements d'heure et les fins de service après minuit.
    origine = origine_utc(lignes.service_date)
    for borne in ("first_departure", "last_arrival"):
        lignes[f"{borne}_utc"] = origine + pd.to_timedelta(lignes[f"{borne}_seconds"], unit="s")

    if (services.duplicated(["service_date", "service_id"]).any()
            or lignes.duplicated(["service_date", "route_id"]).any()
            or set(lignes.service_date) != set(paires.service_date)
            or set(services.service_date) != set(paires.service_date)):
        raise ValueError("Projection incomplète ou dupliquée.")
    # Contrôle indépendant avec les courses types, sans multiplication par les arrêts.
    trajets = tables["trips"].select(["service_id", "route_id"]).to_pandas()
    frequences = trajets.groupby(["service_id", "route_id"]).size().rename("courses").reset_index()
    controle = services.merge(frequences, on="service_id")
    controle = controle.loc[~(controle.route_id.isin(t5) & (controle.service_date < OUVERTURE_T5))]
    cles = ["service_date", "route_id"]
    sommes = controle.groupby(cles).courses.sum().sort_index()
    attendu = lignes.set_index(cles).projected_trips.sort_index()
    if not sommes.index.equals(attendu.index) or sommes.tolist() != attendu.tolist():
        raise ValueError("Les courses des services actifs divergent du calendrier projeté.")
    sorties = {"calendar_days": grille, "service_dates": services, "line_calendar": lignes}
    for table in sorties.values():
        table["gtfs_version"] = version
        table["data_nature"] = NATURE
        table["is_synthetic"] = True
    bilan = {
        "version_gtfs": version, "source_sha256": rapport["sha256"], "generator_version": VERSION,
        "debut": debut.isoformat(), "fin": fin.isoformat(), "data_nature": NATURE,
        "historical_network_reconstructed": True, "frequentation_generee": False,
        "zone_scolaire": "B", "route_start_dates": ouvertures,
        "sources_communes": [min(modeles).isoformat(), max(modeles).isoformat()],
        "courses_t5_ecartees": retraites, "methodes": grille.method.value_counts().to_dict(),
        "volumes": {nom: len(df) for nom, df in sorties.items()},
        "courses_projetees": lignes.groupby("mode").projected_trips.sum().to_dict(),
    }
    return bilan, sorties


def script_import(bilan: dict, grille: pd.DataFrame) -> str:
    """Un seul plan, sans identifiants de connexion, pour le chargement transactionnel."""
    colonnes = ["service_date", "source_service_date", "method", "is_holiday", "is_school_break"]
    jours = json.dumps(grille[colonnes].to_dict("records"), default=date.isoformat, separators=(",", ":"))
    bilan["jours_sha256"] = hashlib.sha256(jours.encode()).hexdigest()
    plan = json.dumps({"report": bilan, "days": json.loads(jours)}, separators=(",", ":"))
    ddl = (RACINE / "sql/fr_05_calendrier_simule.sql").read_text(encoding="utf-8")
    appel = sql.SQL("SELECT simulation.register_calendar({}::jsonb) AS simulation_id;").format(
        sql.Literal(plan)
    ).as_string()
    return f"BEGIN;\n{ddl}\n{appel}\nCOMMIT;\n"


def executer(dossier: Path, debut: date, fin: date, racine: Path = DATA) -> tuple[Path, dict]:
    rapport, tables = preparer(dossier)
    bilan, sorties = projeter(rapport, tables, debut, fin)
    script = script_import(bilan, sorties["calendar_days"])
    cible = racine / "simulation" / dossier.resolve().name / f"{VERSION}_{debut}_{fin}"
    cible.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=cible.parent) as tmp:
        lot = Path(tmp)
        for nom, df in sorties.items():
            df.to_parquet(lot / f"{nom}.parquet", index=False, compression="zstd")
        (lot / "import_calendar.sql").write_text(script, encoding="utf-8")
        (lot / "projection_report.json").write_text(json.dumps(bilan, indent=2, ensure_ascii=False), encoding="utf-8")
        cible.mkdir(exist_ok=True)
        for fichier in lot.iterdir():
            fichier.replace(cible / fichier.name)
    return cible, bilan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Lot nettoyé, par défaut le dernier export")
    parser.add_argument("--start", type=date.fromisoformat, default=DEBUT)
    parser.add_argument("--end", type=date.fromisoformat, default=datetime.now(ZoneInfo("Europe/Paris")).date())
    args = parser.parse_args()
    try:
        cible, bilan = executer(args.input or dernier_lot(), args.start, args.end)
    except (ValueError, KeyError, OSError, TypeError, pa.ArrowException) as erreur:
        print(f"Échec de la projection. {erreur}", file=sys.stderr)
        return 1
    print(json.dumps(bilan, indent=2, ensure_ascii=False))
    print("Résultats", cible)
    return 0


if __name__ == "__main__":
    sys.exit(main())
