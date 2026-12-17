# RIVEO — Import de la fréquentation complète

Le pilote doit avoir réussi dans `metropole`. Le chargeur utilise le même dataset identifié par le SHA-256 du manifeste final, et les mêmes référentiels. Les observations déjà importées sont comparées aux fichiers source et ne sont pas dupliquées. Aucune suppression, aucune modification des tables `public`.

## Exécution

```powershell
python -m chargement.load_frequentation --start-month 2024-01 --end-month 2024-01
python -m chargement.load_frequentation
```

La première commande permet de confirmer janvier seul. La seconde relit les 36 partitions, vérifie aussi janvier déjà chargé et produit un rapport global. On peut sélectionner une plage de mois pour une reprise partielle. Chaque mois est une transaction indépendante; si une erreur survient, les mois déjà validés restent en base et le mois en cours est annulé. Relancer la commande complète permet de vérifier tous les mois sans doublons. Ne pas lancer deux imports en parallèle.

Les fichiers Parquet sont lus par groupe de lignes puis copiés en CSV dans une table temporaire PostgreSQL. Les 11 champs sont contrôlés contre les référentiels et le calendrier. Le rapport compare les nombres de passages et de montées aux fichiers et, pour les 36 mois, au manifeste. Il est enregistré dans `data/astuce/simulation/frequentation_transports/_rapport_import_2024-01_2026-12.json` pour la période complète.

Un seuil préventif de 15 Gio libres sur le disque du projet est contrôlé avant chaque mois; surveiller aussi le stockage Docker, qui peut être sur un autre disque ou soumis à une limite. Ne pas supprimer de volumes Docker. Le seuil ne garantit pas l'espace disponible pendant une transaction. Les données restent synthétiques.

Validation locale du code : syntaxe et bornes mensuelles testées; intégration PostgreSQL et lecture réelle des Parquet à tester chez l'utilisateur (dépendances indisponibles ici).
