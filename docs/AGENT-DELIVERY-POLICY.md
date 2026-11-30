# Politique de livraison asynchrone, preuves et clôture des tickets

**Statut : règle commune aux agents**. Complète [AGENTS.md](../AGENTS.md) et les
profils [`.agents/roles/`](../.agents/roles/README.md). En cas de doute, les
contrats du code, les critères du ticket, les contrôles effectivement exécutés
et les protections GitHub priment sur une interprétation optimiste.

## Application particulière : P0 découplage #5975 (arbitrage du 16/11/2026)

Historique, parent clos réalisé : appliquer les invariants capitalisés dans [AGENTS.md](../AGENTS.md), section « #5975 — recentrage opposable du 16/11/2026 : découplage d'abord ». Source [#5975](https://github.com/pzia/cifereca/issues/5975). Cutovers et tests proportionnés, #5376 différable, risques d'intégrité/autorisation non reportables ; Focus implémenteur unique / CI-CD intégrateur.

## Application particulière : P0 Notices C / miniatures #6366 (16/11/2026)

Historique, parent clos `not_planned` : contrat et arbitrages capitalisés dans [AGENTS.md](../AGENTS.md), section « #6366 — priorité Notices C + miniatures, six vues (16/11/2026) ». Source [#6366](https://github.com/pzia/cifereca/issues/6366). Aucun PASS global induit ; les P1 gardent leurs propres critères. Gates et risques non reportables restent impératifs.

## Retour d'expérience #8465 — coordination et qualification

Le [P0 #8465](https://github.com/pzia/cifereca/issues/8465), clos réalisé, illustre une livraison consolidée de plusieurs P-1 : une PR lorsque les lots sont cohérents, ordre et preuves individuelles conservés, publication groupée sans désactiver de gate. Vérifier les contrôles applicables sur le HEAD exact avant fusion puis sur main exact ; documenter les workflows filtrés non applicables sans les compter comme PASS.

Si le propriétaire autorise plusieurs Focus, isoler branches, environnements, fixtures et artefacts, identifier les contrats partagés et coordonner les recouvrements. Sérialiser les fusions ; réexaminer l'ordre si un axe indépendant bloque, avec arbitrage explicite si nécessaire. Conserver les baselines statistiques sur leur SHA et leur environnement, sans charge concurrente perturbatrice ni réattribution à un nouveau SHA. Aucun parallélisme supplémentaire implicite.

Une fixture HTTP et un vrai plugin redémarré en environnement jetable prouvent le contrat technique, pas un fournisseur réel ni AT-SPI. Un report terrain explicitement autorisé garde ses critères et son statut UNKNOWN dans un suivi distinct (#8475), sans report des gardes de sécurité ni autorisation de secret/coût implicite. Contrat LLM : [LLM_OPTIONAL_SERVICE.md](LLM_OPTIONAL_SERVICE.md).

## Objectif

Plusieurs fils ChatGPT travaillent **asynchroniquement**. Le dépôt GitHub est
la seule source partagée d'avancement ; l'utilisateur n'est **pas** un agent de
recette IHM disponible en continu. **Une validation IHM manuelle de l'utilisateur
n'est jamais requise par défaut pour fusionner et fermer un ticket.**

Distinguer sans ambiguïté :

- **Implémenté** : critères techniques couverts par le code, les tests et les
  preuves propres au périmètre.
- **Livré** : PR fusionnée dans `main`, contrôles obligatoires satisfaits et
  issue fermée lorsque les critères de sortie sont remplis.
- **Vérifié sur le terrain** : observation ultérieure, facultative sauf exigence
  explicite et justifiée. Elle peut révéler un défaut et provoquer une
  réouverture ou une nouvelle issue ; elle ne rétrograde pas artificiellement
  une livraison déjà attestée.

## Douze règles exécutoires

1. **Ticket borné** : une issue canonique, un rôle pilote, des critères
   observables, les risques importants et les dépendances indispensables.
   Corriger seulement le ticket ; les anomalies indépendantes suivent leur
   propre issue.
2. **Pas de recette utilisateur implicite** : « à tester sur mon poste »,
   « en attente de validation IHM par l'utilisateur » et silence de
   l'utilisateur ne sont **pas** des raisons autonomes de conserver une PR ou
   une issue ouverte.
3. **Definition of Done** : critères d'acceptation couverts par preuves
   suffisantes, tests exigibles au vert, risques non couverts explicités,
   PR fusionnée, puis issue fermée avec liens vers PR/SHA/preuves.
   Une PR ouverte, des tests non exécutés ou une CI verte sur un ancien SHA
   ne sont pas une livraison terminée.
4. **Preuves proportionnées au risque**, suivant la matrice ci-dessous.
   Les tests unitaires et d'intégration sont le socle ; l'E2E GTK est ciblé
   lorsque le comportement visuel/interactif est l'objet du ticket ou que le
   risque l'exige.
5. **E2E en CI/CD** : `cicd/merger` possède les runners, sélecteurs, gates,
   artefacts et l'exécution des scénarios d'acceptation déjà intégrés.
   `core` et `plugins` créent/entretiennent les assertions propres à leurs
   changements et transmettent le routage nécessaire à `cicd`. Réutiliser
   `E2E Smoke`, `e2e/run.py` et les fixtures, sans nouveau workflow par
   parcours.
6. **UX autonome et tickets soumis à validation** : `ux` conduit des
   campagnes exploratoires et recettes ciblées sur demande, fournit des
   preuves, puis **propose une courte liste numérotée** (impact, priorité
   proposée, rôle) avant de créer des tickets. Seuls les items explicitement
   approuvés par l'utilisateur deviennent de nouvelles issues ; le silence
   ne vaut pas accord, l'acceptation peut être partielle. Un ticket précis
   demandé directement par l'utilisateur est déjà autorisé. `ux` ne
   corrige pas le produit, ne merge pas et ne transforme pas une observation
   en gate CI. **Cette approbation de tickets n'est pas un gate de merge** :
   l'absence de campagne exploratoire ne bloque pas la clôture.
7. **Ownership asynchrone explicite** : avant de travailler, partir de `main`,
   des issues actives et des PR ouvertes (**fichiers modifiés, HEAD SHA, checks**).
   Ne consulter les branches hors PR que si une issue, un handoff ou un indice
   concret de concurrence y renvoie ; aucun inventaire exhaustif par défaut. Un seul pilote
   de la même résolution, même entre agents d'un même rôle, avec handoff
   et dépendances visibles. Selon la [matrice des propriétaires](../AGENTS.md#coordination-anti-concurrence--un-propriétaire-par-résolution-889),
   séparer harnais CI, scénarios exploratoires et assertions fonctionnelles ;
   traverser une frontière par PR/étapes indépendantes, pas par correctif
   concurrent. Un partage de chemins n'est pas une preuve de conflit.
   Pas de verrou permanent ni de « réservation » tacite d'une issue.
8. **Déblocage, merge et clôture pilotés par `cicd`** : revue du périmètre,
   des preuves, des checks sur le SHA pertinent et des protections ;
   **tentative active de résolution des conflits Git** lorsque possible,
   avec rebase natif si approprié, contrôle du diff et relance des tests
   pertinents. Escalade au propriétaire uniquement si arbitrage fonctionnel
   ou architectural nécessaire. Fusion des PR prêtes **sans attendre une
   réponse utilisateur**, puis vérification de la fermeture du ticket.
   Aucun gate réellement échoué n'est ignoré et aucune release n'est implicite.
9. **Validation utilisateur différable** : signaler dans le ticket clos,
   sans faux « PASS », les aspects non vérifiés sur poste, matériel,
   fournisseur réel ou lecteur d'écran. Créer un suivi distinct seulement
   s'il existe un besoin de qualification concret, priorisé, avec critères.
10. **Audit backlog post-livraison** : `backlog` repère périodiquement les
    tickets récemment fermés à risque, propose les vérifications terrain
    les plus utiles et distingue « fermé, preuves CI » de « observé en vrai ».
    Une vérification absente ne rouvre pas automatiquement le ticket.
11. **Rouvrir de manière fondée** : défaut avéré du **même contrat livré**
    → réouverture de l'issue ; nouveau besoin ou défaut indépendant →
    nouvelle issue liée. Inclure reproduction, impact et preuve (logs
    expurgés, capture ou scénario). Ne pas rouvrir par simple prudence.
12. **Sécurité et intégrité non négociables** : pour les risques de perte de
    données, opérations destructives, secrets, autorisations, migrations,
    provenance ou packaging, les contrôles nécessaires doivent être
    réellement passés. Si une preuve indispensable n'est pas possible,
    documenter un blocage **réel** et demander arbitrage ; jamais inventer
    une validation ni contourner les protections de branche.

## Enchaîner les opérations pendant l'exécution des tests

**Ne pas attendre une exécution de tests : passer à l'opération suivante**, **à condition qu'elle ne dépende pas de leur résultat**. Après lancement asynchrone de tests/CI/E2E, garder sur l'issue ou la PR le lien vers le run, les suites demandées, le **HEAD SHA** et l'état honnête `en cours / non vérifié`. Prendre un autre travail utile et autorisé, sans attente active, polling répété ni nouvelle CI de relance superflue. Recontrôler les résultats lors de la prochaine revue ou avant toute opération dépendante.

**Barrière inchangée** : avant de fusionner, fermer une issue livrée, publier ou engager une action sensible, vérifier les résultats réellement exigés sur le bon SHA. Un run en cours, une absence de verdict, un job ignoré alors que requis ou un échec **ne vaut pas réussite** et impose de différer cette opération précise, **pas tout le travail de l'agent**. Respecter la politique d'exception documentée et ne jamais inventer une exécution de tests.

## Politique de preuves avant fusion

| Nature du changement | Preuves normalement attendues |
| --- | --- |
| Core/API, calcul, stockage sans IHM | Unitaires ciblés, contrats/intégration et régressions pertinentes. |
| Plugin fournisseur | Unitaires et intégration sur fixtures représentatives, erreurs et isolation ; accès réel uniquement si explicitement requis et autorisé. |
| CoreUI ou plugin IHM modifiant un parcours | Unitaires/contrat + **E2E GTK/XTEST ciblé** sur l'interaction affectée, avec assertions et artefacts pertinents. Réutiliser les scénarios existants ; compléter le scénario si indispensable. |
| Destruction, droits, données privées, transactions ou installation | Tests de sécurité, d'échec/reprise, non-régression et intégration sur la frontière touchée ; E2E ciblé s'il y a une confirmation ou une garde IHM. |
| Documentation et gouvernance seules | Relecture de cohérence, liens/rôles/contradictions et diff ; pas de campagne GTK ou de suite lourde ajoutée artificiellement. |

**Limites de preuve** : un import GTK, une capture isolée ou un test de widget
ne prouve pas un parcours complet ; un test sur simulateur ne prouve pas le
comportement d'un fournisseur externe réel. Annoncer exactement le périmètre
validé, sans exiger pour autant des tests sans rapport avec le ticket.

**E2E absent ou non adapté** : le propriétaire évalue le risque. Il ajoute une
assertion ciblée si nécessaire, demande à `cicd` de la raccorder aux
sélecteurs existants, ou justifie des preuves alternatives suffisantes.
Ne jamais substituer une validation utilisateur future à une preuve
indispensable de sécurité/intégrité. Ne jamais transformer une recette
exploratoire facultative en obligation rétroactive.

**CI indisponible ≠ tests rouges** : respecter les règles d'exception de
[`cicd.md`](../.agents/roles/cicd.md) et les protections GitHub. Un
workflow filtré mais marqué requis ne vaut pas succès ; garantir le bon
routage/sentinelle dans une issue CI distincte si nécessaire.

## Cycle d'une issue et handoffs

```text
backlog : triage / critères / rôle pilote
       ↓
core ou plugins : correction bornée + preuves + PR
       ↓
cicd : vérification SHA / gates / E2E ciblés / merge
       ↓
cicd : clôture issue avec lien PR et preuves
       ↓
backlog : audit différé des tickets clos à risque
       ↘
         ux : campagne exploratoire ciblée, si demandée
                  ↓ défaut avéré
             réouverture ou nouvelle issue
```

Chaque changement de main/issue/PR/CI est vérifié à chaque reprise de fil.
Le handoff minimal sur l'issue canonique ou la PR indique :
**numéro, rôle pilote, état (en cours/prêt pour merge/bloqué/livré), PR et
HEAD SHA, contrôles réellement passés ou manquants, blocage concret,
prochain rôle/action**. Utiliser les informations GitHub existantes plutôt
que des commentaires répétitifs ; ne pas committer un journal sur `main`.
Ne pas fermer un ticket à la seule ouverture de la PR, ni laisser une issue
livrée ouverte pour une recette exploratoire différée.

## Consolidation à la clôture d'un P0

À chaque clôture P0 par Focus ou Backlog, après preuve fonctionnelle, qualifier et geler le corpus clos, déclarer son inventaire public dans le P0 (toutes issues rattachées fermées, sans filtre de priorité ni de motif de clôture) selon le [runbook #8195](BACKLOG-COMPACTION.md), puis fermer completed. CI/CD consolide automatiquement après transfert distant vérifié ; aucun nettoyage en cas d'ambiguïté ou de dérive. La capitalisation sémantique est différée à la demande : les LLM des rôles propriétaires mutualisent les connaissances dans les documents/skills canoniques, réceptionnent puis autorisent la purge logique du staging. Distinguer clôture fonctionnelle, consolidation, capitalisation, purge et gain global. Aucun nouveau moteur LLM, transfert intégral vérifié avant allègement, capitalisation au mieux avec perte résiduelle historique acceptée après revue, aucun archivage permanent ni fusion du staging dans main. Le parcours standard est borné à 20 issues maître inclus et fractionné en tranches dimensionnées d’au plus dix mutations, avec continuation explicite et vérification du préfixe. Toute anomalie conserve le staging ; une nouvelle consolidation après refus sans mutation exige un contrôle propriétaire distinct et une revue du corpus exact. Recette synthétique et pilote réel avant réception globale.

## Revue de clôture : retour utilisateur et `PU`

**But : terminer l'issue, ou obtenir une question utilisateur directement actionnable — jamais prolonger une étude sans critère.** Avant tout nouveau lot ou recherche, le pilote confronte les critères restant ouverts aux preuves déjà acquises (PR, HEAD, tests, risques). Deux voies seulement :

1. **Input utilisateur indispensable :** un fait, accès, preuve terrain, consentement ou choix de produit **nouveau et non déductible** est strictement nécessaire à un critère de clôture. **Le pilote de l'issue**, quel que soit son rôle (Core, Plugins, UX, Focus, CI/CD, Backlog), documente **avant d'étiqueter** dans l'issue : ce qui est acquis et testé, la **question exacte** (2–3 options maximum avec recommandation si nécessaire), pourquoi **seul l'utilisateur** peut fournir la réponse, le critère de reprise et les éventuelles tranches indépendantes. Il **appose directement `PU`**, sans handoff préalable. Dès lors, le ticket est suspendu **pour tous**, y compris son pilote : aucune reprise de développement, test, PR, merge ni clôture. Continuer uniquement sur un autre ticket autonome et autorisé. Le P0 principal peut poursuivre des `P-1` non suspendus ; ne pas le placer en `PU` par simple propagation. **Seul `backlog` retire `PU`** après qualification de la réponse et des dépendances. Ni `next`, ni délai, ni CI verte ne le retirent.
2. **Retour simplement utile ou facultatif :** poser éventuellement une question dans l'issue **sans `PU`**, et **livrer puis clore** lorsque les critères et quality gates réellement requis sont satisfaits. Marquer la preuve terrain optionnelle « non vérifiée » ; ne pas l'inventer ni la transformer en gate. Ne pas poser `PU` pour une panne technique, une CI pending/rouge, une recette UX réalisable par un agent, un environnement à installer, un test automatisable ou une extension de confort.

**Exemples :** capture d'un compte fournisseur réel indispensable et inaccessible à l'agent → `PU` documenté ; inspection de PNG GTK ou CI réparable → pas `PU` ; enfant `P-1` suspendu mais autres parcours du parent autonomes → seul enfant `PU` ; retour reçu → **Backlog** vérifie et retire avant reprise. Les règles de sécurité, de no-double-mutation, de permissions et de gates restent inchangées.

## Recette utilisateur exceptionnelle

Une recette utilisateur **préalable** n'est exigible que si un critère
explicite du ticket identifie un risque **non simulable et indispensable**
à l'acceptation (par exemple une action irréversible sur matériel réel).
Le pilote documente **dans l'issue avant `PU`** l'impossibilité de produire cette preuve de façon autonome, le risque et la question utilisateur ; il peut apposer `PU` sans attendre Backlog. **Backlog seul le retire** une fois l'input obtenu et vérifié. Si le contrôle est utile mais
non indispensable, le sortir des critères bloquants et conserver son
statut « non vérifié » ; ne pas prétendre qu'il a réussi.

## Exemples

- Dialogue de dédoublonnage [#1421](https://github.com/pzia/cifereca/issues/1421) :
  un scénario GTK/XTEST sur nombreux doublons, petites fenêtres, défilement
  et boutons visibles peut fonder la clôture après fusion. Aucune
  recette utilisateur immédiate supplémentaire n'est requise.
- Configuration IA : tests de validation/transport simulé, E2E de
  Paramètres si concernés, confidentialité et état de redémarrage ;
  l'absence d'essai sur un compte distant réel n'empêche pas un contrat
  localement démontré si l'accès réel n'était pas indispensable au ticket.
- Kobo/ADEPT/Paris : les réponses simulées ne prouvent pas l'amont réel.
  Garder les limites explicites et séparer la qualification terrain
  nécessaire du correctif démontré ; ne pas lancer des actions sensibles
  pour combler artificiellement une preuve.

## Coordination des Focus parallèles

Un seul Focus P0 par défaut ; sur arbitrage propriétaire explicite, deux au maximum, avec axes et dépendances déclarés dans les parents. Chaque Focus garde une seule étape active et ses propres critères de réception. Isoler branches/worktrees, environnements, fixtures et artefacts ; inventorier les fichiers et contrats partagés avant modification, coordonner les recouvrements et suspendre l'incrément en conflit. Aucun troisième Focus implicite.

CI/CD sérialise les fusions, contrôle le main courant, intègre les changements concurrents et requalifie les gates applicables au HEAD exact puis au main exact post-fusion. Aucun PASS hérité d'un autre SHA. Les campagnes statistiques restent isolées sur corpus, environnement et SHA identifiés, sans charge concurrente perturbatrice ni ajustement opportuniste des seuils. Une priorité de fusion explicite ne dispense d'aucune gate. Les autorisations sensibles et les DoD restent indépendants. À la clôture, distinguer réception, consolidation et capitalisation ; geler le corpus concerné sans bloquer un axe indépendant qui ne le modifie pas. Précédents : #8443, #8459, #8465 ; l'ordonnancement courant relève des issues, pas de cette politique.
