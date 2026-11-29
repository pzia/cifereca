# Core P1 #1741 — phases de rendu Bibliothèque/Récents (M2)

## Pourquoi et ce qui est effectivement mesuré

Le code produit `gui/library_render_controller.py` affiche déjà la durée
**synchrone totale** `render_library` / `render_recent` via
`UiPerfMonitor.record`. Ce lot ajoute une observation plus fine **uniquement
si** `ui_perf.enable_detailed_capture(True)` a été explicitement activé :

| Série `performance_report().stats` | Début → fin, horloge `perf_counter` | Limite |
| --- | --- | --- |
| `library.row_projection` | Entrée contrôleur → projection des lignes filtrées | Inclut création `BookListItem`, pas seulement Python pur |
| `library.facets` | Appel `_attach_row_facets` | Peut provoquer des callbacks synchrones |
| `library.model_update` | `library_page.show_rows` | Inclut `Gio.ListStore`, signaux/callbacks synchrones, **pas** la frame |
| `library.selection` | Restauration de sélection, éventuel détail vide | Dépend du contexte/sélection ; durée non toujours comparable |
| `recent.row_projection`, `recent.facets`, `recent.model_update` | Même découpage adapté à Récents | Pas d'étape de sélection dans ce contrôleur |

Ces durées sont **observées réellement** au moment de l'opération et non
extrapolées du benchmark `#1129`. Les points observés ne disent pas encore
si une frame a été compositée ou présentée à l'utilisateur. Ne pas les nommer
« latence à l'écran ». Les durées de phases sont disjointes par cette sonde,
mais les callbacks des sous-phases peuvent être inclus dans une autre étape ;
l'instrumentation et l'ordonnanceur ont leurs propres coûts. Les totaux
historiques demeurent indépendants ; **ne pas sommer les chronomètres pour
prouver la causalité ou un budget**.

## Politique de coût et de confidentialité

- **Capture inactive par défaut :** les deux horodatages historiques et leur
  rendu restent inchangés ; aucune allocation de séries de phase.
- **Activation explicite :** seuls les libellés techniques fermés, la durée et
  le mode `measurement_origin` du moniteur sont enregistrés. Aucune ligne,
  identité, titre, URL, provenance privée ou miniature n'est stockée.
- **Capacité/épuration :** réutilisation du budget maximal de
  `UiPerfMonitor.performance_report` et de son journal de détails opt-in.
- **Défaillance du moniteur :** ne bloque jamais la projection ni le rendu ;
  le chronométrage historique reste exécuté.
- **E2E / terrain :** injecter `measurement_origin="simulated"` aux essais
  synthétiques ; l'origine `observed` ne constitue pas à elle seule une
  preuve que la mesure vient d'une installation utilisateur.

## Recette / suite

Les tests headless comparent la séquence d'appels métier et le nombre de
lectures d'horloge sans capture, puis les phases exactes avec une horloge
injectée. Les tests E2E GTK d'intégration vérifient l'absence de régression
fonctionnelle, **pas** la latence jusqu'à la prochaine frame.

## Lot complémentaire : pauses de collecte Python pendant ListStore

Quand **et seulement quand** la capture détaillée est activée et que le
contrôleur utilise une page GTK native, `show_rows` est encadré par
`UiPerfMonitor.observe_gc("library"|"recent")`. Ce contexte installe
temporairement un callback `gc.callbacks`, relève les pauses Python
`gc_gen0`, `gc_gen1`, `gc_gen2` sur **le thread de la page uniquement**,
puis désinstalle le callback même en cas d'exception.

La durée correspond à `GC start → stop` mesurée par `perf_counter`,
à l'intérieur de **la seule phase `model_update`**. Ces pauses peuvent
être incluses dans `library.model_update` : **ne pas additionner** les
deux valeurs ni déduire automatiquement la causalité d'un ralentissement.
Une collection en dehors de l'intervalle, sur un autre thread, ou lorsque la
capture détaillée est inactive ne produit aucun échantillon de cette sonde.
Les tests de contrôleur simulent les données et la page GTK ; leurs résultats
ne sont pas des mesures utilisateur.

Les échantillons sont tamponnés **au plus `max_samples` fois** pendant
l'intervalle et transférés seulement après retrait du callback, pour ne
jamais prendre le verrou du moniteur ou formater du JSON depuis le GC.
L'export peut indiquer `gc_samples_dropped` si la borne locale a écrêté
une séquence. Les noms d'opération et de génération sont fixes, l'origine
est explicite, les timestamps relatifs correspondent à la collecte plutôt
qu'à sa publication ; aucun livre, chemin, compte, trace Python ni nom
d'objet collecté n'est enregistré. Le mode normal n'installe aucun hook GC.

Le protocole de terrain doit garder une comparaison capture OFF/ON et des
comptes d'échantillons suffisants ; cette sonde ne mesure toujours ni
le CPU entier, ni les frames affichées, ni un fournisseur distant.

## Qualification comparative GTK et règles pérennes (#8459)

Le probe existant `e2e/diagnostics_navigation_probe.py` fournit une campagne
synthétique distincte des gates fonctionnelles. Depuis un environnement GTK
isolé, avec Xvfb et les dépendances E2E :

```bash
PYTHONPATH=src /usr/bin/python3 e2e/diagnostics_navigation_probe.py --width 1366 --out /tmp/cifereca-baseline-1366 --performance-campaign
```

Répéter à 1600 avec un répertoire vide distinct, hors checkout. Comparer
deux SHA produit avec le même probe, fixture, environnement et état de
capture OFF/ON ; alterner les variantes par batch, sans charge concurrente.
Dix processus par état et largeur, trois paires chaudes retenues par
processus après chauffe : 30 observations chaudes mais seulement dix
processus indépendants. Démarrage, filtre et sélection : dix observations
par cellule. Conserver les échecs, les échantillons bruts et les rejets ;
p50 médiane, p95 nearest-rank, max et effectif. Ne pas traiter les phases
inclusives comme additives ni le comparateur historique U0 comme un
avant/après produit. Le premier after-paint n'est ni une mesure de pixels
présentés ni une preuve de couverture prête. La micro-exécution Sync
simulée ne représente pas une synchronisation fournisseur.

### Invariants de réalisation

- GTK/GObject sur le thread principal ; préserver identité, sélection,
  focus, scroll et facettes. Éviter la lecture des anciennes lignes
  uniquement lorsque ni restauration ni comparaison utile ne l'exigent.
- Géométrie de couverture idempotente pour une taille logique identique ;
  conserver annulation, génération, provenance et ordre de préférence.
- Construction native des facettes avec callbacks frais et garde de
  génération ; ne pas réutiliser un callback de cellule recyclée.
- Ajouter seulement les nouvelles actions si le préfixe natif est
  identique ; sinon reconstruire. Aucun cache de droits.
- Une projection hors GTK ou une mémorisation ne se justifie que par
  mesure comparable et conservation des contrats. L'ablation appariée
  précède la conservation d'une optimisation douteuse.

### Réception et limites

[#8459](https://github.com/pzia/cifereca/issues/8459) et #1741 sont clos
techniquement sur `7843d6e9824e5588407f4ad96575a28808e05f98` ;
les reçus numériques restent dans #1741. Les mesures synthétiques ont
établi un gain local de reset/bind URL des couvertures, pas un gain global.
Les mémorisations de libellés Récents/Recherche ont été retirées après
ablation non concluante. Ne pas convertir ces résultats en seuils CI.
La recette réelle (démarrage, sync, volumes, détail, couverture prête,
budgets et impact de capture) relève de
[#8481](https://github.com/pzia/cifereca/issues/8481), sans PASS terrain
implicite. Voir aussi [microbenchmark headless](CORE-P1-1741-DIAGNOSTICS-BENCHMARK.md)
pour le coût des producteurs, distinct des latences GTK.
