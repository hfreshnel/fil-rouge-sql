# RIVEO — 11.12 Orchestration incrémentale (pilote borné)

Prérequis : étapes 11.7, 11.9, 11.10 installées, base `metropole` disponible,
GTFS 25903 chargé, `.env` local, environnement virtuel et dépendances existants.
Le patch remplace uniquement `transform/clean_astuce_realtime.py` pour ajouter
un argument optionnel `content` à `run`. La commande historique `--date`
continue de transformer la journée entière. Les formats, clés et versions
existants ne changent pas. Aucun changement de schéma SQL.

Depuis la racine du projet, en PowerShell :

```powershell
python -m pytest tests/test_run_astuce_realtime.py tests/test_clean_astuce_realtime.py tests/test_load_astuce_realtime.py tests/test_astuce_realtime_collector.py -q
python -m etl.run_astuce_realtime --replay-only
python -m etl.run_astuce_realtime --cycles 1
python -m etl.run_astuce_realtime --cycles 6
```

Valider chaque commande avant la suivante. `--replay-only` ne contacte pas les
API. Au premier lancement, le checkpoint est absent : les 12 lignes de journal
existantes (si aucune collecte supplémentaire) sont relues par lots de 6, mais
les observations déjà présentes ne sont pas réinsérées. Deuxième replay sans
nouveau journal : zéro collecte et zéro lot. La commande par défaut effectue
un cycle. Six cycles : 20 requêtes prévues (6 au premier, 2 aux quatre suivants,
6 au dernier), espacées au minimum de 60 s pour les positions et 300 s pour
les autres flux d'une même exécution. Les traitements et appels réseau peuvent
allonger la durée. Ne pas relancer en boucle le mode un cycle (les fréquences
ne persistent pas entre processus). Ctrl+C interrompt l'exécution ; la reprise
se fait au dernier checkpoint confirmé.

## Reprise et traçabilité

- `data/astuce/realtime/state/pipeline_checkpoint.json` : offsets en octets
  par jour UTC, empreinte du préfixe traité, dernier lot. Ecriture atomique.
- Avancement seulement après retour réussi du chargeur transactionnel et
  vérification du lot et des volumes. Une coupure après le COMMIT mais avant
  le checkpoint peut rejouer le lot sans dupliquer les lignes.
- Les journaux sont relus pour vérifier l'intégrité de leur préfixe, mais seules
  les nouvelles lignes sont décodées et transformées. Le premier rejeu peut
  créer des lots CLEANED supplémentaires, distincts des lots journaliers.
- Les mêmes archives peuvent être décodées à nouveau si référencées dans des
  lots différents. La déduplication PostgreSQL empêche de dupliquer leurs
  observations. Les métadonnées de chaque collecte restent distinctes.
- Le verrou OS empêche deux orchestrateurs locaux sur la même racine. Ne pas
  lancer simultanément les commandes manuelles de collecte/transformation.
- Un journal tronqué, modifié ou partiellement écrit bloque la reprise pour
  éviter une perte silencieuse. Ne pas supprimer le checkpoint pour contourner
  ce contrôle. Un changement de version GTFS doit faire l'objet d'une migration
  du suivi. Le GTFS est mis en cache en mémoire durant une exécution bornée.
- En cas d'erreur HTTP, le collecteur journalise l'erreur, les métadonnées
  sont importées, les autres sources continuent ; code retour final non nul.
  En cas d'erreur de transformation/chargement, arrêt immédiat et reprise.

## Limites du pilote

Aucune suppression des archives, journaux, fichiers Parquet ou lignes SQL.
Arrêt préventif sous 15 Gio libres sur le disque du projet (ne mesure pas un
éventuel disque Docker distinct). Pas d'installation de tâche Windows ni de
service permanent. Maximum 60 cycles par lancement. Une politique de rétention
coordonnée et la mesure de la croissance des tables/index/WAL sont requises
avant une exécution continue. Les flux sont des observations de publication,
non des comptages réels des voyageurs ni des passages effectivement réalisés.
