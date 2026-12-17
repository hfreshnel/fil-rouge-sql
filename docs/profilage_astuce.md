# Profilage des bus et du métro de Rouen

Le 15 décembre 2026, le [collecteur Astuce](astuce.md) a extrait neuf CSV du [GTFS officiel de la Métropole Rouen Normandie](https://transport.data.gouv.fr/resources/64973), version `25903`. Ce profil couvre les bus et le métro, après exclusion du ferry.

## Période couverte

Les **23 236 courses types** de `trips.csv` représentent **776 084 courses planifiées** après application du calendrier. Ainsi, une course type qui circule dix jours compte pour dix courses planifiées. Les 609 875 lignes de `stop_times.csv` indiquent les horaires aux arrêts des courses types, avant application du calendrier.

| Mode | Exploitant | Lignes | Courses types | Jours avec service | Dernier jour de service | Courses planifiées |
|---|---|---:|---:|---:|---|---:|
| Bus | TCAR | 92 | 15 910 | 257 | 29 août 2027 | 653 537 |
| Bus | TAE | 16 | 4 882 | 60 | 12 février 2027 | 27 294 |
| Bus | TNI | 2 | 322 | 235 | 7 août 2027 | 14 183 |
| Métro | TCAR | 1 | 2 122 | 187 | 20 juin 2027 | 81 070 |

Le premier jour de service des quatre groupes est le 15 décembre 2026. Pour chaque groupe, un jour compte dès qu'au moins une de ses lignes circule. Les dates de début et de fin de chaque ligne figurent dans `profil_lignes.csv`.

**Pour comparer deux lignes, limiter les calculs aux périodes couvertes par les deux calendriers.** Le flux annonce une validité du 2 décembre 2026 au 29 août 2027, mais aucune date de service du métro n'y figure après le 20 juin. L'offre au-delà de cette date est inconnue dans cette version. Le 1er mai 2027 est le seul jour sans service inscrit entre les deux dates extrêmes des services. Le fichier ne précise pas la raison de cette absence.

## Décisions à prendre en compte au nettoyage

| Constat sur les données extraites | Règle proposée |
|---|---|
| Cinq noms courts désignent chacun deux lignes. Il s'agit de `26`, `311`, `530`, `Filo'r Z2` et `Filo'r Z3`. | Conserver les 111 identifiants `route_id`. Par exemple, `TCAR:26` et `TNI:26` ont des parcours distincts. |
| Les 2 482 points d'arrêt se rattachent à 1 219 stations. 79 noms de station sont partagés et cinq paires de quais ont des coordonnées identiques. | Identifier chaque quai par `stop_id` et le regrouper avec sa station par `parent_station`. Éviter les fusions fondées sur le nom ou la position. |
| Huit courses passent deux fois au même arrêt. Par exemple, la course `TCAR:6242` dessert École J.-Y. Cousteau aux rangs 1 et 20. | Conserver ces deux passages. La clé de `stop_times` est le couple `(trip_id, stop_sequence)`. |
| Sur 239 courses types, 4 458 arrivées ont un horaire supérieur ou égal à `24:00:00`. Le maximum atteint `28:58:00`. | Conserver l'heure GTFS et calculer un décalage depuis le début du jour de service. `28:58:00` représente 4 h 58 le lendemain. |
| Pour 55 955 passages, l'arrivée coïncide avec le départ de l'arrêt précédent. | Conserver ces passages et écarter les durées nulles des calculs de vitesse. |
| Le libellé de `TNI:26` contient un saut de ligne et celui de `TAE:100` des espaces consécutifs. | Utiliser un lecteur CSV qui respecte les champs entre guillemets. Uniformiser les espaces dans les libellés à l'étape du nettoyage. |
| Les 5 131 correspondances ont le type `0` et aucune durée minimale renseignée. Les 609 875 horaires n'indiquent ni `timepoint` ni `shape_dist_traveled`. | Garder les champs absents à `NULL`. Une durée de correspondance inconnue ne vaut pas zéro. |
| Les 55 services sont décrits exclusivement par les 1 876 entrées de `calendar_dates.csv`. | Appliquer les dates par `service_id`. Éviter de supposer qu'une course circule tous les jours entre sa première et sa dernière date. |

Les règles relatives aux horaires et aux passages répétés suivent la [spécification GTFS Schedule](https://gtfs.org/documentation/schedule/reference/#stop_timestxt).

## Contrôles effectués

- Les volumes des neuf CSV concordent avec le rapport d'extraction. Aucune ligne strictement dupliquée, aucune clé testée vide ou dupliquée et aucune référence invalide parmi les neuf relations contrôlées.
- Aucun horaire illisible, départ avant l'arrivée au même arrêt ou arrivée antérieure au départ précédent. Chaque course dessert au moins deux points successifs.
- Les 3 701 enregistrements d'arrêt et les 41 132 points de tracé possèdent des coordonnées valides dans le rectangle utilisé par le projet. Ce contrôle géographique reste approximatif.
- Une seconde vérification SQL en mémoire a confirmé, pour les 111 lignes, les nombres de courses, de jours de service, d'horaires et de points d'arrêt, ainsi que les dates extrêmes.

## Reproduire le profilage

Depuis la racine du dépôt, après extraction, lancer le [script de profilage](../chargement/profilage_astuce.py) avec l'environnement Python du projet.

```powershell
python -m chargement.profilage_astuce --input data/astuce/bus_metro/astuce_gtfs_2026-12-15
```

Sans `--input`, le script choisit le dossier dont le rapport d'extraction a été modifié le plus récemment. Il travaille hors ligne et écrit deux fichiers sous `data/astuce/profilage/<nom de l'extraction>/`.

- `profil_lignes.csv` contient une ligne par `route_id`, avec les volumes et la couverture temporelle.
- `rapport_profilage.json` détaille les champs vides, les valeurs distinctes, les doublons, les liens entre fichiers, la géographie et les horaires.

Les volumes décrivent l'offre publiée. Mesurer les courses effectivement réalisées, les retards ou la fréquentation des voyageurs demande des observations complémentaires.
