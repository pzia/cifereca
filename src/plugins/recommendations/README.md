# Recommandations CIFERECA 0.2.25

Compatible avec **Plugin API >=1.4,<2** (source de vérité : `cifereca-plugin.json`).

## Structure courante

L'entrypoint stable est `recommendations:PLUGIN`. La vue active est aplatie dans
`recommendations.py` et s'exécute via le broker public `tasks`; les anciennes couches
`recommendations_v022/v023/v024` ne font plus partie du chemin d'exécution.

## 0.2.4 — ajustements UX issus de l'E2E

- état transitoire explicite dans la zone liste pendant l'analyse de la bibliothèque ;
- nombre de livres analysés affiché dès qu'il est connu ;
- bouton **Recalculer** conservé avec libellé et tooltip ; les filtres restent actifs ;
- résultats précédents conservés pendant un recalcul du même profil ;
- badge **Provisoire** persistant tant que le worker tourne, avec avertissement que l'ordre peut évoluer ;
- progression du calcul séparée de l'état de la vue filtrée ;
- cache/réseau déplacés dans le tooltip diagnostic de la barre de progression ;
- ordre provisoire stabilisé par clé afin d'éviter les sauts visuels à chaque batch ;
- score renommé **Affinité** et classement final explicitement indiqué comme **ordre diversifié** ;
- libellés fournisseurs utilisés à la place des identifiants techniques ;
- résumé contextuel des filtres (par exemple `30 sur 80 · Gutenberg`) ;
- liste standard `Gtk.ListView/Gio.ListStore` virtualisée : la recommandation E2E pour 200–300 résultats est couverte structurellement.

## 0.2.3 — présentation maître/détail standard

- la liste de recommandations utilise désormais le composant standard virtualisé de Cifereca ;
- sélection d'une proposition : liste conservée à gauche, détail standard à droite ;
- détail : couverture, auteur, score, raisons, informations catalogue et action « Ouvrir la notice » ;
- contrat public `UiMasterDetailHost` / `UiBookMasterDetailView` : aucun import privé de `cifereca.gui` depuis le plugin ;
- la présentation reste pilotée par le Core : les évolutions de `BookListCell`, `MasterDetailPage` et `DetailPanel` bénéficient automatiquement au plugin.

## 0.2.2 — performance et restitution progressive

- recherche catalogue exécutée hors thread GTK ;
- annulation réelle du calcul précédent via `TaskControl` ;
- premiers résultats affichés au fil des `CatalogSearchBatch` ;
- snapshots partiels coalescés toutes les ~180 ms pour éviter une rafale d'updates GTK ;
- rendu de la liste par petits lots : 8 lignes ajoutées par passage idle, effacement par lots de 20 ;
- classement provisoire léger pendant le réseau ; RRF + MMR complets une seule fois à la fin ;
- profil de bibliothèque calculé une seule fois ;
- MMR optimisé : caractéristiques pré-calculées, similarité maximale incrémentale et pool borné ;
- `force=False` conservé : réutilisation du cache Core ;
- `metadata.library_entries(..., scan=False)` : aucun rescan filesystem.

Le Core 0.9.44 conserve par défaut les recherches **21 600 s (6 h)**. La clé de cache inclut requête, fournisseurs, scope, champ, types et préférences de lecture.

### Mesure synthétique

Sur 120 candidats / 60 sorties : environ **8,8 s → 0,076 s** pour le classement MMR sur l'environnement de test utilisé pendant le développement.  
Sur 400 candidats / 120 sorties : la version optimisée termine autour de **0,23 s** ; l'ancienne implémentation dépassait 2 minutes sur le même scénario plus large.

Ces mesures servent à caractériser le hotspot CPU ; elles ne constituent pas un SLA.

## Fonctionnement

Le plugin construit jusqu'à 8 recherches à partir des auteurs, séries et sujets dominants, interroge les catalogues en parallèle via le Core, fusionne les rangs avec RRF, retire les livres déjà présents et applique une diversification MMR.

Chaque entrée de bibliothèque contribue au plus une fois par auteur, thème,
série et terme du titre ou du résumé. Une valeur répétée dans la projection
catalogue et les métadonnées EPUB garde donc le même poids. Un signal présent
dans deux livres compte deux fois. Les états de possession et la provenance
fournisseur restent descriptifs, quelle que soit la présence du fichier ou
la nature de l'emprunt. Les signaux d'appréciation exigent une donnée explicite
du lecteur. Les notices consolidées relèvent des contrats #4552 et #2385.

Pendant la recherche, les recommandations provisoires sont fondées sur le score de contenu uniquement afin de garder le streaming peu coûteux. Le classement final complet remplace ensuite ces résultats.

Aucun accès privé au Core, aucune acquisition, aucun téléchargement.

## Installation

```bash
cifereca-cli plugin install cifereca-recommendations-0.2.25.zip --replace
```

Puis redémarrer Cifereca si une ancienne version du module était déjà chargée.


## Performance UI

Le calcul est exécuté via le broker `tasks`, mais le scoring reste du Python CPU/GIL :
des candidats identiques renvoyés par plusieurs requêtes/catalogues peuvent donc affecter la
réactivité générale s'ils sont rescored inutilement.

Depuis 0.2.7, le scoring de contenu est mémorisé sur une signature des champs réellement
consommés par l'algorithme (auteurs, thèmes, série, titre, description et complétude).
Le cache est partagé entre le classement provisoire et le classement final.

Mesure reproductible : `tests/test_performance_streaming.py::test_repeated_candidates_are_scored_once_across_streaming_and_final_rank`
simule 2 requêtes × 2 catalogues renvoyant le même candidat. Le chemin historique pouvait
appeler `content_score` 8 fois ; le contrat 0.2.7 impose 1 appel. Une occurrence enrichie
avec un contenu différent possède une signature différente et reste rescored, afin de
préserver la qualité du classement.

Les autres protections existantes restent actives : classement provisoire limité à la tête
utile, coalescence des rafraîchissements partiels, MMR borné et rendu GTK virtualisé.


## Diagnostic de performance

Le logger `cifereca.plugin.recommendations` émet les mesures suivantes :

- `TRACE recommendations performance ...` : `snapshot_ms`, `snapshot_policy`, `profile_ms`, `providers_ms`, `catalog_ms`, `rank_ms`, `total_ms`, annulation ;
- `TRACE recommendations catalogue-dispatch ...` : appels du broker catalogue, lectures locales C, lots cachés/non cachés et réponses historiques non qualifiées ;
- `TRACE recommendations library-snapshot ...` : lectures et réutilisation du snapshot ;
- `TRACE recommendations ui ...` : `apply_ms` et `total_ui_ms`.

Un dispatch broker ou un lot hors cache ne prouve pas un échange HTTP. Ces traces ne mesurent pas le transport.

Les traces ne contiennent ni identifiant de profil, ni titre de livre, ni requête catalogue. Pour #519, comparer en priorité `snapshot_ms` au `total_ui_ms` sur le profil représentatif, trois fois de suite.


## Snapshot bibliothèque de session

Le parcours historique et celui par livre de référence conservent un snapshot par identité pendant la session. Le recalcul explicite invalide le snapshot courant ; les changements de projection observables l'invalident par identité avant recalcul coalescé. Une rafale de notifications de même profil sur page masquée est différée jusqu'au remap ; un changement de profil révoque immédiatement l'ancien calcul.

Sur Core exposant le port optionnel `library_documentary_entries(identity_id=...)`, le calcul global lit une projection enrichie fraîche par campagne admise (#4681). L'égalité des compteurs de bibliothèque ne garantit pas la fraîcheur des preuves C : cette lecture n'entre donc pas dans le cache de session historique. La série native prévaut ; les thèmes publics qualifiés complètent le profil sans poids supplémentaire. Les anciens brokers gardent leur fonctionnement historique. Aucun scan, aucune seconde lecture de bibliothèque ni autorisation fournisseur n'est ajouté.

La recette `tests/test_snapshot_burst_measurement.py` compare trois recalculs synthétiques de 562 livres : le chemin sans cache effectue 3 lectures complètes, le chemin avec cache 1 seule. Les traces `TRACE recommendations performance` exposent désormais aussi `snapshot_cached=true|false`, sans identifiant ni contenu de livre.


## Rapport de traces installé

Depuis 0.2.25, `trace_report.py` transforme les traces expurgées de plusieurs relances en un résumé directement exploitable pour #519.

Recette sur une installation réelle :

```bash
grep "TRACE recommendations" <fichier.log> | \
  python3 src/plugins/recommendations/trace_report.py -
```

Le rapport indique les effectifs et médianes/min/max, p50 et p95 (rang supérieur), ainsi que les calculs annulés. Il distingue les lectures documentaires fraîches voulues, les lectures directes historiques et les misses/hits de cache historiques. Les anciens journaux sans politique restent lisibles ; un miss historique répété est un signal à qualifier, pas une preuve d'anomalie. Les compteurs de dispatches et de lots sont agrégés séparément avec couverture par champ, sans reconstituer de lien entre événements concurrents par leur ordre. Les appels HTTP effectifs restent non mesurés.

Pour une recette déterministe volumineuse, le dépôt fournit aussi `simulation/profiles/ux-library.toml` (1 000 EPUB locaux + Kobo Vault + Numilog). Le rapport n’enregistre ni identité, ni titre, ni requête catalogue. Le profil de simulation seul n'exerce pas automatiquement Recommandations : utiliser le plugin exact du checkout, un état isolé et des fournisseurs synthétiques. Le comparatif local `measure_documentary_pairs` de `tests/test_snapshot_burst_measurement.py` isole l'ablation de la facette sur 653 livres en mémoire ; exécuter le module avec son environnement de test pour 20 paires alternées. Ce n'est pas une comparaison entre deux SHA, une mesure SQLite ou une recette GTK/HTTP.


## Durcissement des identifiants — 0.2.26

La déduplication et le filtre « Exclure les possédés » ne comparent plus un sac de valeurs d’identifiants non typées.

Preuves fortes acceptées :

- ISBN-10/ISBN-13 après validation checksum et canonicalisation en ISBN-13 ;
- couple `provider + source_item_id` (ou alias `item_id` / `record_id`) ;
- autres schémas explicitement nommés dans `identifiers`, conservés sous forme namespacée (`doi:…`, `ark:…`, etc.).

Un provider seul, un identifiant source seul ou un champ générique `id` ne sont pas des preuves bibliographiques suffisantes. Deux catalogues partageant la même valeur brute ne peuvent donc plus produire un faux doublon si leurs namespaces diffèrent.

Le repli faible n’est utilisé qu’en absence totale d’identifiant fort et exige **titre + auteur**. Un titre sans auteur ne suffit jamais à déclarer une recommandation déjà possédée.

Le classement, MMR, streaming progressif, cache de snapshot et mode « livre de référence » restent inchangés.


## Reformulation IA strictement optionnelle — #780 (0.2.27)

Le calcul, les scores, le classement, les 3 raisons attestées et les liens bibliographiques
continuent de fonctionner **sans aucun service IA**.

- Option de configuration `llm_explanations`, **désactivée par défaut** : lorsqu'elle est
  activée, un bouton **« Reformuler les raisons (IA) »** est affiché.
- Sélectionner une recommandation **ne déclenche rien**. Seul un clic sur ce bouton
  envoie les trois raisons déjà présentées, bornées à 160 caractères chacune ;
  le plugin n'envoie ni identité, ni titre, ni bibliothèque entière, ni profil.
  Les raisons peuvent néanmoins contenir des noms d'auteurs ou des sujets : le
  service configuré peut être distant, comme l'indique l'infobulle.
- Une unique demande `LLMRequest(max_output_tokens=96)` passe par
  `context.service("llm")` et le broker public `tasks`, hors du thread GTK.
  Aucune dépendance fournisseur, aucune clef ni logging des prompts/réponses.
- La réponse est bornée, étiquetée **« Reformulation générée — à vérifier »**
  dans une section séparée de **« Pourquoi »**. Le modèle, fournisseur,
  l'indication distant/local et une durée mesurée sont visibles. Ces mots
  **ne deviennent jamais une preuve de sujet, auteur, âge ou droit d'accès**.
- Panne, quota, refus, réponse non générée, annulation, changement de livre,
  profil ou recalcul : l'explication facultative est abandonnée et les
  recommandations attestées restent utilisables. Les réponses tardives
  ne peuvent pas écraser l'explication d'un autre livre.

**Limite :** le ticket Core #778 reste ouvert. Sans configuration du
service public `llm` dans le Core, le bouton explique que le service
est indisponible. Aucun backend n'est simulé dans le produit.

## Fiches Recommandations : isolation des URLs publiques — #1599 (0.2.28)

Dans la liste et la fiche détail, une propriété `thumbnail_url` peut
provenir d'une ancienne notice fournisseur ou d'un cache partiellement
malformé. Un accesseur qui lève une exception ne doit pas faire disparaître
une `cover_url` indépendante et publiquement sûre ; la même règle
s'applique à `friendly_url` puis `notice_url`.

Chaque accès à l'un de ces quatre champs est maintenant isolé. Toute valeur
retenue traverse toujours le même filtre strict `_external_book_url`
(origine publique, sans query privée, identifiants, lien de livraison ou
fichier local). Une erreur du champ prioritaire déclenche **uniquement**
le repli vers un autre champ attesté, sans exposer l'exception, son texte,
une URL signée, ni déclencher une nouvelle requête réseau.

Les tests headless couvrent les quatre getter défaillants, repli vers la
notice et couverture alternatives, absence de toute URL publique,
égalité des couvertures en liste/détail et maintien des droits/actions
inchangés. La recette GTK intégrée #1599/#1598 reste distincte.

## Réception #4681 / #8479 — classement et groupes C attestés

La pondération déterministe reste explicable : possession neutre comme signal d'appréciation, exclusion des occurrences possédées avant rapprochement, diversité, profil exact. La lecture documentaire fraîche décrite dans « Snapshot bibliothèque de session » utilise la même projection pour la campagne admise ; pas de second accès ni de cache inter-calculs périmé. Les thèmes publics qualifiés complètent la série native prioritaire ; le cache historique reste admissible lorsque le port optionnel est absent. Le recalcul explicite, le report sur page masquée et la révocation immédiate au changement de profil restent requis.

Le port optionnel de groupe C retourne uniquement une clé opaque de groupe canonique attesté pour la révision/epoch et le scope exacts. Le plugin ne reconstruit pas ce groupe à partir de titre, ISBN ou SHA : les identifiants historiques décrits en 0.2.26 ne constituent pas une preuve de C. Même clé de regroupement en provisoire, RRF et final, un hit par requête, occurrences originales et provenance conservées ; la projection UI réatteste le groupe. Aucun regroupement homonyme ou transitif non attesté. Conserver les coordonnées exactes des actions, les consentements et l'absence de dispatch implicite ; un groupe descriptif ne confère aucun droit (voir [autorité C/A/B](../../../docs/PROVIDER-DOCUMENT-AUTHORITY.md)).

Réception technique du 29/11/2026 : #8479, main `adc4b51c7485891b9cb3cd93dae3348af399ecd9`, 3/3 lots, 5/5 workflows applicables, Core [46305422973](https://github.com/pzia/cifereca/actions/runs/46305422973) tentative 2 : 29228 PASS / 28 skipped / 2 warnings. Échec X11 initial non reproduit, cause inconnue. [Comparatif #8497](https://github.com/pzia/cifereca/actions/runs/46305545780), PR fermée sans fusion : 20 paires AB/BA, 653 PDF/32 C, baseline `7843d6e9824e5588407f4ad96575a28808e05f98`, candidat ci-dessus ; cible pertinente 0→1, 65 clés/65 lectures, dispatch fournisseur 0→0, p50 froid 307,181→367,567 ms et chaud 75,899→347,247 ms. Surcoût assumé, pas de seuil rétroactif ; mesures synthétiques, aucune revue humaine, latence perceptible, recette réelle fournisseur ni gain terrain attestés. Les appréciations nouvelles et P2 #780/#2311/#700/#6780/#4325 restent hors DoD. Voir [réception transverse](../../../docs/CORE-P0-1346-SOURCE-REFRESH-POLICY.md#réception-8479--déclenchements-admission-et-verdicts-29112026) et [reçu #8479](https://github.com/pzia/cifereca/issues/8479#issuecomment-7262421994).
