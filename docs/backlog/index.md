# Index des capitalisations Backlog

Point d'entrée documentaire pour les connaissances extraites des tickets clos. Le [runbook opérationnel](../BACKLOG-OPERATIONS.md) décrit le workflow ; cet index route vers les seuls documents de domaine à charger lorsqu'ils sont pertinents.

| Domaine | Document | Contenu actuel |
|---|---|---|
| UX | [ux.md](capitalizations/ux.md) | Mémoire historique #615 |
| CoreUI | [coreui.md](capitalizations/coreui.md) | Preuve objective et revue visuelle #8164 |

## Contrat d'un document de domaine

- Statut `active`, `historical` ou `superseded`, avec date et périmètre.
- Décision ou connaissance réutilisable, preuves et limites explicites.
- Sources GitHub directes et empreinte du manifeste source.
- Marqueur `backlog-capitalization-source:<issue>:<manifest-sha256>` pour les purges existantes autorisées.
- Pas de journal de run, de recap exhaustif ni de duplication d'un contrat canonique existant.
- Taille maximale : 4K tokens estimés. Les reçus datés restent hors de ce chemin et hors du contexte ordinaire.

Les anciens documents `docs/BACKLOG-*.md`, hors `BACKLOG-OPERATIONS.md`, sont historiques. Ils restent lisibles sur demande d'une preuve précise, mais ne prescrivent pas le fonctionnement courant.
