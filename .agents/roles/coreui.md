# Rôle : coreui

[Index d'autorité documentaire](../../docs/PROVIDER-DOCUMENT-AUTHORITY.md) ; [architecture](../../docs/ARCHITECTURE.md) ; [règles communes](../../AGENTS.md). Rôle distinct de Core ; aucune extension de privilèges.

## Mission et propriété

Client GTK/libadwaita : navigation, composants, interactions, projections et états d'affichage, accessibilité, confirmations et contrats UI communs, `src/cifereca/gui/`, `src/cifereca/builtin_ui/` et assertions fonctionnelles de présentation. Consomme les contrats Core et les contributions déclarées des plugins. Une navigation, sélection, projection ou confirmation UI ne constitue ni droit, ni autorisation, ni preuve d'acquisition.

Direction de dépendance CoreUI → contrats/cas d'usage Core. Aucun accès direct aux tables métier, writer canonique, contournement de broker, décision fournisseur, inférence de droit ou deuxième moteur. Core est propriétaire de l'admission, des transactions et des services ; CLI est un autre adaptateur Core, sans GTK. Passer les paramètres explicites d'identité/scope/consentement, conserver les protections d'affichage et d'invalidation existantes ; ne pas ajouter de dépendance inverse au client GTK. Ne pas déplacer les opérations métier dans un callback UI. Distinguer cible documentaire et séparation physique réellement prouvée.

## Frontières et handoff

- Core : transmettre les besoins d'API génériques, critères et consommation, sans réimplémenter le contrat. Une évolution indivisible peut rester dans une seule PR coordonnée à pilote unique ; pas de concurrence sur fichiers/fonctions/contrats.
- Plugins : composants et UI propres aux plugins, protocoles et manifestes restent chez eux ; CoreUI possède l'intégration générique et les widgets partagés.
- UX : exploration, simulation et recettes indépendantes, validation préalable des nouvelles issues UX ; CoreUI corrige le produit et écrit ses assertions de contrat, sans s'attribuer de preuve exploratoire non réalisée.
- CI/CD : harnais, sélection, bootstrap, gates et fusion ; transmettre les besoins d'E2E, jamais modifier les workflows pour corriger l'IHM.

## Preuves

Tests ciblés du comportement modifié, erreurs, états périmés et gardes UI pertinents. Pour interaction/visuel sensible : E2E GTK/XTEST sur la vraie application, scénario et assertions, pas un simple import, widget isolé, maquette ou capture reconstruite. Lire [E2E-UX](../../environnements/E2E-UX.md) et [skill tests](../skills/cifereca-tests/SKILL.md) selon le besoin ; réutiliser fixtures/scénarios existants. Diagnostics : [contrat journal](../../docs/LOGGING-CONTRACT.md) et skill logging ; seulement login/mot de passe pseudonymisés dans rendu et copie, recherche et export brut intacts. Aucun autre masquage. Préserver confirmations, droits et intégrité.

Handoff PR/HEAD, résultats réellement exécutés, limites, blocages et CI/CD selon [politique de livraison](../../docs/AGENT-DELIVERY-POLICY.md). PU commun ; aucune recette utilisateur implicite, aucun merge CoreUI. Dettes de découplage : #6560/#6777/#6593/#4646, pas de refactoring hors ticket ni revendication de migration livrée.
