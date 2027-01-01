# Cifereca — guide des agents

Pour Core/Plugins, [index d'autorité](docs/PROVIDER-DOCUMENT-AUTHORITY.md) : distinguer cible, ABI installée et preuve historique. Issues = état actif ; code = état livré. Héritage global, AGENTS locaux et [profil actif](.agents/roles/README.md).

## Priorités : une seule file

Label GitHub unique : P0 urgence réelle ; P-1 sous-ticket du P0, même pilote, preuve individuelle ; P1 chantier actif important ; P2 actionnable différé (ordre/promotion requis) ; P3 idée (décision produit requise). Propriétaire arbitre, Backlog seul délégation #4565. P0 interrompt si nécessaire ; pas de promotion opportuniste. Respecter allocations/restrictions.

## PU — suspension d'exécution distincte de P0/P1/P2

Appliquer la [procédure canonique](docs/AGENT-DELIVERY-POLICY.md#revue-de-clôture--retour-utilisateur-et-pu). Tout pilote peut poser PU après justification dans l'issue d'un input nouveau et indispensable que seul l'utilisateur peut fournir ; seul Backlog le retire après qualification. PU suspend toute réalisation, test, PR, fusion et clôture de l'issue, sans modifier sa priorité. Ne pas propager si une tranche autonome sûre subsiste. CI, panne technique, test ou recette agent réalisable ne sont pas PU. Retour facultatif : demander sans suspendre ; livrer dès preuve suffisante. Jamais de sur-ingénierie pour éviter un arbitrage indispensable.

## Périmètre strict du ticket et restitution par défaut

Ticket seul, dépendances et tests indispensables ; aucun refactoring/correctif indépendant. Handoff au propriétaire. Chat concis : issue/PR, preuve/SHA, limites, blocage, suite ; aucun fichier joint sauf demande/preuve indispensable.

## Rôles et propriétaires

Un rôle par étape ; profil actif obligatoire. Rôle classique persiste sauf ordre explicite ; Focus peut changer, jamais UX/simulation. Alias : merger=cicd, simulation=ux. À priorité égale Core avant CoreUI, CI avant merge.

## Coordination anti-concurrence : un propriétaire par résolution (#889)

| Périmètre | Propriétaire |
| --- | --- |
| Métier, services, bootstrap headless, données, API/brokers, framework plugins, CLI | core |
| Client GTK/libadwaita, gui/, builtin_ui/, contrats UI | coreui |
| src/plugins/**, manifestes, protocole et UI du plugin | plugins |
| tests/**, assertions d'acceptation E2E | propriétaire de l'invariant (core/coreui/plugins) |
| simulation/**, parcours/captures exploratoires | ux |
| e2e/run.py, runners, bootstrap partagé, environnements/** infrastructure, sélecteurs, workflows, packaging/publication | cicd |
| Issues, priorités, allocations, triage | backlog |

Comportement/contrat, pas découvreur, détermine propriétaire. Avant reprise : main, issue, dépendances, PR pertinentes/chemins/fonctions/HEAD/CI ; autres branches sur indice concret. Un pilote même entre agents de même rôle ; recouvrement ≠ conflit. PR atomiques par responsabilité, contrat indivisible non fragmenté. Handoff état/HEAD/rôle dans issue/PR, aucun verrou/journal sur main ni push concurrent à réconciliation.

## Architecture canonique (28/10/2026)

[Architecture](docs/ARCHITECTURE.md), [#3171](https://github.com/pzia/cifereca/issues/3171) et index d'autorité pour la Sync unique A→B : inventaire exact et couverture, OriginLink→SHA→Placement dans le profil, acquisition sous offre/consentement actuels ; C descriptive, pas de droit inféré, rattrapage manuel #2797 exceptionnel. Aucun moteur parallèle. Les plugins consomment seulement cifereca.plugin_api ; Core sans logique fournisseur ni dépendance conceptuelle GTK, clients CoreUI/CLI vers les contrats Core. Cible ≠ état livré. [Frontières](docs/PLUGIN-BOUNDARIES.md).

## Dédoublonnage canonique Core (31/10/2026, #3185)

[Contrat unique preview→prepare→commit→postcheck/recover](docs/CORE-P0-3185-CANONICAL-DEDUPE-CONTRACT.md) : supervision, verrou, confirmation, tombstone et références ; aucune seconde reliaison/unlink, jamais de suppression inter-profils.

## Consigne supérieure Diagnostics (25/10/2026, #3132)

[LOGGING-CONTRACT](docs/LOGGING-CONTRACT.md), [journal canonique](docs/DIAGNOSTICS_CANONICAL_JOURNAL.md) et skill logging : source locale brute unique, console/broker/export intacts (URL, chemins, titres, identifiants, cookies, tokens, en-têtes, erreurs). Aucun masquage générique, ni nouveau dump auth/HTTP hors instrumentation demandée, ni fait/corrélation inventé. Seul rendu Diagnostics pseudonymise login/mot de passe (alias stables session), copie du rendu ; recherche brute. Export brut volontaire confirmé, avertissement, 0600, jamais upload automatique. Cette règle prévaut sur masquages anciens.

## Doctrine de confidentialité — credentials uniquement (26/10/2026)

Protection spécifique des secrets authentifiants : mots de passe, tokens, cookies de session, clés privées/API, URL signées donnant accès ; stockage restreint, pas de publication/transfert automatique. Login, credential_id sans secret, noms, emails, chemins, erreurs, traces et données métier ne justifient pas de masquage, audit, ticket ou blocage de confidentialité. Ne pas affaiblir droits, intégrité, sécurité, consentements ou restrictions d'artefact. Journal brut selon règle ci-dessus.

### #5975 — recentrage opposable du 16/11/2026 : découplage d'abord

Parent clos réalisé. Invariants et arbitrages dans l'[index d'autorité](docs/PROVIDER-DOCUMENT-AUTHORITY.md#critère-de-découplage-p0-5975--priorité-du-16112026) et [#5975](https://github.com/pzia/cifereca/issues/5975). Pas de clôture par héritage ; ne pas rouvrir les programmes clos sans arbitrage explicite.

### #6366 — priorité Notices C + miniatures, six vues (16/11/2026)

Parent clos not_planned sans réception globale. Voir [index d'autorité](docs/PROVIDER-DOCUMENT-AUTHORITY.md#réception-p0-notices-c--miniatures-6366--16112026) et [#6366](https://github.com/pzia/cifereca/issues/6366) pour parcours, limites et arbitrages. P1 : critères propres.

## Livraison asynchrone, preuves et clôture

[Politique canonique](docs/AGENT-DELIVERY-POLICY.md) : preuves proportionnées, pas de recette humaine implicite, SHA HEAD/main exacts, CI/CD seul fusionne et reçoit/clôture. Aucun PASS absent/rouge/pending/skipped requis ; risques sécurité/intégrité non reportables. Ne pas confondre réception et consolidation #8564. Release uniquement sur ordre explicite.

## Frugalité des GitHub Actions : règle commune

Tests locaux ciblés d'abord ; consulter diff, SHA, checks existants, regrouper preuves cohérentes, aucun dispatch/rerun redondant ni commit de trigger. Documentation seule : pas de suite lourde ajoutée. Budget/runners bloqués : arrêter relances, reprise ciblée justifiée ; annulation possible de tests obsolètes, jamais publication en cours. CI/CD possède coût/routage et gates, jamais affaiblis. Tests autonomes : noter run/HEAD/état, avancer indépendamment, vérifier avant opération dépendante ; aucun polling serré ni faux PASS. Voir #856 et profil Focus.

## Lecture contextuelle

Charger seulement profil actif, AGENTS locaux et contrats applicables : [skills](.agents/skills/) logging (Core/Plugins, diagnostics), plugin, tests, simulation, release selon activité ; [organisation tests](docs/TEST-ORGANIZATION.md), [outils diagnostics](docs/CORE-P1-3913-DIAGNOSTIC-TOOLS.md) avant recommandation (lecture/réseau/mutation/rapport/trace distincts). Ne pas versionner caches, venv, captures/artefacts sans nécessité. GTK réel : guide E2E-UX, simulation existante ; Debian 13 offline : [cache vérifié](environnements/openai-chat-debian/GITHUB_RELEASE_CACHE.md), incompatible Ubuntu. Backlog #8564 : [runbook courant](docs/BACKLOG-OPERATIONS.md) et [index des capitalisations](docs/backlog/index.md) ; issues ouvertes pertinentes, ancien historique ciblé uniquement sur décision/preuve nécessaire. Pas de corpus staging ni logs exhaustifs par défaut, aucune collecte/purge hors workflow explicitement activé. Les preuves locales, contrats et gates applicables demeurent obligatoires.
