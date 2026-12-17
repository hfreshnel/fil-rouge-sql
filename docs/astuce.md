# Extraction des horaires de bus et de métro de Rouen

Le collecteur utilise le [GTFS statique du réseau Astuce](https://transport.data.gouv.fr/resources/64973)
publié par la Métropole Rouen Normandie. Il fonctionne sans clé API et sans connexion à PostgreSQL.

Depuis la racine du projet, dans l'environnement Python du projet, télécharger et extraire l'offre courante avec

```powershell
python -m collecte.astuce_gtfs_collector
```

Le ZIP original reste dans `data/astuce/raw/`. Pour reproduire une extraction hors ligne à partir d'un ZIP déjà présent, utiliser par exemple

```powershell
python -m collecte.astuce_gtfs_collector --file data/astuce/raw/astuce_gtfs_2026-12-15.zip
```

## Lire le résultat

Dans `data/astuce/bus_metro/<nom du ZIP sans extension>/`, le rapport `rapport_extraction.json` indique la version du flux, l'empreinte SHA-256 du ZIP et les volumes avant et après filtrage. Les CSV sont encodés en UTF-8 et séparés par des virgules. Le dossier `data/` est ignoré par Git.

| Fichier | Utilisation |
|---|---|
| `routes.csv` | Identifier les lignes de métro (`route_type=1`) et de bus (`route_type=3`). |
| `trips.csv` | Retrouver les courses d'une ligne avec `route_id`, leur direction et leur `service_id`. |
| `calendar_dates.csv` | Sélectionner les services actifs le jour voulu. Le ZIP du 15 décembre 2026 définit les jours de circulation dans ce seul fichier. |
| `stop_times.csv` | Lire les horaires de chaque `trip_id` dans l'ordre numérique de `stop_sequence`. |
| `stops.csv` | Associer les noms et coordonnées aux `stop_id`. Un quai peut être rattaché à une station par `parent_station`. |
| `shapes.csv`, `transfers.csv` | Consulter les tracés et les correspondances entre arrêts conservés. |
| `agency.csv`, `feed_info.csv` | Identifier les exploitants et la version de l'offre. |

Une ligne de `stop_times.csv` décrit un horaire prévu à un arrêt pour une course. Celle-ci peut circuler plusieurs jours. Pour compter les passages prévus à une date précise, tenir compte du calendrier de service. Un horaire comme `25:15:00` correspond à 1 h 15 le lendemain du jour de service. La ponctualité réelle et le nombre de voyageurs nécessitent d'autres données.

## Profiler l'extraction

La commande `python -m chargement.profilage_astuce` analyse la dernière extraction locale et génère un tableau CSV des lignes de transport ainsi qu'un rapport JSON. La [fiche de profilage](profilage_astuce.md) détaille les contrôles, les périodes de circulation et les précautions à prendre avant le chargement.

## Nettoyer le GTFS

Après le profilage, lancer `python -m transform.clean_gtfs`. Le [guide de nettoyage](nettoyage_astuce.md) présente les contrôles, les onze tables Parquet et les profils horaires et journaliers de l'offre théorique.

## Préparer PostgreSQL

Le [modèle de transport](modele_transport.md) décrit la migration de l'étape 4, les tests en base jetable et la séparation entre offre publiée, calendrier reconstruit et fréquentation synthétique.

## Charger le réseau et les horaires

Lancer `python -m chargement.load_gtfs --check-only` pour contrôler les sources sans connexion à PostgreSQL. Le [guide de chargement](chargement_astuce.md) décrit l'import transactionnel, les contrôles en base et le comportement lors d'une relance.
