# Fil rouge — Les événements font-ils bouger la Métropole ?

Projet de groupe — Données & pipelines SQL
M1IADATA — Mastère 1 Expert en Intelligence Artificielle

Énoncé et grille d'évaluation : [`enonce/`](enonce/).

**Groupe :** 2
**Membres :** Freshnel Houenou et Axel Soude
**Restitution :** vendredi 27/11/2026
**Rendu final :** vendredi 04/12/2026 à 23h59 (à confirmer)

**Dataset publié :** [Axel229/fil-rouge-sql-metropole](https://huggingface.co/datasets/Axel229/fil-rouge-sql-metropole) — [Version v1.0](https://huggingface.co/datasets/Axel229/fil-rouge-sql-metropole/tree/v1.0).

---

## Objectif

Pour chaque occurrence d'événement de l'agenda OpenAgenda de la Métropole Rouen Normandie, calculer un **indice de surfréquentation cyclable** :

**Indice = passages vélo observés près du lieu pendant l'événement / passages habituels sur le même créneau.**

La méthode détaillée est disponible dans [`sql/fr_03_indice.sql`](sql/fr_03_indice.sql).

Cet indice ne représente pas un taux d'utilisation du vélo par les participants. Nous ne disposons ni des données de fréquentation des événements ni des validations de titres de transport permettant de mesurer directement les déplacements des participants.

## Sources de données utilisées

- [x] API OpenAgenda : événements, lieux et occurrences.
- [x] Portail Open Data de la Métropole Rouen Normandie : comptages horaires Eco-counter.
- [x] Base Adresse Nationale (BAN) : géolocalisation et rapprochement des lieux.
- [ ] Données Lovélo GBFS : intégration facultative non réalisée dans cette version.
- [ ] Jeu réel de secours (`secours/reel/`).
- [ ] Jeu synthétique du kit (`secours/synthetique/`) — données fictives.

Les données de secours ne sont utilisées qu'en cas d'indisponibilité des sources en ligne. La collecte réelle OpenAgenda ayant fonctionné, les données synthétiques n'ont pas été utilisées pour constituer le dataset publié.

## Architecture du projet

```text
collecte/
    openagenda_collector.py
    lovelo_collector.py

chargement/
    profilage.py
    load_comptages.py

transform/
    clean_events.py

etl/
    quality.py
    run_pipeline.py
    publish_hub.py

sql/
    fr_01_schema.sql
    fr_02_requetes_metier.sql
    fr_03_indice.sql

tests/
    tests de nettoyage, collecte, qualité et pipeline

docs/
    profilage.md
    optimisation.md

data/
    données de référence et fichiers intermédiaires

secours/
    API locale de secours et jeu synthétique
```

### Flux de traitement

Deux flux de données sont collectés et préparés séparément avant leur exploitation dans PostgreSQL.

**Flux des événements :**

API OpenAgenda → collecteur asynchrone → nettoyage et dédoublonnage → rapprochement des lieux avec la BAN → PostgreSQL.

**Flux des comptages :**

Portail Open Data de la Métropole → téléchargement Eco-counter → profilage et nettoyage → PostgreSQL.

**Analyse et publication :**

PostgreSQL → requêtes SQL Q1 à Q4 et R1 à R4 → calcul de l'indice et couverture → export Parquet avec PyArrow → publication sur Hugging Face.

Le pipeline ETL assure également la journalisation, la quarantaine des événements rejetés, les contrôles qualité bloquants et la génération de `run_report.json`.

**Technologies utilisées :** Python, aiohttp, PostgreSQL, SQL, PyArrow, Parquet et Hugging Face Hub.

## Répartition du travail

Les deux parties ont été menées en parallèle. Leur point de raccordement repose sur les tables du schéma [`sql/fr_01_schema.sql`](sql/fr_01_schema.sql).

### Partie A : comptages et SQL — Freshnel Houenou

| Tâche | Fichiers | Critère |
|---|---|---|
| Chargement et nettoyage des comptages : décodage de `location`, rejet des lignes supprimées, dédoublonnage et normalisation de `status` | `chargement/load_comptages.py` | 3. Chargement |
| Q1 : calendrier complet des compteurs | `sql/fr_02_requetes_metier.sql` | 4. SQL avancé |
| Q2 : comparaison avec les quatre semaines précédentes | `sql/fr_02_requetes_metier.sql` | 4. SQL avancé |
| Q3 : optimisation mesurée avec `EXPLAIN (ANALYZE, BUFFERS)` | `docs/optimisation.md` | 4. SQL avancé |
| Q4 : détection des périodes de panne | `sql/fr_02_requetes_metier.sql` | 4. SQL avancé |
| R1 à R4 : rattachement des lieux, indice, Top 10 et couverture | `sql/fr_03_indice.sql` | 5. Indicateur |

### Partie B : événements et pipeline — Axel Soude

| Tâche | Fichiers | Critère |
|---|---|---|
| Collecte OpenAgenda : pagination par curseur, fenêtres mensuelles en parallèle, reprises et nouvelles tentatives | `collecte/openagenda_collector.py` | 2. Collecte |
| Nettoyage des événements : normalisation, suppression des doublons, rapprochement des lieux et chargement PostgreSQL | `transform/clean_events.py`, `tests/` | 3. Nettoyage |
| Pipeline ETL : logs, quarantaine, contrôles qualité et rapport d'exécution | `etl/run_pipeline.py`, `etl/quality.py` | 6. Industrialisation |
| Export des données en Parquet et publication Hugging Face | `etl/publish_hub.py` | 6. Industrialisation |

### Travail commun

- Profilage des sources et documentation dans [`docs/profilage.md`](docs/profilage.md).
- Définition des limites de l'indice.
- Documentation du projet et Dataset Card.
- Relecture croisée du code.
- Préparation et réalisation de la restitution.

**Dépendance entre les parties :** R1 et R2 nécessitent les événements et les lieux en base. La collecte et le nettoyage des événements doivent donc être réalisés avant le calcul de l'indice.

## Calendrier

| Date | Partie A | Partie B |
|---|---|---|
| 24 et 25/11 | Chargement corrigé, Q1, Q2 et Q3 | Nettoyage, tests et chargement des événements |
| 26/11 | Q4 et R1 à R4 | Collecteur OpenAgenda et industrialisation ETL |
| 27/11 | Démonstration du Top 10 et de la couverture | Démonstration du pipeline, de la quarantaine et des tests |
| Jusqu'au 04/12 | Finalisation SQL et documentation | Finalisation ETL, export et publication Hub |

L'intégration Lovélo, prévue comme bonus facultatif, n'a pas été retenue dans cette version.

## Règles Git

- Développer les fonctionnalités sur des branches dédiées.
- Fusionner les modifications après relecture.
- Ne jamais committer le fichier `.env`.
- Chaque membre utilise son propre fichier `.env`, créé à partir de `.env.example`.
- Ne jamais publier de clés API ou de jetons d'authentification.

## Installation

Créer et activer un environnement virtuel :

```bash
python -m venv .venv
```

Sous Windows PowerShell :

```powershell
.venv\Scripts\Activate.ps1
```

Sous Linux ou macOS :

```bash
source .venv/bin/activate
```

Installer les dépendances :

```bash
pip install -r requirements.txt
```

Créer le fichier `.env` à partir de `.env.example`, puis renseigner les variables nécessaires :

```env
OA_KEY=
HF_TOKEN=
PG_DSN=postgresql://etl:etl@localhost:5432/metropole
```

Démarrer PostgreSQL avec Docker Compose si aucun conteneur PostgreSQL adapté n'est déjà disponible :

```bash
docker compose up -d
```

Initialiser le schéma de la base (tables, index et fonction `distance_m`) :

```bash
psql -h localhost -U etl -d metropole -f sql/fr_01_schema.sql
```

Le mot de passe demandé par `psql` est `etl` (ou définir `PGPASSWORD=etl` avant la commande). Sans client `psql` installé, la même commande passe par le conteneur Docker Compose, qui monte le dossier `sql/` en `/sql` :

```bash
docker compose exec postgres psql -U etl -d metropole -f /sql/fr_01_schema.sql
```

**Attention :** `sql/fr_01_schema.sql` contient des instructions `DROP TABLE`. Il ne doit être exécuté que pour initialiser une base neuve, jamais sur une base contenant déjà les données du projet.

## Commandes principales

Les étapes s'exécutent depuis la racine du dépôt, dans l'ordre ci-dessous : chaque étape utilise les fichiers ou les tables produits par les précédentes.

### 1. Profilage et chargement des comptages

```bash
python chargement/profilage.py
python chargement/load_comptages.py
```

Le chargement télécharge les données Eco-counter depuis le portail Open Data et les insère dans PostgreSQL.

Les lignes rejetées et leurs motifs sont enregistrés dans :

```text
data/quarantaine/comptages_rejetes.csv
```

### 2. Collecte OpenAgenda

Exemple de collecte de janvier 2024 à novembre 2026 :

```bash
python -m collecte.openagenda_collector --start 2024-01 --end 2026-11 --out evenements_bruts.jsonl
```

Le collecteur utilise la pagination par curseur, des fenêtres mensuelles parallèles, des nouvelles tentatives en cas d'erreur et un mécanisme de reprise.

### 3. Référentiel des lieux (BAN)

```bash
python -m collecte.referentiel_ban
```

Le script lit `evenements_bruts.jsonl`, géocode l'adresse de chaque lieu avec l'API de géocodage de la Géoplateforme (Base Adresse Nationale) et écrit `data/referentiel_ban.json`. Ce fichier est obligatoire pour l'étape suivante : le dossier `data/` n'étant pas versionné, il faut le régénérer après un clonage. Comptez quelques minutes : environ 1 100 lieux, avec une pause de 0,15 s entre deux requêtes.

### 4. Exécution du pipeline ETL

```bash
python -m etl.run_pipeline
```

Pour exécuter le pipeline sans chargement PostgreSQL :

```bash
python -m etl.run_pipeline --no-load
```

Le pipeline effectue le nettoyage, les contrôles qualité, l'enregistrement de la quarantaine et la génération de `run_report.json` (volumes, rejets par raison, résultats des contrôles qualité et durée du run).

Les journaux sont disponibles dans :

```text
logs/etl.log
```

### 5. Tests

```bash
pytest -q
```

`tests/test_clean_events.py` est le fichier de tests fourni par le kit, laissé intact. Les autres fichiers de `tests/` contiennent les tests ajoutés par le groupe.

### 6. Requêtes SQL

À exécuter après le chargement des comptages (étape 1) et le pipeline ETL (étape 4), dans cet ordre : `fr_03_indice.sql` utilise la vue matérialisée `mv_calendrier` et la vue `v_pannes` créées par `fr_02_requetes_metier.sql`.

```bash
psql -h localhost -U etl -d metropole -f sql/fr_02_requetes_metier.sql
psql -h localhost -U etl -d metropole -f sql/q3_mesure.sql
psql -h localhost -U etl -d metropole -f sql/fr_03_indice.sql
```

Le script `q3_mesure.sql` sert à mesurer les performances de la requête Q3 ; il est facultatif pour le calcul de l'indice.

### 7. Export et publication Hugging Face

Pour générer les fichiers Parquet et la Dataset Card sans rien publier :

```bash
python -m etl.publish_hub
```

Les fichiers sont écrits dans `data/hub_export/`. La Dataset Card (`data/hub_export/README.md`) est générée à chaque export : métadonnées, jeu de données utilisé, méthode, limites, et chiffres calculés sur les fichiers exportés. L'option `--jeu` déclare le jeu utilisé en entrée : `en-ligne` (par défaut), `secours-reel` ou `synthetique`.

Pour publier une nouvelle version (le jeton `HF_TOKEN` doit avoir les droits d'écriture sur le dépôt) :

```bash
python -m etl.publish_hub --publish --tag v1.1
```

Un tag de version n'est jamais déplacé : si le tag demandé existe déjà, le script s'arrête avant d'envoyer le moindre fichier. L'option `--repo` permet de publier vers un autre dépôt que celui du groupe.

Le dépôt publié est accessible à l'adresse :

https://huggingface.co/datasets/Axel229/fil-rouge-sql-metropole

Version publiée : `v1.0`. Sa Dataset Card a été rédigée avant que `publish_hub.py` ne la génère ; les versions suivantes embarqueront la card générée.

## Mode secours

En cas d'indisponibilité des sources en ligne, le projet dispose d'une API locale et de données de secours.

```bash
python secours/serveur_api_local.py
```

Les paramètres de connexion à l'API locale sont documentés dans [`secours/README.md`](secours/README.md).

Le jeu synthétique n'est pas utilisé lorsque les sources réelles sont disponibles. Il ne doit pas être mélangé au dataset réel publié.

## Choix argumentés

### Collecte des événements

La collecte OpenAgenda est réalisée de manière asynchrone. Les données sont récupérées par fenêtres mensuelles avec pagination par curseur, afin de gérer les volumes importants et de pouvoir reprendre une collecte interrompue.

Sur la période de janvier 2024 à novembre 2026, la collecte a récupéré **6 919 événements bruts**.

### Nettoyage et rapprochement des lieux

Le traitement des événements comprend :

- La normalisation des titres, descriptions et mots-clés.
- Le nettoyage du HTML dans les descriptions.
- La suppression des doublons par identifiant OpenAgenda et par rapprochement métier.
- Le contrôle de cohérence des dates.
- Le rapprochement des lieux à partir de leur identifiant OpenAgenda, puis par comparaison des noms et des villes.
- La validation géographique des coordonnées dans le périmètre de la Métropole.

Les coordonnées BAN incertaines ne sont pas utilisées : les événements concernés conservent des coordonnées manquantes plutôt que d'introduire une géolocalisation erronée.

Résultat du nettoyage :

- 6 186 événements conservés.
- 733 événements rejetés, principalement des doublons.
- 4 avertissements de géolocalisation lors des contrôles qualité.
- Taux de rejet : environ 10,59 %.

Les événements rejetés sont conservés dans un fichier de quarantaine avec leur motif.

### Chargement des comptages

Les règles de chargement sont détaillées dans [`docs/profilage.md`](docs/profilage.md).

- Deux lignes correspondant au même compteur et à la même heure sont traitées comme des versions d'une même mesure, et non comme deux passages à additionner.
- Les lignes supprimées sont rejetées.
- Les versions sont départagées selon leur statut : validée, corrigée, puis brute.
- Le statut est conservé dans `counts_hourly.status`.
- Les coordonnées des compteurs sont décodées depuis le champ `location`.

Le chargement réel a permis d'intégrer 35 compteurs et 1 059 766 mesures horaires. Le portail est mis à jour chaque jour : un nouveau téléchargement donne donc un volume un peu différent (1 058 106 mesures avec le téléchargement du 24/11/2026 décrit dans [`docs/profilage.md`](docs/profilage.md)).

### Requêtes métier et optimisation

Les requêtes Q1 à Q4 permettent de construire un calendrier complet, de comparer les passages aux semaines précédentes et d'identifier les périodes de panne.

- Le calendrier est complété avec `generate_series`.
- Une heure sans mesure reste une valeur manquante et n'est jamais remplacée automatiquement par zéro.
- Q2 compare les mesures aux quatre semaines précédentes à partir du calendrier horaire.
- Q3 utilise une vue matérialisée du calendrier, triée et indexée, pour réduire le coût des traitements.

L'optimisation de Q3 a permis de réduire le temps d'exécution mesuré d'environ **2,6 secondes à 1,3 seconde**. Les mesures sont détaillées dans [`docs/optimisation.md`](docs/optimisation.md).

### Calcul de l'indice

Le calcul de l'indice repose sur les règles suivantes :

- Les compteurs vélo situés à moins de 800 mètres du lieu sont rattachés à l'événement.
- La fenêtre observée couvre l'heure précédant le début de l'événement jusqu'à l'heure suivant sa fin.
- La référence utilise les mêmes créneaux horaires et le même jour de la semaine sur les quatre semaines précédentes.
- Les semaines perturbées par un autre événement proche ou par une panne sont exclues.
- Si aucun capteur ou aucune référence exploitable n'est disponible, l'indice reste NULL.

Un indice NULL n'est donc jamais assimilé à une valeur égale à zéro.

## Résultats et limites de l'indice

L'indice mesure l'évolution des passages enregistrés par les compteurs vélo situés à proximité des lieux d'événements. Il ne mesure ni le nombre de participants à un événement, ni la part des participants qui se déplacent à vélo.

Les chiffres de cette section proviennent du chargement qui a servi à la publication `v1.0` sur Hugging Face (1 059 766 mesures horaires). Comme les comptages du portail s'enrichissent chaque jour, relancer le pipeline avec un autre téléchargement donne des valeurs légèrement différentes : avec celui du 24/11/2026, on obtient par exemple 1 403 événements avec au moins un indice au lieu de 1 414.

### Couverture des événements

Sur les 6 176 événements retenus dans l'analyse de couverture :

| Catégorie | Nombre | Part |
|---|---:|---:|
| Lieu sans coordonnées exploitables | 4 | 0,1 % |
| Aucun capteur à proximité | 3 158 | 51,1 % |
| Compteur disponible, mais aucun indice calculable | 1 600 | 25,9 % |
| Au moins un indice calculé | 1 414 | 22,9 % |

La vue des indices contient 53 852 lignes, dont 5 147 avec un indice non nul. Une ligne correspond à une mesure pour un événement, une occurrence et un compteur : ce nombre ne représente donc pas le nombre d'événements.

### Top 10 des événements

Le classement R3 fait apparaître notamment :

| Événement | Lieu | Indice moyen |
|---|---|---:|
| Tom Boudet vous dit quoi | Théâtre à l'Ouest | 4,99 |
| Surprise : partie ! | Théâtre à l'Ouest | 4,43 |
| Dessiner Flaubert : Rochegrosse | Musée Flaubert et d'histoire de la médecine | 4,36 |
| FC Rouen - Châteauroux | Stade Pierre Lefrançois | 4,25 |
| Foire à tout du 14 juillet | Place Saint-Michel | 3,70 |

Ces valeurs indiquent une fréquentation cyclable observée supérieure à la référence sur les créneaux étudiés. Elles ne permettent pas d'attribuer toute cette hausse au seul événement.

### Limites méthodologiques

- **Référence parfois absente :** la méthode écarte les semaines où un autre événement a lieu dans la zone. Cela peut réduire le nombre de semaines de référence disponibles et empêcher le calcul de certains indices.
- **Événements simultanés :** les passages de plusieurs événements proches peuvent se cumuler. L'indice mesure la fréquentation de la zone pendant l'événement, et non l'effet isolé de celui-ci.
- **Jours fériés et vacances :** les semaines de référence ne tiennent pas nécessairement compte de toutes les particularités du calendrier.
- **Zone circulaire :** un compteur situé à moins de 800 mètres peut se trouver sur un axe qui ne dessert pas directement le lieu.
- **Disponibilité des compteurs :** les pannes et les données manquantes réduisent les possibilités de calcul.
- **Lovélo non intégré :** cette version repose uniquement sur les compteurs Eco-counter. Les stations Lovélo n'ont pas été intégrées à l'analyse.

Ces résultats doivent être interprétés comme un indicateur de variation de la fréquentation cyclable à proximité des événements, et non comme une mesure directe de leur fréquentation.

## Usage déclaré de l'IA

| Partie | Outil | Usage |
|---|---|---|
| Mise en place du dépôt, arborescence et documentation | Claude Code | Génération du squelette initial à partir du kit |
| Profilage des sources | Claude Code | Aide à la réalisation du script et à la documentation, avec relecture des règles |
| Chargement des comptages | Claude Code | Aide aux corrections du chargement et aux tests associés |
| Collecte, nettoyage et pipeline ETL | ChatGPT | Assistance à la conception, à l'explication, au débogage et à la rédaction du code, avec exécution et vérification des résultats par le membre du groupe |
| Export Parquet et publication Hugging Face | ChatGPT | Assistance à la réalisation du script d'export et de publication, avec vérification des volumes et du dépôt publié |
| Documentation et README | ChatGPT | Assistance à la rédaction et à la mise à jour de la documentation |
| Relecture avant le rendu final | Claude Code | Réparation de l'encodage du README, ajout des commandes manquantes (schéma, référentiel BAN), ajout de `requests` aux dépendances, déplacement des tests du groupe hors du fichier de tests fourni, rejets par raison dans `run_report.json`, génération de la Dataset Card et protection des tags de version dans `publish_hub.py` |

Les outils d'IA ont été utilisés comme assistance. Les choix techniques, les tests et les résultats doivent être compris et expliqués par les membres du groupe.

Chaque membre du groupe doit être en mesure d'expliquer le fonctionnement général du projet et les traitements réalisés.
