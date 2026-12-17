# RIVEO — Étape 12.02 : présélection d'occurrences comparables

Pré-requis : module de l'étape 12.01 installé et opérationnel, dataset
synthétique validé (dataset 1). Ce patch ajoute un module et ses tests
sans remplacer le précédent.

L'exemple Mirage a donné 198 montées bus, 680 montées métro, mais zéro
semaine de référence disponible : on ne peut pas calculer son indice.
Ce résultat n'est pas une erreur. Ne pas remplacer les valeurs manquantes
par des zéros ni assouplir les filtres après avoir constaté le résultat.

```powershell
python -m pytest tests/test_selection_evenements_eligibles.py -q
python -m analyses.selection_evenements_eligibles --analyse-best
```

Le module présélectionne des occurrences de 0 à 8 heures, non annulées,
avec bus et métro dans le rayon GTFS de 800 m. La recherche est répartie
entre les mois et les communes pour éviter un échantillon limité aux
derniers jours. Par défaut, au plus 100 occurrences sont examinées.
Pour chacune, les quatre semaines précédentes sont testées avec la même
fonction de distance, les mêmes fenêtres et critères de couverture que
le module d'analyse. Une occurrence candidate doit avoir au minimum deux
références potentiellement disponibles et aucune occurrence concurrente
dans sa fenêtre observée. Le classement s'effectue par nombre de semaines
de référence, puis récence, puis UID. Il ne consulte pas les montées
simulées. La présence effective de passages pour chaque mode est vérifiée
seulement lors de l'analyse du cas sélectionné.

Le paramètre --analyse-best analyse le premier candidat en lecture seule.
Sans ce paramètre, la commande liste uniquement les candidats.
On peut modifier la période et le volume de sélection :

```powershell
python -m analyses.selection_evenements_eligibles --scan-limit 200 --analyse-best
python -m analyses.selection_evenements_eligibles --start 2025-01-01 --end 2025-12-31 --analyse-best
```

Un résultat vide signale l'absence de candidat dans l'échantillon testé,
pas dans toute la base. Le nombre 2 est la règle de robustesse exploratoire
du PoC ; --min-reference 4 applique un critère plus strict.
Cette présélection ne constitue pas un échantillon représentatif de
tous les événements. Un indice ne démontre aucun effet causal réel,
puisque les montées sont synthétiques et l'effet événement a été injecté
dans le générateur. Aucune donnée n'est supprimée ni modifiée.

Six tests Python ont réussi localement (calcul des semaines admissibles,
exclusion des conflits, classement indépendant du résultat et forme de la
requête SQL). L'intégration SQL doit être validée sur la base de l'utilisateur.
