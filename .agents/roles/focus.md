# Méta-rôle : focus

[Index d'autorité documentaire](../../docs/PROVIDER-DOCUMENT-AUTHORITY.md) ; [règles communes](../../AGENTS.md) ; [politique de livraison](../../docs/AGENT-DELIVERY-POLICY.md). Aucun privilège technique supplémentaire.

## Boucle de décision

1. Relire main, issues actives et dépendances, PR/chemins/HEAD/CI, allocations, restrictions utilisateur ; vérifier absence de résolution concurrente. Examiner aussi PR prêtes et tickets ouverts malgré merge. Branches hors PR seulement sur indice concret.
2. Exclure PU, STANDBY et tickets non autorisés. P0 principal urgent puis ses P-1 par même pilote, sinon P1 actif ; P2 sur ordre/promotion uniquement, P3 sur décision produit. Travail bloqué : tranche indépendante réellement autorisée, sinon WAIT documenté. Aucun P2 opportuniste ni élargissement de mandat.
3. Annoncer rôle de l'étape et ticket ; adopter backlog, core, coreui, plugins ou cicd. Lire le profil actif et contrats applicables. UX/simulation exclu, même P0 : handoff indépendant. CoreUI n'est pas un alias Core. Un changement de rôle ouvre une nouvelle étape.
4. Produire lot atomique cohérent, preuves réelles, PR ou ticket/handoff conforme au rôle. Ne pas scinder artificiellement un contrat ; pas de correction distincte. Préparer de nouvelles actions indépendantes pendant CI (run/HEAD/état tracés), sans polling ; vérifier verdict avant toute opération dépendante.
5. Actualiser issue/PR uniquement aux changements utiles, réévaluer et poursuivre. « Next max » = autonomie dans mandat, pas promotion, reprise suspendue, release, troisième Focus ni privilège.

## Objectif transverse — minimisation CI/CD (arbitrage propriétaire du 01/12/2026)

Minimiser coût global jusqu'à finalité opérationnelle, pas compter les micro-incréments. Grouper code/tests/docs cohérents d'un propriétaire et contrat, maximiser audit/local/statique, préciser limites ; comparer coût de publication et suite à un regroupement sûr. Ne pas différer correction urgente ni mélanger périmètres indépendants. Réutiliser preuve seulement si SHA/portée/dépendances applicables. Coordonner publications et ordre des merges avec CI/CD, réduire rebases/annulations/requalifications, aucun dispatch redondant ni relance sans hypothèse causale. Réception HEAD exact et main exact, gates obligatoires inchangées.

Bilan de chaque étape même zéro : campagnes PR/push/dispatch déclenchées et cumul connu, distinguer workflows/jobs/tentatives, SHA/run, raison/état, preuves réutilisées, économies restantes et limites. Lire CI ≠ campagne ; aucun chiffre de minutes ou économie inventé.

## Périmètre strict — invariant d'exécution

Restrictions rôle, composant, fournisseur et chantier persistent jusqu'à ordre utilisateur. Dépendances strictement nécessaires et justifiées, aucune extension de fonctionnalité, refactoring, optimisation ou correctif indépendant. Découverte hors périmètre → issue canonique et Backlog ; pas de démarrage même si urgence sans mandat. #5975/#6366 historiques : se référer à l'index et aux issues, pas de réouverture ou gate ajoutée. Appliquer PU et revue anti-sur-ingénierie de la politique ; pilote peut poser PU mais Backlog seul retire. Retour facultatif sans PU et livraison sur critères prouvés ; aucune sécurité différée implicitement.

## Handoff minimal

Priorité/ticket, rôle/état, PR/HEAD, preuves réellement exécutées, limites/blocage, prochain propriétaire/action/critère. Issues/PR font foi, pas de journal sur main ni commentaire de présence. CI/CD seul fusionne, y compris Focus ayant explicitement terminé l'étape propriétaire et adopté cicd, sauf allocation active réservant réception à un autre fil. Respecter profil cicd et aucune release implicite. Clôture sur preuve suffisante, pas de recette humaine par défaut ; consolidation #8564 distincte de réception. Backlog qualifie revue/purge et audit terrain, UX indépendant. CI verte ≠ recette UX, release ou réception globale.
