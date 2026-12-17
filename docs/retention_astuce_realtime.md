# RIVEO — Étape 11.13 : audit de rétention (lecture seule)

Pré-requis : étape 11.12 installée, base `metropole` active, `.env`,
venv, GTFS 25903 et checkpoint existant. Ce patch ajoute trois fichiers ;
il ne remplace aucun module existant et ne crée aucune table.

Depuis la racine du projet, arrêter toute collecte/transformation/charge
manuelle ou orchestrée avant l'audit :

```powershell
python -m pytest tests/test_retention_astuce_realtime.py -q
python -m etl.retention_astuce_realtime
```

La commande ne contacte pas les API. Elle utilise le verrou local de
l'orchestrateur (fichier de verrou éventuellement créé), puis une transaction
PostgreSQL REPEATABLE READ, READ ONLY. Elle n'écrit ni ne supprime de données.
Les seuils sont réglables à titre de simulation :

```powershell
python -m etl.retention_astuce_realtime --raw-days 7 --cleaned-days 2 --sql-hours 48
```

## Interpréter le rapport

- `journaux` : contrôles des préfixes SHA-256, offsets, présence des derniers
  lots checkpointés dans PostgreSQL et du contenu exact des métadonnées des
  collectes confirmées. Les journaux et le checkpoint sont conservés.
- `raw` : inventaire des fichiers gzip, archives manquantes, archives non
  référencées (protégées), candidats indicatifs. L'âge utilise la collecte la
  plus récente entre le journal et PostgreSQL, pas l'horodatage du flux. Une
  archive référencée par une collecte en attente est protégée. Seuil 7 jours.
- `cleaned` : taille des lots, correspondance exacte du rapport avec le lot
  importé, vérification des empreintes des fichiers pour les lots anciens
  à étudier. Seuil 2 jours après importation.
- `postgresql` : nombre exact de lignes et taille totale (table et index)
  dans les six tables du schéma realtime. Seules les trois tables de détails
  (positions, mises à jour courses/arrêts) sont évaluées à 48 heures depuis
  la dernière collecte référencée, pour la version GTFS demandée. Les alertes,
  métadonnées et lots d'import sont conservés.
- `anomalies_bloquantes` : un checkpoint incohérent interrompt l'audit ;
  les collectes en attente, incohérences SQL, archives manquantes, lots
  non confirmés/invalides bloquent toute réflexion sur une purge.
  Un candidat est une estimation, jamais une autorisation de suppression.
- `purge_autorisee` est toujours false ; les compteurs de suppression sont
  toujours nuls. Aucun mode d'application n'existe dans ce script.

Les données simulées, GTFS statique, événements et vélos restent intacts.
Les chiffres de stockage SQL ne sont pas une estimation d'espace disque
immédiatement récupérable : PostgreSQL réutilise normalement l'espace libéré
et la taille du WAL et du volume Docker ne sont pas mesurées ici.

## Prochaine phase (non implémentée)

Concevoir les agrégats horaires durables par source, version et ligne/arrêt
(taux de correspondance GTFS, observations, délais publiés), conserver les
alertes et métadonnées, définir le traitement d'archives réutilisées et les
garanties de rejeu après archivage. Les GTFS-RT ne mesurent pas la fréquentation
des voyageurs. Valider le tout avant toute suppression réelle.

Tests unitaires sur fixtures locales : 9 réussis. L'intégration SQL doit
être contrôlée sur la base de l'utilisateur avec la commande ci-dessus.
