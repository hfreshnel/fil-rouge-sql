# RIVEO · Étape 5 · Chargement PostgreSQL du GTFS Astuce

Le [chargeur](../chargement/load_gtfs.py) importe les 11 Parquet produits par le [nettoyage](nettoyage_astuce.md) et deux répertoires de clés distinctes. Les écritures de données portent uniquement sur le schéma `transport`. Le chargeur conserve les versions antérieures et ne modifie ni les comptages vélo, ni les événements, ni les calculs de l'indice existant.

## Vérifier les fichiers hors ligne

Depuis la racine du dépôt, activer l'environnement Python du projet et contrôler un lot précis.

```powershell
$lot = 'data/astuce/cleaned/astuce_gtfs_2026-12-15'
python -m chargement.load_gtfs --input $lot --check-only
```

Sans `--input`, le script choisit le répertoire du rapport de nettoyage le plus récemment modifié. Pour un chargement reproductible, préciser le lot.

Le contrôle exige la structure complète de l'étape 3 sous `data/astuce/`. Conserver le ZIP sous `raw/`, les CSV sous `bus_metro/<lot>/`, les Parquet et `cleaning_report.json` sous `cleaned/<lot>/`, ainsi que `quarantaine/<lot>/controle.json`. Le script compare le dernier contrôle au rapport pour détecter un ancien export resté en place après un échec.

Les contrôles portent sur les empreintes SHA-256 du ZIP et des CSV, l'empreinte du ZIP inscrite dans les métadonnées Parquet, les volumes, la version GTFS et la nature de chaque ligne. Les deux valeurs permises sont `official_reference` pour le référentiel et `scheduled` pour les horaires théoriques. Le résultat `fichiers_valides` ne nécessite aucune connexion à PostgreSQL.

## Identifier la base cible

Le chargeur lit `PG_DSN` dans l'environnement du processus, puis dans le fichier local `.env` si la variable est absente. Ne pas inscrire d'identifiants dans la commande ou les rapports. Si plusieurs serveurs utilisent le même port, confirmer la base et ses volumes avec une requête en lecture seule sur la connexion prévue.

```sql
SELECT current_database() AS base,
       (SELECT count(*) FROM public.events) AS evenements,
       (SELECT count(*) FROM public.counters) AS compteurs,
       (SELECT count(*) FROM public.counts_hourly) AS mesures_velo,
       to_regclass('public.v_indice_evenement') AS vue_indice;
```

Le jeu historique de référence comprend 6 186 événements, 35 compteurs et 1 059 766 mesures. Ces chiffres peuvent évoluer si le projet est actualisé. Le chargeur exige la présence de `public.venues`. Il ne crée jamais de base de données et ne lance pas le script 01, qui supprimerait des tables existantes.

## Importer puis vérifier une relance

Sur une base RIVEO identifiée, la première commande autorise la création du [modèle de l'étape 4](modele_transport.md) si `transport.feeds` est absent. La deuxième utilise le modèle déjà installé.

```powershell
python -m chargement.load_gtfs --input $lot --init-schema
python -m chargement.load_gtfs --input $lot
```

La migration 04, lorsqu'elle est nécessaire, et les chargements `COPY` partagent une seule transaction. Un verrou transactionnel sérialise les imports RIVEO. Les contrôles comparent les volumes des 13 tables, la somme des passages des profils, les arrivées après minuit, les courses recalculées pour chaque ligne et chaque date active, les bornes du calendrier et les totaux de l'offre. Une erreur annule la transaction.

| Résultat | Signification |
|---|---|
| `charge` | La nouvelle version a été importée et contrôlée |
| `deja_charge` | La même version et la même empreinte existent déjà. Les contrôles sont rejoués sans réinsérer les données |
| Code de sortie 1 | Échec de lecture, de connexion, de validation ou d'import. Un conflit de version ou une version incomplète en base bloque le chargement |

Le bilan JSON distingue les deux modes. Pour le retrouver par SQL, filtrer la version et compter les courses au niveau de la ligne et du jour.

```sql
SELECT r.mode, count(DISTINCT r.route_id) AS lignes,
       sum(c.scheduled_trips) AS courses_planifiees,
       min(c.service_date) AS premier_jour, max(c.service_date) AS dernier_jour
FROM transport.line_calendar c
JOIN transport.routes r USING (gtfs_version, route_id)
WHERE c.gtfs_version = '25903'
GROUP BY r.mode;
```

## Résultats de l'essai sur PostgreSQL 17

| Mode | Lignes | Courses planifiées | Dates de service |
|---|---:|---:|---|
| Bus | 110 | 695 014 | 15/12/2026 au 29/08/2027 |
| Métro | 1 | 81 070 | 15/12/2026 au 20/06/2027 |

L'essai sur une instance temporaire a aussi restitué 3 701 arrêts et stations, 23 236 courses types et 609 875 passages. Le bilan local de l'essai et de la restauration est conservé sous `data/astuce/postgres/astuce_gtfs_2026-12-15/import_verifie.json`. L'archive voisine `transport_25903.dump` contient uniquement les données GTFS, sans DDL ni rattachements aux lieux. Sa restauration a été vérifiée sur une seconde base temporaire avec la migration 04 déjà installée, en une transaction et avec les contraintes actives. Les fichiers de données restent hors Git.

**Ces volumes décrivent l'offre publiée.** Ils ne comptent aucun voyageur et ne reconstituent pas les années 2024 et 2025. Les projections historiques et les montées et descentes synthétiques relèvent des étapes suivantes, dans le schéma `simulation`.

## Tests

Les tests hors ligne sont inclus dans `python -m pytest -q`. Avec Docker et l'image locale `postgres:17`, les commandes suivantes ajoutent les tests d'intégration sur un mini-réseau et sur le lot complet.

```powershell
$env:RIVEO_TEST_POSTGRES = '1'
$env:RIVEO_TEST_PARQUET = 'data/astuce/cleaned/astuce_gtfs_2026-12-15'
python -m pytest -q tests/test_load_gtfs.py tests/test_transport_schema.py
```

Les [tests du chargeur](../tests/test_load_gtfs.py) créent des serveurs temporaires sur un port aléatoire limité à la boucle locale, avec un mot de passe éphémère. Ils ignorent `PG_DSN`. Ils vérifient notamment le refus d'un lot synthétique, les conflits de version, l'absence de doublons et l'annulation d'un import qui échoue au dernier contrôle.
