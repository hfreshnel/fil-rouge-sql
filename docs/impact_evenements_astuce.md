# RIVEO — Étape 12.01 : analyse pilote d'une occurrence

Étapes 10 et 11.14 validées. La base metropole contient le dataset synthétique
complet (dataset_id=1), les 6186 événements OpenAgenda et le GTFS 25903.
Aucune migration, index, table, purge ou collecte n'est déclenchée par ce
module. Les requêtes utilisent une transaction PostgreSQL READ ONLY.

## Utilisation

Depuis PowerShell à la racine du projet, venv activée :

```powershell
python -m pytest tests/test_impact_evenements_astuce.py -q
python -m analyses.impact_evenements_astuce
```

La commande liste jusqu'à 12 occurrences éligibles, parmi les 200 occurrences
récentes de 0 à 8 heures, dont le lieu est géolocalisé et dont la date est
assez éloignée des bornes du dataset. Les événements annulés sont exclus.
Elle affiche les identifiants, dates et nombres de points d'arrêt bus/métro
GTFS dans un rayon de 800 m. Elle privilégie les candidats avec métro.
Il s'agit de couverture du référentiel statique, pas d'une preuve de service.

Pour rechercher une autre période :

```powershell
python -m analyses.impact_evenements_astuce --start 2025-01-01 --end 2025-12-31
```

Choisir ensuite une ligne réelle du résultat et remplacer les valeurs ci-dessous
par les valeurs exactes de event_uid et begin_ts (exemple de syntaxe uniquement) :

```powershell
python -m analyses.impact_evenements_astuce --event-uid ID --begin "HORODATAGE"
```

Sans --begin, si plusieurs occurrences existent pour l'UID, le programme
propose leurs horodatages. --begin doit contenir son fuseau horaire.
--dataset-id permet de sélectionner un autre jeu synthétique validé.

## Méthode de calcul

1. Zone géographique : points d'arrêt GTFS situés à 800 m du lieu de
   l'événement. Les stations parentes ne sont pas comptées comme arrêts
   desservis supplémentaires.
2. Fenêtre observée : une heure avant le début jusqu'à une heure après la
   fin, demi-ouverte. Les fenêtres des quatre semaines précédentes sont
   translatées de 7, 14, 21, 28 jours en heure civile de Paris.
3. Une référence est exclue si une autre occurrence non annulée dans sa
   fenêtre élargie partage au moins un arrêt avec la zone, si la durée
   diffère (changement d'heure), ou si sa période n'est pas entièrement
   couverte par le dataset. Le nombre d'autres occurrences de la fenêtre
   observée est également signalé.
4. Filtrage via les dates de service (partitionnement mensuel), puis via les
   instants GTFS exacts calculés par la vue analytics.v_ridership_passages.
   Les horaires après minuit sont pris en compte en élargissant la plage
   de dates de service. Aucun balayage volontaire de trois années entières.
5. Pour chaque mode, somme des montées simulées de cette fenêtre, divisée
   par la moyenne de ses semaines de référence exploitables. Une semaine
   sans passage planifié pour ce mode n'est pas assimilée à zéro montée.
   Une référence nulle produit un indice NULL, jamais une division par zéro.
6. L'indice des montées par passage compare également les montées moyennes
   par passage (somme montées / somme passages), afin de tenir compte des
   différences de desserte. Le résultat est exploratoire si moins de deux
   semaines sont disponibles (statut reference_insuffisante).

Un indice 1,20 correspond à 20 % de montées simulées de plus que la
référence, et non à 20 % de personnes présentes en plus. Les montées ne sont
pas des personnes uniques. La demande synthétique a déjà été influencée
par une partie des événements (effet injecté autour de la fin de
l'occurrence). La démonstration vérifie donc une chaîne de traitement,
et non une causalité empirique. Les événements peuvent aussi se chevaucher
dans la zone observée ; l'indice n'attribue pas la variation à un événement
particulier.

Le module suppose que le dataset sélectionné a été entièrement chargé et
validé, comme le dataset 1 dans le pilote. Il ne refait pas le contrôle des
121 millions de données. Le premier lancement ne lit pas la table de
fréquentation ; il liste seulement les événements et les arrêts. Le
second lancement ne lit que les partitions/jours nécessaires au cas pilote.
Le réseau historique est reconstitué à partir du GTFS de décembre 2026.

Les 10 tests Python ont réussi sur les fixtures locales. L'exécution des
requêtes PostgreSQL doit être vérifiée sur l'instance de l'utilisateur.
La collecte temps réel est distincte ; elle n'a pas fourni de mesures de
montées. Les agrégats temps réel et les comptages vélos réels ne sont pas
fusionnés avec les montées fictives par cette étape.
