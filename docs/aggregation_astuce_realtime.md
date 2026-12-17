# RIVEO — Étape 11.14 : agrégats horaires temps réel

Cette étape nécessite les étapes 11.12 (orchestrateur) et 11.13 (audit)
installées, PostgreSQL 17, une base metropole avec le GTFS 25903, et la
configuration PG_DSN habituelle. Elle ajoute deux tables et une vue dans
le schéma realtime ; aucune donnée existante n'est supprimée ou remplacée.

Arrêter les commandes manuelles de collecte, de transformation et de
chargement avant l'exécution. Depuis PowerShell à la racine du projet :

```powershell
python -m pytest tests/test_aggregate_astuce_realtime.py -q
python -m etl.aggregate_astuce_realtime
python -m etl.aggregate_astuce_realtime
```

Le premier lancement crée et remplit les agrégats, par lots limités à
100 nouvelles archives (réglable par --max-archives entre 1 et 500).
Relancer tant que archives_restantes est positif. En l'absence de nouvelle
collecte et si archives_restantes était zéro, le deuxième lancement doit
rapporter archives_nouvelles=0 et observations_nouvelles=0 pour les trois
catégories. Vérifier volumes_conformes=true.

Le rapport du pilote du 17/12/2026 indique 1 478 positions, 1 970
actualisations de course et 39 364 actualisations d'arrêt, soit 42 812
observations à agréger si aucune collecte supplémentaire n'est effectuée.
Les alertes et métadonnées sont conservées dans leurs tables originales.

## Grain et provenance

- Heure UTC de la première collecte de l'archive, et non l'heure réelle
  de passage ni l'heure prévue d'arrivée.
- Clé de groupe : transformation_version, gtfs_version, source, heure UTC,
  catégorie (position, course, passage), mode, route_id déclaré dans le flux,
  stop_id déclaré (NULL pour une course complète).
- Une observation = une ligne publiée dans une archive distincte.
  Une course/position peut être publiée plusieurs fois à des instants
  différents. Ce ne sont ni des véhicules uniques sur une heure ni des
  voyageurs ni des passages réellement effectués.
- Les données d'un même contenu source/SHA sont agrégées UNE seule fois
  pour cette version du référentiel et de transformation. Les archives
  vides sont enregistrées avec zéro observation.
- Les observations supprimées (is_deleted) sont comptées séparément et
  exclues des mesures de qualité et de délai. Les correspondances GTFS
  exactes (course et passage) sont comptées séparément. Les identifiants
  ou modes inconnus restent NULL ou inchangés.
- Les délais sont exprimés en secondes, séparément pour courses, arrivées
  et départs, avec compteurs et sommes. NULL signifie non publié ; zéro
  est un délai nul. Les délais négatifs sont conservés. Une moyenne globale
  se calcule via SUM(somme)/NULLIF(SUM(compteur),0), jamais en moyennant
  des moyennes. Les délais ne sont pas recalculés ni assimilés à des retards
  constatés.
- La vue realtime.v_hourly_metrics expose les moyennes et la provenance.

## Intégrité

Le checkpoint et le contenu des métadonnées confirmées sont vérifiés.
Le nombre de positions et mises à jour de course est comparé aux compteurs
du message d'origine. Le nombre de mises à jour d'arrêt est comparé à la
somme de stop_update_count des courses. La transaction PostgreSQL et le
verrou advisory du chargeur rendent atomiques l'enregistrement de l'archive
et l'ajout de sa contribution. Le total agrégé est confronté au registre
et aux détails présents. Si une collecte plus ancienne est chargée après
l'agrégation de la même archive, le programme s'arrête pour réconciliation.
Le script n'est pas conçu pour être exécuté après une purge des détails :
une évolution explicite est requise pour distinguer archives conservées
et déjà purgées.

## Contrôle DBeaver

```sql
SELECT kind, SUM(observations) AS observations,
       COUNT(*) AS groupes
FROM realtime.v_hourly_metrics
WHERE gtfs_version = '25903'
GROUP BY kind
ORDER BY kind;

SELECT hour_utc, mode_transport, route_id, stop_id,
       observations, arrival_delay_count, mean_arrival_delay_s
FROM realtime.v_hourly_metrics
WHERE kind='passage' AND arrival_delay_count>0
ORDER BY hour_utc DESC, observations DESC
LIMIT 20;
```

Aucune tâche périodique ni purge n'est installée. Les 10 tests Python de
calcul, contrôles et génération d'upsert ont réussi sur des fixtures
locales. L'intégration PostgreSQL et la véritable idempotence transactionnelle
doivent être vérifiées sur la base de l'utilisateur avec deux lancements.
