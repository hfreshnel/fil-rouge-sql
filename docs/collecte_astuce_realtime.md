# RIVEO — Collecte GTFS-RT brute (pilote)

Depuis la racine du projet, environnement virtuel active :

```powershell
python -m pip install requests gtfs-realtime-bindings
python -m collecte.astuce_realtime_collector
python -m collecte.astuce_realtime_collector --cycles 3 --interval 60
```

Une execution par defaut effectue six requetes puis s'arrete. Le test de trois cycles est borne, et ne constitue pas encore le planificateur de production. Une pause minimale de 60 secondes est imposee entre cycles. Ne pas lancer deux instances simultanement sur le meme dossier.

- `data/astuce/realtime/raw/<source>/<prefixe_sha256>/<sha256>.pb.gz` : octets originaux compresses sans perte, deduplication par source et SHA-256. Les reponses HTTP valides mais indecodables sont egalement conservees, marquees en erreur dans le journal.
- `data/astuce/realtime/journal/YYYY-MM-DD.jsonl` : une ligne par tentative, y compris les flux vides et les doublons, horodatage UTC de collecte, horodatage source et age lorsque disponibles, tailles, chemin, statut HTTP et statut de validation.
- Aucun acces PostgreSQL, aucune suppression, aucun changement de la simulation. Les ecarts entre GTFS statique et temps reel seront traites dans l'etape de transformation.
- Une alerte ancienne n'est pas necessairement expiree : sa periode de validite doit etre interpretee ensuite. Les horaires actualises ne sont pas des comptages de voyageurs.
- Limite de 10 Mio par reponse et arret preventif si moins de 15 Gio sont libres sur le disque cible. Le pilote ne met pas en oeuvre la retention automatique, les retries ou la cadence differenciee de production.

Tests locaux : `python -m pytest tests/test_astuce_realtime_collector.py -q`.
