# #3913 — registre opératoire des outils de diagnostic

**Référence actualisée pour #5842 (13/11/2026).** L'entrée opérateur recommandée est
`cifereca-cli` ; les analyseurs spécialisés restent autonomes pour les données
déjà collectées. Ce document distingue **l'effet métier** du **démarrage
technique de Core** : même une commande d'observation pouvant appeler
`CiferecaCore.open()` ne garantit pas *zéro* écriture de configuration,
SQLite ou journal à l'initialisation. Les outils totalement indépendants de
Core sont identifiés séparément.

**Périmètre de vérification :** déclarations `[project.scripts]` dans
`pyproject.toml`, parseur et branches de `src/cifereca/cli.py`, modules de
production cités ci-dessous, scripts autonomes découverts par leurs
`ArgumentParser` et/ou `__main__`, et distinction des scénarios CI/E2E.
Le dépôt ne contient pas de répertoire `tools/` à cette date. Les utilitaires
CI, packaging et simulation sont classés mais **ne sont pas des points
d'entrée d'audit de la bibliothèque réelle**. Ce registre n'est pas une
preuve d'exécution d'un compte fournisseur authentifié.

**Récupération du runtime Python #8724 (classe M, mutation explicite) :** `scripts/recovery-bootstrap.py` est une amorce autonome nécessitant Python compatible, Cosign et wheel/ZIP Core officiels signés. Les modes d'inspection et de plan n'activent pas de génération ; le mode de staging écrit une fixture privée. Les modes `--recovery-parent` et `--recovery-resume` peuvent modifier les journaux, pointeurs et lanceurs d'une installation ciblée ; appliquer uniquement un plan exact acquitté, avec cible et prérequis attestés. Le moteur Updater canonique conserve l'historique et refuse les preuves divergentes ; ne pas substituer un interpréteur dans le venv historique. Aucun lancement comme simple diagnostic de bibliothèque. Qualification du parcours signé et réception terrain encore requises.

**Qualification native #8724 (classe T/M, CI isolée) :** `scripts/ci-8724-native-runtime.py` crée des venv, fixtures XDG/SQLite et pointeurs jetables, simule la disparition du Python historique, vérifie les imports natifs ; avec les artefacts officiels explicitement admis, exécute la récupération transactionnelle de la fixture. Ne jamais diriger ce script vers les données utilisateur. Le staging seul ne prouve ni l'activation ni la signature ni une migration réelle d'OS. Aucun résultat de recette terrain n'en découle.

**Campagne de mutations de sécurité #5376 (classe T, subprocess isolés) :** `scripts/ci_security_mutation_campaign.py` — `python3 scripts/ci_security_mutation_campaign.py --json`. Exécute deux tests réels HTTPX hors réseau : une baseline non mutée puis un mutant fail-open injecté uniquement dans un processus pytest enfant via un plugin créé en dossier temporaire. **Aucun code de production du dépôt n'est modifié**, aucune connexion à un compte ni donnée de bibliothèque ; sorties fermées, temps borné et verdict refusé si la baseline échoue. Non adapté à un diagnostic utilisateur : peut initialiser un environnement pytest et créer des fichiers temporaires. Cette entrée classe le nouveau script transversal introduit sur `main` par #5986 ; elle rétablit la gate documentaire #3913 sans modifier son comportement.

**Inventaire d'exécution pytest #5376 (classe T, local et explicite) :** `scripts/ci_test_execution_inventory.py` — `python3 scripts/ci_test_execution_inventory.py --suite tests --output /tmp/cifereca-executed.json` ; accepte `--nodeid` répété pour un sous-ensemble exact. Exécute réellement pytest dans le processus demandé, capture les phases et verdicts assainis, classe les cas depuis le manifeste, et refuse toute publication si HEAD Git n'est pas propre/identique, si la collecte est incomplète ou si les classifications manquent. Écrit uniquement un rapport JSON de résultat atomique, sans traces ou identifiants de compte ; **ce n'est pas un diagnostic des livres ni une mesure de couverture sémantique**. À lancer ponctuellement sur environnement de tests isolé, pas comme gate supplémentaire de chaque PR.

**Agrégation de résultats pytest #5376 (classe T, post-traitement local) :** `scripts/ci_test_execution_aggregate.py` — `python3 scripts/ci_test_execution_aggregate.py --gate ETIQUETTE=RAPPORT.json --gate AUTRE=RAPPORT.json --output SORTIE.json`. Analyse hors réseau au moins deux rapports d’exécution déjà collectés, exige le même SHA exact et l’intégrité des résultats (nodeids, statuts, phases et classifications), puis déduplique les *cas* sans dédupliquer les *exécutions*. Ne lance ni test, ni Core, ni fournisseur, ne lit pas SQLite ni les comptes ; crée exclusivement un JSON de synthèse à l’emplacement explicitement fourni, de façon atomique. Ne prouve pas la couverture sémantique et refuse les runs incomplets. Classe **T**, et non un diagnostic de bibliothèque utilisateur.

**Consolidation de passages pytest #5376 (classe F, analyse locale de rapports) :** `scripts/ci_test_execution_aggregate.py` — `python3 -m scripts.ci_test_execution_aggregate --gate core=/tmp/core-execution.json --gate plugins=/tmp/plugins-execution.json --output /tmp/executions-consolidees.json`. **N'exécute aucun test et n'accède à aucun fournisseur** ; lit les rapports locaux préexistants et écrit un résumé JSON atomique. Vérifie SHA commun, cas uniques, observations de sélection, appels effectifs, répétitions et discordances ; rejette les rapports incomplets, mal formés et la réutilisation d'une copie identique comme second gate. Les noms de gates restent déclaratifs, et cette consolidation ne prouve ni l'indépendance des exécutions ni une couverture métier. Ne pas distribuer des rapports bruts s'ils comportent des identifiants sensibles dans les `nodeid`. Notice : `docs/CI-P0-5376-CROSS-GATE-ACCOUNTING.md`.

**Inventaire pytest #5376 (classe T, collecte explicite) :** `scripts/ci_test_collection_inventory.py` — `python3 scripts/ci_test_collection_inventory.py --suite tests --output /tmp/cifereca-collected.json`. Collecte les **items pytest réels** sans exécuter leurs fonctions ; l'import/initialisation des modules de tests et plugins de collection peut toutefois avoir des effets de bord, **uniquement sur environnement de tests isolé**. Classifications validées par `docs/test-classification-manifest.json`, sans attribution heuristique d'un objet métier à un test inconnu ; sortie JSON avec SHA Git, matrice propriétaire × objet × niveau, cas paramétrés, marqueurs skip/xfail et code de collection. Les résultats **exécutés/passés/ignorés en runtime restent inconnus**, jamais confondus avec les marqueurs. **Fail-closed :** sur erreur de collection, absence de cas ou SHA Git indisponible, le script sort non-zéro et **ne remplace pas** un rapport antérieur réussi. Après collecte valide, publication JSON atomique. La portée `--suite` accepte uniquement `tests` ou `src/plugins/<package>/tests` existant ; aucun sous-chemin arbitraire. **Ne pas lancer à chaque PR** ; exécution ciblée, manuelle ou planifiée sur environnement jetable, jamais comme audit utilisateur. Tests : `tests/test_ci_test_collection_inventory.py`.\n\n**Audit des imports directs des tests racine vers les providers #5376 (classe F, lecture seule) :** `scripts/ci_test_provider_import_inventory.py` — `python3 -m scripts.ci_test_provider_import_inventory --json`. Inventorie statiquement les modules Python top-level réellement présents dans `src/plugins/provider-*/*.py` et leurs imports AST depuis `tests/**/test_*.py`. Affiche les cas racine concernés, les arêtes explicites, les membres privés et les imports dynamiques non résolus (non attestés), les collisions d'ownership et les erreurs de parsing. **N'importe aucun test ni fournisseur, ne lance pas pytest, ne lit pas SQLite ni les données utilisateur et ne fait aucun réseau.** Un import direct n'est pas automatiquement une dette à supprimer ; la décision dépend des garanties de remplacement. Pas de mutation de source ni de sortie privée, aucune suppression automatique. Fiche : `docs/CI-P0-5376-PROVIDER-IMPORTS.md`.

**Graphe de dépendances de tests #5376 (classe T, lecture seule) :** `scripts/ci_test_core_consumer_graph.py` — `python3 scripts/ci_test_core_consumer_graph.py --json`. Analyse AST sans importer ni exécuter les tests ; liste les imports explicites de `src/plugins/*/tests/**` vers les modules `tests.test_*`, les dépendances transitives via les tests racine, les cibles absentes et les imports dynamiques non résolus. Une arête est un *couplage statique*, non une preuve de pertinence métier ou d'exécution. Les imports inconnus restent à expertiser, pas à compter comme certifiés. Ne contacte aucune source et n'écrit ni SQLite ni données utilisateur ; échec si erreur de parsing. Tests : `tests/test_ci_test_core_consumer_graph.py`. Inventaire à produire ponctuellement ou sur `main`, **pas à chaque PR**.\n\n**Gate documentaire #5519 (classe T, non opérationnel) :** `scripts/ci_provider_document_authority.py` — `python3 scripts/ci_provider_document_authority.py` depuis la racine du dépôt. Vérifie hors réseau les liens normatifs prioritaires, les premiers renvois des rôles agents et la copie byte-identique du guide Browser Recorder ; **ne lit ni compte, ni SQLite, ni journal utilisateur**, ne modifie aucun fichier. Les tests de dérive sont dans `tests/test_ci_provider_document_authority.py`, workflow `.github/workflows/provider-document-authority.yml`. Ce script ne remplace pas l'ABI réellement installée.\n\n**Outil CI ajouté :** `scripts/ci_provider_core_coupling_report.py` — classe les signaux AST de dépendance Core/fournisseur et compte les LOC de code dédiées ; lecture locale des sources, sortie de diagnostic **T** (sans session fournisseur, téléchargement ou mutation de bibliothèque). Les nombres signalés ne sont pas additifs et ne mesurent pas seuls une responsabilité effective.

**Registre métier revu #5975 (classe T, lecture seule) :** `scripts/ci_provider_business_coupling.py` — `python3 -m scripts.ci_provider_business_coupling --json`. Analyse statique locale Core/manifests, sans initialiser `cifereca`, ouvrir SQLite, réseau ou plugin. Le registre `docs/provider-business-coupling-review.json` exige les preuves d’appelant, d’effet, d’autorité, de contrat et de tests pour chaque qualification ; sites sans preuves = `unclassified`. La sortie CI `provider-business-coupling.json` est un **rapport public de comptages et de chemins du dépôt**, sans log, credential, URL privée ni snapshot de bibliothèque ; artefact explicitement allowlisté pour 2 jours dans `provider-ast-inventory.yml`. Les chemins fournisseur dédiés non qualifiés restent candidats, et un déplacement d’empreinte ne vaut jamais extinction de dette. Le compteur AST v1 reste indépendant.

**Suivi d’intégration AST #5048 (classe T, lecture seule) :** `scripts/ci_agent_d_ast_progress.py` — `python3 -m scripts.ci_agent_d_ast_progress rapport-actuel.json --baseline rapport-base.json`. Compare les inventaires canoniques déjà produits par fichier, fonction et signature AST. Lit les rapports JSON locaux et écrit le résultat sur la sortie standard, sans ouvrir le Core ni une session fournisseur. Les écarts de signatures restent des indices à examiner.

**Assainissement Backlog #8564 (T : audit/prévisualisation/balayage ; M : writer sous garde)** : `scripts/backlog_compaction.py` — collecte unitaire, réconciliation et revue, activation mutatrice distincte. CI/CD exécute, Backlog qualifie. Voir [contrat](BACKLOG-COMPACTION.md).

**Prévisualisation STOCK autonome #8564 (T : lecture des issues ; M : création de reçus Git seulement)** : `scripts/backlog_stock_preview.py` — job du workflow existant, `python3 -m scripts.backlog_stock_preview`, contexte GitHub Actions push ciblé ou cron de rattrapage sur main exact. Cohorte initiale bornée #1010/#1012 en lot adaptatif dans le budget REST (300), réserve avant chaque candidat ; reçus de métriques sans texte, création seule sous bail d'absence, reprise dédupliquée. Permission `issues: read` ; `contents: write` pour les refs de reçus dédiées. Ni modification des issues ni purge ni autorisation de compactage. Réception Backlog selon le [contrat](BACKLOG-COMPACTION.md).

**Délégation Backlog #8564 (M : orchestration mutatrice sous garde)** : `scripts/backlog_delegation.py` — point d'entrée CI/CD `python3 -m scripts.backlog_delegation` avec mode exact `flow-purge`, `stock-cycle` ou `stock-purge`. Refuse hors workflow main et première tentative, authentifie pzia (agents sous autorité propriétaire), exige la politique de dépôt et les limites de campagne. Canal agent : commentaire créé et relu exactement sur #8564, ou dispatch manuel ; sonde en lecture seule indépendante des gardes mutatrices. Réutilise exclusivement le writer et les exclusions de `backlog_compaction.py` ; aucune autorité par simple input. Gardes statiques et variables fermées jusqu'à réception et autorisation. Pas d'exécution locale sur corpus réel. Voir [contrat](BACKLOG-COMPACTION.md).

**Contrôleur propriétaire STOCK #8564 (M : orchestration de mutations GitHub sous garde)** : `scripts/backlog_stock_controller.py` — `python3 -m scripts.backlog_stock_controller --main SHA --stock-command ID` ou `--purge-command ID` répété. Exécuter uniquement sur une machine de confiance avec `gh` authentifié en pzia ; dispatch et réception de runs exacts à partir de commentaires racines immuables sur #8564, reprise du curseur et respect du quota réel. Jusqu'à 20 revues de purge nominatives, sans création d'autorité ni de revue. Les mutations sont exclusivement réalisées par le writer CI/CD sous ses gardes existantes ; arrêt sur refus, dérive ou ambiguïté. Aucun accès aux comptes fournisseurs ni à une bibliothèque utilisateur. Ne pas exécuter comme diagnostic applicatif. Voir [contrat du contrôleur](BACKLOG-STOCK-CONTROLLER.md).

**Ordonnanceur nocturne FLUX/STOCK #8564 (T : sonde ; M : orchestration sous garde)** : `scripts/backlog_nightly.py` — `python3 -m scripts.backlog_nightly --probe` exclusivement depuis le job schedule de sonde sur main exact, permissions contents/issues read, commentaire OWNER immuable, aucune création de port writer ou staging. Mode sans argument : job nightly distinct sous switch propriétaire exclusif, réutilise les writers FLUX/STOCK et leurs gardes, fenêtre Europe/Paris et bail de file. Aucun PAT, dispatch récursif ou autorisation implicite de purge. Qualification et activation séparées ; ne pas lancer localement sur corpus réel. Voir [contrat](BACKLOG-STOCK-CONTROLLER.md).

**Recette nominative FLUX V1 #8564 (classe M : compactage GitHub sous garde)** : `scripts/backlog_flow.py` — `python3 -m scripts.backlog_flow`, exclusivement depuis le job `flow-compact` du workflow Backlog sur main exact, dispatch manuel propriétaire pzia authentifié, première tentative, mode `flow-v1-8542` et variable dédiée `BACKLOG_FLOW_V1_8542_ENABLED=true`. Manifeste et génération #8542 figés, revue exacte des références et preuves, exclusions historiques et réserve writer vérifiées ; staging intégral puis compactage par le writer commun. Aucun curseur, déclenchement automatique, purge ou STOCK ; refuse hors contexte et en cas de garde concurrente. Ne pas lancer localement sur corpus réel. Autorisation distincte requise avant activation. Voir [contrat](BACKLOG-COMPACTION.md).

## Légende : effets réels, pas étiquettes marketing

| Classe | Sens | Effet à anticiper |
|---|---|---|
| **O** | Observation métier locale | Lecture SQLite/FS ; démarrage Core possiblement initialisant des fichiers techniques. Pas de connexion fournisseur par le chemin décrit. |
| **F** | Observation de fichiers *autonome* | Aucun Core, SQLite fournisseur ni réseau ; lecture d'un fichier déjà fourni, sortie standard. |
| **E** | Export local explicite | Lecture et création d'un **nouveau** fichier à l'emplacement demandé, pas d'écrasement. |
| **N** | Requête fournisseur | Peut envoyer HTTP/authentifier ; ne vaut jamais permission de téléchargement ni preuve de droit. |
| **M** | Modification | Peut muter SQLite/fichiers, télécharger, installer, nettoyer ou supprimer. Confirmation et portée exactes requises quand prévues. |
| **T** | Test, benchmark, simulation, CI | Peut créer des données temporaires, exécuter des processus, et/ou modifier des artefacts de test ; pas un audit de l'utilisateur. |

`--json` change le format de présentation seulement. Le format des rapports
**fermés** (diagnostic ciblé / comptages) n'est pas celui du journal **brut** :
les ZIP de trace HTTP ou de journal peuvent contenir des credentials, cookies
et URLs signées. Aucune collecte ou publication automatique.

## Contrat public `cifereca-cli` — diagnostic et actions associées

**Dossier agents installé #8658 (classe E, autonome sans démarrage Core) :** `cifereca-cli agent-dossier --section versions --section contracts --output DOSSIER.zip`. Les sections sont explicites, répétables sans doublon : identité du build installé via `build_identity()` et kit public de contrats/code pertinent via `core_contract_kit()` (#8181), avec manifestes et limites du producteur conservés. Une provenance de build inconnue reste partielle, un kit indisponible est signalé sans inventer de contenu. Limite ZIP 2 Mio. La commande affiche d'abord la revue du ZIP figé (destination, taille, SHA-256, couverture, fichiers et empreintes) et exige la saisie du `review_id` unique affiché ; sinon aucune publication. Fichier local 0600, exclusif, sans écrasement ni transfert. Aucun démarrage de `CiferecaCore.open()`, aucune activation de plugin, lecture de profil, synchronisation, collecte de capture ou réseau. Les sélecteurs de compte historiques sont refusés. `--section journal` ajoute le journal canonique brut global et ses rotations. La commande avertit que ce contenu concerne toutes les identités et peut contenir des credentials, puis exige la saisie de `JOURNAL` avant lecture. La publication requiert ensuite le `review_id` du ZIP préparé et reste soumise au même contrôle 0600. La limite du ZIP avec journal est de 16 Mio, comme dans Diagnostics. `--section source` sélectionne séparément une liste fermée de fichiers Core observabilité installés (journal, Status et export commun), sans parcours du checkout, plugin, compte ou historique. Le manifeste `source-coverage.json` indique inclusions et omissions ; couverture toujours partielle, ou indisponible si aucun fichier ne peut être lu. Les octets locaux ne constituent pas une attestation du code chargé. La sélection explicite CLI et le consentement dédié IHM précèdent toute lecture ; revue et publication communes inchangées. Tests : `tests/test_core_agent_dossier_8658.py`.

L’assistant Status/Diagnostics utilise le même manifeste et la même revue locale. Avec accord explicite, la section `configuration` contient le niveau Diagnostics effectif, le réglage de capture binaire et les limites de rétention. La section `reproduction` contient les notes saisies par l’utilisateur, limitées à 16 Kio en UTF-8. Les deux sections déclarent une couverture partielle.

**Diagnostic ADEPT multicomptes #5843 / #5841 (classe O, autonome sans démarrage Core) :** `cifereca-cli adept-diagnostic --all --json` ou filtres exacts `--identity`, `--provider`, `--credential`, `--account-id`. Lit une seule image SQLite cohérente, bornée, dans une connexion `:memory:` en `query_only` ; aucun handle SQLite sur la base source (y compris ses sidecars WAL/SHM), aucune migration, connexion fournisseur, activation de plugin ou invocation Adobe. Si un WAL est présent, réutilise uniquement le lecteur local isolé de #2565 (Linux, sous-processus interne sans réseau, verrous partagés sans écriture) ; un journal actif non qualifiable, une image instable ou un lecteur indisponible retourne `unavailable`, jamais une lecture silencieusement obsolète. Rapporte les liaisons et grants enregistrés, leur cohérence, les générations de révocation et les références de prêt/origines ADEPT sous forme d’états fermés, de comptages et d’ordinaux locaux au rapport. Ne publie aucun identifiant, chemin, profil, credential ou reçu. Les états des références de profils locales (`recorded_identity_profile_states`, uniquement en portée globale/identité) ne sont pas un inventaire runtime. Les comparaisons historiques distinguent états locaux identiques/différents, liaisons d'anciens reçus comparables au grant explicitement enregistré, références équivoques entre branches et transactions non vérifiables ; aucun rapprochement par hash/titre/compte primaire. La couverture inverse dénombre les anciens droits et transactions ADEPT sans référence de prêt correspondante ou avec coordonnées non vérifiables. Les lignes historiques sans compte enregistré restent des compteurs d'écart en portée globale ou filtrée par identité/fournisseur/credential ; elles ne créent jamais de compte filtrable ni de référence canonique. Les origines ADEPT rattachées à un prêt distinguent l'intégrité formelle de l'Artifact enregistré et l'existence d'une Placement de même identité, y compris l'absence d'état `present`. Ce constat SQL ne vérifie ni les octets, ni un lien transactionnel reçu→fichier. Les origines sans référence (éventuellement import manuel) et les références pendantes sont dénombrées séparément, seulement en portée globale/identité, faute de preuve de compte. L’inventaire réel des profils, le provisioning et les droits actuels restent `unknown` ; un grant enregistré ne vaut pas attestation d’autorisation. Une base absente, incompatible ou un budget dépassé donne un rapport `unavailable` et non un succès. Tests : `tests/test_core_p0_5843_adept_local_diagnostic.py`.

**Retrait #5813 (PR du responsable #5975) :** la commande racine `diagnose` est supprimée : elle connectait tous les fournisseurs configurés avant de restituer un bref statut et le compte GTK courant. Pour un diagnostic local, utiliser `doctor --json` (Core/runtime/base/config/plugins), `plugin list` / `plugin diagnose [PLUGIN_ID]` (états de plugins), ou `sync list --json` (liaisons enregistrées), en distinguant ces trois périmètres. Ces commandes n'attestent pas de connexion distante. Les anciens `kobo-audit` et `kobo-resume-preview` sont également absents du parseur actuel : leurs lignes de commande ne sont pas opérantes ; aucune fonction n'a été retirée dans cette PR sous ces noms.

Toutes les commandes ci-dessous proviennent de `src/cifereca/cli.py`.
Les sélecteurs facultatifs de source sont les identifiants **locaux** exacts ;
ne jamais choisir arbitrairement un compte dans une identité tierce.

| Commande / options attestées | Classe | Sortie, preuve et limites |
|---|---|---|
| `doctor [--json] [--verbose]` | O | Bilan Core/runtime/DB/config/plugins ; lecture locale, pas de sync explicite. Ouvre Core ; pas de garantie « aucun changement de fichier technique ». |
| `plugin list` ; `plugin inspect PLUGIN_ID` ; `plugin diagnose [PLUGIN_ID]` ; `plugin packages` | O | JSON des manifests, versions, états de plugin/erreurs de chargement. Ne prouve aucune livraison fournisseur. |
| `plugin config-get PLUGIN_ID [--scope-id ID]` | O | Valeurs locales de configuration ; **peut inclure des credentials** selon le plugin : ne pas diffuser sans contrôle. |
| `sync list [--provider P] [--identity I] [--credential C] [--account-id A] [--json]` | O | Liaisons persistées et statut ON/OFF, sans GET de fournisseur. Ne confondre ni source absente ni preuve d'absence de livres. |
| `acquisition-audit --provider P --identity I [--credential C] [--account-id A] [--verify-files] [--json] [--output FICHIER.json]` | O ; E avec `--output` | Audit canonique local scoped 0/1/N comptes. `--verify-files` lit et hache des fichiers existants ; `--output` publie un JSON neuf 0600 ; ni réparation ni HTTP. Scopes ambigus refusés. |
| `sync run --provider P --identity I [--credential C] [--account-id A] --confirm [--json]` | **N+M** | Exécute la synchronisation d'une unique source active persistée ; `--confirm` obligatoire, source OFF non contournée ; 0/plusieurs comptes refusés avant réseau. **Ne jamais suggérer comme simple diagnostic passif.** |
| `sync run ... --report RAPPORT.zip [--verify-files]` | **N+M+E** | ZIP privé 0600 : `manifest.json`, `sync-result.json`, audits avant/après, `events.jsonl` et `summary.txt`. Phases CLI, compteurs et observations SQLite ; SHA bornés sur demande. `summary.txt` distingue audit avant/après disponible ou non, classe les références et reçus locaux observés et signale les échantillons tronqués. **Les variations entre snapshots ne prouvent pas la causalité du run ni la finalisation d'un Placement ou OriginLink.** Le manifeste signale `event_coverage=cli_milestones_only` : **pas** de journal Core corrélé complet ni preuve HTTP. |
| `sync run ... --trace-export TRACE.zip --confirm-trace-export` | **N+M+E** | ZIP **HTTP brut** capturé sur la sync sélectionnée, séparation obligatoire d'avec `--report` ; confirmation supplémentaire. Peut contenir les secrets de session. |
| `statistics [--identity I]` ; `catalog-list [--state local|missing]` ; `acquisition-ledger [--status discovered|pending|acquiring|complete|retryable_error|attention_required]` | O | JSON de compteurs, catalogue et ledger locaux ; le ledger seul ne certifie pas SHA/Placement/OriginLink. |
| `loans` ; `history` ; `search TERME [--scope all|physical|digital|unknown] [--provider P] [--field all|title|author|isbn|subject]` | **N** | Parcours métiers pouvant appeler `connect_configured()` puis interroger un fournisseur. Ne pas employer pour un diagnostic local passif. |
| `catalog-scan [--refresh-covers]` | **M** | Scan et réconciliation du catalogue local : écritures possibles ; ne pas confondre avec `catalog-list`. |
| `acquisition-reconcile` | **M** | Réconciliation des acquisitions interrompues/prêts/catalogue ; pas un outil de lecture seule. |
| `kobo-sync-edition --credential C --item E --confirm [--trace]` | **N+M** | Livraison canonique d'une édition exacte ; confirmation avant ouverture Core, `--trace` active des diagnostics privés pouvant contenir des URL signées. |
| `kobo-relink-canonical --credential C --identity I --account-id A --item E --right R --branch B [--kind purchase|loan] --placement PL --path CHEMIN [--undo OP] [--confirm TOKEN]` | O (aperçu) ; **M** avec token exact | Relocalisation hors réseau d'une Placement canonique déjà attestée ; pas de nouveau droit ni acquisition. Pour inverser une opération, remettre physiquement le fichier à son chemin d'origine avant l'aperçu. |
| `identity-directory [identity_id] [directory_name] [--dry-run] [--abort]` | **M** sauf aperçu `--dry-run` | Migration, rollback/rescan des répertoires ; ne pas employer pour rechercher un fichier manquant. |
| `plugin install ZIP [--no-activate]` ; `plugin enable|disable PLUGIN_ID` ; `plugin remove PACKAGE_ID [--version V]` ; `plugin rollback PACKAGE_ID` ; `plugin priority PLUGIN_ID N` ; `plugin config-set PLUGIN_ID JSON [--scope-id ID]` ; `plugin deps-repair` | **M** | Installation/suppression/configuration et dépendances locales ; hors diagnostic. |

### Analyseurs autonomes **sans** Core fournisseur

| Point d'entrée exact (sans install spécifique) | Entrée / options exactes | Classe et résultat |
|---|---|---|
| `python3 src/plugins/provider-numilog/numilog_delivery_diagnose.py JOURNAL.zip [--task-ref REF] [--json]` | ZIP journal canonique **à 3 membres** (`cifereca-journal-brut.json`, `manifest.json`, `README.txt`) ou ZIP mono-JSON historique | **F** ; catégories des acquisitions/preflights Numilog et sauts HTTP, pas de placement final. Depuis PR #3991, validation bornée du manifeste/SHA/compte d'événements ; recette producteur/lecteur #3994. |
| `python3 scripts/pnb_apiapp_offline_probe.py {libraries,loans} JSON_LOCAL` | Réponse API App locale explicitement fournie, UTF-8, 2 000 000 octets / 1 000 lignes max | **F** ; compteurs structuraux et couverture toujours `unknown`, même zéro. Aucun Core, SQLite, réseau, authentification, suivi de lien, écriture ni droit attesté. Prototype exploratoire #6672, pas un client API ni une preuve de complétude. Entrée potentiellement privée : ne jamais publier le JSON brut, les tokens ou les URL signées. |
| `python3 scripts/numilog_html_shape.py --context {unknown,meslivres,book-detail,readbook,confirmation} HTML_LOCAL` | HTML enregistré préalablement, 4 Mio max | **F** ; JSON de formes DOM et compteurs, pas de HTML/URL. Le **fichier d'entrée** peut contenir des credentials ; ne pas le publier. |
| `python3 scripts/bnf_borrow_dom_probe.py --page {profile,detail,confirmation} < PAGE_BNF_PRIVEE.html` | HTML BnF fourni exclusivement par **stdin**, borné par `MAX_HTML_BYTES` ; aucune URL ni compte demandé | **F** ; JSON fermé de signaux DOM structuraux, noms de balises uniquement. Pas de requête HTTP, pas d'écriture de fichier, pas d'emprunt, pas de preuve de quota, de permission ou de disponibilité. Entrée HTML **privée** à ne jamais joindre à un ticket ; codes retour 0 si reconnu, 2 sinon. | 
| `python3 src/plugins/recommendations/trace_report.py [LOG|-]` | Fichier UTF-8 de traces Recommendations ou stdin (`-`, défaut) | **F** ; texte de statistiques/états de cache, sans fournisseur ni modification du journal. |
| `python3 scripts/recette-doctor.py [--require-apparmor] [--kernel-audit] [--profile FICHIER]` | Capacités Linux/Bubblewrap, profil AppArmor facultatif | **T** ; JSON de prérequis avec sondes confinées temporaires, aucune inspection de la bibliothèque. `--kernel-audit` lit les événements du noyau accessibles. |
| `python3 scripts/benchmark_diagnostics.py [--blocks N] [--iterations N]` | Données synthétiques | **T** ; mesures de microbenchmark, **pas** latence de l'IHM réelle. |
| `python3 scripts/benchmark_task_admission.py [--rounds N] [--jobs-per-pool N] [--io-ms N]` | Attentes synthétiques | **T** ; mesure concurrence de pools, pas diagnostic terrain des syncs. |
| `PYTHONPATH=src python3 scripts/benchmark-notice-cover-epub.py --manifest LIST.json --size {16,256}` | EPUB/KEPUB locaux explicitement sélectionnés (16 ou 256), Linux, 2 Gio/fichier et 32 Gio cumulés au plus | **T** ; lit et hache les archives désignées, écrit et retire uniquement les couvertures dans un cache temporaire isolé, sans session fournisseur ni Storage de production ; sortie agrégée, cache OS non purgé. Ne pas confondre cache applicatif froid et disque froid. | 
| `PYTHONPATH=src python3 scripts/benchmark_notice_c_journal.py [--chains N] [--samples N]` | Journal synthétique SQLite temporaire, au plus 512 chaînes et 128 échantillons | **T** ; base isolée, sans réseau ni données privées, aucun SLA ni mesure du consolidateur réel. Les mesures filtrées/rotation et rétention ne sont produites que pour les ports installés. |
| `cifereca-plugin-test PACKAGE [--tests CHEMIN]` | Manifest + scan imports privés ; éventuellement exécute pytest dans XDG temporaire | **T** ; résultat JSON de contrat plugin/test, pas acquisition réelle. |

**Validation privée autonome de `--capture` (P1 #4093) :**
`python3 -m cifereca.core.capture_session_export --validate /chemin/capture.zip --json`
— **F**, lecture seule, hors réseau, **sans démarrage Core** ni ouverture
de compte. Verdict fermé `valid`/`invalid`, membres et couverture si valide,
code retour `0`/`2` ; aucun chemin, contenu HTTP/HTML, jeton, ligne de journal
ou exception dans la sortie. La commande ne crée **aucun ZIP** : la capture
elle-même se déclenche explicitement avec `cifereca --capture`, active Trace
pour cette session, et publie après fermeture une archive brute 0600 dans
Téléchargements XDG (ou `--capture-dir DIR`). La GUI reste une application
interactive : les actions utilisateur peuvent être **N+M** ; la validation
séparée du fichier n'est jamais une commande de synchronisation ou une preuve
de prêt. Cf. `docs/CORE-P1-4093-GUI-CAPTURE.md`.

**Retrait #5842 :** la famille `cifereca-cli paris-adept` entière, y compris `accounts`, `list`, `bind`, `unbind` et les audits, previews et validations, n'est plus exposée. Les fonctions de preuve et les liaisons Core/SQLite subsistent pour les traitements métiers autorisés. Le **diagnostic ADEPT multicomptes**, initialement différé en **P2 #5841**, est désormais exposé par `adept-diagnostic` (#5843), dans la portée locale décrite ci-dessus. Les anciennes documentations Paris/ADEPT décrivent des procédures historiques non exécutables via la CLI actuelle. Les anciens noms `kobo-audit` et `kobo-resume-preview` ne figurent pas non plus dans le parseur actuel.

**Analyseur externe Kobo (#3252, script hors Core)** : `scripts/kobo_final_verdict_summary.py` (O — lecture locale uniquement). Depuis la racine du dépôt, lancer `python -m scripts.kobo_final_verdict_summary CHEMIN-PRIVE.zip` pour extraire les compteurs fermés des rejets finaux. N'ouvre pas le Core, ne modifie aucune donnée, ne déclenche aucune connexion ni acquisition et ne publie aucun contenu brut du ZIP. Le dossier `scripts/` ne fait pas partie du package Core installable.

**Registre AST transversal par fonction #5048 (CI consultative)** : `scripts/ci_provider_ast_function_worklist.py`, exécuter `python3 -m scripts.ci_provider_ast_function_worklist --json`. Classe **T**, analyse statique locale des sources Core et des manifestes fournisseur ; compte les lignes AST physiques uniques, attribue une fonction et une responsabilité indicative, distingue les fournisseurs sans additionner les recouvrements. Aucune connexion, aucun import du code provider, aucune mutation SQLite. Le champ `review=unclassified` impose une revue humaine avant toute qualification comme décision métier. Le workflow `.github/workflows/provider-ast-inventory.yml` publie le JSON de travail comme artefact consultatif sur PR et sur `main` (2 jours). Sur PR, le résumé et le champ JSON `comparison` comparent les nombres de lignes par fonction entre la base de l’arbre de fusion et cet arbre, avec le même analyseur. En local, fournir `--baseline rapport-base.json`. Un delta nul indique un nombre stable, sans attester que les décisions sont identiques. Le rapport reste consultatif.

**Inventaire AST Kobo #5048 / #3196 (script autonome)** : `scripts/ci_kobo_ast_focus.py` ; lancer `python scripts/ci_kobo_ast_focus.py --json` depuis la racine du dépôt. **Classe T**, lecture seule de `src/cifereca/**/*.py` et des manifests des plugins installés ; aucune instanciation de provider, aucun accès à un compte, réseau ou écriture SQLite. La sortie JSON localise les lignes candidates d'AST Kobo, dédupliquées par fichier/ligne et non additionnables aux LOC dédiées. Ce relevé ne certifie ni atteignabilité ni propriété métier. Code retour non nul si un fichier analysé ne peut être parsé. Ne pas divulguer les sources privées avec le rapport.

**Métrique d'extraction Core/Plugin P0 #3196 (script read-only)** : `scripts/ci_kobo_core_line_inventory.py` ; lancer `python -m scripts.ci_kobo_core_line_inventory --json` depuis le dépôt. Le relevé **dédié** couvre les fichiers Python nommés Kobo de `src/cifereca/core/`, tout `src/cifereca/kobo/` et l'IHM `settings_legacy_kobo*.py` ; les lignes de commentaires et vides sont affichées séparément. Pour ne pas maquiller le volume résiduel, les lignes contenant littéralement « Kobo » dans les modules génériques sont comptées **à part**, sans prétendre couvrir les blocs dont seul le contexte est Kobo. Aucun plugin fournisseur, appel réseau, migration ou modification SQLite n'est exécuté. Le test `tests/test_core_p0_3196_kobo_line_budget.py` interdit un accroissement depuis le plafond figé après #5030 ; l'abaisser après chaque coupe validée.

## Expert : réconciliation de bibliothèque hors réseau

**Point d'entrée Core non installé comme commande shell :**
`python3 -m cifereca.core.library_reconciliation --database /chemin/library.sqlite3 --root 'IDENTITE=/chemin/EBooks'`
(plusieurs `--root IDENTITE=REPERTOIRE_ABSOLU` permis).
**Classe O**, sans ouverture des sessions fournisseurs, sans réparation ni
acquisition ; effectue un scan FS explicitement autorisé, inspecte un
instantané SQLite local (y compris capture WAL isolée lorsque disponible)
et renvoie sur stdout un JSON **fermé** : inventaire, groupes de preuves,
chemins persistés et candidats bibliographiques classés. Une absence issue
d'un inventaire incomplet n'atteste pas un fichier définitivement manquant.

L'option **`--private-report /chemin/rapport.json`** passe en **O+E** :
création exclusive 0600 d'un JSON local contenant **chemins, titres,
identifiants et SHA**, qui ne doit pas être publié automatiquement. Ce
fichier est distinct du ZIP fermé `sync run --report` et du ZIP du journal.
Le module `src/cifereca/core/library_wal_image.py` est un **enfant
technique interne** de capture WAL (arguments positionnels internes et octets
privés sur stdout) : **ne pas l'invoquer comme outil opérateur**. Il peut
ouvrir des descripteurs et prendre des verrous de capture éphémères mais ne
répare pas la base de la bibliothèque.

**Préférence :** commencer par `cifereca-cli acquisition-audit` pour une
source connue et exacte. Mobiliser l'exploration experte seulement pour une
analyse transversale des origines / fichiers orphelins nécessitant des
racines explicitement autorisées ; ne jamais déduire une permission Adobe ou
un OriginLink du seul titre/SHA.

## Autres points d'entrée : hors cible du diagnostic de bibliothèque

Les **cinq** scripts installés dans `pyproject.toml` sont `cifereca`
(interface application), `cifereca-cli` (diagnostic/administration),
`cifereca-update` (mise à jour), `cifereca-update-dev` (snapshot de
développement), `cifereca-plugin-test` (contrôle de package).
Les deux `update` modifient l'installation : **M**, jamais une lecture seule.

**Sous-processus internes Core, non recommandables comme commandes opérateur :**
`src/cifereca/core/notice_consolidator_worker.py` est le worker Linux de
consolidation descriptive et de rejeu santé fournisseur (`--provider-health-replay`).
Le parent Core fournit une enveloppe JSON bornée sur stdin, des faits admis,
les sources vérifiées et leur empreinte ; le worker applique limites de CPU,
mémoire et confinement seccomp avant exécution du plugin. Il ne constitue pas
une CLI autonome de diagnostic, ne doit pas être lancé directement par Backlog
et ne confère aucun droit, accès réseau ou preuve de publication. Le lecteur
`library_wal_image.py` est également un enfant interne du rapprochement local.
Les modules Core installés avec garde `__main__` ou parseur sont vérifiés par
le même détecteur AST que les points d'entrée plugins, dans le test de dérive
`tests/test_core_p1_3913_diagnostic_tool_inventory.py` ; aucun import ou lancement
des candidats inventoriés.


Scripts autonomes identifiés par recherche du code (`__main__` /
`ArgumentParser`), regroupés par responsabilité :

| Famille | Chemins de scripts observés | Classe / raison d'exclusion |
|---|---|---|
| Packaging/release | `scripts/package-plugin.py`, `package-all-in-one.py`, `package-dev-snapshot.py`, `package_partial_plugins.py`, `package_full_release.py`, `prepare-admitted-wheelhouse.py`, `attest-wheelhouse.py`, `check_release_inventory.py`, `verify-packaging.py` | **T/M** : créent/vérifient des artefacts, pas de preuve d'acquisition réelle. |
| CI / qualité | `scripts/ci_task_admission_inventory.py`, `scripts/ci_test_collection_inventory.py`, `scripts/ci_test_core_consumer_graph.py`, `scripts/ci_provider_core_coupling_inventory.py`, `scripts/ci_provider_core_coupling_report.py`, `scripts/ci_provider_document_authority.py`, `scripts/ci_bnf_reader_gate.py`, `ci_lending_conformance_gate.py`, `ci_numilog_core_release_gate.py`, `ci_plugins_only_receipt_gate.py`, `ci_plugin_httpx_boundary.py`, `ci_core_release_preflight.py`, `ci-full-release-install-gate.py`, `ci_select_core_push.py`, `ci_select_plugin_tests.py`, `ci-select-core-tests.py`, `ci-select-e2e.py`, `ci-export-e2e-summary.py`, `ci-validate-gtk-relay-cache.py` | **T** : gates, sélecteurs et tests de distribution. Pas de commande de triage utilisateur. |
| Recette jetable | `scripts/recette.py` | **T/M** sur environnement jetable : `verify`, `destroy`, `_run`, `_stop` ; peut créer/détruire son sandbox. Ne jamais confondre avec `recette-doctor.py`. |
| Administration des branches Git | `scripts/nettoyer_branches_git.py`, `scripts/nettoyer_branches_git_stream.py` | **M potentiellement destructrice** : `--apply`, `--yes` / `--force-divergent` et garde des branches ; jamais des outils de diagnostic applicatif. |
| Simulation / E2E | `simulation/datasetctl.py`, `simulation/e2e_fixtures.py`, `simulation/plugin_coverage.py`, `simulation/plugin_scenarios.py`, `simulation/adept/fake_kobo_adept_cli.py`, `simulation/Epub/gen_fake_epubs.py`, `e2e/run.py` et `e2e/*_probe.py` | **T** : fixtures/services fictifs, captures et recettes GTK ; isolation des données production obligatoire. |
| Transformation de livres | `src/plugins/epub_optimizer/cifereca_epub_optimizer/cli.py` (`input`, `-o/--output`, `--profile`, `--max-uncompressed-mb`, `--json`) | **M** sur fichier de sortie ; conversion, pas diagnostic d'acquisition. |

## Points d'entrée directs dans les packages plugins — inventaire statique

Le scan des `src/plugins/**/*.py` repère les vrais points d'entrée par garde
AST `if __name__ == "__main__"` et/ou construction d'un parseur
`argparse.ArgumentParser`, **sans importer ni exécuter les plugins**.

Pour vérifier un **checkout source** (agent backlog ou développeur) :

```sh
python3 -m cifereca.core.plugin_entrypoint_inventory --root /chemin/vers/cifereca --json
```

**Classe O/T** : parcourt et analyse uniquement les sources Python présentes sur
disque ; ne déclenche aucune commande provider, requête réseau, opération SQLite,
optimisation EPUB ou plugin runtime. Le rapport comporte uniquement les chemins
**relatifs**, la classe de risque et la raison connue : `status=complete`
(code 0) lorsque tous les points d'entrée sont classés ; `needs_review`
(code 2) avec `unclassified` ou `removed` si un nouvel exécutable est apparu
ou qu'un précédent a disparu. L'absence de checkout donne `unavailable`
(code 2). **Ce rapport ne prouve pas les effets d'une future implémentation** :
un humain doit examiner le code et réviser le registre.
Les modules `tests/test_*.py` n'établissent pas à eux seuls une commande
opérateur. Les six exécutables ci-dessous sont classés par leurs effets,
indépendamment de leur présence dans une installation donnée :

| Chemin effectif | Commande / paramètres | Effet attestable et précautions |
|---|---|---|
| `src/plugins/provider-numilog/cifereca_numilog_capture_replay.py` | `PYTHONPATH=src/plugins/provider-numilog python3 -m cifereca_numilog_capture_replay CAPTURE.zip` | **F** : lit une capture HTTP ZIP **privée déjà existante**, compte les requêtes GET publiques qualifiées et compare localement les formes de réponses ; ne contacte aucun fournisseur, n'écrit pas la capture et n'exporte ni URL, ni en-tête, ni contenu brut. La capture contient potentiellement des secrets : **ne jamais publier le ZIP**. L'évaluation locale ne confère aucun droit ni attestation fournisseur. |
| `src/plugins/provider-numilog/numilog_delivery_diagnose.py` | `python3 src/plugins/provider-numilog/numilog_delivery_diagnose.py JOURNAL.zip [--task-ref REF] [--json]` | **F** : analyse hors réseau d'une archive **déjà créée**, aucun placement EPUB ni résultat d'emprunt attesté. Les archives sources peuvent contenir des secrets. |
| `src/plugins/recommendations/trace_report.py` | `python3 src/plugins/recommendations/trace_report.py [LOG|-]` | **F** : lecture de logs de performance (stdin `-` par défaut), statistiques ; **ne pas publier les lignes brutes**. |
| `src/plugins/epub_optimizer/cifereca_epub_optimizer/cli.py` | `python3 -m cifereca_epub_optimizer.cli INPUT [-o OUTPUT] [--profile ID] [--max-uncompressed-mb N] [--json]` (dans le venv où **cette distribution plugin** est installée) | **M** : lit l'ouvrage d'entrée et écrit un EPUB transformé, avec capacité de consommation CPU/mémoire ; `--json` ne rend **pas** l'opération passive. Aucun prêt/sync déclenché. |
| `src/plugins/epub_optimizer/tests/benchmark_optimizer_cpu.py` | `python3 src/plugins/epub_optimizer/tests/benchmark_optimizer_cpu.py [--repetitions N] [--heavy-images N] [--width N] [--height N] [--baseline-root DIR] [--baseline-ref REF]` | **T/M** : génère des EPUB/PDF synthétiques, lance des transformations et peut écrire un baseline ; dépendances `Pillow`/`PyMuPDF`. Benchmark destructeur **sur son espace de travail jetable**, pas un audit d'une bibliothèque réelle. `--sample`/`--workers` sont des paramètres internes de processus enfant. |
| `src/plugins/epub_optimizer/tests/gtk_cpu_responsiveness.py` | `python3 src/plugins/epub_optimizer/tests/gtk_cpu_responsiveness.py` sous le harnais GTK4/Xvfb déjà installé (`CIFERECA_GTK_PACKAGE_ROOT`, `CIFERECA_GTK_BASELINE` optionnels) | **T/M** : démarre une **vraie fenêtre GTK** et un TaskBroker ; crée/transforme des EPUB/PDF **synthétiques** en répertoire temporaire, teste 1/2/4 workers et la réactivité. Pas de compte, pas de preuve de prêt/Sync ; **ne pas lancer depuis le rôle backlog** ni sur une session graphique utilisateur non isolée. |

**Garde de dérive :** `tests/test_core_p1_3913_diagnostic_tool_inventory.py`
compare les points d'entrée réellement détectés dans les plugins à ce
registre et exige une classification lors de toute addition/suppression.
Les nouveaux modules `__main__` doivent être revus pour leur impact réel,
sans jamais être exécutés automatiquement par le rôle backlog.

## Scripts shell et wrappers : inventaire des points d'entrée non Python

Les scripts bash ci-dessous sont **outillage de recette ou d'environnement**,
pas des commandes de diagnostic du catalogue utilisateur. Les seuls exemples
réutilisables en lecture seule depuis les aides ci-dessus sont `doctor`,
`sync list`, `acquisition-audit`, les analyseurs de fichiers explicitement
identifiés et l'audit expert SQLite. Aucun wrapper ci-dessous n'accorde une
autorisation d'acquisition.

| Script / wrapper | Effet et garde |
|---|---|
| `scripts/ci_core_wheel_inventory.py` | **T** : `python scripts/ci_core_wheel_inventory.py <wheel>` lit le ZIP Core local, vérifie les entrées autorisées et obligatoires, refuse les entrées étrangères, doublons et chemins invalides, affiche le nombre d’entrées, la taille et le SHA-256 ; échec non nul si inventaire invalide. Aucune installation, mutation, bibliothèque ou connexion réseau. |
| `scripts/ci-headless-core-witness.py` | **T/M** : témoin B4 de distribution synthétique, exécuté par le smoke sur une roue installée (Python 3.11) avec SHA attendu exact, quatre processus et racines neuves dédiées HOME/XDG, sans GI ni I/O fournisseur ; écrit uniquement le corpus fictif et son état dans ces racines. Aucun diagnostic ou donnée utilisateur. Ne pas exécuter sur un environnement utilisateur. |
| `tests/headless_t3_witness.py` | **T/M** : témoin T3 seed/reopen, publication canonique synthétique et journal persistant, processus isolés et roue installée attestée ; uniquement données fictives dans une racine jetable. |
| `tests/headless_t3_packages.py` | **T/M** : témoin T3 quarantine/consent/consent-reopen/nominal/nominal-reopen ; installe des archives synthétiques et un bundle source exact dans des racines jetables, sans réseau fournisseur, avec namespace réseau OS obligatoire. Jamais sur un environnement utilisateur. |
| `scripts/ci-smoke-installed-wheel.sh` | **T/M** : vérifie l’inventaire réel du ZIP et les self-tests positifs/négatifs, crée un venv, installe le wheel, contrôle les dépendances et la provenance, exerce les commandes installées, rejoue B4 sous Python 3.11 si le SHA CI attendu est fourni (isolation réseau OS si disponible et garde Python), qualifie les sept phases T3 séquentielles avec namespace réseau OS obligatoire, prépare un bundle officiel et son inventaire source attesté, nettoie les racines jetables ; `CIFERECA_SMOKE_VENV` peut désigner un venv existant **effacé**. Aucun appel fournisseur réel ni diagnostic utilisateur ; seul Reference synthétique est utilisé pour le consentement. |
| `scripts/ci-install-gtk-e2e-runtime.sh` | **M hôte privilégiée** : peut appeler `sudo apt-get install/update` ; **interdit comme simple contrôle de bibliothèque** ou sur VM sans autorisation d'installation. |
| `scripts/ci-plugins-only-runtime-gate.sh` | **T/M** sur XDG jetable : `rm -rf` de sa racine de gate, véritable installation Core/update ; `CIFERECA_P0_GATE_ROOT` à garder isolée. |
| `scripts/ci-plugins-only-historical-core-gate.sh` | **T/M** sur XDG jetable et tag historique ; détruit/recrée sa racine et installe Core de test, sans effet sur données utilisateur si le gate reste isolé. |
| `scripts/ci-run-plugin-tests.sh` | **T** : lance pytest sur les plugins ou cibles fournies ; tests susceptibles de créer des artefacts jetables. |
| `environnements/chatgpt-work/work` | **T/M** : bootstrap d'un venv de travail ou exécution d'un outil ; dépend de `env.sh` et de l'environnement isolé. |
| `environnements/chatgpt-work/run-cifereca` | **N/M possibles** : lance la **vraie application** sous HOME jetable, suivant sa configuration et `CIFERECA_CMD`; n'est pas un audit passif. |
| `environnements/openai-chat-debian/headless` | **T** : wrapper du lanceur GTK Python pour recettes headless. |
| `environnements/openai-chat-debian/gtk-python` | **T** : adapte l'environnement Python/GTK avec `env.sh` ; exécute les arguments passés, dont les effets dépendent de l'exécutable. |
| `environnements/openai-chat-debian/capture-app` | **T** : lance capture GTK/fixtures ; captures et artefacts de test restent à protéger selon leur contenu. |
| `environnements/openai-chat-debian/run-cifereca` | **N/M possibles** : lance Cifereca sous HOME de runtime, sans transformer ses actions en lecture seule. |

Les fragments shell intégrés aux **workflows** CI ne sont pas une interface
CLI stable : leurs permissions et effets sont définis par chaque job et par
ses secrets, non par un simple `--help`. Les scripts d'administration de
branches Git restent classés **destructeurs** dans la table précédente.
Les wrappers environnementaux ne doivent pas être exécutés par le rôle backlog.

## Matrice de triage : une commande, un type de preuve

| Symptomatique | Première étape recommandée | Preuve nécessaire ensuite, si l'étape ne suffit pas |
|---|---|---|
| Core, DB, plugins ne démarrent pas | `cifereca-cli doctor --json` | Rapport technique + version/commit ; **ne pas** déclencher de sync comme sonde. |
| Fournisseur ou compte invisible / source OFF | `cifereca-cli sync list --provider P --identity I --json` | Statut de liaison et de consentement. Aucun GET ni preuve de catalogue complet. |
| Fichier déclaré local mais manquant | `cifereca-cli acquisition-audit --provider P --identity I --verify-files --json` | Classification exacte et SHA/Placement/OriginLink, sans réparation automatique. |
| Fichiers orphelins ou incohérence **entre** plusieurs sources/profils | `python3 -m cifereca.core.library_reconciliation --database BDD --root 'I=/chemin/autorisé'` | Observation experte hors réseau : JSON fermé. `--private-report FICHIER.json` ajoute un export privé contenant chemins/titres/SHA ; ne pas publier. Jamais de réparation implicite. |
| Sync réellement demandée ; bilan avant/après | `cifereca-cli sync run --provider P --identity I --confirm --report ./sync.zip --json` | ZIP de rapport **fermé**. Demander seulement le rapport nécessaire, pas de trace brute par défaut. |
| Refus HTTP persistant identifié sur une source choisie | Refaire **uniquement avec consentement**, ajouter `--trace-export ./http.zip --confirm-trace-export` à `sync run` | ZIP HTTP brut local privé : **ne pas transmettre** avant vérification des credentials/URL signées et décision de partage. La trace HTTP ne certifie pas la finalisation. |
| Numilog : refus ou preflight ancien dans un journal déjà disponible | `python3 src/plugins/provider-numilog/numilog_delivery_diagnose.py JOURNAL.zip --json` | Codes et actions de livraison ; poursuivre avec `acquisition-audit` pour les fichiers physiques. |
| Numilog : structure HTML inconnue, capture **déjà disponible** | `python3 scripts/numilog_html_shape.py --context book-detail CHEMIN.html` | JSON de forme ; jamais la page privée brute en issue publique. |
| BnF-Prêt : ACSM obtenu mais livre absent | `cifereca-cli acquisition-audit --provider bnf-pret --identity I --verify-files --json` | Distinguer reçu/staging, transfert ADEPT, Placement final, OriginLink. Statut partiel des prêts ≠ retour attesté. |
| BnF-Prêt : signal DOM d'emprunt introuvable dans une capture **déjà disponible** | `python3 scripts/bnf_borrow_dom_probe.py --page detail < PAGE_PRIVEE.html` (ou `--page profile`) | Seulement la structure DOM et le statut de reconnaissance ; **ne qualifie jamais le consentement, le quota, l'éligibilité ou l'autorisation de POST**. Ne pas publier le HTML privé. |
| Kobo : état local ou rattrapage envisagé | `cifereca-cli acquisition-audit --provider kobo --identity I --credential C --account-id A --verify-files --json` | Audit local exact. Si une livraison d'édition est explicitement demandée et admise, `kobo-sync-edition` avec `--confirm` ; jamais comme sonde. |
| Échec d'install d'un plugin | `cifereca-cli plugin diagnose PLUGIN_ID` | Version/manifest et diagnostic plugin ; `plugin deps-repair` est une mutation, pas une sonde. |

## Cas limites et responsabilités

1. **0/1/N sources** : choisir par `sync list` ; `sync run` et `acquisition-audit` refusent les ambiguïtés. La seule identité n'autorise jamais une source étrangère.
2. **Lecture d'une source ≠ exhaustivité** : inventaire partiel, une page HTML, un HTTP 200, un ACSM ou un fichier de staging n'attestent ni droit complet, ni EPUB vérifié, ni OriginLink.
3. **Rapport ZIP ≠ journal brut ZIP ≠ trace HTTP ZIP** : producteur et schéma différents. Le lecteur `numilog_delivery_diagnose.py` accepte spécifiquement **le journal brut canonique**, **pas** `sync --report` ni `--trace-export`. Le lecteur distinct `cifereca_numilog_capture_replay.py` analyse les captures HTTP historiques, ciblées et GUI déjà disponibles ; avec le validateur public optionnel `cifereca.plugin_api.capture_session_zip`, il vérifie les membres et empreintes du ZIP GUI ouvert et accepte son enveloppe jusqu'à 3004 membres. Les autres formats et anciens Core restent limités à 2001 membres ; les limites de lecture de l'index (4 Mio) et des corps restent inchangées. Aucun de ces verdicts ne prouve une acquisition.
4. **Backlog ne lance rien** : il choisit l'outil déjà livré, fournit la commande et les précautions au propriétaire/à l'utilisateur, puis qualifie les preuves reçues. Un outil de correction ne devient pas un audit par son nom.
5. **Frontière de clôture #3913** : les scripts Python directs de `scripts/`, les wrappers shell CI/environnements identifiés et les points d'entrée installés sont classés et couverts par un garde de dérive. Le contrat ZIP v1 producteur/lecteur est partagé depuis #4003 et #4004 ; le test end-to-end #4009 vérifie sa délégation réelle. La **preuve métier** post-staging → Placement → OriginLink relève du **ticket P0 #3909**, clôturé completed ; sa réception historique ne permet pas d'annoncer une nouvelle publication sans attestation. Aucune suppression de wrapper historique ni changement de moteur par ce registre.

**Code de référence :** `src/cifereca/cli.py`, `src/cifereca/support_diagnostic.py`,
`src/cifereca/core/{acquisition_audit,sync_report,diagnostic_journal_zip,library_reconciliation,library_wal_image}.py`,
`src/plugins/provider-numilog/numilog_delivery_diagnose.py`,
`scripts/numilog_html_shape.py`, `src/plugins/recommendations/trace_report.py`,
`pyproject.toml`. Requalifier la classe d'effets après toute mutation des
parcours, pas seulement après changement de documentation.


### Audit statique de la neutralité fournisseur (P0 #5048/#5057)

`scripts/ci_provider_core_coupling_inventory.py` (**F — lecture locale autonome, contrôle de CI**) :
`python -m scripts.ci_provider_core_coupling_inventory --json` inventorie les imports
et comparaisons AST de noms fournisseurs dans les modules Python installés
`src/cifereca`, en excluant les plugins externes. Il n'importe pas le runtime,
n'ouvre ni SQLite ni les fichiers de la bibliothèque et ne fait aucun appel réseau
ou écriture. Sa sortie JSON signale séparément les erreurs de parsing et les
couplages statiques ; elle ne démontre ni accessibilité du chemin ni absence
d'import dynamique. Le code de sortie non nul signale une erreur de parsing.
Les noms de providers sont définis par défaut et surchargeables avec
`--providers` ; ce n'est pas une permission de connexion/acquisition.

### Contrôle monotone des nouveaux couplages Core (P0 #5057)

`scripts/ci_provider_coupling_delta_gate.py` (**F — contrôle local des objets Git,
utilisé en PR CI**) : exécuter `python3 -m scripts.ci_provider_coupling_delta_gate
--base-ref <SHA_BASE_40> --head-ref <SHA_HEAD_40>`. Cette commande lit
exclusivement les objets Git committés des fichiers Python ajoutés ou modifiés
dans `src/cifereca/` (pas `src/plugins/`, ni bibliothèque utilisateur), puis
compare par fichier, catégorie et provider le nombre de signaux AST
d'import et de comparaison. Une augmentation, un Python non analysable ou
une référence Git invalide fait échouer le contrôle. Une diminution de dette
est admise ; une suppression de fichier n'en réintroduit pas.

La commande n'importe ni Core ni plugin, ne fait ni requête fournisseur ni
écriture. Elle n'est **pas une preuve de reachability** et ne détecte pas les
dispatchs indirects ou dynamiques. La PR CI utilise les SHA exacts de GitHub
après `actions/checkout` avec historique complet. Ne jamais passer de branche
mutable à la place d'un SHA de 40 caractères.

## Interpréteur Python du Core actif

`cifereca-python` est publié dans le même répertoire de commandes que `cifereca` par l'Updater Core. Il exécute `current/.venv/bin/python` à chaque invocation et suit les mises à jour et rollbacks, sans se rabattre sur le Python système. Exemples :

```sh
cifereca-python --version
cifereca-python -m cifereca.core.missing_placements_cli --help
cifereca-python -c 'import sys, cifereca; print(sys.executable)'
```

Attention : `cifereca-python` est un interpréteur complet, **pas** une commande de diagnostic intrinsèquement non mutatrice. `missing_placements_cli` est en lecture seule ; d'autres modules peuvent lancer du réseau ou des mutations. Ne pas copier sorties contenant chemins privés ou identifiants dans les tickets. `pytest` exige que les tests et la dépendance soient présents, ce qui n'est pas garanti dans une installation.


**Inventaire des admissions task/batch #5833/#5851 (classe T)** : depuis un checkout source propre au SHA à qualifier, lancer `python3 scripts/ci_task_admission_inventory.py`. Analyse AST des fichiers Python suivis Core et plugins hors tests, sans import ni exécution des modules analysés, sans réseau ni I/O SQLite. Sites d'admission, références indirectes, fonctions non résolues et signaux de navigation à qualifier ; le SHA déclaré identifie HEAD, pas les modifications locales non commitées. Ne constitue ni preuve de reachability runtime ni autorisation d'exécution. Workflow dédié `.github/workflows/p0-task-admission-inventory.yml` (déclenchement ciblé ou manuel). Rapport consultatif.


**Microbenchmark SHA physique #6936 (classe T, environnement isolé)** : `PYTHONPATH=src python3 scripts/benchmark_physical_sha.py --files 32 --size-mib 1 --passes 7`. Génère uniquement des fichiers synthétiques temporaires distincts (corpus borné à 512 Mio, 1–12 passes, 1/2/4 lecteurs), compare les lecteurs Core réels, vérifie les digests et nettoie le dossier temporaire. Aucun chemin utilisateur fourni, aucune initialisation de bibliothèque, connexion fournisseur, acquisition ou mutation productive. Mesures Linux sur cache filesystem chaud, I/O logique/physique, CPU, latences et RSS cumulatif ; ne prouve ni gain disque froid ni autorité Artifact/Placement. À exécuter sur checkout de test, pas sur une bibliothèque réelle. Référence : `docs/CORE-P0-6936-PHYSICAL-SHA-BENCHMARK.md`.


**Triage qualité des tests #8216 (classe T, checkout source isolé)** : `scripts/ci_test_quality.py` — `python -m scripts.ci_test_quality --output /tmp/test-quality.json` ou `python -m scripts.ci_test_quality --base-ref SHA_BASE --head-ref SHA_HEAD`. Lecture AST des sources de tests et objets Git, sans exécuter les tests ni importer Core/plugins, sans réseau ni accès bibliothèque. Écriture uniquement du rapport au chemin explicitement fourni ; choisir un fichier temporaire dédié. Signaux consultatifs, aucune suppression automatique, aucune preuve d'équivalence fonctionnelle. Référence : `docs/CI-P0-8216-TEST-GOVERNANCE.md`.
