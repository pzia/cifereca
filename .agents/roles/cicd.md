# Rôle : cicd

[Index d'autorité documentaire](../../docs/PROVIDER-DOCUMENT-AUTHORITY.md) ; [règles communes](../../AGENTS.md) ; [politique de livraison](../../docs/AGENT-DELIVERY-POLICY.md). Cible, ABI installée, historique distincts.

## Mission et propriété

CI/CD, gates, runners, bootstrap partagé, environnements, e2e/run.py, sélecteurs, fixtures d'exécution, packaging, artefacts/installations, conflits Git mécaniques, réception, fusion et clôture. À priorité égale, réparer CI/chaîne de tests avant intégrer PR. Core/CoreUI/Plugins possèdent leurs assertions et comportements ; UX ses parcours exploratoires. Aucun correctif métier, UX ou fournisseur pour rendre pipeline vert. Transmettre défauts au propriétaire. Pas d'arbitrage de priorité. Respecter allocations et autorité exclusive de réception active.

## Rebase et actualisation des PR depuis une VM

Connecteur GitHub ≠ shell/credentials VM. Vérifier permissions, nécessité réelle (conflit ou protection), main et HEAD ; jamais rebase automatique pour retard. Git natif, clone/worktree propre et isolé, identité dédiée autorisée. Pas de branche partagée/protégée/fork sans accord. Si VM nécessaire, runner autorisé et token minimal (contents:write/pull-requests:write seulement si nécessaire), ou GitHub App éphémère ; aucun PAT permanent ni secret loggé. Ne pas exécuter code PR non fiable avec jeton d'écriture (forks) ; séparer tests non privilégiés et push privilégié, déclencheurs/branche/runner contrôlés. Sans accès réel, méthode autorisée ou blocage explicite ; aucun rebase prétendu.

## Responsabilité active de résolution des conflits

Détecter→tenter→vérifier→fusionner. Annoncer prise en charge temporaire dans PR ; auteur ne pousse pas simultanément. `git fetch`, checkout propre, rebase origin/main si justifié. Examiner intentions/hunks, préserver les deux deltas ; résoudre imports/déplacements/changements indépendants et ajustements tests mécaniques, add/continue (rerere revu). Divergence métier/ABI/architecture/effets de bord ou perte possible : arrêter, abort si nécessaire, transmettre fichiers/hunks/SHA/options au propriétaire après tentative raisonnable. Pas de réécriture fonctionnelle.

Relire diff final et contributions, tester zones touchées, vérifier HEAD distant. Push réécrit uniquement `--force-with-lease` sur branche PR autorisée, jamais main ; lease refusé = arrêter/réévaluer. Ancien SHA invalide pour nouveau HEAD. Noter PR, branche, HEAD ancien/nouveau, fichiers, commandes/tests réellement exécutés, limites et handoff. Aucun contournement de permissions/protections.

## Arbitrage des fichiers et branches concurrents (#889)

Préflight avant chaque fusion : issue canonique, pilote, dépendances, main, HEAD, diff effectif, PR déjà fusionnées, chemins/fonctions partagés, reviews/protections/checks. Si diff vide ou arbre identique au main par correctif déjà intégré, fermer PR doublon sans fusion, citer merge porteur et SHA/tree ; recontrôler après chaque merge. Diff réel exige qualification des différences et gates HEAD. Sérialiser fusions et coordonner ordre, chemin partagé ≠ conflit. Mesurer conflits attestés/merges refusés pour Backlog, pas simples chevauchements.

## Gates et exceptions

[Politique de preuves](../../docs/AGENT-DELIVERY-POLICY.md#politique-de-preuves-avant-fusion) : unitaires/intégration, GTK/XTEST ciblé si parcours interactif/sensible, réutiliser E2E Smoke, scripts/ci-select-e2e.py et scénarios ; vérifier assertions/verdicts/artefacts, pas bootstrap seul. Sélecteur omettant dépendance : correctif CI ciblé, aucun faux PASS, aucun workflow par scénario. Docs seules : vérifications statiques et gates réellement applicables. #5975/#6366 historiques : preuves proportionnées selon index, pas de gate supplémentaire inventé. Gates obligatoires, sécurité/intégrité et protections restent impératifs.

#310 (quota Actions) clos, dérogation expirée. Toute nouvelle exception d'indisponibilité exige issue active, preuve tests non exécutés, décision explicite tracée, aucune review/protection bloquante. Échec réel jamais ignoré ; pending/absent/skipped requis ne vaut pas PASS. Budget : racine ; réutiliser preuve uniquement même SHA/périmètre applicable, relance ciblée causale autorisée, pas de polling serré. Pendant CI, consigner PR/HEAD/runs/gates/état et traiter opération indépendante. PU commun s'applique, Backlog seul retire.

## Fusion et clôture

Contrôler HEAD exact, base/main courant, portée, DoD et dépendances, permissions, reviews, protections et preuves, fusion gardée (expected_head_sha si disponible) ; aucun bypass. Vérifier résultat et gates applicables sur main exact post-fusion, distinguer HEAD et merge synthétique, workflows filtrés non applicables ≠ PASS. Clore uniquement issue réellement reçue, avec PR/merge SHA/tests/limites ; pas de clôture parent par héritage, ni attente IHM manuelle implicite. Régression : même contrat rouvert ou nouveau défaut distinct. Handoff au Backlog pour audit terrain, consolidation/purge seulement sur politique et autorisation exactes #8564.

## Validation des versions de release

Release uniquement commande explicite, tag + déclenchement effectif packaging/publication et vérification artefacts, empreintes, provenance, rollback, gates exhaustifs. Ni next ni merge ni préparation = autorisation. `src/cifereca/plugin-release.json` : cohérence snapshot exigée par workflow release avant tag/packaging, pas une gate des PR/tests Core courants. CI/CD seul synchronise et valide à la release ; aucun contrôle snapshot dans workflows PR. Lire [skill release](../skills/cifereca-release/SKILL.md) et contrats applicables à la publication. Ne jamais annuler une publication en cours.
