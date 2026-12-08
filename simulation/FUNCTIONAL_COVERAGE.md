# Couverture fonctionnelle du simulateur — #772

Base auditée `main` à `7afc3e306cfca132c32cfb9fedc23baf6bd39f5f`. La tranche éditoriale initiale est `86bdafe033c10f8f61898d6957673e7ffc716256` et sa correction d'inventaire est `737ff5ce373eead65e2b9512ba3d42e3013e2fa2`. Le HEAD exact des compléments et son run sont consignés dans le ticket. [PR #8679](https://github.com/pzia/cifereca/pull/8679) · [CI de la correction](https://github.com/pzia/cifereca/actions/runs/47564669921) · [Ticket #772](https://github.com/pzia/cifereca/issues/772)

Dernière qualification du socle sur `192d39c62bed5de7bba48a5c37eed65458f952dc`. La suite Simulation compte 103 PASS sous Xvfb et D-Bus. L'inventaire strict classe 29/29 packages. Les 26 PASS déclarés de B7 restent non vérifiés, faute du candidat. [Reçu du socle](https://github.com/pzia/cifereca/issues/772#issuecomment-7526273454) · [Réception Backlog](https://github.com/pzia/cifereca/issues/772#issuecomment-7526416825)

## Périmètre et dénominateurs

- **29 packages distribués** d'après les manifestes `src/plugins/*/cifereca-plugin.json`. [L'inventaire strict](PLUGIN_COVERAGE.md) détaille les rôles, routes, données et témoins par package. Les pages intégrées au Core (Recherche, Bibliothèque, Emprunts et Configuration) sont comptées dans les familles ci-dessous et dans aucun de ces 29 packages.
- **12 services simulés**, dont six associés à des identifiants de plugins et six sans activation automatique. Ces six services restent accessibles pour des tests et recettes ciblés. [Catalogue](services/catalog.toml)
- **9 profils `datasetctl`** et **2 recettes E2E reproductibles** (`empty` et `smoke`), décrites dans [le guide du harnais](README.md). `ux-small`, `ux-all` et `ux-errors` activent le [corpus spécialisé](plugin_scenarios.py) V6 de 16 fichiers. Les profils Recherche, Bibliothèque, Paris et Ebooksgratuits visent un sous-ensemble. Les recettes E2E ont leurs propres runtimes, sans copie du store utilisateur. Les autres profils reproduisent le store installé par défaut. Pour qualifier ces profils hors ligne, utiliser un store de plugins synthétique explicite.
- **17 familles de parcours** regroupent les fonctionnalités livrées par entrée utilisateur et par risque partagé. Une famille peut couvrir plusieurs packages et un package peut contribuer à plusieurs familles. Les configurations UI, les captures et l'inventaire des composants natifs de [#3690](https://github.com/pzia/cifereca/issues/3690) restent des preuves distinctes. Les parcours agents et exports concernés par [#8653](https://github.com/pzia/cifereca/issues/8653) restent qualifiés par leur chantier propriétaire.

## Matrice des parcours

**D** désigne les données versionnées et reproductibles. **M** désigne le moteur, le lecteur, le contrat ou l'adaptateur exercé. **I** désigne une intégration dans une entrée applicative (CLI, cache applicatif, état Core durable ou hôte). **G** désigne un parcours GTK exécuté et **T** une recette sur matériel, compte ou fournisseur réel.

**C** signifie couvert au niveau et pour le scénario indiqué. **P** signifie qu'une partie de la famille est prouvée. **A** signale une lacune sans scénario identifié. **NV** signale une preuve à vérifier, dont les recettes historiques. **—** indique un niveau sans objet.

| Famille et parcours actifs | Fixture ou scénario → contrat effectivement exercé | D | M | I | G | T |
|---|---|:-:|:-:|:-:|:-:|:-:|
| 1. Harnais, démarrage et réinitialisation | [Lifecycle](tests/test_specialized_lifecycle.py), [fixtures E2E](tests/test_e2e_fixtures.py) et [cycle OPDS](tests/test_datasetctl_smoke.py) → seed, V6, réparation SHA-256, isolation XDG et nettoyage. Dans le témoin ajouté, OPDS démarre réellement puis le port Paris occupé provoque un échec. La préparation arrête OPDS et conserve ses journaux. Le cycle `ux-small` du socle a vérifié douze services actifs puis douze arrêtés. | C | C | C | — | — |
| 2. Bibliothèque locale, profils et Récents | [empty/smoke](e2e-fixtures/) et [ux-small](profiles/ux-small.toml) → `catalog-scan` et `catalog-list` depuis la roue installée (0/3/100 notices, dont 70 et 30 pour les deux identités). Identifiants stables et zéro nouvel artefact ou placement au rejeu. Le sous-contrôle GTK Bibliothèque/Récents hors ligne passe. La [recette complète](../e2e/book_detail_probe.py) échoue ensuite localement sur la réserve N3 décrite ci-dessous. | C | P | P | P | — |
| 3. Recherche publique, pagination et acquisition libre | [Recherche GTK](../e2e/search_filter_probe.py) → zéro visible, filtres, isolation A/B/A et rejet d'une réponse tardive. [Témoin d'erreurs](../e2e/public_fault_search_probe.py) → vrais adaptateurs EbooksGratuits, Kobo et Baen, 429/503 puis reprise 200 et absence d'acquisition implicite. Gallica et Gutenberg ont chacun parcouru deux pages distinctes de 50 notices via le faux OPDS et renvoyé zéro pour une requête sans correspondance. La pagination distante en GTK et le fournisseur BiblioAccess restent à qualifier. | P | P | P | P | NV |
| 4. Catalogues privés et livraisons Kobo/Numilog | [Kobo](tests/test_kobo_negative_protocol_p0.py) et [Numilog](tests/test_numilog_negative_protocol_p0.py) → identité et token fictifs, catalogue, pagination, expiration et octets d'erreur. Le fournisseur actif, les droits et la reprise depuis la fenêtre principale restent à vérifier. | C | P | NV | NV | NV |
| 5. Emprunts, historique et PNB | [Paris PNB](tests/test_paris_pnb_negative_protocol_p0.py) → contrat du faux service. Le parcours du vrai plugin Paris installé jusqu'à GTK a vérifié deux identités (12 et 0 prêts), 401/429/503, reprise et rejet de la publication tardive A→B et A→B→A. La présentation de l'erreur tardive reste en défaut. Le [témoin BnF](../e2e/bnf_cover_probe.py) passe avec ses données synthétiques. | P | P | P | P | NV |
| 6. Transport de données et erreurs hors ligne | [Transport HTTP](tests/test_http_negative_contracts.py) → vrai transport, 429/503, délai, MIME et taille, redirection et atomicité du téléchargement local. Les frontières Core de reprise ont une [réception historique](PLUGIN_COVERAGE.md#réception-technique-773--preuves-exécutées-distinctes-de-linventaire-statique). | C | C | NV | — | NV |
| 7. Sync, transfert explicite et réconciliation d'acquisitions | `publication-cases.json` et faux inventaires → données de rapprochement et scénarios Core référencés dans [#773](PLUGIN_COVERAGE.md#publication-et-maintenance--773). La boucle complète, les révocations et la reprise sous une vraie session ne sont pas établies pour ces profils. | P | NV | NV | NV | NV |
| 8. Publication, déduplication et maintenance | [JDD Publication](tests/test_plugin_scenarios.py) → corpus et SHA, profils séparés, keeper et collisions. Les consommateurs SQLite/maintenance ont une [réception historique](PLUGIN_COVERAGE.md#publication-et-maintenance--773). Les brokering et suppressions sont réservés au périmètre propriétaire. | C | P | NV | NV | — |
| 9. Optimisation EPUB/PDF et profil appareil | Corpus V6 EPUB/PDF → signatures et octets synthétiques vérifiés par le [test des fixtures](tests/test_plugin_scenarios.py). Moteurs, broker et GTK EPUB ont une [réception historique](PLUGIN_COVERAGE.md#publication-et-maintenance--773). PDF dans le runtime GTK et matériel non qualifiés ici. | C | NV | NV | NV | NV |
| 10. ADEPT et stockage amovible | [Cinq profils ADEPT fictifs](tests/test_adept_profile_simulation.py) → commandes, profils incomplets/expirés et refus, vrai `KoboAdeptRuntime` avec CLI synthétique. Stockage USB, provisioning et DRM réels nécessitent des preuves propres. | P | P | P | A | NV |
| 11. Critiques littéraires | [Scénarios moteur](tests/test_editorial_scenarios.py) et [serveur éditorial](tests/test_editorial_http_service.py) → vrais RSS/JSON Feed, provenance, déduplication, éditions ambiguës et distinction invalide/vide. Le widget réel consomme le RSS injecté lors d'une action explicite et recharge le cache persistant. Abonnements et démarrage depuis la MainWindow restent à qualifier. | C | C | P | P | NV |
| 12. Constellations et navigation | [Corpus et moteur](tests/test_editorial_scenarios.py) → graphe, promenades, classements et cache par identité. [Recette GTK](../e2e/constellations_detail_probe.py) → vrai plugin, hôte et rendu de détail avec son propre corpus, retour à l'origine, rejet de callbacks après identité/désactivation. Le JSON V6 n'est pas injecté dans la bibliothèque de cette recette. | C | C | P | P | — |
| 13. Accueil et recommandations | Bibliothèque synthétique et [scénarios GTK de l'Accueil et de Recommandations](../e2e/README.md) → témoins pour rendu et contexte. Leur rattachement automatisé au corpus multi-identités, aux états vide/partiel et aux échecs est à qualifier. | P | NV | NV | NV | — |
| 14. Métadonnées et consolidation d'âges | [JDD spécialisés](tests/test_plugin_scenarios.py) et [adaptateurs éditeurs](tests/test_publisher_http_edges.py), [Milan](tests/test_milan_fixture_edges.py) → ensembles reproductibles, formats, âges et ISBN, actifs au niveau adaptateur. Aucune page Jeunesse livrée. | C | P | NV | — | NV |
| 15. Status, Diagnostics et configuration locale | [Status](../src/plugins/status-page/tests/test_status_page.py) → route, brokers et snapshots de test, rejet d'une lecture tardive dans les sources de test. [Diagnostics/Configuration](../e2e/README.md) → témoins distincts. Aucune activation automatique de Status dans les profils du simulateur. | P | NV | NV | NV | — |
| 16. Capture navigateur, dossiers agents et exports | Témoins [Browser Recorder](../src/plugins/browser-recorder/tests/) et travail [#8653](https://github.com/pzia/cifereca/issues/8653) → cas synthétiques du côté des propriétaires. Aucune capture authentifiée ni fixture fonctionnelle de ce parcours dans le simulateur. | A | NV | NV | NV | NV |
| 17. IA et consentement | [Fixture LLM loopback](common/llm_http_fixture.py) et [scénarios Configuration IA](../e2e/README.md) → témoins hors ligne et appels explicites dans les sources de test. Aucune exécution distante ni preuve terrain dans ce mandat. | P | NV | NV | NV | NV |

Les niveaux **D**, **M** et **I** s'appliquent aux **17** familles, **G** à **14**, et **T** à **11**. Les familles et les packages ont chacun leur dénominateur. Un PASS exige une preuve exécutée. Les fonctions retirées (page Jeunesse, ancien dev-updater, commandes de réservation retirées) sont exclues des parcours nominaux. Les données d'âge restent disponibles pour les adaptateurs et la consolidation. Les fournisseurs expérimentaux présents restent visibles avec leur limite. [Test du refus des réservations retirées](tests/test_retired_booking_http.py)

La matrice précédente comptait 5/17 familles avec un témoin d'intégration et 2/14 avec un témoin GTK. Les preuves exécutées portent ces nombres à **7/17 en intégration et 5/14 en GTK**, en comptant les statuts C et P. Aucune preuve terrain dans cette tranche. [Reçus d'exécution](https://github.com/pzia/cifereca/issues/772#issuecomment-7526273454)

## Avant et après

| Observation | Sur la base auditée | Après les compléments |
|---|---|---|
| Classement statique des packages | 28/29 classés, `status-page` absent. 26 référencent un contrat, 25 une erreur/hors ligne et 9 un témoin GTK. | 29/29 classés, strict vert. 27 référencent un contrat, 25 une erreur/hors ligne et 11 un témoin GTK. Les trois compteurs mesurent la présence de sources. |
| Harnais local | **96 PASS, 3 échecs** sur 99 tests. Les trois échecs concernent `status-page`. Sur le premier draft, les trois nouveaux tests moteur passent dans un [run global rouge](https://github.com/pzia/cifereca/actions/runs/47557651703). | B1 corrigée, **102/102** tests du harnais et [CI verte](https://github.com/pzia/cifereca/actions/runs/47564669921). La suite consolidée exécute ces mêmes tests sans écran et signale le test GTK additionnel séparément. |
| Isolation lors d'un changement de profil | Un profil sans corpus spécialisé peut hériter du chemin de son parent, y compris via `exec` et la reprise des variables dans le shell. | Le test reproduit l'héritage puis vérifie la suppression dans le processus isolé, dans la sortie `env` et dans la commande `exec --dry-run`. Le corpus du profil précédent reste intact. |
| Critiques, intégration et GTK | Le serveur et le lecteur de flux ont des tests, sans témoin GTK utilisant ce serveur et vérifiant le cache rouvert. | Le widget réel passe sous Xvfb avec RSS synthétique, activation explicite de la collecte, cache écrit/rechargé, répertoire étranger vide, XML invalide et flux vide valide. Les appels du scénario passent tous par le service loopback injecté. |
| CLI et Constellations GTK | Témoins préexistants, à rejouer sur la base de cet audit. | CLI Core **0/3** notices puis aucun nouveau placement au second scan. Recette Constellations GTK/XTEST **PASS**, 5 étapes et 5 assertions sur la base exacte. Utilise son propre corpus synthétique. |

## Ordre et limites de la complétion

1. **Corrigé** — remettre le harnais en état et isoler la sélection de corpus avant d'utiliser ses résultats. La fuite de chemin inter-profils est démontrée par le test de régression. Le correctif conserve les profils, les fichiers de données et leur version.
2. **Ajouté** — couvrir la frontière la plus proche de l'utilisateur pour le corpus éditorial déjà livré. Le test GTK de Critiques utilise les parseurs, le worker, le cache et le rendu réels. Seuls le transport injecté, l'ordonnanceur et l'hôte de test sont synthétiques. La recette Constellations existante couvre déjà navigation et révocation, ce qui réduit l'intérêt de recopier ce parcours.
3. **Corrigé en B8** — un port Paris occupé pouvait laisser OPDS actif après l'échec de la préparation de `smoke`. Le test vérifie l'arrêt d'OPDS, la conservation de ses journaux et le maintien de l'écoute sur le port occupé. Le profil passe de 8 à 10 notices Paris pour satisfaire le minimum du service. Après libération du port, le même test démarre réellement les deux services, rejoue le scan et la liste des trois EPUB dans le XDG de la fixture, puis vérifie l'arrêt des services.
4. **Réserves transmises** — le dialogue générique issu d'un 503 Paris tardif après A→B reste visible, avec une liste B vide. `book-detail-1366` mesure localement quatre hits N3 pour un seuil de huit, avec les huit rendus chauds corrects et les misses stables. Les quatre widgets de liste conservent leurs textures, tandis que les quatre détails reconstruisent leur requête. Le même scénario passe en CI au même SHA. La pagination distante GTK, le démarrage Critiques depuis MainWindow et les parcours terrain restent à qualifier. [CoreUI #8721](https://github.com/pzia/cifereca/issues/8721) · [CI/CD et CoreUI #8722](https://github.com/pzia/cifereca/issues/8722) · [Verdict CI exact](https://github.com/pzia/cifereca/actions/runs/48118055875/job/147660745164)

Les limites terrain sont délibérées. Un faux ACSM, une simulation de profils ADEPT, une réponse de fournisseur et une recette de widgets ne démontrent ni droits réels, ni comportement sur matériel, ni latence réseau, ni compte authentifié. Les résultats pour ces cas restent à qualifier dans leurs tickets propriétaires.

## Rejouer les preuves

Depuis un checkout complet avec les dépendances du harnais PR CI et la boucle locale active, lancer le harnais et le rapport strict.

```sh
export CIFERECA_DATASET_RUNTIME="$(mktemp -d)"
PYTHONPATH=src python -m unittest discover -s simulation/tests -v
python simulation/plugin_coverage.py --strict --json
```

Le test GTK de Critiques requiert une session Xvfb et le runtime GTK4 du guide UX. Sous Debian 13, lancer la commande suivante depuis la racine après avoir exécuté `check_import.py`. [Guide UX](../environnements/E2E-UX.md)

```sh
gtk_recipe=environnements/openai-chat-debian
GTK4_POC_PYTHON=/usr/bin/python3 PYTHONPATH="$PWD/src" \
  "$gtk_recipe/headless" --screen 1366x850x24 -- /usr/bin/python3 -S \
  -m unittest discover -s "$PWD/simulation/tests" -p test_editorial_http_service.py \
  -k test_gtk_criticism -v
```

Utiliser le même lanceur avec `"$PWD/e2e/constellations_detail_probe.py" --width 1366 --out "$(mktemp -d)"` à la place de `-m unittest …` pour la recette Constellations. Pour la preuve CLI, ouvrir `e2e_fixtures.fixture_session(name, start_services=False)` pour `empty` et `smoke`. Exécuter `python -m cifereca.cli catalog-scan` et `catalog-list --state local` dans le `prepared["env"]` de la session, puis répéter le scan. Le runner d'application doit conserver ces chemins XDG. Ce parcours n'exige aucun faux service démarré.
