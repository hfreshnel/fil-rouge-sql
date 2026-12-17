# RIVEO · Étape 4 · Modèle PostgreSQL du réseau Astuce

La [migration PostgreSQL 17](../sql/fr_04_transport_schema.sql) prépare l'accueil des [11 Parquet de l'étape 3](nettoyage_astuce.md). Elle crée les structures en une transaction. Elle ne charge aucune donnée et ne lance aucune simulation.

## Origine et sens des données

| Emplacement | Nature | Interprétation |
|---|---|---|
| `public.events`, `public.event_occurrences`, `public.venues` | Agenda et lieux existants | Événements publiés et dates annoncées |
| `public.counts_hourly` | Mesures vélo réelles | Passages enregistrés par les compteurs |
| `transport` | `official_reference` | Réseau officiel, libellés, coordonnées et tracés, avec attributs dérivés |
| `transport` | `scheduled` | Courses et passages théoriques déduits des horaires publiés |
| `simulation.service_dates` | `simulated_schedule` | Jours de circulation reconstruits pour le PoC |
| `simulation.ridership_hourly`, `analytics.v_ridership_hourly` | `synthetic` et `is_synthetic = true` | Futures montées et descentes simulées |

Le GTFS ne mesure ni la circulation effective des véhicules ni la fréquentation des voyageurs. Dans la version `25903`, les services extraits commencent le 15 décembre 2026. Le métro est couvert jusqu'au 20 juin 2027, certaines lignes de bus jusqu'au 29 août 2027.

**Limite historique.** Appliquer ce réseau à la période du 1er janvier 2024 à la date d'exécution suppose de reconstruire les horaires et la desserte. À la date du lot, la borne de fin du PoC est le 15 décembre 2026. Une ligne ouverte en cours de période, par exemple T5, impose une hypothèse explicite sur ses dates de présence. Conserver cette hypothèse dans les paramètres de simulation. Une fréquentation simulée ne permet pas de conclure à un effet réel des événements.

## Relations principales

```mermaid
flowchart LR
    subgraph transport
        feeds --> agencies --> routes --> trips
        feeds --> stops --> stop_times
        trips --> stop_times
        feeds --> services --> trips
        services --> dates["service_dates"]
        feeds --> shape_ids --> shapes
        shape_ids --> trips
        stops --> transfers
        routes --> line_calendar
        routes --> service_profiles
        stops --> service_profiles
        services --> service_profiles
        stops --> venue_stops
    end
    subgraph simulation
        runs --> projection["service_dates"] --> ridership_hourly
    end
    feeds --> runs
    dates --> projection
    service_profiles --> ridership_hourly
    ridership_hourly --> vue["analytics.v_ridership_hourly"]
    lieux["public.venues"] --> venue_stops
```

Les identifiants GTFS restent en texte. Les clés étrangères intègrent `gtfs_version` pour séparer les versions, même lorsque les mêmes identifiants réapparaissent. Les clés `platform_id` et `parent_id` sont calculées par PostgreSQL. Un passage et un rattachement géographique doivent viser un quai. La station parente sert au regroupement.

Une course qui revient sur un quai conserve tous ses passages grâce à `(gtfs_version, trip_id, stop_sequence)`. Le calendrier par ligne compte la course une seule fois par date active. Les profils horaires distinguent le nombre de passages au quai (`scheduled_calls`) du nombre de courses distinctes (`scheduled_trips`).

La fonction `transport.service_instant(jour, secondes)` reprend la convention du nettoyage, midi local en Europe/Paris moins douze heures écoulées, puis ajout des secondes GTFS. Le 15 décembre 2026, `28:58:00` correspond au 16 décembre à 04 h 58 à Rouen. Les instants sont stockés en `timestamptz`. Conserver le jour de service pour reconstituer les heures de nuit et identifier la source.

## Chargement de l'étape 5

Sur une base RIVEO contenant déjà `public.venues`, appliquer uniquement `sql/fr_04_transport_schema.sql` avec arrêt à la première erreur. **Ne pas rejouer le script 01 sur une base peuplée**, car il supprime les tables historiques. La migration 04 peut être rejouée sur les objets de même définition. Elle ne corrige pas de schéma préexistant divergent.

Le [chargeur de l'étape 5](chargement_astuce.md) vérifie le statut `succes`, la valeur `simulation = false`, la version, les empreintes des sources et les volumes du rapport. En cas de version déjà enregistrée, le chargeur compare le SHA-256 du ZIP. Un contenu différent sous une même version bloque le chargement pour éviter tout mélange.

| Ordre | Source | Destination et règle |
|---|---|---|
| 1 | `feed_info.parquet` et `cleaning_report.json` | `transport.feeds` avec `archive`, `sha256`, `url_collecteur` dans `source_archive`, `source_sha256`, `source_url` |
| 2 | `agencies`, `routes`, `stops` | Tables du même nom. Le lien du quai à sa station parente est vérifié à la validation de la transaction |
| 3 | Clés distinctes de `shapes`, puis `shapes` et `transfers` | `transport.shape_ids`, points des tracés et correspondances |
| 4 | Clés distinctes de `service_dates`, puis `service_dates` | `transport.services` et calendrier officiel |
| 5 | `trips`, puis `stop_times` | Courses types et passages |
| 6 | `service_profiles`, `line_calendar` | Profils horaires et calendriers quotidiens par ligne |

Après contrôle du chargement, la fonction existante `public.distance_m` permettra de calculer `transport.venue_stops` pour les lieux géolocalisés. Ce lien est indépendant de `public.event_zone`, que le [calcul de l'indice vélo](../sql/fr_03_indice.sql) vide et reconstruit. Le choix du rayon de proximité bus et métro reste ouvert.

## Préparer la simulation et les indicateurs

Chaque exécution conserve une version GTFS, un scénario, une graine, la version du générateur, ses paramètres et une période de jours de service. Utiliser `daterange(debut, fin, '[]')` pour inclure les deux dates. Le champ `historical_network_reconstructed` doit rester vrai. Chaque jour projeté doit appartenir à cette période et renvoyer à une date active du service dans le flux source.

Chaque ligne de fréquentation doit correspondre à un profil horaire du réseau pour le service, la ligne, le sens et le quai concernés. Le futur générateur devra aussi respecter les restrictions de montée et de descente et contrôler la cohérence des volumes. La vue `analytics.v_ridership_hourly` regroupe les services qui se chevauchent sans mélanger les simulations. Elle expose l'offre associée aux seuls créneaux simulés. Pour le total des courses publiées d'une ligne, utiliser `transport.line_calendar`.

Pour le futur indice, filtrer sur un seul `simulation_id`, traiter séparément chaque mode et distinguer une absence de données d'un zéro explicite. Les montées et descentes comptent des mouvements. Les additionner ne donne pas un nombre de voyageurs uniques. Le rapprochement avec les mesures vélo devra signaler la composante synthétique dans tout résultat multimodal.

## Vérification en base jetable

Les [tests d'intégration](../tests/test_transport_schema.py) nécessitent Docker et l'image locale `postgres:17`. Ils n'utilisent ni `PG_DSN`, ni port publié, ni montage du projet. Les conteneurs sont temporaires et isolés du réseau. Les [cas de simulation](../tests/transport_controles.sql) s'exécutent sur un mini-réseau de test, dans une transaction annulée.

Depuis la racine du dépôt, dans l'environnement Python du projet, exécuter les deux tests avec le lot local.

```powershell
$env:RIVEO_TEST_POSTGRES = '1'
$env:RIVEO_TEST_PARQUET = 'data/astuce/cleaned/astuce_gtfs_2026-12-15'
python -m pytest -q tests/test_transport_schema.py
```

Sans `RIVEO_TEST_PARQUET`, seul le mini-réseau est testé. Sans `RIVEO_TEST_POSTGRES=1`, les deux tests Docker sont ignorés.

Sur le lot `25903`, les contrôles vérifient les 11 volumes, 609 875 passages, dont 4 458 arrivées à partir de 24 h, et 776 084 courses planifiées. Les courses sont recalculées par ligne et par jour à partir des services actifs. La migration est appliquée deux fois, avant et après le chargement d'essai. Un événement témoin conserve un indice vélo de 2,00, avec 60 passages pour une référence de 30 sur quatre semaines.
