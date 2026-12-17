# RIVEO — Transformation GTFS-RT (11.9)

## Exécution

Depuis la racine du projet, avec `.venv` active :

```powershell
python -m pytest tests/test_clean_astuce_realtime.py -q
python -m transform.clean_astuce_realtime --date 2026-12-16
```

Dépendances : requests, gtfs-realtime-bindings, pyarrow, psycopg, python-dotenv, pytest (tests). Le module utilise `PG_DSN` du `.env` en lecture seule et vérifie que la base est `metropole`. Le GTFS de comparaison par défaut est 25903 (modifiable via `--gtfs-version`). Il ne contacte aucune API et n'écrit pas dans PostgreSQL.

## Entrées et sorties

Racine `data/astuce/realtime` : `journal/YYYY-MM-DD.jsonl` (UTC), archives `raw/<source>/<préfixe SHA>/<SHA>.pb.gz`. Le programme vérifie chemin, empreinte, longueur, décodage et nombre d'entités. Les collectes en erreur ou de contenu inattendu restent dans les métadonnées et ne sont pas transformées en observations. Un flux vide valide ne produit pas d'observations mais reste tracé. Les réponses et journaux RAW sont inchangés.

Sortie : `cleaned/<jour UTC>/<batch_id>/` avec cinq fichiers Parquet compressés ZSTD et `_rapport_transformation.json`. Le lot est construit dans un répertoire temporaire puis publié après écriture complète. Il est lié à l'empreinte du journal, à la version et à l'empreinte du GTFS, ainsi qu'à la version du transformateur. Une relance à journal identique vérifie les empreintes des fichiers produits et réutilise le lot. Si le journal a changé, un nouveau lot complet du jour est créé : utiliser le dernier instantané pertinent, ne pas concaténer les anciens instantanés. Pas encore de traitement incrémental inter-journées ni de rétention automatique. À exécuter hors collecte concurrente. Seuil de sécurité disque : 15 Gio.

## Modèle

- `vehicle_positions` : position et horodatage du véhicule, identifiants, orientation, coordonnées valides, état et occupation éventuellement renseignés.
- `trip_updates` : identifiants et attributs de la course, véhicule facultatif, horodatage et nombre d'arrêts actualisés.
- `stop_time_updates` : une ligne par arrêt actualisé, heures et retards (secondes), incertitude, relation au service (dont SKIPPED).
- `service_alerts` : texte nettoyé pour affichage (à afficher comme texte, non HTML), périodes en JSON original et UTC, entités concernées, contenu original en JSON.
- `collection_metadata` : une ligne par enregistrement distinct du journal, y compris les erreurs. Lien avec l'archive via `(source, sha256)`.

Les clés d'observation au sein d'une version de transformation et d'un référentiel sont `(source, sha256, entity_index)` et, pour les arrêts, `stop_update_index` en plus. Le journal garde les instants de collecte distincts même si une archive est répétée. Les suppressions sans contenu restent dans le RAW et les métadonnées ; ce lot ne reconstitue pas encore l'état courant d'un flux différentiel.

Les correspondances course-ligne et passage sont évaluées séparément. `exact` pour le passage ne garantit pas une course-ligne exacte ni un jour de service actif. Le mode vient de la ligne déclarée dans le temps réel. Le jour de service n'est pas imputé quand il manque. Les horaires GTFS-RT peuvent être des estimations, pas des passages observés. Les champs absents restent NULL. Aucune mesure de montées réelle n'est déduite.

## Validation

Cinq tests de logique (correspondances, dates, texte, intégrité, métadonnées), un test d'intégration synthétique Protobuf/Parquet (ignoré si dépendances absentes). Les archives réelles et la connexion PostgreSQL doivent être testées sur la machine du projet. Après validation, concevoir un chargement idempotent et la conservation des données avant automatisation.
