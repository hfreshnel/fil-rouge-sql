# RIVEO — Étape 12.03 : traitement par lot des indices d'impact

Pré-requis : module 12.01 opérationnel, dataset 1 intégralement chargé et
validé, GTFS 25903, base PostgreSQL 17 metropole. Le fichier
analyses/selection_pilote_astuce.json reprend les huit occurrences exactes
du rapport de présélection 12.02 du 17 décembre 2026 (UID et débuts).
Le lot ne filtre jamais sur la valeur des indices et ne remplace aucun
module déjà installé.

## Exécuter

Depuis la racine du projet, en PowerShell :

```powershell
python -m pytest tests/test_batch_impact_astuce.py -q
python -m analyses.batch_impact_astuce
```

Huit analyses seront recalculées sur une transaction de lecture cohérente.
Des messages indiquent leur progression. La durée dépend des partitions
et des ressources PostgreSQL. Le seuil de 15 Gio libres sur le disque du
projet est contrôlé. Dans une seconde transaction, les résultats complets
sont sauvegardés dans analytics. Le programme peut être lancé avec
--dry-run pour calculer sans enregistrer. Éviter les modifications
manuelles simultanées des événements et du dataset pendant l'exécution.

Le rapport final doit afficher 8 occurrences, 24 lignes d'indicateurs
(BUS, METRO et TOTAL pour chacune) et 120 lignes de fenêtres (5 × 3 × 8).
Un indice manquant reste NULL; toutes les occurrences restent conservées.

Lancer une deuxième fois :

```powershell
python -m analyses.batch_impact_astuce
```

Si le résultat est identique, le run_id doit rester le même, nouveau_lot
doit être false et occurrences_nouvelles=0. Si les données ont changé et
que les rapports diffèrent, un nouveau run est créé. Aucun ancien run
n'est supprimé.

## Modèle PostgreSQL

Deux tables additives :
* analytics.astuce_impact_runs : dataset, version GTFS, sélection, méthode,
  empreintes des sources, hash des résultats, date d'enregistrement.
* analytics.astuce_impact_occurrences : une occurrence par run et rapport
  JSONB immuable par le chargeur. Le rapport contient les cinq fenêtres,
  mesures, états et indicateurs.

Deux vues SQL typées :
* analytics.v_astuce_event_impact : indicateurs par occurrence et mode.
* analytics.v_astuce_event_windows : fenêtres et mesures par occurrence,
  semaine et mode.

La clé logique inclut run_id : pour le tableau de bord, filtrer le run
choisi, sans additionner les résultats de plusieurs runs. L'empreinte
SHA-256 inclut la version de méthode, la sélection canonique, les sources
et les rapports. Le chargeur vérifie les contenus stockés et les volumes
des vues dans la même transaction d'écriture. Tout conflit ou erreur avant
validation annule le lot. Il ne refait pas la validation intégrale des
121 millions de lignes, déjà réalisée en étape 10.

## DBeaver

```sql
SELECT run_id,created_at,dataset_id,gtfs_version,event_count
FROM analytics.astuce_impact_runs
ORDER BY run_id DESC;
```

```sql
SELECT titre,mode_transport,montees_simulees_observees,
       montees_simulees_reference,semaines_reference_valides,
       indice_montees,variation_pct,statut_indice
FROM analytics.v_astuce_event_impact
WHERE run_id=(SELECT max(run_id) FROM analytics.astuce_impact_runs)
ORDER BY event_uid,begin_ts,mode_transport;
```

Les résultats TOTAL ne sont pas la moyenne des indices BUS/METRO. Pour
chaque fenêtre, on additionne les deux volumes seulement si les deux
modes ont au moins un passage planifié et des mesures. Le total de
référence est la moyenne des totaux calculables sur les mêmes semaines.
Sur le pilote TRUST, les montées combinées sont 458 contre 423,75,
soit +8,08 %. Les volumes d'autres événements ne sont pas connus avant
exécution. Une référence insuffisante est signalée; ne pas classer ces
indices comme preuves robustes.

La population réelle, les usagers uniques et l'effet causal réel ne sont
pas mesurés. L'échantillon de huit événements présélectionnés n'est pas
représentatif de tous les événements. La fréquentation et l'influence
événementielle sont synthétiques. Le stockage temps réel et les données de
vélo restent indépendants. Aucun mécanisme de purge n'est ajouté.

Les 8 tests locaux passent (sélection, total, références manquantes,
empreinte et rapport). Les vues, transactions et l'idempotence réelle
doivent être vérifiées sur PostgreSQL avec les deux lancements.
