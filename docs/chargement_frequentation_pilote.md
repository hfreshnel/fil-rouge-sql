# RIVEO — Import pilote de fréquentation

Exécuter depuis la racine du projet, environnement virtuel activé :

```powershell
python -m chargement.load_frequentation_pilote
```

Préconditions : base `metropole`, GTFS 25903, calendrier importé, référentiel véhicules importé, dataset final et son rapport qualité disponibles. Le programme charge uniquement les 7 premiers jours du dataset final (619 093 passages), dans la partition janvier 2024. Il ne crée pas les autres partitions et ne charge pas encore l'historique complet. Les données de `public` et les anciennes tables de fréquentation horaire ne sont pas modifiées.

Stockage normalisé : `ridership_datasets` identifie le manifeste et le calendrier ; `passage_templates` associe l'indice de passage type au GTFS ; `ridership_passages` conserve date, dataset, passage type, modèle et montées. La vue `analytics.v_ridership_passages` restitue les onze champs Parquet et ajoute les identifiants de provenance, l'instant absolu et la nature synthétique. Le tri binaire C en UTF-8 reproduit le classement Python des identifiants. Le chargeur vérifie les jointures et les valeurs avant insertion, puis les volumes après insertion. Une transaction unique protège le pilote ; une relance identique ne duplique pas les passages. La table historique `simulation.ridership_hourly` n'est pas utilisée. Les contraintes physiques de capacité et de calendrier sont contrôlées par le chargeur ; ne pas insérer directement dans la table sans appliquer les mêmes contrôles.

Le rapport affiche les octets de la partition et du référentiel de passages, index compris, pour dimensionner le chargement complet. Le chiffre ne comprend pas les journaux WAL, les fichiers temporaires ou la croissance du disque Docker. Mesurer l'espace disponible avant toute extension. Les fichiers Parquet restent la source de référence. Aucun historique réel de montées n'est revendiqué.

Le code a été compilé syntaxiquement ; le test d'intégration PostgreSQL et Parquet doit être effectué dans l'environnement local du projet.
