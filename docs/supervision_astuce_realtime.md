# RIVEO — Test d'endurance et supervision de la collecte ASTUCE

Ce module réutilise la chaîne GTFS-RT existante (étapes 11.07 à 11.14).
Il ne touche ni aux 121 626 745 passages de fréquentation synthétiques ni
aux tables d'événements. Il ne modifie aucun module antérieur.

## Exécuter depuis la racine du projet

Le conteneur PostgreSQL m1iadata-pg doit fonctionner et le fichier .env
doit déjà permettre de se connecter à la base metropole. Activer .venv.

    python -m pytest tests/test_supervise_astuce_realtime.py -q
    python -m etl.supervise_astuce_realtime --cycles 6

Le test de 6 cycles dure environ 5 minutes, plus les audits, la transformation
et le chargement. Les deux sources de positions sont sollicitées toutes les
minutes et les quatre autres toutes les cinq minutes : 20 requêtes attendues.
Si une collecte vient d'être faite, une attente initiale jusqu'à cinq minutes
respecte les intervalles définis dans le projet.

Après validation, augmenter progressivement la durée :

    python -m etl.supervise_astuce_realtime --cycles 15
    python -m etl.supervise_astuce_realtime --cycles 60

Ne pas exécuter d'autres collecteurs, orchestrateurs, agrégateurs, scripts de
purge ou audits manuels en parallèle du superviseur. Chaque phase prend le
verrou existant, et le superviseur utilise un verrou distinct pour empêcher
un deuxième superviseur de démarrer. Les intervalles entre exécutions ne
sont garantis que pour les lancements par ce superviseur, sans autre client
local. Une horloge UTC correcte est indispensable.

## Séquence

1. Vérifier la disponibilité du disque du projet (minimum 15 Gio).
2. Rejouer les journaux non confirmés, sans requête HTTP.
3. Auditer en lecture seule les journaux, archives, lots et tables SQL.
4. Collecter, transformer et charger à la cadence de l'orchestrateur,
   avec un nombre borné de cycles et des délais totaux maximum.
5. Contrôler le nombre attendu de requêtes, les confirmations, les statuts
   et la croissance des métadonnées SQL par rapport aux journaux.
6. Agréger les archives non encore traitées (500 maximum) et contrôler
   la cohérence entre le registre, les détails et les agrégats. Si davantage
   d'archives restent, le test n'est pas validé : traiter le retard séparément
   avant de relancer.
7. Écrire un rapport dans
   data/astuce/realtime/monitoring/<date_UTC>_<identifiant>/rapport.json,
   avec un JSON détaillé par phase.

Un flux vide est accepté : ce n'est pas une panne HTTP ou protobuf.
Les âges des flux sont consignés, sans imposer de seuil de fraîcheur non
validé. Une même alerte peut être maintenue longtemps par l'exploitant.
Le nombre de lignes SQL n'est pas le nombre de véhicules uniques et
les flux officiels consultés ne fournissent pas de comptage de voyageurs.

## Critères de validation

- Tous les cycles et toutes les requêtes attendues terminés.
- Aucune erreur de collecte ou de chargement.
- Journaux confirmés, pas de collectes en attente ni d'anomalie bloquante.
- Écart nul entre le nombre de collectes réalisées, le nombre de nouvelles
  collectes confirmées et les nouvelles lignes de collection_metadata.
- Agrégats conformes, aucune archive admissible restante.
- Code de sortie 0 et statut test_valide.

Le rapport indique la taille RAW, CLEANED et SQL avant/après, et le volume
libre du disque du projet. Les tailles PostgreSQL sont des tailles physiques
de relations ; elles ne mesurent pas la taille totale du disque virtuel Docker.
Les délais de connexion PostgreSQL sont bornés par défaut à 15 secondes
(via PGCONNECT_TIMEOUT, sauf si une valeur explicite du DSN prévaut).
Les délais globaux des phases sont également bornés.

En cas d'erreur, absence de confirmation, espace insuffisant, désaccord des
volumes ou interruption, le test ne sera pas validé. Les détails d'exception
non structurés ne sont pas archivés pour limiter l'exposition accidentelle
de secrets. Le superviseur n'effectue aucune purge, ne masque pas l'échec,
ne démarre pas de collecte permanente et n'effectue pas de relance infinie.

Ctrl+C permet d'arrêter le test. Le prochain lancement reprend les journaux
existants grâce au checkpoint ; effectuer l'audit avant toute manipulation.
Une coupure brutale pendant l'écriture d'un journal peut nécessiter un
diagnostic manuel (le pipeline refuse les journaux incomplets).

Les tests locaux utilisent des phases simulées et un véritable sous-processus
Python pour la lecture JSON. La validation intégrée avec la base locale et
les véritables API reste à effectuer sur le poste du projet.
