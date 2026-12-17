# Référentiel de capacités – RIVEO, étape 7

Le CSV conserve les valeurs de capacité, les sources et leur nature. Les places assises et debout sont additionnées sans ajouter les emplacements UFR. Les chiffres TC Infos décrivent des exemplaires, pas une homologation de toute la série. Les deux valeurs Ebusco sont des maxima constructeur, pas des capacités certifiées pour Rouen. Le Citadis est documenté par Alstom pour Rouen. Les trois profils génériques (navette 8, autocar 55, standard TAE 90) sont de simples hypothèses explicites, sans source de capacité réelle.

## Affectations

Les règles concernent le GTFS 25903. Les 111 lignes sont identifiées par route_id, jamais par leur seul nom. La date admissible est une borne du simulateur, pas la date de première mise en circulation d'un modèle; les véhicules anciens sont supposés disponibles depuis janvier 2024. Les Ebusco 12 m sont autorisés à partir de juin 2025 et les 18 m à partir d'octobre 2025 (bornes simplifiées, pas un inventaire exhaustif par exploitant). Sources complémentaires : https://tc-infos.fr/vehicule/82271 et https://tc-infos.fr/vehicule/94747. La T5 est ouverte à partir du 29 novembre 2025 et utilise les deux longueurs Ebusco, voir https://tc-infos.fr/reseau/21/ligne/35093. Les Filo'r et Astuce Pro reçoivent un profil navette hypothétique, pas une capacité mesurée. Les lignes TNI reçoivent le profil Crossway; les lignes scolaires, TAE et FAST ont des pools simplifiés. Le modèle ne reconstruit pas les livraisons, retraits, affectations ou rotations du parc par date. Le calendrier historique est inchangé : l'ouverture historique des autres lignes n'a pas été vérifiée.

`affecter_vehicule(route_id, trip_id, service_date, seed=42)` retourne un objet immuable, déterministe pour une course datée. Les modèles admissibles sont équiprobables (hypothèse, pas des parts de flotte observées). Utiliser la date de service, y compris pour les passages après minuit. Il ne s'agit pas d'un identifiant physique de véhicule. La fréquence des affectations et les contraintes de disponibilité du parc ne sont pas modélisées.

La fréquentation finale conserve les 11 champs convenus. La provenance des capacités reste consultable par jointure sur le nom du modèle dans le CSV; le manifeste de génération devra préciser que les affectations et les montées sont synthétiques. Ne pas interpréter les montées comme un taux d'occupation.

## Validation

Depuis la racine du dépôt : `python -m simulation.vehicules --routes data/astuce/bus_metro/astuce_gtfs_2026-12-15/routes.csv` puis `python -m pytest -q tests/test_vehicules.py`. Aucun chargement SQL ni génération de fréquentation à cette étape.
