
from __future__ import annotations

import argparse
import logging
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import psycopg
from dotenv import load_dotenv
from huggingface_hub import DatasetCard, DatasetCardData, HfApi
from psycopg.rows import dict_row


REPO_ID = "Axel229/fil-rouge-sql-metropole"

# Jeu de données d'entrée, déclaré dans la Dataset Card (exigé par l'énoncé).
JEUX = {
    "en-ligne": "Jeu réel, collecté directement auprès des sources en ligne "
                "(API OpenAgenda, portail open data de la Métropole, API de la BAN).",
    "secours-reel": "Jeu réel photographié par l'intervenante, servi par l'API locale de secours.",
    "synthetique": "Jeu synthétique du kit : données FICTIVES, à ne pas interpréter.",
}

# Description de chaque fichier publié, reprise dans la Dataset Card.
DESCRIPTIONS = {
    "events": "Événements nettoyés et informations sur les lieux",
    "occurrences": "Dates et horaires des occurrences",
    "indices": "Passages observés, attendus et indice, par occurrence et par compteur",
    "coverage": "Catégorie de couverture de chaque événement",
}

QUERIES = {
    "events": """
        SELECT
            e.event_uid, e.title, e.description, e.keywords, e.status,
            v.name AS venue_name, v.address AS venue_address,
            v.city, v.lat, v.lon
        FROM events e
        LEFT JOIN venues v ON v.venue_id = e.venue_id
        ORDER BY e.event_uid
    """,
    "occurrences": """
        SELECT
            eo.event_uid, e.title, eo.begin_ts, eo.end_ts
        FROM event_occurrences eo
        JOIN events e ON e.event_uid = eo.event_uid
        ORDER BY eo.event_uid, eo.begin_ts
    """,
    "indices": """
        SELECT
            i.event_uid, e.title, e.status,
            v.name AS venue_name, v.city,
            i.begin_ts, o.end_ts, i.counter_id,
            i.observe, i.attendu, i.nb_semaines, i.indice,
            c.categorie AS coverage_category
        FROM v_indice_evenement i
        JOIN events e ON e.event_uid = i.event_uid
        LEFT JOIN venues v ON v.venue_id = e.venue_id
        LEFT JOIN event_occurrences o
            ON o.event_uid = i.event_uid
            AND o.begin_ts = i.begin_ts
        LEFT JOIN v_couverture c ON c.event_uid = i.event_uid
        ORDER BY i.event_uid, i.begin_ts, i.counter_id
    """,
    "coverage": """
        SELECT
            c.event_uid, e.title, e.status,
            v.name AS venue_name, v.city,
            c.categorie AS coverage_category
        FROM v_couverture c
        JOIN events e ON e.event_uid = c.event_uid
        LEFT JOIN venues v ON v.venue_id = e.venue_id
        ORDER BY c.event_uid
    """,
}


def export_table(
    cursor: psycopg.Cursor,
    name: str,
    query: str,
    output_dir: Path,
) -> int:
    logging.info("Extraction de %s...", name)
    cursor.execute(query)
    rows = cursor.fetchall()

    table = pa.Table.from_pylist(rows)
    output_path = output_dir / f"{name}.parquet"

    pq.write_table(table, output_path, compression="zstd")

    logging.info("%s : %s lignes exportées", name, len(rows))
    return len(rows)


# ---------- Dataset Card ----------

def format_nombre(n: int) -> str:
    """Écrit un entier à la française : 53852 -> « 53 852 »."""
    return f"{n:,}".replace(",", " ")


def format_pourcentage(part: int, total: int) -> str:
    """Écrit une part en pourcentage à la française : 3158 sur 6176 -> « 51,1 % »."""
    if total == 0:
        return "-"
    return f"{100 * part / total:.1f} %".replace(".", ",")


def statistiques_export(output_dir: Path) -> dict:
    """Calcule les chiffres de la Dataset Card à partir des fichiers Parquet exportés.

    On lit les fichiers plutôt que la base : la card décrit ainsi exactement ce qui est publié.
    """
    def chemin(name: str) -> Path:
        return output_dir / f"{name}.parquet"

    lignes = {name: pq.read_metadata(chemin(name)).num_rows for name in QUERIES}
    colonnes = {name: pq.read_schema(chemin(name)).names for name in QUERIES}

    # Indice NULL = non calculable (aucun capteur ou référence nulle) : on compte les autres.
    indices = pq.read_table(chemin("indices"), columns=["indice"])
    indices_calcules = indices.num_rows - indices["indice"].null_count

    # Nombre d'événements par catégorie, triés par libellé (« 1. ... », « 2. ... », etc.).
    categories = pq.read_table(chemin("coverage"), columns=["coverage_category"])
    compte = Counter(categories["coverage_category"].to_pylist())
    couverture = dict(sorted(compte.items(), key=lambda item: str(item[0])))

    # Période couverte par les occurrences d'événements.
    occurrences = pq.read_table(chemin("occurrences"), columns=["begin_ts"])
    debuts = [d for d in occurrences["begin_ts"].to_pylist() if d is not None]

    return {
        "lignes": lignes,
        "colonnes": colonnes,
        "indices_calcules": indices_calcules,
        "couverture": couverture,
        "premiere_occurrence": min(debuts).strftime("%d/%m/%Y") if debuts else "-",
        "derniere_occurrence": max(debuts).strftime("%d/%m/%Y") if debuts else "-",
    }


def texte_card(stats: dict, tag: str, jeu: str, repo_id: str) -> str:
    """Rédige le corps (Markdown) de la Dataset Card à partir des statistiques de l'export."""
    lignes = stats["lignes"]
    total_couverture = sum(stats["couverture"].values())

    # Parties du texte construites à partir des données
    tableau_contenu = "\n".join(
        f"| `{name}` | {DESCRIPTIONS[name]} | {format_nombre(lignes[name])} |"
        for name in QUERIES
    )
    liste_colonnes = "\n".join(
        f"- `{name}` : " + ", ".join(f"`{col}`" for col in stats["colonnes"][name])
        for name in QUERIES
    )
    tableau_couverture = "\n".join(
        f"| {categorie or 'non renseignée'} | {format_nombre(n)} "
        f"| {format_pourcentage(n, total_couverture)} |"
        for categorie, n in stats["couverture"].items()
    )
    date_generation = datetime.now(timezone.utc).strftime("%d/%m/%Y")

    return f"""# Les événements font-ils bouger la Métropole ?

## Présentation

Ce jeu de données étudie l'évolution de la fréquentation cyclable autour des événements organisés dans la Métropole Rouen Normandie. Il associe les événements de l'agenda OpenAgenda de la Métropole aux comptages horaires des compteurs vélo situés à proximité des lieux concernés.

Projet fil rouge du module Données & pipelines SQL (M1IADATA, Ynov). Cette card est générée par `etl/publish_hub.py` à partir des fichiers publiés.

## Jeu de données utilisé

{JEUX[jeu]}

## Sources

- **OpenAgenda** : événements, lieux et dates.
- **Métropole Rouen Normandie, Eco-counter** : comptages horaires des passages vélo (`eco-counter-data`).
- **Base Adresse Nationale (BAN)** : géolocalisation et rapprochement des lieux.

Les données Lovélo et Astuce n'ont pas été intégrées à cette version.

## Contenu

| Configuration | Description | Lignes |
|---|---|---:|
{tableau_contenu}

Une ligne de `indices` correspond à une occurrence d'événement et à un compteur : ce nombre n'est donc pas un nombre d'événements.

Colonnes :

{liste_colonnes}

## Méthode de calcul de l'indice

L'indice de surfréquentation compare les passages observés autour d'un événement à la fréquentation habituelle sur le même créneau.

- **Zone étudiée** : compteurs vélo situés à moins de 800 mètres du lieu.
- **Fenêtre temporelle** : d'une heure avant le début de l'événement à une heure après sa fin.
- **Référence** : mêmes créneaux horaires et même jour de la semaine, sur les quatre semaines précédentes, en excluant les semaines concernées par d'autres événements proches ou par une panne de compteur.

**Indice = passages observés / passages attendus** (colonnes `observe` et `attendu`).

Un indice supérieur à 1 indique une fréquentation supérieure à la référence. Si aucun capteur n'est disponible ou si la référence est nulle, l'indice reste vide (NULL) : il n'est jamais remplacé par 0.

## Résultats et couverture

- Occurrences exportées : du {stats["premiere_occurrence"]} au {stats["derniere_occurrence"]}. Celles qui sont postérieures aux derniers comptages disponibles n'ont pas d'indice.
- {format_nombre(lignes["indices"])} lignes dans `indices`, dont {format_nombre(stats["indices_calcules"])} avec un indice calculé.
- {format_nombre(total_couverture)} événements dans l'analyse de couverture :

| Catégorie | Événements | Part |
|---|---:|---:|
{tableau_couverture}

Les deux périmètres diffèrent légèrement : la couverture ne retient que les événements non annulés ayant au moins une occurrence.

## Limites

**Ce n'est pas un taux d'usage.** L'indice mesure l'évolution des passages enregistrés par les compteurs vélo proches des lieux. Il ne mesure ni le nombre de participants à un événement, ni la part des participants venus à vélo : la fréquentation des événements et les validations de titres de transport ne sont pas en open data.

- Les passages liés à plusieurs événements proches peuvent se cumuler : l'indice décrit la zone pendant l'événement, pas l'effet isolé de celui-ci.
- La zone est un cercle : un compteur à moins de 800 mètres peut se trouver sur un axe qui ne dessert pas le lieu.
- Les pannes de compteurs et l'exclusion des semaines perturbées réduisent le nombre d'indices calculables.
- Les jours fériés et les vacances scolaires ne sont pas traités à part dans la référence.

## Utilisation

Chaque configuration se charge séparément avec la bibliothèque `datasets` :

```python
from datasets import load_dataset

indices = load_dataset("{repo_id}", "indices")
```

## Version

- Version : `{tag}`
- Card générée le {date_generation} par `etl/publish_hub.py`.
"""


def ecrire_card(output_dir: Path, stats: dict, tag: str, jeu: str, repo_id: str) -> Path:
    """Écrit la Dataset Card (le README.md du dépôt Hugging Face) dans le dossier d'export."""
    metadonnees = DatasetCardData(
        language=["fr"],
        license="cc-by-4.0",
        pretty_name="Événements et fréquentation cyclable – Métropole de Rouen",
        task_categories=["tabular-regression"],
        # Une configuration par fichier Parquet : load_dataset(repo_id, "events"), etc.
        configs=[
            {
                "config_name": name,
                "data_files": [{"split": "train", "path": f"{name}.parquet"}],
            }
            for name in QUERIES
        ],
    )

    card = DatasetCard(
        f"---\n{metadonnees.to_yaml()}\n---\n\n{texte_card(stats, tag, jeu, repo_id)}"
    )
    chemin = output_dir / "README.md"
    card.save(chemin)
    return chemin


# ---------- Publication ----------

def publish_dataset(output_dir: Path, repo_id: str, tag: str) -> None:
    token = os.getenv("HF_TOKEN")
    if not token:
        raise RuntimeError("Variable HF_TOKEN absente du fichier .env")

    api = HfApi(token=token)

    logging.info("Création ou vérification du dépôt %s", repo_id)
    api.create_repo(
        repo_id=repo_id,
        repo_type="dataset",
        private=False,
        exist_ok=True,
    )

    # Un tag de version désigne une publication précise : on ne le déplace jamais.
    # La vérification a lieu AVANT l'envoi, pour ne pas publier de fichiers sans tag.
    tags_existants = {
        ref.name for ref in api.list_repo_refs(repo_id, repo_type="dataset").tags
    }
    if tag in tags_existants:
        raise RuntimeError(
            f"Le tag {tag} existe déjà sur {repo_id} : "
            "choisir une nouvelle version, par exemple --tag v1.1"
        )

    logging.info("Publication des fichiers sur Hugging Face...")
    api.upload_folder(
        folder_path=str(output_dir),
        repo_id=repo_id,
        repo_type="dataset",
        commit_message=f"Publication du jeu de données {tag}",
    )

    logging.info("Création du tag %s...", tag)
    api.create_tag(
        repo_id=repo_id,
        tag=tag,
        repo_type="dataset",
        revision="main",
        tag_message=f"Version {tag} du jeu de données",
    )

    logging.info(
        "Publication terminée : https://huggingface.co/datasets/%s/tree/%s", repo_id, tag
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export et publication du jeu de données"
    )
    parser.add_argument(
        "--output",
        default="data/hub_export",
        help="Dossier de destination des fichiers Parquet",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publier les fichiers sur Hugging Face",
    )
    parser.add_argument(
        "--tag",
        default="v1.0",
        help="Version publiée (tag Git du dépôt Hugging Face) ; doit être nouvelle",
    )
    parser.add_argument(
        "--jeu",
        choices=sorted(JEUX),
        default="en-ligne",
        help="Jeu de données utilisé en entrée, déclaré dans la Dataset Card",
    )
    parser.add_argument(
        "--repo",
        default=REPO_ID,
        help="Dépôt Hugging Face de destination (compte/nom)",
    )
    args = parser.parse_args()

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
    )

    dsn = os.getenv("PG_DSN")
    if not dsn:
        logging.error("Variable PG_DSN absente du fichier .env")
        return 1

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cursor:
                totals = {
                    name: export_table(cursor, name, query, output_dir)
                    for name, query in QUERIES.items()
                }

        logging.info("Export terminé : %s", totals)

        # La card est générée à chaque export, pour pouvoir la relire avant de publier.
        stats = statistiques_export(output_dir)
        chemin_card = ecrire_card(output_dir, stats, args.tag, args.jeu, args.repo)
        logging.info("Dataset Card générée : %s", chemin_card)

        if args.publish:
            publish_dataset(output_dir, args.repo, args.tag)
        else:
            logging.info("Mode export uniquement : aucune publication.")

        return 0

    except Exception:
        logging.exception("Échec de l'opération")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
