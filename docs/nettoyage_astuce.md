# RIVEO · Étape 3 · Nettoyage du GTFS Astuce

Cette étape transforme les neuf CSV issus de [l'extraction Astuce](astuce.md) en tables Parquet. Elle décrit le réseau et les horaires publiés par la Métropole Rouen Normandie. Elle ne contient aucune observation de passagers, de retard ou de circulation réelle des véhicules.

## Reproduire le traitement

Depuis la racine du dépôt, avec l'environnement Python du projet, lancer le [nettoyage](../transform/clean_gtfs.py) sur une extraction précise.

```powershell
python -m transform.clean_gtfs --input data/astuce/bus_metro/astuce_gtfs_2026-12-15
```

Sans l'option `--input`, le script choisit le dossier dont le rapport d'extraction a été modifié le plus récemment. Il utilise le ZIP d'origine dans `data/astuce/raw/` et le fichier `rapport_extraction.json` livré avec les CSV. Il fonctionne hors ligne et sans PostgreSQL.

Les résultats sont locaux, dans le répertoire `data/` ignoré par Git.

| Chemin sous `data/astuce/` | Contenu |
|---|---|
| `cleaned/<lot>/` | Dernier export valide du lot, au format Parquet avec compression Zstandard |
| `cleaned/<lot>/cleaning_report.json` | Version GTFS, empreintes SHA-256, volumes, avertissements et indicateurs du dernier export valide |
| `quarantaine/<lot>/controle.json` | Bilan de la dernière tentative, y compris si elle a échoué |
| `quarantaine/<lot>/rejets.jsonl` | Enregistrements en erreur avec table, numéro dans le CSV à partir de 1 hors en-tête, valeurs sources et motifs |

Un échec de validation interrompt le traitement avant le remplacement des Parquet. Vérifier le code de sortie et le statut de `controle.json` avant de réutiliser un export existant. Une erreur globale de lecture ou de provenance peut bloquer le lot sans produire de rejet individuel.

## Résultats du 15 décembre 2026

La version `25903` du [GTFS officiel Astuce](https://transport.data.gouv.fr/resources/64973) a produit 11 fichiers. Chaque ligne porte `gtfs_version` et `data_nature`. Les métadonnées Parquet contiennent l'empreinte `source_sha256` du ZIP. Conserver cette version dans les futures clés de rapprochement entre extractions.

| Fichier | Lignes | Contenu | Nature |
|---|---:|---|---|
| `agencies.parquet` | 3 | Exploitants et fuseau horaire | `official_reference` |
| `routes.parquet` | 111 | 110 lignes de bus et 1 de métro, mode et famille dérivée | `official_reference` |
| `stops.parquet` | 3 701 | 2 482 quais et 1 219 stations parentes | `official_reference` |
| `shapes.parquet` | 41 132 | Points de tracé ordonnés par forme | `official_reference` |
| `transfers.parquet` | 5 131 | Correspondances entre arrêts | `official_reference` |
| `feed_info.parquet` | 1 | Métadonnées du producteur | `official_reference` |
| `trips.parquet` | 23 236 | Courses types, durées et nombres d'arrêts | `scheduled` |
| `stop_times.parquet` | 609 875 | Horaires par course et rang de passage | `scheduled` |
| `service_dates.parquet` | 1 876 | Calendrier de 55 services | `scheduled` |
| `service_profiles.parquet` | 233 155 | Passages horaires par service, ligne, sens et quai | `scheduled` |
| `line_calendar.parquet` | 13 910 | Offre et amplitude par ligne et jour de service | `scheduled` |

Les lignes de bus totalisent **695 014 courses planifiées sur 257 jours**. Le métro en totalise **81 070 sur 187 jours**. Les totaux, les dates extrêmes, les points d'arrêt et les horaires ont été rapprochés du [profilage indépendant](profilage_astuce.md) pour les 111 lignes.

## Règles de transformation

### Identifiants, libellés et rattachements

- Conserver les identifiants en texte, y compris les zéros initiaux. Les cinq noms de ligne partagés ne sont pas des clés. Utiliser `route_id`.
- Réduire les espaces, sauts de ligne et espaces insécables des libellés. Les colonnes suffixées `_raw` gardent les textes originaux. Trois libellés longs ont changé.
- Conserver chaque `stop_id`. La colonne `station_id` désigne la station parente ou l'arrêt lui-même en l'absence de parent. Les coordonnées identiques ne justifient pas de fusion.
- Les colonnes `station_route_count` et `station_outgoing_transfers` comptent les lignes distinctes et les correspondances sortantes autorisées recensées pour la station entière. Elles sont répétées sur ses quais. Les lire une seule fois par station. Les 5 131 durées minimales de correspondance absentes restent à `NULL`.
- La colonne `route_family` est une classification RIVEO dérivée. Elle distingue le métro, les [FAST F1 à F9](https://media-prd.myastuce.fr/uploads/assets/Guide_des_Mobilites_2025_2026_783b8c0926.pdf#page=3), les TEOR T1 à T5, Filo'r, Noctambus et Astuce Pro. La catégorie `scolaire` couvre les sept lignes présentes dans l'extraction et explicitement identifiées comme scolaires chez TAE dans la [fiche du réseau](https://transport.data.gouv.fr/datasets/donnees-statiques-et-temps-reel-du-reseau-astuce-metropole-rouen-normandie). Les 81 autres lignes portent `bus_autre`. Certaines peuvent aussi desservir des établissements scolaires.

### Horaires et dates

Les temps suivent la [convention GTFS](https://gtfs.org/documentation/schedule/reference/#field-types). Le couple `(trip_id, stop_sequence)` identifie un passage. Les huit courses repassant au même arrêt sont conservées. Les 55 955 intervalles nuls entre arrêts et les 781 distances cumulées successives identiques sur les tracés sont signalés. Exclure les durées nulles des calculs de vitesse.

Le script préserve `arrival_time` et `departure_time`. Pour chaque valeur, il ajoute les secondes depuis l'origine du jour de service, le décalage de jour et l'heure nominale. Parmi les 4 458 arrivées à partir de 24 h, la plus tardive est `28:58:00`, soit 104 280 secondes et une heure nominale de 04 h 58 le lendemain. Lors d'un changement d'heure, utiliser les secondes et l'origine GTFS pour calculer l'instant exact. Cette origine vaut midi local en Europe/Paris moins douze heures écoulées.

La table `service_dates` applique les exceptions au calendrier hebdomadaire lorsqu'il existe. Le lot actuel fournit uniquement les dates explicites. Le lundi vaut 1 et le dimanche 7. Le type d'exception vaut 1 pour un ajout, 2 pour une suppression et `NULL` pour un jour hebdomadaire sans exception. Filtrer sur `is_active` avant de compter les services.

### Lire les deux profils d'offre

**Fréquence à un arrêt.** Dans `service_profiles`, chaque ligne représente une heure de départ du jour de service pour un service, une ligne, un sens et un quai. `service_hour` peut dépasser 23. `scheduled_calls` compte les passages, et `scheduled_trips` les courses distinctes dans ce groupe. Une boucle peut avoir deux passages pour une seule course. `regular_pickups` et `regular_drop_offs` comptent les possibilités ordinaires de montée ou de descente. Les restrictions d'origine figurent dans `stop_times`.

Pour obtenir le nombre de passages prévus à chaque quai un jour de service donné, additionner les services actifs. L'exemple porte sur une seule version du GTFS.

```python
from datetime import date
from pathlib import Path
import pandas as pd

lot = Path("data/astuce/cleaned/astuce_gtfs_2026-12-15")
dates = pd.read_parquet(lot / "service_dates.parquet")
profils = pd.read_parquet(lot / "service_profiles.parquet")
actifs = dates.loc[dates.is_active & (dates.service_date == date(2026, 12, 15)), "service_id"]
frequence = (
    profils[profils.service_id.isin(actifs)]
    .groupby(["route_id", "direction_id", "stop_id", "service_hour"])["scheduled_calls"]
    .sum()
)
```

Les profils ne contiennent que les créneaux desservis. Pour reconstituer une journée civile, inclure également les passages de nuit du jour de service précédent. Ne jamais assimiler une absence de couverture calendaire à une fréquentation nulle.

**Amplitude d'une ligne.** Dans `line_calendar`, chaque ligne regroupe tous les services actifs pour un couple `(route_id, service_date)`. Utiliser cette table pour totaliser les courses planifiées sans les multiplier par le nombre d'arrêts. L'amplitude couvre le premier départ et la dernière arrivée, dans les deux sens réunis. Les deux instants UTC permettent un futur rapprochement avec les événements.

## Contrôles et limite historique

Les [contrôles qualité](../etl/quality_gtfs.py) bloquent notamment les clés manquantes ou dupliquées, les références incohérentes, les coordonnées illisibles ou impossibles, les horaires invalides ou inversés, et les courses sans service actif. Une coordonnée valide hors de l'emprise approximative du projet déclenche une alerte. Le traitement vérifie les volumes du rapport d'extraction, l'empreinte du ZIP, la conservation des passages et le total des courses datées. Les tests se lancent avec `python -m pytest -q`.

**Aucune fréquentation synthétique n'a été créée à cette étape.** L'offre publiée commence le 15 décembre 2026 dans les dates extraites. Le métro est couvert jusqu'au 20 juin 2027, certaines lignes de bus jusqu'au 29 août 2027. Une projection du réseau actuel sur la période du 1er janvier 2024 au 15 décembre 2026 sera une hypothèse historique du PoC. Par exemple, la [Métropole date la mise en service de T5 de novembre 2025](https://www.metropole-rouen-normandie.fr/mobilites/ligne-t5-teor). Une projection de T5 en 2024 serait donc fictive. Conserver les futurs calendriers reconstruits et volumes simulés dans des sorties distinctes et les identifier explicitement.
