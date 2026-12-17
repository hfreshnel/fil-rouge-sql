# RIVEO — Chargement PostgreSQL GTFS-RT (11.10)

Depuis la racine du projet, environnement virtuel actif :

```powershell
python -m pytest tests/test_load_astuce_realtime.py -q
$lot = "data/astuce/realtime/cleaned/2026-12-16/baa6d7f8c6f8ffa11928c0662d01f9b3040fd4f40c784cb7677e0e0f364da132"
python -m chargement.load_astuce_realtime --input $lot --check-only
python -m chargement.load_astuce_realtime --input $lot
```

La migration crée uniquement le schéma `realtime`, ses cinq tables et `import_batches`. Le chargeur valide la base `metropole`, l'empreinte du GTFS, le rapport, les schémas Parquet et les volumes. Il charge chaque fichier via COPY dans une table temporaire, puis insère les lignes absentes. Une clé existante n'est acceptée que si toutes ses colonnes correspondent exactement. Les anomalies de correspondance GTFS et les NULL sont conservés. Une transaction couvre le lot et sa migration ; une erreur annule le tout. Un verrou consultatif sérialise les appels du chargeur. Aucune modification des tables historiques ni du GTFS. Les tables temporaires sont supprimées à la fin de chaque chargement.

La clé des observations est `(transformation_version, gtfs_version, source, sha256, entity_index)` avec `stop_update_index` en plus pour les arrêts. Le journal conserve ses événements de collecte séparément par `collection_id`, version GTFS et transformation. Les chaînes JSON sont conservées sous forme textuelle, comme dans le Parquet ; le rapport de lot est en JSONB. Un nouveau lot du même jour qui contient les mêmes archives ne duplique pas leurs observations. Une nouvelle version de transformation ou de référence produit une autre série de correspondances ; les analyses devront sélectionner explicitement leur version. La migration n'est pas conçue pour mettre à niveau un schéma incompatible déjà existant.

Résultat attendu pour le premier lot : 168 positions, 388 courses, 7946 horaires d'arrêts, 1 alerte et 6 métadonnées, soit 8509 lignes dans les cinq tables. Le registre de lots reçoit une ligne supplémentaire. Une relance du même lot doit vérifier les 8509 lignes sans nouvelle insertion.

Le contrôle d'espace (15 Gio minimum) porte sur le disque du lot ; il ne remplace pas la surveillance de l'espace Docker. Le chargeur n'interroge aucune API, ne supprime aucune archive et n'active pas de collecte automatique. Il constitue un historique de messages distincts et non une reconstruction de l'état courant du réseau. Les horaires peuvent être des estimations. Les correspondances de course et de passage sont indépendantes et ne valident pas encore la date de service. Aucun comptage réel de voyageurs n'est déduit.

Quatre tests unitaires valident la logique locale. L'intégration PostgreSQL et la lecture réelle des Parquet sont à vérifier dans l'environnement du projet.
