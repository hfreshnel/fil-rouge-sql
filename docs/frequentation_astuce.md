# RIVEO — Étape 8 : fréquentation simulée

Les observations de montées sont synthétiques. Elles ne mesurent ni la population présente ni les participants aux événements. Les horaires du lot GTFS 25903 sont projetés historiquement par `simulation.calendrier`. Le véhicule est affecté par `simulation.vehicules` (hypothèse par course et date, pas historique de parc). Les capacités incluent des valeurs documentées, génériques et hypothétiques, voir le référentiel de l'étape 7.

## Exécution à la racine du projet (venv activé)

```powershell
python -m pytest -q tests/test_frequentation.py
python -m simulation.frequentation --start 2024-01-01 --end 2024-01-07 --output data/astuce/simulation/frequentation_pilote
```

Après validation du pilote :

```powershell
python -m simulation.frequentation --start 2024-01-01 --end 2026-12-15 --output data/astuce/simulation/frequentation_transports
```

Les sorties existantes ne sont pas écrasées. L'écriture s'effectue dans un dossier temporaire puis le résultat est renommé à la fin, sur le même volume. Prévoir de l'espace disque. Une interruption implique de relancer le lot (pas de reprise incrémentale). Aucune connexion à PostgreSQL ni publication externe n'est effectuée. L'export est mensuel, compression ZSTD et groupes de lignes journaliers, sans concaténation de toutes les journées en mémoire.

## Contrat et hypothèses

11 colonnes : passage_id, date, heure, trip_id, route_id, stop_id, stop_sequence, mode_transport, modele_vehicule, capacite_vehicule, nb_montees. `date` est le jour de service, `heure` est la chaîne GTFS (peut dépasser 24h). Pour les agrégations civiles, convertir les secondes GTFS à partir de midi local moins douze heures écoulées, puis convertir en Europe/Paris. Identifiants stables pour ce lot GTFS, par jour ordinal et rang du passage dans le lot. Les partitionnements ajoutent `annee` et `mois` comme colonnes virtuelles chez certains lecteurs Hive; elles ne figurent pas dans les 11 colonnes physiques.

Les services actifs proviennent des fichiers projetés de l'étape 6. Les comptages de courses par ligne et jour sont comparés au calendrier, y compris les restrictions d'ouverture. Chaque passage est conservé, même si les montées sont interdites; les montées sur réservation et au terminus final sont mises à zéro (hypothèse prudente, susceptible de sous-estimer certaines dessertes). Les descentes et la charge sont simulées uniquement en mémoire pour limiter les montées aux places disponibles; aucun de ces champs n'est exporté. Les profils horaires, effets week-end, jours fériés, vacances et attractivité relative des arrêts sont hypothétiques et non calibrés sur des comptages observés. Le coefficient de demande de base est 0,015; ce n'est pas une statistique Astuce.

Par défaut, réutilisation de `data/hub_export/events.parquet` et `occurrences.parquet`. Les événements non annulés peuvent stimuler les montées à proximité (800 m), autour de leur fin, en UTC. Une partie ne produit aucun effet et des anomalies indépendantes des événements sont simulées. Les événements absents de l'export n'ont pas d'effet spécifique. Utiliser `--without-events` pour une simulation sans ce mécanisme. Il ne faut pas utiliser la corrélation ainsi créée pour prétendre prouver une causalité réelle; ni récompenser des personnes sur cette base.

Le manifeste JSON et les métadonnées des fichiers identifient le caractère synthétique. Le manifeste conserve les paramètres, empreintes des sources et volumes. Les tests unitaires couvrent la reproductibilité, les capacités, les montées interdites, les terminus, l'ouverture T5, les passages répétés, les horaires après minuit, les jours sans service, les divergences du calendrier, les événements annulés et les effets d'événement. L'intégration Parquet doit être validée sur l'environnement local avec PyArrow installé.
